"""Logistica > Inventario > Inventario geral.

Duas permissoes: CONTAGEM (operador le local + item + quantidade - visao
CEGA: o servidor nem manda o saldo do sistema nem a leitura de outra
pessoa) e GESTAO (abre, encerra a 2a/3a, ve o resultado por local,
recontagem, finaliza e envia ao ERP). Regras em
services/inventario_geral_service.py.
"""
from __future__ import annotations

import json
from io import BytesIO

from flask import Blueprint, jsonify, render_template, request, send_file, session
from openpyxl import Workbook

from ..auth import has_permission, permission_required, permission_required_any
from ..extensions import db
from ..models import InventarioGeral, InventarioGeralDistribuicao, InventarioGeralItem as Item, InventarioGeralLeitura as Leitura
from ..models import InventarioGeralEvento as Evento
from ..services import inventario_cps_client as cps
from ..services import erp_estoque_service as erp_estoque
from ..services import estoque_espelho_service as espelho
from ..services import inventario_ciclico_service as ciclico
from ..services import inventario_geral_preparacao_service as prep
from ..services import inventario_geral_service as svc
from ..services import inventario_geral_local_service as svc_local
from .inventario_ciclico_routes import _conferentes

inventario_geral_bp = Blueprint("inventario_geral", __name__)

PERM_CONTAGEM = "PAGE_INVENTARIO_GERAL_CONTAGEM"
PERM_GESTAO = "PAGE_INVENTARIO_GERAL_GESTAO"
PERM_EXCLUIR = "INVENTARIO_GERAL_EXCLUIR_HISTORICO"


# Trilha da Bia que libera a contagem (exigida so' se a gestao ligar).
TRILHA_CONTAGEM = "inventario-geral-contar"


def bloqueio_treino() -> dict | None:
    from .bia_trilha_routes import bloqueio
    return bloqueio(TRILHA_CONTAGEM)


def _usuario() -> str:
    return session.get("username", "desconhecido")


def _dt(valor):
    return valor.strftime("%d/%m/%Y %H:%M") if valor else None


def _item_gestao(i: Item, cadastro: dict | None = None, fora=None, chaparia=None, sem_contabil=None) -> dict:
    cad = (cadastro or {}).get((i.codigo_interno or "").upper()) or {}
    return {
        "chaparia": {"locais": chaparia["locais"], "em": _dt(chaparia["em"]), "texto": chaparia["texto"]} if chaparia else None,
        "familia": cad.get("familia") or "", "grupo": cad.get("grupo_nome") or cad.get("grupo") or "",
        "fora": {"por": fora.fora_por, "em": _dt(fora.fora_em)} if fora else None,
        "sem_contabil": {"por": sem_contabil.marcado_por, "em": _dt(sem_contabil.marcado_em)} if sem_contabil else None,
        "id": i.id, "cod_produto": i.cod_produto, "codigo_interno": i.codigo_interno, "descricao": i.descricao,
        "unidade": i.unidade, "lote": i.lote, "com_lote": svc.com_lote(i.tipo_controle),
        "qtde_sistema": i.qtde_sistema, "adicionado_manual": i.adicionado_manual, "adicionado_por": i.adicionado_por,
        "contagem2": i.contagem2, "contagem2_por": i.contagem2_por, "contagem2_em": _dt(i.contagem2_em),
        "contagem3": i.contagem3, "contagem3_por": i.contagem3_por, "contagem3_em": _dt(i.contagem3_em),
        "recontagens": i.recontagens, "status": i.status, "qtde_final": i.qtde_final,
        "leituras": [_leitura(l) for l in i.leituras if l.recontagem == (i.recontagens or 0)],
    }


def _leitura(l: Leitura) -> dict:
    return {"id": l.id, "rodada": l.rodada, "local": l.local, "quantidade": l.quantidade,
            "lido_por": l.lido_por, "lido_em": _dt(l.lido_em)}


@inventario_geral_bp.route("/logistica/inventario-geral")
@permission_required_any(PERM_CONTAGEM, PERM_GESTAO)
def page_inventario_geral():
    return render_template(
        "inventario_geral.html",
        user=session.get("username"),
        pode_gestao=has_permission(PERM_GESTAO),
        pode_contar=has_permission(PERM_CONTAGEM),
        pode_excluir=has_permission(PERM_EXCLUIR),
    )


@inventario_geral_bp.route("/api/inventario-geral", methods=["GET"])
@permission_required_any(PERM_CONTAGEM, PERM_GESTAO)
def api_estado():
    inv = svc.inventario_ativo()
    gestao = has_permission(PERM_GESTAO)
    # Configuracao e simulacoes so' interessam (e so' vao) pra gestao.
    modo = {"modo_preparacao": svc.preparacao_ligada(), "simulacoes": prep.simulacoes()} if gestao else {}
    if not inv:
        return jsonify({"inventario": None, "api_configurada": cps.configurada(), "gestao": gestao, **modo})
    cab = {
        "id": inv.id, "numero": svc.numero(inv), "descricao": inv.descricao, "status": inv.status, "aberto_em": _dt(inv.aberto_em),
        "aberto_por": inv.aberto_por, "finalizado_em": _dt(inv.finalizado_em), "finalizado_por": inv.finalizado_por,
        "preparacao": svc.eh_preparacao(inv), "por_local": svc_local.por_local(inv),
    }
    pausa = svc.pausa_ativa(inv)
    cab["pausa"] = {"por": pausa.pausado_por, "em": _dt(pausa.pausado_em)} if pausa else None
    if gestao:
        resposta = {"inventario": cab, **modo, "resumo": svc.resumo(inv), "gestao": True,
                    "api_configurada": cps.configurada(), "gravacao_configurada": cps.configurada(gravacao=True),
                    "aplicado_no_erp": svc.aplicado_no_erp(inv), "foto_em": _dt(svc.foto_em(inv))}
        # As linhas (milhares, com as leituras) e o envio ao ERP so' a aba
        # Resultado usa: as outras abas abrem sem esperar por elas.
        if request.args.get("itens"):
            envios = [{"tipo": e.tipo, "referencia": e.referencia, "status": e.status, "http": e.http_status,
                       "enviado_em": _dt(e.enviado_em), "enviado_por": e.enviado_por, "resposta": e.resposta}
                      for e in inv.envios]
            # Familia/grupo do cadastro no CPS: ERP fora so' deixa os filtros vazios.
            try:
                cadastro = erp_estoque.buscar_estoque_grv().get("por_codigo", {})
            except Exception:
                cadastro = {}
            fora, chaparia, sem = svc.fora_da_contagem(inv), svc.chaparia(inv), svc.sem_contabilidade(inv)
            # Chaparia recontada depois (ver Reapuracao) nao e' mais "sem 2a contagem".
            for item_id in svc_local.reapuracoes(inv):
                chaparia.pop(item_id, None)
            resposta.update(itens=[_item_gestao(i, cadastro, fora.get(i.id), chaparia.get(i.id), sem.get(i.id))
                                   for i in svc.itens_com_leituras(inv, com_fora=True)],
                            painel_envio=_painel_envio(inv), envios=envios)
        return jsonify(resposta)
    return jsonify({"inventario": cab, "gestao": False})


def _erro_resumo(resposta) -> str | None:
    """Mensagem curta do retorno do CPS pra tabela (o log inteiro vai junto)."""
    if not resposta:
        return None
    try:
        dados = json.loads(resposta)
    except ValueError:
        return str(resposta)[:300]
    if isinstance(dados, dict):
        for chave in ("erro", "error", "mensagem", "message", "detail", "detalhe", "erros", "errors"):
            if dados.get(chave):
                valor = dados[chave]
                return (valor if isinstance(valor, str) else json.dumps(valor, ensure_ascii=False))[:300]
        return None
    return str(dados)[:300]


def _envio_dict(e) -> dict | None:
    if e is None:
        return None
    ok = e.status in ("SIMULADO_SEM_GRAVAR", "APLICADO")
    return {"id": e.id, "status": e.status, "http": e.http_status, "em": _dt(e.enviado_em), "por": e.enviado_por,
            "erro": None if ok else (_erro_resumo(e.resposta) or e.status), "resposta": e.resposta}


def _painel_envio(inv) -> dict:
    """Envio ao ERP da rodada atual, por lote de 500: o que foi simulado,
    aplicado, o que falhou (com log) e o que o Sync deixou de fora."""
    lotes = []
    for referencia, lote in svc.envios_da_rodada(inv).items():
        sim = lote["simulacao"]
        try:
            produtos = len(json.loads(sim.payload).get("itens") or []) if sim else 0
        except ValueError:
            produtos = 0
        ultima = lote["aplicacoes"][-1] if lote["aplicacoes"] else None
        aplicado = next((a for a in lote["aplicacoes"] if a.status == "APLICADO"), None)
        lotes.append({"referencia": referencia, "produtos": produtos, "payload": sim.payload if sim else None,
                      "simulacao": _envio_dict(sim), "aplicacao": _envio_dict(aplicado or ultima),
                      "tentativas": len(lote["aplicacoes"])})
    lotes = [l for l in lotes if l["simulacao"] and l["simulacao"]["status"] != "SEM_ITENS"] or lotes
    reais = [l for l in lotes if l["produtos"]]
    recusas = svc.Recusa.query.filter_by(inventario_id=inv.id).order_by(svc.Recusa.cod_produto).all()
    return {
        "rodada": svc.rodada_atual(inv), "limite_lote": svc.MAX_PRODUTOS_POR_ENVIO, "lotes": lotes,
        "produtos_enviados": sum(l["produtos"] for l in reais),
        "produtos_aplicados": len(svc.produtos_aplicados(inv)),  # todas as rodadas
        "lotes_com_erro": sum(1 for l in reais if (l["simulacao"]["erro"] or (l["aplicacao"] and l["aplicacao"]["erro"]
                                                                              and l["aplicacao"]["status"] != "APLICADO"))),
        "recusados": [{"cod_produto": r.cod_produto, "codigo_interno": r.codigo_interno, "descricao": r.descricao,
                       "motivo": r.motivo, "em": _dt(r.simulado_em)} for r in recusas],
        "historico": [{"tipo": e.tipo, "referencia": e.referencia, **_envio_dict(e)} for e in reversed(inv.envios)],
    }


@inventario_geral_bp.route("/api/inventario-geral/contagem", methods=["GET"])
@permission_required(PERM_CONTAGEM)
def api_contagem():
    """Aba Contar (operador e gestor que conta): CEGA - nada de saldo, nada
    de quantidade lida por outra pessoa."""
    inv = svc.inventario_ativo()
    if not inv:
        return jsonify({"inventario": None, "dirigidos": [], "minhas": []})
    if svc_local.por_local(inv):
        # Por local: so' os locais dele - nenhuma lista de item.
        from .inventario_geral_local_routes import meus_locais
        return jsonify({"inventario": {"id": inv.id, "status": inv.status}, "por_local": True, "dirigidos": [],
                        "minhas": [], "minha_lista": [], "meus_locais": meus_locais(inv, _usuario()),
                        "treino_pendente": bloqueio_treino()})
    dirigidos, pode = [], svc.pode_contar_2a_vez(inv, _usuario())
    for i in svc.dirigidos(inv):
        etapa = "3ª contagem" if i.status == Item.STATUS_AGUARDA_3A else "Recontagem"
        dirigidos.append({
            "codigo_interno": i.codigo_interno, "descricao": i.descricao, "unidade": i.unidade, "lote": i.lote,
            "etapa": etapa, "locais": svc.locais_anteriores(i),
            "pode_contar": etapa != "3ª contagem" or pode(i),
        })
    minhas = [{**_leitura(l), "codigo_interno": l.item.codigo_interno, "descricao": l.item.descricao,
               "unidade": l.item.unidade, "lote": l.item.lote} for l in svc.minhas_leituras(inv, _usuario())]
    minha_lista = svc.minha_lista(inv, _usuario())
    return jsonify({"inventario": {"id": inv.id, "status": inv.status}, "dirigidos": dirigidos, "minhas": minhas,
                    "minha_lista": minha_lista, "treino_pendente": bloqueio_treino()})


@inventario_geral_bp.route("/api/inventario-geral/conferir-numero", methods=["GET"])
@permission_required(PERM_CONTAGEM)
def api_conferir_numero():
    inv = svc.inventario_ativo()
    digitado = request.args.get("numero")
    if not inv or inv.status != InventarioGeral.STATUS_ABERTO or not svc.numero_confere(inv, digitado):
        erro = f"O inventário {digitado or '(vazio)'} não está aberto para contagem. Confira o número com a gestão do inventário."
        svc.registrar_evento(inv, Evento.ERRO, _usuario(), detalhe=erro)
        return jsonify({"error": erro}), 404
    svc.registrar_evento(inv, Evento.ENTRADA, _usuario())
    return jsonify({"id": inv.id, "numero": svc.numero(inv)})


@inventario_geral_bp.route("/api/inventario-geral/abrir", methods=["POST"])
@permission_required(PERM_GESTAO)
def api_abrir():
    payload = request.get_json(silent=True) or {}
    try:
        inv = svc.abrir(_usuario(), payload.get("descricao") or "", payload.get("preparacao"), payload.get("modo"))
    except (ValueError, cps.ErroApiInventario) as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": f"Inventário {svc.numero(inv)} criado com {len(inv.itens)} linha(s) para contar.",
                    "id": inv.id, "numero": svc.numero(inv)})


def _item_ou_404(item_id):
    item = db.session.get(Item, item_id)
    if not item:
        return None, (jsonify({"error": "Item não encontrado."}), 404)
    return item, None


@inventario_geral_bp.route("/api/inventario-geral/produto", methods=["GET"])
@permission_required(PERM_CONTAGEM)
def api_produto():
    """Confere o codigo lido antes da quantidade (sem saldo na resposta)."""
    inv = svc.inventario_ativo()
    produto = svc.achar_produto(inv, request.args.get("codigo")) if inv else None
    if not produto and inv and svc_local.por_local(inv):
        # Fora da API do CPS mas no GRV: conta e guarda a parte (ver InventarioGeralLeituraForaApi).
        try:
            grv = svc_local.produto_fora_api(request.args.get("codigo"))
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 503
        if grv:
            return jsonify({"codigo_interno": grv["codigo"], "descricao": grv["descricao"], "unidade": grv["unidade"],
                            "com_lote": bool(grv["controla_lote"]), "fora_api": True})
    if not produto:
        erro = "Item não encontrado entre os produtos do ERP."
        svc.registrar_evento(inv, Evento.ERRO, _usuario(), codigo=request.args.get("codigo"), detalhe=erro)
        return jsonify({"error": erro}), 404
    return jsonify({"codigo_interno": produto.codigo_interno, "descricao": produto.descricao,
                    "unidade": produto.unidade, "com_lote": svc.com_lote(produto.tipo_controle)})


@inventario_geral_bp.route("/api/inventario-geral/leituras", methods=["POST"])
@permission_required(PERM_CONTAGEM)
def api_registrar_leitura():
    inv = svc.inventario_ativo()
    if not inv:
        return jsonify({"error": "Nenhum inventário geral em andamento."}), 400
    payload = request.get_json(silent=True) or {}
    # A contagem e' amarrada ao numero que o operador informou (o aberto na
    # Gestao): se ele foi encerrado/cancelado e outro aberto no meio, a
    # leitura nao cai no novo.
    if payload.get("inventario_id") and str(payload["inventario_id"]) != str(inv.id):
        return jsonify({"error": f"O inventário desta tela não está mais em andamento (o atual é o {svc.numero(inv)}). "
                                 "Recarregue a página."}), 409
    if "inventario_numero" in payload and not svc.numero_confere(inv, payload.get("inventario_numero")):
        return jsonify({"error": f"O inventário {payload.get('inventario_numero') or '(vazio)'} não está em andamento. "
                                 "Confira o número com a gestão do inventário."}), 409
    if svc_local.por_local(inv):
        return jsonify({"error": "Neste inventário a contagem é por local: inicie um local em Meus locais."}), 409
    treino = bloqueio_treino()
    if treino:
        return jsonify({"error": treino["mensagem"], "treino": treino}), 403
    acao = payload.get("acao") if payload.get("acao") in ("somar", "substituir") else None
    try:
        if payload.get("lotes"):
            leituras = svc.registrar_leituras(inv, payload.get("local"), payload.get("codigo"), payload.get("lotes"),
                                              _usuario(), acao)
        else:
            leituras = [svc.registrar_leitura(inv, payload.get("local"), payload.get("codigo"), payload.get("lote"),
                                              payload.get("quantidade"), _usuario(), acao)]
    except svc.LeituraRepetida as exc:
        db.session.rollback()
        return jsonify({"error": str(exc), "repetidas": exc.repetidas}), 409
    except ValueError as exc:
        db.session.rollback()
        svc.registrar_evento(inv, Evento.ERRO, _usuario(), codigo=payload.get("codigo"), local=payload.get("local"),
                             detalhe=str(exc))
        return jsonify({"error": str(exc)}), 400
    # Tentativas anteriores que nao chegaram aqui (sem rede no galpao).
    falhas = payload.get("falhas_rede")
    if isinstance(falhas, int) and 0 < falhas < 10000:
        svc.registrar_evento(inv, Evento.REDE, _usuario(), quantidade=falhas)
    # Operador nao fica sabendo se bateu (contagem cega).
    return jsonify({"message": "Leitura registrada." if len(leituras) == 1 else f"{len(leituras)} leituras registradas.",
                    "leitura": _leitura(leituras[0]), "leituras": [_leitura(l) for l in leituras]})


@inventario_geral_bp.route("/api/inventario-geral/leituras/<int:leitura_id>", methods=["DELETE"])
@permission_required_any(PERM_CONTAGEM, PERM_GESTAO)
def api_excluir_leitura(leitura_id):
    leitura = db.session.get(Leitura, leitura_id)
    if not leitura:
        return jsonify({"error": "Leitura não encontrada."}), 404
    try:
        svc.excluir_leitura(leitura, _usuario(), gestor=has_permission(PERM_GESTAO))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": "Leitura excluída."})


@inventario_geral_bp.route("/api/inventario-geral/sem-contagem", methods=["GET"])
@permission_required(PERM_GESTAO)
def api_sem_contagem():
    """O que trava o encerramento da 1a contagem (por item ou por local)."""
    inv = svc.inventario_ativo()
    if not inv:
        return jsonify({"error": "Nenhum inventário geral em andamento."}), 400
    itens = svc_local.sem_contagem_1a(inv) if svc_local.por_local(inv) else svc.sem_contagem_1a(inv)
    return jsonify({"itens": itens})


@inventario_geral_bp.route("/api/inventario-geral/encerrar/<int:rodada>", methods=["POST"])
@permission_required(PERM_GESTAO)
def api_encerrar_rodada(rodada):
    inv = svc.inventario_ativo()
    if not inv:
        return jsonify({"error": "Nenhum inventário geral em andamento."}), 400
    if svc_local.por_local(inv):
        return jsonify({"error": "Inventário por local: encerre pela aba Locais."}), 400
    try:
        apurados = svc.encerrar_rodada(inv, rodada, _usuario())
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    detalhe = " · ".join(f"{st}: {n}" for st, n in apurados.items())
    return jsonify({"message": f"{rodada}ª contagem encerrada - {detalhe}.", "apurados": apurados})


@inventario_geral_bp.route("/api/inventario-geral/itens/<int:item_id>/recontar", methods=["POST"])
@permission_required(PERM_GESTAO)
def api_recontar(item_id):
    item, erro = _item_ou_404(item_id)
    if erro:
        return erro
    if svc_local.por_local(item.inventario):
        return jsonify({"error": "Inventário por local: mande recontar os locais do item na aba Locais."}), 400
    try:
        svc.recontar(item, _usuario())
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": "Contagens limpas - o item voltou para a 2ª contagem.", "item": _item_gestao(item)})


@inventario_geral_bp.route("/api/inventario-geral/finalizar", methods=["POST"])
@permission_required(PERM_GESTAO)
def api_finalizar():
    inv = svc.inventario_ativo()
    if not inv:
        return jsonify({"error": "Nenhum inventário geral em andamento."}), 400
    try:
        svc.finalizar(inv, _usuario())
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": "Inventário finalizado - confira o resultado e envie ao ERP."})


@inventario_geral_bp.route("/api/inventario-geral/simular", methods=["POST"])
@permission_required(PERM_GESTAO)
def api_simular():
    inv = svc.inventario_ativo()
    if not inv:
        return jsonify({"error": "Nenhum inventário geral em andamento."}), 400
    try:
        resultado = svc.simular_envio(inv, _usuario())
    except (ValueError, cps.ErroApiInventario) as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": "Simulação concluída (nada foi gravado no ERP).", **resultado})


@inventario_geral_bp.route("/api/inventario-geral/aplicar", methods=["POST"])
@permission_required(PERM_GESTAO)
def api_aplicar():
    inv = svc.inventario_ativo()
    if not inv:
        return jsonify({"error": "Nenhum inventário geral em andamento."}), 400
    try:
        resultado = svc.aplicar_envio(inv, _usuario())
    except (ValueError, cps.ErroApiInventario) as exc:
        return jsonify({"error": str(exc)}), 400
    mensagem = ("Inventário gravado no ERP." if resultado["concluido"]
                else "Parte do envio não foi aplicada - veja o retorno do ERP.")
    return jsonify({"message": mensagem, **resultado})


@inventario_geral_bp.route("/api/inventario-geral/encerrar-inventario", methods=["POST"])
@permission_required(PERM_GESTAO)
def api_encerrar_inventario():
    inv = svc.inventario_ativo()
    if not inv:
        return jsonify({"error": "Nenhum inventário geral em andamento."}), 400
    try:
        svc.encerrar(inv, _usuario())
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": f"Inventário {svc.numero(inv)} encerrado - veja os indicadores na aba Gestão."})


@inventario_geral_bp.route("/api/inventario-geral/cancelar", methods=["POST"])
@permission_required(PERM_GESTAO)
def api_cancelar_inventario():
    inv = svc.inventario_ativo()
    if not inv:
        return jsonify({"error": "Nenhum inventário geral em andamento."}), 400
    try:
        svc.cancelar(inv, (request.get_json(silent=True) or {}).get("motivo"), _usuario())
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": f"Inventário {svc.numero(inv)} cancelado."})


@inventario_geral_bp.route("/api/inventario-geral/completar-api", methods=["POST"])
@permission_required(PERM_GESTAO)
def api_completar_da_api():
    """Rele a API do CPS (fornecedor corrigiu a lista): gravar=false so' mostra."""
    inv = svc.inventario_ativo()
    if not inv:
        return jsonify({"error": "Nenhum inventário geral em andamento."}), 400
    gravar = bool((request.get_json(silent=True) or {}).get("gravar"))
    try:
        resumo = svc.completar_da_api(inv, gravar)
        codigos = resumo.pop("codigos", set())
        resumo["leituras_a_parte"] = svc_local.migrar_fora_api(inv, gravar, codigos) if svc_local.por_local(inv) else 0
    except cps.ErroApiInventario as exc:
        db.session.rollback()
        return jsonify({"error": str(exc)}), 502
    except ValueError as exc:
        db.session.rollback()
        return jsonify({"error": str(exc)}), 400
    if gravar:
        db.session.commit()
    return jsonify(resumo)


@inventario_geral_bp.route("/api/inventario-geral/itens/fora", methods=["POST"])
@permission_required(PERM_GESTAO)
def api_itens_fora():
    """fora=true tira as linhas (e os outros lotes do produto) da contagem; false devolve."""
    inv = svc.inventario_ativo()
    if not inv:
        return jsonify({"error": "Nenhum inventário geral em andamento."}), 400
    dados = request.get_json(silent=True) or {}
    try:
        if dados.get("fora"):
            n = svc.tirar_da_contagem(inv, dados.get("ids"), _usuario())
            return jsonify({"message": f"{n} linha(s) fora da contagem."})
        n = svc.voltar_para_contagem(inv, dados.get("ids"), _usuario())
        return jsonify({"message": f"{n} linha(s) de volta à contagem."})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@inventario_geral_bp.route("/api/inventario-geral/itens/contabilidade", methods=["POST"])
@permission_required(PERM_GESTAO)
def api_itens_contabilidade():
    """considerar=false desconsidera as linhas (e os outros lotes) da contabilidade; true volta."""
    inv = svc.inventario_ativo()
    if not inv:
        return jsonify({"error": "Nenhum inventário geral em andamento."}), 400
    dados = request.get_json(silent=True) or {}
    try:
        if dados.get("considerar"):
            n = svc.considerar_contabilidade(inv, dados.get("ids"), _usuario())
            return jsonify({"message": f"{n} linha(s) de volta à contabilidade."})
        n = svc.desconsiderar_contabilidade(inv, dados.get("ids"), _usuario())
        return jsonify({"message": f"{n} linha(s) desconsiderada(s) da contabilidade."})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@inventario_geral_bp.route("/api/inventario-geral/pausa", methods=["POST"])
@permission_required(PERM_GESTAO)
def api_pausa():
    """pausar=true trava toda acao do conferente ate' a gestao liberar."""
    inv = svc.inventario_ativo()
    if not inv:
        return jsonify({"error": "Nenhum inventário geral em andamento."}), 400
    pausar = bool((request.get_json(silent=True) or {}).get("pausar"))
    try:
        svc.pausar(inv, _usuario()) if pausar else svc.liberar(inv, _usuario())
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": "Contagem pausada." if pausar else "Contagem liberada."})


@inventario_geral_bp.route("/api/inventario-geral/<int:inv_id>", methods=["DELETE"])
@permission_required(PERM_EXCLUIR)
def api_excluir_inventario(inv_id):
    inv = db.session.get(InventarioGeral, inv_id)
    if not inv:
        return jsonify({"error": "Inventário não encontrado."}), 404
    numero = svc.numero(inv)
    try:
        svc.excluir(inv, _usuario())
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": f"Inventário {numero} excluído do histórico."})


# ── Preparacao (simulacao com o time) ──────────────────────────────────
@inventario_geral_bp.route("/api/inventario-geral/modo-preparacao", methods=["PUT"])
@permission_required(PERM_GESTAO)
def api_modo_preparacao():
    ligado = svc.ligar_preparacao(bool((request.get_json(silent=True) or {}).get("ligado")), _usuario())
    return jsonify({"modo_preparacao": ligado,
                    "message": "Modo Preparação ligado: o próximo inventário abre como simulação." if ligado
                    else "Modo Preparação desligado: o próximo inventário abre como oficial."})


def _simulacao_ou_404():
    inv = db.session.get(InventarioGeral, request.args.get("id", type=int) or 0)
    if not inv or not svc.eh_preparacao(inv):
        return None, (jsonify({"error": "Simulação não encontrada."}), 404)
    return inv, None


@inventario_geral_bp.route("/api/inventario-geral/preparacao", methods=["GET"])
@permission_required(PERM_GESTAO)
def api_preparacao():
    inv, erro = _simulacao_ou_404()
    return erro or jsonify(prep.para_tela(inv))


@inventario_geral_bp.route("/api/inventario-geral/preparacao/exportar", methods=["GET"])
@permission_required(PERM_GESTAO)
def api_preparacao_exportar():
    inv, erro = _simulacao_ou_404()
    if erro:
        return erro
    return send_file(BytesIO(prep.gerar_excel(inv)), as_attachment=True, download_name=f"preparacao_{svc.numero(inv)}.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


# ── Distribuicao (gestao, molde do ciclico) ─────────────────────────────
def _inventario_ou_400():
    inv = svc.inventario_ativo()
    if not inv:
        return None, (jsonify({"error": "Nenhum inventário geral em andamento."}), 400)
    return inv, None


def _distribuicao_dict(d, numeros: dict, nomes_grupos: dict) -> dict:
    """Andamento da fase em que a lista esta': primeira contagem ou, depois de
    transferida, segunda."""
    t = d.transferencias[-1] if d.transferencias else None
    lidos = svc.lidos_da_lista(d.inventario, d)
    if d.criterio == "codigo":
        codigos = (d.codigos or "").split()
        filtro = ", ".join(codigos) if len(codigos) <= 3 else f"{len(codigos)} códigos"
    elif d.criterio in {"endereco", "rua"}:
        filtro = d.endereco or ""
    else:
        grupo = d.grupo
        nome = nomes_grupos.get((d.familia or "", grupo or "")) or (
            None if d.familia else next((n for (f, g), n in nomes_grupos.items() if g == grupo), None))
        grupo = f"{grupo} - {nome}" if grupo and nome else grupo
        filtro = " / ".join(x for x in (d.familia, grupo) if x)
    return {
        "id": d.id, "numero": numeros.get(d.id, f"D{d.id}"), "criterio": ciclico.CRITERIOS.get(d.criterio, d.criterio),
        "filtro": filtro, "conferente": d.conferente, "segundo": t.para if t else None,
        "transferido_por": t.transferido_por if t else None, "transferido_em": _dt(t.transferido_em) if t else None,
        "nao_lidos": d.transferencias[0].nao_lidos if t else 0, "criado_por": d.criado_por, "criado_em": _dt(d.criado_em),
        "cancelado_por": d.cancelado_por, "cancelado_em": _dt(d.cancelado_em),
        "total": len(d.itens), "lidas": sum(1 for l in d.itens if svc.linha_lida(l, lidos)),
    }


@inventario_geral_bp.route("/api/inventario-geral/distribuicao/opcoes", methods=["GET"])
@permission_required(PERM_GESTAO)
def api_distribuicao_opcoes():
    inv, erro = _inventario_ou_400()
    if erro:
        return erro
    return jsonify({**svc.opcoes_distribuicao(inv), "conferentes": _conferentes(PERM_CONTAGEM)})


@inventario_geral_bp.route("/api/inventario-geral/espelho", methods=["GET"])
@permission_required(PERM_GESTAO)
def api_espelho_status():
    return jsonify(espelho.status())


@inventario_geral_bp.route("/api/inventario-geral/espelho/atualizar", methods=["POST"])
@permission_required(PERM_GESTAO)
def api_espelho_atualizar():
    try:
        res = espelho.atualizar(_usuario())
    except ValueError as exc:
        return jsonify({"error": str(exc), "espelho": espelho.status()}), 400
    return jsonify({**res, "espelho": espelho.status()})


@inventario_geral_bp.route("/api/inventario-geral/distribuicao/previa", methods=["POST"])
@permission_required(PERM_GESTAO)
def api_distribuicao_previa():
    inv, erro = _inventario_ou_400()
    if erro:
        return erro
    p = request.get_json(silent=True) or {}
    try:
        return jsonify(svc.previa_distribuicao(inv, p.get("criterio"), p.get("familia"), p.get("grupo"),
                                               p.get("codigos"), p.get("endereco")))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@inventario_geral_bp.route("/api/inventario-geral/distribuicoes", methods=["GET"])
@permission_required(PERM_GESTAO)
def api_distribuicoes():
    inv, erro = _inventario_ou_400()
    if erro:
        return erro
    numeros, nomes = svc.numeros_distribuicao(inv), svc.nomes_grupos(inv)
    return jsonify({"distribuicoes": [_distribuicao_dict(d, numeros, nomes) for d in svc.distribuicoes(inv)]})


@inventario_geral_bp.route("/api/inventario-geral/distribuicoes", methods=["POST"])
@permission_required(PERM_GESTAO)
def api_distribuir():
    inv, erro = _inventario_ou_400()
    if erro:
        return erro
    if svc_local.por_local(inv):
        return jsonify({"error": "Inventário por local: distribua locais na aba Locais."}), 400
    p = request.get_json(silent=True) or {}
    conferente = str(p.get("conferente") or "").strip()
    if conferente not in _conferentes(PERM_CONTAGEM):
        return jsonify({"error": "Escolha um conferente com acesso à contagem do inventário geral."}), 400
    try:
        res = svc.distribuir(inv, p.get("criterio"), p.get("familia"), p.get("grupo"), p.get("codigos"),
                             p.get("endereco"), conferente, _usuario(), p.get("itens"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    numero = svc.numeros_distribuicao(inv).get(res["distribuicao"].id)
    fora = f" {res['fora']} ficaram de fora (já com outro conferente)." if res["fora"] else ""
    return jsonify({"message": f"{numero}: {res['total']} item(ns) para {conferente}.{fora}",
                    "total": res["total"], "fora": res["fora"]})


@inventario_geral_bp.route("/api/inventario-geral/distribuicoes/<int:dist_id>", methods=["GET"])
@permission_required(PERM_GESTAO)
def api_distribuicao(dist_id):
    dist = db.session.get(InventarioGeralDistribuicao, dist_id)
    if not dist:
        return jsonify({"error": "Distribuição não encontrada."}), 404
    inv = dist.inventario
    lidos = svc.lidos_da_lista(inv, dist)
    return jsonify({
        "distribuicao": _distribuicao_dict(dist, svc.numeros_distribuicao(inv), svc.nomes_grupos(inv)),
        "conferentes": [c for c in _conferentes(PERM_CONTAGEM)
                        if c.upper() not in (dist.conferente.upper(), svc.com_quem(dist).upper())],
        "itens": [{"codigo": l.codigo, "descricao": l.descricao, "unidade": l.unidade, "endereco": l.endereco,
                   "lida": svc.linha_lida(l, lidos)} for l in dist.itens],
    })


@inventario_geral_bp.route("/api/inventario-geral/distribuicoes/<int:dist_id>/transferir", methods=["POST"])
@permission_required(PERM_GESTAO)
def api_transferir_distribuicao(dist_id):
    dist = db.session.get(InventarioGeralDistribuicao, dist_id)
    if not dist:
        return jsonify({"error": "Distribuição não encontrada."}), 404
    p = request.get_json(silent=True) or {}
    para = str(p.get("para") or "").strip()
    if para not in _conferentes(PERM_CONTAGEM):
        return jsonify({"error": "Escolha um conferente com acesso à contagem do inventário geral."}), 400
    previa = svc.previa_transferencia(dist, para)
    if not p.get("confirmado"):
        return jsonify({"confirmar": True, **previa, "primeira": not dist.transferencias})
    try:
        svc.transferir(dist, para, _usuario())
    except ValueError as exc:
        db.session.rollback()
        return jsonify({"error": str(exc)}), 400
    numero = svc.numeros_distribuicao(dist.inventario).get(dist.id)
    svc.registrar_evento(dist.inventario, Evento.TRANSFERENCIA, _usuario(), detalhe=f"{numero}: {dist.conferente} -> {para}")
    return jsonify({"message": f"{numero} agora está com {para} para a segunda contagem."})


@inventario_geral_bp.route("/api/inventario-geral/distribuicoes/<int:dist_id>/cancelar", methods=["POST"])
@permission_required(PERM_GESTAO)
def api_cancelar_distribuicao(dist_id):
    dist = db.session.get(InventarioGeralDistribuicao, dist_id)
    if not dist:
        return jsonify({"error": "Distribuição não encontrada."}), 404
    try:
        svc.cancelar_distribuicao(dist, _usuario())
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": f"Distribuição cancelada: {len(dist.itens)} item(ns) saíram da lista de {dist.conferente}."})


@inventario_geral_bp.route("/api/inventario-geral/historico", methods=["GET"])
@permission_required(PERM_GESTAO)
def api_historico():
    numeros = svc.numeros()
    linhas = []
    for inv in svc.historico():
        r, c = inv.resultado, inv.cancelamento
        linhas.append({
            "id": inv.id, "numero": numeros.get(inv.id), "descricao": inv.descricao, "status": inv.status,
            "preparacao": svc.eh_preparacao(inv),
            "motivo_cancelamento": c.motivo if c else None,
            "cancelado_em": _dt(c.cancelado_em) if c else None, "cancelado_por": c.cancelado_por if c else None,
            "aberto_em": _dt(inv.aberto_em), "aberto_por": inv.aberto_por,
            "encerrado_em": _dt(r.encerrado_em) if r else None, "encerrado_por": r.encerrado_por if r else None,
            "enviado_ao_erp": bool(r and r.enviado_ao_erp),
            "linhas_total": r.linhas_total if r else None, "linhas_contadas": r.linhas_contadas if r else None,
            "linhas_conferem": r.linhas_conferem if r else None, "linhas_sem_custo": r.linhas_sem_custo if r else None,
            "financeiro_inicial": r.financeiro_inicial if r else None, "financeiro_final": r.financeiro_final if r else None,
            "diferenca_absoluta": r.diferenca_absoluta if r else None,
            "acuracidade_itens": r.acuracidade_itens if r else None,
            "acuracidade_financeira": r.acuracidade_financeira if r else None,
        })
    return jsonify({"inventarios": linhas})


@inventario_geral_bp.route("/api/inventario-geral/envio/exportar", methods=["GET"])
@permission_required(PERM_GESTAO)
def api_exportar_envio():
    """Excel da ultima simulacao/aplicacao no ERP (pedido 18/12/2026)."""
    inv = db.session.get(InventarioGeral, request.args.get("id", type=int)) if request.args.get("id") else svc.inventario_ativo()
    if not inv:
        return jsonify({"error": "Nenhum inventário geral em andamento."}), 400
    if not svc.envios_da_rodada(inv):
        return jsonify({"error": "Este inventário ainda não foi simulado no ERP."}), 400
    return send_file(BytesIO(svc.excel_simulacao(inv)), as_attachment=True, download_name=f"simulacao_erp_{svc.numero(inv)}.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@inventario_geral_bp.route("/api/inventario-geral/exportar", methods=["GET"])
@permission_required(PERM_GESTAO)
def api_exportar():
    """Sem ?id: o inventario em andamento. Com ?id: um encerrado (com o
    financeiro calculado no encerramento)."""
    inv = db.session.get(InventarioGeral, request.args.get("id", type=int)) if request.args.get("id") else svc.inventario_ativo()
    if not inv:
        return jsonify({"error": "Nenhum inventário geral em andamento."}), 400
    custos = json.loads(inv.resultado.custos or "{}") if inv.resultado else {}
    erp_ok = True
    # Familia/grupo vem do cadastro no CPS (o item do inventario nao guarda).
    # ERP fora nao impede baixar: as colunas saem vazias.
    try:
        por_codigo = erp_estoque.buscar_estoque_grv().get("por_codigo", {})
    except Exception:
        por_codigo, erp_ok = {}, False
    if not inv.resultado:
        # Em andamento: custo medio do cadastro do item no CPS (tproduto.preco_custo),
        # nao o da ultima NF.
        custos = {c: (float(v["custo_cadastro"]) if v.get("custo_cadastro") is not None else None)
                  for c, v in por_codigo.items()}
    itens = svc.itens_com_leituras(inv)
    # Contado ate' agora (a 2a/3a so' se preenchem ao encerrar a rodada).
    if svc_local.por_local(inv):
        contado = svc_local.contagem_atual(inv)
    else:
        contado = {}
        for i in itens:
            if i.qtde_final is not None:
                contado[i.id] = i.qtde_final
                continue
            rodada = 3 if i.status == Item.STATUS_AGUARDA_3A else 2
            ls = [l.quantidade for l in i.leituras if l.rodada == rodada and l.recontagem == (i.recontagens or 0)]
            if ls:
                contado[i.id] = sum(ls)
    chaparia = svc.chaparia(inv)
    # Onde foi contado (a mesma contagem do "Contado") e onde o GRV diz que
    # o item esta' (foto do GRV na abertura) - pedido de 16/12/2026.
    if svc_local.por_local(inv):
        locais_contados = svc_local.locais_contados(inv)
    else:
        locais_contados = {}
        for i in itens:
            vale = [l for l in i.leituras if l.recontagem == (i.recontagens or 0)]
            rodada = 3 if any(l.rodada == 3 for l in vale) else 2
            for l in vale:
                if l.rodada == rodada:
                    por_local = locais_contados.setdefault(i.id, {})
                    por_local[l.local] = por_local.get(l.local, 0.0) + (l.quantidade or 0)
    # Pendente lido em local ainda nao finalizado ja' sai como contado (pode
    # mudar ate' fechar o local) - pedido 17/12/2026.
    em_aberto = {}
    if svc_local.por_local(inv):
        pendentes = {i.id for i in itens if i.status == Item.STATUS_PENDENTE and i.qtde_final is None}
        for item_id, por_local in svc_local.em_contagem(inv).items():
            if item_id in pendentes:
                em_aberto[item_id] = set(por_local)
                contado[item_id] = contado.get(item_id, 0.0) + sum(por_local.values())
                locais_contados[item_id] = {**locais_contados.get(item_id, {}), **por_local}
    enderecos_grv = svc.enderecos_grv(inv)
    sem_contabil = svc.sem_contabilidade(inv)
    # Local que substitui outros (ajuste / barra BR-* x CH-BR-*): rastro no Excel.
    regra = svc_local.regra_locais(inv) if svc_local.por_local(inv) else {}
    # Recontagem em andamento ja' aparece na 2a contagem (antes so' entrava
    # ao encerrar a rodada) - pedido 17/12/2026.
    if svc_local.por_local(inv):
        reapurados = svc_local.reapuracoes(inv)
        recontando = svc_local.lidos_depois(inv, {i.id: i for i in itens if i.status in svc_local.NAO_APURADOS})
    else:
        reapurados = {}
        recontando = {i.id for i in itens if i.status == Item.STATUS_AGUARDA_3A and i.id in contado}

    def _locais_txt(por_local: dict, abertos=()) -> str:
        return "; ".join(f"{local} ({round(q, 6):g}{', em contagem' if local in abertos else ''})" for local, q in
                         sorted(por_local.items(), key=lambda x: ciclico._ordem_endereco(x[0])))

    def _onde(i: Item) -> dict:
        # Reapurado: so' os locais da ultima contagem, a que vale.
        por_local, r = locais_contados.get(i.id) or {}, reapurados.get(i.id)
        return {l: q for l, q in por_local.items() if l in (r.locais or "").split(", ")} if r else por_local

    def _observacao(i: Item) -> str:
        partes = []
        r = reapurados.get(i.id)
        if r:
            partes.append(f"Recontado depois de fechado: {round(r.anterior or 0, 6):g} -> {round(r.nova, 6):g} ({r.locais})")
        elif i.id in chaparia:
            partes.append(f"{svc.TEXTO_CHAPARIA} - {chaparia[i.id]['locais']}")
        rl = regra.get(i.id)
        if rl:
            ordem = lambda ls: ", ".join(sorted(ls, key=ciclico._ordem_endereco))  # noqa: E731
            if rl["motivo"] == "ajuste":
                partes.append(f"Ajuste em {ordem(rl['vale'])}" + (f": substitui {ordem(rl['sai'])}" if rl["sai"] else ""))
            else:
                partes.append(f"Barra recontada em {ordem(rl['vale'])}: {ordem(rl['sai'])} fora da soma")
        if i.id in sem_contabil:
            partes.append("Desconsiderado da contabilidade")
        if i.adicionado_manual:
            partes.append("Adicionado no físico")
        return " | ".join(partes)

    # Enxuto (pedido 17/12/2026): uma linha por item, sem a aba de leituras.
    wb = Workbook()
    ws = wb.active
    ws.title = "Inventario geral"
    ws.append(["Código", "Descrição", "Família", "Grupo", "Unidade", "Lote", "Local contado", "Endereço no GRV",
               "Sistema", "1ª contagem", "2ª contagem", "Qtde final", "Diferença", "Status",
               "Custo médio" if erp_ok or inv.resultado else "Custo médio (ERP não respondeu)",
               "Valor sistema", "Valor contado", "Diferença (R$)", "Observação"])
    for i in itens:
        base = i.qtde_final if i.qtde_final is not None else contado.get(i.id)
        dif = round(base - i.qtde_sistema, 6) if base is not None else None
        segunda = contado.get(i.id) if i.id in recontando else i.contagem3
        # Pendente ainda nao apurado: a 1a e' o que ja' foi contado (antes saia em branco).
        primeira = i.contagem2 if i.contagem2 is not None or i.status != Item.STATUS_PENDENTE else contado.get(i.id)
        custo = custos.get((i.codigo_interno or "").upper())
        # Desconsiderado da contabilidade: sem R$, pra nao entrar em soma.
        valor = custo if i.id not in sem_contabil else None
        cad = por_codigo.get((i.codigo_interno or "").upper()) or {}
        ws.append([i.codigo_interno, i.descricao, cad.get("familia") or "", cad.get("grupo_nome") or cad.get("grupo") or "",
                   i.unidade, i.lote or "", _locais_txt(_onde(i), em_aberto.get(i.id, ())),
                   "; ".join(enderecos_grv.get((i.codigo_interno or "").upper(), [])), i.qtde_sistema,
                   round(primeira, 6) if primeira is not None else None, round(segunda, 6) if segunda is not None else None,
                   i.qtde_final, dif, i.status, custo,
                   round(i.qtde_sistema * valor, 2) if valor is not None else None,
                   round(base * valor, 2) if valor is not None and base is not None else None,
                   round(dif * valor, 2) if valor is not None and dif is not None else None,
                   _observacao(i)])
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return send_file(buf, as_attachment=True, download_name=f"inventario_geral_{svc.numero(inv)}.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
