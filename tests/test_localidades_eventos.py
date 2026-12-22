"""Localidades e eventos: validação, visibilidade por papel, responsáveis e histórico."""

from __future__ import annotations

from datetime import datetime

import pytest

import contas
import eventos
import localidades


def dados_evento(localidade_id, **extra):
    base = {
        "nome": "Feira de ciências", "categoria": "escolar", "ambiente": "externo",
        "localidade_id": str(localidade_id), "data_inicio": "2026-12-23", "hora_inicio": "14:00",
        "data_fim": "2026-12-23", "hora_fim": "18:00", "emails": "", "nivel_minimo": "moderado",
    }
    base.update(extra)
    return eventos.validar(base)


# --- Localidades -----------------------------------------------------------------
def test_validar_localidade():
    with pytest.raises(localidades.ErroLocalidade):
        localidades.validar({"nome": "X", "cidade": "Juiz de Fora", "categoria": "castelo"})
    with pytest.raises(localidades.ErroLocalidade):
        localidades.validar({"nome": "", "cidade": "Juiz de Fora", "categoria": "escola"})
    with pytest.raises(localidades.ErroLocalidade):
        localidades.validar({"nome": "X", "cidade": "JF", "categoria": "escola", "latitude": "200"})


def test_localidade_herda_fuso_e_coordenadas_da_cidade(conn, criar_conta, localidade_de):
    conta = criar_conta()
    loc = localidades.obter(conn, conta, localidade_de(conta))
    assert loc["fuso"] == "America/Sao_Paulo"
    assert loc["latitude"] is not None and loc["cidade_nome"].startswith("Juiz de Fora")


def test_localidade_duplicada_recusada(conn, criar_conta, localidade_de):
    conta = criar_conta()
    localidade_de(conta, latitude="-21.76", longitude="-43.35")
    with pytest.raises(localidades.ErroLocalidade):
        localidade_de(conta, nome="Outro nome", latitude="-21.7601", longitude="-43.3501")  # mesmo ponto
    with pytest.raises(localidades.ErroLocalidade):
        localidade_de(conta, latitude="-21.0", longitude="-43.0")  # mesmo nome


def test_duas_localidades_sem_coordenadas_na_mesma_cidade(conn, criar_conta, localidade_de):
    """Sem coordenadas próprias, ambas usam o centro da cidade e não são duplicatas."""
    conta = criar_conta()
    localidade_de(conta, "Escola Central")
    localidade_de(conta, "Parque Municipal", "local_evento")
    assert len(localidades.visiveis(conn, conta)) == 2


def test_visibilidade_por_papel(conn, criar_conta, localidade_de):
    ana, bia = criar_conta(), criar_conta("bia@exemplo.com", nome="Bia")
    gestor = criar_conta("gestor@exemplo.com", "gestor", "Gestor")
    admin = criar_conta("admin@exemplo.com", "admin", "Admin")
    loc_ana = localidade_de(ana)
    assert localidades.obter(conn, bia, loc_ana) is None
    assert localidades.obter(conn, gestor, loc_ana) is None
    assert localidades.obter(conn, admin, loc_ana) is not None
    localidades.conceder_acesso(conn, loc_ana, gestor.id)
    assert [l["id"] for l in localidades.visiveis(conn, gestor)] == [loc_ana]
    localidades.revogar_acesso(conn, loc_ana, gestor.id)
    assert localidades.visiveis(conn, gestor) == []


def test_favorita_vem_primeiro(conn, criar_conta, localidade_de):
    conta = criar_conta()
    a = localidade_de(conta, nome="A", latitude="-21.7", longitude="-43.3")
    b = localidade_de(conta, nome="B", latitude="-21.8", longitude="-43.4")
    localidades.alternar(conn, b, "favorita")
    assert [l["id"] for l in localidades.visiveis(conn, conta)] == [b, a]


def test_agora_local_usa_o_fuso():
    from datetime import timezone

    momento = datetime(2026, 12, 22, 15, 0, tzinfo=timezone.utc)
    assert localidades.agora_local("America/Sao_Paulo", momento).hour == 12
    assert localidades.agora_local("Europe/Lisbon", momento).hour == 15


def test_resumo_traz_horas_e_condicoes(conn, criar_conta, localidade_de):
    conta = criar_conta()
    loc = localidades.obter(conn, conta, localidade_de(conta))
    atual = localidades.condicoes_atuais(conn, loc["cidade_id"])
    assert atual["observado_em"] is not None and atual["idade_min"] >= 0
    dias = localidades.dias(conn, loc["cidade_id"], "2026-12-22", 15)
    assert len(dias) == 15


# --- Eventos ---------------------------------------------------------------------
def test_validar_evento():
    with pytest.raises(eventos.ErroEvento, match="depois do início"):
        dados_evento(1, hora_fim="13:00")
    with pytest.raises(eventos.ErroEvento, match="E-mail inválido"):
        dados_evento(1, emails="bom@exemplo.com, ruim@")
    with pytest.raises(eventos.ErroEvento):
        dados_evento(1, categoria="rave")
    with pytest.raises(eventos.ErroEvento):
        dados_evento(1, participantes="muitos")
    valores = dados_evento(1, emails="A@exemplo.com; a@exemplo.com b@exemplo.com", participantes="40")
    assert valores["emails"] == ["a@exemplo.com", "b@exemplo.com"]
    assert valores["participantes"] == 40


def test_evento_atravessando_a_meia_noite(conn):
    valores = dados_evento(1, data_fim="2026-12-24", hora_fim="02:00", hora_inicio="22:00")
    assert valores["fim"] == "2026-12-24T02:00"


def test_criar_evento_e_responsaveis_pendentes(conn, criar_conta, localidade_de):
    conta = criar_conta()
    loc = localidade_de(conta)
    evento_id, pendentes = eventos.criar(conn, conta, dados_evento(loc, emails="resp@exemplo.com"))
    assert [p["email"] for p in pendentes] == ["resp@exemplo.com"]
    assert not eventos.pode_receber(pendentes[0])
    eventos.marcar_convite(conn, pendentes[0]["id"])
    # Salvar de novo não reenvia o convite.
    evento = eventos.obter(conn, conta, evento_id)
    assert eventos.atualizar(conn, conta, evento, dados_evento(loc, emails="resp@exemplo.com")) == []
    destinatario = eventos.destinatario_por_token(conn, pendentes[0]["token"])
    eventos.confirmar_destinatario(conn, destinatario["id"])
    assert eventos.pode_receber(eventos.responsaveis(conn, evento_id)[0])


def test_descadastro_do_responsavel(conn, criar_conta, localidade_de):
    conta = criar_conta()
    loc = localidade_de(conta)
    _, pendentes = eventos.criar(conn, conta, dados_evento(loc, emails="resp@exemplo.com"))
    eventos.confirmar_destinatario(conn, pendentes[0]["id"])
    eventos.descadastrar_destinatario(conn, pendentes[0]["id"])
    linha = eventos.responsaveis(conn, 1)[0]
    assert not eventos.pode_receber(linha) and linha["nome"] is None


def test_evento_em_localidade_alheia_recusado(conn, criar_conta, localidade_de):
    ana, bia = criar_conta(), criar_conta("bia@exemplo.com", nome="Bia")
    loc_ana = localidade_de(ana)
    with pytest.raises(eventos.ErroEvento):
        eventos.criar(conn, bia, dados_evento(loc_ana))


def test_visibilidade_de_eventos(conn, criar_conta, localidade_de):
    ana, bia = criar_conta(), criar_conta("bia@exemplo.com", nome="Bia")
    gestor = criar_conta("gestor@exemplo.com", "gestor", "Gestor")
    loc = localidade_de(ana)
    evento_id, _ = eventos.criar(conn, ana, dados_evento(loc))
    assert eventos.obter(conn, bia, evento_id) is None
    assert eventos.obter(conn, gestor, evento_id) is None
    localidades.conceder_acesso(conn, loc, gestor.id)
    assert eventos.obter(conn, gestor, evento_id) is not None
    assert [e["id"] for e in eventos.visiveis(conn, ana, futuros=True, agora="2026-12-22T00:00")] == [evento_id]
    assert eventos.visiveis(conn, ana, futuros=False, agora="2026-12-22T00:00") == []


def test_mudar_horario_apaga_classificacao(conn, criar_conta, localidade_de):
    conta = criar_conta()
    loc = localidade_de(conta)
    evento_id, _ = eventos.criar(conn, conta, dados_evento(loc))
    conn.execute("UPDATE eventos SET risco_nivel = 'alto', risco_detalhes = '{}', monitoramento = 'monitorando'")
    evento = eventos.obter(conn, conta, evento_id)
    eventos.atualizar(conn, conta, evento, dados_evento(loc, observacoes="Só uma nota"))
    assert eventos.obter(conn, conta, evento_id)["risco_nivel"] == "alto"
    evento = eventos.obter(conn, conta, evento_id)
    eventos.atualizar(conn, conta, evento, dados_evento(loc, hora_inicio="15:00"))
    atualizado = eventos.obter(conn, conta, evento_id)
    assert atualizado["risco_nivel"] is None and atualizado["monitoramento"] == "aguardando_dados"


def test_cancelar_evento_suspende_monitoramento(conn, criar_conta, localidade_de):
    conta = criar_conta()
    loc = localidade_de(conta)
    evento_id, _ = eventos.criar(conn, conta, dados_evento(loc))
    eventos.atualizar(conn, conta, eventos.obter(conn, conta, evento_id), dados_evento(loc, status="cancelado"))
    assert eventos.obter(conn, conta, evento_id)["monitoramento"] == "suspenso"


def test_excluir_conta_remove_localidades_e_eventos(conn, criar_conta, localidade_de):
    conta = criar_conta()
    loc = localidade_de(conta)
    eventos.criar(conn, conta, dados_evento(loc))
    contas.excluir(conn, conta.id)
    assert conn.execute("SELECT COUNT(*) FROM eventos").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM localidades_monitoradas").fetchone()[0] == 0
    # A previsão da cidade é compartilhada e fica.
    assert conn.execute("SELECT COUNT(*) FROM previsoes_horarias").fetchone()[0] == 48


def test_formulario_reconstroi_campos(conn, criar_conta, localidade_de):
    conta = criar_conta()
    loc = localidade_de(conta)
    evento_id, _ = eventos.criar(conn, conta, dados_evento(loc, notificar_reducao="1"))
    form = eventos.formulario(eventos.obter(conn, conta, evento_id), ["x@exemplo.com"])
    assert form["hora_inicio"] == "14:00" and form["emails"] == "x@exemplo.com"
    assert form["nivel_minimo"] == "moderado" and form["notificar_reducao"] is True
