"""Radar da operacao para a Bia (11/12/2026): o que esta' pendente, parado
ou atrasado em cada modulo, com numeros reais do banco do Sync.

A Bia so' LE o radar: nenhuma conta fica com o LLM (ele inventa numero). Cada
modulo tem as permissoes de quem pode ve-lo (qualquer uma basta; admin ve
tudo) - quem nao acessa o Comex nao recebe dado do Comex pela Bia.

So' dado do Sync: nada aqui chama o ERP/bridge (a pergunta da Bia nao pode
esperar a VM). Cada modulo fica 60 s em cache e, se falhar, some do radar
sem derrubar a resposta.
"""
from __future__ import annotations

import time
from datetime import date, timedelta

from ..extensions import db
from ..tempo import agora_br

CACHE_SEGUNDOS = 60
MAX_LISTA = 8

_cache: dict[str, tuple[float, dict]] = {}


def _dias(dt) -> int | None:
    if not dt:
        return None
    hoje = agora_br().date()
    return (hoje - (dt.date() if hasattr(dt, "date") else dt)).days


def _fmt(d) -> str:
    return d.strftime("%d/%m/%Y") if d else "—"


# ── Inventario e estoque ───────────────────────────────────────────────
def _inventario() -> dict:
    from ..models import (InventarioCiclicoDistribuicao as CDist, InventarioCiclicoItem as CItem,
                          InventarioGeralLocalTarefa as Tarefa, LogisticaInventarioAjuste as Ajuste,
                          LogisticaInventarioAnaliseCausa as Analise)
    from . import inventario_geral_local_service as local_svc
    from . import inventario_geral_service as geral

    resumo, detalhe = [], []
    inv = geral.inventario_ativo()
    if inv:
        r = geral.resumo(inv)
        modo = "por local" if local_svc.por_local(inv) else "por item"
        resumo.append(f"Inventário geral {geral.numero(inv)} ({modo}) {inv.status}: {r['total']} linhas — "
                      f"{r['Pendente']} pendentes da 1ª contagem física, {r['Aguardando 3ª']} aguardando recontagem, "
                      f"{r['Sem correspondência']} sem correspondência, "
                      f"{r['Confere com o sistema'] + r['Divergência confirmada']} concluídas.")
        if local_svc.por_local(inv):
            por = dict(db.session.query(Tarefa.status, db.func.count(Tarefa.id))
                       .filter(Tarefa.inventario_id == inv.id).group_by(Tarefa.status).all())
            detalhe.append(f"Locais do inventário geral: {por.get(Tarefa.DISTRIBUIDO, 0)} distribuídos sem começar, "
                           f"{por.get(Tarefa.EM_CONTAGEM, 0)} em contagem, {por.get(Tarefa.CONTADO, 0)} contados.")
    else:
        resumo.append("Nenhum inventário geral em andamento.")

    abertos = (CItem.STATUS_AGUARDA_1A, CItem.STATUS_DIVERGENTE_1A, CItem.STATUS_AGUARDA_2A, CItem.STATUS_AGUARDA_3A)
    ciclico = dict(db.session.query(CItem.status, db.func.count(CItem.id)).join(CDist)
                   .filter(CItem.status.in_(abertos), CDist.cancelado_em.is_(None)).group_by(CItem.status).all())
    if ciclico:
        resumo.append("Inventário cíclico em aberto: " + ", ".join(f"{n} {st.lower()}" for st, n in ciclico.items()) + ".")
        mais_antigo = (db.session.query(db.func.min(CDist.criado_em)).join(CItem)
                       .filter(CItem.status.in_(abertos), CDist.cancelado_em.is_(None)).scalar())
        if mais_antigo:
            detalhe.append(f"Distribuição cíclica mais antiga ainda aberta: de {_fmt(mais_antigo)} ({_dias(mais_antigo)} dia(s)).")
        if ciclico.get(CItem.STATUS_DIVERGENTE_1A):
            detalhe.append(f"{ciclico[CItem.STATUS_DIVERGENTE_1A]} item(ns) do cíclico divergentes na 1ª esperam o gestor liberar a 2ª.")

    etapas = ("Validacao", "Relatorio", "Finance", "Fiscal")
    rotulo = {"Validacao": "Validação", "Relatorio": "Relatório (FORM-08.52)", "Finance": "Finance", "Fiscal": "Fiscal"}
    ajustes = dict(db.session.query(Ajuste.status_modulo, db.func.count(Ajuste.id))
                   .filter(Ajuste.status_modulo.in_(etapas)).group_by(Ajuste.status_modulo).all())
    if ajustes:
        resumo.append("Ajustes de estoque em aberto: " + ", ".join(f"{ajustes[e]} em {rotulo[e]}" for e in etapas if ajustes.get(e)) + ".")
        for e in etapas:
            antigo = db.session.query(db.func.min(Ajuste.criado_em)).filter(Ajuste.status_modulo == e).scalar()
            if antigo and (_dias(antigo) or 0) >= 7:
                detalhe.append(f"Ajuste mais antigo em {rotulo[e]}: aberto em {_fmt(antigo)} ({_dias(antigo)} dias).")
    analises = db.session.query(db.func.count(Analise.id), db.func.min(Analise.solicitado_em)).filter(Analise.status == "Pendente").one()
    if analises[0]:
        resumo.append(f"Análises de causa raiz pendentes: {analises[0]} (a mais antiga de {_fmt(analises[1])}).")
    return {"resumo": resumo, "detalhe": detalhe}


# ── Compras ────────────────────────────────────────────────────────────
def _compras() -> dict:
    from ..models import (ComprasHomologacaoFornecedor as H, ComprasHomologacaoPlanoAcao as Plano,
                          CompraStCotacao as StCot, CompraStResposta as StResp)
    resumo, detalhe = [], []
    hoje = agora_br().date()
    andamento = (H.STATUS_RASCUNHO, H.STATUS_COM_FORNECEDOR, H.STATUS_VALIDACAO_FINANCEIRA, H.STATUS_EM_APROVACAO)
    por = dict(db.session.query(H.status, db.func.count(H.id)).filter(H.status.in_(andamento)).group_by(H.status).all())
    if por:
        resumo.append("Homologações em andamento: " + ", ".join(f"{n} {st.lower()}" for st, n in por.items()) + ".")
    vencendo = (H.query.filter(H.status == H.STATUS_HOMOLOGADO, H.valido_ate >= hoje, H.valido_ate <= hoje + timedelta(days=30))
                .order_by(H.valido_ate).all())
    vencidas = H.query.filter(H.status == H.STATUS_HOMOLOGADO, H.valido_ate < hoje).count()
    if vencendo or vencidas:
        resumo.append(f"Homologações: {len(vencendo)} vencem nos próximos 30 dias, {vencidas} já vencidas.")
        detalhe += [f"Vence em {_fmt(h.valido_ate)}: {h.razao_social}" for h in vencendo[:MAX_LISTA]]
    planos = db.session.query(db.func.count(Plano.id), db.func.min(Plano.enviado_em)).filter(Plano.status == Plano.STATUS_COM_FORNECEDOR).one()
    if planos[0]:
        resumo.append(f"Planos de ação com o fornecedor: {planos[0]} (enviado o mais antigo em {_fmt(planos[1])}).")
    abertas = StCot.query.filter(StCot.status == "Aberta").all()
    if abertas:
        aguardando = sum(1 for c in abertas for r in c.respostas if r.status == "Pendente" and r.expira_em >= agora_br())
        prontas = [c for c in abertas if c.respostas and all(r.status == "Recebida" or r.expira_em < agora_br() for r in c.respostas)
                   and any(r.status == "Recebida" for r in c.respostas)]
        resumo.append(f"Serviço terceiro: {len(abertas)} cotação(ões) abertas, {aguardando} resposta(s) de fornecedor aguardando, "
                      f"{len(prontas)} prontas para Compras escolher o vencedor.")
        detalhe += [f"ST-{c.id:04d} ({c.tipo.nome if c.tipo else '—'}) pronta para escolher, criada em {_fmt(c.criado_em)}"
                    for c in prontas[:MAX_LISTA]]
    return {"resumo": resumo, "detalhe": detalhe}


# ── Comex ──────────────────────────────────────────────────────────────
def _comex() -> dict:
    from ..models import ComexCotacao, ComexProcesso as P
    from . import comex_service as comex
    resumo, detalhe = [], []
    hoje = agora_br().date()
    fechados = ("Concluido", "Cancelado")
    por = dict(db.session.query(P.status_modulo, db.func.count(P.id)).filter(P.status_modulo.notin_(fechados))
               .group_by(P.status_modulo).all())
    if not por:
        return {"resumo": ["Nenhum processo de Comex em andamento."], "detalhe": []}
    ordem = [m for m in comex.MODULOS_SEQUENCIA if por.get(m)]
    resumo.append(f"Processos de Comex em andamento: {sum(por.values())} — "
                  + ", ".join(f"{por[m]} em {comex.LABELS_MODULO.get(m, m)}" for m in ordem) + ".")
    atrasados = (P.query.filter(P.status_modulo.notin_(fechados), P.previsao_entrega.isnot(None), P.previsao_entrega < hoje)
                 .order_by(P.previsao_entrega).all())
    eta = (P.query.filter(P.status_modulo == "EmTransito", P.em_transito_eta.isnot(None), P.em_transito_eta < hoje)
           .order_by(P.em_transito_eta).all())
    if atrasados or eta:
        resumo.append(f"Comex atrasado: {len(atrasados)} processo(s) com previsão de entrega vencida, "
                      f"{len(eta)} em trânsito com ETA já passado.")
        detalhe += [f"{p.id_op} — {p.fornecedor or '—'} — etapa {comex.LABELS_MODULO.get(p.status_modulo, p.status_modulo)} — "
                    f"previsão de entrega {_fmt(p.previsao_entrega)}" for p in atrasados[:MAX_LISTA]]
        detalhe += [f"{p.id_op} — {p.fornecedor or '—'} — em trânsito, ETA {_fmt(p.em_transito_eta)}" for p in eta[:MAX_LISTA]]
    pendentes = (db.session.query(db.func.count(ComexCotacao.id)).join(P, P.id == ComexCotacao.processo_id)
                 .filter(P.status_modulo == "Cotacao", ComexCotacao.status == "Pendente").scalar())
    if pendentes:
        resumo.append(f"Cotações de frete aguardando resposta do forwarder: {pendentes}.")
    return {"resumo": resumo, "detalhe": detalhe}


# ── Producao e Intralog ────────────────────────────────────────────────
def _producao() -> dict:
    from ..models import IntralogPickingSeparacao as Sep, LogisticaConsumoChapaNesting as N
    resumo, detalhe = [], []
    por = dict(db.session.query(N.status, db.func.count(N.id)).filter(N.status.in_(("Nesting", "Nesting Liberado", "Erro")))
               .group_by(N.status).all())
    if por:
        resumo.append(f"Consumo de chapa: {por.get('Nesting', 0)} nesting(s) aguardando a Logística confirmar o recebimento, "
                      f"{por.get('Nesting Liberado', 0)} liberados aguardando concluir, {por.get('Erro', 0)} com erro em aberto.")
        for n in N.query.filter(N.status == "Erro").order_by(N.erro_marcado_em).limit(MAX_LISTA):
            detalhe.append(f"Nesting com erro desde {_fmt(n.erro_marcado_em)}: programa {n.numero_programa}"
                           + (f" — {n.motivo_erro[:120]}" if n.motivo_erro else ""))
        antigo = db.session.query(db.func.min(N.criado_em)).filter(N.status == "Nesting").scalar()
        if antigo and (_dias(antigo) or 0) >= 2:
            detalhe.append(f"Nesting mais antigo sem confirmação de recebimento: importado em {_fmt(antigo)} ({_dias(antigo)} dias).")
    inicio = agora_br().replace(hour=0, minute=0, second=0, microsecond=0)
    hoje = db.session.query(db.func.count(Sep.id)).filter(Sep.separado_em >= inicio).scalar()
    resumo.append(f"Picking do almoxarifado: {hoje} separação(ões) confirmada(s) hoje (a lista a separar vem do ERP, na tela de Picking).")
    return {"resumo": resumo, "detalhe": detalhe}


MODULOS = {
    "inventario": {
        "rotulo": "INVENTÁRIO E ESTOQUE", "fn": _inventario,
        "permissoes": ("PAGE_LOGISTICA_INVENTARIO", "PAGE_LOGISTICA_ESTOQUE", "PAGE_INVENTARIO_GERAL_GESTAO",
                       "PAGE_INVENTARIO_CICLICO_GESTAO", "PAGE_LOGISTICA_INVENTARIO_VALIDACAO",
                       "PAGE_LOGISTICA_INVENTARIO_FINANCE", "PAGE_LOGISTICA_INVENTARIO_FISCAL",
                       "PAGE_LOGISTICA_INVENTARIO_ANALISE_CAUSA", "PAGE_LOGISTICA_INVENTARIO_PAINEL"),
        "palavras": ("inventari", "estoque", "contage", "ajuste", "ciclic", "causa raiz", "divergen", "almox"),
    },
    "compras": {
        "rotulo": "COMPRAS", "fn": _compras,
        "permissoes": ("PAGE_COMPRAS_HOMOLOGACAO", "PAGE_COMPRAS_ST_COTACAO", "PAGE_COMPRAS_ST_ANALISE",
                       "PAGE_COMPRAS_SOLICITACOES", "PAGE_COMPRAS_CPS"),
        "palavras": ("compra", "homolog", "fornecedor", "servico terceiro", "cotac", "plano de acao"),
    },
    "comex": {
        "rotulo": "COMEX", "fn": _comex,
        "permissoes": ("PAGE_COMEX", "PAGE_COMEX_FINANCEIRO_CONSULTA"),
        "palavras": ("comex", "importac", "exportac", "processo", "embarque", "transito", "desembara", "forwarder", "frete"),
    },
    "producao": {
        "rotulo": "PRODUÇÃO E INTRALOG", "fn": _producao,
        "permissoes": ("PAGE_PRODUCAO", "PAGE_INTRALOG_PICKING", "PAGE_LOGISTICA_CONSUMO_CHAPA"),
        "palavras": ("produc", "nesting", "chapa", "picking", "separac", "intralog", "corte"),
    },
}

# Pergunta de panorama: abre o detalhe de todos os modulos que a pessoa ve.
_GERAL = ("operacao", "geral", "panorama", "resumo", "pendencia", "pendente", "atrasad", "parado", "como esta", "como estamos",
          "prioridade", "urgente", "o que falta", "situacao")


def _pode_padrao(permissao: str) -> bool:
    try:
        from flask import has_request_context
        if not has_request_context():
            return False
        from ..auth import has_permission, is_admin_session
        return is_admin_session() or has_permission(permissao)
    except Exception:
        return False


def _dados(chave: str) -> dict | None:
    from .. import treino
    agora = time.monotonic()
    # No modo treino o radar e' da base de treino: nem le nem grava o cache
    # (que e' o mesmo de quem esta' no sistema de verdade).
    em_treino = treino.ativo()
    if not em_treino and chave in _cache and _cache[chave][0] > agora:
        return _cache[chave][1]
    try:
        dados = MODULOS[chave]["fn"]()
    except Exception:  # noqa: BLE001 - radar nunca derruba a Bia
        db.session.rollback()
        try:
            from flask import current_app
            current_app.logger.warning("Bia radar: falha no modulo %s", chave, exc_info=True)
        except Exception:
            pass
        return None
    if not em_treino:
        _cache[chave] = (agora + CACHE_SEGUNDOS, dados)
    return dados


def radar(pergunta: str = "", pode=None) -> str:
    """Bloco de texto para o prompt: o resumo de cada modulo que a pessoa
    pode ver, e o detalhe dos modulos citados na pergunta (ou de todos, se
    ela pedir o panorama)."""
    from .bia_conhecimento_service import _sem_acento
    pode = pode or _pode_padrao
    q = _sem_acento(pergunta or "")
    panorama = any(p in q for p in _GERAL)
    blocos = []
    for chave, mod in MODULOS.items():
        if not any(pode(p) for p in mod["permissoes"]):
            continue
        dados = _dados(chave)
        if not dados:
            continue
        linhas = list(dados["resumo"])
        if dados["detalhe"] and (panorama or any(p in q for p in mod["palavras"])):
            linhas += [f"  · {d}" for d in dados["detalhe"]]
        blocos.append(f"[{mod['rotulo']}]\n" + "\n".join(f"- {l}" if not l.startswith("  ·") else l for l in linhas))
    if not blocos:
        return ""
    return f"(atualizado às {agora_br():%H:%M})\n" + "\n\n".join(blocos)
