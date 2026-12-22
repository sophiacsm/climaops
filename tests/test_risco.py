"""Motor de risco: regras, níveis, cobertura, avisos oficiais e recomendações."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

import risco

REGRAS = [
    {"fator": "chuva_intensidade", "categoria": "", "ambiente": "", "moderado": 2.5, "alto": 10, "critico": 30, "ativa": 1},
    {"fator": "chuva_intensidade", "categoria": "", "ambiente": "interno", "moderado": 10, "alto": 30, "critico": 60, "ativa": 1},
    {"fator": "calor", "categoria": "", "ambiente": "", "moderado": 32, "alto": 36, "critico": 40, "ativa": 1},
    {"fator": "calor", "categoria": "esportivo", "ambiente": "", "moderado": 30, "alto": 34, "critico": 38, "ativa": 1},
    {"fator": "calor", "categoria": "esportivo", "ambiente": "externo", "moderado": 29, "alto": 33, "critico": 37, "ativa": 1},
    {"fator": "frio", "categoria": "", "ambiente": "", "moderado": 10, "alto": 5, "critico": 0, "ativa": 1},
    {"fator": "uv", "categoria": "", "ambiente": "", "moderado": 6, "alto": 8, "critico": None, "ativa": 1},
    {"fator": "uv", "categoria": "", "ambiente": "interno", "moderado": None, "alto": None, "critico": None, "ativa": 0},
    {"fator": "aviso_oficial", "categoria": "", "ambiente": "", "moderado": None, "alto": None, "critico": None, "ativa": 1},
]
INICIO = datetime(2026, 12, 23, 14, 0)
FIM = datetime(2026, 12, 23, 18, 0)


def horas(**campos_por_hora):
    """Quatro horas (14h a 17h) com os campos dados; listas variam por hora."""
    resultado = []
    for i in range(4):
        hora = {"data_hora": (INICIO + timedelta(hours=i)).isoformat()}
        for campo, valor in campos_por_hora.items():
            hora[campo] = valor[i] if isinstance(valor, list) else valor
        resultado.append(hora)
    return resultado


# --- Regras --------------------------------------------------------------------
def test_regra_mais_especifica_prevalece():
    assert risco.regra_para(REGRAS, "calor", "esportivo", "externo").moderado == 29
    assert risco.regra_para(REGRAS, "calor", "esportivo", "interno").moderado == 30
    assert risco.regra_para(REGRAS, "calor", "festa", "externo").moderado == 32
    assert risco.regra_para(REGRAS, "chuva_intensidade", "festa", "interno").origem == "interno"
    assert risco.regra_para(REGRAS, "vento", "festa", "externo") is None


@pytest.mark.parametrize("valor, esperado", [(1, "baixo"), (2.5, "moderado"), (10, "alto"), (45, "critico")])
def test_nivel_do_valor_quanto_maior_pior(valor, esperado):
    limites = risco.Limites(2.5, 10, 30)
    assert risco.nivel_do_valor(valor, limites, 1)[0] == esperado


@pytest.mark.parametrize("valor, esperado", [(15, "baixo"), (10, "moderado"), (4, "alto"), (-1, "critico")])
def test_nivel_do_valor_quanto_menor_pior(valor, esperado):
    assert risco.nivel_do_valor(valor, risco.Limites(10, 5, 0), -1)[0] == esperado


def test_horas_esperadas_inclui_hora_parcial():
    esperadas = risco.horas_esperadas(datetime(2026, 1, 1, 9, 30), datetime(2026, 1, 1, 11, 15))
    assert [h.hour for h in esperadas] == [9, 10, 11]


# --- Avaliação -----------------------------------------------------------------
def test_nivel_final_e_o_maior_entre_os_fatores():
    av = risco.avaliar(horas(precip=[0, 3, 12, 0], feelslike=25, uvindex=7), INICIO, FIM,
                       "festa", "externo", REGRAS)
    assert av.nivel == "alto"
    niveis = {f.fator: f.nivel for f in av.fatores}
    assert niveis == {"chuva_intensidade": "alto", "calor": "baixo", "frio": "baixo", "uv": "moderado"}
    assert av.hora_pico == "2026-12-23T16:00:00"
    assert av.fatores[0].fator == "chuva_intensidade"  # mais grave primeiro
    assert av.cobertura == 1


def test_ambiente_interno_tolera_mais_chuva_e_ignora_uv():
    av = risco.avaliar(horas(precip=12, uvindex=11), INICIO, FIM, "festa", "interno", REGRAS)
    assert {f.fator: f.nivel for f in av.fatores}["chuva_intensidade"] == "moderado"
    assert "uv" not in {f.fator for f in av.fatores}


def test_sem_nenhum_risco_e_baixo():
    av = risco.avaliar(horas(precip=0, feelslike=24, uvindex=2), INICIO, FIM, "festa", "externo", REGRAS)
    assert av.nivel == "baixo" and av.hora_pico is None


def test_cobertura_insuficiente():
    av = risco.avaliar(horas(precip=50)[:1], INICIO, FIM, "festa", "externo", REGRAS)
    assert av.nivel == risco.INSUFICIENTE
    assert "1 de 4" in av.motivo


def test_campos_nulos_nao_viram_zero():
    av = risco.avaliar(horas(precip=None, feelslike=None), INICIO, FIM, "festa", "externo", REGRAS)
    assert av.nivel == "baixo"
    assert av.fatores == []


def test_dados_velhos_demais_sao_insuficientes():
    agora = datetime(2026, 12, 23, 10, 0)
    av = risco.avaliar(horas(precip=50), INICIO, FIM, "festa", "externo", REGRAS,
                       coletado_em=agora - timedelta(hours=30), agora=agora)
    assert av.nivel == risco.INSUFICIENTE
    assert "24 horas" in av.motivo


def test_dados_um_pouco_velhos_marcam_desatualizado():
    agora = datetime(2026, 12, 23, 10, 0)
    av = risco.avaliar(horas(precip=0), INICIO, FIM, "festa", "externo", REGRAS,
                       coletado_em=agora - timedelta(hours=8), agora=agora, desatualizado_h=6)
    assert av.desatualizado and av.nivel == "baixo"


def test_aviso_oficial_na_janela_usa_a_severidade():
    avisos = [
        {"evento": "Tempestade", "severidade": "Severe", "inicio": "2026-12-23T12:00:00",
         "fim": "2026-12-23T15:00:00", "origem": "INMET"},
        {"evento": "Fora da janela", "severidade": "Extreme", "inicio": "2026-12-24T00:00:00",
         "fim": "2026-12-24T12:00:00"},
    ]
    av = risco.avaliar(horas(precip=0), INICIO, FIM, "festa", "externo", REGRAS, avisos)
    oficiais = [f for f in av.fatores if f.fator == "aviso_oficial"]
    assert len(oficiais) == 1
    assert oficiais[0].nivel == "alto"
    assert "INMET" in oficiais[0].detalhe
    assert av.nivel == "alto"


def test_assinatura_ignora_fatores_baixos():
    av = risco.avaliar(horas(precip=3, feelslike=20), INICIO, FIM, "festa", "externo", REGRAS)
    assert av.assinatura() == [("chuva_intensidade", "moderado")]


# --- Explicação e recomendações -------------------------------------------------
CATALOGO = [
    {"grupo": "chuva", "nivel_minimo": "moderado", "ambiente": "", "texto": "Leve guarda-chuva.", "ordem": 1, "ativa": 1},
    {"grupo": "chuva", "nivel_minimo": "alto", "ambiente": "externo", "texto": "Prepare local coberto.", "ordem": 2, "ativa": 1},
    {"grupo": "chuva", "nivel_minimo": "alto", "ambiente": "", "texto": "Desativada.", "ordem": 3, "ativa": 0},
    {"grupo": "uv", "nivel_minimo": "moderado", "ambiente": "", "texto": "Use protetor solar.", "ordem": 1, "ativa": 1},
]


def test_recomendacoes_por_nivel_e_ambiente():
    av = risco.avaliar(horas(precip=12, uvindex=2), INICIO, FIM, "festa", "externo", REGRAS)
    assert risco.recomendacoes(av, CATALOGO, "externo") == ["Leve guarda-chuva.", "Prepare local coberto."]
    assert risco.recomendacoes(av, CATALOGO, "parcial") == ["Leve guarda-chuva."]


def test_descrever_fator_mostra_valor_limite_e_unidade():
    av = risco.avaliar(horas(precip=12), INICIO, FIM, "festa", "externo", REGRAS)
    texto = risco.descrever_fator(av.fatores[0])
    assert texto == "12 mm/h (limite alto: ≥ 10 mm/h)"


def test_simbolos_distintos_para_nao_depender_de_cor():
    assert len(set(risco.SIMBOLOS.values())) == len(risco.SIMBOLOS)
    assert set(risco.ROTULOS) == set(risco.SIMBOLOS)
