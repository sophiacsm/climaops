"""Linha de comando do ClimaOps: previsão, alertas, backup, saúde e manutenção."""

from __future__ import annotations

import argparse
import logging
import sqlite3
import sys

import api_clima
import backup
import banco
import config
import execucoes
import migracoes
import pipeline
import registro
import retencao
import saude
import travas
from alertas import ResumoEnvio
from armazenamento import ErroArquivoJSON

log = logging.getLogger("climaops.main")
PRAZO_TRAVA_LOTE_S = 1800  # renovado a cada cidade
SAIDA_USO_INCORRETO = 2


def criar_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=f"{config.NOME_APP}: baixa a previsão, grava no banco e envia alertas por e-mail.",
        epilog=config.ATRIBUICAO_COMPLETA,
    )
    parser.add_argument(
        "cidade", nargs="?", help=f'cidade a processar (padrão: "{config.CIDADE_PADRAO}")'
    )
    acao = parser.add_mutually_exclusive_group()
    acao.add_argument(
        "--todas", action="store_true",
        help="atualiza as cidades com usuários e envia alertas (para cron ou Agendador)",
    )
    acao.add_argument("--importar", metavar="ARQ.json", help="importa um JSON antigo para o banco")
    acao.add_argument("--dump", metavar="ARQ.sql", help="exporta o banco como script SQL")
    acao.add_argument("--backup", action="store_true", help="cria um backup manual do banco")
    acao.add_argument("--restaurar", metavar="ARQ.db", help="restaura o banco a partir de um backup")
    acao.add_argument("--saude", action="store_true", help="mostra o relatório de saúde do sistema")
    acao.add_argument(
        "--limpar", action="store_true",
        help="mostra o que a política de retenção removeria (com --confirmar, remove)",
    )
    acao.add_argument(
        "--reverter-esquema", type=int, metavar="VERSAO",
        help="desfaz as migrações acima de VERSAO (exige --confirmar)",
    )
    acao.add_argument(
        "--monitorar", action="store_true",
        help="reclassifica o risco dos eventos com os dados já gravados (não chama a API)",
    )
    acao.add_argument(
        "--notificacoes", action="store_true",
        help="gera os boletins do dia e envia a fila de notificações (agende a cada 15 min)",
    )
    acao.add_argument(
        "--observacoes", action="store_true",
        help="busca o observado nos dias passados, para medir a precisão (agende 1 vez por dia)",
    )
    acao.add_argument(
        "--criar-admin", metavar="EMAIL",
        help="cria uma conta de administrador e mostra o link de convite (use com --nome)",
    )
    acao.add_argument(
        "--redefinir-senha", metavar="EMAIL",
        help="mostra um link para definir uma nova senha da conta (vale 1 hora, uso único)",
    )
    parser.add_argument("--nome", help="nome da conta criada com --criar-admin")
    parser.add_argument("--sem-alertas", action="store_true", help="não envia alertas")
    parser.add_argument(
        "--confirmar", action="store_true",
        help="confirma --restaurar, --limpar e --reverter-esquema",
    )
    return parser


def _imprimir_envio(envio: ResumoEnvio) -> None:
    print(f"Alertas: {envio.descrever()}")
    for falha in envio.falhas:
        print(f"Falha no envio para {falha}", file=sys.stderr)


def _contar_envio(envio: ResumoEnvio) -> None:
    execucoes.contar(emails=envio.emails, falhas_email=len(envio.falhas))
    for falha in envio.falhas:
        execucoes.anotar(f"envio: {falha}")


# --- Previsão e alertas ----------------------------------------------------
def _comando_cidade(cidade: str, enviar_alertas: bool) -> int:
    with execucoes.registrar("cidade"):
        resultado = pipeline.processar_cidade(cidade, enviar_alertas=enviar_alertas)
        execucoes.contar(cidades_ok=1)
        _contar_envio(resultado.envio)
    origem = "cache" if resultado.usou_cache else f"API (queryCost {resultado.dados.get('queryCost')})"
    print(f"Origem: {origem}")
    print(f"JSON: {resultado.caminho_json}\n")
    print(api_clima.montar_resumo(resultado.dados))
    print()
    if enviar_alertas:
        _imprimir_envio(resultado.envio)
    return 1 if resultado.envio.falhas else 0


def _backup_diario() -> None:
    """O backup diário não pode impedir a atualização: uma falha só é avisada."""
    try:
        novo = backup.criar_se_necessario()
    except (backup.ErroBackup, OSError, sqlite3.Error) as erro:
        print(f"Aviso: backup diário não realizado ({erro}).", file=sys.stderr)
        execucoes.anotar(f"backup diário falhou: {erro}")
        return
    if novo:
        print(f"Backup diário: {novo.name}")


def _executar_lote(enviar_alertas: bool, dono: str) -> int:
    _backup_diario()
    renovar = lambda: travas.renovar(travas.LOTE, dono, PRAZO_TRAVA_LOTE_S)  # noqa: E731
    lote = pipeline.processar_todas(enviar_alertas, a_cada_cidade=renovar)
    for resultado in lote.processadas:
        origem = "cache" if resultado.usou_cache else "API"
        print(f"{resultado.nome}: {origem}")
    for falha in lote.falhas:
        print(f"Falha em {falha}", file=sys.stderr)
        execucoes.anotar(falha)
    total = len(lote.processadas) + len(lote.falhas)
    print(f"Cidades processadas: {len(lote.processadas)} de {total}")
    if enviar_alertas:
        _imprimir_envio(lote.envio)
        _contar_envio(lote.envio)
    print(config.ATRIBUICAO_COMPLETA)
    return 1 if lote.falhas or lote.envio.falhas else 0


def _comando_todas(enviar_alertas: bool) -> int:
    """Só um --todas por vez: o agendamento pode disparar outro antes do fim deste."""
    with execucoes.registrar("todas") as execucao:
        try:
            dono = travas.adquirir(travas.LOTE, prazo_s=PRAZO_TRAVA_LOTE_S)
        except travas.TravaOcupada as erro:
            execucao.status = "ignorada"
            execucoes.anotar(str(erro))
            print(f"{erro} Nada a fazer agora.")
            return 0
        try:
            return _executar_lote(enviar_alertas, dono)
        finally:
            travas.liberar(travas.LOTE, dono)


def _comando_importar(caminho: str) -> int:
    with execucoes.registrar("importar"):
        nome, dias = pipeline.importar_json(caminho)
        execucoes.contar(cidades_ok=1)
    print(f"Importado: {nome} ({dias} dia(s) no arquivo).")
    print(config.ATRIBUICAO_COMPLETA)
    return 0


def _comando_dump(caminho: str) -> int:
    print(f"Banco exportado para {banco.exportar_sql(caminho)}.")
    print("Atenção: o arquivo contém nomes e e-mails dos usuários.")
    return 0


# --- Backup e esquema ------------------------------------------------------
def _comando_backup() -> int:
    with banco.abrir():  # garante o esquema atualizado antes de copiar
        pass
    destino = backup.criar()
    print(f"Backup criado: {destino}")
    print("Atenção: o backup contém nomes e e-mails dos usuários.")
    return 0


def _comando_restaurar(arquivo: str, confirmar: bool) -> int:
    if not confirmar:
        print(
            f"Isto substitui todo o conteúdo de {config.CAMINHO_BANCO} pelo backup {arquivo}.\n"
            "Antes, uma cópia do banco atual é guardada. Para prosseguir, repita com --confirmar.",
            file=sys.stderr,
        )
        return SAIDA_USO_INCORRETO
    anterior = backup.restaurar(arquivo)
    print(f"Banco restaurado a partir de {arquivo}.")
    print(f"O estado anterior foi guardado em {anterior}.")
    return 0


def _comando_reverter(alvo: int, confirmar: bool) -> int:
    if not config.CAMINHO_BANCO.is_file():
        raise backup.ErroBackup(f"O banco {config.CAMINHO_BANCO} não existe.")
    conn = sqlite3.connect(config.CAMINHO_BANCO, timeout=30)  # sem migrar ao abrir
    try:
        atual = migracoes.versao(conn)
        if not confirmar:
            print(
                f"O banco está na versão {atual} do esquema. Reverter para {alvo} apaga as "
                "tabelas criadas depois dela e os dados que elas contêm. Antes, é feito um "
                "backup. Repita com --confirmar para prosseguir.",
                file=sys.stderr,
            )
            return SAIDA_USO_INCORRETO
        if alvo < 1 or alvo >= atual:
            raise migracoes.ErroMigracao(f"Versão alvo inválida: {alvo} (o banco está na versão {atual}).")
        copia = backup.criar(f"pre_reversao_v{atual}_v{alvo}")
        desfeitas = migracoes.reverter(conn, alvo)
    finally:
        conn.close()
    print(f"Migrações desfeitas: {', '.join(map(str, desfeitas))}. Backup anterior: {copia}")
    print(
        "Atenção: esta versão da aplicação aplica as migrações de novo ao abrir o banco. "
        "Use a reversão junto com a versão anterior do código."
    )
    return 0


# --- Eventos, notificações e contas ---------------------------------------------
def _comando_monitorar(notificar: bool) -> int:
    with execucoes.registrar("monitorar"):
        avaliados, alterados = pipeline.monitorar_eventos(None, notificar=notificar)
    print(f"Eventos avaliados: {avaliados}; classificações alteradas: {alterados}.")
    if alterados and notificar:
        print("As notificações entraram na fila; o envio é feito por --notificacoes.")
    return 0


def _comando_notificacoes() -> int:
    """Só um envio por vez, para a mesma notificação não sair duas vezes."""
    import boletim
    import notificacoes

    with execucoes.registrar("notificacoes") as execucao:
        try:
            with travas.trava(travas.NOTIFICACOES, prazo_s=900, espera_s=0):
                with banco.abrir() as conn:
                    boletins = boletim.enviar_devidos(conn)
                with banco.abrir() as conn:
                    contagem = notificacoes.processar_fila(conn)
        except travas.TravaOcupada as erro:
            execucao.status = "ignorada"
            execucoes.anotar(str(erro))
            print(f"{erro} Nada a fazer agora.")
            return 0
        enviadas = contagem.get("enviada", 0) + contagem.get("simulada", 0)
        falhas = contagem.get("falha", 0) + contagem.get("incerta", 0)
        execucoes.contar(emails=enviadas, falhas_email=falhas)
        for chave, valor in sorted(contagem.items()):
            if valor:
                execucoes.anotar(f"{chave}: {valor}")
    print(f"Boletins gerados: {boletins}")
    rotulos = {"enviada": "enviadas", "simulada": "simuladas (sem SMTP)", "pendente": "reagendadas",
               "falha": "com falha", "incerta": "com entrega incerta",
               "interrompidas": "interrompidas antes (marcadas como incertas)"}
    partes = [f"{valor} {rotulos.get(chave, chave)}" for chave, valor in contagem.items() if valor]
    print("Fila: " + (", ".join(partes) if partes else "nada a enviar"))
    return 1 if falhas else 0


def _comando_observacoes() -> int:
    """Usa a mesma trava do --todas: as duas rotinas consomem a cota da API."""
    import precisao

    with execucoes.registrar("observacoes") as execucao:
        try:
            dono = travas.adquirir(travas.LOTE, prazo_s=PRAZO_TRAVA_LOTE_S)
        except travas.TravaOcupada as erro:
            execucao.status = "ignorada"
            execucoes.anotar(str(erro))
            print(f"{erro} Nada a fazer agora.")
            return 0
        try:
            resultado = precisao.coletar()
        finally:
            travas.liberar(travas.LOTE, dono)
        for falha in resultado.falhas:
            print(f"Falha em {falha}", file=sys.stderr)
            execucoes.anotar(falha)
    if resultado.cidades:
        print(f"Observações buscadas: {resultado.dias} dia(s) em {resultado.cidades} cidade(s).")
    elif not resultado.falhas:
        print("Nenhuma observação pendente: só são buscados os dias já encerrados que tenham previsão guardada "
              f"(até {config.OBSERVACOES_DIAS_MAX} dias atrás) e ainda sem observação.")
    print(config.ATRIBUICAO_COMPLETA)
    return 1 if resultado.falhas else 0


def _comando_criar_admin(email: str, nome: str | None) -> int:
    import contas

    if not nome:
        print("Informe o nome com --nome \"Nome Sobrenome\".", file=sys.stderr)
        return SAIDA_USO_INCORRETO
    try:
        with banco.abrir() as conn:
            conta_id = contas.criar(conn, nome, email, "admin")
            token = contas.emitir_token(conn, conta_id, "convite")
            contas.auditar(conn, None, "conta_criada_cli", "conta", conta_id, {"papel": "admin"})
    except contas.ErroConta as erro:
        print(f"Erro: {erro}", file=sys.stderr)
        return 1
    print(f"Administrador criado: {email}")
    print("Para definir a senha, abra em até 72 horas (uso único):")
    print(f"{config.URL_PUBLICA}/convite/{token}")
    return 0


def _comando_redefinir_senha(email: str) -> int:
    """Quem tem acesso ao terminal do servidor já controla o banco; aqui só se evita editá-lo à mão."""
    import contas

    with banco.abrir() as conn:
        conta = contas.por_email(conn, email)
        if conta is None:
            print(f"Nenhuma conta com o e-mail {email}.", file=sys.stderr)
            emails = [linha[0] for linha in conn.execute(
                "SELECT email FROM contas WHERE papel = 'admin' AND ativo = 1 ORDER BY id")]
            if emails:
                print("Administradores cadastrados: " + ", ".join(emails), file=sys.stderr)
            return 1
        if not conta.ativo:
            print(f"A conta {email} está desativada; reative-a em Administração › Contas.",
                  file=sys.stderr)
            return 1
        token = contas.emitir_token(conn, conta.id, "recuperacao")
        contas.auditar(conn, None, "recuperacao_cli", "conta", conta.id)
    print(f"Para definir uma nova senha de {email}, abra em até 1 hora (uso único):")
    print(f"{config.URL_PUBLICA}/redefinir/{token}")
    return 0


# --- Saúde e retenção ------------------------------------------------------
def _comando_saude() -> int:
    rel = saude.relatorio()
    print(f"{rel['aplicacao']} {rel['versao']}: {rel['rotulo']}")
    if "banco" in rel:
        b = rel["banco"]
        print(f"Banco: esquema v{b['versao_esquema']}, {b['tamanho_bytes'] // 1024} KB, "
              f"{b['cidades']} cidade(s), {b['usuarios_confirmados']} usuário(s) confirmado(s)")
        ultima = rel["execucoes"]["ultima_lote"]
        if ultima:
            print(f"Último --todas: {saude.hora_local(ultima['iniciada_em'])} ({ultima['status']})")
        sucesso = rel["execucoes"]["ultima_lote_sucesso"]
        print(f"Último --todas bem-sucedido: {saude.hora_local(sucesso['iniciada_em']) if sucesso else 'nenhum'}")
        hoje = rel["api"]["hoje"]
        taxa = hoje["taxa_cache"]
        print(f"API hoje: {hoje['requisicoes']} requisição(ões), {hoje['downloads_ok']} download(s), "
              f"{hoje['usos_cache']} uso(s) do cache"
              + (f", aproveitamento do cache de {taxa:.0%}" if taxa is not None else ""))
        print(f"Último backup: {rel['backup']['ultimo'] or 'nenhum'}")
        if rel["disco"]["livre_mb"] is not None:
            print(f"Disco livre: {rel['disco']['livre_mb']} MB")
        print(f"E-mail: {'SMTP configurado' if rel['email']['modo'] == 'smtp' else 'modo simulação'}")
    for problema in rel["problemas"]:
        print(f"- {problema}")
    return 1 if rel["status"] == saude.ERRO else 0


def _comando_limpar(confirmar: bool) -> int:
    if not confirmar:
        plano = retencao.planejar()
        print("A política de retenção removeria:")
        for linha in plano.descrever():
            print(f"- {linha}")
        if not plano.vazio():
            print("Nada foi removido. Para remover, repita com --confirmar (um backup é feito antes).")
        return 0
    plano, copia = retencao.executar()
    if copia is None:
        print("Nada a remover.")
        return 0
    print("Removido:")
    for linha in plano.descrever():
        print(f"- {linha}")
    print(f"Backup anterior à limpeza: {copia}")
    return 0


def _executar(args: argparse.Namespace) -> int:
    enviar_alertas = not args.sem_alertas
    if args.todas:
        return _comando_todas(enviar_alertas)
    if args.importar:
        return _comando_importar(args.importar)
    if args.dump:
        return _comando_dump(args.dump)
    if args.backup:
        return _comando_backup()
    if args.restaurar:
        return _comando_restaurar(args.restaurar, args.confirmar)
    if args.saude:
        return _comando_saude()
    if args.limpar:
        return _comando_limpar(args.confirmar)
    if args.reverter_esquema is not None:
        return _comando_reverter(args.reverter_esquema, args.confirmar)
    if args.monitorar:
        return _comando_monitorar(enviar_alertas)
    if args.notificacoes:
        return _comando_notificacoes()
    if args.observacoes:
        return _comando_observacoes()
    if args.criar_admin:
        return _comando_criar_admin(args.criar_admin, args.nome)
    if args.redefinir_senha:
        return _comando_redefinir_senha(args.redefinir_senha)
    return _comando_cidade(args.cidade or config.CIDADE_PADRAO, enviar_alertas)


def _tem_acao(args: argparse.Namespace) -> bool:
    return bool(
        args.todas or args.importar or args.dump or args.backup or args.restaurar
        or args.saude or args.limpar or args.reverter_esquema is not None
        or args.monitorar or args.notificacoes or args.observacoes or args.criar_admin
        or args.redefinir_senha
    )


def main(argv: list[str] | None = None) -> int:
    api_clima.forcar_utf8()
    parser = criar_parser()
    args = parser.parse_args(argv)
    if args.cidade and _tem_acao(args):
        parser.error("informe uma cidade OU uma das opções de ação, como --todas.")
    registro.configurar("cli")
    try:
        return _executar(args)
    except (
        api_clima.ErroAPI, ErroArquivoJSON, OSError, sqlite3.Error,
        backup.ErroBackup, migracoes.ErroMigracao,
    ) as erro:
        log.error("Comando terminou com erro: %s", erro)
        print(f"Erro: {erro}", file=sys.stderr)
        return 1
    finally:
        registro.encerrar()


if __name__ == "__main__":
    sys.exit(main())
