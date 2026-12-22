"""Testes das travas entre processos e do bloqueio de execuções concorrentes."""

from __future__ import annotations

import threading
import time

import pytest

import banco
import main
import pipeline
import travas
from conftest import RespostaFalsa


def test_segunda_aquisicao_e_recusada():
    dono = travas.adquirir("teste")
    with pytest.raises(travas.TravaOcupada):
        travas.adquirir("teste")
    travas.liberar("teste", dono)
    travas.liberar("teste", travas.adquirir("teste"))


def test_travas_de_nomes_diferentes_sao_independentes():
    travas.adquirir("a")
    travas.adquirir("b")
    assert {t["nome"] for t in travas.ativas()} == {"a", "b"}


def test_trava_expirada_pode_ser_tomada(monkeypatch):
    travas.adquirir("teste", prazo_s=10)
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 11)
    assert travas.adquirir("teste")


def test_liberar_por_outro_dono_nao_solta(monkeypatch):
    travas.adquirir("teste")
    travas.liberar("teste", "outro-dono")
    with pytest.raises(travas.TravaOcupada):
        travas.adquirir("teste")


def test_renovar_estende_o_prazo_so_do_dono(monkeypatch):
    dono = travas.adquirir("teste", prazo_s=10)
    assert travas.renovar("teste", dono, prazo_s=100)
    assert not travas.renovar("teste", "outro", prazo_s=100)
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 50)
    with pytest.raises(travas.TravaOcupada):
        travas.adquirir("teste")


def test_gerenciador_libera_mesmo_com_erro():
    with pytest.raises(RuntimeError):
        with travas.trava("teste"):
            raise RuntimeError("falhou")
    assert travas.ativas() == []


def test_so_uma_de_varias_tentativas_simultaneas_vence():
    with banco.abrir():
        pass  # cria o banco antes das threads
    vencedores: list[str] = []
    barreira = threading.Barrier(8)

    def tentar() -> None:
        barreira.wait()
        try:
            vencedores.append(travas.adquirir("disputa"))
        except travas.TravaOcupada:
            pass

    threads = [threading.Thread(target=tentar) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(vencedores) == 1


# --- Uso nas rotinas -------------------------------------------------------
def test_todas_com_outra_em_andamento_nao_faz_nada(api_falsa, capsys):
    falso = api_falsa()  # qualquer chamada à API falharia o teste
    travas.adquirir(travas.LOTE)
    assert main.main(["--todas"]) == 0
    assert "já está em execução" in capsys.readouterr().out
    assert falso.call_count == 0
    with banco.abrir() as conn:
        execucao = conn.execute("SELECT status, detalhes FROM execucoes").fetchone()
    assert execucao["status"] == "ignorada"
    assert "lote" in execucao["detalhes"]


def test_todas_libera_a_trava_ao_terminar(api_falsa, capsys):
    assert main.main(["--todas"]) == 0
    assert travas.ativas() == []


def test_envio_adiado_quando_outra_rotina_esta_notificando(
    api_falsa, amostra, agora_fixo, capsys, monkeypatch
):
    monkeypatch.setattr(pipeline, "ESPERA_TRAVA_NOTIFICACOES_S", 0)
    with banco.abrir() as conn:
        cidade = banco.obter_ou_criar_cidade(conn, amostra, "Juiz de Fora,BR")
        banco.adicionar_usuario(conn, "Ana", "ana@exemplo.com", cidade, confirmado=True)
    api_falsa(RespostaFalsa(dados=amostra))
    travas.adquirir(travas.NOTIFICACOES)
    resultado = pipeline.processar_cidade("Juiz de Fora,BR")
    assert resultado.envio.emails == resultado.envio.simulados == 0
    assert "adiado" in resultado.envio.falhas[0]
    with banco.abrir() as conn:
        assert conn.execute("SELECT COUNT(*) FROM alertas_enviados").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM previsoes_diarias").fetchone()[0] == 15
    assert "MODO SIMULAÇÃO" not in capsys.readouterr().out


def test_notificacoes_seguidas_nao_repetem_alertas(api_falsa, amostra, agora_fixo, capsys):
    """Com a trava, a segunda rotina já enxerga o que a primeira registrou."""
    with banco.abrir() as conn:
        cidade = banco.obter_ou_criar_cidade(conn, amostra, "Juiz de Fora,BR")
        usuario = banco.adicionar_usuario(conn, "Ana", "ana@exemplo.com", cidade, confirmado=True)
    primeira = pipeline.notificar_cidade(cidade, "Juiz de Fora", amostra)
    segunda = pipeline.notificar_cidade(cidade, "Juiz de Fora", amostra, [usuario])
    assert primeira.alertas > 0
    assert segunda.alertas == 0
    assert travas.ativas() == []
