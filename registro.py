"""Logs estruturados (uma linha JSON por evento), com rotação e sem dados sensíveis.

Cada linha traz o identificador da execução em andamento, quando houver. E-mails,
tokens dos links e a chave da API são mascarados antes de gravar.
"""

from __future__ import annotations

import json
import logging
import logging.handlers
import re
import traceback
from contextvars import ContextVar
from datetime import datetime, timezone

import config

RAIZ_LOG = "climaops"
execucao_atual: ContextVar[str | None] = ContextVar("execucao_atual", default=None)

# Sem configurar(), os logs não vão para lugar nenhum (nem para o stderr).
logging.getLogger(RAIZ_LOG).addHandler(logging.NullHandler())

_SUBSTITUICOES = (
    # Tokens dos links de confirmação e descadastro.
    (re.compile(r"/(confirmar|descadastrar)/[A-Za-z0-9_\-]+"), r"/\1/***"),
    # Chave da API em URLs.
    (re.compile(r"(?i)\b(key|senha|password|token)=([^&\s\"']+)"), r"\1=***"),
    # E-mails: mantém a primeira letra e o domínio.
    (re.compile(r"\b([A-Za-z0-9])[A-Za-z0-9._%+'\-]*@([A-Za-z0-9.\-]+\.[A-Za-z]{2,})\b"), r"\1***@\2"),
)


def sanitizar(texto: object) -> str:
    """Remove dados sensíveis de um texto livre antes de registrá-lo."""
    resultado = str(texto)
    for padrao, troca in _SUBSTITUICOES:
        resultado = padrao.sub(troca, resultado)
    for segredo in (config.VC_API_KEY, config.SMTP_SENHA, config.ADMIN_SENHA):
        if segredo:
            resultado = resultado.replace(segredo, "***")
    return resultado


class FormatoJSON(logging.Formatter):
    def format(self, registro: logging.LogRecord) -> str:
        evento = {
            "ts": datetime.fromtimestamp(registro.created, timezone.utc).isoformat(timespec="milliseconds"),
            "nivel": registro.levelname,
            "origem": registro.name,
            "execucao": getattr(registro, "execucao", None) or execucao_atual.get(),
            "mensagem": sanitizar(registro.getMessage()),
        }
        if registro.exc_info:
            tipo, valor, _ = registro.exc_info
            # Só o tipo, a mensagem e os locais do erro; nunca as variáveis.
            pilha = traceback.format_exception(tipo, valor, registro.exc_info[2], limit=8)
            evento["erro"] = sanitizar("".join(pilha))
        return json.dumps(evento, ensure_ascii=False)


class _ArquivoRotativo(logging.handlers.RotatingFileHandler):
    """No Windows, outro processo com o arquivo aberto impede a rotação: segue gravando."""

    def doRollover(self) -> None:  # noqa: N802 (nome da biblioteca padrão)
        try:
            super().doRollover()
        except PermissionError:
            if self.stream is None:
                self.stream = self._open()


_instalados: list[logging.Handler] = []


def configurar(componente: str) -> None:
    """Grava os logs em DIR_LOGS/<componente>.log. Pode ser chamada de novo sem duplicar."""
    encerrar()
    config.DIR_LOGS.mkdir(parents=True, exist_ok=True)
    manipulador = _ArquivoRotativo(
        config.DIR_LOGS / f"{componente}.log",
        maxBytes=config.LOG_TAMANHO_MAXIMO,
        backupCount=config.LOG_ARQUIVOS_MANTIDOS,
        encoding="utf-8",
        delay=True,
    )
    manipulador.setFormatter(FormatoJSON())
    raiz = logging.getLogger(RAIZ_LOG)
    raiz.setLevel(logging.INFO)
    raiz.addHandler(manipulador)
    _instalados.append(manipulador)


def encerrar() -> None:
    """Fecha os arquivos de log abertos por configurar()."""
    raiz = logging.getLogger(RAIZ_LOG)
    while _instalados:
        manipulador = _instalados.pop()
        raiz.removeHandler(manipulador)
        manipulador.close()
