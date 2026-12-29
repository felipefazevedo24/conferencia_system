"""Departamento > Cargo > Função e o acesso das pessoas (regra em
services/funcao_service.py). Só Admin: mexer aqui é dar acesso, como nas
APIs de /api/permissoes."""
from __future__ import annotations

from flask import Blueprint, jsonify, request, session

from ..auth import get_permission_catalog, is_admin_role, listar_cargos, roles_required
from ..services import funcao_service as svc

funcao_bp = Blueprint("funcao", __name__)


def _corpo() -> dict:
    return request.get_json(silent=True) or {}


def _erro(exc: ValueError):
    return jsonify({"sucesso": False, "msg": str(exc)}), 400


def _arvore():
    return jsonify({"sucesso": True, "departamentos": svc.arvore()})


@funcao_bp.get("/api/admin/funcoes")
@roles_required("Admin")
def listar():
    return jsonify({
        "sucesso": True,
        "departamentos": svc.arvore(),
        "catalogo": [{"key": k, "label": v} for k, v in get_permission_catalog().items()],
        "cargos_antigos": [c for c in listar_cargos() if not is_admin_role(c)],
    })


@funcao_bp.get("/api/admin/funcoes/opcoes")
@roles_required("Admin")
def opcoes():
    return jsonify({
        "sucesso": True,
        "funcoes": svc.opcoes_funcao(),
        "usuarios": svc.resumo_usuarios(),
        "cargos_antigos": [c for c in listar_cargos() if not is_admin_role(c)],
    })


@funcao_bp.post("/api/admin/departamentos/<int:dep_id>/cargos")
@roles_required("Admin")
def criar_cargo(dep_id: int):
    try:
        svc.criar_cargo(dep_id, _corpo().get("nome"), session["username"])
    except ValueError as exc:
        return _erro(exc)
    return _arvore()


@funcao_bp.delete("/api/admin/cargos/<int:cargo_id>")
@roles_required("Admin")
def excluir_cargo(cargo_id: int):
    try:
        svc.excluir_cargo(cargo_id)
    except ValueError as exc:
        return _erro(exc)
    return _arvore()


@funcao_bp.post("/api/admin/cargos/<int:cargo_id>/funcoes")
@roles_required("Admin")
def criar_funcao(cargo_id: int):
    corpo = _corpo()
    try:
        funcao = svc.criar_funcao(cargo_id, corpo.get("nome"), session["username"], corpo.get("copiar_de") or None)
    except ValueError as exc:
        return _erro(exc)
    return jsonify({"sucesso": True, "funcao_id": funcao.id, "departamentos": svc.arvore()})


@funcao_bp.delete("/api/admin/funcoes/<int:funcao_id>")
@roles_required("Admin")
def excluir_funcao(funcao_id: int):
    try:
        svc.excluir_funcao(funcao_id)
    except ValueError as exc:
        return _erro(exc)
    return _arvore()


@funcao_bp.get("/api/admin/funcoes/<int:funcao_id>/permissoes")
@roles_required("Admin")
def obter_permissoes(funcao_id: int):
    from ..auth import get_funcao_permissions

    return jsonify({"sucesso": True, "efetivo": get_funcao_permissions(funcao_id)})


@funcao_bp.put("/api/admin/funcoes/<int:funcao_id>/permissoes")
@roles_required("Admin")
def salvar_permissoes(funcao_id: int):
    try:
        n = svc.salvar_permissoes(funcao_id, _corpo().get("permissoes") or {}, session["username"])
    except ValueError as exc:
        return _erro(exc)
    return jsonify({"sucesso": True, "liberadas": n, "departamentos": svc.arvore()})


@funcao_bp.put("/api/admin/usuario/<username>/funcao")
@roles_required("Admin")
def definir_funcao(username: str):
    valor = str(_corpo().get("funcao_id") or "").strip()
    if valor and not valor.isdigit():
        return _erro(ValueError("Função inválida."))
    try:
        svc.definir_funcao(username, int(valor) if valor else None, session["username"])
    except ValueError as exc:
        return _erro(exc)
    return jsonify({"sucesso": True})


@funcao_bp.delete("/api/admin/usuario/<username>/excecoes")
@roles_required("Admin")
def apagar_excecoes(username: str):
    try:
        svc.apagar_excecoes(username)
    except ValueError as exc:
        return _erro(exc)
    return jsonify({"sucesso": True})


@funcao_bp.put("/api/admin/usuario/<username>/acesso-total")
@roles_required("Admin")
def definir_acesso_total(username: str):
    try:
        role = svc.definir_acesso_total(username, bool(_corpo().get("ligar")), session["username"])
    except ValueError as exc:
        return _erro(exc)
    return jsonify({"sucesso": True, "role": role})
