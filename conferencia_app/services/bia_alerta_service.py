"""Alertas "escandalosos" da Bia: tela cheia + som + notificação do sistema,
até a pessoa clicar em "Ciente" (pedido de 28/12/2026 - aviso no chat a
pessoa nem olha).

Diferente dos avisos do chat (bia_mensagem_service, novidades), aqui:
  - só recebe quem foi escolhido em Configuração > Alertas da Bia
    (BiaAlertaAssinatura) E tem a permissão do módulo;
  - o alerta fica aparecendo até "Ciente", por pessoa (BiaAlertaEntrega).

Primeiro tipo: NF lançada com material liberado para endereçar. O gatilho é
o item da NF estar "Lançado" (o ciclo do erp_lancamento_service marca quando
acha a entrada no ERP) E ter tarefa de endereçamento pendente - vale nas duas
ordens (lançou antes ou depois da conferência). Não usa o saldo do GRV: um
saldo anterior do mesmo SKU liberaria a tarefa antes da NF entrar.

A geração roda junto da consulta de alertas (no máximo a cada 45 s), sem
scheduler próprio: o alerta só aparece com o Sync aberto mesmo.
"""
from __future__ import annotations

import time
from datetime import timedelta

from sqlalchemy.exc import IntegrityError

from ..extensions import db
from ..models import BiaAlerta, BiaAlertaAssinatura, BiaAlertaEntrega, ItemNota, Usuario
from ..models import RecebimentoEnderecamento as Tarefa
from ..tempo import agora_br

ENDERECAMENTO = "enderecamento_liberado"

TIPOS = {
    ENDERECAMENTO: {
        "titulo": "NF liberada para endereçar",
        "descricao": "Quando a NF é lançada no ERP e o material dela está esperando endereçamento.",
        "permissao": "PAGE_RECEBIMENTO_ENDERECAMENTO",
        "link": "/recebimento/enderecamento",
    },
}

# Lançamento mais antigo que isso não vira alerta: evita despejar, no deploy,
# tudo o que já estava lançado e parado na fila.
JANELA_LANCAMENTO = timedelta(hours=12)
MAX_ITENS_ALERTA = 30
INTERVALO_GERACAO = 45

_ultima_geracao = 0.0


def _tem_permissao(usuario: Usuario, chave: str) -> bool:
    from ..auth import has_permission

    return has_permission(chave, username=usuario.username, role=usuario.role)


# ----------------------------------------------------------------- assinantes
def candidatos(tipo: str) -> list[dict]:
    """Usuários ativos que PODEM receber o tipo (têm a permissão do módulo)."""
    cfg = TIPOS.get(tipo)
    if not cfg:
        raise ValueError("Tipo de alerta desconhecido.")
    marcados = set(assinantes(tipo))
    saida = []
    for u in Usuario.query.filter(Usuario.ativo.is_(True)).order_by(Usuario.username).all():
        if _tem_permissao(u, cfg["permissao"]):
            saida.append({
                "username": u.username,
                "nome": u.nome_exibicao or u.username,
                "cargo": u.role or "",
                "marcado": u.username in marcados,
            })
    return saida


def assinantes(tipo: str) -> list[str]:
    return [a.username for a in BiaAlertaAssinatura.query.filter_by(tipo=tipo).all()]


def definir_assinantes(tipo: str, usernames: list[str], por: str) -> list[str]:
    if tipo not in TIPOS:
        raise ValueError("Tipo de alerta desconhecido.")
    permitidos = {c["username"] for c in candidatos(tipo)}
    novos = {str(u or "").strip() for u in usernames or []} & permitidos
    atuais = {a.username: a for a in BiaAlertaAssinatura.query.filter_by(tipo=tipo).all()}
    for username, assinatura in atuais.items():
        if username not in novos:
            db.session.delete(assinatura)
    for username in novos - set(atuais):
        db.session.add(BiaAlertaAssinatura(tipo=tipo, username=username, criado_por=por))
    db.session.commit()
    return sorted(novos)


def assina_algum(username: str) -> bool:
    if not username:
        return False
    return db.session.query(BiaAlertaAssinatura.id).filter_by(username=username).first() is not None


# ------------------------------------------------------------------- geração
def _criar(tipo: str, chave: str, titulo: str, texto: str, itens: list, link: str, destinatarios: list[str]) -> bool:
    """Cria o alerta e as entregas. False se já existia (chave única)."""
    if not destinatarios or BiaAlerta.query.filter_by(chave=chave).first():
        return False
    alerta = BiaAlerta(tipo=tipo, chave=chave, titulo=titulo, texto=texto, itens=itens, link=link)
    db.session.add(alerta)
    try:
        db.session.flush()
        for username in destinatarios:
            db.session.add(BiaAlertaEntrega(alerta_id=alerta.id, username=username))
        db.session.commit()
    except IntegrityError:
        # Outro worker gerou o mesmo alerta ao mesmo tempo.
        db.session.rollback()
        return False
    return True


def _destinatarios(tipo: str) -> list[str]:
    cfg = TIPOS[tipo]
    nomes = assinantes(tipo)
    if not nomes:
        return []
    usuarios = Usuario.query.filter(Usuario.username.in_(nomes), Usuario.ativo.is_(True)).all()
    return [u.username for u in usuarios if _tem_permissao(u, cfg["permissao"])]


def gerar_enderecamento_liberado() -> int:
    destinatarios = _destinatarios(ENDERECAMENTO)
    if not destinatarios:
        return 0
    desde = agora_br() - JANELA_LANCAMENTO
    tarefas = (
        Tarefa.query.join(ItemNota, Tarefa.item_nota_id == ItemNota.id)
        .filter(Tarefa.status == "Pendente", ItemNota.status == "Lançado",
                ItemNota.data_lancamento.isnot(None), ItemNota.data_lancamento >= desde)
        .all()
    )
    por_nf: dict[str, list] = {}
    for t in tarefas:
        item = t.item
        # A mesma NF por chave de acesso; sem chave, número + fornecedor.
        chave_nf = (item.chave_acesso or "").strip() or f"{item.numero_nota}|{item.fornecedor or ''}"
        por_nf.setdefault(chave_nf, []).append(t)

    criados = 0
    for chave_nf, lista in por_nf.items():
        item = lista[0].item
        itens = [{
            "sku": str(t.item.codigo_grv or "").strip() or t.sku,
            "descricao": t.item.descricao or "",
            "quantidade": t.quantidade,
            "unidade": t.unidade or t.item.unidade_comercial or "",
        } for t in lista[:MAX_ITENS_ALERTA]]
        qtd = len(lista)
        texto = f"{qtd} {'item liberado' if qtd == 1 else 'itens liberados'} para endereçar"
        if item.fornecedor:
            texto += f" · {item.fornecedor}"
        if _criar(ENDERECAMENTO, f"{ENDERECAMENTO}:{chave_nf}", f"NF {item.numero_nota} lançada",
                  texto, itens, TIPOS[ENDERECAMENTO]["link"], destinatarios):
            criados += 1
    return criados


def gerar_se_preciso() -> None:
    """Roda os geradores no máximo a cada INTERVALO_GERACAO segundos por
    processo. Falha aqui nunca derruba a consulta de alertas."""
    global _ultima_geracao
    agora = time.monotonic()
    if agora - _ultima_geracao < INTERVALO_GERACAO:
        return
    _ultima_geracao = agora
    try:
        gerar_enderecamento_liberado()
    except Exception:
        db.session.rollback()
        try:
            from flask import current_app
            current_app.logger.exception("Bia alertas: falha ao gerar")
        except Exception:
            pass


def criar_teste(username: str) -> None:
    """Alerta de exemplo só para quem pediu (botão na Configuração)."""
    marca = agora_br().strftime("%Y%m%d%H%M%S%f")
    _criar(ENDERECAMENTO, f"teste:{username}:{marca}", "NF 12345 lançada (teste)",
           "2 itens liberados para endereçar · Fornecedor de exemplo",
           [{"sku": "19-01-00322", "descricao": "Chapa de aço 3/8\" (exemplo)", "quantidade": 4, "unidade": "PC"},
            {"sku": "20-03-01824", "descricao": "Parafuso sextavado M12 (exemplo)", "quantidade": 200, "unidade": "UN"}],
           TIPOS[ENDERECAMENTO]["link"], [username])


# ------------------------------------------------------------------ entrega
def pendentes(username: str) -> list[dict]:
    entregas = (
        BiaAlertaEntrega.query.join(BiaAlerta)
        .filter(BiaAlertaEntrega.username == username, BiaAlertaEntrega.ciente_em.is_(None))
        .order_by(BiaAlerta.criado_em.asc())
        .limit(20)
        .all()
    )
    return [{
        "id": e.id,
        "tipo": e.alerta.tipo,
        "titulo": e.alerta.titulo,
        "texto": e.alerta.texto,
        "itens": e.alerta.itens or [],
        "link": e.alerta.link,
        "quando": e.alerta.criado_em.strftime("%d/%m %H:%M") if e.alerta.criado_em else "",
    } for e in entregas]


def marcar_ciente(username: str, ids: list) -> int:
    validos = [int(i) for i in ids or [] if str(i).isdigit()]
    if not validos:
        return 0
    n = (
        BiaAlertaEntrega.query
        .filter(BiaAlertaEntrega.username == username, BiaAlertaEntrega.id.in_(validos),
                BiaAlertaEntrega.ciente_em.is_(None))
        .update({"ciente_em": agora_br()}, synchronize_session=False)
    )
    db.session.commit()
    return int(n or 0)
