"""Testes do controle de consumo da API."""

from __future__ import annotations

import time

import pytest

import api_clima
import banco
import config
import consumo
import main
import pipeline
from conftest import RespostaFalsa


def uso() -> dict:
    with banco.abrir() as conn:
        linha = conn.execute("SELECT * FROM uso_api").fetchone()
    return dict(linha) if linha else {}


def test_download_registra_requisicao_e_custo(api_falsa, amostra):
    api_falsa(RespostaFalsa(dados=amostra))
    consumo.baixar("Juiz de Fora,BR")
    registro = uso()
    assert (registro["requisicoes"], registro["downloads_ok"], registro["falhas"]) == (1, 1, 0)
    assert registro["query_cost"] == amostra["queryCost"]


def test_novas_tentativas_contam_como_requisicoes(api_falsa, amostra):
    api_falsa(RespostaFalsa(503), RespostaFalsa(502), RespostaFalsa(dados=amostra))
    consumo.baixar("Lima")
    assert uso()["requisicoes"] == 3


def test_falha_de_rede_conta_tentativas(api_falsa):
    import requests

    api_falsa(*[requests.ConnectionError("x")] * config.MAX_TENTATIVAS)
    with pytest.raises(api_clima.ErroConexao):
        consumo.baixar("Lima")
    registro = uso()
    assert (registro["requisicoes"], registro["falhas"]) == (config.MAX_TENTATIVAS, 1)


def test_429_suspende_as_chamadas_seguintes(api_falsa):
    falso = api_falsa(*[RespostaFalsa(429)] * config.MAX_TENTATIVAS)
    with pytest.raises(api_clima.LimiteExcedido):
        consumo.baixar("Lima")
    assert uso()["limites_429"] == 1
    assert consumo.bloqueada_ate() is not None
    with pytest.raises(consumo.ConsumoSuspenso, match="suspensas até"):
        consumo.baixar("Lima")
    assert falso.call_count == config.MAX_TENTATIVAS  # a segunda nem chegou à rede


def test_suspensao_termina_depois_da_pausa(api_falsa, amostra, monkeypatch):
    consumo.suspender(minutos=15)
    api_falsa(RespostaFalsa(dados=amostra))
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 16 * 60)
    assert consumo.baixar("Lima") == amostra


def test_teto_diario(api_falsa, amostra, monkeypatch):
    monkeypatch.setattr(config, "LIMITE_DIARIO_API", 2)
    falso = api_falsa(RespostaFalsa(dados=amostra), RespostaFalsa(dados=amostra))
    consumo.baixar("Lima")
    consumo.baixar("Quito")
    with pytest.raises(consumo.ConsumoSuspenso, match="teto diário"):
        consumo.baixar("Bogota")
    assert falso.call_count == 2


def test_suspensao_e_um_limite_excedido():
    """O --todas já para ao ver LimiteExcedido; a suspensão local entra na mesma regra."""
    assert issubclass(consumo.ConsumoSuspenso, api_clima.LimiteExcedido)


def test_cache_conta_como_uso_do_cache(api_falsa, amostra):
    api_falsa(RespostaFalsa(dados=amostra))
    pipeline.processar_cidade("Lima", enviar_alertas=False)
    pipeline.processar_cidade("Lima", enviar_alertas=False)
    registro = uso()
    assert (registro["downloads_ok"], registro["usos_cache"]) == (1, 1)


def test_cache_continua_servindo_durante_a_suspensao(api_falsa, amostra):
    api_falsa(RespostaFalsa(dados=amostra))
    pipeline.processar_cidade("Lima", enviar_alertas=False)
    consumo.suspender()
    assert pipeline.processar_cidade("Lima", enviar_alertas=False).usou_cache


def test_todas_suspensa_nao_chama_a_api(api_falsa, amostra, capsys):
    with banco.abrir() as conn:
        cidade = banco.obter_ou_criar_cidade(conn, amostra, "Juiz de Fora,BR")
        banco.adicionar_usuario(conn, "Ana", "ana@exemplo.com", cidade, confirmado=True)
    falso = api_falsa()
    consumo.suspender()
    assert main.main(["--todas"]) == 1
    assert falso.call_count == 0
    assert "suspensas" in capsys.readouterr().err


def test_falha_ao_registrar_uso_nao_derruba_o_download(api_falsa, amostra, monkeypatch, caplog):
    import sqlite3
    from contextlib import contextmanager

    api_falsa(RespostaFalsa(dados=amostra))
    monkeypatch.setattr(consumo, "verificar", lambda: None)

    @contextmanager
    def banco_travado():
        raise sqlite3.OperationalError("database is locked")
        yield  # pragma: no cover

    monkeypatch.setattr(banco, "abrir", banco_travado)
    assert consumo.baixar("Lima") == amostra
    assert "Não foi possível registrar o uso da API" in caplog.text
