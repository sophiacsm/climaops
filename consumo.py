"""Controle de consumo da API: contagem diária, pausa após HTTP 429 e teto opcional.

Nada aqui tenta contornar os limites do fornecedor: ao contrário, depois de um 429
o sistema para de chamar a API por PAUSA_APOS_LIMITE_MIN minutos.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from datetime import date, datetime
from typing import Any

import api_clima
import banco
import config
import execucoes

log = logging.getLogger("climaops.consumo")

CHAVE_BLOQUEIO = "api_bloqueada_ate"  # epoch em segundos
_CAMPOS = ("requisicoes", "downloads_ok", "falhas", "limites_429", "usos_cache", "query_cost")


class ConsumoSuspenso(api_clima.LimiteExcedido):
    """Chamada recusada localmente: pausa após 429 ou teto diário atingido."""


# --- Estado ----------------------------------------------------------------
def ler_estado(conn: sqlite3.Connection, chave: str) -> str | None:
    linha = conn.execute("SELECT valor FROM estado_sistema WHERE chave = ?", (chave,)).fetchone()
    return linha["valor"] if linha else None


def gravar_estado(conn: sqlite3.Connection, chave: str, valor: str | None) -> None:
    conn.execute(
        "INSERT INTO estado_sistema (chave, valor, atualizado_em) VALUES (?, ?, ?) "
        "ON CONFLICT (chave) DO UPDATE SET valor = excluded.valor, "
        "atualizado_em = excluded.atualizado_em",
        (chave, valor, banco.agora_utc()),
    )


def _somar(**incrementos: float) -> None:
    """Soma no uso do dia. Uma falha aqui não pode derrubar a consulta."""
    colunas = [c for c in _CAMPOS if incrementos.get(c)]
    if not colunas:
        return
    valores = [incrementos[c] for c in colunas]
    try:
        with banco.abrir() as conn:
            conn.execute(
                f"INSERT INTO uso_api (dia, {', '.join(colunas)}) "
                f"VALUES (?, {', '.join('?' for _ in colunas)}) "
                f"ON CONFLICT (dia) DO UPDATE SET "
                f"{', '.join(f'{c} = {c} + excluded.{c}' for c in colunas)}",
                (date.today().isoformat(), *valores),
            )
    except sqlite3.Error:
        log.exception("Não foi possível registrar o uso da API")


# --- Verificação -----------------------------------------------------------
def bloqueada_ate() -> float | None:
    """Epoch até quando as chamadas estão suspensas após um 429, se estiverem."""
    with banco.abrir() as conn:
        valor = ler_estado(conn, CHAVE_BLOQUEIO)
    try:
        momento = float(valor) if valor else None
    except ValueError:
        return None
    return momento if momento and momento > time.time() else None


def requisicoes_hoje() -> int:
    with banco.abrir() as conn:
        linha = conn.execute(
            "SELECT requisicoes FROM uso_api WHERE dia = ?", (date.today().isoformat(),)
        ).fetchone()
    return int(linha["requisicoes"]) if linha else 0


def verificar() -> None:
    """Levanta ConsumoSuspenso se não é hora de chamar a API."""
    ate = bloqueada_ate()
    if ate:
        hora = datetime.fromtimestamp(ate).strftime("%H:%M")
        raise ConsumoSuspenso(
            "A API devolveu HTTP 429 (limite de uso) há pouco. Para não prolongar o "
            f"bloqueio, novas chamadas ficam suspensas até {hora}."
        )
    teto = config.LIMITE_DIARIO_API
    if teto and requisicoes_hoje() >= teto:
        raise ConsumoSuspenso(
            f"O teto diário de {teto} requisições à API (LIMITE_DIARIO_API) foi atingido. "
            "As consultas voltam amanhã ou usam o JSON em cache."
        )


def suspender(minutos: float | None = None) -> None:
    pausa = config.PAUSA_APOS_LIMITE_MIN if minutos is None else minutos
    try:
        with banco.abrir() as conn:
            gravar_estado(conn, CHAVE_BLOQUEIO, str(time.time() + pausa * 60))
    except sqlite3.Error:
        log.exception("Não foi possível registrar a suspensão das chamadas")
    log.warning("Chamadas à API suspensas por %s min após HTTP 429", pausa)


# --- Download controlado ---------------------------------------------------
def baixar(cidade: str, inicio: Any = None, fim: Any = None) -> dict[str, Any]:
    """Baixa pela API respeitando a pausa e o teto, e registra o consumo."""
    verificar()
    metricas = api_clima.MetricasRequisicao()
    try:
        dados = api_clima.baixar_previsao(cidade, inicio, fim, metricas=metricas)
    except api_clima.ErroAPI as erro:
        limite = isinstance(erro, api_clima.LimiteExcedido)
        _somar(requisicoes=metricas.tentativas, falhas=1, limites_429=int(limite))
        execucoes.contar(requisicoes_api=metricas.tentativas)
        log.warning("Falha na API (%s) após %s tentativa(s)", type(erro).__name__, metricas.tentativas)
        if limite:
            suspender()
        raise
    custo = dados.get("queryCost")
    _somar(
        requisicoes=metricas.tentativas,
        downloads_ok=1,
        query_cost=custo if isinstance(custo, (int, float)) and not isinstance(custo, bool) else 0,
    )
    execucoes.contar(requisicoes_api=metricas.tentativas)
    log.info("Download da API concluído em %s tentativa(s)", metricas.tentativas)
    return dados


def registrar_cache() -> None:
    _somar(usos_cache=1)
    execucoes.contar(usos_cache=1)


def resumo(dias: int = 7) -> list[sqlite3.Row]:
    with banco.abrir() as conn:
        return conn.execute(
            "SELECT * FROM uso_api ORDER BY dia DESC LIMIT ?", (dias,)
        ).fetchall()
