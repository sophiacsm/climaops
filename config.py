"""Configurações do ClimaOps: API, caminhos, limites dos alertas e leitura do .env."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parent
load_dotenv(RAIZ / ".env")


def _env(nome: str) -> str | None:
    """Lê uma variável de ambiente, tratando valor em branco como ausente."""
    valor = os.getenv(nome, "").strip()
    return valor or None


def _env_int(nome: str) -> int | None:
    """Lê um inteiro positivo do ambiente. Em branco ou inválido vira None."""
    valor = _env(nome)
    if valor is None:
        return None
    try:
        numero = int(valor)
    except ValueError:
        return None
    return numero if numero > 0 else None


NOME_APP = "ClimaOps"
VERSAO = "2.0.0"


# --- API -------------------------------------------------------------------
URL_API = (
    "https://weather.visualcrossing.com/VisualCrossingWebServices"
    "/rest/services/timeline"
)
VC_API_KEY = _env("VC_API_KEY")
CIDADE_PADRAO = "Juiz de Fora,BR"

# Sem datas, a API sem chave devolve só 8 dias. Com este período dinâmico vêm
# hoje + 14 = 15 dias, contados na data da própria cidade e com o mesmo custo.
PERIODO_PREVISAO = "next14days"

PARAMETROS_API = {
    "unitGroup": "metric",
    "lang": "pt",
    # Com "hours", o queryCost continua 1 para os 15 dias (medido em dezembro de 2026).
    "include": "days,hours,current,alerts",
    "contentType": "json",
}
ELEMENTOS_API = (
    "datetime", "tempmax", "tempmin", "temp", "feelslike", "humidity",
    "precip", "precipprob", "preciptype", "windspeed", "windgust", "uvindex",
    "severerisk", "conditions", "description", "icon", "sunrise", "sunset",
    # visibility em km; source diz se o dado é observação (obs) ou previsão (fcst);
    # datetimeEpoch permite saber a idade real das condições atuais, que podem ser
    # de horas antes da consulta.
    "visibility", "source", "datetimeEpoch",
)

MAX_TENTATIVAS = 4  # total de tentativas, contando a primeira
ESPERA_BASE_S = 1.0  # esperas de 1, 2 e 4 s quando não há Retry-After
TETO_ESPERA_S = 30.0
TIMEOUT_S = 30
CACHE_MINUTOS = 60
PAUSA_ENTRE_CIDADES_S = 3.0

# --- Controle de consumo ---------------------------------------------------
# Depois de um HTTP 429, nenhuma chamada nova é feita por este tempo: insistir
# só prolongaria o bloqueio, que vale para o IP inteiro.
PAUSA_APOS_LIMITE_MIN = 15
# Teto opcional de requisições HTTP por dia (contando as novas tentativas).
# Sem valor, não há teto: a API sem chave não divulga uma cota fixa.
LIMITE_DIARIO_API = _env_int("LIMITE_DIARIO_API")

# --- Caminhos --------------------------------------------------------------
# Caminhos relativos partem da raiz do projeto, e não da pasta de execução: o
# Agendador de Tarefas e o cron costumam rodar a partir de outro lugar.
DIR_JSON = RAIZ / (_env("DIR_JSON") or "dados_json")
CAMINHO_BANCO = RAIZ / (_env("CAMINHO_BANCO") or "tempo.db")
DIR_BACKUPS = RAIZ / (_env("DIR_BACKUPS") or "backups")
DIR_LOGS = RAIZ / (_env("DIR_LOGS") or "logs")

# --- Backup, logs e saúde --------------------------------------------------
BACKUPS_MANTIDOS = 10  # backups automáticos guardados; os mais antigos saem
BACKUP_INTERVALO_HORAS = 24  # o --todas faz um backup se o último for mais velho
LOG_TAMANHO_MAXIMO = 1_000_000  # bytes por arquivo de log antes da rotação
LOG_ARQUIVOS_MANTIDOS = 5
# Uma cidade com usuários cujo último dado é mais velho que isto aparece como
# desatualizada no painel de saúde e na tela de consulta.
DADOS_DESATUALIZADOS_HORAS = 6
DISCO_MINIMO_MB = 500  # abaixo disto, o painel de saúde avisa
# Condições "atuais" mais velhas que isto aparecem com aviso: a API pode devolver
# uma observação de várias horas antes da consulta.
CONDICOES_ATUAIS_MAX_HORAS = 2

# --- Retenção (só é aplicada pelo comando --limpar, com --confirmar) --------
RETENCAO_JSON_DIAS = 365
RETENCAO_PENDENTES_DIAS = 30  # cadastros nunca confirmados
RETENCAO_ALERTAS_DIAS = 180  # registros de alertas enviados
RETENCAO_EXECUCOES_DIAS = 180
RETENCAO_USO_API_DIAS = 365
RETENCAO_HORAS_DIAS = 30  # previsão hora a hora de dias passados
RETENCAO_NOTIFICACOES_DIAS = 365

# Observações para medir a precisão (--observacoes): cada dia custa 1 registro da
# API por cidade. A coleta só busca os dias recentes que ainda faltam.
OBSERVACOES_DIAS_MAX = 3

# --- Cidades ---------------------------------------------------------------
# A API pode devolver nomes e coordenadas um pouco diferentes para grafias da
# mesma cidade. Respostas a até esta distância são tratadas como a mesma cidade,
# desde que o nome do município (antes da primeira vírgula) também coincida:
# municípios vizinhos podem ter centros a menos de 5 km um do outro.
RAIO_MESMA_CIDADE_KM = 5.0

# --- Alertas ---------------------------------------------------------------
DIAS_AVALIADOS = 3  # hoje e os próximos 2 dias

# Um alerta dispara quando TODAS as condições valem. Campo nulo não dispara.
# Em "mensagem", cada {campo} é substituído pelo valor formatado.
#
# "piora" define quando um alerta já enviado merece novo aviso: quando "campo"
# piora pelo menos "margem" em relação ao último valor avisado. A margem evita
# um e-mail a cada pequena oscilação da previsão, que muda ao longo do dia.
#
# severerisk: a documentação considera moderado de 30 a 70 e alto acima de 70.
#
# "ativa": False mantém a regra documentada sem avaliá-la.
REGRAS_ALERTA = (
    {
        "tipo": "calor",
        "titulo": "Calor intenso",
        "condicoes": (("tempmax", ">=", 35),),
        "mensagem": "Máxima prevista de {tempmax} °C.",
        "piora": {"campo": "tempmax", "margem": 2, "unidade": "°C"},
    },
    {
        "tipo": "frio",
        "titulo": "Frio intenso",
        "condicoes": (("tempmin", "<=", 5),),
        "mensagem": "Mínima prevista de {tempmin} °C.",
        "piora": {"campo": "tempmin", "margem": 2, "unidade": "°C"},
    },
    {
        "tipo": "chuva",
        "titulo": "Chuva forte",
        "condicoes": (("precip", ">=", 30), ("precipprob", ">=", 60)),
        "mensagem": "{precip} mm previstos, com {precipprob}% de probabilidade.",
        "piora": {"campo": "precip", "margem": 15, "unidade": "mm"},
    },
    {
        "tipo": "vento",
        "titulo": "Rajadas de vento",
        "condicoes": (("windgust", ">=", 60),),
        "mensagem": "Rajadas de até {windgust} km/h.",
        "piora": {"campo": "windgust", "margem": 15, "unidade": "km/h"},
    },
    {
        # A Visual Crossing informa o UV de 0 a 10, em que 10 significa exposição
        # alta ou maior: o limite original (11, "extremo") nunca era atingido. Um
        # limite de 10 dispararia em quase todo dia de sol do verão brasileiro, o
        # que tiraria o valor dos alertas; por isso a regra fica desligada.
        "tipo": "uv",
        "titulo": "Índice UV no topo da escala",
        "condicoes": (("uvindex", ">=", 10),),
        "mensagem": "Índice UV de {uvindex} (o máximo da escala do fornecedor).",
        "piora": {"campo": "uvindex", "margem": 2, "unidade": ""},
        "ativa": False,
    },
    {
        "tipo": "risco_severo",
        "titulo": "Risco de tempo severo",
        "condicoes": (("severerisk", ">=", 70),),
        "mensagem": "Risco de tempo severo de {severerisk} em 100.",
        "piora": {"campo": "severerisk", "margem": 15, "unidade": "em 100"},
    },
)

# --- E-mail ----------------------------------------------------------------
SMTP_HOST = _env("SMTP_HOST")
SMTP_PORT = int(_env("SMTP_PORT") or 587)
SMTP_USUARIO = _env("SMTP_USUARIO")
SMTP_SENHA = _env("SMTP_SENHA")
SMTP_REMETENTE = _env("SMTP_REMETENTE") or SMTP_USUARIO
SMTP_TIMEOUT_S = 30

# Telegram (opcional): token do bot criado com o @BotFather. Sem ele, o canal fica desativado.
TELEGRAM_BOT_TOKEN = _env("TELEGRAM_BOT_TOKEN")
# Open-Meteo como fonte alternativa de conferência. Gratuita só para uso não comercial:
# ligue (OPEN_METEO_ATIVO=1) apenas se for o caso da sua instituição.
OPEN_METEO_ATIVO = (_env("OPEN_METEO_ATIVO") or "").lower() in ("1", "sim", "true")

# --- Aplicação web ---------------------------------------------------------
APP_HOST = _env("APP_HOST") or "127.0.0.1"
APP_PORT = int(_env("APP_PORT") or 5000)
# Endereço usado nos links dos e-mails; precisa ser acessível por quem os recebe.
URL_PUBLICA = (_env("URL_PUBLICA") or f"http://127.0.0.1:{APP_PORT}").rstrip("/")
FLASK_SECRET_KEY = _env("FLASK_SECRET_KEY")
ADMIN_SENHA = _env("ADMIN_SENHA")
LOGIN_MAX_FALHAS = 5
LOGIN_BLOQUEIO_S = 300
SESSAO_INATIVIDADE_MIN = 60  # sem uso por este tempo, a sessão expira
SESSAO_MAXIMA_HORAS = 12  # depois disto, pede a senha de novo mesmo em uso

# --- Atribuição obrigatória ------------------------------------------------
ATRIBUICAO_TEXTO = "Dados meteorológicos fornecidos por Visual Crossing Weather"
ATRIBUICAO_URL = "https://www.visualcrossing.com/"
ATRIBUICAO_COMPLETA = f"{ATRIBUICAO_TEXTO} ({ATRIBUICAO_URL})"


# Faixas documentadas dos campos usados nas regras. Um limite fora da faixa
# nunca seria atingido (ou sempre seria), então validar_regras() acusa.
FAIXAS_CAMPOS = {
    "uvindex": (0, 10),
    "severerisk": (0, 100),
    "precipprob": (0, 100),
    "humidity": (0, 100),
}


def regras_ativas() -> tuple[dict, ...]:
    return tuple(regra for regra in REGRAS_ALERTA if regra.get("ativa", True))


def validar_regras(regras=None) -> list[str]:
    """Lista os problemas das regras ativas, como um limite fora da faixa do campo."""
    problemas = []
    for regra in regras_ativas() if regras is None else regras:
        for campo, simbolo, limite in regra["condicoes"]:
            faixa = FAIXAS_CAMPOS.get(campo)
            if not faixa:
                continue
            minimo, maximo = faixa
            inalcancavel = (
                (simbolo == ">=" and limite > maximo)
                or (simbolo == ">" and limite >= maximo)
                or (simbolo == "<=" and limite < minimo)
                or (simbolo == "<" and limite <= minimo)
            )
            if inalcancavel:
                problemas.append(
                    f'Regra "{regra["tipo"]}": {campo} {simbolo} {limite} nunca ocorre '
                    f"(faixa documentada de {minimo} a {maximo})."
                )
    return problemas


def smtp_configurado() -> bool:
    """Indica se há dados suficientes para enviar e-mails de verdade."""
    return bool(SMTP_HOST and SMTP_REMETENTE)
