"""Apoio comum às telas: conta atual, permissões, menu e marcações de rota."""

from __future__ import annotations

import json
from functools import wraps
from typing import Any, Callable

from flask import abort, g, request

from contas import Conta

# Módulos da navegação: (endpoint, rótulo, ícone, permissão exigida ou None).
MENU: tuple[tuple[str, str, str, str | None], ...] = (
    ("painel.inicio", "Painel", "painel", None),
    ("painel.previsao", "Previsão", "nuvem", "consultar_previsao"),
    ("locais.lista", "Localidades", "local", None),
    ("locais.mapa", "Mapa", "mapa", None),
    ("ev.lista", "Eventos", "calendario", None),
    ("painel.riscos", "Central de riscos", "risco", None),
    ("painel.avisos", "Avisos oficiais", "alerta", None),
    ("notif.central", "Notificações", "sino", "notificacoes_proprias"),
    ("historico.inicio", "Histórico e precisão", "grafico", "historico"),
    ("historico.relatorios_tela", "Relatórios", "documento", "relatorios"),
    ("notif.preferencias_tela", "Preferências", "ajustes", "preferencias"),
    ("admin.inicio", "Administração", "escudo", "contas"),
    ("painel.sobre", "Sobre", "info", None),
)


def publica(funcao: Callable) -> Callable:
    """Rota aberta sem login (login, links de e-mail, saúde resumida)."""
    funcao._publica = True  # type: ignore[attr-defined]
    return funcao


def sem_csrf(funcao: Callable) -> Callable:
    """POST autorizado pelo token do link (como o cancelamento em um clique)."""
    funcao._sem_csrf = True  # type: ignore[attr-defined]
    return funcao


def conta() -> Conta:
    return g.conta


def exigir(permissao: str) -> Callable:
    def decorador(funcao: Callable) -> Callable:
        @wraps(funcao)
        def envolvida(*args: Any, **kwargs: Any) -> Any:
            if g.get("conta") is None or not g.conta.pode(permissao):
                abort(403)
            return funcao(*args, **kwargs)

        return envolvida

    return decorador


def ip() -> str:
    return request.remote_addr or "desconhecido"


def dados_json(valor: Any) -> str:
    """JSON para <script type="application/json">: '<' escapado para não fechar a tag."""
    return json.dumps(valor, ensure_ascii=False, default=str).replace("<", "\\u003c")


def inteiro(valor: Any) -> int | None:
    try:
        return int(valor)
    except (TypeError, ValueError):
        return None
