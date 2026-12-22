"""Motor de classificação de risco operacional.

Regras determinísticas e explicáveis, sem inteligência artificial nem serviço
externo. Para cada fator meteorológico, o maior valor previsto no horário da
atividade é comparado com os limites configurados para a categoria e o ambiente
da atividade. O nível final é o maior nível entre os fatores.

O nível é uma classificação interna de impacto sobre a atividade. Ele NÃO é a
probabilidade de um desastre nem um aviso oficial. O sistema nunca cancela nada
sozinho: as decisões ficam com os responsáveis.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Any, Iterable, Sequence

NIVEIS = ("baixo", "moderado", "alto", "critico")
INSUFICIENTE = "insuficiente"
ORDEM = {INSUFICIENTE: -1, "baixo": 0, "moderado": 1, "alto": 2, "critico": 3}
ROTULOS = {
    "baixo": "Baixo", "moderado": "Moderado", "alto": "Alto", "critico": "Crítico",
    INSUFICIENTE: "Dados insuficientes",
}
# Mesmo sem cor, o texto e o símbolo comunicam o nível.
SIMBOLOS = {"baixo": "●", "moderado": "▲", "alto": "◆", "critico": "■", INSUFICIENTE: "?"}

COBERTURA_MINIMA = 0.5  # menos da metade das horas com dados: insuficiente
IDADE_MAXIMA_H = 24  # dados mais velhos que isto não sustentam uma classificação


@dataclass(frozen=True)
class DefinicaoFator:
    rotulo: str
    campo: str | None
    unidade: str
    sentido: int  # 1: quanto maior, pior; -1: quanto menor, pior
    grupo: str  # liga o fator às recomendações


FATORES: dict[str, DefinicaoFator] = {
    "chuva_intensidade": DefinicaoFator("Intensidade da chuva", "precip", "mm/h", 1, "chuva"),
    "chuva_probabilidade": DefinicaoFator("Probabilidade de chuva", "precipprob", "%", 1, "chuva"),
    "calor": DefinicaoFator("Sensação térmica alta", "feelslike", "°C", 1, "calor"),
    "frio": DefinicaoFator("Sensação térmica baixa", "feelslike", "°C", -1, "frio"),
    "vento": DefinicaoFator("Vento médio", "windspeed", "km/h", 1, "vento"),
    "rajada": DefinicaoFator("Rajadas de vento", "windgust", "km/h", 1, "vento"),
    "uv": DefinicaoFator("Índice UV", "uvindex", "", 1, "uv"),
    "risco_severo": DefinicaoFator("Risco de tempo severo", "severerisk", "em 100", 1, "risco_severo"),
    "visibilidade": DefinicaoFator("Visibilidade", "visibility", "km", -1, "visibilidade"),
    "aviso_oficial": DefinicaoFator("Aviso meteorológico oficial", None, "", 1, "aviso_oficial"),
}

# Severidade dos avisos (padrão CAP usado pelo INMET) para o nível interno.
SEVERIDADE_AVISO = {"minor": "moderado", "moderate": "moderado", "severe": "alto", "extreme": "critico"}
ROTULOS_SEVERIDADE = {
    "minor": "Menor", "moderate": "Moderada", "severe": "Severa", "extreme": "Extrema",
}


@dataclass(frozen=True)
class Limites:
    moderado: float | None
    alto: float | None
    critico: float | None
    ativa: bool = True
    origem: str = "geral"  # de qual regra vieram (para a explicação)

    def como_dict(self) -> dict[str, float | None]:
        return {"moderado": self.moderado, "alto": self.alto, "critico": self.critico}


@dataclass
class FatorAvaliado:
    fator: str
    rotulo: str
    nivel: str
    valor: Any
    unidade: str
    limite: float | None  # o limite atingido
    limites: dict[str, float | None]
    hora: str | None  # data e hora local do valor mais desfavorável
    grupo: str
    origem_regra: str
    detalhe: str = ""


@dataclass
class Avaliacao:
    nivel: str
    fatores: list[FatorAvaliado] = field(default_factory=list)
    hora_pico: str | None = None
    horas_previstas: int = 0
    horas_com_dados: int = 0
    dados_coletados_em: str | None = None
    desatualizado: bool = False
    motivo: str | None = None  # explica "dados insuficientes"
    recomendacoes: list[str] = field(default_factory=list)
    fonte: str = "Previsão Visual Crossing; avisos oficiais repassados pela Visual Crossing"

    @property
    def cobertura(self) -> float:
        return self.horas_com_dados / self.horas_previstas if self.horas_previstas else 0.0

    @property
    def rotulo(self) -> str:
        return ROTULOS[self.nivel]

    def assinatura(self) -> list[tuple[str, str]]:
        """O que identifica a classificação: o nível de cada fator relevante."""
        return sorted((f.fator, f.nivel) for f in self.fatores if f.nivel != "baixo")

    def como_dict(self) -> dict[str, Any]:
        dados = asdict(self)
        dados["cobertura"] = round(self.cobertura, 3)
        return dados


# --- Regras ----------------------------------------------------------------
def regra_para(
    regras: Iterable[dict[str, Any]], fator: str, categoria: str, ambiente: str
) -> Limites | None:
    """Escolhe a regra mais específica: categoria e ambiente > categoria > ambiente > geral."""
    melhor: tuple[int, dict[str, Any]] | None = None
    for regra in regras:
        if regra["fator"] != fator:
            continue
        cat, amb = regra.get("categoria") or "", regra.get("ambiente") or ""
        if cat not in ("", categoria) or amb not in ("", ambiente):
            continue
        pontos = (2 if cat else 0) + (1 if amb else 0)
        if melhor is None or pontos > melhor[0]:
            melhor = (pontos, regra)
    if melhor is None:
        return None
    regra = melhor[1]
    partes = [p for p in (regra.get("categoria"), regra.get("ambiente")) if p]
    return Limites(
        regra.get("moderado"), regra.get("alto"), regra.get("critico"),
        bool(regra.get("ativa", 1)), " e ".join(partes) or "geral",
    )


def nivel_do_valor(valor: float, limites: Limites, sentido: int) -> tuple[str, float | None]:
    """Devolve o nível e o limite atingido. Sentido -1: valores menores são piores."""
    for nivel in ("critico", "alto", "moderado"):
        limite = getattr(limites, nivel)
        if limite is None:
            continue
        if (sentido > 0 and valor >= limite) or (sentido < 0 and valor <= limite):
            return nivel, limite
    return "baixo", None


# --- Janela da atividade -----------------------------------------------------
def _hora(texto: str) -> datetime | None:
    try:
        return datetime.fromisoformat(str(texto))
    except ValueError:
        return None


def horas_esperadas(inicio: datetime, fim: datetime) -> list[datetime]:
    """Início de cada hora que tem alguma parte dentro de [inicio, fim)."""
    primeira = inicio.replace(minute=0, second=0, microsecond=0)
    total = math.ceil((fim - primeira).total_seconds() / 3600)
    return [primeira + timedelta(hours=i) for i in range(max(total, 0))]


def _numero(valor: Any) -> float | None:
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        return None
    return float(valor)


def _avaliar_fator(
    nome: str, definicao: DefinicaoFator, limites: Limites, horas: Sequence[dict[str, Any]]
) -> FatorAvaliado | None:
    pior: tuple[float, str] | None = None
    for hora in horas:
        valor = _numero(hora.get(definicao.campo))
        if valor is None:
            continue
        if pior is None or (valor - pior[0]) * definicao.sentido > 0:
            pior = (valor, hora["data_hora"])
    if pior is None:
        return None
    nivel, limite = nivel_do_valor(pior[0], limites, definicao.sentido)
    return FatorAvaliado(
        fator=nome, rotulo=definicao.rotulo, nivel=nivel, valor=pior[0],
        unidade=definicao.unidade, limite=limite, limites=limites.como_dict(),
        hora=pior[1], grupo=definicao.grupo, origem_regra=limites.origem,
    )


def _avisos_na_janela(
    avisos: Iterable[dict[str, Any]], inicio: datetime, fim: datetime, limites: Limites
) -> list[FatorAvaliado]:
    resultado = []
    for aviso in avisos:
        comeco, termino = _hora(aviso.get("inicio") or ""), _hora(aviso.get("fim") or "")
        if (termino and termino.replace(tzinfo=None) <= inicio) or (
            comeco and comeco.replace(tzinfo=None) >= fim
        ):
            continue
        severidade = str(aviso.get("severidade") or "").lower()
        nivel = SEVERIDADE_AVISO.get(severidade, "moderado")
        resultado.append(FatorAvaliado(
            fator="aviso_oficial", rotulo="Aviso meteorológico oficial", nivel=nivel,
            valor=aviso.get("evento") or aviso.get("titulo") or "Aviso oficial",
            unidade="", limite=None, limites={}, hora=aviso.get("inicio"),
            grupo="aviso_oficial", origem_regra=limites.origem,
            detalhe=(
                f"Severidade {ROTULOS_SEVERIDADE.get(severidade, 'não informada').lower()}"
                + (f"; origem {aviso['origem']}" if aviso.get("origem") else "")
            ),
        ))
    return resultado


# --- Avaliação ---------------------------------------------------------------
def avaliar(
    horas: Sequence[dict[str, Any]],
    inicio: datetime,
    fim: datetime,
    categoria: str,
    ambiente: str,
    regras: Sequence[dict[str, Any]],
    avisos: Sequence[dict[str, Any]] = (),
    coletado_em: datetime | None = None,
    agora: datetime | None = None,
    desatualizado_h: float = 6,
) -> Avaliacao:
    """Classifica o risco de uma atividade entre `inicio` e `fim` (hora local, sem fuso).

    `horas` são registros de previsao_horaria com a chave data_hora (hora local).
    """
    esperadas = horas_esperadas(inicio, fim)
    por_hora = {h.get("data_hora"): h for h in horas}
    na_janela = [por_hora[h.isoformat()] for h in esperadas if h.isoformat() in por_hora]
    avaliacao = Avaliacao(
        nivel=INSUFICIENTE, horas_previstas=len(esperadas), horas_com_dados=len(na_janela),
        dados_coletados_em=coletado_em.isoformat(timespec="minutes") if coletado_em else None,
    )
    if coletado_em and agora:
        idade_h = (agora - coletado_em).total_seconds() / 3600
        if idade_h > IDADE_MAXIMA_H:
            avaliacao.motivo = f"Os dados disponíveis têm mais de {IDADE_MAXIMA_H} horas."
            return avaliacao
        avaliacao.desatualizado = idade_h > desatualizado_h
    if not esperadas:
        avaliacao.motivo = "O horário da atividade é inválido."
        return avaliacao
    if avaliacao.cobertura < COBERTURA_MINIMA:
        avaliacao.motivo = (
            f"Há previsão para {len(na_janela)} de {len(esperadas)} hora(s) da atividade."
        )
        return avaliacao

    fatores: list[FatorAvaliado] = []
    for nome, definicao in FATORES.items():
        limites = regra_para(regras, nome, categoria, ambiente)
        if limites is None or not limites.ativa:
            continue
        if nome == "aviso_oficial":
            fatores.extend(_avisos_na_janela(avisos, inicio, fim, limites))
            continue
        avaliado = _avaliar_fator(nome, definicao, limites, na_janela)
        if avaliado:
            fatores.append(avaliado)

    fatores.sort(key=lambda f: (-ORDEM[f.nivel], f.fator))
    avaliacao.fatores = fatores
    avaliacao.nivel = max((f.nivel for f in fatores), key=ORDEM.__getitem__, default="baixo")
    relevantes = [f for f in fatores if f.nivel == avaliacao.nivel and f.nivel != "baixo" and f.hora]
    avaliacao.hora_pico = relevantes[0].hora if relevantes else None
    return avaliacao


def recomendacoes(
    avaliacao: Avaliacao, catalogo: Iterable[dict[str, Any]], ambiente: str
) -> list[str]:
    """Recomendações dos grupos com fator no nível mínimo exigido, sem repetição."""
    pior_por_grupo: dict[str, int] = {}
    for fator in avaliacao.fatores:
        pior_por_grupo[fator.grupo] = max(pior_por_grupo.get(fator.grupo, 0), ORDEM[fator.nivel])
    textos: list[str] = []
    for item in sorted(catalogo, key=lambda r: (r["grupo"], r.get("ordem", 0))):
        if not item.get("ativa", 1):
            continue
        if (item.get("ambiente") or "") not in ("", ambiente):
            continue
        if pior_por_grupo.get(item["grupo"], 0) >= ORDEM[item["nivel_minimo"]]:
            if item["texto"] not in textos:
                textos.append(item["texto"])
    return textos


def descrever_fator(fator: FatorAvaliado) -> str:
    """Frase curta para a explicação: valor, limite e horário."""
    if fator.fator == "aviso_oficial":
        return f"{fator.valor} ({fator.detalhe})"
    valor = f"{fator.valor:.1f}".replace(".", ",").replace(",0", "")
    unidade = f" {fator.unidade}" if fator.unidade and fator.unidade != "%" else fator.unidade
    texto = f"{valor}{unidade}"
    if fator.limite is not None:
        limite = f"{fator.limite:g}".replace(".", ",")
        comparacao = "≥" if FATORES[fator.fator].sentido > 0 else "≤"
        texto += f" (limite {ROTULOS[fator.nivel].lower()}: {comparacao} {limite}{unidade})"
    return texto
