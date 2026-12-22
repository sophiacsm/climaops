"""Localidades monitoradas: cadastro, permissões, favoritos e comparação.

Cada localidade aponta para uma cidade da tabela `cidades`. A previsão é obtida
uma vez por cidade e compartilhada por todas as localidades e contas que estão
nela: nunca há uma chamada à API por usuário.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import banco
from contas import Conta

CATEGORIAS = {
    "residencia": "Residência",
    "escola": "Escola",
    "empresa": "Empresa",
    "unidade_operacional": "Unidade operacional",
    "local_evento": "Local de evento",
    "propriedade_rural": "Propriedade rural",
    "destino_viagem": "Destino de viagem",
    "outros": "Outros",
}
DISTANCIA_DUPLICADA_KM = 0.1
TAMANHO_MAXIMO = 100


class ErroLocalidade(ValueError):
    """Dado inválido ou localidade duplicada; a mensagem é para o usuário."""


# --- Fuso ------------------------------------------------------------------
def zona(nome: str | None):
    try:
        return ZoneInfo(nome) if nome else None
    except (ZoneInfoNotFoundError, ValueError):
        return None


def agora_local(fuso: str | None, agora: datetime | None = None) -> datetime:
    """Hora atual no fuso da localidade, sem fuso no resultado (como os dados da API)."""
    momento = agora or datetime.now().astimezone()
    if momento.tzinfo is None:
        momento = momento.astimezone()
    tz = zona(fuso)
    return (momento.astimezone(tz) if tz else momento.astimezone()).replace(tzinfo=None)


# --- Validação -------------------------------------------------------------
def _texto(valor: Any, rotulo: str, obrigatorio: bool = False, maximo: int = TAMANHO_MAXIMO) -> str | None:
    texto = str(valor or "").strip()
    if not texto:
        if obrigatorio:
            raise ErroLocalidade(f"Informe {rotulo}.")
        return None
    if len(texto) > maximo or not texto.isprintable():
        raise ErroLocalidade(f"{rotulo.capitalize()} deve ter até {maximo} caracteres.")
    return texto


def _coordenada(valor: Any, minimo: float, maximo: float, rotulo: str) -> float | None:
    texto = str(valor or "").strip().replace(",", ".")
    if not texto:
        return None
    try:
        numero = float(texto)
    except ValueError as exc:
        raise ErroLocalidade(f"{rotulo} inválida.") from exc
    if not minimo <= numero <= maximo:
        raise ErroLocalidade(f"{rotulo} fora da faixa ({minimo} a {maximo}).")
    return numero


def validar(dados: dict[str, Any]) -> dict[str, Any]:
    categoria = str(dados.get("categoria") or "")
    if categoria not in CATEGORIAS:
        raise ErroLocalidade("Escolha uma categoria.")
    return {
        "nome": _texto(dados.get("nome"), "um nome para a localidade", obrigatorio=True),
        "consulta": _texto(dados.get("cidade"), "a cidade", obrigatorio=True, maximo=120),
        "categoria": categoria,
        "responsavel": _texto(dados.get("responsavel"), "o responsável"),
        "latitude": _coordenada(dados.get("latitude"), -90, 90, "Latitude"),
        "longitude": _coordenada(dados.get("longitude"), -180, 180, "Longitude"),
        "preferencias": {
            "nivel_minimo": dados.get("nivel_minimo") or "alto",
        },
    }


def _partes_do_nome(nome: str) -> tuple[str, str | None, str | None]:
    """'Juiz de Fora, MG, Brasil' vira ('Juiz de Fora', 'MG', 'Brasil')."""
    partes = [p.strip() for p in (nome or "").split(",") if p.strip()]
    if len(partes) >= 3:
        return partes[0], partes[-2], partes[-1]
    if len(partes) == 2:
        return partes[0], None, partes[1]
    return (partes[0] if partes else nome), None, None


# --- Visibilidade ------------------------------------------------------------
_BASE = (
    "SELECT l.*, c.nome AS cidade_nome, c.consulta AS cidade_consulta, c.timezone AS cidade_fuso, "
    "co.nome AS dono_nome, "
    "(SELECT MAX(q.consultado_em) FROM consultas q WHERE q.cidade_id = l.cidade_id) AS ultima_coleta "
    "FROM localidades_monitoradas l JOIN cidades c ON c.id = l.cidade_id "
    "JOIN contas co ON co.id = l.conta_id"
)


def _filtro(conta: Conta) -> tuple[str, list[Any]]:
    if conta.pode("todas_localidades"):
        return "1 = 1", []
    if conta.pode("localidades_autorizadas"):
        return (
            "(l.conta_id = ? OR l.id IN (SELECT localidade_id FROM acessos_localidades WHERE conta_id = ?))",
            [conta.id, conta.id],
        )
    return "l.conta_id = ?", [conta.id]


def visiveis(conn: sqlite3.Connection, conta: Conta, apenas_ativas: bool = False) -> list[sqlite3.Row]:
    filtro, parametros = _filtro(conta)
    if apenas_ativas:
        filtro += " AND l.ativa = 1"
    return conn.execute(
        f"{_BASE} WHERE {filtro} ORDER BY l.favorita DESC, l.nome", parametros
    ).fetchall()


def obter(conn: sqlite3.Connection, conta: Conta, localidade_id: int) -> sqlite3.Row | None:
    """A localidade, se a conta puder vê-la. Senão, None (a tela responde 404)."""
    filtro, parametros = _filtro(conta)
    return conn.execute(
        f"{_BASE} WHERE l.id = ? AND {filtro}", [localidade_id, *parametros]
    ).fetchone()


def pode_editar(conta: Conta, localidade: sqlite3.Row) -> bool:
    """Dono, administrador ou gestor com acesso concedido (já filtrado em obter)."""
    return (
        localidade["conta_id"] == conta.id
        or conta.pode("todas_localidades")
        or conta.pode("localidades_autorizadas")
    )


# --- Cadastro ----------------------------------------------------------------
def _verificar_duplicada(
    conn: sqlite3.Connection, conta_id: int, cidade_id: int, lat: float | None, lon: float | None,
    ignorar_id: int | None = None,
) -> None:
    if lat is None or lon is None:
        return
    for linha in conn.execute(
        "SELECT id, nome, latitude, longitude FROM localidades_monitoradas "
        "WHERE conta_id = ? AND cidade_id = ? AND latitude IS NOT NULL AND id IS NOT ?",
        (conta_id, cidade_id, ignorar_id),
    ):
        if banco.distancia_km(lat, lon, linha["latitude"], linha["longitude"]) <= DISTANCIA_DUPLICADA_KM:
            raise ErroLocalidade(f'Você já monitora este local como "{linha["nome"]}".')


def criar(
    conn: sqlite3.Connection, conta: Conta, valores: dict[str, Any], cidade_id: int
) -> int:
    """Cria a localidade numa cidade já resolvida pela API (pipeline.processar_cidade)."""
    cidade = banco.obter_cidade(conn, cidade_id)
    nome_cidade, estado, pais = _partes_do_nome(cidade["nome"])
    lat = valores["latitude"] if valores["latitude"] is not None else cidade["latitude"]
    lon = valores["longitude"] if valores["longitude"] is not None else cidade["longitude"]
    # Sem coordenadas próprias, a localidade herda o centro da cidade: uma escola e um
    # parque da mesma cidade não são o mesmo lugar. Só o ponto informado é comparado.
    if valores["latitude"] is not None and valores["longitude"] is not None:
        _verificar_duplicada(conn, conta.id, cidade_id, lat, lon)
    agora = banco.agora_utc()
    try:
        cursor = conn.execute(
            "INSERT INTO localidades_monitoradas (conta_id, cidade_id, nome, cidade, estado, pais, "
            "latitude, longitude, fuso, categoria, responsavel, preferencias, criado_em, atualizado_em) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (conta.id, cidade_id, valores["nome"], nome_cidade, estado, pais, lat, lon,
             cidade["timezone"], valores["categoria"], valores["responsavel"],
             json.dumps(valores["preferencias"]), agora, agora),
        )
    except sqlite3.IntegrityError as exc:
        if "UNIQUE" in str(exc):
            raise ErroLocalidade(f'Já existe uma localidade chamada "{valores["nome"]}".') from exc
        raise
    return int(cursor.lastrowid)


def atualizar(conn: sqlite3.Connection, localidade: sqlite3.Row, valores: dict[str, Any]) -> None:
    """Atualiza os dados editáveis. Trocar de cidade exige criar outra localidade."""
    lat = valores["latitude"] if valores["latitude"] is not None else localidade["latitude"]
    lon = valores["longitude"] if valores["longitude"] is not None else localidade["longitude"]
    if valores["latitude"] is not None and valores["longitude"] is not None:
        _verificar_duplicada(conn, localidade["conta_id"], localidade["cidade_id"], lat, lon, localidade["id"])
    try:
        conn.execute(
            "UPDATE localidades_monitoradas SET nome = ?, categoria = ?, responsavel = ?, latitude = ?, "
            "longitude = ?, preferencias = ?, atualizado_em = ? WHERE id = ?",
            (valores["nome"], valores["categoria"], valores["responsavel"], lat, lon,
             json.dumps(valores["preferencias"]), banco.agora_utc(), localidade["id"]),
        )
    except sqlite3.IntegrityError as exc:
        raise ErroLocalidade(f'Já existe uma localidade chamada "{valores["nome"]}".') from exc


def alternar(conn: sqlite3.Connection, localidade_id: int, campo: str) -> None:
    if campo not in ("favorita", "ativa"):
        raise ValueError(campo)
    conn.execute(
        f"UPDATE localidades_monitoradas SET {campo} = 1 - {campo}, atualizado_em = ? WHERE id = ?",
        (banco.agora_utc(), localidade_id),
    )


def excluir(conn: sqlite3.Connection, localidade_id: int) -> None:
    """Exclui a localidade e, em cascata, os eventos dela."""
    conn.execute("DELETE FROM localidades_monitoradas WHERE id = ?", (localidade_id,))


def conceder_acesso(conn: sqlite3.Connection, localidade_id: int, conta_id: int) -> None:
    conn.execute(
        "INSERT INTO acessos_localidades (localidade_id, conta_id, concedido_em) VALUES (?, ?, ?) "
        "ON CONFLICT DO NOTHING",
        (localidade_id, conta_id, banco.agora_utc()),
    )


def revogar_acesso(conn: sqlite3.Connection, localidade_id: int, conta_id: int) -> None:
    conn.execute(
        "DELETE FROM acessos_localidades WHERE localidade_id = ? AND conta_id = ?",
        (localidade_id, conta_id),
    )


def acessos(conn: sqlite3.Connection, localidade_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT c.id, c.nome, c.email FROM acessos_localidades a JOIN contas c ON c.id = a.conta_id "
        "WHERE a.localidade_id = ? ORDER BY c.nome",
        (localidade_id,),
    ).fetchall()


# --- Dados meteorológicos da localidade ---------------------------------------
def condicoes_atuais(conn: sqlite3.Connection, cidade_id: int) -> dict[str, Any] | None:
    linha = conn.execute("SELECT * FROM condicoes_atuais WHERE cidade_id = ?", (cidade_id,)).fetchone()
    if linha is None:
        return None
    atual = dict(linha)
    if atual.get("observado_epoch"):
        observado = datetime.fromtimestamp(atual["observado_epoch"]).astimezone()
        atual["observado_em"] = observado
        atual["idade_min"] = max(0, int((datetime.now().astimezone() - observado).total_seconds() // 60))
    else:
        atual["observado_em"] = None
        atual["idade_min"] = None
    return atual


def dias(conn: sqlite3.Connection, cidade_id: int, desde: str, quantidade: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM previsoes_diarias WHERE cidade_id = ? AND data >= ? ORDER BY data LIMIT ?",
        (cidade_id, desde, quantidade),
    ).fetchall()


def horas(conn: sqlite3.Connection, cidade_id: int, desde: str, ate: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM previsoes_horarias WHERE cidade_id = ? AND data_hora >= ? AND data_hora < ? "
        "ORDER BY data_hora",
        (cidade_id, desde, ate),
    ).fetchall()


def resumo(conn: sqlite3.Connection, localidade: sqlite3.Row) -> dict[str, Any]:
    """Condições atuais, hoje e os próximos dias, com a idade dos dados."""
    agora = agora_local(localidade["fuso"])
    hoje = agora.date().isoformat()
    proximos = dias(conn, localidade["cidade_id"], hoje, 7)
    return {
        "localidade": localidade,
        "atual": condicoes_atuais(conn, localidade["cidade_id"]),
        "hoje": proximos[0] if proximos and proximos[0]["data"] == hoje else None,
        "dias": proximos,
        "proximas_horas": horas(
            conn, localidade["cidade_id"], agora.replace(minute=0, second=0, microsecond=0).isoformat(),
            (agora + timedelta(hours=24)).isoformat(),
        ),
        "agora_local": agora,
    }
