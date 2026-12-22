"""Observações, métricas de precisão, relatórios, boletim, retenção e comandos novos."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import banco
import boletim
import main
import notificacoes
import precisao
import preferencias
import relatorios
import retencao
from conftest import AGORA_HORAS, RespostaFalsa

HOJE = date(2026, 12, 12)


def previsao(data_alvo: str, tempmax: float, tempmin: float, precip: float, precipprob: float) -> dict:
    return {"datetime": data_alvo, "tempmax": tempmax, "tempmin": tempmin, "precip": precip,
            "precipprob": precipprob, "source": "fcst"}


@pytest.fixture
def com_historico(conn, cidade_id):
    """Duas emissões: a de 10/12 (para 10 e 11/12) e a de 11/12 (para 11/12)."""
    banco.registrar_historico(conn, cidade_id, [previsao("2026-12-10", 30, 18, 0, 20),
                                                previsao("2026-12-11", 28, 17, 5, 80)], "2026-12-10T06:00:00")
    banco.registrar_historico(conn, cidade_id, [previsao("2026-12-11", 27, 17, 4, 90)], "2026-12-11T06:00:00")
    return cidade_id


OBSERVADOS = [
    {"datetime": "2026-12-10", "source": "obs", "tempmax": 31, "tempmin": 17, "precip": 0},
    {"datetime": "2026-12-11", "source": "comb", "tempmax": 26, "tempmin": 18, "precip": 3},
    {"datetime": "2026-12-12", "source": "obs", "tempmax": 25, "tempmin": 15, "precip": 0},  # hoje: incompleto
    {"datetime": "2026-12-13", "source": "fcst", "tempmax": 29, "tempmin": 19, "precip": 0},  # previsão
]


# --- Observações ----------------------------------------------------------------------------
def test_so_dias_encerrados_e_observados_viram_observacao(conn, cidade_id):
    assert banco.registrar_observacoes(conn, cidade_id, OBSERVADOS, "agora", hoje=HOJE) == 2
    datas = [r[0] for r in conn.execute("SELECT data FROM observacoes_meteorologicas ORDER BY data")]
    assert datas == ["2026-12-10", "2026-12-11"]
    # Rodar de novo atualiza em vez de duplicar.
    banco.registrar_observacoes(conn, cidade_id, OBSERVADOS, "depois", hoje=HOJE)
    assert conn.execute("SELECT COUNT(*) FROM observacoes_meteorologicas").fetchone()[0] == 2


def test_previsao_nunca_e_usada_como_observacao(conn, com_historico):
    """Sem observação, não há métrica, mesmo havendo previsões mais novas do mesmo dia."""
    dados = precisao.metricas(conn, com_historico, "2026-12-01", "2026-12-31")
    assert dados["pares"] == 0
    assert dados["geral"]["tempmax"]["mae"] is None
    banco.registrar_observacoes(conn, com_historico, [OBSERVADOS[3] | {"datetime": "2026-12-10"}], "x", hoje=HOJE)
    assert precisao.metricas(conn, com_historico, "2026-12-01", "2026-12-31")["pares"] == 0


def test_metricas_por_antecedencia(conn, com_historico):
    banco.registrar_observacoes(conn, com_historico, OBSERVADOS, "agora", hoje=HOJE)
    dados = precisao.metricas(conn, com_historico, "2026-12-01", "2026-12-31")
    # Pares: 10/12 com 0 dia (30 × 31), 11/12 com 1 dia (28 × 26) e 11/12 com 0 dia (27 × 26).
    assert dados["pares"] == 3 and dados["dias_observados"] == 2
    geral = dados["geral"]["tempmax"]
    assert geral["n"] == 3
    assert geral["mae"] == pytest.approx(4 / 3)
    assert geral["vies"] == pytest.approx(2 / 3)
    mesmo_dia, vespera = dados["por_antecedencia"]
    assert (mesmo_dia["antecedencia"], vespera["antecedencia"]) == (0, 1)
    assert mesmo_dia["tempmax"]["mae"] == pytest.approx(1.0) and mesmo_dia["tempmax"]["vies"] == pytest.approx(0.0)
    # Brier: chuva observada é precip >= 1 mm. 20% sem chuva e 90% com chuva no mesmo dia.
    assert mesmo_dia["chuva"]["brier"] == pytest.approx(((0.2 - 0) ** 2 + (0.9 - 1) ** 2) / 2)
    assert vespera["chuva"]["brier"] == pytest.approx((0.8 - 1) ** 2)


def test_vale_a_ultima_emissao_de_cada_antecedencia(conn, com_historico):
    banco.registrar_historico(conn, com_historico, [previsao("2026-12-10", 31, 17, 0, 10)], "2026-12-10T18:00:00")
    banco.registrar_observacoes(conn, com_historico, OBSERVADOS, "agora", hoje=HOJE)
    mesmo_dia = precisao.metricas(conn, com_historico, "2026-12-10", "2026-12-10")["por_antecedencia"][0]
    assert mesmo_dia["tempmax"]["n"] == 1 and mesmo_dia["tempmax"]["mae"] == 0


def test_dias_sem_observacao(conn, com_historico):
    cidade = banco.obter_cidade(conn, com_historico)
    assert precisao.dias_sem_observacao(conn, cidade, hoje=HOJE) == [date(2026, 12, 10), date(2026, 12, 11)]
    banco.registrar_observacoes(conn, com_historico, OBSERVADOS, "agora", hoje=HOJE)
    assert precisao.dias_sem_observacao(conn, cidade, hoje=HOJE) == []


# --- Relatórios -------------------------------------------------------------------------------
@pytest.mark.parametrize("perigoso", ["=1+1", "+cmd", "-2", "@SOMA(A1)", "\tx"])
def test_csv_neutraliza_formulas(perigoso):
    texto = relatorios.csv_bytes(["Campo"], [[perigoso]]).decode("utf-8-sig")
    assert f"'{perigoso}" in texto


def test_csv_tem_bom_separador_e_notas():
    bruto = relatorios.csv_bytes(["A", "B"], [["ação", 1.5]], notas=["Nota final"])
    assert bruto.startswith(b"\xef\xbb\xbf")
    texto = bruto.decode("utf-8-sig")
    assert texto.splitlines()[0] == "A;B"
    assert "ação" in texto and "Nota final" in texto


def test_pdf_de_precisao_valido_com_acentos_e_varias_paginas(conn, com_historico):
    banco.registrar_observacoes(conn, com_historico, OBSERVADOS, "agora", hoje=HOJE)
    dados = precisao.metricas(conn, com_historico, "2026-12-01", "2026-12-31")
    pdf = relatorios.pdf_precisao(dados, "Juiz de Fora, MG", "01/12/2026 a 31/12/2026")
    assert pdf.startswith(b"%PDF-") and pdf.rstrip().endswith(b"%%EOF")
    assert b"Visual Crossing" in pdf
    documento = relatorios.DocumentoPDF("Teste ≥ ≤ çãé")
    for i in range(120):
        documento.texto(f"Linha {i} com acentuação")
    grande = documento.gerar()
    assert grande.count(b"/Type /Page ") + grande.count(b"/Type /Page\n") + grande.count(b"/Type /Page>") >= 2


def test_csv_de_precisao_explica_o_metodo(conn, com_historico):
    banco.registrar_observacoes(conn, com_historico, OBSERVADOS, "agora", hoje=HOJE)
    texto = relatorios.precisao_csv(precisao.metricas(conn, com_historico, "2026-12-01", "2026-12-31")).decode("utf-8-sig")
    linhas = texto.splitlines()
    assert linhas[1].startswith("0;2;1,0;0,0;")  # mesmo dia: 2 dias, MAE 1,0 e viés 0,0
    assert linhas[2].startswith("1;1;2,0;2,0;")  # véspera: superestimou em 2 °C
    assert "apenas com observações" in texto


# --- Boletim diário ------------------------------------------------------------------------------
def _ligar_boletim(conn, conta, horario="07:00"):
    dados = preferencias.validar({"nivel_minimo": "alto", "canais": ["app"], "boletim_ativo": "1",
                                  "boletim_horario": horario}, notificacoes.TIPOS, [])
    preferencias.salvar(conn, conta.id, dados)


def test_boletim_com_previsao_e_avisos(conn, criar_conta, localidade_de):
    conta = criar_conta()
    localidade_de(conta)
    titulo, texto = boletim.montar(conn, conta, AGORA_HORAS.replace(tzinfo=ZoneInfo("America/Sao_Paulo")))
    assert titulo == "[ClimaOps] Boletim de 22/12/2026"
    assert "Escola Central" in texto and "Hoje:" in texto and "Amanhã:" in texto
    assert "não substituem os avisos oficiais" in texto
    assert "Visual Crossing" in texto


def test_boletim_sem_previsao_do_dia_nao_inventa(conn, criar_conta, localidade_de):
    conta = criar_conta()
    localidade_de(conta)
    depois = datetime(2027, 1, 20, 8, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))
    _titulo, texto = boletim.montar(conn, conta, depois)
    assert "Sem previsão atualizada para hoje" in texto
    assert "Hoje:" not in texto


def test_boletim_sai_uma_vez_por_dia_e_so_depois_do_horario(conn, criar_conta, localidade_de):
    conta = criar_conta()
    localidade_de(conta)
    _ligar_boletim(conn, conta, "07:00")
    cedo = datetime(2026, 12, 22, 9, 0, tzinfo=timezone.utc)  # 06:00 em São Paulo
    assert boletim.enviar_devidos(conn, cedo) == 0
    certo = datetime(2026, 12, 22, 11, 0, tzinfo=timezone.utc)  # 08:00
    assert boletim.enviar_devidos(conn, certo) == 1
    assert boletim.enviar_devidos(conn, certo + timedelta(hours=3)) == 0
    assert conn.execute("SELECT COUNT(*) FROM notificacoes WHERE tipo = 'boletim'").fetchone()[0] >= 1


# --- Retenção ---------------------------------------------------------------------------------
def test_retencao_remove_horas_antigas_e_notificacoes_finalizadas(conn, cidade_id, criar_conta):
    conta = criar_conta()
    conn.execute("INSERT INTO previsoes_horarias (cidade_id, data_hora, coletado_em) VALUES (?, ?, ?)",
                 (cidade_id, "2025-01-01T10:00:00", "2025-01-01T09:00:00"))
    conn.execute("INSERT INTO previsoes_horarias (cidade_id, data_hora, coletado_em) VALUES (?, ?, ?)",
                 (cidade_id, "2026-12-21T10:00:00", "2026-12-21T09:00:00"))
    velha = notificacoes.criar(conn, canal="app", tipo="operacional", titulo="t", conteudo="c",
                               conta_id=conta.id, chave="velha")
    pendente = notificacoes.criar(conn, canal="email", tipo="operacional", titulo="t", conteudo="c",
                                  conta_id=conta.id, endereco="ana@exemplo.com", chave="pendente")
    conn.execute("UPDATE notificacoes SET criado_em = '2024-01-01T00:00:00+00:00' WHERE id IN (?, ?)",
                 (velha, pendente))
    conn.commit()
    agora = datetime(2026, 12, 22, 12, 0).astimezone()
    plano = retencao.planejar(agora)
    assert (plano.horas, plano.notificacoes) == (1, 1)  # a pendente fica: ainda vai ser enviada
    assert len(plano.descrever()) == 7
    retencao.executar(agora)
    with banco.abrir() as outra:
        assert outra.execute("SELECT COUNT(*) FROM previsoes_horarias").fetchone()[0] == 1
        assert [r[0] for r in outra.execute("SELECT id FROM notificacoes")] == [pendente]


# --- Comandos novos ------------------------------------------------------------------------------
def test_criar_admin_pela_linha_de_comando(capsys):
    assert main.main(["--criar-admin", "chefe@exemplo.com", "--nome", "Chefe"]) == 0
    saida = capsys.readouterr().out
    assert "https://tempo.exemplo.com/convite/" in saida
    assert main.main(["--criar-admin", "chefe@exemplo.com", "--nome", "Chefe"]) != 0  # e-mail repetido


def test_redefinir_senha_pela_linha_de_comando(capsys):
    import contas

    assert main.main(["--criar-admin", "chefe@exemplo.com", "--nome", "Chefe"]) == 0
    capsys.readouterr()
    assert main.main(["--redefinir-senha", "CHEFE@exemplo.com"]) == 0
    saida = capsys.readouterr().out
    assert "https://tempo.exemplo.com/redefinir/" in saida
    token = saida.strip().rsplit("/", 1)[1]
    with banco.abrir() as conn:
        contas.usar_token(conn, token, "recuperacao", "Nova-senha-forte-123")
        assert contas.autenticar(conn, "chefe@exemplo.com", "Nova-senha-forte-123").email == "chefe@exemplo.com"


def test_redefinir_senha_de_email_desconhecido_lista_os_administradores(capsys):
    assert main.main(["--criar-admin", "chefe@exemplo.com", "--nome", "Chefe"]) == 0
    capsys.readouterr()
    assert main.main(["--redefinir-senha", "outro@exemplo.com"]) == 1
    erro = capsys.readouterr().err
    assert "Nenhuma conta" in erro and "chefe@exemplo.com" in erro


def test_monitorar_sem_eventos(capsys):
    assert main.main(["--monitorar"]) == 0
    assert "Eventos avaliados: 0" in capsys.readouterr().out


def test_notificacoes_envia_a_fila_em_simulacao(conn, criar_conta, capsys):
    conta = criar_conta()
    notificacoes.criar(conn, canal="email", tipo="operacional", titulo="Teste", conteudo="Corpo",
                       conta_id=conta.id, endereco="ana@exemplo.com", chave="teste")
    conn.commit()
    assert main.main(["--notificacoes"]) == 0
    assert "1 simuladas" in capsys.readouterr().out
    with banco.abrir() as outra:
        assert outra.execute("SELECT status FROM notificacoes WHERE canal = 'email'").fetchone()[0] == "simulada"


def test_observacoes_busca_so_os_dias_que_faltam(conn, cidade_id, usuario, api_falsa, capsys):
    ontem = date.today() - timedelta(days=1)
    banco.registrar_historico(conn, cidade_id, [previsao(ontem.isoformat(), 30, 18, 0, 20)],
                              f"{ontem.isoformat()}T06:00:00")
    conn.commit()
    resposta = {"resolvedAddress": "Juiz de Fora, MG, Brasil", "timezone": "America/Sao_Paulo",
                "days": [{"datetime": ontem.isoformat(), "source": "obs", "tempmax": 29, "tempmin": 17,
                          "precip": 2}]}
    falso = api_falsa(RespostaFalsa(dados=resposta))
    assert main.main(["--observacoes"]) == 0
    assert falso.call_count == 1
    url = falso.call_args.args[0]
    assert ontem.isoformat() in url  # só o intervalo que falta, não 15 dias
    with banco.abrir() as outra:
        assert outra.execute("SELECT tempmax FROM observacoes_meteorologicas").fetchone()[0] == 29
    capsys.readouterr()
    api_falsa()  # qualquer chamada agora falharia
    assert main.main(["--observacoes"]) == 0
    assert "Nenhuma observação pendente" in capsys.readouterr().out
