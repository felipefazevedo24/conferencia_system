"""Alertas "escandalosos" da Bia (regra em services/bia_alerta_service.py).

- /api/bia/alertas: o que a pessoa logada ainda não deu "Ciente";
- /api/admin/bia-alertas/...: quem recebe cada tipo (Configuração > Alertas da Bia).
"""
from __future__ import annotations

from flask import Blueprint, jsonify, request, session

from ..auth import login_required, permission_required
from ..services import bia_alerta_service as svc

bia_alerta_bp = Blueprint("bia_alerta", __name__)

PERM_CONFIG = "PAGE_ADMIN_CONFIGURACAO"


@bia_alerta_bp.app_context_processor
def _injetar():
    # Função: o base.html só pergunta uma vez por página, e só para quem está logado.
    return {"bia_alertas_ativo": lambda: svc.assina_algum(session.get("username") or "")}


@bia_alerta_bp.get("/api/bia/alertas")
@login_required
def alertas_pendentes():
    username = session.get("username") or ""
    if svc.assina_algum(username):
        svc.gerar_se_preciso()
    return jsonify({"alertas": svc.pendentes(username)})


@bia_alerta_bp.post("/api/bia/alertas/ciente")
@login_required
def alertas_ciente():
    ids = (request.get_json(silent=True) or {}).get("ids") or []
    n = svc.marcar_ciente(session.get("username") or "", ids)
    return jsonify({"sucesso": True, "marcados": n})


@bia_alerta_bp.get("/api/admin/bia-alertas")
@permission_required(PERM_CONFIG)
def config_listar():
    return jsonify({"tipos": [
        {"tipo": tipo, "titulo": cfg["titulo"], "descricao": cfg["descricao"], "pessoas": svc.candidatos(tipo)}
        for tipo, cfg in svc.TIPOS.items()
    ]})


@bia_alerta_bp.put("/api/admin/bia-alertas/<tipo>")
@permission_required(PERM_CONFIG)
def config_salvar(tipo: str):
    usernames = (request.get_json(silent=True) or {}).get("usernames") or []
    try:
        marcados = svc.definir_assinantes(tipo, usernames, session.get("username") or "")
    except ValueError as exc:
        return jsonify({"msg": str(exc)}), 400
    return jsonify({"sucesso": True, "usernames": marcados})


@bia_alerta_bp.post("/api/admin/bia-alertas/teste")
@permission_required(PERM_CONFIG)
def config_teste():
    svc.criar_teste(session.get("username") or "")
    return jsonify({"sucesso": True})
