"""Metricas da Preparacao (simulacao do inventario geral com o time, 30/11/2026).

Tudo e' calculado das leituras e dos eventos na hora de mostrar; nada fica
gravado. Regras:

  - Tempo: intervalo entre registros seguidos da mesma pessoa. Acima de
    PAUSA_MIN e' parada e sai do ritmo; se foi na troca de contagem (esperando
    receber outra lista), e' espera e nao conta. Leitura excluida conta tempo (o trabalho foi feito).
  - Acerto da contagem: soma da pessoa/rodada igual ao resultado final do
    item. Nao depende do sistema estar certo (3a = 2a -> as duas acertaram).
  - Acuracidade limpa: sem item que o ERP movimentou durante a simulacao e sem
    item distribuido so' em parte dos enderecos (a falta seria falsa).
"""
from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from datetime import timedelta
from io import BytesIO
from statistics import median

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from sqlalchemy.orm import selectinload

from ..extensions import db
from ..models import EstoqueGrvEspelho as EspelhoLinha
from ..models import InventarioGeral as Inventario
from ..models import InventarioGeralEvento as Evento
from ..models import InventarioGeralItem as Item
from ..models import InventarioGeralLeitura as Leitura
from ..models import InventarioGeralPreparacao as Preparacao
from ..models import InventarioGeralRetratoErp as RetratoErp
from ..models import InventarioGeralRetratoGrv as RetratoGrv
from ..tempo import agora_br
from . import inventario_geral_service as svc

PAUSA_MIN = 10          # intervalo acima disso e' parada
MESMO_REGISTRO_SEG = 3  # varios lotes salvos juntos sao um registro so'
FAIXA_MIN = 15          # grafico de ritmo

_CONCLUIDOS = (Item.STATUS_CONFERE, Item.STATUS_DIVERGENCIA)

# Mensagem do servico -> tipo curto (o texto inteiro vai no Excel).
_TIPOS_ERRO = (
    ("não encontrado entre os produtos", "Código não encontrado"),
    ("controlado por lote", "Lote não informado"),
    ("mais de uma vez", "Lote repetido"),
    ("outra pessoa", "Segunda pela mesma pessoa"),
    ("ainda está com", "Lista ainda não transferida"),
    ("já foi apurado", "Item já encerrado"),
    ("sem saldo no sistema", "Zero de item sem saldo"),
    ("quantidade", "Quantidade inválida"),
    ("leia ou digite o local", "Local não informado"),
    ("inventário", "Número do inventário errado"),
)


def _tipo_erro(mensagem: str) -> str:
    texto = (mensagem or "").lower()
    return next((rotulo for trecho, rotulo in _TIPOS_ERRO if trecho in texto), "Outro")


def _norm(valor) -> str:
    return str(valor or "").strip().upper()


def _pct(parte, total) -> float | None:
    return round(parte / total * 100, 1) if total else None


def simulacoes() -> list[dict]:
    """Todas as Preparacoes, a mais nova primeiro (seletor da tela)."""
    numeros = svc.numeros()
    rows = (db.session.query(Inventario.id, Inventario.descricao, Inventario.status)
            .join(Preparacao, Preparacao.inventario_id == Inventario.id)
            .filter(Inventario.id.notin_(svc.excluidos())).order_by(Inventario.id.desc()).all())
    return [{"id": i, "numero": numeros.get(i), "descricao": d, "status": s} for i, d, s in rows]


# ── Registros no tempo ──────────────────────────────────────────────────
def _registros(leituras: list[dict]) -> dict[str, list[dict]]:
    """Por pessoa, em ordem: um registro por "Salvar" (os lotes salvos juntos
    entram juntos), com o intervalo desde o anterior."""
    por_pessoa: dict[str, list[dict]] = defaultdict(list)
    for l in sorted(leituras, key=lambda x: (x["em"], x["ordem"])):
        fila = por_pessoa[l["pessoa"]]
        ultimo = fila[-1] if fila else None
        if (ultimo and ultimo["codigo"] == l["codigo"] and ultimo["local"] == l["local"] and l["lote"]
                and ultimo["rodada"] == l["rodada"]
                and (l["em"] - ultimo["em"]).total_seconds() <= MESMO_REGISTRO_SEG):
            ultimo["linhas"] += 1
            continue
        fila.append({**l, "linhas": 1, "segundos": None, "parada": False})
    return por_pessoa


def _medir_intervalos(registros: dict[str, list[dict]], entradas: dict[str, list]) -> None:
    for pessoa, fila in registros.items():
        anterior = None
        for r in fila:
            if anterior and anterior["rodada"] == r["rodada"]:
                inicio = anterior["em"]
            else:  # mudou de contagem: conta desde que entrou ou recebeu a lista transferida
                chegadas = [e for e in entradas.get(pessoa, []) if e <= r["em"] and (not anterior or e > anterior["em"])]
                inicio = max(chegadas) if chegadas else None
                if inicio is None and anterior and (r["em"] - anterior["em"]).total_seconds() <= PAUSA_MIN * 60:
                    inicio = anterior["em"]
            if inicio is not None:
                r["segundos"] = max(0.0, (r["em"] - inicio).total_seconds())
                r["parada"] = r["segundos"] > PAUSA_MIN * 60
            anterior = r


def _tempo(registros: list[dict]) -> dict:
    ativos = [r["segundos"] for r in registros if r["segundos"] is not None and not r["parada"]]
    parados = [r["segundos"] for r in registros if r["parada"]]
    ativo = sum(ativos)
    return {
        "registros": len(registros), "ativo_seg": round(ativo), "paradas": len(parados), "parado_seg": round(sum(parados)),
        "mediana_seg": round(median(ativos)) if ativos else None,
        "por_hora": round(len(ativos) / (ativo / 3600), 1) if ativo > 0 else None,
    }


# ── Montagem ────────────────────────────────────────────────────────────
def _custos(inv: Inventario, codigos: set[str]) -> dict[str, float]:
    """Encerrado: os custos congelados. Em andamento: o espelho do GRV."""
    if inv.resultado:
        return {k: v for k, v in json.loads(inv.resultado.custos or "{}").items() if v is not None}
    soma: dict[str, list[float]] = {}
    for codigo, custo, qtde in db.session.query(EspelhoLinha.codigo, EspelhoLinha.custo_medio, EspelhoLinha.qtde_total):
        chave = _norm(codigo)
        if custo is None or chave not in codigos:
            continue
        acc = soma.setdefault(chave, [0.0, 0.0, float(custo)])
        acc[0] += float(custo) * max(qtde or 0, 0)
        acc[1] += max(qtde or 0, 0)
    return {k: (v[0] / v[1] if v[1] else v[2]) for k, v in soma.items()}


def montar(inv: Inventario) -> dict:
    agora = agora_br()
    itens = svc.itens_com_leituras(inv)
    ids_escopo = {i.id for i in itens}
    eventos = Evento.query.filter_by(inventario_id=inv.id).order_by(Evento.id).all()
    dists = [d for d in svc.distribuicoes(inv) if not d.cancelado_em]
    leituras_db = (Leitura.query.filter_by(inventario_id=inv.id).options(selectinload(Leitura.item))
                   .order_by(Leitura.id).all())

    leituras = [{"pessoa": _norm(l.lido_por), "em": l.lido_em, "ordem": l.id, "codigo": _norm(l.item.codigo_interno),
                 "descricao": l.item.descricao, "lote": l.item.lote, "local": _norm(l.local), "rodada": l.rodada,
                 "recontagem": l.recontagem, "quantidade": l.quantidade, "item_id": l.item_id, "excluida": False,
                 "fora_da_lista": l.item_id not in ids_escopo}
                for l in leituras_db]
    excluidas = [{"pessoa": _norm(e.detalhe or e.usuario), "em": e.lido_em, "ordem": 0, "codigo": _norm(e.codigo),
                  "descricao": "", "lote": None, "local": _norm(e.local), "rodada": e.rodada, "recontagem": 0,
                  "quantidade": e.quantidade, "item_id": None, "excluida": True, "fora_da_lista": False,
                  "excluida_por": e.usuario, "excluida_em": e.em}
                 for e in eventos if e.tipo == Evento.EXCLUSAO and e.lido_em]
    entradas: dict[str, list] = defaultdict(list)
    for e in eventos:
        if e.tipo == Evento.ENTRADA:
            entradas[_norm(e.usuario)].append(e.em)
    for d in dists:
        for t in d.transferencias:
            entradas[_norm(t.para)].append(t.transferido_em)
    registros = _registros(leituras + excluidas)
    _medir_intervalos(registros, entradas)
    todos = sorted((r for fila in registros.values() for r in fila), key=lambda r: r["em"])

    # ── Itens: movimento, distribuicao parcial, inconsistencia do ERP ──
    movidos = {e.codigo for e in eventos if e.tipo == Evento.MOVIMENTO}
    conferencias = [e for e in eventos if e.tipo in (Evento.MOVIMENTO_OK, Evento.MOVIMENTO_FALHOU)]
    retrato_erp = RetratoErp.query.filter_by(inventario_id=inv.id).first()
    inconsistentes = set(json.loads(retrato_erp.inconsistentes or "[]")) if retrato_erp else set()
    enderecos: dict[str, set[str]] = defaultdict(set)
    for codigo, local in db.session.query(RetratoGrv.codigo, RetratoGrv.localizacao).filter_by(inventario_id=inv.id):
        if _norm(local):
            enderecos[_norm(codigo)].add(_norm(local))
    distribuidos: dict[str, set[str]] = defaultdict(set)
    for d in dists:
        for l in d.itens:
            distribuidos[_norm(l.codigo)].add(_norm(l.endereco))
    parciais = {c for c, locais in distribuidos.items() if enderecos.get(c, set()) - locais}

    custos = _custos(inv, {_norm(i.codigo_interno) for i in itens})
    linhas, acertos = [], defaultdict(lambda: {2: [0, 0], 3: [0, 0]})
    for i in itens:
        codigo = _norm(i.codigo_interno)
        concluido = i.status in _CONCLUIDOS
        movido, parcial = str(i.cod_produto) in movidos, codigo in parciais
        custo = custos.get(codigo)
        dif = (i.qtde_final - i.qtde_sistema) if i.qtde_final is not None else None
        linhas.append({
            "codigo": i.codigo_interno, "descricao": i.descricao, "unidade": i.unidade, "lote": i.lote,
            "sistema": i.qtde_sistema, "contagem2": i.contagem2, "contagem3": i.contagem3, "final": i.qtde_final,
            "diferenca": dif, "valor": round(dif * custo, 2) if dif is not None and custo is not None else None,
            "custo": custo, "status": i.status, "recontagens": i.recontagens or 0, "movido": movido, "parcial": parcial,
            "inconsistente": i.cod_produto in inconsistentes, "concluido": concluido,
            "lido_2a": any(l.rodada == 2 for l in i.leituras), "lido_3a": any(l.rodada == 3 for l in i.leituras), "sem_saldo": i.adicionado_manual,
            "pessoas": ", ".join(sorted({_norm(l.lido_por) for l in i.leituras})),
        })
        # Acerto por pessoa: cada soma (rodada, recontagem) contra o final.
        if concluido and i.qtde_final is not None:
            grupos: dict[tuple, list] = defaultdict(list)
            for l in i.leituras:
                grupos[(l.rodada, l.recontagem)].append(l)
            for (rodada, _rec), ls in grupos.items():
                certo = svc._igual(sum(l.quantidade for l in ls), i.qtde_final)
                for pessoa in {_norm(l.lido_por) for l in ls}:
                    acertos[pessoa][rodada][1] += 1
                    acertos[pessoa][rodada][0] += 1 if certo else 0

    concluidas = [l for l in linhas if l["concluido"]]
    limpas = [l for l in concluidas if not l["movido"] and not l["parcial"]]
    conferem = [l for l in concluidas if l["status"] == Item.STATUS_CONFERE]

    def financeiro(ls):
        com = [l for l in ls if l["custo"] is not None]
        base = sum(l["sistema"] * l["custo"] for l in com)
        absoluta = sum(abs(l["diferenca"] or 0) * l["custo"] for l in com)
        return {"sistema": round(base, 2), "diferenca": round(sum((l["diferenca"] or 0) * l["custo"] for l in com), 2),
                "absoluta": round(absoluta, 2), "sem_custo": len(ls) - len(com),
                "acuracidade": round(max(0.0, 1 - absoluta / base) * 100, 1) if base > 0 else None}

    apurados2 = [l for l in linhas if l["status"] != Item.STATUS_PENDENTE or l["recontagens"]]
    duas = [l for l in linhas if l["lido_2a"] and l["lido_3a"] and l["contagem2"] is not None and l["contagem3"] is not None]
    discordam = [l for l in duas if not svc._igual(l["contagem2"], l["contagem3"])]
    sem_segunda = [l for l in linhas if l["contagem3"] is not None and not l["lido_3a"]]
    foram_3a = [l for l in apurados2 if l["status"] in (Item.STATUS_AGUARDA_3A, Item.STATUS_DIVERGENCIA,
                                                         Item.STATUS_SEM_CORRESPONDENCIA)
                or l["contagem3"] is not None or l["recontagens"]]
    esquecidos = [l for l in linhas if l["status"] != Item.STATUS_PENDENTE and not l["lido_2a"] and (l["final"] or 0) > 0]
    soma2, acerto2 = sum(a[2][1] for a in acertos.values()), sum(a[2][0] for a in acertos.values())
    soma3, acerto3 = sum(a[3][1] for a in acertos.values()), sum(a[3][0] for a in acertos.values())

    # ── Enderecos e leituras repetidas ──
    vistos: dict[tuple, dict] = {}
    for l in leituras:
        esperados = enderecos.get(l["codigo"])
        if not l["fora_da_lista"] and esperados:
            vistos.setdefault((l["codigo"], l["local"]), {
                "codigo": l["codigo"], "descricao": l["descricao"], "local": l["local"], "pessoa": l["pessoa"],
                "grv": ", ".join(sorted(esperados)), "ok": l["local"] in esperados})
    fora_endereco = [v for v in vistos.values() if not v["ok"]]
    grupos = defaultdict(list)
    for l in leituras:
        grupos[(l["item_id"], l["rodada"], l["recontagem"], l["local"])].append(l)
    repetidas = [{"codigo": ls[0]["codigo"], "descricao": ls[0]["descricao"], "lote": ls[0]["lote"], "local": ls[0]["local"],
                  "rodada": ls[0]["rodada"], "pessoas": ", ".join(sorted({l["pessoa"] for l in ls})),
                  "quantidades": " + ".join(f"{l['quantidade']:g}" for l in ls),
                  "dobro": len({l["pessoa"] for l in ls}) > 1}
                 for ls in grupos.values() if len(ls) > 1]
    repetidas.sort(key=lambda r: not r["dobro"])

    # ── Pessoas ──
    erros = [e for e in eventos if e.tipo == Evento.ERRO]
    rede = Counter()
    for e in eventos:
        if e.tipo == Evento.REDE:
            rede[_norm(e.usuario)] += int(e.quantidade or 0)
    planejado, feito = Counter(), Counter()

    def somar(pessoa, itens_lista, lidos):
        planejado[_norm(pessoa)] += len(itens_lista)
        feito[_norm(pessoa)] += sum(1 for l in itens_lista if svc.linha_lida(l, lidos))

    chegou: dict[str, list] = defaultdict(list)
    for e in eventos:
        if e.tipo == Evento.ENTRADA:
            chegou[_norm(e.usuario)].append(e.em)
    for d in dists:
        corte = d.transferencias[0].transferido_em if d.transferencias else None
        somar(d.conferente, d.itens, svc.locais_lidos(inv, ate=corte))
        if corte:
            somar(svc.com_quem(d), d.itens, svc.locais_lidos(inv, desde=corte))
    pessoas = []
    for p in sorted(set(registros) | set(planejado) | set(entradas)):
        fila = registros.get(p, [])
        minhas = [l for l in leituras if l["pessoa"] == p]
        a2, a3 = acertos[p][2] if p in acertos else [0, 0], acertos[p][3] if p in acertos else [0, 0]
        pessoas.append({
            "pessoa": p, "entrada": min(chegou[p]).strftime("%H:%M") if chegou.get(p) else None,
            "primeira": fila[0]["em"].strftime("%H:%M") if fila else None,
            "ultima": fila[-1]["em"].strftime("%H:%M") if fila else None,
            "leituras": len(minhas), "itens": len({l["item_id"] for l in minhas}), "locais": len({l["local"] for l in minhas}),
            **_tempo(fila), "planejado": planejado[p], "lido": feito[p],
            "conferidas2": a2[1], "certas2": a2[0], "acerto2": _pct(a2[0], a2[1]),
            "conferidas3": a3[1], "certas3": a3[0], "acerto3": _pct(a3[0], a3[1]),
            "erros": sum(1 for e in erros if _norm(e.usuario) == p),
            "exclusoes": sum(1 for l in excluidas if l["pessoa"] == p), "rede": rede[p],
        })
    pessoas.sort(key=lambda x: -x["leituras"])

    # ── Rodadas, ritmo e projecao ──
    # Encerrada quando nao sobra linha na fase (as listas sao transferidas uma a uma).
    abertas = {2: any(l["status"] == Item.STATUS_PENDENTE for l in linhas),
               3: any(l["status"] in (Item.STATUS_PENDENTE, Item.STATUS_AGUARDA_3A) for l in linhas)}
    rodadas, horas_linha = [], {}
    for n in (2, 3):
        fila = [r for r in todos if r["rodada"] == n]
        if not fila:
            continue
        inicio, fim = fila[0]["em"], fila[-1]["em"]
        t = _tempo(fila)
        unicas = len({l["item_id"] for l in leituras if l["rodada"] == n})
        # Tempo so' ate' o ultimo registro: a espera do gestor pra encerrar nao e' contagem.
        if unicas and t["ativo_seg"]:
            horas_linha[n] = (t["ativo_seg"] + t["parado_seg"]) / 3600 / unicas
        rodadas.append({"rodada": n, "inicio": inicio.strftime("%d/%m %H:%M"), "fim": fim.strftime("%d/%m %H:%M"),
                        "encerrada": not abertas[n], "minutos": round((fim - inicio).total_seconds() / 60),
                        "pessoas": len({r["pessoa"] for r in fila}), "linhas": unicas, **t})
    ritmo = []
    if todos:
        faixas = Counter()
        for r in todos:
            faixas[r["em"].replace(minute=r["em"].minute // FAIXA_MIN * FAIXA_MIN, second=0, microsecond=0)] += 1
        inicio, fim = min(faixas), max(faixas)
        # Faixa sem registro aparece zerada; simulacao de varios dias mostra so' as que tem.
        if fim - inicio <= timedelta(hours=14):
            while inicio < fim:
                inicio += timedelta(minutes=FAIXA_MIN)
                faixas.setdefault(inicio, 0)
        ritmo = [{"hora": k.strftime("%H:%M"), "dia": k.strftime("%d/%m"), "registros": faixas[k]} for k in sorted(faixas)]
    total_estoque = db.session.query(db.func.count(Item.id)).filter(
        Item.inventario_id == inv.id, Item.adicionado_manual.is_(False)).scalar() or 0
    taxa3 = len(foram_3a) / len(apurados2) if apurados2 else 1.0  # todo item tem a segunda contagem
    projecao = None
    if horas_linha.get(2):
        hora3 = horas_linha.get(3, horas_linha[2])
        horas2, horas3 = total_estoque * horas_linha[2], total_estoque * taxa3 * hora3
        projecao = {"linhas": total_estoque, "horas2": round(horas2, 1), "horas3": round(horas3, 1),
                    "horas_pessoa": round(horas2 + horas3, 1), "taxa3": round(taxa3 * 100, 1),
                    "pessoas": len(registros), "sem_3a": 3 not in horas_linha}

    lentos = sorted((r for r in todos if r["segundos"] and not r["parada"]), key=lambda r: -r["segundos"])[:15]
    return {
        "id": inv.id, "numero": svc.numero(inv), "descricao": inv.descricao, "status": inv.status,
        "aberto_em": inv.aberto_em.strftime("%d/%m/%Y %H:%M") if inv.aberto_em else None,
        "atualizado": agora.strftime("%H:%M:%S"), "pausa_min": PAUSA_MIN,
        "resumo": {
            "linhas": len(linhas), "lidas": sum(1 for l in linhas if l["lido_2a"]), "concluidas": len(concluidas),
            "conferem": len(conferem), "divergencias": len(concluidas) - len(conferem),
            "acuracidade": _pct(len(conferem), len(concluidas)),
            "limpas": len(limpas), "acuracidade_limpa": _pct(sum(1 for l in limpas if l["status"] == Item.STATUS_CONFERE), len(limpas)),
            "financeiro": financeiro(concluidas), "financeiro_limpo": financeiro(limpas),
            "movidos": sum(1 for l in linhas if l["movido"]), "parciais": sum(1 for l in linhas if l["parcial"]),
            "inconsistentes": sum(1 for l in linhas if l["inconsistente"]),
            "movimento_em": conferencias[-1].em.strftime("%H:%M") if conferencias else None,
            "movimento_falhou": bool(conferencias and conferencias[-1].tipo == Evento.MOVIMENTO_FALHOU),
            "acerto2": _pct(acerto2, soma2), "conferidas2": soma2, "certas2": acerto2,
            "acerto3": _pct(acerto3, soma3), "conferidas3": soma3, "certas3": acerto3,
            **{f"geral_{k}": v for k, v in _tempo(todos).items()},
        },
        "retrabalho": {
            "duas": len(duas), "discordam": len(discordam), "taxa_discordam": _pct(len(discordam), len(duas)),
            "sem_segunda": len(sem_segunda),
            "sem_correspondencia": sum(1 for l in linhas if l["status"] == Item.STATUS_SEM_CORRESPONDENCIA),
            "recontagens": sum(l["recontagens"] for l in linhas), "esquecidos": len(esquecidos),
            "exclusoes": len(excluidas), "erros": len(erros), "rede": sum(rede.values()),
            "dobro": sum(1 for r in repetidas if r["dobro"]), "repetidas": sum(1 for r in repetidas if not r["dobro"]),
            "fora_da_lista": len({l["item_id"] for l in leituras if l["fora_da_lista"]}),
            "sem_saldo": sum(1 for l in linhas if l["sem_saldo"]),
        },
        "endereco": {"total": len(vistos), "certos": len(vistos) - len(fora_endereco),
                     "pct": _pct(len(vistos) - len(fora_endereco), len(vistos)), "fora": fora_endereco},
        "rodadas": rodadas, "ritmo": ritmo, "projecao": projecao, "pessoas": pessoas,
        "erros_tipo": [{"tipo": t, "n": n} for t, n in Counter(_tipo_erro(e.detalhe) for e in erros).most_common()],
        "erros_codigo": [{"codigo": c, "n": n} for c, n in Counter(_norm(e.codigo) for e in erros if e.codigo).most_common(10)],
        "repetidas": repetidas,
        "lentos": [{"pessoa": r["pessoa"], "codigo": r["codigo"], "descricao": r["descricao"], "local": r["local"],
                    "segundos": round(r["segundos"]), "hora": r["em"].strftime("%H:%M")} for r in lentos],
        "divergencias": sorted((l for l in concluidas if l["status"] == Item.STATUS_DIVERGENCIA),
                               key=lambda l: -abs(l["valor"] if l["valor"] is not None else 0)),
        "_linhas": linhas, "_registros": todos, "_erros": erros, "_excluidas": excluidas,
    }


def para_tela(inv: Inventario) -> dict:
    """Sem as listas grandes (so' o Excel usa)."""
    return {k: v for k, v in montar(inv).items() if not k.startswith("_")}


# ── Excel ───────────────────────────────────────────────────────────────
def _minutos(segundos) -> float | None:
    return None if segundos is None else round(segundos / 60, 1)


def gerar_excel(inv: Inventario) -> bytes:
    d = montar(inv)
    r, rt, fin = d["resumo"], d["retrabalho"], d["resumo"]["financeiro"]
    wb = Workbook()

    def aba(titulo, cabecalho, linhas, primeira=False):
        ws = wb.active if primeira else wb.create_sheet()
        ws.title = titulo
        ws.append(cabecalho)
        for c in ws[1]:
            c.font = Font(bold=True)
        ws.freeze_panes = "A2"
        for l in linhas:
            ws.append(l)
        for n, col in enumerate(ws.iter_cols(1, len(cabecalho), 1, min(ws.max_row, 300)), start=1):
            maior = max((len(str(c.value)) for c in col if c.value is not None), default=8)
            ws.column_dimensions[get_column_letter(n)].width = min(60, max(9, maior + 2))

    p = d["projecao"] or {}
    aba("Resumo", ["Indicador", "Valor"], [
        ["Simulação", d["numero"]], ["Descrição", d["descricao"] or ""], ["Aberta em", d["aberto_em"]], ["Status", d["status"]],
        ["Linhas da simulação", r["linhas"]], ["Linhas concluídas", r["concluidas"]],
        ["Acuracidade do estoque (%)", r["acuracidade"]],
        ["Acuracidade sem item movimentado/parcial (%)", r["acuracidade_limpa"]],
        ["Acuracidade em valor (%)", fin["acuracidade"]], ["Diferença líquida (R$)", fin["diferenca"]],
        ["Diferença absoluta (R$)", fin["absoluta"]],
        ["Acerto da 2ª contagem (%)", r["acerto2"]], ["Acerto da 3ª contagem (%)", r["acerto3"]],
        ["Registros por hora por pessoa", r["geral_por_hora"]], ["Tempo mediano por registro (s)", r["geral_mediana_seg"]],
        ["Itens contados por duas pessoas", rt["duas"]], ["Duas contagens diferentes (%)", rt["taxa_discordam"]],
        ["Encerrados sem a segunda leitura", rt["sem_segunda"]], ["Sem correspondência", rt["sem_correspondencia"]],
        ["Recontagens", rt["recontagens"]], ["Não lidos na 2ª, mas existiam", rt["esquecidos"]],
        ["Leituras excluídas", rt["exclusoes"]], ["Tentativas com erro", rt["erros"]], ["Quedas de rede", rt["rede"]],
        ["Lidos em dobro (duas pessoas, mesmo local)", rt["dobro"]], ["Repetidos pela mesma pessoa", rt["repetidas"]],
        ["Itens lidos fora da lista", rt["fora_da_lista"]], ["Endereço igual ao GRV (%)", d["endereco"]["pct"]],
        ["Itens movimentados no ERP durante", r["movidos"]], ["Itens distribuídos em parte dos endereços", r["parciais"]],
        ["Itens inconsistentes no ERP", r["inconsistentes"]],
        ["Projeção: linhas do estoque", p.get("linhas")], ["Projeção: horas-pessoa", p.get("horas_pessoa")],
        ["Projeção: horas com a mesma equipe", round(p["horas_pessoa"] / p["pessoas"], 1) if p.get("pessoas") else None],
    ], primeira=True)
    aba("Rodadas", ["Contagem", "Início", "Fim", "Encerrada", "Minutos", "Pessoas", "Linhas", "Registros", "Registros/h por pessoa"],
        [[f"{x['rodada']}ª", x["inicio"], x["fim"], "Sim" if x["encerrada"] else "Não", x["minutos"], x["pessoas"], x["linhas"],
          x["registros"], x["por_hora"]] for x in d["rodadas"]])
    aba("Por pessoa", ["Pessoa", "Entrou", "1ª leitura", "Última", "Leituras", "Itens", "Locais", "Tempo contando (min)", "Paradas",
                       "Tempo parado (min)", "Mediana por registro (s)", "Registros/h", "Planejado", "Lido", "Conferidas 2ª",
                       "Certas 2ª", "Acerto 2ª (%)", "Conferidas 3ª", "Certas 3ª", "Acerto 3ª (%)", "Erros", "Excluídas", "Quedas de rede"],
        [[x["pessoa"], x["entrada"], x["primeira"], x["ultima"], x["leituras"], x["itens"], x["locais"], _minutos(x["ativo_seg"]),
          x["paradas"], _minutos(x["parado_seg"]), x["mediana_seg"], x["por_hora"], x["planejado"], x["lido"], x["conferidas2"],
          x["certas2"], x["acerto2"], x["conferidas3"], x["certas3"], x["acerto3"], x["erros"], x["exclusoes"], x["rede"]]
         for x in d["pessoas"]])
    sim = lambda v: "Sim" if v else ""
    aba("Itens", ["Código", "Descrição", "Un.", "Lote", "Sistema", "2ª", "3ª", "Final", "Diferença", "Custo", "Diferença (R$)", "Status",
                  "Recontagens", "Movimentou no ERP", "Endereço parcial", "Inconsistente no ERP", "Contado por"],
        [[l["codigo"], l["descricao"], l["unidade"], l["lote"], l["sistema"], l["contagem2"], l["contagem3"], l["final"],
          l["diferenca"], l["custo"], l["valor"], l["status"], l["recontagens"], sim(l["movido"]), sim(l["parcial"]),
          sim(l["inconsistente"]), l["pessoas"]] for l in d["_linhas"]])
    aba("Registros", ["Hora", "Pessoa", "Contagem", "Local", "Código", "Descrição", "Lotes", "Segundos desde o anterior", "Parada", "Excluída"],
        [[x["em"].strftime("%d/%m/%Y %H:%M:%S"), x["pessoa"], f"{x['rodada']}ª", x["local"], x["codigo"], x["descricao"], x["linhas"],
          None if x["segundos"] is None else math.floor(x["segundos"]), sim(x["parada"]), sim(x["excluida"])] for x in d["_registros"]])
    aba("Fora do endereço", ["Código", "Descrição", "Lido em", "Endereço no GRV", "Pessoa"],
        [[x["codigo"], x["descricao"], x["local"], x["grv"], x["pessoa"]] for x in d["endereco"]["fora"]])
    aba("Repetidas", ["Tipo", "Código", "Descrição", "Lote", "Local", "Contagem", "Pessoas", "Quantidades"],
        [["Duas pessoas" if x["dobro"] else "Mesma pessoa", x["codigo"], x["descricao"], x["lote"], x["local"], f"{x['rodada']}ª",
          x["pessoas"], x["quantidades"]] for x in d["repetidas"]])
    aba("Erros", ["Hora", "Pessoa", "Tipo", "Código", "Local", "Mensagem"],
        [[e.em.strftime("%d/%m/%Y %H:%M:%S"), e.usuario, _tipo_erro(e.detalhe), e.codigo, e.local, e.detalhe] for e in d["_erros"]])
    aba("Excluídas", ["Lida em", "Excluída em", "Pessoa", "Excluída por", "Contagem", "Código", "Local", "Quantidade"],
        [[x["em"].strftime("%d/%m/%Y %H:%M:%S"), x["excluida_em"].strftime("%d/%m/%Y %H:%M:%S"), x["pessoa"], x["excluida_por"],
          f"{x['rodada']}ª", x["codigo"], x["local"], x["quantidade"]] for x in d["_excluidas"]])
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()
