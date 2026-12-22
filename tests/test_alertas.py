"""Testes das regras de alerta, do e-mail, da simulação e do não reenvio."""

from __future__ import annotations

import io
import smtplib
import sys
from datetime import datetime, timedelta, timezone

import pytest

import alertas
import banco
import config
from conftest import AGORA

HOJE = AGORA.date().isoformat()


def dia(data: str = HOJE, **campos) -> dict:
    return {"datetime": data, **campos}


def tipos(dados: dict) -> set[str]:
    return {a.tipo for a in alertas.avaliar_regras(dados, AGORA)}


def data_mais(dias: int) -> str:
    return (AGORA.date() + timedelta(days=dias)).isoformat()


def oficial(**campos) -> dict:
    base = {
        "event": "Tempestade",
        "headline": "Aviso de Tempestade",
        "onset": "2026-11-05T00:00:00",
        "ends": "2026-11-06T00:00:00",
        "id": "urn:1",
        "description": "Descrição do aviso",
    }
    return {**base, **campos}


# --- Regras ----------------------------------------------------------------
@pytest.mark.parametrize(
    ("tipo", "campos_dispara", "campos_nao_dispara"),
    [
        ("calor", {"tempmax": 35}, {"tempmax": 34.9}),
        ("frio", {"tempmin": 5}, {"tempmin": 5.1}),
        ("chuva", {"precip": 30, "precipprob": 60}, {"precip": 29.9, "precipprob": 60}),
        ("chuva", {"precip": 30, "precipprob": 60}, {"precip": 30, "precipprob": 59.9}),
        ("vento", {"windgust": 60}, {"windgust": 59.9}),
        ("risco_severo", {"severerisk": 70}, {"severerisk": 69.9}),
    ],
)
def test_regra_dispara_no_limite_e_nao_abaixo(tipo, campos_dispara, campos_nao_dispara):
    assert tipo in tipos({"days": [dia(**campos_dispara)]})
    assert tipo not in tipos({"days": [dia(**campos_nao_dispara)]})


def test_regra_de_uv_fica_desligada_porque_a_escala_vai_ate_10():
    # A Visual Crossing documenta o UV de 0 a 10; nem o máximo da escala dispara.
    assert "uv" not in tipos({"days": [dia(uvindex=10)]})
    regra_uv = next(r for r in config.REGRAS_ALERTA if r["tipo"] == "uv")
    assert regra_uv["ativa"] is False


def test_regra_desligada_volta_a_valer_se_ativada(monkeypatch):
    regras = tuple({**r, "ativa": True} if r["tipo"] == "uv" else r for r in config.REGRAS_ALERTA)
    monkeypatch.setattr(config, "REGRAS_ALERTA", regras)
    assert "uv" in tipos({"days": [dia(uvindex=10)]})
    assert "uv" not in tipos({"days": [dia(uvindex=9.9)]})


def test_regras_ativas_tem_limites_alcancaveis():
    assert config.validar_regras() == []


@pytest.mark.parametrize(
    ("condicao", "acusa"),
    [
        (("uvindex", ">=", 11), True),
        (("uvindex", ">=", 10), False),
        (("severerisk", ">", 100), True),
        (("precipprob", "<", 0), True),
        (("tempmax", ">=", 99), False),  # sem faixa documentada: não acusa
    ],
)
def test_validar_regras_acusa_limite_fora_da_faixa(condicao, acusa):
    regra = {"tipo": "teste", "condicoes": (condicao,)}
    assert bool(config.validar_regras((regra,))) is acusa


@pytest.mark.parametrize(
    "campos",
    [
        {"tempmax": None},
        {"tempmin": None},
        {"precip": None, "precipprob": 90},
        {"precip": 50, "precipprob": None},
        {"windgust": None},
        {"uvindex": None},
        {"severerisk": None},
    ],
)
def test_valor_nulo_nao_dispara_nem_quebra(campos):
    assert tipos({"days": [dia(**campos)]}) == set()


def test_dia_vazio_e_listas_nulas_nao_quebram():
    assert alertas.avaliar_regras({"days": [{}]}, AGORA) == []
    assert alertas.avaliar_alertas({"days": None, "alerts": None}, AGORA) == []
    assert alertas.avaliar_alertas({}, AGORA) == []


def test_varias_regras_no_mesmo_dia():
    dados = {"days": [dia(tempmax=40, windgust=80, severerisk=90)]}
    assert tipos(dados) == {"calor", "vento", "risco_severo"}


@pytest.mark.parametrize(
    ("deslocamento", "dispara"), [(-1, False), (0, True), (1, True), (2, True), (3, False)]
)
def test_janela_e_hoje_mais_dois_dias(deslocamento, dispara):
    dados = {"days": [dia(data_mais(deslocamento), tempmax=40)]}
    assert bool(tipos(dados)) is dispara


def test_limites_vem_do_config(monkeypatch):
    regra = {
        "tipo": "morno",
        "titulo": "Morno",
        "condicoes": (("tempmax", ">=", 20),),
        "mensagem": "Máxima de {tempmax} °C.",
    }
    monkeypatch.setattr(config, "REGRAS_ALERTA", (regra,))
    alerta = alertas.avaliar_regras({"days": [dia(tempmax=21.5)]}, AGORA)[0]
    assert alerta.tipo == "morno"
    assert alerta.mensagem == "Máxima de 21,5 °C."


def test_mensagem_da_chuva_mostra_os_dois_valores():
    alerta = alertas.avaliar_regras({"days": [dia(precip=39.1, precipprob=94)]}, AGORA)[0]
    assert alerta.mensagem == "39,1 mm previstos, com 94% de probabilidade."
    assert alerta.data_ref == HOJE
    assert alerta.periodo == "05/11/2026"


# --- Alertas oficiais ------------------------------------------------------
def test_oficial_ativo_entra():
    alerta = alertas.avaliar_oficiais({"alerts": [oficial()]}, AGORA)[0]
    assert alerta.oficial is True
    assert alerta.titulo == "Tempestade"
    assert alerta.tipo == "oficial:urn:1"
    assert alerta.data_ref == "2026-11-05"
    assert "Aviso de Tempestade" in alerta.mensagem
    assert "Descrição do aviso" in alerta.mensagem


def test_oficial_expirado_nao_entra():
    dados = {"alerts": [oficial(ends="2026-11-05T18:59:59")]}
    assert alertas.avaliar_oficiais(dados, AGORA) == []


def test_oficial_que_comeca_dentro_da_janela_entra():
    dados = {"alerts": [oficial(onset="2026-11-07T00:01:00", ends="2026-11-07T23:59:00")]}
    assert len(alertas.avaliar_oficiais(dados, AGORA)) == 1


def test_oficial_que_comeca_depois_da_janela_nao_entra():
    dados = {"alerts": [oficial(onset="2026-11-08T00:00:00", ends="2026-11-09T00:00:00")]}
    assert alertas.avaliar_oficiais(dados, AGORA) == []


def test_oficial_de_varios_dias_mantem_a_mesma_identidade():
    """Um aviso longo não pode ser reenviado a cada dia em que continua valendo."""
    bruto = oficial(onset="2026-10-30T00:00:00", ends="2026-11-10T00:00:00")
    hoje = alertas.avaliar_oficiais({"alerts": [bruto]}, AGORA)[0]
    amanha = alertas.avaliar_oficiais({"alerts": [bruto]}, AGORA + timedelta(days=1))[0]
    assert (hoje.data_ref, hoje.tipo) == (amanha.data_ref, amanha.tipo)
    assert hoje.data_ref == "2026-10-30"


def test_oficial_sem_id_usa_identidade_estavel():
    primeiro = alertas.avaliar_oficiais({"alerts": [oficial(id=None)]}, AGORA)[0]
    segundo = alertas.avaliar_oficiais({"alerts": [oficial(id=None)]}, AGORA)[0]
    outro = alertas.avaliar_oficiais({"alerts": [oficial(id=None, event="Geada")]}, AGORA)[0]
    assert primeiro.tipo == segundo.tipo != outro.tipo
    assert primeiro.tipo.startswith("oficial:")


@pytest.mark.parametrize(
    "campos",
    [
        {"event": None, "headline": None, "description": None, "id": None},
        {"onset": None, "ends": None},
        {"onset": "data ruim", "ends": "outra data ruim"},
    ],
)
def test_oficial_com_campos_nulos_nao_quebra(campos):
    alerta = alertas.avaliar_oficiais({"alerts": [oficial(**campos)]}, AGORA)[0]
    assert alerta.titulo
    assert alerta.tipo.startswith("oficial:")
    assert alerta.data_ref


def test_oficial_sem_datas_mantem_identidade_estavel():
    bruto = oficial(onset=None, ends=None)
    hoje = alertas.avaliar_oficiais({"alerts": [bruto]}, AGORA)[0]
    amanha = alertas.avaliar_oficiais({"alerts": [bruto]}, AGORA + timedelta(days=1))[0]
    assert hoje.data_ref == amanha.data_ref == "sem-data"


def test_link_inseguro_e_descartado():
    dados = {"alerts": [oficial(link="javascript:alert(1)"), oficial(id="urn:2", link="https://a.b/c")]}
    links = {a.tipo: a.link for a in alertas.avaliar_oficiais(dados, AGORA)}
    assert links["oficial:urn:1"] is None
    assert links["oficial:urn:2"] == "https://a.b/c"


def test_avaliar_alertas_junta_tudo_com_oficiais_primeiro(amostra):
    todos = alertas.avaliar_alertas(amostra, AGORA)
    assert len(todos) == 6  # 2 oficiais + risco nos 3 dias + chuva em 07/11
    assert [a.oficial for a in todos[:2]] == [True, True]
    assert not any(a.oficial for a in todos[2:])


def test_avaliar_alertas_remove_repetidos():
    dados = {"alerts": [oficial(), oficial()]}
    assert len(alertas.avaliar_alertas(dados, AGORA)) == 1


# --- Hora da cidade --------------------------------------------------------
def test_agora_local_usa_o_fuso_da_cidade():
    esperado = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=3)
    assert abs(alertas.agora_local({"tzoffset": -3.0}) - esperado) < timedelta(seconds=5)


@pytest.mark.parametrize("dados", [{}, {"tzoffset": None}])
def test_agora_local_sem_fuso_usa_o_computador(dados):
    assert abs(alertas.agora_local(dados) - datetime.now()) < timedelta(seconds=5)


@pytest.mark.parametrize(
    ("valor", "esperado"),
    [("2026-11-05", "05/11/2026"), (None, "—"), ("ruim", "ruim")],
)
def test_data_br(valor, esperado):
    assert alertas.data_br(valor) == esperado


# --- Montagem do e-mail ----------------------------------------------------
def alerta_exemplo(**campos) -> alertas.Alerta:
    base = {
        "data_ref": HOJE,
        "tipo": "calor",
        "titulo": "Calor intenso",
        "mensagem": "Máxima prevista de 40 °C.",
        "periodo": "05/11/2026",
    }
    return alertas.Alerta(**{**base, **campos})


def corpos(mensagem) -> tuple[str, str]:
    texto = mensagem.get_body(preferencelist=("plain",)).get_content()
    pagina = mensagem.get_body(preferencelist=("html",)).get_content()
    return texto, pagina


def test_email_tem_todos_os_alertas_e_a_atribuicao():
    lista = [alerta_exemplo(), alerta_exemplo(tipo="vento", titulo="Rajadas de vento")]
    mensagem = alertas.montar_email("José", "jose@exemplo.com", "Juiz de Fora", lista, "tok")
    texto, pagina = corpos(mensagem)
    assert "2 aviso(s)" in mensagem["Subject"]
    assert "jose@exemplo.com" in mensagem["To"]
    for corpo in (texto, pagina):
        assert "Calor intenso" in corpo
        assert "Rajadas de vento" in corpo
        assert "Dados meteorológicos fornecidos por Visual Crossing Weather" in corpo
        assert "https://www.visualcrossing.com/" in corpo


def test_email_html_escapa_conteudo_externo():
    lista = [alerta_exemplo(titulo="<b>x</b>", mensagem="<script>y</script>", link="https://a.b/?c=1&d=2")]
    _, pagina = corpos(alertas.montar_email("<i>Ana</i>", "ana@exemplo.com", "<u>C</u>", lista, "tok"))
    for perigoso in ("<b>x</b>", "<script>", "<i>Ana", "<u>C"):
        assert perigoso not in pagina
    assert "https://a.b/?c=1&amp;d=2" in pagina


def test_email_recusa_quebra_de_linha_no_cabecalho():
    with pytest.raises(ValueError):
        alertas.montar_email("Ana\nBcc: x@y.z", "ana@exemplo.com", "C", [alerta_exemplo()], "tok")


def test_email_de_alerta_traz_o_link_de_descadastro():
    mensagem = alertas.montar_email("Ana", "ana@exemplo.com", "C", [alerta_exemplo()], "tok123")
    link = "https://tempo.exemplo.com/descadastrar/tok123"
    texto, pagina = corpos(mensagem)
    assert link in texto
    assert link in pagina
    assert mensagem["List-Unsubscribe"] == f"<{link}>"
    assert mensagem["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"


def test_um_clique_so_e_anunciado_com_https(monkeypatch):
    monkeypatch.setattr(config, "URL_PUBLICA", "http://127.0.0.1:5000")
    mensagem = alertas.montar_email("Ana", "ana@exemplo.com", "C", [alerta_exemplo()], "tok")
    assert mensagem["List-Unsubscribe"] == "<http://127.0.0.1:5000/descadastrar/tok>"
    assert mensagem["List-Unsubscribe-Post"] is None


def test_email_de_confirmacao_traz_o_link_e_nao_traz_alertas():
    mensagem = alertas.montar_email_confirmacao("<i>Ana</i>", "ana@exemplo.com", "Juiz de Fora", "tok123")
    link = "https://tempo.exemplo.com/confirmar/tok123"
    texto, pagina = corpos(mensagem)
    assert "Juiz de Fora" in mensagem["Subject"]
    assert link in texto
    assert link in pagina
    assert "ignore" in texto
    assert "<i>Ana" not in pagina


# --- Reaviso quando a previsão piora ---------------------------------------
@pytest.fixture
def smtp_e_dados(conn, usuario, smtp_falso):
    """Envia um primeiro aviso de calor e devolve uma função para rodar de novo."""

    def rodar(**campos):
        dados = {"days": [dia(**campos)]}
        return alertas.notificar_usuarios(conn, "C", dados, [usuario], AGORA)

    rodar(tempmax=36)
    smtp_falso.send_message.reset_mock()
    return rodar


def test_piora_acima_da_margem_gera_novo_aviso(smtp_e_dados, smtp_falso):
    resumo = smtp_e_dados(tempmax=38)
    assert (resumo.emails, resumo.alertas) == (1, 1)
    texto, pagina = corpos(smtp_falso.send_message.call_args.args[0])
    assert "Máxima prevista de 38 °C." in texto
    assert "Piorou desde o último aviso, que indicava 36 °C." in texto
    assert "Piorou desde o último aviso" in pagina


def test_oscilacao_abaixo_da_margem_nao_gera_aviso(smtp_e_dados, smtp_falso):
    assert smtp_e_dados(tempmax=37.9).emails == 0
    assert smtp_falso.send_message.call_count == 0


def test_melhora_nao_gera_aviso(smtp_e_dados):
    assert smtp_e_dados(tempmax=35).emails == 0


def test_valor_avisado_vira_a_nova_referencia(smtp_e_dados):
    assert smtp_e_dados(tempmax=38).emails == 1
    assert smtp_e_dados(tempmax=38).emails == 0  # igual ao último aviso
    assert smtp_e_dados(tempmax=39).emails == 0  # subiu menos do que a margem
    assert smtp_e_dados(tempmax=40).emails == 1


def test_reaviso_atualiza_o_registro_sem_criar_outra_linha(smtp_e_dados, conn):
    smtp_e_dados(tempmax=38)
    linhas = conn.execute("SELECT valor, mensagem FROM alertas_enviados").fetchall()
    assert len(linhas) == 1
    assert linhas[0]["valor"] == 38
    assert "38" in linhas[0]["mensagem"]


def test_no_frio_piorar_e_diminuir(conn, usuario, smtp_falso):
    rodar = lambda mínima: alertas.notificar_usuarios(
        conn, "C", {"days": [dia(tempmin=mínima)]}, [usuario], AGORA
    )
    assert rodar(4).emails == 1
    assert rodar(5).emails == 0  # melhorou
    assert rodar(2.5).emails == 0  # piorou menos do que a margem
    assert rodar(2).emails == 1


def test_piora_na_chuva_olha_a_quantidade_prevista(conn, usuario, smtp_falso):
    rodar = lambda mm: alertas.notificar_usuarios(
        conn, "C", {"days": [dia(precip=mm, precipprob=90)]}, [usuario], AGORA
    )
    assert rodar(30).emails == 1
    assert rodar(44).emails == 0
    assert rodar(45).emails == 1


def test_alerta_oficial_igual_nao_e_reavisado(conn, usuario, smtp_falso):
    dados = {"alerts": [oficial()]}
    assert alertas.notificar_usuarios(conn, "C", dados, [usuario], AGORA).emails == 1
    assert alertas.notificar_usuarios(conn, "C", dados, [usuario], AGORA).emails == 0


def test_regra_sem_piora_configurada_nunca_reavisa(conn, usuario, smtp_falso, monkeypatch):
    regra = {
        "tipo": "morno",
        "titulo": "Morno",
        "condicoes": (("tempmax", ">=", 20),),
        "mensagem": "Máxima de {tempmax} °C.",
    }
    monkeypatch.setattr(config, "REGRAS_ALERTA", (regra,))
    rodar = lambda v: alertas.notificar_usuarios(conn, "C", {"days": [dia(tempmax=v)]}, [usuario], AGORA)
    assert rodar(21).emails == 1
    assert rodar(40).emails == 0


def test_registro_sem_valor_anterior_nao_reavisa(conn, usuario, smtp_falso):
    banco.registrar_alerta(conn, usuario["id"], HOJE, "calor", "m", False, valor=None)
    resumo = alertas.notificar_usuarios(conn, "C", {"days": [dia(tempmax=50)]}, [usuario], AGORA)
    assert resumo.emails == 0


def test_piora_junta_com_alerta_novo_no_mesmo_email(smtp_e_dados, smtp_falso):
    resumo = smtp_e_dados(tempmax=38, windgust=80)
    assert (resumo.emails, resumo.alertas) == (1, 2)
    texto, _ = corpos(smtp_falso.send_message.call_args.args[0])
    assert "Piorou" in texto and "Rajadas de vento" in texto


# --- Modo simulação --------------------------------------------------------
def test_simulacao_usa_utf8_mesmo_em_saida_cp1252(monkeypatch):
    """Sem isso, um nome fora do cp1252 viraria falha de envio em saídas redirecionadas."""
    bruto = io.BytesIO()
    saida = io.TextIOWrapper(bruto, encoding="cp1252")
    monkeypatch.setattr(sys, "stdout", saida)
    mensagem = alertas.montar_email("Дмитрий Ção", "d@exemplo.com", "C", [alerta_exemplo()], "tok")
    assert alertas.enviar_email(mensagem) is True
    saida.flush()
    assert "Дмитрий Ção" in bruto.getvalue().decode("utf-8")


def test_simulacao_imprime_registra_e_nao_usa_smtp(conn, usuario, amostra, capsys):
    resumo = alertas.notificar_usuarios(conn, "Juiz de Fora", amostra, [usuario], AGORA)
    saida = capsys.readouterr().out
    assert "MODO SIMULAÇÃO" in saida
    assert "ana@exemplo.com" in saida
    assert "Chuvas Intensas" in saida
    assert "Visual Crossing Weather" in saida
    assert (resumo.simulados, resumo.emails, resumo.alertas) == (1, 0, 6)
    linhas = conn.execute("SELECT simulado FROM alertas_enviados").fetchall()
    assert len(linhas) == 6 and all(linha[0] == 1 for linha in linhas)


def test_simulacao_nao_repete_no_terminal(conn, usuario, amostra, capsys):
    alertas.notificar_usuarios(conn, "Juiz de Fora", amostra, [usuario], AGORA)
    capsys.readouterr()
    resumo = alertas.notificar_usuarios(conn, "Juiz de Fora", amostra, [usuario], AGORA)
    assert resumo.alertas == 0
    assert capsys.readouterr().out == ""


def test_simulacao_nao_impede_o_envio_real_depois(conn, usuario, amostra, capsys, smtp_falso, monkeypatch):
    # Primeiro roda sem SMTP (smtp_falso configurou; aqui desfaz só o host).
    host = config.SMTP_HOST
    monkeypatch.setattr(config, "SMTP_HOST", None)
    alertas.notificar_usuarios(conn, "Juiz de Fora", amostra, [usuario], AGORA)
    assert smtp_falso.send_message.call_count == 0
    # Depois o SMTP é configurado: os mesmos alertas saem de verdade, uma única vez.
    monkeypatch.setattr(config, "SMTP_HOST", host)
    resumo = alertas.notificar_usuarios(conn, "Juiz de Fora", amostra, [usuario], AGORA)
    assert (resumo.emails, resumo.alertas) == (1, 6)
    alertas.notificar_usuarios(conn, "Juiz de Fora", amostra, [usuario], AGORA)
    assert smtp_falso.send_message.call_count == 1
    linhas = conn.execute("SELECT simulado FROM alertas_enviados").fetchall()
    assert len(linhas) == 6 and all(linha[0] == 0 for linha in linhas)


# --- Envio por SMTP --------------------------------------------------------
def test_smtp_faz_starttls_antes_do_login_e_do_envio(conn, usuario, amostra, smtp_falso):
    alertas.notificar_usuarios(conn, "Juiz de Fora", amostra, [usuario], AGORA)
    chamadas = [c[0] for c in smtp_falso.method_calls]
    assert chamadas == ["starttls", "login", "send_message"]
    smtp_falso.login.assert_called_once_with("conta@exemplo.com", "senha-de-teste")
    smtplib.SMTP.assert_called_once_with("smtp.exemplo.com", config.SMTP_PORT, timeout=config.SMTP_TIMEOUT_S)


def test_smtp_sem_credenciais_nao_faz_login(conn, usuario, amostra, smtp_falso, monkeypatch):
    monkeypatch.setattr(config, "SMTP_USUARIO", None)
    monkeypatch.setattr(config, "SMTP_SENHA", None)
    alertas.notificar_usuarios(conn, "Juiz de Fora", amostra, [usuario], AGORA)
    assert [c[0] for c in smtp_falso.method_calls] == ["starttls", "send_message"]


def test_um_unico_email_por_usuario_com_todos_os_alertas(conn, cidade_id, amostra, smtp_falso):
    ids = [
        banco.adicionar_usuario(conn, "Ana", "ana@exemplo.com", cidade_id),
        banco.adicionar_usuario(conn, "Bia", "bia@exemplo.com", cidade_id),
    ]
    usuarios = [banco.obter_usuario(conn, i) for i in ids]
    resumo = alertas.notificar_usuarios(conn, "Juiz de Fora", amostra, usuarios, AGORA)
    assert smtp_falso.send_message.call_count == 2
    assert (resumo.emails, resumo.alertas) == (2, 12)
    enviado = smtp_falso.send_message.call_args_list[0].args[0]
    texto, _ = corpos(enviado)
    assert "Chuvas Intensas" in texto and "Risco de tempo severo" in texto and "Chuva forte" in texto


def test_nao_reenvia_alerta_ja_enviado(conn, usuario, amostra, smtp_falso):
    alertas.notificar_usuarios(conn, "Juiz de Fora", amostra, [usuario], AGORA)
    resumo = alertas.notificar_usuarios(conn, "Juiz de Fora", amostra, [usuario], AGORA)
    assert resumo.emails == 0
    assert smtp_falso.send_message.call_count == 1
    assert conn.execute("SELECT COUNT(*) FROM alertas_enviados").fetchone()[0] == 6


def test_alerta_novo_sai_sozinho_em_outro_email(conn, usuario, smtp_falso):
    dados = {"days": [dia(tempmax=40)]}
    alertas.notificar_usuarios(conn, "C", dados, [usuario], AGORA)
    dados["days"][0]["windgust"] = 80
    resumo = alertas.notificar_usuarios(conn, "C", dados, [usuario], AGORA)
    assert resumo.alertas == 1
    texto, _ = corpos(smtp_falso.send_message.call_args.args[0])
    assert "Rajadas de vento" in texto
    assert "Calor intenso" not in texto


def test_usuario_novo_recebe_o_que_outro_ja_recebeu(conn, cidade_id, smtp_falso):
    dados = {"days": [dia(tempmax=40)]}
    ana = banco.obter_usuario(conn, banco.adicionar_usuario(conn, "Ana", "ana@exemplo.com", cidade_id))
    alertas.notificar_usuarios(conn, "C", dados, [ana], AGORA)
    bia = banco.obter_usuario(conn, banco.adicionar_usuario(conn, "Bia", "bia@exemplo.com", cidade_id))
    resumo = alertas.notificar_usuarios(conn, "C", dados, [ana, bia], AGORA)
    assert (resumo.emails, resumo.alertas) == (1, 1)


def test_sem_alertas_nao_envia_nada(conn, usuario, smtp_falso):
    resumo = alertas.notificar_usuarios(conn, "C", {"days": [dia(tempmax=20)]}, [usuario], AGORA)
    assert resumo.emails == 0
    assert smtp_falso.method_calls == []


def test_falha_no_smtp_nao_registra_e_tenta_de_novo(conn, usuario, amostra, smtp_falso):
    smtp_falso.send_message.side_effect = smtplib.SMTPException("servidor fora do ar")
    resumo = alertas.notificar_usuarios(conn, "Juiz de Fora", amostra, [usuario], AGORA)
    assert resumo.emails == 0
    assert "ana@exemplo.com" in resumo.falhas[0]
    assert conn.execute("SELECT COUNT(*) FROM alertas_enviados").fetchone()[0] == 0
    smtp_falso.send_message.side_effect = None
    resumo = alertas.notificar_usuarios(conn, "Juiz de Fora", amostra, [usuario], AGORA)
    assert (resumo.emails, resumo.alertas, resumo.falhas) == (1, 6, [])


def test_falha_de_conexao_vira_erro_de_envio(conn, usuario, amostra, smtp_falso):
    smtplib.SMTP.side_effect = OSError("sem rede")
    resumo = alertas.notificar_usuarios(conn, "Juiz de Fora", amostra, [usuario], AGORA)
    assert len(resumo.falhas) == 1


def test_falha_de_um_usuario_nao_bloqueia_o_outro(conn, cidade_id, amostra, smtp_falso):
    usuarios = [
        banco.obter_usuario(conn, banco.adicionar_usuario(conn, n, f"{n}@exemplo.com", cidade_id))
        for n in ("ana", "bia")
    ]
    smtp_falso.send_message.side_effect = [smtplib.SMTPException("falhou"), None]
    resumo = alertas.notificar_usuarios(conn, "Juiz de Fora", amostra, usuarios, AGORA)
    assert (resumo.emails, len(resumo.falhas)) == (1, 1)
    assert banco.chaves_enviadas(conn, usuarios[0]["id"], False) == {}
    assert len(banco.chaves_enviadas(conn, usuarios[1]["id"], False)) == 6


def test_registro_sobrevive_a_erro_depois_do_envio(conn, usuario, amostra, smtp_falso):
    """Depois de entregue, o alerta fica gravado mesmo que a transação externa falhe."""
    alertas.notificar_usuarios(conn, "Juiz de Fora", amostra, [usuario], AGORA)
    conn.rollback()
    assert conn.execute("SELECT COUNT(*) FROM alertas_enviados").fetchone()[0] == 6


# --- Cabeçalhos, seções e TLS do e-mail ---------------------------------------
def test_email_tem_date_e_message_id_com_dominio_do_remetente(monkeypatch):
    monkeypatch.setattr(config, "SMTP_REMETENTE", "Alertas <alertas@climaops.exemplo>")
    mensagem = alertas.montar_email("Ana", "ana@exemplo.com", "C", [alerta_exemplo()], "tok")
    assert mensagem["Date"]
    assert mensagem["Message-ID"].endswith("@climaops.exemplo>")


def test_email_sem_remetente_nao_consulta_o_dns():
    mensagem = alertas.montar_email("Ana", "ana@exemplo.com", "C", [alerta_exemplo()], "tok")
    assert mensagem["Message-ID"].endswith("@climaops.invalid>")


def test_email_separa_avisos_oficiais_dos_alertas_calculados(amostra):
    lista = alertas.avaliar_alertas(amostra, AGORA)
    texto, pagina = corpos(alertas.montar_email("Ana", "ana@exemplo.com", "C", lista, "tok"))
    assert texto.index("AVISOS OFICIAIS") < texto.index("Chuvas Intensas")
    assert texto.index("ALERTAS CALCULADOS PELO SISTEMA") < texto.index("Risco de tempo severo")
    assert "não são avisos oficiais" in texto
    assert "Origem: avisos.inmet.gov.br" in texto
    assert "não substitui os órgãos oficiais" in texto
    assert "<h3>Avisos oficiais</h3>" in pagina
    assert "<h3>Alertas calculados pelo sistema</h3>" in pagina


def test_email_so_com_regras_nao_mostra_secao_oficial():
    texto, _ = corpos(alertas.montar_email("Ana", "a@exemplo.com", "C", [alerta_exemplo()], "tok"))
    assert "AVISOS OFICIAIS" not in texto
    assert "ALERTAS CALCULADOS PELO SISTEMA" in texto


@pytest.mark.parametrize(
    ("link", "esperado"),
    [("https://avisos.inmet.gov.br/56294", "avisos.inmet.gov.br"), (None, None), ("", None)],
)
def test_origem_aviso(link, esperado):
    assert alertas.origem_aviso(link) == esperado


def test_porta_465_usa_tls_desde_o_inicio(conn, usuario, amostra, smtp_falso, monkeypatch, agora_fixo):
    from unittest.mock import MagicMock

    monkeypatch.setattr(config, "SMTP_PORT", 465)
    servidor = MagicMock()
    servidor.__enter__.return_value = servidor
    ssl_falso = MagicMock(return_value=servidor)
    monkeypatch.setattr(smtplib, "SMTP_SSL", ssl_falso)
    alertas.notificar_usuarios(conn, "Juiz de Fora", amostra, [usuario])
    assert ssl_falso.call_args.args[:2] == ("smtp.exemplo.com", 465)
    assert [c[0] for c in servidor.method_calls] == ["login", "send_message"]
    assert not smtplib.SMTP.called
