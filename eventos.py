"""Eventos e atividades monitorados: cadastro, responsáveis, permissões e histórico."""

from __future__ import annotations

import json
import re
import secrets
import sqlite3
from datetime import datetime
from typing import Any

import banco
import localidades
from contas import Conta

CATEGORIAS = {
    "escolar": "Evento escolar",
    "formatura": "Formatura",
    "festa": "Festa",
    "esportivo": "Atividade esportiva",
    "excursao": "Excursão",
    "viagem": "Viagem",
    "ar_livre": "Atividade ao ar livre",
    "manutencao": "Serviço de manutenção",
    "logistica": "Entregas e logística",
    "corporativo": "Evento corporativo",
    "outros": "Outros",
}
AMBIENTES = {"interno": "Interno", "externo": "Externo", "parcial": "Parcialmente coberto"}
STATUS = {
    "planejado": "Planejado", "confirmado": "Confirmado", "adiado": "Adiado",
    "cancelado": "Cancelado", "concluido": "Concluído",
}
MONITORAMENTO = {
    "aguardando_dados": "Aguardando previsão",
    "monitorando": "Monitorando",
    "encerrado": "Encerrado",
    "suspenso": "Sem monitoramento",
}
NIVEIS_NOTIFICACAO = ("moderado", "alto", "critico")
MAX_RESPONSAVEIS = 10
MAX_TEXTO_LONGO = 2000


class ErroEvento(ValueError):
    """Dado inválido; a mensagem é para o usuário."""


# --- Validação -------------------------------------------------------------
def _texto(valor: Any, rotulo: str, maximo: int, obrigatorio: bool = False) -> str | None:
    texto = str(valor or "").strip()
    if not texto:
        if obrigatorio:
            raise ErroEvento(f"Informe {rotulo}.")
        return None
    if len(texto) > maximo:
        raise ErroEvento(f"{rotulo.capitalize()} deve ter até {maximo} caracteres.")
    if "\x00" in texto:
        raise ErroEvento(f"{rotulo.capitalize()} contém caracteres inválidos.")
    return texto


def _data_hora(data: Any, hora: Any, rotulo: str) -> datetime:
    try:
        return datetime.fromisoformat(f"{str(data).strip()}T{str(hora or '00:00').strip()}")
    except ValueError as exc:
        raise ErroEvento(f"Data ou horário de {rotulo} inválido.") from exc


def _emails(texto: Any) -> list[str]:
    from pipeline import REGEX_EMAIL

    lista = [e.strip().lower() for e in re.split(r"[,;\s]+", str(texto or "")) if e.strip()]
    unicos = list(dict.fromkeys(lista))
    invalidos = [e for e in unicos if len(e) > 254 or not REGEX_EMAIL.fullmatch(e)]
    if invalidos:
        raise ErroEvento(f"E-mail inválido: {invalidos[0]}")
    if len(unicos) > MAX_RESPONSAVEIS:
        raise ErroEvento(f"Informe até {MAX_RESPONSAVEIS} e-mails de responsáveis.")
    return unicos


def validar(dados: dict[str, Any]) -> dict[str, Any]:
    categoria = str(dados.get("categoria") or "")
    if categoria not in CATEGORIAS:
        raise ErroEvento("Escolha uma categoria.")
    ambiente = str(dados.get("ambiente") or "")
    if ambiente not in AMBIENTES:
        raise ErroEvento("Escolha o tipo de ambiente.")
    status = str(dados.get("status") or "planejado")
    if status not in STATUS:
        raise ErroEvento("Status inválido.")
    inicio = _data_hora(dados.get("data_inicio"), dados.get("hora_inicio"), "início")
    fim = _data_hora(dados.get("data_fim") or dados.get("data_inicio"), dados.get("hora_fim"), "término")
    if fim <= inicio:
        raise ErroEvento("O término precisa ser depois do início.")
    participantes = str(dados.get("participantes") or "").strip()
    if participantes:
        if not participantes.isdigit() or int(participantes) > 10_000_000:
            raise ErroEvento("Informe a quantidade de participantes como um número inteiro.")
    nivel = str(dados.get("nivel_minimo") or "alto")
    if nivel not in NIVEIS_NOTIFICACAO:
        raise ErroEvento("Nível de notificação inválido.")
    try:
        localidade_id = int(dados.get("localidade_id") or 0)
    except ValueError as exc:
        raise ErroEvento("Escolha uma localidade.") from exc
    return {
        "nome": _texto(dados.get("nome"), "o nome do evento", 120, obrigatorio=True),
        "descricao": _texto(dados.get("descricao"), "a descrição", MAX_TEXTO_LONGO),
        "categoria": categoria,
        "localidade_id": localidade_id,
        "endereco": _texto(dados.get("endereco"), "o endereço", 200),
        "inicio": inicio.isoformat(timespec="minutes"),
        "fim": fim.isoformat(timespec="minutes"),
        "responsavel": _texto(dados.get("responsavel"), "o responsável", 100),
        "emails": _emails(dados.get("emails")),
        "ambiente": ambiente,
        "participantes": int(participantes) if participantes else None,
        "observacoes": _texto(dados.get("observacoes"), "as observações", MAX_TEXTO_LONGO),
        "plano_contingencia": _texto(dados.get("plano_contingencia"), "o plano de contingência", MAX_TEXTO_LONGO),
        "status": status,
        "preferencias": {
            "nivel_minimo": nivel,
            "notificar_reducao": bool(dados.get("notificar_reducao")),
        },
    }


# --- Destinatários de e-mail (com confirmação) --------------------------------
def destinatario(conn: sqlite3.Connection, email: str, nome: str | None = None) -> sqlite3.Row:
    """Obtém ou cria o destinatário. Um e-mail novo começa sem confirmação."""
    linha = conn.execute("SELECT * FROM destinatarios_email WHERE email = ?", (email,)).fetchone()
    if linha:
        return linha
    conn.execute(
        "INSERT INTO destinatarios_email (email, nome, token, criado_em) VALUES (?, ?, ?, ?)",
        (email, nome, secrets.token_urlsafe(32), banco.agora_utc()),
    )
    return conn.execute("SELECT * FROM destinatarios_email WHERE email = ?", (email,)).fetchone()


def pode_receber(destinatario_linha: sqlite3.Row) -> bool:
    return bool(destinatario_linha["confirmado_em"]) and not destinatario_linha["descadastrado_em"]


def responsaveis(conn: sqlite3.Connection, evento_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT d.* FROM eventos_responsaveis r JOIN destinatarios_email d ON d.id = r.destinatario_id "
        "WHERE r.evento_id = ? ORDER BY d.email",
        (evento_id,),
    ).fetchall()


def _definir_responsaveis(conn: sqlite3.Connection, evento_id: int, emails: list[str], nome: str | None) -> list[sqlite3.Row]:
    """Liga os e-mails ao evento. Devolve os que ainda precisam confirmar e não foram convidados."""
    conn.execute("DELETE FROM eventos_responsaveis WHERE evento_id = ?", (evento_id,))
    pendentes = []
    for email in emails:
        linha = destinatario(conn, email, nome)
        conn.execute(
            "INSERT INTO eventos_responsaveis (evento_id, destinatario_id) VALUES (?, ?)",
            (evento_id, linha["id"]),
        )
        if not linha["confirmado_em"] and not linha["descadastrado_em"] and not linha["convite_enviado_em"]:
            pendentes.append(linha)
    return pendentes


def destinatario_por_token(conn: sqlite3.Connection, token: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM destinatarios_email WHERE token = ?", (token or "",)).fetchone()


def confirmar_destinatario(conn: sqlite3.Connection, destinatario_id: int) -> None:
    conn.execute(
        "UPDATE destinatarios_email SET confirmado_em = COALESCE(confirmado_em, ?), "
        "descadastrado_em = NULL WHERE id = ?",
        (banco.agora_utc(), destinatario_id),
    )


def descadastrar_destinatario(conn: sqlite3.Connection, destinatario_id: int) -> None:
    """Para de enviar. O registro fica, sem nome, para não reenviar convite sem pedido."""
    conn.execute(
        "UPDATE destinatarios_email SET descadastrado_em = ?, confirmado_em = NULL, nome = NULL "
        "WHERE id = ?",
        (banco.agora_utc(), destinatario_id),
    )


def marcar_convite(conn: sqlite3.Connection, destinatario_id: int) -> None:
    conn.execute(
        "UPDATE destinatarios_email SET convite_enviado_em = ? WHERE id = ?",
        (banco.agora_utc(), destinatario_id),
    )


# --- Visibilidade ------------------------------------------------------------
_BASE = (
    "SELECT e.*, l.nome AS localidade_nome, l.cidade_id, l.fuso, l.conta_id AS localidade_conta_id, "
    "c.nome AS cidade_nome, co.nome AS dono_nome "
    "FROM eventos e JOIN localidades_monitoradas l ON l.id = e.localidade_id "
    "JOIN cidades c ON c.id = l.cidade_id JOIN contas co ON co.id = e.conta_id"
)


def _filtro(conta: Conta) -> tuple[str, list[Any]]:
    if conta.pode("todas_localidades"):
        return "1 = 1", []
    if conta.pode("eventos_autorizados"):
        return (
            "(e.conta_id = ? OR e.localidade_id IN "
            "(SELECT localidade_id FROM acessos_localidades WHERE conta_id = ?) "
            "OR l.conta_id = ?)",
            [conta.id, conta.id, conta.id],
        )
    return "e.conta_id = ?", [conta.id]


def visiveis(
    conn: sqlite3.Connection,
    conta: Conta,
    localidade_id: int | None = None,
    futuros: bool | None = None,
    agora: str | None = None,
) -> list[sqlite3.Row]:
    filtro, parametros = _filtro(conta)
    if localidade_id:
        filtro += " AND e.localidade_id = ?"
        parametros.append(localidade_id)
    if futuros is True:
        filtro += " AND e.fim >= ?"
        parametros.append(agora or datetime.now().isoformat(timespec="minutes"))
    elif futuros is False:
        filtro += " AND e.fim < ?"
        parametros.append(agora or datetime.now().isoformat(timespec="minutes"))
    return conn.execute(f"{_BASE} WHERE {filtro} ORDER BY e.inicio", parametros).fetchall()


def obter(conn: sqlite3.Connection, conta: Conta, evento_id: int) -> sqlite3.Row | None:
    filtro, parametros = _filtro(conta)
    return conn.execute(f"{_BASE} WHERE e.id = ? AND {filtro}", [evento_id, *parametros]).fetchone()


def obter_interno(conn: sqlite3.Connection, evento_id: int) -> sqlite3.Row | None:
    """Sem checagem de permissão: só para rotinas do sistema (monitoramento)."""
    return conn.execute(f"{_BASE} WHERE e.id = ?", (evento_id,)).fetchone()


def pode_editar(conta: Conta, evento: sqlite3.Row) -> bool:
    return (
        evento["conta_id"] == conta.id
        or conta.pode("todas_localidades")
        or conta.pode("eventos_autorizados")
    )


# --- Cadastro ----------------------------------------------------------------
def _localidade_permitida(conn: sqlite3.Connection, conta: Conta, localidade_id: int) -> sqlite3.Row:
    localidade = localidades.obter(conn, conta, localidade_id)
    if localidade is None:
        raise ErroEvento("Escolha uma localidade que você monitora.")
    return localidade


_COLUNAS = (
    "nome", "descricao", "categoria", "localidade_id", "endereco", "inicio", "fim", "responsavel",
    "ambiente", "participantes", "observacoes", "plano_contingencia", "status",
)


def criar(conn: sqlite3.Connection, conta: Conta, valores: dict[str, Any]) -> tuple[int, list[sqlite3.Row]]:
    """Cria o evento. Devolve o id e os responsáveis que precisam receber o convite."""
    _localidade_permitida(conn, conta, valores["localidade_id"])
    agora = banco.agora_utc()
    monitoramento = "suspenso" if valores["status"] in ("cancelado", "concluido") else "aguardando_dados"
    cursor = conn.execute(
        f"INSERT INTO eventos (conta_id, {', '.join(_COLUNAS)}, preferencias, monitoramento, "
        f"criado_em, atualizado_em) VALUES (?, {', '.join('?' for _ in _COLUNAS)}, ?, ?, ?, ?)",
        (conta.id, *(valores[c] for c in _COLUNAS), json.dumps(valores["preferencias"]),
         monitoramento, agora, agora),
    )
    evento_id = int(cursor.lastrowid)
    pendentes = _definir_responsaveis(conn, evento_id, valores["emails"], valores["responsavel"])
    return evento_id, pendentes


def atualizar(
    conn: sqlite3.Connection, conta: Conta, evento: sqlite3.Row, valores: dict[str, Any]
) -> list[sqlite3.Row]:
    """Atualiza o evento. Mudar data, local ou ambiente apaga a classificação atual,
    que será refeita na próxima avaliação."""
    _localidade_permitida(conn, conta, valores["localidade_id"])
    mudou_base = any(
        str(evento[c]) != str(valores[c]) for c in ("inicio", "fim", "localidade_id", "ambiente", "categoria")
    )
    if valores["status"] in ("cancelado", "concluido"):
        monitoramento = "suspenso"
    elif mudou_base or evento["monitoramento"] == "suspenso":
        monitoramento = "aguardando_dados"
    else:
        monitoramento = evento["monitoramento"]
    extras = ", risco_nivel = NULL, risco_detalhes = NULL, risco_avaliado_em = NULL" if mudou_base else ""
    conn.execute(
        f"UPDATE eventos SET {', '.join(f'{c} = ?' for c in _COLUNAS)}, preferencias = ?, "
        f"monitoramento = ?, atualizado_em = ?{extras} WHERE id = ?",
        (*(valores[c] for c in _COLUNAS), json.dumps(valores["preferencias"]), monitoramento,
         banco.agora_utc(), evento["id"]),
    )
    return _definir_responsaveis(conn, evento["id"], valores["emails"], valores["responsavel"])


def excluir(conn: sqlite3.Connection, evento_id: int) -> None:
    conn.execute("DELETE FROM eventos WHERE id = ?", (evento_id,))


def historico_risco(conn: sqlite3.Connection, evento_id: int, limite: int = 50) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM riscos_eventos WHERE evento_id = ? ORDER BY avaliado_em DESC, id DESC LIMIT ?",
        (evento_id, limite),
    ).fetchall()


def detalhes_risco(evento: sqlite3.Row) -> dict[str, Any] | None:
    if not evento["risco_detalhes"]:
        return None
    try:
        return json.loads(evento["risco_detalhes"])
    except ValueError:
        return None


def preferencias(evento: sqlite3.Row) -> dict[str, Any]:
    try:
        dados = json.loads(evento["preferencias"] or "{}")
    except ValueError:
        dados = {}
    return {"nivel_minimo": dados.get("nivel_minimo", "alto"), "notificar_reducao": bool(dados.get("notificar_reducao"))}


def formulario(evento: sqlite3.Row | None, emails: list[str] | None = None) -> dict[str, Any]:
    """Valores para preencher o formulário de edição."""
    if evento is None:
        return {}
    inicio, fim = datetime.fromisoformat(evento["inicio"]), datetime.fromisoformat(evento["fim"])
    prefs = preferencias(evento)
    return {
        **{c: evento[c] if evento[c] is not None else "" for c in _COLUNAS},
        "data_inicio": inicio.date().isoformat(), "hora_inicio": inicio.strftime("%H:%M"),
        "data_fim": fim.date().isoformat(), "hora_fim": fim.strftime("%H:%M"),
        "emails": ", ".join(emails or []),
        "nivel_minimo": prefs["nivel_minimo"],
        "notificar_reducao": prefs["notificar_reducao"],
    }
