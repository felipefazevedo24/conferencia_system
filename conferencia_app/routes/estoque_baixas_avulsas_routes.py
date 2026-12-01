"""Logistica > Estoque > Relatorio de baixas avulsas (saidas sem OS do GRV).
Mesma permissao da tela de Estoque. Regra no service."""
from __future__ import annotations

from io import BytesIO

from flask import Blueprint, jsonify, render_template, request, send_file

from ..auth import permission_required_any
from ..services import estoque_baixas_avulsas_service as svc

estoque_baixas_bp = Blueprint("estoque_baixas_avulsas", __name__)

PERMISSOES = ("PAGE_LOGISTICA_INVENTARIO", "PAGE_LOGISTICA_ESTOQUE")


@estoque_baixas_bp.route("/logistica/estoque/baixas-avulsas")
@permission_required_any(*PERMISSOES)
def baixas_avulsas_page():
    return render_template("estoque_baixas_avulsas.html")


@estoque_baixas_bp.route("/api/logistica/estoque/baixas-avulsas")
@permission_required_any(*PERMISSOES)
def api_baixas_avulsas():
    try:
        return jsonify(svc.consultar(request.args.get("desde"), request.args.get("ate")))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@estoque_baixas_bp.route("/api/logistica/estoque/baixas-avulsas.xlsx")
@permission_required_any(*PERMISSOES)
def api_baixas_avulsas_xlsx():
    try:
        dados = svc.consultar(request.args.get("desde"), request.args.get("ate"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if dados["erro"]:
        return jsonify({"error": dados["erro"]}), 502
    familias, grupos = request.args.getlist("familia"), request.args.getlist("grupo")
    conteudo = svc.exportar_xlsx(svc.filtrar(dados["linhas"], familias, grupos), dados["desde"], dados["ate"],
                                 familias, grupos)
    return send_file(BytesIO(conteudo), as_attachment=True,
                     download_name=f"baixas-avulsas-{dados['desde']}-a-{dados['ate']}.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
