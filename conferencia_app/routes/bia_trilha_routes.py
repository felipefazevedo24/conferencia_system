"""Trilhas de aprendizado da Bia. Regras em services/bia_trilha_service.py."""
from __future__ import annotations

from functools import wraps

from flask import Blueprint, jsonify, redirect, render_template, request, session

from ..auth import is_admin_session, login_required
from ..services import bia_trilha_service as svc

bia_trilha_bp = Blueprint("bia_trilha", __name__)


def _usuario() -> str:
    return str(session.get("username") or "").strip()


def _trilha_ou_404(slug, gerir: bool = False):
    t = svc.trilha(slug)
    if not t or not (svc.pode_gerir(t) if gerir else svc.pode_fazer(t)):
        return None, (jsonify({"error": "Trilha não encontrada."}), 404)
    return t, None


@bia_trilha_bp.route("/api/bia/trilhas", methods=["GET"])
@login_required
def api_trilhas():
    return jsonify({"trilhas": [
        {"slug": t["slug"], "titulo": t["titulo"], "resumo": t.get("resumo"), "link": svc._link(t),
         "treinado": bool(svc.treinado(t["slug"], _usuario()))}
        for t in svc.trilhas().values() if svc.pode_fazer(t)]})


@bia_trilha_bp.route("/api/bia/trilhas/<slug>", methods=["GET"])
@login_required
def api_trilha(slug):
    t, erro = _trilha_ou_404(slug)
    if erro:
        return erro
    return jsonify(svc.publica(t))


@bia_trilha_bp.route("/api/bia/trilhas/<slug>/concluir", methods=["POST"])
@login_required
def api_concluir(slug):
    t, erro = _trilha_ou_404(slug)
    if erro:
        return erro
    try:
        r = svc.concluir(slug, _usuario(), (request.get_json(silent=True) or {}).get("respostas"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    from .. import treino
    saida = "/treino/sair" if treino.slug_ativo() else t.get("pagina_real")
    return jsonify({**r, "pagina_real": saida})


# ── Gestao: equipe, exigencia e dispensa ───────────────────────────────
@bia_trilha_bp.route("/api/bia/trilhas/<slug>/equipe", methods=["GET"])
@login_required
def api_equipe(slug):
    t, erro = _trilha_ou_404(slug, gerir=True)
    if erro:
        return erro
    from .inventario_ciclico_routes import _conferentes
    pessoas = sorted({u for p in t.get("permissoes", []) for u in _conferentes(p)})
    return jsonify({"titulo": t["titulo"], "exigida": svc.exigida(slug), "pessoas": svc.equipe(slug, pessoas)})


@bia_trilha_bp.route("/api/bia/trilhas/<slug>/exigir", methods=["PUT"])
@login_required
def api_exigir(slug):
    t, erro = _trilha_ou_404(slug, gerir=True)
    if erro:
        return erro
    ligado = bool((request.get_json(silent=True) or {}).get("ligado"))
    try:
        svc.exigir(slug, ligado, _usuario())
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": f"Treinamento {'exigido' if ligado else 'não exigido'} para: {t['titulo']}."})


@bia_trilha_bp.route("/api/bia/trilhas/<slug>/dispensar", methods=["POST"])
@login_required
def api_dispensar(slug):
    t, erro = _trilha_ou_404(slug, gerir=True)
    if erro:
        return erro
    p = request.get_json(silent=True) or {}
    try:
        r = svc.dispensar(slug, p.get("usuario"), p.get("motivo"), _usuario())
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": f"{r.username} registrado como treinado em \"{t['titulo']}\"."})


# ── Entrar e sair do treino (base de treino da pessoa) ─────────────────
@bia_trilha_bp.route("/treino/<slug>", methods=["GET"])
@login_required
def treino_iniciar(slug):
    from .. import treino
    t = svc.trilha(slug)
    if not t or not svc.pode_fazer(t) or t.get("modo", "base") != "base":
        return render_template("acesso_negado.html", user=_usuario()), 404
    treino.iniciar(slug, _usuario())
    pagina = t.get("pagina") or "/"
    return redirect(f"{pagina}{'&' if '?' in pagina else '?'}trilha={slug}")


@bia_trilha_bp.route("/treino/sair", methods=["GET"])
@login_required
def treino_sair():
    from .. import treino
    slug = treino.sair(_usuario())
    t = svc.trilha(slug) if slug else None
    return redirect((t or {}).get("pagina_real") or (t or {}).get("pagina") or "/")


def bloqueio(slug: str) -> dict | None:
    """Usado pelas telas que a trilha libera."""
    return svc.pendente(slug, _usuario(), admin=is_admin_session())


def exige_trilha(slug: str):
    """Na rota que a trilha libera (por baixo do @permission_required): com
    a exigencia ligada pela gestao, quem nao tem o treinamento recebe 403 com
    o link da trilha. Desligada (padrao), nao muda nada."""
    def decorador(fn):
        @wraps(fn)
        def rota(*args, **kwargs):
            pendente = bloqueio(slug)
            if pendente:
                return jsonify({"error": pendente["mensagem"], "msg": pendente["mensagem"], "treino": pendente}), 403
            return fn(*args, **kwargs)
        return rota
    return decorador


# ── Pagina Treinamentos: a gestao de cada area ve a sua equipe ─────────
def trilhas_que_gere() -> list[dict]:
    return [t for t in svc.trilhas().values() if svc.pode_gerir(t)]


@bia_trilha_bp.route("/bia/treinamentos", methods=["GET"])
@login_required
def page_treinamentos():
    if not trilhas_que_gere():
        return render_template("acesso_negado.html", user=_usuario()), 403
    return render_template("bia_treinamentos.html", user=_usuario())


@bia_trilha_bp.route("/api/bia/treinamentos", methods=["GET"])
@login_required
def api_treinamentos():
    from .inventario_ciclico_routes import _conferentes
    resultado = []
    for t in trilhas_que_gere():
        pessoas = sorted({u for p in t.get("permissoes", []) for u in _conferentes(p)})
        equipe = svc.equipe(t["slug"], pessoas)
        treinados = sum(1 for p in equipe if p["situacao"] in ("Treinado", "Dispensado"))
        resultado.append({"slug": t["slug"], "titulo": t["titulo"], "resumo": t.get("resumo"), "link": svc._link(t),
                          "exigida": svc.exigida(t["slug"]), "pessoas": equipe, "treinados": treinados,
                          "pendentes": len(equipe) - treinados})
    return jsonify({"trilhas": sorted(resultado, key=lambda x: x["titulo"])})
