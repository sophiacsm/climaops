"""Travas entre processos, guardadas no próprio SQLite.

Impedem que duas rotinas façam o mesmo trabalho ao mesmo tempo, por exemplo o
agendamento e o clique de confirmação no site enviando o mesmo alerta. Cada trava
tem prazo: se o processo morrer sem liberá-la, ela expira sozinha.
"""

from __future__ import annotations

import os
import secrets
import socket
import sqlite3
import time
from contextlib import contextmanager
from typing import Iterator

import banco

LOTE = "lote"  # main.py --todas
NOTIFICACOES = "notificacoes"  # avaliação e envio de alertas


class TravaOcupada(Exception):
    """Outra rotina está com a trava."""


def _novo_dono() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{secrets.token_hex(4)}"


def _tentar(conn: sqlite3.Connection, nome: str, dono: str, prazo_s: float) -> bool:
    agora = time.time()
    conn.isolation_level = None
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("DELETE FROM travas WHERE nome = ? AND expira_em < ?", (nome, agora))
        conn.execute(
            "INSERT INTO travas (nome, dono, adquirida_em, expira_em) VALUES (?, ?, ?, ?)",
            (nome, dono, agora, agora + prazo_s),
        )
    except sqlite3.IntegrityError:
        conn.execute("ROLLBACK")
        return False
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")
    return True


def adquirir(nome: str, prazo_s: float = 600, espera_s: float = 0) -> str:
    """Pega a trava e devolve o identificador do dono. Levanta TravaOcupada.

    Com `espera_s`, tenta de novo a cada meio segundo até esse limite.
    """
    dono = _novo_dono()
    limite = time.monotonic() + espera_s
    conn = banco.conectar()
    try:
        while True:
            if _tentar(conn, nome, dono, prazo_s):
                return dono
            if time.monotonic() >= limite:
                raise TravaOcupada(f'A rotina "{nome}" já está em execução em outro processo.')
            time.sleep(0.5)
    finally:
        conn.close()


def renovar(nome: str, dono: str, prazo_s: float = 600) -> bool:
    """Estende o prazo. Devolve False se a trava expirou e foi tomada por outro."""
    with banco.abrir() as conn:
        cursor = conn.execute(
            "UPDATE travas SET expira_em = ? WHERE nome = ? AND dono = ?",
            (time.time() + prazo_s, nome, dono),
        )
        return cursor.rowcount > 0


def liberar(nome: str, dono: str) -> None:
    with banco.abrir() as conn:
        conn.execute("DELETE FROM travas WHERE nome = ? AND dono = ?", (nome, dono))


@contextmanager
def trava(nome: str, prazo_s: float = 600, espera_s: float = 0) -> Iterator[str]:
    dono = adquirir(nome, prazo_s, espera_s)
    try:
        yield dono
    finally:
        liberar(nome, dono)


def ativas() -> list[sqlite3.Row]:
    with banco.abrir() as conn:
        return conn.execute(
            "SELECT * FROM travas WHERE expira_em >= ? ORDER BY nome", (time.time(),)
        ).fetchall()
