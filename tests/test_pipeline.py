"""Testes do fluxo completo: cache, banco, alertas, lote, importação e cadastro."""

from __future__ import annotations

import copy
import json
import smtplib

import pytest

import api_clima
import banco
import config
import pipeline
from conftest import RespostaFalsa

TEXTO_400 = "Bad API Request:No valid locations could be determined from the input"


def contar(tabela: str) -> int:
    with banco.abrir() as conn:
        return conn.execute(f"SELECT COUNT(*) FROM {tabela}").fetchone()[0]


def cadastrar_direto(nome: str, email: str, amostra: dict, consulta: str = "Juiz de Fora,BR") -> None:
    with banco.abrir() as conn:
        cidade = banco.obter_ou_criar_cidade(conn, amostra, consulta)
        banco.adicionar_usuario(conn, nome, email, cidade, confirmado=True)


def outra_cidade(amostra: dict, nome: str, latitude: float) -> dict:
    dados = copy.deepcopy(amostra)
    dados.update(resolvedAddress=nome, address=nome, latitude=latitude)
    return dados


# --- processar_cidade ------------------------------------------------------
def test_duas_execucoes_usam_cache_e_nao_duplicam(api_falsa, amostra):
    falso = api_falsa(RespostaFalsa(dados=amostra))
    primeira = pipeline.processar_cidade("Juiz de Fora,BR")
    segunda = pipeline.processar_cidade("Juiz de Fora,BR")
    assert (primeira.usou_cache, segunda.usou_cache) == (False, True)
    assert falso.call_count == 1
    assert primeira.caminho_json == segunda.caminho_json
    assert len(list(config.DIR_JSON.glob("*.json"))) == 1
    assert contar("cidades") == 1
    assert contar("consultas") == 1
    assert contar("previsoes_diarias") == 15


def test_arquivo_e_registrado_so_com_o_nome(api_falsa, amostra):
    api_falsa(RespostaFalsa(dados=amostra))
    resultado = pipeline.processar_cidade("Juiz de Fora,BR")
    with banco.abrir() as conn:
        arquivo = conn.execute("SELECT arquivo_json FROM consultas").fetchone()[0]
    assert arquivo == resultado.caminho_json.name


def test_envia_alertas_aos_usuarios_da_cidade(api_falsa, amostra, agora_fixo, capsys):
    cadastrar_direto("Ana", "ana@exemplo.com", amostra)
    api_falsa(RespostaFalsa(dados=amostra))
    resultado = pipeline.processar_cidade("Juiz de Fora,BR")
    assert (resultado.envio.simulados, resultado.envio.alertas) == (1, 6)
    assert contar("alertas_enviados") == 6


def test_sem_alertas_nao_envia(api_falsa, amostra, agora_fixo, capsys):
    cadastrar_direto("Ana", "ana@exemplo.com", amostra)
    api_falsa(RespostaFalsa(dados=amostra))
    resultado = pipeline.processar_cidade("Juiz de Fora,BR", enviar_alertas=False)
    assert resultado.envio.alertas == 0
    assert contar("alertas_enviados") == 0
    assert "MODO SIMULAÇÃO" not in capsys.readouterr().out


def test_historico_nao_usa_cache_nem_dispara_alertas(api_falsa, amostra, agora_fixo):
    cadastrar_direto("Ana", "ana@exemplo.com", amostra)
    falso = api_falsa(RespostaFalsa(dados=amostra), RespostaFalsa(dados=amostra))
    primeira = pipeline.processar_cidade("Juiz de Fora,BR", "2024-01-01", "2024-01-05")
    pipeline.processar_cidade("Juiz de Fora,BR", "2024-01-01", "2024-01-05")
    assert falso.call_count == 2
    assert primeira.caminho_json.name.startswith("juiz_de_fora_br_20240101-20240105_")
    assert contar("alertas_enviados") == 0


def test_historico_nao_contamina_o_cache_da_previsao(api_falsa, amostra):
    falso = api_falsa(RespostaFalsa(dados=amostra), RespostaFalsa(dados=amostra))
    pipeline.processar_cidade("Lima", "2024-01-01", "2024-01-05")
    resultado = pipeline.processar_cidade("Lima")
    assert resultado.usou_cache is False
    assert falso.call_count == 2


def test_erro_da_api_nao_grava_nada(api_falsa):
    api_falsa(RespostaFalsa(400, text=TEXTO_400))
    with pytest.raises(api_clima.CidadeInvalida):
        pipeline.processar_cidade("Atlantida")
    assert contar("cidades") == 0
    assert not list(config.DIR_JSON.glob("*.json"))


def test_resposta_cheia_de_nulos_passa_pelo_fluxo(api_falsa, agora_fixo, capsys):
    dados = {
        "resolvedAddress": "Lugar",
        "latitude": None,
        "longitude": None,
        "timezone": None,
        "queryCost": None,
        "currentConditions": None,
        "alerts": None,
        "days": [{"datetime": "2026-11-05", "tempmax": None, "preciptype": None, "severerisk": None}],
    }
    api_falsa(RespostaFalsa(dados=dados))
    resultado = pipeline.processar_cidade("Lugar")
    assert resultado.nome == "Lugar"
    assert contar("previsoes_diarias") == 1


# --- Lote ------------------------------------------------------------------
def test_todas_atualiza_so_cidades_com_usuarios(api_falsa, amostra, agora_fixo, capsys):
    cadastrar_direto("Ana", "ana@exemplo.com", amostra)
    with banco.abrir() as conn:
        banco.obter_ou_criar_cidade(conn, outra_cidade(amostra, "Sem Usuarios", 10.0), "Sem Usuarios")
    falso = api_falsa(RespostaFalsa(dados=amostra))
    lote = pipeline.processar_todas()
    assert falso.call_count == 1
    assert "Juiz%20de%20Fora,BR" in falso.call_args.args[0]
    assert len(lote.processadas) == 1
    assert lote.envio.alertas == 6


def test_todas_pausa_entre_cidades_chamadas_na_api(api_falsa, amostra, esperas, agora_fixo, capsys):
    a, b = outra_cidade(amostra, "A", 10.0), outra_cidade(amostra, "B", 20.0)
    cadastrar_direto("Ana", "ana@exemplo.com", a, "A")
    cadastrar_direto("Bia", "bia@exemplo.com", b, "B")
    api_falsa(RespostaFalsa(dados=a), RespostaFalsa(dados=b))
    pipeline.processar_todas()
    assert esperas == [config.PAUSA_ENTRE_CIDADES_S]  # só entre as duas, não no fim


def test_todas_nao_pausa_quando_vem_do_cache(api_falsa, amostra, esperas, agora_fixo, capsys):
    a, b = outra_cidade(amostra, "A", 10.0), outra_cidade(amostra, "B", 20.0)
    cadastrar_direto("Ana", "ana@exemplo.com", a, "A")
    cadastrar_direto("Bia", "bia@exemplo.com", b, "B")
    falso = api_falsa(RespostaFalsa(dados=a), RespostaFalsa(dados=b))
    pipeline.processar_todas()
    esperas.clear()
    pipeline.processar_todas()
    assert falso.call_count == 2
    assert esperas == []


def test_todas_continua_depois_de_falha_em_uma_cidade(api_falsa, amostra, agora_fixo, capsys):
    a, b = outra_cidade(amostra, "A", 10.0), outra_cidade(amostra, "B", 20.0)
    cadastrar_direto("Ana", "ana@exemplo.com", a, "A")
    cadastrar_direto("Bia", "bia@exemplo.com", b, "B")
    api_falsa(RespostaFalsa(400, text=TEXTO_400), RespostaFalsa(dados=b))
    lote = pipeline.processar_todas()
    assert [r.nome for r in lote.processadas] == ["B"]
    assert len(lote.falhas) == 1 and lote.falhas[0].startswith("A:")


def test_todas_para_de_chamar_a_api_depois_de_429(api_falsa, amostra, agora_fixo, capsys):
    a, b = outra_cidade(amostra, "A", 10.0), outra_cidade(amostra, "B", 20.0)
    cadastrar_direto("Ana", "ana@exemplo.com", a, "A")
    cadastrar_direto("Bia", "bia@exemplo.com", b, "B")
    falso = api_falsa(*[RespostaFalsa(429) for _ in range(4)])
    lote = pipeline.processar_todas()
    assert falso.call_count == 4  # as 4 tentativas de A; B nem é tentada
    assert lote.processadas == []
    assert len(lote.falhas) == 2
    assert "não processada" in lote.falhas[1]


def test_todas_sem_alertas(api_falsa, amostra, agora_fixo):
    cadastrar_direto("Ana", "ana@exemplo.com", amostra)
    api_falsa(RespostaFalsa(dados=amostra))
    pipeline.processar_todas(enviar_alertas=False)
    assert contar("alertas_enviados") == 0


# --- Importação ------------------------------------------------------------
def gravar(tmp_path, nome: str, dados) -> str:
    caminho = tmp_path / nome
    caminho.write_text(json.dumps(dados, ensure_ascii=False), encoding="utf-8")
    return str(caminho)


def test_importar_grava_no_banco_e_nao_envia_alertas(tmp_path, amostra, agora_fixo, capsys):
    cadastrar_direto("Ana", "ana@exemplo.com", amostra)
    nome, dias = pipeline.importar_json(gravar(tmp_path, "antigo_20240101_000000.json", amostra))
    assert (nome, dias) == ("Juiz de Fora, MG, Brasil", 15)
    assert contar("previsoes_diarias") == 15
    assert contar("alertas_enviados") == 0


def test_importar_duas_vezes_nao_duplica(tmp_path, amostra):
    caminho = gravar(tmp_path, "antigo_20240101_000000.json", amostra)
    pipeline.importar_json(caminho)
    pipeline.importar_json(caminho)
    assert contar("consultas") == 1
    assert contar("previsoes_diarias") == 15


def test_importar_json_antigo_nao_sobrescreve_previsao_nova(tmp_path, api_falsa, amostra):
    api_falsa(RespostaFalsa(dados=amostra))
    pipeline.processar_cidade("Juiz de Fora,BR")
    antigo = copy.deepcopy(amostra)
    antigo["days"][0]["tempmax"] = -99
    pipeline.importar_json(gravar(tmp_path, "antigo_20200101_000000.json", antigo))
    with banco.abrir() as conn:
        valor = conn.execute(
            "SELECT tempmax FROM previsoes_diarias WHERE data = ?",
            (amostra["days"][0]["datetime"],),
        ).fetchone()[0]
    assert valor == amostra["days"][0]["tempmax"]


@pytest.mark.parametrize("dados", [{"foo": 1}, {"address": "X", "days": "nao e lista"}, {"days": []}])
def test_importar_recusa_arquivo_que_nao_e_da_api(tmp_path, dados):
    with pytest.raises(pipeline.ErroArquivoJSON):
        pipeline.importar_json(gravar(tmp_path, "ruim.json", dados))


# --- Cadastro --------------------------------------------------------------
@pytest.mark.parametrize(
    ("nome", "email", "cidade"),
    [
        ("", "ana@exemplo.com", "Lima"),
        ("   ", "ana@exemplo.com", "Lima"),
        ("A" * 101, "ana@exemplo.com", "Lima"),
        ("Ana\nBcc: x@y.z", "ana@exemplo.com", "Lima"),
        ("Ana", "", "Lima"),
        ("Ana", "sem-arroba", "Lima"),
        ("Ana", "ana@sem-ponto", "Lima"),
        ("Ana", "a b@exemplo.com", "Lima"),
        ("Ana", "ana@exemplo.com\nBcc: x@y.z", "Lima"),
        ("Ana", "ana@exemplo.com", ""),
        ("Ana", "ana@exemplo.com", "C" * 121),
    ],
)
def test_cadastro_invalido_nao_chama_a_api(nome, email, cidade):
    with pytest.raises(pipeline.DadosInvalidos):
        pipeline.cadastrar_usuario(nome, email, cidade)  # o mock de sem_rede falharia
    assert contar("usuarios") == 0


def obter_token(email: str) -> str:
    with banco.abrir() as conn:
        return conn.execute("SELECT token FROM usuarios WHERE email = ?", (email,)).fetchone()[0]


def test_cadastro_pede_confirmacao_e_nao_envia_alertas(api_falsa, amostra, agora_fixo, capsys):
    api_falsa(RespostaFalsa(dados=amostra))
    resultado = pipeline.cadastrar_usuario(" Ana ", " ANA@Exemplo.com ", "Juiz de Fora,BR")
    assert resultado.cidade == "Juiz de Fora, MG, Brasil"
    assert (resultado.entrega.simulado, resultado.entrega.falha) == (True, None)
    assert contar("alertas_enviados") == 0
    with banco.abrir() as conn:
        linha = banco.listar_usuarios(conn)[0]
    assert (linha["nome"], linha["email"]) == ("Ana", "ana@exemplo.com")
    assert linha["confirmado_em"] is None
    saida = capsys.readouterr().out
    assert f"https://tempo.exemplo.com/confirmar/{obter_token('ana@exemplo.com')}" in saida
    assert "Chuvas Intensas" not in saida


def test_confirmar_envia_os_alertas_ativos_uma_vez(api_falsa, amostra, agora_fixo, capsys):
    falso = api_falsa(RespostaFalsa(dados=amostra))
    pipeline.cadastrar_usuario("Ana", "ana@exemplo.com", "Juiz de Fora,BR")
    capsys.readouterr()
    token = obter_token("ana@exemplo.com")

    primeira = pipeline.confirmar_cadastro(token)
    assert primeira.ja_confirmado is False
    assert (primeira.envio.simulados, primeira.envio.alertas) == (1, 6)
    assert "Chuvas Intensas" in capsys.readouterr().out
    assert contar("alertas_enviados") == 6
    assert falso.call_count == 1  # aproveitou o cache do cadastro

    segunda = pipeline.confirmar_cadastro(token)
    assert segunda.ja_confirmado is True
    assert segunda.envio.alertas == 0
    assert capsys.readouterr().out == ""


def test_confirmar_token_inexistente():
    assert pipeline.confirmar_cadastro("token-inexistente") is None


def test_confirmar_com_a_api_fora_mantem_a_confirmacao(api_falsa, amostra, agora_fixo, capsys, monkeypatch):
    api_falsa(RespostaFalsa(dados=amostra), *[RespostaFalsa(503) for _ in range(4)])
    pipeline.cadastrar_usuario("Ana", "ana@exemplo.com", "Juiz de Fora,BR")
    monkeypatch.setattr(config, "CACHE_MINUTOS", 0)  # força uma nova chamada à API
    resultado = pipeline.confirmar_cadastro(obter_token("ana@exemplo.com"))
    assert resultado.erro_alertas
    assert contar("alertas_enviados") == 0
    with banco.abrir() as conn:
        assert banco.listar_usuarios(conn)[0]["confirmado_em"] is not None


def test_usuario_pendente_fica_fora_dos_alertas_e_do_lote(api_falsa, amostra, agora_fixo, capsys):
    falso = api_falsa(RespostaFalsa(dados=amostra))
    pipeline.cadastrar_usuario("Ana", "ana@exemplo.com", "Juiz de Fora,BR")
    capsys.readouterr()
    lote = pipeline.processar_todas()
    assert lote.processadas == []
    assert falso.call_count == 1  # só a do cadastro
    resultado = pipeline.processar_cidade("Juiz de Fora,BR")
    assert resultado.envio.alertas == 0
    assert capsys.readouterr().out == ""


def test_falha_no_email_de_confirmacao_mantem_o_cadastro_pendente(api_falsa, amostra, smtp_falso):
    smtp_falso.send_message.side_effect = smtplib.SMTPException("fora do ar")
    api_falsa(RespostaFalsa(dados=amostra))
    resultado = pipeline.cadastrar_usuario("Ana", "ana@exemplo.com", "Juiz de Fora,BR")
    assert "fora do ar" in resultado.entrega.falha
    assert contar("usuarios") == 1


def test_reenviar_confirmacao(api_falsa, amostra, smtp_falso):
    api_falsa(RespostaFalsa(dados=amostra))
    resultado = pipeline.cadastrar_usuario("Ana", "ana@exemplo.com", "Juiz de Fora,BR")
    entrega = pipeline.reenviar_confirmacao(resultado.usuario_id)
    assert (entrega.simulado, entrega.falha) == (False, None)
    assert smtp_falso.send_message.call_count == 2


def test_reenviar_recusa_confirmado_e_inexistente(api_falsa, amostra, agora_fixo, capsys):
    api_falsa(RespostaFalsa(dados=amostra))
    resultado = pipeline.cadastrar_usuario("Ana", "ana@exemplo.com", "Juiz de Fora,BR")
    pipeline.confirmar_cadastro(obter_token("ana@exemplo.com"))
    assert pipeline.reenviar_confirmacao(resultado.usuario_id) is None
    assert pipeline.reenviar_confirmacao(999) is None


def test_descadastrar_remove_o_usuario_e_o_historico(api_falsa, amostra, agora_fixo, capsys):
    api_falsa(RespostaFalsa(dados=amostra))
    pipeline.cadastrar_usuario("Ana", "ana@exemplo.com", "Juiz de Fora,BR")
    token = obter_token("ana@exemplo.com")
    pipeline.confirmar_cadastro(token)
    assert pipeline.descadastrar(token) is True
    assert contar("usuarios") == 0
    assert contar("alertas_enviados") == 0
    assert pipeline.descadastrar(token) is False


def test_cadastro_une_grafias_diferentes_da_cidade(api_falsa, amostra, agora_fixo, capsys):
    curta = copy.deepcopy(amostra)
    curta.update(resolvedAddress="juiz de fora", address="juiz de fora", latitude=-21.7642, longitude=-43.3503)
    api_falsa(RespostaFalsa(dados=amostra), RespostaFalsa(dados=curta))
    a = pipeline.cadastrar_usuario("Ana", "ana@exemplo.com", "Juiz de Fora,BR")
    b = pipeline.cadastrar_usuario("Bia", "bia@exemplo.com", "juiz de fora")
    assert a.cidade == b.cidade == "Juiz de Fora, MG, Brasil"
    assert contar("cidades") == 1


def test_confirmacao_so_envia_alertas_ao_proprio_usuario(api_falsa, amostra, agora_fixo, capsys):
    api_falsa(RespostaFalsa(dados=amostra))
    pipeline.cadastrar_usuario("Ana", "ana@exemplo.com", "Juiz de Fora,BR")
    pipeline.confirmar_cadastro(obter_token("ana@exemplo.com"))
    pipeline.cadastrar_usuario("Bia", "bia@exemplo.com", "Juiz de Fora,BR")
    capsys.readouterr()
    resultado = pipeline.confirmar_cadastro(obter_token("bia@exemplo.com"))
    saida = capsys.readouterr().out
    assert resultado.envio.alertas == 6
    assert "bia@exemplo.com" in saida
    assert "ana@exemplo.com" not in saida


def test_cadastro_com_email_repetido_nao_chama_a_api(api_falsa, amostra, agora_fixo, capsys):
    falso = api_falsa(RespostaFalsa(dados=amostra))
    pipeline.cadastrar_usuario("Ana", "ana@exemplo.com", "Juiz de Fora,BR")
    with pytest.raises(banco.EmailDuplicado):
        pipeline.cadastrar_usuario("Outra", "ANA@exemplo.com", "Outra Cidade")
    assert falso.call_count == 1


def test_cadastro_com_cidade_invalida_nao_cria_usuario(api_falsa):
    api_falsa(RespostaFalsa(400, text=TEXTO_400))
    with pytest.raises(api_clima.CidadeInvalida):
        pipeline.cadastrar_usuario("Ana", "ana@exemplo.com", "Atlantida")
    assert contar("usuarios") == 0
