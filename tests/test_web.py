"""Telas do ClimaOps: permissões, isolamento entre contas, conta do usuário e relatórios."""

from __future__ import annotations

import json
import re
import time
from datetime import date, timedelta

import pytest

import banco
import contas
import eventos
from app import app
from conftest import SENHA_CONTA
from web_apoio import MENU

TOKEN = "token-de-teste"


@pytest.fixture
def navegador():
    app.config["TESTING"] = True
    with app.test_client() as cliente:
        yield cliente


def nova_conta(conn, email: str, papel: str, nome: str = "Pessoa", senha: str | None = SENHA_CONTA):
    conta = contas.obter(conn, contas.criar(conn, nome, email, papel, senha))
    conn.commit()
    return conta


def entrar_como(cliente, conta) -> None:
    with cliente.session_transaction() as sessao:
        sessao.clear()
        sessao.update(csrf=TOKEN, conta_id=conta.id, gen=conta.sessao_geracao,
                      login_em=time.time(), visto_em=time.time())


def postar(cliente, endereco: str, seguir: bool = False, **campos):
    return cliente.post(endereco, data={"csrf_token": TOKEN, **campos}, follow_redirects=seguir)


@pytest.fixture
def pessoas(conn):
    """Um administrador, uma gestora e dois usuários comuns."""
    return {
        "admin": nova_conta(conn, "admin@exemplo.com", "admin", "Admin"),
        "gestor": nova_conta(conn, "gestora@exemplo.com", "gestor", "Gestora"),
        "ana": nova_conta(conn, "ana@exemplo.com", "usuario", "Ana"),
        "bia": nova_conta(conn, "bia@exemplo.com", "usuario", "Bia"),
    }


def evento_futuro(conn, conta, localidade_id: int, dias: int = 5, **extra) -> int:
    dia = (date.today() + timedelta(days=dias)).isoformat()
    dados = {"nome": "Feira", "categoria": "escolar", "ambiente": "externo", "localidade_id": str(localidade_id),
             "data_inicio": dia, "hora_inicio": "14:00", "data_fim": dia, "hora_fim": "18:00",
             "nivel_minimo": "moderado", **extra}
    evento_id, _ = eventos.criar(conn, conta, eventos.validar(dados))
    conn.commit()
    return evento_id


# --- Navegação --------------------------------------------------------------------------
def test_todo_item_do_menu_abre_para_o_admin(navegador, pessoas):
    entrar_como(navegador, pessoas["admin"])
    for endpoint, rotulo, _icone, _perm in MENU:
        with app.test_request_context():
            from flask import url_for

            url = url_for(endpoint)
        resposta = navegador.get(url)
        assert resposta.status_code == 200, (endpoint, resposta.status_code)
        assert "não substitui" in resposta.get_data(as_text=True)


def test_telas_com_dados_reais_renderizam(navegador, pessoas, conn, localidade_de):
    admin = pessoas["admin"]
    loc = localidade_de(admin)
    evento_id = evento_futuro(conn, admin, loc)
    conn.execute("UPDATE eventos SET risco_nivel = 'alto', risco_detalhes = ? WHERE id = ?",
                 (json.dumps({"hora_pico": "2026-12-23T15:00:00"}), evento_id))
    conn.commit()
    entrar_como(navegador, admin)
    urls = ["/", "/previsao", "/previsao?aba=3", "/previsao?aba=7", "/previsao?aba=15",
            f"/localidades/{loc}", f"/localidades/{loc}/editar", f"/localidades/comparar?ids={loc}",
            "/localidades/mapa", f"/eventos/{evento_id}", f"/eventos/{evento_id}/editar", "/eventos/novo",
            "/riscos", "/riscos?nivel=alto", "/avisos", "/historico", "/relatorios", "/admin",
            "/admin/contas", "/admin/regras", "/admin/recomendacoes", "/admin/notificacoes",
            "/admin/auditoria", "/admin/configuracoes", "/sistema", "/conta", "/preferencias"]
    for url in urls:
        resposta = navegador.get(url)
        assert resposta.status_code == 200, (url, resposta.status_code)
        texto = resposta.get_data(as_text=True)
        assert "None" not in re.sub(r"<script.*?</script>", "", texto, flags=re.S), url
    riscos = navegador.get("/riscos").get_data(as_text=True)
    assert "Feira" in riscos and "Alto" in riscos
    assert "não é aviso oficial" in riscos or "classificação interna" in riscos.lower()


def test_menu_esconde_o_que_a_conta_nao_pode_usar(navegador, pessoas):
    entrar_como(navegador, pessoas["ana"])
    texto = navegador.get("/").get_data(as_text=True)
    assert 'href="/admin"' not in texto
    assert 'href="/relatorios"' not in texto
    assert 'href="/eventos"' in texto


# --- Permissões ---------------------------------------------------------------------------
@pytest.mark.parametrize("url", ["/admin", "/admin/contas", "/admin/assinantes", "/admin/regras",
                                 "/admin/auditoria", "/admin/configuracoes", "/admin/notificacoes",
                                 "/json/qualquer.json", "/relatorios", "/relatorios/riscos.csv"])
def test_usuario_comum_nao_entra_na_administracao(navegador, pessoas, url):
    entrar_como(navegador, pessoas["ana"])
    assert navegador.get(url).status_code == 403


@pytest.mark.parametrize(("url", "esperado"), [("/relatorios", 200), ("/historico", 200),
                                               ("/admin/contas", 403), ("/admin/regras", 403)])
def test_gestor_ve_relatorios_mas_nao_administra(navegador, pessoas, url, esperado):
    entrar_como(navegador, pessoas["gestor"])
    assert navegador.get(url).status_code == esperado


def test_usuario_nao_cria_conta_nem_muda_papel(navegador, pessoas):
    entrar_como(navegador, pessoas["ana"])
    assert postar(navegador, "/admin/contas", nome="X", email="x@exemplo.com", papel="admin").status_code == 403
    alvo = pessoas["ana"].id
    assert postar(navegador, f"/admin/contas/{alvo}", acao="papel", papel="admin").status_code == 403
    with banco.abrir() as conn:
        assert contas.obter(conn, alvo).papel == "usuario"


# --- Isolamento entre contas ----------------------------------------------------------------
def test_uma_conta_nao_ve_localidade_nem_evento_de_outra(navegador, pessoas, conn, localidade_de):
    loc = localidade_de(pessoas["ana"], "Sítio da Ana")
    evento_id = evento_futuro(conn, pessoas["ana"], loc, nome="Festa da Ana")
    entrar_como(navegador, pessoas["bia"])
    assert "Sítio da Ana" not in navegador.get("/localidades").get_data(as_text=True)
    assert "Festa da Ana" not in navegador.get("/eventos").get_data(as_text=True)
    assert "Festa da Ana" not in navegador.get("/riscos").get_data(as_text=True)
    for url in (f"/localidades/{loc}", f"/localidades/{loc}/editar", f"/eventos/{evento_id}",
                f"/eventos/{evento_id}/editar", f"/localidades/comparar?ids={loc}"):
        resposta = navegador.get(url)
        assert resposta.status_code == 404 or "Sítio da Ana" not in resposta.get_data(as_text=True), url
    for url in (f"/localidades/{loc}/excluir", f"/eventos/{evento_id}/excluir",
                f"/localidades/{loc}/alternar/ativa"):
        assert postar(navegador, url).status_code == 404, url
    # Nem usando a localidade da outra conta num evento próprio.
    dia = (date.today() + timedelta(days=3)).isoformat()
    resposta = postar(navegador, "/eventos/novo", nome="Intruso", categoria="escolar", ambiente="externo",
                      localidade_id=str(loc), data_inicio=dia, hora_inicio="10:00", hora_fim="11:00")
    assert resposta.status_code == 400
    assert conn.execute("SELECT COUNT(*) FROM eventos WHERE nome = 'Intruso'").fetchone()[0] == 0


def test_admin_ve_tudo_e_gestor_so_com_acesso_concedido(navegador, pessoas, conn, localidade_de):
    loc = localidade_de(pessoas["ana"], "Sítio da Ana")
    conn.commit()
    entrar_como(navegador, pessoas["admin"])
    assert navegador.get(f"/localidades/{loc}").status_code == 200
    entrar_como(navegador, pessoas["gestor"])
    assert navegador.get(f"/localidades/{loc}").status_code == 404
    entrar_como(navegador, pessoas["ana"])
    postar(navegador, f"/localidades/{loc}/acessos", conta_id=str(pessoas["gestor"].id))
    entrar_como(navegador, pessoas["gestor"])
    assert navegador.get(f"/localidades/{loc}").status_code == 200


# --- CSRF nas telas novas --------------------------------------------------------------------
@pytest.mark.parametrize("url", ["/preferencias", "/preferencias/webhooks", "/conta", "/conta/excluir",
                                 "/notificacoes/lidas", "/admin/contas", "/admin/regras", "/admin/configuracoes"])
def test_post_sem_csrf_nao_altera_nada(navegador, pessoas, url):
    entrar_como(navegador, pessoas["admin"])
    antes = _contar("logs_auditoria"), _contar("contas"), _contar("webhooks")
    resposta = navegador.post(url, data={"nome": "X", "email": "x@exemplo.com", "senha": SENHA_CONTA,
                                         "url": "https://exemplo.com/gancho"})
    assert resposta.status_code == 302
    assert (_contar("logs_auditoria"), _contar("contas"), _contar("webhooks")) == antes


def _contar(tabela: str) -> int:
    with banco.abrir() as conn:
        return conn.execute(f"SELECT COUNT(*) FROM {tabela}").fetchone()[0]


# --- Convite, recuperação e conta ---------------------------------------------------------------
def test_convite_do_admin_ate_o_primeiro_login(navegador, pessoas, capsys):
    entrar_como(navegador, pessoas["admin"])
    resposta = postar(navegador, "/admin/contas", seguir=True, nome="Carla", email="carla@exemplo.com",
                      papel="gestor", perfil_uso="escola")
    assert "Conta de Carla criada" in resposta.get_data(as_text=True)
    saida = capsys.readouterr().out
    token = re.search(r"/convite/([\w-]+)", saida).group(1)
    navegador.post("/logout", data={"csrf_token": TOKEN})
    pagina = navegador.get(f"/convite/{token}")
    assert pagina.status_code == 200
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', pagina.get_data(as_text=True)).group(1)
    navegador.post(f"/convite/{token}", data={"csrf_token": csrf, "senha": "Nova-senha-forte-1",
                                              "confirmacao": "Nova-senha-forte-1"})
    assert navegador.get(f"/convite/{token}").status_code == 404  # o link vale uma vez
    pagina = navegador.get("/login").get_data(as_text=True)
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', pagina).group(1)
    resposta = navegador.post("/login", data={"csrf_token": csrf, "email": "carla@exemplo.com",
                                              "senha": "Nova-senha-forte-1"})
    assert resposta.status_code == 302
    with banco.abrir() as conn:
        assert contas.por_email(conn, "carla@exemplo.com").papel == "gestor"


def _pedir_recuperacao(cliente, email: str):
    pagina = cliente.get("/recuperar").get_data(as_text=True)
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', pagina).group(1)
    return cliente.post("/recuperar", data={"csrf_token": csrf, "email": email}, follow_redirects=True)


def test_recuperacao_nao_revela_quem_tem_conta(navegador, pessoas, capsys):
    existe = _pedir_recuperacao(navegador, "ana@exemplo.com").get_data(as_text=True)
    assert "/redefinir/" in capsys.readouterr().out  # modo simulação: o e-mail vai para o terminal
    nao_existe = _pedir_recuperacao(navegador, "ninguem@exemplo.com").get_data(as_text=True)
    assert "/redefinir/" not in capsys.readouterr().out
    mensagem = "Se houver uma conta ativa com este e-mail"
    assert mensagem in existe and mensagem in nao_existe


def test_redefinir_senha_pelo_link(navegador, pessoas, capsys):
    _pedir_recuperacao(navegador, "ana@exemplo.com")
    token = re.search(r"/redefinir/([\w-]+)", capsys.readouterr().out).group(1)
    pagina = navegador.get(f"/redefinir/{token}").get_data(as_text=True)
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', pagina).group(1)
    curta = navegador.post(f"/redefinir/{token}", data={"csrf_token": csrf, "senha": "curta", "confirmacao": "curta"})
    assert curta.status_code == 400
    navegador.post(f"/redefinir/{token}", data={"csrf_token": csrf, "senha": "Senha-nova-456",
                                                "confirmacao": "Senha-nova-456"})
    with banco.abrir() as conn:
        assert contas.autenticar(conn, "ana@exemplo.com", "Senha-nova-456").id == pessoas["ana"].id


def test_exportacao_lgpd_traz_so_os_proprios_dados(navegador, pessoas, conn, localidade_de):
    localidade_de(pessoas["ana"], "Sítio da Ana")
    localidade_de(pessoas["bia"], "Casa da Bia")
    conn.commit()
    entrar_como(navegador, pessoas["ana"])
    resposta = navegador.get("/conta/meus-dados.json")
    assert "attachment" in resposta.headers["Content-Disposition"]
    corpo = resposta.get_json()
    assert corpo["conta"][0]["email"] == "ana@exemplo.com"
    assert [l["nome"] for l in corpo["localidades"]] == ["Sítio da Ana"]
    texto = resposta.get_data(as_text=True)
    assert "senha_hash" not in texto and "Casa da Bia" not in texto and "token" not in texto


def test_excluir_a_propria_conta_exige_senha(navegador, pessoas, conn, localidade_de):
    localidade_de(pessoas["ana"], "Sítio da Ana")
    conn.commit()
    entrar_como(navegador, pessoas["ana"])
    postar(navegador, "/conta/excluir", senha="errada")
    assert _contar("contas") == 4
    postar(navegador, "/conta/excluir", senha=SENHA_CONTA)
    with banco.abrir() as conn:
        assert contas.por_email(conn, "ana@exemplo.com") is None
        assert conn.execute("SELECT COUNT(*) FROM localidades_monitoradas").fetchone()[0] == 0
    assert navegador.get("/").status_code == 302


def test_ultimo_admin_nao_se_exclui_nem_se_rebaixa(navegador, pessoas):
    admin = pessoas["admin"]
    entrar_como(navegador, admin)
    postar(navegador, "/conta/excluir", senha=SENHA_CONTA)
    postar(navegador, f"/admin/contas/{admin.id}", acao="papel", papel="usuario")
    with banco.abrir() as conn:
        assert contas.obter(conn, admin.id).papel == "admin"


def test_trocar_a_senha_mantem_esta_sessao(navegador, pessoas):
    entrar_como(navegador, pessoas["ana"])
    resposta = postar(navegador, "/conta", seguir=True, acao="senha", atual=SENHA_CONTA,
                      senha="Outra-senha-789", confirmacao="Outra-senha-789")
    assert resposta.status_code == 200
    assert navegador.get("/").status_code == 200


# --- Preferências e webhooks -------------------------------------------------------------------
def test_preferencias_salvas_e_consentimento_de_email(navegador, pessoas):
    entrar_como(navegador, pessoas["ana"])
    postar(navegador, "/preferencias", nivel_minimo="critico", canais="app", silencio_inicio="22:00",
           silencio_fim="07:00")
    with banco.abrir() as conn:
        import preferencias

        prefs = preferencias.efetivas(conn, contas.obter(conn, pessoas["ana"].id))
    assert prefs["nivel_minimo"] == "critico"
    assert "app" in prefs["canais"]


def test_webhook_so_https_e_segredo_mostrado_uma_vez(navegador, pessoas):
    entrar_como(navegador, pessoas["ana"])
    postar(navegador, "/preferencias/webhooks", nome="Meu", url="http://exemplo.com/gancho")
    assert _contar("webhooks") == 0
    postar(navegador, "/preferencias/webhooks", nome="Meu", url="https://exemplo.com/gancho")
    assert _contar("webhooks") == 1
    with banco.abrir() as conn:
        segredo = conn.execute("SELECT segredo FROM webhooks").fetchone()[0]
    assert segredo in navegador.get("/preferencias").get_data(as_text=True)
    assert segredo not in navegador.get("/preferencias").get_data(as_text=True)


# --- Relatórios ---------------------------------------------------------------------------------
def test_relatorio_de_riscos_em_csv_e_pdf(navegador, pessoas, conn, localidade_de):
    loc = localidade_de(pessoas["admin"])
    evento_futuro(conn, pessoas["admin"], loc, nome="=HYPERLINK(\"x\")")
    entrar_como(navegador, pessoas["admin"])
    ate = (date.today() + timedelta(days=10)).isoformat()
    csv = navegador.get(f"/relatorios/riscos.csv?desde={date.today()}&ate={ate}")
    assert csv.status_code == 200
    bruto = csv.get_data()
    assert bruto.startswith(b"\xef\xbb\xbf")  # BOM: o Excel abre os acentos certos
    texto = bruto.decode("utf-8-sig")
    assert "'=HYPERLINK" in texto  # fórmula neutralizada
    assert "Visual Crossing" in texto
    pdf = navegador.get(f"/relatorios/riscos.pdf?desde={date.today()}&ate={ate}")
    assert pdf.get_data().startswith(b"%PDF")
    assert pdf.headers["Content-Type"] == "application/pdf"
    with banco.abrir() as c:
        assert c.execute("SELECT COUNT(*) FROM logs_auditoria WHERE acao = 'relatorio'").fetchone()[0] == 2


def test_relatorio_inexistente(navegador, pessoas):
    entrar_como(navegador, pessoas["admin"])
    assert navegador.get("/relatorios/senhas.csv").status_code == 404
    assert navegador.get("/relatorios/riscos.xls").status_code == 404


# --- Administração --------------------------------------------------------------------------------
def test_regra_com_limites_fora_de_ordem_e_recusada(navegador, pessoas):
    entrar_como(navegador, pessoas["admin"])
    with banco.abrir() as conn:
        regra = conn.execute("SELECT * FROM regras_risco WHERE fator = 'vento' AND categoria = ''").fetchone()
    resposta = postar(navegador, "/admin/regras", seguir=True, id=str(regra["id"]), fator="vento",
                      moderado="60", alto="40", critico="80", ativa="1")
    assert "precisam piorar" in resposta.get_data(as_text=True)
    postar(navegador, "/admin/regras", id=str(regra["id"]), fator="vento", moderado="30", alto="50",
           critico="70", ativa="1")
    with banco.abrir() as conn:
        nova = conn.execute("SELECT * FROM regras_risco WHERE id = ?", (regra["id"],)).fetchone()
        assert (nova["moderado"], nova["alto"], nova["critico"]) == (30, 50, 70)
        assert conn.execute("SELECT COUNT(*) FROM logs_auditoria WHERE acao = 'regra_alterada'").fetchone()[0] == 1


def test_regra_geral_nao_pode_ser_excluida(navegador, pessoas):
    entrar_como(navegador, pessoas["admin"])
    with banco.abrir() as conn:
        regra = conn.execute("SELECT id FROM regras_risco WHERE fator = 'vento' AND categoria = ''").fetchone()
        antes = conn.execute("SELECT COUNT(*) FROM regras_risco").fetchone()[0]
    postar(navegador, "/admin/regras", id=str(regra["id"]), acao="excluir", fator="vento")
    assert _contar("regras_risco") == antes


def test_desativar_conta_derruba_a_sessao_dela(navegador, pessoas):
    entrar_como(navegador, pessoas["admin"])
    postar(navegador, f"/admin/contas/{pessoas['ana'].id}", acao="ativar")
    entrar_como(navegador, pessoas["ana"])
    assert navegador.get("/").status_code == 302


def test_configuracoes_gerais(navegador, pessoas):
    entrar_como(navegador, pessoas["admin"])
    postar(navegador, "/admin/configuracoes", instituicao_nome="Escola Municipal",
           notificacoes_max_tentativas="3", boletim_horario_padrao="06:30")
    with banco.abrir() as conn:
        import preferencias

        assert preferencias.configuracao(conn, "instituicao_nome") == "Escola Municipal"
        assert preferencias.configuracao(conn, "boletim_horario_padrao") == "06:30"
