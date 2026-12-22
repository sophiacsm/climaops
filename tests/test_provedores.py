"""Camada de provedores: catálogo de fontes e a Open-Meteo (opcional)."""

from __future__ import annotations

import pytest

import api_clima
import config
import provedores
from conftest import RespostaFalsa

# Formato da resposta documentada em https://open-meteo.com/en/docs (hourly/daily com "time").
RESPOSTA = {
    "latitude": -21.76, "longitude": -43.35, "timezone": "America/Sao_Paulo",
    "hourly": {
        "time": ["2026-12-22T00:00", "2026-12-22T01:00", "2026-12-23T00:00"],
        "temperature_2m": [21.0, 20.5, 22.0], "apparent_temperature": [22.0, 21.0, 23.5],
        "precipitation": [0.0, 1.2, None], "precipitation_probability": [10, 60, 30],
        "wind_speed_10m": [5.0, 7.0, 4.0], "wind_gusts_10m": [12.0, 20.0, 9.0],
        "uv_index": [0, 0, 0], "visibility": [24000, 8000, None], "relative_humidity_2m": [80, 85, 70],
    },
    "daily": {
        "time": ["2026-12-22", "2026-12-23"],
        "temperature_2m_max": [30.1, 31.0], "temperature_2m_min": [20.2, 21.0],
        "precipitation_sum": [3.4, 0.0], "precipitation_probability_max": [80, 30],
        "wind_gusts_10m_max": [32.0, 25.0], "uv_index_max": [9.5, 10.0],
    },
}


def test_catalogo_tem_atribuicao_e_termos_de_todas_as_fontes():
    fontes = provedores.catalogo()
    assert [f["chave"] for f in fontes][0] == "visualcrossing"
    assert all(f["atribuicao"] and f["termos"] and f["documentacao"].startswith("http") for f in fontes)
    situacao = {f["chave"]: f["situacao"] for f in fontes}
    assert situacao["visualcrossing"] == provedores.ATIVA
    assert situacao["open_meteo"] == provedores.OPCIONAL  # desligada por padrão


def test_open_meteo_desligada_nao_faz_requisicao():
    assert provedores.provedor_alternativo() is None
    with pytest.raises(api_clima.ErroAPI, match="desligada"):
        provedores.OpenMeteo().buscar(-21.76, -43.35)  # sem_rede falharia se chamasse


def test_open_meteo_normaliza_para_o_formato_interno(monkeypatch, api_falsa):
    monkeypatch.setattr(config, "OPEN_METEO_ATIVO", True)
    falso = api_falsa(RespostaFalsa(dados=RESPOSTA))
    dados = provedores.provedor_alternativo().buscar(-21.76, -43.35, dias=30)
    url, = falso.call_args.args
    parametros = falso.call_args.kwargs["params"]
    assert url == "https://api.open-meteo.com/v1/forecast"
    assert parametros["forecast_days"] == "16"  # o máximo documentado
    assert parametros["wind_speed_unit"] == "kmh" and parametros["timezone"] == "auto"
    hoje, amanha = dados["days"]
    assert (hoje["datetime"], hoje["tempmax"], hoje["tempmin"], hoje["precip"], hoje["precipprob"]) == \
        ("2026-12-22", 30.1, 20.2, 3.4, 80)
    assert hoje["source"] == "fcst"  # previsão nunca vira observação
    assert [h["datetime"] for h in hoje["hours"]] == ["00:00:00", "01:00:00"]
    assert hoje["hours"][1]["visibility"] == 8.0  # metros -> km
    assert hoje["hours"][1]["feelslike"] == 21.0 and hoje["hours"][1]["windgust"] == 20.0
    assert amanha["hours"][0]["precip"] is None and amanha["hours"][0]["visibility"] is None
    assert dados["atribuicao"].startswith("Weather data by Open-Meteo.com")


@pytest.mark.parametrize(("resposta", "erro"), [
    (RespostaFalsa(429), api_clima.LimiteExcedido),
    (RespostaFalsa(503), api_clima.ErroServidor),
    (RespostaFalsa(400, dados={"error": True, "reason": "Latitude must be in range"}), api_clima.RequisicaoInvalida),
])
def test_open_meteo_erros(monkeypatch, api_falsa, resposta, erro):
    monkeypatch.setattr(config, "OPEN_METEO_ATIVO", True)
    falso = api_falsa(resposta)
    with pytest.raises(erro):
        provedores.OpenMeteo().buscar(-21.76, -43.35)
    assert falso.call_count == 1  # sem repetição automática


def test_comparar_mostra_diferenca_sem_chamar_de_precisao():
    principal = {"days": [{"datetime": "2026-12-22", "tempmax": 30.6, "tempmin": 20.2, "precip": 0.6}]}
    alternativa = provedores.OpenMeteo().normalizar(RESPOSTA)
    [linha] = provedores.comparar(principal, alternativa)
    assert linha["tempmax"] == (30.6, 30.1, 0.5)
    assert linha["precip"] == (0.6, 3.4, -2.8)
