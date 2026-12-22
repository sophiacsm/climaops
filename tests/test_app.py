"""Testes das telas do Flask."""

from __future__ import annotations

import json
import re
import smtplib
import time

import pytest

import app as modulo_app
import armazenamento
import banco
import config
import contas
from app import app
from conftest import SENHA_CONTA, SENHA_TESTE, RespostaFalsa

TOKEN = "token-de-teste"
EMAIL_ADMIN = "admin@exemplo.com"
ATRIBUICAO = "Dados meteorológicos fornecidos por Visual Crossing Weather"
TEXTO_400 = "Bad API Request:No valid locations could be determined from the input"


@pytest.fixture(autouse=True)
def sem_falhas_de_login():
    modulo_app._falhas_login.clear()


@pytest.fixture
def anonimo():
    """Cliente sem login, como quem abre um link recebido por e-mail."""
    app.config["TESTING"] = True
    with app.test_client() as cliente_teste:
        yield cliente_teste


def nova_conta(email: str = EMAIL_ADMIN, papel: str = "admin", nome: str = "Admin",
               senha: str | None = SENHA_CONTA) -> contas.Conta:
    with banco.abrir() as conn:
        return contas.obter(conn, contas.criar(conn, nome, email, papel, senha))


@pytest.fixture
def admin() -> contas.Conta:
    """O primeiro administrador: sem ele, /login leva à configuração inicial."""
    return nova_conta()


def autenticar(cliente_teste, conta: contas.Conta) -> None:
    with cliente_teste.session_transaction() as sessao:
        sessao["csrf"] = TOKEN
        sessao["conta_id"] = conta.id
        sessao["gen"] = conta.sessao_geracao
        sessao["login_em"] = sessao["visto_em"] = time.time()


@pytest.fixture
def cliente(anonimo, admin):
    """Cliente já autenticado como administrador."""
    autenticar(anonimo, admin)
    return anonimo


def postar(cliente, url: str, seguir: bool = False, **campos):
    return cliente.post(url, data={"csrf_token": TOKEN, **campos}, follow_redirects=seguir)


def contar(tabela: str) -> int:
    with banco.abrir() as conn:
        return conn.execute(f"SELECT COUNT(*) FROM {tabela}").fetchone()[0]


def criar_usuario(amostra: dict, confirmado: bool = False) -> tuple[int, str]:
    with banco.abrir() as conn:
        cidade = banco.obter_ou_criar_cidade(conn, amostra, "Juiz de Fora,BR")
        usuario_id = banco.adicionar_usuario(conn, "Ana", "ana@exemplo.com", cidade, confirmado)
        return usuario_id, banco.obter_usuario(conn, usuario_id)["token"]


def csrf_da_pagina(html: str) -> str:
    return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)


# --- Página inicial --------------------------------------------------------
def test_pagina_inicial_tem_menu_saida_e_atribuicao(cliente):
    resposta = cliente.get("/")
    texto = resposta.get_data(as_text=True)
    assert resposta.status_code == 200
    assert 'action="/logout"' in texto
    assert ATRIBUICAO in texto
    assert 'href="https://www.visualcrossing.com/"' in texto
    assert "não substitui" in texto  # isenção no rodapé de toda página


def test_formularios_antigos_continuam_disponiveis(cliente):
    assert 'action="/consultar"' in cliente.get("/previsao").get_data(as_text=True)
    texto = cliente.get("/admin/assinantes").get_data(as_text=True)
    assert 'action="/usuarios"' in texto
    assert "Ninguém cadastrado ainda." in texto


def test_pagina_nao_carrega_recursos_externos(cliente):
    texto = cliente.get("/").get_data(as_text=True)
    assert not re.search(r'<(script|link)[^>]+(src|href)="(https?:)?//', texto)
    assert '<script src="/static/app.js"' in texto
    assert '<script src="/static/tema.js"' in texto  # tema aplicado antes de desenhar a página
    assert "onsubmit=" not in texto  # a CSP bloquearia scripts embutidos


def test_cabecalhos_de_seguranca(cliente):
    cabecalhos = cliente.get("/").headers
    assert cabecalhos["Cache-Control"] == "no-store"
    assert cabecalhos["Referrer-Policy"] == "no-referrer"
    assert cabecalhos["X-Frame-Options"] == "DENY"
    assert cabecalhos["X-Content-Type-Options"] == "nosniff"


# --- Login -----------------------------------------------------------------
@pytest.mark.parametrize("url", ["/", "/json/qualquer.json", "/nao-existe", "/previsao", "/localidades",
                                 "/eventos", "/riscos", "/admin/contas", "/historico", "/conta"])
def test_paginas_exigem_login(anonimo, admin, url):
    resposta = anonimo.get(url)
    assert resposta.status_code == 302
    assert resposta.headers["Location"].endswith("/login")


@pytest.mark.parametrize(
    "url", ["/consultar", "/usuarios", "/usuarios/1/remover", "/usuarios/1/reenviar", "/logout"]
)
def test_acoes_exigem_login(anonimo, admin, url, amostra):
    criar_usuario(amostra)
    resposta = anonimo.post(url, data={"cidade": "Lima", "csrf_token": TOKEN})  # sem_rede falharia
    assert resposta.status_code == 302
    assert resposta.headers["Location"].endswith("/login")
    assert contar("usuarios") == 1


def entrar(cliente, senha: str, email: str = EMAIL_ADMIN):
    pagina = cliente.get("/login").get_data(as_text=True)
    return cliente.post("/login", data={"csrf_token": csrf_da_pagina(pagina), "email": email, "senha": senha})


def test_login_com_a_senha_certa_e_logout(anonimo, admin):
    resposta = entrar(anonimo, SENHA_CONTA)
    assert resposta.status_code == 302
    pagina = anonimo.get("/")
    assert pagina.status_code == 200
    assert anonimo.get("/login").status_code == 302  # já autenticado vai para o início
    token = csrf_da_pagina(pagina.get_data(as_text=True))
    anonimo.post("/logout", data={"csrf_token": token})
    assert anonimo.get("/").status_code == 302


def test_logout_exige_csrf(cliente):
    cliente.post("/logout", data={})  # sem token
    assert cliente.get("/").status_code == 200


def test_login_com_a_senha_errada(anonimo, admin):
    resposta = entrar(anonimo, "errada")
    assert resposta.status_code == 401
    assert "E-mail ou senha incorretos." in resposta.get_data(as_text=True)
    assert anonimo.get("/").status_code == 302


def test_login_com_email_inexistente_tem_a_mesma_resposta(anonimo, admin):
    resposta = entrar(anonimo, SENHA_CONTA, email="ninguem@exemplo.com")
    assert resposta.status_code == 401
    assert "E-mail ou senha incorretos." in resposta.get_data(as_text=True)


def test_login_sem_csrf_e_recusado(anonimo, admin):
    anonimo.get("/login")
    anonimo.post("/login", data={"email": EMAIL_ADMIN, "senha": SENHA_CONTA})
    assert anonimo.get("/").status_code == 302


def test_login_com_senha_nao_ascii_nao_quebra(anonimo, admin):
    assert entrar(anonimo, "çãõ").status_code == 401


def test_login_gera_sessao_nova(anonimo, admin):
    with anonimo.session_transaction() as sessao:
        sessao["outro_dado"] = "x"
    entrar(anonimo, SENHA_CONTA)
    with anonimo.session_transaction() as sessao:
        assert "outro_dado" not in sessao
        assert sessao["conta_id"] == admin.id


def test_login_redireciona_so_para_caminho_interno(anonimo, admin):
    pagina = anonimo.get("/login").get_data(as_text=True)
    resposta = anonimo.post("/login?proximo=//malicioso.exemplo", data={
        "csrf_token": csrf_da_pagina(pagina), "email": EMAIL_ADMIN, "senha": SENHA_CONTA})
    assert resposta.headers["Location"] == "/"


def test_conta_desativada_perde_a_sessao(cliente, admin):
    with banco.abrir() as conn:
        contas.alterar(conn, admin.id, ativo=0)
    assert cliente.get("/").status_code == 302


def test_troca_de_senha_derruba_as_outras_sessoes(cliente, admin):
    with banco.abrir() as conn:
        contas.definir_senha(conn, admin.id, "Outra-senha-forte-9")
    assert cliente.get("/").status_code == 302


def test_bloqueia_depois_de_muitas_tentativas(anonimo, admin):
    for _ in range(config.LOGIN_MAX_FALHAS):
        assert entrar(anonimo, "errada").status_code == 401
    resposta = entrar(anonimo, SENHA_CONTA)  # nem a senha certa entra durante o bloqueio
    assert resposta.status_code == 429
    assert "Muitas tentativas" in resposta.get_data(as_text=True)
    assert anonimo.get("/").status_code == 302


def test_bloqueio_expira(anonimo, admin):
    modulo_app._falhas_login["127.0.0.1"] = (config.LOGIN_MAX_FALHAS, time.monotonic() - 1)
    assert entrar(anonimo, SENHA_CONTA).status_code == 302


def test_login_certo_zera_as_falhas(anonimo, admin):
    for _ in range(config.LOGIN_MAX_FALHAS - 1):
        entrar(anonimo, "errada")
    assert entrar(anonimo, SENHA_CONTA).status_code == 302
    assert "127.0.0.1" not in modulo_app._falhas_login


# --- Configuração inicial (primeiro administrador) ------------------------------
def instalar(cliente_teste, chave: str, **campos):
    pagina = cliente_teste.get("/instalacao").get_data(as_text=True)
    dados = {"csrf_token": csrf_da_pagina(pagina), "senha_instalacao": chave, "nome": "Admin",
             "email": EMAIL_ADMIN, "senha": SENHA_CONTA, "confirmacao": SENHA_CONTA}
    dados.update(campos)
    return cliente_teste.post("/instalacao", data=dados)


def test_sem_administrador_o_login_leva_a_instalacao(anonimo):
    resposta = anonimo.get("/login")
    assert resposta.status_code == 302 and resposta.headers["Location"].endswith("/instalacao")


def test_instalacao_cria_o_primeiro_admin_e_depois_se_fecha(anonimo):
    assert instalar(anonimo, "errada").status_code == 401
    assert contar("contas") == 0
    resposta = instalar(anonimo, SENHA_TESTE)
    assert resposta.status_code == 302
    with banco.abrir() as conn:
        assert contas.por_email(conn, EMAIL_ADMIN).papel == "admin"
    assert anonimo.get("/").status_code == 200  # já entra logado
    assert anonimo.get("/instalacao").status_code == 302  # não cria um segundo admin


def test_instalacao_recusa_senha_fraca(anonimo):
    resposta = instalar(anonimo, SENHA_TESTE, senha="123", confirmacao="123")
    assert resposta.status_code == 400
    assert contar("contas") == 0


def test_sem_admin_senha_vale_so_a_senha_temporaria(anonimo, monkeypatch, capsys):
    monkeypatch.setattr(config, "ADMIN_SENHA", None)
    assert instalar(anonimo, "").status_code == 401  # senha vazia nunca entra
    assert instalar(anonimo, "qualquer").status_code == 401
    modulo_app._anunciar_acesso()
    erro = capsys.readouterr().err
    assert modulo_app._SENHA_TEMPORARIA in erro and "PRIMEIRO ACESSO" in erro
    assert "terminal" in anonimo.get("/instalacao").get_data(as_text=True)  # a tela diz onde procurar
    assert instalar(anonimo, modulo_app._SENHA_TEMPORARIA).status_code == 302
    modulo_app._anunciar_acesso()  # com administrador, a senha de instalação some do terminal
    capturado = capsys.readouterr()
    assert modulo_app._SENHA_TEMPORARIA not in capturado.out + capturado.err
    assert "--redefinir-senha" in capturado.out


def test_com_admin_senha_a_senha_nao_aparece_no_terminal(monkeypatch, capsys):
    modulo_app._anunciar_acesso()
    capturado = capsys.readouterr()
    assert SENHA_TESTE not in capturado.out + capturado.err
    assert modulo_app._SENHA_TEMPORARIA not in capturado.out + capturado.err
    assert "ADMIN_SENHA" in capturado.out


# --- Consulta --------------------------------------------------------------
def test_consulta_mostra_tudo_o_que_foi_pedido(cliente, api_falsa, amostra, agora_fixo):
    api_falsa(RespostaFalsa(dados=amostra))
    texto = postar(cliente, "/consultar", cidade="Juiz de Fora,BR").get_data(as_text=True)
    assert "Juiz de Fora, MG, Brasil" in texto
    assert "23,0 °C" in texto  # condições atuais
    assert "Tempestades fortes possíveis" in texto  # descrição de hoje
    assert texto.count('class="condicoes"') == 15  # tabela de 15 dias
    assert "Chuvas Intensas" in texto  # alerta oficial
    assert "Risco de tempo severo" in texto  # alerta de regra
    assert re.search(r'href="/json/juiz_de_fora_br_\d{8}_\d{6}\.json"', texto)
    assert ATRIBUICAO in texto
    assert "mensagem sucesso" in texto


def test_consulta_mostra_atribuicao_junto_dos_dados(cliente, api_falsa, amostra, agora_fixo):
    api_falsa(RespostaFalsa(dados=amostra))
    texto = postar(cliente, "/consultar", cidade="Juiz de Fora,BR").get_data(as_text=True)
    fim_da_tabela = texto.index("</table>")
    assert ATRIBUICAO in texto[fim_da_tabela : fim_da_tabela + 300]


def test_segunda_consulta_usa_cache(cliente, api_falsa, amostra, agora_fixo):
    falso = api_falsa(RespostaFalsa(dados=amostra))
    postar(cliente, "/consultar", cidade="Juiz de Fora,BR")
    texto = postar(cliente, "/consultar", cidade="Juiz de Fora,BR").get_data(as_text=True)
    assert falso.call_count == 1
    assert "JSON salvo" in texto


def test_consulta_nao_envia_alertas(cliente, api_falsa, amostra, agora_fixo, capsys):
    criar_usuario(amostra, confirmado=True)
    api_falsa(RespostaFalsa(dados=amostra))
    postar(cliente, "/consultar", cidade="Juiz de Fora,BR")
    assert contar("alertas_enviados") == 0
    assert "MODO SIMULAÇÃO" not in capsys.readouterr().out


def test_consulta_com_valores_nulos_nao_quebra(cliente, api_falsa, agora_fixo):
    dados = {
        "resolvedAddress": "Lugar",
        "latitude": None,
        "longitude": None,
        "timezone": None,
        "currentConditions": None,
        "alerts": None,
        "days": [
            {
                "datetime": "2026-11-05", "tempmax": None, "tempmin": None, "temp": None,
                "feelslike": None, "humidity": None, "precip": None, "precipprob": None,
                "preciptype": None, "windspeed": None, "windgust": None, "uvindex": None,
                "severerisk": None, "conditions": None, "description": None, "icon": None,
                "sunrise": None, "sunset": None,
            }
        ],
    }
    api_falsa(RespostaFalsa(dados=dados))
    resposta = postar(cliente, "/consultar", cidade="Lugar")
    texto = resposta.get_data(as_text=True)
    assert resposta.status_code == 200
    assert "Lugar" in texto
    assert "—" in texto
    assert "None" not in texto
    assert "Nenhum alerta ativo." in texto


def test_consulta_sem_dias_nao_quebra(cliente, api_falsa, agora_fixo):
    api_falsa(RespostaFalsa(dados={"resolvedAddress": "Lugar"}))
    assert postar(cliente, "/consultar", cidade="Lugar").status_code == 200


def test_cidade_invalida_mostra_erro(cliente, api_falsa):
    api_falsa(RespostaFalsa(400, text=TEXTO_400))
    texto = postar(cliente, "/consultar", cidade="Atlantida").get_data(as_text=True)
    assert "mensagem erro" in texto
    assert "Cidade inválida" in texto
    assert 'value="Atlantida"' in texto  # mantém o que foi digitado


def test_limite_da_api_mostra_erro(cliente, api_falsa):
    api_falsa(*[RespostaFalsa(429) for _ in range(4)])
    texto = postar(cliente, "/consultar", cidade="Lima").get_data(as_text=True)
    assert "mensagem erro" in texto
    assert "429" in texto


def test_cidade_em_branco_nao_chama_a_api(cliente):
    texto = postar(cliente, "/consultar", cidade="  ").get_data(as_text=True)
    assert "mensagem erro" in texto


def test_conteudo_digitado_e_escapado(cliente, api_falsa):
    api_falsa(RespostaFalsa(400, text=TEXTO_400))
    texto = postar(cliente, "/consultar", cidade="<script>x</script>").get_data(as_text=True)
    assert "<script>x</script>" not in texto


# --- Download do JSON ------------------------------------------------------
def test_baixa_o_json_salvo(cliente, amostra):
    caminho = armazenamento.salvar_json(amostra, "Lima")
    resposta = cliente.get(f"/json/{caminho.name}")
    assert resposta.status_code == 200
    assert "attachment" in resposta.headers["Content-Disposition"]
    assert resposta.get_json()["resolvedAddress"] == amostra["resolvedAddress"]
    resposta.close()


@pytest.mark.parametrize(
    "alvo",
    [
        "/json/nao_existe.json",
        "/json/..%2F..%2Fconfig.py",
        "/json/..%2Fteste.json",
        "/json/..%5C..%5Capp.json",
        "/json/lista.txt",
    ],
)
def test_download_recusa_o_que_nao_e_json_da_pasta(cliente, alvo, amostra):
    armazenamento.salvar_json(amostra, "Lima")
    assert cliente.get(alvo).status_code == 404


# --- Cadastro --------------------------------------------------------------
def cadastrar_ana(cliente):
    return postar(
        cliente, "/usuarios", seguir=True,
        nome="Ana", email="ana@exemplo.com", cidade="Juiz de Fora,BR",
    ).get_data(as_text=True)


def test_cadastro_em_simulacao_pede_confirmacao(cliente, api_falsa, amostra, agora_fixo, capsys):
    api_falsa(RespostaFalsa(dados=amostra))
    texto = cadastrar_ana(cliente)
    assert "foi cadastrado(a) em Juiz de Fora, MG, Brasil" in texto
    assert "Modo simulação: o e-mail de confirmação" in texto
    assert "ana@exemplo.com" in texto
    assert "Usuários cadastrados (1)" in texto
    assert "Aguardando confirmação" in texto
    assert contar("alertas_enviados") == 0
    assert "/confirmar/" in capsys.readouterr().out


def test_cadastro_com_envio_real(cliente, api_falsa, amostra, agora_fixo, smtp_falso):
    api_falsa(RespostaFalsa(dados=amostra))
    texto = cadastrar_ana(cliente)
    assert "Enviamos o e-mail de confirmação" in texto
    assert smtp_falso.send_message.call_count == 1
    assert "Confirme" in smtp_falso.send_message.call_args.args[0]["Subject"]


def test_cadastro_com_falha_no_smtp_mantem_o_usuario(cliente, api_falsa, amostra, agora_fixo, smtp_falso):
    smtp_falso.send_message.side_effect = smtplib.SMTPException("fora do ar")
    api_falsa(RespostaFalsa(dados=amostra))
    texto = cadastrar_ana(cliente)
    assert "mensagem aviso" in texto
    assert "Reenviar" in texto
    assert "fora do ar" not in texto
    assert contar("usuarios") == 1


def test_cadastro_repetido_mostra_erro(cliente, api_falsa, amostra, agora_fixo):
    api_falsa(RespostaFalsa(dados=amostra))
    postar(cliente, "/usuarios", nome="Ana", email="ana@exemplo.com", cidade="Juiz de Fora,BR")
    texto = postar(
        cliente, "/usuarios", nome="Outra", email="ana@exemplo.com", cidade="Juiz de Fora,BR",
    ).get_data(as_text=True)
    assert "já está cadastrado" in texto
    assert contar("usuarios") == 1


def test_cadastro_com_email_invalido_mantem_os_valores(cliente):
    texto = postar(
        cliente, "/usuarios", nome="Ana", email="nao-e-email", cidade="Juiz de Fora,BR",
    ).get_data(as_text=True)
    assert "e-mail válido" in texto
    assert 'value="Ana"' in texto
    assert 'value="nao-e-email"' in texto


def test_cadastro_com_cidade_invalida(cliente, api_falsa):
    api_falsa(RespostaFalsa(400, text=TEXTO_400))
    texto = postar(
        cliente, "/usuarios", nome="Ana", email="ana@exemplo.com", cidade="Atlantida",
    ).get_data(as_text=True)
    assert "Cidade inválida" in texto
    assert contar("usuarios") == 0


def test_nome_do_usuario_e_escapado_na_lista(cliente, amostra):
    with banco.abrir() as conn:
        cidade = banco.obter_ou_criar_cidade(conn, amostra, "Juiz de Fora,BR")
        banco.adicionar_usuario(conn, "<script>x</script>", "ana@exemplo.com", cidade)
    assert "<script>x</script>" not in cliente.get("/admin/assinantes").get_data(as_text=True)


def test_lista_mostra_a_situacao_e_so_oferece_reenvio_a_pendente(cliente, amostra):
    usuario_id, _ = criar_usuario(amostra)
    pagina = cliente.get("/admin/assinantes").get_data(as_text=True)
    assert "Aguardando confirmação" in pagina
    assert f'action="/usuarios/{usuario_id}/reenviar"' in pagina
    with banco.abrir() as conn:
        banco.confirmar_usuario(conn, usuario_id)
    pagina = cliente.get("/admin/assinantes").get_data(as_text=True)
    assert "Confirmado" in pagina
    assert "Aguardando confirmação" not in pagina
    assert "/reenviar" not in pagina


def test_reenviar_confirmacao_pela_lista(cliente, amostra, capsys):
    usuario_id, token = criar_usuario(amostra)
    texto = postar(cliente, f"/usuarios/{usuario_id}/reenviar", seguir=True).get_data(as_text=True)
    assert "Modo simulação" in texto
    assert f"/confirmar/{token}" in capsys.readouterr().out


def test_reenviar_para_usuario_inexistente(cliente):
    texto = postar(cliente, "/usuarios/999/reenviar", seguir=True).get_data(as_text=True)
    assert "Não há confirmação pendente" in texto


# --- Remoção ---------------------------------------------------------------
def test_remover_usuario(cliente, amostra):
    usuario_id, _ = criar_usuario(amostra)
    pagina = cliente.get("/admin/assinantes").get_data(as_text=True)
    assert f'action="/usuarios/{usuario_id}/remover"' in pagina
    texto = postar(cliente, f"/usuarios/{usuario_id}/remover", seguir=True).get_data(as_text=True)
    assert "Assinante removido." in texto
    assert contar("usuarios") == 0


def test_remover_usuario_inexistente(cliente):
    texto = postar(cliente, "/usuarios/999/remover", seguir=True).get_data(as_text=True)
    assert "Assinante não encontrado." in texto


def test_remover_exige_post(cliente):
    assert cliente.get("/usuarios/1/remover").status_code == 405


# --- Links dos e-mails: abrem sem login ---------------------------------------
def test_abrir_o_link_de_confirmacao_nao_confirma(anonimo, amostra):
    """Filtros de e-mail abrem os links sozinhos: só o clique no botão confirma."""
    _, token = criar_usuario(amostra)
    resposta = anonimo.get(f"/confirmar/{token}")
    texto = resposta.get_data(as_text=True)
    assert resposta.status_code == 200
    assert "ana@exemplo.com" in texto
    assert '<button type="submit">Confirmar</button>' in texto
    with banco.abrir() as conn:
        assert banco.listar_usuarios(conn)[0]["confirmado_em"] is None


def test_clicar_em_confirmar_envia_os_alertas(anonimo, api_falsa, amostra, agora_fixo, capsys):
    _, token = criar_usuario(amostra)
    api_falsa(RespostaFalsa(dados=amostra))
    texto = anonimo.post(f"/confirmar/{token}").get_data(as_text=True)
    assert "Cadastro confirmado" in texto
    assert "6 alerta(s)" in texto
    assert contar("alertas_enviados") == 6
    assert "Chuvas Intensas" in capsys.readouterr().out


def test_confirmar_com_envio_real(anonimo, api_falsa, amostra, agora_fixo, smtp_falso):
    _, token = criar_usuario(amostra)
    api_falsa(RespostaFalsa(dados=amostra))
    texto = anonimo.post(f"/confirmar/{token}").get_data(as_text=True)
    assert "Enviamos um e-mail com 6 alerta(s)" in texto


def test_confirmar_sem_alertas_ativos(anonimo, api_falsa, agora_fixo):
    dados = {"resolvedAddress": "Lugar", "days": [{"datetime": "2026-11-05", "tempmax": 20}]}
    with banco.abrir() as conn:
        cidade = banco.obter_ou_criar_cidade(conn, dados, "Lugar")
        usuario_id = banco.adicionar_usuario(conn, "Ana", "ana@exemplo.com", cidade)
        token = banco.obter_usuario(conn, usuario_id)["token"]
    api_falsa(RespostaFalsa(dados=dados))
    assert "Não há alertas ativos" in anonimo.post(f"/confirmar/{token}").get_data(as_text=True)


def test_confirmar_com_a_api_fora_nao_expoe_o_erro(anonimo, api_falsa, amostra, agora_fixo):
    _, token = criar_usuario(amostra)
    api_falsa(*[RespostaFalsa(503) for _ in range(4)])
    texto = anonimo.post(f"/confirmar/{token}").get_data(as_text=True)
    assert "Cadastro confirmado" in texto
    assert "próxima atualização" in texto
    assert "503" not in texto


def test_confirmar_duas_vezes(anonimo, api_falsa, amostra, agora_fixo, capsys):
    _, token = criar_usuario(amostra)
    api_falsa(RespostaFalsa(dados=amostra))
    anonimo.post(f"/confirmar/{token}")
    capsys.readouterr()
    texto = anonimo.post(f"/confirmar/{token}").get_data(as_text=True)
    assert "já estava confirmado" in texto
    assert capsys.readouterr().out == ""


def test_abrir_o_link_de_descadastro_nao_remove(anonimo, amostra):
    _, token = criar_usuario(amostra, confirmado=True)
    resposta = anonimo.get(f"/descadastrar/{token}")
    assert resposta.status_code == 200
    assert "Cancelar o recebimento" in resposta.get_data(as_text=True)
    assert contar("usuarios") == 1


def test_clicar_em_descadastrar_remove(anonimo, amostra):
    _, token = criar_usuario(amostra, confirmado=True)
    texto = anonimo.post(f"/descadastrar/{token}").get_data(as_text=True)
    assert "Cadastro cancelado" in texto
    assert contar("usuarios") == 0


def test_descadastro_em_um_clique_do_servico_de_email(anonimo, amostra):
    """A RFC 8058 envia exatamente este POST, sem cookies nem token de sessão."""
    _, token = criar_usuario(amostra, confirmado=True)
    resposta = anonimo.post(f"/descadastrar/{token}", data={"List-Unsubscribe": "One-Click"})
    assert resposta.status_code == 200
    assert contar("usuarios") == 0


@pytest.mark.parametrize("rota", ["confirmar", "descadastrar"])
@pytest.mark.parametrize("metodo", ["get", "post"])
def test_token_invalido_mostra_pagina_de_erro(anonimo, amostra, rota, metodo):
    criar_usuario(amostra)
    resposta = getattr(anonimo, metodo)(f"/{rota}/token-inexistente")
    assert resposta.status_code == 404
    assert "Link inválido" in resposta.get_data(as_text=True)
    assert contar("usuarios") == 1


def test_paginas_dos_links_nao_expoem_o_painel(anonimo, amostra):
    _, token = criar_usuario(amostra)
    texto = anonimo.get(f"/confirmar/{token}").get_data(as_text=True)
    assert "Usuários cadastrados" not in texto
    assert 'action="/usuarios"' not in texto


# --- CSRF ------------------------------------------------------------------
@pytest.mark.parametrize(
    ("url", "campos"),
    [
        ("/consultar", {"cidade": "Lima"}),
        ("/usuarios", {"nome": "A", "email": "a@exemplo.com", "cidade": "Lima"}),
        ("/usuarios/1/remover", {}),
        ("/usuarios/1/reenviar", {}),
    ],
)
@pytest.mark.parametrize("token", [None, "errado", "não-ascii-çã"])
def test_post_sem_token_valido_e_recusado(cliente, url, campos, token, amostra, capsys):
    criar_usuario(amostra)
    dados = dict(campos)
    if token:
        dados["csrf_token"] = token
    resposta = cliente.post(url, data=dados, follow_redirects=True)  # sem_rede falharia
    assert "Sua sessão expirou" in resposta.get_data(as_text=True)
    assert contar("usuarios") == 1
    assert "MODO SIMULAÇÃO" not in capsys.readouterr().out


def test_fluxo_completo_de_login_e_consulta_com_tokens_reais(anonimo, admin, api_falsa, amostra, agora_fixo):
    api_falsa(RespostaFalsa(dados=amostra))
    entrar(anonimo, SENHA_CONTA)
    token = csrf_da_pagina(anonimo.get("/").get_data(as_text=True))
    resposta = anonimo.post("/consultar", data={"csrf_token": token, "cidade": "Juiz de Fora,BR"})
    assert "Sua sessão expirou" not in resposta.get_data(as_text=True)
    assert list(config.DIR_JSON.glob("*.json"))


# --- Sessão com prazo --------------------------------------------------------
def definir_sessao(cliente_teste, **valores):
    with cliente_teste.session_transaction() as sessao:
        sessao.update(valores)


@pytest.mark.parametrize(
    "deslocamentos",
    [
        {"visto_em": -(config.SESSAO_INATIVIDADE_MIN * 60 + 5), "login_em": -60},
        {"visto_em": -10, "login_em": -(config.SESSAO_MAXIMA_HORAS * 3600 + 5)},
    ],
)
def test_sessao_expira_por_inatividade_ou_duracao(anonimo, admin, deslocamentos):
    agora = time.time()
    definir_sessao(
        anonimo, conta_id=admin.id, gen=admin.sessao_geracao, csrf=TOKEN,
        **{chave: agora + valor for chave, valor in deslocamentos.items()},
    )
    resposta = anonimo.get("/")
    assert resposta.status_code == 302 and resposta.headers["Location"].endswith("/login")
    texto = anonimo.get("/login").get_data(as_text=True)
    assert "Sua sessão expirou" in texto


def test_sessao_antiga_sem_prazos_pede_login(anonimo, admin):
    definir_sessao(anonimo, autenticado=True, csrf=TOKEN)  # formato da versão 1
    assert anonimo.get("/").status_code == 302
    definir_sessao(anonimo, conta_id=admin.id, gen=admin.sessao_geracao, csrf=TOKEN)
    assert anonimo.get("/").status_code == 302


def test_uso_renova_a_inatividade(cliente):
    definir_sessao(cliente, visto_em=time.time() - 120)
    assert cliente.get("/").status_code == 200
    with cliente.session_transaction() as sessao:
        assert time.time() - sessao["visto_em"] < 5


def test_login_grava_os_prazos_e_cookie_persistente(anonimo, admin):
    resposta = entrar(anonimo, SENHA_CONTA)
    assert resposta.status_code == 302
    with anonimo.session_transaction() as sessao:
        assert sessao["login_em"] == sessao["visto_em"]
    assert "Expires=" in resposta.headers["Set-Cookie"]


# --- Cabeçalho CSP -----------------------------------------------------------
def test_csp_bloqueia_scripts_externos_e_embutidos(cliente):
    politica = cliente.get("/").headers["Content-Security-Policy"]
    assert "script-src 'self'" in politica
    assert "frame-ancestors 'none'" in politica
    assert "unsafe-inline" not in politica.split("script-src")[1].split(";")[0]


def test_script_estatico_e_publico(anonimo):
    resposta = anonimo.get("/static/app.js")
    assert resposta.status_code == 200
    assert "data-confirmar" in resposta.get_data(as_text=True)


# --- Saúde -------------------------------------------------------------------
def test_saude_sem_login_mostra_so_o_estado_geral(anonimo):
    resposta = anonimo.get("/saude")
    assert resposta.status_code == 200
    assert set(resposta.get_json()) == {"aplicacao", "versao", "status", "verificado_em"}


def test_saude_com_login_mostra_o_relatorio(cliente):
    corpo = cliente.get("/saude").get_json()
    assert {"banco", "api", "execucoes", "problemas"} <= corpo.keys()


def test_saude_com_banco_inacessivel_devolve_503(anonimo, monkeypatch, tmp_path):
    pasta = tmp_path / "pasta"
    pasta.mkdir()
    monkeypatch.setattr(config, "CAMINHO_BANCO", pasta)
    resposta = anonimo.get("/saude")
    assert resposta.status_code == 503
    assert resposta.get_json()["status"] == "erro"


def test_painel_de_saude_exige_login_e_mostra_o_estado(anonimo, cliente):
    texto = cliente.get("/sistema").get_data(as_text=True)
    assert "Saúde do sistema" in texto and "Requer atenção" in texto
    cliente.post("/logout", data={"csrf_token": TOKEN})
    assert anonimo.get("/sistema").status_code == 302


# --- Atualidade dos dados na consulta -----------------------------------------
def test_consulta_mostra_quando_os_dados_foram_coletados(cliente, api_falsa, amostra, agora_fixo):
    api_falsa(RespostaFalsa(dados=amostra))
    texto = postar(cliente, "/consultar", cidade="Juiz de Fora,BR").get_data(as_text=True)
    assert "Dados coletados em" in texto and "agora há pouco" in texto
    assert "podem não refletir a previsão atual" not in texto


def test_consulta_avisa_dados_desatualizados(cliente, amostra, agora_fixo, monkeypatch):
    from datetime import datetime, timedelta

    monkeypatch.setattr(config, "DADOS_DESATUALIZADOS_HORAS", 0)
    config.DIR_JSON.mkdir(parents=True, exist_ok=True)
    carimbo = (datetime.now() - timedelta(minutes=30)).strftime("%Y%m%d_%H%M%S")
    (config.DIR_JSON / f"juiz_de_fora_br_{carimbo}.json").write_text(
        json.dumps(amostra), encoding="utf-8"
    )
    texto = postar(cliente, "/consultar", cidade="Juiz de Fora,BR").get_data(as_text=True)
    assert "há 30 min" in texto or "há 29 min" in texto
    assert "podem não refletir a previsão atual" in texto


def test_consulta_sem_o_dia_de_hoje_nao_mostra_outro_dia_como_hoje(cliente, api_falsa, amostra, monkeypatch):
    from datetime import datetime

    import alertas

    monkeypatch.setattr(alertas, "agora_local", lambda dados: datetime(2027, 1, 10, 12, 0))
    api_falsa(RespostaFalsa(dados=amostra))
    texto = postar(cliente, "/consultar", cidade="Juiz de Fora,BR").get_data(as_text=True)
    assert "A previsão de hoje não está nestes dados" in texto


def test_consulta_rotula_aviso_oficial_e_alerta_calculado(cliente, api_falsa, amostra, agora_fixo):
    api_falsa(RespostaFalsa(dados=amostra))
    texto = postar(cliente, "/consultar", cidade="Juiz de Fora,BR").get_data(as_text=True)
    assert "Aviso oficial · origem: avisos.inmet.gov.br" in texto
    assert "Alerta calculado pelo sistema · não é aviso oficial" in texto
    assert "não substitui os órgãos oficiais" in texto


def test_login_e_falhas_vao_para_o_log_sem_a_senha(anonimo, admin, caplog):
    import logging

    caplog.set_level(logging.INFO, logger="climaops")
    entrar(anonimo, "senha-errada-123")
    entrar(anonimo, SENHA_CONTA)
    assert "Login recusado" in caplog.text and "Login realizado" in caplog.text
    assert "senha-errada-123" not in caplog.text and SENHA_CONTA not in caplog.text
    with banco.abrir() as conn:
        acoes = [r[0] for r in conn.execute("SELECT acao FROM logs_auditoria ORDER BY id")]
    assert acoes == ["login_falhou", "login"]
