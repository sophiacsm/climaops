"""Testes do banco: esquema, upserts, união de cidades, usuários e dump SQL."""

from __future__ import annotations

import sqlite3

import pytest

import banco
import config


def contar(conn: sqlite3.Connection, tabela: str) -> int:
    return conn.execute(f"SELECT COUNT(*) FROM {tabela}").fetchone()[0]


def resposta(nome: str, latitude: float | None, longitude: float | None) -> dict:
    return {"resolvedAddress": nome, "latitude": latitude, "longitude": longitude, "days": []}


# --- Esquema ---------------------------------------------------------------
def test_tabelas_criadas(conn):
    nomes = {
        linha[0]
        for linha in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    assert {"cidades", "consultas", "previsoes_diarias", "usuarios", "alertas_enviados"} <= nomes


def test_foreign_keys_ligadas(conn):
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO consultas (cidade_id, arquivo_json, consultado_em) VALUES (999, 'x', 'y')"
        )


# --- Upsert de previsões ---------------------------------------------------
def test_upsert_nao_duplica_dias(conn, cidade_id, amostra):
    banco.upsert_previsoes(conn, cidade_id, amostra["days"], "2026-11-05T10:00:00")
    banco.upsert_previsoes(conn, cidade_id, amostra["days"], "2026-11-05T11:00:00")
    assert contar(conn, "previsoes_diarias") == 15


def test_upsert_atualiza_com_dado_mais_novo(conn, cidade_id):
    banco.upsert_previsoes(conn, cidade_id, [{"datetime": "2026-11-05", "tempmax": 20}], "2026-11-05T10:00:00")
    banco.upsert_previsoes(conn, cidade_id, [{"datetime": "2026-11-05", "tempmax": 30}], "2026-11-05T11:00:00")
    linha = conn.execute("SELECT tempmax, coletado_em FROM previsoes_diarias").fetchone()
    assert tuple(linha) == (30, "2026-11-05T11:00:00")


def test_upsert_nao_deixa_dado_antigo_sobrescrever_o_novo(conn, cidade_id):
    banco.upsert_previsoes(conn, cidade_id, [{"datetime": "2026-11-05", "tempmax": 30}], "2026-11-05T11:00:00")
    banco.upsert_previsoes(conn, cidade_id, [{"datetime": "2026-11-05", "tempmax": -99}], "2020-01-01T00:00:00")
    assert conn.execute("SELECT tempmax FROM previsoes_diarias").fetchone()[0] == 30


def test_upsert_aceita_nulos(conn, cidade_id):
    dia = {"datetime": "2026-11-05", "tempmax": None, "preciptype": None, "severerisk": None}
    banco.upsert_previsoes(conn, cidade_id, [dia], "2026-11-05T10:00:00")
    linha = conn.execute("SELECT tempmax, preciptype, severerisk, temp FROM previsoes_diarias").fetchone()
    assert tuple(linha) == (None, None, None, None)


@pytest.mark.parametrize(
    ("valor", "esperado"),
    [(["rain", "snow"], "rain,snow"), (["rain"], "rain"), ([], None), (None, None)],
)
def test_preciptype_vira_texto(conn, cidade_id, valor, esperado):
    banco.upsert_previsoes(conn, cidade_id, [{"datetime": "2026-11-05", "preciptype": valor}], "x")
    assert conn.execute("SELECT preciptype FROM previsoes_diarias").fetchone()[0] == esperado


def test_upsert_ignora_dia_sem_data(conn, cidade_id):
    total = banco.upsert_previsoes(conn, cidade_id, [{"tempmax": 10}, {"datetime": None}], "x")
    assert total == 0
    assert contar(conn, "previsoes_diarias") == 0


def test_mesmo_arquivo_nao_duplica_consulta(conn, amostra):
    banco.salvar_resposta(conn, amostra, "Juiz de Fora,BR", "a.json", "2026-11-05T10:00:00")
    banco.salvar_resposta(conn, amostra, "Juiz de Fora,BR", "a.json", "2026-11-05T10:00:00")
    assert contar(conn, "consultas") == 1
    assert contar(conn, "cidades") == 1
    assert contar(conn, "previsoes_diarias") == 15


def test_consulta_guarda_o_query_cost(conn, amostra):
    banco.salvar_resposta(conn, amostra, "Juiz de Fora,BR", "a.json", "2026-11-05T10:00:00")
    assert conn.execute("SELECT query_cost FROM consultas").fetchone()[0] == amostra["queryCost"]


# --- União de cidades ------------------------------------------------------
# Coordenadas reais devolvidas pela API para as duas grafias.
CURTA = resposta("juiz de fora", -21.7642, -43.3503)
COMPLETA = resposta("Juiz de Fora, MG, Brasil", -21.7654, -43.3487)


def test_grafias_diferentes_viram_a_mesma_cidade(conn):
    primeira = banco.obter_ou_criar_cidade(conn, CURTA, "juiz de fora")
    segunda = banco.obter_ou_criar_cidade(conn, COMPLETA, "Juiz de Fora,BR")
    assert primeira == segunda
    assert contar(conn, "cidades") == 1


def test_nome_mais_completo_substitui_o_curto(conn):
    cidade = banco.obter_ou_criar_cidade(conn, CURTA, "juiz de fora")
    banco.obter_ou_criar_cidade(conn, COMPLETA, "Juiz de Fora,BR")
    linha = banco.obter_cidade(conn, cidade)
    assert linha["nome"] == "Juiz de Fora, MG, Brasil"
    assert linha["consulta"] == "Juiz de Fora,BR"


def test_nome_curto_nao_substitui_o_completo(conn):
    cidade = banco.obter_ou_criar_cidade(conn, COMPLETA, "Juiz de Fora,BR")
    banco.obter_ou_criar_cidade(conn, CURTA, "juiz de fora")
    linha = banco.obter_cidade(conn, cidade)
    assert linha["nome"] == "Juiz de Fora, MG, Brasil"
    assert linha["consulta"] == "Juiz de Fora,BR"


def test_cidades_distantes_continuam_separadas(conn):
    juiz_de_fora = banco.obter_ou_criar_cidade(conn, COMPLETA, "Juiz de Fora,BR")
    matias = banco.obter_ou_criar_cidade(
        conn, resposta("Matias Barbosa, MG, Brasil", -21.8686, -43.3189), "Matias Barbosa"
    )
    assert juiz_de_fora != matias
    assert contar(conn, "cidades") == 2


def test_raio_e_configuravel(conn, monkeypatch):
    monkeypatch.setattr(config, "RAIO_MESMA_CIDADE_KM", 0.1)  # as grafias estão a 212 m
    banco.obter_ou_criar_cidade(conn, CURTA, "juiz de fora")
    banco.obter_ou_criar_cidade(conn, COMPLETA, "Juiz de Fora,BR")
    assert contar(conn, "cidades") == 2


def test_cidade_sem_coordenadas_usa_so_o_nome(conn):
    primeira = banco.obter_ou_criar_cidade(conn, resposta("Lugar", None, None), "Lugar")
    segunda = banco.obter_ou_criar_cidade(conn, resposta("Lugar", None, None), "Lugar")
    outra = banco.obter_ou_criar_cidade(conn, resposta("Outro", None, None), "Outro")
    assert primeira == segunda != outra


def test_sem_resolved_address_usa_a_consulta(conn):
    cidade = banco.obter_ou_criar_cidade(conn, {"resolvedAddress": None}, "Lima")
    assert banco.obter_cidade(conn, cidade)["nome"] == "Lima"


def test_distancia_km_conhecida():
    # Um grau de latitude mede cerca de 111 km.
    assert banco.distancia_km(0, 0, 1, 0) == pytest.approx(111.2, abs=0.2)


# --- Usuários --------------------------------------------------------------
def test_email_duplicado_mesmo_com_maiusculas(conn, cidade_id):
    banco.adicionar_usuario(conn, "Ana", "ana@exemplo.com", cidade_id)
    with pytest.raises(banco.EmailDuplicado):
        banco.adicionar_usuario(conn, "Outra Ana", "ANA@exemplo.com", cidade_id)


def test_usuario_exige_cidade_existente(conn):
    with pytest.raises(sqlite3.IntegrityError):  # e não EmailDuplicado
        banco.adicionar_usuario(conn, "Ana", "ana@exemplo.com", 999)


def test_listar_usuarios_traz_o_nome_da_cidade(conn, usuario):
    linha = banco.listar_usuarios(conn)[0]
    assert linha["email"] == "ana@exemplo.com"
    assert linha["cidade"] == "Juiz de Fora, MG, Brasil"


def test_cidades_com_usuarios_ignora_as_vazias(conn, usuario):
    banco.obter_ou_criar_cidade(conn, resposta("Sem Usuarios", 10.0, 10.0), "Sem Usuarios")
    assert [c["nome"] for c in banco.cidades_com_usuarios(conn)] == ["Juiz de Fora, MG, Brasil"]


def test_novo_usuario_fica_pendente_e_tem_token_unico(conn, cidade_id):
    a = banco.obter_usuario(conn, banco.adicionar_usuario(conn, "Ana", "ana@exemplo.com", cidade_id))
    b = banco.obter_usuario(conn, banco.adicionar_usuario(conn, "Bia", "bia@exemplo.com", cidade_id))
    assert a["confirmado_em"] is None
    assert len(a["token"]) >= 32
    assert a["token"] != b["token"]


def test_pendente_nao_recebe_alertas_nem_gera_atualizacao(conn, cidade_id):
    usuario_id = banco.adicionar_usuario(conn, "Ana", "ana@exemplo.com", cidade_id)
    assert banco.usuarios_da_cidade(conn, cidade_id) == []
    assert banco.cidades_com_usuarios(conn) == []
    assert banco.confirmar_usuario(conn, usuario_id) is True
    assert [u["id"] for u in banco.usuarios_da_cidade(conn, cidade_id)] == [usuario_id]
    assert len(banco.cidades_com_usuarios(conn)) == 1


def test_confirmar_duas_vezes_nao_altera_a_primeira_data(conn, cidade_id):
    usuario_id = banco.adicionar_usuario(conn, "Ana", "ana@exemplo.com", cidade_id)
    banco.confirmar_usuario(conn, usuario_id)
    data = banco.obter_usuario(conn, usuario_id)["confirmado_em"]
    assert banco.confirmar_usuario(conn, usuario_id) is False
    assert banco.obter_usuario(conn, usuario_id)["confirmado_em"] == data


def test_usuario_por_token(conn, usuario):
    assert banco.usuario_por_token(conn, usuario["token"])["id"] == usuario["id"]
    assert banco.usuario_por_token(conn, "token-inexistente") is None


def test_remover_usuario_apaga_os_alertas_em_cascata(conn, usuario):
    banco.registrar_alerta(conn, usuario["id"], "2026-11-05", "calor", "m", False)
    assert banco.remover_usuario(conn, usuario["id"]) is True
    assert contar(conn, "usuarios") == 0
    assert contar(conn, "alertas_enviados") == 0


def test_remover_usuario_inexistente(conn):
    assert banco.remover_usuario(conn, 999) is False


# --- Controle de alertas ---------------------------------------------------
def test_alerta_repetido_nao_gera_outra_linha(conn, usuario):
    banco.registrar_alerta(conn, usuario["id"], "2026-11-05", "calor", "m", False)
    banco.registrar_alerta(conn, usuario["id"], "2026-11-05", "calor", "m", False)
    assert contar(conn, "alertas_enviados") == 1


def test_unique_impede_duplicar_alerta_direto_no_banco(conn, usuario):
    sql = (
        "INSERT INTO alertas_enviados (usuario_id, data_ref, tipo, enviado_em) "
        "VALUES (?, '2026-11-05', 'calor', 'x')"
    )
    conn.execute(sql, (usuario["id"],))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(sql, (usuario["id"],))


def test_simulado_conta_so_em_modo_simulacao(conn, usuario):
    banco.registrar_alerta(conn, usuario["id"], "2026-11-05", "calor", "m", True)
    chave = ("2026-11-05", "calor")
    assert chave in banco.chaves_enviadas(conn, usuario["id"], incluir_simulados=True)
    assert chave not in banco.chaves_enviadas(conn, usuario["id"], incluir_simulados=False)


def test_envio_real_substitui_a_simulacao(conn, usuario):
    banco.registrar_alerta(conn, usuario["id"], "2026-11-05", "calor", "m", True)
    banco.registrar_alerta(conn, usuario["id"], "2026-11-05", "calor", "m", False)
    assert conn.execute("SELECT simulado FROM alertas_enviados").fetchone()[0] == 0
    assert contar(conn, "alertas_enviados") == 1


def test_simulacao_nao_desfaz_envio_real(conn, usuario):
    banco.registrar_alerta(conn, usuario["id"], "2026-11-05", "calor", "m", False)
    banco.registrar_alerta(conn, usuario["id"], "2026-11-05", "calor", "m", True)
    assert conn.execute("SELECT simulado FROM alertas_enviados").fetchone()[0] == 0


def test_chaves_enviadas_traz_o_ultimo_valor(conn, usuario):
    banco.registrar_alerta(conn, usuario["id"], "2026-11-05", "calor", "m", False, 36.5)
    banco.registrar_alerta(conn, usuario["id"], "2026-11-05", "calor", "m", False, 39.0)
    assert banco.chaves_enviadas(conn, usuario["id"], False) == {("2026-11-05", "calor"): 39.0}


# --- Dump SQL --------------------------------------------------------------
def test_dump_restaura_em_banco_vazio(tmp_path, amostra):
    with banco.abrir() as conn:
        cidade = banco.salvar_resposta(conn, amostra, "Juiz de Fora,BR", "a.json", "2026-11-05T10:00:00")
        banco.adicionar_usuario(conn, "José", "jose@exemplo.com", cidade)
    destino = banco.exportar_sql(tmp_path / "dump.sql")
    novo = sqlite3.connect(":memory:")
    novo.executescript(destino.read_text(encoding="utf-8"))
    assert contar(novo, "previsoes_diarias") == 15
    assert novo.execute("SELECT nome FROM usuarios").fetchone()[0] == "José"
    novo.close()


def test_dump_tem_a_atribuicao(tmp_path):
    destino = banco.exportar_sql(tmp_path / "dump.sql")
    primeira = destino.read_text(encoding="utf-8").splitlines()[0]
    assert primeira.startswith("--")
    assert "Visual Crossing Weather" in primeira
    assert "https://www.visualcrossing.com/" in primeira


# --- União de cidades: proximidade só une o mesmo município ------------------
def test_municipios_vizinhos_proximos_nao_sao_unidos(conn):
    """Dois municípios a menos de 5 km continuam separados: os avisos são por município."""
    a = banco.obter_ou_criar_cidade(conn, resposta("Cidade A, PE, Brasil", -9.390, -40.500), "Cidade A")
    b = banco.obter_ou_criar_cidade(conn, resposta("Cidade B, BA, Brasil", -9.410, -40.505), "Cidade B")
    assert banco.distancia_km(-9.390, -40.500, -9.410, -40.505) < config.RAIO_MESMA_CIDADE_KM
    assert a != b
    assert contar(conn, "cidades") == 2


@pytest.mark.parametrize(
    ("nome", "esperado"),
    [
        ("Juiz de Fora, MG, Brasil", "juiz de fora"),
        ("  JUIZ   DE  fora ", "juiz de fora"),
        ("São Paulo, SP, Brasil", "sao paulo"),
        ("", ""),
    ],
)
def test_municipio_normaliza_o_nome(nome, esperado):
    assert banco.municipio(nome) == esperado


def test_acentos_diferentes_ainda_unem_a_mesma_cidade(conn):
    primeira = banco.obter_ou_criar_cidade(conn, resposta("sao paulo", -23.5505, -46.6333), "sao paulo")
    segunda = banco.obter_ou_criar_cidade(
        conn, resposta("São Paulo, SP, Brasil", -23.5510, -46.6330), "São Paulo,BR"
    )
    assert primeira == segunda
