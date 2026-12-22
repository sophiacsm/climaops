"""Testes das migrações versionadas e do backup automático antes delas."""

from __future__ import annotations

import sqlite3

import pytest

import backup
import banco
import config
import migracoes

TABELAS_V2 = {"travas", "execucoes", "uso_api", "estado_sistema"}


def tabelas(conn: sqlite3.Connection) -> set[str]:
    return {
        linha[0] for linha in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        )
    }


def criar_banco_antigo() -> None:
    """Banco como o da versão anterior: esquema original, user_version 0 e dados."""
    conn = sqlite3.connect(config.CAMINHO_BANCO)
    for comando in migracoes.MIGRACOES[0].ida:
        conn.execute(comando)
    conn.execute(
        "INSERT INTO cidades (nome, consulta, latitude, longitude, timezone) "
        "VALUES ('Juiz de Fora, MG, Brasil', 'Juiz de Fora,BR', -21.7654, -43.3487, 'America/Sao_Paulo')"
    )
    conn.execute(
        "INSERT INTO previsoes_diarias (cidade_id, data, tempmax, coletado_em) "
        "VALUES (1, '2026-12-03', 29.5, '2026-12-03T19:13:40')"
    )
    conn.execute(
        "INSERT INTO usuarios (nome, email, cidade_id, criado_em, token, confirmado_em) "
        "VALUES ('Ana', 'ana@exemplo.com', 1, '2026-12-01T10:00:00', 'tok', '2026-12-01T10:05:00')"
    )
    conn.commit()
    conn.close()


def test_banco_novo_nasce_na_versao_atual_sem_backup():
    with banco.abrir() as conn:
        assert migracoes.versao(conn) == migracoes.VERSAO_ATUAL
        assert TABELAS_V2 <= tabelas(conn)
    assert backup.listar() == []


def test_banco_antigo_e_migrado_sem_perder_dados():
    criar_banco_antigo()
    with banco.abrir() as conn:
        assert migracoes.versao(conn) == migracoes.VERSAO_ATUAL
        assert TABELAS_V2 <= tabelas(conn)
        assert conn.execute("SELECT tempmax FROM previsoes_diarias").fetchone()[0] == 29.5
        assert conn.execute("SELECT email FROM usuarios").fetchone()[0] == "ana@exemplo.com"
        assert conn.execute("SELECT nome FROM cidades").fetchone()[0] == "Juiz de Fora, MG, Brasil"


def test_backup_antes_da_migracao_guarda_o_estado_anterior():
    criar_banco_antigo()
    with banco.abrir():
        pass
    copias = backup.listar()
    assert len(copias) == 1
    assert copias[0].motivo == f"pre_migracao_v0_v{migracoes.VERSAO_ATUAL}"
    antigo = sqlite3.connect(copias[0].caminho)
    assert migracoes.versao(antigo) == 0
    assert antigo.execute("SELECT COUNT(*) FROM usuarios").fetchone()[0] == 1
    assert not TABELAS_V2 & tabelas(antigo)
    antigo.close()


def test_abrir_de_novo_nao_migra_nem_copia_outra_vez():
    criar_banco_antigo()
    for _ in range(3):
        with banco.abrir():
            pass
    assert len(backup.listar()) == 1


def test_migracao_com_erro_desfaz_tudo(monkeypatch):
    criar_banco_antigo()
    quebrada = migracoes.Migracao(
        2, "quebrada", ("CREATE TABLE travas (nome TEXT)", "ISTO NAO E SQL"), None
    )
    monkeypatch.setattr(migracoes, "MIGRACOES", (migracoes.MIGRACOES[0], quebrada))
    monkeypatch.setattr(migracoes, "VERSAO_ATUAL", 2)
    with pytest.raises(sqlite3.OperationalError):
        banco.conectar()
    conn = sqlite3.connect(config.CAMINHO_BANCO)
    assert migracoes.versao(conn) == 0
    assert "travas" not in tabelas(conn)
    assert conn.execute("SELECT COUNT(*) FROM usuarios").fetchone()[0] == 1
    conn.close()


def test_reverter_remove_as_tabelas_novas_e_volta_a_versao():
    with banco.abrir():
        pass
    conn = sqlite3.connect(config.CAMINHO_BANCO)
    assert migracoes.reverter(conn, 1) == list(range(migracoes.VERSAO_ATUAL, 1, -1))
    assert migracoes.versao(conn) == 1
    assert not TABELAS_V2 & tabelas(conn)
    assert "cidades" in tabelas(conn)
    conn.close()
    with banco.abrir() as conn:  # a versão atual da aplicação migra de novo
        assert migracoes.versao(conn) == migracoes.VERSAO_ATUAL


@pytest.mark.parametrize("alvo", [0, migracoes.VERSAO_ATUAL, 99])
def test_reverter_recusa_alvo_invalido(alvo):
    with banco.abrir():
        pass
    conn = sqlite3.connect(config.CAMINHO_BANCO)
    with pytest.raises(migracoes.ErroMigracao):
        migracoes.reverter(conn, alvo)
    assert migracoes.versao(conn) == migracoes.VERSAO_ATUAL
    conn.close()


def test_versoes_sao_sequenciais():
    versoes = [m.versao for m in migracoes.MIGRACOES]
    assert versoes == list(range(1, len(versoes) + 1))
    assert migracoes.VERSAO_ATUAL == versoes[-1]
