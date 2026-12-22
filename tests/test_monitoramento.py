"""Monitoramento de eventos com a previsão real hora a hora (amostra_horas.json)."""

from __future__ import annotations

from datetime import datetime

import eventos
import monitoramento
import notificacoes
import risco
from conftest import AGORA_HORAS


def criar_evento(conn, conta, loc, inicio="2026-12-23T14:00", fim="2026-12-23T18:00", **extra):
    dados = {
        "nome": "Feira", "categoria": "escolar", "ambiente": "externo", "localidade_id": str(loc),
        "data_inicio": inicio[:10], "hora_inicio": inicio[11:], "data_fim": fim[:10],
        "hora_fim": fim[11:], "nivel_minimo": "moderado", **extra,
    }
    evento_id, pendentes = eventos.criar(conn, conta, eventos.validar(dados))
    return evento_id, pendentes


def test_estados_do_monitoramento(conn, criar_conta, localidade_de):
    conta = criar_conta()
    loc = localidade_de(conta)
    coberto, _ = criar_evento(conn, conta, loc)
    sem_dados, _ = criar_evento(conn, conta, loc, "2026-12-30T09:00", "2026-12-30T12:00")
    passado, _ = criar_evento(conn, conta, loc, "2026-12-20T09:00", "2026-12-20T12:00")
    cancelado, _ = criar_evento(conn, conta, loc, status="cancelado")
    monitoramento.monitorar(conn, agora=_utc(AGORA_HORAS))
    estado = {e: eventos.obter_interno(conn, e)["monitoramento"] for e in (coberto, sem_dados, passado, cancelado)}
    assert estado == {coberto: "monitorando", sem_dados: "aguardando_dados",
                      passado: "encerrado", cancelado: "suspenso"}
    # Sem previsão, nenhuma estimativa é inventada.
    assert eventos.obter_interno(conn, sem_dados)["risco_nivel"] is None


def _utc(local: datetime) -> datetime:
    from zoneinfo import ZoneInfo

    return local.replace(tzinfo=ZoneInfo("America/Sao_Paulo"))


def test_classificacao_com_dados_reais_e_explicavel(conn, criar_conta, localidade_de, amostra_horas):
    conta = criar_conta()
    evento_id, _ = criar_evento(conn, conta, localidade_de(conta))
    [resultado] = monitoramento.monitorar(conn, agora=_utc(AGORA_HORAS))
    evento = eventos.obter_interno(conn, evento_id)
    detalhes = eventos.detalhes_risco(evento)
    assert evento["risco_nivel"] in risco.NIVEIS
    assert detalhes["horas_previstas"] == 4 and detalhes["horas_com_dados"] == 4
    assert detalhes["fatores"], "a classificação precisa mostrar os fatores"
    assert detalhes["dados_coletados_em"]
    # O valor usado é o pior da janela (14h às 17h do dia 23) no dado real da API.
    janela = [h for h in amostra_horas["days"][1]["hours"] if "14:00:00" <= h["datetime"] <= "17:00:00"]
    pior = max(janela, key=lambda h: h["severerisk"])
    severo = [f for f in detalhes["fatores"] if f["fator"] == "risco_severo"][0]
    assert severo["valor"] == pior["severerisk"]
    assert severo["hora"] == f"2026-12-23T{pior['datetime']}"
    esperado = "alto" if pior["severerisk"] >= 70 else "moderado" if pior["severerisk"] >= 30 else "baixo"
    assert severo["nivel"] == esperado
    assert risco.ORDEM[evento["risco_nivel"]] >= risco.ORDEM[esperado]
    assert resultado.mudou
    assert len(eventos.historico_risco(conn, evento_id)) == 1


def test_sem_mudanca_nao_grava_historico_nem_notifica(conn, criar_conta, localidade_de):
    conta = criar_conta()
    evento_id, _ = criar_evento(conn, conta, localidade_de(conta))
    monitoramento.monitorar(conn, agora=_utc(AGORA_HORAS), ao_mudar=notificacoes.risco_alterado)
    chamadas = []
    monitoramento.monitorar(conn, agora=_utc(AGORA_HORAS), ao_mudar=lambda *a: chamadas.append(a))
    assert chamadas == []
    assert len(eventos.historico_risco(conn, evento_id)) == 1


def test_horas_passadas_nao_entram(conn, criar_conta, localidade_de):
    conta = criar_conta()
    evento_id, _ = criar_evento(conn, conta, localidade_de(conta), "2026-12-22T08:00", "2026-12-22T16:00")
    monitoramento.monitorar(conn, agora=_utc(AGORA_HORAS))
    detalhes = eventos.detalhes_risco(eventos.obter_interno(conn, evento_id))
    assert detalhes["horas_previstas"] == 4  # 12h a 15h


def test_mudanca_notifica_dono_e_responsavel_confirmado(conn, criar_conta, localidade_de):
    conta = criar_conta()
    evento_id, pendentes = criar_evento(conn, conta, localidade_de(conta),
                                        emails="resp@exemplo.com, outro@exemplo.com")
    eventos.confirmar_destinatario(conn, pendentes[0]["id"])  # só o primeiro confirmou
    monitoramento.monitorar(conn, agora=_utc(AGORA_HORAS), ao_mudar=notificacoes.risco_alterado)
    linhas = conn.execute("SELECT canal, endereco, tipo, conta_id, status FROM notificacoes ORDER BY id").fetchall()
    assert [(l["canal"], l["endereco"]) for l in linhas] == [("app", None), ("email", "resp@exemplo.com")]
    assert all(l["tipo"] == "risco_aumentou" for l in linhas)
    texto = conn.execute("SELECT conteudo FROM notificacoes WHERE canal = 'email'").fetchone()[0]
    assert "não é um aviso oficial" in texto and "Risco de tempo severo" in texto
    assert f"/eventos/{evento_id}" in texto


def test_abaixo_do_nivel_minimo_nao_notifica(conn, criar_conta, localidade_de):
    conta = criar_conta()
    criar_evento(conn, conta, localidade_de(conta), nivel_minimo="critico")
    monitoramento.monitorar(conn, agora=_utc(AGORA_HORAS), ao_mudar=notificacoes.risco_alterado)
    assert conn.execute("SELECT COUNT(*) FROM notificacoes").fetchone()[0] == 0


def test_decidir_tipo():
    d = notificacoes.decidir_tipo
    assert d(None, "alto", "alto", False, True) == "risco_aumentou"
    assert d(None, "moderado", "alto", False, True) is None
    assert d("alto", "baixo", "alto", False, True) is None
    assert d("alto", "baixo", "alto", True, True) == "risco_reduziu"
    assert d("moderado", "baixo", "alto", True, True) is None
    assert d("alto", "alto", "alto", False, True) == "mudanca_previsao"
    assert d("alto", risco.INSUFICIENTE, "alto", False, True) == "falha_monitoramento"
    assert d(None, risco.INSUFICIENTE, "alto", False, True) is None


def test_cidades_prioritarias_pelo_evento_mais_proximo(conn, criar_conta, localidade_de, amostra):
    import banco

    amostra.update(latitude=-23.55, longitude=-46.63, resolvedAddress="São Paulo, SP, Brasil")
    outra = banco.obter_ou_criar_cidade(conn, amostra, "Sao Paulo,BR")
    banco.adicionar_usuario(conn, "Assinante", "assinante@exemplo.com", outra, confirmado=True)
    conta = criar_conta()
    criar_evento(conn, conta, localidade_de(conta))
    ids = [c["id"] for c in monitoramento.cidades_prioritarias(conn, AGORA_HORAS)]
    assert ids[0] == eventos.obter_interno(conn, 1)["cidade_id"]
    assert ids[1:] == [outra]  # assinante sem evento vem depois
