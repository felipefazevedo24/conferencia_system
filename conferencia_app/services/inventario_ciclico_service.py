"""Inventario ciclico dirigido - regras (definidas pela Logistica em 04/11/2026).

  - O gestor distribui por codigo, familia, grupo, familia + grupo ou
    endereco do GRV para um conferente. A lista e' congelada na hora: uma linha por codigo +
    endereco, com ou sem saldo (item zerado no sistema pode estar no fisico -
    pedido da Logistica em 04/11/2026). Linha que ja esta em outra
    distribuicao em aberto nao entra de novo.
  - 1a contagem (conferente, cega): bateu com o GRV -> Confere; nao bateu ->
    Divergente na 1a, e o gestor libera a 2a.
  - 2a contagem (outro conferente, cega, escolhido pelo gestor ao liberar):
    bateu -> Confere; nao bateu -> Aguardando 3a.
  - 3a contagem (gestor, que nao pode ter feito a 1a nem a 2a): bateu ->
    Confere; nao bateu -> Divergencia confirmada e abre o ajuste normal
    (Ajuste de Estoque). Quem conta de novo e' sempre outra pessoa
    (pedido da Logistica em 19/11/2026).
  - Divergente na 1a ou aguardando a 3a, o gestor pode pular a recontagem e
    mandar direto pro ajuste com a ultima contagem do conferente.
  - Ajuste aberto pelo ciclico ja foi validado pelo gestor: se ele tem a
    permissao de Validacao de Suprimentos, o ajuste pula essa etapa e entra
    em Emissao do Formulario (pedido da Logistica em 04/11/2026).
  - Cada rodada compara com o saldo do GRV no momento dela. Linha fechada
    vira uma LogisticaInventarioInicial, igual a contagem avulsa.
"""
from __future__ import annotations

import math
import re
from datetime import timedelta

from sqlalchemy import and_, func, or_

from ..extensions import db
from ..models import (
    InventarioCiclicoDistribuicao as Distribuicao,
    InventarioCiclicoItem as Item,
    LogisticaInventarioAjuste,
    LogisticaInventarioInicial,
)
from ..auth import has_permission
from ..tempo import agora_br
from flask import current_app, has_request_context, request

from . import erp_estoque_service as erp
from . import teams_service
from . import estoque_espelho_service as espelho
from . import logistica_inventario_ajuste_service as ajuste_svc

CRITERIOS = {
    "codigo": "Código",
    "familia": "Família",
    "grupo": "Grupo",
    "familia_grupo": "Família + grupo",
    "endereco": "Endereço",
    "rua": "Depósito + rua + prateleira",
}
# Endereco do GRV e' deposito-rua-prateleira-...: AL-PB-01-02, CH-RA-04-00, EX-07-01. Os
# demais (PRATELEIRA-03, ARMARIO-05...) vao pro deposito OUTROS (ver ruas_do_endereco).
DEPOSITOS = ("AL", "CH", "EX")
OUTROS = "OUTROS"
STATUS_FECHADOS = {Item.STATUS_CONFERE, Item.STATUS_AJUSTE, Item.STATUS_MANTIDA, Item.STATUS_CANCELADO}
STATUS_CONFERENTE = {Item.STATUS_AGUARDA_1A: 1, Item.STATUS_AGUARDA_2A: 2}
MOTIVO = "Inventário Cíclico"
PERM_VALIDACAO_SUPRIMENTOS = "PAGE_LOGISTICA_INVENTARIO_VALIDACAO"
# Codigo contado ha menos que isso: avulso e distribuicao pedem confirmacao
# antes de contar de novo.
DIAS_CONTAGEM_RECENTE = 15


def contagens_recentes(codigos) -> dict[str, LogisticaInventarioInicial]:
    """Ultima contagem (avulsa ou ciclica) de cada codigo nos ultimos
    DIAS_CONTAGEM_RECENTE dias, em qualquer local. Chave: codigo em maiusculas."""
    chaves = sorted({str(c or "").strip().upper() for c in codigos or [] if str(c or "").strip()})
    limite = agora_br() - timedelta(days=DIAS_CONTAGEM_RECENTE)
    ultimas: dict[str, LogisticaInventarioInicial] = {}
    # Em blocos: familia inteira pode ter milhares de codigos.
    for i in range(0, len(chaves), 500):
        rows = (
            LogisticaInventarioInicial.query
            .filter(
                func.upper(LogisticaInventarioInicial.codigo_produto).in_(chaves[i:i + 500]),
                LogisticaInventarioInicial.criado_em >= limite,
            )
            .order_by(LogisticaInventarioInicial.criado_em.desc())
            .all()
        )
        for row in rows:
            ultimas.setdefault(row.codigo_produto.strip().upper(), row)
    return ultimas


def numero(dist: Distribuicao) -> str:
    return f"IC-{dist.id:04d}"


def _norm(valor) -> str:
    return re.sub(r"\s+", " ", str(valor or "")).strip().upper()


def _ordem_grupo(codigo: str):
    return (0, int(codigo)) if codigo.isdigit() else (1, codigo)


def opcoes_familias(estoque: dict) -> dict[str, list[dict]]:
    """{familia: [{codigo, nome}]} de tudo que existe no GRV, para os filtros.
    O filtro e' pelo codigo do grupo (o nome se repete entre familias)."""
    mapa: dict[str, dict[str, str]] = {}
    for item in (estoque.get("por_codigo") or {}).values():
        familia = str(item.get("familia") or "").strip()
        if not familia:
            continue
        grupos = mapa.setdefault(familia, {})
        grupo = str(item.get("grupo") or "").strip()
        if grupo:
            grupos[grupo] = str(item.get("grupo_nome") or "").strip() or grupos.get(grupo, "")
    return {
        f: [{"codigo": g, "nome": grupos[g]} for g in sorted(grupos, key=_ordem_grupo)]
        for f, grupos in sorted(mapa.items())
    }


def opcoes_enderecos(estoque: dict) -> list[str]:
    """Enderecos que existem no GRV, para o filtro por endereco."""
    return sorted({
        local for item in (estoque.get("por_codigo") or {}).values()
        for local in (item.get("localizacoes") or []) if local
    })


def ruas_do_endereco(endereco: str) -> dict[str, set[str]]:
    """{rua: prateleiras}: {"AL-PB": {"AL-PB-01"}} de "AL-PB-01-02". Em
    "AL-BI-A10" a prateleira e' a letra (o GRV tem tambem "AL-BI-A-01").
    Produto em dois lugares vem num endereco so' ("AL-PA-05-02;AL-PD-03-02")
    e pertence aos dois. Fora do padrao (PRATELEIRA-03): a rua e' a primeira
    palavra e a prateleira o endereco inteiro - senao nao aparece pra distribuir."""
    ruas: dict[str, set[str]] = {}
    for parte in re.split(r"[;,]", _norm(endereco)):
        parte = parte.strip()
        pedacos = [p.strip() for p in parte.split("-")]
        if len(pedacos) < 3 or pedacos[0] not in DEPOSITOS or not pedacos[1] or not pedacos[2]:
            rua = re.split(r"[-\s]+", parte)[0]
            if rua:
                ruas.setdefault(rua, set()).update({parte} if parte != rua else set())
            continue
        rua, prateleira = f"{pedacos[0]}-{pedacos[1]}", pedacos[2]
        letra = re.fullmatch(r"([A-Z]+)\d+", prateleira)
        if letra and len(pedacos) == 3:
            prateleira = letra.group(1)
        ruas.setdefault(rua, set()).add(f"{rua}-{prateleira}")
    return ruas


def _na_rua(endereco: str, alvo: str) -> bool:
    """alvo: a rua inteira (AL-PB) ou uma prateleira dela (AL-PB-01)."""
    ruas = ruas_do_endereco(endereco)
    return alvo in ruas or any(alvo in prateleiras for prateleiras in ruas.values())


def opcoes_ruas(estoque: dict) -> list[dict]:
    """[{deposito, ruas: [{valor, rotulo, prateleiras: [{valor, rotulo}]}]}] com
    a quantidade de itens. O valor leva o caminho todo (AL-PB, AL-PB-01): a
    mesma rua ou prateleira pode existir em mais de um lugar."""
    totais: dict[str, int] = {}
    prateleiras: dict[str, set[str]] = {}
    for item in (estoque.get("por_codigo") or {}).values():
        for local in set(item.get("localizacoes") or []):
            for rua, prats in ruas_do_endereco(local).items():
                prateleiras.setdefault(rua, set()).update(prats)
                for chave in {rua, *prats}:
                    totais[chave] = totais.get(chave, 0) + 1

    def opcao(valor: str, prefixo: str) -> dict:
        n = totais[valor]
        rotulo = valor[len(prefixo):].lstrip("- ") if valor.startswith(prefixo) else valor
        return {"valor": valor, "rotulo": f"{rotulo or valor} ({n} {'item' if n == 1 else 'itens'})"}

    grupos, padrao = [], set()
    for deposito in DEPOSITOS + (OUTROS,):
        if deposito == OUTROS:
            ruas = sorted((r for r in prateleiras if r not in padrao), key=_ordem_endereco)
        else:
            ruas = sorted(r for r in prateleiras if r.startswith(f"{deposito}-"))
            padrao.update(ruas)
        if ruas:
            prefixo = "" if deposito == OUTROS else f"{deposito}-"
            grupos.append({"deposito": deposito, "ruas": [
                {**opcao(r, prefixo), "prateleiras": [opcao(p, r) for p in sorted(prateleiras[r], key=_ordem_endereco)]}
                for r in ruas]})
    return grupos


def _ordem_endereco(endereco: str) -> list:
    """Ordem de quem anda pela rua: A2 vem antes de A10."""
    return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.findall(r"\d+|\D+", _norm(endereco))]


def _codigos_do_texto(texto: str) -> list[str]:
    vistos, codigos = set(), []
    for parte in re.split(r"[\s,;]+", str(texto or "")):
        codigo = parte.strip().upper()
        if codigo and codigo not in vistos:
            vistos.add(codigo)
            codigos.append(codigo)
    return codigos


def _linhas_do_codigo(codigo: str, agregado: dict, estoque: dict) -> list[dict]:
    base = {
        "codigo": codigo,
        "descricao": str(agregado.get("item") or "").strip(),
        "unidade": str(agregado.get("unidade") or "UN").strip().upper() or "UN",
    }
    linhas = []
    for local in sorted(set(agregado.get("localizacoes") or [])):
        bruto = (estoque.get("por_local") or {}).get(f"{codigo}|{local}") or {}
        linhas.append({**base, "endereco": local, "saldo": float(bruto.get("qtde_total") or 0)})
    # Codigo sem localizacao no GRV: conta o total, sem endereco.
    if not agregado.get("localizacoes"):
        linhas.append({**base, "endereco": "", "saldo": float(agregado.get("qtde_total") or 0)})
    return linhas


def montar_linhas(estoque: dict, criterio: str, familia: str, grupo: str, codigos: list[str],
                  endereco: str = "") -> tuple[list[dict], list[str]]:
    """Linhas a contar e codigos digitados que nao existem no GRV."""
    por_codigo = estoque.get("por_codigo") or {}
    linhas, nao_encontrados = [], []
    if criterio == "endereco":
        # So' a linha daquele endereco: o mesmo codigo em outros enderecos fica de fora.
        endereco_n = _norm(endereco)
        for codigo in sorted(por_codigo):
            linhas.extend(l for l in _linhas_do_codigo(codigo, por_codigo[codigo], estoque)
                          if l["endereco"] and _norm(l["endereco"]) == endereco_n)
        return linhas, nao_encontrados
    if criterio == "rua":
        rua = _norm(endereco)
        for codigo in sorted(por_codigo):
            linhas.extend(l for l in _linhas_do_codigo(codigo, por_codigo[codigo], estoque)
                          if _na_rua(l["endereco"], rua))
        return sorted(linhas, key=lambda l: (_ordem_endereco(l["endereco"]), l["codigo"])), nao_encontrados
    if criterio == "codigo":
        for codigo in codigos:
            agregado = por_codigo.get(codigo)
            if agregado is None:
                nao_encontrados.append(codigo)
                continue
            linhas.extend(_linhas_do_codigo(codigo, agregado, estoque))
        return linhas, nao_encontrados

    familia_n, grupo_n = _norm(familia), _norm(grupo)
    for codigo in sorted(por_codigo):
        agregado = por_codigo[codigo]
        if criterio in {"familia", "familia_grupo"} and _norm(agregado.get("familia")) != familia_n:
            continue
        if criterio in {"grupo", "familia_grupo"} and _norm(agregado.get("grupo")) != grupo_n:
            continue
        linhas.extend(_linhas_do_codigo(codigo, agregado, estoque))
    return linhas, nao_encontrados


def _chaves_em_aberto() -> set[tuple[str, str]]:
    rows = (
        db.session.query(Item.codigo, Item.endereco)
        .join(Distribuicao)
        .filter(Item.status.notin_(STATUS_FECHADOS), Distribuicao.cancelado_em.is_(None))
        .all()
    )
    return {(c, e or "") for c, e in rows}


def _validar_filtro(criterio: str, familia: str, grupo: str, codigos_texto: str,
                    endereco: str = "") -> tuple[str, str, str, list[str], str]:
    criterio = str(criterio or "").strip()
    if criterio not in CRITERIOS:
        raise ValueError("Escolha como distribuir: código, família, grupo, família + grupo, endereço ou depósito + rua + prateleira.")
    familia, grupo, endereco = str(familia or "").strip(), str(grupo or "").strip(), str(endereco or "").strip()
    codigos = _codigos_do_texto(codigos_texto)
    if criterio == "codigo" and not codigos:
        raise ValueError("Informe ao menos um código.")
    if criterio in {"familia", "familia_grupo"} and not familia:
        raise ValueError("Escolha a família.")
    if criterio in {"grupo", "familia_grupo"} and not grupo:
        raise ValueError("Escolha o grupo.")
    if criterio == "endereco" and not endereco:
        raise ValueError("Escolha o endereço.")
    if criterio == "rua" and not endereco:
        raise ValueError("Escolha o depósito e a rua.")
    return criterio, familia, grupo, codigos, endereco


def _estoque() -> dict:
    """Listas saem do espelho (abre na hora); o saldo da contagem, nao."""
    estoque = espelho.carregar()
    if not estoque.get("por_codigo"):
        raise ValueError("O estoque do GRV ainda não foi carregado. Clique em \"Atualizar agora\" e aguarde.")
    return estoque


def previa(criterio: str, familia: str, grupo: str, codigos_texto: str, endereco: str = "") -> dict:
    """Linhas do filtro para o gestor escolher; as que ja estao em outra
    distribuicao aberta vem marcadas e nao podem ser escolhidas."""
    criterio, familia, grupo, codigos, endereco = _validar_filtro(criterio, familia, grupo, codigos_texto, endereco)
    linhas, nao_encontrados = montar_linhas(_estoque(), criterio, familia, grupo, codigos, endereco)
    em_aberto = _chaves_em_aberto()
    recentes = contagens_recentes(l["codigo"] for l in linhas)
    for l in linhas:
        l["em_aberto"] = (l["codigo"], l["endereco"]) in em_aberto
        recente = recentes.get(str(l["codigo"]).strip().upper())
        l["contado_em"] = recente.criado_em.strftime("%d/%m/%Y") if recente else None
        l["contado_por"] = recente.criado_por if recente else None
    return {"linhas": linhas, "nao_encontrados": nao_encontrados}


def distribuir(criterio: str, familia: str, grupo: str, codigos_texto: str, conferente: str,
               usuario: str, selecionados: list, endereco: str = "") -> dict:
    """Distribui so' as linhas escolhidas na previa. A lista e' refeita aqui
    contra o GRV: linha que saiu do filtro ou entrou em outra distribuicao
    no meio do caminho fica de fora."""
    criterio, familia, grupo, codigos, endereco = _validar_filtro(criterio, familia, grupo, codigos_texto, endereco)
    conferente = str(conferente or "").strip()
    if not conferente:
        raise ValueError("Escolha o conferente.")
    escolhidas = {
        (str(x.get("codigo") or "").strip().upper(), str(x.get("endereco") or "").strip().upper())
        for x in (selecionados or []) if isinstance(x, dict)
    }
    if not escolhidas:
        raise ValueError("Selecione ao menos um item.")

    linhas, _ = montar_linhas(_estoque(), criterio, familia, grupo, codigos, endereco)
    em_aberto = _chaves_em_aberto()
    novas = [l for l in linhas if (l["codigo"], l["endereco"]) in escolhidas and (l["codigo"], l["endereco"]) not in em_aberto]
    if not novas:
        raise ValueError("Os itens selecionados não estão mais disponíveis: já entraram em outra distribuição ou saíram do filtro.")

    dist = Distribuicao(
        criterio=criterio,
        familia=(familia or None) if criterio in {"familia", "familia_grupo"} else None,
        grupo=(grupo or None) if criterio in {"grupo", "familia_grupo"} else None,
        codigos="\n".join(codigos) if criterio == "codigo" else None,
        endereco=endereco[:120] if criterio in {"endereco", "rua"} else None,
        conferente=conferente,
        criado_por=usuario,
        criado_em=agora_br(),
    )
    for l in novas:
        dist.itens.append(Item(codigo=l["codigo"], descricao=l["descricao"][:300], unidade=l["unidade"][:20],
                               endereco=l["endereco"][:120], status=Item.STATUS_AGUARDA_1A))
    db.session.add(dist)
    db.session.commit()
    return {"distribuicao": dist, "total": len(novas), "fora": len(escolhidas) - len(novas)}


def _conferente_da_rodada(item: Item) -> str:
    if item.status == Item.STATUS_AGUARDA_2A:
        return item.conferente2 or item.distribuicao.conferente
    return item.distribuicao.conferente


def itens_do_conferente(username: str) -> list[Item]:
    return (
        Item.query.join(Distribuicao)
        .filter(
            Distribuicao.cancelado_em.is_(None),
            or_(
                and_(Item.status == Item.STATUS_AGUARDA_1A, Distribuicao.conferente == username),
                and_(Item.status == Item.STATUS_AGUARDA_2A,
                     func.coalesce(Item.conferente2, Distribuicao.conferente) == username),
            ),
        )
        .order_by(Item.endereco, Item.codigo)
        .all()
    )


def _quantidade(valor) -> float:
    try:
        qtd = float(str(valor).replace(",", "."))
    except (TypeError, ValueError):
        raise ValueError("Quantidade inválida.") from None
    if not math.isfinite(qtd) or qtd < 0:
        raise ValueError("Quantidade inválida.")
    return qtd


def _saldo_grv(item: Item) -> tuple[float, float | None, dict]:
    """Saldo do momento, so' daquele codigo. Bridge ainda sem o endpoint:
    cai no estoque inteiro (cache de 5 min, igual a contagem avulsa)."""
    try:
        try:
            estoque = erp.buscar_estoque_produtos_grv([item.codigo])
        except LookupError:
            estoque = erp.buscar_estoque_grv()
    except Exception as exc:  # noqa: BLE001
        raise ValueError("Não deu para consultar o saldo no GRV agora. Tente de novo em instantes.") from exc
    # Codigo que saiu do GRV conta como saldo zero: o contado e' a divergencia.
    qtde = erp.qtde_grv_para(item.codigo, item.endereco, estoque)
    custo = erp.custo_medio_para(item.codigo, item.endereco, estoque)
    return float(qtde or 0), custo, estoque


def _bate(qtd: float, grv: float) -> bool:
    return abs(qtd - grv) <= ajuste_svc.TOLERANCIA_DIVERGENCIA


def _link_ajustes() -> str:
    base = str(current_app.config.get("PUBLIC_BASE_URL") or "").strip().rstrip("/")
    if not base and has_request_context():
        base = request.url_root.rstrip("/")
    return f"{base}/logistica/inventario?aba=ajustes"


def _avisar_teams(ajustes: list, origem: str) -> None:
    """Mesmo aviso da contagem avulsa (grupo do gestor). Um ajuste: card
    normal; varios: um card com a lista. Falha no Teams nunca desfaz nada."""
    # Ajuste que ja saiu confirmado do ciclico espera o formulario, nao a validacao.
    def _etapa(a):
        return "Emissão do Formulário" if a.status_modulo == "Relatorio" else "Validação de Suprimentos"

    try:
        if len(ajustes) == 1:
            a, contado_por = ajustes[0]
            teams_service.notificar_divergencia_inventario_gestor(
                a.codigo_produto, a.local_codigo, a.diferenca,
                descricao=a.descricao_produto, unidade=a.unidade_medida,
                qtde_contada=a.qtde_contada, qtde_sistema=a.qtde_estoque_no_momento,
                custo_medio=a.custo_medio, contado_por=contado_por, link=_link_ajustes(),
                aguardando=_etapa(a),
            )
        elif ajustes:
            teams_service.notificar_divergencias_inventario_lote(
                [{"codigo": a.codigo_produto, "local": a.local_codigo, "diferenca": a.diferenca,
                  "unidade": a.unidade_medida, "custo_medio": a.custo_medio} for a, _ in ajustes],
                origem=origem, link=_link_ajustes(),
                aguardando=" / ".join(sorted({_etapa(a) for a, _ in ajustes})),
            )
    except Exception as exc:  # noqa: BLE001
        current_app.logger.warning("Falha ao avisar o Teams do inventario ciclico: %s", exc)


def _fechar(item: Item, qtd: float, grv: float, custo: float | None, usuario: str, rodada: int, bateu: bool,
            obs_extra: str = "", validado_por: str = "", validacao: str = "", manter: bool = False):
    """Fecha a linha; devolve o ajuste aberto (ou None). `validado_por` e'
    o gestor que decidiu no ciclico; com a permissao de Validacao, o ajuste
    ja sai confirmado (ver confirmar_pelo_inventario_ciclico). `manter`:
    divergencia mantida - registra a contagem e nao abre ajuste."""
    agora = agora_br()
    contagem = LogisticaInventarioInicial(
        local_codigo=item.endereco or "",
        codigo_produto=item.codigo,
        unidade_medida=(item.unidade or "UN")[:20],
        quantidade=qtd,
        motivo=MOTIVO,
        observacao=f"Inventário cíclico {numero(item.distribuicao)} - {rodada}ª contagem{obs_extra}",
        criado_por=usuario,
        atualizado_em=agora,
        qtde_grv_no_momento=grv,
        custo_medio_no_momento=custo,
        grv_consultado_em=agora,
    )
    db.session.add(contagem)
    db.session.flush()
    item.contagem_id = contagem.id
    item.status = Item.STATUS_MANTIDA if manter else (Item.STATUS_CONFERE if bateu else Item.STATUS_AJUSTE)
    db.session.commit()
    if not bateu and not manter:
        # None quando ja ha ajuste aberto pro mesmo codigo + endereco (nao duplica).
        ajuste = ajuste_svc.detectar_divergencia(contagem, grv, custo, item.descricao)
        if ajuste:
            item.ajuste_id = ajuste.id
            db.session.commit()
            if validado_por and has_permission(PERM_VALIDACAO_SUPRIMENTOS, username=validado_por):
                ajuste_svc.confirmar_pelo_inventario_ciclico(
                    ajuste, validado_por, f"Validado no inventário cíclico {numero(item.distribuicao)}: {validacao}")
        return ajuste
    return None


def registrar_contagem_conferente(item: Item, quantidade, usuario: str) -> None:
    """1a ou 2a contagem. Nao devolve o resultado: a contagem e' cega."""
    if item.distribuicao.cancelado_em or _conferente_da_rodada(item) != usuario:
        raise ValueError("Este item não está com você para contar.")
    rodada = STATUS_CONFERENTE.get(item.status)
    if not rodada:
        raise ValueError("Este item já foi contado.")
    qtd = _quantidade(quantidade)
    grv, custo, _ = _saldo_grv(item)
    bateu = _bate(qtd, grv)
    agora = agora_br()
    if rodada == 1:
        item.contagem1, item.contagem1_por, item.contagem1_em, item.grv1 = qtd, usuario, agora, grv
    else:
        item.contagem2, item.contagem2_por, item.contagem2_em, item.grv2 = qtd, usuario, agora, grv
    if bateu:
        _fechar(item, qtd, grv, custo, usuario, rodada, True)
        return
    item.status = Item.STATUS_DIVERGENTE_1A if rodada == 1 else Item.STATUS_AGUARDA_3A
    db.session.commit()


def liberar_recontagem(item: Item, usuario: str, conferente: str) -> None:
    if item.status != Item.STATUS_DIVERGENTE_1A or item.distribuicao.cancelado_em:
        raise ValueError("Só dá para liberar a 2ª contagem de item divergente na 1ª.")
    conferente = str(conferente or "").strip()
    if not conferente:
        raise ValueError("Escolha o conferente da 2ª contagem.")
    if conferente == item.contagem1_por:
        raise ValueError(f"{conferente} fez a 1ª contagem; a 2ª tem que ser de outro conferente.")
    item.status = Item.STATUS_AGUARDA_2A
    item.conferente2 = conferente
    item.recontagem_liberada_por = usuario
    item.recontagem_liberada_em = agora_br()
    db.session.commit()


def seguir_para_ajuste(item: Item, usuario: str, custo: float | None = None, *, avisar: bool = True):
    """Gestor dispensa a recontagem: fecha com a ultima contagem do conferente
    e abre o ajuste. A diferenca usa o saldo do GRV gravado naquela contagem
    (o que o conferente confrontou). O custo medio vem do espelho - ir no GRV
    so' por ele deixava o botao lento (ver acao_em_lote)."""
    if item.distribuicao.cancelado_em or item.status not in {Item.STATUS_DIVERGENTE_1A, Item.STATUS_AGUARDA_3A}:
        raise ValueError("Só dá para seguir para o ajuste com item divergente aguardando recontagem.")
    if item.status == Item.STATUS_DIVERGENTE_1A:
        rodada, qtd, grv, contou = 1, item.contagem1, item.grv1, item.contagem1_por
    else:
        rodada, qtd, grv, contou = 2, item.contagem2, item.grv2, item.contagem2_por
    ajuste = _fechar(item, float(qtd or 0), float(grv or 0), custo, contou or usuario, rodada, False,
                     obs_extra=f" (recontagem dispensada por {usuario})", validado_por=usuario,
                     validacao=f"{rodada}ª contagem divergente, recontagem dispensada")
    if ajuste and avisar:
        _avisar_teams([(ajuste, contou)], f"Inventário cíclico {numero(item.distribuicao)}")
    return ajuste


def manter_divergencia(item: Item, usuario: str, justificativa: str) -> None:
    """Gestor decide nao ajustar o estoque (ex.: chapa): fecha com a ultima
    contagem do conferente, sem abrir ajuste. A contagem vai pros
    Realizados com a justificativa."""
    if item.distribuicao.cancelado_em or item.status not in {Item.STATUS_DIVERGENTE_1A, Item.STATUS_AGUARDA_3A}:
        raise ValueError("Só dá para manter a divergência de item divergente aguardando recontagem.")
    if item.status == Item.STATUS_DIVERGENTE_1A:
        rodada, qtd, grv, contou = 1, item.contagem1, item.grv1, item.contagem1_por
    else:
        rodada, qtd, grv, contou = 2, item.contagem2, item.grv2, item.contagem2_por
    item.divergencia_mantida_justificativa = justificativa
    item.divergencia_mantida_por = usuario
    item.divergencia_mantida_em = agora_br()
    _fechar(item, float(qtd or 0), float(grv or 0), None, contou or usuario, rodada, False,
            obs_extra=f" (divergência mantida por {usuario}: {justificativa})", manter=True)


ACOES_LOTE = {"liberar": "Liberar 2ª contagem", "ajuste": "Seguir para ajuste", "manter": "Manter divergência"}


def acao_em_lote(acao: str, ids: list, usuario: str, justificativa: str | None = None,
                 conferente: str | None = None) -> dict:
    """Liberar a 2a ou seguir para ajuste varios itens de uma vez. Item que
    nao pode (status mudou, outra aba ja tratou) entra em "erros" e o resto
    segue - um nao trava os outros."""
    if acao not in ACOES_LOTE:
        raise ValueError("Ação inválida.")
    try:
        ids = sorted({int(i) for i in (ids or [])})
    except (TypeError, ValueError):
        raise ValueError("Seleção inválida.") from None
    if not ids:
        raise ValueError("Selecione ao menos um item.")
    justificativa = str(justificativa or "").strip()[:500]
    if acao == "manter" and not justificativa:
        raise ValueError("Justifique por que a divergência vai ser mantida.")
    itens = Item.query.filter(Item.id.in_(ids)).order_by(Item.id).all()
    custos = {}
    if acao == "ajuste":
        # Reserva quando o Cardex nao tem custo (ver detectar_divergencia).
        custos = espelho.custos([i.codigo for i in itens])
        # O custo do ajuste sai do Cardex, um codigo por consulta: busca todos
        # em paralelo antes, senao o lote espera um por um.
        from . import logistica_cardex_service as cardex
        cardex.precarregar_custos_inventario([i.codigo for i in itens])
    feitos, abertos, erros = 0, [], []
    for item in itens:
        try:
            if acao == "liberar":
                liberar_recontagem(item, usuario, conferente)
            elif acao == "manter":
                manter_divergencia(item, usuario, justificativa)
            else:
                contou = item.contagem1_por if item.status == Item.STATUS_DIVERGENTE_1A else item.contagem2_por
                ajuste = seguir_para_ajuste(item, usuario, custos.get((item.codigo, item.endereco or "")), avisar=False)
                if ajuste:
                    abertos.append((ajuste, contou))
            feitos += 1
        except ValueError as exc:
            db.session.rollback()
            erros.append({"codigo": item.codigo, "endereco": item.endereco, "erro": str(exc)})
    if abertos:
        numeros = sorted({numero(i.distribuicao) for i in itens})
        _avisar_teams(abertos, f"Inventário cíclico {', '.join(numeros)} · enviado ao ajuste por {usuario} sem recontagem")
    return {"feitos": feitos, "ajustes": len(abertos), "erros": erros}


ETAPAS_VOLTAM_PRO_CICLICO = ("Validacao", "Relatorio")


def voltar_do_ajuste(ajuste_ids: list, usuario: str, motivo: str | None = None) -> dict:
    """Ajuste aberto pelo ciclico volta pro inventario, no ponto em que o
    item estava antes de ir pro ajuste: Divergente na 1a (veio da 1a) ou
    Aguardando 3a (veio da 2a ou da 3a; a 3a e' apagada pra ser refeita). O
    ajuste fica Improcedente, com o motivo no historico; a contagem que ja
    foi pros Realizados fica la, e' historico. Pedido da Logistica em
    27/11/2026. So' ate' a Emissao do Formulario: depois ja ha documento."""
    try:
        ids = sorted({int(i) for i in (ajuste_ids or [])})
    except (TypeError, ValueError):
        raise ValueError("Seleção inválida.") from None
    if not ids:
        raise ValueError("Selecione ao menos um item.")
    motivo = str(motivo or "").strip()
    feitos, erros = 0, []
    for ajuste_id in ids:
        ajuste = db.session.get(LogisticaInventarioAjuste, ajuste_id)
        item = Item.query.filter_by(ajuste_id=ajuste_id).first() if ajuste else None
        codigo = ajuste.codigo_produto if ajuste else str(ajuste_id)
        try:
            if not ajuste:
                raise ValueError("ajuste não encontrado.")
            if ajuste.status_modulo not in ETAPAS_VOLTAM_PRO_CICLICO or ajuste.relatorio_id:
                raise ValueError("só volta na Validação ou na Emissão do Formulário, antes do FORM-08.52.")
            if not item:
                raise ValueError("não veio do inventário cíclico.")
            if ajuste.saida_avulsa_numero:
                raise ValueError(f"baixado por saída avulsa nº {ajuste.saida_avulsa_numero}; remova a saída avulsa antes.")
            if item.distribuicao.cancelado_em:
                raise ValueError(f"a distribuição {numero(item.distribuicao)} foi cancelada.")
            if item.status != Item.STATUS_AJUSTE:
                raise ValueError(f"no inventário cíclico o item está como \"{item.status}\".")
            if item.contagem2 is not None or item.contagem3 is not None:
                item.status = Item.STATUS_AGUARDA_3A
                item.contagem3 = item.contagem3_por = item.contagem3_em = item.grv3 = None
            else:
                item.status = Item.STATUS_DIVERGENTE_1A
            item.ajuste_id = None
            item.contagem_id = None
            nota = f"Voltou para o inventário cíclico {numero(item.distribuicao)} por {usuario}" + (f": {motivo}" if motivo else "")
            ajuste.gestor_justificativa = " | ".join(t for t in (ajuste.gestor_justificativa, nota) if t)[:500]
            ajuste.gestor_confirmado_em = agora_br()
            ajuste.gestor_confirmado_por = usuario
            ajuste.status_modulo = "Descartado"
            ajuste.status_slug = ajuste_svc.status_slug("Descartado")
            db.session.commit()
            feitos += 1
        except ValueError as exc:
            db.session.rollback()
            erros.append({"codigo": codigo, "erro": str(exc)})
    return {"feitos": feitos, "erros": erros}


def registrar_contagem_gestor(item: Item, quantidade, usuario: str) -> bool:
    """3a contagem. Devolve True se bateu com o GRV."""
    if item.status != Item.STATUS_AGUARDA_3A or item.distribuicao.cancelado_em:
        raise ValueError("Este item não está aguardando a 3ª contagem.")
    if usuario in {item.contagem1_por, item.contagem2_por}:
        raise ValueError("Você já contou este item; a 3ª tem que ser de outra pessoa.")
    qtd = _quantidade(quantidade)
    grv, custo, _ = _saldo_grv(item)
    bateu = _bate(qtd, grv)
    item.contagem3, item.contagem3_por, item.contagem3_em, item.grv3 = qtd, usuario, agora_br(), grv
    ajuste = _fechar(item, qtd, grv, custo, usuario, 3, bateu, validado_por=usuario,
                     validacao="3ª contagem confirmou a diferença")
    if ajuste:
        _avisar_teams([(ajuste, usuario)], f"Inventário cíclico {numero(item.distribuicao)}")
    return bateu


def cancelar_distribuicao(dist: Distribuicao, usuario: str) -> int:
    """Cancela o que ainda nao fechou; o que ja foi contado fica como esta."""
    if dist.cancelado_em:
        raise ValueError("Distribuição já cancelada.")
    abertos = [i for i in dist.itens if i.status not in STATUS_FECHADOS]
    for item in abertos:
        item.status = Item.STATUS_CANCELADO
    dist.cancelado_por = usuario
    dist.cancelado_em = agora_br()
    db.session.commit()
    return len(abertos)


def resumo(dist: Distribuicao) -> dict:
    contagem: dict[str, int] = {}
    for item in dist.itens:
        contagem[item.status] = contagem.get(item.status, 0) + 1
    fechados = sum(contagem.get(s, 0) for s in (Item.STATUS_CONFERE, Item.STATUS_AJUSTE, Item.STATUS_MANTIDA))
    total = sum(v for s, v in contagem.items() if s != Item.STATUS_CANCELADO) or 0
    return {"por_status": contagem, "total": total, "fechados": fechados}
