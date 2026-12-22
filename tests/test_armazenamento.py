"""Testes dos arquivos JSON e do cache."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest

import armazenamento
import config


def criar_arquivo(nome: str, dados: dict | None = None) -> Path:
    config.DIR_JSON.mkdir(parents=True, exist_ok=True)
    caminho = config.DIR_JSON / nome
    caminho.write_text(json.dumps(dados or {"days": []}), encoding="utf-8")
    return caminho


def carimbo(minutos_atras: float) -> str:
    momento = datetime.now() - timedelta(minutes=minutos_atras)
    return momento.strftime(armazenamento.FORMATO_CARIMBO)


# --- Nomes -----------------------------------------------------------------
@pytest.mark.parametrize(
    ("cidade", "esperado"),
    [
        ("Juiz de Fora,BR", "juiz_de_fora_br"),
        ("Juiz de Fora, BR", "juiz_de_fora_br"),
        ("São Paulo", "sao_paulo"),
        ("  Goiânia ", "goiania"),
        ("../../segredo", "segredo"),
    ],
)
def test_nome_cidade_sem_acento(cidade, esperado):
    assert armazenamento.nome_cidade(cidade) == esperado


def test_nomes_nao_latinos_nao_colidem():
    moscou = armazenamento.nome_cidade("Москва, RU")
    kiev = armazenamento.nome_cidade("Киев, RU")
    assert moscou != kiev
    assert re.fullmatch(r"[a-z0-9_]+", moscou)


def test_nome_longo_e_limitado():
    assert len(armazenamento.nome_cidade("a" * 500)) < 100


# --- Leitura e escrita -----------------------------------------------------
def test_salvar_json_usa_o_nome_e_o_formato_pedidos(amostra):
    caminho = armazenamento.salvar_json(amostra, "São Paulo")
    assert caminho.parent == config.DIR_JSON
    assert re.fullmatch(r"sao_paulo_\d{8}_\d{6}\.json", caminho.name)
    texto = caminho.read_text(encoding="utf-8")
    assert "possíveis" in texto  # ensure_ascii=False
    assert "\\u" not in texto
    assert texto.startswith('{\n  "')  # indentado


def test_salvar_nao_deixa_arquivo_temporario(amostra):
    armazenamento.salvar_json(amostra, "Lima")
    assert not list(config.DIR_JSON.glob("*.tmp"))


def test_carregar_recupera_o_que_foi_salvo(amostra):
    caminho = armazenamento.salvar_json(amostra, "Lima")
    assert armazenamento.carregar_json(caminho) == amostra


def test_carregar_aceita_bom(tmp_path):
    caminho = tmp_path / "bom.json"
    caminho.write_text('{"a": 1}', encoding="utf-8-sig")
    assert armazenamento.carregar_json(caminho) == {"a": 1}


@pytest.mark.parametrize("conteudo", ["{quebrado", "[1, 2]", ""])
def test_carregar_recusa_conteudo_invalido(tmp_path, conteudo):
    caminho = tmp_path / "ruim.json"
    caminho.write_text(conteudo, encoding="utf-8")
    with pytest.raises(armazenamento.ErroArquivoJSON):
        armazenamento.carregar_json(caminho)


def test_carregar_recusa_arquivo_inexistente(tmp_path):
    with pytest.raises(armazenamento.ErroArquivoJSON):
        armazenamento.carregar_json(tmp_path / "nao_existe.json")


# --- json_recente ----------------------------------------------------------
def test_recente_sem_pasta_ou_sem_arquivo():
    assert armazenamento.json_recente("Lima", 60) is None


def test_recente_dentro_da_validade():
    caminho = criar_arquivo(f"lima_{carimbo(59)}.json")
    assert armazenamento.json_recente("Lima", 60) == caminho


def test_recente_fora_da_validade():
    criar_arquivo(f"lima_{carimbo(61)}.json")
    assert armazenamento.json_recente("Lima", 60) is None


def test_recente_escolhe_o_mais_novo():
    criar_arquivo(f"lima_{carimbo(30)}.json")
    novo = criar_arquivo(f"lima_{carimbo(5)}.json")
    assert armazenamento.json_recente("Lima", 60) == novo


def test_recente_ignora_data_no_futuro():
    criar_arquivo(f"lima_{carimbo(-120)}.json")
    assert armazenamento.json_recente("Lima", 60) is None


def test_recente_nao_confunde_cidades_com_prefixo_igual():
    criar_arquivo(f"juiz_de_fora_br_{carimbo(1)}.json")
    assert armazenamento.json_recente("juiz de fora", 60) is None


def test_recente_ignora_arquivo_de_historico(amostra):
    armazenamento.salvar_json(amostra, "Lima", "2024-01-01", "2024-01-05")
    assert armazenamento.json_recente("Lima", 60) is None


# --- data_coleta -----------------------------------------------------------
def test_data_coleta_vem_do_nome_do_arquivo(tmp_path):
    caminho = tmp_path / "lima_20240102_030405.json"
    caminho.write_text("{}", encoding="utf-8")
    assert armazenamento.data_coleta(caminho) == datetime(2024, 1, 2, 3, 4, 5)


def test_data_coleta_sem_carimbo_usa_a_data_do_arquivo(tmp_path):
    caminho = tmp_path / "qualquer.json"
    caminho.write_text("{}", encoding="utf-8")
    assert abs(armazenamento.data_coleta(caminho) - datetime.now()) < timedelta(minutes=1)


# --- Cache -----------------------------------------------------------------
def test_cache_baixa_na_primeira_e_reaproveita_na_segunda(amostra):
    baixar = Mock(return_value=amostra)
    dados1, caminho1, cache1 = armazenamento.obter_com_cache("Lima", baixar)
    dados2, caminho2, cache2 = armazenamento.obter_com_cache("Lima", baixar)
    assert (cache1, cache2) == (False, True)
    assert caminho1 == caminho2
    assert dados1 == dados2 == amostra
    assert baixar.call_count == 1


def test_cache_vencido_baixa_de_novo(amostra):
    criar_arquivo(f"lima_{carimbo(90)}.json")
    baixar = Mock(return_value=amostra)
    _, _, usou_cache = armazenamento.obter_com_cache("Lima", baixar)
    assert usou_cache is False
    assert baixar.call_count == 1


def test_cache_corrompido_baixa_de_novo(amostra):
    caminho = criar_arquivo(f"lima_{carimbo(1)}.json")
    caminho.write_text("{quebrado", encoding="utf-8")
    baixar = Mock(return_value=amostra)
    dados, _, usou_cache = armazenamento.obter_com_cache("Lima", baixar)
    assert usou_cache is False
    assert dados == amostra
