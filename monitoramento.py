"""Monitoramento automático dos eventos.

Para cada evento ativo:
- se já terminou, o monitoramento é encerrado e o histórico fica guardado;
- se a previsão disponível ainda não alcança o início, ele fica aguardando dados,
  sem nenhuma estimativa inventada;
- senão, o risco é classificado com a previsão hora a hora do horário do evento.

Só as mudanças de classificação são gravadas em riscos_eventos e notificadas.
Nada aqui chama a API: os dados vêm do banco, atualizado pelo pipeline.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable

import banco
import config
import eventos
import localidades
import risco

log = logging.getLogger("climaops.monitoramento")


@dataclass
class Resultado:
    evento_id: int
    monitoramento: str
    avaliacao: risco.Avaliacao | None = None
    nivel_anterior: str | None = None
    mudou: bool = False


def regras(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute("SELECT * FROM regras_risco")]


def catalogo_recomendacoes(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute("SELECT * FROM recomendacoes WHERE ativa = 1")]


def avisos_da_cidade(conn: sqlite3.Connection, cidade_id: int) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute("SELECT * FROM avisos_oficiais WHERE cidade_id = ?", (cidade_id,))]


def _coletado(texto: str | None) -> datetime | None:
    if not texto:
        return None
    try:
        momento = datetime.fromisoformat(texto)
    except ValueError:
        return None
    return momento.replace(tzinfo=None) if momento.tzinfo is None else momento.astimezone().replace(tzinfo=None)


def avaliar_evento(
    conn: sqlite3.Connection, evento: sqlite3.Row, agora: datetime | None = None
) -> Resultado:
    """Classifica um evento e grava o resultado se ele mudou."""
    agora_cidade = localidades.agora_local(evento["fuso"], agora)
    inicio, fim = datetime.fromisoformat(evento["inicio"]), datetime.fromisoformat(evento["fim"])
    resultado = Resultado(evento["id"], evento["monitoramento"], nivel_anterior=evento["risco_nivel"])

    if evento["status"] in ("cancelado", "concluido"):
        return _definir_estado(conn, evento, resultado, "suspenso")
    if fim <= agora_cidade:
        return _definir_estado(conn, evento, resultado, "encerrado")

    ultima = conn.execute(
        "SELECT MAX(data_hora) FROM previsoes_horarias WHERE cidade_id = ?", (evento["cidade_id"],)
    ).fetchone()[0]
    if ultima is None or datetime.fromisoformat(ultima) < inicio.replace(minute=0):
        return _definir_estado(conn, evento, resultado, "aguardando_dados")

    horas = [dict(h) for h in localidades.horas(
        conn, evento["cidade_id"], inicio.replace(minute=0).isoformat(), fim.isoformat()
    )]
    # Horas que já passaram não entram: o risco é sobre o que ainda vai acontecer.
    limite_passado = agora_cidade.replace(minute=0, second=0, microsecond=0)
    inicio_efetivo = max(inicio, limite_passado)
    coletado = max((_coletado(h["coletado_em"]) for h in horas if h.get("coletado_em")), default=None)
    avaliacao = risco.avaliar(
        horas, inicio_efetivo, fim, evento["categoria"], evento["ambiente"], regras(conn),
        avisos_da_cidade(conn, evento["cidade_id"]), coletado, datetime.now(),
        config.DADOS_DESATUALIZADOS_HORAS,
    )
    avaliacao.recomendacoes = risco.recomendacoes(avaliacao, catalogo_recomendacoes(conn), evento["ambiente"])
    resultado.avaliacao = avaliacao
    resultado.monitoramento = "monitorando"

    anterior = eventos.detalhes_risco(evento)
    assinatura_anterior = sorted(tuple(x) for x in (anterior or {}).get("assinatura", []))
    nova = [tuple(x) for x in avaliacao.assinatura()]
    resultado.mudou = evento["risco_nivel"] != avaliacao.nivel or assinatura_anterior != nova
    detalhes = {**avaliacao.como_dict(), "assinatura": nova}
    agora_txt = banco.agora_utc()
    conn.execute(
        "UPDATE eventos SET monitoramento = 'monitorando', risco_nivel = ?, risco_detalhes = ?, "
        "risco_avaliado_em = ? WHERE id = ?",
        (avaliacao.nivel, json.dumps(detalhes, ensure_ascii=False), agora_txt, evento["id"]),
    )
    if resultado.mudou:
        conn.execute(
            "INSERT INTO riscos_eventos (evento_id, avaliado_em, nivel, nivel_anterior, fatores, "
            "hora_pico, dados_coletados_em, cobertura) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (evento["id"], agora_txt, avaliacao.nivel, evento["risco_nivel"],
             json.dumps(detalhes["fatores"], ensure_ascii=False), avaliacao.hora_pico,
             avaliacao.dados_coletados_em, round(avaliacao.cobertura, 3)),
        )
    return resultado


def _definir_estado(
    conn: sqlite3.Connection, evento: sqlite3.Row, resultado: Resultado, estado: str
) -> Resultado:
    resultado.monitoramento = estado
    if evento["monitoramento"] != estado:
        conn.execute("UPDATE eventos SET monitoramento = ? WHERE id = ?", (estado, evento["id"]))
    return resultado


def eventos_ativos(conn: sqlite3.Connection, cidade_id: int | None = None) -> list[sqlite3.Row]:
    sql = (
        f"{eventos._BASE} WHERE e.monitoramento != 'encerrado' "
        "AND e.status NOT IN ('cancelado', 'concluido')"
    )
    parametros: list[Any] = []
    if cidade_id is not None:
        sql += " AND l.cidade_id = ?"
        parametros.append(cidade_id)
    return conn.execute(sql + " ORDER BY e.inicio", parametros).fetchall()


def monitorar(
    conn: sqlite3.Connection,
    cidade_id: int | None = None,
    agora: datetime | None = None,
    ao_mudar: Callable[[sqlite3.Connection, sqlite3.Row, Resultado], None] | None = None,
) -> list[Resultado]:
    """Avalia os eventos ativos (de uma cidade ou de todas) e chama `ao_mudar` nas mudanças."""
    resultados = []
    for evento in eventos_ativos(conn, cidade_id):
        try:
            resultado = avaliar_evento(conn, evento, agora)
        except (ValueError, sqlite3.Error):
            log.exception("Falha ao avaliar o evento %s", evento["id"])
            continue
        resultados.append(resultado)
        if resultado.mudou and ao_mudar:
            ao_mudar(conn, evento, resultado)
    return resultados


def cidades_prioritarias(conn: sqlite3.Connection, agora: datetime | None = None) -> list[sqlite3.Row]:
    """Cidades a atualizar no --todas, as de eventos mais próximos primeiro.

    Entram as cidades com assinantes confirmados (alertas por cidade), com
    localidades ativas ou com eventos ativos.
    """
    momento = (agora or datetime.now()).isoformat(timespec="minutes")
    return conn.execute(
        """
        SELECT c.*, (
            SELECT MIN(e.inicio) FROM eventos e JOIN localidades_monitoradas l ON l.id = e.localidade_id
            WHERE l.cidade_id = c.id AND e.fim >= ? AND e.status NOT IN ('cancelado', 'concluido')
        ) AS proximo_evento
        FROM cidades c
        WHERE c.id IN (SELECT cidade_id FROM usuarios WHERE confirmado_em IS NOT NULL)
           OR c.id IN (SELECT cidade_id FROM localidades_monitoradas WHERE ativa = 1)
        ORDER BY proximo_evento IS NULL, proximo_evento, c.nome
        """,
        (momento,),
    ).fetchall()
