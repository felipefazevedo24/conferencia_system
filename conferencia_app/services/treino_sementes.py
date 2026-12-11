"""Dados ficticios de cada trilha da Bia, gravados na base de treino da
pessoa (ver conferencia_app/treino.py). Tudo aqui roda com a base de
treino ligada: db.session ja' aponta para ela.

Cada semente recebe o usuario (o treinando) e cria so' o que a tela
precisa para a trilha. Codigos, NFs e fornecedores sao de mentira e
deixam isso claro no nome (TREINO).
"""
from __future__ import annotations

from typing import Callable

SEMENTES: dict[str, Callable[[str], None]] = {}


def semente(slug: str):
    def registrar(fn):
        SEMENTES[slug] = fn
        return fn
    return registrar


def semear(slug: str, usuario: str) -> None:
    fn = SEMENTES.get(slug)
    if fn:
        fn(usuario)


# ── Conferencia de recebimento ─────────────────────────────────────────
NF_TREINO = "900001"


@semente("recebimento-conferir")
def _recebimento(usuario: str) -> None:
    """Uma NF de compra com dois itens: 10 parafusos (vai bater) e 5
    arruelas (na prateleira do treino so' ha' 4 - divergencia)."""
    from ..extensions import db
    from ..models import ItemNota
    comum = dict(numero_nota=NF_TREINO, fornecedor="FORNECEDOR TREINO LTDA", cnpj_emitente="11111111000191",
                 chave_acesso="35261211111111000191550010009000011000000019", cfop="5102", status="Pendente",
                 pedido_compra="TREINO-01", usuario_importacao="Bia (treino)")
    db.session.add(ItemNota(codigo="TR-PAR-M8", codigo_grv="9-99-00001", descricao="PARAFUSO SEXTAVADO M8 (TREINO)",
                            qtd_real=10, unidade_comercial="PC", **comum))
    db.session.add(ItemNota(codigo="TR-ARR-M8", codigo_grv="9-99-00003", descricao="ARRUELA LISA M8 (TREINO)",
                            qtd_real=5, unidade_comercial="UN", **comum))


# ── Conferencia de expedicao ───────────────────────────────────────────
ORDEM_FAT_TREINO = 990001


@semente("expedicao-conferir")
def _expedicao(usuario: str) -> None:
    """Uma ordem de faturamento com dois itens: 3 suportes e 1 painel. No
    treino a pessoa conta 2 paineis primeiro (bloqueia) e reconta."""
    from datetime import timedelta

    from ..extensions import db
    from ..models import ExpedicaoOrdemFat, ExpedicaoOrdemFatItem
    from ..tempo import agora_br
    from . import expedicao_fat_service as fat
    ordem = ExpedicaoOrdemFat(cod_ordem_fat=ORDEM_FAT_TREINO, codigo_interno="TREINO-OF", cliente="CLIENTE TREINO S/A",
                              orcamento="ORC-TREINO", pedido="PED-TREINO", liberado_faturar="sim",
                              status=fat.STATUS_PENDENTE, dt_previsao_entrega=agora_br() + timedelta(days=2))
    db.session.add(ordem)
    db.session.flush()
    db.session.add(ExpedicaoOrdemFatItem(ordem_id=ordem.id, linha=1, cod_interno="9-99-00010",
                                         item="SUPORTE DE FIXAÇÃO (TREINO)", n_os="TR-7001", qtde_a_faturar=3))
    db.session.add(ExpedicaoOrdemFatItem(ordem_id=ordem.id, linha=2, cod_interno="9-99-00011",
                                         item="PAINEL ELÉTRICO (TREINO)", n_os="TR-7002", qtde_a_faturar=1))


# ── Inventario: ciclico do conferente + contagem avulsa ────────────────
@semente("inventario-contar")
def _inventario_contar(usuario: str) -> None:
    """Espelho do GRV de treino (e' o "GRV" no modo treino) com tres itens:
    porca (50) e correia (8) distribuidas no ciclico para a pessoa; o
    rolamento fica para a contagem avulsa."""
    from ..extensions import db
    from ..models import (EstoqueGrvEspelho as Espelho, EstoqueGrvEspelhoSync as EspelhoSync,
                          InventarioCiclicoDistribuicao as Dist, InventarioCiclicoItem as Item)
    from ..tempo import agora_br
    agora = agora_br()
    for codigo, local, descricao, unidade, qtde in (
            ("9-99-00020", "AL-TR-02-01", "PORCA SEXTAVADA M10 (TREINO)", "PC", 50),
            ("9-99-00021", "AL-TR-02-02", "CORREIA EM V A-42 (TREINO)", "UN", 8),
            ("9-99-00022", "AL-TR-02-03", "ROLAMENTO 6205 (TREINO)", "UN", 12)):
        db.session.add(Espelho(codigo=codigo, localizacao=local, descricao=descricao, unidade=unidade,
                               familia="TREINO", grupo="99", grupo_nome="TREINO", qtde_total=qtde,
                               qtde_disponivel=qtde, qtde_reservada=0, custo_medio=10.0, atualizado_em=agora))
    db.session.add(EspelhoSync(status=EspelhoSync.STATUS_OK, iniciado_em=agora, concluido_em=agora))
    dist = Dist(criterio="codigo", codigos="9-99-00020\n9-99-00021", conferente=usuario, criado_por="Bia (treino)",
                criado_em=agora)
    dist.itens.append(Item(codigo="9-99-00020", descricao="PORCA SEXTAVADA M10 (TREINO)", unidade="PC",
                           endereco="AL-TR-02-01", status=Item.STATUS_AGUARDA_1A))
    dist.itens.append(Item(codigo="9-99-00021", descricao="CORREIA EM V A-42 (TREINO)", unidade="UN",
                           endereco="AL-TR-02-02", status=Item.STATUS_AGUARDA_1A))
    db.session.add(dist)


# ── Enderecamento do recebido ──────────────────────────────────────────
# (O picking nao precisa de semente: a lista vem do ERP ao vivo e, no
# treino, da simulacao_http da trilha picking-separar.)
@semente("enderecar-recebido")
def _enderecar(usuario: str) -> None:
    """Uma NF ja' conferida com 6 chaves de fenda esperando endereco."""
    from ..extensions import db
    from ..models import EstoqueGrvEspelho as Espelho, ItemNota, RecebimentoEnderecamento
    from ..tempo import agora_br
    agora = agora_br()
    item = ItemNota(numero_nota="900002", fornecedor="FORNECEDOR TREINO LTDA", cnpj_emitente="11111111000191",
                    chave_acesso="35261211111111000191550010009000021000000027", cfop="5102", status="Concluído",
                    codigo="TR-CHV-FENDA", codigo_grv="9-99-00030", descricao="CHAVE DE FENDA 1/4 (TREINO)", qtd_real=6,
                    unidade_comercial="UN", usuario_importacao="Bia (treino)", usuario_conferencia=usuario,
                    fim_conferencia=agora)
    db.session.add(item)
    db.session.flush()
    db.session.add(RecebimentoEnderecamento(item_nota_id=item.id, sku="9-99-00030", quantidade=6, unidade="UN",
                                            status="Pendente", criado_por="Bia (treino)", criado_em=agora))
    db.session.add(Espelho(codigo="9-99-00030", localizacao="", descricao="CHAVE DE FENDA 1/4 (TREINO)", unidade="UN",
                           familia="TREINO", grupo="99", grupo_nome="TREINO", qtde_total=6, qtde_disponivel=6,
                           qtde_reservada=0, custo_medio=8.0, atualizado_em=agora))


# ── Gestao do inventario geral (por local) ─────────────────────────────
@semente("inventario-geral-gestao")
def _inventario_geral_gestao(usuario: str) -> None:
    """Inventario por local aberto, com tres enderecos no GRV: AL-TR-05-01
    ja' contado (porca certa, arruela faltando), AL-TR-05-02 com um
    conferente e AL-TR-05-03 ainda sem distribuicao."""
    from ..extensions import db
    from ..models import (InventarioGeral as Inv, InventarioGeralItem as Item, InventarioGeralLeitura as Leitura,
                          InventarioGeralLeituraTarefa as LeituraTarefa, InventarioGeralLocalTarefa as Tarefa,
                          InventarioGeralModo as Modo, InventarioGeralProduto as Produto,
                          InventarioGeralRetratoGrv as Retrato)
    from ..tempo import agora_br
    agora = agora_br()
    inv = Inv(descricao="Inventário de TREINO", aberto_por="Bia (treino)", aberto_em=agora, status=Inv.STATUS_ABERTO)
    db.session.add(inv)
    db.session.flush()
    db.session.add(Modo(inventario_id=inv.id, modo=Modo.POR_LOCAL))
    itens = {}
    for cod, codigo, desc, un, qtde, local in ((7001, "9-99-00050", "PORCA M12 (TREINO)", "PC", 40, "AL-TR-05-01"),
                                               (7002, "9-99-00051", "ARRUELA M12 (TREINO)", "PC", 30, "AL-TR-05-01"),
                                               (7003, "9-99-00052", "PINO ELÁSTICO (TREINO)", "PC", 15, "AL-TR-05-02"),
                                               (7004, "9-99-00053", "BUCHA NYLON (TREINO)", "PC", 25, "AL-TR-05-03")):
        db.session.add(Produto(inventario_id=inv.id, cod_produto=cod, codigo_interno=codigo, descricao=desc, unidade=un,
                               tipo_controle=0, qtde_total=qtde, versao="treino"))
        item = Item(inventario_id=inv.id, cod_produto=cod, codigo_interno=codigo, descricao=desc, unidade=un,
                    tipo_controle=0, qtde_sistema=qtde, status=Item.STATUS_PENDENTE)
        db.session.add(item)
        itens[codigo] = item
        db.session.add(Retrato(inventario_id=inv.id, codigo=codigo, localizacao=local, descricao=desc, unidade=un,
                               familia="TREINO", grupo="99", grupo_nome="TREINO", qtde_total=qtde, foto_em=agora))
    db.session.flush()
    contado = Tarefa(inventario_id=inv.id, local="AL-TR-05-01", passada=1, conferente="CONFERENTE TREINO 1",
                     status=Tarefa.CONTADO, criado_por="Bia (treino)", criado_em=agora, iniciado_em=agora, finalizado_em=agora)
    db.session.add(contado)
    db.session.add(Tarefa(inventario_id=inv.id, local="AL-TR-05-02", passada=1, conferente="CONFERENTE TREINO 2",
                          status=Tarefa.EM_CONTAGEM, criado_por="Bia (treino)", criado_em=agora, iniciado_em=agora))
    db.session.flush()
    for codigo, qtde in (("9-99-00050", 40), ("9-99-00051", 27)):
        leitura = Leitura(inventario_id=inv.id, item=itens[codigo], rodada=2, recontagem=0, local="AL-TR-05-01",
                          quantidade=qtde, lido_por="CONFERENTE TREINO 1", lido_em=agora)
        db.session.add(leitura)
        db.session.add(LeituraTarefa(leitura=leitura, tarefa=contado))


# ── Compras: analisar servico terceiro + homologacao ───────────────────
@semente("compras-servico-terceiro")
@semente("compras-homologacao")
def _compras_gestao(usuario: str) -> None:
    """Cotacao de pintura com duas propostas recebidas (a mais barata e' a
    sugerida) e tres homologacoes: uma em aprovacao, uma vencendo e uma
    vencida."""
    import secrets
    from datetime import date, timedelta

    from ..extensions import db
    from ..models import (ComprasHomologacaoFornecedor as Homolog, CompraStCotacao as Cot, CompraStCotacaoItem as CotItem,
                          CompraStDesenho as Desenho, CompraStFornecedor as Forn, CompraStResposta as Resp,
                          CompraStRespostaItem as RespItem, CompraStTipoServico as Tipo)
    from ..tempo import agora_br
    from .compras_st_service import _hash, calcular_bruto
    agora, hoje = agora_br(), date.today()
    for razao, status, validade in (("METALÚRGICA TREINO ALFA LTDA", Homolog.STATUS_EM_APROVACAO, None),
                                    ("USINAGEM TREINO BETA LTDA", Homolog.STATUS_HOMOLOGADO, hoje + timedelta(days=20)),
                                    ("PINTURAS TREINO GAMA LTDA", Homolog.STATUS_HOMOLOGADO, hoje - timedelta(days=5))):
        db.session.add(Homolog(razao_social=razao, status=status, valido_ate=validade, validade_meses=12, criado_em=agora,
                               email=f"contato@{razao.split()[0].lower()}.exemplo"))
    tipo = Tipo(nome="Pintura (treino)", ativo=True, criado_por="Bia (treino)")
    db.session.add(tipo)
    fornecedores = []
    for razao in ("PINTURA RÁPIDA TREINO LTDA", "COLOR TREINO INDUSTRIAL LTDA"):
        f = Forn(razao_social=razao, cnpj="11111111000191", justificativa="Fornecedor de treino",
                 valido_ate=hoje + timedelta(days=90), emails=f"cotacao@{razao.split()[0].lower()}.exemplo", ativo=True)
        f.tipos.append(tipo)
        db.session.add(f)
        fornecedores.append(f)
    cot = Cot(tipo=tipo, texto_fornecedor="Prazo desejado: 10 dias.", status="Aberta", criado_por="ENGENHARIA TREINO",
              criado_em=agora - timedelta(days=3))
    pecas = [CotItem(ordem=1, codigo="9-99-00060", descricao="TAMPA DO PAINEL (TREINO)", quantidade=4, n_os="TR-9001"),
             CotItem(ordem=2, codigo="9-99-00061", descricao="SUPORTE DO MOTOR (TREINO)", quantidade=2, n_os="TR-9001")]
    for p in pecas:
        p.desenhos.append(Desenho(nome_arquivo=f"{p.codigo}.pdf", content_type="application/pdf", tamanho=20,
                                  conteudo=b"%PDF-1.4 treino"))
        cot.itens.append(p)
    db.session.add(cot)
    db.session.flush()
    for f, (net_tampa, net_suporte, prazo) in zip(fornecedores, ((120.0, 80.0, "10 dias"), (105.0, 95.0, "15 dias"))):
        r = Resp(cotacao_id=cot.id, fornecedor=f, emails=f.emails, token_hash=_hash(secrets.token_urlsafe(16)),
                 expira_em=agora + timedelta(days=10), status="Recebida", recebida_em=agora - timedelta(days=1),
                 prazo_entrega=prazo, condicao_pagamento="28 DDL", frete_tipo="CIF", frete_valor=0)
        total_net = total_bruto = 0.0
        for peca, net in zip(pecas, (net_tampa, net_suporte)):
            bruto = calcular_bruto(net, 0, 12, 0)
            r.itens.append(RespItem(item_id=peca.id, preco_net=net, ipi_pct=0, icms_pct=12, iss_pct=0,
                                    preco_bruto=round(bruto, 2), bruto_calculado=bruto))
            total_net += net * peca.quantidade
            total_bruto += round(bruto, 2) * peca.quantidade
        r.total_net, r.total_bruto = round(total_net, 2), round(total_bruto, 2)
        cot.respostas.append(r)
    db.session.flush()
    menor = min(cot.respostas, key=lambda x: x.total_net)
    for r in cot.respostas:
        r.is_sugerida = r is menor


# ── Comex: acompanhar processos e avancar etapa ────────────────────────
@semente("comex-processos")
def _comex(usuario: str) -> None:
    """Tres processos de importacao: um na Cotacao, um Em Transito com o
    ETA ja' vencido (o navio chegou) e um no Desembaraco."""
    from datetime import timedelta

    from ..extensions import db
    from ..models import ComexProcesso
    from ..tempo import agora_br
    from . import comex_service as comex
    agora, hoje = agora_br(), agora_br().date()
    for id_op, etapa, extra in (
            ("IA-TREINO-0001", "Cotacao", {}),
            ("IA-TREINO-0002", "EmTransito", {"em_transito_eta": hoje - timedelta(days=2),
                                             "previsao_entrega": hoje + timedelta(days=10)}),
            ("IA-TREINO-0003", "Desembaraco", {"previsao_entrega": hoje + timedelta(days=4)})):
        db.session.add(ComexProcesso(id_op=id_op, tipo_operacao="IA", status_modulo=etapa, status_slug=comex.status_slug(etapa),
                                     criado_por="Bia (treino)", criado_em=agora - timedelta(days=20), atualizado_em=agora,
                                     fornecedor="SUPPLIER TREINO CO., LTD.", comprador=usuario, po_numero=id_op.replace("IA", "PO"),
                                     po_status="Finalizada", **extra))


# ── Expedicao: montar o romaneio ───────────────────────────────────────
@semente("expedicao-romaneio")
def _romaneio(usuario: str) -> None:
    """Uma ordem ja' conferida e faturada (NF 990002), com a foto do cliente
    e a etiqueta de serie resolvidas: pronta para entrar num romaneio."""
    from datetime import timedelta

    from ..extensions import db
    from ..models import (ExpedicaoConferenciaSimples as Registro, ExpedicaoEtiquetaSerie as Etiqueta,
                          ExpedicaoOrdemFat, ExpedicaoOrdemFatItem)
    from ..tempo import agora_br
    from . import expedicao_fat_service as fat
    agora = agora_br()
    registro = Registro(orcamento="ORC-TREINO-2", conferente="CONFERENTE TREINO", numero_nf="990002",
                        nome_cliente="CLIENTE TREINO S/A", status="Pendente de expedição",
                        foto_cliente_file_name="foto-cliente-treino.jpg", foto_cliente_uploaded_at=agora,
                        foto_cliente_uploaded_by="CONFERENTE TREINO")
    db.session.add(registro)
    db.session.flush()
    ordem = ExpedicaoOrdemFat(cod_ordem_fat=990002, codigo_interno="TREINO-OF2", cliente="CLIENTE TREINO S/A",
                              orcamento="ORC-TREINO-2", liberado_faturar="sim", status=fat.STATUS_FATURADO,
                              numero_nf="990002", faturado_at=agora, conferente="CONFERENTE TREINO",
                              conferido_at=agora - timedelta(hours=3), peso_liquido="120", peso_bruto="135",
                              qtde_volumes="3", especie_volumes="CAIXA", expedicao_registro_id=registro.id,
                              dt_previsao_entrega=agora + timedelta(days=1))
    db.session.add(ordem)
    db.session.flush()
    db.session.add(ExpedicaoOrdemFatItem(ordem_id=ordem.id, linha=1, cod_interno="9-99-00070",
                                         item="CONJUNTO HIDRÁULICO (TREINO)", n_os="TR-7100", qtde_a_faturar=1,
                                         qtde_conferida=1))
    db.session.add(Etiqueta(ordem_id=ordem.id, n_os="TR-7100", situacao="Não aplicável", usuario="CONFERENTE TREINO"))
