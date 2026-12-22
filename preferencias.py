"""Perfis de uso, preferências individuais e configurações gerais.

As preferências efetivas de uma conta são as do perfil escolhido, com as escolhas
pessoais por cima. Tudo é editado pela interface, sem mexer em arquivos.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, time, timedelta
from typing import Any

import banco

CANAIS = {"app": "Central do ClimaOps", "email": "E-mail", "telegram": "Telegram", "webhook": "Webhook"}
NIVEIS = ("moderado", "alto", "critico")
REGEX_HORA = re.compile(r"([01]\d|2[0-3]):[0-5]\d")

# Configurações editáveis pelo administrador, com o valor padrão.
CONFIGURACOES = {
    "instituicao_nome": ("Nome da instituição exibido nas telas e e-mails", ""),
    "notificacoes_max_tentativas": ("Tentativas de envio antes de marcar falha", "5"),
    "boletim_horario_padrao": ("Horário padrão do boletim diário (HH:MM)", "07:00"),
}


class ErroPreferencias(ValueError):
    """Dado inválido; a mensagem é para o usuário."""


# --- Perfis ----------------------------------------------------------------
def perfis(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [
        {**dict(linha), "config": json.loads(linha["config"])}
        for linha in conn.execute("SELECT * FROM perfis ORDER BY nome")
    ]


def perfil(conn: sqlite3.Connection, codigo: str) -> dict[str, Any]:
    linha = conn.execute("SELECT * FROM perfis WHERE codigo = ?", (codigo,)).fetchone()
    if linha is None:
        linha = conn.execute("SELECT * FROM perfis WHERE codigo = 'pessoal'").fetchone()
    return {**dict(linha), "config": json.loads(linha["config"])}


# --- Preferências ------------------------------------------------------------
def pessoais(conn: sqlite3.Connection, conta_id: int) -> dict[str, Any]:
    linha = conn.execute(
        "SELECT dados FROM preferencias_usuarios WHERE conta_id = ?", (conta_id,)
    ).fetchone()
    try:
        return json.loads(linha["dados"]) if linha else {}
    except ValueError:
        return {}


def efetivas(conn: sqlite3.Connection, conta: Any) -> dict[str, Any]:
    """Perfil + escolhas pessoais. `conta` precisa ter id e perfil_uso."""
    base = dict(perfil(conn, conta.perfil_uso)["config"])
    pessoal = pessoais(conn, conta.id)
    base.update({k: v for k, v in pessoal.items() if v is not None})
    base.setdefault("boletim", {"ativo": False, "horario": base.get("horario_boletim", "07:00"), "localidades": []})
    return base


def validar(dados: dict[str, Any], tipos_validos: tuple[str, ...], fatores_validos: tuple[str, ...]) -> dict[str, Any]:
    nivel = dados.get("nivel_minimo") or "alto"
    if nivel not in NIVEIS:
        raise ErroPreferencias("Nível mínimo inválido.")
    canais = [c for c in dados.get("canais", []) if c in CANAIS]
    if "app" not in canais:
        canais.insert(0, "app")  # a central sempre registra
    tipos = [t for t in dados.get("tipos", []) if t in tipos_validos]
    fatores = [f for f in dados.get("fatores", []) if f in fatores_validos]
    horario = str(dados.get("boletim_horario") or "07:00").strip()
    if not REGEX_HORA.fullmatch(horario):
        raise ErroPreferencias("Horário do boletim inválido (use HH:MM).")
    silencio = None
    inicio, fim = str(dados.get("silencio_inicio") or "").strip(), str(dados.get("silencio_fim") or "").strip()
    if inicio or fim:
        if not (REGEX_HORA.fullmatch(inicio) and REGEX_HORA.fullmatch(fim)) or inicio == fim:
            raise ErroPreferencias("Informe início e fim diferentes para o período de silêncio (HH:MM).")
        silencio = {"inicio": inicio, "fim": fim}
    chat = str(dados.get("telegram_chat_id") or "").strip()
    if chat and not re.fullmatch(r"-?\d{1,20}", chat):
        raise ErroPreferencias("O identificador do chat do Telegram deve ser numérico.")
    try:
        localidades_boletim = [int(i) for i in dados.get("boletim_localidades", [])]
    except ValueError as exc:
        raise ErroPreferencias("Localidade inválida no boletim.") from exc
    return {
        "nivel_minimo": nivel,
        "canais": canais,
        "tipos": tipos,
        "fatores": fatores,
        "silencio": silencio,
        "telegram_chat_id": chat or None,
        "boletim": {"ativo": bool(dados.get("boletim_ativo")), "horario": horario,
                    "localidades": localidades_boletim},
    }


def salvar(conn: sqlite3.Connection, conta_id: int, dados: dict[str, Any]) -> None:
    conn.execute(
        "INSERT INTO preferencias_usuarios (conta_id, dados, atualizado_em) VALUES (?, ?, ?) "
        "ON CONFLICT (conta_id) DO UPDATE SET dados = excluded.dados, atualizado_em = excluded.atualizado_em",
        (conta_id, json.dumps(dados, ensure_ascii=False), banco.agora_utc()),
    )


def fim_do_silencio(prefs: dict[str, Any], agora_local: datetime) -> datetime | None:
    """Se agora está no período de silêncio, devolve quando ele termina (hora local)."""
    silencio = prefs.get("silencio")
    if not silencio:
        return None
    inicio = time.fromisoformat(silencio["inicio"])
    fim = time.fromisoformat(silencio["fim"])
    atual = agora_local.time()
    if inicio < fim:
        dentro = inicio <= atual < fim
        termino = datetime.combine(agora_local.date(), fim)
    else:  # atravessa a meia-noite, como 22:00 às 07:00
        dentro = atual >= inicio or atual < fim
        dia = agora_local.date() + (timedelta(days=1) if atual >= inicio else timedelta())
        termino = datetime.combine(dia, fim)
    return termino if dentro else None


# --- Configurações gerais ----------------------------------------------------
def configuracao(conn: sqlite3.Connection, chave: str) -> str:
    linha = conn.execute("SELECT valor FROM configuracoes WHERE chave = ?", (chave,)).fetchone()
    if linha is not None and linha["valor"] is not None:
        return linha["valor"]
    return CONFIGURACOES[chave][1]


def definir_configuracao(conn: sqlite3.Connection, chave: str, valor: str, conta_id: int | None) -> None:
    if chave not in CONFIGURACOES:
        raise ErroPreferencias("Configuração desconhecida.")
    valor = (valor or "").strip()
    if chave == "notificacoes_max_tentativas" and not (valor.isdigit() and 1 <= int(valor) <= 20):
        raise ErroPreferencias("Use um número de tentativas entre 1 e 20.")
    if chave == "boletim_horario_padrao" and not REGEX_HORA.fullmatch(valor):
        raise ErroPreferencias("Use o formato HH:MM.")
    if len(valor) > 200:
        raise ErroPreferencias("Valor longo demais.")
    conn.execute(
        "INSERT INTO configuracoes (chave, valor, atualizado_em, atualizado_por) VALUES (?, ?, ?, ?) "
        "ON CONFLICT (chave) DO UPDATE SET valor = excluded.valor, atualizado_em = excluded.atualizado_em, "
        "atualizado_por = excluded.atualizado_por",
        (chave, valor, banco.agora_utc(), conta_id),
    )
