"""Canais de entrega das notificações: central (app), e-mail, Telegram e webhook.

Cada canal devolve um Resultado que diz se a entrega foi confirmada, se vale
tentar de novo, se a falha é definitiva ou se o resultado é incerto (a conexão
caiu depois do envio, e não há como saber se a mensagem chegou). Nenhum canal
promete entrega exatamente uma vez.

WhatsApp e notificações push não estão implementados: o WhatsApp Business exige
conta comercial na Meta, com custo por conversa, e o push exige chaves VAPID e
bibliotecas de criptografia. A classe Canal é o ponto de extensão para eles.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import smtplib
import socket
import sqlite3
from dataclasses import dataclass
from typing import Any

import requests

import alertas
import config

ENVIADA, SIMULADA, TEMPORARIA, DEFINITIVA, AMBIGUA = (
    "enviada", "simulada", "temporaria", "definitiva", "ambigua",
)
TIMEOUT_S = 15


@dataclass(frozen=True)
class Resultado:
    estado: str
    erro: str | None = None


class Canal:
    nome = "base"

    def configurado(self) -> bool:
        return True

    def enviar(self, conn: sqlite3.Connection, notificacao: sqlite3.Row) -> Resultado:
        raise NotImplementedError


# --- Central (app) -----------------------------------------------------------
class CanalApp(Canal):
    """A notificação já fica visível na central assim que é criada."""

    nome = "app"

    def enviar(self, conn: sqlite3.Connection, notificacao: sqlite3.Row) -> Resultado:
        return Resultado(ENVIADA)


# --- E-mail ------------------------------------------------------------------
def link_cancelamento(conn: sqlite3.Connection, notificacao: sqlite3.Row) -> str | None:
    """Link para parar de receber, conforme quem é o destinatário."""
    if notificacao["conta_id"]:
        linha = conn.execute(
            "SELECT token_descadastro FROM contas WHERE id = ?", (notificacao["conta_id"],)
        ).fetchone()
        return f"{config.URL_PUBLICA}/preferencias/email/cancelar/{linha[0]}" if linha else None
    if notificacao["destinatario_id"]:
        linha = conn.execute(
            "SELECT token FROM destinatarios_email WHERE id = ?", (notificacao["destinatario_id"],)
        ).fetchone()
        return f"{config.URL_PUBLICA}/contato/descadastrar/{linha[0]}" if linha else None
    return None


def _classificar_smtp(erro: BaseException) -> str:
    causa = erro.__cause__ or erro
    if isinstance(causa, (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused)):
        return DEFINITIVA
    if isinstance(causa, smtplib.SMTPResponseException) and 500 <= causa.smtp_code < 600:
        return DEFINITIVA
    # Conexão perdida durante a transmissão: a mensagem pode ter chegado.
    if getattr(erro, "etapa", None) == "transmissao" and isinstance(
        causa, (smtplib.SMTPServerDisconnected, socket.timeout, TimeoutError, ConnectionError)
    ):
        return AMBIGUA
    return TEMPORARIA


class CanalEmail(Canal):
    nome = "email"

    def montar(self, conn: sqlite3.Connection, notificacao: sqlite3.Row):
        nome = ""
        if notificacao["conta_id"]:
            linha = conn.execute("SELECT nome FROM contas WHERE id = ?", (notificacao["conta_id"],)).fetchone()
            nome = linha["nome"] if linha else ""
        mensagem = alertas._novo_email(notificacao["titulo"], nome, notificacao["endereco"])
        cancelar = link_cancelamento(conn, notificacao)
        rodape = f"\n\n{config.ATRIBUICAO_COMPLETA}"
        if cancelar:
            mensagem["List-Unsubscribe"] = f"<{cancelar}>"
            if cancelar.startswith("https://"):
                mensagem["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
            rodape += f"\n\nPara não receber mais estes e-mails: {cancelar}"
        mensagem.set_content(notificacao["conteudo"] + rodape + "\n")
        if notificacao["conteudo_html"]:
            import html as html_lib

            extra = (
                f'<p><a href="{config.ATRIBUICAO_URL}">{config.ATRIBUICAO_TEXTO}</a></p>'
                + (f'<p><a href="{html_lib.escape(cancelar, quote=True)}">Não receber mais estes e-mails</a></p>'
                   if cancelar else "")
            )
            mensagem.add_alternative(notificacao["conteudo_html"] + extra, subtype="html")
        return mensagem

    def enviar(self, conn: sqlite3.Connection, notificacao: sqlite3.Row) -> Resultado:
        if not notificacao["endereco"]:
            return Resultado(DEFINITIVA, "Sem endereço de e-mail.")
        try:
            mensagem = self.montar(conn, notificacao)
            simulado = alertas.enviar_email(mensagem)
        except ValueError as erro:  # endereço inválido para o cabeçalho
            return Resultado(DEFINITIVA, str(erro))
        except alertas.ErroEnvioEmail as erro:
            return Resultado(_classificar_smtp(erro), str(erro))
        return Resultado(SIMULADA if simulado else ENVIADA)


# --- Telegram ----------------------------------------------------------------
class CanalTelegram(Canal):
    """Bot API oficial do Telegram (gratuita): método sendMessage."""

    nome = "telegram"
    URL = "https://api.telegram.org/bot{token}/sendMessage"

    def configurado(self) -> bool:
        return bool(config.TELEGRAM_BOT_TOKEN)

    def enviar(self, conn: sqlite3.Connection, notificacao: sqlite3.Row) -> Resultado:
        if not self.configurado():
            return Resultado(DEFINITIVA, "TELEGRAM_BOT_TOKEN não configurado.")
        texto = f"{notificacao['titulo']}\n\n{notificacao['conteudo']}\n\n{config.ATRIBUICAO_COMPLETA}"
        try:
            resposta = requests.post(
                self.URL.format(token=config.TELEGRAM_BOT_TOKEN),
                json={"chat_id": notificacao["endereco"], "text": texto[:4000],
                      "disable_web_page_preview": True},
                timeout=TIMEOUT_S,
            )
        except requests.Timeout:
            return Resultado(AMBIGUA, "Tempo esgotado ao falar com o Telegram.")
        except requests.RequestException as erro:
            return Resultado(TEMPORARIA, f"Falha de rede ({type(erro).__name__}).")
        return _resultado_http(resposta, "Telegram")


# --- Webhook -----------------------------------------------------------------
def assinatura(segredo: str, corpo: bytes) -> str:
    """HMAC-SHA256 do corpo, para o receptor conferir a origem."""
    return "sha256=" + hmac.new(segredo.encode("utf-8"), corpo, hashlib.sha256).hexdigest()


def corpo_webhook(notificacao: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": notificacao["uid"],
        "tipo": notificacao["tipo"],
        "criticidade": notificacao["criticidade"],
        "titulo": notificacao["titulo"],
        "conteudo": notificacao["conteudo"],
        "motivo": notificacao["motivo"],
        "evento_id": notificacao["evento_id"],
        "localidade_id": notificacao["localidade_id"],
        "criado_em": notificacao["criado_em"],
        "atribuicao": config.ATRIBUICAO_COMPLETA,
    }


class CanalWebhook(Canal):
    nome = "webhook"

    def enviar(self, conn: sqlite3.Connection, notificacao: sqlite3.Row) -> Resultado:
        linha = conn.execute(
            "SELECT url, segredo FROM webhooks WHERE url = ? AND conta_id IS ? AND ativo = 1",
            (notificacao["endereco"], notificacao["conta_id"]),
        ).fetchone()
        if linha is None:
            return Resultado(DEFINITIVA, "Webhook removido ou desativado.")
        corpo = json.dumps(corpo_webhook(notificacao), ensure_ascii=False).encode("utf-8")
        cabecalhos = {
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": f"ClimaOps/{config.VERSAO}",
            "X-ClimaOps-Evento": notificacao["tipo"],
            "X-ClimaOps-Entrega": notificacao["uid"],
            "X-ClimaOps-Assinatura": assinatura(linha["segredo"], corpo),
        }
        try:
            resposta = requests.post(linha["url"], data=corpo, headers=cabecalhos,
                                     timeout=TIMEOUT_S, allow_redirects=False)
        except requests.Timeout:
            return Resultado(AMBIGUA, "Tempo esgotado: o receptor pode ter recebido.")
        except requests.RequestException as erro:
            return Resultado(TEMPORARIA, f"Falha de rede ({type(erro).__name__}).")
        return _resultado_http(resposta, "webhook")


def _resultado_http(resposta: requests.Response, nome: str) -> Resultado:
    status = resposta.status_code
    if 200 <= status < 300:
        return Resultado(ENVIADA)
    if status in (408, 425, 429) or status >= 500:
        return Resultado(TEMPORARIA, f"{nome} respondeu HTTP {status}.")
    return Resultado(DEFINITIVA, f"{nome} recusou (HTTP {status}).")


CANAIS: dict[str, Canal] = {
    "app": CanalApp(),
    "email": CanalEmail(),
    "telegram": CanalTelegram(),
    "webhook": CanalWebhook(),
}
