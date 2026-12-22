"""Camada de provedores de dados meteorológicos.

A Visual Crossing continua como fonte principal (api_clima.py): previsão de 15 dias,
horas, condições atuais e avisos oficiais repassados (INMET). Este módulo:

* registra, num catálogo, cada fonte avaliada para o ClimaOps, com a situação de
  integração, os termos de uso e a atribuição exigida (mostrado na tela "Sobre");
* define a interface comum de um provedor de previsão (ProvedorPrevisao), que
  devolve os dados já no formato interno usado pelo banco (o da Visual Crossing);
* implementa a Open-Meteo como provedor opcional, desligado por padrão.

Só entram aqui endpoints conferidos na documentação oficial de cada fonte (ver
docs/FONTES_DE_DADOS.md). Fontes sem API pública documentada ficam no catálogo com
a situação "sem integração", sem raspagem de páginas.
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Protocol

import requests

import api_clima
import config

log = logging.getLogger("climaops.provedores")

ATIVA = "ativa"
OPCIONAL = "opcional"
AVALIADA = "avaliada"
SEM_INTEGRACAO = "sem_integracao"
ROTULOS_SITUACAO = {
    ATIVA: "Em uso",
    OPCIONAL: "Disponível, desligada por padrão",
    AVALIADA: "Avaliada, não integrada",
    SEM_INTEGRACAO: "Sem API pública documentada",
}


@dataclass(frozen=True)
class Fonte:
    chave: str
    nome: str
    papel: str
    situacao: str
    formato: str
    documentacao: str
    atribuicao: str
    termos: str


FONTES: tuple[Fonte, ...] = (
    Fonte(
        "visualcrossing", "Visual Crossing Weather", "Previsão de 15 dias, horas, condições atuais, "
        "observações de dias passados e avisos oficiais repassados (INMET).", ATIVA, "JSON (Timeline API)",
        "https://www.visualcrossing.com/resources/documentation/weather-api/timeline-weather-api/",
        config.ATRIBUICAO_COMPLETA,
        "Plano gratuito com cota diária. A atribuição é obrigatória e os dados brutos não podem ser "
        "redistribuídos publicamente.",
    ),
    Fonte(
        "open_meteo", "Open-Meteo", "Previsão alternativa (até 16 dias, horária e diária), para conferir "
        "a fonte principal.", OPCIONAL, "JSON", "https://open-meteo.com/en/docs",
        "Weather data by Open-Meteo.com (https://open-meteo.com/), licença CC BY 4.0",
        "Gratuita só para uso não comercial (sem assinaturas nem anúncios), até 10.000 chamadas por dia. "
        "Uso por empresa exige plano pago. Ligue OPEN_METEO_ATIVO só se o seu uso for não comercial.",
    ),
    Fonte(
        "inmet", "INMET — Alert-AS (RSS)", "Avisos meteorológicos oficiais.", AVALIADA,
        "RSS 2.0 com tabela HTML na descrição (não é CAP)", "https://apiprevmet3.inmet.gov.br/avisos/rss",
        "Fonte: INMET (Instituto Nacional de Meteorologia)",
        "Reprodução permitida citando a fonte. Os mesmos avisos já chegam pela Visual Crossing, com "
        "origem avisos.inmet.gov.br; a leitura direta do RSS fica para quando houver uma amostra validada.",
    ),
    Fonte(
        "cptec", "CPTEC/INPE — serviço XML", "Previsão de 4 a 7 dias por cidade e índice UV.", AVALIADA, "XML",
        "http://servicos.cptec.inpe.br/XML/", "Fonte: CPTEC/INPE",
        "Os termos proíbem uso comercial e reprodução sem autorização expressa do CPTEC/INPE. "
        "Não integrado: exigiria essa autorização.",
    ),
    Fonte(
        "cemaden", "CEMADEN", "Alertas de risco de desastres e pluviômetros.", SEM_INTEGRACAO,
        "Mapa interativo e painel de alertas (páginas web)", "https://www.gov.br/cemaden/pt-br",
        "Fonte: CEMADEN", "Conteúdo sob CC BY-ND 3.0. Não há API pública documentada; consulte o painel "
        "de alertas no site.",
    ),
    Fonte(
        "defesa_civil", "Defesa Civil (Defesa Civil Alerta)", "Alertas de emergência à população.",
        SEM_INTEGRACAO, "Cell broadcast e SMS para celulares",
        "https://www.gov.br/mdr/pt-br/assuntos/protecao-e-defesa-civil/defesa-civil-alerta",
        "Fonte: Defesa Civil", "Serviço enviado direto aos celulares pelas operadoras; não há feed público "
        "documentado para sistemas. Em emergências, siga a Defesa Civil (199).",
    ),
)


def catalogo() -> list[dict[str, Any]]:
    """Fontes para a tela "Sobre", com a situação efetiva da Open-Meteo."""
    lista = []
    for fonte in FONTES:
        situacao = fonte.situacao
        if fonte.chave == "open_meteo" and config.OPEN_METEO_ATIVO:
            situacao = ATIVA
        lista.append({**fonte.__dict__, "situacao": situacao, "situacao_rotulo": ROTULOS_SITUACAO[situacao]})
    return lista


# --- Interface comum ---------------------------------------------------------------
class ProvedorPrevisao(Protocol):
    chave: str
    atribuicao: str

    def buscar(self, latitude: float, longitude: float, dias: int = 15) -> dict[str, Any]:
        """Previsão no formato interno: {"timezone", "days": [{..., "hours": [...]}], "fonte"}."""
        ...


# --- Open-Meteo -------------------------------------------------------------------------
class OpenMeteo:
    """Previsão da Open-Meteo (https://open-meteo.com/en/docs), convertida ao formato interno."""

    chave = "open_meteo"
    URL = "https://api.open-meteo.com/v1/forecast"
    atribuicao = "Weather data by Open-Meteo.com (https://open-meteo.com/)"
    MAX_DIAS = 16
    HORARIAS = ("temperature_2m", "apparent_temperature", "precipitation", "precipitation_probability",
                "wind_speed_10m", "wind_gusts_10m", "uv_index", "visibility", "relative_humidity_2m")
    DIARIAS = ("temperature_2m_max", "temperature_2m_min", "precipitation_sum", "precipitation_probability_max",
               "wind_gusts_10m_max", "uv_index_max")
    # Nome na Open-Meteo -> nome no formato interno (o da Visual Crossing).
    MAPA_HORAS = {"temperature_2m": "temp", "apparent_temperature": "feelslike", "precipitation": "precip",
                  "precipitation_probability": "precipprob", "wind_speed_10m": "windspeed",
                  "wind_gusts_10m": "windgust", "uv_index": "uvindex", "relative_humidity_2m": "humidity"}
    MAPA_DIAS = {"temperature_2m_max": "tempmax", "temperature_2m_min": "tempmin", "precipitation_sum": "precip",
                 "precipitation_probability_max": "precipprob", "wind_gusts_10m_max": "windgust",
                 "uv_index_max": "uvindex"}

    def parametros(self, latitude: float, longitude: float, dias: int) -> dict[str, str]:
        return {
            "latitude": f"{latitude:.4f}", "longitude": f"{longitude:.4f}",
            "hourly": ",".join(self.HORARIAS), "daily": ",".join(self.DIARIAS),
            "timezone": "auto", "forecast_days": str(max(1, min(dias, self.MAX_DIAS))),
            "wind_speed_unit": "kmh",
        }

    def buscar(self, latitude: float, longitude: float, dias: int = 15) -> dict[str, Any]:
        """Uma requisição, sem repetição automática: é uma fonte de conferência, não a principal."""
        if not config.OPEN_METEO_ATIVO:
            raise api_clima.ErroAPI("A Open-Meteo está desligada (OPEN_METEO_ATIVO no .env).")
        try:
            resposta = requests.get(self.URL, params=self.parametros(latitude, longitude, dias),
                                    headers={"Accept-Encoding": "gzip"}, timeout=config.TIMEOUT_S)
        except requests.RequestException as exc:
            raise api_clima.ErroConexao(f"Não foi possível acessar a Open-Meteo ({type(exc).__name__}).") from exc
        if resposta.status_code == 429:
            raise api_clima.LimiteExcedido("Limite de uso da Open-Meteo atingido (HTTP 429).")
        if resposta.status_code >= 500:
            raise api_clima.ErroServidor(f"A Open-Meteo está com problemas (HTTP {resposta.status_code}).")
        try:
            dados = resposta.json()
        except ValueError as exc:
            raise api_clima.ErroAPI("A Open-Meteo devolveu uma resposta que não é JSON.") from exc
        if resposta.status_code != 200 or not isinstance(dados, dict) or dados.get("error"):
            motivo = dados.get("reason") if isinstance(dados, dict) else None
            raise api_clima.RequisicaoInvalida(f"A Open-Meteo recusou o pedido: {motivo or resposta.status_code}")
        return self.normalizar(dados)

    def normalizar(self, dados: dict[str, Any]) -> dict[str, Any]:
        """Converte para o formato interno. Visibilidade vem em metros e vira km."""
        horas_por_dia: dict[str, list[dict[str, Any]]] = OrderedDict()
        horarias = dados.get("hourly") or {}
        for i, momento in enumerate(horarias.get("time") or []):
            hora = {"datetime": f"{momento[11:16]}:00"}
            for origem, destino in self.MAPA_HORAS.items():
                hora[destino] = _posicao(horarias.get(origem), i)
            visibilidade = _posicao(horarias.get("visibility"), i)
            hora["visibility"] = round(visibilidade / 1000, 1) if visibilidade is not None else None
            horas_por_dia.setdefault(momento[:10], []).append(hora)
        diarias = dados.get("daily") or {}
        dias = []
        for i, data in enumerate(diarias.get("time") or []):
            dia: dict[str, Any] = {"datetime": data, "source": "fcst"}
            for origem, destino in self.MAPA_DIAS.items():
                dia[destino] = _posicao(diarias.get(origem), i)
            dia["hours"] = horas_por_dia.get(data, [])
            dias.append(dia)
        return {"timezone": dados.get("timezone"), "latitude": dados.get("latitude"),
                "longitude": dados.get("longitude"), "days": dias, "fonte": self.chave,
                "atribuicao": self.atribuicao}


def _posicao(lista: Any, indice: int) -> Any:
    if not isinstance(lista, list) or indice >= len(lista):
        return None
    return lista[indice]


def provedor_alternativo() -> OpenMeteo | None:
    """A Open-Meteo, se o administrador a ligou no .env (uso não comercial)."""
    return OpenMeteo() if config.OPEN_METEO_ATIVO else None


def comparar(principal: dict[str, Any], alternativa: dict[str, Any]) -> list[dict[str, Any]]:
    """Diferença diária entre duas previsões (máxima, mínima e chuva), para conferência.

    Não é métrica de precisão: duas previsões não substituem a observação.
    """
    outra = {d.get("datetime"): d for d in alternativa.get("days") or []}
    linhas = []
    for dia in principal.get("days") or []:
        par = outra.get(dia.get("datetime"))
        if par is None:
            continue
        linha: dict[str, Any] = {"data": dia.get("datetime")}
        for campo in ("tempmax", "tempmin", "precip"):
            a, b = dia.get(campo), par.get(campo)
            linha[campo] = (a, b, None if a is None or b is None else round(a - b, 1))
        linhas.append(linha)
    return linhas
