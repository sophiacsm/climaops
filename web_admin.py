"""Administração: contas, assinantes por cidade, regras de risco, recomendações,
fila de notificações, auditoria e configurações gerais."""

from __future__ import annotations

import logging
import sqlite3
from typing import Any

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for
from werkzeug.wrappers import Response

import alertas
import banco
import contas
import eventos
import notificacoes
import preferencias
import risco
from web_apoio import exigir, inteiro, ip

log = logging.getLogger("climaops.web")
bp = Blueprint("admin", __name__, url_prefix="/admin")


def _numero(valor: Any) -> float | None:
    texto = str(valor or "").strip().replace(",", ".")
    if not texto:
        return None
    try:
        return float(texto)
    except ValueError as exc:
        raise ValueError(f"Valor inválido: {valor}") from exc


@bp.get("")
@exigir("contas")
def inicio() -> str:
    with banco.abrir() as conn:
        resumo = {
            "contas": contas.total(conn),
            "assinantes": conn.execute("SELECT COUNT(*) FROM usuarios WHERE confirmado_em IS NOT NULL").fetchone()[0],
            "regras": conn.execute("SELECT COUNT(*) FROM regras_risco WHERE ativa = 1").fetchone()[0],
            "fila": notificacoes.resumo_fila(conn),
        }
    return render_template("admin/inicio.html", resumo=resumo)


# --- Contas ------------------------------------------------------------------------
@bp.get("/contas")
@exigir("contas")
def lista_contas() -> str:
    with banco.abrir() as conn:
        lista = contas.listar(conn)
        perfis = preferencias.perfis(conn)
    return render_template("admin/contas.html", lista=lista, papeis=contas.ROTULOS_PAPEL, perfis=perfis,
                           form={})


def _convidar(conta: contas.Conta, token: str) -> None:
    from app import _enviar_link_conta

    try:
        simulado = _enviar_link_conta(conta, token, "convite")
    except alertas.ErroEnvioEmail:
        flash("O convite não pôde ser enviado por e-mail. Use “Reenviar convite”.", "aviso")
        return
    if simulado:
        flash("Modo simulação: o convite, com o link, foi impresso no terminal do servidor.", "aviso")
    else:
        flash(f"Convite enviado para {conta.email}.", "sucesso")


@bp.post("/contas")
@exigir("contas")
def criar_conta() -> Response | str | tuple[str, int]:
    form = request.form
    try:
        with banco.abrir() as conn:
            conta_id = contas.criar(conn, form.get("nome", ""), form.get("email", ""),
                                    form.get("papel", "usuario"), perfil_uso=form.get("perfil_uso") or "pessoal")
            token = contas.emitir_token(conn, conta_id, "convite")
            contas.auditar(conn, g.conta.id, "conta_criada", "conta", conta_id, {"papel": form.get("papel")}, ip=ip())
            nova = contas.obter(conn, conta_id)
    except contas.ErroConta as erro:
        flash(str(erro), "erro")
        with banco.abrir() as conn:
            lista, perfis = contas.listar(conn), preferencias.perfis(conn)
        return render_template("admin/contas.html", lista=lista, papeis=contas.ROTULOS_PAPEL,
                               perfis=perfis, form=form), 400
    flash(f"Conta de {nova.nome} criada. A pessoa define a senha pelo link do convite (válido por 72 horas).",
          "sucesso")
    _convidar(nova, token)
    return redirect(url_for("admin.lista_contas"))


@bp.post("/contas/<int:conta_id>")
@exigir("contas")
def alterar_conta(conta_id: int) -> Response:
    acao = request.form.get("acao", "")
    with banco.abrir() as conn:
        alvo = contas.obter(conn, conta_id)
        if alvo is None:
            abort(404)
        protegido = contas.ultimo_admin(conn, conta_id)
        if acao == "papel":
            papel = request.form.get("papel", "")
            if protegido and papel != "admin":
                flash("Esta é a única conta de administrador ativa: promova outra antes.", "erro")
            else:
                try:
                    contas.alterar(conn, conta_id, papel=papel)
                except contas.ErroConta as erro:
                    flash(str(erro), "erro")
                else:
                    contas.auditar(conn, g.conta.id, "papel_alterado", "conta", conta_id, {"papel": papel}, ip=ip())
                    flash(f"Papel de {alvo.nome} alterado.", "sucesso")
        elif acao == "ativar":
            if protegido and alvo.ativo:
                flash("Não é possível desativar o único administrador ativo.", "erro")
            else:
                contas.alterar(conn, conta_id, ativo=not alvo.ativo)
                contas.auditar(conn, g.conta.id, "conta_desativada" if alvo.ativo else "conta_reativada",
                               "conta", conta_id, ip=ip())
                flash(f"Conta de {alvo.nome} {'desativada' if alvo.ativo else 'reativada'}.", "sucesso")
        elif acao == "sessoes":
            contas.encerrar_sessoes(conn, conta_id)
            contas.auditar(conn, g.conta.id, "sessoes_encerradas", "conta", conta_id, ip=ip())
            flash(f"Sessões de {alvo.nome} encerradas.", "sucesso")
        elif acao == "convite":
            token = contas.emitir_token(conn, conta_id, "convite")
            contas.auditar(conn, g.conta.id, "convite_reenviado", "conta", conta_id, ip=ip())
            conn.commit()
            _convidar(alvo, token)
        elif acao == "excluir":
            if protegido or conta_id == g.conta.id:
                flash("Não é possível excluir esta conta por aqui.", "erro")
            else:
                contas.auditar(conn, g.conta.id, "conta_excluida", "conta", conta_id, ip=ip())
                contas.excluir(conn, conta_id)
                flash(f"Conta de {alvo.nome} excluída, com as localidades e os eventos dela.", "sucesso")
        else:
            abort(400)
    return redirect(url_for("admin.lista_contas"))


# --- Assinantes por cidade (o cadastro original do sistema) -------------------------------
def renderizar_assinantes(cadastro: Any = None) -> str | tuple[str, int]:
    with banco.abrir() as conn:
        usuarios = banco.listar_usuarios(conn)
    corpo = render_template("admin/assinantes.html", usuarios=usuarios, cadastro=cadastro or {})
    return (corpo, 400) if cadastro else corpo


@bp.get("/assinantes")
@exigir("assinantes")
def assinantes() -> str | tuple[str, int]:
    return renderizar_assinantes()


# --- Regras de risco ---------------------------------------------------------------
@bp.route("/regras", methods=["GET", "POST"])
@exigir("regras")
def regras() -> Response | str:
    with banco.abrir() as conn:
        if request.method == "POST":
            try:
                _salvar_regra(conn, request.form)
            except (ValueError, sqlite3.IntegrityError) as erro:
                conn.rollback()
                flash(str(erro) if isinstance(erro, ValueError) else "Já existe uma regra para esta combinação.",
                      "erro")
            return redirect(url_for("admin.regras", _anchor=request.form.get("fator", "")))
        lista = conn.execute("SELECT * FROM regras_risco ORDER BY fator, categoria != '', categoria, "
                             "ambiente != '', ambiente").fetchall()
    return render_template("admin/regras.html", lista=lista, fatores=risco.FATORES,
                           categorias=eventos.CATEGORIAS, ambientes=eventos.AMBIENTES)


def _salvar_regra(conn: sqlite3.Connection, form: Any) -> None:
    acao = form.get("acao")
    regra_id = inteiro(form.get("id"))
    if acao == "excluir":
        linha = conn.execute("SELECT * FROM regras_risco WHERE id = ?", (regra_id,)).fetchone()
        if linha is None or (not linha["categoria"] and not linha["ambiente"]):
            raise ValueError("A regra geral de um fator não pode ser excluída (pode ser desativada).")
        conn.execute("DELETE FROM regras_risco WHERE id = ?", (regra_id,))
        contas.auditar(conn, g.conta.id, "regra_excluida", "regra", regra_id, dict(linha), ip=ip())
        flash("Regra excluída.", "sucesso")
        return
    fator = form.get("fator", "")
    if fator not in risco.FATORES:
        raise ValueError("Fator desconhecido.")
    limites = [_numero(form.get(n)) for n in ("moderado", "alto", "critico")]
    sentido = risco.FATORES[fator].sentido
    definidos = [v for v in limites if v is not None]
    if any((b - a) * sentido < 0 for a, b in zip(definidos, definidos[1:])):
        raise ValueError("Os limites precisam piorar do moderado para o crítico "
                         + ("(valores crescentes)." if sentido > 0 else "(valores decrescentes)."))
    ativa = 1 if form.get("ativa") else 0
    if acao == "nova":
        categoria = form.get("categoria", "")
        ambiente = form.get("ambiente", "")
        if categoria and categoria not in eventos.CATEGORIAS or ambiente and ambiente not in eventos.AMBIENTES:
            raise ValueError("Categoria ou ambiente inválido.")
        conn.execute(
            "INSERT INTO regras_risco (fator, categoria, ambiente, moderado, alto, critico, ativa, atualizado_em) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (fator, categoria, ambiente, *limites, ativa, banco.agora_utc()),
        )
        contas.auditar(conn, g.conta.id, "regra_criada", "regra", fator,
                       {"categoria": categoria, "ambiente": ambiente, "limites": limites}, ip=ip())
    else:
        anterior = conn.execute("SELECT * FROM regras_risco WHERE id = ?", (regra_id,)).fetchone()
        if anterior is None:
            abort(404)
        conn.execute(
            "UPDATE regras_risco SET moderado = ?, alto = ?, critico = ?, ativa = ?, atualizado_em = ? WHERE id = ?",
            (*limites, ativa, banco.agora_utc(), regra_id),
        )
        contas.auditar(conn, g.conta.id, "regra_alterada", "regra", regra_id,
                       {"antes": [anterior["moderado"], anterior["alto"], anterior["critico"], anterior["ativa"]],
                        "depois": [*limites, ativa]}, ip=ip())
    flash("Regra salva. A próxima avaliação dos eventos já usa os novos limites.", "sucesso")


# --- Recomendações -----------------------------------------------------------------
GRUPOS = sorted({d.grupo for d in risco.FATORES.values()})


@bp.route("/recomendacoes", methods=["GET", "POST"])
@exigir("regras")
def recomendacoes() -> Response | str:
    with banco.abrir() as conn:
        if request.method == "POST":
            form = request.form
            texto = form.get("texto", "").strip()
            if form.get("acao") == "alternar":
                conn.execute("UPDATE recomendacoes SET ativa = 1 - ativa WHERE id = ?", (inteiro(form.get("id")),))
            elif not texto or len(texto) > 300:
                flash("Escreva a recomendação (até 300 caracteres).", "erro")
            elif form.get("grupo") not in GRUPOS or form.get("nivel_minimo") not in risco.NIVEIS[1:] \
                    or form.get("ambiente", "") not in ("", *eventos.AMBIENTES):
                flash("Grupo, nível ou ambiente inválido.", "erro")
            elif form.get("acao") == "nova":
                conn.execute("INSERT INTO recomendacoes (grupo, nivel_minimo, ambiente, ordem, texto) "
                             "VALUES (?, ?, ?, 99, ?)",
                             (form["grupo"], form["nivel_minimo"], form.get("ambiente", ""), texto))
                flash("Recomendação criada.", "sucesso")
            else:
                conn.execute("UPDATE recomendacoes SET grupo = ?, nivel_minimo = ?, ambiente = ?, texto = ? "
                             "WHERE id = ?", (form["grupo"], form["nivel_minimo"], form.get("ambiente", ""),
                                              texto, inteiro(form.get("id"))))
                flash("Recomendação salva.", "sucesso")
            contas.auditar(conn, g.conta.id, "recomendacao_" + (form.get("acao") or "alterada"),
                           "recomendacao", form.get("id"), ip=ip())
            return redirect(url_for("admin.recomendacoes"))
        lista = conn.execute("SELECT * FROM recomendacoes ORDER BY grupo, ordem, id").fetchall()
    return render_template("admin/recomendacoes.html", lista=lista, grupos=GRUPOS,
                           niveis=risco.NIVEIS[1:], ambientes=eventos.AMBIENTES)


# --- Fila de notificações ------------------------------------------------------------
@bp.route("/notificacoes", methods=["GET", "POST"])
@exigir("configuracoes")
def fila() -> Response | str:
    with banco.abrir() as conn:
        if request.method == "POST":
            alvo = inteiro(request.form.get("id")) or 0
            if request.form.get("acao") == "reenviar":
                ok = notificacoes.reenviar(conn, alvo)
                flash("Notificação de volta à fila." if ok else "Só falhas, incertas e canceladas podem voltar.",
                      "sucesso" if ok else "erro")
            else:
                ok = notificacoes.cancelar(conn, alvo)
                flash("Notificação cancelada." if ok else "Não é possível cancelar esta notificação.",
                      "sucesso" if ok else "erro")
            contas.auditar(conn, g.conta.id, f"notificacao_{request.form.get('acao')}", "notificacao", alvo, ip=ip())
            return redirect(url_for("admin.fila", status=request.args.get("status", "")))
        filtro = request.args.get("status", "")
        lista = notificacoes.fila(conn, [filtro] if filtro in notificacoes.STATUS else None)
        resumo = notificacoes.resumo_fila(conn)
        antigos = conn.execute(
            "SELECT a.tipo, a.data_ref, a.enviado_em, a.simulado, u.email FROM alertas_enviados a "
            "JOIN usuarios u ON u.id = a.usuario_id ORDER BY a.enviado_em DESC LIMIT 50"
        ).fetchall()
    return render_template("admin/notificacoes.html", lista=lista, resumo=resumo, filtro=filtro,
                           status=notificacoes.STATUS, tipos=notificacoes.TIPOS, antigos=antigos)


# --- Auditoria e configurações ---------------------------------------------------------
@bp.get("/auditoria")
@exigir("auditoria")
def auditoria() -> str:
    acao = request.args.get("acao") or None
    with banco.abrir() as conn:
        lista = conn.execute(
            "SELECT l.*, c.nome AS conta_nome FROM logs_auditoria l LEFT JOIN contas c ON c.id = l.conta_id "
            + ("WHERE l.acao = ? " if acao else "") + "ORDER BY l.id DESC LIMIT 300",
            (acao,) if acao else (),
        ).fetchall()
        acoes = [r[0] for r in conn.execute("SELECT DISTINCT acao FROM logs_auditoria ORDER BY acao")]
    return render_template("admin/auditoria.html", lista=lista, acoes=acoes, acao=acao or "")


@bp.route("/configuracoes", methods=["GET", "POST"])
@exigir("configuracoes")
def configuracoes() -> Response | str:
    with banco.abrir() as conn:
        if request.method == "POST":
            try:
                for chave in preferencias.CONFIGURACOES:
                    if chave in request.form:
                        preferencias.definir_configuracao(conn, chave, request.form[chave], g.conta.id)
            except preferencias.ErroPreferencias as erro:
                conn.rollback()
                flash(str(erro), "erro")
            else:
                contas.auditar(conn, g.conta.id, "configuracoes_alteradas", ip=ip())
                flash("Configurações salvas.", "sucesso")
            return redirect(url_for("admin.configuracoes"))
        valores = {chave: preferencias.configuracao(conn, chave) for chave in preferencias.CONFIGURACOES}
    return render_template("admin/configuracoes.html", valores=valores, descricoes=preferencias.CONFIGURACOES)
