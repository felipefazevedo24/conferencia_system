"""Logistica > Inventario geral POR LOCAL e historico de passagem.

Operador (CONTAGEM): ve so' os locais dele, inicia, le o que ve e finaliza -
o servidor nunca manda o que era esperado no local nem quantidade de outra
pessoa. Gestao: distribui locais, ve esperado x encontrado, manda recontar e
encerra. Regras em services/inventario_geral_local_service.py.
"""
from __future__ import annotations

from flask import Blueprint, jsonify, request, session

from ..auth import has_permission, permission_required, permission_required_any
from ..extensions import db
from ..models import InventarioGeralLeitura as Leitura, InventarioGeralLocalTarefa as Tarefa
from ..services import inventario_geral_local_service as svc
from ..services import inventario_geral_service as geral
from ..services import inventario_passagem_service as passagem
from .inventario_ciclico_routes import _conferentes
from .inventario_geral_routes import PERM_CONTAGEM, PERM_GESTAO, bloqueio_treino
from .bia_trilha_routes import exige_trilha

inventario_geral_local_bp = Blueprint("inventario_geral_local", __name__)

PERM_CICLICO_GESTAO = "PAGE_INVENTARIO_CICLICO_GESTAO"


def _usuario() -> str:
    return session.get("username", "desconhecido")


def _inventario_local():
    inv = geral.inventario_ativo()
    if not inv:
        return None, (jsonify({"error": "Nenhum inventário geral em andamento."}), 400)
    if not svc.por_local(inv):
        return None, (jsonify({"error": "Este inventário é por item - a contagem por local não vale para ele."}), 400)
    return inv, None


def _tarefa_ou_404(tarefa_id):
    tarefa = db.session.get(Tarefa, tarefa_id)
    inv = geral.inventario_ativo()
    if not tarefa or not inv or tarefa.inventario_id != inv.id:
        return None, (jsonify({"error": "Local não encontrado no inventário em andamento."}), 404)
    return tarefa, None


def _leitura(l: Leitura) -> dict:
    return {"id": l.id, "codigo_interno": l.item.codigo_interno, "descricao": l.item.descricao, "unidade": l.item.unidade,
            "lote": l.item.lote, "quantidade": l.quantidade, "lido_em": l.lido_em.strftime("%d/%m/%Y %H:%M:%S") if l.lido_em else None}


def meus_locais(inv, usuario: str) -> list[dict]:
    """O que o operador ve: locais e as leituras dele no local em contagem."""
    resultado = []
    for t in svc.minhas_tarefas(inv, usuario):
        leituras = svc.leituras_da_tarefa(t)
        resultado.append({"id": t.id, "local": t.local, "status": t.status,
                          "etapa": "Contagem" if t.passada == 1 else "Recontagem",
                          "leituras": [_leitura(l) for l in leituras] if t.status == Tarefa.EM_CONTAGEM else [],
                          "n_leituras": len(leituras)})
    return resultado


# ── Operador ───────────────────────────────────────────────────────────
@inventario_geral_local_bp.route("/api/inventario-geral/meus-locais", methods=["GET"])
@permission_required(PERM_CONTAGEM)
def api_meus_locais():
    inv, erro = _inventario_local()
    if erro:
        return erro
    return jsonify({"locais": meus_locais(inv, _usuario())})


@inventario_geral_local_bp.route("/api/inventario-geral/locais/tarefas/<int:tarefa_id>/<acao>", methods=["POST"])
@permission_required(PERM_CONTAGEM)
def api_tarefa_acao(tarefa_id, acao):
    tarefa, erro = _tarefa_ou_404(tarefa_id)
    if erro:
        return erro
    treino = bloqueio_treino()
    if treino:
        return jsonify({"error": treino["mensagem"], "treino": treino}), 403
    try:
        if acao == "iniciar":
            svc.iniciar(tarefa, _usuario())
            mensagem = f"Local {tarefa.local} em contagem: leia tudo o que está nele."
        elif acao == "finalizar":
            svc.finalizar(tarefa, _usuario())
            mensagem = f"Local {tarefa.local} finalizado."
        else:
            return jsonify({"error": "Ação inválida."}), 404
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": mensagem})


@inventario_geral_local_bp.route("/api/inventario-geral/locais/tarefas/<int:tarefa_id>/leituras", methods=["POST"])
@permission_required(PERM_CONTAGEM)
def api_registrar(tarefa_id):
    tarefa, erro = _tarefa_ou_404(tarefa_id)
    if erro:
        return erro
    treino = bloqueio_treino()
    if treino:
        return jsonify({"error": treino["mensagem"], "treino": treino}), 403
    payload = request.get_json(silent=True) or {}
    inv = svc.tarefa_inventario(tarefa)
    if "inventario_numero" in payload and not geral.numero_confere(inv, payload.get("inventario_numero")):
        return jsonify({"error": f"O inventário {payload.get('inventario_numero') or '(vazio)'} não está em andamento. "
                                 "Confira o número com a gestão do inventário."}), 409
    acao = payload.get("acao") if payload.get("acao") in ("somar", "substituir") else None
    try:
        leituras = svc.registrar(tarefa, payload.get("codigo"), payload.get("lote"), payload.get("quantidade"),
                                 _usuario(), lotes=payload.get("lotes"), acao=acao)
    except geral.LeituraRepetida as exc:
        db.session.rollback()
        return jsonify({"error": str(exc), "repetidas": exc.repetidas}), 409
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    # Contagem cega: so' confirma o que ele mesmo leu.
    return jsonify({"message": "Leitura registrada." if len(leituras) == 1 else f"{len(leituras)} leituras registradas.",
                    "leituras": [_leitura(l) for l in leituras], "local": tarefa.local})


@inventario_geral_local_bp.route("/api/inventario-geral/locais/leituras/<int:leitura_id>", methods=["DELETE"])
@permission_required_any(PERM_CONTAGEM, PERM_GESTAO)
def api_excluir(leitura_id):
    leitura = db.session.get(Leitura, leitura_id)
    if not leitura:
        return jsonify({"error": "Leitura não encontrada."}), 404
    try:
        svc.excluir_leitura(leitura, _usuario(), gestor=has_permission(PERM_GESTAO))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": "Leitura excluída."})


# ── Gestao ─────────────────────────────────────────────────────────────
@inventario_geral_local_bp.route("/api/inventario-geral/locais", methods=["GET"])
@permission_required(PERM_GESTAO)
def api_painel():
    inv, erro = _inventario_local()
    if erro:
        return erro
    return jsonify(svc.painel(inv))


@inventario_geral_local_bp.route("/api/inventario-geral/locais/detalhe", methods=["GET"])
@permission_required(PERM_GESTAO)
def api_detalhe():
    inv, erro = _inventario_local()
    if erro:
        return erro
    try:
        return jsonify(svc.detalhe(inv, request.args.get("local")))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 404


@inventario_geral_local_bp.route("/api/inventario-geral/locais/previa", methods=["POST"])
@permission_required(PERM_GESTAO)
def api_previa():
    inv, erro = _inventario_local()
    if erro:
        return erro
    payload = request.get_json(silent=True) or {}
    try:
        return jsonify({"locais": svc.previa_locais(inv, payload.get("alvo"), payload.get("texto"))})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@inventario_geral_local_bp.route("/api/inventario-geral/locais/distribuir", methods=["POST"])
@permission_required(PERM_GESTAO)
@exige_trilha("inventario-geral-gestao")
def api_distribuir():
    inv, erro = _inventario_local()
    if erro:
        return erro
    payload = request.get_json(silent=True) or {}
    if str(payload.get("conferente") or "").strip() not in _conferentes(PERM_CONTAGEM):
        return jsonify({"error": "Escolha um conferente com acesso à contagem do inventário geral."}), 400
    try:
        r = svc.distribuir(inv, payload.get("locais"), payload.get("conferente"), _usuario())
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    mensagem = f"{r['total']} local(is) distribuído(s) para {payload.get('conferente')}."
    if r["fora"]:
        mensagem += f" {r['fora']} já estava(m) com outro conferente."
    return jsonify({"message": mensagem, **r})


@inventario_geral_local_bp.route("/api/inventario-geral/locais/recontar", methods=["POST"])
@permission_required(PERM_GESTAO)
@exige_trilha("inventario-geral-gestao")
def api_recontar():
    inv, erro = _inventario_local()
    if erro:
        return erro
    payload = request.get_json(silent=True) or {}
    if str(payload.get("conferente") or "").strip() not in _conferentes(PERM_CONTAGEM):
        return jsonify({"error": "Escolha um conferente com acesso à contagem do inventário geral."}), 400
    try:
        t = svc.recontar(inv, payload.get("local"), payload.get("conferente"), _usuario())
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": f"Recontagem do local {t.local} entregue a {t.conferente}."})


@inventario_geral_local_bp.route("/api/inventario-geral/locais/tarefas/<int:tarefa_id>/cancelar", methods=["POST"])
@permission_required(PERM_GESTAO)
def api_cancelar(tarefa_id):
    tarefa, erro = _tarefa_ou_404(tarefa_id)
    if erro:
        return erro
    try:
        svc.cancelar(tarefa, _usuario())
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": f"Local {tarefa.local} retirado de {tarefa.conferente}."})


@inventario_geral_local_bp.route("/api/inventario-geral/locais/encerrar/<etapa>", methods=["POST"])
@permission_required(PERM_GESTAO)
@exige_trilha("inventario-geral-gestao")
def api_encerrar(etapa):
    inv, erro = _inventario_local()
    if erro:
        return erro
    try:
        if etapa == "primeira":
            apurados, rotulo = svc.encerrar_primeira(inv, _usuario()), "Primeira contagem encerrada"
        elif etapa == "recontagem":
            apurados, rotulo = svc.encerrar_recontagem(inv, _usuario()), "Recontagem encerrada"
        else:
            return jsonify({"error": "Etapa inválida."}), 404
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    detalhe = " · ".join(f"{st}: {n}" for st, n in apurados.items())
    return jsonify({"message": f"{rotulo} - {detalhe}.", "apurados": apurados})


# ── Historico de passagem ──────────────────────────────────────────────
@inventario_geral_local_bp.route("/api/inventario/passagem", methods=["GET"])
@permission_required_any(PERM_GESTAO, PERM_CICLICO_GESTAO)
def api_passagem():
    try:
        return jsonify(passagem.consultar(request.args.get("codigo"), request.args.get("local")))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
