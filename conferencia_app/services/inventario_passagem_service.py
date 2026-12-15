"""Historico de passagem do item pelas posicoes (pedido de 08/12/2026).

Junta o que ja' foi CONTADO em cada local: as leituras do inventario geral
(por item e por local, todos os inventarios, cancelados inclusive - a leitura
foi feita) e as contagens do inventario ciclico (1a, 2a e 3a de cada linha).
Serve para rastrear por onde um item passou e o que ja' esteve numa posicao.
So' leitura: nada aqui e' gravado.
"""
from __future__ import annotations

from datetime import datetime

from ..extensions import db
from ..models import (
    InventarioCiclicoItem as CiclicoItem,
    InventarioGeral as Inventario,
    InventarioGeralItem as Item,
    InventarioGeralLeitura as Leitura,
    InventarioGeralLeituraTarefa as LeituraTarefa,
    InventarioGeralLocalTarefa as Tarefa,
)
from . import inventario_geral_service as geral

LIMITE = 3000


def _fmt(dt) -> str | None:
    return dt.strftime("%d/%m/%Y %H:%M") if dt else None


def consultar(codigo=None, local=None) -> dict:
    """codigo: exato (codigo interno). local: o endereco inteiro ou o comeco
    dele (rua/prateleira). Mais recente primeiro."""
    codigo, local = geral._txt(codigo).upper(), geral._txt(local).upper()
    if not codigo and not local:
        raise ValueError("Informe o código do item ou o local.")
    linhas = []
    numeros = geral.numeros()

    q = (db.session.query(Leitura, Item.codigo_interno, Item.descricao, Item.lote, Item.unidade,
                          Inventario.status, Tarefa.passada)
         .join(Item, Item.id == Leitura.item_id)
         .join(Inventario, Inventario.id == Leitura.inventario_id)
         .outerjoin(LeituraTarefa, LeituraTarefa.leitura_id == Leitura.id)
         .outerjoin(Tarefa, Tarefa.id == LeituraTarefa.tarefa_id)
         .filter(Inventario.id.notin_(geral.excluidos())))
    if codigo:
        q = q.filter(db.func.upper(Item.codigo_interno) == codigo)
    if local:
        q = q.filter(db.func.upper(Leitura.local).like(f"{local}%"))
    for l, cod, desc, lote, un, status_inv, passada in q.order_by(Leitura.lido_em.desc()).limit(LIMITE):
        if passada:
            etapa = "Contagem do local" if passada == 1 else f"Recontagem do local ({passada}ª)"
        else:
            etapa = f"{l.rodada}ª contagem"
        linhas.append({
            "em": l.lido_em, "codigo": cod, "descricao": desc, "lote": lote, "unidade": un, "local": l.local,
            "quantidade": l.quantidade, "por": l.lido_por,
            "origem": f"Inventário geral {numeros.get(l.inventario_id, l.inventario_id)}"
                      + (" (cancelado)" if status_inv == Inventario.STATUS_CANCELADO else ""),
            "etapa": etapa,
        })

    c = CiclicoItem.query
    if codigo:
        c = c.filter(db.func.upper(CiclicoItem.codigo) == codigo)
    if local:
        c = c.filter(db.func.upper(CiclicoItem.endereco).like(f"{local}%"))
    for it in c.order_by(CiclicoItem.id.desc()).limit(LIMITE):
        for n in (1, 2, 3):
            qtde = getattr(it, f"contagem{n}")
            if qtde is None:
                continue
            linhas.append({
                "em": getattr(it, f"contagem{n}_em"), "codigo": it.codigo, "descricao": it.descricao, "lote": None,
                "unidade": it.unidade, "local": it.endereco or "(sem endereço)", "quantidade": qtde,
                "por": getattr(it, f"contagem{n}_por"), "origem": f"Inventário cíclico D{it.distribuicao_id}",
                "etapa": f"{n}ª contagem",
            })

    linhas.sort(key=lambda x: x["em"] or datetime.min, reverse=True)
    truncado = len(linhas) > LIMITE
    linhas = linhas[:LIMITE]
    for x in linhas:
        x["em"] = _fmt(x["em"])
    return {"linhas": linhas, "truncado": truncado,
            "locais": sorted({x["local"] for x in linhas}), "codigos": sorted({x["codigo"] for x in linhas if x["codigo"]})}
