"""Inventario geral - regras da contagem (definidas pela Logistica em 15-19/10/2026).

  - Abertura: le a API do CPS e congela o retrato. Entram os produtos com
    saldo (sem lote: uma linha; com lote: uma linha por lote com saldo). O
    estoque fica parado durante o inventario, entao a 1a contagem e' estatica.
  - 1a contagem = saldo do sistema. 2a e 3a: cegas e de pessoas diferentes,
    por LOCAL: o operador le local + item (+ lote) + quantidade, e a contagem
    do item e' a soma dos locais (o ERP nao tem saldo por local). A 2a e' uma
    varredura livre; o gestor encerra e o que nao bateu vai pra 3a, dirigida
    aos locais onde o item foi lido (21/10/2026).
    Desde 30/11/2026 TODO item e' contado por duas pessoas (2a e 3a), mesmo
    que a 2a bata com o sistema:
      3a = 2a = 1a         -> Confere com o sistema
      3a = 2a (!= 1a)      -> Divergencia confirmada (vale o contado)
      3a != 2a, uma = 1a   -> Confere com o sistema
      nenhuma bate         -> Sem correspondencia -> "limpar e recontar"
  - Transferencia: o gestor passa a lista do 1o para o 2o conferente quando a
    primeira contagem dela termina; isso encerra a 2a das linhas da lista. Codigo
    que tambem esta' em outra lista so' encerra quando a ultima for transferida
    (a contagem e' a soma dos enderecos).
  - Lido no fisico sem saldo no sistema: entra na hora com 1a contagem = 0.
  - Sem fluxo de gestor/Finance: finalizado, o resultado vai pro CPS pela
    API (/simular e depois /aplicar), e o retorno fica registrado.
"""
from __future__ import annotations

import json
import re
from datetime import datetime

from flask import current_app
from sqlalchemy import and_, or_
from sqlalchemy.orm import contains_eager, selectinload

from ..extensions import db
from ..models import (
    InventarioGeral as Inventario,
    InventarioGeralEnvio as Envio,
    InventarioGeralItem as Item,
    InventarioGeralLeitura as Leitura,
    InventarioGeralProduto as Produto,
)
from ..tempo import agora_br
from ..models import InventarioGeralResultado as Resultado
from ..models import InventarioGeralCancelamento as Cancelamento
from ..models import InventarioGeralExclusao as Exclusao
from ..models import InventarioGeralPausa as Pausa
from ..models import InventarioGeralItemFora as ItemFora
from ..models import InventarioGeralItemSemContabil as SemContabil
from ..models import InventarioGeralRecusa as Recusa
from ..models import InventarioGeralDistribuicao as Distribuicao
from ..models import InventarioGeralDistribuicaoItem as DistItem
from ..models import InventarioGeralRetratoErp as RetratoErp
from ..models import InventarioGeralRetratoGrv as RetratoGrv
from ..models import InventarioGeralConfig as Config
from ..models import InventarioGeralEvento as Evento
from ..models import InventarioGeralPreparacao as Preparacao
from ..models import InventarioGeralModo as Modo
from ..models import InventarioGeralTransferencia as Transferencia
from ..models import EstoqueGrvEspelho as EspelhoLinha, EstoqueGrvEspelhoSync as EspelhoSync
from . import erp_estoque_service as erp
from . import estoque_espelho_service as espelho
from . import inventario_ciclico_service as ciclico
from . import inventario_cps_client as cps

TOLERANCIA = 0.0005  # contagens com casas decimais (kg, m)
MAX_PRODUTOS_POR_ENVIO = 500  # limite da API


def _txt(valor) -> str:
    return str(valor if valor is not None else "").strip()


def _igual(a, b) -> bool:
    return a is not None and b is not None and abs(float(a) - float(b)) <= TOLERANCIA


def _qtde(valor) -> float:
    texto = _txt(valor).replace(" ", "")
    if "," in texto:
        texto = texto.replace(".", "").replace(",", ".")
    try:
        numero = float(texto)
    except ValueError:
        raise ValueError("Informe a quantidade contada (número, pode ter casas decimais).")
    if numero < 0:
        raise ValueError("A quantidade não pode ser negativa.")
    return round(numero, 6)


def com_lote(tipo_controle) -> bool:
    return int(tipo_controle or 0) != 0


# ── Abertura ────────────────────────────────────────────────────────────
FECHADOS = (Inventario.STATUS_ENCERRADO, Inventario.STATUS_CANCELADO)


def inventario_ativo() -> Inventario | None:
    """O que ainda nao foi encerrado nem cancelado (so' um por vez - estoque parado)."""
    return (Inventario.query
            .filter(Inventario.status.notin_(FECHADOS))
            .order_by(Inventario.id.desc()).first())


def numeros() -> dict[int, str]:
    """IG-AAAA-NNNN pela ordem de abertura no ano (simulacao: PREP-AAAA-NNNN,
    sequencia propria). Calculado, nao gravado: o excluido do historico
    (ver excluir) sai da sequencia e os seguintes renumeram."""
    resultado, por_ano = {}, {}
    simulacoes = {i for (i,) in db.session.query(Preparacao.inventario_id)}
    for inv_id, aberto_em in (db.session.query(Inventario.id, Inventario.aberto_em)
                              .filter(Inventario.id.notin_(excluidos())).order_by(Inventario.id)):
        chave = ("PREP" if inv_id in simulacoes else "IG", (aberto_em or datetime.now()).year)
        por_ano[chave] = por_ano.get(chave, 0) + 1
        resultado[inv_id] = f"{chave[0]}-{chave[1]}-{por_ano[chave]:04d}"
    return resultado


def numero(inv: Inventario) -> str:
    return numeros().get(inv.id, f"IG-{inv.id}")


def numero_confere(inv: Inventario, digitado) -> bool:
    """O operador informa o numero do inventario aberto na Gestao: vale o
    numero inteiro (IG-2026-0003) ou so' a sequencia (0003 / 3)."""
    digitado = _txt(digitado).upper().replace(" ", "")
    if not digitado:
        return False
    certo = numero(inv)
    if digitado == certo.upper():
        return True
    return digitado.isdigit() and int(digitado) == int(certo.rsplit("-", 1)[-1])


# ── Modo Preparacao (simulacao com o time, 30/11/2026) ──────────────────
def preparacao_ligada() -> bool:
    cfg = Config.query.filter_by(chave=Config.CHAVE_PREPARACAO).first()
    return bool(cfg and cfg.valor == "1")


def ligar_preparacao(ligar: bool, usuario: str) -> bool:
    cfg = Config.query.filter_by(chave=Config.CHAVE_PREPARACAO).first()
    if not cfg:
        cfg = Config(chave=Config.CHAVE_PREPARACAO)
        db.session.add(cfg)
    cfg.valor, cfg.atualizado_por, cfg.atualizado_em = ("1" if ligar else "0"), usuario, agora_br()
    db.session.commit()
    return bool(ligar)


def eh_preparacao(inv: Inventario) -> bool:
    return inv.preparacao is not None


def registrar_evento(inv: Inventario | None, tipo: str, usuario: str | None, **campos) -> None:
    """So' na Preparacao. Metrica nunca pode derrubar a contagem: se a
    gravacao falhar, segue sem ela. Comita - chame fora de transacao aberta."""
    if not inv or not eh_preparacao(inv):
        return
    for campo, limite in (("codigo", 60), ("local", 80), ("detalhe", 300)):
        if campos.get(campo) is not None:
            campos[campo] = _txt(campos[campo])[:limite]
    try:
        db.session.add(Evento(inventario_id=inv.id, tipo=tipo, usuario=usuario, em=agora_br(), **campos))
        db.session.commit()
    except Exception:
        db.session.rollback()
        current_app.logger.warning("Inventario geral: evento de preparacao nao gravado", exc_info=True)


def _ids_fora(inv: Inventario):
    return db.session.query(ItemFora.item_id).filter(ItemFora.inventario_id == inv.id)


def filtro_escopo(inv: Inventario, com_fora: bool = False) -> list:
    """Condicoes de Item que valem no inventario. Oficial: todos. Preparacao:
    so' os codigos distribuidos (sem distribuicao nenhuma, so' o que foi
    lido) - senao o que ninguem foi contar viraria zero/divergencia. Linha
    tirada da contagem pela gestao nunca vale (com_fora: so' pra lista da tela)."""
    fora = [] if com_fora else [Item.id.notin_(_ids_fora(inv))]
    if not eh_preparacao(inv):
        return fora
    distribuidos = (db.session.query(db.func.upper(DistItem.codigo)).join(Distribuicao)
                    .filter(Distribuicao.inventario_id == inv.id, Distribuicao.cancelado_em.is_(None)))
    if distribuidos.first():
        return [db.func.upper(Item.codigo_interno).in_(distribuidos)] + fora
    return [Item.id.in_(db.session.query(Leitura.item_id).filter(Leitura.inventario_id == inv.id))] + fora


def fora_da_contagem(inv: Inventario) -> dict[int, ItemFora]:
    return {f.item_id: f for f in ItemFora.query.filter_by(inventario_id=inv.id)}


def _linhas_do_produto(inv: Inventario, ids) -> list[Item]:
    """As linhas pedidas e os outros lotes do mesmo produto (ver ItemFora)."""
    try:
        ids = {int(i) for i in ids or []}
    except (TypeError, ValueError):
        raise ValueError("Item inválido.")
    produtos = {c for (c,) in db.session.query(Item.cod_produto).filter(Item.inventario_id == inv.id, Item.id.in_(ids or [0]))}
    if not produtos:
        raise ValueError("Marque ao menos um item.")
    return Item.query.filter(Item.inventario_id == inv.id, Item.cod_produto.in_(produtos)).all()


def tirar_da_contagem(inv: Inventario, ids, usuario: str) -> int:
    _exigir_aberto(inv)
    ja = fora_da_contagem(inv)
    novos = [i for i in _linhas_do_produto(inv, ids) if i.id not in ja]
    if not novos:
        raise ValueError("Esses itens já estão fora da contagem.")
    agora = agora_br()
    for i in novos:
        db.session.add(ItemFora(inventario_id=inv.id, item_id=i.id, fora_em=agora, fora_por=usuario))
    db.session.commit()
    return len(novos)


def voltar_para_contagem(inv: Inventario, ids, usuario: str) -> int:
    _exigir_aberto(inv)
    linhas = [i.id for i in _linhas_do_produto(inv, ids)]
    n = ItemFora.query.filter(ItemFora.inventario_id == inv.id, ItemFora.item_id.in_(linhas)).delete(synchronize_session=False)
    if not n:
        raise ValueError("Esses itens não estão fora da contagem.")
    db.session.commit()
    return n


def sem_contabilidade(inv: Inventario) -> dict[int, SemContabil]:
    return {m.item_id: m for m in SemContabil.query.filter_by(inventario_id=inv.id)}


def desconsiderar_contabilidade(inv: Inventario, ids, usuario: str) -> int:
    _exigir_aberto(inv)
    ja = sem_contabilidade(inv)
    novos = [i for i in _linhas_do_produto(inv, ids) if i.id not in ja]
    if not novos:
        raise ValueError("Esses itens já estão desconsiderados da contabilidade.")
    agora = agora_br()
    for i in novos:
        db.session.add(SemContabil(inventario_id=inv.id, item_id=i.id, marcado_em=agora, marcado_por=usuario))
    db.session.commit()
    return len(novos)


def considerar_contabilidade(inv: Inventario, ids, usuario: str) -> int:
    _exigir_aberto(inv)
    linhas = [i.id for i in _linhas_do_produto(inv, ids)]
    n = SemContabil.query.filter(SemContabil.inventario_id == inv.id, SemContabil.item_id.in_(linhas)).delete(synchronize_session=False)
    if not n:
        raise ValueError("Esses itens não estão desconsiderados da contabilidade.")
    db.session.commit()
    return n


def _conferir_movimento(inv: Inventario, usuario: str) -> None:
    """Na simulacao a fabrica nao para: compara o saldo do ERP agora com o da
    abertura e marca o que andou (some da acuracidade 'sem movimento')."""
    try:
        antes = {p.cod_produto: p.qtde_total for p in Produto.query.filter_by(inventario_id=inv.id)}
        no_escopo = {c for (c,) in db.session.query(Item.cod_produto).filter(Item.inventario_id == inv.id, *filtro_escopo(inv))}
        agora = {int(p["cod_produto"]): float(p.get("qtde_total") or 0) for p in cps.listar_deposito()}
        momento = agora_br()
        for cod in sorted(no_escopo):
            if cod in antes and not _igual(antes[cod], agora.get(cod, 0.0)):
                db.session.add(Evento(inventario_id=inv.id, tipo=Evento.MOVIMENTO, usuario=usuario, em=momento,
                                      codigo=str(cod), quantidade=agora.get(cod, 0.0)))
        db.session.add(Evento(inventario_id=inv.id, tipo=Evento.MOVIMENTO_OK, usuario=usuario, em=momento))
        db.session.commit()
    except Exception as exc:  # ERP fora nao impede de encerrar a rodada
        db.session.rollback()
        registrar_evento(inv, Evento.MOVIMENTO_FALHOU, usuario, detalhe=str(exc))


def abrir(usuario: str, descricao: str = "", preparacao: bool | None = None, modo_contagem: str | None = None) -> Inventario:
    """preparacao: o modo que a pessoa viu na tela ao confirmar. Se a chave
    mudou no meio, recusa - senao um oficial abriria como teste (ou o contrario).
    modo_contagem: "item" (padrao) ou "local" (contagem cega por local)."""
    modo_contagem = _txt(modo_contagem).lower() or "item"
    if modo_contagem not in ("item", Modo.POR_LOCAL):
        raise ValueError("Modo de contagem inválido.")
    if inventario_ativo():
        raise ValueError("Já existe um inventário geral em andamento - encerre ou cancele antes de abrir outro.")
    modo = preparacao_ligada()
    if preparacao is not None and bool(preparacao) != modo:
        raise ValueError("O modo Preparação mudou enquanto você abria o inventário. Recarregue a página e tente de novo.")
    produtos = cps.listar_deposito()
    inv = Inventario(descricao=_txt(descricao)[:160] or None, aberto_por=usuario, aberto_em=agora_br())
    db.session.add(inv)
    db.session.flush()
    if modo:
        db.session.add(Preparacao(inventario_id=inv.id))
    if modo_contagem == Modo.POR_LOCAL:
        db.session.add(Modo(inventario_id=inv.id, modo=Modo.POR_LOCAL))
    _inserir_produtos(inv, produtos)
    _gravar_inconsistentes(inv, produtos)
    _tirar_foto_grv(inv, {_txt(p.get("codigo_interno")).upper() for p in produtos})
    db.session.commit()
    return inv


def _inserir_produtos(inv: Inventario, produtos: list[dict]) -> None:
    """Print da API: todo produto vira Produto; com saldo, Item (um por lote)."""
    # Em lote: um INSERT por produto eram 20 mil idas ao MySQL na abertura.
    linhas_produto, linhas_item = [], []
    for p in produtos:
        cod = int(p["cod_produto"])
        base = {
            "cod_produto": cod,
            "codigo_interno": _txt(p.get("codigo_interno"))[:60],
            "descricao": _txt(p.get("produto"))[:300],
            "unidade": _txt(p.get("unidade"))[:20],
            "tipo_controle": int(p.get("tipo_controle") or 0),
        }
        total = float(p.get("qtde_total") or 0)
        linhas_produto.append({"inventario_id": inv.id, "qtde_total": total, "versao": _txt(p.get("versao"))[:80], **base})
        if total <= TOLERANCIA:
            continue
        lotes = [l for l in (p.get("lotes") or []) if float(l.get("qtde") or 0) > TOLERANCIA]
        if com_lote(base["tipo_controle"]) and lotes:
            for l in lotes:
                linhas_item.append({"inventario_id": inv.id, "lote": _txt(l.get("nome"))[:120] or None,
                                    "qtde_sistema": float(l["qtde"]), **base})
        else:
            linhas_item.append({"inventario_id": inv.id, "lote": None, "qtde_sistema": total, **base})
    for modelo, linhas in ((Produto, linhas_produto), (Item, linhas_item)):
        for i in range(0, len(linhas), 1000):
            db.session.bulk_insert_mappings(modelo, linhas[i:i + 1000], render_nulls=True)


def completar_da_api(inv: Inventario, gravar: bool) -> dict:
    """Rele a API do CPS e inclui so' os produtos que nao vieram na abertura
    (o fornecedor corrigiu a lista com o inventario aberto). O que ja' esta'
    no inventario nao muda. Sem gravar: so' diz o que entraria. Quem chama
    faz o commit (junto com a migracao das leituras a parte)."""
    _exigir_aberto(inv)
    produtos = cps.listar_deposito()
    ja = {c for (c,) in db.session.query(Produto.cod_produto).filter_by(inventario_id=inv.id)}
    novos = [p for p in produtos if int(p["cod_produto"]) not in ja]
    codigos = {_txt(p.get("codigo_interno")).upper() for p in novos}
    resumo = {"novos": len(novos), "com_saldo": sum(1 for p in novos if float(p.get("qtde_total") or 0) > TOLERANCIA),
              "exemplos": sorted(codigos)[:15], "codigos": codigos}
    if not gravar or not novos:
        return resumo
    _inserir_produtos(inv, novos)
    retrato = RetratoErp.query.filter_by(inventario_id=inv.id).first()
    if retrato:  # produto novo inconsistente tambem fica fora do envio (409 derruba o lote)
        cods = set(json.loads(retrato.inconsistentes or "[]")) | {int(p["cod_produto"]) for p in novos if _inconsistente(p)}
        retrato.inconsistentes = json.dumps(sorted(cods))
    na_foto = {_txt(c).upper() for (c,) in db.session.query(RetratoGrv.codigo).filter_by(inventario_id=inv.id)}
    _tirar_foto_grv(inv, codigos - na_foto, tudo_se_vazio=False)
    return resumo


def _tirar_foto_grv(inv: Inventario, codigos: set[str], tudo_se_vazio: bool = True) -> int:
    """Copia do espelho do GRV so' os codigos do inventario (o que nao
    esta' no print do CPS nem da' pra ler). Se nenhum codigo bater, copia
    tudo: melhor uma lista maior que uma distribuicao vazia."""
    ok = espelho._ultima(EspelhoSync.STATUS_OK)
    foto_em = (ok.concluido_em if ok and ok.concluido_em else None) or agora_br()
    rows = db.session.query(EspelhoLinha.codigo, EspelhoLinha.localizacao, EspelhoLinha.descricao, EspelhoLinha.unidade,
                            EspelhoLinha.familia, EspelhoLinha.grupo, EspelhoLinha.grupo_nome, EspelhoLinha.qtde_total).all()
    do_inventario = [r for r in rows if _txt(r[0]).upper() in codigos]
    if not do_inventario and not tudo_se_vazio:
        return 0
    linhas = [
        {"inventario_id": inv.id, "codigo": c, "localizacao": l or "", "descricao": d, "unidade": u, "familia": f,
         "grupo": g, "grupo_nome": gn, "qtde_total": q or 0, "foto_em": foto_em}
        for c, l, d, u, f, g, gn, q in (do_inventario or rows)
    ]
    for i in range(0, len(linhas), 1000):
        db.session.bulk_insert_mappings(RetratoGrv, linhas[i:i + 1000])
    return len(linhas)


def foto_grv(inv: Inventario) -> tuple[dict, datetime | None]:
    """(estoque no formato do espelho, quando foi tirada). Inventario aberto
    antes da foto existir tira a dele na primeira vez que a distribuicao abre."""
    colunas = (RetratoGrv.codigo, RetratoGrv.localizacao, RetratoGrv.descricao, RetratoGrv.unidade, RetratoGrv.familia,
               RetratoGrv.grupo, RetratoGrv.grupo_nome, RetratoGrv.qtde_total, RetratoGrv.foto_em)
    rows = db.session.query(*colunas).filter(RetratoGrv.inventario_id == inv.id).all()
    if not rows:
        codigos = {_txt(c).upper() for (c,) in db.session.query(Produto.codigo_interno).filter_by(inventario_id=inv.id)}
        if _tirar_foto_grv(inv, codigos):
            db.session.commit()
            rows = db.session.query(*colunas).filter(RetratoGrv.inventario_id == inv.id).all()
    itens = [{"codigo_interno": c, "localizacao_estoque": l, "item": d, "unidade": u, "familia": f, "grupo": g,
              "grupo_nome": gn, "qtde_total": q} for c, l, d, u, f, g, gn, q, _ in rows]
    return erp._agregar_itens(itens), (rows[0][-1] if rows else None)


def _estoque_da_foto(inv: Inventario) -> dict:
    estoque, _ = foto_grv(inv)
    if not estoque.get("por_codigo"):
        raise ValueError("A foto do estoque do GRV deste inventário está vazia: o espelho ainda não tinha sido carregado.")
    return estoque


def nomes_grupos(inv: Inventario) -> dict[tuple[str, str], str]:
    rows = (db.session.query(RetratoGrv.familia, RetratoGrv.grupo, RetratoGrv.grupo_nome)
            .filter(RetratoGrv.inventario_id == inv.id).distinct().all())
    return {(f or "", g or ""): n for f, g, n in rows if n}


def _gravar_inconsistentes(inv: Inventario, produtos: list[dict]) -> RetratoErp:
    cods = sorted(int(p["cod_produto"]) for p in produtos if _inconsistente(p))
    retrato = RetratoErp(inventario_id=inv.id, inconsistentes=json.dumps(cods), lido_em=agora_br())
    db.session.add(retrato)
    return retrato


def _inconsistente(estado: dict) -> bool:
    geral = estado.get("estoque_produto")
    return geral is not None and not _igual(geral, estado.get("qtde_total"))


# ── Contagem ────────────────────────────────────────────────────────────
def _exigir_aberto(inv: Inventario) -> None:
    if inv.status != Inventario.STATUS_ABERTO:
        raise ValueError(f"O inventário está '{inv.status}' - não aceita mais contagem.")


def pausa_ativa(inv: Inventario) -> Pausa | None:
    return Pausa.query.filter_by(inventario_id=inv.id, liberado_em=None).order_by(Pausa.id.desc()).first()


def exigir_liberado(inv: Inventario) -> None:
    """Toda acao do conferente passa aqui: com a contagem pausada ele so' ve."""
    pausa = pausa_ativa(inv)
    if pausa:
        raise ValueError(f"Contagem pausada pela gestão ({pausa.pausado_por}, {pausa.pausado_em:%H:%M}). "
                         "Aguarde a liberação.")


def pausar(inv: Inventario, usuario: str) -> Pausa:
    _exigir_aberto(inv)
    if pausa_ativa(inv):
        raise ValueError("A contagem já está pausada.")
    pausa = Pausa(inventario_id=inv.id, pausado_por=usuario, pausado_em=agora_br())
    db.session.add(pausa)
    db.session.commit()
    return pausa


def liberar(inv: Inventario, usuario: str) -> None:
    pausa = pausa_ativa(inv)
    if not pausa:
        raise ValueError("A contagem não está pausada.")
    pausa.liberado_em, pausa.liberado_por = agora_br(), usuario
    db.session.commit()


def _leituras(item: Item, rodada: int) -> list[Leitura]:
    """Leituras que valem pra rodada (as da recontagem atual do item)."""
    return [l for l in item.leituras if l.rodada == rodada and l.recontagem == (item.recontagens or 0)]


def _leitores(leituras) -> str:
    return ", ".join(sorted({l.lido_por for l in leituras}))[:100]


def _rodada_do_item(item: Item) -> int:
    if item.status == Item.STATUS_PENDENTE:
        return 2
    if item.status == Item.STATUS_AGUARDA_3A:
        return 3
    raise ValueError(f"Este item já foi apurado ({item.status}) - não aceita mais leitura. Fale com o gestor.")


def achar_produto(inv: Inventario, codigo) -> Produto | None:
    """Pelo codigo interno (o que esta' na etiqueta) ou pelo cod_produto do ERP."""
    codigo = _txt(codigo)
    if not codigo:
        return None
    produto = (Produto.query.filter(Produto.inventario_id == inv.id)
               .filter(db.func.upper(Produto.codigo_interno) == codigo.upper()).first())
    if not produto and codigo.isdigit():
        produto = Produto.query.filter_by(inventario_id=inv.id, cod_produto=int(codigo)).first()
    return produto


class LeituraRepetida(ValueError):
    """Mesmo item (e lote) ja' lido neste local nesta contagem: a tela
    pergunta se soma, substitui ou cancela. Bipar de novo achando que nao
    tinha entrado contava em dobro."""

    def __init__(self, repetidas: list[dict]):
        super().__init__("Este item já foi contado neste local.")
        self.repetidas = repetidas


def tratar_repetida(anteriores: list[Leitura], acao, usuario: str, item: Item, local: str, qtde: float) -> None:
    """acao: None (pergunta), "somar" ou "substituir". Substituir so' as
    leituras de quem esta' lendo agora: a de outra pessoa nao se apaga daqui."""
    if not anteriores or acao == "somar":
        return
    outros = sorted({l.lido_por for l in anteriores if l.lido_por.upper() != (usuario or "").upper()})
    if acao == "substituir":
        if outros:
            raise ValueError(f"A contagem anterior deste item aqui é de {', '.join(outros)}: não dá para substituir. "
                             "Some ou cancele.")
        for l in anteriores:
            db.session.delete(l)
        return
    ultima = max(anteriores, key=lambda l: l.lido_em or datetime.min)
    raise LeituraRepetida([{
        "codigo": item.codigo_interno, "lote": item.lote or "", "local": local, "unidade": item.unidade or "",
        "quantidade": round(sum(l.quantidade for l in anteriores), 6), "nova": qtde,
        "leitores": sorted({l.lido_por for l in anteriores}), "pode_substituir": not outros,
        "lido_em": ultima.lido_em.strftime("%H:%M") if ultima.lido_em else ""}])


class LeituraOutroLocal(ValueError):
    """Inventario por local (17/12/2026): o item ja' tem contagem que vale em
    outro local. A tela pergunta se soma (material a mais) ou substitui (o
    mesmo material com outro nome de local - caso BR-03 x CH-BR-03)."""

    def __init__(self, outros: list[dict]):
        super().__init__("Este item já foi contado em outro local.")
        self.outros = outros


def ler_varios(pedidos, ler) -> list[Leitura]:
    """Varios lotes de uma vez: junta as repetidas de todos numa pergunta so'
    (primeiro a do mesmo local, depois a de outro local)."""
    leituras, repetidas, outros = [], [], []
    for pedido in pedidos:
        try:
            leituras.append(ler(*pedido))
        except LeituraRepetida as exc:
            repetidas += exc.repetidas
        except LeituraOutroLocal as exc:
            outros += exc.outros
    if repetidas:
        raise LeituraRepetida(repetidas)
    if outros:
        raise LeituraOutroLocal(outros)
    return leituras


def registrar_leitura(inv: Inventario, local, codigo, lote, quantidade, usuario: str, acao=None) -> Leitura:
    """Operador leu local + item (+ lote) + quantidade. Vale pra rodada em
    que o item esta' (2a se pendente, 3a se aguardando). Item/lote sem saldo
    no sistema entra na hora com 1a contagem = 0."""
    exigir_liberado(inv)
    leitura = _nova_leitura(inv, local, codigo, lote, quantidade, usuario, acao)
    db.session.commit()
    return leitura


def registrar_leituras(inv: Inventario, local, codigo, lotes, usuario: str, acao=None) -> list[Leitura]:
    """Varios lotes do mesmo item no mesmo local, numa leitura so' (como no
    inventario rotativo). Cada lote vira uma leitura propria; tudo ou nada."""
    exigir_liberado(inv)
    lotes = [l for l in (lotes or []) if isinstance(l, dict)]
    if not lotes:
        raise ValueError("Informe ao menos um lote.")
    nomes = [_txt(l.get("lote")).upper() for l in lotes]
    repetido = next((n for n in nomes if n and nomes.count(n) > 1), None)
    if repetido:
        raise ValueError(f"O lote {repetido} foi informado mais de uma vez - some as quantidades numa linha só.")
    try:
        leituras = ler_varios([(l.get("lote"), l.get("quantidade")) for l in lotes],
                              lambda lt, q: _nova_leitura(inv, local, codigo, lt, q, usuario, acao))
    except ValueError:
        db.session.rollback()
        raise
    db.session.commit()
    return leituras


def _nova_leitura(inv: Inventario, local, codigo, lote, quantidade, usuario: str, acao=None) -> Leitura:
    _exigir_aberto(inv)
    local = _txt(local).upper()[:80]
    if not local:
        raise ValueError("Leia ou digite o local.")
    produto = achar_produto(inv, codigo)
    if not produto:
        raise ValueError("Item não encontrado entre os produtos do ERP (código errado, inativo ou fora do depósito).")
    lote = _txt(lote)[:120] or None
    if com_lote(produto.tipo_controle):
        if not lote:
            raise ValueError("Este item é controlado por lote - informe o lote.")
    else:
        lote = None
    qtde = _qtde(quantidade)

    item = next((i for i in Item.query.filter_by(inventario_id=inv.id, cod_produto=produto.cod_produto).all()
                 if (i.lote or "").upper() == (lote or "").upper()), None)
    if not item and qtde <= TOLERANCIA:
        # Zero de item sem saldo criaria uma linha 0 x 0 "lida no fisico" so' de ruido.
        raise ValueError(f"{'Lote ' + lote if lote else 'Item'} sem saldo no sistema: não precisa registrar zero.")
    if not item:
        item = Item(
            inventario_id=inv.id, cod_produto=produto.cod_produto, codigo_interno=produto.codigo_interno,
            descricao=produto.descricao, unidade=produto.unidade, tipo_controle=produto.tipo_controle, lote=lote,
            qtde_sistema=0, adicionado_manual=True, adicionado_por=usuario,
        )
        db.session.add(item)
        db.session.flush()
    rodada = _rodada_do_item(item)
    if not item.recontagens:
        _exigir_vez(inv, item, rodada, local, usuario)
    if rodada == 3 and any(l.lido_por.upper() == (usuario or "").upper() for l in _leituras(item, 2)):
        raise ValueError("A 3ª contagem deste item precisa ser feita por outra pessoa (você leu na 2ª).")
    tratar_repetida([l for l in _leituras(item, rodada) if _txt(l.local).upper() == local], acao, usuario, item, local, qtde)
    leitura = Leitura(inventario_id=inv.id, item=item, rodada=rodada, recontagem=item.recontagens or 0,
                      local=local, quantidade=qtde, lido_por=usuario, lido_em=agora_br())
    db.session.add(leitura)
    return leitura


def _exigir_vez(inv: Inventario, item: Item, rodada: int, local: str, usuario: str) -> None:
    """Regras da lista transferida. Na recontagem (depois de sem
    correspondencia) nao valem: ali so' conta quem leu a 2a."""
    codigo, usuario = _txt(item.codigo_interno).upper(), _txt(usuario).upper()
    transferidas = [d for d in _listas_do_codigo(inv, codigo) if d.transferencias]
    if not transferidas:
        return
    if rodada == 3:
        if any(d.conferente.upper() == usuario for d in transferidas):
            raise ValueError("Você fez a primeira contagem desta lista - a segunda é de outra pessoa.")
        return
    # 2a ainda aberta: o codigo esta' tambem em outra lista que nao terminou.
    abertas = [d for d in _listas_do_codigo(inv, codigo) if not d.transferencias]
    if not abertas or any(d.conferente.upper() == usuario for d in abertas):
        return
    ja_contado = any(_chave(l.codigo, l.endereco) == (codigo, local) for d in transferidas for l in d.itens)
    if ja_contado or any(d.transferencias[-1].para.upper() == usuario for d in transferidas):
        raise ValueError(f"A primeira contagem deste item ainda está com {', '.join(sorted({d.conferente for d in abertas}))}. "
                         "Conte depois que a lista for transferida.")


def excluir_leitura(leitura: Leitura, usuario: str, gestor: bool = False) -> None:
    """Corrige leitura errada enquanto a rodada dela nao foi encerrada."""
    _exigir_aberto(leitura.item.inventario)
    if not gestor:
        exigir_liberado(leitura.item.inventario)
    if not gestor and leitura.lido_por.upper() != (usuario or "").upper():
        raise ValueError("Só quem fez a leitura pode excluí-la.")
    item = leitura.item
    aberta = (leitura.recontagem == (item.recontagens or 0)
              and ((leitura.rodada == 2 and item.status == Item.STATUS_PENDENTE)
                   or (leitura.rodada == 3 and item.status == Item.STATUS_AGUARDA_3A)))
    if not aberta:
        raise ValueError("A contagem desta leitura já foi encerrada - não dá mais para excluir.")
    if eh_preparacao(item.inventario):  # o registro some daqui: guarda pra metrica de retrabalho
        db.session.add(Evento(inventario_id=item.inventario_id, tipo=Evento.EXCLUSAO, usuario=usuario, em=agora_br(),
                              codigo=item.codigo_interno, local=leitura.local, quantidade=leitura.quantidade,
                              rodada=leitura.rodada, lido_em=leitura.lido_em, detalhe=leitura.lido_por))
    db.session.delete(leitura)
    db.session.commit()


def encerrar_rodada(inv: Inventario, rodada: int, usuario: str) -> dict:
    """Gestor fecha a 2a ou a 3a: soma as leituras de todos os locais e aplica
    a regra. Item sem leitura na rodada conta como 0 (nao achado). Na
    Preparacao, so' as linhas do escopo (ver filtro_escopo)."""
    _exigir_aberto(inv)
    agora = agora_br()
    apurados = {}
    if rodada == 2:
        faltam = sem_contagem_1a(inv)
        if faltam:
            raise ValueError(_msg_enderecos(faltam, "encerrar"))
        esperados = enderecos_grv(inv)
        for item in _itens_com_leituras(inv, Item.STATUS_PENDENTE, so_escopo=True):
            # Vai pra 3a (duas pessoas contam todo item), menos chaparia.
            _fechar_2a(item, agora, esperados)
            apurados[item.status] = apurados.get(item.status, 0) + 1
    elif rodada == 3:
        for item in _itens_com_leituras(inv, Item.STATUS_AGUARDA_3A, so_escopo=True):
            leituras = _leituras(item, 3)
            item.contagem3 = round(sum(l.quantidade for l in leituras), 6)
            item.contagem3_por, item.contagem3_em = _leitores(leituras) or None, agora
            if _igual(item.contagem3, item.qtde_sistema) or _igual(item.contagem2, item.qtde_sistema):
                item.status, item.qtde_final = Item.STATUS_CONFERE, item.qtde_sistema
            elif _igual(item.contagem3, item.contagem2):
                item.status, item.qtde_final = Item.STATUS_DIVERGENCIA, item.contagem3
            else:
                item.status, item.qtde_final = Item.STATUS_SEM_CORRESPONDENCIA, None
            apurados[item.status] = apurados.get(item.status, 0) + 1
    else:
        raise ValueError("Rodada inválida.")
    if not apurados:
        raise ValueError(f"Não há item na {rodada}ª contagem para encerrar.")
    db.session.commit()
    if eh_preparacao(inv):
        registrar_evento(inv, Evento.RODADA, usuario, rodada=rodada)
        _conferir_movimento(inv, usuario)
    return apurados


def enderecos_grv(inv: Inventario) -> dict[str, list[str]]:
    """{codigo: enderecos} da foto do GRV tirada na abertura."""
    mapa: dict[str, set[str]] = {}
    for codigo, localizacao in db.session.query(RetratoGrv.codigo, RetratoGrv.localizacao).filter(
            RetratoGrv.inventario_id == inv.id):
        for parte in re.split(r"[;,]", localizacao or ""):
            if parte.strip():
                mapa.setdefault(_txt(codigo).upper(), set()).add(parte.strip().upper())
    return {c: sorted(e, key=ciclico._ordem_endereco) for c, e in mapa.items()}


def ordem_por_endereco(linhas: list[dict]) -> list[dict]:
    """Na ordem de quem anda pelo estoque; sem endereco no fim."""
    return sorted(linhas, key=lambda l: (ciclico._ordem_endereco(l["enderecos"][0]) if l["enderecos"] else [(2, 0, "")],
                                         _txt(l["codigo"]).upper()))


def locais_visitados(inv: Inventario) -> set[str]:
    """Enderecos com alguma leitura na 1a contagem fisica, de qualquer item."""
    return {_txt(l).upper() for (l,) in db.session.query(Leitura.local).filter(
        Leitura.inventario_id == inv.id, Leitura.rodada == 2).distinct()}


def _msg_enderecos(faltam: list[dict], acao: str) -> str:
    locais = sorted({e for f in faltam for e in f["enderecos"]}, key=ciclico._ordem_endereco)
    return (f"{len(locais)} endereço(s) sem nenhuma leitura ({', '.join(locais[:10])}{'…' if len(locais) > 10 else ''}). "
            f"Conte o que estiver lá antes de {acao}.")


def sem_contagem_1a(inv: Inventario) -> list[dict]:
    """A contagem e' por endereco: o conferente conta o que esta' la' e o que
    nao esta' aparece em outro local. Trava so' endereco do GRV com saldo em
    que ninguem leu nada - esse ninguem foi ver."""
    enderecos, visitados = enderecos_grv(inv), locais_visitados(inv)
    linhas = []
    for i in Item.query.filter(Item.inventario_id == inv.id, Item.status == Item.STATUS_PENDENTE, *filtro_escopo(inv)):
        faltam = [e for e in enderecos.get(_txt(i.codigo_interno).upper(), []) if e not in visitados]
        if faltam:
            linhas.append({"codigo": i.codigo_interno, "lote": i.lote or "", "descricao": i.descricao or "", "enderecos": faltam})
    return ordem_por_endereco(linhas)


# Chaparia (16/12/2026, aprovado pelo auditor): item cujos locais comecam
# TODOS com "CH" fecha na 1a contagem fisica, sem 2a/3a. Item misto (achado
# ou esperado tambem fora de CH) segue a regra normal.
PREFIXO_CHAPARIA = "CH"
TEXTO_CHAPARIA = "Chaparia: sem 2ª contagem (aprovado pelo auditor)"


def eh_chaparia(locais) -> bool:
    locais = {_txt(l).upper() for l in (locais or ()) if _txt(l)}
    return bool(locais) and all(l.startswith(PREFIXO_CHAPARIA) for l in locais)


def fechar_chaparia(item: Item, locais, agora: datetime) -> None:
    """Fecha com a contagem que ja' esta' em contagem2: bateu = Confere;
    senao Divergencia confirmada (vale o contado)."""
    from ..models import InventarioGeralChaparia as Chaparia
    if _igual(item.contagem2, item.qtde_sistema):
        item.status, item.qtde_final = Item.STATUS_CONFERE, item.qtde_sistema
    else:
        item.status, item.qtde_final = Item.STATUS_DIVERGENCIA, item.contagem2
    if not Chaparia.query.filter_by(item_id=item.id).first():
        db.session.add(Chaparia(item_id=item.id, inventario_id=item.inventario_id,
                                locais=", ".join(sorted({_txt(l).upper() for l in locais}))[:500], fechado_em=agora))


def chaparia(inv: Inventario) -> dict[int, dict]:
    """{item_id: {locais, em}} das linhas fechadas pela regra da chaparia."""
    from ..models import InventarioGeralChaparia as Chaparia
    return {c.item_id: {"locais": c.locais, "em": c.fechado_em, "texto": TEXTO_CHAPARIA}
            for c in Chaparia.query.filter_by(inventario_id=inv.id)}


def _fechar_2a(item: Item, agora: datetime, esperados: dict[str, list[str]] | None = None) -> None:
    leituras = _leituras(item, 2)
    item.contagem2 = round(sum(l.quantidade for l in leituras), 6)
    item.contagem2_por, item.contagem2_em = _leitores(leituras) or None, agora
    locais = {l.local for l in leituras} | set((esperados or {}).get(_txt(item.codigo_interno).upper(), ()))
    if eh_chaparia(locais):
        fechar_chaparia(item, locais, agora)
        return
    item.status = Item.STATUS_AGUARDA_3A


def recontar(item: Item, usuario: str) -> Item:
    """Sem correspondencia: limpa a 2a e a 3a e o item volta pra 2a contagem.
    As leituras antigas ficam (outra recontagem) so' pra mostrar os locais."""
    _exigir_aberto(item.inventario)
    if item.status != Item.STATUS_SEM_CORRESPONDENCIA:
        raise ValueError("Só dá pra limpar e recontar um item sem correspondência entre as contagens.")
    for campo in ("contagem2", "contagem2_por", "contagem2_em", "contagem3", "contagem3_por", "contagem3_em", "qtde_final"):
        setattr(item, campo, None)
    item.status = Item.STATUS_PENDENTE
    item.recontagens = (item.recontagens or 0) + 1
    db.session.commit()
    return item


def locais_anteriores(item: Item) -> list[str]:
    """Onde procurar na contagem dirigida (sem quantidade - contagem cega):
    3a -> locais da 2a; recontagem -> locais da tentativa anterior."""
    if item.status == Item.STATUS_AGUARDA_3A:
        leituras = _leituras(item, 2)
    else:
        anterior = (item.recontagens or 0) - 1
        leituras = [l for l in item.leituras if l.recontagem == anterior]
    return sorted({l.local for l in leituras})


def _itens_com_leituras(inv: Inventario, status: str | None = None, so_escopo: bool = False,
                        com_fora: bool = False) -> list[Item]:
    """Linhas com as leituras carregadas de uma vez: item a item eram
    milhares de consultas e a tela levava segundos no MySQL."""
    q = Item.query.filter(Item.inventario_id == inv.id).options(selectinload(Item.leituras))
    if so_escopo:
        q = q.filter(*filtro_escopo(inv, com_fora))
    if status:
        q = q.filter(Item.status == status)
    return q.order_by(Item.id).all()


def itens_com_leituras(inv: Inventario, com_fora: bool = False) -> list[Item]:
    """Linhas da tela e do Excel (na Preparacao, so' as da simulacao).
    com_fora: inclui as tiradas da contagem (so' a tela, pra poder voltar)."""
    return _itens_com_leituras(inv, so_escopo=True, com_fora=com_fora)


def _leitura_da_rodada_atual():
    """Leitura que ainda vale: da recontagem atual do item e da rodada em que ele esta'."""
    return and_(
        Leitura.recontagem == Item.recontagens,
        or_(and_(Leitura.rodada == 2, Item.status == Item.STATUS_PENDENTE),
            and_(Leitura.rodada == 3, Item.status == Item.STATUS_AGUARDA_3A)),
    )


def resumo(inv: Inventario) -> dict:
    contagem = {s: 0 for s in (Item.STATUS_PENDENTE, Item.STATUS_AGUARDA_3A, Item.STATUS_CONFERE,
                               Item.STATUS_DIVERGENCIA, Item.STATUS_SEM_CORRESPONDENCIA)}
    for status, n in (db.session.query(Item.status, db.func.count(Item.id))
                      .filter(Item.inventario_id == inv.id, *filtro_escopo(inv)).group_by(Item.status)):
        contagem[status] = n
    contagem["total"] = sum(contagem.values())
    contagem["abertos"] = contagem[Item.STATUS_PENDENTE] + contagem[Item.STATUS_AGUARDA_3A] + contagem[Item.STATUS_SEM_CORRESPONDENCIA]
    # Linhas da 2a/3a em andamento que ja tem alguma leitura (andamento da rodada).
    lidas = dict(db.session.query(Leitura.rodada, db.func.count(db.distinct(Leitura.item_id)))
                 .join(Item, Leitura.item_id == Item.id)
                 .filter(Leitura.inventario_id == inv.id, _leitura_da_rodada_atual(), *filtro_escopo(inv))
                 .group_by(Leitura.rodada).all())
    contagem["lidas_2a"], contagem["lidas_3a"] = lidas.get(2, 0), lidas.get(3, 0)
    contagem["fora"] = db.session.query(db.func.count(ItemFora.id)).filter(ItemFora.inventario_id == inv.id).scalar() or 0
    contagem["sem_contabil"] = db.session.query(db.func.count(SemContabil.id)).filter(SemContabil.inventario_id == inv.id).scalar() or 0
    return contagem


def foto_em(inv: Inventario) -> datetime | None:
    row = db.session.query(RetratoGrv.foto_em).filter(RetratoGrv.inventario_id == inv.id).first()
    return row[0] if row else None


def dirigidos(inv: Inventario) -> list[Item]:
    """Linhas pra segunda contagem ou recontagem que nao estao na lista de
    ninguem. Item de lista transferida fica so' com o 2o conferente (todos
    verem o mesmo item fazia duas pessoas somarem), a nao ser que ele nao
    possa contar por ter lido na primeira."""
    itens = (Item.query.filter(Item.inventario_id == inv.id, Item.id.notin_(_ids_fora(inv)),
                              or_(Item.status == Item.STATUS_AGUARDA_3A,
                                  and_(Item.status == Item.STATUS_PENDENTE, Item.recontagens > 0)))
            .options(selectinload(Item.leituras)).order_by(Item.id).all())
    transferidas, leitores = _transferidas_por_codigo(distribuicoes(inv)), _leitores_2a(inv)

    def com_dono(item: Item) -> bool:
        codigo = _txt(item.codigo_interno).upper()
        if item.recontagens or codigo not in transferidas:
            return False
        nao_podem = _nao_podem_contar_2a_vez(codigo, leitores, transferidas)
        return any(com_quem(d).upper() not in nao_podem for d in transferidas[codigo])

    return [i for i in itens if not com_dono(i)]


def pode_contar_2a_vez(inv: Inventario, usuario: str):
    """Funcao item -> bool: se o usuario pode fazer a segunda contagem dele."""
    usuario, transferidas = _txt(usuario).upper(), _transferidas_por_codigo(distribuicoes(inv))

    def pode(item: Item) -> bool:
        if any(l.lido_por.upper() == usuario for l in _leituras(item, 2)):
            return False
        return bool(item.recontagens) or not any(
            d.conferente.upper() == usuario for d in transferidas.get(_txt(item.codigo_interno).upper(), []))
    return pode


def minhas_leituras(inv: Inventario, usuario: str) -> list[Leitura]:
    """Leituras do usuario na contagem em andamento (as que ele ainda pode excluir)."""
    return (Leitura.query.join(Item, Leitura.item_id == Item.id).options(contains_eager(Leitura.item))
            .filter(Leitura.inventario_id == inv.id, db.func.upper(Leitura.lido_por) == (usuario or "").upper(),
                    _leitura_da_rodada_atual())
            .order_by(Leitura.id.desc()).all())


def finalizar(inv: Inventario, usuario: str) -> Inventario:
    _exigir_aberto(inv)
    abertos = resumo(inv)["abertos"]
    if abertos:
        raise ValueError(f"Ainda há {abertos} item(ns) sem contagem encerrada (pendentes, aguardando 3ª ou sem correspondência).")
    inv.status = Inventario.STATUS_FINALIZADO
    inv.finalizado_em = agora_br()
    inv.finalizado_por = usuario
    db.session.commit()
    return inv


# ── Envio ao ERP (CPS) ─────────────────────────────────────────────────
def _payloads(inv: Inventario, inconsistentes: set[int], operador: str, rodada: int = 1,
              ja_aplicados: set[int] | None = None) -> tuple[list[dict], list[dict]]:
    """Agrupa as linhas por produto (lote: todos os lotes contados, total =
    soma). estoque_esperado/versao vem do PRINT da abertura: no inventario
    geral o estoque fica parado, entao o Sync so' pre-envia o que ja' tem,
    sem reler o ERP. Produto ja' gravado no ERP (rodada anterior) nao vai de
    novo. Devolve (payloads, recusados_pelo_sync)."""
    por_produto: dict[int, list[Item]] = {}
    # Simulacao: so' o que foi contado de verdade (o resto do estoque nao esta' nela).
    itens_envio = ([i for i in _itens_com_leituras(inv, so_escopo=True) if i.qtde_final is not None]
                   if eh_preparacao(inv) else Item.query.filter(Item.inventario_id == inv.id, *filtro_escopo(inv)).all())
    for item in itens_envio:
        if item.cod_produto not in (ja_aplicados or set()):
            por_produto.setdefault(item.cod_produto, []).append(item)
    linhas, recusados = [], []
    retrato = {p.cod_produto: p for p in Produto.query.filter_by(inventario_id=inv.id).all()}
    for cod, itens in sorted(por_produto.items()):
        antes = retrato.get(cod)
        if not antes:
            recusados.append({"cod_produto": cod, "motivo": "Produto sem saldo/versão no print da abertura."})
            continue
        # O CPS recusa (409) produto cujo estoque geral nao bate com a soma
        # dos depositos - e um recusado derruba o lote de 500 inteiro. Visto
        # em 584 dos 2.051 itens com saldo na leitura de 19/10/2026: separa
        # aqui pra o resto seguir, e a lista vai pra revisao no CPS.
        if cod in inconsistentes:
            recusados.append({"cod_produto": cod, "motivo": "Estoque geral do ERP difere da soma dos depósitos - revisar no CPS."})
            continue
        linha = {
            "cod_produto": cod,
            "estoque_esperado": antes.qtde_total,
            "versao": antes.versao,
            "qtde_inventariada": round(sum(i.qtde_final or 0 for i in itens), 6),
        }
        if com_lote(itens[0].tipo_controle):
            linha["lotes"] = [{"nome": i.lote, "qtde": round(i.qtde_final, 6)}
                              for i in itens if i.lote and (i.qtde_final or 0) > TOLERANCIA]
        linhas.append(linha)
    payloads = []
    for n, inicio in enumerate(range(0, len(linhas), MAX_PRODUTOS_POR_ENVIO), start=1):
        payloads.append({
            "referencia": _referencia(inv, rodada, n),
            "cod_empresa": cps.EMPRESA, "cod_deposito": cps.DEPOSITO, "operador": operador[:60],
            "itens": linhas[inicio:inicio + MAX_PRODUTOS_POR_ENVIO],
        })
    return payloads, recusados


def _registrar(inv, tipo, payload, usuario, status_http, resposta, status) -> Envio:
    envio = Envio(inventario_id=inv.id, tipo=tipo, referencia=payload["referencia"],
                  payload=json.dumps(payload, ensure_ascii=False), enviado_por=usuario,
                  http_status=status_http, status=status,
                  resposta=json.dumps(resposta, ensure_ascii=False) if not isinstance(resposta, str) else resposta)
    db.session.add(envio)
    return envio


# Cada "Simular" e' uma rodada; o Aplicar usa so' a rodada mais recente (uma
# simulacao refeita com menos lotes nao pode reaplicar um lote antigo). A 1a
# rodada mantem a referencia original; as seguintes levam -R<n>, pra nao
# reusar no CPS uma referencia ja' gravada.
_RE_RODADA = re.compile(r"-R(\d+)-\d+$")


def _referencia(inv: Inventario, rodada: int, lote: int) -> str:
    return f"SYNC-INVGERAL-{inv.id}-{lote:02d}" if rodada <= 1 else f"SYNC-INVGERAL-{inv.id}-R{rodada}-{lote:02d}"


def _rodada(referencia: str) -> int:
    m = _RE_RODADA.search(referencia or "")
    return int(m.group(1)) if m else 1


def rodada_atual(inv: Inventario) -> int | None:
    rodadas = [_rodada(e.referencia) for e in inv.envios if e.tipo == "simular"]
    return max(rodadas) if rodadas else None


def envios_da_rodada(inv: Inventario) -> dict[str, dict]:
    """{referencia: {"simulacao": Envio, "aplicacoes": [Envio...]}} da rodada atual."""
    rodada = rodada_atual(inv)
    lotes: dict[str, dict] = {}
    if rodada is None:
        return lotes
    for e in inv.envios:
        if _rodada(e.referencia) != rodada:
            continue
        lote = lotes.setdefault(e.referencia, {"simulacao": None, "aplicacoes": []})
        if e.tipo == "simular":
            lote["simulacao"] = e
        else:
            lote["aplicacoes"].append(e)
    return dict(sorted(lotes.items()))


def _lote_aplicado(lote: dict) -> bool:
    return any(a.status == "APLICADO" for a in lote["aplicacoes"])


def produtos_aplicados(inv: Inventario) -> set[int]:
    """cod_produto ja' gravados no CPS, em qualquer rodada."""
    feitos: set[int] = set()
    for e in inv.envios:
        if e.tipo == "aplicar" and e.status == "APLICADO":
            try:
                feitos.update(int(i["cod_produto"]) for i in json.loads(e.payload).get("itens") or [])
            except (ValueError, KeyError, TypeError):
                continue
    return feitos


def simular_envio(inv: Inventario, usuario: str) -> dict:
    """Monta os lotes de 500 com o print da abertura e chama /simular (nao grava)."""
    if inv.status != Inventario.STATUS_FINALIZADO:
        raise ValueError("Finalize o inventário (todas as contagens encerradas) antes de enviar ao ERP.")
    retrato_erp = RetratoErp.query.filter_by(inventario_id=inv.id).first()
    if not retrato_erp:
        # Inventario aberto antes do print guardar os inconsistentes: le o ERP
        # uma unica vez pra montar a lista; dai' em diante so' o print.
        retrato_erp = _gravar_inconsistentes(inv, cps.listar_deposito())
    inconsistentes = set(json.loads(retrato_erp.inconsistentes or "[]"))
    rodada = (rodada_atual(inv) or 0) + 1
    # Depois de uma aplicacao parcial, a rodada nova leva so' o que falta
    # gravar (com a versao atual - reaplicar o pacote velho daria 409 de novo).
    payloads, recusados = _payloads(inv, inconsistentes, usuario, rodada, produtos_aplicados(inv))
    # Retrato do que o Sync deixou de fora nesta rodada (aparece no painel de envio).
    Recusa.query.filter_by(inventario_id=inv.id).delete()
    retrato = {p.cod_produto: p for p in Produto.query.filter_by(inventario_id=inv.id).all()}
    for r in recusados:
        prod = retrato.get(r["cod_produto"])
        r["codigo_interno"] = prod.codigo_interno if prod else None
        db.session.add(Recusa(inventario_id=inv.id, cod_produto=r["cod_produto"], motivo=r["motivo"][:300],
                              codigo_interno=r["codigo_interno"], descricao=prod.descricao if prod else None,
                              simulado_em=agora_br()))
    if not payloads:
        # Marca a rodada mesmo sem lote: o Aplicar nao pode cair numa rodada antiga.
        vazio = {"referencia": _referencia(inv, rodada, 1), "itens": []}
        _registrar(inv, "simular", vazio, usuario, None, "Nenhum produto para enviar - todos ficaram fora (ver lista).",
                   "SEM_ITENS")
    resultados = []
    for payload in payloads:
        try:
            status_http, resposta = cps.simular(payload)
            status = (resposta or {}).get("status") if isinstance(resposta, dict) else None
        except cps.ErroApiInventario as exc:
            status_http, resposta, status = exc.status, exc.corpo or str(exc), "ERRO"
        _registrar(inv, "simular", payload, usuario, status_http, resposta, status or "ERRO")
        resultados.append({"referencia": payload["referencia"], "produtos": len(payload["itens"]),
                           "status": status or "ERRO", "http": status_http, "resposta": resposta})
    db.session.commit()
    return {"simulacoes": resultados, "recusados_pelo_sync": recusados}


def aplicar_envio(inv: Inventario, usuario: str) -> dict:
    """Grava no CPS reenviando EXATAMENTE os payloads simulados por ultimo
    (mesma referencia e versao - se cair no meio, repetir nao duplica)."""
    if eh_preparacao(inv):
        raise ValueError("Inventário de Preparação não grava no ERP.")
    if inv.status != Inventario.STATUS_FINALIZADO:
        raise ValueError("Só dá pra aplicar um inventário finalizado e ainda não enviado.")
    lotes = envios_da_rodada(inv)
    if not lotes:
        raise ValueError("Simule o envio antes de aplicar no ERP.")
    if all(l["simulacao"].status == "SEM_ITENS" for l in lotes.values()):
        raise ValueError("A última simulação não teve nenhum produto para enviar - veja os itens que ficaram de fora.")
    falhas = [r for r, l in lotes.items() if l["simulacao"].status != "SIMULADO_SEM_GRAVAR"]
    if falhas:
        raise ValueError(f"A simulação não passou em {len(falhas)} lote(s) de envio - revise o retorno antes de aplicar.")
    resultados, tudo_ok = [], True
    for referencia, lote in lotes.items():
        if _lote_aplicado(lote):  # reenvio depois de falha parcial: so' os pendentes
            continue
        payload = json.loads(lote["simulacao"].payload)
        try:
            status_http, resposta = cps.aplicar(payload)
            status = (resposta or {}).get("status") if isinstance(resposta, dict) else None
        except cps.ErroApiInventario as exc:
            status_http, resposta, status = exc.status, exc.corpo or str(exc), "ERRO"
        status = status or "ERRO"
        tudo_ok = tudo_ok and status == "APLICADO"
        _registrar(inv, "aplicar", payload, usuario, status_http, resposta, status)
        resultados.append({"referencia": referencia, "status": status, "http": status_http, "resposta": resposta})
    if tudo_ok:
        inv.status = Inventario.STATUS_ENVIADO
    db.session.commit()
    return {"aplicacoes": resultados, "concluido": tudo_ok}


def _retorno_por_produto(resposta) -> dict[int, list[str]]:
    """{cod_produto: [textos]} achados no retorno do CPS. O formato do erro
    nao e' documentado: procura qualquer objeto com cod_produto no JSON."""
    achados: dict[int, list[str]] = {}

    def andar(no):
        if isinstance(no, dict):
            cod = no.get("cod_produto")
            if cod is not None:
                try:
                    chave = int(cod)
                except (TypeError, ValueError):
                    chave = None
                resto = {k: v for k, v in no.items() if k != "cod_produto"}
                if chave is not None and resto:
                    achados.setdefault(chave, []).append(json.dumps(resto, ensure_ascii=False)[:2000])
            for v in no.values():
                andar(v)
        elif isinstance(no, list):
            for v in no:
                andar(v)
    andar(resposta)
    return achados


def excel_simulacao(inv: Inventario) -> bytes:
    """Excel da ultima rodada de envio (pedido 18/12/2026): lotes, produto a
    produto com o retorno do ERP, o que ficou fora e o retorno bruto."""
    from io import BytesIO

    from openpyxl import Workbook
    from openpyxl.styles import Font

    def ler(texto):
        try:
            return json.loads(texto) if texto else None
        except ValueError:
            return texto
    lotes = envios_da_rodada(inv)
    retrato = {p.cod_produto: p for p in Produto.query.filter_by(inventario_id=inv.id)}
    wb = Workbook()
    ws = wb.active
    ws.title = "Lotes"
    ws.append(["Lote", "Produtos", "Simulação", "HTTP", "Aplicação", "Retorno da simulação"])
    ws2 = wb.create_sheet("Produtos")
    ws2.append(["Lote", "Simulação do lote", "Cód. produto", "Código", "Descrição", "Un", "Saldo na abertura",
                "Qtde inventariada", "Diferença", "Versão", "Lotes", "Retorno do ERP para o produto"])
    ws4 = wb.create_sheet("Retorno bruto")
    ws4.append(["Lote", "Tipo", "HTTP", "Status", "Retorno"])
    for referencia, lote in lotes.items():
        sim = lote["simulacao"]
        apl = lote["aplicacoes"][-1] if lote["aplicacoes"] else None
        payload = ler(sim.payload) if sim else {}
        payload = payload if isinstance(payload, dict) else {}
        resposta = ler(sim.resposta) if sim else None
        por_produto = _retorno_por_produto(resposta)
        texto = resposta if isinstance(resposta, str) else json.dumps(resposta, ensure_ascii=False)
        ws.append([referencia, len(payload.get("itens") or []), sim.status if sim else "", sim.http_status if sim else None,
                   apl.status if apl else "", (texto or "")[:1000]])
        for it in payload.get("itens") or []:
            p = retrato.get(it.get("cod_produto"))
            esperado, contado = it.get("estoque_esperado"), it.get("qtde_inventariada")
            ws2.append([referencia, sim.status if sim else "", it.get("cod_produto"), p.codigo_interno if p else "",
                        p.descricao if p else "", p.unidade if p else "", esperado, contado,
                        round(contado - esperado, 6) if contado is not None and esperado is not None else None,
                        it.get("versao"), "; ".join(f"{l.get('nome')} ({l.get('qtde')})" for l in it.get("lotes") or []),
                        " | ".join(por_produto.get(it.get("cod_produto"), []))[:32000]])
        for e in [sim] + lote["aplicacoes"]:
            if e:
                bruto = e.resposta or ""
                # Celula do Excel aceita ~32 mil caracteres: retorno grande vai em pedacos.
                for k in range(0, max(len(bruto), 1), 30000):
                    ws4.append([referencia, e.tipo, e.http_status, e.status, bruto[k:k + 30000]])
    ws3 = wb.create_sheet("Fora do envio")
    ws3.append(["Cód. produto", "Código", "Descrição", "Motivo"])
    for r in Recusa.query.filter_by(inventario_id=inv.id).order_by(Recusa.codigo_interno):
        ws3.append([r.cod_produto, r.codigo_interno, r.descricao, r.motivo])
    for planilha in wb.worksheets:
        for c in planilha[1]:
            c.font = Font(bold=True)
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ── Encerramento e indicadores ─────────────────────────────────────────
def _custos_erp() -> dict:
    try:
        return erp.buscar_estoque_grv(forcar_atualizacao=True)
    except Exception as exc:  # bridge fora/sem config: nao encerra sem o financeiro
        raise ValueError(f"Não consegui ler o custo médio no ERP para calcular o financeiro ({exc}). Tente de novo.")


def encerrar(inv: Inventario, usuario: str) -> Resultado:
    """Fecha o inventario em qualquer fase (inclusive sem enviar ao ERP -
    inventario de teste). Congela custo e indicadores e libera abrir outro."""
    if inv.status in FECHADOS:
        raise ValueError(f"Este inventário já está {inv.status.lower()}.")
    estoque = _custos_erp()
    # Desconsiderado da contabilidade: ajustado no ERP, mas fora dos indicadores.
    sem = sem_contabilidade(inv)
    linhas = [i for i in _itens_com_leituras(inv, so_escopo=True) if i.id not in sem]
    concluidas = [i for i in linhas if i.status in (Item.STATUS_CONFERE, Item.STATUS_DIVERGENCIA)]
    custos, inicial, final, dif_abs, sem_custo = {}, 0.0, 0.0, 0.0, 0
    for item in concluidas:
        codigo = (item.codigo_interno or "").upper()
        if codigo not in custos:
            custos[codigo] = erp.custo_medio_para(codigo, "", estoque)
        custo = custos[codigo]
        if custo is None:
            sem_custo += 1
            continue
        inicial += item.qtde_sistema * custo
        final += (item.qtde_final or 0) * custo
        dif_abs += abs((item.qtde_final or 0) - item.qtde_sistema) * custo
    conferem = sum(1 for i in concluidas if i.status == Item.STATUS_CONFERE)
    resultado = Resultado(
        inventario_id=inv.id, encerrado_em=agora_br(), encerrado_por=usuario,
        enviado_ao_erp=inv.status == Inventario.STATUS_ENVIADO,
        linhas_total=len(linhas), linhas_contadas=len(concluidas), linhas_conferem=conferem,
        linhas_sem_custo=sem_custo, financeiro_inicial=round(inicial, 2), financeiro_final=round(final, 2),
        diferenca_absoluta=round(dif_abs, 2),
        acuracidade_itens=round(conferem / len(concluidas) * 100, 2) if concluidas else None,
        acuracidade_financeira=round(max(0.0, 1 - dif_abs / inicial) * 100, 2) if inicial > TOLERANCIA else None,
        custos=json.dumps(custos, ensure_ascii=False),
    )
    db.session.add(resultado)
    inv.status = Inventario.STATUS_ENCERRADO
    db.session.commit()
    return resultado


def historico() -> list[Inventario]:
    """Tela de Gestao: todos, o em andamento no topo junto com os fechados."""
    return Inventario.query.filter(Inventario.id.notin_(excluidos())).order_by(Inventario.id.desc()).all()


def excluidos():
    """Subquery dos ids tirados do historico."""
    return db.session.query(Exclusao.inventario_id)


def excluir(inv: Inventario, usuario: str) -> None:
    """Tira do historico (testes). So' cancelado ou encerrado sem nada
    aplicado no ERP; os dados ficam no banco (ver InventarioGeralExclusao)."""
    if inv.status not in FECHADOS:
        raise ValueError("Só dá para excluir inventário cancelado ou encerrado.")
    if aplicado_no_erp(inv):
        raise ValueError("Este inventário foi aplicado no ERP - não pode ser excluído.")
    if db.session.query(Exclusao.id).filter_by(inventario_id=inv.id).first():
        raise ValueError("Este inventário já foi excluído.")
    db.session.add(Exclusao(inventario_id=inv.id, excluido_por=usuario, excluido_em=agora_br()))
    db.session.commit()


def aplicado_no_erp(inv: Inventario) -> bool:
    """Algum lote de envio ja' foi gravado no CPS (mesmo que outro tenha
    falhado e o inventario continue Finalizado)."""
    return inv.status == Inventario.STATUS_ENVIADO or db.session.query(Envio.id).filter_by(
        inventario_id=inv.id, tipo="aplicar", status="APLICADO").first() is not None


def cancelar(inv: Inventario, motivo, usuario: str) -> Cancelamento:
    """Desiste do inventario antes de aplicar no ERP. Fica no historico como
    Cancelado (numero, linhas e leituras mantidos) e libera abrir outro."""
    if inv.status in FECHADOS:
        raise ValueError(f"Este inventário já está {inv.status.lower()}.")
    if aplicado_no_erp(inv):
        raise ValueError("O resultado já foi aplicado no ERP - não dá mais para cancelar. Encerre o inventário.")
    motivo = _txt(motivo)
    if not motivo:
        raise ValueError("Informe o motivo do cancelamento.")
    cancelamento = Cancelamento(inventario_id=inv.id, motivo=motivo[:2000], cancelado_por=usuario,
                                cancelado_em=agora_br())
    db.session.add(cancelamento)
    inv.status = Inventario.STATUS_CANCELADO
    db.session.commit()
    return cancelamento


# ── Distribuicao (molde do ciclico; so' orienta) ─────────────────────
def _chave(codigo, endereco) -> tuple[str, str]:
    return _txt(codigo).upper(), _txt(endereco).upper()


def opcoes_distribuicao(inv: Inventario) -> dict:
    """Filtros sao os do ciclico, lidos da foto do GRV tirada na abertura
    (o CPS nao tem familia/grupo/endereco)."""
    estoque, foto_em = foto_grv(inv)
    return {"familias": ciclico.opcoes_familias(estoque), "enderecos": ciclico.opcoes_enderecos(estoque),
            "ruas": ciclico.opcoes_ruas(estoque),
            "foto_em": foto_em.strftime("%d/%m/%Y %H:%M") if foto_em else None}


def _linhas_distribuidas(inv: Inventario) -> dict[tuple[str, str], str]:
    """{(codigo, endereco): conferente} das distribuicoes nao canceladas."""
    rows = (db.session.query(DistItem.codigo, DistItem.endereco, Distribuicao.conferente)
            .join(Distribuicao)
            .filter(Distribuicao.inventario_id == inv.id, Distribuicao.cancelado_em.is_(None)).all())
    return {_chave(c, e): conf for c, e, conf in rows}


def previa_distribuicao(inv: Inventario, criterio, familia, grupo, codigos_texto, endereco) -> dict:
    """Linhas do filtro; as que ja estao com alguem vem com o conferente e
    nao podem ser escolhidas de novo (cancele a distribuicao antes)."""
    criterio, familia, grupo, codigos, endereco = ciclico._validar_filtro(criterio, familia, grupo, codigos_texto, endereco)
    linhas, nao_encontrados = ciclico.montar_linhas(_estoque_da_foto(inv), criterio, familia, grupo, codigos, endereco)
    ja = _linhas_distribuidas(inv)
    for l in linhas:
        l["conferente_atual"] = ja.get(_chave(l["codigo"], l["endereco"]))
    return {"linhas": linhas, "nao_encontrados": nao_encontrados}


def distribuir(inv: Inventario, criterio, familia, grupo, codigos_texto, endereco, conferente: str,
               usuario: str, selecionados) -> dict:
    """Distribui so' as linhas escolhidas na previa, refeitas aqui contra o
    espelho: linha que saiu do filtro ou ja foi para outro fica de fora."""
    _exigir_aberto(inv)
    criterio, familia, grupo, codigos, endereco = ciclico._validar_filtro(criterio, familia, grupo, codigos_texto, endereco)
    conferente = _txt(conferente)
    if not conferente:
        raise ValueError("Escolha o conferente.")
    escolhidas = {_chave(x.get("codigo"), x.get("endereco")) for x in (selecionados or []) if isinstance(x, dict)}
    if not escolhidas:
        raise ValueError("Selecione ao menos um item.")
    linhas, _ = ciclico.montar_linhas(_estoque_da_foto(inv), criterio, familia, grupo, codigos, endereco)
    ja = _linhas_distribuidas(inv)
    novas = [l for l in linhas if _chave(l["codigo"], l["endereco"]) in escolhidas
             and _chave(l["codigo"], l["endereco"]) not in ja]
    if not novas:
        raise ValueError("Os itens selecionados não estão mais disponíveis: já foram para outro conferente ou saíram do filtro.")
    dist = Distribuicao(
        inventario_id=inv.id, criterio=criterio, conferente=conferente, criado_por=usuario, criado_em=agora_br(),
        familia=(familia or None) if criterio in {"familia", "familia_grupo"} else None,
        grupo=(grupo or None) if criterio in {"grupo", "familia_grupo"} else None,
        codigos="\n".join(codigos) if criterio == "codigo" else None,
        endereco=endereco[:120] if criterio in {"endereco", "rua"} else None,
    )
    for l in novas:
        dist.itens.append(DistItem(codigo=l["codigo"][:60], descricao=l["descricao"][:300],
                                   unidade=l["unidade"][:20], endereco=l["endereco"][:120]))
    db.session.add(dist)
    db.session.commit()
    return {"distribuicao": dist, "total": len(novas), "fora": len(escolhidas) - len(novas)}


def _listas_do_codigo(inv: Inventario, codigo: str) -> list[Distribuicao]:
    ids = db.session.query(DistItem.distribuicao_id).filter(db.func.upper(DistItem.codigo) == codigo)
    return Distribuicao.query.filter(Distribuicao.inventario_id == inv.id, Distribuicao.cancelado_em.is_(None),
                                     Distribuicao.id.in_(ids)).all()


def codigos_na_primeira(inv: Inventario) -> set[str]:
    """Codigos com alguma lista que ainda nao foi transferida."""
    return {_txt(l.codigo).upper() for d in distribuicoes(inv) if not d.cancelado_em and not d.transferencias
            for l in d.itens}


def previa_transferencia(dist: Distribuicao, para: str) -> dict:
    """O que o gestor precisa saber antes: linhas sem leitura e itens que o
    2o conferente nao pode contar porque ja leu na primeira."""
    inv, para = dist.inventario, _txt(para).upper()
    codigos = {_txt(l.codigo).upper() for l in dist.itens}
    lidos = {} if dist.transferencias else locais_lidos(inv)
    nao_lidos = 0 if dist.transferencias else sum(1 for l in dist.itens if not linha_lida(l, lidos))
    ja_leu = {_txt(c).upper() for (c,) in (
        db.session.query(Item.codigo_interno).join(Leitura, Leitura.item_id == Item.id)
        .filter(Leitura.inventario_id == inv.id, Leitura.rodada == 2, Leitura.recontagem == Item.recontagens,
                db.func.upper(Leitura.lido_por) == para).distinct())} & codigos
    # Endereco da lista em que ninguem leu nada trava a transferencia (o
    # material que nao esta' no endereco nao trava: aparece em outro local).
    # So' linha de item ainda na 1a; codigo sem saldo no sistema fica de fora.
    pendentes = set() if dist.transferencias else {_txt(c).upper() for (c,) in db.session.query(Item.codigo_interno).filter(
        Item.inventario_id == inv.id, Item.status == Item.STATUS_PENDENTE)}
    visitados = locais_visitados(inv) if pendentes else set()
    sem_leitura = ordem_por_endereco([
        {"codigo": l.codigo, "lote": "", "descricao": l.descricao or "", "enderecos": [_txt(l.endereco).upper()]}
        for l in dist.itens if _txt(l.codigo).upper() in pendentes and _txt(l.endereco)
        and _txt(l.endereco).upper() not in visitados])
    return {"nao_lidos": nao_lidos, "ja_leu": sorted(ja_leu), "sem_leitura": sem_leitura}


def transferir(dist: Distribuicao, para: str, usuario: str) -> Transferencia:
    """Fim da primeira contagem da lista: passa para o 2o conferente. Encerra
    a 2a dos codigos que nao estao em nenhuma outra lista em andamento. Lista
    ja transferida: so' troca o 2o conferente."""
    inv, para = dist.inventario, _txt(para)
    _exigir_aberto(inv)
    if dist.cancelado_em:
        raise ValueError("Distribuição cancelada - não dá para transferir.")
    if not para:
        raise ValueError("Escolha o 2º conferente.")
    if para.upper() == dist.conferente.upper():
        raise ValueError(f"{dist.conferente} fez a primeira contagem - escolha outra pessoa para a segunda.")
    if dist.transferencias and dist.transferencias[-1].para.upper() == para.upper():
        raise ValueError(f"A lista já está com {para}.")
    primeira_vez, agora, previa = not dist.transferencias, agora_br(), previa_transferencia(dist, para)
    if previa["sem_leitura"]:
        raise ValueError(_msg_enderecos(previa["sem_leitura"], "transferir"))
    transferencia = Transferencia(
        de=dist.transferencias[-1].para if dist.transferencias else dist.conferente, para=para,
        nao_lidos=previa["nao_lidos"], transferido_por=usuario, transferido_em=agora)
    dist.transferencias.append(transferencia)
    db.session.flush()
    if primeira_vez:
        fechar = {_txt(l.codigo).upper() for l in dist.itens} - codigos_na_primeira(inv)
        esperados = enderecos_grv(inv)
        for item in _itens_com_leituras(inv, Item.STATUS_PENDENTE):
            if not item.recontagens and _txt(item.codigo_interno).upper() in fechar:
                _fechar_2a(item, agora, esperados)
    db.session.commit()
    return transferencia


def com_quem(dist: Distribuicao) -> str:
    return dist.transferencias[-1].para if dist.transferencias else dist.conferente


def cancelar_distribuicao(dist: Distribuicao, usuario: str) -> None:
    """As linhas saem da lista do conferente e podem ser distribuidas de novo.
    Leitura ja feita nao muda."""
    _exigir_aberto(dist.inventario)
    if dist.transferencias:
        raise ValueError("A lista já foi transferida - a primeira contagem dela está encerrada. Troque o 2º conferente, se precisar.")
    if dist.cancelado_em:
        raise ValueError("Distribuição já cancelada.")
    dist.cancelado_em, dist.cancelado_por = agora_br(), usuario
    db.session.commit()


def distribuicoes(inv: Inventario) -> list[Distribuicao]:
    return (Distribuicao.query.filter_by(inventario_id=inv.id)
            .options(selectinload(Distribuicao.itens), selectinload(Distribuicao.transferencias))
            .order_by(Distribuicao.id.desc()).all())


def numeros_distribuicao(inv: Inventario) -> dict[int, str]:
    """D01, D02... pela ordem dentro do inventario (calculado, nao gravado)."""
    ids = [i for (i,) in db.session.query(Distribuicao.id).filter_by(inventario_id=inv.id).order_by(Distribuicao.id)]
    return {i: f"D{n:02d}" for n, i in enumerate(ids, start=1)}


def locais_lidos(inv: Inventario, usuario: str | None = None, desde: datetime | None = None,
                 ate: datetime | None = None) -> dict[str, set[str]]:
    """{codigo: {locais}} com leitura no inventario (de todos ou so' do
    usuario). desde/ate: antes ou depois da transferencia da lista."""
    q = (db.session.query(Item.codigo_interno, Leitura.local)
         .join(Leitura, Leitura.item_id == Item.id)
         .filter(Leitura.inventario_id == inv.id))
    if usuario:
        q = q.filter(db.func.upper(Leitura.lido_por) == usuario.upper())
    if desde:
        q = q.filter(Leitura.lido_em >= desde)
    if ate:
        q = q.filter(Leitura.lido_em < ate)
    lidos: dict[str, set[str]] = {}
    for codigo, local in q.distinct():
        lidos.setdefault(_txt(codigo).upper(), set()).add(_txt(local).upper())
    return lidos


def codigos_encerrados(inv: Inventario) -> set[str]:
    """Codigos sem nenhuma linha esperando a 2a contagem (da lista do
    conferente, nao da' mais pra ler; 3a e recontagem vao por "Contar de novo")."""
    encerrado: dict[str, bool] = {}
    for codigo, status, recontagens in (db.session.query(Item.codigo_interno, Item.status, Item.recontagens)
                                        .filter(Item.inventario_id == inv.id)):
        chave = _txt(codigo).upper()
        pendente = status == Item.STATUS_PENDENTE and not recontagens
        encerrado[chave] = encerrado.get(chave, True) and not pendente
    return {c for c, fim in encerrado.items() if fim}


def linha_lida(linha: DistItem, lidos: dict[str, set[str]]) -> bool:
    """Lida = o codigo tem leitura no endereco (codigo sem endereco: em qualquer local)."""
    locais = lidos.get(_txt(linha.codigo).upper())
    return bool(locais) and (not linha.endereco or _txt(linha.endereco).upper() in locais)


def lidos_da_lista(inv: Inventario, dist: Distribuicao, usuario: str | None = None) -> dict[str, set[str]]:
    """Leituras da fase em que a lista esta' (a segunda conta so' as de depois da transferencia)."""
    return locais_lidos(inv, usuario, desde=dist.transferencias[0].transferido_em if dist.transferencias else None)


def _leitores_2a(inv: Inventario) -> dict[str, set[str]]:
    """{codigo: {quem leu na 2a que vale}}."""
    leitores: dict[str, set[str]] = {}
    for codigo, por in (db.session.query(Item.codigo_interno, Leitura.lido_por).join(Leitura, Leitura.item_id == Item.id)
                        .filter(Leitura.inventario_id == inv.id, Leitura.rodada == 2, Leitura.recontagem == Item.recontagens)
                        .distinct()):
        leitores.setdefault(_txt(codigo).upper(), set()).add(_txt(por).upper())
    return leitores


def _transferidas_por_codigo(dists: list[Distribuicao]) -> dict[str, list[Distribuicao]]:
    por_codigo: dict[str, list[Distribuicao]] = {}
    for d in dists:
        if d.transferencias and not d.cancelado_em:
            for codigo in {_txt(l.codigo).upper() for l in d.itens}:
                por_codigo.setdefault(codigo, []).append(d)
    return por_codigo


def _nao_podem_contar_2a_vez(codigo: str, leitores: dict, transferidas: dict) -> set[str]:
    return leitores.get(codigo, set()) | {d.conferente.upper() for d in transferidas.get(codigo, [])}


def minha_lista(inv: Inventario, usuario: str) -> list[dict]:
    """Linhas das listas que estao comigo: na primeira contagem (as que recebi)
    ou na segunda (as que o gestor transferiu pra mim). So' as minhas
    leituras marcam como lida (contagem cega)."""
    usuario = _txt(usuario).upper()
    dists = [d for d in distribuicoes(inv) if not d.cancelado_em]
    primeira = {_txt(l.codigo).upper() for d in dists if not d.transferencias for l in d.itens}
    transferidas, leitores, fechados = _transferidas_por_codigo(dists), _leitores_2a(inv), codigos_encerrados(inv)
    vivos = {_txt(c).upper() for (c,) in db.session.query(Item.codigo_interno).filter(
        Item.inventario_id == inv.id, Item.status.in_((Item.STATUS_PENDENTE, Item.STATUS_AGUARDA_3A))).distinct()}
    com_item = {_txt(c).upper() for (c,) in db.session.query(Item.codigo_interno).filter_by(inventario_id=inv.id).distinct()}
    linhas = []
    for d in dists:
        if com_quem(d).upper() != usuario:
            continue
        segunda, lidos = bool(d.transferencias), lidos_da_lista(inv, d, usuario)
        for l in d.itens:
            codigo = _txt(l.codigo).upper()
            linhas.append({
                "codigo": l.codigo, "descricao": l.descricao, "unidade": l.unidade, "endereco": l.endereco,
                "segunda": segunda, "lida": linha_lida(l, lidos),
                "encerrada": (codigo in com_item and codigo not in vivos) if segunda else codigo in fechados,
                # Outra lista com o mesmo codigo ainda na primeira contagem: espera.
                "aguardando": segunda and codigo in primeira,
                "outra_pessoa": segunda and usuario in _nao_podem_contar_2a_vez(codigo, leitores, transferidas),
            })
    return sorted(linhas, key=lambda x: (x["endereco"], x["codigo"]))
