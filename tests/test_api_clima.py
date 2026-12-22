"""Testes do acesso à API: URL, parâmetros, novas tentativas e mensagens de erro."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from email.utils import format_datetime

import pytest
import requests

import api_clima
import config
from conftest import RespostaFalsa

TEXTO_400_CIDADE = "Bad API Request:No valid locations could be determined from the input"
TEXTO_400_GZIP = "Bad API Request:Anonymous requests require gzip response support."


# --- URL e parâmetros ------------------------------------------------------
def test_url_codifica_espaco_e_mantem_virgula():
    url = api_clima.montar_url("Juiz de Fora,BR")
    assert url == f"{config.URL_API}/Juiz%20de%20Fora,BR/next14days"


def test_url_final_enviada_preserva_espaco_e_virgula():
    url = api_clima.montar_url("Juiz de Fora,BR")
    preparada = requests.Request("GET", url, params=api_clima.montar_parametros()).prepare()
    assert "/timeline/Juiz%20de%20Fora,BR/next14days?" in preparada.url


def test_url_codifica_acento_e_barra():
    url = api_clima.montar_url("São Paulo/x")
    assert url.endswith("/S%C3%A3o%20Paulo%2Fx/next14days")


def test_url_com_periodo_e_data_unica():
    assert api_clima.montar_url("Lima", "2024-01-01", "2024-01-05").endswith(
        "/Lima/2024-01-01/2024-01-05"
    )
    assert api_clima.montar_url("Lima", date(2024, 1, 1)).endswith("/Lima/2024-01-01")


def test_url_recusa_data_final_sem_inicial():
    with pytest.raises(ValueError):
        api_clima.montar_url("Lima", fim="2024-01-05")


def test_parametros_obrigatorios_sem_chave():
    parametros = api_clima.montar_parametros()
    assert parametros["unitGroup"] == "metric"
    assert parametros["lang"] == "pt"
    assert parametros["include"] == "days,hours,current,alerts"
    assert parametros["contentType"] == "json"
    assert "severerisk" in parametros["elements"]
    assert "key" not in parametros


def test_chave_enviada_somente_se_existir(monkeypatch):
    monkeypatch.setattr(config, "VC_API_KEY", "minha-chave")
    assert api_clima.montar_parametros()["key"] == "minha-chave"


def test_requisicao_pede_gzip_e_tem_timeout(api_falsa, amostra):
    falso = api_falsa(RespostaFalsa(dados=amostra))
    assert api_clima.baixar_previsao("Lima") == amostra
    argumentos = falso.call_args.kwargs
    assert argumentos["headers"]["Accept-Encoding"] == "gzip"
    assert argumentos["timeout"] == config.TIMEOUT_S


def test_cidade_em_branco_nao_chama_a_api():
    with pytest.raises(api_clima.CidadeInvalida):
        api_clima.baixar_previsao("   ")  # o mock de sem_rede falharia se chamasse


# --- Novas tentativas ------------------------------------------------------
def test_429_tenta_de_novo_e_recupera(api_falsa, amostra, esperas):
    falso = api_falsa(RespostaFalsa(429), RespostaFalsa(dados=amostra))
    assert api_clima.baixar_previsao("Lima") == amostra
    assert falso.call_count == 2
    assert esperas == [1.0]


def test_429_respeita_retry_after(api_falsa, amostra, esperas):
    api_falsa(RespostaFalsa(429, headers={"Retry-After": "7"}), RespostaFalsa(dados=amostra))
    api_clima.baixar_previsao("Lima")
    assert esperas == [7.0]


def test_retry_after_tem_teto_de_30_segundos(api_falsa, amostra, esperas):
    api_falsa(RespostaFalsa(429, headers={"Retry-After": "3600"}), RespostaFalsa(dados=amostra))
    api_clima.baixar_previsao("Lima")
    assert esperas == [30.0]


def test_retry_after_como_data_http(api_falsa, amostra, esperas):
    alvo = datetime.now(timezone.utc) + timedelta(seconds=10)
    cabecalho = {"Retry-After": format_datetime(alvo, usegmt=True)}
    api_falsa(RespostaFalsa(429, headers=cabecalho), RespostaFalsa(dados=amostra))
    api_clima.baixar_previsao("Lima")
    assert 5 <= esperas[0] <= 10


def test_retry_after_invalido_usa_espera_exponencial(api_falsa, amostra, esperas):
    api_falsa(RespostaFalsa(429, headers={"Retry-After": "logo"}), RespostaFalsa(dados=amostra))
    api_clima.baixar_previsao("Lima")
    assert esperas == [1.0]


def test_429_desiste_depois_de_4_tentativas(api_falsa, esperas):
    falso = api_falsa(*[RespostaFalsa(429) for _ in range(4)])
    with pytest.raises(api_clima.LimiteExcedido, match="429"):
        api_clima.baixar_previsao("Lima")
    assert falso.call_count == 4
    assert esperas == [1.0, 2.0, 4.0]  # nunca espera depois da última tentativa


@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_5xx_tenta_de_novo_e_recupera(api_falsa, amostra, status):
    falso = api_falsa(RespostaFalsa(status), RespostaFalsa(dados=amostra))
    assert api_clima.baixar_previsao("Lima") == amostra
    assert falso.call_count == 2


def test_5xx_desiste_depois_de_4_tentativas(api_falsa):
    falso = api_falsa(*[RespostaFalsa(503) for _ in range(4)])
    with pytest.raises(api_clima.ErroServidor):
        api_clima.baixar_previsao("Lima")
    assert falso.call_count == 4


def test_falha_de_rede_tenta_de_novo(api_falsa, amostra):
    falso = api_falsa(requests.ConnectionError("sem rede"), RespostaFalsa(dados=amostra))
    assert api_clima.baixar_previsao("Lima") == amostra
    assert falso.call_count == 2


def test_falha_de_rede_nao_vaza_a_chave(api_falsa, monkeypatch):
    monkeypatch.setattr(config, "VC_API_KEY", "segredo123")
    erro = requests.ConnectionError("Max retries exceeded with url: /x?key=segredo123")
    api_falsa(*[erro for _ in range(4)])
    with pytest.raises(api_clima.ErroConexao) as capturado:
        api_clima.baixar_previsao("Lima")
    assert "segredo123" not in str(capturado.value)


# --- Mensagens de erro -----------------------------------------------------
def test_400_de_localidade_vira_cidade_invalida_sem_repetir(api_falsa):
    falso = api_falsa(RespostaFalsa(400, text=TEXTO_400_CIDADE))
    with pytest.raises(api_clima.CidadeInvalida, match="Atlantida"):
        api_clima.baixar_previsao("Atlantida")
    assert falso.call_count == 1


def test_400_por_outro_motivo_nao_culpa_a_cidade(api_falsa):
    api_falsa(RespostaFalsa(400, text=TEXTO_400_GZIP))
    with pytest.raises(api_clima.RequisicaoInvalida, match="gzip"):
        api_clima.baixar_previsao("Lima")


def test_401_tem_mensagem_clara_e_nao_repete(api_falsa):
    falso = api_falsa(RespostaFalsa(401))
    with pytest.raises(api_clima.NaoAutorizado, match="VC_API_KEY"):
        api_clima.baixar_previsao("Lima")
    assert falso.call_count == 1


def test_resposta_que_nao_e_json(api_falsa):
    api_falsa(RespostaFalsa(200, dados=None))
    with pytest.raises(api_clima.ErroAPI, match="não é JSON"):
        api_clima.baixar_previsao("Lima")


def test_json_em_formato_inesperado(api_falsa):
    api_falsa(RespostaFalsa(200, dados=[1, 2, 3]))
    with pytest.raises(api_clima.ErroAPI, match="formato inesperado"):
        api_clima.baixar_previsao("Lima")


# --- Exibição --------------------------------------------------------------
@pytest.mark.parametrize(
    ("valor", "unidade", "casas", "esperado"),
    [
        (None, "°C", 1, "—"),
        (23.456, "°C", 1, "23,5 °C"),
        (80, "%", 0, "80%"),
        (0, "mm", 1, "0,0 mm"),
        ("texto", "", 1, "texto"),
    ],
)
def test_formatar(valor, unidade, casas, esperado):
    assert api_clima.formatar(valor, unidade, casas) == esperado


def test_resumo_mostra_cinco_dias_e_atribuicao(amostra):
    resumo = api_clima.montar_resumo(amostra)
    assert "Juiz de Fora, MG, Brasil" in resumo
    assert "2026-11-09" in resumo
    assert "2026-11-10" not in resumo
    assert "Dados meteorológicos fornecidos por Visual Crossing Weather" in resumo
    assert "https://www.visualcrossing.com/" in resumo


def test_resumo_aceita_campos_nulos():
    dados = {
        "resolvedAddress": None,
        "currentConditions": None,
        "alerts": None,
        "days": [{"datetime": "2026-11-05", "tempmax": None, "conditions": None}],
    }
    assert "—" in api_clima.montar_resumo(dados)
    assert "Visual Crossing" in api_clima.montar_resumo({})


# --- Linha de comando ------------------------------------------------------
def test_cli_baixa_salva_e_na_segunda_vez_usa_cache(api_falsa, amostra, capsys):
    falso = api_falsa(RespostaFalsa(dados=amostra))
    assert api_clima.main([]) == 0
    assert "Origem: API" in capsys.readouterr().out
    assert api_clima.main([]) == 0
    saida = capsys.readouterr().out
    assert "Origem: cache" in saida
    assert "Visual Crossing" in saida
    assert falso.call_count == 1


def test_cli_com_datas_consulta_historico(api_falsa, amostra):
    falso = api_falsa(RespostaFalsa(dados=amostra))
    assert api_clima.main(["Lima", "2024-01-01", "2024-01-05"]) == 0
    assert falso.call_args.args[0].endswith("/Lima/2024-01-01/2024-01-05")
    nomes = [caminho.name for caminho in config.DIR_JSON.glob("*.json")]
    assert len(nomes) == 1 and nomes[0].startswith("lima_20240101-20240105_")


def test_cli_mostra_erro_e_devolve_codigo_1(api_falsa, capsys):
    api_falsa(RespostaFalsa(400, text=TEXTO_400_CIDADE))
    assert api_clima.main(["Atlantida"]) == 1
    assert "Cidade inválida" in capsys.readouterr().err
