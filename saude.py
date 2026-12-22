"""Relatório de saúde operacional: banco, execuções, API, backups, disco e dados."""

from __future__ import annotations

import shutil
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import backup
import banco
import config
import consumo
import migracoes

OK, ATENCAO, ERRO = "ok", "atencao", "erro"
ROTULOS = {OK: "Operando normalmente", ATENCAO: "Requer atenção", ERRO: "Com falha"}


def _ler_data(texto: str | None) -> datetime | None:
    """Lê um ISO com ou sem fuso; sem fuso, é a hora local do servidor."""
    if not texto:
        return None
    try:
        momento = datetime.fromisoformat(texto)
    except ValueError:
        return None
    if momento.tzinfo is None:
        momento = momento.astimezone()  # interpreta como hora local
    return momento


def hora_local(texto: str | None) -> str:
    """Converte um ISO (UTC ou local) em 'dd/mm/aaaa HH:MM' no horário do servidor."""
    momento = _ler_data(texto)
    return momento.astimezone().strftime("%d/%m/%Y %H:%M") if momento else "—"


def _idade_horas(momento: datetime | None, agora: datetime) -> float | None:
    if momento is None:
        return None
    return round((agora - momento).total_seconds() / 3600, 1)


def _linha(linha: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(linha) if linha else None


def _execucoes(conn: sqlite3.Connection) -> dict[str, Any]:
    ultima = conn.execute(
        "SELECT uid, comando, status, iniciada_em, finalizada_em, cidades_ok, cidades_falha, "
        "requisicoes_api, usos_cache, emails, falhas_email FROM execucoes "
        "WHERE comando = 'todas' ORDER BY iniciada_em DESC, id DESC LIMIT 1"
    ).fetchone()
    sucesso = conn.execute(
        "SELECT uid, iniciada_em, finalizada_em FROM execucoes "
        "WHERE comando = 'todas' AND status = 'sucesso' ORDER BY iniciada_em DESC, id DESC LIMIT 1"
    ).fetchone()
    falhas_24h = conn.execute(
        "SELECT COUNT(*) FROM execucoes WHERE status IN ('falha', 'parcial') AND iniciada_em >= ?",
        ((datetime.now(timezone.utc) - timedelta(hours=24)).isoformat(timespec="seconds"),),
    ).fetchone()[0]
    return {"ultima_lote": _linha(ultima), "ultima_lote_sucesso": _linha(sucesso), "falhas_24h": falhas_24h}


def _api(conn: sqlite3.Connection) -> dict[str, Any]:
    hoje = conn.execute(
        "SELECT * FROM uso_api WHERE dia = ?", (datetime.now().date().isoformat(),)
    ).fetchone()
    uso = dict(hoje) if hoje else {c: 0 for c in ("requisicoes", "downloads_ok", "falhas", "limites_429", "usos_cache", "query_cost")}
    consultas = uso["downloads_ok"] + uso["usos_cache"]
    uso["taxa_cache"] = round(uso["usos_cache"] / consultas, 3) if consultas else None
    valor = consumo.ler_estado(conn, consumo.CHAVE_BLOQUEIO)
    try:
        bloqueio = float(valor) if valor else None
    except ValueError:
        bloqueio = None
    ativo = bloqueio is not None and bloqueio > datetime.now().timestamp()
    return {
        "hoje": uso,
        "limite_diario": config.LIMITE_DIARIO_API,
        "suspensa_ate": datetime.fromtimestamp(bloqueio).isoformat(timespec="minutes") if ativo else None,
    }


def _dados(conn: sqlite3.Connection, agora: datetime) -> list[dict[str, Any]]:
    """Última coleta de cada cidade com usuários confirmados."""
    linhas = conn.execute(
        "SELECT c.id, c.nome, MAX(q.consultado_em) AS ultima_coleta "
        "FROM cidades c JOIN usuarios u ON u.cidade_id = c.id AND u.confirmado_em IS NOT NULL "
        "LEFT JOIN consultas q ON q.cidade_id = c.id GROUP BY c.id ORDER BY c.nome"
    ).fetchall()
    resultado = []
    for linha in linhas:
        idade = _idade_horas(_ler_data(linha["ultima_coleta"]), agora)
        resultado.append({
            "cidade": linha["nome"],
            "ultima_coleta": linha["ultima_coleta"],
            "idade_horas": idade,
            "desatualizada": idade is None or idade > config.DADOS_DESATUALIZADOS_HORAS,
        })
    return resultado


def _backup(agora: datetime) -> dict[str, Any]:
    recente = backup.ultimo()
    if not recente:
        return {"ultimo": None, "idade_horas": None, "quantidade": 0}
    return {
        "ultimo": recente.caminho.name,
        "idade_horas": _idade_horas(recente.criado_em.astimezone(), agora),
        "quantidade": len(backup.listar()),
    }


def _disco() -> dict[str, Any]:
    pasta = Path(config.CAMINHO_BANCO).parent
    try:
        uso = shutil.disk_usage(pasta)
    except OSError:
        return {"livre_mb": None}
    return {"livre_mb": uso.free // (1024 * 1024)}


def relatorio() -> dict[str, Any]:
    """Monta o relatório completo. Nunca levanta exceção: falhas viram problemas."""
    agora = datetime.now().astimezone()
    problemas: list[str] = []
    rel: dict[str, Any] = {
        "aplicacao": config.NOME_APP,
        "versao": config.VERSAO,
        "verificado_em": agora.isoformat(timespec="seconds"),
    }
    caminho = Path(config.CAMINHO_BANCO)
    try:
        with banco.abrir() as conn:
            rel["banco"] = {
                "tamanho_bytes": caminho.stat().st_size if caminho.exists() else 0,
                "versao_esquema": migracoes.versao(conn),
                "versao_esperada": migracoes.VERSAO_ATUAL,
                "cidades": conn.execute("SELECT COUNT(*) FROM cidades").fetchone()[0],
                "usuarios_confirmados": conn.execute(
                    "SELECT COUNT(*) FROM usuarios WHERE confirmado_em IS NOT NULL"
                ).fetchone()[0],
                "alertas_24h": conn.execute(
                    "SELECT COUNT(*) FROM alertas_enviados WHERE enviado_em >= ?",
                    ((datetime.now() - timedelta(hours=24)).isoformat(timespec="seconds"),),
                ).fetchone()[0],
            }
            rel["execucoes"] = _execucoes(conn)
            rel["api"] = _api(conn)
            rel["dados"] = _dados(conn, agora)
            rel["travas"] = [
                {"nome": t["nome"], "expira_em": datetime.fromtimestamp(t["expira_em"]).isoformat(timespec="seconds")}
                for t in conn.execute(
                    "SELECT * FROM travas WHERE expira_em >= ?", (datetime.now().timestamp(),)
                ).fetchall()
            ]
    except (sqlite3.Error, OSError) as erro:
        rel["status"] = ERRO
        rel["rotulo"] = ROTULOS[ERRO]
        rel["problemas"] = [f"Banco inacessível ({type(erro).__name__})."]
        return rel

    rel["backup"] = _backup(agora)
    rel["disco"] = _disco()
    rel["email"] = {"modo": "smtp" if config.smtp_configurado() else "simulacao"}

    ultima = rel["execucoes"]["ultima_lote"]
    if ultima is None:
        problemas.append("Nenhuma execução do --todas registrada ainda.")
    elif ultima["status"] in ("falha", "parcial"):
        problemas.append(f"A última execução do --todas terminou com status {ultima['status']}.")
    if rel["api"]["suspensa_ate"]:
        problemas.append(f"Chamadas à API suspensas até {rel['api']['suspensa_ate']} (HTTP 429).")
    for item in rel["dados"]:
        if item["desatualizada"]:
            problemas.append(f"Dados de {item['cidade']} desatualizados.")
    idade_backup = rel["backup"]["idade_horas"]
    if idade_backup is None or idade_backup > 2 * config.BACKUP_INTERVALO_HORAS:
        problemas.append("Sem backup recente do banco.")
    livre = rel["disco"]["livre_mb"]
    if livre is not None and livre < config.DISCO_MINIMO_MB:
        problemas.append(f"Pouco espaço em disco: {livre} MB livres.")
    problemas.extend(config.validar_regras())

    rel["status"] = ATENCAO if problemas else OK
    rel["rotulo"] = ROTULOS[rel["status"]]
    rel["problemas"] = problemas
    return rel


def resumo_publico(rel: dict[str, Any]) -> dict[str, Any]:
    """O que o /saude mostra sem login: só o estado geral, sem detalhes internos."""
    return {k: rel[k] for k in ("aplicacao", "versao", "status", "verificado_em")}
