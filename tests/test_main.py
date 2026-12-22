"""Testes da linha de comando."""

from __future__ import annotations

import json
import smtplib
import sqlite3

import pytest

import banco
import config
import main
from conftest import RespostaFalsa


def contar(tabela: str) -> int:
    with banco.abrir() as conn:
        return conn.execute(f"SELECT COUNT(*) FROM {tabela}").fetchone()[0]


def test_sem_argumentos_usa_a_cidade_padrao(api_falsa, amostra, capsys):
    falso = api_falsa(RespostaFalsa(dados=amostra))
    assert main.main([]) == 0
    assert "Juiz%20de%20Fora,BR" in falso.call_args.args[0]
    saida = capsys.readouterr().out
    assert "Origem: API" in saida
    assert "Visual Crossing Weather" in saida
    assert contar("previsoes_diarias") == 15


def test_com_cidade_e_segunda_vez_em_cache(api_falsa, amostra, capsys):
    falso = api_falsa(RespostaFalsa(dados=amostra))
    assert main.main(["Lima,PE"]) == 0
    capsys.readouterr()
    assert main.main(["Lima,PE"]) == 0
    assert "Origem: cache" in capsys.readouterr().out
    assert falso.call_count == 1
    assert contar("previsoes_diarias") == 15


def test_sem_alertas_nao_envia(api_falsa, amostra, agora_fixo, capsys):
    with banco.abrir() as conn:
        cidade = banco.obter_ou_criar_cidade(conn, amostra, "Juiz de Fora,BR")
        banco.adicionar_usuario(conn, "Ana", "ana@exemplo.com", cidade, confirmado=True)
    api_falsa(RespostaFalsa(dados=amostra))
    assert main.main(["--sem-alertas"]) == 0
    assert contar("alertas_enviados") == 0
    assert "MODO SIMULAÇÃO" not in capsys.readouterr().out


def test_todas_envia_e_mostra_a_atribuicao(api_falsa, amostra, agora_fixo, capsys):
    with banco.abrir() as conn:
        cidade = banco.obter_ou_criar_cidade(conn, amostra, "Juiz de Fora,BR")
        banco.adicionar_usuario(conn, "Ana", "ana@exemplo.com", cidade, confirmado=True)
    api_falsa(RespostaFalsa(dados=amostra))
    assert main.main(["--todas"]) == 0
    saida = capsys.readouterr().out
    assert "Cidades processadas: 1 de 1" in saida
    assert "MODO SIMULAÇÃO" in saida
    assert "Visual Crossing Weather" in saida
    assert contar("alertas_enviados") == 6


def test_todas_devolve_1_se_alguma_cidade_falhar(api_falsa, amostra, capsys):
    with banco.abrir() as conn:
        cidade = banco.obter_ou_criar_cidade(conn, amostra, "Juiz de Fora,BR")
        banco.adicionar_usuario(conn, "Ana", "ana@exemplo.com", cidade, confirmado=True)
    api_falsa(RespostaFalsa(400, text="No valid locations"))
    assert main.main(["--todas"]) == 1
    assert "Falha em" in capsys.readouterr().err


def test_devolve_1_se_o_smtp_falhar(api_falsa, amostra, agora_fixo, smtp_falso, capsys):
    with banco.abrir() as conn:
        cidade = banco.obter_ou_criar_cidade(conn, amostra, "Juiz de Fora,BR")
        banco.adicionar_usuario(conn, "Ana", "ana@exemplo.com", cidade, confirmado=True)
    smtp_falso.send_message.side_effect = smtplib.SMTPException("fora do ar")
    api_falsa(RespostaFalsa(dados=amostra))
    assert main.main([]) == 1
    assert "Falha no envio" in capsys.readouterr().err


def test_importar(tmp_path, amostra, capsys):
    caminho = tmp_path / "antigo.json"
    caminho.write_text(json.dumps(amostra, ensure_ascii=False), encoding="utf-8")
    assert main.main(["--importar", str(caminho)]) == 0
    saida = capsys.readouterr().out
    assert "Juiz de Fora, MG, Brasil" in saida
    assert "Visual Crossing Weather" in saida
    assert contar("previsoes_diarias") == 15


def test_importar_arquivo_inexistente(tmp_path, capsys):
    assert main.main(["--importar", str(tmp_path / "nao_existe.json")]) == 1
    assert "Erro:" in capsys.readouterr().err


def test_dump(tmp_path, amostra, capsys):
    with banco.abrir() as conn:
        banco.salvar_resposta(conn, amostra, "Juiz de Fora,BR", "a.json", "2026-11-05T10:00:00")
    destino = tmp_path / "dump.sql"
    assert main.main(["--dump", str(destino)]) == 0
    novo = sqlite3.connect(":memory:")
    novo.executescript(destino.read_text(encoding="utf-8"))
    assert novo.execute("SELECT COUNT(*) FROM previsoes_diarias").fetchone()[0] == 15
    novo.close()


def test_dump_em_pasta_inexistente_mostra_erro(tmp_path, capsys):
    assert main.main(["--dump", str(tmp_path / "nao" / "existe.sql")]) == 1
    assert "Erro:" in capsys.readouterr().err


def test_erro_da_api_devolve_1(api_falsa, capsys):
    api_falsa(RespostaFalsa(400, text="No valid locations could be determined"))
    assert main.main(["Atlantida"]) == 1
    assert "Cidade inválida" in capsys.readouterr().err


@pytest.mark.parametrize(
    "argumentos",
    [["Lima", "--todas"], ["Lima", "--dump", "x.sql"], ["Lima", "--importar", "x.json"], ["--todas", "--dump", "x.sql"]],
)
def test_combinacoes_invalidas_sao_recusadas(argumentos):
    with pytest.raises(SystemExit) as saida:
        main.main(argumentos)
    assert saida.value.code == 2
    assert not config.DIR_JSON.exists()
