"""Testes de backup, rotação e restauração do banco."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

import pytest

import backup
import banco
import config
import main
import migracoes


def criar_dados(nome: str = "Ana") -> None:
    with banco.abrir() as conn:
        conn.execute(
            "INSERT INTO cidades (nome, consulta) VALUES (?, ?)", (f"Cidade de {nome}", nome)
        )


def nomes_das_cidades(caminho=None) -> list[str]:
    conn = sqlite3.connect(caminho or config.CAMINHO_BANCO)
    try:
        return [linha[0] for linha in conn.execute("SELECT nome FROM cidades ORDER BY nome")]
    finally:
        conn.close()


def test_backup_copia_os_dados_e_passa_na_integridade():
    criar_dados()
    destino = backup.criar()
    assert destino.parent == config.DIR_BACKUPS
    assert destino.name.endswith("_manual.db")
    assert nomes_das_cidades(destino) == ["Cidade de Ana"]
    assert not list(config.DIR_BACKUPS.glob("*.tmp"))


def test_backup_sem_banco_falha_com_mensagem():
    with pytest.raises(backup.ErroBackup, match="não existe"):
        backup.criar()


def test_dois_backups_no_mesmo_segundo_nao_se_sobrescrevem():
    criar_dados()
    primeiro, segundo = backup.criar(), backup.criar()
    assert primeiro != segundo
    assert primeiro.exists() and segundo.exists()


def test_rotacao_mantem_os_automaticos_mais_novos_e_todos_os_manuais(monkeypatch):
    criar_dados()
    monkeypatch.setattr(config, "BACKUPS_MANTIDOS", 2)
    manual = backup.criar()
    automaticos = [backup.criar("diario") for _ in range(4)]
    restantes = {i.caminho for i in backup.listar()}
    assert manual in restantes
    assert set(automaticos[-2:]) <= restantes
    assert not set(automaticos[:2]) & restantes


def test_backup_diario_respeita_o_intervalo():
    criar_dados()
    assert backup.criar_se_necessario(horas=24) is not None
    assert backup.criar_se_necessario(horas=24) is None
    assert backup.criar_se_necessario(horas=0) is not None


def test_backup_diario_sem_banco_nao_faz_nada():
    assert backup.criar_se_necessario() is None


def test_restaurar_volta_ao_estado_do_backup_e_guarda_o_atual():
    criar_dados("Ana")
    copia = backup.criar()
    criar_dados("Bia")
    anterior = backup.restaurar(copia)
    assert nomes_das_cidades() == ["Cidade de Ana"]
    assert "pre_restauracao" in anterior.name
    assert nomes_das_cidades(anterior) == ["Cidade de Ana", "Cidade de Bia"]


def test_restaurar_recusa_arquivo_corrompido(tmp_path):
    criar_dados()
    falso = tmp_path / "falso.db"
    falso.write_bytes(b"isto nao e um banco" * 100)
    with pytest.raises(backup.ErroBackup):
        backup.restaurar(falso)
    assert nomes_das_cidades() == ["Cidade de Ana"]


def test_restaurar_recusa_esquema_mais_novo(tmp_path):
    criar_dados()
    futuro = tmp_path / "futuro.db"
    conn = sqlite3.connect(futuro)
    conn.execute(f"PRAGMA user_version = {migracoes.VERSAO_ATUAL + 1}")
    conn.close()
    with pytest.raises(backup.ErroBackup, match="mais nova"):
        backup.restaurar(futuro)


def test_restaurar_backup_de_versao_antiga_migra_ao_abrir(tmp_path):
    antigo = tmp_path / "antigo.db"
    conn = sqlite3.connect(antigo)
    for comando in migracoes.MIGRACOES[0].ida:
        conn.execute(comando)
    conn.execute("INSERT INTO cidades (nome, consulta) VALUES ('Lima, Peru', 'Lima')")
    conn.commit()
    conn.close()
    backup.restaurar(antigo)
    with banco.abrir() as conn:
        assert migracoes.versao(conn) == migracoes.VERSAO_ATUAL
        assert conn.execute("SELECT nome FROM cidades").fetchone()[0] == "Lima, Peru"


# --- Linha de comando ------------------------------------------------------
def test_cli_backup(capsys):
    criar_dados()
    assert main.main(["--backup"]) == 0
    assert "Backup criado" in capsys.readouterr().out
    assert len(backup.listar()) == 1


def test_cli_restaurar_exige_confirmacao(capsys):
    criar_dados("Ana")
    copia = backup.criar()
    criar_dados("Bia")
    assert main.main(["--restaurar", str(copia)]) == 2
    assert "--confirmar" in capsys.readouterr().err
    assert nomes_das_cidades() == ["Cidade de Ana", "Cidade de Bia"]
    assert main.main(["--restaurar", str(copia), "--confirmar"]) == 0
    assert nomes_das_cidades() == ["Cidade de Ana"]


def test_cli_restaurar_arquivo_inexistente(capsys, tmp_path):
    criar_dados()
    assert main.main(["--restaurar", str(tmp_path / "nao.db"), "--confirmar"]) == 1
    assert "não encontrado" in capsys.readouterr().err


def test_cli_reverter_esquema_exige_confirmacao_e_faz_backup(capsys):
    criar_dados()
    assert main.main(["--reverter-esquema", "1"]) == 2
    conn = sqlite3.connect(config.CAMINHO_BANCO)
    assert migracoes.versao(conn) == migracoes.VERSAO_ATUAL
    conn.close()
    assert main.main(["--reverter-esquema", "1", "--confirmar"]) == 0
    conn = sqlite3.connect(config.CAMINHO_BANCO)
    assert migracoes.versao(conn) == 1
    conn.close()
    assert any("pre_reversao" in i.motivo for i in backup.listar())


def test_cli_reverter_sem_banco_nao_cria_arquivo(capsys):
    assert main.main(["--reverter-esquema", "1", "--confirmar"]) == 1
    assert not config.CAMINHO_BANCO.exists()


def test_todas_faz_backup_diario(api_falsa, amostra, capsys):
    criar_dados()
    assert main.main(["--todas"]) == 0
    assert [i.motivo for i in backup.listar()] == ["diario"]
    assert main.main(["--todas"]) == 0  # no mesmo dia, não repete
    assert len(backup.listar()) == 1


def test_listar_ignora_arquivos_de_outro_formato():
    criar_dados()
    config.DIR_BACKUPS.mkdir(parents=True, exist_ok=True)
    (config.DIR_BACKUPS / "teste_qualquer.db").write_bytes(b"")
    (config.DIR_BACKUPS / "outro.txt").write_text("x")
    backup.criar("diario")
    assert [i.motivo for i in backup.listar()] == ["diario"]


def test_ultimo_e_o_mais_novo_pela_data_do_nome():
    criar_dados()
    atual = backup.criar("diario")
    tres_dias = (datetime.now() - timedelta(days=3)).strftime(backup.FORMATO_CARIMBO)
    velho = atual.with_name(f"{config.CAMINHO_BANCO.stem}_{tres_dias}_diario.db")
    velho.write_bytes(atual.read_bytes())
    assert backup.ultimo().caminho == atual
    assert [i.caminho for i in backup.listar()] == [atual, velho]
