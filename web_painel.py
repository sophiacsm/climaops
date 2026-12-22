"""Painel, previsão (por hora, 3, 7 e 15 dias), central de riscos, avisos e sobre."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from flask import Blueprint, abort, render_template, request

import banco
import config
import eventos
import localidades
import notificacoes
import risco
import saude
from web_apoio import conta, dados_json, inteiro

bp = Blueprint("painel", __name__)

ABAS = {"horas": "Por hora", "3": "3 dias", "7": "7 dias", "15": "15 dias"}


# --- Dados compartilhados ---------------------------------------------------------
def _idade_min(texto: str | None) -> int | None:
    momento = saude._ler_data(texto)
    if momento is None:
        return None
    return max(0, int((datetime.now().astimezone() - momento).total_seconds() // 60))


def _escolher_localidade(conn: sqlite3.Connection, visiveis: list[sqlite3.Row]) -> sqlite3.Row | None:
    escolhida = inteiro(request.args.get("localidade"))
    if escolhida:
        localidade = localidades.obter(conn, conta(), escolhida)
        if localidade is None:
            abort(404)
        return localidade
    return visiveis[0] if visiveis else None  # favoritas vêm primeiro


def dados_localidade(conn: sqlite3.Connection, localidade: sqlite3.Row, horas: int = 48) -> dict[str, Any]:
    """Resumo com a situação da coleta: dado antigo nunca aparece como atual."""
    resumo = localidades.resumo(conn, localidade)
    agora = resumo["agora_local"]
    proximas = localidades.horas(
        conn, localidade["cidade_id"], agora.replace(minute=0, second=0, microsecond=0).isoformat(),
        (agora + timedelta(hours=horas)).isoformat(),
    )
    idade = _idade_min(localidade["ultima_coleta"])
    desatualizado = idade is None or idade > config.DADOS_DESATUALIZADOS_HORAS * 60
    atual = resumo["atual"]
    if atual and atual.get("idade_min") is not None:
        atual["velha"] = atual["idade_min"] > config.CONDICOES_ATUAIS_MAX_HORAS * 60
    return {
        **resumo,
        "horas": proximas,
        "coleta_idade_min": idade,
        "desatualizado": desatualizado,
        "dias15": localidades.dias(conn, localidade["cidade_id"], agora.date().isoformat(), 15),
    }


def series_graficos(horas: list[sqlite3.Row], dias: list[sqlite3.Row]) -> str:
    """Dados dos gráficos, em JSON para o script estático (a CSP proíbe script embutido)."""
    return dados_json({
        "horas": [
            {"t": h["data_hora"], "temp": h["temp"], "sensacao": h["feelslike"], "chuva": h["precip"],
             "prob": h["precipprob"], "rajada": h["windgust"], "uv": h["uvindex"]}
            for h in horas
        ],
        "dias": [
            {"d": d["data"], "min": d["tempmin"], "max": d["tempmax"], "chuva": d["precip"],
             "prob": d["precipprob"]}
            for d in dias
        ],
    })


def avisos_ativos(conn: sqlite3.Connection, cidade_ids: list[int], agora: datetime) -> list[sqlite3.Row]:
    if not cidade_ids:
        return []
    marcadores = ", ".join("?" for _ in cidade_ids)
    return conn.execute(
        f"SELECT a.*, c.nome AS cidade_nome FROM avisos_oficiais a JOIN cidades c ON c.id = a.cidade_id "
        f"WHERE a.cidade_id IN ({marcadores}) AND (a.fim IS NULL OR a.fim >= ?) ORDER BY a.inicio",
        (*cidade_ids, agora.isoformat(timespec="minutes")),
    ).fetchall()


def _contagem_riscos(lista: list[sqlite3.Row]) -> dict[str, int]:
    contagem = {nivel: 0 for nivel in (*reversed(risco.NIVEIS), risco.INSUFICIENTE)}
    for evento in lista:
        if evento["risco_nivel"] in contagem:
            contagem[evento["risco_nivel"]] += 1
    return contagem


# --- Painel ------------------------------------------------------------------------
@bp.get("/")
def inicio() -> str:
    with banco.abrir() as conn:
        visiveis = localidades.visiveis(conn, conta(), apenas_ativas=True)
        localidade = _escolher_localidade(conn, visiveis)
        detalhe = dados_localidade(conn, localidade) if localidade else None
        agora = datetime.now()
        proximos = [
            e for e in eventos.visiveis(conn, conta(), futuros=True)
            if e["status"] not in ("cancelado", "concluido")
            and datetime.fromisoformat(e["inicio"]) <= agora + timedelta(days=7)
        ]
        cidades = sorted({l["cidade_id"] for l in visiveis})
        avisos = avisos_ativos(conn, cidades, agora)
        recentes = notificacoes.da_conta(conn, conta().id, limite=5)
    return render_template(
        "painel.html",
        visiveis=visiveis,
        localidade=localidade,
        detalhe=detalhe,
        graficos=series_graficos(detalhe["horas"][:24], detalhe["dias15"]) if detalhe else None,
        proximos=proximos[:8],
        total_proximos=len(proximos),
        contagem=_contagem_riscos(proximos),
        avisos=avisos,
        recentes=recentes,
    )


# --- Previsão ----------------------------------------------------------------------
def renderizar_previsao(consulta: dict[str, Any] | None = None, cidade_consultada: str = "") -> str:
    aba = request.args.get("aba", "horas")
    if aba not in ABAS:
        aba = "horas"
    with banco.abrir() as conn:
        visiveis = localidades.visiveis(conn, conta(), apenas_ativas=True)
        localidade = _escolher_localidade(conn, visiveis) if consulta is None else None
        detalhe = dados_localidade(conn, localidade) if localidade else None
    return render_template(
        "previsao.html",
        abas=ABAS, aba=aba, visiveis=visiveis, localidade=localidade, detalhe=detalhe,
        graficos=series_graficos(detalhe["horas"], detalhe["dias15"]) if detalhe else None,
        consulta=consulta, cidade_consultada=cidade_consultada,
    )


@bp.get("/previsao")
def previsao() -> str:
    if not conta().pode("consultar_previsao"):
        abort(403)
    return renderizar_previsao()


# --- Central de riscos ---------------------------------------------------------------
@bp.get("/riscos")
def riscos() -> str:
    filtro = request.args.get("nivel", "")
    with banco.abrir() as conn:
        lista = [e for e in eventos.visiveis(conn, conta(), futuros=True)
                 if e["status"] not in ("cancelado", "concluido")]
    contagem = _contagem_riscos(lista)
    if filtro in risco.ORDEM:
        lista = [e for e in lista if e["risco_nivel"] == filtro]
    elif filtro == "aguardando":
        lista = [e for e in lista if e["monitoramento"] == "aguardando_dados"]
    lista.sort(key=lambda e: (-risco.ORDEM.get(e["risco_nivel"] or "", -2), e["inicio"]))
    return render_template("riscos.html", lista=lista, contagem=contagem, filtro=filtro,
                           monitoramento=eventos.MONITORAMENTO)


# --- Avisos oficiais -------------------------------------------------------------------
@bp.get("/avisos")
def avisos() -> str:
    with banco.abrir() as conn:
        if conta().pode("todas_localidades"):
            cidades = [r["id"] for r in conn.execute("SELECT id FROM cidades")]
        else:
            cidades = sorted({l["cidade_id"] for l in localidades.visiveis(conn, conta())})
        agora = datetime.now()
        ativos = avisos_ativos(conn, cidades, agora)
        recentes = []
        if cidades:
            marcadores = ", ".join("?" for _ in cidades)
            recentes = conn.execute(
                f"SELECT a.*, c.nome AS cidade_nome FROM avisos_oficiais a JOIN cidades c ON c.id = a.cidade_id "
                f"WHERE a.cidade_id IN ({marcadores}) AND a.fim < ? AND a.fim >= ? ORDER BY a.fim DESC LIMIT 50",
                (*cidades, agora.isoformat(timespec="minutes"),
                 (agora - timedelta(days=30)).isoformat(timespec="minutes")),
            ).fetchall()
    return render_template("avisos.html", ativos=ativos, recentes=recentes,
                           severidades=risco.ROTULOS_SEVERIDADE, nivel_aviso=risco.SEVERIDADE_AVISO)


@bp.get("/sobre")
def sobre() -> str:
    import provedores

    return render_template("sobre.html", fatores=risco.FATORES, fontes=provedores.catalogo())
