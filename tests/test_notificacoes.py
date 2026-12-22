"""Central de notificações: deduplicação, preferências, fila, canais e boletim."""

from __future__ import annotations

import hashlib
import hmac
import json
import smtplib
import time
from datetime import datetime
from unittest.mock import Mock

import pytest
import requests

import boletim
import canais
import config
import notificacoes
import preferencias
from conftest import AGORA_HORAS


def _utc(local: datetime) -> datetime:
    from zoneinfo import ZoneInfo

    return local.replace(tzinfo=ZoneInfo("America/Sao_Paulo"))


def nova(conn, conta, canal="email", chave="teste", **extra):
    return notificacoes.criar(conn, canal=canal, tipo="operacional", titulo="Teste", conteudo="Corpo",
                              conta_id=conta.id, endereco=conta.email if canal == "email" else extra.pop("endereco", None),
                              chave=chave, **extra)


def status(conn, notificacao_id):
    return conn.execute("SELECT * FROM notificacoes WHERE id = ?", (notificacao_id,)).fetchone()


# --- Criação e preferências -----------------------------------------------------
def test_deduplicacao_pela_chave(conn, criar_conta):
    conta = criar_conta()
    assert nova(conn, conta) is not None
    assert nova(conn, conta) is None
    assert conn.execute("SELECT COUNT(*) FROM notificacoes").fetchone()[0] == 1


def test_central_ja_nasce_entregue(conn, criar_conta):
    conta = criar_conta()
    linha = status(conn, nova(conn, conta, canal="app"))
    assert linha["status"] == "enviada" and linha["proxima_tentativa_em"] is None
    assert notificacoes.nao_lidas(conn, conta.id) == 1
    notificacoes.marcar_lida(conn, conta.id)
    assert notificacoes.nao_lidas(conn, conta.id) == 0


def test_email_so_com_consentimento(conn, criar_conta):
    sem = criar_conta()
    com = criar_conta("bia@exemplo.com", nome="Bia", receber_email=True)
    for conta in (sem, com):
        notificacoes.notificar_conta(conn, conta, tipo="risco_aumentou", titulo="T", conteudo="C",
                                     chave=f"k{conta.id}", criticidade="alto")
    canais_por_conta = {
        r["conta_id"]: r["canais"] for r in conn.execute(
            "SELECT conta_id, group_concat(canal) AS canais FROM notificacoes GROUP BY conta_id")
    }
    assert canais_por_conta == {sem.id: "app", com.id: "app,email"}


def test_nivel_minimo_e_tipos_das_preferencias(conn, criar_conta):
    conta = criar_conta()  # perfil pessoal: nível mínimo alto
    assert notificacoes.notificar_conta(conn, conta, tipo="risco_aumentou", titulo="T", conteudo="C",
                                        chave="a", criticidade="moderado") == []
    prefs = preferencias.validar({"nivel_minimo": "moderado", "tipos": ["boletim"]},
                                 tuple(notificacoes.TIPOS), ())
    preferencias.salvar(conn, conta.id, prefs)
    assert notificacoes.notificar_conta(conn, conta, tipo="risco_aumentou", titulo="T", conteudo="C",
                                        chave="b", criticidade="moderado") == []
    assert notificacoes.notificar_conta(conn, conta, tipo="operacional", titulo="T", conteudo="C",
                                        chave="c") != []


def test_periodo_de_silencio_adia_mas_nao_o_critico(conn, criar_conta):
    conta = criar_conta(receber_email=True)  # perfil pessoal: silêncio das 22h às 7h
    noite = _utc(datetime(2026, 12, 22, 23, 30))
    notificacoes.notificar_conta(conn, conta, tipo="risco_aumentou", titulo="T", conteudo="C",
                                 chave="alto", criticidade="alto", agora=noite)
    notificacoes.notificar_conta(conn, conta, tipo="risco_aumentou", titulo="T", conteudo="C",
                                 chave="critico", criticidade="critico", agora=noite)
    adiada, imediata = conn.execute(
        "SELECT proxima_tentativa_em FROM notificacoes WHERE canal = 'email' ORDER BY id").fetchall()
    manha = _utc(datetime(2026, 12, 23, 7, 0)).timestamp()
    assert adiada[0] == pytest.approx(manha)
    assert imediata[0] < manha - 3600


@pytest.mark.parametrize("agora, termina", [
    (datetime(2026, 1, 1, 23, 0), datetime(2026, 1, 2, 7, 0)),
    (datetime(2026, 1, 1, 6, 0), datetime(2026, 1, 1, 7, 0)),
    (datetime(2026, 1, 1, 12, 0), None),
])
def test_fim_do_silencio(agora, termina):
    prefs = {"silencio": {"inicio": "22:00", "fim": "07:00"}}
    assert preferencias.fim_do_silencio(prefs, agora) == termina


def test_validar_preferencias():
    tipos = tuple(notificacoes.TIPOS)
    with pytest.raises(preferencias.ErroPreferencias):
        preferencias.validar({"boletim_horario": "25:00"}, tipos, ())
    with pytest.raises(preferencias.ErroPreferencias):
        preferencias.validar({"silencio_inicio": "22:00"}, tipos, ())
    with pytest.raises(preferencias.ErroPreferencias):
        preferencias.validar({"telegram_chat_id": "abc"}, tipos, ())
    prefs = preferencias.validar({"canais": ["email", "pombo"]}, tipos, ())
    assert prefs["canais"] == ["app", "email"]


# --- Fila ------------------------------------------------------------------------
def test_sem_smtp_o_envio_e_simulado(conn, criar_conta, capsys):
    conta = criar_conta()
    notificacao_id = nova(conn, conta)
    conn.commit()
    assert notificacoes.processar_fila(conn)["simulada"] == 1
    assert status(conn, notificacao_id)["status"] == "simulada"
    saida = capsys.readouterr().out
    assert config.ATRIBUICAO_TEXTO in saida and "/preferencias/email/cancelar/" in saida


def test_envio_real_por_smtp(conn, criar_conta, smtp_falso):
    conta = criar_conta()
    notificacao_id = nova(conn, conta)
    conn.commit()
    notificacoes.processar_fila(conn)
    linha = status(conn, notificacao_id)
    assert linha["status"] == "enviada" and linha["enviada_em"] and linha["tentativas"] == 1
    mensagem = smtp_falso.send_message.call_args.args[0]
    assert mensagem["List-Unsubscribe"].startswith("<https://tempo.exemplo.com/preferencias/email/cancelar/")


def test_falha_temporaria_reagenda_com_espera_crescente(conn, criar_conta, smtp_falso):
    smtp_falso.send_message.side_effect = smtplib.SMTPResponseException(451, b"tente depois")
    conta = criar_conta()
    notificacao_id = nova(conn, conta)
    conn.commit()
    agora = time.time()
    notificacoes.processar_fila(conn, agora=agora)
    linha = status(conn, notificacao_id)
    assert linha["status"] == "pendente" and linha["tentativas"] == 1
    assert linha["proxima_tentativa_em"] >= agora + 59
    # Antes da hora, nada acontece.
    notificacoes.processar_fila(conn, agora=agora + 10)
    assert status(conn, notificacao_id)["tentativas"] == 1
    assert [notificacoes.espera(n) for n in (1, 2, 3, 6, 10)] == [60, 240, 960, 6 * 3600, 6 * 3600]


def test_esgota_tentativas_e_marca_falha(conn, criar_conta, smtp_falso):
    smtp_falso.send_message.side_effect = smtplib.SMTPResponseException(451, b"tente depois")
    conta = criar_conta()
    notificacao_id = nova(conn, conta)
    conn.execute("UPDATE notificacoes SET max_tentativas = 2")
    conn.commit()
    notificacoes.processar_fila(conn, agora=time.time())
    notificacoes.processar_fila(conn, agora=time.time() + 10_000)
    linha = status(conn, notificacao_id)
    assert linha["status"] == "falha" and linha["tentativas"] == 2 and "451" in linha["erro"]


def test_destinatario_recusado_e_falha_definitiva(conn, criar_conta, smtp_falso):
    smtp_falso.send_message.side_effect = smtplib.SMTPRecipientsRefused({"x": (550, b"nao existe")})
    conta = criar_conta()
    notificacao_id = nova(conn, conta)
    conn.commit()
    notificacoes.processar_fila(conn)
    assert status(conn, notificacao_id)["status"] == "falha"


def test_conexao_caida_durante_transmissao_fica_incerta(conn, criar_conta, smtp_falso):
    smtp_falso.send_message.side_effect = smtplib.SMTPServerDisconnected("caiu")
    conta = criar_conta()
    notificacao_id = nova(conn, conta)
    conn.commit()
    notificacoes.processar_fila(conn)
    linha = status(conn, notificacao_id)
    assert linha["status"] == "incerta"
    # Não volta sozinha para a fila.
    notificacoes.processar_fila(conn, agora=time.time() + 100_000)
    assert smtp_falso.send_message.call_count == 1
    assert notificacoes.reenviar(conn, notificacao_id)
    assert status(conn, notificacao_id)["status"] == "pendente"


def test_queda_antes_do_envio_e_temporaria(conn, criar_conta, smtp_falso):
    smtp_falso.login.side_effect = smtplib.SMTPServerDisconnected("caiu no login")
    conta = criar_conta()
    notificacao_id = nova(conn, conta)
    conn.commit()
    notificacoes.processar_fila(conn)
    assert status(conn, notificacao_id)["status"] == "pendente"


def test_processo_interrompido_durante_envio_fica_incerto(conn, criar_conta):
    conta = criar_conta()
    notificacao_id = nova(conn, conta)
    conn.execute("UPDATE notificacoes SET status = 'enviando', travada_ate = ?", (time.time() - 1,))
    conn.commit()
    contagem = notificacoes.processar_fila(conn)
    assert contagem["interrompidas"] == 1
    assert status(conn, notificacao_id)["status"] == "incerta"


def test_reserva_impede_envio_duplo(conn, criar_conta):
    conta = criar_conta()
    notificacao_id = nova(conn, conta)
    conn.commit()
    assert notificacoes._reservar(conn, notificacao_id, "a", time.time())
    assert not notificacoes._reservar(conn, notificacao_id, "b", time.time())


def test_erro_inesperado_no_canal_nao_para_a_fila(conn, criar_conta, monkeypatch):
    conta = criar_conta()
    primeira, segunda = nova(conn, conta, chave="1"), nova(conn, conta, chave="2")
    conn.commit()
    chamadas = iter([RuntimeError("bug"), canais.Resultado(canais.ENVIADA)])

    def enviar(conn, linha):
        resultado = next(chamadas)
        if isinstance(resultado, Exception):
            raise resultado
        return resultado

    monkeypatch.setattr(canais.CANAIS["email"], "enviar", enviar)
    notificacoes.processar_fila(conn)
    assert status(conn, primeira)["status"] == "pendente"
    assert status(conn, segunda)["status"] == "enviada"


def test_descadastro_cancela_pendentes(conn, criar_conta):
    conta = criar_conta()
    notificacao_id = nova(conn, conta)
    assert notificacoes.cancelar_do_destinatario(conn, conta_id=conta.id) == 1
    assert status(conn, notificacao_id)["status"] == "cancelada"


# --- Webhook e Telegram -----------------------------------------------------------
def _webhook(conn, conta, url="https://receptor.exemplo.com/climaops"):
    conn.execute(
        "INSERT INTO webhooks (conta_id, nome, url, segredo, criado_em) VALUES (?, 'Teste', ?, 'segredo', 'x')",
        (conta.id, url),
    )
    return url


def test_webhook_assinado(conn, criar_conta, monkeypatch):
    conta = criar_conta()
    url = _webhook(conn, conta)
    notificacao_id = nova(conn, conta, canal="webhook", endereco=url)
    conn.commit()
    falso = Mock(return_value=Mock(status_code=204))
    monkeypatch.setattr(requests, "post", falso)
    notificacoes.processar_fila(conn)
    assert status(conn, notificacao_id)["status"] == "enviada"
    corpo = falso.call_args.kwargs["data"]
    esperado = "sha256=" + hmac.new(b"segredo", corpo, hashlib.sha256).hexdigest()
    assert falso.call_args.kwargs["headers"]["X-ClimaOps-Assinatura"] == esperado
    assert falso.call_args.kwargs["allow_redirects"] is False
    assert json.loads(corpo)["atribuicao"] == config.ATRIBUICAO_COMPLETA


@pytest.mark.parametrize("resposta, esperado", [
    (Mock(status_code=503), "pendente"),
    (Mock(status_code=404), "falha"),
    (requests.Timeout("lento"), "incerta"),
    (requests.ConnectionError("recusado"), "pendente"),
])
def test_webhook_resultados(conn, criar_conta, monkeypatch, resposta, esperado):
    conta = criar_conta()
    url = _webhook(conn, conta)
    notificacao_id = nova(conn, conta, canal="webhook", endereco=url)
    conn.commit()
    monkeypatch.setattr(requests, "post", Mock(side_effect=[resposta]))
    notificacoes.processar_fila(conn)
    assert status(conn, notificacao_id)["status"] == esperado


def test_webhook_so_aceita_https(conn, criar_conta):
    import sqlite3

    conta = criar_conta()
    with pytest.raises(sqlite3.IntegrityError):
        _webhook(conn, conta, "http://inseguro.exemplo.com/")


def test_telegram_so_com_token(conn, criar_conta, monkeypatch):
    conta = criar_conta()
    prefs = preferencias.validar({"canais": ["telegram"], "telegram_chat_id": "12345"},
                                 tuple(notificacoes.TIPOS), ())
    preferencias.salvar(conn, conta.id, prefs)
    efetivas = preferencias.efetivas(conn, conta)
    assert notificacoes.canais_da_conta(conn, conta, efetivas) == []
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "123:abc")
    assert notificacoes.canais_da_conta(conn, conta, efetivas) == [("telegram", "12345")]
    notificacao_id = nova(conn, conta, canal="telegram", endereco="12345")
    conn.commit()
    falso = Mock(return_value=Mock(status_code=200))
    monkeypatch.setattr(requests, "post", falso)
    notificacoes.processar_fila(conn)
    assert status(conn, notificacao_id)["status"] == "enviada"
    assert falso.call_args.kwargs["json"]["chat_id"] == "12345"


# --- Boletim ----------------------------------------------------------------------
def _ativar_boletim(conn, conta, horario="07:00"):
    prefs = preferencias.validar({"boletim_ativo": "1", "boletim_horario": horario, "nivel_minimo": "alto"},
                                 tuple(notificacoes.TIPOS), ())
    preferencias.salvar(conn, conta.id, prefs)


def test_boletim_uma_vez_por_dia(conn, criar_conta, localidade_de):
    conta = criar_conta()
    localidade_de(conta)
    _ativar_boletim(conn, conta)
    agora = _utc(AGORA_HORAS)
    assert boletim.enviar_devidos(conn, agora) == 1
    assert boletim.enviar_devidos(conn, agora) == 0
    texto = conn.execute("SELECT conteudo FROM notificacoes WHERE tipo = 'boletim'").fetchone()[0]
    assert "Escola Central" in texto and "Hoje:" in texto and "Amanhã:" in texto
    assert "Aviso oficial: Tempestade" in texto
    assert config.ATRIBUICAO_COMPLETA in texto


def test_boletim_respeita_horario(conn, criar_conta, localidade_de):
    conta = criar_conta()
    localidade_de(conta)
    _ativar_boletim(conn, conta, "18:00")
    assert boletim.enviar_devidos(conn, _utc(AGORA_HORAS)) == 0


def test_boletim_sem_previsao_do_dia_avisa(conn, criar_conta, localidade_de):
    conta = criar_conta()
    localidade_de(conta)
    _ativar_boletim(conn, conta)
    boletim.enviar_devidos(conn, _utc(datetime(2027, 2, 1, 9, 0)))
    texto = conn.execute("SELECT conteudo FROM notificacoes WHERE tipo = 'boletim'").fetchone()[0]
    assert "Sem previsão atualizada para hoje" in texto


# --- Avisos oficiais para as contas ----------------------------------------------------
def test_aviso_oficial_vigente_notifica_uma_vez_quem_tem_localidade_na_cidade(conn, criar_conta, localidade_de):
    from zoneinfo import ZoneInfo

    from conftest import AGORA_HORAS

    import preferencias

    ana = criar_conta()
    bia = criar_conta("bia@exemplo.com", nome="Bia")  # sem localidade: não recebe
    localidade_de(ana)
    dados = preferencias.validar({"nivel_minimo": "moderado", "canais": ["app"]}, notificacoes.TIPOS, [])
    preferencias.salvar(conn, ana.id, dados)
    agora = AGORA_HORAS.replace(tzinfo=ZoneInfo("America/Sao_Paulo"))
    avisos = conn.execute("SELECT COUNT(*) FROM avisos_oficiais").fetchone()[0]
    assert avisos == 2
    assert notificacoes.avisos_oficiais_novos(conn, agora=agora) == 2
    assert notificacoes.avisos_oficiais_novos(conn, agora=agora) == 0  # sem repetição
    lista = notificacoes.da_conta(conn, ana.id)
    assert {n["tipo"] for n in lista} == {"aviso_oficial"}
    assert all("Visual Crossing" in n["conteudo"] and "Defesa Civil" in n["conteudo"] for n in lista)
    assert notificacoes.da_conta(conn, bia.id) == []
    # Depois do fim do aviso, nada novo.
    depois = agora.replace(hour=23)
    assert notificacoes.avisos_oficiais_novos(conn, agora=depois) == 0


def test_aviso_oficial_respeita_os_tipos_escolhidos(conn, criar_conta, localidade_de):
    from zoneinfo import ZoneInfo

    from conftest import AGORA_HORAS

    import preferencias

    ana = criar_conta()
    localidade_de(ana)
    tipos = [t for t in notificacoes.TIPOS if t != "aviso_oficial"]
    preferencias.salvar(conn, ana.id, preferencias.validar(
        {"nivel_minimo": "moderado", "canais": ["app"], "tipos": tipos}, notificacoes.TIPOS, []))
    agora = AGORA_HORAS.replace(tzinfo=ZoneInfo("America/Sao_Paulo"))
    assert notificacoes.avisos_oficiais_novos(conn, agora=agora) == 0
