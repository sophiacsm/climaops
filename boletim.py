"""Boletim diário: resumo da previsão das localidades e dos eventos próximos.

Usa só os dados já gravados no banco (nenhuma chamada à API). Cada conta
recebe no máximo um boletim por dia, no horário escolhido, pelos canais das
suas preferências. Sem previsão para o dia, o boletim diz isso em vez de
mostrar dados antigos.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

import config
import contas
import eventos
import localidades
import notificacoes
import preferencias
import risco
import saude
from contas import Conta

JANELA_EVENTOS_H = 48


def _numero(valor: Any, casas: int = 0) -> str:
    if valor is None:
        return "—"
    return f"{valor:.{casas}f}".replace(".", ",")


def _localidades_do_boletim(conn: sqlite3.Connection, conta: Conta, escolhidas: list[int]) -> list[sqlite3.Row]:
    visiveis = localidades.visiveis(conn, conta, apenas_ativas=True)
    if escolhidas:
        return [l for l in visiveis if l["id"] in escolhidas]
    favoritas = [l for l in visiveis if l["favorita"]]
    return favoritas or visiveis[:5]


def montar(conn: sqlite3.Connection, conta: Conta, agora: datetime | None = None) -> tuple[str, str] | None:
    """Título e texto do boletim, ou None se a conta não tem nada a acompanhar."""
    prefs = preferencias.efetivas(conn, conta)
    locais = _localidades_do_boletim(conn, conta, prefs.get("boletim", {}).get("localidades") or [])
    agora_conta = localidades.agora_local(conta.fuso, agora)
    proximos = [
        e for e in eventos.visiveis(conn, conta, futuros=True, agora=agora_conta.isoformat(timespec="minutes"))
        if e["status"] not in ("cancelado", "concluido")
        and datetime.fromisoformat(e["inicio"]) <= agora_conta + timedelta(hours=JANELA_EVENTOS_H)
    ]
    if not locais and not proximos:
        return None
    hoje = agora_conta.date()
    linhas = [f"Boletim do ClimaOps — {hoje.strftime('%d/%m/%Y')}", ""]
    for local in locais:
        dias = localidades.dias(conn, local["cidade_id"], hoje.isoformat(), 2)
        linhas.append(f"{local['nome']} ({local['cidade_nome']})")
        if not dias or dias[0]["data"] != hoje.isoformat():
            linhas.append("  Sem previsão atualizada para hoje. Verifique a coleta de dados.")
        else:
            for dia in dias:
                rotulo = "Hoje" if dia["data"] == hoje.isoformat() else "Amanhã"
                linhas.append(
                    f"  {rotulo}: {dia['conditions'] or 'sem descrição'}; "
                    f"mín. {_numero(dia['tempmin'])} °C, máx. {_numero(dia['tempmax'])} °C; "
                    f"chuva {_numero(dia['precipprob'])}% ({_numero(dia['precip'], 1)} mm); "
                    f"rajadas até {_numero(dia['windgust'])} km/h; UV {_numero(dia['uvindex'])}"
                )
            linhas.append(f"  Previsão coletada em {saude.hora_local(dias[0]['coletado_em'])}.")
        avisos = conn.execute(
            "SELECT evento, severidade, fim FROM avisos_oficiais WHERE cidade_id = ? "
            "AND (fim IS NULL OR fim >= ?) ORDER BY inicio",
            (local["cidade_id"], agora_conta.isoformat(timespec="minutes")),
        ).fetchall()
        for aviso in avisos:
            linhas.append(
                f"  Aviso oficial: {aviso['evento']} "
                f"(severidade {risco.ROTULOS_SEVERIDADE.get((aviso['severidade'] or '').lower(), 'não informada').lower()})"
            )
        linhas.append("")
    if proximos:
        linhas.append(f"Eventos nas próximas {JANELA_EVENTOS_H} horas:")
        for evento in proximos:
            nivel = evento["risco_nivel"]
            situacao = (
                f"{risco.SIMBOLOS[nivel]} risco {risco.ROTULOS[nivel].lower()}" if nivel in risco.ROTULOS
                else eventos.MONITORAMENTO.get(evento["monitoramento"], evento["monitoramento"]).lower()
            )
            linhas.append(
                f"  - {datetime.fromisoformat(evento['inicio']).strftime('%d/%m %H:%M')} "
                f"{evento['nome']} ({evento['localidade_nome']}): {situacao}"
            )
        linhas.append("")
    linhas += [
        f"Painel: {config.URL_PUBLICA}/",
        "Classificações de risco são internas do ClimaOps e não substituem os avisos oficiais.",
        config.ATRIBUICAO_COMPLETA,
    ]
    return f"[ClimaOps] Boletim de {hoje.strftime('%d/%m/%Y')}", "\n".join(linhas)


def devido(prefs: dict[str, Any], agora_local: datetime) -> bool:
    boletim = prefs.get("boletim") or {}
    if not boletim.get("ativo"):
        return False
    try:
        hora, minuto = (int(p) for p in str(boletim.get("horario") or "07:00").split(":"))
    except ValueError:
        return False
    return agora_local >= agora_local.replace(hour=hora, minute=minuto, second=0, microsecond=0)


def enviar_devidos(conn: sqlite3.Connection, agora: datetime | None = None) -> int:
    """Gera os boletins do dia que já passaram do horário. Devolve quantos foram gerados."""
    gerados = 0
    for linha in conn.execute("SELECT id FROM contas WHERE ativo = 1").fetchall():
        conta = contas.obter(conn, linha["id"])
        prefs = preferencias.efetivas(conn, conta)
        agora_conta = localidades.agora_local(conta.fuso, agora)
        if not devido(prefs, agora_conta):
            continue
        chave = f"boletim:{conta.id}:{agora_conta.date().isoformat()}"
        if conn.execute("SELECT 1 FROM notificacoes WHERE chave_dedup LIKE ? LIMIT 1",
                        (chave + ":%",)).fetchone():
            continue
        conteudo = montar(conn, conta, agora)
        if conteudo is None:
            continue
        titulo, texto = conteudo
        if notificacoes.notificar_conta(conn, conta, tipo="boletim", titulo=titulo, conteudo=texto,
                                        chave=chave, motivo="Boletim diário ativado nas preferências.",
                                        agora=agora):
            gerados += 1
    return gerados
