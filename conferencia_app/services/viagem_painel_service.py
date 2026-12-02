"""Painel da Central de Viagens (pedido da Logística em 02/12/2026).

Do mês escolhido: volume e pendências, combustível e custo, prazo e tempo,
quem pede e para onde vai, e o histórico de 12 meses.

- Solicitação concluída: a data é a da parada concluída na viagem (saída ou
  chegada), senão o retorno da viagem, senão `concluido_em`. A conclusão pela
  viagem não grava `concluido_em`.
- No prazo: concluída até o dia do `prazo_limite` (ou da `data_desejada`).
  Sem nenhum dos dois, fica fora da conta.
- Viagem: conta no mês do retorno real (ou da saída, se não voltou).
- Km da viagem: odômetro final − inicial; acima de KM_LIMITE_VIAGEM é
  odômetro errado e vale o km calculado da rota.
- Km/l e R$/km (do veículo e o geral): pelos abastecimentos do mês, de tanque cheio a
  tanque cheio (km entre o 1º e o último ÷ litros depois do 1º). Precisa de
  2 abastecimentos.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from statistics import median

from ..extensions import db
from ..models import (
    AgendamentoMotorista,
    AgendamentoSolicitacao,
    AgendamentoVeiculo,
    FrotaAbastecimento,
    Viagem,
    ViagemParada,
)
from ..tempo import agora_br
from .frota_combustivel_service import KM_LIMITE_VIAGEM

TIPOS = ("COLETA", "ENTREGA", "AVULSA")
ATIVOS = {"Pendente", "EmAnalise", "Alocada", "EmRota"}
MESES_SERIE = 12
TOP = 10


def _visivel(s: AgendamentoSolicitacao) -> bool:
    """Mesma regra do dashboard da Central: fluxos automáticos e o canal de
    solicitação do usuário (o histórico manual antigo fica de fora)."""
    origem = str(s.origem_documento or "").strip()
    if origem == "SOLICITACAO_USUARIO":
        return True
    tipo = str(s.tipo or "").strip()
    if tipo == "COLETA":
        return origem in {"ORDEM_DE_COMPRA", "AutoCIF"}
    if tipo == "ENTREGA":
        return origem in {"AutoCIF", "AutoDAP", "ROMANEIO"}
    return False


def _mes(valor: str | None) -> tuple[str, datetime, datetime]:
    hoje = agora_br().date()
    try:
        ini = datetime.strptime(str(valor or "")[:7], "%Y-%m")
    except ValueError:
        ini = datetime(hoje.year, hoje.month, 1)
    fim = (ini + timedelta(days=32)).replace(day=1)
    return ini.strftime("%Y-%m"), ini, fim


def _meses_ate(fim_mes: str, n: int) -> list[str]:
    ano, mes = int(fim_mes[:4]), int(fim_mes[5:7])
    lista = []
    for _ in range(n):
        lista.append(f"{ano:04d}-{mes:02d}")
        mes -= 1
        if mes == 0:
            ano, mes = ano - 1, 12
    return lista[::-1]


def _km_viagem(v: Viagem) -> float:
    if v.km_inicial and v.km_final and 0 < v.km_final - v.km_inicial <= KM_LIMITE_VIAGEM:
        return float(v.km_final - v.km_inicial)
    return float(v.km_percorrido or 0)


def _data_viagem(v: Viagem) -> datetime | None:
    return v.retorno_real or v.saida_real or v.saida_prevista or v.criado_em


def _conclusoes() -> dict[int, datetime]:
    """{solicitacao_id: quando foi concluída pela viagem}."""
    rows = (db.session.query(ViagemParada.solicitacao_id, ViagemParada.saida_real, ViagemParada.chegada_real, Viagem.retorno_real)
            .join(Viagem, Viagem.id == ViagemParada.viagem_id)
            .filter(ViagemParada.solicitacao_id.isnot(None), ViagemParada.status == "Concluida", Viagem.status != "Cancelada")
            .all())
    datas: dict[int, datetime] = {}
    for sid, saida, chegada, retorno in rows:
        quando = saida or chegada or retorno
        if quando and (sid not in datas or quando > datas[sid]):
            datas[int(sid)] = quando
    return datas


def _no_dia(d: datetime | date | None) -> date | None:
    return d.date() if isinstance(d, datetime) else d


def _combustivel(abastecimentos: list[FrotaAbastecimento]) -> tuple[dict, dict[int, dict]]:
    total = {"litros": 0.0, "gasto": 0.0, "abastecimentos": len(abastecimentos), "km_odometro": 0.0, "gasto_odometro": 0.0}
    por_veiculo: dict[int, list] = defaultdict(list)
    for a in abastecimentos:
        total["litros"] += float(a.litros or 0)
        total["gasto"] += float(a.valor_total or 0)
        por_veiculo[a.veiculo_id].append(a)
    resultado = {}
    for vid, lista in por_veiculo.items():
        lista.sort(key=lambda a: (a.km_atual or 0, a.data))
        litros = sum(float(a.litros or 0) for a in lista)
        gasto = sum(float(a.valor_total or 0) for a in lista)
        km_l = r_km = None
        if len(lista) >= 2:
            km = float((lista[-1].km_atual or 0) - (lista[0].km_atual or 0))
            litros_depois = sum(float(a.litros or 0) for a in lista[1:])
            gasto_depois = sum(float(a.valor_total or 0) for a in lista[1:])
            if 0 < km <= KM_LIMITE_VIAGEM * 20 and litros_depois > 0:
                km_l, r_km = km / litros_depois, gasto_depois / km
                total["km_odometro"] += km
                total["gasto_odometro"] += gasto_depois
        resultado[vid] = {"litros": litros, "gasto": gasto, "km_l": km_l, "r_km": r_km, "abastecimentos": len(lista)}
    return total, resultado


def _prazo(s: AgendamentoSolicitacao):
    return s.prazo_limite or s.data_desejada


def _resumo_mes(ini: datetime, fim: datetime, sols, viagens, abast, quando_concluiu) -> dict:
    """Os números do mês (o painel calcula também o anterior, para comparar)."""
    feitas = [s for s in sols if s.status == "Concluida" and (d := quando_concluiu(s)) and ini <= d < fim]
    com_prazo = [s for s in feitas if _prazo(s)]
    no_prazo = sum(1 for s in com_prazo if _no_dia(quando_concluiu(s)) <= _no_dia(_prazo(s)))
    dias = [(quando_concluiu(s) - s.criado_em).total_seconds() / 86400 for s in feitas if s.criado_em and quando_concluiu(s) >= s.criado_em]
    no_mes = [v for v in viagens if (d := _data_viagem(v)) and ini <= d < fim]
    concluidas = [v for v in no_mes if v.status == "Concluida"]
    km_total = sum(_km_viagem(v) for v in concluidas)
    comb_total, comb_veiculo = _combustivel([a for a in abast if ini <= a.data < fim])
    gasto = comb_total["gasto"]
    kpis = {
        "viagens": len(concluidas),
        "viagens_canceladas": sum(1 for v in no_mes if v.status == "Cancelada"),
        "atendimentos": len(feitas),
        "coletas": sum(1 for s in feitas if s.tipo == "COLETA"),
        "entregas": sum(1 for s in feitas if s.tipo == "ENTREGA"),
        "avulsas": sum(1 for s in feitas if s.tipo == "AVULSA"),
        "canceladas": sum(1 for s in sols if s.status == "Cancelada" and (d := s.cancelado_em or s.atualizado_em) and ini <= d < fim),
        "no_prazo": no_prazo,
        "fora_prazo": len(com_prazo) - no_prazo,
        "sem_prazo": len(feitas) - len(com_prazo),
        "no_prazo_pct": round(no_prazo / len(com_prazo) * 100, 1) if com_prazo else None,
        "no_prazo_base": len(com_prazo),
        "tempo_medio_dias": round(sum(dias) / len(dias), 1) if dias else None,
        "tempo_mediana_dias": round(median(dias), 1) if dias else None,
        "litros": round(comb_total["litros"], 1),
        "gasto": round(gasto, 2),
        "abastecimentos": comb_total["abastecimentos"],
        "km": round(km_total),
        # Pelo odômetro (como na tabela por veículo): o km das viagens não
        # pega o que o veículo roda fora delas.
        "r_km": round(comb_total["gasto_odometro"] / comb_total["km_odometro"], 2) if comb_total["km_odometro"] else None,
        "custo_viagem": round(gasto / len(concluidas), 2) if concluidas and gasto else None,
        "custo_atendimento": round(gasto / len(feitas), 2) if feitas and gasto else None,
    }
    return {"kpis": kpis, "feitas": feitas, "concluidas": concluidas, "comb_veiculo": comb_veiculo}


def montar(mes: str | None = None) -> dict:
    competencia, ini, fim = _mes(mes)
    agora = agora_br()
    meses = _meses_ate(competencia, MESES_SERIE + 1)
    inicio_serie = datetime.strptime(meses[0], "%Y-%m")

    concluida_em = _conclusoes()
    sols = [s for s in AgendamentoSolicitacao.query.filter(AgendamentoSolicitacao.tipo.in_(TIPOS)).all() if _visivel(s)]

    def quando_concluiu(s: AgendamentoSolicitacao) -> datetime | None:
        return concluida_em.get(s.id) or s.concluido_em or s.atualizado_em

    pendentes = [s for s in sols if s.status in ATIVOS]
    prazo = _prazo
    atrasadas = [s for s in pendentes if prazo(s) and _no_dia(prazo(s)) < agora.date()]
    viagens = [v for v in Viagem.query.filter(Viagem.status.in_(("Concluida", "Cancelada", "EmAndamento", "Planejada"))).all()]
    abast = FrotaAbastecimento.query.filter(FrotaAbastecimento.data >= inicio_serie, FrotaAbastecimento.data < fim).all()

    atual = _resumo_mes(ini, fim, sols, viagens, abast, quando_concluiu)
    ini_ant = (ini - timedelta(days=1)).replace(day=1)
    anterior = _resumo_mes(ini_ant, ini, sols, viagens, abast, quando_concluiu)
    feitas, concluidas, comb_veiculo = atual["feitas"], atual["concluidas"], atual["comb_veiculo"]

    veiculos = {v.id: v for v in AgendamentoVeiculo.query.all()}
    motoristas = {m.id: m.nome for m in AgendamentoMotorista.query.all()}
    rotulo_veiculo = lambda vid: (lambda v: f"{v.nome_exibicao}" + (f" ({v.placa})" if v.placa else "") if v else "Sem veículo")(veiculos.get(vid))  # noqa: E731

    por_veiculo: dict = defaultdict(lambda: {"viagens": 0, "km": 0.0})
    por_motorista: dict = defaultdict(lambda: {"viagens": 0, "km": 0.0, "atendimentos": 0})
    for v in concluidas:
        por_veiculo[v.veiculo_id]["viagens"] += 1
        por_veiculo[v.veiculo_id]["km"] += _km_viagem(v)
        nome = v.motorista_nome or motoristas.get(v.motorista_id) or "Sem motorista"
        por_motorista[nome]["viagens"] += 1
        por_motorista[nome]["km"] += _km_viagem(v)
    for s in feitas:
        por_motorista[s.motorista_nome or motoristas.get(s.motorista_id) or "Sem motorista"]["atendimentos"] += 1
    for vid in comb_veiculo:
        por_veiculo[vid]  # veículo que só abasteceu também aparece
    tabela_veiculos = sorted(({
        "veiculo": rotulo_veiculo(vid), "viagens": d["viagens"], "km": round(d["km"]),
        "litros": round(comb_veiculo.get(vid, {}).get("litros", 0), 1), "gasto": round(comb_veiculo.get(vid, {}).get("gasto", 0), 2),
        "km_l": round(comb_veiculo[vid]["km_l"], 2) if comb_veiculo.get(vid, {}).get("km_l") else None,
        "r_km": round(comb_veiculo[vid]["r_km"], 2) if comb_veiculo.get(vid, {}).get("r_km") else None,
    } for vid, d in por_veiculo.items()), key=lambda x: (-x["gasto"], -x["viagens"]))

    departamentos: dict = defaultdict(lambda: {"feitas": 0, "pendentes": 0})
    for s in feitas:
        departamentos[s.departamento_solicitante or "Não informado"]["feitas"] += 1
    for s in pendentes:
        departamentos[s.departamento_solicitante or "Não informado"]["pendentes"] += 1

    def cidade(s):
        return f"{(s.cidade or '').strip().title()}/{(s.uf or '').strip().upper()}".strip("/") or "Sem cidade"

    serie = {m: {"viagens": 0, "atendimentos": 0, "gasto": 0.0} for m in meses}
    for v in viagens:
        if v.status == "Concluida" and (d := _data_viagem(v)) and d.strftime("%Y-%m") in serie:
            serie[d.strftime("%Y-%m")]["viagens"] += 1
    for s in sols:
        if s.status == "Concluida" and (d := quando_concluiu(s)) and d.strftime("%Y-%m") in serie:
            serie[d.strftime("%Y-%m")]["atendimentos"] += 1
    for a in abast:
        if a.data.strftime("%Y-%m") in serie:
            serie[a.data.strftime("%Y-%m")]["gasto"] += float(a.valor_total or 0)

    return {
        "mes": competencia,
        "mes_anterior": ini_ant.strftime("%Y-%m"),
        "meses": meses,
        # Pendentes e atrasadas são de agora, não do mês.
        "kpis": {**atual["kpis"], "pendentes": len(pendentes), "atrasadas": len(atrasadas)},
        "kpis_anterior": anterior["kpis"],
        "serie": [{"mes": m, **{k: round(v, 2) for k, v in serie[m].items()}} for m in meses],
        "veiculos": tabela_veiculos,
        "motoristas": sorted(({"motorista": n, "viagens": d["viagens"], "km": round(d["km"]), "atendimentos": d["atendimentos"]}
                              for n, d in por_motorista.items()), key=lambda x: (-x["atendimentos"], -x["viagens"])),
        "departamentos": sorted(({"departamento": n, **d} for n, d in departamentos.items()), key=lambda x: (-x["feitas"], -x["pendentes"])),
        "cidades": [{"nome": n, "qtd": q} for n, q in Counter(cidade(s) for s in feitas).most_common(TOP)],
        "parceiros": [{"nome": n, "qtd": q} for n, q in Counter((s.parceiro_nome or "Sem nome").strip() for s in feitas).most_common(TOP)],
        "atrasadas": [{
            "id": s.id, "tipo": s.tipo, "documento": s.numero_oc or s.numero_nf or s.documento_numero or s.codigo,
            "parceiro": s.parceiro_nome, "cidade": cidade(s), "prazo": _no_dia(prazo(s)).strftime("%d/%m/%Y"),
            "dias": (agora.date() - _no_dia(prazo(s))).days,
        } for s in sorted(atrasadas, key=lambda s: _no_dia(prazo(s)))][:20],
    }
