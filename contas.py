"""Contas individuais: senhas, papéis, permissões, tokens e auditoria.

Senhas são guardadas só como hash (scrypt, via Werkzeug). Tokens de convite e de
recuperação são aleatórios, têm validade e ficam no banco só como hash SHA-256:
quem lê o banco não consegue usá-los.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import time
from dataclasses import dataclass
from typing import Any

from werkzeug.security import check_password_hash, generate_password_hash

import banco
import registro

PAPEIS = ("admin", "gestor", "usuario")
ROTULOS_PAPEL = {"admin": "Administrador", "gestor": "Gestor", "usuario": "Usuário"}

# O que cada papel pode fazer. A checagem é sempre feita no servidor.
PERMISSOES: dict[str, frozenset[str]] = {
    "usuario": frozenset({
        "consultar_previsao", "localidades_proprias", "eventos_proprios",
        "preferencias", "notificacoes_proprias", "historico",
    }),
    "gestor": frozenset({
        "consultar_previsao", "localidades_proprias", "eventos_proprios",
        "preferencias", "notificacoes_proprias", "historico",
        "localidades_autorizadas", "eventos_autorizados", "riscos", "relatorios",
    }),
}
PERMISSOES["admin"] = frozenset({
    *PERMISSOES["gestor"], "contas", "assinantes", "regras", "configuracoes",
    "auditoria", "saude", "todas_localidades",
})

TAMANHO_MINIMO_SENHA = 10
MAX_FALHAS = 5
BLOQUEIO_S = 15 * 60
VALIDADE_S = {"convite": 72 * 3600, "recuperacao": 3600}
# Hash usado quando o e-mail não existe, para o tempo de resposta não revelar isso.
_HASH_FICTICIO = generate_password_hash(secrets.token_hex(16))


class ErroConta(ValueError):
    """Dado de conta inválido; a mensagem é para o usuário."""


class LoginRecusado(Exception):
    """E-mail ou senha incorretos, conta inativa ou bloqueada."""


@dataclass(frozen=True)
class Conta:
    id: int
    nome: str
    email: str
    papel: str
    ativo: bool
    perfil_uso: str
    fuso: str
    receber_email: bool
    sessao_geracao: int

    @property
    def rotulo_papel(self) -> str:
        return ROTULOS_PAPEL[self.papel]

    def pode(self, permissao: str) -> bool:
        return permissao in PERMISSOES.get(self.papel, frozenset())

    @property
    def admin(self) -> bool:
        return self.papel == "admin"


def _de_linha(linha: sqlite3.Row | None) -> Conta | None:
    if linha is None:
        return None
    return Conta(
        id=linha["id"], nome=linha["nome"], email=linha["email"], papel=linha["papel"],
        ativo=bool(linha["ativo"]), perfil_uso=linha["perfil_uso"], fuso=linha["fuso"],
        receber_email=bool(linha["receber_email"]), sessao_geracao=linha["sessao_geracao"],
    )


# --- Validação -------------------------------------------------------------
def validar_senha(senha: str, email: str = "") -> None:
    if len(senha or "") < TAMANHO_MINIMO_SENHA:
        raise ErroConta(f"A senha precisa ter pelo menos {TAMANHO_MINIMO_SENHA} caracteres.")
    if len(set(senha)) < 4:
        raise ErroConta("A senha precisa ter caracteres variados.")
    if email and senha.lower() == email.lower():
        raise ErroConta("A senha não pode ser igual ao e-mail.")


def _validar_dados(nome: str, email: str, papel: str) -> tuple[str, str]:
    from pipeline import REGEX_EMAIL, TAMANHO_MAXIMO_EMAIL, TAMANHO_MAXIMO_NOME

    nome, email = (nome or "").strip(), (email or "").strip().lower()
    if not nome or len(nome) > TAMANHO_MAXIMO_NOME or not nome.isprintable():
        raise ErroConta(f"Informe um nome com até {TAMANHO_MAXIMO_NOME} caracteres.")
    if len(email) > TAMANHO_MAXIMO_EMAIL or not REGEX_EMAIL.fullmatch(email):
        raise ErroConta("Informe um e-mail válido.")
    if papel not in PAPEIS:
        raise ErroConta("Papel inválido.")
    return nome, email


# --- Consulta --------------------------------------------------------------
def obter(conn: sqlite3.Connection, conta_id: int) -> Conta | None:
    return _de_linha(conn.execute("SELECT * FROM contas WHERE id = ?", (conta_id,)).fetchone())


def por_email(conn: sqlite3.Connection, email: str) -> Conta | None:
    return _de_linha(
        conn.execute("SELECT * FROM contas WHERE email = ?", ((email or "").strip(),)).fetchone()
    )


def listar(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT id, nome, email, papel, ativo, perfil_uso, ultimo_login_em, criado_em, "
        "senha_hash IS NOT NULL AS tem_senha FROM contas ORDER BY nome, email"
    ).fetchall()


def existe_admin(conn: sqlite3.Connection) -> bool:
    return conn.execute(
        "SELECT 1 FROM contas WHERE papel = 'admin' AND ativo = 1 AND senha_hash IS NOT NULL LIMIT 1"
    ).fetchone() is not None


def total(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM contas").fetchone()[0])


# --- Criação e alteração -----------------------------------------------------
def criar(
    conn: sqlite3.Connection,
    nome: str,
    email: str,
    papel: str = "usuario",
    senha: str | None = None,
    perfil_uso: str = "pessoal",
) -> int:
    """Cria a conta. Sem senha, ela só entra depois de usar o convite."""
    nome, email = _validar_dados(nome, email, papel)
    if senha is not None:
        validar_senha(senha, email)
    agora = banco.agora_utc()
    try:
        cursor = conn.execute(
            "INSERT INTO contas (nome, email, senha_hash, papel, perfil_uso, token_descadastro, "
            "criado_em, atualizado_em) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (nome, email, generate_password_hash(senha) if senha else None, papel, perfil_uso,
             secrets.token_urlsafe(32), agora, agora),
        )
    except sqlite3.IntegrityError as exc:
        if "contas.email" in str(exc):
            raise ErroConta("Já existe uma conta com este e-mail.") from exc
        raise
    return int(cursor.lastrowid)


def definir_senha(conn: sqlite3.Connection, conta_id: int, senha: str) -> None:
    """Troca a senha e encerra as outras sessões da conta."""
    linha = conn.execute("SELECT email FROM contas WHERE id = ?", (conta_id,)).fetchone()
    if linha is None:
        raise ErroConta("Conta não encontrada.")
    validar_senha(senha, linha["email"])
    conn.execute(
        "UPDATE contas SET senha_hash = ?, sessao_geracao = sessao_geracao + 1, falhas_login = 0, "
        "bloqueado_ate = NULL, atualizado_em = ? WHERE id = ?",
        (generate_password_hash(senha), banco.agora_utc(), conta_id),
    )


def alterar(conn: sqlite3.Connection, conta_id: int, **campos: Any) -> None:
    """Altera nome, papel, ativo, perfil_uso, fuso ou o consentimento de e-mail."""
    permitidos = {"nome", "papel", "ativo", "perfil_uso", "fuso", "receber_email"}
    desconhecidos = set(campos) - permitidos
    if desconhecidos:
        raise ValueError(f"Campos não alteráveis: {desconhecidos}")
    if "papel" in campos and campos["papel"] not in PAPEIS:
        raise ErroConta("Papel inválido.")
    if "nome" in campos:
        campos["nome"] = _validar_dados(campos["nome"], "a@a.com", "usuario")[0]
    if "receber_email" in campos:
        campos["receber_email"] = int(bool(campos["receber_email"]))
        campos["consentimento_email_em"] = banco.agora_utc() if campos["receber_email"] else None
    if "ativo" in campos:
        campos["ativo"] = int(bool(campos["ativo"]))
    if not campos:
        return
    campos["atualizado_em"] = banco.agora_utc()
    conn.execute(
        f"UPDATE contas SET {', '.join(f'{c} = ?' for c in campos)} WHERE id = ?",
        (*campos.values(), conta_id),
    )
    if "ativo" in campos or "papel" in campos:
        encerrar_sessoes(conn, conta_id)


def encerrar_sessoes(conn: sqlite3.Connection, conta_id: int) -> None:
    conn.execute(
        "UPDATE contas SET sessao_geracao = sessao_geracao + 1 WHERE id = ?", (conta_id,)
    )


def excluir(conn: sqlite3.Connection, conta_id: int) -> bool:
    """Exclui a conta e, em cascata, as localidades, eventos e tokens dela."""
    return conn.execute("DELETE FROM contas WHERE id = ?", (conta_id,)).rowcount > 0


def ultimo_admin(conn: sqlite3.Connection, conta_id: int) -> bool:
    """Indica se a conta é o único administrador ativo (que não pode sair)."""
    outros = conn.execute(
        "SELECT COUNT(*) FROM contas WHERE papel = 'admin' AND ativo = 1 AND id != ?", (conta_id,)
    ).fetchone()[0]
    conta = obter(conn, conta_id)
    return bool(conta and conta.admin and conta.ativo and outros == 0)


# --- Login -----------------------------------------------------------------
def autenticar(conn: sqlite3.Connection, email: str, senha: str) -> Conta:
    """Confere e-mail e senha. Levanta LoginRecusado com mensagem genérica.

    Depois de MAX_FALHAS erros seguidos, a conta fica bloqueada por BLOQUEIO_S.
    """
    linha = conn.execute(
        "SELECT * FROM contas WHERE email = ?", ((email or "").strip(),)
    ).fetchone()
    if linha is None or not linha["senha_hash"]:
        check_password_hash(_HASH_FICTICIO, senha or "")
        raise LoginRecusado("E-mail ou senha incorretos.")
    agora = time.time()
    if linha["bloqueado_ate"] and linha["bloqueado_ate"] > agora:
        raise LoginRecusado("Conta bloqueada temporariamente por excesso de tentativas. Tente mais tarde.")
    if not check_password_hash(linha["senha_hash"], senha or ""):
        falhas = linha["falhas_login"] + 1
        bloqueio = agora + BLOQUEIO_S if falhas >= MAX_FALHAS else None
        conn.execute(
            "UPDATE contas SET falhas_login = ?, bloqueado_ate = ? WHERE id = ?",
            (0 if bloqueio else falhas, bloqueio, linha["id"]),
        )
        conn.commit()  # o registro da falha precisa valer mesmo com a exceção
        raise LoginRecusado("E-mail ou senha incorretos.")
    if not linha["ativo"]:
        raise LoginRecusado("Esta conta está desativada.")
    conn.execute(
        "UPDATE contas SET falhas_login = 0, bloqueado_ate = NULL, ultimo_login_em = ? WHERE id = ?",
        (banco.agora_utc(), linha["id"]),
    )
    return _de_linha(linha)  # type: ignore[return-value]


# --- Tokens com validade ----------------------------------------------------
def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def emitir_token(conn: sqlite3.Connection, conta_id: int, finalidade: str) -> str:
    """Gera um token de uso único. Os anteriores da mesma finalidade deixam de valer."""
    if finalidade not in VALIDADE_S:
        raise ValueError(finalidade)
    conn.execute(
        "DELETE FROM tokens_conta WHERE conta_id = ? AND finalidade = ?", (conta_id, finalidade)
    )
    token = secrets.token_urlsafe(32)
    conn.execute(
        "INSERT INTO tokens_conta (conta_id, finalidade, token_hash, expira_em, criado_em) "
        "VALUES (?, ?, ?, ?, ?)",
        (conta_id, finalidade, _hash(token), time.time() + VALIDADE_S[finalidade], banco.agora_utc()),
    )
    return token


def conta_do_token(conn: sqlite3.Connection, token: str, finalidade: str) -> Conta | None:
    """Devolve a conta se o token for válido, não usado e não expirado."""
    linha = conn.execute(
        "SELECT conta_id FROM tokens_conta WHERE token_hash = ? AND finalidade = ? "
        "AND usado_em IS NULL AND expira_em > ?",
        (_hash(token or ""), finalidade, time.time()),
    ).fetchone()
    return obter(conn, linha["conta_id"]) if linha else None


def usar_token(conn: sqlite3.Connection, token: str, finalidade: str, nova_senha: str) -> Conta:
    """Define a senha com um token de convite ou recuperação e invalida o token."""
    conta = conta_do_token(conn, token, finalidade)
    if conta is None:
        raise ErroConta("Este link expirou ou já foi usado. Peça um novo.")
    definir_senha(conn, conta.id, nova_senha)
    conn.execute(
        "UPDATE tokens_conta SET usado_em = ? WHERE token_hash = ?", (banco.agora_utc(), _hash(token))
    )
    return conta


def conta_do_descadastro(conn: sqlite3.Connection, token: str) -> Conta | None:
    return _de_linha(
        conn.execute("SELECT * FROM contas WHERE token_descadastro = ?", (token or "",)).fetchone()
    )


def token_descadastro(conn: sqlite3.Connection, conta_id: int) -> str:
    return conn.execute(
        "SELECT token_descadastro FROM contas WHERE id = ?", (conta_id,)
    ).fetchone()[0]


# --- Auditoria -------------------------------------------------------------
def auditar(
    conn: sqlite3.Connection,
    conta_id: int | None,
    acao: str,
    alvo_tipo: str | None = None,
    alvo_id: Any = None,
    detalhes: Any = None,
    ip: str | None = None,
) -> None:
    """Registra uma ação relevante. Detalhes passam pelo mascaramento dos logs."""
    texto = None
    if detalhes is not None:
        texto = detalhes if isinstance(detalhes, str) else json.dumps(detalhes, ensure_ascii=False)
        texto = registro.sanitizar(texto)[:1000]
    conn.execute(
        "INSERT INTO logs_auditoria (conta_id, acao, alvo_tipo, alvo_id, detalhes, ip, criado_em) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (conta_id, acao, alvo_tipo, None if alvo_id is None else str(alvo_id), texto, ip,
         banco.agora_utc()),
    )


def auditoria(conn: sqlite3.Connection, limite: int = 200, acao: str | None = None) -> list[sqlite3.Row]:
    sql = (
        "SELECT a.*, c.nome AS conta_nome, c.email AS conta_email FROM logs_auditoria a "
        "LEFT JOIN contas c ON c.id = a.conta_id"
    )
    parametros: list[Any] = []
    if acao:
        sql += " WHERE a.acao = ?"
        parametros.append(acao)
    return conn.execute(sql + " ORDER BY a.id DESC LIMIT ?", (*parametros, limite)).fetchall()
