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
