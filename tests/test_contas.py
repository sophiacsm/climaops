"""Contas: senhas, bloqueio, tokens com validade, permissões e auditoria."""

from __future__ import annotations

import time

import pytest

import contas
from conftest import SENHA_CONTA


def test_senha_guardada_so_como_hash(conn, criar_conta):
    conta = criar_conta()
    hash_ = conn.execute("SELECT senha_hash FROM contas WHERE id = ?", (conta.id,)).fetchone()[0]
    assert SENHA_CONTA not in hash_
    assert hash_.startswith("scrypt:")


@pytest.mark.parametrize("senha", ["curta", "aaaaaaaaaaaa", "ana@exemplo.com"])
def test_senha_fraca_recusada(conn, senha):
    with pytest.raises(contas.ErroConta):
        contas.criar(conn, "Ana", "ana@exemplo.com", senha=senha)


def test_email_duplicado_ignora_maiusculas(conn, criar_conta):
    criar_conta()
    with pytest.raises(contas.ErroConta, match="Já existe"):
        contas.criar(conn, "Outra", "ANA@exemplo.com")


def test_dados_invalidos(conn):
    with pytest.raises(contas.ErroConta):
        contas.criar(conn, "", "ana@exemplo.com")
    with pytest.raises(contas.ErroConta):
        contas.criar(conn, "Ana", "sem-arroba")
    with pytest.raises(contas.ErroConta):
        contas.criar(conn, "Ana", "ana@exemplo.com", papel="root")


def test_autenticar(conn, criar_conta):
    criar_conta()
    conta = contas.autenticar(conn, "ana@exemplo.com", SENHA_CONTA)
    assert conta.nome == "Ana"
    assert conn.execute("SELECT ultimo_login_em FROM contas").fetchone()[0]


def test_mensagem_generica_para_email_inexistente_e_senha_errada(conn, criar_conta):
    criar_conta()
    with pytest.raises(contas.LoginRecusado) as a:
        contas.autenticar(conn, "ninguem@exemplo.com", SENHA_CONTA)
    with pytest.raises(contas.LoginRecusado) as b:
        contas.autenticar(conn, "ana@exemplo.com", "errada-errada")
    assert str(a.value) == str(b.value)


def test_bloqueio_apos_falhas_seguidas(conn, criar_conta):
    criar_conta()
    for _ in range(contas.MAX_FALHAS):
        with pytest.raises(contas.LoginRecusado):
            contas.autenticar(conn, "ana@exemplo.com", "errada-errada")
    with pytest.raises(contas.LoginRecusado, match="bloqueada"):
        contas.autenticar(conn, "ana@exemplo.com", SENHA_CONTA)
    conn.execute("UPDATE contas SET bloqueado_ate = ?", (time.time() - 1,))
    assert contas.autenticar(conn, "ana@exemplo.com", SENHA_CONTA)


def test_conta_desativada_nao_entra(conn, criar_conta):
    conta = criar_conta()
    contas.alterar(conn, conta.id, ativo=False)
    with pytest.raises(contas.LoginRecusado, match="desativada"):
        contas.autenticar(conn, "ana@exemplo.com", SENHA_CONTA)


def test_conta_sem_senha_nao_entra(conn, criar_conta):
    criar_conta(senha=None)
    with pytest.raises(contas.LoginRecusado):
        contas.autenticar(conn, "ana@exemplo.com", "")


def test_convite_define_senha_uma_vez(conn, criar_conta):
    conta = criar_conta(senha=None)
    token = contas.emitir_token(conn, conta.id, "convite")
    assert token not in str(conn.execute("SELECT * FROM tokens_conta").fetchall()[0][:])
    contas.usar_token(conn, token, "convite", "Nova-senha-456")
    assert contas.autenticar(conn, "ana@exemplo.com", "Nova-senha-456")
    with pytest.raises(contas.ErroConta, match="expirou ou já foi usado"):
        contas.usar_token(conn, token, "convite", "Outra-senha-789")


def test_token_expirado_e_de_outra_finalidade(conn, criar_conta):
    conta = criar_conta()
    token = contas.emitir_token(conn, conta.id, "recuperacao")
    assert contas.conta_do_token(conn, token, "convite") is None
    conn.execute("UPDATE tokens_conta SET expira_em = ?", (time.time() - 1,))
    assert contas.conta_do_token(conn, token, "recuperacao") is None


def test_novo_token_invalida_o_anterior(conn, criar_conta):
    conta = criar_conta()
    primeiro = contas.emitir_token(conn, conta.id, "recuperacao")
    segundo = contas.emitir_token(conn, conta.id, "recuperacao")
    assert contas.conta_do_token(conn, primeiro, "recuperacao") is None
    assert contas.conta_do_token(conn, segundo, "recuperacao").id == conta.id


def test_trocar_senha_encerra_sessoes(conn, criar_conta):
    conta = criar_conta()
    contas.definir_senha(conn, conta.id, "Outra-senha-789")
    assert contas.obter(conn, conta.id).sessao_geracao == conta.sessao_geracao + 1


def test_mudar_papel_encerra_sessoes(conn, criar_conta):
    conta = criar_conta()
    contas.alterar(conn, conta.id, papel="gestor")
    nova = contas.obter(conn, conta.id)
    assert nova.papel == "gestor" and nova.sessao_geracao > conta.sessao_geracao


def test_permissoes_por_papel(criar_conta):
    usuario = criar_conta()
    gestor = criar_conta("gestor@exemplo.com", "gestor")
    admin = criar_conta("admin@exemplo.com", "admin")
    assert usuario.pode("eventos_proprios") and not usuario.pode("relatorios")
    assert gestor.pode("relatorios") and not gestor.pode("contas")
    assert admin.pode("contas") and admin.pode("todas_localidades") and admin.admin


def test_ultimo_admin(conn, criar_conta):
    admin = criar_conta("admin@exemplo.com", "admin")
    assert contas.ultimo_admin(conn, admin.id)
    criar_conta("admin2@exemplo.com", "admin")
    assert not contas.ultimo_admin(conn, admin.id)


def test_consentimento_de_email_registra_data(conn, criar_conta):
    conta = criar_conta()
    contas.alterar(conn, conta.id, receber_email=True)
    linha = conn.execute("SELECT receber_email, consentimento_email_em FROM contas").fetchone()
    assert linha[0] == 1 and linha[1]
    contas.alterar(conn, conta.id, receber_email=False)
    assert conn.execute("SELECT consentimento_email_em FROM contas").fetchone()[0] is None


def test_auditoria_mascara_dados_sensiveis(conn, criar_conta):
    conta = criar_conta()
    contas.auditar(conn, conta.id, "teste", "conta", conta.id, {"email": "fulano@exemplo.com"})
    registro = contas.auditoria(conn)[0]
    assert registro["acao"] == "teste"
    assert "fulano@exemplo.com" not in registro["detalhes"]


def test_existe_admin_exige_senha(conn, criar_conta):
    criar_conta("admin@exemplo.com", "admin", senha=None)
    assert not contas.existe_admin(conn)
    criar_conta("admin2@exemplo.com", "admin")
    assert contas.existe_admin(conn)
