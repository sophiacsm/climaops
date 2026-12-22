"""Migrações versionadas do banco, controladas por PRAGMA user_version.

Cada migração tem os comandos de ida e, quando possível, os de volta. Antes de
aplicar uma migração a um banco que já tem tabelas, é feito um backup.

A versão 1 é o esquema original do projeto. Um banco antigo (user_version = 0)
que já tenha essas tabelas não é alterado por ela: os CREATE usam IF NOT EXISTS
e só a versão é registrada. Assim os dados existentes ficam intactos.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class Migracao:
    versao: int
    descricao: str
    ida: tuple[str, ...]
    volta: tuple[str, ...] | None  # None: não é reversível


MIGRACOES: tuple[Migracao, ...] = (
    Migracao(
        1,
        "Esquema original: cidades, consultas, previsões diárias, usuários e alertas enviados",
        (
            """CREATE TABLE IF NOT EXISTS cidades (
                id        INTEGER PRIMARY KEY,
                nome      TEXT NOT NULL UNIQUE COLLATE NOCASE,
                consulta  TEXT NOT NULL,
                latitude  REAL,
                longitude REAL,
                timezone  TEXT
            )""",
            """CREATE TABLE IF NOT EXISTS consultas (
                id            INTEGER PRIMARY KEY,
                cidade_id     INTEGER NOT NULL REFERENCES cidades(id) ON DELETE CASCADE,
                arquivo_json  TEXT NOT NULL UNIQUE,
                query_cost    REAL,
                consultado_em TEXT NOT NULL
            )""",
            """CREATE TABLE IF NOT EXISTS previsoes_diarias (
                id          INTEGER PRIMARY KEY,
                cidade_id   INTEGER NOT NULL REFERENCES cidades(id) ON DELETE CASCADE,
                data        TEXT NOT NULL,
                tempmax     REAL,
                tempmin     REAL,
                temp        REAL,
                feelslike   REAL,
                humidity    REAL,
                precip      REAL,
                precipprob  REAL,
                preciptype  TEXT,
                windspeed   REAL,
                windgust    REAL,
                uvindex     REAL,
                severerisk  REAL,
                conditions  TEXT,
                description TEXT,
                icon        TEXT,
                sunrise     TEXT,
                sunset      TEXT,
                coletado_em TEXT NOT NULL,
                UNIQUE (cidade_id, data)
            )""",
            """CREATE TABLE IF NOT EXISTS usuarios (
                id            INTEGER PRIMARY KEY,
                nome          TEXT NOT NULL,
                email         TEXT NOT NULL UNIQUE COLLATE NOCASE,
                cidade_id     INTEGER NOT NULL REFERENCES cidades(id),
                criado_em     TEXT NOT NULL,
                token         TEXT NOT NULL UNIQUE,
                confirmado_em TEXT
            )""",
            """CREATE TABLE IF NOT EXISTS alertas_enviados (
                id         INTEGER PRIMARY KEY,
                usuario_id INTEGER NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
                data_ref   TEXT NOT NULL,
                tipo       TEXT NOT NULL,
                mensagem   TEXT,
                enviado_em TEXT NOT NULL,
                simulado   INTEGER NOT NULL DEFAULT 0,
                valor      REAL,
                UNIQUE (usuario_id, data_ref, tipo)
            )""",
            "CREATE INDEX IF NOT EXISTS idx_consultas_cidade ON consultas(cidade_id)",
            "CREATE INDEX IF NOT EXISTS idx_usuarios_cidade ON usuarios(cidade_id)",
        ),
        None,  # voltar daqui significaria apagar todos os dados
    ),
    Migracao(
        2,
        "Operação: travas, execuções, uso da API e estado do sistema",
        (
            # Trava com prazo: se o processo morrer, ela expira sozinha.
            """CREATE TABLE travas (
                nome        TEXT PRIMARY KEY,
                dono        TEXT NOT NULL,
                adquirida_em REAL NOT NULL,
                expira_em   REAL NOT NULL
            )""",
            """CREATE TABLE execucoes (
                id              INTEGER PRIMARY KEY,
                uid             TEXT NOT NULL UNIQUE,
                comando         TEXT NOT NULL,
                status          TEXT NOT NULL CHECK (status IN
                                ('em_andamento', 'sucesso', 'parcial', 'falha', 'ignorada')),
                iniciada_em     TEXT NOT NULL,
                finalizada_em   TEXT,
                cidades_ok      INTEGER NOT NULL DEFAULT 0,
                cidades_falha   INTEGER NOT NULL DEFAULT 0,
                requisicoes_api INTEGER NOT NULL DEFAULT 0,
                usos_cache      INTEGER NOT NULL DEFAULT 0,
                emails          INTEGER NOT NULL DEFAULT 0,
                falhas_email    INTEGER NOT NULL DEFAULT 0,
                detalhes        TEXT,
                versao_app      TEXT
            )""",
            "CREATE INDEX idx_execucoes_iniciada ON execucoes(iniciada_em)",
            # Um registro por dia (data do servidor), somando todas as origens.
            """CREATE TABLE uso_api (
                dia          TEXT PRIMARY KEY,
                requisicoes  INTEGER NOT NULL DEFAULT 0,
                downloads_ok INTEGER NOT NULL DEFAULT 0,
                falhas       INTEGER NOT NULL DEFAULT 0,
                limites_429  INTEGER NOT NULL DEFAULT 0,
                usos_cache   INTEGER NOT NULL DEFAULT 0,
                query_cost   REAL NOT NULL DEFAULT 0
            )""",
            """CREATE TABLE estado_sistema (
                chave         TEXT PRIMARY KEY,
                valor         TEXT,
                atualizado_em TEXT NOT NULL
            )""",
            "CREATE INDEX IF NOT EXISTS idx_alertas_enviados_em ON alertas_enviados(enviado_em)",
        ),
        (
            "DROP INDEX IF EXISTS idx_alertas_enviados_em",
            "DROP TABLE IF EXISTS estado_sistema",
            "DROP TABLE IF EXISTS uso_api",
            "DROP TABLE IF EXISTS execucoes",
            "DROP TABLE IF EXISTS travas",
        ),
    ),
)

# --- Dados iniciais da versão 3 ----------------------------------------------
# Ficam congelados aqui: a migração precisa produzir sempre o mesmo resultado,
# mesmo que os padrões mudem em versões futuras. Depois de criados, os valores
# são editados pela tela de administração.
CATEGORIAS_EVENTO_V3 = (
    "escolar", "formatura", "festa", "esportivo", "excursao", "viagem", "ar_livre",
    "manutencao", "logistica", "corporativo", "outros",
)
CATEGORIAS_LOCALIDADE_V3 = (
    "residencia", "escola", "empresa", "unidade_operacional", "local_evento",
    "propriedade_rural", "destino_viagem", "outros",
)
# (fator, categoria, ambiente, moderado, alto, crítico, ativa). "" vale para qualquer.
REGRAS_RISCO_V3 = (
    ("chuva_intensidade", "", "", 2.5, 10, 30, 1),
    ("chuva_intensidade", "", "interno", 10, 30, 60, 1),
    ("chuva_probabilidade", "", "", 40, 70, None, 1),
    ("chuva_probabilidade", "", "interno", None, None, None, 0),
    ("calor", "", "", 32, 36, 40, 1),
    ("calor", "", "interno", 35, 39, 43, 1),
    ("calor", "esportivo", "", 30, 34, 38, 1),
    ("frio", "", "", 10, 5, 0, 1),
    ("frio", "", "interno", 5, 0, -5, 1),
    ("vento", "", "", 30, 45, 60, 1),
    ("vento", "", "interno", 45, 60, 80, 1),
    ("rajada", "", "", 40, 60, 80, 1),
    ("rajada", "", "parcial", 35, 50, 70, 1),
    ("rajada", "", "interno", 60, 80, 100, 1),
    ("rajada", "manutencao", "", 30, 45, 60, 1),
    ("uv", "", "", 6, 8, None, 1),
    ("uv", "", "parcial", 8, 10, None, 1),
    ("uv", "", "interno", None, None, None, 0),
    ("risco_severo", "", "", 30, 70, None, 1),
    ("visibilidade", "", "", 2, 1, 0.2, 0),
    ("visibilidade", "viagem", "", 2, 1, 0.2, 1),
    ("visibilidade", "excursao", "", 2, 1, 0.2, 1),
    ("visibilidade", "logistica", "", 2, 1, 0.2, 1),
    ("aviso_oficial", "", "", None, None, None, 1),
)
# (grupo, nível mínimo, ambiente, ordem, texto)
RECOMENDACOES_V3 = (
    ("chuva", "moderado", "", 1, "Revisar as atividades externas previstas para o período."),
    ("chuva", "moderado", "", 2, "Verificar a disponibilidade de espaços cobertos."),
    ("chuva", "alto", "", 3, "Conferir o plano de contingência."),
    ("chuva", "alto", "", 4, "Acompanhar as atualizações dos órgãos oficiais (INMET e Defesa Civil)."),
    ("chuva", "critico", "", 5, "Avaliar com os responsáveis o adiamento ou a transferência das atividades externas."),
    ("calor", "moderado", "", 1, "Planejar pontos de hidratação."),
    ("calor", "alto", "", 2, "Revisar os horários de exposição ao sol."),
    ("calor", "alto", "", 3, "Verificar a disponibilidade de espaços ventilados ou sombreados."),
    ("calor", "critico", "", 4, "Avaliar com os responsáveis a redução ou o reagendamento de atividades físicas."),
    ("frio", "moderado", "", 1, "Comunicar previamente os participantes sobre a temperatura prevista."),
    ("frio", "alto", "", 2, "Revisar as condições de conforto térmico do local."),
    ("vento", "moderado", "", 1, "Revisar as atividades em áreas abertas."),
    ("vento", "alto", "", 2, "Solicitar aos responsáveis a avaliação das estruturas temporárias, como tendas, palcos e painéis."),
    ("vento", "alto", "", 3, "Acompanhar as orientações oficiais."),
    ("vento", "critico", "", 4, "Avaliar com os responsáveis a suspensão de atividades com estruturas temporárias."),
    ("uv", "moderado", "", 1, "Orientar o uso de protetor solar, chapéu e roupas leves."),
    ("uv", "alto", "", 2, "Evitar exposição prolongada ao sol entre 10h e 16h."),
    ("risco_severo", "moderado", "", 1, "Acompanhar a evolução da previsão: há condições para tempestades."),
    ("risco_severo", "alto", "", 2, "Definir com antecedência um local de abrigo e quem vai acompanhar os avisos oficiais."),
    ("aviso_oficial", "moderado", "", 1, "Ler o aviso oficial e seguir as orientações do órgão emissor."),
    ("visibilidade", "moderado", "", 1, "Prever tempo extra de deslocamento e reforçar a atenção nas estradas."),
)


def _lista_sql(valores: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in valores)


def _valor_sql(valor: object) -> str:
    if valor is None:
        return "NULL"
    if isinstance(valor, str):
        return "'" + valor.replace("'", "''") + "'"
    return repr(valor)


def _inserts(tabela: str, colunas: tuple[str, ...], linhas: tuple[tuple, ...]) -> tuple[str, ...]:
    return tuple(
        f"INSERT INTO {tabela} ({', '.join(colunas)}) VALUES ({', '.join(_valor_sql(v) for v in linha)})"
        for linha in linhas
    )


_CAMPOS_HORA = """
    temp REAL, feelslike REAL, humidity REAL, precip REAL, precipprob REAL,
    preciptype TEXT, windspeed REAL, windgust REAL, uvindex REAL, visibility REAL,
    severerisk REAL, conditions TEXT, icon TEXT, fonte_tipo TEXT
"""

MIGRACAO_3 = Migracao(
    3,
    "Contas, auditoria, localidades, eventos, risco, previsão horária e histórico",
    (
        """CREATE TABLE contas (
            id                     INTEGER PRIMARY KEY,
            nome                   TEXT NOT NULL,
            email                  TEXT NOT NULL UNIQUE COLLATE NOCASE,
            senha_hash             TEXT,
            papel                  TEXT NOT NULL CHECK (papel IN ('admin', 'gestor', 'usuario')),
            ativo                  INTEGER NOT NULL DEFAULT 1,
            perfil_uso             TEXT NOT NULL DEFAULT 'pessoal',
            fuso                   TEXT NOT NULL DEFAULT 'America/Sao_Paulo',
            receber_email          INTEGER NOT NULL DEFAULT 0,
            consentimento_email_em TEXT,
            token_descadastro      TEXT NOT NULL UNIQUE,
            sessao_geracao         INTEGER NOT NULL DEFAULT 0,
            falhas_login           INTEGER NOT NULL DEFAULT 0,
            bloqueado_ate          REAL,
            ultimo_login_em        TEXT,
            criado_em              TEXT NOT NULL,
            atualizado_em          TEXT NOT NULL
        )""",
        """CREATE TABLE tokens_conta (
            id         INTEGER PRIMARY KEY,
            conta_id   INTEGER NOT NULL REFERENCES contas(id) ON DELETE CASCADE,
            finalidade TEXT NOT NULL CHECK (finalidade IN ('convite', 'recuperacao')),
            token_hash TEXT NOT NULL UNIQUE,
            expira_em  REAL NOT NULL,
            usado_em   TEXT,
            criado_em  TEXT NOT NULL
        )""",
        """CREATE TABLE logs_auditoria (
            id        INTEGER PRIMARY KEY,
            conta_id  INTEGER REFERENCES contas(id) ON DELETE SET NULL,
            acao      TEXT NOT NULL,
            alvo_tipo TEXT,
            alvo_id   TEXT,
            detalhes  TEXT,
            ip        TEXT,
            criado_em TEXT NOT NULL
        )""",
        "CREATE INDEX idx_auditoria_criado ON logs_auditoria(criado_em)",
        f"""CREATE TABLE localidades_monitoradas (
            id            INTEGER PRIMARY KEY,
            conta_id      INTEGER NOT NULL REFERENCES contas(id) ON DELETE CASCADE,
            cidade_id     INTEGER NOT NULL REFERENCES cidades(id),
            nome          TEXT NOT NULL,
            cidade        TEXT NOT NULL,
            estado        TEXT,
            pais          TEXT,
            latitude      REAL,
            longitude     REAL,
            fuso          TEXT,
            categoria     TEXT NOT NULL CHECK (categoria IN ({_lista_sql(CATEGORIAS_LOCALIDADE_V3)})),
            responsavel   TEXT,
            ativa         INTEGER NOT NULL DEFAULT 1,
            favorita      INTEGER NOT NULL DEFAULT 0,
            preferencias  TEXT,
            criado_em     TEXT NOT NULL,
            atualizado_em TEXT NOT NULL,
            UNIQUE (conta_id, nome)
        )""",
        "CREATE INDEX idx_localidades_cidade ON localidades_monitoradas(cidade_id)",
        """CREATE TABLE acessos_localidades (
            localidade_id INTEGER NOT NULL REFERENCES localidades_monitoradas(id) ON DELETE CASCADE,
            conta_id      INTEGER NOT NULL REFERENCES contas(id) ON DELETE CASCADE,
            concedido_em  TEXT NOT NULL,
            PRIMARY KEY (localidade_id, conta_id)
        )""",
        """CREATE TABLE destinatarios_email (
            id                 INTEGER PRIMARY KEY,
            email              TEXT NOT NULL UNIQUE COLLATE NOCASE,
            nome               TEXT,
            token              TEXT NOT NULL UNIQUE,
            confirmado_em      TEXT,
            descadastrado_em   TEXT,
            convite_enviado_em TEXT,
            criado_em          TEXT NOT NULL
        )""",
        f"""CREATE TABLE eventos (
            id                 INTEGER PRIMARY KEY,
            conta_id           INTEGER NOT NULL REFERENCES contas(id) ON DELETE CASCADE,
            localidade_id      INTEGER NOT NULL REFERENCES localidades_monitoradas(id) ON DELETE CASCADE,
            nome               TEXT NOT NULL,
            descricao          TEXT,
            categoria          TEXT NOT NULL CHECK (categoria IN ({_lista_sql(CATEGORIAS_EVENTO_V3)})),
            endereco           TEXT,
            inicio             TEXT NOT NULL,
            fim                TEXT NOT NULL,
            responsavel        TEXT,
            ambiente           TEXT NOT NULL CHECK (ambiente IN ('interno', 'externo', 'parcial')),
            participantes      INTEGER CHECK (participantes IS NULL OR participantes >= 0),
            observacoes        TEXT,
            plano_contingencia TEXT,
            preferencias       TEXT,
            status             TEXT NOT NULL DEFAULT 'planejado' CHECK (status IN
                               ('planejado', 'confirmado', 'adiado', 'cancelado', 'concluido')),
            monitoramento      TEXT NOT NULL DEFAULT 'aguardando_dados' CHECK (monitoramento IN
                               ('aguardando_dados', 'monitorando', 'encerrado', 'suspenso')),
            risco_nivel        TEXT,
            risco_detalhes     TEXT,
            risco_avaliado_em  TEXT,
            criado_em          TEXT NOT NULL,
            atualizado_em      TEXT NOT NULL,
            CHECK (fim > inicio)
        )""",
        "CREATE INDEX idx_eventos_inicio ON eventos(inicio)",
        "CREATE INDEX idx_eventos_localidade ON eventos(localidade_id)",
        "CREATE INDEX idx_eventos_conta ON eventos(conta_id)",
        """CREATE TABLE eventos_responsaveis (
            evento_id       INTEGER NOT NULL REFERENCES eventos(id) ON DELETE CASCADE,
            destinatario_id INTEGER NOT NULL REFERENCES destinatarios_email(id) ON DELETE CASCADE,
            PRIMARY KEY (evento_id, destinatario_id)
        )""",
        """CREATE TABLE riscos_eventos (
            id                 INTEGER PRIMARY KEY,
            evento_id          INTEGER NOT NULL REFERENCES eventos(id) ON DELETE CASCADE,
            avaliado_em        TEXT NOT NULL,
            nivel              TEXT NOT NULL CHECK (nivel IN
                               ('baixo', 'moderado', 'alto', 'critico', 'insuficiente')),
            nivel_anterior     TEXT,
            fatores            TEXT,
            hora_pico          TEXT,
            dados_coletados_em TEXT,
            cobertura          REAL
        )""",
        "CREATE INDEX idx_riscos_evento ON riscos_eventos(evento_id, avaliado_em)",
        """CREATE TABLE regras_risco (
            id            INTEGER PRIMARY KEY,
            fator         TEXT NOT NULL,
            categoria     TEXT NOT NULL DEFAULT '',
            ambiente      TEXT NOT NULL DEFAULT '',
            moderado      REAL,
            alto          REAL,
            critico       REAL,
            ativa         INTEGER NOT NULL DEFAULT 1,
            atualizado_em TEXT NOT NULL DEFAULT '2026-12-22T00:00:00+00:00',
            UNIQUE (fator, categoria, ambiente)
        )""",
        *_inserts(
            "regras_risco",
            ("fator", "categoria", "ambiente", "moderado", "alto", "critico", "ativa"),
            REGRAS_RISCO_V3,
        ),
        """CREATE TABLE recomendacoes (
            id           INTEGER PRIMARY KEY,
            grupo        TEXT NOT NULL,
            nivel_minimo TEXT NOT NULL CHECK (nivel_minimo IN ('moderado', 'alto', 'critico')),
            ambiente     TEXT NOT NULL DEFAULT '',
            ordem        INTEGER NOT NULL DEFAULT 0,
            texto        TEXT NOT NULL,
            ativa        INTEGER NOT NULL DEFAULT 1
        )""",
        *_inserts(
            "recomendacoes", ("grupo", "nivel_minimo", "ambiente", "ordem", "texto"), RECOMENDACOES_V3
        ),
        f"""CREATE TABLE previsoes_horarias (
            id          INTEGER PRIMARY KEY,
            cidade_id   INTEGER NOT NULL REFERENCES cidades(id) ON DELETE CASCADE,
            data_hora   TEXT NOT NULL,
            epoch       INTEGER,
            {_CAMPOS_HORA},
            coletado_em TEXT NOT NULL,
            UNIQUE (cidade_id, data_hora)
        )""",
        f"""CREATE TABLE condicoes_atuais (
            cidade_id      INTEGER PRIMARY KEY REFERENCES cidades(id) ON DELETE CASCADE,
            observado_epoch INTEGER,
            observado_hora TEXT,
            {_CAMPOS_HORA},
            sunrise        TEXT,
            sunset         TEXT,
            coletado_em    TEXT NOT NULL
        )""",
        """CREATE TABLE historico_previsoes (
            id                INTEGER PRIMARY KEY,
            cidade_id         INTEGER NOT NULL REFERENCES cidades(id) ON DELETE CASCADE,
            data_alvo         TEXT NOT NULL,
            emitida_em        TEXT NOT NULL,
            antecedencia_dias INTEGER NOT NULL,
            fonte             TEXT NOT NULL DEFAULT 'visualcrossing',
            fonte_tipo        TEXT,
            tempmax REAL, tempmin REAL, temp REAL, precip REAL, precipprob REAL,
            windspeed REAL, windgust REAL, humidity REAL, uvindex REAL, severerisk REAL,
            UNIQUE (cidade_id, data_alvo, emitida_em, fonte)
        )""",
        "CREATE INDEX idx_historico_alvo ON historico_previsoes(cidade_id, data_alvo)",
        """CREATE TABLE avisos_oficiais (
            id              INTEGER PRIMARY KEY,
            cidade_id       INTEGER NOT NULL REFERENCES cidades(id) ON DELETE CASCADE,
            aviso_id        TEXT NOT NULL,
            evento          TEXT,
            titulo          TEXT,
            descricao       TEXT,
            severidade      TEXT,
            inicio          TEXT,
            fim             TEXT,
            link            TEXT,
            origem          TEXT,
            primeira_vez_em TEXT NOT NULL,
            ultima_vez_em   TEXT NOT NULL,
            UNIQUE (cidade_id, aviso_id)
        )""",
        "CREATE INDEX idx_avisos_fim ON avisos_oficiais(fim)",
    ),
    (
        "DROP TABLE IF EXISTS avisos_oficiais",
        "DROP TABLE IF EXISTS historico_previsoes",
        "DROP TABLE IF EXISTS condicoes_atuais",
        "DROP TABLE IF EXISTS previsoes_horarias",
        "DROP TABLE IF EXISTS recomendacoes",
        "DROP TABLE IF EXISTS regras_risco",
        "DROP TABLE IF EXISTS riscos_eventos",
        "DROP TABLE IF EXISTS eventos_responsaveis",
        "DROP TABLE IF EXISTS eventos",
        "DROP TABLE IF EXISTS destinatarios_email",
        "DROP TABLE IF EXISTS acessos_localidades",
        "DROP TABLE IF EXISTS localidades_monitoradas",
        "DROP TABLE IF EXISTS logs_auditoria",
        "DROP TABLE IF EXISTS tokens_conta",
        "DROP TABLE IF EXISTS contas",
    ),
)

MIGRACOES = (*MIGRACOES, MIGRACAO_3)

# --- Versão 4: notificações, perfis, preferências e configurações -------------
TIPOS_NOTIFICACAO_V4 = (
    "condicao_adversa", "aviso_oficial", "mudanca_previsao", "risco_aumentou",
    "risco_reduziu", "boletim", "falha_monitoramento", "operacional", "confirmacao",
)
_TODOS_TIPOS = list(TIPOS_NOTIFICACAO_V4)
_FATORES = ["chuva_intensidade", "chuva_probabilidade", "calor", "frio", "vento", "rajada",
            "uv", "risco_severo", "visibilidade", "aviso_oficial"]


def _perfil(fatores, nivel, frequencia, boletim, silencio=None, tipos=None):
    import json as _json

    return _json.dumps({
        "fatores": fatores, "nivel_minimo": nivel, "frequencia_horas": frequencia,
        "tipos": tipos or _TODOS_TIPOS, "canais": ["app", "email"],
        "horario_boletim": boletim, "silencio": silencio,
    }, ensure_ascii=False)


PERFIS_V4 = (
    ("pessoal", "Pessoal", "Acompanhamento do dia a dia, com avisos só para riscos altos.",
     _perfil(_FATORES, "alto", 6, "07:00", {"inicio": "22:00", "fim": "07:00"})),
    ("escolar", "Escolar", "Escolas e atividades com crianças: calor, UV e chuva no horário de aula.",
     _perfil(["chuva_intensidade", "chuva_probabilidade", "calor", "frio", "uv", "rajada", "risco_severo", "aviso_oficial"], "moderado", 3, "06:00")),
    ("eventos", "Eventos", "Organização de eventos, com atenção a estruturas temporárias.",
     _perfil(_FATORES, "moderado", 3, "07:00")),
    ("esportivo", "Esportivo", "Treinos e competições ao ar livre: calor, UV e tempestades.",
     _perfil(["calor", "uv", "chuva_intensidade", "risco_severo", "rajada", "aviso_oficial"], "moderado", 3, "06:00")),
    ("manutencao", "Manutenção", "Serviços externos e trabalho em altura: vento e chuva.",
     _perfil(["rajada", "vento", "chuva_intensidade", "risco_severo", "calor", "aviso_oficial"], "moderado", 3, "06:30")),
    ("logistica", "Logística", "Entregas e deslocamentos: chuva forte, visibilidade e vento.",
     _perfil(["chuva_intensidade", "visibilidade", "rajada", "risco_severo", "aviso_oficial"], "alto", 3, "05:30")),
    ("agricultura", "Agricultura", "Propriedades rurais: chuva acumulada, frio e calor.",
     _perfil(["chuva_intensidade", "chuva_probabilidade", "frio", "calor", "rajada", "aviso_oficial"], "moderado", 6, "06:00")),
    ("corporativo", "Corporativo", "Unidades e equipes: avisos oficiais e riscos altos.",
     _perfil(_FATORES, "alto", 6, "07:30", {"inicio": "20:00", "fim": "07:00"})),
)

MIGRACAO_4 = Migracao(
    4,
    "Central de notificações com fila persistente, perfis de uso, preferências, configurações e webhooks",
    (
        f"""CREATE TABLE notificacoes (
            id                   INTEGER PRIMARY KEY,
            uid                  TEXT NOT NULL UNIQUE,
            conta_id             INTEGER REFERENCES contas(id) ON DELETE CASCADE,
            destinatario_id      INTEGER REFERENCES destinatarios_email(id) ON DELETE CASCADE,
            usuario_id           INTEGER REFERENCES usuarios(id) ON DELETE CASCADE,
            endereco             TEXT,
            canal                TEXT NOT NULL CHECK (canal IN ('app', 'email', 'telegram', 'webhook')),
            tipo                 TEXT NOT NULL CHECK (tipo IN ({_lista_sql(TIPOS_NOTIFICACAO_V4)})),
            criticidade          TEXT NOT NULL DEFAULT 'info' CHECK (criticidade IN
                                 ('info', 'moderado', 'alto', 'critico')),
            titulo               TEXT NOT NULL,
            conteudo             TEXT NOT NULL,
            conteudo_html        TEXT,
            motivo               TEXT,
            cidade_id            INTEGER REFERENCES cidades(id) ON DELETE SET NULL,
            localidade_id        INTEGER REFERENCES localidades_monitoradas(id) ON DELETE SET NULL,
            evento_id            INTEGER REFERENCES eventos(id) ON DELETE SET NULL,
            chave_dedup          TEXT UNIQUE,
            status               TEXT NOT NULL CHECK (status IN
                                 ('pendente', 'enviando', 'enviada', 'simulada', 'falha', 'incerta', 'cancelada')),
            tentativas           INTEGER NOT NULL DEFAULT 0,
            max_tentativas       INTEGER NOT NULL DEFAULT 5,
            proxima_tentativa_em REAL,
            enviada_em           TEXT,
            lida_em              TEXT,
            erro                 TEXT,
            travada_por          TEXT,
            travada_ate          REAL,
            criado_em            TEXT NOT NULL
        )""",
        "CREATE INDEX idx_notificacoes_fila ON notificacoes(status, proxima_tentativa_em)",
        "CREATE INDEX idx_notificacoes_conta ON notificacoes(conta_id, criado_em)",
        "CREATE INDEX idx_notificacoes_evento ON notificacoes(evento_id)",
        """CREATE TABLE perfis (
            codigo    TEXT PRIMARY KEY,
            nome      TEXT NOT NULL,
            descricao TEXT NOT NULL,
            config    TEXT NOT NULL
        )""",
        *_inserts("perfis", ("codigo", "nome", "descricao", "config"), PERFIS_V4),
        """CREATE TABLE preferencias_usuarios (
            conta_id      INTEGER PRIMARY KEY REFERENCES contas(id) ON DELETE CASCADE,
            dados         TEXT NOT NULL,
            atualizado_em TEXT NOT NULL
        )""",
        """CREATE TABLE configuracoes (
            chave          TEXT PRIMARY KEY,
            valor          TEXT,
            atualizado_em  TEXT NOT NULL,
            atualizado_por INTEGER REFERENCES contas(id) ON DELETE SET NULL
        )""",
        """CREATE TABLE webhooks (
            id         INTEGER PRIMARY KEY,
            conta_id   INTEGER REFERENCES contas(id) ON DELETE CASCADE,
            nome       TEXT NOT NULL,
            url        TEXT NOT NULL CHECK (url LIKE 'https://%' OR url LIKE 'http://127.0.0.1%'
                                            OR url LIKE 'http://localhost%'),
            segredo    TEXT NOT NULL,
            ativo      INTEGER NOT NULL DEFAULT 1 CHECK (ativo IN (0, 1)),
            criado_em  TEXT NOT NULL,
            UNIQUE (conta_id, url)
        )""",
    ),
    (
        "DROP TABLE IF EXISTS webhooks",
        "DROP TABLE IF EXISTS configuracoes",
        "DROP TABLE IF EXISTS preferencias_usuarios",
        "DROP TABLE IF EXISTS perfis",
        "DROP TABLE IF EXISTS notificacoes",
    ),
)

MIGRACOES = (*MIGRACOES, MIGRACAO_4)

MIGRACAO_5 = Migracao(
    5,
    "Observações meteorológicas (dados observados) para medir a precisão das previsões",
    (
        """CREATE TABLE observacoes_meteorologicas (
            id          INTEGER PRIMARY KEY,
            cidade_id   INTEGER NOT NULL REFERENCES cidades(id) ON DELETE CASCADE,
            data        TEXT NOT NULL,
            fonte       TEXT NOT NULL,
            fonte_tipo  TEXT NOT NULL CHECK (fonte_tipo IN ('obs', 'comb')),
            tempmax     REAL,
            tempmin     REAL,
            temp        REAL,
            precip      REAL,
            windspeed   REAL,
            windgust    REAL,
            humidity    REAL,
            coletado_em TEXT NOT NULL,
            UNIQUE (cidade_id, data, fonte)
        )""",
    ),
    (
        "DROP TABLE IF EXISTS observacoes_meteorologicas",
    ),
)

MIGRACOES = (*MIGRACOES, MIGRACAO_5)

VERSAO_ATUAL = MIGRACOES[-1].versao


class ErroMigracao(Exception):
    """Migração impossível, como voltar para uma versão sem caminho de volta."""


def versao(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def tem_tabelas(conn: sqlite3.Connection) -> bool:
    linha = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' LIMIT 1"
    ).fetchone()
    return linha is not None


def pendentes(versao_banco: int) -> list[Migracao]:
    return [m for m in MIGRACOES if m.versao > versao_banco]


def _executar(conn: sqlite3.Connection, comandos: tuple[str, ...]) -> None:
    # Um comando por vez: executescript() faria COMMIT no meio da transação.
    for comando in comandos:
        conn.execute(comando)


def migrar(
    conn: sqlite3.Connection,
    fazer_backup: Callable[[int, int], object] | None = None,
) -> list[int]:
    """Aplica as migrações pendentes numa única transação. Devolve as versões aplicadas.

    BEGIN IMMEDIATE impede que dois processos migrem ao mesmo tempo: o segundo
    espera o primeiro terminar e, ao conferir a versão de novo, não faz nada.
    """
    if versao(conn) >= VERSAO_ATUAL:
        return []
    nivel_anterior = conn.isolation_level
    conn.isolation_level = None  # controle manual da transação
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            atual = versao(conn)
            lista = pendentes(atual)
            if lista and fazer_backup and tem_tabelas(conn):
                fazer_backup(atual, VERSAO_ATUAL)
            for migracao in lista:
                _executar(conn, migracao.ida)
                conn.execute(f"PRAGMA user_version = {int(migracao.versao)}")
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.isolation_level = nivel_anterior
    return [m.versao for m in lista]


def reverter(conn: sqlite3.Connection, alvo: int) -> list[int]:
    """Desfaz as migrações acima de `alvo`, da mais nova para a mais antiga.

    Apaga as tabelas criadas por elas e os dados que contêm. Quem chama deve
    fazer o backup antes. Devolve as versões desfeitas.
    """
    atual = versao(conn)
    if alvo < 1 or alvo >= atual:
        raise ErroMigracao(f"Versão alvo inválida: {alvo} (o banco está na versão {atual}).")
    desfazer = [m for m in reversed(MIGRACOES) if alvo < m.versao <= atual]
    sem_volta = [m.versao for m in desfazer if m.volta is None]
    if sem_volta:
        raise ErroMigracao(f"A migração {sem_volta[0]} não tem caminho de volta.")
    nivel_anterior = conn.isolation_level
    conn.isolation_level = None
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            for migracao in desfazer:
                _executar(conn, migracao.volta or ())
                conn.execute(f"PRAGMA user_version = {int(migracao.versao - 1)}")
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.isolation_level = nivel_anterior
    return [m.versao for m in desfazer]
