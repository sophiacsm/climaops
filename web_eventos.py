"""Eventos e atividades: cadastro, detalhe com a explicação do risco e responsáveis."""

from __future__ import annotations

import logging
from typing import Any

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from werkzeug.wrappers import Response

import alertas
import banco
import config
import contas
import eventos
import localidades
import monitoramento
import notificacoes
import risco
from web_apoio import conta, ip, publica, sem_csrf

log = logging.getLogger("climaops.web")
bp = Blueprint("ev", __name__)


def _obter(conn: Any, evento_id: int, editar: bool = False) -> Any:
    evento = eventos.obter(conn, conta(), evento_id)
    if evento is None:
        abort(404)
    if editar and not eventos.pode_editar(conta(), evento):
        abort(403)
    return evento


def _convidar(pendentes: list[Any], evento_nome: str) -> None:
    """Pede a confirmação dos e-mails novos (confirmação dupla) antes de qualquer notificação."""
    simulados = falhas = 0
    for destinatario in pendentes:
        link = f"{config.URL_PUBLICA}/contato/confirmar/{destinatario['token']}"
        cancelar = f"{config.URL_PUBLICA}/contato/descadastrar/{destinatario['token']}"
        mensagem = alertas._novo_email("[ClimaOps] Confirme para receber avisos de um evento",
                                       destinatario["nome"] or "", destinatario["email"])
        mensagem["List-Unsubscribe"] = f"<{cancelar}>"
        mensagem.set_content(
            f"{conta().nome} indicou este e-mail como responsável pelo evento \"{evento_nome}\" "
            "no ClimaOps, que avisa quando a previsão do tempo pode afetar a atividade.\n\n"
            f"Para receber esses avisos, confirme:\n{link}\n\n"
            "Se você não reconhece o pedido, ignore este e-mail: nada será enviado sem confirmação.\n"
            f"Para não receber nem convites: {cancelar}\n\n{config.ATRIBUICAO_COMPLETA}\n"
        )
        try:
            simulados += alertas.enviar_email(mensagem)
        except alertas.ErroEnvioEmail:
            falhas += 1
            log.warning("Falha ao enviar o convite de um responsável")
            continue
        with banco.abrir() as conn:
            eventos.marcar_convite(conn, destinatario["id"])
    if falhas:
        flash(f"{falhas} convite(s) não puderam ser enviados; serão tentados ao salvar o evento de novo.", "aviso")
    elif simulados:
        flash("Modo simulação: os convites aos responsáveis foram impressos no terminal.", "aviso")
    elif pendentes:
        flash("Enviamos o pedido de confirmação aos responsáveis.", "sucesso")


@bp.get("/eventos")
def lista() -> str:
    periodo = request.args.get("periodo", "proximos")
    categoria = request.args.get("categoria", "")
    with banco.abrir() as conn:
        todos = eventos.visiveis(conn, conta(), futuros=periodo != "passados")
    if categoria:
        todos = [e for e in todos if e["categoria"] == categoria]
    if periodo == "passados":
        todos = list(reversed(todos))
    return render_template("eventos.html", lista=todos, periodo=periodo, categoria=categoria,
                           categorias=eventos.CATEGORIAS, status=eventos.STATUS,
                           monitoramento=eventos.MONITORAMENTO)


def _formulario(form: dict[str, Any], evento: Any = None, status: int = 200) -> tuple[str, int]:
    with banco.abrir() as conn:
        opcoes = [l for l in localidades.visiveis(conn, conta(), apenas_ativas=True)
                  if localidades.pode_editar(conta(), l)]
    return render_template(
        "evento_form.html", form=form, evento=evento, opcoes=opcoes, categorias=eventos.CATEGORIAS,
        ambientes=eventos.AMBIENTES, status=eventos.STATUS, niveis=eventos.NIVEIS_NOTIFICACAO,
    ), status


@bp.route("/eventos/novo", methods=["GET", "POST"])
def novo() -> Response | str | tuple[str, int]:
    if request.method == "GET":
        return _formulario({"localidade_id": request.args.get("localidade", ""), "nivel_minimo": "alto",
                            "ambiente": "externo"})
    try:
        valores = eventos.validar(request.form)
        with banco.abrir() as conn:
            evento_id, pendentes = eventos.criar(conn, conta(), valores)
            contas.auditar(conn, conta().id, "evento_criado", "evento", evento_id, ip=ip())
            evento = eventos.obter_interno(conn, evento_id)
            resultado = monitoramento.avaliar_evento(conn, evento)
            if resultado.mudou:
                notificacoes.risco_alterado(conn, evento, resultado)
    except eventos.ErroEvento as erro:
        flash(str(erro), "erro")
        return _formulario(request.form, status=400)
    flash(f'Evento "{valores["nome"]}" cadastrado.', "sucesso")
    _convidar(pendentes, valores["nome"])
    return redirect(url_for("ev.detalhe", evento_id=evento_id))


@bp.get("/eventos/<int:evento_id>")
def detalhe(evento_id: int) -> str:
    with banco.abrir() as conn:
        evento = _obter(conn, evento_id)
        responsaveis = eventos.responsaveis(conn, evento_id)
        historico = eventos.historico_risco(conn, evento_id)
        notificados = conn.execute(
            "SELECT canal, tipo, status, criado_em FROM notificacoes WHERE evento_id = ? "
            "AND (conta_id = ? OR conta_id IS NULL) ORDER BY id DESC LIMIT 20",
            (evento_id, conta().id),
        ).fetchall()
    detalhes = eventos.detalhes_risco(evento)
    fatores = []
    if detalhes:
        for fator in detalhes.get("fatores", []):
            objeto = risco.FatorAvaliado(**{k: fator[k] for k in risco.FatorAvaliado.__dataclass_fields__})
            fatores.append({**fator, "descricao": risco.descrever_fator(objeto)})
    return render_template(
        "evento.html", evento=evento, detalhes=detalhes, fatores=fatores, responsaveis=responsaveis,
        historico=historico, notificados=notificados, prefs=eventos.preferencias(evento),
        categorias=eventos.CATEGORIAS, ambientes=eventos.AMBIENTES, status=eventos.STATUS,
        monitoramento=eventos.MONITORAMENTO, pode_editar=eventos.pode_editar(conta(), evento),
        tipos=notificacoes.TIPOS,
    )


@bp.route("/eventos/<int:evento_id>/editar", methods=["GET", "POST"])
def editar(evento_id: int) -> Response | str | tuple[str, int]:
    with banco.abrir() as conn:
        evento = _obter(conn, evento_id, editar=True)
        emails = [r["email"] for r in eventos.responsaveis(conn, evento_id)]
    if request.method == "GET":
        return _formulario(eventos.formulario(evento, emails), evento)
    try:
        valores = eventos.validar(request.form)
        with banco.abrir() as conn:
            pendentes = eventos.atualizar(conn, conta(), evento, valores)
            contas.auditar(conn, conta().id, "evento_alterado", "evento", evento_id, ip=ip())
            atualizado = eventos.obter_interno(conn, evento_id)
            resultado = monitoramento.avaliar_evento(conn, atualizado)
            if resultado.mudou:
                notificacoes.risco_alterado(conn, atualizado, resultado)
    except eventos.ErroEvento as erro:
        flash(str(erro), "erro")
        return _formulario(request.form, evento, 400)
    flash("Evento atualizado.", "sucesso")
    _convidar(pendentes, valores["nome"])
    return redirect(url_for("ev.detalhe", evento_id=evento_id))


@bp.post("/eventos/<int:evento_id>/excluir")
def excluir(evento_id: int) -> Response:
    with banco.abrir() as conn:
        evento = _obter(conn, evento_id, editar=True)
        eventos.excluir(conn, evento_id)
        contas.auditar(conn, conta().id, "evento_excluido", "evento", evento_id, {"nome": evento["nome"]}, ip=ip())
    flash(f'Evento "{evento["nome"]}" excluído.', "sucesso")
    return redirect(url_for("ev.lista"))


@bp.post("/eventos/<int:evento_id>/reavaliar")
def reavaliar(evento_id: int) -> Response:
    """Reclassifica com os dados já gravados (não chama a API)."""
    with banco.abrir() as conn:
        _obter(conn, evento_id)
        evento = eventos.obter_interno(conn, evento_id)
        resultado = monitoramento.avaliar_evento(conn, evento)
        if resultado.mudou:
            notificacoes.risco_alterado(conn, evento, resultado)
    textos = {"aguardando_dados": "A previsão disponível ainda não alcança a data do evento.",
              "encerrado": "O evento já terminou.", "suspenso": "O evento está cancelado ou concluído."}
    flash(textos.get(resultado.monitoramento, "Classificação recalculada com a previsão mais recente gravada."),
          "sucesso")
    return redirect(url_for("ev.detalhe", evento_id=evento_id))


# --- Links públicos dos responsáveis -------------------------------------------------
def _destinatario(token: str) -> Any:
    with banco.abrir() as conn:
        return eventos.destinatario_por_token(conn, token)


def _link_invalido() -> tuple[str, int]:
    return render_template("mensagem.html", titulo="Link inválido",
                           textos=["Este link não existe ou não vale mais."]), 404


@bp.route("/contato/confirmar/<token>", methods=["GET", "POST"])
@publica
@sem_csrf
def contato_confirmar(token: str) -> str | tuple[str, int]:
    destinatario = _destinatario(token)
    if destinatario is None:
        return _link_invalido()
    if request.method == "GET":
        return render_template(
            "mensagem.html", titulo="Confirmar avisos de eventos",
            textos=[f"Confirme para que {destinatario['email']} receba os avisos de risco dos eventos "
                    "em que foi indicado como responsável."],
            botao="Confirmar",
        )
    with banco.abrir() as conn:
        eventos.confirmar_destinatario(conn, destinatario["id"])
    return render_template("mensagem.html", titulo="Confirmado",
                           textos=["Pronto: você vai receber os avisos de risco desses eventos. "
                                   "Todo e-mail traz um link para parar de receber."])


@bp.route("/contato/descadastrar/<token>", methods=["GET", "POST"])
@publica
@sem_csrf
def contato_descadastrar(token: str) -> str | tuple[str, int]:
    destinatario = _destinatario(token)
    if destinatario is None:
        return _link_invalido()
    if request.method == "GET":
        return render_template(
            "mensagem.html", titulo="Parar de receber avisos",
            textos=[f"Confirme para que {destinatario['email']} não receba mais avisos de eventos do ClimaOps."],
            botao="Parar de receber",
        )
    with banco.abrir() as conn:
        eventos.descadastrar_destinatario(conn, destinatario["id"])
        notificacoes.cancelar_do_destinatario(conn, destinatario_id=destinatario["id"])
    return render_template("mensagem.html", titulo="Pronto",
                           textos=["Este e-mail não vai mais receber avisos de eventos do ClimaOps."])
