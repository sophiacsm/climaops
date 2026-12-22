"""Testes da leitura de configuração pelo .env."""

from __future__ import annotations

import importlib

import pytest

import config


@pytest.fixture
def recarregar(monkeypatch):
    """Recarrega config.py com o ambiente pedido e restaura tudo no final."""

    def executar(**variaveis):
        nomes = (
            "DIR_JSON", "CAMINHO_BANCO", "SMTP_REMETENTE", "SMTP_USUARIO", "SMTP_PORT",
            "APP_HOST", "APP_PORT", "URL_PUBLICA", "ADMIN_SENHA",
        )
        for nome in nomes:
            monkeypatch.setenv(nome, variaveis.get(nome, ""))
        return importlib.reload(config)

    yield executar
    monkeypatch.undo()
    importlib.reload(config)


def test_caminhos_padrao_ficam_na_raiz_do_projeto(recarregar):
    modulo = recarregar()
    assert modulo.DIR_JSON == modulo.RAIZ / "dados_json"
    assert modulo.CAMINHO_BANCO == modulo.RAIZ / "tempo.db"


def test_caminho_relativo_parte_da_raiz_e_nao_da_pasta_atual(recarregar, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    modulo = recarregar(DIR_JSON="dados", CAMINHO_BANCO="x/banco.db")
    assert modulo.DIR_JSON == modulo.RAIZ / "dados"
    assert modulo.CAMINHO_BANCO == modulo.RAIZ / "x" / "banco.db"


def test_caminho_absoluto_e_respeitado(recarregar, tmp_path):
    modulo = recarregar(DIR_JSON=str(tmp_path / "dados"))
    assert modulo.DIR_JSON == tmp_path / "dados"


def test_remetente_usa_o_usuario_se_estiver_em_branco(recarregar):
    assert recarregar(SMTP_USUARIO="conta@exemplo.com").SMTP_REMETENTE == "conta@exemplo.com"


def test_porta_padrao_do_smtp(recarregar):
    assert recarregar().SMTP_PORT == 587
    assert recarregar(SMTP_PORT="2525").SMTP_PORT == 2525


def test_aplicacao_web_so_local_por_padrao(recarregar):
    modulo = recarregar()
    assert modulo.APP_HOST == "127.0.0.1"
    assert modulo.URL_PUBLICA == "http://127.0.0.1:5000"
    assert modulo.ADMIN_SENHA is None


def test_url_publica_acompanha_a_porta_e_nao_termina_em_barra(recarregar):
    assert recarregar(APP_PORT="8080").URL_PUBLICA == "http://127.0.0.1:8080"
    assert recarregar(URL_PUBLICA="https://tempo.exemplo.com/").URL_PUBLICA == "https://tempo.exemplo.com"


@pytest.mark.parametrize(
    ("host", "remetente", "esperado"),
    [("smtp.a.b", "a@b.c", True), (None, "a@b.c", False), ("smtp.a.b", None, False)],
)
def test_smtp_configurado(monkeypatch, host, remetente, esperado):
    monkeypatch.setattr(config, "SMTP_HOST", host)
    monkeypatch.setattr(config, "SMTP_REMETENTE", remetente)
    assert config.smtp_configurado() is esperado
