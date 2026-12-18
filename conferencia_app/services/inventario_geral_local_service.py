"""Inventario geral POR LOCAL (pedido da Logistica, 07-08/12/2026).

O operador conta o que VE no local, sem indicacao de item: achar sobra e
falta com mais fluidez. O modo e' escolhido na abertura (InventarioGeralModo);
o inventario por item continua igual.

  - A gestao distribui LOCAIS (tarefas). O operador ve so' a lista de locais,
    inicia um, le tudo o que esta' nele (item + lote + quantidade) e finaliza.
    Local finalizado sem leitura = local vazio.
  - A ultima passada CONTADA de cada local e' a que vale. A contagem do item e'
    a soma dos locais (o ERP nao tem saldo por local).
  - Encerrar a primeira contagem: bateu com o sistema -> Confere; senao
    Aguardando recontagem (3a). A gestao ve por local o esperado (endereco do
    GRV na foto da abertura) x o encontrado e manda recontar o LOCAL inteiro,
    cego, por outra pessoa que ainda nao contou aquele local - ou so' alguns
    itens do local (TarefaItem): a recontagem vale so' para eles.
  - Encerrar a recontagem: novo total = sistema -> Confere; = total anterior
    -> Divergencia confirmada; senao Sem correspondencia (recontar mais locais
    e encerrar de novo). Duas contagens iguais encerram, como no modo por item.
  - Leitura nunca se apaga depois do local finalizado: e' o historico de
    passagem do item pela posicao (ver inventario_passagem_service).
"""
from __future__ import annotations

import re
from types import SimpleNamespace

from ..extensions import db
from ..models import (
    InventarioGeral as Inventario,
    InventarioGeralEvento as Evento,
    InventarioGeralItem as Item,
    InventarioGeralLeitura as Leitura,
    InventarioGeralLeituraForaApi as ForaApi,
    InventarioGeralLeituraOutroLocal as OutroLocal,
    InventarioGeralLeituraSubstituida as Substituida,
    InventarioGeralLeituraTarefa as LeituraTarefa,
    InventarioGeralLocalAjuste as LocalAjuste,
    InventarioGeralLocalTarefa as Tarefa,
    InventarioGeralLocalTarefaItem as TarefaItem,
    InventarioGeralModo as Modo,
    InventarioGeralReapuracao as Reapuracao,
    InventarioGeralRetratoGrv as RetratoGrv,
)
from ..tempo import agora_br
from . import erp_estoque_service as erp
from . import inventario_ciclico_service as ciclico
from . import inventario_geral_service as geral

ABERTAS = (Tarefa.DISTRIBUIDO, Tarefa.EM_CONTAGEM)
NAO_APURADOS = (Item.STATUS_AGUARDA_3A, Item.STATUS_SEM_CORRESPONDENCIA)


def por_local(inv: Inventario | None) -> bool:
    return bool(inv and inv.modo_contagem and inv.modo_contagem.modo == Modo.POR_LOCAL)


def _local(valor) -> str:
    return geral._txt(valor).upper()[:80]


def _mesmo(a, b) -> bool:
    return geral._txt(a).upper() == geral._txt(b).upper()


def _partes(localizacao) -> list[str]:
    """O GRV junta dois enderecos num campo so' ("AL-PA-05-02;AL-PD-03-02")."""
    return [p.strip().upper()[:80] for p in re.split(r"[;,]", localizacao or "") if p.strip()]


def _ordem(local: str):
    return ciclico._ordem_endereco(local)


def _exigir_local(inv: Inventario) -> None:
    geral._exigir_aberto(inv)
    if not por_local(inv):
        raise ValueError("Este inventário é por item - a contagem por local não vale para ele.")


# ── Esperado no local (endereco do GRV na foto da abertura) ────────────
def esperados_por_local(inv: Inventario) -> dict[str, set[str]]:
    """{local: {codigos}} dos itens COM saldo no sistema cujo endereco no
    cadastro do GRV e' o local. Sem quantidade: o ERP nao tem saldo por local."""
    com_saldo = {geral._txt(c).upper() for (c,) in db.session.query(Item.codigo_interno)
                 .filter(Item.inventario_id == inv.id, Item.qtde_sistema > geral.TOLERANCIA)}
    mapa: dict[str, set[str]] = {}
    for codigo, localizacao in db.session.query(RetratoGrv.codigo, RetratoGrv.localizacao).filter(
            RetratoGrv.inventario_id == inv.id):
        codigo = geral._txt(codigo).upper()
        if codigo in com_saldo:
            for parte in _partes(localizacao):
                mapa.setdefault(parte, set()).add(codigo)
    return mapa


def locais_do_grv(inv: Inventario) -> list[str]:
    rows = db.session.query(RetratoGrv.localizacao).filter(RetratoGrv.inventario_id == inv.id).distinct()
    return sorted({p for (l,) in rows for p in _partes(l)}, key=_ordem)


# ── Tarefas ────────────────────────────────────────────────────────────
def tarefas(inv: Inventario) -> list[Tarefa]:
    return Tarefa.query.filter_by(inventario_id=inv.id).order_by(Tarefa.local, Tarefa.passada, Tarefa.id).all()


def _por_local(lista: list[Tarefa]) -> dict[str, list[Tarefa]]:
    grupos: dict[str, list[Tarefa]] = {}
    for t in lista:
        grupos.setdefault(t.local, []).append(t)
    return grupos


def previa_locais(inv: Inventario, alvo, texto) -> list[dict]:
    """Locais do GRV na rua/prateleira escolhida + os digitados (um por
    linha: local que nao esta' no cadastro tambem se conta). Os que ja' tem
    contagem vem com o conferente e nao podem ser distribuidos de novo."""
    alvo = _local(alvo)
    locais = [l for l in locais_do_grv(inv) if alvo and ciclico._na_rua(l, alvo)]
    digitados = [_local(x) for x in re.split(r"[\n;,]+", str(texto or "")) if _local(x)]
    vistos, ordem = set(), []
    for l in locais + digitados:
        if l not in vistos:
            vistos.add(l)
            ordem.append(l)
    if not ordem:
        raise ValueError("Escolha a rua/prateleira ou digite os locais.")
    esperados, grupos = esperados_por_local(inv), _por_local([t for t in tarefas(inv) if t.status != Tarefa.CANCELADO])
    do_grv = set(locais_do_grv(inv))
    return [{"local": l, "esperados": len(esperados.get(l, ())), "no_grv": l in do_grv,
             "conferente_atual": grupos[l][-1].conferente if l in grupos else None} for l in ordem]


def ja_leu(lista: list[Tarefa], local: str, conferente: str) -> bool:
    """O mesmo conferente nunca le o mesmo endereco de novo: vale local que
    ele finalizou e tambem o que foi cancelado depois de ele ter lido algo."""
    for t in lista:
        if t.local != local or not _mesmo(t.conferente, conferente):
            continue
        if t.status == Tarefa.CONTADO:
            return True
        if t.status == Tarefa.CANCELADO and (
                db.session.query(LeituraTarefa.id).filter_by(tarefa_id=t.id).first()
                or db.session.query(ForaApi.id).filter_by(tarefa_id=t.id).first()):
            return True
    return False


def distribuir(inv: Inventario, locais, conferente, usuario: str) -> dict:
    """Primeira contagem dos locais escolhidos. Local que ja' tem contagem
    (nao cancelada) fica de fora - recontagem e' outra acao."""
    _exigir_local(inv)
    conferente = geral._txt(conferente)[:80]
    if not conferente:
        raise ValueError("Escolha o conferente.")
    escolhidos = []
    for l in locais or []:
        l = _local(l)
        if l and l not in escolhidos:
            escolhidos.append(l)
    if not escolhidos:
        raise ValueError("Selecione ao menos um local.")
    lista = tarefas(inv)
    ja = {t.local for t in lista if t.status != Tarefa.CANCELADO}
    livres = [l for l in escolhidos if l not in ja]
    leu = [l for l in livres if ja_leu(lista, l, conferente)]
    agora, novos = agora_br(), [l for l in livres if l not in leu]
    for l in novos:
        db.session.add(Tarefa(inventario_id=inv.id, local=l, passada=1, conferente=conferente,
                              status=Tarefa.DISTRIBUIDO, criado_por=usuario, criado_em=agora))
    if not novos:
        raise ValueError(f"{conferente} já leu {', '.join(leu[:10])} - escolha outra pessoa." if leu
                         else "Os locais selecionados já estão com outro conferente.")
    db.session.commit()
    return {"total": len(novos), "fora": len(escolhidos) - len(livres), "ja_leu": leu}


def incluir_local(inv: Inventario, local, usuario: str) -> tuple[Tarefa, bool]:
    """O conferente inclui um local pra ele mesmo (achou material fora da
    lista). Vale local fora do cadastro. Local que ja' tem contagem (de
    qualquer um, aberta ou finalizada) nao entra: recontagem e' da gestao.
    Devolve (tarefa, esta' no GRV)."""
    _exigir_local(inv)
    geral.exigir_liberado(inv)
    local = _local(local)
    if not local:
        raise ValueError("Informe o local.")
    lista = tarefas(inv)
    do_local = [t for t in lista if t.local == local and t.status != Tarefa.CANCELADO]
    if not do_local and ja_leu(lista, local, usuario):
        raise ValueError(f"Você já leu o local {local} - outra pessoa precisa contar.")
    if do_local:
        t = do_local[-1]
        if t.status in ABERTAS and _mesmo(t.conferente, usuario):
            return t, True
        if t.status in ABERTAS:
            raise ValueError(f"O local {local} já está com {t.conferente}.")
        raise ValueError(f"O local {local} já foi contado por {t.conferente}. Para recontar, fale com a gestão.")
    tarefa = Tarefa(inventario_id=inv.id, local=local, passada=1, conferente=usuario[:80],
                    status=Tarefa.DISTRIBUIDO, criado_por=usuario, criado_em=agora_br())
    db.session.add(tarefa)
    db.session.commit()
    return tarefa, local in set(locais_do_grv(inv))


def recontar(inv: Inventario, local, conferente, usuario: str, codigos=None) -> Tarefa:
    """Gestao manda recontar o local, cego, por quem ainda nao o contou.
    codigos: so' esses itens (ver TarefaItem); vazio = o local inteiro."""
    _exigir_local(inv)
    local, conferente = _local(local), geral._txt(conferente)[:80]
    if not conferente:
        raise ValueError("Escolha o conferente da recontagem.")
    codigos = sorted({geral._txt(c).upper() for c in codigos or [] if geral._txt(c)})
    if codigos:
        existem = {geral._txt(c).upper() for (c,) in db.session.query(Item.codigo_interno).filter(
            Item.inventario_id == inv.id, db.func.upper(Item.codigo_interno).in_(codigos))}
        faltam = [c for c in codigos if c not in existem]
        if faltam:
            raise ValueError(f"Item não encontrado no inventário: {', '.join(faltam[:10])}.")
    do_local = [t for t in tarefas(inv) if t.local == local and t.status != Tarefa.CANCELADO]
    if not any(t.status == Tarefa.CONTADO for t in do_local):
        raise ValueError(f"O local {local} ainda não foi contado - não há o que recontar.")
    if any(t.status in ABERTAS for t in do_local):
        raise ValueError(f"O local {local} já está em contagem com {next(t.conferente for t in do_local if t.status in ABERTAS)}.")
    if any(_mesmo(t.conferente, conferente) for t in do_local) or ja_leu(tarefas(inv), local, conferente):
        raise ValueError(f"{conferente} já contou o local {local} - a recontagem é de outra pessoa.")
    tarefa = Tarefa(inventario_id=inv.id, local=local, passada=max(t.passada for t in do_local) + 1,
                    conferente=conferente, status=Tarefa.DISTRIBUIDO, criado_por=usuario, criado_em=agora_br())
    db.session.add(tarefa)
    db.session.flush()
    for c in codigos:
        db.session.add(TarefaItem(tarefa_id=tarefa.id, codigo=c[:60]))
    db.session.commit()
    return tarefa


def so_itens(lista: list[Tarefa]) -> dict[int, set[str]]:
    """{tarefa_id: codigos} das recontagens de item; as demais contam o local inteiro."""
    ids, resultado = [t.id for t in lista], {}
    for i in range(0, len(ids), 500):
        for tarefa_id, codigo in db.session.query(TarefaItem.tarefa_id, TarefaItem.codigo).filter(
                TarefaItem.tarefa_id.in_(ids[i:i + 500])):
            resultado.setdefault(tarefa_id, set()).add(geral._txt(codigo).upper())
    return resultado


def transferir(inv: Inventario, de, para, usuario: str, locais=None) -> dict:
    """Passa os locais abertos de um conferente para outro - todos, ou so'
    os `locais` escolhidos (pedido 17/12/2026). Local ja'
    iniciado com leitura recomeca do zero com o novo (a passada antiga e'
    cancelada e fica no historico): nunca duas pessoas no mesmo local. Fica
    com o primeiro o local que o novo ja' leu ou ja' contou."""
    _exigir_local(inv)
    de, para = geral._txt(de)[:80], geral._txt(para)[:80]
    if not de or not para:
        raise ValueError("Escolha de quem e para quem.")
    if _mesmo(de, para):
        raise ValueError("Escolha outra pessoa para receber os locais.")
    lista = tarefas(inv)
    abertas = sorted((t for t in lista if t.status in ABERTAS and _mesmo(t.conferente, de)), key=lambda t: _ordem(t.local))
    if not abertas:
        raise ValueError(f"{de} não tem local em aberto.")
    if locais is not None:
        escolhidos = {_local(l) for l in locais if _local(l)}
        abertas = [t for t in abertas if t.local in escolhidos]
        if not abertas:
            raise ValueError(f"Marque ao menos um local em aberto de {de}.")
    agora, passados, recomecam, ficaram = agora_br(), 0, [], []
    for t in abertas:
        do_local = [x for x in lista if x.local == t.local and x.status != Tarefa.CANCELADO and x.id != t.id]
        if any(_mesmo(x.conferente, para) for x in do_local) or ja_leu(lista, t.local, para):
            ficaram.append(t.local)
            continue
        leu = t.status == Tarefa.EM_CONTAGEM and (
            db.session.query(LeituraTarefa.id).filter_by(tarefa_id=t.id).first()
            or db.session.query(ForaApi.id).filter_by(tarefa_id=t.id).first())
        if leu:
            t.status, t.cancelado_por, t.cancelado_em = Tarefa.CANCELADO, usuario, agora
            nova = Tarefa(inventario_id=inv.id, local=t.local, passada=t.passada, conferente=para,
                          status=Tarefa.DISTRIBUIDO, criado_por=usuario, criado_em=agora)
            db.session.add(nova)
            db.session.flush()
            for c in so_itens([t]).get(t.id, ()):
                db.session.add(TarefaItem(tarefa_id=nova.id, codigo=c))
            recomecam.append(t.local)
        else:
            t.conferente, t.status, t.iniciado_em = para, Tarefa.DISTRIBUIDO, None
        passados += 1
    if not passados:
        raise ValueError(f"{para} já leu ou contou todos esses locais - escolha outra pessoa.")
    db.session.commit()
    return {"total": passados, "recomecam": recomecam, "ficaram": ficaram}


def cancelar(tarefa: Tarefa, usuario: str) -> None:
    """Tira o local do conferente. Leitura que ele ja' fez fica guardada
    (historico), mas nao conta: so' vale passada contada."""
    geral._exigir_aberto(tarefa_inventario(tarefa))
    if tarefa.status not in ABERTAS:
        raise ValueError(f"O local já está '{tarefa.status}' - não dá para cancelar.")
    tarefa.status, tarefa.cancelado_por, tarefa.cancelado_em = Tarefa.CANCELADO, usuario, agora_br()
    db.session.commit()


def tarefa_inventario(tarefa: Tarefa) -> Inventario:
    return db.session.get(Inventario, tarefa.inventario_id)


def _exigir_dono(tarefa: Tarefa, usuario: str) -> None:
    if not _mesmo(tarefa.conferente, usuario):
        raise ValueError(f"Este local está com {tarefa.conferente}.")


def iniciar(tarefa: Tarefa, usuario: str) -> Tarefa:
    geral._exigir_aberto(tarefa_inventario(tarefa))
    geral.exigir_liberado(tarefa_inventario(tarefa))
    _exigir_dono(tarefa, usuario)
    if tarefa.status == Tarefa.EM_CONTAGEM:
        return tarefa
    if tarefa.status != Tarefa.DISTRIBUIDO:
        raise ValueError(f"O local {tarefa.local} está '{tarefa.status}' - não dá para iniciar.")
    tarefa.status, tarefa.iniciado_em = Tarefa.EM_CONTAGEM, agora_br()
    db.session.commit()
    return tarefa


def finalizar(tarefa: Tarefa, usuario: str) -> Tarefa:
    geral._exigir_aberto(tarefa_inventario(tarefa))
    geral.exigir_liberado(tarefa_inventario(tarefa))
    _exigir_dono(tarefa, usuario)
    if tarefa.status != Tarefa.EM_CONTAGEM:
        raise ValueError(f"O local {tarefa.local} não está em contagem.")
    tarefa.status, tarefa.finalizado_em = Tarefa.CONTADO, agora_br()
    db.session.commit()
    reapurar_lidos_depois(tarefa_inventario(tarefa))
    fechar_ajustados(tarefa_inventario(tarefa))
    return tarefa


def minhas_tarefas(inv: Inventario, usuario: str) -> list[Tarefa]:
    abertas = Tarefa.query.filter(Tarefa.inventario_id == inv.id, Tarefa.status.in_(ABERTAS)).all()
    return sorted((t for t in abertas if _mesmo(t.conferente, usuario)), key=lambda t: _ordem(t.local))


def leituras_da_tarefa(tarefa: Tarefa) -> list[Leitura]:
    return (Leitura.query.join(LeituraTarefa, LeituraTarefa.leitura_id == Leitura.id)
            .filter(LeituraTarefa.tarefa_id == tarefa.id).order_by(Leitura.id.desc()).all())


# ── Leitura ────────────────────────────────────────────────────────────
def _nova_leitura(inv: Inventario, tarefa: Tarefa, codigo, lote, quantidade, usuario: str, acao=None,
                  outro_local=None) -> Leitura:
    """Como a leitura do modo por item, mas o local vem da tarefa e nao ha'
    regra de item: o operador nao sabe o que era esperado ali. Item ja'
    apurado tambem aceita (fica no historico de passagem, sem mudar o item)."""
    produto = geral.achar_produto(inv, codigo)
    if not produto:
        return _leitura_fora_api(inv, tarefa, codigo, lote, quantidade, usuario, acao)
    lote = geral._txt(lote)[:120] or None
    if geral.com_lote(produto.tipo_controle):
        if not lote:
            raise ValueError("Este item é controlado por lote - informe o lote.")
    else:
        lote = None
    qtde = geral._qtde(quantidade)
    item = next((i for i in Item.query.filter_by(inventario_id=inv.id, cod_produto=produto.cod_produto).all()
                 if (i.lote or "").upper() == (lote or "").upper()), None)
    if not item and qtde <= geral.TOLERANCIA:
        # Zero vale (procurou e nao achou), mas de item sem saldo e' so' ruido - como no modo por item.
        raise ValueError(f"{'Lote ' + lote if lote else 'Item'} sem saldo no sistema: não precisa registrar zero.")
    if not item:  # achado no fisico sem saldo no sistema: sobra
        item = Item(inventario_id=inv.id, cod_produto=produto.cod_produto, codigo_interno=produto.codigo_interno,
                    descricao=produto.descricao, unidade=produto.unidade, tipo_controle=produto.tipo_controle,
                    lote=lote, qtde_sistema=0, adicionado_manual=True, adicionado_por=usuario)
        db.session.add(item)
        db.session.flush()
    anteriores = (Leitura.query.join(LeituraTarefa, LeituraTarefa.leitura_id == Leitura.id)
                  .filter(LeituraTarefa.tarefa_id == tarefa.id, Leitura.item_id == item.id).all())
    # Ja' respondeu o aviso de outro local neste local: vale a mesma resposta.
    ja_respondido = next((l.outro_local.acao for l in anteriores if l.outro_local), None)
    geral.tratar_repetida(anteriores, acao, usuario, item, tarefa.local, qtde)
    # So' na 1a contagem do local: na recontagem somar com os outros locais e' o esperado.
    outros = _contado_em_outros(inv, item, tarefa.local) if tarefa.passada == 1 else []
    outro_local = outro_local or ja_respondido
    if outros and outro_local not in ("somar", "substituir"):
        raise geral.LeituraOutroLocal([{
            "codigo": item.codigo_interno, "lote": item.lote or "", "unidade": item.unidade or "",
            "local": tarefa.local, "nova": qtde,
            "outros": [{"local": loc, "quantidade": q, "lido_por": por, "lido_em": em.strftime("%d/%m %H:%M") if em else ""}
                       for _, loc, q, por, em in outros]}])
    leitura = Leitura(inventario_id=inv.id, item=item, rodada=2 if tarefa.passada == 1 else 3,
                      recontagem=item.recontagens or 0, local=tarefa.local, quantidade=qtde,
                      lido_por=usuario, lido_em=agora_br())
    db.session.add(leitura)
    if outros:
        db.session.flush()
        db.session.add(OutroLocal(leitura_id=leitura.id, acao=outro_local, decidido_por=usuario,
                                  locais=", ".join(sorted({o[1] for o in outros}, key=_ordem))[:500]))
        if outro_local == "substituir":
            for leitura_id, *_ in outros:
                db.session.add(Substituida(leitura_id=leitura_id, por_leitura_id=leitura.id))
    db.session.add(LeituraTarefa(leitura=leitura, tarefa=tarefa))
    return leitura


# ── Item fora da API do CPS ────────────────────────────────────────────
def produto_fora_api(codigo) -> dict | None:
    """Cadastro do GRV (bridge) de item que a API de inventario do CPS nao
    trouxe. Sem saldo no que vai pra tela (contagem cega). None: nem no GRV."""
    codigo = geral._txt(codigo).upper()
    if not codigo:
        return None
    try:
        try:
            estoque = erp.buscar_estoque_produtos_grv([codigo])
        except LookupError:  # bridge sem a consulta por codigo
            estoque = erp.buscar_estoque_grv()
    except Exception as exc:  # noqa: BLE001 - bridge fora nao derruba a tela
        raise ValueError(f"Item fora da lista do ERP e o GRV não respondeu ({exc}). Tente de novo.")
    cadastro = erp.cadastro_para(codigo, estoque)
    if not cadastro:
        return None
    agregado = estoque["por_codigo"][codigo]
    return {**cadastro, "saldo": float(agregado.get("qtde_total") or 0), "custo_medio": agregado.get("custo_medio")}


def _leitura_fora_api(inv: Inventario, tarefa: Tarefa, codigo, lote, quantidade, usuario: str, acao=None) -> ForaApi:
    grv = produto_fora_api(codigo)
    if not grv:
        raise ValueError("Item não encontrado nem na lista do ERP nem no GRV (código errado?).")
    lote = geral._txt(lote)[:120] or None
    if grv["controla_lote"] and not lote:
        raise ValueError("Este item é controlado por lote - informe o lote.")
    if grv["controla_lote"] is False:
        lote = None
    qtde = geral._qtde(quantidade)
    if qtde <= geral.TOLERANCIA and grv["saldo"] <= geral.TOLERANCIA:
        raise ValueError("Item sem saldo no sistema: não precisa registrar zero.")
    anteriores = [f for f in ForaApi.query.filter_by(tarefa_id=tarefa.id, codigo_interno=grv["codigo"]).all()
                  if (f.lote or "").upper() == (lote or "").upper()]
    item = SimpleNamespace(codigo_interno=grv["codigo"], lote=lote, unidade=grv["unidade"])
    geral.tratar_repetida(anteriores, acao, usuario, item, tarefa.local, qtde)
    leitura = ForaApi(inventario_id=inv.id, tarefa_id=tarefa.id, local=tarefa.local, codigo_interno=grv["codigo"],
                      descricao=grv["descricao"][:300], unidade=grv["unidade"][:20], lote=lote, quantidade=qtde,
                      saldo_grv=grv["saldo"], custo_medio=grv["custo_medio"], lido_por=usuario, lido_em=agora_br())
    db.session.add(leitura)
    return leitura


def migrar_fora_api(inv: Inventario, gravar: bool, entrando: set[str] = frozenset()) -> int:
    """Leituras a parte de itens que agora estao no inventario (API do CPS
    corrigida e relida): viram leitura normal do mesmo local/tarefa, com
    quem leu e quando. entrando: codigos que a releitura vai incluir (a
    previa conta as leituras deles antes de existirem). Quem chama faz o commit."""
    if not gravar:
        return sum(1 for f in ForaApi.query.filter_by(inventario_id=inv.id).all()
                   if f.tarefa and (f.codigo_interno.upper() in entrando or geral.achar_produto(inv, f.codigo_interno)))
    pares = [(f, geral.achar_produto(inv, f.codigo_interno))
             for f in ForaApi.query.filter_by(inventario_id=inv.id).order_by(ForaApi.id).all()]
    pares = [(f, p) for f, p in pares if p and f.tarefa]
    if not gravar:
        return len(pares)
    for f, produto in pares:
        lote = f.lote if geral.com_lote(produto.tipo_controle) else None
        item = next((i for i in Item.query.filter_by(inventario_id=inv.id, cod_produto=produto.cod_produto).all()
                     if (i.lote or "").upper() == (lote or "").upper()), None)
        if not item:  # achado no fisico sem saldo no sistema: sobra
            item = Item(inventario_id=inv.id, cod_produto=produto.cod_produto, codigo_interno=produto.codigo_interno,
                        descricao=produto.descricao, unidade=produto.unidade, tipo_controle=produto.tipo_controle,
                        lote=lote, qtde_sistema=0, adicionado_manual=True, adicionado_por=f.lido_por)
            db.session.add(item)
            db.session.flush()
        leitura = Leitura(inventario_id=inv.id, item=item, rodada=2 if f.tarefa.passada == 1 else 3,
                          recontagem=item.recontagens or 0, local=f.local, quantidade=f.quantidade,
                          lido_por=f.lido_por, lido_em=f.lido_em)
        db.session.add(leitura)
        db.session.add(LeituraTarefa(leitura=leitura, tarefa=f.tarefa))
        db.session.delete(f)
    return len(pares)


def fora_api_da_tarefa(tarefa: Tarefa) -> list[ForaApi]:
    return ForaApi.query.filter_by(tarefa_id=tarefa.id).order_by(ForaApi.id.desc()).all()


def excluir_leitura_fora(leitura: ForaApi, usuario: str, gestor: bool = False) -> None:
    """Mesmas regras da leitura normal: so' com o local em contagem."""
    tarefa = leitura.tarefa
    geral._exigir_aberto(tarefa_inventario(tarefa))
    if not gestor:
        geral.exigir_liberado(tarefa_inventario(tarefa))
    if not gestor and not _mesmo(leitura.lido_por, usuario):
        raise ValueError("Só quem fez a leitura pode excluí-la.")
    if tarefa.status != Tarefa.EM_CONTAGEM:
        raise ValueError(f"O local {tarefa.local} já foi finalizado - a leitura não pode mais ser excluída.")
    db.session.delete(leitura)
    db.session.commit()


def fora_api(inv: Inventario) -> tuple[list[dict], list[ForaApi]]:
    """(resumo por item, todas as leituras). O resumo soma, como a apuracao,
    so' a ultima passada contada de cada local."""
    leituras = ForaApi.query.filter_by(inventario_id=inv.id).order_by(ForaApi.codigo_interno, ForaApi.id).all()
    valem = {t.id for t in _ultimas_contadas(tarefas(inv)).values()}
    resumo: dict[tuple[str, str], dict] = {}
    for f in leituras:
        linha = resumo.setdefault((f.codigo_interno, f.lote or ""), {
            "codigo": f.codigo_interno, "descricao": f.descricao, "unidade": f.unidade, "lote": f.lote or "",
            "contado": 0.0, "em_aberto": 0.0, "locais": set(), "saldo_grv": f.saldo_grv, "custo_medio": f.custo_medio})
        if f.tarefa_id in valem:
            linha["contado"] += f.quantidade
            linha["locais"].add(f.local)
        elif f.tarefa and f.tarefa.status in ABERTAS:
            linha["em_aberto"] += f.quantidade
    return list(resumo.values()), leituras


def registrar(tarefa: Tarefa, codigo, lote, quantidade, usuario: str, lotes=None, acao=None,
              outro_local=None) -> list[Leitura]:
    """Uma leitura, ou varios lotes do mesmo item de uma vez (tudo ou nada)."""
    inv = tarefa_inventario(tarefa)
    _exigir_local(inv)
    geral.exigir_liberado(inv)
    _exigir_dono(tarefa, usuario)
    if tarefa.status != Tarefa.EM_CONTAGEM:
        raise ValueError(f"Inicie o local {tarefa.local} antes de contar." if tarefa.status == Tarefa.DISTRIBUIDO
                         else f"O local {tarefa.local} está '{tarefa.status}' - não aceita mais leitura.")
    pedidos_itens = so_itens([tarefa]).get(tarefa.id)
    if pedidos_itens:
        produto = geral.achar_produto(inv, codigo)
        if not produto or geral._txt(produto.codigo_interno).upper() not in pedidos_itens:
            raise ValueError(f"Nesta recontagem conte só: {', '.join(sorted(pedidos_itens))}.")
    if lotes:
        lotes = [l for l in lotes if isinstance(l, dict)]
        nomes = [geral._txt(l.get("lote")).upper() for l in lotes]
        repetido = next((n for n in nomes if n and nomes.count(n) > 1), None)
        if repetido:
            raise ValueError(f"O lote {repetido} foi informado mais de uma vez - some as quantidades numa linha só.")
        pedidos = [(l.get("lote"), l.get("quantidade")) for l in lotes]
    else:
        pedidos = [(lote, quantidade)]
    try:
        leituras = geral.ler_varios(pedidos, lambda lt, q: _nova_leitura(inv, tarefa, codigo, lt, q, usuario, acao, outro_local))
    except ValueError:
        db.session.rollback()
        raise
    db.session.commit()
    return leituras


def excluir_leitura(leitura: Leitura, usuario: str, gestor: bool = False) -> None:
    """So' enquanto o local esta' em contagem: finalizado, vira historico."""
    link = leitura.tarefa_link
    if not link:
        raise ValueError("Esta leitura não é de um local deste inventário.")
    tarefa = link.tarefa
    geral._exigir_aberto(tarefa_inventario(tarefa))
    if not gestor:
        geral.exigir_liberado(tarefa_inventario(tarefa))
    if not gestor and not _mesmo(leitura.lido_por, usuario):
        raise ValueError("Só quem fez a leitura pode excluí-la.")
    if tarefa.status != Tarefa.EM_CONTAGEM:
        raise ValueError(f"O local {tarefa.local} já foi finalizado - a leitura não pode mais ser excluída.")
    db.session.delete(leitura)
    db.session.commit()


# ── Apuracao ───────────────────────────────────────────────────────────
def _ultimas_contadas(lista: list[Tarefa], so: dict[int, set[str]] | None = None) -> dict[str, Tarefa]:
    """{local: tarefa} da ultima passada contada do local INTEIRO - a que vale
    (menos os itens recontados depois dela, ver _vigencia)."""
    so = so_itens(lista) if so is None else so
    ultima: dict[str, Tarefa] = {}
    for t in lista:
        if t.status == Tarefa.CONTADO and t.id not in so and (t.local not in ultima or t.passada > ultima[t.local].passada):
            ultima[t.local] = t
    return ultima


def _vigencia(lista: list[Tarefa]) -> tuple[dict[int, tuple], dict[int, set[str]]]:
    """({tarefa_id: (so_codigos ou None, menos_codigos)}, so_itens): a ultima
    passada inteira do local vale, menos os itens recontados depois dela; para
    esses vale a ultima recontagem de item contada."""
    so = so_itens(lista)
    base = _ultimas_contadas(lista, so)
    valem: dict[int, tuple] = {t.id: (None, set()) for t in base.values()}
    dono: dict[tuple[str, str], int] = {}
    for t in sorted(lista, key=lambda x: x.passada):
        if t.status == Tarefa.CONTADO and t.id in so and t.local in base and t.passada > base[t.local].passada:
            for c in so[t.id]:
                dono[(t.local, c)] = t.id
    for (local, c), tarefa_id in dono.items():
        valem[base[local].id][1].add(c)
        valem.setdefault(tarefa_id, (set(), set()))[0].add(c)
    return valem, so


def _codigos(inv: Inventario) -> dict[int, str]:
    return {i: geral._txt(c).upper() for i, c in db.session.query(Item.id, Item.codigo_interno).filter(Item.inventario_id == inv.id)}


def _leituras_que_valem(inv: Inventario, lista: list[Tarefa], com_regra: bool = True) -> dict[int, list[tuple]]:
    """{tarefa_id: [(item_id, quantidade, lido_por)]} so' do que vale (ver
    _vigencia) e, com_regra, sem os locais que saem da soma (ver regra_locais)."""
    valem, _ = _vigencia(lista)
    por_tarefa = _leituras_por_tarefa(list(valem), sem_substituidas=True)
    if any(so is not None or menos for so, menos in valem.values()):
        codigo_de = _codigos(inv)

        def vale(regra, item_id):
            c = codigo_de.get(item_id, "")
            return (regra[0] is None or c in regra[0]) and c not in regra[1]
        por_tarefa = {tid: [l for l in linhas if vale(valem[tid], l[0])] for tid, linhas in por_tarefa.items()}
    if not com_regra:
        return por_tarefa
    local_de = {t.id: t.local for t in lista}
    regra = _regra_locais(inv, por_tarefa, local_de)
    if not regra:
        return por_tarefa
    return {tid: [l for l in linhas if local_de[tid] not in regra.get(l[0], {}).get("sai", ())]
            for tid, linhas in por_tarefa.items()}


# ── Locais que substituem outros (pedido 18/12/2026) ─────────────────────
# Barras: a 1a contagem foi em CH-BR-*, o auditor pediu recontar tudo e a
# recontagem foi nos enderecos BR-* - o mesmo material com outro nome.
PREFIXO_BARRA, PREFIXO_BARRA_CHAPARIA = "BR-", "CH-BR-"
# Local de ajuste so' pode ser criado fora do GRV, e chaparia/barra nao e' ajuste.
PREFIXOS_NAO_AJUSTE = ("CH-", "BR-")


def locais_ajuste(inv: Inventario) -> set[str]:
    return {l for (l,) in db.session.query(LocalAjuste.local).filter(LocalAjuste.inventario_id == inv.id)}


def _regra_locais(inv: Inventario, por_tarefa: dict[int, list[tuple]], local_de: dict[int, str]) -> dict[int, dict]:
    """{item_id: {motivo, vale, sai}} dos itens em que um local substitui os
    outros. Ajuste: lido em local de ajuste, vale so' o ajuste (o valor certo;
    dois ajustes somam). Barra: lida em algum BR-*, o CH-BR-* sai da soma -
    sem BR-* nenhum, o CH-BR-* continua valendo. Calculado, nada se apaga."""
    ajustes = locais_ajuste(inv)
    locais: dict[int, set[str]] = {}
    for tarefa_id, linhas in por_tarefa.items():
        for item_id, *_ in linhas:
            locais.setdefault(item_id, set()).add(local_de[tarefa_id])
    regra = {}
    for item_id, ls in locais.items():
        if ls & ajustes:
            regra[item_id] = {"motivo": "ajuste", "vale": ls & ajustes, "sai": ls - ajustes}
        elif any(l.startswith(PREFIXO_BARRA) for l in ls):
            sai = {l for l in ls if l.startswith(PREFIXO_BARRA_CHAPARIA)}
            if sai:
                regra[item_id] = {"motivo": "barra", "vale": ls - sai, "sai": sai}
    return regra


def regra_locais(inv: Inventario) -> dict[int, dict]:
    lista = tarefas(inv)
    return _regra_locais(inv, _leituras_que_valem(inv, lista, com_regra=False), {t.id: t.local for t in lista})


def locais_para_ajuste(inv: Inventario) -> list[dict]:
    """Locais contados fora do GRV (menos CH-* e BR-*), com o que cada um
    leu, para a gestao marcar quais foram criados so' para ajustar."""
    lista = [t for t in tarefas(inv) if t.status != Tarefa.CANCELADO]
    grv, marcados = set(locais_do_grv(inv)), locais_ajuste(inv)
    candidatos = {t.local for t in lista if t.local not in grv and not t.local.startswith(PREFIXOS_NAO_AJUSTE)} | marcados
    local_de = {t.id: t.local for t in lista}
    lidos: dict[str, dict[int, float]] = {}
    for tarefa_id, linhas in _leituras_que_valem(inv, lista, com_regra=False).items():
        if local_de.get(tarefa_id) in candidatos:
            por_item = lidos.setdefault(local_de[tarefa_id], {})
            for item_id, qtde, _ in linhas:
                por_item[item_id] = por_item.get(item_id, 0.0) + (qtde or 0)
    ids = {i for por_item in lidos.values() for i in por_item}
    itens = {i.id: i for i in Item.query.filter(Item.id.in_(list(ids) or [0]))}
    resultado = []
    for local in sorted(candidatos, key=_ordem):
        do_local = [t for t in lista if t.local == local]
        resultado.append({
            "local": local, "ajuste": local in marcados,
            "conferentes": sorted({t.conferente for t in do_local}),
            "aberto": any(t.status in ABERTAS for t in do_local),
            "itens": sorted(({"codigo": itens[i].codigo_interno, "descricao": itens[i].descricao, "lote": itens[i].lote,
                              "unidade": itens[i].unidade, "quantidade": round(q, 6), "sistema": itens[i].qtde_sistema}
                             for i, q in lidos.get(local, {}).items()), key=lambda x: (x["codigo"] or "", x["lote"] or "")),
        })
    return resultado


def marcar_ajuste(inv: Inventario, local, ajuste: bool, usuario: str) -> int:
    """Marca/desmarca o local como de ajuste e reapura os itens dele.
    Devolve quantos itens mudaram."""
    geral._exigir_aberto(inv)
    local = _local(local)
    candidatos = {l["local"] for l in locais_para_ajuste(inv)}
    if local not in candidatos:
        raise ValueError(f"O local {local} não pode ser de ajuste: só local contado fora do GRV (menos CH-* e BR-*).")
    marca = LocalAjuste.query.filter_by(inventario_id=inv.id, local=local).first()
    antes = {i for i, r in regra_locais(inv).items() if r["motivo"] == "ajuste" and local in r["vale"]}
    if ajuste and not marca:
        db.session.add(LocalAjuste(inventario_id=inv.id, local=local, marcado_por=usuario[:100], marcado_em=agora_br()))
    elif not ajuste and marca:
        db.session.delete(marca)
    db.session.flush()
    n = fechar_ajustados(inv, commit=False)
    if not ajuste:
        n += _reabrir_sem_ajuste(inv, antes)
    db.session.commit()
    return n


def fechar_ajustados(inv: Inventario, commit: bool = True) -> int:
    """Item com ajuste fecha direto, sem 3a: = sistema -> Confere; senao
    Divergencia com o ajuste. Vale tambem para o que ja' estava fechado com a
    soma antiga."""
    if not locais_ajuste(inv):
        return 0
    ids = [i for i, r in regra_locais(inv).items() if r["motivo"] == "ajuste"]
    if not ids:
        return 0
    total, agora, n = vigentes(inv), agora_br(), 0
    for k in range(0, len(ids), 500):
        for item in Item.query.filter(Item.id.in_(ids[k:k + 500]), *geral.filtro_escopo(inv)):
            v = total.get(item.id, {"qtde": 0.0, "por": set()})
            nova = round(v["qtde"], 6)
            if geral._igual(nova, item.qtde_sistema):
                status, final = Item.STATUS_CONFERE, item.qtde_sistema
            else:
                status, final = Item.STATUS_DIVERGENCIA, nova
            if item.status == status and geral._igual(item.qtde_final, final):
                continue
            por = ", ".join(sorted(v["por"]))[:100] or None
            if item.contagem2 is None:
                item.contagem2, item.contagem2_por, item.contagem2_em = nova, por, agora
            else:
                item.contagem3, item.contagem3_por, item.contagem3_em = nova, por, agora
            item.status, item.qtde_final = status, final
            n += 1
    if n and commit:
        db.session.commit()
    return n


def _reabrir_sem_ajuste(inv: Inventario, ids: set[int]) -> int:
    """Local desmarcado: o item que fechou pelo ajuste e nao tem mais ajuste
    volta para a soma dos locais - bateu, Confere; senao Aguardando 3a."""
    if not ids:
        return 0
    ainda = {i for i, r in regra_locais(inv).items() if r["motivo"] == "ajuste"}
    total, n = vigentes(inv), 0
    for item in Item.query.filter(Item.id.in_([i for i in ids if i not in ainda] or [0])):
        nova = round(total.get(item.id, {}).get("qtde", 0.0), 6)
        if geral._igual(nova, item.qtde_sistema):
            item.status, item.qtde_final = Item.STATUS_CONFERE, item.qtde_sistema
        else:
            item.status, item.qtde_final = Item.STATUS_AGUARDA_3A, None
        n += 1
    return n


def _leituras_por_tarefa(ids: list[int], sem_substituidas: bool = False) -> dict[int, list[tuple]]:
    """{tarefa_id: [(item_id, quantidade, lido_por)]}. sem_substituidas: sem
    as que outra leitura substituiu (ver LeituraSubstituida) - para a soma."""
    resultado: dict[int, list[tuple]] = {}
    if not ids:
        return resultado
    for i in range(0, len(ids), 500):
        rows = (db.session.query(LeituraTarefa.tarefa_id, Leitura.item_id, Leitura.quantidade, Leitura.lido_por)
                .join(Leitura, Leitura.id == LeituraTarefa.leitura_id)
                .filter(LeituraTarefa.tarefa_id.in_(ids[i:i + 500])))
        if sem_substituidas:
            rows = rows.filter(~Leitura.id.in_(db.session.query(Substituida.leitura_id)))
        for tarefa_id, item_id, qtde, por in rows:
            resultado.setdefault(tarefa_id, []).append((item_id, qtde, por))
    return resultado


def _contado_em_outros(inv: Inventario, item: Item, local: str) -> list[tuple]:
    """[(leitura_id, local, quantidade, lido_por, lido_em)] do item que valem
    hoje em OUTROS locais ja' finalizados (ver _vigencia), sem as substituidas."""
    if not item.id:
        return []
    lista = tarefas(inv)
    valem, _ = _vigencia(lista)
    codigo = geral._txt(item.codigo_interno).upper()
    local_de = {t.id: t.local for t in lista}
    ids = [tid for tid, (so, menos) in valem.items()
           if local_de[tid] != local and (so is None or codigo in so) and codigo not in menos]
    if not ids:
        return []
    rows = (db.session.query(Leitura.id, LeituraTarefa.tarefa_id, Leitura.quantidade, Leitura.lido_por, Leitura.lido_em)
            .join(LeituraTarefa, LeituraTarefa.leitura_id == Leitura.id)
            .filter(LeituraTarefa.tarefa_id.in_(ids), Leitura.item_id == item.id,
                    ~Leitura.id.in_(db.session.query(Substituida.leitura_id)))
            .order_by(Leitura.id))
    return [(lid, local_de[tid], q, por, em) for lid, tid, q, por, em in rows]


def vigentes(inv: Inventario) -> dict[int, dict]:
    """{item_id: {qtde, por}} somando, em cada local, o que vale (ver _vigencia)."""
    total: dict[int, dict] = {}
    for linhas in _leituras_que_valem(inv, tarefas(inv)).values():
        for item_id, qtde, por in linhas:
            atual = total.setdefault(item_id, {"qtde": 0.0, "por": set()})
            atual["qtde"] += qtde or 0
            atual["por"].add(por)
    return total


def _abertas(inv: Inventario, primeira: bool) -> list[Tarefa]:
    return [t for t in tarefas(inv) if t.status in ABERTAS and (t.passada == 1) == primeira]


def _depois(inv: Inventario, usuario: str, rodada: int) -> None:
    if geral.eh_preparacao(inv):
        geral.registrar_evento(inv, Evento.RODADA, usuario, rodada=rodada)
        geral._conferir_movimento(inv, usuario)


def sem_contagem_1a(inv: Inventario) -> list[dict]:
    """Itens com saldo em endereco do GRV que ninguem contou: encerrar daria o
    que estava la' como nao encontrado sem ninguem ter ido ver."""
    contados = _ultimas_contadas(tarefas(inv))
    faltam: dict[str, list[str]] = {}
    for local, codigos in esperados_por_local(inv).items():
        if local not in contados:
            for c in codigos:
                faltam.setdefault(c, []).append(local)
    if not faltam:
        return []
    itens = Item.query.filter(Item.inventario_id == inv.id, Item.status == Item.STATUS_PENDENTE, *geral.filtro_escopo(inv)).all()
    return geral.ordem_por_endereco([
        {"codigo": i.codigo_interno, "lote": i.lote or "", "descricao": i.descricao or "",
         "enderecos": sorted(faltam[geral._txt(i.codigo_interno).upper()], key=_ordem)}
        for i in itens if geral._txt(i.codigo_interno).upper() in faltam])


def encerrar_primeira(inv: Inventario, usuario: str, sem_enderecos: bool = False) -> dict:
    """Apura os itens pendentes com a soma dos locais contados. Local nao
    contado nao entra: o que estava nele conta como nao encontrado.
    sem_enderecos: encerra mesmo com endereco do GRV sem contagem (decisao
    da gestao 18/12/2026) - o item de la' vai com 0 para a recontagem."""
    _exigir_local(inv)
    abertas = _abertas(inv, primeira=True)
    if abertas:
        nomes = ", ".join(sorted({t.local for t in abertas}, key=_ordem)[:10])
        raise ValueError(f"{len(abertas)} local(is) da primeira contagem ainda não foram finalizados ({nomes}"
                         f"{'…' if len(abertas) > 10 else ''}). Peça para finalizar ou cancele antes de encerrar.")
    if not any(t.status == Tarefa.CONTADO for t in tarefas(inv)):
        raise ValueError("Nenhum local foi contado ainda.")
    faltam = [] if sem_enderecos else sem_contagem_1a(inv)
    if faltam:
        locais = sorted({l for f in faltam for l in f["enderecos"]}, key=_ordem)
        raise ValueError(f"{len(locais)} endereço(s) do GRV com saldo ainda não foram contados ({', '.join(locais[:10])}"
                         f"{'…' if len(locais) > 10 else ''}). Distribua e conte antes de encerrar.")
    locais_item = _locais_do_item(inv)
    itens = Item.query.filter(Item.inventario_id == inv.id, Item.status == Item.STATUS_PENDENTE, *geral.filtro_escopo(inv)).all()
    apurados = _apurar_primeira(inv, itens, locais_item)
    if not apurados:
        raise ValueError("Não há item pendente da primeira contagem para encerrar.")
    db.session.commit()
    _depois(inv, usuario, 2)
    return apurados


def _apurar_primeira(inv: Inventario, itens: list[Item], locais_item: dict[int, set[str]]) -> dict[str, int]:
    total, agora, apurados = vigentes(inv), agora_br(), {}
    for item in itens:
        v = total.get(item.id, {"qtde": 0.0, "por": set()})
        item.contagem2 = round(v["qtde"], 6)
        item.contagem2_por, item.contagem2_em = ", ".join(sorted(v["por"]))[:100] or None, agora
        if geral._igual(item.contagem2, item.qtde_sistema):
            item.status, item.qtde_final = Item.STATUS_CONFERE, item.qtde_sistema
        elif geral.eh_chaparia(locais_item.get(item.id)):
            # Chaparia (todos os locais com "CH"): divergencia confirmada na
            # 1a contagem, sem recontagem - aprovado pelo auditor (16/12/2026).
            geral.fechar_chaparia(item, locais_item[item.id], agora)
        else:
            item.status = Item.STATUS_AGUARDA_3A
        apurados[item.status] = apurados.get(item.status, 0) + 1
    return apurados


def itens_prontos(inv: Inventario) -> tuple[list[Item], dict[int, set[str]]]:
    """Pendentes com TODOS os locais (onde foi lido e endereco do GRV) ja'
    contados: o total deles nao muda mais com o resto da 1a. Item sem local
    nenhum espera o encerramento da 1a."""
    lista = tarefas(inv)
    # Local com contagem aberta (inclusive recontagem) ainda pode mudar o total.
    abertos = {t.local for t in lista if t.status in ABERTAS}
    contados = {l for l in _ultimas_contadas(lista) if l not in abertos}
    locais_item = _locais_do_item(inv)
    itens = [i for i in Item.query.filter(Item.inventario_id == inv.id, Item.status == Item.STATUS_PENDENTE,
                                          *geral.filtro_escopo(inv))
             if locais_item.get(i.id) and locais_item[i.id] <= contados]
    return itens, locais_item


def liberar_segunda(inv: Inventario, usuario: str) -> dict[str, int]:
    """Libera a 2a contagem antes de encerrar a 1a (pedido 17/12/2026): apura
    so' os itens_prontos, como o encerramento faria. O resto segue na 1a."""
    _exigir_local(inv)
    itens, locais_item = itens_prontos(inv)
    if not itens:
        raise ValueError("Nenhum item com todos os locais contados ainda.")
    apurados = _apurar_primeira(inv, itens, locais_item)
    db.session.commit()
    return apurados


def _locais_do_item(inv: Inventario) -> dict[int, set[str]]:
    """{item_id: locais onde foi lido (qualquer passada) ou esperado pelo GRV}."""
    lidos: dict[int, set[str]] = {}
    for item_id, local in (db.session.query(Leitura.item_id, Tarefa.local)
                           .join(LeituraTarefa, LeituraTarefa.leitura_id == Leitura.id)
                           .join(Tarefa, Tarefa.id == LeituraTarefa.tarefa_id)
                           .filter(Tarefa.inventario_id == inv.id).distinct()):
        lidos.setdefault(item_id, set()).add(local)
    por_codigo: dict[str, set[str]] = {}
    for local, codigos in esperados_por_local(inv).items():
        for c in codigos:
            por_codigo.setdefault(c, set()).add(local)
    itens = db.session.query(Item.id, Item.codigo_interno).filter(Item.inventario_id == inv.id)
    return {i: lidos.get(i, set()) | por_codigo.get(geral._txt(c).upper(), set()) for i, c in itens}


def previa_recontagem(inv: Inventario) -> dict:
    """Antes de encerrar: itens a apurar e quantos nao tiveram nenhum local
    recontado depois da ultima apuracao (vao confirmar o que ja' foi contado)."""
    itens = Item.query.filter(Item.inventario_id == inv.id, Item.status.in_(NAO_APURADOS), *geral.filtro_escopo(inv)).all()
    locais = _locais_do_item(inv)
    lista = tarefas(inv)
    recontagens, so = [t for t in lista if t.status == Tarefa.CONTADO and t.passada > 1], so_itens(lista)
    sem = 0
    for item in itens:
        desde = item.contagem3_em if item.status == Item.STATUS_SEM_CORRESPONDENCIA else item.contagem2_em
        codigo = geral._txt(item.codigo_interno).upper()
        if not any(t.local in locais.get(item.id, ()) and (not desde or t.finalizado_em > desde)
                   and (t.id not in so or codigo in so[t.id]) for t in recontagens):
            sem += 1
    return {"itens": len(itens), "sem_recontagem": sem, "locais_em_recontagem": len(_abertas(inv, primeira=False))}


def encerrar_recontagem(inv: Inventario, usuario: str) -> dict:
    _exigir_local(inv)
    abertas = _abertas(inv, primeira=False)
    if abertas:
        nomes = ", ".join(sorted({t.local for t in abertas}, key=_ordem)[:10])
        raise ValueError(f"{len(abertas)} local(is) ainda em recontagem ({nomes}). Peça para finalizar ou cancele antes de encerrar.")
    itens = Item.query.filter(Item.inventario_id == inv.id, Item.status.in_(NAO_APURADOS), *geral.filtro_escopo(inv)).all()
    if not itens:
        raise ValueError("Não há item aguardando recontagem.")
    total, agora, apurados = vigentes(inv), agora_br(), {}
    for item in itens:
        anterior = item.contagem3 if item.status == Item.STATUS_SEM_CORRESPONDENCIA else item.contagem2
        v = total.get(item.id, {"qtde": 0.0, "por": set()})
        item.contagem3 = round(v["qtde"], 6)
        item.contagem3_por, item.contagem3_em = ", ".join(sorted(v["por"]))[:100] or None, agora
        if geral._igual(item.contagem3, item.qtde_sistema):
            item.status, item.qtde_final = Item.STATUS_CONFERE, item.qtde_sistema
        elif geral._igual(item.contagem3, anterior):
            item.status, item.qtde_final = Item.STATUS_DIVERGENCIA, item.contagem3
        else:
            item.status, item.qtde_final = Item.STATUS_SEM_CORRESPONDENCIA, None
        apurados[item.status] = apurados.get(item.status, 0) + 1
    db.session.commit()
    _depois(inv, usuario, 3)
    return apurados


def plano_recontagem(inv: Inventario) -> tuple[dict[str, set[str]], list[dict]]:
    """({local: codigos}, sem_local) dos itens a recontar que ainda nao tem
    recontagem depois da ultima apuracao. O local e' onde o item foi contado
    (leitura que vale, inclusive com 0), nao o endereco do cadastro (pedido
    17/12/2026); item que ninguem leu vai pro endereco do GRV, e sem nenhum
    dos dois fica para a gestao decidir. Local de chaparia (CH) nao reconta."""
    itens = Item.query.filter(Item.inventario_id == inv.id, Item.status.in_(NAO_APURADOS), *geral.filtro_escopo(inv)).all()
    if not itens:
        return {}, []
    lista = tarefas(inv)
    local_de = {t.id: t.local for t in lista}
    lidos: dict[int, set[str]] = {}
    for tarefa_id, linhas in _leituras_que_valem(inv, lista).items():
        for item_id, _, _ in linhas:
            lidos.setdefault(item_id, set()).add(local_de[tarefa_id])
    no_grv: dict[str, set[str]] = {}
    for local, codigos in esperados_por_local(inv).items():
        for c in codigos:
            no_grv.setdefault(c, set()).add(local)
    so = so_itens(lista)
    recontagens = [t for t in lista if t.passada > 1 and t.status != Tarefa.CANCELADO]
    sem_ch = lambda locais: {l for l in locais if not l.startswith(geral.PREFIXO_CHAPARIA)}  # noqa: E731
    plano: dict[str, set[str]] = {}
    sem_local: dict[str, dict] = {}
    for item in itens:
        codigo = geral._txt(item.codigo_interno).upper()
        locais = sem_ch(lidos.get(item.id, ())) or sem_ch(no_grv.get(codigo, ()))
        if not locais:
            sem_local.setdefault(codigo, {"codigo": item.codigo_interno, "descricao": item.descricao or ""})
            continue
        desde = item.contagem3_em if item.status == Item.STATUS_SEM_CORRESPONDENCIA else item.contagem2_em
        for local in locais:
            if not any(t.local == local and (not desde or t.criado_em >= desde) and (t.id not in so or codigo in so[t.id])
                       for t in recontagens):
                plano.setdefault(local, set()).add(codigo)
    return plano, sorted(sem_local.values(), key=lambda x: x["codigo"] or "")


def distribuir_recontagem(inv: Inventario, equipe, usuario: str) -> dict:
    """Cria a recontagem de item de cada local do plano_recontagem e divide
    entre a equipe, sempre para quem nao contou o local (o de menos locais
    primeiro). Local sem ninguem da equipe que possa recontar fica de fora."""
    _exigir_local(inv)
    nomes, vistos = [], set()
    for n in equipe or []:
        n = geral._txt(n)[:80]
        if n and n.upper() not in vistos:
            vistos.add(n.upper())
            nomes.append(n)
    if not nomes:
        raise ValueError("Marque quem vai recontar.")
    plano, sem_local = plano_recontagem(inv)
    lista = tarefas(inv)
    grupos = _por_local([t for t in lista if t.status != Tarefa.CANCELADO])
    carga = {n: 0 for n in nomes}
    sem_conferente, ocupados, agora = [], [], agora_br()
    for local in sorted(plano, key=_ordem):
        do_local = grupos.get(local, [])
        if any(t.status in ABERTAS for t in do_local):
            ocupados.append(local)
            continue
        aptos = [n for n in nomes if not any(_mesmo(t.conferente, n) for t in do_local) and not ja_leu(lista, local, n)]
        if not aptos:
            sem_conferente.append(local)
            continue
        quem = min(aptos, key=lambda n: (carga[n], nomes.index(n)))
        carga[quem] += 1
        tarefa = Tarefa(inventario_id=inv.id, local=local, passada=max([t.passada for t in do_local] or [1]) + 1,
                        conferente=quem, status=Tarefa.DISTRIBUIDO, criado_por=usuario, criado_em=agora)
        db.session.add(tarefa)
        db.session.flush()
        for c in sorted(plano[local]):
            db.session.add(TarefaItem(tarefa_id=tarefa.id, codigo=c[:60]))
    db.session.commit()
    return {"locais": sum(carga.values()), "por_conferente": {n: q for n, q in carga.items() if q},
            "sem_conferente": sem_conferente, "ocupados": ocupados, "sem_local": sem_local}


# ── Painel da gestao ───────────────────────────────────────────────────
def _tarefa_dict(t: Tarefa, n_leituras: int, so: dict[int, set[str]] | None = None) -> dict:
    fmt = lambda d: d.strftime("%d/%m/%Y %H:%M") if d else None  # noqa: E731
    return {"id": t.id, "local": t.local, "passada": t.passada, "conferente": t.conferente, "status": t.status,
            "criado_em": fmt(t.criado_em), "iniciado_em": fmt(t.iniciado_em), "finalizado_em": fmt(t.finalizado_em),
            "leituras": n_leituras, "itens": sorted((so or {}).get(t.id, ())) or None}


def painel(inv: Inventario) -> dict:
    """Um resumo por local: contagens, esperados (GRV), encontrados na
    passada que vale, sobras (achado e nao esperado) e faltas (esperado e
    nao achado)."""
    lista = tarefas(inv)
    grupos, so = _por_local(lista), so_itens(lista)
    ultima = _ultimas_contadas(lista, so)
    por_tarefa = _leituras_por_tarefa([t.id for t in lista])
    codigo_de = dict(db.session.query(Item.id, Item.codigo_interno).filter(Item.inventario_id == inv.id))
    esperados = esperados_por_local(inv)
    valem: dict[str, list[tuple]] = {}
    local_de = {t.id: t.local for t in lista}
    for tarefa_id, linhas in _leituras_que_valem(inv, lista).items():
        valem.setdefault(local_de[tarefa_id], []).extend(linhas)
    locais = []
    for local in sorted(grupos, key=_ordem):
        esp = esperados.get(local, set())
        vale = ultima.get(local)
        achados = {geral._txt(codigo_de.get(i)).upper() for i, _, _ in valem.get(local, [])} if vale else set()
        locais.append({
            "local": local, "esperados": len(esp), "encontrados": len(achados) if vale else None,
            "sobras": len(achados - esp) if vale else None, "faltas": len(esp - achados) if vale else None,
            "contado": bool(vale), "em_aberto": any(t.status in ABERTAS for t in grupos[local]),
            "conferentes": sorted({t.conferente for t in grupos[local] if t.status != Tarefa.CANCELADO}),
            "tarefas": [_tarefa_dict(t, len(por_tarefa.get(t.id, [])), so) for t in grupos[local]],
        })
    ativos = [t for t in lista if t.status != Tarefa.CANCELADO]
    sem_contagem = [l for l in locais_do_grv(inv) if l in esperados and l not in grupos]
    return {
        "locais": locais,
        "totais": {"locais": len(grupos), "contados": len(ultima),
                   "em_contagem": sum(1 for t in ativos if t.status == Tarefa.EM_CONTAGEM),
                   "distribuidos": sum(1 for t in ativos if t.status == Tarefa.DISTRIBUIDO),
                   "grv_sem_distribuicao": len(sem_contagem)},
        "grv_sem_distribuicao": sem_contagem[:500],
        "recontagem": previa_recontagem(inv),
    }


def lidos_depois(inv: Inventario, itens: dict[int, Item]) -> dict[int, dict]:
    """{item_id: {qtde, por, locais}} do que vale e veio de local finalizado
    DEPOIS da ultima apuracao do item (contagem3_em, senao contagem2_em)."""
    lista = tarefas(inv)
    fim = {t.id: (t.local, t.finalizado_em) for t in lista}
    valem, _ = _vigencia(lista)
    codigo_de = _codigos(inv)
    ids = list(valem)
    resultado: dict[int, dict] = {}
    for k in range(0, len(ids), 500):
        rows = (db.session.query(LeituraTarefa.tarefa_id, Leitura.item_id, Leitura.quantidade, Leitura.lido_por,
                                 OutroLocal.acao, Leitura.id)
                .join(Leitura, Leitura.id == LeituraTarefa.leitura_id)
                .outerjoin(OutroLocal, OutroLocal.leitura_id == Leitura.id)
                .filter(LeituraTarefa.tarefa_id.in_(ids[k:k + 500]),
                        ~Leitura.id.in_(db.session.query(Substituida.leitura_id))))
        for tarefa_id, item_id, qtde, por, acao, leitura_id in rows:
            item = itens.get(item_id)
            apurado = item and (item.contagem3_em or item.contagem2_em)
            local, finalizado = fim[tarefa_id]
            if not apurado or not finalizado or finalizado <= apurado:
                continue
            so, menos = valem[tarefa_id]
            c = codigo_de.get(item_id, "")
            if (so is not None and c not in so) or c in menos:
                continue
            atual = resultado.setdefault(item_id, {"qtde": 0.0, "por": set(), "locais": set(), "somar": False, "leituras": []})
            atual["leituras"].append(leitura_id)
            atual["somar"] = atual["somar"] or acao == "somar"
            atual["qtde"] += qtde or 0
            atual["por"].add(por)
            atual["locais"].add(local)
    return resultado


def reapurar_lidos_depois(inv: Inventario) -> int:
    """Linha ja' fechada e contada de novo depois: vale a ULTIMA contagem, so'
    o que foi lido depois do fechamento - nao soma com a anterior, porque o
    caso real era o mesmo lugar com dois nomes (ver Reapuracao). Se o
    operador respondeu "Somar" no aviso de outro local, soma. A nova vai na
    3a e reapura: = sistema -> Confere; senao Divergencia com ela."""
    fechados = {i.id: i for i in Item.query.filter(Item.inventario_id == inv.id,
                                                  Item.status.in_((Item.STATUS_CONFERE, Item.STATUS_DIVERGENCIA)),
                                                  *geral.filtro_escopo(inv))}
    if not fechados:
        return 0
    agora, n, total = agora_br(), 0, None
    # Item com ajuste: vale o ajuste, nao a ultima contagem (ver fechar_ajustados).
    ajustados = {i for i, r in regra_locais(inv).items() if r["motivo"] == "ajuste"}
    for item_id, v in lidos_depois(inv, fechados).items():
        if item_id in ajustados:
            continue
        item, nova = fechados[item_id], round(v["qtde"], 6)
        if v["somar"]:
            # O operador disse que era material a mais: soma com o que ja' valia.
            total = vigentes(inv) if total is None else total
            nova = round(total.get(item_id, {}).get("qtde", 0.0), 6)
        anterior = item.contagem3 if item.contagem3 is not None else item.contagem2
        if not v["somar"]:
            # Vale so' a nova: as leituras dos outros locais saem da soma (como
            # o "Substituir"), senao a tela e o Excel somavam as duas.
            _substituir_antigas(item_id, v["locais"], v["leituras"][0])
        if geral._igual(nova, anterior) and v["somar"]:
            continue
        item.contagem3 = nova
        item.contagem3_por, item.contagem3_em = ", ".join(sorted(v["por"]))[:100] or None, agora
        if geral._igual(nova, item.qtde_sistema):
            item.status, item.qtde_final = Item.STATUS_CONFERE, item.qtde_sistema
        else:
            item.status, item.qtde_final = Item.STATUS_DIVERGENCIA, nova
        db.session.add(Reapuracao(inventario_id=inv.id, item_id=item_id, anterior=anterior, nova=nova,
                                  locais=", ".join(sorted(v["locais"], key=_ordem))[:500], feito_em=agora))
        n += 1
    n += _substituir_reapuradas(inv)
    if n:
        db.session.commit()
    return n


def _substituir_antigas(item_id: int, manter: set[str], por_leitura_id: int) -> int:
    """Tira da soma as leituras do item em locais fora de `manter` (contagem
    finalizada, ainda nao substituidas). Nao apaga: ver LeituraSubstituida."""
    antigas = (db.session.query(Leitura.id).join(LeituraTarefa, LeituraTarefa.leitura_id == Leitura.id)
               .join(Tarefa, Tarefa.id == LeituraTarefa.tarefa_id)
               .filter(Leitura.item_id == item_id, Tarefa.status == Tarefa.CONTADO, Tarefa.local.notin_(list(manter)),
                       ~Leitura.id.in_(db.session.query(Substituida.leitura_id))).all())
    for (leitura_id,) in antigas:
        db.session.add(Substituida(leitura_id=leitura_id, por_leitura_id=por_leitura_id))
    return len(antigas)


def _substituir_reapuradas(inv: Inventario) -> int:
    """Reapuradas antes de 17/12/2026 (fim do dia) ficaram com a leitura
    antiga na soma: a tela mostrava o dobro. Acerta tirando as dos locais que
    nao sao os da ultima reapuracao - menos quando o operador escolheu Somar."""
    n = 0
    for item_id, r in reapuracoes(inv).items():
        locais = {l for l in (r.locais or "").split(", ") if l}
        novas = (db.session.query(Leitura.id, OutroLocal.acao).join(LeituraTarefa, LeituraTarefa.leitura_id == Leitura.id)
                 .join(Tarefa, Tarefa.id == LeituraTarefa.tarefa_id)
                 .outerjoin(OutroLocal, OutroLocal.leitura_id == Leitura.id)
                 .filter(Leitura.item_id == item_id, Tarefa.status == Tarefa.CONTADO, Tarefa.local.in_(list(locais)))
                 .order_by(Leitura.id).all())
        if not novas or any(acao == "somar" for _, acao in novas):
            continue
        n += _substituir_antigas(item_id, locais, novas[0][0])
    return n


def reapuracoes(inv: Inventario) -> dict[int, Reapuracao]:
    """{item_id: a ultima reapuracao}."""
    return {r.item_id: r for r in Reapuracao.query.filter_by(inventario_id=inv.id).order_by(Reapuracao.id)}


def locais_contados(inv: Inventario) -> dict[int, dict[str, float]]:
    """{item_id: {local: quantidade}} pela ultima contagem finalizada de
    cada local (a mesma que soma o "Contado"), com as recontagens de item."""
    lista = tarefas(inv)
    local_da_tarefa = {t.id: t.local for t in lista}
    resultado: dict[int, dict[str, float]] = {}
    for tarefa_id, linhas in _leituras_que_valem(inv, lista).items():
        for item_id, qtde, _ in linhas:
            por_local = resultado.setdefault(item_id, {})
            local = local_da_tarefa[tarefa_id]
            por_local[local] = por_local.get(local, 0.0) + (qtde or 0)
    return resultado


def em_contagem(inv: Inventario) -> dict[int, dict[str, float]]:
    """{item_id: {local: quantidade}} lido em local que ainda nao foi
    finalizado nenhuma vez: ja' foi contado, so' falta fechar (pode mudar).
    Local ja' finalizado fica de fora - la' vale a contagem fechada."""
    lista = tarefas(inv)
    fechados = {t.local for t in lista if t.status == Tarefa.CONTADO}
    local_da_tarefa = {t.id: t.local for t in lista if t.status in ABERTAS and t.local not in fechados}
    resultado: dict[int, dict[str, float]] = {}
    for tarefa_id, linhas in _leituras_por_tarefa(list(local_da_tarefa), sem_substituidas=True).items():
        for item_id, qtde, _ in linhas:
            por_local = resultado.setdefault(item_id, {})
            local = local_da_tarefa[tarefa_id]
            por_local[local] = por_local.get(local, 0.0) + (qtde or 0)
    return resultado


def contagem_atual(inv: Inventario, itens=None, atual=None) -> dict[int, float]:
    """{item_id: quantidade contada ate' agora}. Apurado: a final. Senao a
    soma dos locais que valem; item que ninguem achou e com TODOS os seus
    enderecos do GRV ja' contados: 0. Faltando endereco, pode estar la':
    fica de fora (ainda nao contado), senao derruba a acuracidade antes da hora."""
    if itens is None:
        itens = {i.id: i for i in Item.query.filter(Item.inventario_id == inv.id, *geral.filtro_escopo(inv))}
    if atual is None:
        atual = {i: v["qtde"] for i, v in vigentes(inv).items()}
    contados = set(_ultimas_contadas(tarefas(inv)))
    enderecos: dict[str, set[str]] = {}
    for local, codigos in esperados_por_local(inv).items():
        for c in codigos:
            enderecos.setdefault(c, set()).add(local)
    procurados = {c for c, locais in enderecos.items() if locais <= contados}
    contagem = {}
    for item in itens.values():
        if item.status in (Item.STATUS_CONFERE, Item.STATUS_DIVERGENCIA):
            contagem[item.id] = item.qtde_final or 0
        elif item.id in atual:
            contagem[item.id] = atual[item.id]
        elif item.status != Item.STATUS_PENDENTE:  # apurado como nao encontrado
            contagem[item.id] = item.contagem3 if item.contagem3 is not None else (item.contagem2 or 0)
        elif geral._txt(item.codigo_interno).upper() in procurados:
            contagem[item.id] = 0.0
    return contagem


def _pct(parte, total):
    return round(parte / total * 100, 2) if total else None


def desempenho(inv: Inventario) -> dict:
    """Painel da gestao: acuracidade do estoque e ranking dos conferentes.

    Acuracidade do estoque: mesma conta do encerramento (geral.encerrar), mas
    com a contagem do momento - apurada quando ja' tem, senao a soma dos
    locais que valem. Item sem leitura e sem apuracao fica de fora.

    Conferente, duas medidas (o ERP nao tem saldo por local, entao nao da'
    pra comparar o local dele direto com o sistema):
      - bateu com o sistema: itens contados SO' por ele (todos os locais que
        valem para o item foram dele) cuja soma bateu com o saldo;
      - recontagem confirmou: nos locais dele que outra pessoa recontou,
        quantos itens o recontador achou na mesma quantidade."""
    lista = [t for t in tarefas(inv) if t.status != Tarefa.CANCELADO]
    sem = geral.sem_contabilidade(inv)  # fora de todo indicador (ver SemContabil)
    por_tarefa = _leituras_por_tarefa([t.id for t in lista])
    itens = {i.id: i for i in Item.query.filter(Item.inventario_id == inv.id, *geral.filtro_escopo(inv)) if i.id not in sem}
    so, codigo_de, conferente_de = so_itens(lista), _codigos(inv), {t.id: t.conferente for t in lista}

    # Soma que vale de cada item e quem contribuiu.
    atual: dict[int, float] = {}
    donos: dict[int, set[str]] = {}
    for tarefa_id, linhas in _leituras_que_valem(inv, lista).items():
        for item_id, qtde, _ in linhas:
            if item_id in sem:
                continue
            atual[item_id] = atual.get(item_id, 0.0) + (qtde or 0)
            donos.setdefault(item_id, set()).add(conferente_de[tarefa_id])

    conf: dict[str, dict] = {}

    def pessoa(nome):
        return conf.setdefault(nome, {"conferente": nome, "locais": 0, "em_aberto": 0, "leituras": 0, "itens": set(),
                                      "segundos": 0.0, "so_dele": 0, "bateu": 0, "comparados": 0, "confirmados": 0})

    fora = dict(db.session.query(ForaApi.tarefa_id, db.func.count(ForaApi.id))
                .filter(ForaApi.inventario_id == inv.id).group_by(ForaApi.tarefa_id))
    for t in lista:
        p = pessoa(t.conferente)
        linhas = por_tarefa.get(t.id, [])
        p["leituras"] += len(linhas) + fora.get(t.id, 0)
        p["itens"].update(i for i, _, _ in linhas)
        if t.status == Tarefa.CONTADO:
            p["locais"] += 1
            if t.iniciado_em and t.finalizado_em and t.finalizado_em > t.iniciado_em:
                p["segundos"] += (t.finalizado_em - t.iniciado_em).total_seconds()
        else:
            p["em_aberto"] += 1

    for item_id, quem in donos.items():
        item = itens.get(item_id)
        if item and len(quem) == 1:
            p = pessoa(next(iter(quem)))
            p["so_dele"] += 1
            p["bateu"] += geral._igual(atual[item_id], item.qtde_sistema)

    # Cada passada contada e' conferida pela seguinte, se foi outra pessoa.
    for passadas in _por_local([t for t in lista if t.status == Tarefa.CONTADO]).values():
        passadas.sort(key=lambda t: t.passada)
        for antes, depois in zip(passadas, passadas[1:]):
            if _mesmo(antes.conferente, depois.conferente):
                continue
            a, d = {}, {}
            for item_id, qtde, _ in por_tarefa.get(antes.id, []):
                a[item_id] = a.get(item_id, 0.0) + (qtde or 0)
            for item_id, qtde, _ in por_tarefa.get(depois.id, []):
                d[item_id] = d.get(item_id, 0.0) + (qtde or 0)
            p = pessoa(antes.conferente)
            for item_id in set(a) | set(d):
                if item_id in sem:
                    continue
                # Recontagem de item so' confere os itens dela.
                c = codigo_de.get(item_id, "")
                if (antes.id in so and c not in so[antes.id]) or (depois.id in so and c not in so[depois.id]):
                    continue
                p["comparados"] += 1
                p["confirmados"] += geral._igual(a.get(item_id, 0.0), d.get(item_id, 0.0))

    conferentes = []
    for p in conf.values():
        horas = p.pop("segundos") / 3600
        p["itens"] = len(p["itens"])
        p["horas"] = round(horas, 2)
        p["por_hora"] = round(p["leituras"] / horas, 1) if horas >= 0.05 else None
        p["acur_sistema"] = _pct(p["bateu"], p["so_dele"])
        p["acur_recontagem"] = _pct(p["confirmados"], p["comparados"])
        conferentes.append(p)
    conferentes.sort(key=lambda p: (-p["leituras"], p["conferente"]))

    # Acuracidade do estoque com a contagem do momento.
    contagem = contagem_atual(inv, itens, atual)
    conferem = sum(1 for i, q in contagem.items() if geral._igual(q, itens[i].qtde_sistema))

    erp_ok, inicial, dif_abs, dif_liq, sem_custo = True, 0.0, 0.0, 0.0, 0
    try:
        estoque = erp.buscar_estoque_grv()
    except Exception:  # ERP fora: a tela mostra os itens e avisa que o R$ nao veio
        estoque, erp_ok = None, False
    if estoque is not None:
        custos: dict[str, float | None] = {}
        for item_id, qtde in contagem.items():
            item = itens[item_id]
            codigo = geral._txt(item.codigo_interno).upper()
            if codigo not in custos:
                # Custo do cadastro: sobra de item com saldo 0 tambem tem valor.
                v = estoque.get("por_codigo", {}).get(codigo) or {}
                custos[codigo] = float(v["custo_cadastro"]) if v.get("custo_cadastro") is not None else None
            custo = custos[codigo]
            if custo is None:
                sem_custo += 1
                continue
            inicial += item.qtde_sistema * custo
            dif_abs += abs(qtde - item.qtde_sistema) * custo
            dif_liq += (qtde - item.qtde_sistema) * custo

    return {
        "estoque": {
            "itens_total": len(itens), "itens_avaliados": len(contagem), "itens_conferem": conferem,
            "acuracidade_itens": _pct(conferem, len(contagem)),
            "erp_ok": erp_ok, "sem_custo": sem_custo, "financeiro_avaliado": round(inicial, 2),
            "diferenca_absoluta": round(dif_abs, 2), "diferenca_liquida": round(dif_liq, 2),
            "acuracidade_financeira": round(max(0.0, 1 - dif_abs / inicial) * 100, 2) if erp_ok and inicial > geral.TOLERANCIA else None,
        },
        "conferentes": conferentes,
    }


def detalhe(inv: Inventario, local) -> dict:
    """Item a item do local: o que cada passada achou, se era esperado, e o
    total do item no inventario (sistema x soma dos locais que valem)."""
    local = _local(local)
    do_local = [t for t in tarefas(inv) if t.local == local]
    if not do_local:
        raise ValueError(f"O local {local} não tem contagem neste inventário.")
    por_tarefa = _leituras_por_tarefa([t.id for t in do_local])
    esperados = esperados_por_local(inv).get(local, set())
    total = vigentes(inv)
    linhas: dict[int, dict] = {}
    for t in do_local:
        for item_id, qtde, _ in por_tarefa.get(t.id, []):
            linha = linhas.setdefault(item_id, {"passadas": {}})
            linha["passadas"][t.passada] = linha["passadas"].get(t.passada, 0) + (qtde or 0)
    itens = {i.id: i for i in Item.query.filter(Item.id.in_(list(linhas) or [0])).all()}
    # Esperado que nenhuma passada achou: entra com as linhas do item (por lote).
    achados = {geral._txt(i.codigo_interno).upper() for i in itens.values()}
    faltando = [c for c in esperados if c not in achados]
    if faltando:
        for i in Item.query.filter(Item.inventario_id == inv.id, db.func.upper(Item.codigo_interno).in_(faltando),
                                   Item.qtde_sistema > geral.TOLERANCIA).all():
            itens[i.id] = i
            linhas.setdefault(i.id, {"passadas": {}})
    resultado = []
    for item_id, linha in linhas.items():
        i = itens[item_id]
        resultado.append({
            "item_id": i.id, "codigo": i.codigo_interno, "descricao": i.descricao, "lote": i.lote, "unidade": i.unidade,
            "esperado": geral._txt(i.codigo_interno).upper() in esperados,
            "passadas": {str(p): round(q, 6) for p, q in linha["passadas"].items()},
            "sistema": i.qtde_sistema, "contado_total": round(total.get(i.id, {}).get("qtde", 0.0), 6), "status": i.status,
        })
    resultado.sort(key=lambda x: (not x["esperado"], x["codigo"] or "", x["lote"] or ""))
    so = so_itens(do_local)
    return {"local": local, "tarefas": [_tarefa_dict(t, len(por_tarefa.get(t.id, [])), so) for t in do_local],
            "itens": resultado}
