"""Logistica > Inventario geral POR LOCAL e historico de passagem.

Operador (CONTAGEM): ve so' os locais dele, inicia, le o que ve e finaliza -
o servidor nunca manda o que era esperado no local nem quantidade de outra
pessoa. Gestao: distribui locais, ve esperado x encontrado, manda recontar e
encerra. Regras em services/inventario_geral_local_service.py.
"""
from __future__ import annotations

from io import BytesIO

from flask import Blueprint, jsonify, request, send_file, session
from openpyxl import Workbook
from openpyxl.styles import Font

from ..auth import has_permission, permission_required, permission_required_any
from ..extensions import db
from ..models import InventarioGeralLeitura as Leitura, InventarioGeralLocalTarefa as Tarefa
from ..models import InventarioGeralLeituraForaApi as ForaApi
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


def _leitura(l) -> dict:
    if isinstance(l, ForaApi):  # item fora da API do CPS, guardado a parte
        return {"id": l.id, "fora_api": True, "codigo_interno": l.codigo_interno, "descricao": l.descricao,
                "unidade": l.unidade, "lote": l.lote, "quantidade": l.quantidade,
                "lido_em": l.lido_em.strftime("%d/%m/%Y %H:%M:%S") if l.lido_em else None}
    return {"id": l.id, "codigo_interno": l.item.codigo_interno, "descricao": l.item.descricao, "unidade": l.item.unidade,
            "lote": l.item.lote, "quantidade": l.quantidade, "lido_em": l.lido_em.strftime("%d/%m/%Y %H:%M:%S") if l.lido_em else None}


def meus_locais(inv, usuario: str) -> list[dict]:
    """O que o operador ve: locais e as leituras dele no local em contagem."""
    resultado = []
    minhas = svc.minhas_tarefas(inv, usuario)
    so = svc.so_itens(minhas)
    for t in minhas:
        leituras = svc.leituras_da_tarefa(t) + svc.fora_api_da_tarefa(t)
        resultado.append({"id": t.id, "local": t.local, "status": t.status,
                          "etapa": "Contagem" if t.passada == 1 else "Recontagem de item" if t.id in so else "Recontagem",
                          "itens": sorted(so.get(t.id, ())),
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


@inventario_geral_local_bp.route("/api/inventario-geral/locais/incluir", methods=["POST"])
@permission_required(PERM_CONTAGEM)
def api_incluir_local():
    """Conferente inclui um local pra ele (fora da lista distribuida)."""
    inv, erro = _inventario_local()
    if erro:
        return erro
    treino = bloqueio_treino()
    if treino:
        return jsonify({"error": treino["mensagem"], "treino": treino}), 403
    try:
        tarefa, no_grv = svc.incluir_local(inv, (request.get_json(silent=True) or {}).get("local"), _usuario())
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"id": tarefa.id, "local": tarefa.local, "no_grv": no_grv,
                    "message": f"Local {tarefa.local} incluído na sua lista."
                               + ("" if no_grv else " (fora do cadastro do GRV)")})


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
    outro = payload.get("outro_local") if payload.get("outro_local") in ("somar", "substituir") else None
    try:
        leituras = svc.registrar(tarefa, payload.get("codigo"), payload.get("lote"), payload.get("quantidade"),
                                 _usuario(), lotes=payload.get("lotes"), acao=acao, outro_local=outro)
    except geral.LeituraRepetida as exc:
        db.session.rollback()
        return jsonify({"error": str(exc), "repetidas": exc.repetidas}), 409
    except geral.LeituraOutroLocal as exc:
        db.session.rollback()
        return jsonify({"error": str(exc), "outros_locais": exc.outros}), 409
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


@inventario_geral_local_bp.route("/api/inventario-geral/locais/leituras-fora/<int:leitura_id>", methods=["DELETE"])
@permission_required_any(PERM_CONTAGEM, PERM_GESTAO)
def api_excluir_fora(leitura_id):
    leitura = db.session.get(ForaApi, leitura_id)
    if not leitura:
        return jsonify({"error": "Leitura não encontrada."}), 404
    try:
        svc.excluir_leitura_fora(leitura, _usuario(), gestor=has_permission(PERM_GESTAO))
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


@inventario_geral_local_bp.route("/api/inventario-geral/locais/desempenho", methods=["GET"])
@permission_required(PERM_GESTAO)
def api_desempenho():
    inv, erro = _inventario_local()
    if erro:
        return erro
    return jsonify(svc.desempenho(inv))


@inventario_geral_local_bp.route("/api/inventario-geral/locais/fora-api/exportar", methods=["GET"])
@permission_required(PERM_GESTAO)
def api_exportar_fora_api():
    """Itens contados que a API do CPS nao trouxe - pra subir no GRV por fora."""
    inv = geral.inventario_ativo()
    if not inv:
        return jsonify({"error": "Nenhum inventário geral em andamento."}), 400
    resumo, leituras = svc.fora_api(inv)
    wb = Workbook()
    ws = wb.active
    ws.title = "Por item"
    ws.append(["Código", "Descrição", "Un", "Lote", "Contado (locais finalizados)", "Em contagem agora",
               "Saldo GRV dep. 1", "Diferença", "Custo médio", "Valor da diferença", "Locais"])
    for r in sorted(resumo, key=lambda r: (r["codigo"], r["lote"])):
        dif = None if r["saldo_grv"] is None else round(r["contado"] - r["saldo_grv"], 6)
        ws.append([r["codigo"], r["descricao"], r["unidade"], r["lote"], r["contado"], r["em_aberto"] or None,
                   r["saldo_grv"], dif, r["custo_medio"],
                   round(dif * r["custo_medio"], 2) if dif is not None and r["custo_medio"] else None,
                   ", ".join(sorted(r["locais"]))])
    ws2 = wb.create_sheet("Leituras")
    ws2.append(["Local", "Etapa", "Situação do local", "Código", "Descrição", "Un", "Lote", "Quantidade", "Lido por", "Lido em"])
    for f in leituras:
        t = f.tarefa
        ws2.append([f.local, ("Contagem" if t.passada == 1 else f"Recontagem ({t.passada}ª)") if t else "",
                    t.status if t else "", f.codigo_interno, f.descricao, f.unidade, f.lote, f.quantidade, f.lido_por,
                    f.lido_em.strftime("%d/%m/%Y %H:%M") if f.lido_em else ""])
    for planilha in (ws, ws2):
        for c in planilha[1]:
            c.font = Font(bold=True)
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return send_file(buf, as_attachment=True, download_name=f"itens_fora_api_{geral.numero(inv)}.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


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


@inventario_geral_local_bp.route("/api/inventario-geral/locais/ajustes", methods=["GET"])
@permission_required(PERM_GESTAO)
def api_ajustes():
    inv, erro = _inventario_local()
    if erro:
        return erro
    return jsonify({"locais": svc.locais_para_ajuste(inv)})


@inventario_geral_local_bp.route("/api/inventario-geral/locais/ajustes", methods=["POST"])
@permission_required(PERM_GESTAO)
def api_marcar_ajuste():
    inv, erro = _inventario_local()
    if erro:
        return erro
    payload = request.get_json(silent=True) or {}
    ajuste = bool(payload.get("ajuste"))
    try:
        n = svc.marcar_ajuste(inv, payload.get("local"), ajuste, _usuario())
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    acao = "marcado como ajuste" if ajuste else "desmarcado"
    return jsonify({"message": f"Local {acao}. {n} item(ns) reapurado(s)." if n else f"Local {acao}."})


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
    if r["ja_leu"]:
        mensagem += f" {payload.get('conferente')} já leu {', '.join(r['ja_leu'][:10])} - fica(m) para outra pessoa."
    return jsonify({"message": mensagem, **r})


@inventario_geral_local_bp.route("/api/inventario-geral/locais/transferir", methods=["POST"])
@permission_required(PERM_GESTAO)
def api_transferir():
    inv, erro = _inventario_local()
    if erro:
        return erro
    payload = request.get_json(silent=True) or {}
    para = str(payload.get("para") or "").strip()
    if para not in _conferentes(PERM_CONTAGEM):
        return jsonify({"error": "Escolha um conferente com acesso à contagem do inventário geral."}), 400
    try:
        locais = payload.get("locais") if isinstance(payload.get("locais"), list) else None
        r = svc.transferir(inv, payload.get("de"), para, _usuario(), locais)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    mensagem = f"{r['total']} local(is) passado(s) para {para}."
    if r["recomecam"]:
        mensagem += f" {len(r['recomecam'])} já iniciado(s) recomeça(m) do zero."
    if r["ficaram"]:
        mensagem += f" Ficaram com {payload.get('de')} (já lidos por {para}): {', '.join(r['ficaram'][:10])}."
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
        t = svc.recontar(inv, payload.get("local"), payload.get("conferente"), _usuario(), payload.get("codigos"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    n = len(svc.so_itens([t]).get(t.id, ()))
    o_que = f"de {n} item(ns) do local" if n else "do local"
    return jsonify({"message": f"Recontagem {o_que} {t.local} entregue a {t.conferente}."})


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
    equipe = (request.get_json(silent=True) or {}).get("equipe") or []
    if etapa == "primeira" and equipe:
        erro_equipe = _checar_equipe(equipe)
        if erro_equipe:
            return erro_equipe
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
    resposta = {"message": f"{rotulo} - {detalhe}.", "apurados": apurados}
    if etapa == "primeira" and equipe:
        try:
            r = svc.distribuir_recontagem(inv, equipe, _usuario())
        except ValueError as exc:
            resposta["message"] += f" Recontagem não distribuída: {exc}"
        else:
            resposta["message"] += " " + _texto_distribuicao(r)
            resposta["recontagem"] = r
    return jsonify(resposta)


@inventario_geral_local_bp.route("/api/inventario-geral/locais/liberar-segunda", methods=["GET", "POST"])
@permission_required(PERM_GESTAO)
@exige_trilha("inventario-geral-gestao")
def api_liberar_segunda():
    """GET: quantos itens ja' podem ir para a 2a. POST: apura esses e, com
    equipe, distribui a recontagem."""
    inv, erro = _inventario_local()
    if erro:
        return erro
    if request.method == "GET":
        return jsonify({"itens": len(svc.itens_prontos(inv)[0])})
    equipe = (request.get_json(silent=True) or {}).get("equipe") or []
    if equipe:
        erro_equipe = _checar_equipe(equipe)
        if erro_equipe:
            return erro_equipe
    try:
        apurados = svc.liberar_segunda(inv, _usuario())
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    resposta = {"message": "2ª contagem liberada - " + " · ".join(f"{st}: {n}" for st, n in apurados.items()) + ".",
                "apurados": apurados}
    if equipe:
        try:
            r = svc.distribuir_recontagem(inv, equipe, _usuario())
        except ValueError as exc:
            resposta["message"] += f" Recontagem não distribuída: {exc}"
        else:
            resposta["message"] += " " + _texto_distribuicao(r)
            resposta["recontagem"] = r
    return jsonify(resposta)


def _checar_equipe(equipe):
    validos = set(_conferentes(PERM_CONTAGEM))
    fora = [str(n) for n in equipe if str(n or "").strip() not in validos]
    if fora:
        return jsonify({"error": f"Sem acesso à contagem do inventário geral: {', '.join(fora[:5])}."}), 400
    return None


def _texto_distribuicao(r: dict) -> str:
    if not r["locais"]:
        texto = "Nenhum local para recontar."
    else:
        texto = f"Recontagem: {r['locais']} local(is) - " + ", ".join(f"{n} {q}" for n, q in r["por_conferente"].items()) + "."
    if r["sem_conferente"]:
        texto += f" Sem ninguém da equipe que não tenha contado: {', '.join(r['sem_conferente'][:10])}."
    if r["ocupados"]:
        texto += f" Já em contagem: {', '.join(r['ocupados'][:10])}."
    if r["sem_local"]:
        texto += f" {len(r['sem_local'])} item(ns) sem local para recontar."
    return texto


@inventario_geral_local_bp.route("/api/inventario-geral/locais/recontagem/plano", methods=["GET"])
@permission_required(PERM_GESTAO)
def api_plano_recontagem():
    inv, erro = _inventario_local()
    if erro:
        return erro
    plano, sem_local = svc.plano_recontagem(inv)
    return jsonify({"locais": len(plano), "itens": len({c for cs in plano.values() for c in cs}), "sem_local": sem_local})


@inventario_geral_local_bp.route("/api/inventario-geral/locais/recontagem/distribuir", methods=["POST"])
@permission_required(PERM_GESTAO)
@exige_trilha("inventario-geral-gestao")
def api_distribuir_recontagem():
    inv, erro = _inventario_local()
    if erro:
        return erro
    equipe = (request.get_json(silent=True) or {}).get("equipe") or []
    erro_equipe = _checar_equipe(equipe)
    if erro_equipe:
        return erro_equipe
    try:
        r = svc.distribuir_recontagem(inv, equipe, _usuario())
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": _texto_distribuicao(r), **r})


# ── Historico de passagem ──────────────────────────────────────────────
@inventario_geral_local_bp.route("/api/inventario/passagem", methods=["GET"])
@permission_required_any(PERM_GESTAO, PERM_CICLICO_GESTAO)
def api_passagem():
    try:
        return jsonify(passagem.consultar(request.args.get("codigo"), request.args.get("local")))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
