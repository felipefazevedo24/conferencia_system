"""Rotas do Intralog > Ferramentas (regra em ferramenta_service)."""
from __future__ import annotations

from flask import Blueprint, current_app, jsonify, render_template, request, session

from ..auth import permission_required
from ..services import ferramenta_service as svc

ferramenta_bp = Blueprint("ferramenta", __name__)

PERMISSION = "PAGE_INTRALOG_FERRAMENTAS"


def _usuario() -> str:
    return session.get("username", "desconhecido")


@ferramenta_bp.route("/intralog/ferramentas")
@permission_required(PERMISSION)
def ferramentas_page():
    return render_template("intralog_ferramentas.html")


@ferramenta_bp.route("/api/intralog/ferramentas")
@permission_required(PERMISSION)
def api_painel():
    return jsonify(svc.painel())


@ferramenta_bp.route("/api/intralog/ferramentas/historico")
@permission_required(PERMISSION)
def api_historico():
    return jsonify({"linhas": svc.historico(request.args.get("busca") or "")})


@ferramenta_bp.route("/api/intralog/ferramentas/funcionarios")
@permission_required(PERMISSION)
def api_funcionarios():
    try:
        return jsonify({"funcionarios": svc.funcionarios(), "erro": None})
    except Exception as exc:  # noqa: BLE001 - GRV fora nao derruba a tela
        current_app.logger.warning("ferramentas: falha ao listar funcionarios (%s)", type(exc).__name__)
        return jsonify({"funcionarios": [], "erro": svc.ERRO_ERP})


@ferramenta_bp.route("/api/intralog/ferramentas/regras", methods=["POST"])
@permission_required(PERMISSION)
def api_adicionar_regra():
    payload = request.get_json(silent=True) or {}
    try:
        svc.adicionar_regra(payload.get("tipo"), payload.get("valor"), _usuario())
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"sucesso": True})


@ferramenta_bp.route("/api/intralog/ferramentas/regras/<int:regra_id>", methods=["DELETE"])
@permission_required(PERMISSION)
def api_remover_regra(regra_id):
    if not svc.remover_regra(regra_id):
        return jsonify({"error": "Regra não encontrada."}), 404
    return jsonify({"sucesso": True})


@ferramenta_bp.route("/api/intralog/ferramentas/emprestar", methods=["POST"])
@permission_required(PERMISSION)
def api_emprestar():
    try:
        svc.emprestar(request.get_json(silent=True) or {}, _usuario())
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"sucesso": True})


@ferramenta_bp.route("/api/intralog/ferramentas/<int:emprestimo_id>/devolver", methods=["POST"])
@permission_required(PERMISSION)
def api_devolver(emprestimo_id):
    try:
        e = svc.devolver(emprestimo_id, request.get_json(silent=True) or {}, _usuario())
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if e is None:
        return jsonify({"error": "Empréstimo não encontrado."}), 404
    return jsonify({"sucesso": True, "encerrado": e.encerrado_em is not None})
