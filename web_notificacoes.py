"""Central de notificações, preferências, webhooks e a conta do usuário (incluindo LGPD)."""

from __future__ import annotations

import json
import secrets
import sqlite3
from typing import Any

from flask import Blueprint, Response, flash, g, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash

import banco
import contas
import localidades
import notificacoes
import preferencias
import risco
from web_apoio import conta, exigir, inteiro, ip, publica, sem_csrf

bp = Blueprint("notif", __name__)

MAX_WEBHOOKS = 5


# --- Central ----------------------------------------------------------------------
@bp.get("/notificacoes")
@exigir("notificacoes_proprias")
def central() -> str:
    apenas = request.args.get("filtro") == "nao_lidas"
    with banco.abrir() as conn:
        lista = notificacoes.da_conta(conn, conta().id, apenas_nao_lidas=apenas, limite=200)
        entregas = notificacoes.entregas(conn, conta().id, limite=50)
    return render_template("notificacoes.html", lista=lista, entregas=entregas, apenas=apenas,
                           tipos=notificacoes.TIPOS, status=notificacoes.STATUS,
                           criticidades=notificacoes.CRITICIDADES)


@bp.post("/notificacoes/lidas")
@exigir("notificacoes_proprias")
def marcar_lidas() -> Response:
    with banco.abrir() as conn:
        notificacoes.marcar_lida(conn, conta().id, inteiro(request.form.get("id")))
    return redirect(url_for("notif.central"))


# --- Preferências -----------------------------------------------------------------
@bp.get("/preferencias")
@exigir("preferencias")
def preferencias_tela() -> str:
    with banco.abrir() as conn:
        efetivas = preferencias.efetivas(conn, conta())
        pessoais = preferencias.pessoais(conn, conta().id)
        lista_perfis = preferencias.perfis(conn)
        locais = localidades.visiveis(conn, conta(), apenas_ativas=True)
        hooks = conn.execute("SELECT id, nome, url, ativo, criado_em FROM webhooks WHERE conta_id = ? "
                             "ORDER BY id", (conta().id,)).fetchall()
    return render_template(
        "preferencias.html", prefs=efetivas, personalizado=bool(pessoais), perfis=lista_perfis,
        locais=locais, webhooks=hooks, canais=preferencias.CANAIS, tipos=notificacoes.TIPOS,
        fatores=risco.FATORES, niveis=preferencias.NIVEIS, telegram=_telegram_configurado(),
        segredo=session.pop("segredo_webhook", None),
    )


def _telegram_configurado() -> bool:
    import canais

    return canais.CANAIS["telegram"].configurado()


@bp.post("/preferencias")
@exigir("preferencias")
def salvar_preferencias() -> Response:
    form = request.form
    with banco.abrir() as conn:
        perfil = form.get("perfil_uso", "")
        if perfil and conn.execute("SELECT 1 FROM perfis WHERE codigo = ?", (perfil,)).fetchone():
            contas.alterar(conn, conta().id, perfil_uso=perfil)
        if form.get("restaurar"):
            conn.execute("DELETE FROM preferencias_usuarios WHERE conta_id = ?", (conta().id,))
            flash("Preferências do perfil restauradas.", "sucesso")
            return redirect(url_for("notif.preferencias_tela"))
        try:
            dados = preferencias.validar(
                {
                    "nivel_minimo": form.get("nivel_minimo"),
                    "canais": form.getlist("canais"),
                    "tipos": form.getlist("tipos"),
                    "fatores": form.getlist("fatores"),
                    "silencio_inicio": form.get("silencio_inicio"),
                    "silencio_fim": form.get("silencio_fim"),
                    "telegram_chat_id": form.get("telegram_chat_id"),
                    "boletim_ativo": form.get("boletim_ativo"),
                    "boletim_horario": form.get("boletim_horario"),
                    "boletim_localidades": form.getlist("boletim_localidades"),
                },
                tuple(notificacoes.TIPOS), tuple(risco.FATORES),
            )
        except preferencias.ErroPreferencias as erro:
            flash(str(erro), "erro")
            return redirect(url_for("notif.preferencias_tela"))
        preferencias.salvar(conn, conta().id, dados)
        quer_email = "email" in dados["canais"]
        if quer_email != conta().receber_email:
            # O consentimento fica registrado com data (LGPD); sair também cancela a fila.
            contas.alterar(conn, conta().id, receber_email=quer_email)
            contas.auditar(conn, conta().id, "consentimento_email", detalhes={"aceito": quer_email}, ip=ip())
            if not quer_email:
                notificacoes.cancelar_do_destinatario(conn, conta_id=conta().id)
    flash("Preferências salvas.", "sucesso")
    return redirect(url_for("notif.preferencias_tela"))


@bp.post("/preferencias/webhooks")
@exigir("preferencias")
def webhooks() -> Response:
    form = request.form
    with banco.abrir() as conn:
        if form.get("acao") == "remover":
            conn.execute("DELETE FROM webhooks WHERE id = ? AND conta_id = ?",
                         (inteiro(form.get("id")), conta().id))
            flash("Webhook removido.", "sucesso")
            return redirect(url_for("notif.preferencias_tela", _anchor="webhooks"))
        url = form.get("url", "").strip()
        nome = form.get("nome", "").strip()[:60] or "Webhook"
        total = conn.execute("SELECT COUNT(*) FROM webhooks WHERE conta_id = ?", (conta().id,)).fetchone()[0]
        if total >= MAX_WEBHOOKS:
            flash(f"Limite de {MAX_WEBHOOKS} webhooks por conta.", "erro")
        elif not url.startswith("https://") or len(url) > 500 or any(c.isspace() for c in url):
            flash("Informe uma URL https:// válida.", "erro")
        else:
            segredo = secrets.token_urlsafe(32)
            try:
                conn.execute(
                    "INSERT INTO webhooks (conta_id, nome, url, segredo, criado_em) VALUES (?, ?, ?, ?, ?)",
                    (conta().id, nome, url, segredo, banco.agora_utc()),
                )
            except sqlite3.IntegrityError:
                flash("Este webhook já está cadastrado.", "erro")
            else:
                contas.auditar(conn, conta().id, "webhook_criado", ip=ip())
                session["segredo_webhook"] = segredo  # mostrado uma única vez
                flash("Webhook cadastrado. Copie o segredo agora: ele não será mostrado de novo.", "sucesso")
    return redirect(url_for("notif.preferencias_tela", _anchor="webhooks"))


@bp.route("/preferencias/email/cancelar/<token>", methods=["GET", "POST"])
@publica
@sem_csrf
def cancelar_email(token: str) -> str | tuple[str, int]:
    """Link de todo e-mail enviado a uma conta: para o envio sem precisar de login."""
    with banco.abrir() as conn:
        alvo = contas.conta_do_descadastro(conn, token)
        if alvo is None:
            return render_template("mensagem.html", titulo="Link inválido",
                                   textos=["Este link não existe ou não vale mais."]), 404
        if request.method == "GET":
            return render_template("mensagem.html", titulo="Parar de receber e-mails",
                                   textos=[f"Confirme para que {alvo.email} não receba mais e-mails do ClimaOps. "
                                           "As notificações continuam na central, dentro do sistema."],
                                   botao="Parar de receber")
        contas.alterar(conn, alvo.id, receber_email=False)
        notificacoes.cancelar_do_destinatario(conn, conta_id=alvo.id)
        contas.auditar(conn, alvo.id, "consentimento_email", detalhes={"aceito": False, "via": "link"})
    return render_template("mensagem.html", titulo="Pronto",
                           textos=["Você não vai mais receber e-mails do ClimaOps."])


# --- Minha conta ---------------------------------------------------------------------
@bp.route("/conta", methods=["GET", "POST"])
def minha_conta() -> Response | str | tuple[str, int]:
    if request.method == "GET":
        return render_template("conta.html")
    form = request.form
    with banco.abrir() as conn:
        try:
            if form.get("acao") == "senha":
                linha = conn.execute("SELECT senha_hash FROM contas WHERE id = ?", (conta().id,)).fetchone()
                if not check_password_hash(linha["senha_hash"] or "", form.get("atual", "")):
                    raise contas.ErroConta("A senha atual não confere.")
                if form.get("senha", "") != form.get("confirmacao", ""):
                    raise contas.ErroConta("A confirmação não confere com a nova senha.")
                contas.definir_senha(conn, conta().id, form.get("senha", ""))
                contas.auditar(conn, conta().id, "senha_alterada", ip=ip())
                # A troca encerra as outras sessões; esta continua com a geração nova.
                session["gen"] = contas.obter(conn, conta().id).sessao_geracao
                flash("Senha alterada. As outras sessões foram encerradas.", "sucesso")
            else:
                fuso = form.get("fuso", conta().fuso).strip()
                if localidades.zona(fuso) is None:
                    raise contas.ErroConta("Fuso horário inválido (use, por exemplo, America/Sao_Paulo).")
                contas.alterar(conn, conta().id, nome=form.get("nome", ""), fuso=fuso)
                flash("Dados atualizados.", "sucesso")
        except contas.ErroConta as erro:
            conn.rollback()
            flash(str(erro), "erro")
            return render_template("conta.html"), 400
    return redirect(url_for("notif.minha_conta"))


@bp.get("/conta/meus-dados.json")
def exportar_dados() -> Response:
    """Portabilidade (LGPD): os dados pessoais da conta, sem senha nem tokens."""
    with banco.abrir() as conn:
        def linhas(sql: str) -> list[dict[str, Any]]:
            return [dict(r) for r in conn.execute(sql, (conta().id,))]

        corpo = {
            "conta": linhas("SELECT id, nome, email, papel, perfil_uso, fuso, receber_email, "
                            "consentimento_email_em, ultimo_login_em, criado_em FROM contas WHERE id = ?"),
            "preferencias": linhas("SELECT dados, atualizado_em FROM preferencias_usuarios WHERE conta_id = ?"),
            "localidades": linhas("SELECT nome, cidade, estado, pais, latitude, longitude, categoria, responsavel, "
                                  "favorita, ativa, criado_em FROM localidades_monitoradas WHERE conta_id = ?"),
            "eventos": linhas("SELECT nome, descricao, categoria, endereco, inicio, fim, responsavel, ambiente, "
                              "participantes, observacoes, plano_contingencia, status, criado_em "
                              "FROM eventos WHERE conta_id = ?"),
            "notificacoes": linhas("SELECT canal, tipo, criticidade, titulo, status, criado_em, lida_em "
                                   "FROM notificacoes WHERE conta_id = ?"),
            "auditoria": linhas("SELECT acao, alvo_tipo, alvo_id, ip, criado_em FROM logs_auditoria WHERE conta_id = ?"),
        }
        contas.auditar(conn, conta().id, "dados_exportados", ip=ip())
    resposta = Response(json.dumps(corpo, ensure_ascii=False, indent=2, default=str),
                        mimetype="application/json")
    resposta.headers["Content-Disposition"] = "attachment; filename=meus-dados-climaops.json"
    return resposta


@bp.post("/conta/excluir")
def excluir_conta() -> Response:
    with banco.abrir() as conn:
        linha = conn.execute("SELECT senha_hash FROM contas WHERE id = ?", (conta().id,)).fetchone()
        if not check_password_hash(linha["senha_hash"] or "", request.form.get("senha", "")):
            flash("Senha incorreta. A conta não foi excluída.", "erro")
            return redirect(url_for("notif.minha_conta"))
        if contas.ultimo_admin(conn, conta().id):
            flash("Você é o único administrador. Promova outra conta antes de excluir a sua.", "erro")
            return redirect(url_for("notif.minha_conta"))
        contas.auditar(conn, None, "conta_excluida_pelo_titular", "conta", conta().id, ip=ip())
        contas.excluir(conn, conta().id)
    session.clear()
    g.conta = None
    flash("Sua conta e seus dados foram excluídos.", "sucesso")
    return redirect(url_for("login"))
