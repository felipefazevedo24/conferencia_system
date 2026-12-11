"""Combustível da frota: XMLs do posto, conferência da NF-e semanal e rateio.

Fluxo do posto (validado com XMLs reais de 11/2026): durante a semana cada
abastecimento gera uma NFC-e (modelo 65) com PLACA, KM e OPERADOR nas
informações complementares; na segunda o posto emite uma NF-e (modelo 55,
CFOP 5929) que lista no NFref as chaves de todas as NFC-e que está faturando.

Desde 11/12/2026 (reforma tributária) o posto não emite mais NFC-e: cada
abastecimento sai numa NF-e (modelo 55, CFOP 5656), com as mesmas PLACA/KM/
OPERADOR e sem NFref (NF-e 4242). Ela é tratada como a NFC-e era, e o
fechamento/rateio passa a ser por um período escolhido no Sync. As NFC-e
antigas continuam sendo fechadas pela NF-e 5929 do posto, como antes.
"""
from __future__ import annotations

import json
import re
import statistics
import xml.etree.ElementTree as et
from collections import defaultdict
from datetime import datetime, time, timedelta
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from sqlalchemy import func

from ..extensions import db
from ..models import (
    AgendamentoSolicitacao,
    AgendamentoVeiculo,
    FrotaAbastecimento,
    FrotaCompraPosto,
    FrotaFaturaCombustivel,
    Viagem,
    ViagemParada,
)
from ..tempo import agora_br
from . import departamento_service

NS = {"nfe": "http://www.portalfiscal.inf.br/nfe"}
DEPARTAMENTO_PADRAO = "LOGÍSTICA"
TAMANHO_MAX_XML = 1_000_000
# Consumo aceito em relação à mediana do próprio veículo. O MED impresso
# pelo posto não serve: sem km anterior ele divide o odômetro inteiro.
FAIXA_CONSUMO = (0.65, 1.35)
# Viagem acima disso é quase certamente odômetro errado: fica fora do rateio
# (e gera aviso na conclusão da viagem). Viagens reais chegaram a ~1.100 km.
KM_LIMITE_VIAGEM = 1500


# ----------------------------------------------------------------------------- leitura do XML
def _txt(el, caminho: str) -> str:
    if el is None:
        return ""
    achado = el.find(caminho, NS)
    return (achado.text or "").strip() if achado is not None else ""


def _float(valor) -> float:
    try:
        return float(str(valor).replace(",", "."))
    except (TypeError, ValueError):
        return 0.0


def _data_emissao(valor: str) -> datetime | None:
    # dhEmi vem com fuso (-03:00); o sistema grava hora de Brasília sem fuso.
    try:
        return datetime.fromisoformat(valor).replace(tzinfo=None)
    except ValueError:
        return None


def normalizar_placa(placa) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(placa or "").upper())


def numero_da_chave(chave: str) -> str:
    return str(int(chave[25:34])) if len(chave) == 44 else chave


def serie_da_chave(chave: str) -> str:
    return str(int(chave[22:25])) if len(chave) == 44 else ""


# Lubrificante também vem com o grupo <comb> na NFC-e (NFC-e 86918, óleo
# ULTRAGEAR: cProdANP 620501001, "CICLO OTTO"), então a tag sozinha não diz que
# é combustível. Vale o código ANP: 32 gasolina, 81 etanol, 82 diesel, 22 GNV.
PREFIXOS_ANP_COMBUSTIVEL = ("32", "81", "82", "22")
# Combustível no galão (máquinas, gerador...): o posto põe uma placa de
# mentira "GAL" + código do cliente (NFC-e 86921: GAL7705) e não tem KM.
# Não é de veículo: vai para Outras compras, com departamento escolhido
# depois. Vale mesmo com a placa GAL cadastrada como veículo (alguém cadastra
# o "Galão" para tentar lançar): sem KM, é galão; com KM, é veículo.
PREFIXO_PLACA_GALAO = "GAL"


def _eh_combustivel(codigo_anp: str, desc_anp: str) -> bool:
    if codigo_anp:
        return codigo_anp.startswith(PREFIXOS_ANP_COMBUSTIVEL)
    return any(p in desc_anp.upper() for p in ("DIESEL", "GASOLINA", "ETANOL", "GNV"))


def ler_xml(conteudo: bytes) -> dict:
    """Lê NFC-e ou NF-e. Levanta ValueError com mensagem para o usuário."""
    try:
        root = et.fromstring(conteudo)
    except et.ParseError:
        raise ValueError("Arquivo não é um XML válido.")
    inf = root.find(".//nfe:infNFe", NS)
    ide = inf.find("nfe:ide", NS) if inf is not None else None
    if inf is None or ide is None:
        raise ValueError("XML não é de nota fiscal eletrônica.")
    chave = str(inf.get("Id") or "").replace("NFe", "").strip()
    if not re.fullmatch(r"\d{44}", chave):
        raise ValueError("Chave de acesso não encontrada no XML.")
    cstat = _txt(root, ".//nfe:protNFe/nfe:infProt/nfe:cStat")
    if cstat and cstat != "100":
        raise ValueError(f"Nota {numero_da_chave(chave)} não está autorizada na SEFAZ (cStat {cstat}).")

    itens = []
    for det in inf.findall("nfe:det", NS):
        prod = det.find("nfe:prod", NS)
        tem_comb = prod is not None and prod.find("nfe:comb", NS) is not None
        itens.append({
            "descricao": _txt(prod, "nfe:xProd"),
            "anp": _txt(prod, "nfe:comb/nfe:descANP"),
            "combustivel": tem_comb and _eh_combustivel(
                _txt(prod, "nfe:comb/nfe:cProdANP"), _txt(prod, "nfe:comb/nfe:descANP")
            ),
            "litros": _float(_txt(prod, "nfe:qCom")),
            "valor_unitario": _float(_txt(prod, "nfe:vUnCom")),
            "cfop": _txt(prod, "nfe:CFOP"),
        })

    info = _txt(inf, "nfe:infAdic/nfe:infCpl")
    placa = re.search(r"PLACA:\s*([A-Za-z0-9-]{7,8})", info)
    # "KM:" aparece de novo depois ("Saldo KM:|4525", programa de pontos);
    # o primeiro é o odômetro informado no abastecimento.
    km = re.search(r"\bKM:\s*(\d+)", info)
    operador = re.search(r"OPERADOR:\s*([^|]+)", info)
    emit = inf.find("nfe:emit", NS)
    return {
        "chave": chave,
        "modelo": _txt(ide, "nfe:mod"),
        "numero": _txt(ide, "nfe:nNF") or numero_da_chave(chave),
        "serie": _txt(ide, "nfe:serie"),
        "emitida_em": _data_emissao(_txt(ide, "nfe:dhEmi")),
        "cnpj_emitente": _txt(emit, "nfe:CNPJ"),
        "emitente_nome": _txt(emit, "nfe:xFant") or _txt(emit, "nfe:xNome"),
        "valor_total": _float(_txt(inf, "nfe:total/nfe:ICMSTot/nfe:vNF")),
        "itens": itens,
        "referencias": [r.text.strip() for r in ide.findall("nfe:NFref/nfe:refNFe", NS) if r.text],
        "placa": normalizar_placa(placa.group(1)) if placa else "",
        "km": int(km.group(1)) if km else None,
        "operador": operador.group(1).strip() if operador else "",
    }


def _tipo_combustivel(item: dict) -> str:
    texto = f"{item['anp']} {item['descricao']}".upper()
    for chave, nome in (("DIESEL", "Diesel"), ("ETANOL", "Etanol"), ("GASOLINA", "Gasolina")):
        if chave in texto:
            return nome
    return (item["descricao"] or "Outro")[:20]


def _veiculo_por_placa(placa: str) -> AgendamentoVeiculo | None:
    for veiculo in AgendamentoVeiculo.query.all():
        if normalizar_placa(veiculo.placa) == placa:
            return veiculo
    return None


def _fmt_moeda(valor: float) -> str:
    return f"R$ {valor:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


# ----------------------------------------------------------------------------- importação
def _rotulo(d: dict) -> str:
    return "NF-e" if d["modelo"] == "55" else "NFC-e"


def _importar_nfce(d: dict, conteudo: bytes, usuario: str) -> str:
    """Nota de um abastecimento: NFC-e (até 10/12/2026) ou NF-e 5656."""
    numero = f"{_rotulo(d)} {d['numero']}"
    if (FrotaAbastecimento.query.filter_by(chave_nfce=d["chave"]).first()
            or FrotaCompraPosto.query.filter_by(chave_nfce=d["chave"]).first()):
        raise ValueError(f"{numero} já foi lançada.")
    combustiveis = [i for i in d["itens"] if i["combustivel"]]
    if not combustiveis:
        return _importar_outra_compra(d, conteudo, usuario)
    if not d["placa"]:
        raise ValueError(f"{numero} sem placa nas informações complementares.")
    veiculo = _veiculo_por_placa(d["placa"])
    if d["placa"].startswith(PREFIXO_PLACA_GALAO) and (not veiculo or d["km"] is None):
        litros = sum(i["litros"] for i in combustiveis)
        return _importar_outra_compra(d, conteudo, usuario, galao=f"{_tipo_combustivel(combustiveis[0])} {litros:g} L".replace(".", ","))
    if not veiculo:
        raise ValueError(f"Placa {d['placa']} ({numero}) não está cadastrada em nenhum veículo.")
    if d["km"] is None:
        raise ValueError(f"{numero} sem KM nas informações complementares.")
    litros = round(sum(i["litros"] for i in combustiveis), 3)
    db.session.add(FrotaAbastecimento(
        veiculo_id=veiculo.id,
        data=d["emitida_em"] or agora_br(),
        km_atual=d["km"],
        litros=litros,
        valor_litro=combustiveis[0]["valor_unitario"],
        valor_total=d["valor_total"],
        combustivel=_tipo_combustivel(combustiveis[0]),
        posto=d["emitente_nome"][:160] or None,
        tanque_cheio=True,
        criado_por=usuario,
        chave_nfce=d["chave"],
        numero_nfce=d["numero"][:20],
        placa_nota=d["placa"][:12],
        operador=d["operador"][:120] or None,
        xml_nfce=conteudo,
    ))
    return f"{numero} · {d['placa']} · {_fmt_moeda(d['valor_total'])}"


def _importar_outra_compra(d: dict, conteudo: bytes, usuario: str, galao: str = "") -> str:
    """NFC-e sem combustível (óleo, aditivo...) ou combustível no galão: não é
    de veículo, então não exige placa nem KM. O departamento é escolhido
    depois, na tela."""
    numero = d["numero"]
    descricao = ", ".join(i["descricao"] for i in d["itens"] if i["descricao"]) or "Sem descrição"
    if galao:
        descricao = f"Galão: {galao} ({descricao})"
    db.session.add(FrotaCompraPosto(
        chave_nfce=d["chave"],
        numero_nfce=numero[:20],
        data=d["emitida_em"] or agora_br(),
        descricao=descricao[:400],
        valor_total=d["valor_total"],
        posto=d["emitente_nome"][:160] or None,
        xml_nfce=conteudo,
        criado_por=usuario,
    ))
    return f"{_rotulo(d)} {numero} · outra compra ({descricao[:60]}) · {_fmt_moeda(d['valor_total'])} · defina o departamento"


def _importar_fatura(d: dict, conteudo: bytes, usuario: str) -> str:
    numero = d["numero"]
    if FrotaFaturaCombustivel.query.filter_by(chave=d["chave"]).first():
        raise ValueError(f"NF-e {numero} já foi importada.")
    if not d["emitida_em"]:
        raise ValueError(f"NF-e {numero} sem data de emissão.")
    litros = round(sum(i["litros"] for i in d["itens"] if i["combustivel"]), 3)
    db.session.add(FrotaFaturaCombustivel(
        chave=d["chave"],
        numero=numero[:20],
        serie=d["serie"][:5],
        emitida_em=d["emitida_em"],
        cnpj_emitente=d["cnpj_emitente"][:14],
        emitente_nome=d["emitente_nome"][:160],
        valor_total=d["valor_total"],
        litros_total=litros,
        chaves_referenciadas=json.dumps(d["referencias"]),
        xml=conteudo,
        criado_por=usuario,
    ))
    msg = f"NF-e {numero} · {len(d['referencias'])} NFC-e · {_fmt_moeda(d['valor_total'])}"
    if not d["referencias"]:
        msg += " · sem NFC-e referenciadas, não dá para conferir"
    return msg


def _eh_fatura_semanal(d: dict) -> bool:
    """NF-e 5929 que fatura NFC-e. Qualquer outra NF-e do posto é de um
    abastecimento (ou outra compra), como a NFC-e era."""
    return bool(d["referencias"]) or any(i["cfop"] in ("5929", "6929") for i in d["itens"])


# Status do Documento de Entrada que ainda não chegaram no lançamento: a
# NF-e do posto pula Auditor e conferência logística.
STATUS_ANTES_DO_LANCAMENTO = ("AguardandoLiberacao", "Pendente")


def _enviar_documento_entrada(chave: str, conteudo: bytes, usuario: str) -> str:
    """Põe a NF-e do posto no Documento de Entrada pronta para lançar
    (Concluído, sem conferência logística, XML aprovado). No ERP ela entra sem
    pedido de compra (CFOP 1653); ao lançar, o fluxo de sempre grava o
    lançamento e manifesta o destinatário. Se a NF-e já estava lá (veio pela
    SEFAZ ou upload), só é adiantada se ainda não chegou no lançamento.
    Nunca derruba a importação do combustível."""
    try:
        from .xml_service import process_xml_and_store
        from ..models import ItemNota

        process_xml_and_store(conteudo, usuario, status_inicial="Concluído")
        itens = ItemNota.query.filter_by(chave_acesso=chave, tipo_documento="NFE").all()
        if not itens:
            return " · não entrou no Documento de Entrada"
        if any(str(i.auditor_decisao or "").strip().lower() in ("xml recusado", "recusado") for i in itens):
            return " · recusada no Documento de Entrada, não foi para lançamento"
        agora = agora_br()
        for item in itens:
            if item.status not in STATUS_ANTES_DO_LANCAMENTO and item.status != "Concluído":
                continue
            if item.status in STATUS_ANTES_DO_LANCAMENTO:
                item.status = "Concluído"
            if not item.usuario_conferencia:
                item.usuario_conferencia = usuario
                item.inicio_conferencia = item.fim_conferencia = agora
            item.sem_conferencia_logistica = True
            item.auditor_status = "SemInconsistencia"
            item.auditor_decisao = "XML Aprovado"
        if all(i.status == "Concluído" for i in itens):
            return " · pronta para lançar no Documento de Entrada"
        return f" · já estava no Documento de Entrada ({itens[0].status})"
    except Exception:
        import logging
        logging.getLogger(__name__).exception("Combustível: falha ao enviar NF-e %s ao Documento de Entrada", chave)
        return " · não entrou no Documento de Entrada (erro)"


def importar_xmls(arquivos: list[tuple[str, bytes]], usuario: str) -> list[dict]:
    """Importa NFC-e e NF-e misturadas; cada arquivo dá certo ou errado sozinho."""
    resultados = []
    vistos: set[str] = set()
    for nome, conteudo in arquivos:
        try:
            if len(conteudo) > TAMANHO_MAX_XML:
                raise ValueError("Arquivo grande demais para ser um XML de nota.")
            d = ler_xml(conteudo)
            if d["chave"] in vistos:
                raise ValueError("Arquivo repetido neste envio.")
            if d["modelo"] == "65":
                msg = _importar_nfce(d, conteudo, usuario)
            elif d["modelo"] == "55" and _eh_fatura_semanal(d):
                msg = _importar_fatura(d, conteudo, usuario)
            elif d["modelo"] == "55":
                msg = _importar_nfce(d, conteudo, usuario)
            else:
                raise ValueError(f"Modelo de nota {d['modelo'] or '?'} não suportado.")
            if d["modelo"] == "55":
                msg += _enviar_documento_entrada(d["chave"], conteudo, usuario)
            vistos.add(d["chave"])
            resultados.append({"arquivo": nome, "ok": True, "msg": msg})
        except ValueError as exc:
            resultados.append({"arquivo": nome, "ok": False, "msg": str(exc)})
    db.session.commit()
    return resultados


# ----------------------------------------------------------------------------- conferência
def _chaves_do_periodo(inicio, fim) -> list[str]:
    """NF-e de abastecimento/outra compra emitidas no período (modelo 55 na
    chave: as NFC-e antigas ficam com a NF-e semanal do posto)."""
    de = datetime.combine(inicio, time.min)
    ate = datetime.combine(fim, time.min) + timedelta(days=1)
    chaves = []
    for modelo in (FrotaAbastecimento, FrotaCompraPosto):
        chaves += [
            c for (c,) in db.session.query(modelo.chave_nfce).filter(
                modelo.chave_nfce.isnot(None),
                func.substr(modelo.chave_nfce, 21, 2) == "55",
                modelo.data >= de,
                modelo.data < ate,
            ).order_by(modelo.data).all()
        ]
    return chaves


def chaves_da_fatura(fatura: FrotaFaturaCombustivel) -> list[str]:
    # Período aberto: calculado na hora, para a nota lançada atrasada entrar
    # sozinha. Fechado: o que foi gravado ao fechar.
    if fatura.periodo_inicio and not fatura.fechada_em:
        return _chaves_do_periodo(fatura.periodo_inicio, fatura.periodo_fim)
    return json.loads(fatura.chaves_referenciadas or "[]")


def chaves_faturadas() -> dict[str, FrotaFaturaCombustivel]:
    mapa = {}
    for fatura in FrotaFaturaCombustivel.query.all():
        for chave in chaves_da_fatura(fatura):
            mapa[chave] = fatura
    return mapa


def _veiculos() -> dict[int, AgendamentoVeiculo]:
    return {v.id: v for v in AgendamentoVeiculo.query.all()}


def _veiculo_label(v: AgendamentoVeiculo | None) -> str:
    if not v:
        return "—"
    return f"{v.nome_exibicao}" + (f" ({v.placa})" if v.placa else "")


def conferir_fatura(fatura: FrotaFaturaCombustivel) -> dict:
    refs = chaves_da_fatura(fatura)
    lancadas = (
        {a.chave_nfce: a for a in FrotaAbastecimento.query.filter(FrotaAbastecimento.chave_nfce.in_(refs)).all()}
        if refs else {}
    )
    compras = (
        {c.chave_nfce: c for c in FrotaCompraPosto.query.filter(FrotaCompraPosto.chave_nfce.in_(refs)).all()}
        if refs else {}
    )
    veiculos = _veiculos()
    notas = []
    for chave in refs:
        c = compras.get(chave)
        if c:
            notas.append({
                "chave": chave,
                "numero": numero_da_chave(chave),
                "serie": serie_da_chave(chave),
                "lancada": True,
                "outra_compra": True,
                "compra_id": c.id,
                "departamento": c.departamento,
                "abastecimento_id": None,
                "veiculo_id": None,
                "veiculo_label": f"Outra compra: {c.descricao or '-'}"[:120],
                "data": c.data.isoformat() if c.data else None,
                "litros": None,
                "valor": c.valor_total,
            })
            continue
        a = lancadas.get(chave)
        notas.append({
            "chave": chave,
            "numero": numero_da_chave(chave),
            "serie": serie_da_chave(chave),
            "lancada": a is not None,
            "abastecimento_id": a.id if a else None,
            "veiculo_id": a.veiculo_id if a else None,
            "veiculo_label": _veiculo_label(veiculos.get(a.veiculo_id)) if a else None,
            "data": a.data.isoformat() if a and a.data else None,
            "litros": a.litros if a else None,
            "valor": a.valor_total if a else None,
        })
    soma = round(sum(n["valor"] or 0 for n in notas if n["lancada"]), 2)
    # Período não tem nota do posto com total: o valor é a própria soma.
    diferenca = 0.0 if fatura.periodo_inicio else round((fatura.valor_total or 0) - soma, 2)
    faltando = sum(1 for n in notas if not n["lancada"])
    return {
        "notas": notas,
        "soma_nfce": soma,
        "diferenca": diferenca,
        "faltando": faltando,
        "sem_departamento": sum(1 for n in notas if n.get("outra_compra") and not n.get("departamento")),
        "status": "Conferida" if refs and not faltando and abs(diferenca) < 0.01 else "Divergente",
    }


def _fechamento(fatura: FrotaFaturaCombustivel) -> dict | None:
    if not fatura.fechada_em or not fatura.fechamento_json:
        return None
    return json.loads(fatura.fechamento_json)


def fatura_dict(fatura: FrotaFaturaCombustivel, conferencia: dict | None = None) -> dict:
    fechamento = _fechamento(fatura)
    conferencia = conferencia or (fechamento["conferencia"] if fechamento else conferir_fatura(fatura))
    return {
        "fechada": bool(fechamento),
        "fechada_em": fatura.fechada_em.isoformat() if fatura.fechada_em else None,
        "fechada_por": fatura.fechada_por,
        "periodo": bool(fatura.periodo_inicio),
        "id": fatura.id,
        "chave": fatura.chave,
        "numero": fatura.numero,
        "serie": fatura.serie,
        "emitida_em": fatura.emitida_em.isoformat() if fatura.emitida_em else None,
        "emitente_nome": fatura.emitente_nome,
        "valor_total": conferencia["soma_nfce"] if fatura.periodo_inicio else fatura.valor_total,
        "litros_total": fatura.litros_total,
        "qtd_nfce": len(conferencia["notas"]),
        "qtd_lancadas": len(conferencia["notas"]) - conferencia["faltando"],
        "soma_nfce": conferencia["soma_nfce"],
        "diferenca": conferencia["diferenca"],
        "faltando": conferencia["faltando"],
        "sem_departamento": conferencia.get("sem_departamento", 0),
        "status": conferencia["status"],
    }


def alertas_abastecimentos() -> dict[int, dict]:
    """km/l de cada abastecimento (método do tanque cheio) e o que estiver fora do padrão."""
    por_veiculo: dict[int, list[FrotaAbastecimento]] = defaultdict(list)
    for a in FrotaAbastecimento.query.order_by(FrotaAbastecimento.data, FrotaAbastecimento.id).all():
        por_veiculo[a.veiculo_id].append(a)
    saida: dict[int, dict] = {}
    for regs in por_veiculo.values():
        historico: list[float] = []
        anterior = None
        for a in regs:
            info = {"kml": None, "alertas": []}
            if anterior is not None and a.km_atual is not None and anterior.km_atual is not None:
                delta = a.km_atual - anterior.km_atual
                if delta <= 0:
                    info["alertas"].append(
                        f"KM {a.km_atual} não é maior que o do abastecimento anterior ({anterior.km_atual})."
                    )
                elif (a.litros or 0) > 0:
                    kml = delta / a.litros
                    info["kml"] = round(kml, 2)
                    if len(historico) >= 3:
                        mediana = statistics.median(historico)
                        if not (FAIXA_CONSUMO[0] * mediana <= kml <= FAIXA_CONSUMO[1] * mediana):
                            info["alertas"].append(
                                f"Consumo de {kml:.1f} km/l fora do padrão do veículo ({mediana:.1f} km/l).".replace(".", ",")
                            )
                    historico.append(kml)
            saida[a.id] = info
            anterior = a
    return saida


# ----------------------------------------------------------------------------- rateio
def periodo_da_fatura(fatura: FrotaFaturaCombustivel) -> tuple[datetime, datetime]:
    """Os 7 dias antes da emissão: a NF-e de segunda fatura a semana anterior.
    Fechamento por período: o próprio período."""
    if fatura.periodo_inicio:
        return (datetime.combine(fatura.periodo_inicio, time.min),
                datetime.combine(fatura.periodo_fim, time.min) + timedelta(days=1))
    fim = datetime.combine(fatura.emitida_em.date(), time.min)
    return fim - timedelta(days=7), fim


def _departamento(sol: AgendamentoSolicitacao | None) -> str:
    dep = str(getattr(sol, "departamento_solicitante", "") or "").strip().upper()
    if not dep or dep == "LOGISTICA":
        return DEPARTAMENTO_PADRAO
    return dep


def km_por_departamento(veiculo_id: int, inicio: datetime, fim: datetime) -> tuple[dict[str, float], list[str]]:
    """Km das viagens concluídas do veículo no período, dividido entre os
    departamentos das paradas. Viagem sem solicitação vai para Logística.
    Devolve também as viagens deixadas de fora por km absurdo."""
    saida = func.coalesce(Viagem.saida_real, Viagem.saida_prevista)
    viagens = Viagem.query.filter(
        Viagem.veiculo_id == veiculo_id,
        Viagem.status == "Concluida",
        saida >= inicio,
        saida < fim,
    ).all()
    km_dep: dict[str, float] = defaultdict(float)
    ignoradas: list[str] = []
    for v in viagens:
        km = float(v.km_percorrido or 0)
        if km <= 0:
            continue
        if km > KM_LIMITE_VIAGEM:
            ignoradas.append(f"{v.codigo} ({km:,.0f} km)".replace(",", "."))
            continue
        paradas = ViagemParada.query.filter(
            ViagemParada.viagem_id == v.id,
            ViagemParada.solicitacao_id.isnot(None),
            ViagemParada.status != "Cancelada",
        ).all()
        if not paradas:
            km_dep[DEPARTAMENTO_PADRAO] += km
            continue
        sols = {
            s.id: s
            for s in AgendamentoSolicitacao.query.filter(
                AgendamentoSolicitacao.id.in_({p.solicitacao_id for p in paradas})
            ).all()
        }
        parte = km / len(paradas)
        for p in paradas:
            km_dep[_departamento(sols.get(p.solicitacao_id))] += parte
    return dict(km_dep), ignoradas


def ratear_fatura(fatura: FrotaFaturaCombustivel, conferencia: dict | None = None) -> dict:
    conferencia = conferencia or conferir_fatura(fatura)
    inicio, fim = periodo_da_fatura(fatura)
    veiculos = _veiculos()

    custo_veiculo: dict[int, float] = defaultdict(float)
    dep_valor: dict[str, float] = defaultdict(float)
    dep_km: dict[str, float] = defaultdict(float)
    por_veiculo = []
    avisos = []
    total_compras = 0.0
    for nota in conferencia["notas"]:
        if not nota["lancada"]:
            continue
        if nota.get("outra_compra"):
            # Não é combustível de veículo: vai inteira para o departamento
            # escolhido, sem km.
            if nota.get("departamento"):
                dep_valor[nota["departamento"]] += nota["valor"] or 0
                total_compras += nota["valor"] or 0
            else:
                avisos.append(
                    f"NFC-e {nota['numero']} (outra compra, {_fmt_moeda(nota['valor'] or 0)}) sem departamento: "
                    "fora do rateio até ser definido."
                )
            continue
        custo_veiculo[nota["veiculo_id"]] += nota["valor"] or 0
    for vid, custo in custo_veiculo.items():
        km_dep, ignoradas = km_por_departamento(vid, inicio, fim)
        total_km = sum(km_dep.values())
        label = _veiculo_label(veiculos.get(vid))
        if ignoradas:
            avisos.append(f"{label}: fora do rateio por km suspeito: {', '.join(ignoradas)}. Corrija o odômetro da viagem.")
        if total_km <= 0:
            dep_valor[DEPARTAMENTO_PADRAO] += custo
            avisos.append(f"{label} sem viagem concluída com km na semana: custo vai para {DEPARTAMENTO_PADRAO}.")
        else:
            for dep, km in km_dep.items():
                dep_valor[dep] += custo * km / total_km
                dep_km[dep] += km
        por_veiculo.append({
            "veiculo_label": label,
            "custo": round(custo, 2),
            "km": round(total_km, 1),
            "custo_km": round(custo / total_km, 2) if total_km > 0 else None,
        })

    total = round(sum(custo_veiculo.values()) + total_compras, 2)
    departamentos = [
        {"departamento": dep, "km": round(dep_km.get(dep, 0), 1), "valor": round(valor, 2)}
        for dep, valor in dep_valor.items()
    ]
    departamentos.sort(key=lambda x: -x["valor"])
    # Arredondar cada parte pode deixar centavos sobrando: vão para a maior,
    # para o rateio fechar exatamente com o valor das NFC-e.
    if departamentos:
        departamentos[0]["valor"] = round(departamentos[0]["valor"] + total - sum(d["valor"] for d in departamentos), 2)
    for d in departamentos:
        d["pct"] = round(100 * d["valor"] / total, 1) if total else 0

    if conferencia["faltando"]:
        avisos.insert(0, (
            f"Faltam {conferencia['faltando']} NFC-e: {_fmt_moeda(conferencia['diferenca'])} "
            "da NF-e ainda não entra no rateio."
        ))
    return {
        "periodo": {"inicio": inicio.isoformat(), "fim": (fim - timedelta(days=1)).date().isoformat()},
        "total_rateado": total,
        "departamentos": departamentos,
        "veiculos": por_veiculo,
        "avisos": avisos,
    }


# ----------------------------------------------------------------------------- fechamento
def detalhe_fatura(fatura: FrotaFaturaCombustivel) -> dict:
    """Fechada: devolve o que foi congelado. Aberta: calcula na hora."""
    fechamento = _fechamento(fatura)
    if fechamento:
        conferencia, rateio = fechamento["conferencia"], fechamento["rateio"]
    else:
        conferencia = conferir_fatura(fatura)
        rateio = ratear_fatura(fatura, conferencia)
    return {"fatura": fatura_dict(fatura, conferencia), "notas": conferencia["notas"], "rateio": rateio}


def fechar_fatura(fatura: FrotaFaturaCombustivel, usuario: str) -> None:
    if fatura.fechada_em:
        raise ValueError(f"NF-e {fatura.numero} já está fechada.")
    conferencia = conferir_fatura(fatura)
    if conferencia["status"] != "Conferida":
        motivo = (
            f"faltam {conferencia['faltando']} NFC-e" if conferencia["faltando"]
            else f"diferença de {_fmt_moeda(conferencia['diferenca'])}"
        )
        raise ValueError(f"Só dá para fechar NF-e conferida: {motivo}.")
    if conferencia["sem_departamento"]:
        raise ValueError(
            f"Defina o departamento de {conferencia['sem_departamento']} NFC-e de outra compra antes de fechar."
        )
    if fatura.periodo_inicio:
        if not conferencia["notas"]:
            raise ValueError("Nenhuma NF-e de abastecimento no período.")
        fatura.chaves_referenciadas = json.dumps([n["chave"] for n in conferencia["notas"]])
        fatura.valor_total = conferencia["soma_nfce"]
        fatura.litros_total = round(sum(n["litros"] or 0 for n in conferencia["notas"]), 3)
    fatura.fechamento_json = json.dumps(
        {"conferencia": conferencia, "rateio": ratear_fatura(fatura, conferencia)},
        ensure_ascii=False,
    )
    fatura.fechada_em = agora_br()
    fatura.fechada_por = usuario
    db.session.commit()


def criar_fechamento_periodo(inicio, fim, usuario: str) -> FrotaFaturaCombustivel:
    """Fechamento das NF-e de abastecimento (pós-reforma) de um período."""
    if not inicio or not fim:
        raise ValueError("Informe o início e o fim do período.")
    if fim < inicio:
        raise ValueError("O fim do período é antes do início.")
    conflito = FrotaFaturaCombustivel.query.filter(
        FrotaFaturaCombustivel.periodo_inicio.isnot(None),
        FrotaFaturaCombustivel.periodo_inicio <= fim,
        FrotaFaturaCombustivel.periodo_fim >= inicio,
    ).first()
    if conflito:
        raise ValueError(f"Já existe o fechamento {conflito.numero}, que cobre parte desse período.")
    chaves = _chaves_do_periodo(inicio, fim)
    if not chaves:
        raise ValueError("Nenhuma NF-e de abastecimento importada nesse período.")
    fatura = FrotaFaturaCombustivel(
        chave=f"PERIODO{inicio:%Y%m%d}{fim:%Y%m%d}",
        numero=f"{inicio:%d/%m} a {fim:%d/%m/%y}",
        emitida_em=datetime.combine(fim, time.min),
        emitente_nome="Fechamento por período",
        valor_total=0,
        litros_total=0,
        chaves_referenciadas="[]",
        periodo_inicio=inicio,
        periodo_fim=fim,
        criado_por=usuario,
    )
    db.session.add(fatura)
    db.session.commit()
    return fatura


def reabrir_fatura(fatura: FrotaFaturaCombustivel) -> None:
    if not fatura.fechada_em:
        raise ValueError(f"NF-e {fatura.numero} não está fechada.")
    fatura.fechada_em = None
    fatura.fechada_por = None
    fatura.fechamento_json = None
    db.session.commit()


def fatura_fechada_da_nfce(chave: str | None) -> FrotaFaturaCombustivel | None:
    if not chave:
        return None
    fatura = chaves_faturadas().get(chave)
    return fatura if fatura and fatura.fechada_em else None


# ----------------------------------------------------------------------------- outras compras
def compras_dict() -> list[dict]:
    faturadas = chaves_faturadas()
    saida = []
    for c in FrotaCompraPosto.query.order_by(FrotaCompraPosto.data.desc()).limit(500).all():
        fatura = faturadas.get(c.chave_nfce)
        saida.append({
            "id": c.id,
            "data": c.data.isoformat() if c.data else None,
            "numero_nfce": c.numero_nfce,
            "descricao": c.descricao,
            "valor_total": c.valor_total,
            "departamento": c.departamento,
            "fatura_id": fatura.id if fatura else None,
            "fatura_numero": fatura.numero if fatura else None,
            "fatura_fechada": bool(fatura and fatura.fechada_em),
        })
    return saida


def definir_departamento_compra(compra: FrotaCompraPosto, departamento, usuario: str) -> None:
    fechada = fatura_fechada_da_nfce(compra.chave_nfce)
    if fechada:
        raise ValueError(f"Nota já fechada em {fechada.numero}. Reabra antes.")
    departamento = departamento_service.normalizar(departamento)
    if departamento not in departamento_service.nomes_ativos():
        raise ValueError("Escolha um departamento da lista.")
    compra.departamento = departamento
    compra.departamento_por = usuario
    db.session.commit()


# ----------------------------------------------------------------------------- excel
_NEGRITO = Font(bold=True)
_CABECALHO = PatternFill("solid", fgColor="DCE6F1")
_MOEDA = 'R$ #,##0.00'


def _tabela(ws, linha: int, cabecalho: list[str], linhas: list[list], formatos: dict[int, str]) -> int:
    for col, titulo in enumerate(cabecalho, start=1):
        cel = ws.cell(row=linha, column=col, value=titulo)
        cel.font = _NEGRITO
        cel.fill = _CABECALHO
    for valores in linhas:
        linha += 1
        for col, valor in enumerate(valores, start=1):
            cel = ws.cell(row=linha, column=col, value=valor)
            if col in formatos:
                cel.number_format = formatos[col]
    return linha + 2


def _larguras(ws, larguras: list[int]) -> None:
    for col, largura in enumerate(larguras, start=1):
        ws.column_dimensions[get_column_letter(col)].width = largura


def _salvar(wb: Workbook) -> BytesIO:
    stream = BytesIO()
    wb.save(stream)
    stream.seek(0)
    return stream


def excel_fatura(fatura: FrotaFaturaCombustivel) -> tuple[BytesIO, str]:
    d = detalhe_fatura(fatura)
    f, r = d["fatura"], d["rateio"]
    wb = Workbook()
    ws = wb.active
    ws.title = "Rateio"
    situacao = (
        f"Fechada por {f['fechada_por']} em {fatura.fechada_em:%d/%m/%Y %H:%M}" if f["fechada"]
        else "Aberta (prévia: pode mudar até fechar)"
    )
    cabecalho = [
        ("Período", f["numero"]) if f["periodo"] else ("NF-e", f"{f['numero']} (série {f['serie']})"),
        ("Emissão", fatura.emitida_em.strftime("%d/%m/%Y")),
        ("Posto", f["emitente_nome"]),
        ("Viagens consideradas", f"{r['periodo']['inicio'][:10]} a {r['periodo']['fim']}"),
        ("Situação", situacao),
    ]
    for i, (rotulo, valor) in enumerate(cabecalho, start=1):
        ws.cell(row=i, column=1, value=rotulo).font = _NEGRITO
        ws.cell(row=i, column=2, value=valor)
    linhas = [[x["departamento"], x["km"], x["pct"] / 100, x["valor"]] for x in r["departamentos"]]
    linhas.append(["Total", None, None, r["total_rateado"]])
    prox = _tabela(ws, len(cabecalho) + 2, ["Departamento", "Km", "%", "Valor"], linhas, {3: "0.0%", 4: _MOEDA})
    for aviso in r["avisos"]:
        ws.cell(row=prox, column=1, value=aviso)
        prox += 1
    _larguras(ws, [26, 40, 10, 16])

    ws2 = wb.create_sheet("NFC-e")
    _tabela(ws2, 1, ["NFC-e", "Série", "Data", "Veículo", "Litros", "Valor", "Situação"], [
        [n["numero"], n["serie"], (n["data"] or "")[:16].replace("T", " "), n["veiculo_label"],
         n["litros"], n["valor"], "Lançada" if n["lancada"] else "Não lançada"]
        for n in d["notas"]
    ], {6: _MOEDA})
    _larguras(ws2, [12, 8, 18, 28, 10, 14, 14])
    return _salvar(wb), f"rateio_combustivel_NFe_{fatura.numero}.xlsx"


def excel_mes(ano: int, mes: int) -> tuple[BytesIO, str]:
    """Mês pela data de emissão da NF-e. Só NF-e fechadas entram no total."""
    inicio = datetime(ano, mes, 1)
    fim = datetime(ano + (mes == 12), mes % 12 + 1, 1)
    faturas = (
        FrotaFaturaCombustivel.query
        .filter(FrotaFaturaCombustivel.emitida_em >= inicio, FrotaFaturaCombustivel.emitida_em < fim)
        .order_by(FrotaFaturaCombustivel.emitida_em)
        .all()
    )
    fechadas = [f for f in faturas if f.fechada_em]
    abertas = [f for f in faturas if not f.fechada_em]

    por_dep: dict[str, float] = defaultdict(float)
    detalhado = []
    for f in fechadas:
        for x in _fechamento(f)["rateio"]["departamentos"]:
            por_dep[x["departamento"]] += x["valor"]
            detalhado.append([f.numero, f.emitida_em.strftime("%d/%m/%Y"), x["departamento"], x["km"], x["valor"]])
    total = round(sum(por_dep.values()), 2)

    wb = Workbook()
    ws = wb.active
    ws.title = "Resumo"
    ws.cell(row=1, column=1, value=f"Combustível por departamento · {mes:02d}/{ano}").font = Font(bold=True, size=13)
    ws.cell(row=2, column=1, value=f"{len(fechadas)} NF-e fechada(s) no total; {len(abertas)} aberta(s) fora do total.")
    linhas = [
        [dep, round(valor, 2), (valor / total) if total else 0]
        for dep, valor in sorted(por_dep.items(), key=lambda x: -x[1])
    ]
    linhas.append(["Total", total, None])
    prox = _tabela(ws, 4, ["Departamento", "Valor", "%"], linhas, {2: _MOEDA, 3: "0.0%"})
    if abertas:
        ws.cell(row=prox, column=1, value="NF-e abertas (fora do total)").font = _NEGRITO
        _tabela(ws, prox + 1, ["NF-e", "Emissão", "Valor"], [
            [f.numero, f.emitida_em.strftime("%d/%m/%Y"), f.valor_total] for f in abertas
        ], {3: _MOEDA})
    _larguras(ws, [30, 16, 10])

    ws2 = wb.create_sheet("Por NF-e")
    _tabela(ws2, 1, ["NF-e", "Emissão", "Departamento", "Km", "Valor"], detalhado, {5: _MOEDA})
    _larguras(ws2, [10, 12, 26, 10, 14])
    return _salvar(wb), f"rateio_combustivel_{ano}-{mes:02d}.xlsx"
