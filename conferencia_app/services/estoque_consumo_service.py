"""Consumo do mês em R$ no painel de Estoque (pedido de 01/12/2026).

Conta na saída do almoxarifado (depósito 1), pelo custo do kardex na data:
consumo = com OS + avulsa. A saída por NF (venda, envio a cliente) vem à
parte e não soma (decisão da Logística, 02/12/2026). Baixa de item hoje inativo no GRV entra: o
consumo aconteceu. Ajuste de inventário e a saída definitiva da OS (mesmo
material, depósito 2) não entram.

Famílias: as das visões compradas do Estoque e as de FAMILIAS_OUTRAS, que não
têm visão. Ficam de fora uso e consumo sem estoque (N-41), ativo, produto em
processo e produto acabado.

Vem do GRV e fica no espelho EstoqueConsumoMes, regravado inteiro: um estorno
muda o mês da saída original, mesmo antigo.
"""
from __future__ import annotations

import re
from datetime import timedelta
from typing import Callable

from ..compras import db as grv
from ..compras import queries
from ..compras.config import get_settings
from ..extensions import db
from ..models import EstoqueConsumoMes as Linha
from ..models import EstoqueConsumoSync as Sync
from ..tempo import agora_br

OUTRAS = "outras"
# Pelo número da família no GRV: material específico (comprado para OS),
# insumos administrativos e o resto do uso e consumo com estoque.
FAMILIAS_OUTRAS = {"42", "07", "39"}
TIPOS = ("os", "avulsa", "nf")
IDADE_MAXIMA_H = 2
ANDAMENTO_EXPIRA_MIN = 5
MESES = 13  # os do gráfico: 12 fechados + o corrente


def _ultima(status: str | None = None) -> Sync | None:
    q = Sync.query
    if status:
        q = q.filter(Sync.status == status)
    return q.order_by(Sync.id.desc()).first()


def status() -> dict:
    agora = agora_br()
    ok = _ultima(Sync.STATUS_OK)
    ultima = _ultima()
    return {
        "atualizado_em": ok.concluido_em.strftime("%d/%m/%Y %H:%M") if ok and ok.concluido_em else None,
        "desatualizado": not ok or not ok.concluido_em or agora - ok.concluido_em > timedelta(hours=IDADE_MAXIMA_H),
        "em_andamento": bool(ultima and ultima.status == Sync.STATUS_ANDAMENTO
                             and ultima.iniciado_em > agora - timedelta(minutes=ANDAMENTO_EXPIRA_MIN)),
        "erro": ultima.erro if ultima and ultima.status == Sync.STATUS_ERRO else None,
    }


def _familia_outra(familia: str) -> bool:
    m = re.match(r"\s*N\s*-\s*(\d+)\b", str(familia or "").upper())
    return bool(m) and m.group(1) in FAMILIAS_OUTRAS


def atualizar(usuario: str, classificar: Callable[[str, str], str | None], visoes: set[str]) -> dict:
    """`classificar(familia, grupo)` devolve a visão do Estoque; só as de
    `visoes` (compradas) e as FAMILIAS_OUTRAS são consumo."""
    if status()["em_andamento"]:
        return {"ja_em_andamento": True}
    hoje = agora_br().date()
    desde = hoje.replace(day=1)
    for _ in range(MESES - 1):
        desde = (desde - timedelta(days=1)).replace(day=1)
    sync = Sync(status=Sync.STATUS_ANDAMENTO, iniciado_em=agora_br(), iniciado_por=usuario)
    db.session.add(sync)
    db.session.commit()
    try:
        rows = grv.fetch_all(queries.SQL_ESTOQUE_CONSUMO_MES,
                             {"cod_empresa": get_settings().PG_COD_EMPRESA, "desde": desde.isoformat()})
        if not rows:
            # Consulta vazia é bridge respondendo errado: gravar zeraria o gráfico.
            raise RuntimeError("O GRV devolveu o consumo vazio.")
        linhas = []
        for r in rows:
            visao = classificar(r.get("familia") or "", r.get("grupo") or "")
            if visao not in visoes:
                if visao is not None or not _familia_outra(r.get("familia")):
                    continue
                visao = OUTRAS
            linhas.append({
                "competencia": r["competencia"], "codigo": str(r["codigo"]).strip().upper()[:60], "visao": visao,
                "tipo": r["tipo"], "valor": float(r.get("valor") or 0), "sem_custo": int(r.get("sem_custo") or 0),
            })
        Linha.query.delete(synchronize_session=False)
        for i in range(0, len(linhas), 1000):
            db.session.bulk_insert_mappings(Linha, linhas[i:i + 1000])
        sync.status, sync.linhas, sync.concluido_em = Sync.STATUS_OK, len(linhas), agora_br()
        db.session.commit()
        return {"linhas": len(linhas)}
    except Exception as exc:  # noqa: BLE001 - GRV fora nao pode deixar a atualizacao "em andamento" para sempre
        db.session.rollback()
        sync = db.session.get(Sync, sync.id)
        sync.status, sync.erro, sync.concluido_em = Sync.STATUS_ERRO, str(exc)[:500], agora_br()
        db.session.commit()
        raise ValueError("Não deu para buscar o consumo do GRV agora. Tente de novo em instantes.") from exc


def por_mes(meses: list[str], visoes: set[str], so_codigos: set[str] | None, fora: set[str],
            chave: Callable[[str], str]) -> list[dict] | None:
    """[{total, os, avulsa, nf, sem_custo}] na ordem de `meses`; total = os + avulsa. None se o
    espelho nunca foi carregado. `so_codigos`/`fora` já passados por `chave`."""
    if _ultima(Sync.STATUS_OK) is None:
        return None
    serie = {m: {**{t: 0.0 for t in TIPOS}, "sem_custo": 0} for m in meses}
    linhas = (db.session.query(Linha.competencia, Linha.codigo, Linha.tipo, Linha.valor, Linha.sem_custo)
              .filter(Linha.competencia.in_(meses), Linha.visao.in_(visoes)).all())
    for competencia, codigo, tipo, valor, sem_custo in linhas:
        k = chave(codigo)
        if k in fora or (so_codigos is not None and k not in so_codigos):
            continue
        serie[competencia][tipo] += valor
        serie[competencia]["sem_custo"] += sem_custo
    return [{**{t: round(serie[m][t], 2) for t in TIPOS}, "sem_custo": serie[m]["sem_custo"],
             "total": round(serie[m]["os"] + serie[m]["avulsa"], 2)} for m in meses]
