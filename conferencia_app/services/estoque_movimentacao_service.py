"""Movimentação de estoque do depósito 1 (Logística > Inventário >
Movimentação de estoque e slide da TV em /painel).

O movimento vem cru do kardex do GRV pela bridge; aqui ele ganha o tipo que
o time reconhece (entrada por NF, entrada de produção, saída para OS...), o
documento e o valor. Nada é gravado: é sempre o GRV de agora.

Regras do kardex (conferidas no GRV em 09/12/2026):
- tipo 0 entrada, 1 saída, 2 transferência (sai de um depósito e entra no
  outro), 9 transformação. A saída com OS é transferência do 1 para o 2.
- O sentido é o sinal da quantidade no depósito 1; estorno vem com o sinal
  trocado e "ESTORNO" na observação.
- Inventário remove o saldo todo e lança o contado: as duas linhas viram um
  ajuste só, com a diferença.
- A observação vem do GRV com acento às vezes trocado por "?": os padrões
  abaixo não dependem de letra acentuada.
"""
from __future__ import annotations

import re
import time
from datetime import date
from typing import Any

from ..tempo import agora_br
from . import erp_estoque_service as erp

MAX_DIAS = 31

TABELAS_INVENTARIO = {"TINVENT_DEP", "INVENTARIO_API"}

# Hoje muda a cada minuto; dia passado quase não muda. O cache segura a TV e
# quem fica atualizando a tela de bater no GRV toda hora.
_CACHE: dict[tuple[date, date], tuple[float, dict[str, Any]]] = {}
CACHE_HOJE_S = 60
CACHE_PASSADO_S = 600


def parse_periodo(inicio: str | None, fim: str | None) -> tuple[date, date]:
    hoje = agora_br().date()
    try:
        d_inicio = date.fromisoformat(str(inicio)[:10]) if inicio else hoje
        d_fim = date.fromisoformat(str(fim)[:10]) if fim else d_inicio
    except ValueError:
        raise ValueError("Data inválida.") from None
    if d_inicio > d_fim:
        raise ValueError("A data inicial é maior que a final.")
    if (d_fim - d_inicio).days >= MAX_DIAS:
        raise ValueError(f"Período máximo de {MAX_DIAS} dias.")
    return d_inicio, d_fim


def _numero(padrao: str, texto: str) -> str:
    m = re.search(padrao, texto)
    return m.group(1) if m else ""


def _tipo(tabela: str, tipo: int, qtde: float) -> str:
    entrada = qtde > 0
    if tabela in TABELAS_INVENTARIO:
        return "Ajuste de inventário"
    if tipo == 9:
        return "Transformação"
    if tabela == "TCOMPRAS":
        return "Entrada por NF" if tipo == 0 else "Retorno de terceiros"
    if tabela == "TOS":
        return "Entrada de produção" if tipo == 0 else "Consumo de OS"
    if tabela == "TNOTA_FISCAL":
        if tipo == 0:
            return "Entrada por NF própria"
        if tipo == 1:
            return "Saída por NF"
        return "Retorno de terceiros" if entrada else "Remessa para terceiros"
    if tabela == "TSAIDA_E":
        return "Saída para OS" if tipo == 2 else "Saída avulsa"
    if tabela == "TORD_COM":
        return "Remessa para terceiros"
    if tabela == "TPRODUTO" and tipo == 2:
        return "Transferência de depósito"
    return "Outros"


def _documento(tabela: str, chave: str, obs: str) -> str:
    os_ = _numero(r"\bOS:\s*(\d+)", obs) or _numero(r"SERVI.O\s*:\s*(\d+)", obs)
    if os_:
        return f"OS {os_}"
    if tabela == "TNOTA_FISCAL":
        nf = _numero(r"NOTA:\s*(\d+)", obs) or _numero(r"N.MERO:\s*(\d+)", obs) or chave.split(";")[-1]
        return f"NF {nf}" if nf else ""
    nf = _numero(r"\bNF:\s*(\d+)", obs)
    if nf:
        return f"NF {nf}"
    if tabela == "TSAIDA_E":
        saida = _numero(r"SA.DA C.D\.\s*(\d+)", obs)
        return f"Saída {saida}" if saida else ""
    if tabela in TABELAS_INVENTARIO:
        return "Inventário " + (chave.split(";")[-1] if chave else "")
    return ""


def _deposito_outro(obs: str, depositos: dict[str, str]) -> str:
    """Transferência: o kardex do depósito 1 não traz o outro lado na coluna
    de destino (vem 0); ele está na observação."""
    cod = _numero(r"DESTINO:?\s*(\d+)", obs)
    if not cod or cod == "1":
        return ""
    nome = depositos.get(cod) or ""
    return f"{cod} - {nome}".strip(" -")


def classificar(movimentos: list[dict], depositos: dict[str, str]) -> list[dict]:
    """Linhas cruas do kardex -> linhas da tela, mais recente primeiro."""
    linhas: list[dict] = []
    inventario: dict[tuple, dict] = {}
    for m in movimentos:
        tabela = str(m.get("tabela") or "").upper()
        tipo = int(m.get("tipo") or 0)
        qtde = float(m.get("qtde") or 0)
        obs = str(m.get("obs") or "")
        chave = str(m.get("chave") or "")
        custo = float(m.get("custo") or 0)
        if tabela in TABELAS_INVENTARIO:
            k = (tabela, chave, m.get("codigo"))
            atual = inventario.get(k)
            if atual:
                atual["qtde"] += qtde
                atual["_valor"] += qtde * custo
                atual["data"] = max(atual["data"], str(m.get("data") or ""))
                continue
        estorno = "ESTORNO" in obs.upper()
        nome_tipo = _tipo(tabela, tipo, qtde)
        linha = {
            "id": m.get("id"),
            "data": str(m.get("data") or ""),
            "tipo": ("Estorno: " + nome_tipo) if estorno and tabela not in TABELAS_INVENTARIO else nome_tipo,
            "codigo": m.get("codigo") or "",
            "descricao": m.get("descricao") or "",
            "familia": m.get("familia") or "",
            "unidade": m.get("unidade") or "",
            "qtde": qtde,
            "saldo": m.get("saldo"),
            "custo": custo,
            "documento": _documento(tabela, chave, obs),
            "deposito_outro": _deposito_outro(obs, depositos) if tipo == 2 else "",
            "usuario": str(m.get("usuario") or "").strip(),
            "obs": obs,
            "_valor": qtde * custo,
        }
        if tabela in TABELAS_INVENTARIO:
            inventario[(tabela, chave, m.get("codigo"))] = linha
        linhas.append(linha)
    resultado = []
    for linha in linhas:
        qtde = linha["qtde"]
        if abs(qtde) < 0.000001:
            continue  # inventário que bateu: não mexeu no estoque
        valor = linha.pop("_valor")
        linha["qtde"] = round(qtde, 4)
        linha["valor"] = round(valor, 2)
        linha["sentido"] = "entrada" if qtde > 0 else "saida"
        resultado.append(linha)
    resultado.sort(key=lambda l: (l["data"], str(l["id"] or "")), reverse=True)
    return resultado


def resumir(linhas: list[dict]) -> dict[str, Any]:
    """Totais do período: entradas, saídas e cada tipo (qtde de movimentos e R$)."""
    totais = {s: {"movimentos": 0, "valor": 0.0} for s in ("entrada", "saida")}
    por_tipo: dict[tuple[str, str], dict] = {}
    for l in linhas:
        s = l["sentido"]
        totais[s]["movimentos"] += 1
        totais[s]["valor"] += abs(l["valor"])
        t = por_tipo.setdefault((l["tipo"], s), {"tipo": l["tipo"], "sentido": s, "movimentos": 0, "valor": 0.0})
        t["movimentos"] += 1
        t["valor"] += abs(l["valor"])
    for t in list(totais.values()) + list(por_tipo.values()):
        t["valor"] = round(t["valor"], 2)
    return {
        "entradas": totais["entrada"],
        "saidas": totais["saida"],
        "por_tipo": sorted(por_tipo.values(), key=lambda t: -t["valor"]),
        "usuarios": sorted({l["usuario"] for l in linhas if l["usuario"]}),
    }


def consultar(inicio: date, fim: date) -> dict[str, Any]:
    """Movimentação do período, classificada e resumida. GRV fora não derruba
    a tela: volta vazio com `disponivel: False` e o erro."""
    hoje = agora_br().date()
    agora = time.monotonic()
    ttl = CACHE_HOJE_S if fim >= hoje else CACHE_PASSADO_S
    em_cache = _CACHE.get((inicio, fim))
    if em_cache and agora - em_cache[0] < ttl:
        return em_cache[1]
    bruto = erp.buscar_movimentos_estoque(inicio, fim)
    if not bruto.get("disponivel"):
        return {"disponivel": False, "erro": bruto.get("erro") or "GRV indisponível.", "movimentos": [], "resumo": resumir([])}
    linhas = classificar(bruto.get("movimentos") or [], bruto.get("depositos") or {})
    dados = {
        "disponivel": True,
        "inicio": inicio.isoformat(),
        "fim": fim.isoformat(),
        "gerado_em": agora_br().isoformat(),
        "movimentos": linhas,
        "resumo": resumir(linhas),
    }
    if len(_CACHE) > 50:
        _CACHE.clear()
    _CACHE[(inicio, fim)] = (agora, dados)
    return dados
