"""Estoque mínimo e lote econômico do GRV a partir do sugerido (04/12/2026).

A aba "Mínimo e lote" do Estoque lista os itens em que o sugerido
(estoque_planejamento_service) difere do que está no GRV, e só vai para o
GRV o que alguém com MANAGE_ESTOQUE_MINIMO_LOTE_GRV autorizar. A exceção é
o item que essa pessoa deixou automático (EstoqueMinimoLoteAutomatico): a
rotina diária grava sozinha, menos se ele ficar fora do comum. Cada envio
fica em EstoqueMinimoLoteGrvEnvio.

Decisões da logística em 04/12/2026:
- entra qualquer diferença, sem tolerância;
- item sem giro ou "não comprar mais" tem sugerido zero e entra para zerar;
- quem autoriza pode mudar o valor antes de enviar. Aí o item só volta para
  a lista se o sugerido mudar ou se o GRV deixar de ter o valor enviado;
- lote de item em MM vai em mm;
- sugerido que vem de algo fora do comum (1 ou 2 meses com saída, ou uma
  retirada só que é metade do consumo de 90 dias) fica separado, com o
  motivo, e só se autoriza abrindo o item: uma retirada atípica viraria
  mínimo por 12 meses (20-03-01824: entrou 4 e saiu tudo em 16/11).

Lote que vai ao GRV (04/12/2026): o GRV compra o lote quando o saldo cai
abaixo do mínimo. Com a posição (disponível + OC aberta) abaixo do mínimo,
o lote enviado é o que falta para o máximo (mínimo + lote do cálculo), não
o lote do cálculo - senão a compra fica abaixo ou acima do máximo. A posição
voltou, o lote volta ao do cálculo.

A Bia avisa quem tem a permissão (e o Admin): um resumo por dia (com o que
a rotina gravou sozinha), no mesmo dia item que ficou fora do comum e, todo
dia, item de curva A perto do mínimo com mínimo/lote ainda desatualizado no
GRV - é o que vai comprar errado, e na curva A errar custa caro. O que já foi avisado a cada pessoa
fica em EstoqueMinimoLoteAviso.

O valor atual do GRV vem da foto do Estoque. Duas correções:
- envio feito depois da foto vale como atual, senão o item voltaria para a
  lista até a próxima foto;
- a leitura do GRV (ESTOQUE_SQL da bridge) multiplica por 1000 o lote de
  item MM abaixo de 1000, que eram cadastros antigos em metro. Lote em mm
  abaixo de 1000 enviado pelo Sync volta ×1000: aqui se desfaz isso.
"""
from __future__ import annotations

import math
import time
from datetime import datetime
from typing import Any

from flask import current_app
from sqlalchemy.exc import IntegrityError

from ..extensions import db
from ..models import EstoqueMinimoLoteAutomatico as Automatico
from ..models import EstoqueMinimoLoteAviso as Aviso
from ..models import EstoqueMinimoLoteGrvEnvio as Envio
from ..tempo import agora_br
from .erp_estoque_service import atualizar_minimo_lote_estoque, buscar_estoque_produtos_grv

PERMISSION = "MANAGE_ESTOQUE_MINIMO_LOTE_GRV"
# O sugerido sai com 3 casas: diferença menor que isso é arredondamento.
TOLERANCIA = 0.0005
# Um PATCH por item, em série, dentro do request: lote grande estoura o tempo
# do PythonAnywhere no meio e o resto não vai.
MAX_POR_ENVIO = 100
CAMPOS = {"estoque_minimo": "minimo", "lote_economico": "lote"}
# Fora do comum: com até isso de meses com saída na janela o sugerido vem de
# 1 ou 2 acontecimentos; uma retirada que é essa fração do consumo de 90 dias
# está puxando a conta (a mesma régua do aviso da tela, 25/09/2026).
FORA_MAX_MESES_COM_SAIDA = 2
FORA_PICO_FRACAO = 0.5
# Perto do mínimo (04/12/2026, escolha da logística): posição até 20% acima
# do mínimo - o maior entre o do GRV (que dispara a compra) e o sugerido.
PERTO_MINIMO_FRACAO = 0.2
LINK_ABA = "/logistica/estoque?visao=minimo_lote"
# Prefixo do autorizado_por do que a rotina diária gravou sozinha.
AUTOMATICO = "Automático"
# A Bia pergunta a cada 10 min por pessoa: a lista (5 visões) fica pronta por
# esse tempo em vez de remontar a cada pergunta.
_CACHE_BIA_TTL = 600
_CACHE_BIA: dict[str, Any] = {"em": 0.0, "itens": None}


def _chave(codigo: Any) -> str:
    return str(codigo or "").strip().upper()


def _ultimos_envios() -> dict[str, dict[str, dict[str, Any]]]:
    """codigo -> {"minimo"/"lote": {valor, em, sugerido}} do último envio aceito."""
    resultado: dict[str, dict[str, dict[str, Any]]] = {}
    for envio in Envio.query.filter_by(sucesso=True).order_by(Envio.autorizado_em, Envio.id):
        campos = resultado.setdefault(_chave(envio.codigo), {})
        for nome in CAMPOS.values():
            if getattr(envio, f"{nome}_enviado") is not None:
                campos[nome] = {
                    "valor": getattr(envio, f"{nome}_enviado"),
                    "em": envio.autorizado_em,
                    "sugerido": getattr(envio, f"{nome}_sugerido"),
                }
    return resultado


def valor_atual(lido: Any, campo: str, unidade: Any, enviado: dict[str, Any] | None, lido_em: datetime | None) -> float:
    valor = float(lido or 0)
    if not enviado:
        return valor
    enviado_valor, enviado_em = float(enviado["valor"]), enviado["em"]
    if lido_em is None or enviado_em > lido_em:
        return float(enviado_valor)
    if (
        campo == "lote" and str(unidade or "").strip().upper() == "MM"
        and 0 < enviado_valor < 1000 and abs(valor - enviado_valor * 1000) <= TOLERANCIA
    ):
        return float(enviado_valor)
    return valor


def _fmt(valor: Any, casas: int = 3) -> str:
    texto = f"{float(valor or 0):,.{casas}f}".replace(",", "#").replace(".", ",").replace("#", ".")
    return texto.rstrip("0").rstrip(",") if "," in texto else texto


def motivos_fora_do_comum(row: dict[str, Any], plano: dict[str, Any]) -> list[str]:
    """Por que o sugerido deste item não é confiável sem alguém olhar."""
    if plano.get("tipo_demanda") in ("sem_giro", "novo") or plano.get("nao_comprar"):
        return []
    un = str(row.get("unidade") or "").strip()
    motivos = []
    meses = int(plano.get("meses_com_saida") or 0)
    if 0 < meses <= FORA_MAX_MESES_COM_SAIDA:
        motivos.append(
            f"só {meses} {'mês' if meses == 1 else 'meses'} com saída em {plano.get('meses_analisados') or plano.get('janela_meses')}"
        )
    maior = float(row.get("maior_saida") or 0)
    total = float(row.get("saida_total_periodo") or 0)
    if maior > 0 and total > 0 and maior / total >= FORA_PICO_FRACAO:
        data = str(row.get("maior_saida_data") or "")[:10]
        quando = f" em {data[8:10]}/{data[5:7]}" if len(data) == 10 else ""
        motivos.append(
            f"1 retirada de {_fmt(maior)} {un}{quando} = {round(maior / total * 100)}% do consumo dos últimos 90 dias"
        )
    return motivos


def _difere(a: float, b: float) -> bool:
    return abs(float(a) - float(b)) > TOLERANCIA


def _pendente(sugerido: float, atual: float, enviado: dict[str, Any] | None) -> bool:
    """Difere do GRV e ninguém decidiu ainda sobre este sugerido. Quem
    autorizou outro valor já respondeu: não pergunta de novo até o sugerido
    mudar ou o GRV sair do valor enviado."""
    if not _difere(sugerido, atual):
        return False
    return not (
        enviado and enviado.get("sugerido") is not None
        and not _difere(enviado["sugerido"], sugerido) and not _difere(enviado["valor"], atual)
    )


def lote_para_grv(row: dict[str, Any], plano: dict[str, Any]) -> tuple[float, str | None]:
    """(lote a enviar, motivo se não é o do cálculo). Abaixo do mínimo o GRV
    compra o lote: ele tem que ser o que leva a posição ao máximo."""
    from . import estoque_planejamento_service as planejamento_svc

    lote = float(plano.get("lote_economico_sugerido") or 0)
    minimo = float(plano.get("estoque_minimo_sugerido") or 0)
    if lote <= 0 or minimo <= 0:
        return lote, None
    posicao = float(row.get("saldo_disponivel") or 0) + float(row.get("quantidade_pendente_oc") or 0)
    if posicao >= minimo - TOLERANCIA:
        return lote, None
    falta = planejamento_svc.quantidade_compra(plano, posicao, row.get("unidade"))
    if falta <= lote + TOLERANCIA:
        return lote, None
    un = str(row.get("unidade") or "").strip()
    return round(falta, 3), (
        f"posição {_fmt(posicao)} {un} abaixo do mínimo: lote = o que falta para o máximo "
        f"({_fmt(plano.get('estoque_maximo'))} {un}); volta a {_fmt(lote)} quando repor"
    )


def _perto_do_minimo(posicao: float, minimo_grv: float, minimo_sug: float) -> bool:
    minimo = max(minimo_grv, minimo_sug)
    return minimo > 0 and posicao <= minimo * (1 + PERTO_MINIMO_FRACAO) + TOLERANCIA


def pendencias(blocos: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`blocos`: por visão, {visao, label, foto_em, itens} com os itens da
    tela de Estoque (com "planejamento"). Devolve os itens em que o sugerido
    difere do GRV."""
    envios = _ultimos_envios()
    auto = automaticos()
    saida = []
    for bloco in blocos:
        for row in bloco["itens"]:
            plano = row.get("planejamento")
            # Item novo não tem sugerido: nada a comparar.
            if not plano or plano.get("tipo_demanda") == "novo" or plano.get("estoque_minimo_sugerido") is None:
                continue
            codigo = str(row["codigo"]).strip()
            unidade = str(row.get("unidade") or "").strip()
            enviados = envios.get(_chave(codigo)) or {}
            minimo_grv = valor_atual(row.get("estoque_minimo"), "minimo", unidade, enviados.get("minimo"), bloco["foto_em"])
            lote_grv = valor_atual(row.get("lote_economico"), "lote", unidade, enviados.get("lote"), bloco["foto_em"])
            # Sem giro não tem lote (None): o sugerido é não estocar.
            minimo_sug = float(plano.get("estoque_minimo_sugerido") or 0)
            lote_sug, lote_motivo = lote_para_grv(row, plano)
            muda_minimo = _pendente(minimo_sug, minimo_grv, enviados.get("minimo"))
            muda_lote = _pendente(lote_sug, lote_grv, enviados.get("lote"))
            if not muda_minimo and not muda_lote:
                continue
            posicao = float(row.get("saldo_disponivel") or 0) + float(row.get("quantidade_pendente_oc") or 0)
            saida.append({
                "codigo": codigo,
                "descricao": str(row.get("descricao") or "").strip(),
                "unidade": unidade,
                "visao": bloco["visao"],
                "visao_label": bloco["label"],
                "classe_abc": plano.get("classe_abc"),
                "tipo_demanda_label": plano.get("tipo_demanda_label"),
                "nivel": row.get("nivel"),
                "nivel_label": row.get("nivel_label"),
                "consumo_mensal": plano.get("consumo_mensal"),
                "minimo_grv": round(minimo_grv, 3),
                "minimo_sugerido": round(minimo_sug, 3),
                "lote_grv": round(lote_grv, 3),
                "lote_sugerido": round(lote_sug, 3),
                "lote_calculo": round(float(plano.get("lote_economico_sugerido") or 0), 3),
                "lote_motivo": lote_motivo,
                "muda_minimo": muda_minimo,
                "muda_lote": muda_lote,
                "fora_do_comum": motivos_fora_do_comum(row, plano),
                "automatico": _chave(codigo) in auto,
                "posicao": round(posicao, 3),
                "perto_minimo": _perto_do_minimo(posicao, minimo_grv, minimo_sug),
                # Linha inteira da tela de Estoque: o painel do item (resumo,
                # cálculo, fornecimentos) é o mesmo das visões.
                "item": {**row, "visao": bloco["visao"]},
            })
    # Curva A primeiro: é onde mínimo errado faz faltar material.
    saida.sort(key=lambda p: (p["classe_abc"] or "Z", p["visao_label"], p["codigo"]))
    return saida


def _numero(valor: Any, rotulo: str, codigo: str) -> float:
    try:
        numero = float(str(valor).strip().replace(",", "."))
    except (TypeError, ValueError):
        raise ValueError(f"{codigo}: {rotulo} precisa ser um número.")
    if not math.isfinite(numero) or numero < 0:
        raise ValueError(f"{codigo}: {rotulo} não pode ser negativo.")
    return round(numero, 4)


def _grv_agora(codigos: list[str]) -> dict[str, Any] | None:
    """Mínimo e lote do GRV na hora, para o "anterior" do log. None = a
    bridge não respondeu e fica o valor da lista."""
    try:
        return buscar_estoque_produtos_grv(codigos).get("por_codigo") or {}
    except Exception:
        current_app.logger.warning("Minimo/lote: GRV nao respondeu a leitura antes do envio.", exc_info=True)
        return None


def autorizar(itens: Any, pendentes: list[dict[str, Any]], usuario: str) -> list[dict[str, Any]]:
    """Envia ao GRV o que foi autorizado e registra cada item. `itens`:
    [{codigo, estoque_minimo?, lote_economico?}] - campo ausente ou nulo não
    é enviado. Valor inválido em qualquer item: nada é enviado."""
    if not isinstance(itens, list) or not itens:
        raise ValueError("Selecione os itens.")
    if len(itens) > MAX_POR_ENVIO:
        raise ValueError(f"Autorize no máximo {MAX_POR_ENVIO} itens por vez.")
    por_codigo = {_chave(p["codigo"]): p for p in pendentes}
    if len(itens) > 1:
        fora = [por_codigo[c]["codigo"] for c in (_chave((i or {}).get("codigo")) for i in itens)
                if c in por_codigo and por_codigo[c]["fora_do_comum"]]
        if fora:
            raise ValueError(f"Item fora do comum se autoriza sozinho, abrindo o item: {', '.join(fora)}.")

    pedidos = []
    for item in itens:
        codigo = _chave((item or {}).get("codigo"))
        pendente = por_codigo.get(codigo)
        if not pendente:
            raise ValueError(f"{codigo or 'Item'} não está mais na lista. Recarregue a aba.")
        valores = {}
        for campo, rotulo in (("estoque_minimo", "Estoque mínimo"), ("lote_economico", "Lote econômico")):
            if item.get(campo) is not None and str(item.get(campo)).strip() != "":
                valores[campo] = _numero(item[campo], rotulo, pendente["codigo"])
        if not valores:
            raise ValueError(f"{pendente['codigo']}: informe o mínimo ou o lote.")
        pedidos.append((pendente, valores))

    agora = _grv_agora([p["codigo"] for p, _ in pedidos])
    envios = _ultimos_envios()
    resultados = []
    for pendente, valores in pedidos:
        atual = {"minimo": pendente["minimo_grv"], "lote": pendente["lote_grv"]}
        if agora is not None and _chave(pendente["codigo"]) in agora:
            lido = agora[_chave(pendente["codigo"])]
            enviados = envios.get(_chave(pendente["codigo"])) or {}
            # Leitura de agora: só a correção do lote em MM se aplica.
            for campo in ("minimo", "lote"):
                origem = "estoque_minimo" if campo == "minimo" else "lote_economico"
                atual[campo] = valor_atual(lido.get(origem), campo, pendente["unidade"], enviados.get(campo), agora_br())
        enviar = {c: v for c, v in valores.items() if _difere(v, atual[CAMPOS[c]])}
        if not enviar:
            resultados.append({"codigo": pendente["codigo"], "sucesso": True, "mensagem": "O GRV já está com esse valor."})
            continue

        envio = Envio(
            codigo=pendente["codigo"],
            descricao=pendente["descricao"][:300],
            unidade=pendente["unidade"][:10],
            visao=pendente["visao"],
            autorizado_por=usuario,
            autorizado_em=agora_br(),
        )
        for campo, nome in CAMPOS.items():
            if campo in enviar:
                setattr(envio, f"{nome}_anterior", atual[nome])
                setattr(envio, f"{nome}_sugerido", pendente[f"{nome}_sugerido"])
                setattr(envio, f"{nome}_enviado", enviar[campo])
        try:
            atualizar_minimo_lote_estoque(pendente["codigo"], enviar)
            envio.sucesso = True
        except Exception as exc:
            current_app.logger.warning("Minimo/lote: GRV recusou %s.", pendente["codigo"], exc_info=True)
            envio.sucesso = False
            envio.erro = (str(exc) or exc.__class__.__name__)[:500]
        db.session.add(envio)
        _CACHE_BIA["itens"] = None
        # Um commit por item: se o request cair no meio, o que já foi ao GRV fica registrado.
        db.session.commit()
        resultados.append({
            "codigo": pendente["codigo"],
            "sucesso": envio.sucesso,
            "mensagem": "Atualizado no GRV." if envio.sucesso else f"Não atualizou: {envio.erro}",
        })
    return resultados


def historico(limite: int = 300) -> list[dict[str, Any]]:
    linhas = Envio.query.order_by(Envio.autorizado_em.desc(), Envio.id.desc()).limit(limite).all()
    return [
        {
            "id": e.id,
            "codigo": e.codigo,
            "descricao": e.descricao or "",
            "unidade": e.unidade or "",
            "minimo_anterior": e.minimo_anterior,
            "minimo_sugerido": e.minimo_sugerido,
            "minimo_enviado": e.minimo_enviado,
            "lote_anterior": e.lote_anterior,
            "lote_sugerido": e.lote_sugerido,
            "lote_enviado": e.lote_enviado,
            "autorizado_por": e.autorizado_por,
            "autorizado_em": e.autorizado_em.isoformat() if e.autorizado_em else None,
            "sucesso": bool(e.sucesso),
            "erro": e.erro or "",
        }
        for e in linhas
    ]


# ---------------------------------------------------------------- automático

def automaticos() -> dict[str, dict[str, Any]]:
    """codigo -> {codigo, ligado_por, ligado_em} dos itens automáticos."""
    return {
        _chave(a.codigo): {
            "codigo": a.codigo, "ligado_por": a.ligado_por or "",
            "ligado_em": a.ligado_em.isoformat() if a.ligado_em else None,
        }
        for a in Automatico.query.filter_by(ativo=True).order_by(Automatico.codigo)
    }


def definir_automatico(codigos: Any, ativo: bool, usuario: str) -> int:
    """Liga ou desliga o automático. Devolve quantos itens mudaram."""
    if not isinstance(codigos, list) or not codigos:
        raise ValueError("Selecione os itens.")
    limpos = sorted({str(c or "").strip() for c in codigos if str(c or "").strip()})
    if not limpos:
        raise ValueError("Selecione os itens.")
    existentes = {_chave(a.codigo): a for a in Automatico.query.filter(Automatico.codigo.in_(limpos))}
    mudou = 0
    for codigo in limpos:
        linha = existentes.get(_chave(codigo))
        if ativo:
            if linha and linha.ativo:
                continue
            if not linha:
                linha = Automatico(codigo=codigo)
                db.session.add(linha)
            linha.ativo = True
            linha.ligado_por, linha.ligado_em = usuario, agora_br()
            linha.desligado_por = linha.desligado_em = None
        else:
            if not linha or not linha.ativo:
                continue
            linha.ativo = False
            linha.desligado_por, linha.desligado_em = usuario, agora_br()
        mudou += 1
    db.session.commit()
    _CACHE_BIA["itens"] = None
    return mudou


def rodar_automatico(pendentes: list[dict[str, Any]]) -> dict[str, Any]:
    """A rotina diária: grava o sugerido dos itens automáticos. Fora do
    comum fica para alguém olhar. Em nome de quem ligou o item."""
    auto = automaticos()
    # Um envio por código, mesmo que o item apareça em mais de uma visão.
    gravar = list({_chave(p["codigo"]): p for p in pendentes if p["automatico"] and not p["fora_do_comum"]}.values())
    segurados = [p["codigo"] for p in pendentes if p["automatico"] and p["fora_do_comum"]]
    resultados = []
    por_quem: dict[str, list[dict[str, Any]]] = {}
    for p in gravar:
        por_quem.setdefault(auto[_chave(p["codigo"])]["ligado_por"], []).append(p)
    for quem, itens in por_quem.items():
        for i in range(0, len(itens), MAX_POR_ENVIO):
            lote = itens[i:i + MAX_POR_ENVIO]
            pedido = [
                {"codigo": p["codigo"],
                 "estoque_minimo": p["minimo_sugerido"] if p["muda_minimo"] else None,
                 "lote_economico": p["lote_sugerido"] if p["muda_lote"] else None}
                for p in lote
            ]
            resultados += autorizar(pedido, lote, f"{AUTOMATICO} (ligado por {quem})"[:100])
    return {"resultados": resultados, "segurados_fora": segurados}


def gravados_automatico_hoje() -> int:
    hoje = agora_br().replace(hour=0, minute=0, second=0, microsecond=0)
    return Envio.query.filter(
        Envio.autorizado_por.like(f"{AUTOMATICO}%"), Envio.autorizado_em >= hoje, Envio.sucesso.is_(True),
    ).count()


# --------------------------------------------------------------------- dados

# A família inteira, com e sem saldo: item parado também pode ter mínimo a zerar.
_SEM_FILTRO = {
    "termo": "", "incluir_sem_saldo": True, "limite": None, "nivel": "",
    "estoque_minimo": False, "excedente": False, "slow_mover": False,
}


def coletar() -> dict[str, Any]:
    """Os itens das visões com planejamento, montados como na tela de Estoque
    (a partir da foto). Precisa de request: a montagem é a da rota."""
    # Import aqui: a rota do Estoque importa services e este módulo é usado por rotas.
    from . import estoque_foto_service as foto_svc
    from . import estoque_planejamento_service as planejamento_svc
    from ..routes.logistica_inventario_routes import ESTOQUE_VISOES, VISOES_PLANEJAMENTO, _montar_estoque

    parametros = planejamento_svc.obter_parametros()
    blocos, fotos, sem_dado = [], [], []
    for visao, cfg in ESTOQUE_VISOES.items():
        if visao not in VISOES_PLANEJAMENTO:
            continue
        dados, foto = foto_svc.ler(visao)
        montado = _montar_estoque(visao, dados, parametros, foto["versao"], _SEM_FILTRO) if dados else None
        if not montado or not montado["planejamento_ativo"]:
            sem_dado.append(cfg["label"])
            continue
        blocos.append({
            "visao": visao, "label": cfg["label"],
            "foto_em": datetime.fromisoformat(foto["versao"]), "itens": montado["items"],
        })
        fotos.append({"visao": visao, "label": cfg["label"], "atualizado_em": foto["atualizado_em"]})
    return {"blocos": blocos, "fotos": fotos, "sem_dado": sem_dado, "parametros": parametros}


def tipo(p: dict[str, Any]) -> str:
    """fora / zera / sobe / desce: os cartões da aba."""
    if p["fora_do_comum"]:
        return "fora"
    if (not p["muda_minimo"] or not p["minimo_sugerido"]) and (not p["muda_lote"] or not p["lote_sugerido"]):
        return "zera"
    nome = "minimo" if p["muda_minimo"] else "lote"
    return "sobe" if p[f"{nome}_sugerido"] > p[f"{nome}_grv"] else "desce"


# ---------------------------------------------------------------------- Bia

def pendencias_bia() -> list[dict[str, Any]]:
    agora = time.monotonic()
    if _CACHE_BIA["itens"] is None or agora - _CACHE_BIA["em"] > _CACHE_BIA_TTL:
        _CACHE_BIA["itens"] = pendencias(coletar()["blocos"])
        _CACHE_BIA["em"] = agora
    return _CACHE_BIA["itens"]


def _ja_avisado(username: str, chaves: list[str]) -> set[str]:
    if not chaves:
        return set()
    return {a.chave for a in Aviso.query.filter(Aviso.username == username, Aviso.chave.in_(chaves))}


def _registrar(username: str, chaves: list[str]) -> None:
    for chave in chaves:
        db.session.add(Aviso(username=username, chave=chave[:150]))
    try:
        db.session.commit()
    except IntegrityError:
        # Duas abas abertas avisando ao mesmo tempo: a outra já gravou.
        db.session.rollback()


def _inicial_maiuscula(texto: str) -> str:
    return texto[:1].upper() + texto[1:]


def _chave_fora(p: dict[str, Any]) -> str:
    return f"fora:{p['codigo']}:{_fmt(p['minimo_sugerido'])}:{_fmt(p['lote_sugerido'])}"


def resumo_texto(itens: list[dict[str, Any]]) -> str:
    conta = {t: sum(1 for p in itens if tipo(p) == t) for t in ("sobe", "desce", "zera", "fora")}
    partes = [f"{conta['sobe']} para subir", f"{conta['desce']} para baixar", f"{conta['zera']} para zerar"]
    if conta["fora"]:
        partes.append(f"{conta['fora']} fora do comum")
    texto = f"{len(itens)} {'item' if len(itens) == 1 else 'itens'} com mínimo/lote diferente do GRV: " + ", ".join(partes) + "."
    perto = [p for p in itens if p["perto_minimo"]]
    if perto:
        a = sum(1 for p in perto if p["classe_abc"] == "A")
        texto += (f"\n{len(perto)} {'está' if len(perto) == 1 else 'estão'} perto do mínimo"
                  + (f" ({a} de curva A)" if a else "") + ": o GRV vai comprar com o lote desatualizado.")
    return texto


def avisos_bia(username: str) -> list[dict[str, Any]]:
    """O que a Bia ainda não avisou a esta pessoa: o resumo do dia e os
    itens que ficaram fora do comum. Cada aviso sai uma vez por pessoa."""
    try:
        itens = pendencias_bia()
    except Exception:
        current_app.logger.warning("Bia minimo/lote: lista indisponivel.", exc_info=True)
        return []
    gravados = gravados_automatico_hoje()
    if not itens and not gravados:
        return []
    chave_dia = f"dia:{agora_br().date().isoformat()}"
    chaves_fora = {_chave_fora(p): p for p in itens if p["fora_do_comum"]}
    # Curva A perto do mínimo: lembra todo dia enquanto não for resolvido.
    hoje = agora_br().date().isoformat()
    chaves_perto = {f"perto:{hoje}:{p['codigo']}": p for p in itens if p["perto_minimo"] and p["classe_abc"] == "A"}
    avisados = _ja_avisado(username, [chave_dia, *chaves_fora, *chaves_perto])

    mensagens, novas = [], []
    if chave_dia not in avisados:
        texto = "📦 Revisão do estoque de hoje: " + (resumo_texto(itens) if itens else "nada esperando autorização.")
        if gravados:
            texto += f"\nO Sync gravou sozinho hoje {gravados} {'item automático' if gravados == 1 else 'itens automáticos'}."
        mensagens.append({"texto": texto, "link": LINK_ABA})
        novas.append(chave_dia)
    fora_novos = [p for chave, p in chaves_fora.items() if chave not in avisados]
    if fora_novos:
        if len(fora_novos) <= 3:
            linhas = [
                f"• {p['codigo']} {p['descricao'][:40]}: mínimo sugerido {_fmt(p['minimo_sugerido'])} {p['unidade']} "
                f"(GRV {_fmt(p['minimo_grv'])}). {_inicial_maiuscula('; '.join(p['fora_do_comum']))}."
                for p in fora_novos
            ]
            texto = "⚠️ Mínimo/lote fora do comum, vale olhar antes de autorizar:\n" + "\n".join(linhas)
        else:
            texto = (f"⚠️ {len(fora_novos)} itens com mínimo/lote fora do comum (retirada atípica ou poucos "
                     "meses com saída). Vale olhar um a um antes de autorizar.")
        mensagens.append({"texto": texto, "link": LINK_ABA})
        novas.extend(_chave_fora(p) for p in fora_novos)
    perto_novos = [p for chave, p in chaves_perto.items() if chave not in avisados]
    if perto_novos:
        linhas = [
            f"• {p['codigo']} {p['descricao'][:40]}: posição {_fmt(p['posicao'])} {p['unidade']}, mínimo no GRV "
            f"{_fmt(p['minimo_grv'])} (sugerido {_fmt(p['minimo_sugerido'])}), lote no GRV {_fmt(p['lote_grv'])} "
            f"(sugerido {_fmt(p['lote_sugerido'])})."
            for p in perto_novos[:5]
        ]
        if len(perto_novos) > 5:
            linhas.append(f"• e mais {len(perto_novos) - 5}.")
        mensagens.append({
            "texto": f"🔴 Curva A perto do mínimo com mínimo/lote desatualizado no GRV ({len(perto_novos)}). "
                     "Autorize antes que o GRV compre errado:\n" + "\n".join(linhas),
            "link": LINK_ABA,
        })
        novas.extend(f"perto:{hoje}:{p['codigo']}" for p in perto_novos)
    _registrar(username, novas)
    return mensagens
