"""Histórico das previsões, precisão (previsão × observação) e relatórios CSV/PDF."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from flask import Blueprint, Response, abort, render_template, request

import banco
import contas
import eventos
import localidades
import precisao
import relatorios
from web_apoio import conta, dados_json, exigir, inteiro, ip

bp = Blueprint("historico", __name__)


def _cidades(conn: Any) -> list[dict[str, Any]]:
    """Cidades que a conta acompanha (por suas localidades), sem repetição.

    As que já têm previsões guardadas vêm primeiro: a primeira é a escolhida por padrão.
    """
    if conta().pode("todas_localidades"):
        lista = [dict(r) for r in conn.execute("SELECT id, nome, timezone FROM cidades")]
    else:
        vistas: dict[int, dict[str, Any]] = {}
        for local in localidades.visiveis(conn, conta()):
            vistas.setdefault(local["cidade_id"], {"id": local["cidade_id"], "nome": local["cidade_nome"],
                                                   "timezone": local["cidade_fuso"]})
        lista = list(vistas.values())
    com_historico = {r[0] for r in conn.execute("SELECT DISTINCT cidade_id FROM historico_previsoes")}
    return sorted(lista, key=lambda c: (c["id"] not in com_historico, c["nome"]))


HORIZONTE_DIAS = 15  # alcance da previsão: o período padrão inclui os eventos que vêm pela frente


def _periodo() -> tuple[str, str]:
    """Período pedido; o padrão vai de 30 dias atrás até o fim do horizonte da previsão."""
    hoje = date.today()
    try:
        ate = date.fromisoformat(request.args.get("ate", ""))
    except ValueError:
        ate = hoje + timedelta(days=HORIZONTE_DIAS)
    try:
        desde = date.fromisoformat(request.args.get("desde", ""))
    except ValueError:
        desde = min(ate, hoje) - timedelta(days=30)
    if desde > ate:
        desde, ate = ate, desde
    if (ate - desde).days > 366:
        desde = ate - timedelta(days=366)
    return desde.isoformat(), ate.isoformat()


def _cidade_escolhida(cidades: list[dict[str, Any]]) -> dict[str, Any] | None:
    escolhida = inteiro(request.args.get("cidade"))
    if escolhida is None:
        return cidades[0] if cidades else None
    for cidade in cidades:
        if cidade["id"] == escolhida:
            return cidade
    abort(404)


@bp.get("/historico")
@exigir("historico")
def inicio() -> str:
    desde, ate = _periodo()
    with banco.abrir() as conn:
        cidades = _cidades(conn)
        cidade = _cidade_escolhida(cidades)
        dados = precisao.metricas(conn, cidade["id"], desde, ate) if cidade else None
        indicadores = precisao.indicadores(conn, cidade["id"]) if cidade else None
        alvo = request.args.get("dia", "")
        versoes = precisao.versoes(conn, cidade["id"], alvo) if cidade and alvo else []
        observado = precisao.observacao(conn, cidade["id"], alvo) if cidade and alvo else None
        dias_com_versoes = [r[0] for r in conn.execute(
            "SELECT DISTINCT data_alvo FROM historico_previsoes WHERE cidade_id = ? ORDER BY data_alvo DESC LIMIT 60",
            (cidade["id"],))] if cidade else []
    grafico = None
    if dados and dados["por_antecedencia"]:
        grafico = dados_json([{"antecedencia": l["antecedencia"], "mae": l["tempmax"]["mae"], "n": l["tempmax"]["n"]}
                              for l in dados["por_antecedencia"]])
    grafico_versoes = None
    if versoes:
        grafico_versoes = dados_json([{"t": v["emitida_em"], "max": v["tempmax"], "min": v["tempmin"],
                                       "antecedencia": v["antecedencia_dias"]} for v in versoes])
    return render_template(
        "historico.html", cidades=cidades, cidade=cidade, desde=desde, ate=ate, dados=dados,
        indicadores=indicadores, versoes=versoes, observado=observado, alvo=alvo,
        dias_com_versoes=dias_com_versoes, variaveis=precisao.VARIAVEIS, grafico=grafico,
        grafico_versoes=grafico_versoes,
    )


@bp.get("/relatorios")
@exigir("relatorios")
def relatorios_tela() -> str:
    desde, ate = _periodo()
    with banco.abrir() as conn:
        cidades = _cidades(conn)
    return render_template("relatorios.html", cidades=cidades, desde=desde, ate=ate)


def _arquivo(conteudo: bytes, nome: str, tipo: str) -> Response:
    resposta = Response(conteudo, mimetype=tipo)
    resposta.headers["Content-Disposition"] = f"attachment; filename={nome}"
    return resposta


def _eventos_do_periodo(conn: Any, desde: str, ate: str) -> list[Any]:
    return [e for e in eventos.visiveis(conn, conta())
            if e["inicio"][:10] <= ate and e["fim"][:10] >= desde]


@bp.get("/relatorios/<tipo>.<formato>")
@exigir("relatorios")
def baixar(tipo: str, formato: str) -> Response:
    if formato not in ("csv", "pdf") or tipo not in ("riscos", "precisao", "versoes"):
        abort(404)
    desde, ate = _periodo()
    periodo = f"{date.fromisoformat(desde):%d/%m/%Y} a {date.fromisoformat(ate):%d/%m/%Y}"
    with banco.abrir() as conn:
        contas.auditar(conn, conta().id, "relatorio", tipo, formato, {"desde": desde, "ate": ate}, ip=ip())
        if tipo == "riscos":
            lista = _eventos_do_periodo(conn, desde, ate)
            if formato == "csv":
                return _arquivo(relatorios.riscos_csv(lista), f"riscos_{desde}_{ate}.csv", "text/csv")
            return _arquivo(relatorios.pdf_riscos(lista, periodo), f"riscos_{desde}_{ate}.pdf", "application/pdf")
        cidade = _cidade_escolhida(_cidades(conn))
        if cidade is None:
            abort(404)
        if tipo == "versoes":
            if formato != "csv":
                abort(404)
            linhas = conn.execute(
                "SELECT * FROM historico_previsoes WHERE cidade_id = ? AND data_alvo BETWEEN ? AND ? "
                "ORDER BY data_alvo, emitida_em", (cidade["id"], desde, ate),
            ).fetchall()
            return _arquivo(relatorios.versoes_csv(linhas), f"versoes_{desde}_{ate}.csv", "text/csv")
        dados = precisao.metricas(conn, cidade["id"], desde, ate)
    if formato == "csv":
        return _arquivo(relatorios.precisao_csv(dados), f"precisao_{desde}_{ate}.csv", "text/csv")
    return _arquivo(relatorios.pdf_precisao(dados, cidade["nome"], periodo), f"precisao_{desde}_{ate}.pdf",
                    "application/pdf")
