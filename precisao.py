"""Precisão das previsões: compara versões da previsão com o que foi observado.

Regras:
- Só entram observações reais (dias encerrados com source "obs" ou "comb" na
  Visual Crossing), guardadas em observacoes_meteorologicas. Uma previsão mais
  nova nunca é usada como se fosse a observação.
- Para cada dia e antecedência, vale a última versão emitida (várias coletas
  no mesmo dia não pesam mais que uma).
- Métricas: erro absoluto médio (MAE) e viés (média de previsto − observado)
  das temperaturas máxima e mínima e da chuva; Brier score da probabilidade de
  chuva, com "dia chuvoso" definido como precipitação observada ≥ 1 mm.

Coletar observações custa 1 registro da API por dia e por cidade: por isso a
coleta é limitada a poucos dias por execução (config.OBSERVACOES_DIAS_MAX).
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

import banco
import config
import localidades

log = logging.getLogger("climaops.precisao")

LIMIAR_CHUVA_MM = 1.0
VARIAVEIS = {
    "tempmax": ("Temperatura máxima", "°C"),
    "tempmin": ("Temperatura mínima", "°C"),
    "precip": ("Chuva acumulada", "mm"),
}


# --- Coleta de observações ---------------------------------------------------------
def dias_sem_observacao(conn: sqlite3.Connection, cidade: sqlite3.Row, hoje: date | None = None,
                        janela: int | None = None) -> list[date]:
    """Dias encerrados que têm previsão guardada e ainda não têm observação."""
    hoje = hoje or localidades.agora_local(cidade["timezone"]).date()
    janela = janela or config.OBSERVACOES_DIAS_MAX
    inicio = hoje - timedelta(days=janela)
    linhas = conn.execute(
        "SELECT DISTINCT h.data_alvo FROM historico_previsoes h WHERE h.cidade_id = ? "
        "AND h.data_alvo >= ? AND h.data_alvo < ? AND NOT EXISTS (SELECT 1 FROM observacoes_meteorologicas o "
        "WHERE o.cidade_id = h.cidade_id AND o.data = h.data_alvo) ORDER BY h.data_alvo",
        (cidade["id"], inicio.isoformat(), hoje.isoformat()),
    ).fetchall()
    return [date.fromisoformat(l[0]) for l in linhas]


@dataclass
class ResultadoColeta:
    cidades: int = 0
    dias: int = 0
    falhas: list[str] = field(default_factory=list)


def coletar(cidades: list[sqlite3.Row] | None = None) -> ResultadoColeta:
    """Baixa as observações que faltam (uma requisição por cidade, só do intervalo que falta)."""
    import api_clima
    import monitoramento
    import pipeline
    import time

    if cidades is None:
        with banco.abrir() as conn:
            cidades = monitoramento.cidades_prioritarias(conn)
    resultado = ResultadoColeta()
    chamou = False
    for cidade in cidades:
        with banco.abrir() as conn:
            faltando = dias_sem_observacao(conn, cidade)
        if not faltando:
            continue
        if chamou:
            time.sleep(config.PAUSA_ENTRE_CIDADES_S)
        try:
            pipeline.processar_cidade(cidade["consulta"], faltando[0].isoformat(), faltando[-1].isoformat(),
                                      enviar_alertas=False)
        except api_clima.LimiteExcedido as erro:
            resultado.falhas.append(f"{cidade['nome']}: {erro}")
            break
        except api_clima.ErroAPI as erro:
            resultado.falhas.append(f"{cidade['nome']}: {erro}")
            continue
        chamou = True
        resultado.cidades += 1
        resultado.dias += (faltando[-1] - faltando[0]).days + 1
    return resultado


# --- Métricas ----------------------------------------------------------------------
def pares(conn: sqlite3.Connection, cidade_id: int, desde: str, ate: str) -> list[sqlite3.Row]:
    """Previsão (última versão por dia e antecedência) × observação do mesmo dia."""
    return conn.execute(
        """
        SELECT h.data_alvo, h.antecedencia_dias, h.emitida_em,
               h.tempmax, h.tempmin, h.precip, h.precipprob,
               o.tempmax AS obs_tempmax, o.tempmin AS obs_tempmin, o.precip AS obs_precip,
               o.fonte_tipo AS obs_tipo
        FROM historico_previsoes h
        JOIN observacoes_meteorologicas o ON o.cidade_id = h.cidade_id AND o.data = h.data_alvo
        WHERE h.cidade_id = ? AND h.data_alvo BETWEEN ? AND ? AND h.antecedencia_dias >= 0
          AND (h.fonte_tipo IS NULL OR h.fonte_tipo != 'obs')
          AND h.emitida_em = (
              SELECT MAX(h2.emitida_em) FROM historico_previsoes h2
              WHERE h2.cidade_id = h.cidade_id AND h2.data_alvo = h.data_alvo
                AND h2.antecedencia_dias = h.antecedencia_dias)
        ORDER BY h.antecedencia_dias, h.data_alvo
        """,
        (cidade_id, desde, ate),
    ).fetchall()


def _media(valores: list[float]) -> float | None:
    return sum(valores) / len(valores) if valores else None


def _erro(lista: list[sqlite3.Row], campo: str) -> dict[str, Any]:
    diferencas = [p[campo] - p[f"obs_{campo}"] for p in lista
                  if p[campo] is not None and p[f"obs_{campo}"] is not None]
    return {
        "n": len(diferencas),
        "mae": _media([abs(d) for d in diferencas]),
        "vies": _media(diferencas),
    }


def _brier(lista: list[sqlite3.Row]) -> dict[str, Any]:
    termos = [
        (p["precipprob"] / 100 - (1.0 if p["obs_precip"] >= LIMIAR_CHUVA_MM else 0.0)) ** 2
        for p in lista if p["precipprob"] is not None and p["obs_precip"] is not None
    ]
    return {"n": len(termos), "brier": _media(termos)}


def metricas(conn: sqlite3.Connection, cidade_id: int, desde: str, ate: str) -> dict[str, Any]:
    """Métricas gerais e por antecedência (0 = previsão do próprio dia)."""
    lista = pares(conn, cidade_id, desde, ate)
    por_antecedencia: dict[int, list[sqlite3.Row]] = {}
    for par in lista:
        por_antecedencia.setdefault(par["antecedencia_dias"], []).append(par)
    linhas = [
        {"antecedencia": dias, **{v: _erro(itens, v) for v in VARIAVEIS}, "chuva": _brier(itens),
         "dias": len({p["data_alvo"] for p in itens})}
        for dias, itens in sorted(por_antecedencia.items())
    ]
    return {
        "pares": len(lista),
        "dias_observados": len({p["data_alvo"] for p in lista}),
        "geral": {**{v: _erro(lista, v) for v in VARIAVEIS}, "chuva": _brier(lista)},
        "por_antecedencia": linhas,
        "limiar_chuva_mm": LIMIAR_CHUVA_MM,
    }


def versoes(conn: sqlite3.Connection, cidade_id: int, data_alvo: str) -> list[sqlite3.Row]:
    """Todas as versões guardadas da previsão de um dia, da mais antiga à mais nova."""
    return conn.execute(
        "SELECT * FROM historico_previsoes WHERE cidade_id = ? AND data_alvo = ? ORDER BY emitida_em",
        (cidade_id, data_alvo),
    ).fetchall()


def observacao(conn: sqlite3.Connection, cidade_id: int, data_alvo: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM observacoes_meteorologicas WHERE cidade_id = ? AND data = ?", (cidade_id, data_alvo)
    ).fetchone()


def indicadores(conn: sqlite3.Connection, cidade_id: int) -> dict[str, Any]:
    linha = conn.execute(
        "SELECT COUNT(*) AS versoes, COUNT(DISTINCT data_alvo) AS dias, MIN(emitida_em) AS desde "
        "FROM historico_previsoes WHERE cidade_id = ?", (cidade_id,),
    ).fetchone()
    obs = conn.execute(
        "SELECT COUNT(*) AS dias, MIN(data) AS desde, MAX(data) AS ate FROM observacoes_meteorologicas "
        "WHERE cidade_id = ?", (cidade_id,),
    ).fetchone()
    return {"versoes": linha["versoes"], "dias_previstos": linha["dias"], "historico_desde": linha["desde"],
            "dias_observados": obs["dias"], "observacoes_desde": obs["desde"], "observacoes_ate": obs["ate"]}
