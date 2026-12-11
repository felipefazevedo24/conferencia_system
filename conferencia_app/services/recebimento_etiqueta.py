"""Etiqueta de recebimento e etiqueta avulsa (07/12/2026).

Substitui a "RECEBIMENTO COLUMBIA" que saía do GRV: logo, descrição, NF,
OC, OS (se tiver), quantidade e o código do item em código de barras. O
lote saiu (desativado). A avulsa é a mesma etiqueta sem NF/OC, para
material produzido: o código traz a descrição e a OS.

ZPL é o caminho padrão (ver .claude/skills/etiqueta-zebra).
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from functools import lru_cache

from flask import current_app
from PIL import Image
from reportlab.lib.utils import simpleSplit

from .expedicao_etiqueta_zpl import DPI_PADRAO, DPIS_SUPORTADOS, _Escala, _limpar, _texto

LARGURA, ALTURA, MARGEM = 90.0, 60.0, 2.0
H_TOPO, H_DESCRICAO, H_CAMPOS = 13.0, 16.0, 10.0  # o código de barras fica com o resto
LARGURA_LOGO = 31.0
FONTE_TITULO, FONTE_ROTULO, FONTE_CAMPO, FONTE_CODIGO = 20, 6.5, 13, 17
# Descrição longa: a fonte diminui até caber, em vez de cortar. Cada passo
# é (fonte em pt, linhas, distância entre linhas em mm); no último, corta.
DESCRICAO_PASSOS = ((10.5, 2, 4.6), (9.0, 3, 3.7), (7.5, 4, 2.95))
ALTURA_BARRAS = 11.0
ESPESSURA_BORDA, ESPESSURA_LINHA = 1.6, 1.1
PAPEL = "90 x 60 mm"
_LOGO = os.path.join(os.path.dirname(__file__), "..", "..", "static", "columbia_logo.png")


@dataclass(frozen=True)
class Etiqueta:
    codigo: str
    descricao: str
    quantidade: str
    unidade: str = ""
    nf: str = ""
    oc: str = ""
    os: str = ""
    avulsa: bool = False


def _altura_mm(pt: float) -> float:
    return pt * 25.4 / 72 * 0.72


@lru_cache(maxsize=8)
def _logo(largura_dots: int, altura_dots: int) -> tuple[str, int, int] | None:
    """Logo branco com transparência: o que é opaco vira ponto impresso."""
    if not os.path.isfile(_LOGO):
        return None
    with Image.open(_LOGO) as origem:
        alfa = origem.convert("RGBA").split()[3]
    alfa.thumbnail((largura_dots, altura_dots), Image.LANCZOS)
    larg, alt = alfa.size
    bytes_linha = (larg + 7) // 8
    pixels, hexa = alfa.load(), []
    for y in range(alt):
        linha = bytearray(bytes_linha)
        for x in range(larg):
            if pixels[x, y] >= 128:
                linha[x // 8] |= 0x80 >> (x % 8)
        hexa.append(linha.hex().upper())
    total = bytes_linha * alt
    return f"^GFA,{total},{total},{bytes_linha},{''.join(hexa)}", larg, alt


# A fonte 0 da Zebra é mais estreita que a Helvetica-Bold usada na medida;
# 0,88 foi o que encheu a linha sem estourar no Labelary (texto e números).
_ESTREITA = 0.88


def _partes(texto: str, pt: float, largura_mm: float, fator: float = _ESTREITA) -> list[str]:
    """`fator` 1 no PDF: lá a fonte é a própria Helvetica-Bold."""
    return simpleSplit(_limpar(texto) or "—", "Helvetica-Bold", pt, largura_mm * 0.97 / fator * 72 / 25.4)


def _quebrar(texto: str, pt: float, largura_mm: float, linhas: int, fator: float = _ESTREITA) -> str:
    """Corta aqui: o que passa das linhas do ^FB a Zebra imprime por cima."""
    partes = _partes(texto, pt, largura_mm, fator)
    if len(partes) > linhas:
        partes = partes[:linhas]
        partes[-1] = partes[-1].rstrip() + "…"
    return "\\&".join(partes)


def _campos(et: Etiqueta) -> list[tuple[str, str, float]]:
    """(rótulo, valor, largura em mm) da faixa de campos."""
    qtde = f"{et.quantidade} {et.unidade}".strip()
    if et.avulsa:
        return [("OS", et.os or "—", 40.0), ("QTDE", qtde or "—", LARGURA - 40.0)]
    return [("NF", et.nf or "—", 20.0), ("OC", et.oc or "—", 20.0), ("OS", et.os or "—", 21.0),
            ("QTDE", qtde or "—", LARGURA - 61.0)]


def _zpl_etiqueta(e: _Escala, et: Etiqueta) -> str:
    p = ["^XA", "^CI28", f"^PW{e.mm(LARGURA)}", f"^LL{e.mm(ALTURA)}", "^LH0,0", "^PON"]
    borda, linha = max(2, e.pt(ESPESSURA_BORDA)), max(1, e.pt(ESPESSURA_LINHA))
    p.append(f"^FO0,0^GB{e.mm(LARGURA)},{e.mm(ALTURA)},{borda}^FS")
    y_campos = H_TOPO + H_DESCRICAO
    y_barras = y_campos + H_CAMPOS
    for y in (H_TOPO, y_campos, y_barras):
        p.append(f"^FO0,{e.mm(y)}^GB{e.mm(LARGURA)},{linha},{linha}^FS")
    p.append(f"^FO{e.mm(LARGURA_LOGO)},0^GB{linha},{e.mm(H_TOPO)},{linha}^FS")

    # Topo: logo | título.
    logo = _logo(e.mm(LARGURA_LOGO - 4), e.mm(H_TOPO - 2.4))
    if logo:
        grafico, larg, alt = logo
        p.append(f"^FO{(e.mm(LARGURA_LOGO) - larg) // 2},{(e.mm(H_TOPO) - alt) // 2}{grafico}^FS")
    titulo = "IDENTIFICAÇÃO" if et.avulsa else "RECEBIMENTO"
    p.append(_texto(e, LARGURA_LOGO, (H_TOPO - _altura_mm(FONTE_TITULO)) / 2, FONTE_TITULO, titulo,
                    largura_mm=LARGURA - LARGURA_LOGO, alinhamento="C"))

    # Descrição: a maior fonte em que ela cabe inteira.
    y = H_TOPO + 1.3
    p.append(_texto(e, MARGEM, y, FONTE_ROTULO, "DESCRIÇÃO"))
    y += _altura_mm(FONTE_ROTULO) + 1.4
    util = LARGURA - 2 * MARGEM
    fonte, linhas, passo = next(
        (d for d in DESCRICAO_PASSOS if len(_partes(et.descricao, d[0], util)) <= d[1]), DESCRICAO_PASSOS[-1]
    )
    p.append(
        f"^FO{e.mm(MARGEM)},{e.mm(y)}^A0N,{e.pt(fonte)},{e.pt(fonte)}"
        f"^FB{e.mm(util)},{linhas},{e.mm(passo) - e.pt(fonte)},L,0"
        f"^FD{_quebrar(et.descricao, fonte, util, linhas)}^FS"
    )

    # Campos lado a lado: rótulo pequeno em cima, valor grande embaixo.
    x = 0.0
    for n, (rotulo, valor, largura) in enumerate(_campos(et)):
        if n:
            p.append(f"^FO{e.mm(x)},{e.mm(y_campos)}^GB{linha},{e.mm(H_CAMPOS)},{linha}^FS")
        p.append(_texto(e, x + MARGEM, y_campos + 1.1, FONTE_ROTULO, rotulo))
        p.append(_texto(e, x + MARGEM, y_campos + H_CAMPOS - 1.3 - _altura_mm(FONTE_CAMPO), FONTE_CAMPO,
                        _quebrar(valor, FONTE_CAMPO, largura - 2 * MARGEM, 1), largura_mm=largura - 2 * MARGEM))
        x += largura

    # Código de barras (Code 128) centrado + código grande embaixo.
    modulo = max(2, round(e.dpmm * 0.33))
    sobra = ALTURA - y_barras
    y_cod = y_barras + (sobra - ALTURA_BARRAS - 1.6 - _altura_mm(FONTE_CODIGO)) / 2
    codigo = _limpar(et.codigo)
    # Code 128 B: início + caracteres + verificador (11 módulos cada) + fim (13).
    largura_barras = (11 * (len(codigo) + 2) + 13) * modulo
    p.append(f"^BY{modulo},2.5,{e.mm(ALTURA_BARRAS)}")
    p.append(f"^FO{max(0, (e.mm(LARGURA) - largura_barras) // 2)},{e.mm(y_cod)}^BCN,{e.mm(ALTURA_BARRAS)},N,N,N^FD{codigo}^FS")
    p.append(_texto(e, 0, y_cod + ALTURA_BARRAS + 1.6, FONTE_CODIGO, et.codigo, largura_mm=LARGURA, alinhamento="C"))
    p.append("^XZ")
    return "\n".join(p)


def gerar_zpl(etiquetas: list[Etiqueta], dpi: int = DPI_PADRAO) -> str:
    escala = _Escala(dpi if dpi in DPIS_SUPORTADOS else DPI_PADRAO)
    return "\n".join(_zpl_etiqueta(escala, et) for et in etiquetas) + "\n"


# ── PDF (alternativa sem o Browser Print, mesmo desenho) ─────────────────
def _pdf_etiqueta(c, et: Etiqueta) -> None:
    from reportlab.graphics.barcode import code128
    from reportlab.lib.units import mm

    def y(v):  # topo -> base do PDF
        return (ALTURA - v) * mm

    def texto(x, y_topo, pt, valor, largura=None, centro=False):
        c.setFont("Helvetica-Bold", pt)
        base = y(y_topo + _altura_mm(pt))
        if centro:
            c.drawCentredString((x + largura / 2) * mm, base, valor)
        else:
            c.drawString(x * mm, base, valor)

    c.setLineWidth(ESPESSURA_BORDA)
    c.rect(0.4 * mm, 0.4 * mm, (LARGURA - 0.8) * mm, (ALTURA - 0.8) * mm)
    c.setLineWidth(ESPESSURA_LINHA)
    y_campos, y_barras = H_TOPO + H_DESCRICAO, H_TOPO + H_DESCRICAO + H_CAMPOS
    for linha in (H_TOPO, y_campos, y_barras):
        c.line(0, y(linha), LARGURA * mm, y(linha))
    c.line(LARGURA_LOGO * mm, y(0), LARGURA_LOGO * mm, y(H_TOPO))
    if os.path.isfile(_LOGO):
        from reportlab.lib.utils import ImageReader

        with Image.open(_LOGO) as origem:
            alfa = origem.convert("RGBA").split()[3]
        preto = Image.new("RGBA", alfa.size, (0, 0, 0, 0))
        preto.putalpha(alfa)
        larg, alt = LARGURA_LOGO - 4, H_TOPO - 2.4
        prop = min(larg / alfa.size[0], alt / alfa.size[1])
        w, h = alfa.size[0] * prop, alfa.size[1] * prop
        c.drawImage(ImageReader(preto), (LARGURA_LOGO - w) / 2 * mm, y((H_TOPO + h) / 2), w * mm, h * mm, mask="auto")
    titulo = "IDENTIFICAÇÃO" if et.avulsa else "RECEBIMENTO"
    texto(LARGURA_LOGO, (H_TOPO - _altura_mm(FONTE_TITULO)) / 2, FONTE_TITULO, titulo, LARGURA - LARGURA_LOGO, True)

    util = LARGURA - 2 * MARGEM
    yy = H_TOPO + 1.3
    texto(MARGEM, yy, FONTE_ROTULO, "DESCRIÇÃO")
    yy += _altura_mm(FONTE_ROTULO) + 1.4
    fonte, linhas, passo = next(
        (d for d in DESCRICAO_PASSOS if len(_partes(et.descricao, d[0], util, 1)) <= d[1]), DESCRICAO_PASSOS[-1]
    )
    for n, parte in enumerate(_quebrar(et.descricao, fonte, util, linhas, 1).split("\\&")):
        texto(MARGEM, yy + n * passo, fonte, parte)

    x = 0.0
    for n, (rotulo, valor, largura) in enumerate(_campos(et)):
        if n:
            c.line(x * mm, y(y_campos), x * mm, y(y_barras))
        texto(x + MARGEM, y_campos + 1.1, FONTE_ROTULO, rotulo)
        texto(x + MARGEM, y_campos + H_CAMPOS - 1.3 - _altura_mm(FONTE_CAMPO), FONTE_CAMPO,
              _quebrar(valor, FONTE_CAMPO, largura - 2 * MARGEM, 1, 1))
        x += largura

    sobra = ALTURA - y_barras
    y_cod = y_barras + (sobra - ALTURA_BARRAS - 1.6 - _altura_mm(FONTE_CODIGO)) / 2
    barras = code128.Code128(_limpar(et.codigo), barHeight=ALTURA_BARRAS * mm, barWidth=0.33 * mm, quiet=False)
    barras.drawOn(c, (LARGURA * mm - barras.width) / 2, y(y_cod + ALTURA_BARRAS))
    texto(0, y_cod + ALTURA_BARRAS + 1.6, FONTE_CODIGO, et.codigo, LARGURA, True)


def gerar_pdf(etiquetas: list[Etiqueta]) -> bytes:
    from io import BytesIO

    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas

    buffer = BytesIO()
    c = canvas.Canvas(buffer, pagesize=(LARGURA * mm, ALTURA * mm))
    c.setTitle("Etiqueta de recebimento")
    c.setViewerPreference("PrintScaling", "None")  # sem isso o driver reduz a etiqueta
    for et in etiquetas:
        _pdf_etiqueta(c, et)
        c.showPage()
    c.save()
    return buffer.getvalue()


# ── Dados ────────────────────────────────────────────────────────────────
MAX_COPIAS, MAX_ETIQUETAS = 50, 300


def _norm(codigo) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(codigo or "").upper())


def quantidade_br(valor) -> str:
    try:
        numero = float(valor)
    except (TypeError, ValueError):
        return str(valor or "").strip()
    texto = f"{numero:,.3f}".replace(",", "#").replace(".", ",").replace("#", ".")
    return texto.rstrip("0").rstrip(",")


def _numero(valor, rotulo: str) -> float:
    if str(valor or "").strip() == "":
        raise ValueError(f"Informe {rotulo[0].lower() + rotulo[1:]}.")
    try:
        numero = float(str(valor).strip().replace(".", "").replace(",", ".")) if "," in str(valor) else float(valor)
    except (TypeError, ValueError):
        raise ValueError(f"{rotulo} precisa ser um número.")
    if numero <= 0:
        raise ValueError(f"{rotulo} precisa ser maior que zero.")
    return numero


def _copias(valor) -> int:
    try:
        copias = int(valor)
    except (TypeError, ValueError):
        raise ValueError("Número de etiquetas inválido.")
    if not 1 <= copias <= MAX_COPIAS:
        raise ValueError(f"De 1 a {MAX_COPIAS} etiquetas por item.")
    return copias


def _grv(sql_nome: str, params: dict) -> list[dict] | None:
    """Consulta do GRV pela bridge. None = não respondeu (a etiqueta sai sem
    o dado, nunca deixa de sair)."""
    try:
        from ..compras import queries
        from ..compras.db import fetch_all

        return fetch_all(getattr(queries, sql_nome), {"cod_empresa": 1, **params})
    except Exception:
        current_app.logger.warning("Etiqueta: GRV não respondeu (%s).", sql_nome, exc_info=True)
        return None


def os_das_ocs(itens) -> dict[tuple[str, str], list[str]]:
    """(oc, código sem pontuação) -> números de OS da compra."""
    ocs = sorted({int(n) for i in itens for n in re.findall(r"\d+", str(i.pedido_compra or "")) if len(n) <= 9})
    if not ocs:
        return {}
    linhas = _grv("SQL_ETIQUETA_OS_DA_OC", {"ocs": ocs}) or []
    saida: dict[tuple[str, str], list[str]] = {}
    for linha in linhas:
        chave = (str(linha.get("oc") or "").strip(), str(linha.get("codigo") or ""))
        n_os = str(linha.get("n_os") or "").strip()
        if n_os and n_os not in saida.setdefault(chave, []):
            saida[chave].append(n_os)
    return saida


def descricoes_do_cadastro(itens) -> dict[str, str]:
    """Código do GRV sem pontuação -> nome no cadastro de materiais. A
    etiqueta usa a descrição do cadastro, não a do XML (texto do fornecedor).
    Uma consulta por código com a SQL que a bridge já conhece: SQL nova só
    funcionaria depois de atualizar a VM da bridge."""
    saida: dict[str, str] = {}
    for chave in dict.fromkeys(_norm(i.codigo_grv) for i in itens if str(i.codigo_grv or "").strip()):
        linha = (_grv("SQL_ETIQUETA_PRODUTO", {"codigo": chave}) or [None])[0]
        nome = str((linha or {}).get("nome") or "").strip()
        if nome:
            saida[chave] = nome
    return saida


def descricao_etiqueta(item, cadastro: dict[str, str]) -> str:
    """Sem código do GRV ou com o GRV fora, sai a do XML: a etiqueta não deixa de sair."""
    return cadastro.get(_norm(item.codigo_grv)) or str(item.descricao or "")


def etiquetas_recebimento(pedido: list[dict]) -> list[Etiqueta]:
    """`pedido`: [{id, copias, quantidade?}] - um item da NF por linha."""
    from ..models import ItemNota

    if not pedido:
        raise ValueError("Escolha os itens.")
    ids = [int(p.get("id") or 0) for p in pedido]
    itens = {i.id: i for i in ItemNota.query.filter(ItemNota.id.in_(ids))}
    if len(itens) != len(set(ids)):
        raise ValueError("Item da nota não encontrado. Recarregue a tela.")
    oss = os_das_ocs(itens.values())
    cadastro = descricoes_do_cadastro(itens.values())
    etiquetas = []
    for p in pedido:
        item = itens[int(p["id"])]
        copias = _copias(p.get("copias", 1))
        qtde = p.get("quantidade")
        qtde = _numero(qtde, "A quantidade") if qtde not in (None, "") else item.qtd_real
        codigo = str(item.codigo_grv or item.codigo or "").strip()
        ocs = re.findall(r"\d+", str(item.pedido_compra or ""))
        os_item = [n for oc in ocs for n in oss.get((oc, _norm(codigo)), [])]
        et = Etiqueta(
            codigo=codigo, descricao=descricao_etiqueta(item, cadastro), quantidade=quantidade_br(qtde),
            unidade=str(item.unidade_comercial or "").strip(), nf=str(item.numero_nota or "").strip(),
            oc=" / ".join(dict.fromkeys(ocs)), os=" / ".join(dict.fromkeys(os_item)),
        )
        etiquetas.extend([et] * copias)
    if len(etiquetas) > MAX_ETIQUETAS:
        raise ValueError(f"No máximo {MAX_ETIQUETAS} etiquetas por vez.")
    return etiquetas


def produto_avulsa(codigo: str) -> dict:
    """Descrição, unidade e OS abertas do código, para a tela da avulsa."""
    chave = _norm(codigo)
    if not chave:
        raise ValueError("Informe o código.")
    produto = _grv("SQL_ETIQUETA_PRODUTO", {"codigo": chave})
    oss = _grv("SQL_ETIQUETA_OS_ABERTAS_DO_PRODUTO", {"codigo": chave}) if produto else None
    linha = (produto or [None])[0]
    return {
        "codigo": str(linha["codigo_interno"]).strip() if linha else str(codigo).strip(),
        "descricao": str(linha.get("nome") or "").strip() if linha else "",
        "unidade": str(linha.get("unidade") or "").strip() if linha else "",
        "encontrado": bool(linha),
        "grv_ok": produto is not None,
        "os_abertas": [{"n_os": str(o["n_os"]).strip(), "titulo": str(o.get("titulo") or "").strip()} for o in (oss or [])],
    }


def etiquetas_avulsa(dados: dict) -> list[Etiqueta]:
    codigo = str(dados.get("codigo") or "").strip()
    descricao = str(dados.get("descricao") or "").strip()
    if not codigo or not descricao:
        raise ValueError("Informe o código e a descrição.")
    et = Etiqueta(
        codigo=codigo, descricao=descricao,
        quantidade=quantidade_br(_numero(dados.get("quantidade"), "A quantidade")),
        unidade=str(dados.get("unidade") or "").strip()[:10], os=str(dados.get("os") or "").strip()[:30],
        avulsa=True,
    )
    return [et] * _copias(dados.get("copias", 1))
