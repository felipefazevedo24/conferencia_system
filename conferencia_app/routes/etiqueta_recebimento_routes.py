"""Etiqueta de recebimento (NF-e liberadas) e avulsa (Endereçamento).

Desenho e dados em services/recebimento_etiqueta.py. ZPL é o caminho padrão;
o PDF é a mesma etiqueta para quem está sem o Zebra Browser Print."""
from __future__ import annotations

from flask import Blueprint, current_app, jsonify, request

from ..auth import permission_required
from ..models import ItemNota
from ..services import recebimento_etiqueta as svc

etiqueta_recebimento_bp = Blueprint("etiqueta_recebimento", __name__)
PERMISSION_RECEBIMENTO = "PAGE_FISCAL_LIBERADAS"
PERMISSION_AVULSA = "PAGE_RECEBIMENTO_ENDERECAMENTO"


def _dpi() -> int:
    try:
        return int(request.args.get("dpi") or svc.DPI_PADRAO)
    except (TypeError, ValueError):
        return svc.DPI_PADRAO


def _responder(gerar, formato: str, nome: str):
    try:
        etiquetas = gerar()
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if formato == "zpl":
        return current_app.response_class(svc.gerar_zpl(etiquetas, _dpi()), mimetype="text/plain; charset=utf-8")
    return current_app.response_class(svc.gerar_pdf(etiquetas), mimetype="application/pdf", headers={
        "Content-Disposition": f'inline; filename="{nome}.pdf"',
    })


def _pedido_recebimento() -> list[dict]:
    """?itens=id:copias[:quantidade];... (GET: o Browser Print busca o ZPL pela URL)."""
    pedido = []
    for parte in str(request.args.get("itens") or "").split(";"):
        campos = parte.strip().split(":")
        if not campos[0]:
            continue
        try:
            pedido.append({"id": int(campos[0]), "copias": campos[1] if len(campos) > 1 else 1,
                           "quantidade": campos[2] if len(campos) > 2 else None})
        except ValueError:
            raise ValueError("Itens inválidos.")
    return pedido


@etiqueta_recebimento_bp.get("/api/etiquetas/recebimento/itens")
@permission_required(PERMISSION_RECEBIMENTO)
def recebimento_itens():
    numero = str(request.args.get("nf") or "").strip()
    itens = ItemNota.query.filter_by(numero_nota=numero).order_by(ItemNota.id).all()
    if not itens:
        return jsonify({"error": "Nota não encontrada."}), 404
    oss = svc.os_das_ocs(itens)
    cadastro = svc.descricoes_do_cadastro(itens)
    saida = []
    for i in itens:
        codigo = str(i.codigo_grv or i.codigo or "").strip()
        ocs = list(dict.fromkeys(svc.re.findall(r"\d+", str(i.pedido_compra or ""))))
        saida.append({
            "id": i.id, "codigo": codigo, "sem_codigo_grv": not str(i.codigo_grv or "").strip(),
            "descricao": svc.descricao_etiqueta(i, cadastro), "quantidade": i.qtd_real, "unidade": i.unidade_comercial or "",
            "oc": " / ".join(ocs),
            "os": " / ".join(dict.fromkeys(n for oc in ocs for n in oss.get((oc, svc._norm(codigo)), []))),
        })
    return jsonify({"nf": numero, "itens": saida, "papel": svc.PAPEL})


@etiqueta_recebimento_bp.get("/api/etiquetas/recebimento.<formato>")
@permission_required(PERMISSION_RECEBIMENTO)
def recebimento_etiqueta(formato):
    if formato not in ("zpl", "pdf"):
        return jsonify({"error": "Formato inválido."}), 404
    return _responder(lambda: svc.etiquetas_recebimento(_pedido_recebimento()), formato, "etiqueta_recebimento")


@etiqueta_recebimento_bp.get("/api/etiquetas/avulsa/produto")
@permission_required(PERMISSION_AVULSA)
def avulsa_produto():
    try:
        return jsonify(svc.produto_avulsa(request.args.get("codigo")))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@etiqueta_recebimento_bp.get("/api/etiquetas/avulsa.<formato>")
@permission_required(PERMISSION_AVULSA)
def avulsa_etiqueta(formato):
    if formato not in ("zpl", "pdf"):
        return jsonify({"error": "Formato inválido."}), 404
    return _responder(lambda: svc.etiquetas_avulsa(request.args), formato, "etiqueta_avulsa")
