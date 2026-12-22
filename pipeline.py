"""Fluxo principal: cache, API, JSON, banco e alertas."""

from __future__ import annotations

import logging
import re
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Callable, Iterable

import alertas
import api_clima
import armazenamento
import banco
import config
import consumo
import execucoes
import travas
from alertas import ResumoEnvio
from armazenamento import ErroArquivoJSON

log = logging.getLogger("climaops.pipeline")

# Quanto o envio espera se outra rotina estiver enviando alertas no momento.
ESPERA_TRAVA_NOTIFICACOES_S = 60

REGEX_EMAIL = re.compile(r"[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
TAMANHO_MAXIMO_EMAIL = 254
TAMANHO_MAXIMO_NOME = 100
TAMANHO_MAXIMO_CIDADE = 120


class DadosInvalidos(ValueError):
    """Dados do cadastro rejeitados antes de qualquer chamada à API."""


@dataclass
class ResultadoCidade:
    """Resultado do processamento de uma cidade."""

    dados: dict[str, Any]
    caminho_json: Path
    cidade_id: int
    nome: str
    usou_cache: bool
    envio: ResumoEnvio = field(default_factory=ResumoEnvio)
    eventos_avaliados: int = 0
    riscos_alterados: int = 0


@dataclass
class ResultadoLote:
    """Resultado do processamento em lote (--todas)."""

    processadas: list[ResultadoCidade] = field(default_factory=list)
    falhas: list[str] = field(default_factory=list)
    envio: ResumoEnvio = field(default_factory=ResumoEnvio)


@dataclass
class EntregaConfirmacao:
    """O que aconteceu com o e-mail que pede a confirmação do cadastro."""

    simulado: bool = False
    falha: str | None = None


@dataclass
class ResultadoCadastro:
    """Resultado do cadastro de um usuário."""

    usuario_id: int
    cidade: str
    entrega: EntregaConfirmacao


@dataclass
class ResultadoConfirmacao:
    """Resultado do clique no link de confirmação."""

    cidade: str
    ja_confirmado: bool = False
    envio: ResumoEnvio = field(default_factory=ResumoEnvio)
    erro_alertas: str | None = None


# --- Uma cidade ------------------------------------------------------------
def _obter_dados(
    cidade: str, inicio: str | date | None, fim: str | date | None
) -> tuple[dict[str, Any], Path, bool]:
    """Previsão passa pelo cache; histórico sempre baixa e fica fora dele.

    Todo download passa pelo controle de consumo (pausa após 429 e teto diário).
    """
    if not inicio:
        dados, caminho, usou_cache = armazenamento.obter_com_cache(cidade, consumo.baixar)
        if usou_cache:
            consumo.registrar_cache()
        return dados, caminho, usou_cache
    dados = consumo.baixar(cidade, inicio, fim)
    return dados, armazenamento.salvar_json(dados, cidade, inicio, fim), False


def _referencia_arquivo(caminho: Path) -> str:
    """Guarda só o nome se o arquivo está em dados_json/; senão, o caminho completo."""
    completo = caminho.resolve()
    if completo.parent == config.DIR_JSON.resolve():
        return completo.name
    return str(completo)


def _gravar_no_banco(
    conn: sqlite3.Connection,
    dados: dict[str, Any],
    consulta: str,
    caminho: Path,
    previsao: bool = True,
) -> tuple[int, str]:
    coletado_em = armazenamento.data_coleta(caminho).isoformat()
    cidade_id = banco.salvar_resposta(
        conn, dados, consulta, _referencia_arquivo(caminho), coletado_em, previsao
    )
    return cidade_id, banco.obter_cidade(conn, cidade_id)["nome"]


def processar_cidade(
    cidade: str,
    inicio: str | date | None = None,
    fim: str | date | None = None,
    enviar_alertas: bool = True,
) -> ResultadoCidade:
    """Executa o fluxo completo de uma cidade. Histórico não dispara alertas."""
    dados, caminho, usou_cache = _obter_dados(cidade, inicio, fim)
    # A gravação é confirmada antes do envio: a trava de notificações usa outra
    # conexão, que esperaria por esta transação se ela continuasse aberta.
    with banco.abrir() as conn:
        cidade_id, nome = _gravar_no_banco(conn, dados, cidade, caminho, previsao=not inicio)
    envio = ResumoEnvio()
    avaliados = alterados = 0
    if not inicio:
        avaliados, alterados = monitorar_eventos(cidade_id, notificar=enviar_alertas)
    if enviar_alertas and not inicio:
        envio = notificar_cidade(cidade_id, nome, dados)
    return ResultadoCidade(dados, caminho, cidade_id, nome, usou_cache, envio, avaliados, alterados)


def monitorar_eventos(cidade_id: int | None = None, notificar: bool = True) -> tuple[int, int]:
    """Reclassifica o risco dos eventos com os dados gravados (sem chamar a API).

    As mudanças viram notificações na fila; o envio é feito por --notificacoes.
    Uma falha aqui não desfaz a coleta, que já foi gravada. Devolve
    (eventos avaliados, classificações alteradas).
    """
    import monitoramento
    import notificacoes

    try:
        with banco.abrir() as conn:
            resultados = monitoramento.monitorar(
                conn, cidade_id, ao_mudar=notificacoes.risco_alterado if notificar else None
            )
            avisos = notificacoes.avisos_oficiais_novos(conn, cidade_id) if notificar else 0
    except Exception:  # noqa: BLE001 - o monitoramento não pode derrubar a coleta
        log.exception("Falha ao reclassificar os eventos da cidade %s", cidade_id)
        execucoes.anotar(f"Cidade {cidade_id}: falha ao reclassificar os eventos")
        return 0, 0
    alterados = sum(1 for r in resultados if r.mudou)
    if avisos:
        execucoes.anotar(f"Cidade {cidade_id}: {avisos} notificação(ões) de aviso oficial")
    if resultados:
        execucoes.anotar(f"Cidade {cidade_id}: {len(resultados)} evento(s) avaliado(s), {alterados} mudança(s)")
    return len(resultados), alterados


def notificar_cidade(
    cidade_id: int,
    nome: str,
    dados: dict[str, Any],
    usuario_ids: Iterable[int] | None = None,
) -> ResumoEnvio:
    """Avalia e envia os alertas sob a trava de notificações.

    Duas rotinas ao mesmo tempo (o agendamento e um clique de confirmação, por
    exemplo) poderiam ler "ainda não enviado" juntas e mandar o mesmo alerta duas
    vezes. Com a trava, a segunda espera a primeira registrar o que enviou.
    """
    try:
        with travas.trava(
            travas.NOTIFICACOES, prazo_s=900, espera_s=ESPERA_TRAVA_NOTIFICACOES_S
        ), banco.abrir() as conn:
            if usuario_ids is None:
                usuarios = banco.usuarios_da_cidade(conn, cidade_id)
            else:
                usuarios = [u for u in (banco.obter_usuario(conn, i) for i in usuario_ids) if u]
            return alertas.notificar_usuarios(conn, nome, dados, usuarios)
    except travas.TravaOcupada:
        log.warning("Envio adiado: outra rotina está enviando alertas")
        return ResumoEnvio(
            falhas=[f"{nome}: envio adiado porque outra rotina está enviando alertas"]
        )


# --- Lote ------------------------------------------------------------------
def _processar_item(consulta: str, enviar_alertas: bool, lote: ResultadoLote) -> bool:
    """Processa uma cidade do lote. Devolve True se a API pode ter sido chamada.

    Um erro inesperado em uma cidade (banco ocupado, JSON estranho) vira falha
    dela, sem interromper as demais. O 429 sobe, porque vale para todas.
    """
    try:
        resultado = processar_cidade(consulta, enviar_alertas=enviar_alertas)
    except api_clima.LimiteExcedido:
        raise
    except api_clima.ErroAPI as erro:
        lote.falhas.append(f"{consulta}: {erro}")
        execucoes.contar(cidades_falha=1)
        return True
    except Exception as erro:  # noqa: BLE001 (isolamento proposital entre cidades)
        log.exception("Falha inesperada ao processar uma cidade do lote")
        lote.falhas.append(f"{consulta}: erro inesperado ({type(erro).__name__})")
        execucoes.contar(cidades_falha=1)
        return True
    lote.processadas.append(resultado)
    lote.envio.somar(resultado.envio)
    execucoes.contar(cidades_ok=1)
    return not resultado.usou_cache


def processar_todas(
    enviar_alertas: bool = True, a_cada_cidade: Callable[[], object] | None = None
) -> ResultadoLote:
    """Atualiza as cidades acompanhadas, com pausa depois de cada chamada real.

    Entram as cidades com assinantes confirmados e as das localidades ativas,
    começando pelas que têm o evento mais próximo.

    A falha de uma cidade não interrompe as outras. A exceção é o HTTP 429: o limite
    vale para o IP inteiro, então insistir só prolongaria o bloqueio.
    """
    with banco.abrir() as conn:
        import monitoramento

        consultas = [c["consulta"] for c in monitoramento.cidades_prioritarias(conn)]
    lote = ResultadoLote()
    for indice, consulta in enumerate(consultas):
        try:
            chamou_api = _processar_item(consulta, enviar_alertas, lote)
        except api_clima.LimiteExcedido as erro:
            restantes = consultas[indice + 1:]
            lote.falhas.append(f"{consulta}: {erro}")
            lote.falhas.extend(f"{c}: não processada (limite da API)" for c in restantes)
            execucoes.contar(cidades_falha=1 + len(restantes))
            break
        if a_cada_cidade:
            a_cada_cidade()
        if chamou_api and indice < len(consultas) - 1:
            time.sleep(config.PAUSA_ENTRE_CIDADES_S)
    return lote


# --- Importação ------------------------------------------------------------
def importar_json(caminho: str | Path) -> tuple[str, int]:
    """Importa um JSON antigo para o banco, sem enviar alertas.

    Devolve (nome da cidade, quantidade de dias no arquivo).
    """
    arquivo = Path(caminho)
    dados = armazenamento.carregar_json(arquivo)
    consulta = dados.get("address") or dados.get("resolvedAddress")
    dias = dados.get("days")
    if not consulta or not isinstance(dias, list):
        raise ErroArquivoJSON(f"{arquivo} não parece ser uma resposta da API de previsão.")
    # Um arquivo só com observações (source "obs") é histórico, não previsão.
    fontes = {d.get("source") for d in dias if isinstance(d, dict)}
    previsao = fontes != {"obs"}
    with banco.abrir() as conn:
        _, nome = _gravar_no_banco(conn, dados, str(consulta), arquivo, previsao)
    return nome, len(dias)


# --- Cadastro --------------------------------------------------------------
def validar_cadastro(nome: str, email: str, cidade: str) -> tuple[str, str, str]:
    """Normaliza e valida os dados. Levanta DadosInvalidos com a mensagem para o usuário."""
    nome, email, cidade = (nome or "").strip(), (email or "").strip().lower(), (cidade or "").strip()
    if not nome or len(nome) > TAMANHO_MAXIMO_NOME or not nome.isprintable():
        raise DadosInvalidos(f"Informe um nome com até {TAMANHO_MAXIMO_NOME} caracteres.")
    if len(email) > TAMANHO_MAXIMO_EMAIL or not REGEX_EMAIL.fullmatch(email):
        raise DadosInvalidos("Informe um e-mail válido.")
    validar_cidade(cidade)
    return nome, email, cidade


def validar_cidade(cidade: str) -> None:
    if not cidade or len(cidade) > TAMANHO_MAXIMO_CIDADE:
        raise DadosInvalidos(f"Informe uma cidade com até {TAMANHO_MAXIMO_CIDADE} caracteres.")


def _enviar_confirmacao(usuario: sqlite3.Row, cidade: str) -> EntregaConfirmacao:
    try:
        return EntregaConfirmacao(simulado=alertas.enviar_confirmacao(usuario, cidade))
    except (alertas.ErroEnvioEmail, ValueError) as erro:
        return EntregaConfirmacao(falha=f"{usuario['email']}: {erro}")


def cadastrar_usuario(nome: str, email: str, cidade: str) -> ResultadoCadastro:
    """Cadastra o usuário como pendente e pede a confirmação do e-mail.

    Nenhum alerta sai antes da confirmação, para não enviar mensagens a quem não pediu.
    A consulta à API valida a cidade e une grafias diferentes em uma só. As validações
    locais vêm antes, para não gastar cota à toa.
    """
    nome, email, cidade = validar_cadastro(nome, email, cidade)
    with banco.abrir() as conn:
        if banco.email_cadastrado(conn, email):
            raise banco.EmailDuplicado(f"O e-mail {email} já está cadastrado.")
    resultado = processar_cidade(cidade, enviar_alertas=False)
    with banco.abrir() as conn:
        usuario_id = banco.adicionar_usuario(conn, nome, email, resultado.cidade_id)
        usuario = banco.obter_usuario(conn, usuario_id)
    return ResultadoCadastro(usuario_id, resultado.nome, _enviar_confirmacao(usuario, resultado.nome))


def reenviar_confirmacao(usuario_id: int) -> EntregaConfirmacao | None:
    """Envia de novo o pedido de confirmação. Devolve None se não houver o que confirmar."""
    with banco.abrir() as conn:
        usuario = banco.obter_usuario(conn, usuario_id)
        if usuario is None or usuario["confirmado_em"]:
            return None
        cidade = banco.obter_cidade(conn, usuario["cidade_id"])
    return _enviar_confirmacao(usuario, cidade["nome"])


def _enviar_alertas_ativos(
    usuario_id: int, consulta: str, confirmacao: ResultadoConfirmacao
) -> None:
    """Envia os alertas ativos a quem acabou de confirmar.

    Se a API falhar, o cadastro continua confirmado e a próxima atualização envia.
    """
    try:
        resultado = processar_cidade(consulta, enviar_alertas=False)
    except api_clima.ErroAPI as erro:
        confirmacao.erro_alertas = str(erro)
        return
    confirmacao.envio = notificar_cidade(
        resultado.cidade_id, resultado.nome, resultado.dados, [usuario_id]
    )


def confirmar_cadastro(token: str) -> ResultadoConfirmacao | None:
    """Confirma o e-mail e envia os alertas ativos. Devolve None se o token não existir."""
    with banco.abrir() as conn:
        usuario = banco.usuario_por_token(conn, token)
        if usuario is None:
            return None
        cidade = banco.obter_cidade(conn, usuario["cidade_id"])
        ja_confirmado = not banco.confirmar_usuario(conn, usuario["id"])
    confirmacao = ResultadoConfirmacao(cidade["nome"], ja_confirmado)
    if not ja_confirmado:
        _enviar_alertas_ativos(usuario["id"], cidade["consulta"], confirmacao)
    return confirmacao


def descadastrar(token: str) -> bool:
    """Remove o usuário dono do token. Devolve False se o token não existir."""
    with banco.abrir() as conn:
        usuario = banco.usuario_por_token(conn, token)
        return usuario is not None and banco.remover_usuario(conn, usuario["id"])
