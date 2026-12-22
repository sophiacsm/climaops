"""Política de retenção: lista e, só com confirmação, remove dados antigos.

Nada é apagado automaticamente. O comando `main.py --limpar` mostra o plano; com
`--confirmar`, faz um backup e então executa. Os prazos ficam em config.py.

Não entram na limpeza: previsões diárias, histórico de versões das previsões,
observações, cidades, consultas, contas, eventos, usuários confirmados e
backups manuais.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import armazenamento
import backup
import banco
import config


@dataclass
class Plano:
    json_antigos: list[Path] = field(default_factory=list)
    pendentes: list[int] = field(default_factory=list)  # ids de usuários não confirmados
    alertas: int = 0
    execucoes: int = 0
    uso_api: int = 0
    horas: int = 0
    notificacoes: int = 0

    def vazio(self) -> bool:
        return not (self.json_antigos or self.pendentes or self.alertas or self.execucoes or self.uso_api
                    or self.horas or self.notificacoes)

    def descrever(self) -> list[str]:
        return [
            f"{len(self.json_antigos)} arquivo(s) JSON com mais de {config.RETENCAO_JSON_DIAS} dias",
            f"{len(self.pendentes)} cadastro(s) não confirmado(s) há mais de {config.RETENCAO_PENDENTES_DIAS} dias",
            f"{self.alertas} registro(s) de alertas enviados há mais de {config.RETENCAO_ALERTAS_DIAS} dias",
            f"{self.execucoes} registro(s) de execuções com mais de {config.RETENCAO_EXECUCOES_DIAS} dias",
            f"{self.uso_api} dia(s) de uso da API com mais de {config.RETENCAO_USO_API_DIAS} dias",
            f"{self.horas} hora(s) de previsão de dias passados há mais de {config.RETENCAO_HORAS_DIAS} dias",
            f"{self.notificacoes} notificação(ões) finalizada(s) com mais de {config.RETENCAO_NOTIFICACOES_DIAS} dias",
        ]


def _limites(agora: datetime) -> dict[str, str]:
    """Datas de corte. Tabelas antigas usam hora local sem fuso; as novas, UTC."""
    sem_fuso = agora.replace(tzinfo=None)
    local = lambda dias: (sem_fuso - timedelta(days=dias)).isoformat(timespec="seconds")  # noqa: E731
    utc = agora.astimezone(timezone.utc)
    return {
        "pendentes": local(config.RETENCAO_PENDENTES_DIAS),
        "alertas": local(config.RETENCAO_ALERTAS_DIAS),
        "execucoes": (utc - timedelta(days=config.RETENCAO_EXECUCOES_DIAS)).isoformat(timespec="seconds"),
        "uso_api": (agora.date() - timedelta(days=config.RETENCAO_USO_API_DIAS)).isoformat(),
        "horas": (agora.date() - timedelta(days=config.RETENCAO_HORAS_DIAS)).isoformat(),
        "notificacoes": (utc - timedelta(days=config.RETENCAO_NOTIFICACOES_DIAS)).isoformat(timespec="seconds"),
    }


# Só notificações que já terminaram: as da fila nunca são apagadas.
_NOTIFICACOES_FINAIS = "status IN ('enviada', 'simulada', 'falha', 'incerta', 'cancelada')"


def _json_antigos(agora: datetime) -> list[Path]:
    if not config.DIR_JSON.is_dir():
        return []
    corte = agora.replace(tzinfo=None) - timedelta(days=config.RETENCAO_JSON_DIAS)
    antigos = []
    for caminho in sorted(config.DIR_JSON.glob("*.json")):
        coleta = armazenamento.data_coleta(caminho)
        if coleta < corte:
            antigos.append(caminho)
    return antigos


def planejar(agora: datetime | None = None) -> Plano:
    agora = agora or datetime.now().astimezone()
    cortes = _limites(agora)
    with banco.abrir() as conn:
        pendentes = [
            linha["id"] for linha in conn.execute(
                "SELECT id FROM usuarios WHERE confirmado_em IS NULL AND criado_em < ?",
                (cortes["pendentes"],),
            )
        ]
        contar = lambda sql, valor: conn.execute(sql, (valor,)).fetchone()[0]  # noqa: E731
        plano = Plano(
            json_antigos=_json_antigos(agora),
            pendentes=pendentes,
            alertas=contar("SELECT COUNT(*) FROM alertas_enviados WHERE enviado_em < ?", cortes["alertas"]),
            execucoes=contar(
                "SELECT COUNT(*) FROM execucoes WHERE iniciada_em < ? AND status != 'em_andamento'",
                cortes["execucoes"],
            ),
            uso_api=contar("SELECT COUNT(*) FROM uso_api WHERE dia < ?", cortes["uso_api"]),
            horas=contar("SELECT COUNT(*) FROM previsoes_horarias WHERE data_hora < ?", cortes["horas"]),
            notificacoes=contar(
                f"SELECT COUNT(*) FROM notificacoes WHERE criado_em < ? AND {_NOTIFICACOES_FINAIS}",
                cortes["notificacoes"],
            ),
        )
    return plano


def executar(agora: datetime | None = None) -> tuple[Plano, Path | None]:
    """Faz backup e aplica a retenção. Devolve o plano executado e o backup criado."""
    agora = agora or datetime.now().astimezone()
    plano = planejar(agora)
    if plano.vazio():
        return plano, None
    copia = backup.criar("pre_limpeza")
    cortes = _limites(agora)
    with banco.abrir() as conn:
        conn.executemany(
            "DELETE FROM usuarios WHERE id = ? AND confirmado_em IS NULL", [(i,) for i in plano.pendentes]
        )
        conn.execute("DELETE FROM alertas_enviados WHERE enviado_em < ?", (cortes["alertas"],))
        conn.execute(
            "DELETE FROM execucoes WHERE iniciada_em < ? AND status != 'em_andamento'",
            (cortes["execucoes"],),
        )
        conn.execute("DELETE FROM uso_api WHERE dia < ?", (cortes["uso_api"],))
        conn.execute("DELETE FROM previsoes_horarias WHERE data_hora < ?", (cortes["horas"],))
        conn.execute(
            f"DELETE FROM notificacoes WHERE criado_em < ? AND {_NOTIFICACOES_FINAIS}", (cortes["notificacoes"],)
        )
    for caminho in plano.json_antigos:
        caminho.unlink(missing_ok=True)
    return plano, copia
