"""Triangulacao (venda a ordem) na Conferencia de Expedicao.

A ordem de faturamento chega com a NF de venda para quem paga (CFOP
5118/6118), mas o material viaja com a NF de remessa para quem recebe
(5923/6923). O CPS nao preenche a NF referenciada no XML: a ligacao entre as
duas so existe no texto das informacoes complementares da remessa ("ref a
NFe 12580"), digitado a mao. Em 12/2026, 31 de 40 remessas citavam o numero
e mais 2 casavam por orcamento + valor; o resto fica para informar na tela.

Vale so para ordens faturadas a partir de VALE_DESDE: o passivo nao e tratado.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

from flask import current_app
from sqlalchemy import or_

from ..extensions import db
from ..models import ExpedicaoOrdemFat
from ..tempo import agora_br
from . import danfe_service
from . import expedicao_log_service as log_svc
from .erp_nfe_emitidas_service import buscar_nfe_emitida_erp, listar_nfes_emitidas_erp

CFOP_VENDA_ORDEM = ("5118", "6118")
CFOP_REMESSA_ORDEM = ("5923", "6923")
VALE_DESDE = datetime(2026, 12, 29)

# A remessa pode sair antes da venda (11297 -> 11300) ou dias depois
# (11786 -> 11824): a janela da listagem cobre os dois lados.
_DIAS_ANTES = 3
_MAX_CANDIDATAS = 5


def _so_digitos(valor) -> str:
    return "".join(ch for ch in str(valor or "") if ch.isdigit())


def _valor(texto) -> float | None:
    try:
        return round(float(str(texto).strip()), 2)
    except (TypeError, ValueError):
        return None


def _ler_nf(numero: str) -> dict | None:
    """XML da NF ja lido pelo danfe_service, ou None (sem XML / ERP fora)."""
    nota = buscar_nfe_emitida_erp(numero_nf=numero)
    xml_bytes = (nota or {}).get("xml_bytes")
    if not xml_bytes:
        return None
    return danfe_service.parse_nfe_xml(xml_bytes)


def _cfop(nfe: dict) -> str:
    itens = nfe.get("itens") or []
    return _so_digitos((itens[0] or {}).get("CFOP")) if itens else ""


def _numeros_citados(texto: str) -> set[str]:
    # "12580", "11.895": numero com ou sem ponto de milhar.
    return {_so_digitos(m) for m in re.findall(r"\d{1,3}(?:\.\d{3})+|\d{3,9}", texto or "")}


def _orcamento_citado(texto: str) -> str:
    m = re.search(r"or[cç]amento\s*n?[ºo°.]*\s*(\d+)", texto or "", flags=re.I)
    return m.group(1) if m else ""


def nf_em_uso(numero: str, exceto_id: int | None = None) -> ExpedicaoOrdemFat | None:
    q = ExpedicaoOrdemFat.query.filter(
        ExpedicaoOrdemFat.excluido.is_(False),
        or_(ExpedicaoOrdemFat.numero_nf == numero, ExpedicaoOrdemFat.numero_nf_entrega == numero),
    )
    if exceto_id:
        q = q.filter(ExpedicaoOrdemFat.id != exceto_id)
    return q.first()


def _ligar(ordem: ExpedicaoOrdemFat, numero: str, cliente: str, usuario: str, como: str) -> None:
    anterior = ordem.numero_nf_entrega or ""
    ordem.numero_nf_entrega = numero or None
    ordem.cliente_entrega = (cliente or "").strip()[:160] or None
    ordem.updated_at = agora_br()
    log_svc.registrar_evento(
        origem="fat",
        ordem=ordem,
        cod_ordem=ordem.cod_ordem_fat,
        acao="nf_entrega",
        usuario=usuario,
        status_anterior=ordem.status,
        diff_cabecalho=[{"campo": "numero_nf_entrega", "label": f"NF de entrega ({como})",
                         "de": anterior, "para": numero or ""}],
    )


def _remessa_da_venda(ordem: ExpedicaoOrdemFat, venda: dict, notas: list[dict]) -> tuple[str, str] | None:
    """(numero, destinatario) da remessa que aponta para a venda, se for uma so."""
    numero_venda = _so_digitos(ordem.numero_nf)
    valor_venda = _valor(venda.get("vNF"))
    if valor_venda is None:
        return None
    candidatas = [
        n for n in notas
        if n.get("autorizada")
        and _so_digitos(n.get("numero")) not in ("", numero_venda)
        and _valor(n.get("valor")) == valor_venda
    ][:_MAX_CANDIDATAS]
    achadas = []
    for nota in candidatas:
        numero = _so_digitos(nota.get("numero"))
        if nf_em_uso(numero, exceto_id=ordem.id):
            continue
        nfe = _ler_nf(numero)
        if not nfe or _cfop(nfe) not in CFOP_REMESSA_ORDEM:
            continue
        texto = nfe.get("infCpl") or ""
        orcamento = _so_digitos(ordem.orcamento)
        if numero_venda in _numeros_citados(texto) or (orcamento and _orcamento_citado(texto) == orcamento):
            achadas.append((numero, nfe.get("dest_nome") or ""))
    return achadas[0] if len(achadas) == 1 else None


def verificar_pendentes(limite: int = 10) -> int:
    """Le o CFOP da venda das ordens recem-faturadas e liga a remessa das que
    forem triangulacao. Roda no scheduler da expedicao; devolve quantas ligou."""
    from . import expedicao_fat_service as fat_svc

    ordens = (
        ExpedicaoOrdemFat.query
        .filter(
            ExpedicaoOrdemFat.excluido.is_(False),
            ExpedicaoOrdemFat.faturado_at >= VALE_DESDE,
            ExpedicaoOrdemFat.numero_nf.isnot(None),
            ExpedicaoOrdemFat.numero_nf != "",
            ExpedicaoOrdemFat.numero_nf_entrega.is_(None),
            ExpedicaoOrdemFat.status.in_([fat_svc.STATUS_FATURADO, fat_svc.STATUS_FATURADO_SEM_CONF]),
            or_(ExpedicaoOrdemFat.nf_venda_cfop.is_(None), ExpedicaoOrdemFat.nf_venda_cfop.in_(CFOP_VENDA_ORDEM)),
        )
        .order_by(ExpedicaoOrdemFat.faturado_at.desc())
        .limit(limite)
        .all()
    )
    triangulacoes = []
    for ordem in ordens:
        numero = (fat_svc._nfs_da_string(ordem.numero_nf) or [""])[0]
        try:
            venda = _ler_nf(numero)
        except Exception:
            current_app.logger.warning("Triangulacao: NF %s da OF %s indisponivel.", numero, ordem.cod_ordem_fat, exc_info=True)
            continue
        if not venda:
            continue
        if ordem.nf_venda_cfop is None:
            ordem.nf_venda_cfop = _cfop(venda) or "?"
        if ordem.triangulacao:
            triangulacoes.append((ordem, venda))
    db.session.commit()
    if not triangulacoes:
        return 0

    desde = min(o.faturado_at for o, _ in triangulacoes) - timedelta(days=_DIAS_ANTES)
    try:
        notas = listar_nfes_emitidas_erp(desde.date().isoformat())
    except Exception:
        current_app.logger.warning("Triangulacao: listagem de NF-e do ERP indisponivel.", exc_info=True)
        return 0
    ligadas = 0
    for ordem, venda in triangulacoes:
        try:
            achada = _remessa_da_venda(ordem, venda, notas)
        except Exception:
            current_app.logger.warning("Triangulacao: falha procurando a remessa da OF %s.", ordem.cod_ordem_fat, exc_info=True)
            continue
        if achada:
            _ligar(ordem, achada[0], achada[1], "sistema", "automática")
            ligadas += 1
    db.session.commit()
    return ligadas


def definir_nf_entrega(ordem: ExpedicaoOrdemFat, numero_nf, usuario: str) -> None:
    """NF de entrega informada na Conferencia de Expedicao. Vazio desfaz."""
    from . import expedicao_fat_service as fat_svc

    if ordem.status in (fat_svc.STATUS_EM_ROMANEIO, fat_svc.STATUS_EXPEDIDO):
        raise ValueError("A NF já está no romaneio. Tire do romaneio antes de trocar a NF de entrega.")
    numero = _so_digitos(numero_nf)
    if numero and numero in fat_svc._nfs_da_string(ordem.numero_nf):
        raise ValueError("Essa é a própria NF de venda da ordem. Informe a NF de remessa para quem recebe.")
    if numero:
        outra = nf_em_uso(numero, exceto_id=ordem.id)
        if outra:
            raise ValueError(f"A NF {numero} já está na ordem {outra.codigo_interno or outra.cod_ordem_fat}.")
    cliente = ""
    if numero:
        try:
            nfe = _ler_nf(numero)
        except Exception:
            nfe = None
            current_app.logger.warning("Triangulacao: NF de entrega %s indisponivel no ERP.", numero, exc_info=True)
        cliente = (nfe or {}).get("dest_nome") or ""
    _ligar(ordem, numero, cliente, usuario, "informada")
    db.session.commit()
