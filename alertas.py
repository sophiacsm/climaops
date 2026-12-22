"""Regras de alerta, montagem do e-mail e envio por SMTP ou em modo simulação."""

from __future__ import annotations

import hashlib
import html
import operator
import smtplib
import sqlite3
import ssl
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import Any, Iterable, Sequence
from urllib.parse import urlsplit

import banco
import config
from api_clima import forcar_utf8, formatar

OPERADORES = {">=": operator.ge, "<=": operator.le, ">": operator.gt, "<": operator.lt}


class ErroEnvioEmail(Exception):
    """Falha ao entregar um e-mail ao servidor SMTP."""


@dataclass(frozen=True)
class Alerta:
    """Um alerta; (data_ref, tipo) identifica o que já foi enviado a cada usuário."""

    data_ref: str
    tipo: str
    titulo: str
    mensagem: str
    periodo: str
    oficial: bool = False
    link: str | None = None
    # Usados para saber se a previsão piorou. Alertas oficiais não têm valor: quando
    # um aviso muda, o órgão emissor publica outro, com id próprio.
    valor: float | None = None
    margem_piora: float | None = None
    sentido_piora: int = 1
    unidade: str = ""
    valor_anterior: float | None = None


@dataclass
class ResumoEnvio:
    """Resultado do envio de alertas para um grupo de usuários."""

    emails: int = 0
    simulados: int = 0
    alertas: int = 0
    falhas: list[str] = field(default_factory=list)

    def somar(self, outro: "ResumoEnvio") -> None:
        self.emails += outro.emails
        self.simulados += outro.simulados
        self.alertas += outro.alertas
        self.falhas.extend(outro.falhas)

    def descrever(self) -> str:
        partes = [
            f"{self.emails} e-mail(s) enviado(s)",
            f"{self.simulados} simulado(s)",
            f"{self.alertas} alerta(s) novo(s)",
        ]
        if self.falhas:
            partes.append(f"{len(self.falhas)} falha(s)")
        return ", ".join(partes)


# --- Datas -----------------------------------------------------------------
def agora_local(dados: dict[str, Any]) -> datetime:
    """Devolve a hora atual na cidade (tzoffset) ou, sem esse dado, a do computador."""
    deslocamento = dados.get("tzoffset")
    if not isinstance(deslocamento, (int, float)):
        return datetime.now()
    fuso = timezone(timedelta(hours=deslocamento))
    return datetime.now(fuso).replace(tzinfo=None)


def ler_data_hora(valor: Any) -> datetime | None:
    """Converte um texto ISO em datetime local. Valor nulo ou inválido vira None."""
    if not valor:
        return None
    try:
        return datetime.fromisoformat(str(valor)).replace(tzinfo=None)
    except ValueError:
        return None


def data_br(valor: Any) -> str:
    """Converte 'AAAA-MM-DD' em 'DD/MM/AAAA'. Valor nulo ou inválido não quebra."""
    data = ler_data_hora(valor)
    return data.strftime("%d/%m/%Y") if data else (str(valor) if valor else "—")


# --- Regras da previsão ----------------------------------------------------
def _condicao_vale(dia: dict[str, Any], campo: str, simbolo: str, limite: float) -> bool:
    valor = dia.get(campo)
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        return False  # campo nulo nunca dispara alerta
    return OPERADORES[simbolo](valor, limite)


def _valor_mensagem(valor: float, unidade: str = "") -> str:
    return formatar(valor, unidade, casas=0 if float(valor).is_integer() else 1)


def _sentido_piora(regra: dict[str, Any], campo: str | None) -> int:
    """Devolve -1 se um valor menor é pior (como no frio) e 1 no caso contrário."""
    for nome, simbolo, _ in regra["condicoes"]:
        if nome == campo and simbolo in ("<=", "<"):
            return -1
    return 1


def _alerta_de_regra(regra: dict[str, Any], dia: dict[str, Any]) -> Alerta:
    valores = {campo: _valor_mensagem(dia[campo]) for campo, _, _ in regra["condicoes"]}
    piora = regra.get("piora") or {}
    campo_piora = piora.get("campo")
    return Alerta(
        data_ref=dia["datetime"],
        tipo=regra["tipo"],
        titulo=regra["titulo"],
        mensagem=regra["mensagem"].format(**valores),
        periodo=data_br(dia["datetime"]),
        valor=dia.get(campo_piora) if campo_piora else None,
        margem_piora=piora.get("margem"),
        sentido_piora=_sentido_piora(regra, campo_piora),
        unidade=piora.get("unidade", ""),
    )


def _alertas_do_dia(dia: dict[str, Any]) -> list[Alerta]:
    return [
        _alerta_de_regra(regra, dia)
        for regra in config.regras_ativas()
        if all(_condicao_vale(dia, *condicao) for condicao in regra["condicoes"])
    ]


def avaliar_regras(dados: dict[str, Any], agora: datetime | None = None) -> list[Alerta]:
    """Aplica as regras de config.py a hoje e aos próximos dias da janela."""
    hoje = (agora or agora_local(dados)).date()
    janela = {
        (hoje + timedelta(days=i)).isoformat() for i in range(config.DIAS_AVALIADOS)
    }
    alertas: list[Alerta] = []
    for dia in dados.get("days") or []:
        if dia.get("datetime") in janela:
            alertas.extend(_alertas_do_dia(dia))
    return alertas


# --- Alertas oficiais ------------------------------------------------------
def _tipo_oficial(bruto: dict[str, Any]) -> str:
    """Usa o id do alerta. Sem id, um hash do conteúdo mantém a identidade estável."""
    identificador = bruto.get("id")
    if not identificador:
        texto = "|".join(str(bruto.get(c)) for c in ("event", "headline", "onset"))
        identificador = hashlib.sha1(texto.encode("utf-8")).hexdigest()[:16]
    return f"oficial:{identificador}"


def _periodo_oficial(inicio: datetime | None, fim: datetime | None) -> str:
    formato = "%d/%m/%Y %H:%M"
    if inicio and fim:
        return f"{inicio.strftime(formato)} até {fim.strftime(formato)}"
    if inicio:
        return f"desde {inicio.strftime(formato)}"
    return f"até {fim.strftime(formato)}" if fim else "período não informado"


def _link_seguro(valor: Any) -> str | None:
    texto = str(valor or "").strip()
    return texto if texto.startswith(("http://", "https://")) else None


def _alerta_oficial(bruto: dict[str, Any], agora: datetime) -> Alerta | None:
    """Converte um item de alerts[]; devolve None se expirou ou está além da janela.

    data_ref é o início do alerta, e não a data de hoje: um aviso pode durar dias
    e não deve ser reenviado a cada um deles.
    """
    inicio = ler_data_hora(bruto.get("onset"))
    fim = ler_data_hora(bruto.get("ends"))
    ultimo_dia = agora.date() + timedelta(days=config.DIAS_AVALIADOS - 1)
    if (fim and fim < agora) or (inicio and inicio.date() > ultimo_dia):
        return None
    referencia = inicio or fim
    textos = (bruto.get("headline"), bruto.get("description"))
    return Alerta(
        data_ref=referencia.date().isoformat() if referencia else "sem-data",
        tipo=_tipo_oficial(bruto),
        titulo=str(bruto.get("event") or "Alerta oficial"),
        mensagem=" ".join(str(texto).strip() for texto in textos if texto),
        periodo=_periodo_oficial(inicio, fim),
        oficial=True,
        link=_link_seguro(bruto.get("link")),
    )


def avaliar_oficiais(dados: dict[str, Any], agora: datetime | None = None) -> list[Alerta]:
    """Seleciona os alertas de alerts[] que valem até o fim da janela avaliada."""
    momento = agora or agora_local(dados)
    convertidos = (_alerta_oficial(item, momento) for item in dados.get("alerts") or [])
    return [alerta for alerta in convertidos if alerta]


def avaliar_alertas(dados: dict[str, Any], agora: datetime | None = None) -> list[Alerta]:
    """Junta os alertas oficiais e os das regras, sem repetições: oficiais primeiro."""
    todos = [*avaliar_oficiais(dados, agora), *avaliar_regras(dados, agora)]
    unicos = {(alerta.data_ref, alerta.tipo): alerta for alerta in todos}
    return sorted(
        unicos.values(), key=lambda a: (not a.oficial, a.data_ref, a.tipo)
    )


# --- Links dos e-mails -----------------------------------------------------
def link_confirmacao(token: str) -> str:
    return f"{config.URL_PUBLICA}/confirmar/{token}"


def link_descadastro(token: str) -> str:
    return f"{config.URL_PUBLICA}/descadastrar/{token}"


# --- Montagem do e-mail ----------------------------------------------------
def _nota_de_piora(alerta: Alerta) -> str | None:
    if alerta.valor_anterior is None:
        return None
    anterior = _valor_mensagem(alerta.valor_anterior, alerta.unidade)
    return f"Piorou desde o último aviso, que indicava {anterior}."


# Os avisos oficiais chegam pelo campo alerts da Visual Crossing; quem os emite é
# o órgão de meteorologia (no Brasil, o INMET). As regras são do próprio sistema.
SECAO_OFICIAIS = "Avisos oficiais"
NOTA_OFICIAIS = "emitidos por órgãos de meteorologia e repassados pela Visual Crossing"
SECAO_REGRAS = "Alertas calculados pelo sistema"
NOTA_REGRAS = "regras aplicadas à previsão; não são avisos oficiais"
AVISO_ORGAOS = (
    "Este sistema apoia decisões e não substitui os órgãos oficiais. Em situação de "
    "risco, siga as orientações da Defesa Civil (199) e dos serviços de meteorologia."
)


def origem_aviso(link: str | None) -> str | None:
    """Domínio do link do aviso, como 'avisos.inmet.gov.br'. Não presume o emissor."""
    if not link:
        return None
    return urlsplit(link).hostname or None


def _separar(alertas: Sequence[Alerta]) -> list[tuple[str, str, list[Alerta]]]:
    oficiais = [a for a in alertas if a.oficial]
    regras = [a for a in alertas if not a.oficial]
    secoes = [(SECAO_OFICIAIS, NOTA_OFICIAIS, oficiais), (SECAO_REGRAS, NOTA_REGRAS, regras)]
    return [secao for secao in secoes if secao[2]]


def _texto_alerta(alerta: Alerta) -> str:
    linhas = [f"- {alerta.titulo} ({alerta.periodo})", f"  {alerta.mensagem}"]
    nota = _nota_de_piora(alerta)
    if nota:
        linhas.append(f"  {nota}")
    origem = origem_aviso(alerta.link) if alerta.oficial else None
    if origem:
        linhas.append(f"  Origem: {origem}")
    if alerta.link:
        linhas.append(f"  Mais informações: {alerta.link}")
    return "\n".join(linhas)


def _html_alerta(alerta: Alerta) -> str:
    link = (
        f' <a href="{html.escape(alerta.link, quote=True)}">Mais informações</a>'
        if alerta.link
        else ""
    )
    nota = _nota_de_piora(alerta)
    texto_nota = f"<br><em>{html.escape(nota)}</em>" if nota else ""
    origem = origem_aviso(alerta.link) if alerta.oficial else None
    texto_origem = f"<br>Origem: {html.escape(origem)}" if origem else ""
    return (
        f"<li><strong>{html.escape(alerta.titulo)}</strong> "
        f"({html.escape(alerta.periodo)})<br>{html.escape(alerta.mensagem)}"
        f"{texto_nota}{texto_origem}{link}</li>"
    )


def _corpo_texto(nome: str, cidade: str, alertas: Sequence[Alerta], cancelar: str) -> str:
    secoes = "\n\n".join(
        f"{titulo.upper()} ({nota})\n\n" + "\n\n".join(_texto_alerta(a) for a in lista)
        for titulo, nota, lista in _separar(alertas)
    )
    return (
        f"Olá, {nome}.\n\nHá {len(alertas)} alerta(s) para {cidade}.\n\n"
        f"{secoes}\n\n{AVISO_ORGAOS}\n\n{config.ATRIBUICAO_COMPLETA}\n\n"
        f"Para não receber mais estes alertas: {cancelar}\n"
    )


def _corpo_html(nome: str, cidade: str, alertas: Sequence[Alerta], cancelar: str) -> str:
    secoes = "".join(
        f"<h3>{html.escape(titulo)}</h3><p><small>{html.escape(nota)}</small></p>"
        f"<ul>{''.join(_html_alerta(a) for a in lista)}</ul>"
        for titulo, nota, lista in _separar(alertas)
    )
    return (
        f"<p>Olá, {html.escape(nome)}.</p>"
        f"<p>Há {len(alertas)} alerta(s) para {html.escape(cidade)}.</p>"
        f"{secoes}"
        f"<p><small>{html.escape(AVISO_ORGAOS)}</small></p>"
        f'<p><a href="{config.ATRIBUICAO_URL}">{config.ATRIBUICAO_TEXTO}</a></p>'
        f'<p><a href="{html.escape(cancelar, quote=True)}">Não receber mais estes alertas</a></p>'
    )


def _dominio_remetente() -> str:
    remetente = config.SMTP_REMETENTE or ""
    dominio = remetente.rpartition("@")[2].strip(" >")
    # Sem domínio, make_msgid consultaria o DNS da máquina, o que pode demorar.
    return dominio or "climaops.invalid"


def _novo_email(assunto: str, nome: str, email: str) -> EmailMessage:
    mensagem = EmailMessage()
    mensagem["Subject"] = " ".join(assunto.split())
    mensagem["From"] = config.SMTP_REMETENTE or "simulacao@localhost"
    mensagem["To"] = Address(display_name=nome, addr_spec=email)
    # Sem Date e Message-ID, muitos servidores tratam a mensagem como spam.
    mensagem["Date"] = formatdate(localtime=True)
    mensagem["Message-ID"] = make_msgid(domain=_dominio_remetente())
    return mensagem


def montar_email(
    nome: str, email: str, cidade: str, alertas: Sequence[Alerta], token: str
) -> EmailMessage:
    """Monta um único e-mail, em texto e HTML, com todos os alertas do usuário."""
    mensagem = _novo_email(f"Alerta de tempo em {cidade}: {len(alertas)} aviso(s)", nome, email)
    cancelar = link_descadastro(token)
    # Cabeçalhos que os serviços de e-mail usam para oferecer o botão de cancelar.
    mensagem["List-Unsubscribe"] = f"<{cancelar}>"
    if cancelar.startswith("https://"):  # a RFC 8058 exige HTTPS no cancelamento em um clique
        mensagem["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    mensagem.set_content(_corpo_texto(nome, cidade, alertas, cancelar))
    mensagem.add_alternative(_corpo_html(nome, cidade, alertas, cancelar), subtype="html")
    return mensagem


def montar_email_confirmacao(nome: str, email: str, cidade: str, token: str) -> EmailMessage:
    """Monta o e-mail que pede a confirmação antes do envio de qualquer alerta."""
    mensagem = _novo_email(f"Confirme os alertas de tempo em {cidade}", nome, email)
    link = link_confirmacao(token)
    mensagem.set_content(
        f"Olá, {nome}.\n\nEste e-mail foi cadastrado para receber alertas de tempo severo "
        f"em {cidade}.\n\nPara começar a receber, confirme neste link:\n{link}\n\n"
        "Se você não reconhece este cadastro, ignore esta mensagem: nenhum alerta será enviado.\n"
    )
    mensagem.add_alternative(
        f"<p>Olá, {html.escape(nome)}.</p>"
        f"<p>Este e-mail foi cadastrado para receber alertas de tempo severo em {html.escape(cidade)}.</p>"
        f'<p><a href="{html.escape(link, quote=True)}">Confirmar e começar a receber</a></p>'
        "<p>Se você não reconhece este cadastro, ignore esta mensagem: nenhum alerta será enviado.</p>",
        subtype="html",
    )
    return mensagem


# --- Envio -----------------------------------------------------------------
def _imprimir_simulacao(mensagem: EmailMessage) -> None:
    forcar_utf8()  # também quando a aplicação roda fora do python app.py, como no waitress
    corpo = mensagem.get_body(preferencelist=("plain",)).get_content()
    print("=" * 72)
    print("[MODO SIMULAÇÃO] SMTP não configurado: este e-mail NÃO foi enviado.")
    print(f"De: {mensagem['From']}\nPara: {mensagem['To']}\nAssunto: {mensagem['Subject']}\n")
    print(corpo.rstrip())
    print("=" * 72, flush=True)  # sem flush, o texto atrasaria em logs redirecionados


PORTA_TLS_IMPLICITO = 465


def _conectar_smtp() -> smtplib.SMTP:
    """Porta 465 usa TLS desde o início; as demais, STARTTLS. Nunca envia sem TLS."""
    contexto = ssl.create_default_context()
    if config.SMTP_PORT == PORTA_TLS_IMPLICITO:
        return smtplib.SMTP_SSL(
            config.SMTP_HOST, config.SMTP_PORT, timeout=config.SMTP_TIMEOUT_S, context=contexto
        )
    smtp = smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=config.SMTP_TIMEOUT_S)
    try:
        smtp.starttls(context=contexto)
    except BaseException:
        smtp.close()
        raise
    return smtp


def _enviar_smtp(mensagem: EmailMessage) -> None:
    """Envia com TLS. Sem suporte a TLS no servidor, falha em vez de enviar aberto."""
    etapa = "conexao"
    try:
        with _conectar_smtp() as smtp:
            if config.SMTP_USUARIO and config.SMTP_SENHA:
                etapa = "login"
                smtp.login(config.SMTP_USUARIO, config.SMTP_SENHA)
            etapa = "transmissao"
            smtp.send_message(mensagem)
            etapa = "encerramento"
    except (smtplib.SMTPException, OSError) as exc:
        if etapa == "encerramento":
            return  # a mensagem já foi aceita; só o QUIT falhou
        erro = ErroEnvioEmail(f"{type(exc).__name__}: {exc}")
        erro.etapa = etapa
        raise erro from exc


def enviar_email(mensagem: EmailMessage) -> bool:
    """Envia o e-mail ou, sem SMTP configurado, imprime. Devolve True se foi simulado."""
    if not config.smtp_configurado():
        _imprimir_simulacao(mensagem)
        return True
    _enviar_smtp(mensagem)
    return False


def enviar_confirmacao(usuario: sqlite3.Row, cidade: str) -> bool:
    """Envia o pedido de confirmação. Devolve True se foi simulado."""
    return enviar_email(
        montar_email_confirmacao(usuario["nome"], usuario["email"], cidade, usuario["token"])
    )


def _piorou(alerta: Alerta, anterior: float | None) -> bool:
    """Indica se o alerta piorou o suficiente desde o último aviso. Nulo nunca conta."""
    if alerta.margem_piora is None or alerta.valor is None or anterior is None:
        return False
    return (alerta.valor - anterior) * alerta.sentido_piora >= alerta.margem_piora


def _alertas_novos(
    conn: sqlite3.Connection, usuario_id: int, alertas: Iterable[Alerta], simulacao: bool
) -> list[Alerta]:
    """Seleciona o que o usuário ainda não recebeu ou o que piorou desde o último aviso."""
    enviadas = banco.chaves_enviadas(conn, usuario_id, incluir_simulados=simulacao)
    novos: list[Alerta] = []
    for alerta in alertas:
        chave = (alerta.data_ref, alerta.tipo)
        if chave not in enviadas:
            novos.append(alerta)
        elif _piorou(alerta, enviadas[chave]):
            novos.append(replace(alerta, valor_anterior=enviadas[chave]))
    return novos


def _notificar_usuario(
    conn: sqlite3.Connection,
    usuario: sqlite3.Row,
    cidade: str,
    novos: Sequence[Alerta],
    resumo: ResumoEnvio,
) -> None:
    """Entrega o e-mail e só então registra. Se falhar, a próxima execução tenta de novo."""
    try:
        mensagem = montar_email(
            usuario["nome"], usuario["email"], cidade, novos, usuario["token"]
        )
        simulado = enviar_email(mensagem)
    except (ErroEnvioEmail, ValueError) as erro:
        resumo.falhas.append(f"{usuario['email']}: {erro}")
        return
    for alerta in novos:
        banco.registrar_alerta(
            conn, usuario["id"], alerta.data_ref, alerta.tipo,
            f"{alerta.titulo}: {alerta.mensagem}", simulado, alerta.valor,
        )
    conn.commit()  # já foi entregue: uma falha seguinte não pode apagar o registro
    resumo.simulados += int(simulado)
    resumo.emails += int(not simulado)
    resumo.alertas += len(novos)


def notificar_usuarios(
    conn: sqlite3.Connection,
    cidade: str,
    dados: dict[str, Any],
    usuarios: Iterable[sqlite3.Row],
    agora: datetime | None = None,
) -> ResumoEnvio:
    """Envia a cada usuário um único e-mail com os alertas novos e os que pioraram."""
    alertas = avaliar_alertas(dados, agora)
    simulacao = not config.smtp_configurado()
    resumo = ResumoEnvio()
    conn.commit()  # não segura o banco enquanto conversa com o servidor SMTP
    for usuario in usuarios:
        novos = _alertas_novos(conn, usuario["id"], alertas, simulacao)
        if novos:
            _notificar_usuario(conn, usuario, cidade, novos, resumo)
    return resumo
