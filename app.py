"""Aplicação web do ClimaOps: contas, segurança, consulta, assinantes, links e saúde.

As telas de cada módulo ficam nos blueprints web_*.py, registrados no fim.
"""

from __future__ import annotations

import json
import logging
import secrets
import sys
import time
from datetime import datetime, timedelta
from typing import Any

from flask import (
    Flask,
    abort,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from werkzeug.wrappers import Response

import alertas
import api_clima
import armazenamento
import banco
import config
import contas
import pipeline
import registro
import risco
import saude
from web_apoio import MENU, exigir, ip, publica, sem_csrf

log = logging.getLogger("climaops.web")

app = Flask(__name__)
# Sem chave no .env, as sessões simplesmente expiram quando o servidor reinicia.
app.secret_key = config.FLASK_SECRET_KEY or secrets.token_hex(32)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=config.URL_PUBLICA.startswith("https://"),
    # O cookie expira no navegador; o servidor também confere os prazos (abaixo).
    PERMANENT_SESSION_LIFETIME=timedelta(hours=config.SESSAO_MAXIMA_HORAS),
    MAX_CONTENT_LENGTH=1_000_000,
)

# Só recursos da própria aplicação; estilos embutidos continuam permitidos.
POLITICA_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; connect-src 'self'; form-action 'self'; "
    "frame-ancestors 'none'; base-uri 'none'; object-src 'none'"
)

DIAS_NA_TABELA = 15
ICONES = {
    "snow": "❄️", "rain": "🌧️", "fog": "🌫️", "wind": "💨", "cloudy": "☁️",
    "partly-cloudy-day": "⛅", "partly-cloudy-night": "☁️",
    "clear-day": "☀️", "clear-night": "🌙",
}
TIPOS_PRECIPITACAO = {
    "rain": "chuva", "snow": "neve", "freezingrain": "chuva congelante", "ice": "gelo",
}
DIAS_DA_SEMANA = ("seg", "ter", "qua", "qui", "sex", "sáb", "dom")

# Sem ADMIN_SENHA, a configuração inicial exige uma senha que só vale nesta execução.
# Fácil de ler e digitar: sem 0/o, 1/l/i; 12 caracteres de 31 símbolos (cerca de 59 bits),
# com tentativas limitadas por endereço.
_ALFABETO_SENHA = "abcdefghjkmnpqrstuvwxyz23456789"
_SENHA_TEMPORARIA = "-".join(
    "".join(secrets.choice(_ALFABETO_SENHA) for _ in range(4)) for _ in range(3)
)
_falhas_login: dict[str, tuple[int, float]] = {}
_logs_configurados = False


# --- Filtros de template (todos aceitam valores nulos) ----------------------
@app.template_filter("fmt")
def _filtro_fmt(valor: Any, unidade: str = "", casas: int = 1) -> str:
    return api_clima.formatar(valor, unidade, casas)


@app.template_filter("data_curta")
def _filtro_data_curta(valor: Any) -> str:
    """Converte '2026-11-05' em 'qui 05/11'."""
    data = alertas.ler_data_hora(valor)
    if not data:
        return str(valor) if valor else "—"
    return f"{DIAS_DA_SEMANA[data.weekday()]} {data.strftime('%d/%m')}"


@app.template_filter("data_hora")
def _filtro_data_hora(valor: Any) -> str:
    """Converte '2026-12-23T14:00' (hora local, sem fuso) em '23/12/2026 14:00'."""
    if not valor:
        return "—"
    try:
        return datetime.fromisoformat(str(valor)).strftime("%d/%m/%Y %H:%M")
    except ValueError:
        return str(valor)


@app.template_filter("hora")
def _filtro_hora(valor: Any) -> str:
    """Converte '05:07:27' ou '2026-12-23T05:00:00' em '05:07' / '05:00'."""
    if not valor:
        return "—"
    texto = str(valor)
    return texto[11:16] if "T" in texto else texto[:5]


@app.template_filter("hora_local")
def _filtro_hora_local(valor: Any) -> str:
    """Converte um ISO (UTC ou local) em 'dd/mm/aaaa HH:MM' no horário do servidor."""
    return saude.hora_local(str(valor) if valor else None)


@app.template_filter("idade")
def _filtro_idade(minutos: Any) -> str:
    if minutos is None:
        return "idade desconhecida"
    minutos = int(minutos)
    if minutos < 60:
        return f"há {minutos} min"
    if minutos < 48 * 60:
        return f"há {minutos // 60} h"
    return f"há {minutos // 1440} dias"


@app.template_filter("origem")
def _filtro_origem(valor: Any) -> str:
    """Domínio do link de um aviso oficial, como 'avisos.inmet.gov.br'."""
    return alertas.origem_aviso(str(valor) if valor else None) or "não informada"


@app.template_filter("icone")
def _filtro_icone(valor: Any) -> str:
    return ICONES.get(str(valor), "")


@app.template_filter("tipo_precipitacao")
def _filtro_tipo_precipitacao(valor: Any) -> str:
    """Traduz a lista de preciptype, que pode ser nula (ou texto separado por vírgulas)."""
    if not valor:
        return "—"
    if isinstance(valor, str):
        valor = [v for v in valor.split(",") if v]
    return ", ".join(TIPOS_PRECIPITACAO.get(str(tipo), str(tipo)) for tipo in valor)


@app.template_filter("fromjson")
def _filtro_fromjson(valor: Any) -> Any:
    """Lê um texto JSON guardado no banco; texto inválido vira None em vez de erro na página."""
    try:
        return json.loads(valor) if valor else None
    except (TypeError, ValueError):
        return None


# --- Acesso: contas, sessão e CSRF -------------------------------------------
def _token_csrf() -> str:
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


def _visao() -> Any:
    return app.view_functions.get(request.endpoint or "")


def _rota_publica() -> bool:
    return request.endpoint == "static" or bool(getattr(_visao(), "_publica", False))


@app.before_request
def _configurar_logs() -> None:
    """Configura os logs no primeiro acesso: assim funciona também com o waitress."""
    global _logs_configurados
    if not _logs_configurados:
        registro.configurar("web")
        _logs_configurados = True


def _sessao_expirada(agora: float) -> bool:
    login_em = session.get("login_em")
    visto_em = session.get("visto_em")
    if not isinstance(login_em, (int, float)) or not isinstance(visto_em, (int, float)):
        return True  # sessão sem prazos (anterior a esta versão): pede login de novo
    return (
        agora - visto_em > config.SESSAO_INATIVIDADE_MIN * 60
        or agora - login_em > config.SESSAO_MAXIMA_HORAS * 3600
    )


@app.before_request
def _carregar_conta() -> None:
    """Põe em g.conta a conta da sessão, se ela ainda vale.

    A sessão deixa de valer se a conta foi desativada, se a senha ou o papel
    mudaram (a geração da sessão muda) ou se os prazos passaram.
    """
    g.conta = None
    conta_id = session.get("conta_id")
    if not conta_id or request.endpoint == "static":
        return
    if _sessao_expirada(time.time()):
        session.clear()
        g.sessao_expirada = True
        return
    with banco.abrir() as conn:
        conta = contas.obter(conn, conta_id)
    if conta is None or not conta.ativo or conta.sessao_geracao != session.get("gen"):
        session.clear()
        g.sessao_expirada = True
        return
    g.conta = conta


@app.before_request
def _exigir_login() -> Response | None:
    if _rota_publica():
        return None
    if g.conta is None:
        if g.get("sessao_expirada"):
            flash("Sua sessão expirou. Entre de novo.", "aviso")
        return redirect(url_for("login"))
    session["visto_em"] = time.time()
    return None


@app.before_request
def _verificar_csrf() -> Response | None:
    """Recusa POST sem o token da sessão: outro site não consegue enviar os formulários."""
    if request.method != "POST" or getattr(_visao(), "_sem_csrf", False):
        return None
    esperado = session.get("csrf", "").encode()
    recebido = request.form.get("csrf_token", "").encode()
    if esperado and secrets.compare_digest(esperado, recebido):
        return None
    flash("Sua sessão expirou. Tente novamente.", "erro")
    return redirect(url_for("painel.inicio") if g.conta else url_for("login"))


@app.after_request
def _cabecalhos_de_seguranca(resposta: Response) -> Response:
    """Evita guardar dados pessoais em cache e vazar os tokens dos links em Referer."""
    resposta.headers["Cache-Control"] = "no-store"
    resposta.headers["Referrer-Policy"] = "no-referrer"
    resposta.headers["X-Content-Type-Options"] = "nosniff"
    resposta.headers["X-Frame-Options"] = "DENY"
    resposta.headers["Content-Security-Policy"] = POLITICA_CSP
    return resposta


def _menu() -> list[dict[str, Any]]:
    conta = g.get("conta")
    if conta is None:
        return []
    atual = request.endpoint or ""
    itens = []
    for endpoint, rotulo, icone, permissao in MENU:
        if permissao and not conta.pode(permissao):
            continue
        prefixo = endpoint.split(".")[0]
        ativo = atual == endpoint or (
            prefixo in ("locais", "ev", "admin") and atual.startswith(prefixo + ".")
            and not (endpoint == "locais.lista" and atual == "locais.mapa")
            and not (endpoint == "locais.mapa" and atual != "locais.mapa")
        )
        itens.append({"endpoint": endpoint, "rotulo": rotulo, "icone": icone, "ativo": ativo})
    return itens


def _nao_lidas() -> int:
    if g.get("conta") is None:
        return 0
    import notificacoes

    with banco.abrir() as conn:
        return notificacoes.nao_lidas(conn, g.conta.id)


@app.context_processor
def _variaveis_globais() -> dict[str, Any]:
    return {
        "csrf_token": _token_csrf,
        "atribuicao_texto": config.ATRIBUICAO_TEXTO,
        "atribuicao_url": config.ATRIBUICAO_URL,
        "nome_app": config.NOME_APP,
        "versao": config.VERSAO,
        "aviso_orgaos": alertas.AVISO_ORGAOS,
        "conta": g.get("conta"),
        "menu": _menu,
        "nao_lidas": _nao_lidas,
        "rotulos_risco": risco.ROTULOS,
        "simbolos_risco": risco.SIMBOLOS,
    }


@app.errorhandler(403)
def _proibido(_erro: Any) -> tuple[str, int]:
    return render_template("mensagem.html", titulo="Acesso negado",
                           textos=["Sua conta não tem permissão para esta área."]), 403


@app.errorhandler(404)
def _nao_encontrado(_erro: Any) -> tuple[str, int]:
    return render_template("mensagem.html", titulo="Página não encontrada",
                           textos=["O endereço não existe ou você não tem acesso a ele."]), 404


@app.errorhandler(413)
def _grande_demais(_erro: Any) -> tuple[str, int]:
    return render_template("mensagem.html", titulo="Envio grande demais",
                           textos=["O formulário enviado passou do tamanho permitido."]), 413


# --- Login, configuração inicial e recuperação ---------------------------------
def _senha_instalacao() -> str:
    return config.ADMIN_SENHA or _SENHA_TEMPORARIA


def _login_bloqueado(endereco: str) -> bool:
    falhas, bloqueado_ate = _falhas_login.get(endereco, (0, 0.0))
    if falhas < config.LOGIN_MAX_FALHAS:
        return False
    if time.monotonic() < bloqueado_ate:
        return True
    del _falhas_login[endereco]
    return False


def _registrar_falha_login(endereco: str) -> None:
    if len(_falhas_login) > 1000:  # não deixa a tabela crescer sem limite
        _falhas_login.clear()
    falhas = _falhas_login.get(endereco, (0, 0.0))[0] + 1
    _falhas_login[endereco] = (falhas, time.monotonic() + config.LOGIN_BLOQUEIO_S)


def _iniciar_sessao(conta: contas.Conta) -> None:
    session.clear()  # descarta a sessão anterior ao login
    session.permanent = True
    session["conta_id"] = conta.id
    session["gen"] = conta.sessao_geracao
    session["login_em"] = session["visto_em"] = time.time()


def _modo_instalacao() -> bool:
    with banco.abrir() as conn:
        return not contas.existe_admin(conn)


@app.route("/login", methods=["GET", "POST"])
@publica
def login() -> Response | str | tuple[str, int]:
    if g.conta is not None:
        return redirect(url_for("painel.inicio"))
    if _modo_instalacao():
        return redirect(url_for("instalacao"))
    if request.method == "GET":
        return render_template("login.html")
    endereco = ip()
    if _login_bloqueado(endereco):
        log.warning("Login recusado: endereço %s bloqueado por excesso de tentativas", endereco)
        flash("Muitas tentativas incorretas. Aguarde alguns minutos.", "erro")
        return render_template("login.html"), 429
    email = request.form.get("email", "").strip()
    with banco.abrir() as conn:
        try:
            conta = contas.autenticar(conn, email, request.form.get("senha", ""))
        except contas.LoginRecusado as erro:
            _registrar_falha_login(endereco)
            existente = contas.por_email(conn, email)
            contas.auditar(conn, existente.id if existente else None, "login_falhou", ip=endereco)
            conn.commit()
            log.warning("Login recusado a partir de %s", endereco)
            flash(str(erro), "erro")
            return render_template("login.html", email=email), 401
        contas.auditar(conn, conta.id, "login", ip=endereco)
    _falhas_login.pop(endereco, None)
    _iniciar_sessao(conta)
    log.info("Login realizado a partir de %s", endereco)
    destino = request.args.get("proximo", "")
    # Só caminhos internos, para o parâmetro não virar um redirecionamento aberto.
    if not destino.startswith("/") or destino.startswith("//"):
        destino = url_for("painel.inicio")
    return redirect(destino)


@app.route("/instalacao", methods=["GET", "POST"])
@publica
def instalacao() -> Response | str | tuple[str, int]:
    """Cria o primeiro administrador. Exige a senha de instalação (ADMIN_SENHA)."""
    if not _modo_instalacao():
        return redirect(url_for("login"))
    if request.method == "GET":
        return render_template("instalacao.html", form={}, senha_no_env=bool(config.ADMIN_SENHA))
    endereco = ip()
    if _login_bloqueado(endereco):
        flash("Muitas tentativas incorretas. Aguarde alguns minutos.", "erro")
        return render_template("instalacao.html", form={}, senha_no_env=bool(config.ADMIN_SENHA)), 429
    form = request.form
    chave = form.get("senha_instalacao", "").encode()
    if not secrets.compare_digest(chave, _senha_instalacao().encode()):
        _registrar_falha_login(endereco)
        log.warning("Senha de instalação incorreta a partir de %s", endereco)
        flash("Senha de instalação incorreta.", "erro")
        return render_template("instalacao.html", form=form, senha_no_env=bool(config.ADMIN_SENHA)), 401
    if form.get("senha", "") != form.get("confirmacao", ""):
        flash("A confirmação não confere com a senha.", "erro")
        return render_template("instalacao.html", form=form, senha_no_env=bool(config.ADMIN_SENHA)), 400
    try:
        with banco.abrir() as conn:
            conta_id = contas.criar(conn, form.get("nome", ""), form.get("email", ""), "admin",
                                    form.get("senha", ""))
            contas.auditar(conn, conta_id, "instalacao", "conta", conta_id, ip=endereco)
            conta = contas.obter(conn, conta_id)
    except contas.ErroConta as erro:
        flash(str(erro), "erro")
        return render_template("instalacao.html", form=form, senha_no_env=bool(config.ADMIN_SENHA)), 400
    _falhas_login.pop(endereco, None)
    _iniciar_sessao(conta)
    flash("Conta de administrador criada. Bem-vindo(a) ao ClimaOps.", "sucesso")
    return redirect(url_for("painel.inicio"))


@app.post("/logout")
def logout() -> Response:
    with banco.abrir() as conn:
        contas.auditar(conn, g.conta.id, "logout", ip=ip())
    session.clear()
    return redirect(url_for("login"))


def _enviar_link_conta(conta: contas.Conta, token: str, finalidade: str) -> bool:
    """E-mail com o link de convite ou de recuperação. Devolve True se foi simulado."""
    rota = "convite" if finalidade == "convite" else "redefinir"
    link = f"{config.URL_PUBLICA}/{rota}/{token}"
    if finalidade == "convite":
        assunto = "[ClimaOps] Convite para acessar o ClimaOps"
        texto = (f"Olá, {conta.nome}.\n\nUma conta foi criada para você no ClimaOps. Para definir "
                 f"sua senha, abra o link abaixo em até 72 horas:\n\n{link}\n")
    else:
        assunto = "[ClimaOps] Redefinição de senha"
        texto = (f"Olá, {conta.nome}.\n\nRecebemos um pedido para redefinir sua senha. O link abaixo "
                 f"vale por 1 hora e pode ser usado uma vez:\n\n{link}\n\n"
                 "Se você não pediu, ignore este e-mail: sua senha continua a mesma.\n")
    mensagem = alertas._novo_email(assunto, conta.nome, conta.email)
    mensagem.set_content(texto + f"\n{config.ATRIBUICAO_COMPLETA}\n")
    return alertas.enviar_email(mensagem)


@app.route("/recuperar", methods=["GET", "POST"])
@publica
def recuperar() -> Response | str | tuple[str, int]:
    if request.method == "GET":
        return render_template("recuperar.html")
    endereco = ip()
    if _login_bloqueado(endereco):
        flash("Muitas tentativas. Aguarde alguns minutos.", "erro")
        return render_template("recuperar.html"), 429
    _registrar_falha_login(endereco)  # cada pedido conta, para não virar fonte de spam
    email = request.form.get("email", "").strip()
    with banco.abrir() as conn:
        conta = contas.por_email(conn, email)
        token = None
        if conta and conta.ativo:
            token = contas.emitir_token(conn, conta.id, "recuperacao")
            contas.auditar(conn, conta.id, "recuperacao_pedida", ip=endereco)
    if conta and token:
        try:
            _enviar_link_conta(conta, token, "recuperacao")
        except alertas.ErroEnvioEmail:
            log.warning("Falha ao enviar o e-mail de recuperação")
    # A resposta é sempre a mesma, para não revelar quais e-mails têm conta.
    flash("Se houver uma conta ativa com este e-mail, enviamos um link para redefinir a senha.", "sucesso")
    return redirect(url_for("login"))


def _definir_senha_por_token(token: str, finalidade: str) -> Response | str | tuple[str, int]:
    with banco.abrir() as conn:
        conta = contas.conta_do_token(conn, token, finalidade)
    if conta is None:
        return render_template("mensagem.html", titulo="Link inválido",
                               textos=["Este link expirou ou já foi usado. Peça um novo."]), 404
    titulo = "Definir senha" if finalidade == "convite" else "Redefinir senha"
    if request.method == "GET":
        return render_template("definir_senha.html", titulo=titulo, conta=None, nome=conta.nome)
    if request.form.get("senha", "") != request.form.get("confirmacao", ""):
        flash("A confirmação não confere com a senha.", "erro")
        return render_template("definir_senha.html", titulo=titulo, conta=None, nome=conta.nome), 400
    try:
        with banco.abrir() as conn:
            contas.usar_token(conn, token, finalidade, request.form.get("senha", ""))
            contas.auditar(conn, conta.id, f"senha_definida_{finalidade}", ip=ip())
    except contas.ErroConta as erro:
        flash(str(erro), "erro")
        return render_template("definir_senha.html", titulo=titulo, conta=None, nome=conta.nome), 400
    flash("Senha definida. Entre com seu e-mail e a nova senha.", "sucesso")
    return redirect(url_for("login"))


@app.route("/convite/<token>", methods=["GET", "POST"])
@publica
def convite(token: str) -> Response | str | tuple[str, int]:
    return _definir_senha_por_token(token, "convite")


@app.route("/redefinir/<token>", methods=["GET", "POST"])
@publica
def redefinir(token: str) -> Response | str | tuple[str, int]:
    return _definir_senha_por_token(token, "recuperacao")


# --- Consulta avulsa (preservada) ------------------------------------------------
def _dia_de_hoje(dados: dict[str, Any], dias: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Devolve o dia de hoje na cidade. Se ele não estiver no arquivo, devolve None:
    mostrar outro dia como se fosse hoje apresentaria dado antigo como atual."""
    hoje = alertas.agora_local(dados).date().isoformat()
    for dia in dias:
        if dia.get("datetime") == hoje:
            return dia
    return None


def _coleta(resultado: pipeline.ResultadoCidade) -> dict[str, Any]:
    """Quando o dado foi coletado e se já passou do prazo considerado atual."""
    coletado = armazenamento.data_coleta(resultado.caminho_json)
    idade_min = max(0, int((datetime.now() - coletado).total_seconds() // 60))
    return {
        "coletado_em": coletado,
        "idade_min": idade_min,
        "desatualizado": idade_min > config.DADOS_DESATUALIZADOS_HORAS * 60,
    }


def _condicao_atual(dados: dict[str, Any]) -> dict[str, Any]:
    """Condições atuais com a hora da observação: a API pode devolver uma observação velha."""
    atual = dict(dados.get("currentConditions") or {})
    epoch = atual.get("datetimeEpoch")
    if isinstance(epoch, (int, float)):
        observado = datetime.fromtimestamp(epoch)
        atual["observado_em"] = observado
        atual["idade_min"] = max(0, int((datetime.now() - observado).total_seconds() // 60))
        atual["velha"] = atual["idade_min"] > config.CONDICOES_ATUAIS_MAX_HORAS * 60
    return atual


def _montar_consulta(resultado: pipeline.ResultadoCidade) -> dict[str, Any]:
    """Prepara os dados da tela de consulta."""
    dados = resultado.dados
    dias = dados.get("days") or []
    return {
        **_coleta(resultado),
        "nome": resultado.nome,
        "latitude": dados.get("latitude"),
        "longitude": dados.get("longitude"),
        "timezone": dados.get("timezone"),
        "atual": _condicao_atual(dados),
        "hoje": _dia_de_hoje(dados, dias),
        "dias": dias[:DIAS_NA_TABELA],
        "alertas": alertas.avaliar_alertas(dados),
        "arquivo": resultado.caminho_json.name,
    }


@app.post("/consultar")
@exigir("consultar_previsao")
def consultar() -> str | tuple[str, int]:
    from web_painel import renderizar_previsao

    cidade = request.form.get("cidade", "").strip()
    try:
        pipeline.validar_cidade(cidade)
        resultado = pipeline.processar_cidade(cidade, enviar_alertas=False)
    except (pipeline.DadosInvalidos, api_clima.ErroAPI) as erro:
        flash(str(erro), "erro")
        return renderizar_previsao(cidade_consultada=cidade)
    origem = "do JSON salvo há menos de 60 minutos" if resultado.usou_cache else "da API"
    flash(f"Previsão de {resultado.nome} carregada {origem}.", "sucesso")
    return renderizar_previsao(consulta=_montar_consulta(resultado), cidade_consultada=cidade)


@app.get("/json/<nome>")
@exigir("assinantes")
def baixar_json(nome: str) -> Response:
    """Baixa um JSON salvo. send_from_directory recusa caminhos fora da pasta.

    Os termos da Visual Crossing (seção 11) proíbem distribuir os dados brutos
    publicamente para download: por isso a rota exige login de administrador.
    """
    if not nome.endswith(".json"):
        abort(404)
    return send_from_directory(config.DIR_JSON, nome, as_attachment=True)


# --- Assinantes de alertas por cidade (preservados) ---------------------------------
def _avisar_entrega(entrega: pipeline.EntregaConfirmacao) -> None:
    """Informa o que aconteceu com o e-mail de confirmação."""
    if entrega.falha:
        app.logger.warning("Falha no envio para %s", entrega.falha)
        flash(
            "O e-mail de confirmação não pôde ser enviado. "
            'Tente de novo com o botão "Reenviar" na lista de assinantes.',
            "aviso",
        )
    elif entrega.simulado:
        flash(
            "Modo simulação: o e-mail de confirmação, com o link, foi impresso no terminal.",
            "aviso",
        )
    else:
        flash(
            "Enviamos o e-mail de confirmação. Os alertas começam depois que o link for aberto.",
            "sucesso",
        )


def _textos_da_confirmacao(confirmacao: pipeline.ResultadoConfirmacao) -> list[str]:
    """Monta as frases da página mostrada depois da confirmação."""
    if confirmacao.ja_confirmado:
        return [f"Este cadastro já estava confirmado para {confirmacao.cidade}."]
    textos = [f"Pronto: você vai receber os alertas de tempo severo em {confirmacao.cidade}."]
    envio = confirmacao.envio
    if confirmacao.erro_alertas or envio.falhas:
        app.logger.warning(
            "Alertas ativos não enviados: %s", confirmacao.erro_alertas or envio.falhas
        )
        textos.append("Os alertas ativos não puderam ser enviados agora e irão na próxima atualização.")
    elif envio.emails:
        textos.append(f"Enviamos um e-mail com {envio.alertas} alerta(s) ativo(s).")
    elif envio.simulados:
        textos.append(f"Modo simulação: {envio.alertas} alerta(s) impresso(s) no terminal, sem envio real.")
    else:
        textos.append("Não há alertas ativos neste momento.")
    return textos


def _voltar_assinantes() -> Response:
    return redirect(url_for("admin.assinantes", _anchor="usuarios"))


@app.post("/usuarios")
@exigir("assinantes")
def cadastrar() -> Response | str | tuple[str, int]:
    from web_admin import renderizar_assinantes

    formulario = request.form
    nome = formulario.get("nome", "")
    try:
        resultado = pipeline.cadastrar_usuario(
            nome, formulario.get("email", ""), formulario.get("cidade", "")
        )
    except (pipeline.DadosInvalidos, banco.EmailDuplicado, api_clima.ErroAPI) as erro:
        flash(str(erro), "erro")
        return renderizar_assinantes(cadastro=formulario)
    with banco.abrir() as conn:
        contas.auditar(conn, g.conta.id, "assinante_cadastrado", "usuario", resultado.cidade, ip=ip())
    flash(f"{nome.strip()} foi cadastrado(a) em {resultado.cidade}.", "sucesso")
    _avisar_entrega(resultado.entrega)
    return _voltar_assinantes()


@app.post("/usuarios/<int:usuario_id>/reenviar")
@exigir("assinantes")
def reenviar(usuario_id: int) -> Response:
    entrega = pipeline.reenviar_confirmacao(usuario_id)
    if entrega is None:
        flash("Não há confirmação pendente para este assinante.", "erro")
    else:
        _avisar_entrega(entrega)
    return _voltar_assinantes()


@app.post("/usuarios/<int:usuario_id>/remover")
@exigir("assinantes")
def remover(usuario_id: int) -> Response:
    with banco.abrir() as conn:
        removido = banco.remover_usuario(conn, usuario_id)
        if removido:
            contas.auditar(conn, g.conta.id, "assinante_removido", "usuario", usuario_id, ip=ip())
    if removido:
        log.info("Assinante %s removido pelo administrador", usuario_id)
        flash("Assinante removido.", "sucesso")
    else:
        flash("Assinante não encontrado.", "erro")
    return _voltar_assinantes()


# --- Links dos e-mails (públicos, autorizados pelo token) ---------------------
def _pagina_link_invalido() -> tuple[str, int]:
    return (
        render_template(
            "mensagem.html",
            titulo="Link inválido",
            textos=["Este link não existe mais ou já foi usado para cancelar o cadastro."],
        ),
        404,
    )


def _usuario_do_token(token: str) -> tuple[Any, Any] | None:
    with banco.abrir() as conn:
        usuario = banco.usuario_por_token(conn, token)
        if usuario is None:
            return None
        return usuario, banco.obter_cidade(conn, usuario["cidade_id"])


@app.route("/confirmar/<token>", methods=["GET", "POST"])
@publica
@sem_csrf
def confirmar(token: str) -> str | tuple[str, int]:
    """O GET só mostra o botão: filtros de e-mail costumam abrir os links sozinhos."""
    if request.method == "POST":
        confirmacao = pipeline.confirmar_cadastro(token)
        if confirmacao is None:
            return _pagina_link_invalido()
        return render_template(
            "mensagem.html",
            titulo="Cadastro confirmado",
            textos=_textos_da_confirmacao(confirmacao),
        )
    encontrado = _usuario_do_token(token)
    if encontrado is None:
        return _pagina_link_invalido()
    usuario, cidade = encontrado
    return render_template(
        "mensagem.html",
        titulo="Confirmar alertas por e-mail",
        textos=[f"Confirme para que {usuario['email']} receba alertas de tempo severo em {cidade['nome']}."],
        botao="Confirmar",
    )


@app.route("/descadastrar/<token>", methods=["GET", "POST"])
@publica
@sem_csrf
def cancelar_recebimento(token: str) -> str | tuple[str, int]:
    """O POST também atende ao cancelamento em um clique dos serviços de e-mail (RFC 8058)."""
    if request.method == "POST":
        if not pipeline.descadastrar(token):
            return _pagina_link_invalido()
        return render_template(
            "mensagem.html",
            titulo="Cadastro cancelado",
            textos=["Pronto: este e-mail não vai mais receber alertas, e seus dados foram removidos."],
        )
    encontrado = _usuario_do_token(token)
    if encontrado is None:
        return _pagina_link_invalido()
    usuario, cidade = encontrado
    return render_template(
        "mensagem.html",
        titulo="Cancelar alertas por e-mail",
        textos=[f"Confirme para que {usuario['email']} deixe de receber alertas de {cidade['nome']}."],
        botao="Cancelar o recebimento",
    )


# --- Saúde do sistema --------------------------------------------------------
@app.get("/saude")
@publica
def saude_json() -> tuple[Response, int]:
    """Estado geral para monitores. Com login de administrador, traz o relatório completo."""
    rel = saude.relatorio()
    completo = g.conta is not None and g.conta.pode("saude")
    corpo = rel if completo else saude.resumo_publico(rel)
    return jsonify(corpo), 503 if rel["status"] == saude.ERRO else 200


@app.get("/sistema")
@exigir("saude")
def painel_saude() -> str:
    return render_template("saude.html", rel=saude.relatorio())


def _anunciar_acesso() -> None:
    print(f"Abra {config.URL_PUBLICA} no navegador.", flush=True)
    if not _modo_instalacao():
        print("Entre com seu e-mail e senha. Esqueceu a senha? "
              "Rode: python main.py --redefinir-senha SEU_EMAIL", flush=True)
        return
    if config.ADMIN_SENHA:
        print("PRIMEIRO ACESSO: na tela de configuração inicial, digite a ADMIN_SENHA do arquivo .env.",
              flush=True)
        return
    # A senha vai para o stderr, como os demais avisos; nunca para os logs.
    linha = "=" * 66
    print(
        f"\n{linha}\n"
        "  PRIMEIRO ACESSO (ainda não há administrador)\n\n"
        f"  1. Abra {config.URL_PUBLICA} no navegador.\n"
        f"  2. Em \"Senha de instalação\", digite:  {_SENHA_TEMPORARIA}\n"
        "  3. Crie seu administrador com seu e-mail e uma senha só sua.\n\n"
        "  Esta senha vale só enquanto o servidor estiver aberto: ao reiniciar,\n"
        "  aparece outra. Depois de criado o administrador, ela deixa de existir.\n"
        f"{linha}\n",
        file=sys.stderr,
        flush=True,
    )


# --- Módulos -----------------------------------------------------------------------
import web_admin  # noqa: E402
import web_eventos  # noqa: E402
import web_historico  # noqa: E402
import web_localidades  # noqa: E402
import web_notificacoes  # noqa: E402
import web_painel  # noqa: E402

for _modulo in (web_painel, web_localidades, web_eventos, web_notificacoes, web_historico, web_admin):
    app.register_blueprint(_modulo.bp)


if __name__ == "__main__":
    api_clima.forcar_utf8()
    _anunciar_acesso()
    app.run(host=config.APP_HOST, port=config.APP_PORT, debug=False)
