"""Bia responde sobre mínimo e lote do Estoque (04/12/2026).

Só para quem pode autorizar a gravação no GRV (MANAGE_ESTOQUE_MINIMO_LOTE_GRV)
e Admin - a rota da Bia confere. Duas perguntas:

- sobre um item ("por que o mínimo do 20-03-01824 é 4?"): a conta do
  sugerido por extenso, a mesma da aba Cálculo do Estoque;
- sobre a revisão ("o que tem para revisar?"): o resumo da aba Mín. e lote.

Resposta montada aqui, sem LLM: o número tem que ser o da tela, e o LLM da
Bia pode estar desligado.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any

from . import estoque_minimo_lote_service as ml_svc

_RE_CODIGO = re.compile(r"\b(\d{2})[-.\s]?(\d{2})[-.\s]?(\d{5})\b")
_SOBRE_ITEM = ("minimo", "lote", "estoque", "por que", "porque", "pq", "sugest", "calcul", "compra")
_SOBRE_REVISAO = (
    "revisar", "revisao", "min e lote", "min. e lote", "minimo e lote", "fora do comum",
    "minimo/lote", "min/lote",
)
_SUGESTOES = ["O que tem para revisar no estoque?"]
_DIAS_POR_MES = 30.4


def _normalizar(texto: str) -> str:
    txt = unicodedata.normalize("NFKD", str(texto or ""))
    return "".join(c for c in txt if not unicodedata.combining(c)).lower()


def _resposta(texto: str) -> dict[str, Any]:
    return {"resposta": texto, "pendencias": [], "sugestoes": _SUGESTOES, "link": ml_svc.LINK_ABA}


def interpretar(pergunta: str) -> dict[str, Any] | None:
    """Resposta da Bia, ou None se a pergunta não é sobre mínimo/lote."""
    txt = _normalizar(pergunta)
    codigo = _RE_CODIGO.search(pergunta or "")
    if codigo and any(p in txt for p in _SOBRE_ITEM):
        return _resposta(explicar_item("-".join(codigo.groups())))
    if not codigo and any(p in txt for p in _SOBRE_REVISAO):
        return _resposta(resumo())
    return None


def resumo() -> str:
    itens = ml_svc.pendencias_bia()
    if not itens:
        return "Nada para revisar: o mínimo e o lote do GRV estão iguais ao sugerido em todos os itens."
    texto = ml_svc.resumo_texto(itens)
    perto_a = [p for p in itens if p["perto_minimo"] and p["classe_abc"] == "A"][:5]
    if perto_a:
        texto += "\n\nCurva A perto do mínimo, autorize primeiro:\n" + "\n".join(
            f"• {p['codigo']} {p['descricao'][:40]}: posição {ml_svc._fmt(p['posicao'])} {p['unidade']}, "
            f"mínimo no GRV {ml_svc._fmt(p['minimo_grv'])}" for p in perto_a
        )
    fora = [p for p in itens if p["fora_do_comum"]][:5]
    if fora:
        texto += "\n\nFora do comum, vale olhar primeiro:\n" + "\n".join(
            f"• {p['codigo']} {p['descricao'][:40]}: {'; '.join(p['fora_do_comum'])}" for p in fora
        )
    return texto + "\n\nPara ver a conta de cada item e autorizar: Estoque › Mín. e lote."


def _lead_time(p: dict[str, Any]) -> str:
    dias = ml_svc._fmt(p.get("lead_time_dias"), 0)
    if p.get("lead_time_fonte") == "historico":
        return f"{dias} dias, das {p.get('lead_time_amostras')} entrega(s) do item"
    if p.get("lead_time_fonte") == "fornecedor":
        return f"{dias} dias, do último fornecedor (o item não teve entrega na janela)"
    return f"{dias} dias, o padrão (sem entrega do item nem do último fornecedor na janela)"


def _conta(row: dict[str, Any], p: dict[str, Any]) -> list[str]:
    f = ml_svc._fmt
    un = str(row.get("unidade") or "").strip()
    janela = p.get("janela_meses")
    linhas = [
        f"• Consumo: {f(p.get('consumo_janela'))} {un} em {janela} meses ({f(p.get('consumo_mensal'))}/mês), "
        f"saída em {p.get('meses_com_saida')} de {p.get('meses_analisados')} meses: demanda {str(p.get('tipo_demanda_label') or '').lower()}, "
        f"curva {p.get('classe_abc')}.",
        f"• Prazo de reposição: {_lead_time(p)}.",
        f"• Ponto de pedido: consumo no prazo ({f(p.get('consumo_mensal'))}/mês × {f(float(p.get('lead_time_dias') or 0) / _DIAS_POR_MES, 2)} mês) "
        f"+ segurança {f(p.get('estoque_seguranca'))} {un} (nível de serviço {f(p.get('nivel_servico_pct'), 1)}%) = {f(p.get('ponto_pedido'))} {un}.",
    ]
    if p.get("tipo_demanda") in ("intermitente", "esporadico"):
        linhas.append(
            f"• Demanda esporádica: o mínimo é o maior entre o ponto de pedido e 1 retirada típica "
            f"({f(p.get('retirada_tipica'))} {un}) → mínimo {f(p.get('estoque_minimo_sugerido'))} {un}."
        )
    else:
        linhas.append(f"• Mínimo = ponto de pedido = {f(p.get('estoque_minimo_sugerido'))} {un}.")
    teto = float(p.get("consumo_mensal") or 0) * float(p.get("cobertura_lote_meses") or 0)
    cobertura = f"{f(p.get('cobertura_lote_meses'), 1)} meses de consumo ({f(teto)} {un})"
    if p.get("lote_economico") is None:
        lote = f"• Lote: sem custo no GRV, então vai pela cobertura máxima ({cobertura})"
    elif p.get("lote_origem") == "limitado":
        lote = f"• Lote: o econômico daria {f(p.get('lote_economico'))} {un}, limitado a {cobertura}"
    else:
        lote = f"• Lote: econômico (custo do pedido × custo de manter) = {f(p.get('lote_economico'))} {un}"
    if p.get("multiplo_compra"):
        lote += f", arredondado para múltiplo de {f(p.get('multiplo_compra'))} {un}"
    if p.get("lote_origem") == "minimo":
        lote += f"; nunca menor que o mínimo ({f(p.get('estoque_minimo_sugerido'))} {un}), senão a compra com o saldo zerado não volta ao mínimo"
    linhas.append(f"{lote} → lote {f(p.get('lote_economico_sugerido'))} {un}.")
    return linhas


def explicar_item(codigo: str) -> str:
    dados = ml_svc.coletar()
    row = next((r for b in dados["blocos"] for r in b["itens"] if str(r["codigo"]).strip().upper() == codigo), None)
    if not row:
        return (f"Não achei o {codigo} nas visões de material comprado do Estoque "
                "(matéria-prima, revenda, insumos, EPI e uniformes, embalagem).")
    p = row.get("planejamento") or {}
    f = ml_svc._fmt
    un = str(row.get("unidade") or "").strip()
    pendente = next((x for x in ml_svc.pendencias(dados["blocos"]) if x["codigo"].upper() == codigo), None)
    cab = [
        f"{row['codigo']} · {str(row.get('descricao') or '').strip()}",
        f"Disponível: {f(row.get('saldo_disponivel'))} {un}. "
        f"No GRV: mínimo {f(pendente['minimo_grv'] if pendente else row.get('estoque_minimo'))}, "
        f"lote {f(pendente['lote_grv'] if pendente else row.get('lote_economico'))}.",
    ]
    if not p:
        return "\n".join(cab + ["Sem histórico do GRV para sugerir mínimo e lote agora."])
    if p.get("tipo_demanda") == "novo":
        return "\n".join(cab + [f"Item novo (desde {str(p.get('primeira_movimentacao') or '')[:10]}): ainda sem histórico para sugerir."])
    if p.get("nao_comprar"):
        corpo = ["Marcado como não comprar mais: mínimo e lote sugeridos são zero."]
    elif p.get("tipo_demanda") == "sem_giro":
        corpo = [f"Nada saiu em {p.get('janela_meses')} meses: sugerido zero (não estocar)."]
    else:
        corpo = [f"Sugerido: mínimo {f(p.get('estoque_minimo_sugerido'))} {un}, lote {f(p.get('lote_economico_sugerido'))} {un}.",
                 "", "Como cheguei nisso:", *_conta(row, p)]
    motivos = (pendente or {}).get("fora_do_comum") or ml_svc.motivos_fora_do_comum(row, p)
    if motivos:
        corpo += ["", "⚠️ Fora do comum: " + "; ".join(motivos) + ". Vale olhar antes de autorizar."]
    if pendente and pendente.get("lote_motivo") and pendente["muda_lote"]:
        corpo += ["", f"Lote para o GRV agora: {f(pendente['lote_sugerido'])} {un} ({pendente['lote_motivo']})."]
    automatico = ml_svc.automaticos().get(codigo)
    if automatico:
        corpo += ["", f"Está no automático (ligado por {automatico['ligado_por']}): o Sync grava sozinho na rotina diária"
                  + (", menos enquanto estiver fora do comum." if motivos else ".")]
    if pendente and pendente["perto_minimo"]:
        corpo += ["", f"🔴 Perto do mínimo (posição {f(pendente['posicao'])} {un}): o GRV vai comprar com o mínimo/lote que está lá hoje."]
    if pendente:
        corpo += ["", "Está na lista para revisar: Estoque › Mín. e lote."]
    else:
        corpo += ["", "O GRV já está igual ao sugerido."]
    return "\n".join(cab + [""] + corpo)
