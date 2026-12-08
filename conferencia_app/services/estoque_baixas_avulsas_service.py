"""Logistica > Estoque > Relatorio de baixas avulsas.

Baixa avulsa = saida concluida na tela Saida do GRV (tsaida_e com
estoque_baixado = 1) cujo item NAO tem OS - material que saiu sem ordem de
servico (decisao do usuario, 30/11/2026). Todos os depositos; a origem e o
destino vao no relatorio pra quem quiser separar transferencia.

O valor e' quantidade x custo do kardex na saida (o do cadastro de hoje so'
quando o kardex nao tem; sem os dois, a ultima compra ate' a data). Uso e
consumo sem estoque (N-41) nao aparece.

A consulta vai pela bridge (catalogo de queries de Compras): falhou, a tela
mostra o aviso e nao quebra."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.table import Table, TableStyleInfo

LIMITE_LINHAS = 20000
MAX_DIAS = 731
FAMILIA_FORA = "N - 41 "  # uso e consumo sem estoque
SEM_FAMILIA = "(sem família)"
SEM_GRUPO = "(sem grupo)"


def _data(valor, nome: str) -> date:
    try:
        return datetime.strptime(str(valor or "").strip()[:10], "%Y-%m-%d").date()
    except ValueError:
        raise ValueError(f"Data {nome} inválida.") from None


def periodo(desde, ate) -> tuple[date, date]:
    """Padrao: do dia 1 do mes ate' hoje."""
    hoje = date.today()
    ini = _data(desde, "inicial") if desde else hoje.replace(day=1)
    fim = _data(ate, "final") if ate else hoje
    if fim < ini:
        raise ValueError("A data final é anterior à inicial.")
    if (fim - ini).days > MAX_DIAS:
        raise ValueError("Período máximo de 24 meses.")
    return ini, fim


def _num(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _linha(r: dict) -> dict:
    dia = r.get("data")
    if isinstance(dia, datetime):
        dia = dia.date()
    elif isinstance(dia, str):
        dia = _data(dia, "da saída")
    qtde, custo = _num(r.get("qtde")), r.get("custo_unitario")
    custo = _num(custo) if custo is not None else None
    return {
        "data": dia.isoformat() if dia else None,
        "mes": dia.strftime("%Y-%m") if dia else "",
        "saida": str(r.get("saida") or ""),
        "codigo": str(r.get("codigo") or "").strip(),
        "descricao": str(r.get("descricao") or "").strip(),
        "familia": str(r.get("familia") or "").strip() or SEM_FAMILIA,
        "grupo": str(r.get("grupo") or "").strip() or SEM_GRUPO,
        "qtde": qtde,
        "unidade": str(r.get("unidade") or "").strip(),
        "custo_unitario": custo,
        "valor": round(qtde * custo, 2) if custo is not None else None,
        "deposito": r.get("deposito"),
        "deposito_destino": r.get("deposito_destino"),
        "retirado_por": str(r.get("retirado_por") or "").strip(),
    }


def consultar(desde, ate) -> dict:
    """{linhas, familias, desde, ate, truncado, erro}. ERP fora: linhas
    vazias + erro (a tela avisa)."""
    ini, fim = periodo(desde, ate)
    from ..compras import queries
    from ..compras.db import fetch_all
    base = {"desde": ini.isoformat(), "ate": fim.isoformat()}
    try:
        rows = fetch_all(queries.SQL_ESTOQUE_BAIXAS_AVULSAS, {"cod_empresa": 1, **base})
    except Exception as exc:  # noqa: BLE001 - integracao nunca derruba a tela
        from flask import current_app
        current_app.logger.warning("baixas_avulsas: falha ao consultar o GRV (%s)", type(exc).__name__)
        return {**base, "linhas": [], "familias": [], "grupos": [], "truncado": False,
                "erro": "Não foi possível consultar o ERP agora. Tente de novo em instantes."}
    linhas = [_linha(r) for r in rows if not str(r.get("familia") or "").strip().startswith(FAMILIA_FORA)]
    return {**base, "linhas": linhas, "familias": sorted({l["familia"] for l in linhas}),
            "grupos": sorted({l["grupo"] for l in linhas}),
            "truncado": len(rows) >= LIMITE_LINHAS, "erro": None}


def filtrar(linhas: list[dict], familias: list[str] | None, grupos: list[str] | None = None) -> list[dict]:
    """Nenhuma marcada = todas (vale para familia e grupo, independentes)."""
    fam = {f for f in (familias or []) if f}
    grp = {g for g in (grupos or []) if g}
    return [l for l in linhas if (not fam or l["familia"] in fam) and (not grp or l["grupo"] in grp)]


AZUL = "1B3B6F"
_COLUNAS = (
    ("Mês", "mes", 10, None), ("Data", "data", 12, "DD/MM/YYYY"), ("Saída", "saida", 10, None),
    ("Código", "codigo", 16, None), ("Descrição", "descricao", 46, None), ("Família", "familia", 34, None), ("Grupo", "grupo", 30, None),
    ("Qtde", "qtde", 12, "#,##0.00"), ("Unidade", "unidade", 9, None),
    ("Custo unit.", "custo_unitario", 16, '"R$" #,##0.0000'), ("Valor", "valor", 15, '"R$" #,##0.00'),
    ("Depósito origem", "deposito", 10, "0"), ("Depósito destino", "deposito_destino", 10, "0"),
    ("Retirado por", "retirado_por", 24, None),
)


def _cabecalho(ws, titulos, linha=1):
    for col, titulo in enumerate(titulos, start=1):
        c = ws.cell(row=linha, column=col, value=titulo)
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor=AZUL)
        c.alignment = Alignment(vertical="center", wrap_text=True)


def exportar_xlsx(linhas: list[dict], desde: str, ate: str, familias: list[str] | None,
                  grupos: list[str] | None = None) -> bytes:
    """Aba de dados como Tabela do Excel (filtro por mes, data, familia em
    cada coluna) + resumo valor por familia x mes."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Baixas avulsas"
    _cabecalho(ws, [c[0] for c in _COLUNAS])
    for i, l in enumerate(linhas, start=2):
        for col, (_, chave, _, fmt) in enumerate(_COLUNAS, start=1):
            valor = l.get(chave)
            if chave == "data" and valor:
                valor = date.fromisoformat(valor)
            c = ws.cell(row=i, column=col, value=valor)
            if fmt:
                c.number_format = fmt
    for col, (_, _, largura, _) in enumerate(_COLUNAS, start=1):
        ws.column_dimensions[get_column_letter(col)].width = largura
    ws.freeze_panes = "A2"
    if linhas:
        ref = f"A1:{get_column_letter(len(_COLUNAS))}{len(linhas) + 1}"
        tabela = Table(displayName="BaixasAvulsas", ref=ref)
        tabela.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2", showRowStripes=True)
        ws.add_table(tabela)

    # Resumo: valor por familia + grupo (linhas) x mes (colunas).
    rs = wb.create_sheet("Resumo por família")
    meses = sorted({l["mes"] for l in linhas if l["mes"]})
    soma = defaultdict(float)
    for l in linhas:
        soma[((l["familia"], l["grupo"]), l["mes"])] += l["valor"] or 0
    chaves = sorted({(l["familia"], l["grupo"]) for l in linhas})
    filtros = (f" · famílias: {', '.join(familias)}" if familias else "") + (f" · grupos: {', '.join(grupos)}" if grupos else "")
    rs.cell(row=1, column=1, value=f"Baixas avulsas de {date.fromisoformat(desde):%d/%m/%Y} a {date.fromisoformat(ate):%d/%m/%Y}"
            + filtros).font = Font(bold=True, size=12)
    rs.cell(row=2, column=1, value="Valor = quantidade × custo do ERP na data da saída; sem custo no ERP, a última compra até a data. Sem uso e consumo sem estoque (N-41).").font = Font(italic=True, color="666666")
    _cabecalho(rs, ["Família", "Grupo", *meses, "Total"], linha=4)
    for i, chave in enumerate(chaves, start=5):
        rs.cell(row=i, column=1, value=chave[0])
        rs.cell(row=i, column=2, value=chave[1])
        for j, mes in enumerate(meses, start=3):
            rs.cell(row=i, column=j, value=round(soma.get((chave, mes), 0), 2)).number_format = '"R$" #,##0.00'
        rs.cell(row=i, column=len(meses) + 3, value=round(sum(soma.get((chave, m), 0) for m in meses), 2)).number_format = '"R$" #,##0.00'
    total = 5 + len(chaves)
    rs.cell(row=total, column=1, value="Total").font = Font(bold=True)
    for j, mes in enumerate([*meses, None], start=3):
        v = sum(soma.get((k, mes), 0) for k in chaves) if mes else sum(soma.values())
        c = rs.cell(row=total, column=j, value=round(v, 2))
        c.number_format, c.font = '"R$" #,##0.00', Font(bold=True)
    rs.column_dimensions["A"].width = 40
    rs.column_dimensions["B"].width = 32
    for j in range(3, len(meses) + 4):
        rs.column_dimensions[get_column_letter(j)].width = 15

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()
