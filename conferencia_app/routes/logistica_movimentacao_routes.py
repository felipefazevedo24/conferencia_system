"""Movimentação de estoque (Logística > Inventário). Regra em
services/estoque_movimentacao_service.py; o slide da TV usa o mesmo service
pela rota /api/painel/movimentacao (painel_tv_routes)."""
from __future__ import annotations

from flask import Blueprint, jsonify, render_template, request, session

from ..auth import permission_required
from ..services import estoque_movimentacao_service as svc
from ..tempo import agora_br

logistica_movimentacao_bp = Blueprint("logistica_movimentacao", __name__)

PERMISSION = "PAGE_LOGISTICA_MOVIMENTACAO"


@logistica_movimentacao_bp.route("/logistica/movimentacao-estoque")
@permission_required(PERMISSION)
def movimentacao_page():
    return render_template(
        "logistica_movimentacao_estoque.html",
        user=session["username"],
        user_role=session.get("role", ""),
        hoje=agora_br().date().isoformat(),
    )


@logistica_movimentacao_bp.route("/api/logistica/movimentacao-estoque", methods=["GET"])
@permission_required(PERMISSION)
def api_movimentacao():
    try:
        inicio, fim = svc.parse_periodo(request.args.get("inicio"), request.args.get("fim"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(svc.consultar(inicio, fim))
