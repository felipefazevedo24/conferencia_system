"""Aba "Mínimo e lote" do Estoque: autorizar a gravação no GRV.

Regras em services/estoque_minimo_lote_service.py."""
from __future__ import annotations

from flask import Blueprint, jsonify, request, session

from ..auth import is_admin_session, permission_required
from ..services import estoque_minimo_lote_service as svc

estoque_minimo_lote_bp = Blueprint("estoque_minimo_lote", __name__)


@estoque_minimo_lote_bp.route("/api/logistica/estoque/minimo-lote", methods=["GET"])
@permission_required(svc.PERMISSION)
def minimo_lote_lista():
    dados = svc.coletar()
    # Parâmetros e ajuste do item: o painel de cálculo é o mesmo das visões.
    return jsonify({
        "itens": svc.pendencias(dados["blocos"]), "fotos": dados["fotos"], "sem_dado": dados["sem_dado"],
        "parametros": dados["parametros"], "pode_editar": is_admin_session(),
    })


@estoque_minimo_lote_bp.route("/api/logistica/estoque/minimo-lote/autorizar", methods=["POST"])
@permission_required(svc.PERMISSION)
def minimo_lote_autorizar():
    corpo = request.get_json(silent=True) or {}
    pendentes = svc.pendencias(svc.coletar()["blocos"])
    try:
        resultados = svc.autorizar(corpo.get("itens"), pendentes, session.get("username") or "")
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"resultados": resultados})


@estoque_minimo_lote_bp.route("/api/logistica/estoque/minimo-lote/envios", methods=["GET"])
@permission_required(svc.PERMISSION)
def minimo_lote_envios():
    return jsonify({"envios": svc.historico()})


@estoque_minimo_lote_bp.route("/api/logistica/estoque/minimo-lote/bia", methods=["GET"])
@permission_required(svc.PERMISSION)
def minimo_lote_bia():
    """Avisos da Bia (resumo do dia e itens fora do comum) ainda não
    entregues a quem está logado."""
    return jsonify({"mensagens": svc.avisos_bia(str(session.get("username") or "").strip())})


@estoque_minimo_lote_bp.route("/api/logistica/estoque/minimo-lote/automatico", methods=["GET"])
@permission_required(svc.PERMISSION)
def minimo_lote_automaticos():
    return jsonify({"automaticos": list(svc.automaticos().values())})


@estoque_minimo_lote_bp.route("/api/logistica/estoque/minimo-lote/automatico", methods=["POST"])
@permission_required(svc.PERMISSION)
def minimo_lote_definir_automatico():
    """Liga/desliga a gravação diária sem autorização: quem autoriza escolhe."""
    corpo = request.get_json(silent=True) or {}
    try:
        mudou = svc.definir_automatico(corpo.get("codigos"), bool(corpo.get("ativo")), session.get("username") or "")
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"alterados": mudou})
