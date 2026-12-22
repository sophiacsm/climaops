"""SQLite: esquema, upserts, usuários, controle de alertas e dump SQL."""

from __future__ import annotations

import hashlib
import math
import re
import secrets
import sqlite3
import unicodedata
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

import backup
import config
import migracoes

CAMPOS_DIA = (
    "tempmax", "tempmin", "temp", "feelslike", "humidity", "precip", "precipprob",
    "preciptype", "windspeed", "windgust", "uvindex", "severerisk", "conditions",
    "description", "icon", "sunrise", "sunset",
)
_COLUNAS_DIA = ("cidade_id", "data", *CAMPOS_DIA, "coletado_em")
_ATUALIZACOES_DIA = ", ".join(
    f"{coluna} = excluded.{coluna}" for coluna in (*CAMPOS_DIA, "coletado_em")
)
# A condição impede que um JSON antigo sobrescreva uma previsão mais nova.
SQL_UPSERT_DIA = f"""
INSERT INTO previsoes_diarias ({", ".join(_COLUNAS_DIA)})
VALUES ({", ".join("?" for _ in _COLUNAS_DIA)})
ON CONFLICT (cidade_id, data) DO UPDATE SET {_ATUALIZACOES_DIA}
WHERE excluded.coletado_em >= previsoes_diarias.coletado_em
"""


class EmailDuplicado(Exception):
    """O e-mail informado já está cadastrado."""


def _agora() -> str:
    return datetime.now().isoformat(timespec="seconds")


def agora_utc() -> str:
    """Momento atual em UTC, com fuso explícito. Usado nas tabelas novas."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# --- Conexão ---------------------------------------------------------------
def conectar(caminho: str | Path | None = None) -> sqlite3.Connection:
    """Abre o banco com foreign keys ligadas e aplica as migrações pendentes.

    Antes de migrar um banco que já tem dados, é feito um backup automático.
    """
    destino = Path(caminho or config.CAMINHO_BANCO)
    destino.parent.mkdir(parents=True, exist_ok=True)
    # A espera ajuda quando outro processo ou o OneDrive segura o arquivo.
    conn = sqlite3.connect(destino, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        migracoes.migrar(
            conn,
            lambda de, para: backup.criar(f"pre_migracao_v{de}_v{para}", origem=destino),
        )
    except BaseException:
        conn.close()
        raise
    return conn


@contextmanager
def abrir(caminho: str | Path | None = None) -> Iterator[sqlite3.Connection]:
    """Abre uma conexão, confirma ao final (ou desfaz em caso de erro) e fecha."""
    conn = conectar(caminho)
    try:
        with conn:
            yield conn
    finally:
        conn.close()


# --- Cidades ---------------------------------------------------------------
def distancia_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Calcula a distância entre dois pontos pela fórmula de haversine."""
    fi1, fi2 = math.radians(lat1), math.radians(lat2)
    delta_fi = fi2 - fi1
    delta_lambda = math.radians(lon2 - lon1)
    a = math.sin(delta_fi / 2) ** 2 + math.cos(fi1) * math.cos(fi2) * math.sin(delta_lambda / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(a))


def municipio(nome: str) -> str:
    """Nome do município sem acentos e sem caixa: 'Juiz de Fora, MG, Brasil' vira 'juiz de fora'."""
    decomposto = unicodedata.normalize("NFKD", nome or "")
    sem_acento = "".join(c for c in decomposto if not unicodedata.combining(c))
    return " ".join(sem_acento.split(",")[0].lower().split())


def _cidade_proxima(
    conn: sqlite3.Connection, nome: str, latitude: Any, longitude: Any
) -> sqlite3.Row | None:
    """Procura, dentro do raio configurado, a cidade mais próxima com o mesmo município.

    A distância sozinha não basta: municípios vizinhos podem ter centros a poucos
    quilômetros, e os avisos oficiais valem por município.
    """
    if latitude is None or longitude is None:
        return None
    candidatas = conn.execute(
        "SELECT * FROM cidades WHERE latitude IS NOT NULL AND longitude IS NOT NULL"
    ).fetchall()
    alvo = municipio(nome)
    medidas = [
        (distancia_km(latitude, longitude, c["latitude"], c["longitude"]), c["id"], c)
        for c in candidatas
        if municipio(c["nome"]) == alvo
    ]
    dentro = [m for m in medidas if m[0] <= config.RAIO_MESMA_CIDADE_KM]
    return min(dentro)[2] if dentro else None


def _nome_mais_completo(novo: str, atual: str) -> bool:
    """'Juiz de Fora, MG, Brasil' é mais completo do que 'juiz de fora'."""
    return novo.count(",") > atual.count(",")


def obter_ou_criar_cidade(
    conn: sqlite3.Connection, dados: dict[str, Any], consulta: str
) -> int:
    """Encontra a cidade pelo nome ou pela proximidade; se não houver, cria.

    O nome da API muda conforme a grafia da consulta, e as coordenadas também
    variam um pouco. Quando a mesma cidade chega com um nome mais completo, ele
    substitui o anterior.
    """
    nome = str(dados.get("resolvedAddress") or consulta).strip()
    valores = (consulta, dados.get("latitude"), dados.get("longitude"), dados.get("timezone"))
    existente = conn.execute("SELECT * FROM cidades WHERE nome = ?", (nome,)).fetchone()
    existente = existente or _cidade_proxima(conn, nome, valores[1], valores[2])
    if existente is None:
        cursor = conn.execute(
            "INSERT INTO cidades (nome, consulta, latitude, longitude, timezone) "
            "VALUES (?, ?, ?, ?, ?)",
            (nome, *valores),
        )
        return int(cursor.lastrowid)
    if _nome_mais_completo(nome, existente["nome"]):
        conn.execute(
            "UPDATE cidades SET nome = ?, consulta = ?, latitude = ?, longitude = ?, "
            "timezone = ? WHERE id = ?",
            (nome, *valores, existente["id"]),
        )
    return int(existente["id"])


def cidades_com_usuarios(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Lista as cidades com pelo menos um usuário que já confirmou o e-mail."""
    return conn.execute(
        "SELECT DISTINCT c.* FROM cidades c JOIN usuarios u ON u.cidade_id = c.id "
        "WHERE u.confirmado_em IS NOT NULL ORDER BY c.nome"
    ).fetchall()


def obter_cidade(conn: sqlite3.Connection, cidade_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM cidades WHERE id = ?", (cidade_id,)).fetchone()


# --- Consultas e previsões -------------------------------------------------
def registrar_consulta(
    conn: sqlite3.Connection,
    cidade_id: int,
    arquivo: str,
    query_cost: Any,
    consultado_em: str,
) -> None:
    """Registra a consulta. O mesmo arquivo nunca gera duas linhas."""
    conn.execute(
        "INSERT INTO consultas (cidade_id, arquivo_json, query_cost, consultado_em) "
        "VALUES (?, ?, ?, ?) ON CONFLICT (arquivo_json) DO NOTHING",
        (cidade_id, arquivo, query_cost, consultado_em),
    )


def _valor_dia(dia: dict[str, Any], campo: str) -> Any:
    """Lê um campo do dia. A lista de preciptype vira texto; nulo continua nulo."""
    valor = dia.get(campo)
    if campo == "preciptype" and isinstance(valor, (list, tuple)):
        return ",".join(str(item) for item in valor) or None
    return valor


def upsert_previsoes(
    conn: sqlite3.Connection,
    cidade_id: int,
    dias: Iterable[dict[str, Any]],
    coletado_em: str,
) -> int:
    """Grava uma linha por dia, sem duplicar. Devolve quantos dias foram processados."""
    total = 0
    for dia in dias:
        if not dia.get("datetime"):
            continue
        valores = (_valor_dia(dia, campo) for campo in CAMPOS_DIA)
        conn.execute(SQL_UPSERT_DIA, (cidade_id, dia["datetime"], *valores, coletado_em))
        total += 1
    return total


CAMPOS_HORA = (
    "temp", "feelslike", "humidity", "precip", "precipprob", "preciptype", "windspeed",
    "windgust", "uvindex", "visibility", "severerisk", "conditions", "icon",
)
_COLUNAS_HORA = ("cidade_id", "data_hora", "epoch", *CAMPOS_HORA, "fonte_tipo", "coletado_em")
SQL_UPSERT_HORA = f"""
INSERT INTO previsoes_horarias ({", ".join(_COLUNAS_HORA)})
VALUES ({", ".join("?" for _ in _COLUNAS_HORA)})
ON CONFLICT (cidade_id, data_hora) DO UPDATE SET
{", ".join(f"{c} = excluded.{c}" for c in _COLUNAS_HORA[2:])}
WHERE excluded.coletado_em >= previsoes_horarias.coletado_em
"""


def _numero(valor: Any) -> float | int | None:
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        return None
    return valor


def upsert_horas(
    conn: sqlite3.Connection, cidade_id: int, dias: Iterable[dict[str, Any]], coletado_em: str
) -> int:
    """Grava a previsão hora a hora (hora local da cidade). Devolve quantas horas."""
    total = 0
    for dia in dias:
        data = dia.get("datetime")
        for hora in dia.get("hours") or []:
            if not data or not hora.get("datetime"):
                continue
            valores = [_valor_dia(hora, campo) for campo in CAMPOS_HORA]
            conn.execute(
                SQL_UPSERT_HORA,
                (cidade_id, f"{data}T{hora['datetime']}", _numero(hora.get("datetimeEpoch")),
                 *valores, hora.get("source"), coletado_em),
            )
            total += 1
    return total


def salvar_condicoes_atuais(
    conn: sqlite3.Connection, cidade_id: int, atual: dict[str, Any] | None, coletado_em: str
) -> None:
    """Guarda as condições atuais com a hora da observação, que pode ser bem anterior à coleta."""
    if not atual:
        return
    valores = [_valor_dia(atual, campo) for campo in CAMPOS_HORA]
    colunas = ("cidade_id", "observado_epoch", "observado_hora", *CAMPOS_HORA,
               "fonte_tipo", "sunrise", "sunset", "coletado_em")
    conn.execute(
        f"INSERT INTO condicoes_atuais ({', '.join(colunas)}) "
        f"VALUES ({', '.join('?' for _ in colunas)}) "
        f"ON CONFLICT (cidade_id) DO UPDATE SET "
        f"{', '.join(f'{c} = excluded.{c}' for c in colunas[1:])} "
        "WHERE excluded.coletado_em >= condicoes_atuais.coletado_em",
        (cidade_id, _numero(atual.get("datetimeEpoch")), atual.get("datetime"), *valores,
         atual.get("source"), atual.get("sunrise"), atual.get("sunset"), coletado_em),
    )


CAMPOS_HISTORICO = (
    "tempmax", "tempmin", "temp", "precip", "precipprob", "windspeed", "windgust",
    "humidity", "uvindex", "severerisk",
)


def registrar_historico(
    conn: sqlite3.Connection,
    cidade_id: int,
    dias: list[dict[str, Any]],
    coletado_em: str,
    fonte: str = "visualcrossing",
) -> int:
    """Guarda cada versão da previsão diária, sem sobrescrever as anteriores.

    A antecedência é contada a partir do primeiro dia da resposta, que é o "hoje"
    da cidade no momento da emissão.
    """
    datas = [d.get("datetime") for d in dias if d.get("datetime")]
    if not datas:
        return 0
    try:
        base = date.fromisoformat(datas[0])
    except ValueError:
        return 0
    total = 0
    for dia in dias:
        try:
            alvo = date.fromisoformat(str(dia.get("datetime")))
        except ValueError:
            continue
        cursor = conn.execute(
            f"INSERT INTO historico_previsoes (cidade_id, data_alvo, emitida_em, antecedencia_dias, "
            f"fonte, fonte_tipo, {', '.join(CAMPOS_HISTORICO)}) "
            f"VALUES (?, ?, ?, ?, ?, ?, {', '.join('?' for _ in CAMPOS_HISTORICO)}) "
            "ON CONFLICT (cidade_id, data_alvo, emitida_em, fonte) DO NOTHING",
            (cidade_id, alvo.isoformat(), coletado_em, (alvo - base).days, fonte,
             dia.get("source"), *(_numero(dia.get(c)) for c in CAMPOS_HISTORICO)),
        )
        total += cursor.rowcount
    return total


CAMPOS_OBSERVACAO = ("tempmax", "tempmin", "temp", "precip", "windspeed", "windgust", "humidity")
FONTES_OBSERVADAS = ("obs", "comb")


def registrar_observacoes(
    conn: sqlite3.Connection,
    cidade_id: int,
    dias: Iterable[dict[str, Any]],
    coletado_em: str,
    hoje: date | None = None,
    fonte: str = "visualcrossing",
) -> int:
    """Guarda os dias observados (source "obs" ou "comb") já encerrados.

    Dias previstos ("fcst") e o dia de hoje, ainda incompleto, nunca entram:
    as métricas de precisão comparam previsão com observação, não com outra previsão.
    """
    limite = hoje or date.today()
    total = 0
    for dia in dias:
        tipo = dia.get("source")
        try:
            data_dia = date.fromisoformat(str(dia.get("datetime")))
        except ValueError:
            continue
        if tipo not in FONTES_OBSERVADAS or data_dia >= limite:
            continue
        cursor = conn.execute(
            f"INSERT INTO observacoes_meteorologicas (cidade_id, data, fonte, fonte_tipo, "
            f"{', '.join(CAMPOS_OBSERVACAO)}, coletado_em) "
            f"VALUES (?, ?, ?, ?, {', '.join('?' for _ in CAMPOS_OBSERVACAO)}, ?) "
            f"ON CONFLICT (cidade_id, data, fonte) DO UPDATE SET fonte_tipo = excluded.fonte_tipo, "
            + ", ".join(f"{c} = excluded.{c}" for c in CAMPOS_OBSERVACAO)
            + ", coletado_em = excluded.coletado_em",
            (cidade_id, data_dia.isoformat(), fonte, tipo, *(_numero(dia.get(c)) for c in CAMPOS_OBSERVACAO),
             coletado_em),
        )
        total += cursor.rowcount
    return total


_SEVERIDADE = re.compile(r"(?i)severidade\s+grau:\s*([a-z]+)")


def severidade_aviso(bruto: dict[str, Any]) -> str | None:
    """Lê a severidade do título (o INMET publica 'Severidade Grau: Moderate')."""
    for campo in ("severity", "headline"):
        texto = str(bruto.get(campo) or "")
        achado = _SEVERIDADE.search(texto) if campo == "headline" else None
        valor = achado.group(1) if achado else (texto if campo == "severity" else "")
        if valor:
            return valor.strip().capitalize()
    return None


def identificador_aviso(bruto: dict[str, Any]) -> str:
    """O id do aviso ou, sem ele, um hash estável do conteúdo."""
    if bruto.get("id"):
        return str(bruto["id"])
    texto = "|".join(str(bruto.get(c)) for c in ("event", "headline", "onset"))
    return "hash:" + hashlib.sha1(texto.encode("utf-8")).hexdigest()[:16]


def registrar_avisos(
    conn: sqlite3.Connection, cidade_id: int, avisos: Iterable[dict[str, Any]], coletado_em: str
) -> int:
    """Guarda os avisos oficiais recebidos (repassados pela Visual Crossing)."""
    from urllib.parse import urlsplit

    total = 0
    for bruto in avisos or []:
        if not isinstance(bruto, dict):
            continue
        link = str(bruto.get("link") or "").strip()
        link = link if link.startswith(("http://", "https://")) else None
        conn.execute(
            "INSERT INTO avisos_oficiais (cidade_id, aviso_id, evento, titulo, descricao, severidade, "
            "inicio, fim, link, origem, primeira_vez_em, ultima_vez_em) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (cidade_id, aviso_id) DO UPDATE SET evento = excluded.evento, "
            "titulo = excluded.titulo, descricao = excluded.descricao, "
            "severidade = excluded.severidade, inicio = excluded.inicio, fim = excluded.fim, "
            "link = excluded.link, origem = excluded.origem, "
            "ultima_vez_em = MAX(avisos_oficiais.ultima_vez_em, excluded.ultima_vez_em)",
            (cidade_id, identificador_aviso(bruto), bruto.get("event"), bruto.get("headline"),
             bruto.get("description"), severidade_aviso(bruto), bruto.get("onset"),
             bruto.get("ends"), link, urlsplit(link).hostname if link else None,
             coletado_em, coletado_em),
        )
        total += 1
    return total


def salvar_resposta(
    conn: sqlite3.Connection,
    dados: dict[str, Any],
    consulta: str,
    arquivo: str,
    coletado_em: str,
    previsao: bool = True,
) -> int:
    """Grava cidade, consulta e previsões de uma resposta. Devolve o id da cidade.

    Com previsao=True (o padrão), guarda também as horas, as condições atuais,
    a versão da previsão no histórico e os avisos oficiais. Uma consulta de
    período passado (histórico) grava só os dias.
    """
    cidade_id = obter_ou_criar_cidade(conn, dados, consulta)
    registrar_consulta(conn, cidade_id, arquivo, dados.get("queryCost"), coletado_em)
    dias = dados.get("days") or []
    upsert_previsoes(conn, cidade_id, dias, coletado_em)
    if previsao:
        upsert_horas(conn, cidade_id, dias, coletado_em)
        salvar_condicoes_atuais(conn, cidade_id, dados.get("currentConditions"), coletado_em)
        registrar_historico(conn, cidade_id, dias, coletado_em)
        registrar_avisos(conn, cidade_id, dados.get("alerts") or [], coletado_em)
    else:
        registrar_observacoes(conn, cidade_id, dias, coletado_em)
    return cidade_id


# --- Usuários --------------------------------------------------------------
def email_cadastrado(conn: sqlite3.Connection, email: str) -> bool:
    linha = conn.execute("SELECT 1 FROM usuarios WHERE email = ?", (email,)).fetchone()
    return linha is not None


def adicionar_usuario(
    conn: sqlite3.Connection,
    nome: str,
    email: str,
    cidade_id: int,
    confirmado: bool = False,
) -> int:
    """Cadastra um usuário. Levanta EmailDuplicado se o e-mail já existir.

    O token aleatório autoriza os links de confirmação e de descadastro dos e-mails.
    Ele fica no banco, e não assinado com a chave do Flask, porque essa chave pode
    mudar a cada inicialização, o que invalidaria os links já enviados.
    """
    agora = _agora()
    try:
        cursor = conn.execute(
            "INSERT INTO usuarios (nome, email, cidade_id, criado_em, token, confirmado_em) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (nome, email, cidade_id, agora, secrets.token_urlsafe(32), agora if confirmado else None),
        )
    except sqlite3.IntegrityError as exc:
        if "usuarios.email" not in str(exc):
            raise  # outra restrição, como uma cidade inexistente
        raise EmailDuplicado(f"O e-mail {email} já está cadastrado.") from exc
    return int(cursor.lastrowid)


def listar_usuarios(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT u.id, u.nome, u.email, u.cidade_id, u.criado_em, u.confirmado_em, "
        "c.nome AS cidade "
        "FROM usuarios u JOIN cidades c ON c.id = u.cidade_id ORDER BY u.nome, u.email"
    ).fetchall()


def obter_usuario(conn: sqlite3.Connection, usuario_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM usuarios WHERE id = ?", (usuario_id,)).fetchone()


def usuario_por_token(conn: sqlite3.Connection, token: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM usuarios WHERE token = ?", (token,)).fetchone()


def confirmar_usuario(conn: sqlite3.Connection, usuario_id: int) -> bool:
    """Marca o e-mail como confirmado. Devolve False se já estava confirmado."""
    cursor = conn.execute(
        "UPDATE usuarios SET confirmado_em = ? WHERE id = ? AND confirmado_em IS NULL",
        (_agora(), usuario_id),
    )
    return cursor.rowcount > 0


def usuarios_da_cidade(conn: sqlite3.Connection, cidade_id: int) -> list[sqlite3.Row]:
    """Lista quem deve receber alertas: só os usuários que confirmaram o e-mail."""
    return conn.execute(
        "SELECT * FROM usuarios WHERE cidade_id = ? AND confirmado_em IS NOT NULL ORDER BY id",
        (cidade_id,),
    ).fetchall()


def remover_usuario(conn: sqlite3.Connection, usuario_id: int) -> bool:
    """Remove o usuário e, em cascata, o histórico de alertas dele."""
    cursor = conn.execute("DELETE FROM usuarios WHERE id = ?", (usuario_id,))
    return cursor.rowcount > 0


# --- Controle de alertas ---------------------------------------------------
def chaves_enviadas(
    conn: sqlite3.Connection, usuario_id: int, incluir_simulados: bool
) -> dict[tuple[str, str], float | None]:
    """Devolve os alertas já avisados: (data_ref, tipo) e o último valor informado.

    Um envio simulado impede repetir no terminal, mas não impede o envio real
    quando o SMTP for configurado.
    """
    sql = "SELECT data_ref, tipo, valor FROM alertas_enviados WHERE usuario_id = ?"
    if not incluir_simulados:
        sql += " AND simulado = 0"
    linhas = conn.execute(sql, (usuario_id,)).fetchall()
    return {(linha["data_ref"], linha["tipo"]): linha["valor"] for linha in linhas}


def registrar_alerta(
    conn: sqlite3.Connection,
    usuario_id: int,
    data_ref: str,
    tipo: str,
    mensagem: str,
    simulado: bool,
    valor: float | None = None,
) -> None:
    """Registra um alerta, ou atualiza o registro se ele foi avisado de novo.

    Um envio real marca o registro como real, e uma simulação nunca desfaz isso.
    """
    conn.execute(
        """
        INSERT INTO alertas_enviados
            (usuario_id, data_ref, tipo, mensagem, enviado_em, simulado, valor)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (usuario_id, data_ref, tipo) DO UPDATE SET
            mensagem = excluded.mensagem,
            enviado_em = excluded.enviado_em,
            valor = excluded.valor,
            simulado = MIN(alertas_enviados.simulado, excluded.simulado)
        """,
        (usuario_id, data_ref, tipo, mensagem, _agora(), int(simulado), valor),
    )


# --- Exportação ------------------------------------------------------------
def exportar_sql(caminho: str | Path) -> Path:
    """Exporta o banco inteiro como script SQL, com a atribuição no cabeçalho."""
    destino = Path(caminho)
    with abrir() as conn, destino.open("w", encoding="utf-8", newline="\n") as arquivo:
        arquivo.write(f"-- {config.ATRIBUICAO_COMPLETA}\n")
        for linha in conn.iterdump():
            arquivo.write(f"{linha}\n")
    return destino
