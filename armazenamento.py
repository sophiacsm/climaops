"""Gravação das respostas da API em JSON e cache baseado nesses arquivos."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

import config

FORMATO_CARIMBO = "%Y%m%d_%H%M%S"
REGEX_CARIMBO = r"\d{8}_\d{6}"
TAMANHO_MAXIMO_NOME = 80


class ErroArquivoJSON(ValueError):
    """Arquivo JSON ausente, corrompido ou em formato inesperado."""


# --- Nomes de arquivo ------------------------------------------------------
def _sem_acento(texto: str) -> str:
    decomposto = unicodedata.normalize("NFKD", texto)
    return "".join(c for c in decomposto if not unicodedata.combining(c))


def nome_cidade(cidade: str) -> str:
    """Converte a consulta em um nome seguro: 'São Paulo,BR' vira 'sao_paulo_br'.

    Se parte do nome se perderia na conversão (como em alfabetos não latinos), um
    hash é acrescentado, para que cidades diferentes nunca dividam o mesmo cache.
    """
    base = _sem_acento(cidade).strip().lower()
    nome = re.sub(r"[^a-z0-9]+", "_", base).strip("_")
    if nome and base.isascii() and len(nome) <= TAMANHO_MAXIMO_NOME:
        return nome
    resumo = hashlib.sha1(base.encode("utf-8")).hexdigest()[:10]
    return f"{nome[:TAMANHO_MAXIMO_NOME]}_{resumo}".strip("_")


def _so_alfanumericos(valor: str | date) -> str:
    return re.sub(r"[^0-9A-Za-z]", "", str(valor))


def _texto_periodo(inicio: str | date, fim: str | date | None) -> str:
    return f"{_so_alfanumericos(inicio)}-{_so_alfanumericos(fim or inicio)}"


def _nome_arquivo(
    cidade: str, inicio: str | date | None, fim: str | date | None, agora: datetime
) -> str:
    """Monta o nome do arquivo. O histórico leva o período e fica fora do cache."""
    partes = [nome_cidade(cidade)]
    if inicio:
        partes.append(_texto_periodo(inicio, fim))
    partes.append(agora.strftime(FORMATO_CARIMBO))
    return "_".join(partes) + ".json"


# --- Leitura e escrita -----------------------------------------------------
def salvar_json(
    dados: dict[str, Any],
    cidade: str,
    inicio: str | date | None = None,
    fim: str | date | None = None,
) -> Path:
    """Grava a resposta em dados_json/. A troca atômica evita arquivo pela metade."""
    config.DIR_JSON.mkdir(parents=True, exist_ok=True)
    caminho = config.DIR_JSON / _nome_arquivo(cidade, inicio, fim, datetime.now())
    temporario = caminho.with_suffix(".tmp")
    texto = json.dumps(dados, ensure_ascii=False, indent=2)
    temporario.write_text(texto, encoding="utf-8")
    temporario.replace(caminho)
    return caminho


def carregar_json(caminho: str | Path) -> dict[str, Any]:
    """Lê um JSON salvo. Aceita arquivos com BOM, comuns no Windows."""
    try:
        dados = json.loads(Path(caminho).read_text(encoding="utf-8-sig"))
    except OSError as exc:
        raise ErroArquivoJSON(f"Não foi possível ler {caminho}: {exc.strerror}.") from exc
    except ValueError as exc:
        raise ErroArquivoJSON(f"{caminho} não contém um JSON válido.") from exc
    if not isinstance(dados, dict):
        raise ErroArquivoJSON(f"{caminho} não contém uma resposta da API.")
    return dados


# --- Cache -----------------------------------------------------------------
def _carimbo_do_nome(nome: str) -> datetime | None:
    achado = re.search(rf"_({REGEX_CARIMBO})\.json$", nome)
    if not achado:
        return None
    try:
        return datetime.strptime(achado.group(1), FORMATO_CARIMBO)
    except ValueError:
        return None


def data_coleta(caminho: str | Path) -> datetime:
    """Devolve quando o dado foi coletado: pelo nome do arquivo ou, senão, pela data dele."""
    caminho = Path(caminho)
    carimbo = _carimbo_do_nome(caminho.name)
    if carimbo:
        return carimbo
    return datetime.fromtimestamp(caminho.stat().st_mtime).replace(microsecond=0)


def json_recente(cidade: str, minutos: int) -> Path | None:
    """Devolve o JSON mais novo da cidade com menos de `minutos`, se houver."""
    nome = nome_cidade(cidade)
    # O nome exato evita que juiz_de_fora_* pegue juiz_de_fora_br_* ou um histórico.
    padrao = re.compile(rf"{re.escape(nome)}_{REGEX_CARIMBO}\.json")
    agora = datetime.now()
    validade = timedelta(minutes=minutos)
    for caminho in sorted(config.DIR_JSON.glob(f"{nome}_*.json"), reverse=True):
        if not padrao.fullmatch(caminho.name):
            continue
        carimbo = _carimbo_do_nome(caminho.name)
        if carimbo and timedelta(0) <= agora - carimbo < validade:
            return caminho
    return None


def obter_com_cache(
    cidade: str, baixar: Callable[[str], dict[str, Any]], minutos: int | None = None
) -> tuple[dict[str, Any], Path, bool]:
    """Reaproveita o JSON recente ou baixa um novo.

    Devolve (dados, caminho do JSON, usou_cache).
    """
    validade = config.CACHE_MINUTOS if minutos is None else minutos
    recente = json_recente(cidade, validade)
    if recente:
        try:
            return carregar_json(recente), recente, True
        except ErroArquivoJSON:
            pass  # cache corrompido: segue para um novo download
    dados = baixar(cidade)
    return dados, salvar_json(dados, cidade), False
