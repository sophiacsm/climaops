"""Registro das execuções (linha de comando e agendamento) na tabela execucoes."""

from __future__ import annotations

import logging
import secrets
import sqlite3
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Iterator

import banco
import config
import registro

log = logging.getLogger("climaops.execucoes")

STATUS_FINAIS = ("sucesso", "parcial", "falha", "ignorada")
_CONTADORES = (
    "cidades_ok", "cidades_falha", "requisicoes_api", "usos_cache", "emails", "falhas_email",
)


@dataclass
class Execucao:
    uid: str
    comando: str
    cidades_ok: int = 0
    cidades_falha: int = 0
    requisicoes_api: int = 0
    usos_cache: int = 0
    emails: int = 0
    falhas_email: int = 0
    detalhes: list[str] = field(default_factory=list)
    status: str | None = None  # definido por quem executa; senão, decidido no fim


_atual: ContextVar[Execucao | None] = ContextVar("execucao", default=None)


def atual() -> Execucao | None:
    return _atual.get()


def contar(**incrementos: int) -> None:
    """Soma contadores na execução em andamento, se houver uma."""
    execucao = _atual.get()
    if execucao is None:
        return
    for nome, valor in incrementos.items():
        if nome not in _CONTADORES:
            raise ValueError(f"Contador desconhecido: {nome}")
        setattr(execucao, nome, getattr(execucao, nome) + valor)


def anotar(texto: str) -> None:
    execucao = _atual.get()
    if execucao is not None:
        execucao.detalhes.append(registro.sanitizar(texto)[:300])


def _status_final(execucao: Execucao) -> str:
    if execucao.status:
        return execucao.status
    houve_falha = execucao.cidades_falha or execucao.falhas_email
    if not houve_falha:
        return "sucesso"
    return "parcial" if execucao.cidades_ok else "falha"


def _gravar_inicio(execucao: Execucao) -> None:
    try:
        with banco.abrir() as conn:
            conn.execute(
                "INSERT INTO execucoes (uid, comando, status, iniciada_em, versao_app) "
                "VALUES (?, ?, 'em_andamento', ?, ?)",
                (execucao.uid, execucao.comando, banco.agora_utc(), config.VERSAO),
            )
    except sqlite3.Error:
        log.exception("Não foi possível registrar o início da execução")


def _gravar_fim(execucao: Execucao) -> None:
    valores = {nome: getattr(execucao, nome) for nome in _CONTADORES}
    detalhes = "\n".join(execucao.detalhes)[:4000] or None
    try:
        with banco.abrir() as conn:
            conn.execute(
                f"UPDATE execucoes SET status = ?, finalizada_em = ?, detalhes = ?, "
                f"{', '.join(f'{n} = ?' for n in valores)} WHERE uid = ?",
                (execucao.status, banco.agora_utc(), detalhes, *valores.values(), execucao.uid),
            )
    except sqlite3.Error:
        log.exception("Não foi possível registrar o fim da execução")


@contextmanager
def registrar(comando: str) -> Iterator[Execucao]:
    """Registra a execução do início ao fim, com status e contadores."""
    execucao = Execucao(uid=secrets.token_hex(6), comando=comando)
    token = _atual.set(execucao)
    token_log = registro.execucao_atual.set(execucao.uid)
    _gravar_inicio(execucao)
    log.info("Execução iniciada: %s", comando)
    try:
        yield execucao
    except BaseException as erro:
        execucao.status = "falha"
        anotar(f"{type(erro).__name__}: {erro}")
        raise
    finally:
        execucao.status = _status_final(execucao)
        _gravar_fim(execucao)
        log.info("Execução finalizada: %s (%s)", comando, execucao.status)
        registro.execucao_atual.reset(token_log)
        _atual.reset(token)


def ultimas(limite: int = 20) -> list[sqlite3.Row]:
    with banco.abrir() as conn:
        return conn.execute(
            "SELECT * FROM execucoes ORDER BY iniciada_em DESC, id DESC LIMIT ?", (limite,)
        ).fetchall()


def ultima(comando: str | None = None, status: str | None = None) -> sqlite3.Row | None:
    sql = "SELECT * FROM execucoes WHERE status != 'em_andamento'"
    parametros: list[str] = []
    if comando:
        sql += " AND comando = ?"
        parametros.append(comando)
    if status:
        sql += " AND status = ?"
        parametros.append(status)
    with banco.abrir() as conn:
        return conn.execute(sql + " ORDER BY iniciada_em DESC, id DESC LIMIT 1", parametros).fetchone()
