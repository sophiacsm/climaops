"""Fixtures dos testes. Nenhum teste acessa a rede, o SMTP ou os dados reais."""

from __future__ import annotations

import copy
import json
import smtplib
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterator
from unittest.mock import MagicMock, Mock

import pytest
import requests

import alertas
import banco
import config
import registro

AMOSTRA = json.loads((Path(__file__).parent / "amostra.json").read_text(encoding="utf-8"))
# Momento coerente com a amostra: primeiro dia da previsão, em Juiz de Fora.
AGORA = datetime(2026, 11, 5, 19, 0, 0)
SENHA_TESTE = "senha-de-teste"


class RespostaFalsa:
    """Imita o que o código usa de requests.Response."""

    def __init__(
        self,
        status_code: int = 200,
        dados: Any = None,
        headers: dict[str, str] | None = None,
        text: str = "",
    ) -> None:
        self.status_code = status_code
        self._dados = dados
        self.headers = headers or {}
        self.text = text

    def json(self) -> Any:
        if self._dados is None:
            raise ValueError("não é JSON")
        return self._dados


@pytest.fixture(autouse=True)
def ambiente_isolado(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Usa pastas temporárias e ignora o que houver no .env da máquina."""
    monkeypatch.setattr(config, "DIR_JSON", tmp_path / "dados_json")
    monkeypatch.setattr(config, "CAMINHO_BANCO", tmp_path / "teste.db")
    monkeypatch.setattr(config, "DIR_BACKUPS", tmp_path / "backups")
    monkeypatch.setattr(config, "DIR_LOGS", tmp_path / "logs")
    monkeypatch.setattr(config, "LIMITE_DIARIO_API", None)
    monkeypatch.setattr(config, "DISCO_MINIMO_MB", 0)  # o disco real da máquina não decide os testes
    monkeypatch.setattr(config, "OPEN_METEO_ATIVO", False)
    for nome in ("VC_API_KEY", "SMTP_HOST", "SMTP_USUARIO", "SMTP_SENHA", "SMTP_REMETENTE",
                 "TELEGRAM_BOT_TOKEN"):
        monkeypatch.setattr(config, nome, None)
    monkeypatch.setattr(config, "ADMIN_SENHA", SENHA_TESTE)
    monkeypatch.setattr(config, "URL_PUBLICA", "https://tempo.exemplo.com")


@pytest.fixture(autouse=True)
def sem_rede(monkeypatch: pytest.MonkeyPatch) -> None:
    """Faz qualquer teste falhar se tentar usar a rede sem um mock explícito."""

    def proibido(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("Teste tentou acessar a rede sem mock.")

    monkeypatch.setattr(requests, "get", proibido)
    monkeypatch.setattr(requests, "post", proibido)
    monkeypatch.setattr(smtplib, "SMTP", proibido)
    monkeypatch.setattr(smtplib, "SMTP_SSL", proibido)


@pytest.fixture(autouse=True)
def fechar_logs() -> Iterator[None]:
    """Fecha os arquivos de log ao fim do teste (no Windows, arquivo aberto não sai)."""
    yield
    registro.encerrar()


@pytest.fixture(autouse=True)
def esperas(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Registra as esperas em vez de esperar de verdade."""
    registradas: list[float] = []
    monkeypatch.setattr("time.sleep", registradas.append)
    return registradas


@pytest.fixture
def amostra() -> dict[str, Any]:
    """Resposta real da API (15 dias e 2 alertas oficiais), em cópia independente."""
    return copy.deepcopy(AMOSTRA)


@pytest.fixture
def api_falsa(monkeypatch: pytest.MonkeyPatch) -> Callable[..., Mock]:
    """Define, em ordem, o que requests.get devolve (ou levanta) a cada chamada."""

    def instalar(*respostas: Any) -> Mock:
        falso = Mock(side_effect=list(respostas))
        monkeypatch.setattr(requests, "get", falso)
        return falso

    return instalar


@pytest.fixture
def agora_fixo(monkeypatch: pytest.MonkeyPatch) -> datetime:
    """Congela o "agora" da cidade, para os alertas da amostra valerem sempre."""
    monkeypatch.setattr(alertas, "agora_local", lambda dados: AGORA)
    return AGORA


@pytest.fixture
def conn() -> Iterator[sqlite3.Connection]:
    with banco.abrir() as conexao:
        yield conexao


@pytest.fixture
def cidade_id(conn: sqlite3.Connection, amostra: dict[str, Any]) -> int:
    return banco.obter_ou_criar_cidade(conn, amostra, "Juiz de Fora,BR")


@pytest.fixture
def usuario(conn: sqlite3.Connection, cidade_id: int) -> sqlite3.Row:
    usuario_id = banco.adicionar_usuario(conn, "Ana", "ana@exemplo.com", cidade_id, confirmado=True)
    return banco.obter_usuario(conn, usuario_id)


@pytest.fixture
def smtp_falso(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Configura o SMTP e devolve um servidor falso que registra o que recebeu."""
    monkeypatch.setattr(config, "SMTP_HOST", "smtp.exemplo.com")
    monkeypatch.setattr(config, "SMTP_USUARIO", "conta@exemplo.com")
    monkeypatch.setattr(config, "SMTP_SENHA", "senha-de-teste")
    monkeypatch.setattr(config, "SMTP_REMETENTE", "alertas@exemplo.com")
    servidor = MagicMock()
    servidor.__enter__.return_value = servidor
    monkeypatch.setattr(smtplib, "SMTP", MagicMock(return_value=servidor))
    return servidor


# --- Fase 2: contas, localidades e previsão hora a hora -------------------------
AMOSTRA_HORAS = json.loads((Path(__file__).parent / "amostra_horas.json").read_text(encoding="utf-8"))
# Momento coerente com amostra_horas.json (coletada em 22/12/2026, Juiz de Fora).
AGORA_HORAS = datetime(2026, 12, 22, 12, 0, 0)
SENHA_CONTA = "Senha-forte-123"


@pytest.fixture
def amostra_horas() -> dict[str, Any]:
    return copy.deepcopy(AMOSTRA_HORAS)


@pytest.fixture
def criar_conta(conn: sqlite3.Connection) -> Callable[..., Any]:
    import contas

    def criar(email: str = "ana@exemplo.com", papel: str = "usuario", nome: str = "Ana",
              senha: str | None = SENHA_CONTA, **alteracoes: Any) -> Any:
        conta_id = contas.criar(conn, nome, email, papel, senha)
        if alteracoes:
            contas.alterar(conn, conta_id, **alteracoes)
        return contas.obter(conn, conta_id)

    return criar


@pytest.fixture
def cidade_horas(conn: sqlite3.Connection, amostra_horas: dict[str, Any]) -> int:
    """Cidade com a previsão real hora a hora (2 dias) e os avisos oficiais da amostra."""
    cidade = banco.salvar_resposta(conn, amostra_horas, "Juiz de Fora,BR", "amostra_horas.json",
                                   banco.agora_utc())
    conn.commit()
    return cidade


@pytest.fixture
def localidade_de(conn: sqlite3.Connection, cidade_horas: int) -> Callable[..., int]:
    import localidades

    def criar(conta: Any, nome: str = "Escola Central", categoria: str = "escola", **extra: Any) -> int:
        valores = localidades.validar({"nome": nome, "cidade": "Juiz de Fora", "categoria": categoria, **extra})
        return localidades.criar(conn, conta, valores, cidade_horas)

    return criar
