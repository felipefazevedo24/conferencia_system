"""Geracao do PDF do FORM-08.52 (Ajuste de Inventario) em ReportLab -
documento formal gerado antes de mandar um lote de divergencias do
Inventario pro Finance.

Layout baseado no modelo em Excel usado ate hoje pela empresa
(DOC_INVENT_2025_Rev_00), com o titulo "AJUSTE DE INVENTARIO" na mesma
linha do logo: cabecalho com numero do documento, blocos de
Tipo de Ajuste / Motivo do Ajuste / Deposito-Local (com as opcoes fixas
impressas e a escolhida marcada, igual as caixinhas "( X )" do modelo),
tabela de itens ajustados, e rodape com as assinaturas (ver ASSINATURAS).

Mesmo padrao de biblioteca usado em comex_po_pdf.py: SimpleDocTemplate +
Table/Paragraph -> bytes, servido via send_file."""
import pathlib
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas as rl_canvas
from reportlab.platypus import Image, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

# Assinaturas do rodape do formulario. Ficam aqui (e nao no banco) porque
# sao os responsaveis fixos do processo - trocou a pessoa, troca aqui.
# Producao saiu: o ajuste de inventario nao passa por aprovacao dela.
#
# O terceiro item e' o arquivo da rubrica digitalizada em
# static/assinaturas/. Se o arquivo nao existir, o PDF sai com a linha em
# branco pra assinar a mao - nada quebra.
PASTA_ASSINATURAS = Path(__file__).resolve().parents[2] / "static" / "assinaturas"
ASSINATURAS = (
    ("Responsável Supply Chain", "Filipe Oliveira", "filipe_oliveira.png"),
    ("Responsável Finanças", "Ricardo Serrano", "ricardo_serrano.png"),
)

# Altura fixa pra as duas rubricas sairem no mesmo tamanho, independente da
# resolucao com que foram digitalizadas.
ALTURA_ASSINATURA_MM = 12
LARGURA_MAX_ASSINATURA_MM = 50

COR_AZUL_ESCURA = colors.HexColor("#1B3B6F")
COR_AZUL_TABELA = colors.HexColor("#3E6D93")
COR_CINZA_CLARO = colors.HexColor("#F2F2F2")
COR_TEXTO = colors.HexColor("#1C1C1C")
COR_MUTED = colors.HexColor("#6B7280")
# Destaque de Qtd. Fisica e Diferenca na tabela de itens.
COR_DESTAQUE = colors.HexColor("#DCE8F5")
COR_GANHO = colors.HexColor("#15803D")
COR_PERDA = colors.HexColor("#B91C1C")
COL_FISICA, COL_DIFERENCA = 7, 8

_styles = getSampleStyleSheet()


def _p(text, size=8.5, bold=False, color=COR_TEXTO, align=TA_LEFT, leading=None):
    style = ParagraphStyle(
        name=f"ria{size}{bold}{align}{color}",
        parent=_styles["Normal"],
        fontName="Helvetica-Bold" if bold else "Helvetica",
        fontSize=size,
        textColor=color,
        alignment=align,
        leading=leading or (size + 3),
    )
    return Paragraph(text if text not in (None, "") else "—", style)


def _fmt_qtd(v):
    if v is None:
        return "—"
    try:
        v = float(v)
        return str(int(v)) if v.is_integer() else f"{v:g}"
    except (TypeError, ValueError):
        return str(v)


def _fmt_valor(v):
    if v is None:
        return "—"
    try:
        texto = f"{float(v):,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")
        return f"R$ {texto}"
    except (TypeError, ValueError):
        return str(v)


def _obter_caminho_logo() -> str | None:
    raiz = Path(__file__).resolve().parents[2]
    for nome in ("columbia_sync_logo_v2.png", "columbia_logo.png"):
        caminho = raiz / "static" / nome
        if caminho.is_file():
            return str(caminho)
    return None


def _imagem_flowable(dados: bytes, max_width: float, max_height: float) -> Image | None:
    """Foto de apoio da justificativa (ver LogisticaInventarioAjuste.
    justificativa_imagem) redimensionada mantendo proporcao, sem passar de
    `max_width`/`max_height`. Retorna None se os bytes nao forem uma imagem
    valida (defensivo - nao quebra a geracao do PDF inteiro por causa de
    um arquivo corrompido)."""
    try:
        leitor = ImageReader(BytesIO(dados))
        iw, ih = leitor.getSize()
        if not iw or not ih:
            return None
        escala = min(max_width / float(iw), max_height / float(ih), 1.0)
        return Image(BytesIO(dados), width=iw * escala, height=ih * escala)
    except Exception:
        return None


def _rubrica(nome_arquivo: str) -> Image | None:
    """Rubrica digitalizada de static/assinaturas/, na altura padrao. Devolve
    None quando o arquivo nao existe (ou nao e' imagem valida) - ai' o PDF
    sai com a linha em branco, como antes."""
    if not nome_arquivo:
        return None
    # Aceita a extensao que vier: quem digitaliza salva ora png, ora jpg -
    # o que importa e' o nome (filipe_oliveira, ricardo_serrano).
    caminho = PASTA_ASSINATURAS / nome_arquivo
    if not caminho.is_file():
        base = pathlib.Path(nome_arquivo).stem.lower()
        caminho = next(
            (
                arq for arq in sorted(PASTA_ASSINATURAS.glob("*"))
                if arq.is_file() and arq.stem.lower() == base
                and arq.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".gif")
            ),
            None,
        )
        if caminho is None:
            return None
    try:
        largura_px, altura_px = ImageReader(str(caminho)).getSize()
        if not largura_px or not altura_px:
            return None
        altura = ALTURA_ASSINATURA_MM * mm
        largura = largura_px * (altura / float(altura_px))
        maxima = LARGURA_MAX_ASSINATURA_MM * mm
        if largura > maxima:  # rubrica muito larga: limita e reduz a altura junto
            altura *= maxima / largura
            largura = maxima
        return Image(str(caminho), width=largura, height=altura)
    except Exception:
        return None


def _lista_opcoes(opcoes: list[str], selecionada: str, largura: float) -> Table:
    """Lista de opcoes fixas com a escolhida marcada com "( X )" - mesmo
    estilo de caixinha de selecao do formulario original em Excel."""
    linhas = []
    for opcao in opcoes:
        marcado = opcao == selecionada
        prefixo = "( X )" if marcado else "(    )"
        linhas.append([_p(f"{prefixo}  {opcao}", size=8, bold=marcado)])
    tabela = Table(linhas, colWidths=[largura])
    tabela.setStyle(TableStyle([
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
    ]))
    return tabela


def _canvas_numerado(numero_documento: str):
    """Rodape "FORM-08.52 Nº X · Página N de M" em toda pagina: sem limite de
    itens o formulario passa de uma pagina, e o numero do documento so'
    aparece no cabecalho da primeira - uma folha solta ficaria sem dono."""

    class _Canvas(rl_canvas.Canvas):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._paginas = []

        def showPage(self):
            self._paginas.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            total = len(self._paginas)
            for estado in self._paginas:
                self.__dict__.update(estado)
                self.setFont("Helvetica", 7)
                self.setFillColor(COR_MUTED)
                self.drawRightString(
                    A4[0] - 18 * mm, 6 * mm,
                    f"FORM-08.52 Nº {numero_documento} · Página {self._pageNumber} de {total}",
                )
                super().showPage()
            super().save()

    return _Canvas


def gerar_relatorio_ajuste_pdf(relatorio, ajustes: list) -> bytes:
    """Gera o PDF do FORM-08.52 pra um relatorio (LogisticaInventarioRelatorioAjuste)
    e o lote de ajustes vinculados a ele."""
    from ..models import (
        RELATORIO_AJUSTE_DEPOSITO_TIPOS, RELATORIO_AJUSTE_MOTIVOS, RELATORIO_AJUSTE_MOTIVOS_POR_TIPO, RELATORIO_AJUSTE_TIPOS,
    )

    buf = BytesIO()
    largura = 174 * mm
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        topMargin=12 * mm,
        bottomMargin=12 * mm,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        title=f"FORM-08.52 {relatorio.numero_documento}",
        pageCompression=0,  # mantem o texto legivel nos bytes crus (facilita teste, sem precisar de lib de leitura de PDF)
    )
    el = []

    # ---- Cabecalho: logo + FORM-08.52/Rev/Data ----
    logo_path = _obter_caminho_logo()
    logo_cell = _p("COLUMBIA MACHINE BRASIL", size=13, bold=True, color=COR_AZUL_ESCURA)
    if logo_path:
        max_w, max_h = 45 * mm, 14 * mm
        iw, ih = ImageReader(logo_path).getSize()
        escala = min(max_w / float(iw), max_h / float(ih)) if iw and ih else 1.0
        logo_cell = Image(logo_path, width=iw * escala, height=ih * escala)

    caixa_form = Table(
        [
            [_p("FORM-08.52", size=8, bold=True, align=TA_CENTER)],
            [_p("Rev.: 00", size=7.5, align=TA_CENTER)],
            [_p(f"Data: {relatorio.criado_em.strftime('%d/%m/%Y') if relatorio.criado_em else ''}", size=7.5, align=TA_CENTER)],
        ],
        colWidths=[38 * mm],
    )
    caixa_form.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.7, COR_AZUL_ESCURA),
        ("INNERGRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#D1D5DB")),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))

    # Titulo na MESMA linha do logo (antes ficava abaixo da barra azul):
    # logo a esquerda, titulo no meio, caixa FORM-08.52 a direita.
    largura_caixa = 38 * mm
    largura_logo = 48 * mm
    titulo_cell = _p(
        "AJUSTE DE INVENTÁRIO", size=15, bold=True, color=COR_AZUL_ESCURA, align=TA_CENTER
    )

    cabecalho = Table(
        [[logo_cell, titulo_cell, caixa_form]],
        colWidths=[largura_logo, largura - largura_logo - largura_caixa, largura_caixa],
    )
    cabecalho.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ALIGN", (2, 0), (2, 0), "RIGHT"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
    ]))
    el.append(cabecalho)
    el.append(Spacer(1, 6))

    barra = Table([[""]], colWidths=[largura], rowHeights=[1.6 * mm])
    barra.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), COR_AZUL_ESCURA)]))
    el.append(barra)
    el.append(Spacer(1, 8))

    el.append(_p(f"Documento: <b>{relatorio.numero_documento}</b>", size=10, align=TA_CENTER))
    el.append(Spacer(1, 12))

    # ---- Duas colunas empilhadas ----
    # Esquerda: dados gerais + Tipo. Direita: Motivo + Deposito. As duas
    # ficam com altura parecida, sem buraco embaixo de nenhuma.
    largura_esq = largura * 0.45
    largura_dir = largura - largura_esq

    dados_gerais = Table(
        [
            [_p("Responsável:", size=8, bold=True), _p(relatorio.responsavel, size=8.5)],
            [_p("Solicitante:", size=8, bold=True), _p(relatorio.solicitante, size=8.5)],
            [_p("Depto:", size=8, bold=True), _p(relatorio.depto, size=8.5)],
        ],
        colWidths=[28 * mm, largura_esq - 28 * mm],
    )
    dados_gerais.setStyle(TableStyle([
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
    ]))

    # O Motivo lista so' os que combinam com o Tipo (como no formulario da
    # tela). Formulario antigo com tipo/motivo que saiu da lista continua
    # saindo marcado: a opcao gravada entra na lista.
    def _com_gravada(opcoes, gravada):
        return list(opcoes) + ([gravada] if gravada and gravada not in opcoes else [])

    tipo_bloco = [
        _p("Tipo de Ajuste:", size=8, bold=True, color=COR_MUTED),
        _lista_opcoes(_com_gravada(RELATORIO_AJUSTE_TIPOS, relatorio.tipo_ajuste), relatorio.tipo_ajuste, largura_esq),
    ]
    if relatorio.tipo_ajuste == "Outros" and relatorio.tipo_ajuste_detalhe:
        tipo_bloco += [Spacer(1, 3), _p(f"<i>Detalhe:</i> {relatorio.tipo_ajuste_detalhe}", size=8)]

    # O motivo detalhado de verdade e' por ITEM (ver tabela de itens
    # abaixo, logo apos cada linha) - aqui so a classificacao geral do
    # lote (mesma caixinha do formulario em papel).
    motivos = RELATORIO_AJUSTE_MOTIVOS_POR_TIPO.get(relatorio.tipo_ajuste, RELATORIO_AJUSTE_MOTIVOS)
    motivo_bloco = [
        _p("Motivo do Ajuste:", size=8, bold=True, color=COR_MUTED),
        _lista_opcoes(_com_gravada(motivos, relatorio.motivo_ajuste), relatorio.motivo_ajuste, largura_dir),
    ]
    if relatorio.motivo_ajuste_detalhe:
        motivo_bloco += [Spacer(1, 3), _p(f"<i>Observação geral:</i> {relatorio.motivo_ajuste_detalhe}", size=8)]
    deposito_bloco = [
        _p("Depósito/Local:", size=8, bold=True, color=COR_MUTED),
        _lista_opcoes(RELATORIO_AJUSTE_DEPOSITO_TIPOS, relatorio.deposito_tipo, largura_dir),
    ]
    if relatorio.deposito_local:
        deposito_bloco += [Spacer(1, 3), _p(f"<i>Local:</i> {relatorio.deposito_local}", size=8)]

    bloco_motivo = Table(
        [[
            [dados_gerais, Spacer(1, 10)] + tipo_bloco,
            motivo_bloco + [Spacer(1, 10)] + deposito_bloco,
        ]],
        colWidths=[largura_esq, largura_dir],
    )
    bloco_motivo.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
    ]))
    el.append(bloco_motivo)
    el.append(Spacer(1, 10))

    if relatorio.observacoes_ajuste:
        el.append(_p("Observações do Ajuste:", size=8, bold=True, color=COR_MUTED))
        el.append(_p(relatorio.observacoes_ajuste, size=8.5))
        el.append(Spacer(1, 10))

    # ---- Tabela de itens ----
    el.append(_p("Detalhe dos itens a serem ajustados", size=9.5, bold=True, color=COR_AZUL_ESCURA))
    el.append(Spacer(1, 4))

    cabecalho_itens = [
        _p("Item", size=7.5, bold=True, color=colors.white, align=TA_CENTER),
        _p("Código", size=7.5, bold=True, color=colors.white),
        _p("Descrição", size=7.5, bold=True, color=colors.white),
        _p("UN", size=7.5, bold=True, color=colors.white, align=TA_CENTER),
        _p("Qtd.<br/>Total", size=7.5, bold=True, color=colors.white, align=TA_RIGHT),
        _p("Qtd.<br/>Disponível", size=7.5, bold=True, color=colors.white, align=TA_RIGHT),
        _p("Qtd.<br/>Reservada", size=7.5, bold=True, color=colors.white, align=TA_RIGHT),
        _p("Qtd.<br/>Física", size=8, bold=True, color=colors.white, align=TA_RIGHT),
        _p("Diferença", size=8, bold=True, color=colors.white, align=TA_RIGHT),
        _p("Vlr. Unit.", size=7.5, bold=True, color=colors.white, align=TA_RIGHT),
        _p("Vlr. Total", size=7.5, bold=True, color=colors.white, align=TA_RIGHT),
    ]
    linhas = [cabecalho_itens]
    # Cada item ocupa um numero VARIAVEL de linhas (dados + justificativa +
    # opcionalmente a foto de apoio) - por isso monta o fundo alternado
    # manualmente (BACKGROUND por item) em vez de ROWBACKGROUNDS ciclico,
    # que so funciona certo com contagem fixa de linhas por item.
    span_comandos = []  # linhas de justificativa/imagem ocupam as 11 colunas (SPAN)
    bg_comandos = []
    valor_total_geral = 0.0
    largura_max_imagem = largura * 0.35
    for idx, a in enumerate(ajustes, start=1):
        # Usa os valores VIGENTES: quando houve recontagem na validacao, e'
        # ela que vale - o relatorio sai com o estoque mais atual, nao com o
        # do dia da contagem (que pode ter dias de diferenca).
        # Transferencia de deposito nao e' ganho: so' o que passa dela vale R$.
        valor_total_item = ((a.diferenca_vigente or 0) - a.transf_qtde_vigente) * a.custo_medio if a.custo_medio is not None else None
        if valor_total_item is not None:
            valor_total_geral += valor_total_item
        linha_inicio = len(linhas)
        diferenca = a.diferenca_vigente or 0
        cor_dif = COR_GANHO if diferenca > 0 else (COR_PERDA if diferenca < 0 else COR_TEXTO)
        linhas.append([
            _p(str(idx), size=8, align=TA_CENTER),
            _p(a.codigo_produto, size=8),
            _p(a.descricao_produto or "—", size=8),
            _p(a.unidade_medida, size=8, align=TA_CENTER),
            _p(_fmt_qtd(a.qtde_estoque_vigente), size=8, align=TA_RIGHT),
            _p(_fmt_qtd(a.qtde_disponivel), size=8, align=TA_RIGHT),
            _p(_fmt_qtd(a.qtde_reservada), size=8, align=TA_RIGHT),
            _p(_fmt_qtd(a.qtde_contada_vigente), size=9, bold=True, align=TA_RIGHT),
            _p(_fmt_qtd(a.diferenca_vigente), size=9, bold=True, color=cor_dif, align=TA_RIGHT),
            _p(_fmt_valor(a.custo_medio), size=8, align=TA_RIGHT),
            _p(_fmt_valor(valor_total_item), size=8, align=TA_RIGHT),
        ])
        # Justificativa ATRELADA a esse item (nao um texto generico do
        # lote inteiro) - pre-carregada da aprovacao (Modulo 02) e
        # editavel na hora de gerar o relatorio (ver gerar_relatorio_ajuste).
        linha_justificativa = len(linhas)
        texto_item = f"<i>Justificativa:</i> {a.gestor_justificativa or '—'}"
        if a.saida_avulsa_numero:
            texto_item += f"<br/><b>Baixado por saída avulsa — nº {xml_escape(a.saida_avulsa_numero)}</b>"
        if a.transf_qtde_vigente > 0:
            origem = f"{a.transf_deposito_codigo}" + (f" – {a.transf_deposito_nome}" if a.transf_deposito_nome else "")
            texto_item += (
                f"<br/><b>Transferência de depósito: {_fmt_qtd(a.transf_qtde_vigente)} {xml_escape(a.unidade_medida or '')}"
                f" do depósito {xml_escape(origem)} para o 1 – PRINCIPAL</b>"
            )
        linhas.append([_p(texto_item, size=7.5)] + [""] * 10)
        span_comandos.append(("SPAN", (0, linha_justificativa), (-1, linha_justificativa)))

        # Foto de apoio (opcional) - anexada enquanto o item ainda estava
        # em Validacao/Relatorio (ver justificativa_imagem no model).
        if a.justificativa_imagem:
            flow_imagem = _imagem_flowable(a.justificativa_imagem, largura_max_imagem, 60 * mm)
            if flow_imagem:
                linha_imagem = len(linhas)
                linhas.append([flow_imagem] + [""] * 10)
                span_comandos.append(("SPAN", (0, linha_imagem), (-1, linha_imagem)))
                span_comandos.append(("ALIGN", (0, linha_imagem), (-1, linha_imagem), "LEFT"))

        cor_item = colors.white if idx % 2 == 1 else COR_CINZA_CLARO
        bg_comandos.append(("BACKGROUND", (0, linha_inicio), (-1, len(linhas) - 1), cor_item))
        # Fisica e Diferenca sao o que importa no ajuste: fundo de destaque
        # so' na linha de dados (a da justificativa ocupa a largura toda).
        bg_comandos.append(("BACKGROUND", (COL_FISICA, linha_inicio), (COL_DIFERENCA, linha_inicio), COR_DESTAQUE))

    # Colunas fixas - a Descricao ocupa o resto da largura da pagina, pra
    # caber nome de produto grande sem estourar (e quebra em varias linhas
    # quando precisa).
    # Ordem: Item, Codigo, Descricao, UN, Qtd Total, Qtd Disponivel,
    # Qtd Reservada, Qtd Fisica, Diferenca, Vlr Unit., Vlr Total.
    larguras_fixas_mm = [9, 19, 8, 13, 17, 17, 14, 16, 17, 18]  # tudo exceto Descricao
    largura_desc = largura - sum(larguras_fixas_mm) * mm
    col_widths = [larguras_fixas_mm[0] * mm, larguras_fixas_mm[1] * mm, largura_desc] + [w * mm for w in larguras_fixas_mm[2:]]

    tabela_itens = Table(linhas, colWidths=col_widths, repeatRows=1)
    tabela_itens.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), COR_AZUL_TABELA),
        ("BACKGROUND", (COL_FISICA, 0), (COL_DIFERENCA, 0), COR_AZUL_ESCURA),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#D1D5DB")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        *bg_comandos,
        *span_comandos,
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    el.append(tabela_itens)
    el.append(Spacer(1, 6))

    if relatorio.observacoes_itens:
        el.append(_p(f"<b>OBS dos itens:</b> {relatorio.observacoes_itens}", size=8))
        el.append(Spacer(1, 6))

    total_tbl = Table(
        [[_p("VALOR Total do Ajuste", size=9.5, bold=True, color=colors.white, align=TA_RIGHT),
          _p(_fmt_valor(valor_total_geral), size=9.5, bold=True, color=colors.white, align=TA_RIGHT)]],
        colWidths=[largura - 40 * mm, 40 * mm],
    )
    total_tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), COR_AZUL_ESCURA),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    # Total, assinaturas e data saem juntos: com varias paginas, o bloco
    # quebrava no meio e os cargos/data iam sozinhos pra uma folha nova.
    inicio_fecho = len(el)
    el.append(total_tbl)
    el.append(Spacer(1, 22))

    # ---- Rodape: assinaturas ----
    linha_assinatura = "_" * 38
    # A rubrica fica ACIMA da linha; sem o arquivo, a celula sai vazia e o
    # formulario continua servindo pra assinar a mao.
    rubricas = [_rubrica(arquivo) or "" for _cargo, _nome, arquivo in ASSINATURAS]
    rodape = Table(
        [
            rubricas,
            [_p(linha_assinatura, size=9, align=TA_CENTER) for _ in ASSINATURAS],
            [_p(nome, size=8.5, align=TA_CENTER) for _cargo, nome, _arquivo in ASSINATURAS],
            [_p(cargo, size=7.5, color=COR_MUTED, align=TA_CENTER) for cargo, _nome, _arquivo in ASSINATURAS],
        ],
        colWidths=[largura / len(ASSINATURAS)] * len(ASSINATURAS),
        rowHeights=[ALTURA_ASSINATURA_MM * mm, None, None, None],
    )
    rodape.setStyle(TableStyle([
        ("TOPPADDING", (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        # Rubrica centralizada e "sentada" na linha de assinatura.
        ("ALIGN", (0, 0), (-1, 0), "CENTER"),
        ("VALIGN", (0, 0), (-1, 0), "BOTTOM"),
        ("BOTTOMPADDING", (0, 0), (-1, 0), 0),
    ]))
    el.append(rodape)
    el.append(Spacer(1, 6))
    # Quem gerou o documento deixa de ser uma das assinaturas, mas continua
    # registrado aqui - e' a rastreabilidade de quem solicitou o ajuste.
    solicitado_por = f" · Solicitado por: {relatorio.criado_por}" if relatorio.criado_por else ""
    el.append(_p(
        f"Data: {relatorio.criado_em.strftime('%d/%m/%Y %H:%M') if relatorio.criado_em else ''}{solicitado_por}",
        size=8, color=COR_MUTED,
    ))
    fecho = el[inicio_fecho:]
    del el[inicio_fecho:]
    el.append(KeepTogether(fecho))

    doc.build(el, canvasmaker=_canvas_numerado(relatorio.numero_documento))
    return buf.getvalue()
