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
