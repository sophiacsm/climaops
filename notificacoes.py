"""Central de notificações e fila persistente de envio.

Cada notificação é uma linha em `notificacoes`, por canal. As do canal "app"
aparecem na central já na criação; as demais entram na fila como pendentes e
são enviadas por `processar_fila` (comando --notificacoes, agendado a cada
15 minutos), com:

- deduplicação pela chave_dedup (a mesma situação não gera duas linhas);
- reserva da linha antes de enviar (lease), para dois processos não enviarem a
  mesma notificação;
- novas tentativas com espera crescente (1 min, 4 min, 16 min... até 6 h) e
  número máximo de tentativas;
- estado "incerta" quando não há como saber se a mensagem chegou (a conexão
  caiu durante a transmissão ou o processo foi interrompido no meio do envio).
  Ela não é reenviada sozinha, para não duplicar; o administrador decide.
"""

from __future__ import annotations

import hashlib
import logging
import sqlite3
import time
import uuid
from datetime import datetime
from typing import Any, Iterable

import banco
import canais
import config
import contas
import eventos
import localidades
import preferencias
import risco
from contas import Conta

log = logging.getLogger("climaops.notificacoes")

TIPOS = {
    "aviso_oficial": "Aviso oficial",
    "mudanca_previsao": "Mudança na previsão",
    "risco_aumentou": "Aumento do risco",
    "risco_reduziu": "Redução do risco",
    "boletim": "Boletim diário",
    "falha_monitoramento": "Falha no monitoramento",
    "operacional": "Alerta operacional",
    "confirmacao": "Confirmação",
}
STATUS = {
    "pendente": "Na fila", "enviando": "Enviando", "enviada": "Enviada", "simulada": "Simulada",
    "falha": "Falhou", "incerta": "Entrega incerta", "cancelada": "Cancelada",
}
CRITICIDADES = {"info": "Informativa", "moderado": "Moderada", "alto": "Alta", "critico": "Crítica"}
ORDEM_CRITICIDADE = {"info": 0, "moderado": 1, "alto": 2, "critico": 3}
# Tipos que não dependem das preferências (o usuário sempre recebe na central).
TIPOS_SEMPRE = ("operacional", "confirmacao", "falha_monitoramento")

LEASE_S = 300  # tempo de reserva de uma notificação durante o envio
ESPERA_BASE_S = 60
ESPERA_MAXIMA_S = 6 * 3600
LOTE_PADRAO = 200

AVISO_RESPONSABILIDADE = (
    "Esta é uma classificação interna do ClimaOps, calculada a partir da previsão. "
    "Ela não é um aviso oficial nem a probabilidade de um desastre. O sistema não "
    "cancela atividades: a decisão é dos responsáveis. Em emergências, siga a Defesa "
    "Civil (199) e os avisos do INMET."
)


# --- Criação -----------------------------------------------------------------
def espera(tentativas: int) -> float:
    """Espera antes da próxima tentativa: 60·4^(n−1) segundos, no máximo 6 horas."""
    return float(min(ESPERA_BASE_S * 4 ** max(tentativas - 1, 0), ESPERA_MAXIMA_S))


def _max_tentativas(conn: sqlite3.Connection) -> int:
    try:
        return int(preferencias.configuracao(conn, "notificacoes_max_tentativas"))
    except (ValueError, sqlite3.Error):
        return 5


def criar(
    conn: sqlite3.Connection,
    *,
    canal: str,
    tipo: str,
    titulo: str,
    conteudo: str,
    conta_id: int | None = None,
    destinatario_id: int | None = None,
    usuario_id: int | None = None,
    endereco: str | None = None,
    criticidade: str = "info",
    conteudo_html: str | None = None,
    motivo: str | None = None,
    cidade_id: int | None = None,
    localidade_id: int | None = None,
    evento_id: int | None = None,
    chave: str | None = None,
    disponivel_em: float | None = None,
) -> int | None:
    """Cria a notificação. Devolve o id, ou None se a chave já existia."""
    agora = banco.agora_utc()
    app = canal == "app"
    cursor = conn.execute(
        """INSERT OR IGNORE INTO notificacoes (
            uid, conta_id, destinatario_id, usuario_id, endereco, canal, tipo, criticidade,
            titulo, conteudo, conteudo_html, motivo, cidade_id, localidade_id, evento_id,
            chave_dedup, status, max_tentativas, proxima_tentativa_em, enviada_em, criado_em
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            uuid.uuid4().hex, conta_id, destinatario_id, usuario_id, endereco, canal, tipo,
            criticidade, titulo[:200], conteudo, conteudo_html, motivo, cidade_id, localidade_id,
            evento_id, chave, "enviada" if app else "pendente", _max_tentativas(conn),
            None if app else (disponivel_em or time.time()), agora if app else None, agora,
        ),
    )
    return int(cursor.lastrowid) if cursor.rowcount else None


def _epoch_local(momento_local: datetime, fuso: str) -> float:
    zona = localidades.zona(fuso)
    return (momento_local.replace(tzinfo=zona) if zona else momento_local.astimezone()).timestamp()


def canais_da_conta(conn: sqlite3.Connection, conta: Conta, prefs: dict[str, Any]) -> list[tuple[str, str | None]]:
    """(canal, endereço) de entrega fora da central, conforme preferências e consentimento."""
    destinos: list[tuple[str, str | None]] = []
    escolhidos = prefs.get("canais") or ["app"]
    if "email" in escolhidos and conta.receber_email:
        destinos.append(("email", conta.email))
    if "telegram" in escolhidos and prefs.get("telegram_chat_id") and canais.CANAIS["telegram"].configurado():
        destinos.append(("telegram", prefs["telegram_chat_id"]))
    if "webhook" in escolhidos:
        for linha in conn.execute(
            "SELECT url FROM webhooks WHERE conta_id = ? AND ativo = 1", (conta.id,)
        ):
            destinos.append(("webhook", linha["url"]))
    return destinos


def notificar_conta(
    conn: sqlite3.Connection,
    conta: Conta,
    *,
    tipo: str,
    titulo: str,
    conteudo: str,
    chave: str,
    criticidade: str = "info",
    conteudo_html: str | None = None,
    motivo: str | None = None,
    respeitar_nivel: bool = True,
    agora: datetime | None = None,
    **refs: Any,
) -> list[int]:
    """Registra na central e enfileira nos canais da conta. Devolve os ids criados."""
    if not conta.ativo:
        return []
    prefs = preferencias.efetivas(conn, conta)
    if tipo not in TIPOS_SEMPRE and tipo not in (prefs.get("tipos") or TIPOS):
        return []
    if respeitar_nivel and criticidade != "info":
        minimo = prefs.get("nivel_minimo", "alto")
        if ORDEM_CRITICIDADE[criticidade] < ORDEM_CRITICIDADE.get(minimo, 2):
            return []
    comuns = dict(tipo=tipo, titulo=titulo, conteudo=conteudo, conta_id=conta.id,
                  criticidade=criticidade, motivo=motivo, **refs)
    ids = [criar(conn, canal="app", chave=f"{chave}:app:{conta.id}", **comuns)]

    # Período de silêncio: adia o envio externo, salvo situações críticas.
    disponivel = None
    if criticidade != "critico":
        termino = preferencias.fim_do_silencio(prefs, localidades.agora_local(conta.fuso, agora))
        if termino:
            disponivel = _epoch_local(termino, conta.fuso)
    for canal, endereco in canais_da_conta(conn, conta, prefs):
        sufixo = hashlib.sha256(str(endereco).encode()).hexdigest()[:12]
        ids.append(criar(
            conn, canal=canal, endereco=endereco, conteudo_html=conteudo_html,
            chave=f"{chave}:{canal}:{conta.id}:{sufixo}", disponivel_em=disponivel, **comuns,
        ))
    return [i for i in ids if i]


def notificar_destinatario(
    conn: sqlite3.Connection,
    destinatario: sqlite3.Row,
    *,
    tipo: str,
    titulo: str,
    conteudo: str,
    chave: str,
    criticidade: str = "info",
    conteudo_html: str | None = None,
    motivo: str | None = None,
    **refs: Any,
) -> int | None:
    """E-mail para um responsável sem conta, só se ele confirmou o endereço."""
    if not eventos.pode_receber(destinatario):
        return None
    return criar(
        conn, canal="email", tipo=tipo, titulo=titulo, conteudo=conteudo,
        conteudo_html=conteudo_html, destinatario_id=destinatario["id"],
        endereco=destinatario["email"], criticidade=criticidade, motivo=motivo,
        chave=f"{chave}:dest:{destinatario['id']}", **refs,
    )


def notificar_admins(
    conn: sqlite3.Connection, *, tipo: str, titulo: str, conteudo: str, chave: str,
    criticidade: str = "info", **refs: Any,
) -> list[int]:
    """Alertas operacionais (falhas de coleta, fila travada) para os administradores, na central."""
    ids = []
    for linha in conn.execute("SELECT id FROM contas WHERE papel = 'admin' AND ativo = 1"):
        novo = criar(conn, canal="app", tipo=tipo, titulo=titulo, conteudo=conteudo,
                     conta_id=linha["id"], criticidade=criticidade,
                     chave=f"{chave}:app:{linha['id']}", **refs)
        if novo:
            ids.append(novo)
    return ids


# --- Risco de eventos -----------------------------------------------------------
def _data_hora_br(texto: str | None) -> str:
    if not texto:
        return ""
    try:
        return datetime.fromisoformat(texto).strftime("%d/%m/%Y %H:%M")
    except ValueError:
        return texto


def mensagem_risco(evento: sqlite3.Row, avaliacao: risco.Avaliacao, anterior: str | None) -> tuple[str, str]:
    """Título e texto explicando a classificação (sem cores: nível por extenso e símbolo)."""
    simbolo = risco.SIMBOLOS[avaliacao.nivel]
    titulo = (
        f"[ClimaOps] Risco {avaliacao.rotulo.lower()} para «{evento['nome']}» "
        f"em {_data_hora_br(evento['inicio'])}"
    )
    linhas = [
        f"Evento: {evento['nome']}",
        f"Local: {evento['localidade_nome']} ({evento['cidade_nome']})",
        f"Período: {_data_hora_br(evento['inicio'])} a {_data_hora_br(evento['fim'])}",
        "",
        f"Classificação atual: {simbolo} {avaliacao.rotulo}"
        + (f" (antes: {risco.ROTULOS.get(anterior, anterior)})" if anterior else ""),
    ]
    if avaliacao.motivo:
        linhas.append(f"Motivo: {avaliacao.motivo}")
    relevantes = [f for f in avaliacao.fatores if f.nivel != "baixo"]
    if relevantes:
        linhas += ["", "Fatores considerados:"]
        for fator in relevantes:
            hora = f", às {_data_hora_br(fator.hora)}" if fator.hora else ""
            linhas.append(
                f"  - {risco.SIMBOLOS[fator.nivel]} {fator.rotulo}: {risco.descrever_fator(fator)}"
                f" — nível {risco.ROTULOS[fator.nivel].lower()}{hora}"
            )
    if avaliacao.recomendacoes:
        linhas += ["", "Recomendações:"] + [f"  - {texto}" for texto in avaliacao.recomendacoes]
    if avaliacao.dados_coletados_em:
        linhas += ["", f"Previsão coletada em {_data_hora_br(avaliacao.dados_coletados_em)}."]
    if avaliacao.desatualizado:
        linhas.append("Atenção: a previsão usada está desatualizada.")
    linhas += [
        "", f"Detalhes: {config.URL_PUBLICA}/eventos/{evento['id']}", "", AVISO_RESPONSABILIDADE,
        f"Fonte: {avaliacao.fonte}.",
    ]
    return titulo, "\n".join(linhas)


# --- Avisos oficiais -----------------------------------------------------------------
def avisos_oficiais_novos(conn: sqlite3.Connection, cidade_id: int | None = None,
                          agora: datetime | None = None) -> int:
    """Avisa as contas com localidade ativa na cidade de cada aviso oficial vigente.

    Cada aviso gera uma notificação por conta, uma única vez (chave com o id do
    aviso). Vale para quem é dono da localidade e para os gestores com acesso.
    Devolve quantas notificações novas entraram na central.
    """
    filtro, parametros = ("WHERE c.id = ?", [cidade_id]) if cidade_id is not None else ("", [])
    cidades = conn.execute(f"SELECT c.id, c.nome, c.timezone FROM cidades c {filtro}", parametros).fetchall()
    novas = 0
    for cidade in cidades:
        momento = localidades.agora_local(cidade["timezone"], agora).isoformat(timespec="minutes")
        avisos = conn.execute(
            "SELECT * FROM avisos_oficiais WHERE cidade_id = ? AND (fim IS NULL OR fim >= ?) ORDER BY inicio",
            (cidade["id"], momento[:16]),
        ).fetchall()
        if not avisos:
            continue
        contas_ids = [r[0] for r in conn.execute(
            "SELECT l.conta_id FROM localidades_monitoradas l WHERE l.cidade_id = ? AND l.ativa = 1 "
            "UNION SELECT a.conta_id FROM acessos_localidades a JOIN localidades_monitoradas l "
            "ON l.id = a.localidade_id WHERE l.cidade_id = ? AND l.ativa = 1",
            (cidade["id"], cidade["id"]),
        )]
        for aviso in avisos:
            severidade = (aviso["severidade"] or "").lower()
            nivel = risco.SEVERIDADE_AVISO.get(severidade, "moderado")
            rotulo = risco.ROTULOS_SEVERIDADE.get(severidade, "não informada").lower()
            titulo = f"Aviso oficial: {aviso['evento'] or aviso['titulo'] or 'aviso'} — {cidade['nome']}"
            periodo = " a ".join(p.replace("T", " ")[:16] for p in (aviso["inicio"], aviso["fim"]) if p)
            conteudo = "\n".join(filter(None, [
                f"Severidade: {rotulo}.",
                f"Período: {periodo}." if periodo else None,
                (aviso["descricao"] or "")[:600] or None,
                f"Origem: {aviso['origem']}" if aviso["origem"] else None,
                "Este é um aviso de órgão oficial, repassado pela Visual Crossing. Siga as orientações "
                "do órgão emissor e da Defesa Civil (199).",
                config.ATRIBUICAO_COMPLETA,
            ]))
            for conta_id in contas_ids:
                conta = contas.obter(conn, conta_id)
                if conta is None:
                    continue
                novas += sum(1 for _ in notificar_conta(
                    conn, conta, tipo="aviso_oficial", titulo=titulo, conteudo=conteudo,
                    chave=f"aviso:{cidade['id']}:{aviso['aviso_id']}", criticidade=nivel,
                    motivo=f"Aviso oficial vigente em {cidade['nome']}", agora=agora, cidade_id=cidade["id"],
                )[:1])
    return novas


def decidir_tipo(anterior: str | None, novo: str, minimo: str, notificar_reducao: bool,
                 mudou_fatores: bool) -> str | None:
    """Que notificação uma mudança de classificação gera (ou None)."""
    o_ant = risco.ORDEM.get(anterior, -1) if anterior else -1
    o_novo, o_min = risco.ORDEM[novo], risco.ORDEM[minimo]
    if novo == risco.INSUFICIENTE:
        return "falha_monitoramento" if o_ant >= o_min else None
    if o_novo > o_ant and o_novo >= o_min:
        return "risco_aumentou"
    if o_novo < o_ant and o_ant >= o_min:
        return "risco_reduziu" if notificar_reducao else None
    if o_novo == o_ant and o_novo >= o_min and mudou_fatores:
        return "mudanca_previsao"
    return None


def risco_alterado(conn: sqlite3.Connection, evento: sqlite3.Row, resultado: Any) -> list[int]:
    """Gancho do monitoramento: notifica o dono e os responsáveis confirmados."""
    avaliacao: risco.Avaliacao | None = resultado.avaliacao
    if avaliacao is None:
        return []
    prefs_evento = eventos.preferencias(evento)
    anterior = resultado.nivel_anterior
    tipo = decidir_tipo(anterior, avaliacao.nivel, prefs_evento["nivel_minimo"],
                        prefs_evento["notificar_reducao"], mudou_fatores=True)
    if tipo is None:
        return []
    titulo, conteudo = mensagem_risco(evento, avaliacao, anterior)
    if tipo == "falha_monitoramento":
        titulo = f"[ClimaOps] Sem dados suficientes para «{evento['nome']}»"
    assinatura = hashlib.sha256(repr(avaliacao.assinatura()).encode()).hexdigest()[:10]
    dono = contas.obter(conn, evento["conta_id"])
    # Na mesma situação, uma notificação por dia (evita repetir a cada coleta).
    hoje = localidades.agora_local(evento["fuso"]).date().isoformat()
    criticidade = avaliacao.nivel if avaliacao.nivel in ("moderado", "alto", "critico") else "info"
    if dono and tipo == "mudanca_previsao":
        # Mesma classificação com fatores diferentes: respeita a frequência do perfil.
        horas = max(int(preferencias.efetivas(conn, dono).get("frequencia_horas") or 6), 1)
        janela = int(time.time() // (horas * 3600))
        chave = f"risco:{evento['id']}:{tipo}:{janela}"
    else:
        chave = f"risco:{evento['id']}:{tipo}:{avaliacao.nivel}:{assinatura}:{hoje}"
    refs = dict(evento_id=evento["id"], localidade_id=evento["localidade_id"], cidade_id=evento["cidade_id"])
    motivo = f"Evento monitorado; nível mínimo do evento: {risco.ROTULOS[prefs_evento['nivel_minimo']].lower()}."
    ids: list[int] = []
    if tipo == "falha_monitoramento":
        # Falta de dados é assunto da central do dono, não de e-mail para todos.
        if dono and dono.ativo:
            novo = criar(conn, canal="app", tipo=tipo, titulo=titulo, conteudo=conteudo,
                         conta_id=dono.id, motivo=motivo, chave=f"{chave}:app:{dono.id}", **refs)
            ids += [novo] if novo else []
        return ids
    if dono:
        # O nível mínimo já foi aplicado pelas preferências do evento.
        ids += notificar_conta(conn, dono, tipo=tipo, titulo=titulo, conteudo=conteudo, chave=chave,
                               criticidade=criticidade, motivo=motivo, respeitar_nivel=False, **refs)
    for destinatario in eventos.responsaveis(conn, evento["id"]):
        if dono and destinatario["email"].lower() == dono.email.lower():
            continue
        novo = notificar_destinatario(conn, destinatario, tipo=tipo, titulo=titulo, conteudo=conteudo,
                                      chave=chave, criticidade=criticidade, motivo=motivo, **refs)
        if novo:
            ids.append(novo)
    return ids


# --- Fila ----------------------------------------------------------------------
def _reservar(conn: sqlite3.Connection, notificacao_id: int, dono: str, agora: float) -> bool:
    cursor = conn.execute(
        "UPDATE notificacoes SET status = 'enviando', travada_por = ?, travada_ate = ? "
        "WHERE id = ? AND status = 'pendente'",
        (dono, agora + LEASE_S, notificacao_id),
    )
    conn.commit()
    return cursor.rowcount == 1


def recuperar_interrompidas(conn: sqlite3.Connection, agora: float | None = None) -> int:
    """Envios que ficaram "enviando" além da reserva: o processo caiu no meio.

    Não dá para saber se a mensagem saiu. Na central (app) não há risco; nos
    demais canais, marca como incerta em vez de reenviar e duplicar.
    """
    agora = agora or time.time()
    cursor = conn.execute(
        "UPDATE notificacoes SET status = 'incerta', travada_por = NULL, travada_ate = NULL, "
        "erro = 'O envio foi interrompido; não é possível saber se a mensagem chegou.' "
        "WHERE status = 'enviando' AND travada_ate < ?",
        (agora,),
    )
    conn.commit()
    return cursor.rowcount


def _concluir(conn: sqlite3.Connection, linha: sqlite3.Row, resultado: canais.Resultado, agora: float) -> str:
    tentativas = linha["tentativas"] + 1
    erro = (resultado.erro or "")[:500] or None
    if resultado.estado in (canais.ENVIADA, canais.SIMULADA):
        status, proxima = ("enviada" if resultado.estado == canais.ENVIADA else "simulada"), None
    elif resultado.estado == canais.AMBIGUA:
        status, proxima = "incerta", None
    elif resultado.estado == canais.TEMPORARIA and tentativas < linha["max_tentativas"]:
        status, proxima = "pendente", agora + espera(tentativas)
    else:
        status, proxima = "falha", None
    conn.execute(
        "UPDATE notificacoes SET status = ?, tentativas = ?, proxima_tentativa_em = ?, erro = ?, "
        "enviada_em = ?, travada_por = NULL, travada_ate = NULL WHERE id = ?",
        (status, tentativas, proxima, erro,
         banco.agora_utc() if status in ("enviada", "simulada") else None, linha["id"]),
    )
    conn.commit()
    return status


def processar_fila(conn: sqlite3.Connection, limite: int = LOTE_PADRAO, agora: float | None = None) -> dict[str, int]:
    """Envia as notificações pendentes vencidas. Devolve a contagem por status final."""
    agora = agora or time.time()
    contagem: dict[str, int] = {"interrompidas": recuperar_interrompidas(conn, agora)}
    dono = uuid.uuid4().hex
    candidatos = conn.execute(
        "SELECT id FROM notificacoes WHERE status = 'pendente' AND proxima_tentativa_em <= ? "
        "ORDER BY proxima_tentativa_em, id LIMIT ?",
        (agora, limite),
    ).fetchall()
    for (notificacao_id,) in candidatos:
        if not _reservar(conn, notificacao_id, dono, agora):
            continue  # outro processo pegou
        linha = conn.execute("SELECT * FROM notificacoes WHERE id = ?", (notificacao_id,)).fetchone()
        canal = canais.CANAIS.get(linha["canal"])
        try:
            resultado = canal.enviar(conn, linha) if canal else canais.Resultado(
                canais.DEFINITIVA, f"Canal {linha['canal']} indisponível.")
        except Exception as erro:  # noqa: BLE001 - uma falha não pode parar a fila
            log.exception("Erro inesperado ao enviar a notificação %s", notificacao_id)
            resultado = canais.Resultado(canais.TEMPORARIA, f"Erro inesperado: {type(erro).__name__}")
        status = _concluir(conn, linha, resultado, time.time())
        contagem[status] = contagem.get(status, 0) + 1
        if status in ("falha", "incerta"):
            log.warning("Notificação %s (%s): %s — %s", notificacao_id, linha["canal"], status, resultado.erro)
    return contagem


def reenviar(conn: sqlite3.Connection, notificacao_id: int) -> bool:
    """Volta para a fila uma notificação que falhou ou ficou incerta (decisão do administrador)."""
    cursor = conn.execute(
        "UPDATE notificacoes SET status = 'pendente', tentativas = 0, proxima_tentativa_em = ?, "
        "erro = NULL WHERE id = ? AND status IN ('falha', 'incerta', 'cancelada')",
        (time.time(), notificacao_id),
    )
    return cursor.rowcount == 1


def cancelar(conn: sqlite3.Connection, notificacao_id: int) -> bool:
    cursor = conn.execute(
        "UPDATE notificacoes SET status = 'cancelada', travada_por = NULL, travada_ate = NULL "
        "WHERE id = ? AND status IN ('pendente', 'falha', 'incerta')",
        (notificacao_id,),
    )
    return cursor.rowcount == 1


def cancelar_do_destinatario(conn: sqlite3.Connection, *, conta_id: int | None = None,
                             destinatario_id: int | None = None, canal: str = "email") -> int:
    """Descadastro: o que ainda estava na fila para esse endereço não sai mais."""
    coluna, valor = ("conta_id", conta_id) if conta_id else ("destinatario_id", destinatario_id)
    cursor = conn.execute(
        f"UPDATE notificacoes SET status = 'cancelada' WHERE {coluna} = ? AND canal = ? "
        "AND status = 'pendente'",
        (valor, canal),
    )
    return cursor.rowcount


# --- Consulta ------------------------------------------------------------------
def da_conta(conn: sqlite3.Connection, conta_id: int, apenas_nao_lidas: bool = False,
             limite: int = 100) -> list[sqlite3.Row]:
    filtro = " AND lida_em IS NULL" if apenas_nao_lidas else ""
    return conn.execute(
        f"SELECT * FROM notificacoes WHERE conta_id = ? AND canal = 'app'{filtro} "
        "ORDER BY criado_em DESC, id DESC LIMIT ?",
        (conta_id, limite),
    ).fetchall()


def nao_lidas(conn: sqlite3.Connection, conta_id: int) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM notificacoes WHERE conta_id = ? AND canal = 'app' AND lida_em IS NULL",
        (conta_id,),
    ).fetchone()[0]


def marcar_lida(conn: sqlite3.Connection, conta_id: int, notificacao_id: int | None = None) -> int:
    sql = "UPDATE notificacoes SET lida_em = ? WHERE conta_id = ? AND canal = 'app' AND lida_em IS NULL"
    parametros: list[Any] = [banco.agora_utc(), conta_id]
    if notificacao_id is not None:
        sql += " AND id = ?"
        parametros.append(notificacao_id)
    return conn.execute(sql, parametros).rowcount


def entregas(conn: sqlite3.Connection, conta_id: int, limite: int = 100) -> list[sqlite3.Row]:
    """Envios externos (e-mail, Telegram, webhook) da conta, com o status de cada um."""
    return conn.execute(
        "SELECT * FROM notificacoes WHERE conta_id = ? AND canal != 'app' "
        "ORDER BY criado_em DESC, id DESC LIMIT ?",
        (conta_id, limite),
    ).fetchall()


def fila(conn: sqlite3.Connection, status: Iterable[str] | None = None, limite: int = 200) -> list[sqlite3.Row]:
    """Visão do administrador: envios externos, sem o conteúdo."""
    sql = (
        "SELECT n.id, n.canal, n.tipo, n.criticidade, n.titulo, n.status, n.tentativas, "
        "n.max_tentativas, n.proxima_tentativa_em, n.enviada_em, n.erro, n.criado_em, n.endereco, "
        "c.nome AS conta_nome FROM notificacoes n LEFT JOIN contas c ON c.id = n.conta_id "
        "WHERE n.canal != 'app'"
    )
    parametros: list[Any] = []
    lista = list(status or [])
    if lista:
        sql += f" AND n.status IN ({', '.join('?' for _ in lista)})"
        parametros += lista
    return conn.execute(sql + " ORDER BY n.id DESC LIMIT ?", (*parametros, limite)).fetchall()


def resumo_fila(conn: sqlite3.Connection) -> dict[str, int]:
    return {
        linha["status"]: linha["total"]
        for linha in conn.execute(
            "SELECT status, COUNT(*) AS total FROM notificacoes WHERE canal != 'app' GROUP BY status"
        )
    }
