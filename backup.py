"""Backup e restauração do banco SQLite.

Usa a API de backup do SQLite, que copia um retrato consistente mesmo com o banco
em uso, e confere a cópia com PRAGMA integrity_check antes de dar o backup por bom.
Os backups contêm nomes e e-mails: trate a pasta como dado pessoal.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import config

log = logging.getLogger("climaops.backup")

FORMATO_CARIMBO = "%Y%m%d_%H%M%S"
# Backups manuais ficam até alguém apagá-los; os automáticos entram na rotação.
MOTIVO_MANUAL = "manual"


class ErroBackup(Exception):
    """Backup ou restauração impossível; a mensagem explica o motivo."""


@dataclass(frozen=True)
class InfoBackup:
    caminho: Path
    criado_em: datetime
    motivo: str


def _uri_somente_leitura(caminho: Path) -> str:
    return f"{caminho.resolve().as_uri()}?mode=ro"


def _verificar_integridade(caminho: Path) -> None:
    conn = sqlite3.connect(_uri_somente_leitura(caminho), uri=True)
    try:
        resultado = conn.execute("PRAGMA integrity_check").fetchone()[0]
    except sqlite3.DatabaseError as exc:
        raise ErroBackup(f"{caminho.name} não é um banco SQLite válido.") from exc
    finally:
        conn.close()
    if resultado != "ok":
        raise ErroBackup(f"{caminho.name} falhou na verificação de integridade: {resultado}")


def _padrao(origem: Path) -> re.Pattern[str]:
    return re.compile(rf"{re.escape(origem.stem)}_(\d{{8}}_\d{{6}})(?:_(\d{{6}}))?_([a-z0-9_]+)\.db")


def _ler_nome(caminho: Path, origem: Path) -> InfoBackup | None:
    achado = _padrao(origem).fullmatch(caminho.name)
    if not achado:
        return None
    try:
        criado = datetime.strptime(achado.group(1), FORMATO_CARIMBO)
    except ValueError:
        return None
    # Os microssegundos ordenam backups do mesmo segundo; nomes antigos não os têm.
    criado = criado.replace(microsecond=int(achado.group(2) or 0))
    return InfoBackup(caminho, criado, achado.group(3))


def listar(origem: Path | None = None) -> list[InfoBackup]:
    """Lista os backups do banco, do mais novo para o mais antigo."""
    origem = Path(origem or config.CAMINHO_BANCO)
    if not config.DIR_BACKUPS.is_dir():
        return []
    infos = (_ler_nome(c, origem) for c in config.DIR_BACKUPS.glob(f"{origem.stem}_*.db"))
    return sorted((i for i in infos if i), key=lambda i: i.criado_em, reverse=True)


def ultimo(origem: Path | None = None) -> InfoBackup | None:
    lista = listar(origem)
    return lista[0] if lista else None


def _destino_livre(origem: Path, motivo: str) -> Path:
    """Nome com microssegundos: nunca reaproveita o nome de um backup já removido,
    o que faria um backup novo parecer antigo na rotação."""
    while True:
        agora = datetime.now()
        destino = config.DIR_BACKUPS / (
            f"{origem.stem}_{agora.strftime(FORMATO_CARIMBO)}_{agora.microsecond:06d}_{motivo}.db"
        )
        if not destino.exists():
            return destino


def criar(motivo: str = MOTIVO_MANUAL, origem: Path | None = None) -> Path:
    """Copia o banco para DIR_BACKUPS, confere a cópia e aplica a rotação."""
    origem = Path(origem or config.CAMINHO_BANCO)
    if not re.fullmatch(r"[a-z0-9_]+", motivo):
        raise ValueError(f"Motivo de backup inválido: {motivo!r}")
    if not origem.is_file():
        raise ErroBackup(f"O banco {origem.name} não existe.")
    config.DIR_BACKUPS.mkdir(parents=True, exist_ok=True)
    destino = _destino_livre(origem, motivo)
    temporario = destino.with_suffix(".tmp")
    fonte = sqlite3.connect(_uri_somente_leitura(origem), uri=True, timeout=30)
    copia = sqlite3.connect(temporario)
    try:
        fonte.backup(copia)
    finally:
        copia.close()
        fonte.close()
    try:
        _verificar_integridade(temporario)
    except ErroBackup:
        temporario.unlink(missing_ok=True)
        raise
    temporario.replace(destino)
    log.info("Backup criado: %s", destino.name)
    rotacionar(origem)
    return destino


def rotacionar(origem: Path | None = None) -> list[Path]:
    """Mantém só os BACKUPS_MANTIDOS automáticos mais novos. Manuais nunca saem."""
    automaticos = [i for i in listar(origem) if i.motivo != MOTIVO_MANUAL]
    removidos = []
    for info in automaticos[config.BACKUPS_MANTIDOS:]:
        info.caminho.unlink(missing_ok=True)
        removidos.append(info.caminho)
    return removidos


def criar_se_necessario(horas: float | None = None) -> Path | None:
    """Faz o backup diário se o último tiver mais de `horas`. Devolve o novo, se houver."""
    limite = timedelta(hours=config.BACKUP_INTERVALO_HORAS if horas is None else horas)
    if not Path(config.CAMINHO_BANCO).is_file():
        return None
    recente = ultimo()
    if recente and datetime.now() - recente.criado_em < limite:
        return None
    return criar("diario")


def _versao_esquema(caminho: Path) -> int:
    conn = sqlite3.connect(_uri_somente_leitura(caminho), uri=True)
    try:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])
    finally:
        conn.close()


def restaurar(arquivo: str | Path) -> Path:
    """Substitui o conteúdo do banco pelo do backup. Devolve o backup do estado anterior.

    Antes de restaurar, o banco atual é copiado (motivo "pre_restauracao"), para
    que a própria restauração possa ser desfeita.
    """
    from migracoes import VERSAO_ATUAL  # evita import circular com banco

    arquivo = Path(arquivo)
    if not arquivo.is_file():
        raise ErroBackup(f"Arquivo de backup não encontrado: {arquivo}")
    _verificar_integridade(arquivo)
    versao = _versao_esquema(arquivo)
    if versao > VERSAO_ATUAL:
        raise ErroBackup(
            f"O backup está na versão {versao} do esquema, mais nova que a desta "
            f"aplicação ({VERSAO_ATUAL}). Atualize a aplicação antes de restaurar."
        )
    destino = Path(config.CAMINHO_BANCO)
    anterior = criar("pre_restauracao", destino) if destino.is_file() else None
    destino.parent.mkdir(parents=True, exist_ok=True)
    fonte = sqlite3.connect(_uri_somente_leitura(arquivo), uri=True)
    alvo = sqlite3.connect(destino, timeout=30)
    try:
        fonte.backup(alvo)
    finally:
        alvo.close()
        fonte.close()
    log.warning("Banco restaurado a partir de %s", arquivo.name)
    return anterior or destino
