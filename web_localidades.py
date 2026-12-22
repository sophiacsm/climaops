"""Localidades monitoradas: cadastro, detalhe, favoritos, acessos, comparação e mapa."""

from __future__ import annotations

import json
import math
from typing import Any

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from werkzeug.wrappers import Response

import api_clima
import banco
import contas
import eventos
import localidades
import pipeline
import risco
from web_apoio import conta, inteiro, ip
from web_painel import dados_localidade, series_graficos

bp = Blueprint("locais", __name__, url_prefix="/localidades")

MAX_COMPARAR = 4


def _obter(conn: Any, localidade_id: int, editar: bool = False) -> Any:
    localidade = localidades.obter(conn, conta(), localidade_id)
    if localidade is None:
        abort(404)
    if editar and not localidades.pode_editar(conta(), localidade):
        abort(403)
    return localidade


def _pior_risco(conn: Any, localidade_id: int) -> str | None:
    """Maior nível entre os eventos futuros da localidade (para o mapa e a lista)."""
    niveis = [e["risco_nivel"] for e in eventos.visiveis(conn, conta(), localidade_id=localidade_id, futuros=True)
              if e["risco_nivel"] and e["status"] not in ("cancelado", "concluido")]
    return max(niveis, key=lambda n: risco.ORDEM.get(n, -1)) if niveis else None


@bp.get("")
def lista() -> str:
    categoria = request.args.get("categoria", "")
    with banco.abrir() as conn:
        todas = localidades.visiveis(conn, conta())
        itens = [
            {"l": l, "risco": _pior_risco(conn, l["id"]),
             "hoje": (localidades.dias(conn, l["cidade_id"], localidades.agora_local(l["fuso"]).date().isoformat(), 1) or [None])[0]}
            for l in todas if not categoria or l["categoria"] == categoria
        ]
    return render_template("localidades.html", itens=itens, categorias=localidades.CATEGORIAS,
                           categoria=categoria, total=len(todas))


def _formulario(valores: dict[str, Any], localidade: Any = None, status: int = 200) -> tuple[str, int]:
    return render_template("localidade_form.html", form=valores, localidade=localidade,
                           categorias=localidades.CATEGORIAS, niveis=eventos.NIVEIS_NOTIFICACAO), status


@bp.route("/nova", methods=["GET", "POST"])
def nova() -> Response | str | tuple[str, int]:
    if request.method == "GET":
        return _formulario({})
    form = request.form
    try:
        valores = localidades.validar(form)
        pipeline.validar_cidade(valores["consulta"])
        # Uma chamada por cidade (ou o cache): todas as localidades dela compartilham a previsão.
        resultado = pipeline.processar_cidade(valores["consulta"], enviar_alertas=False)
        with banco.abrir() as conn:
            novo_id = localidades.criar(conn, conta(), valores, resultado.cidade_id)
            contas.auditar(conn, conta().id, "localidade_criada", "localidade", novo_id, ip=ip())
    except (localidades.ErroLocalidade, pipeline.DadosInvalidos, api_clima.ErroAPI) as erro:
        flash(str(erro), "erro")
        return _formulario(form, status=400)
    flash(f'Localidade "{valores["nome"]}" cadastrada em {resultado.nome}.', "sucesso")
    return redirect(url_for("locais.detalhe", localidade_id=novo_id))


@bp.get("/<int:localidade_id>")
def detalhe(localidade_id: int) -> str:
    with banco.abrir() as conn:
        localidade = _obter(conn, localidade_id)
        info = dados_localidade(conn, localidade)
        lista_eventos = eventos.visiveis(conn, conta(), localidade_id=localidade_id, futuros=True)
        acessos = localidades.acessos(conn, localidade_id)
        gestores = []
        pode_conceder = localidade["conta_id"] == conta().id or conta().pode("todas_localidades")
        if pode_conceder:
            gestores = [c for c in contas.listar(conn) if c["papel"] == "gestor" and c["ativo"]
                        and c["id"] != localidade["conta_id"]]
    return render_template(
        "localidade.html", localidade=localidade, detalhe=info, eventos=lista_eventos,
        graficos=series_graficos(info["horas"][:24], info["dias15"]),
        pode_editar=localidades.pode_editar(conta(), localidade), acessos=acessos, gestores=gestores, pode_conceder=pode_conceder,
        categorias=localidades.CATEGORIAS,
    )


@bp.route("/<int:localidade_id>/editar", methods=["GET", "POST"])
def editar(localidade_id: int) -> Response | str | tuple[str, int]:
    with banco.abrir() as conn:
        localidade = _obter(conn, localidade_id, editar=True)
    if request.method == "GET":
        prefs = json.loads(localidade["preferencias"] or "{}")
        return _formulario({**dict(localidade), "cidade": localidade["cidade_nome"],
                            "nivel_minimo": prefs.get("nivel_minimo", "alto")}, localidade)
    form = {**request.form, "cidade": localidade["cidade_nome"]}
    try:
        valores = localidades.validar(form)
        with banco.abrir() as conn:
            localidades.atualizar(conn, localidade, valores)
            contas.auditar(conn, conta().id, "localidade_alterada", "localidade", localidade_id, ip=ip())
    except localidades.ErroLocalidade as erro:
        flash(str(erro), "erro")
        return _formulario(form, localidade, 400)
    flash("Localidade atualizada.", "sucesso")
    return redirect(url_for("locais.detalhe", localidade_id=localidade_id))


@bp.post("/<int:localidade_id>/alternar/<campo>")
def alternar(localidade_id: int, campo: str) -> Response:
    if campo not in ("favorita", "ativa"):
        abort(404)
    with banco.abrir() as conn:
        _obter(conn, localidade_id, editar=True)
        localidades.alternar(conn, localidade_id, campo)
    destino = request.form.get("voltar", "")
    if destino != "lista":
        return redirect(url_for("locais.detalhe", localidade_id=localidade_id))
    return redirect(url_for("locais.lista"))


@bp.post("/<int:localidade_id>/excluir")
def excluir(localidade_id: int) -> Response:
    with banco.abrir() as conn:
        localidade = _obter(conn, localidade_id, editar=True)
        if localidade["conta_id"] != conta().id and not conta().pode("todas_localidades"):
            abort(403)  # gestor com acesso pode editar, mas não excluir
        localidades.excluir(conn, localidade_id)
        contas.auditar(conn, conta().id, "localidade_excluida", "localidade", localidade_id,
                       {"nome": localidade["nome"]}, ip=ip())
    flash(f'Localidade "{localidade["nome"]}" e seus eventos foram excluídos.', "sucesso")
    return redirect(url_for("locais.lista"))


@bp.post("/<int:localidade_id>/acessos")
def acessos(localidade_id: int) -> Response:
    with banco.abrir() as conn:
        localidade = _obter(conn, localidade_id)
        if localidade["conta_id"] != conta().id and not conta().pode("todas_localidades"):
            abort(403)
        alvo = contas.obter(conn, inteiro(request.form.get("conta_id")) or 0)
        if alvo is None or alvo.papel != "gestor":
            flash("Escolha uma conta de gestor.", "erro")
        elif request.form.get("acao") == "revogar":
            localidades.revogar_acesso(conn, localidade_id, alvo.id)
            contas.auditar(conn, conta().id, "acesso_revogado", "localidade", localidade_id, {"conta": alvo.id}, ip=ip())
            flash(f"Acesso de {alvo.nome} revogado.", "sucesso")
        else:
            localidades.conceder_acesso(conn, localidade_id, alvo.id)
            contas.auditar(conn, conta().id, "acesso_concedido", "localidade", localidade_id, {"conta": alvo.id}, ip=ip())
            flash(f"{alvo.nome} agora acompanha esta localidade.", "sucesso")
    return redirect(url_for("locais.detalhe", localidade_id=localidade_id, _anchor="acessos"))


@bp.get("/comparar")
def comparar() -> str:
    ids = [i for i in (inteiro(v) for v in request.args.getlist("id")) if i][:MAX_COMPARAR]
    with banco.abrir() as conn:
        opcoes = localidades.visiveis(conn, conta(), apenas_ativas=True)
        escolhidas = [dados_localidade(conn, _obter(conn, i)) for i in dict.fromkeys(ids)]
    return render_template("comparar.html", opcoes=opcoes, escolhidas=escolhidas, ids=ids,
                           maximo=MAX_COMPARAR)


# --- Mapa ----------------------------------------------------------------------------
LARGURA, ALTURA, MARGEM = 720, 420, 48


def projetar(pontos: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Projeção equirretangular no retângulo que envolve os pontos (com margem).

    Sem mapa de fundo: os mapas em mosaico públicos exigem enviar o Referer, que
    a política de privacidade do site desliga. As posições relativas e as
    distâncias aproximadas são corretas.
    """
    if not pontos:
        return []
    lats = [p["lat"] for p in pontos]
    lons = [p["lon"] for p in pontos]
    lat_meio = math.radians((max(lats) + min(lats)) / 2)
    largura_geo = max((max(lons) - min(lons)) * math.cos(lat_meio), 0.02)
    altura_geo = max(max(lats) - min(lats), 0.02)
    escala = min((LARGURA - 2 * MARGEM) / largura_geo, (ALTURA - 2 * MARGEM) / altura_geo)
    cx, cy = (max(lons) + min(lons)) / 2, (max(lats) + min(lats)) / 2
    for p in pontos:
        p["x"] = round(LARGURA / 2 + (p["lon"] - cx) * math.cos(lat_meio) * escala, 1)
        p["y"] = round(ALTURA / 2 - (p["lat"] - cy) * escala, 1)
    return pontos


def escala_km(pontos: list[dict[str, Any]]) -> float | None:
    if len(pontos) < 2:
        return None
    a, b = pontos[0], pontos[1]
    distancia_px = math.hypot(a["x"] - b["x"], a["y"] - b["y"])
    if distancia_px < 1:
        return None
    return banco.distancia_km(a["lat"], a["lon"], b["lat"], b["lon"]) / distancia_px * 100


@bp.get("/mapa")
def mapa() -> str:
    with banco.abrir() as conn:
        todas = localidades.visiveis(conn, conta(), apenas_ativas=True)
        pontos = [
            {"id": l["id"], "nome": l["nome"], "cidade": l["cidade_nome"], "lat": l["latitude"],
             "lon": l["longitude"], "categoria": localidades.CATEGORIAS.get(l["categoria"], l["categoria"]),
             "risco": _pior_risco(conn, l["id"])}
            for l in todas if l["latitude"] is not None and l["longitude"] is not None
        ]
    projetados = projetar(pontos)
    return render_template("mapa.html", pontos=projetados, marcadores=agrupar(projetados), largura=LARGURA,
                           altura=ALTURA, escala=escala_km(projetados), sem_coordenadas=len(todas) - len(pontos))


def agrupar(pontos: list[dict[str, Any]], raio: float = 12) -> list[dict[str, Any]]:
    """Junta num só marcador as localidades que caem no mesmo lugar do desenho.

    Localidades sem coordenadas próprias herdam o centro da cidade; sem isso, os
    nomes ficariam escritos uns sobre os outros. O marcador mostra o pior risco.
    """
    grupos: list[dict[str, Any]] = []
    for ponto in pontos:
        for grupo in grupos:
            if abs(grupo["x"] - ponto["x"]) <= raio and abs(grupo["y"] - ponto["y"]) <= raio:
                grupo["itens"].append(ponto)
                break
        else:
            grupos.append({"x": ponto["x"], "y": ponto["y"], "itens": [ponto]})
    for grupo in grupos:
        itens = grupo["itens"]
        grupo["risco"] = max((i["risco"] for i in itens if i["risco"]), key=lambda n: risco.ORDEM.get(n, -2),
                             default=None)
        grupo["rotulo"] = itens[0]["nome"] + (f" e mais {len(itens) - 1}" if len(itens) > 1 else "")
        grupo["nomes"] = ", ".join(i["nome"] for i in itens)
        grupo["id"] = itens[0]["id"] if len(itens) == 1 else None
    return grupos
