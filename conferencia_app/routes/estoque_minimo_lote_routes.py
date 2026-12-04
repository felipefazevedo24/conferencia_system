"""Aba "Mínimo e lote" do Estoque: autorizar a gravação no GRV.

Regras em services/estoque_minimo_lote_service.py."""
from __future__ import annotations

from datetime import datetime

from flask import Blueprint, jsonify, request, session

from ..auth import permission_required
from ..services import estoque_foto_service as foto_svc
from ..services import estoque_minimo_lote_service as svc
from ..services import estoque_planejamento_service as planejamento_svc
from .logistica_inventario_routes import ESTOQUE_VISOES, VISOES_PLANEJAMENTO, _montar_estoque

estoque_minimo_lote_bp = Blueprint("estoque_minimo_lote", __name__)

# A família inteira, com e sem saldo: item parado também pode ter mínimo a zerar.
_SEM_FILTRO = {
    "termo": "", "incluir_sem_saldo": True, "limite": None, "nivel": "",
    "estoque_minimo": False, "excedente": False, "slow_mover": False,
}


def _pendencias() -> tuple[list[dict], list[dict], list[str]]:
    """(pendências, fotos usadas, visões sem dado) a partir das fotos do Estoque."""
    parametros = planejamento_svc.obter_parametros()
    blocos, fotos, sem_dado = [], [], []
    for visao, cfg in ESTOQUE_VISOES.items():
        if visao not in VISOES_PLANEJAMENTO:
            continue
        dados, foto = foto_svc.ler(visao)
        montado = _montar_estoque(visao, dados, parametros, foto["versao"], _SEM_FILTRO) if dados else None
        if not montado or not montado["planejamento_ativo"]:
            sem_dado.append(cfg["label"])
            continue
        blocos.append({
            "visao": visao, "label": cfg["label"],
            "foto_em": datetime.fromisoformat(foto["versao"]), "itens": montado["items"],
        })
        fotos.append({"visao": visao, "label": cfg["label"], "atualizado_em": foto["atualizado_em"]})
    return svc.pendencias(blocos), fotos, sem_dado


@estoque_minimo_lote_bp.route("/api/logistica/estoque/minimo-lote", methods=["GET"])
@permission_required(svc.PERMISSION)
def minimo_lote_lista():
    itens, fotos, sem_dado = _pendencias()
    return jsonify({"itens": itens, "fotos": fotos, "sem_dado": sem_dado})


@estoque_minimo_lote_bp.route("/api/logistica/estoque/minimo-lote/autorizar", methods=["POST"])
@permission_required(svc.PERMISSION)
def minimo_lote_autorizar():
    corpo = request.get_json(silent=True) or {}
    pendentes, _, _ = _pendencias()
    try:
        resultados = svc.autorizar(corpo.get("itens"), pendentes, session.get("username") or "")
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"resultados": resultados})


@estoque_minimo_lote_bp.route("/api/logistica/estoque/minimo-lote/envios", methods=["GET"])
@permission_required(svc.PERMISSION)
def minimo_lote_envios():
    return jsonify({"envios": svc.historico()})
