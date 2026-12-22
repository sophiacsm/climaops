"""Relatórios em CSV e PDF: riscos dos eventos e precisão das previsões.

O PDF é gerado aqui mesmo (texto e tabelas, fontes padrão do PDF), sem
dependências novas. Todo relatório leva a atribuição da Visual Crossing e o
aviso de que a classificação de risco é interna e não substitui os órgãos oficiais.
"""

from __future__ import annotations

import csv
import io
import sqlite3
from datetime import datetime
from typing import Any, Iterable, Sequence

import config
import eventos
import risco

AVISO = ("Classificação interna do ClimaOps, calculada a partir da previsão. Não é aviso oficial nem "
         "probabilidade de desastre. Em emergências, siga a Defesa Civil (199) e o INMET.")


# --- CSV ---------------------------------------------------------------------------
def _celula(valor: Any) -> Any:
    """Evita que planilhas executem fórmulas vindas de texto digitado (injeção de CSV)."""
    if isinstance(valor, str) and valor[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + valor
    return "" if valor is None else valor


def csv_bytes(cabecalho: Sequence[str], linhas: Iterable[Sequence[Any]], notas: Sequence[str] = ()) -> bytes:
    """CSV com ';' e BOM, como o Excel em português espera."""
    saida = io.StringIO()
    escritor = csv.writer(saida, delimiter=";", lineterminator="\r\n")
    escritor.writerow(cabecalho)
    for linha in linhas:
        escritor.writerow([_celula(v) for v in linha])
    for nota in (*notas, config.ATRIBUICAO_COMPLETA):
        escritor.writerow([f"# {nota}"])
    return ("﻿" + saida.getvalue()).encode("utf-8")


def _numero(valor: Any, casas: int = 1) -> str:
    if valor is None:
        return ""
    return f"{valor:.{casas}f}".replace(".", ",")


# --- Dados dos relatórios ------------------------------------------------------------
CABECALHO_RISCOS = ("Início", "Fim", "Evento", "Localidade", "Cidade", "Categoria", "Ambiente", "Status",
                    "Monitoramento", "Nível de risco", "Fatores relevantes", "Avaliado em")


def linhas_riscos(lista: Iterable[sqlite3.Row]) -> list[list[Any]]:
    linhas = []
    for evento in lista:
        detalhes = eventos.detalhes_risco(evento) or {}
        fatores = ", ".join(
            f"{f['rotulo']} ({risco.ROTULOS[f['nivel']].lower()})"
            for f in detalhes.get("fatores", []) if f["nivel"] != "baixo"
        )
        linhas.append([
            evento["inicio"].replace("T", " "), evento["fim"].replace("T", " "), evento["nome"],
            evento["localidade_nome"], evento["cidade_nome"], eventos.CATEGORIAS.get(evento["categoria"]),
            eventos.AMBIENTES.get(evento["ambiente"]), eventos.STATUS.get(evento["status"]),
            eventos.MONITORAMENTO.get(evento["monitoramento"]),
            risco.ROTULOS.get(evento["risco_nivel"], "—") if evento["risco_nivel"] else "—",
            fatores or "—", (evento["risco_avaliado_em"] or "")[:16].replace("T", " "),
        ])
    return linhas


CABECALHO_PRECISAO = ("Antecedência (dias)", "Dias", "MAE máx. (°C)", "Viés máx. (°C)", "MAE mín. (°C)",
                      "Viés mín. (°C)", "MAE chuva (mm)", "Viés chuva (mm)", "Brier chuva")


def linhas_precisao(dados: dict[str, Any]) -> list[list[Any]]:
    return [
        [
            linha["antecedencia"], linha["dias"],
            _numero(linha["tempmax"]["mae"]), _numero(linha["tempmax"]["vies"]),
            _numero(linha["tempmin"]["mae"]), _numero(linha["tempmin"]["vies"]),
            _numero(linha["precip"]["mae"]), _numero(linha["precip"]["vies"]),
            _numero(linha["chuva"]["brier"], 3),
        ]
        for linha in dados["por_antecedencia"]
    ]


NOTAS_PRECISAO = (
    "Previsões comparadas apenas com observações (Visual Crossing, dias encerrados com fonte obs/comb).",
    "Viés = previsto - observado. Brier: dia chuvoso = chuva observada >= 1 mm; 0 é perfeito, 0,25 equivale a sempre 50%.",
)


# --- PDF ---------------------------------------------------------------------------------
_TROCAS = {"≥": ">=", "≤": "<=", "●": "", "▲": "", "◆": "", "■": "", "−": "-", "→": "->", "·": "-"}
A4 = (595.28, 841.89)
MARGEM = 48


def _largura(texto: str, tamanho: float) -> float:
    """Largura aproximada em Helvetica (suficiente para quebrar linhas e colunas)."""
    total = 0.0
    for c in texto:
        if c in " .,;:'|!il":
            total += 0.28
        elif c.isupper() or c in "mwMW%@":
            total += 0.70
        elif c.isdigit():
            total += 0.556
        else:
            total += 0.52
    return total * tamanho


def _texto_pdf(texto: str) -> bytes:
    for de, para in _TROCAS.items():
        texto = texto.replace(de, para)
    dados = texto.encode("cp1252", errors="replace")
    return dados.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


class DocumentoPDF:
    def __init__(self, titulo: str, subtitulo: str = "") -> None:
        self.titulo = titulo
        self.paginas: list[list[bytes]] = []
        self.y = 0.0
        self._nova_pagina()
        self.texto(titulo, 16, negrito=True)
        if subtitulo:
            self.texto(subtitulo, 9)
        self.espaco(6)

    def _nova_pagina(self) -> None:
        self.paginas.append([])
        self.y = A4[1] - MARGEM

    def _linha(self, x: float, texto: str, tamanho: float, negrito: bool = False) -> None:
        fonte = b"/F2" if negrito else b"/F1"
        self.paginas[-1].append(
            b"BT " + fonte + b" %.1f Tf %.2f %.2f Td (" % (tamanho, x, self.y) + _texto_pdf(texto) + b") Tj ET"
        )

    def _garantir(self, altura: float) -> None:
        if self.y - altura < MARGEM + 24:
            self._nova_pagina()

    def espaco(self, altura: float) -> None:
        self.y -= altura

    def _quebrar(self, texto: str, tamanho: float, largura: float) -> list[str]:
        linhas, atual = [], ""
        for palavra in texto.split():
            tentativa = f"{atual} {palavra}".strip()
            if _largura(tentativa, tamanho) <= largura or not atual:
                atual = tentativa
            else:
                linhas.append(atual)
                atual = palavra
        return [*linhas, atual] if atual else linhas or [""]

    def texto(self, texto: str, tamanho: float = 10, negrito: bool = False) -> None:
        for linha in self._quebrar(texto, tamanho, A4[0] - 2 * MARGEM):
            self._garantir(tamanho * 1.4)
            self.y -= tamanho * 1.4
            self._linha(MARGEM, linha, tamanho, negrito)

    def tabela(self, cabecalho: Sequence[str], linhas: Sequence[Sequence[Any]], pesos: Sequence[float],
               tamanho: float = 7.5) -> None:
        util = A4[0] - 2 * MARGEM
        larguras = [util * p / sum(pesos) for p in pesos]

        def desenhar(celulas: Sequence[Any], negrito: bool) -> None:
            quebradas = [self._quebrar(str(c if c is not None else ""), tamanho, w - 4)
                         for c, w in zip(celulas, larguras)]
            altura = max(len(q) for q in quebradas) * tamanho * 1.3 + 3
            if self.y - altura < MARGEM + 24:
                self._nova_pagina()
                if not negrito:
                    desenhar(cabecalho, True)
            topo = self.y
            x = MARGEM
            for linhas_celula, largura in zip(quebradas, larguras):
                self.y = topo
                for parte in linhas_celula:
                    self.y -= tamanho * 1.3
                    self._linha(x, parte, tamanho, negrito)
                x += largura
            self.y = topo - altura
            self.paginas[-1].append(b"0.8 G 0.5 w %.2f %.2f m %.2f %.2f l S 0 G"
                                    % (MARGEM, self.y + 1, MARGEM + util, self.y + 1))

        desenhar(cabecalho, True)
        for linha in linhas:
            desenhar(linha, False)
        self.espaco(6)

    def gerar(self) -> bytes:
        gerado = datetime.now().strftime("%d/%m/%Y %H:%M")
        objetos: list[bytes] = [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"",  # páginas, preenchido abaixo
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>",
        ]
        filhos = []
        total = len(self.paginas)
        for numero, comandos in enumerate(self.paginas, 1):
            rodape = (f"{config.NOME_APP} {config.VERSAO} - {self.titulo} - página {numero} de {total} - "
                      f"gerado em {gerado}")
            extra = [
                b"BT /F1 7 Tf %.2f %.2f Td (" % (MARGEM, MARGEM - 8) + _texto_pdf(rodape) + b") Tj ET",
                b"BT /F1 7 Tf %.2f %.2f Td (" % (MARGEM, MARGEM - 18)
                + _texto_pdf(config.ATRIBUICAO_COMPLETA) + b") Tj ET",
            ]
            conteudo = b"\n".join([*comandos, *extra])
            objetos.append(b"<< /Length %d >>\nstream\n" % len(conteudo) + conteudo + b"\nendstream")
            conteudo_id = len(objetos)
            objetos.append(
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %.2f %.2f] /Contents %d 0 R "
                b"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> >>" % (A4[0], A4[1], conteudo_id)
            )
            filhos.append(len(objetos))
        objetos[1] = b"<< /Type /Pages /Kids [" + b" ".join(b"%d 0 R" % f for f in filhos) + b"] /Count %d >>" % total
        saida = io.BytesIO()
        saida.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        posicoes = []
        for indice, corpo in enumerate(objetos, 1):
            posicoes.append(saida.tell())
            saida.write(b"%d 0 obj\n" % indice + corpo + b"\nendobj\n")
        inicio_xref = saida.tell()
        saida.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objetos) + 1))
        for posicao in posicoes:
            saida.write(b"%010d 00000 n \n" % posicao)
        saida.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n"
                    % (len(objetos) + 1, inicio_xref))
        return saida.getvalue()


def pdf_riscos(lista: Sequence[sqlite3.Row], periodo: str) -> bytes:
    documento = DocumentoPDF("Relatório de riscos dos eventos", f"Período: {periodo}")
    documento.texto(AVISO, 8)
    documento.espaco(6)
    linhas = linhas_riscos(lista)
    if not linhas:
        documento.texto("Nenhum evento no período.", 10)
    else:
        documento.tabela(
            ("Início", "Evento", "Localidade", "Ambiente", "Status", "Nível", "Fatores relevantes"),
            [[l[0], l[2], l[3], l[6], l[7], l[9], l[10]] for l in linhas],
            (1.3, 2, 1.6, 1, 1, 0.9, 2.6),
        )
    return documento.gerar()


def pdf_precisao(dados: dict[str, Any], cidade: str, periodo: str) -> bytes:
    documento = DocumentoPDF("Relatório de precisão das previsões", f"{cidade} - período: {periodo}")
    for nota in NOTAS_PRECISAO:
        documento.texto(nota, 8)
    documento.espaco(6)
    if not dados["pares"]:
        documento.texto("Ainda não há observações para comparar neste período.", 10)
    else:
        documento.texto(f"{dados['dias_observados']} dia(s) observado(s), {dados['pares']} par(es) previsão x observação.", 10)
        documento.espaco(4)
        documento.tabela(CABECALHO_PRECISAO, linhas_precisao(dados), (1.2, 0.6, 1, 1, 1, 1, 1, 1, 0.9))
    return documento.gerar()


def precisao_csv(dados: dict[str, Any]) -> bytes:
    return csv_bytes(CABECALHO_PRECISAO, linhas_precisao(dados), NOTAS_PRECISAO)


def riscos_csv(lista: Sequence[sqlite3.Row]) -> bytes:
    return csv_bytes(CABECALHO_RISCOS, linhas_riscos(lista), (AVISO,))


def versoes_csv(linhas: Sequence[sqlite3.Row]) -> bytes:
    cabecalho = ("Data prevista", "Emitida em", "Antecedência (dias)", "Tipo", "Máx. (°C)", "Mín. (°C)",
                 "Chuva (mm)", "Prob. chuva (%)", "Rajada (km/h)")
    return csv_bytes(cabecalho, [
        [l["data_alvo"], l["emitida_em"], l["antecedencia_dias"], l["fonte_tipo"], _numero(l["tempmax"]),
         _numero(l["tempmin"]), _numero(l["precip"]), _numero(l["precipprob"], 0), _numero(l["windgust"])]
        for l in linhas
    ])
