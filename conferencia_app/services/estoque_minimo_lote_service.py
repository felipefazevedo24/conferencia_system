"""Estoque mínimo e lote econômico do GRV a partir do sugerido (04/12/2026).

O Sync nunca grava sozinho: a aba "Mínimo e lote" do Estoque lista os itens
em que o sugerido (estoque_planejamento_service) difere do que está no GRV, e
só vai para o GRV o que alguém com MANAGE_ESTOQUE_MINIMO_LOTE_GRV autorizar.
Cada autorização fica em EstoqueMinimoLoteGrvEnvio.

Decisões da logística em 04/12/2026:
- entra qualquer diferença, sem tolerância;
- item sem giro ou "não comprar mais" tem sugerido zero e entra para zerar;
- quem autoriza pode mudar o valor antes de enviar. Aí o item só volta para
  a lista se o sugerido mudar ou se o GRV deixar de ter o valor enviado;
- lote de item em MM vai em mm.

O valor atual do GRV vem da foto do Estoque. Duas correções:
- envio feito depois da foto vale como atual, senão o item voltaria para a
  lista até a próxima foto;
- a leitura do GRV (ESTOQUE_SQL da bridge) multiplica por 1000 o lote de
  item MM abaixo de 1000, que eram cadastros antigos em metro. Lote em mm
  abaixo de 1000 enviado pelo Sync volta ×1000: aqui se desfaz isso.
"""
from __future__ import annotations

import math
from datetime import datetime
from typing import Any

from flask import current_app

from ..extensions import db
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


def pendencias(blocos: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`blocos`: por visão, {visao, label, foto_em, itens} com os itens da
    tela de Estoque (com "planejamento"). Devolve os itens em que o sugerido
    difere do GRV."""
    envios = _ultimos_envios()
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
            lote_sug = float(plano.get("lote_economico_sugerido") or 0)
            muda_minimo = _pendente(minimo_sug, minimo_grv, enviados.get("minimo"))
            muda_lote = _pendente(lote_sug, lote_grv, enviados.get("lote"))
            if not muda_minimo and not muda_lote:
                continue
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
                "muda_minimo": muda_minimo,
                "muda_lote": muda_lote,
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
