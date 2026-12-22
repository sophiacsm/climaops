"""Acesso à Timeline Weather API da Visual Crossing (retry, backoff, chave opcional)."""

from __future__ import annotations

import argparse
import sys
import time
from dataclasses import dataclass
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import quote

import requests

import armazenamento
import config

# A API recusa requisições anônimas sem suporte a gzip (HTTP 400).
CABECALHOS = {"Accept-Encoding": "gzip"}
STATUS_TEMPORARIOS = {429, 500, 502, 503, 504}


class ErroAPI(Exception):
    """Erro ao consultar a API, com mensagem pronta para mostrar ao usuário."""


class CidadeInvalida(ErroAPI):
    """HTTP 400 causado pela localidade informada."""


class RequisicaoInvalida(ErroAPI):
    """HTTP 400 por outro motivo (data ou parâmetro inválido, por exemplo)."""


class NaoAutorizado(ErroAPI):
    """HTTP 401: chave inválida ou recurso que exige conta."""


class LimiteExcedido(ErroAPI):
    """HTTP 429: limite de uso atingido, mesmo depois das novas tentativas."""


class ErroServidor(ErroAPI):
    """HTTP 5xx: falha do lado da API, mesmo depois das novas tentativas."""


class ErroConexao(ErroAPI):
    """Falha de rede ou tempo esgotado, mesmo depois das novas tentativas."""


@dataclass
class MetricasRequisicao:
    """Preenchida durante o download: quantas requisições HTTP foram feitas e o último status."""

    tentativas: int = 0
    status: int | None = None


# --- Montagem da requisição ------------------------------------------------
def _texto_data(valor: str | date) -> str:
    return quote(str(valor).strip(), safe="-:")


def montar_url(
    cidade: str, inicio: str | date | None = None, fim: str | date | None = None
) -> str:
    """Monta a URL com a localidade e o período no caminho."""
    if fim and not inicio:
        raise ValueError("Informe a data inicial para usar a data final.")
    local = quote(cidade.strip(), safe=",")
    if inicio and fim:
        periodo = f"{_texto_data(inicio)}/{_texto_data(fim)}"
    elif inicio:
        periodo = _texto_data(inicio)
    else:
        periodo = config.PERIODO_PREVISAO
    return f"{config.URL_API}/{local}/{periodo}"


def montar_parametros() -> dict[str, str]:
    """Monta a query string. A chave só é enviada se existir no .env."""
    parametros = dict(config.PARAMETROS_API)
    parametros["elements"] = ",".join(config.ELEMENTOS_API)
    if config.VC_API_KEY:
        parametros["key"] = config.VC_API_KEY
    return parametros


# --- Novas tentativas ------------------------------------------------------
def _ler_retry_after(resposta: requests.Response) -> float | None:
    """Lê o cabeçalho Retry-After, em segundos ou como data HTTP."""
    valor = resposta.headers.get("Retry-After")
    if not valor:
        return None
    try:
        return max(0.0, float(valor))
    except ValueError:
        pass
    try:
        alvo = parsedate_to_datetime(valor)
    except (TypeError, ValueError):
        return None
    if alvo.tzinfo is None:
        alvo = alvo.replace(tzinfo=timezone.utc)
    return max(0.0, (alvo - datetime.now(timezone.utc)).total_seconds())


def calcular_espera(tentativa: int, resposta: requests.Response | None = None) -> float:
    """Calcula a espera: Retry-After se houver, senão exponencial; sempre com teto."""
    retry_after = _ler_retry_after(resposta) if resposta is not None else None
    exponencial = config.ESPERA_BASE_S * 2 ** (tentativa - 1)
    espera = exponencial if retry_after is None else retry_after
    return min(espera, config.TETO_ESPERA_S)


def _erro_400(texto: str, cidade: str) -> ErroAPI:
    minusculo = texto.lower()
    if "location" in minusculo or "address" in minusculo:
        return CidadeInvalida(
            f'Cidade inválida: "{cidade}". Confira a grafia ou tente incluir o país, '
            'como em "Juiz de Fora,BR".'
        )
    return RequisicaoInvalida(f"A API recusou a requisição (HTTP 400): {texto}")


def _erro_da_resposta(resposta: requests.Response, cidade: str) -> ErroAPI:
    """Traduz o status HTTP em um erro com mensagem clara."""
    status = resposta.status_code
    texto = (resposta.text or "").strip()[:300]
    if status == 400:
        return _erro_400(texto, cidade)
    if status == 401:
        return NaoAutorizado(
            "A API recusou o acesso (HTTP 401): a chave VC_API_KEY é inválida ou "
            "este recurso exige uma conta."
        )
    if status == 429:
        return LimiteExcedido(
            "Limite de uso da API atingido (HTTP 429). Sem chave, o limite é "
            "compartilhado pelo IP público. Tente novamente mais tarde."
        )
    if status >= 500:
        return ErroServidor(f"A API está com problemas (HTTP {status}). Tente mais tarde.")
    return ErroAPI(f"Resposta inesperada da API (HTTP {status}): {texto}")


def _requisitar(
    url: str,
    parametros: dict[str, str],
    cidade: str,
    metricas: MetricasRequisicao | None = None,
) -> requests.Response:
    """Faz a requisição, repetindo em 429, 5xx e falhas de rede."""
    erro: ErroAPI = ErroAPI("A requisição não foi feita.")
    metricas = metricas if metricas is not None else MetricasRequisicao()
    for tentativa in range(1, config.MAX_TENTATIVAS + 1):
        resposta = None
        metricas.tentativas += 1
        try:
            resposta = requests.get(
                url, params=parametros, headers=CABECALHOS, timeout=config.TIMEOUT_S
            )
        except requests.RequestException as exc:
            # A mensagem original traz a URL, que pode conter a chave.
            erro = ErroConexao(f"Não foi possível acessar a API ({type(exc).__name__}).")
        else:
            metricas.status = resposta.status_code
            if resposta.status_code == 200:
                return resposta
            erro = _erro_da_resposta(resposta, cidade)
            if resposta.status_code not in STATUS_TEMPORARIOS:
                raise erro
        if tentativa < config.MAX_TENTATIVAS:
            time.sleep(calcular_espera(tentativa, resposta))
    raise erro


# --- Download --------------------------------------------------------------
def baixar_previsao(
    cidade: str,
    inicio: str | date | None = None,
    fim: str | date | None = None,
    metricas: MetricasRequisicao | None = None,
) -> dict[str, Any]:
    """Baixa a previsão da cidade. Com datas, consulta o histórico do período."""
    if not cidade or not cidade.strip():
        raise CidadeInvalida("Informe o nome de uma cidade.")
    resposta = _requisitar(
        montar_url(cidade, inicio, fim), montar_parametros(), cidade, metricas
    )
    try:
        dados = resposta.json()
    except ValueError as exc:
        raise ErroAPI("A API devolveu uma resposta que não é JSON.") from exc
    if not isinstance(dados, dict):
        raise ErroAPI("A API devolveu um JSON em formato inesperado.")
    return dados


# --- Exibição --------------------------------------------------------------
def formatar(valor: Any, unidade: str = "", casas: int = 1) -> str:
    """Formata um valor da API para exibição. Nulo vira um travessão."""
    if valor is None or isinstance(valor, bool):
        return "—"
    if isinstance(valor, (int, float)):
        texto = f"{valor:.{casas}f}".replace(".", ",")
    else:
        texto = str(valor)
    if not unidade:
        return texto
    return f"{texto}%" if unidade == "%" else f"{texto} {unidade}"


def _linha_do_dia(dia: dict[str, Any]) -> str:
    colunas = (
        f"{dia.get('datetime') or '—':<10}",
        f"máx {formatar(dia.get('tempmax'), '°C'):>8}",
        f"mín {formatar(dia.get('tempmin'), '°C'):>8}",
        f"chuva {formatar(dia.get('precip'), 'mm'):>8}",
        f"({formatar(dia.get('precipprob'), '%', 0):>4})",
        f"rajada {formatar(dia.get('windgust'), 'km/h'):>10}",
        str(dia.get("conditions") or "—"),
    )
    return "  ".join(colunas)


def montar_resumo(dados: dict[str, Any], dias: int = 5) -> str:
    """Monta o resumo em texto da previsão, sempre com a atribuição."""
    atual = dados.get("currentConditions") or {}
    alertas = dados.get("alerts") or []
    linhas = [
        f"Previsão para {dados.get('resolvedAddress') or '—'}",
        f"Agora: {formatar(atual.get('temp'), '°C')}, "
        f"sensação de {formatar(atual.get('feelslike'), '°C')}, "
        f"{atual.get('conditions') or '—'}",
        "",
        *(_linha_do_dia(dia) for dia in (dados.get("days") or [])[:dias]),
        "",
        f"Alertas oficiais ativos: {len(alertas)}",
        *(f"  - {alerta.get('event') or 'Alerta'}" for alerta in alertas),
        "",
        config.ATRIBUICAO_COMPLETA,
    ]
    return "\n".join(linhas)


def forcar_utf8() -> None:
    """Evita acentos corrompidos quando a saída é redirecionada no Windows."""
    for fluxo in (sys.stdout, sys.stderr):
        if hasattr(fluxo, "reconfigure"):
            fluxo.reconfigure(encoding="utf-8", errors="replace")


def _criar_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Baixa a previsão de uma cidade.")
    parser.add_argument("cidade", nargs="?", default=config.CIDADE_PADRAO)
    parser.add_argument("inicio", nargs="?", help="data inicial (AAAA-MM-DD)")
    parser.add_argument("fim", nargs="?", help="data final (AAAA-MM-DD)")
    return parser


def _obter_dados_cli(args: argparse.Namespace) -> dict[str, Any]:
    """Baixa o histórico pedido ou usa a previsão em cache, sempre salvando o JSON."""
    if args.inicio:
        dados = baixar_previsao(args.cidade, args.inicio, args.fim)
        armazenamento.salvar_json(dados, args.cidade, args.inicio, args.fim)
        return dados
    dados, caminho, usou_cache = armazenamento.obter_com_cache(args.cidade, baixar_previsao)
    origem = "cache" if usou_cache else "API"
    print(f"Origem: {origem} ({caminho.name})\n")
    return dados


def main(argv: list[str] | None = None) -> int:
    forcar_utf8()
    args = _criar_parser().parse_args(argv)
    try:
        dados = _obter_dados_cli(args)
    except ErroAPI as erro:
        print(f"Erro: {erro}", file=sys.stderr)
        return 1
    print(montar_resumo(dados))
    return 0


if __name__ == "__main__":
    sys.exit(main())
