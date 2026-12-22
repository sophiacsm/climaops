"""Testes de execuções, logs estruturados, saúde e retenção."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone

import pytest

import backup
import banco
import config
import execucoes
import main
import registro
import retencao
import saude
from conftest import RespostaFalsa


def ultima_execucao() -> dict:
    with banco.abrir() as conn:
        return dict(conn.execute("SELECT * FROM execucoes ORDER BY id DESC LIMIT 1").fetchone())


def cadastrar(amostra, email="ana@exemplo.com", confirmado=True, criado_em=None) -> int:
    with banco.abrir() as conn:
        cidade = banco.obter_ou_criar_cidade(conn, amostra, "Juiz de Fora,BR")
        usuario = banco.adicionar_usuario(conn, "Ana", email, cidade, confirmado)
        if criado_em:
            conn.execute("UPDATE usuarios SET criado_em = ? WHERE id = ?", (criado_em, usuario))
        return usuario


# --- Execuções ---------------------------------------------------------------
def test_comando_de_cidade_registra_execucao_com_contadores(api_falsa, amostra, capsys):
    api_falsa(RespostaFalsa(dados=amostra))
    assert main.main(["--sem-alertas"]) == 0
    execucao = ultima_execucao()
    assert execucao["comando"] == "cidade"
    assert execucao["status"] == "sucesso"
    assert (execucao["cidades_ok"], execucao["requisicoes_api"], execucao["usos_cache"]) == (1, 1, 0)
    assert execucao["finalizada_em"] and execucao["versao_app"] == config.VERSAO


def test_todas_com_uma_cidade_falhando_fica_parcial(api_falsa, amostra, agora_fixo, capsys):
    import copy

    cadastrar(amostra)
    outra = copy.deepcopy(amostra)
    outra.update(resolvedAddress="Lima, Peru", address="Lima", latitude=-12.0, longitude=-77.0)
    with banco.abrir() as conn:
        cidade = banco.obter_ou_criar_cidade(conn, outra, "Lima")
        banco.adicionar_usuario(conn, "Bia", "bia@exemplo.com", cidade, confirmado=True)
    texto = "Bad API Request:No valid locations could be determined from the input"
    api_falsa(RespostaFalsa(dados=amostra), RespostaFalsa(400, text=texto))
    assert main.main(["--todas"]) == 1
    execucao = ultima_execucao()
    assert execucao["status"] == "parcial"
    assert (execucao["cidades_ok"], execucao["cidades_falha"]) == (1, 1)
    assert "Lima" in execucao["detalhes"]


def test_excecao_marca_falha_e_propaga():
    with pytest.raises(RuntimeError):
        with execucoes.registrar("teste"):
            raise RuntimeError("quebrou")
    execucao = ultima_execucao()
    assert execucao["status"] == "falha"
    assert "RuntimeError: quebrou" in execucao["detalhes"]


def test_contar_fora_de_execucao_nao_faz_nada():
    execucoes.contar(emails=1)  # não levanta


def test_contador_desconhecido_e_recusado():
    with execucoes.registrar("teste"):
        with pytest.raises(ValueError):
            execucoes.contar(inexistente=1)


def test_detalhes_sao_sanitizados():
    with execucoes.registrar("teste"):
        execucoes.anotar("falha para joana.silva@exemplo.com em /confirmar/abcDEF123_-")
    detalhes = ultima_execucao()["detalhes"]
    assert "joana.silva@" not in detalhes and "abcDEF123" not in detalhes
    assert "j***@exemplo.com" in detalhes


# --- Logs ------------------------------------------------------------------
@pytest.mark.parametrize(
    ("texto", "proibido", "esperado"),
    [
        ("para ana.souza@exemplo.com.br", "ana.souza", "a***@exemplo.com.br"),
        ("https://x/descadastrar/Tok_en-123", "Tok_en-123", "/descadastrar/***"),
        ("GET /timeline?key=ABC123&lang=pt", "ABC123", "key=***"),
    ],
)
def test_sanitizar(texto, proibido, esperado):
    limpo = registro.sanitizar(texto)
    assert proibido not in limpo
    assert esperado in limpo


def test_sanitizar_remove_segredos_do_config(monkeypatch):
    monkeypatch.setattr(config, "SMTP_SENHA", "s3gr3d0-smtp")
    assert "s3gr3d0" not in registro.sanitizar("login falhou com s3gr3d0-smtp")


def test_logs_em_json_com_id_da_execucao(api_falsa, amostra, capsys):
    api_falsa(RespostaFalsa(dados=amostra))
    assert main.main(["--sem-alertas"]) == 0
    linhas = (config.DIR_LOGS / "cli.log").read_text(encoding="utf-8").splitlines()
    eventos = [json.loads(linha) for linha in linhas]
    uid = ultima_execucao()["uid"]
    assert any(e["mensagem"].startswith("Execução iniciada") and e["execucao"] == uid for e in eventos)
    assert all({"ts", "nivel", "origem", "mensagem"} <= e.keys() for e in eventos)


def test_log_de_excecao_nao_expoe_email(caplog):
    import logging

    registro.configurar("teste")
    try:
        raise ValueError("destinatário maria@exemplo.com recusado")
    except ValueError:
        logging.getLogger("climaops.teste").exception("Falha no envio")
    registro.encerrar()
    texto = (config.DIR_LOGS / "teste.log").read_text(encoding="utf-8")
    assert "maria@" not in texto
    assert "ValueError" in texto


def test_rotacao_de_logs(monkeypatch):
    import logging

    monkeypatch.setattr(config, "LOG_TAMANHO_MAXIMO", 2000)
    registro.configurar("rotacao")
    for i in range(100):
        logging.getLogger("climaops.teste").info("linha %s %s", i, "x" * 50)
    registro.encerrar()
    arquivos = list(config.DIR_LOGS.glob("rotacao.log*"))
    assert 1 < len(arquivos) <= config.LOG_ARQUIVOS_MANTIDOS + 1


# --- Saúde -----------------------------------------------------------------
def test_saude_de_banco_novo_pede_atencao():
    rel = saude.relatorio()
    assert rel["status"] == saude.ATENCAO
    assert rel["banco"]["versao_esquema"] == rel["banco"]["versao_esperada"]
    assert any("Nenhuma execução" in p for p in rel["problemas"])
    assert any("backup" in p for p in rel["problemas"])


def test_saude_ok_depois_de_todas_com_sucesso(api_falsa, amostra, agora_fixo, capsys):
    cadastrar(amostra)
    api_falsa(RespostaFalsa(dados=amostra))
    assert main.main(["--todas"]) == 0
    rel = saude.relatorio()
    assert rel["problemas"] == []
    assert rel["status"] == saude.OK
    assert rel["execucoes"]["ultima_lote"]["status"] == "sucesso"
    assert rel["api"]["hoje"]["downloads_ok"] == 1
    assert rel["dados"][0]["desatualizada"] is False


def test_saude_aponta_dados_desatualizados(amostra):
    cadastrar(amostra)
    antigo = (datetime.now() - timedelta(hours=config.DADOS_DESATUALIZADOS_HORAS + 1)).isoformat(timespec="seconds")
    with banco.abrir() as conn:
        banco.registrar_consulta(conn, 1, "velho.json", 1, antigo)
    rel = saude.relatorio()
    assert rel["dados"][0]["desatualizada"] is True
    assert any("desatualizados" in p for p in rel["problemas"])


def test_saude_aponta_api_suspensa_e_pouco_disco(monkeypatch):
    import consumo

    consumo.suspender()
    monkeypatch.setattr(config, "DISCO_MINIMO_MB", 10**12)
    rel = saude.relatorio()
    assert rel["api"]["suspensa_ate"]
    assert any("suspensas" in p for p in rel["problemas"])
    assert any("Pouco espaço" in p for p in rel["problemas"])


def test_saude_com_banco_inacessivel_e_erro(monkeypatch, tmp_path):
    pasta = tmp_path / "pasta_no_lugar_do_banco"
    pasta.mkdir()
    monkeypatch.setattr(config, "CAMINHO_BANCO", pasta)
    rel = saude.relatorio()
    assert rel["status"] == saude.ERRO
    assert saude.resumo_publico(rel).keys() == {"aplicacao", "versao", "status", "verificado_em"}


def test_cli_saude(capsys):
    assert main.main(["--saude"]) == 0
    saida = capsys.readouterr().out
    assert f"{config.NOME_APP} {config.VERSAO}" in saida
    assert "Banco: esquema" in saida


# --- Retenção --------------------------------------------------------------
def criar_json_antigo(dias: int) -> os.PathLike:
    config.DIR_JSON.mkdir(parents=True, exist_ok=True)
    carimbo = (datetime.now() - timedelta(days=dias)).strftime("%Y%m%d_%H%M%S")
    caminho = config.DIR_JSON / f"lima_{carimbo}.json"
    caminho.write_text("{}", encoding="utf-8")
    return caminho


def test_limpar_sem_confirmar_so_mostra(amostra, capsys):
    antigo = criar_json_antigo(config.RETENCAO_JSON_DIAS + 5)
    criado = (datetime.now() - timedelta(days=config.RETENCAO_PENDENTES_DIAS + 1)).isoformat(timespec="seconds")
    cadastrar(amostra, "pendente@exemplo.com", confirmado=False, criado_em=criado)
    assert main.main(["--limpar"]) == 0
    saida = capsys.readouterr().out
    assert "1 arquivo(s) JSON" in saida and "1 cadastro(s) não confirmado(s)" in saida
    assert "Nada foi removido" in saida
    assert antigo.exists()
    with banco.abrir() as conn:
        assert conn.execute("SELECT COUNT(*) FROM usuarios").fetchone()[0] == 1


def test_limpar_confirmado_remove_so_o_vencido_e_faz_backup(amostra, capsys):
    antigo = criar_json_antigo(config.RETENCAO_JSON_DIAS + 5)
    recente = criar_json_antigo(1)
    velho = (datetime.now() - timedelta(days=config.RETENCAO_PENDENTES_DIAS + 1)).isoformat(timespec="seconds")
    cadastrar(amostra, "pendente.velho@exemplo.com", confirmado=False, criado_em=velho)
    cadastrar(amostra, "pendente.novo@exemplo.com", confirmado=False)
    cadastrar(amostra, "confirmado.velho@exemplo.com", confirmado=True, criado_em=velho)
    with banco.abrir() as conn:
        usuario = conn.execute("SELECT id FROM usuarios WHERE email LIKE 'confirmado%'").fetchone()[0]
        alerta_antigo = (datetime.now() - timedelta(days=config.RETENCAO_ALERTAS_DIAS + 1)).isoformat(timespec="seconds")
        conn.execute(
            "INSERT INTO alertas_enviados (usuario_id, data_ref, tipo, enviado_em) VALUES (?, '2020-01-01', 'calor', ?)",
            (usuario, alerta_antigo),
        )
        banco.registrar_alerta(conn, usuario, "2026-12-22", "chuva", "x", False)
    assert main.main(["--limpar", "--confirmar"]) == 0
    assert not antigo.exists() and recente.exists()
    with banco.abrir() as conn:
        emails = {linha[0] for linha in conn.execute("SELECT email FROM usuarios")}
        tipos = {linha[0] for linha in conn.execute("SELECT tipo FROM alertas_enviados")}
    assert emails == {"pendente.novo@exemplo.com", "confirmado.velho@exemplo.com"}
    assert tipos == {"chuva"}
    assert [i.motivo for i in backup.listar()] == ["pre_limpeza"]


def test_limpar_sem_nada_vencido_nao_faz_backup(capsys):
    assert main.main(["--limpar", "--confirmar"]) == 0
    assert "Nada a remover" in capsys.readouterr().out
    assert backup.listar() == []


def test_plano_conta_execucoes_e_uso_antigos():
    antigo = datetime.now() - timedelta(days=400)
    with banco.abrir() as conn:
        conn.execute(
            "INSERT INTO execucoes (uid, comando, status, iniciada_em) VALUES ('x', 'todas', 'sucesso', ?)",
            (antigo.astimezone(timezone.utc).isoformat(timespec="seconds"),),
        )
        conn.execute("INSERT INTO uso_api (dia, requisicoes) VALUES (?, 3)", (antigo.date().isoformat(),))
    plano = retencao.planejar()
    assert (plano.execucoes, plano.uso_api) == (1, 1)


@pytest.mark.parametrize(
    ("texto", "esperado"),
    [
        ("2026-12-22T03:22:10+00:00", datetime(2026, 12, 22, 3, 22, 10, tzinfo=timezone.utc)),
        ("2026-12-22T00:22:10", datetime(2026, 12, 22, 0, 22, 10).astimezone()),
    ],
)
def test_hora_local_converte_utc_e_aceita_hora_sem_fuso(texto, esperado):
    assert saude.hora_local(texto) == esperado.astimezone().strftime("%d/%m/%Y %H:%M")


def test_hora_local_de_valor_vazio_ou_invalido():
    assert saude.hora_local(None) == saude.hora_local("nao-e-data") == "—"
