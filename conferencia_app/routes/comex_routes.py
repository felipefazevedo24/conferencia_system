"""Rotas do modulo Comex (gestao de processos de importacao/exportacao).

Nesta leva: Modulo 1 (OC, busca sob demanda no ERP) + Modulo 2 (PO: formulario,
PDF, e-mail). Os demais modulos do workflow ja tem schema pronto
(ver conferencia_app/models.py) mas entram em levas futuras.
"""
from __future__ import annotations

import html
import json
import os
import re
from datetime import datetime
from io import BytesIO
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from flask import Blueprint, current_app, jsonify, render_template, request, send_file, session, url_for

from ..auth import has_permission, permission_required
from ..extensions import db
from ..models import ComexCotacao, ComexDocumento, ComexProcesso, ComexPoItem
from ..services import comex_service as svc
from ..services import comex_custo_service, comex_embarque_service, comex_po_pdf, comex_provisao_service
from ..services.smtp_service import enviar_mensagem_smtp
from .api_routes import _resolver_foto_expedicao, _send_foto_expedicao
from ..tempo import agora_br
from .bia_trilha_routes import exige_trilha

comex_bp = Blueprint("comex", __name__)

PERMISSION = "PAGE_COMEX"

# E-mails sempre em copia em todo e-mail do Comex (PO, cotacao de frete e
# instrucao de embarque). Padrao ate alguem salvar a lista na tela de
# E-mails de NF-e (COMEX_EMAIL_CC).
PO_EMAIL_CC_FIXO = ["laroli@colmac.com", "filoli@colmac.com"]


def _cc_comex() -> list[str]:
    """Copia dos e-mails do Comex. Rele o JSON da config: cada worker tem o
    seu app.config, e o que salvou nao e' necessariamente o que envia.
    None = nunca configurado (usa o padrao); "" = sem copia."""
    from ..services.nfe_email_config_store import carregar_persistido

    carregar_persistido(current_app._get_current_object())
    valor = current_app.config.get("COMEX_EMAIL_CC")
    if valor is None:
        return list(PO_EMAIL_CC_FIXO)
    return _separar_emails(valor)



def _separar_emails(texto) -> list[str]:
    """O cadastro de fornecedor guarda varios e-mails num campo so', com ";".
    No cabecalho To o separador tem que ser virgula: com ";" o SMTP nao acha
    nenhum destinatario e a mensagem sai so' para as copias (aconteceu - o
    forwarder nao recebia a cotacao)."""
    return [e.strip() for e in re.split(r"[;,]", str(texto or "")) if e.strip()]


def _remetente_comex() -> tuple[str, dict]:
    """(cabecalho From, argumentos do enviar_mensagem_smtp). Com
    COMEX_MAIL_SENDER + COMEX_MAIL_PASSWORD configurados o Comex sai pela
    caixa propria (login com ela mesma); sem isso, pelo remetente geral.

    Rele o ambiente na hora do envio: o Config le os.environ so' no import,
    e no WSGI as linhas do Comex podem ter ficado depois do import do app
    (aconteceu no 1o teste - o e-mail saiu pelo nfe@)."""
    cfg = current_app.config

    def _valor(nome):
        return str(os.environ.get(nome) or cfg.get(nome) or "").strip()

    email, senha = _valor("COMEX_MAIL_SENDER"), _valor("COMEX_MAIL_PASSWORD")
    if email and senha:
        return f"{_valor('COMEX_MAIL_SENDER_NAME') or 'Comex | Columbia Machine Brasil'} <{email}>", {
            "sender": email, "password": senha, "smtp_user": email}
    return f"{cfg.get('MAIL_SENDER_NAME', 'Columbia Sync')} <{cfg.get('MAIL_SENDER', '')}>", {}


def _cotacao_vencedora(p: ComexProcesso) -> ComexCotacao | None:
    if not p.cotacao_vencedora_id:
        return None
    return ComexCotacao.query.get(p.cotacao_vencedora_id)


def _cotacao_vencedora_email(p: ComexProcesso) -> str | None:
    c = _cotacao_vencedora(p)
    return svc.emails_da_cotacao(c)


def _cotacao_vencedora_fornecedor(p: ComexProcesso) -> str | None:
    c = _cotacao_vencedora(p)
    return c.fornecedor_frete if c else None


def _processo_payload(p: ComexProcesso) -> dict:
    return {
        "id": p.id,
        "id_op": p.id_op,
        "ref_ff": p.ref_ff,
        "tipo_operacao": p.tipo_operacao,
        "status_modulo": p.status_modulo,
        "status_slug": p.status_slug,
        "cod_empresa": p.cod_empresa,
        "cod_ordem_compra": p.cod_ordem_compra,
        "cod_compra": p.cod_compra,
        "numero_os": p.numero_os,
        "fornecedor": p.fornecedor,
        "comprador": p.comprador,
        "dt_lancamento_oc": p.dt_lancamento_oc.isoformat() if p.dt_lancamento_oc else None,
        "dt_recebimento_oc": p.dt_recebimento_oc.isoformat() if p.dt_recebimento_oc else None,
        "total_produtos_oc": p.total_produtos_oc,
        "total_oc": p.total_oc,
        "situacao_oc": p.situacao_oc,
        "po_numero": p.po_numero,
        "pagador_frete": p.pagador_frete,
        "po_status": p.po_status,
        "po_pdf_disponivel": bool(p.po_pdf_file_name),
        "po_enviada_em": p.po_enviada_em.strftime("%d/%m/%Y %H:%M") if p.po_enviada_em else None,
        "po_enviada_por": p.po_enviada_por,
        "po_finalizada_sem_envio": bool(p.po_finalizada_sem_envio),
        "criado_em": p.criado_em.strftime("%d/%m/%Y %H:%M") if p.criado_em else None,
        "criado_por": p.criado_por,
        # Dados gerais de operacao (visiveis a partir da PO, editaveis ao longo do processo)
        "direcao_operacao": p.direcao_operacao,
        "modal_transporte": p.modal_transporte,
        "po_data": p.po_data.isoformat() if p.po_data else None,
        "ref_despachante": p.ref_despachante,
        "bl_awb": p.bl_awb,
        "invoice_numero": p.invoice_numero,
        "etd": p.etd.isoformat() if p.etd else None,
        "eta": p.em_transito_eta.isoformat() if p.em_transito_eta else None,
        "previsao_entrega": p.previsao_entrega.isoformat() if p.previsao_entrega else None,
        "entrega_real": p.entrega_real,
        "nf_impo": p.nf_impo,
        # Aposentado do formulario; segue no payload so' pra nao quebrar
        # quem ainda le' o historico.
        "nf_recebimento": p.nf_recebimento,
        "numerario_numero": p.numerario_numero,
        "numerario_valor": p.numerario_valor,
        "numerario_data_pagamento": p.numerario_data_pagamento.isoformat() if p.numerario_data_pagamento else None,
        "di_numero": p.di_numero,
        "di_data": p.di_data.isoformat() if p.di_data else None,
        "data_fechamento": p.data_fechamento.isoformat() if p.data_fechamento else None,
        # Metadados por campo (rotulo, etapa em que abre, se ja liberou) +
        # o que ainda falta pra poder concluir - o front monta o formulario
        # a partir daqui, entao regra nova nao precisa ser repetida la'.
        "campos_operacionais": svc.campos_operacionais_do_processo(p),
        "campos_faltando_concluir": svc.campos_faltando_para_concluir(p),
        # Se o menu de acoes deve oferecer "Editar dados de embarque" -
        # regra fica no servico pra nao ser repetida ramo a ramo na tela.
        "pode_editar_dados": svc.pode_editar_dados(p),
        "instrucao_enviada_em": p.instrucao_enviada_em.strftime("%d/%m/%Y %H:%M") if p.instrucao_enviada_em else None,
        "instrucao_enviada_por": p.instrucao_enviada_por,
        "cotacao_vencedora_id": p.cotacao_vencedora_id,
        "cotacao_vencedora_email": _cotacao_vencedora_email(p),
        "cotacao_vencedora_fornecedor": _cotacao_vencedora_fornecedor(p),
        "cotacao_substatus": svc.cotacao_substatus(p),
        "po_subtotal_usd": svc.subtotal_itens_po(p),
        # Moeda da mercadoria: os campos *_usd de PO/embarque vem nela.
        "moeda": svc.moeda_do_processo(p),
        "taxa_cambio_referencia": p.taxa_cambio_referencia,
        "po_ocs_vinculadas": _ocs_vinculadas_lista(p),
        "po_processo_principal_id": p.po_processo_principal_id,
        "po_processo_principal_id_op": _processo_principal_id_op(p),
        # Embarque com mais de uma PO (comex_embarque_service): as incluidas
        # no principal, ou o principal de quem esta' incluida.
        "embarque_pos": [{"id": v.processo.id, "id_op": v.processo.id_op, "po_numero": v.processo.po_numero}
                         for v in p.pos_embarque],
        "embarque_principal_id_op": p.embarque_principal.principal.id_op if p.embarque_principal else None,
        "embarque_subtotal_usd": comex_embarque_service.subtotal_embarque(p) if p.pos_embarque else svc.subtotal_itens_po(p),
        "processo_concluido_em": p.processo_concluido_em.strftime("%d/%m/%Y %H:%M") if p.processo_concluido_em else None,
        # Exportacao puxada da ordem de faturamento (fluxo curto, sem OC/PO).
        "exportacao_expedicao": svc.exportacao_da_expedicao(p),
        "cod_ordem_fat": p.ordem_fat.cod_ordem_fat if p.ordem_fat else None,
        "orcamento_fat": (p.ordem_fat.orcamento if p.ordem_fat
                          else p.exportacao_antecipada.orcamento if p.exportacao_antecipada else None),
        "aguardando_ordem_fat": svc.aguardando_ordem_fat(p),
        # Provisao de impostos (comex_provisao_service): opcional, com aviso.
        "pode_provisionar": comex_provisao_service.motivo_sem_provisao(p) is None,
        "sem_provisao": comex_provisao_service.sem_provisao(p),
    }


def _ocs_vinculadas_lista(p: ComexProcesso) -> list:
    """OCs combinadas na mesma PO deste processo (ele proprio incluso) -
    usado pra mostrar "N OCs" na lista quando mais de uma OC vira um so
    embarque."""
    if not p.po_ocs_vinculadas:
        return []
    try:
        return json.loads(p.po_ocs_vinculadas) or []
    except (TypeError, ValueError):
        return []


def _processo_principal_id_op(p: ComexProcesso) -> str | None:
    """Se este processo e' uma OC "secundaria" combinada na PO de outro
    (ver `salvar_po`), traz o ID OP do processo dono da PO - pra mostrar
    "Combinada com {id_op}" em vez do status OC parado."""
    if not p.po_processo_principal_id:
        return None
    principal = ComexProcesso.query.get(p.po_processo_principal_id)
    return principal.id_op if principal else None


@comex_bp.route("/comex")
@permission_required(PERMISSION)
def comex_page():
    return render_template(
        "comex.html",
        user=session.get("username"),
        is_admin=session.get("role") == "Admin",
        pode_pular_status=has_permission("PAGE_COMEX_PULAR_STATUS"),
        pode_reabrir_cotacao=has_permission("PAGE_COMEX_REABRIR_COTACAO"),
    )


@comex_bp.route("/api/comex/metricas")
@permission_required(PERMISSION)
def api_metricas():
    return jsonify({"metricas": svc.metricas_por_modulo()})


@comex_bp.route("/api/comex/processos")
@permission_required(PERMISSION)
def api_listar_processos():
    status_modulo = request.args.get("status") or None
    busca = request.args.get("q") or ""
    processos = svc.listar_processos(status_modulo=status_modulo, busca=busca)
    return jsonify({
        "processos": [_processo_payload(p) for p in processos],
        "metricas": svc.metricas_por_modulo(),
    })


@comex_bp.route("/api/comex/processos/<int:processo_id>")
@permission_required(PERMISSION)
def api_obter_processo(processo_id):
    processo = ComexProcesso.query.get(processo_id)
    if not processo:
        return jsonify({"error": "Processo não encontrado."}), 404
    return jsonify({"processo": _processo_payload(processo)})


@comex_bp.route("/api/comex/processos/<int:processo_id>/ocs-mesmo-fornecedor")
@permission_required(PERMISSION)
def api_ocs_mesmo_fornecedor(processo_id):
    """Outras OCs ja importadas (ainda em estagio OC) do mesmo fornecedor,
    para o operador escolher combinar na mesma PO (Modulo 2, requisito de
    selecionar mais de uma OC desde que do mesmo fornecedor). Inclui as que
    ja estao combinadas NESTE processo (pra aparecerem marcadas ao reabrir
    a PO), mas exclui as ja combinadas em OUTRO processo (ja "usadas")."""
    processo = ComexProcesso.query.get(processo_id)
    if not processo:
        return jsonify({"error": "Processo não encontrado."}), 404
    candidatas = (
        ComexProcesso.query
        .filter(
            ComexProcesso.id != processo.id,
            ComexProcesso.fornecedor == processo.fornecedor,
            ComexProcesso.status_modulo == "OC",
            db.or_(
                ComexProcesso.po_processo_principal_id.is_(None),
                ComexProcesso.po_processo_principal_id == processo.id,
            ),
        )
        .order_by(ComexProcesso.criado_em.desc())
        .all()
    )
    return jsonify({"processos": [_processo_payload(p) for p in candidatas]})


@comex_bp.route("/api/comex/oc/buscar")
@permission_required(PERMISSION)
def api_buscar_oc():
    """Modulo 1 - busca sob demanda no ERP (nao importa nada sozinho)."""
    termo = request.args.get("termo") or ""
    try:
        candidatas = svc.buscar_ocs_para_importar(termo=termo)
    except Exception as exc:
        current_app.logger.exception("Falha ao buscar OCs no ERP para o Comex")
        return jsonify({"error": f"Falha ao consultar o ERP: {exc}"}), 502
    return jsonify({"ocs": candidatas})


@comex_bp.route("/api/comex/oc/importar", methods=["POST"])
@permission_required(PERMISSION)
def api_importar_oc():
    """O tipo de operação (IM/IA) não é perguntado aqui — só fica claro se é
    marítimo ou aéreo mais perto da definição do frete, então essa escolha
    acontece no Módulo 2 (PO), ver `api_salvar_po`."""
    payload = request.get_json(silent=True) or {}
    oc_header = payload.get("oc") or {}
    usuario = session.get("username", "desconhecido")
    try:
        processo = svc.importar_oc(oc_header, usuario)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": "OC importada com sucesso.", "processo": _processo_payload(processo)})


@comex_bp.route("/api/comex/ordem-fat/buscar")
@permission_required(PERMISSION)
def api_buscar_ordem_fat():
    """Exportacao: ordens de faturamento da Conferencia de Expedicao pelo
    numero da ordem ou do orcamento (dado local, sem ERP)."""
    try:
        ordens = svc.buscar_ordens_fat_para_exportar(request.args.get("termo") or "")
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"ordens": ordens})


@comex_bp.route("/api/comex/ordem-fat/importar", methods=["POST"])
@permission_required(PERMISSION)
def api_importar_ordem_fat():
    payload = request.get_json(silent=True) or {}
    usuario = session.get("username", "desconhecido")
    try:
        processo = svc.importar_ordem_fat(payload.get("cod_ordem_fat"), payload.get("modal_transporte"), usuario)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": f"Exportação {processo.id_op} criada na Cotação.", "processo": _processo_payload(processo)})


@comex_bp.route("/api/comex/exportacao-antecipada", methods=["POST"])
@permission_required(PERMISSION)
def api_criar_exportacao_antecipada():
    """Exportacao pelo orcamento, antes da ordem de faturamento conferida
    (antecipar a cotacao do frete)."""
    payload = request.get_json(silent=True) or {}
    usuario = session.get("username", "desconhecido")
    try:
        processo = svc.criar_exportacao_antecipada(payload.get("orcamento"), payload.get("cliente"),
                                                   payload.get("modal_transporte"), usuario)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": f"Exportação antecipada {processo.id_op} criada na Cotação - vincule a ordem de "
                               "faturamento quando ela for conferida.", "processo": _processo_payload(processo)})


@comex_bp.route("/api/comex/processos/<int:processo_id>/ordem-fat")
@permission_required(PERMISSION)
def api_ordens_para_vincular(processo_id):
    processo = ComexProcesso.query.get(processo_id)
    if not processo:
        return jsonify({"error": "Processo não encontrado."}), 404
    try:
        ordens = svc.ordens_fat_para_vincular(processo, request.args.get("termo") or "")
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"ordens": ordens})


@comex_bp.route("/api/comex/processos/<int:processo_id>/ordem-fat", methods=["POST"])
@permission_required(PERMISSION)
def api_vincular_ordem_fat(processo_id):
    processo = ComexProcesso.query.get(processo_id)
    if not processo:
        return jsonify({"error": "Processo não encontrado."}), 404
    usuario = session.get("username", "desconhecido")
    try:
        processo = svc.vincular_ordem_fat(processo, (request.get_json(silent=True) or {}).get("cod_ordem_fat"), usuario)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": f"Ordem de faturamento vinculada ao processo {processo.id_op}.",
                    "processo": _processo_payload(processo)})


@comex_bp.route("/api/comex/processo-manual", methods=["POST"])
@permission_required(PERMISSION)
def api_criar_processo_manual():
    """Cria um processo Comex totalmente manual, sem OC vinculada do ERP -
    pra embarques que sao so acompanhamento (ex.: amostra, reposição em
    garantia), sem compra por trás. Ver comex_service.criar_processo_manual."""
    payload = request.get_json(silent=True) or {}
    fornecedor = payload.get("fornecedor") or ""
    referencia = payload.get("referencia") or ""
    usuario = session.get("username", "desconhecido")
    try:
        processo = svc.criar_processo_manual(fornecedor, referencia, usuario)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": "Processo manual criado com sucesso.", "processo": _processo_payload(processo)})


@comex_bp.route("/api/comex/processos/<int:processo_id>/oc", methods=["POST"])
@permission_required(PERMISSION)
def api_editar_oc(processo_id):
    """Módulo 1 - Salvar/Editar: corrige manualmente os campos da OC
    importada, enquanto o processo ainda está no módulo OC."""
    processo = ComexProcesso.query.get(processo_id)
    if not processo:
        return jsonify({"error": "Processo não encontrado."}), 404
    payload = request.get_json(silent=True) or {}
    usuario = session.get("username", "desconhecido")
    try:
        processo = svc.editar_oc(processo, payload, usuario)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": "OC atualizada.", "processo": _processo_payload(processo)})


@comex_bp.route("/api/comex/processos/<int:processo_id>/oc", methods=["DELETE"])
@permission_required(PERMISSION)
def api_apagar_oc(processo_id):
    """Módulo 1 - Apagar: remove o processo, liberando a OC para importação
    novamente."""
    processo = ComexProcesso.query.get(processo_id)
    if not processo:
        return jsonify({"error": "Processo não encontrado."}), 404
    try:
        svc.apagar_oc(processo)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": "OC apagada. A ordem de compra está disponível para importação novamente."})


@comex_bp.route("/api/comex/processos/<int:processo_id>/cancelar", methods=["POST"])
@permission_required(PERMISSION)
def api_cancelar(processo_id):
    """Cancela o processo (so' em OC ou PO) com motivo obrigatorio - fica
    registrado como Cancelado. Ver comex_service.cancelar."""
    processo = ComexProcesso.query.get(processo_id)
    if not processo:
        return jsonify({"error": "Processo não encontrado."}), 404
    motivo = (request.get_json(silent=True) or {}).get("motivo") or ""
    try:
        liberadas = svc.cancelar(processo, motivo, session.get("username", "desconhecido"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    mensagem = f"Processo {processo.id_op} cancelado."
    if liberadas:
        mensagem += f" OCs combinadas liberadas: {', '.join(liberadas)}."
    return jsonify({"message": mensagem, "processo": _processo_payload(processo)})


@comex_bp.route("/api/comex/processos/<int:processo_id>/reativar", methods=["POST"])
@permission_required(PERMISSION)
def api_reativar(processo_id):
    processo = ComexProcesso.query.get(processo_id)
    if not processo:
        return jsonify({"error": "Processo não encontrado."}), 404
    try:
        resultado = svc.reativar(processo, session.get("username", "desconhecido"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    mensagem = f"Processo {processo.id_op} reativado em {resultado['destino']}."
    if resultado["nao_religadas"]:
        mensagem += f" As OCs {', '.join(resultado['nao_religadas'])} já seguiram outro caminho e não voltaram para a PO - revise a PO."
    return jsonify({"message": mensagem, **resultado, "processo": _processo_payload(processo)})


@comex_bp.route("/api/comex/processos/<int:processo_id>/po", methods=["POST"])
@permission_required(PERMISSION)
def api_salvar_po(processo_id):
    processo = ComexProcesso.query.get(processo_id)
    if not processo:
        return jsonify({"error": "Processo não encontrado."}), 404

    payload = request.get_json(silent=True) or {}
    pagador_frete = str(payload.get("pagador_frete") or "").strip()
    direcao_operacao = str(payload.get("direcao_operacao") or "").strip().upper()
    modal_transporte = str(payload.get("modal_transporte") or "").strip()
    ocs_vinculadas_ids = payload.get("ocs_vinculadas_ids") or []
    finalizar = bool(payload.get("finalizar"))
    usuario = session.get("username", "desconhecido")

    try:
        processo = svc.salvar_po(
            processo,
            pagador_frete=pagador_frete,
            direcao_operacao=direcao_operacao,
            modal_transporte=modal_transporte,
            ocs_vinculadas_ids=ocs_vinculadas_ids,
            usuario=usuario,
            finalizar=finalizar,
            dados_operacionais=payload,
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    return jsonify({"message": "PO salva com sucesso.", "processo": _processo_payload(processo)})


@comex_bp.route("/api/comex/processos/<int:processo_id>/po", methods=["DELETE"])
@permission_required(PERMISSION)
def api_apagar_po(processo_id):
    processo = ComexProcesso.query.get(processo_id)
    if not processo:
        return jsonify({"error": "Processo não encontrado."}), 404
    usuario = session.get("username", "desconhecido")
    processo = svc.apagar_po(processo, usuario)
    return jsonify({"message": "PO apagada.", "processo": _processo_payload(processo)})


def _texto_pos_embarque(processo: ComexProcesso) -> str:
    numeros = [p.po_numero for p in comex_embarque_service.processos_do_embarque(processo) if p.po_numero]
    if not numeros:
        return ""
    rotulo = "POs deste embarque" if len(numeros) > 1 else "PO deste embarque"
    return f"<p>{rotulo} (em anexo): <strong>{html.escape(', '.join(numeros))}</strong>.</p>"


def _anexar_pos_embarque(msg: MIMEMultipart, processo: ComexProcesso) -> None:
    """PDF de cada PO do embarque (principal + incluidas)."""
    for p in comex_embarque_service.processos_do_embarque(processo):
        if not p.po_numero:
            continue
        pdf = comex_po_pdf.gerar_po_pdf(p, _ocs_vinculadas_do_processo(p), svc.listar_itens_po(p))
        parte = MIMEApplication(pdf, _subtype="pdf")
        parte.add_header("Content-Disposition", "attachment", filename=f"{p.po_numero}.pdf")
        msg.attach(parte)


def _enviar_email_resultado_cotacao(processo: ComexProcesso, destinatarios: list[str]) -> None:
    """"Resultado da Cotação de Frete" - avisa o fornecedor vencedor que foi
    selecionado e pode seguir com o booking. Disparado a partir do botao
    "Enviar Instrução de Embarque" (nao mais automaticamente ao "Escolher"
    a cotacao) - o operador decide o momento de notificar o fornecedor."""
    cotacao_vencedora = _cotacao_vencedora(processo)
    nome_fornecedor = (cotacao_vencedora.fornecedor_frete if cotacao_vencedora else None) or processo.fornecedor or ""
    msg = MIMEMultipart("mixed")
    msg["Subject"] = f"Resultado da Cotação de Frete – Processo {processo.id_op}"
    remetente, smtp_kwargs = _remetente_comex()
    msg["From"] = remetente
    msg["To"] = ", ".join(destinatarios)
    cc = _cc_comex()
    if cc:
        msg["Cc"] = ", ".join(cc)
    corpo = (
        f"<p>Prezados,</p>"
        f"<p>Agradecemos o envio da cotação referente ao processo <strong>{processo.id_op}</strong>.</p>"
        f"<p>Informamos que a análise foi concluída, a {html.escape(nome_fornecedor)} foi selecionada para este embarque.</p>"
        f"{_texto_pos_embarque(processo)}"
        f"<p>Favor seguir com a solicitação do booking.</p>"
        f"<p>Atenciosamente,</p>"
        f"<p>Columbia Machine Brasil</p>"
    )
    msg.attach(MIMEText(corpo, "html", "utf-8"))
    _anexar_pos_embarque(msg, processo)
    enviar_mensagem_smtp(current_app, msg, **smtp_kwargs)


@comex_bp.route("/api/comex/processos/<int:processo_id>/instrucao/notificar", methods=["POST"])
@permission_required(PERMISSION)
def api_notificar_instrucao(processo_id):
    """Botão "Enviar Instrução de Embarque" (1 clique, a partir do menu de
    ações) - avança o processo pro módulo Instrução (se ainda não estava) e
    dispara o e-mail de "Resultado da Cotação de Frete" pro prestador
    vencedor. Os dados operacionais (Ref. Despachante/BL-AWB/ETD/ETA/etc.)
    só existem depois que o embarque de fato acontece, então ficam num
    passo separado (ver api_enviar_instrucao) - esta rota não mexe neles."""
    processo = ComexProcesso.query.get(processo_id)
    if not processo:
        return jsonify({"error": "Processo não encontrado."}), 404
    payload = request.get_json(silent=True) or {}
    usuario = session.get("username", "desconhecido")
    try:
        processo = svc.enviar_instrucao(processo, {}, usuario)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    destinatarios_raw = str(payload.get("destinatarios") or "").strip()
    destinatarios = _separar_emails(destinatarios_raw)
    if not destinatarios:
        destinatarios = _separar_emails(_cotacao_vencedora_email(processo))
    if not destinatarios:
        return jsonify({"error": "Nenhum e-mail cadastrado para o prestador vencedor. Informe um e-mail."}), 400

    try:
        _enviar_email_resultado_cotacao(processo, destinatarios)
    except Exception as exc:
        current_app.logger.exception("Falha ao enviar e-mail de resultado da cotação (processo %s)", processo.id_op)
        return jsonify({
            "error": f"Instrução registrada, mas o e-mail NÃO foi enviado: {exc}",
            "processo": _processo_payload(processo),
        }), 502

    return jsonify({
        "message": "E-mail de instrução de embarque enviado.",
        "processo": _processo_payload(processo),
    })


@comex_bp.route("/api/comex/processos/<int:processo_id>/instrucao", methods=["POST"])
@permission_required(PERMISSION)
def api_enviar_instrucao(processo_id):
    """Edição dos dados operacionais do embarque (Ref. Despachante/BL-AWB/
    Invoice/ETD/ETA/Previsão Entrega/Entrega Real/NF Impo/NF Recebimento) -
    preenchidos depois que o embarque acontece de fato, sem relação com o
    e-mail de notificação (ver api_notificar_instrucao)."""
    processo = ComexProcesso.query.get(processo_id)
    if not processo:
        return jsonify({"error": "Processo não encontrado."}), 404
    payload = request.get_json(silent=True) or {}
    usuario = session.get("username", "desconhecido")
    try:
        processo = svc.enviar_instrucao(processo, payload, usuario)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": "Dados de embarque salvos.", "processo": _processo_payload(processo)})


def _item_payload(it: ComexPoItem) -> dict:
    return {
        "id": it.id,
        "oc_origem": it.oc_origem,
        "codigo": it.codigo,
        "ncm": it.ncm,
        "pn": it.pn,
        "descricao": it.descricao,
        "quantidade": it.quantidade,
        "valor_unitario": it.valor_unitario,
        "valor_total": it.valor_total,
    }


@comex_bp.route("/api/comex/processos/<int:processo_id>/po/itens", methods=["GET"])
@permission_required(PERMISSION)
def api_listar_itens_po(processo_id):
    processo = ComexProcesso.query.get(processo_id)
    if not processo:
        return jsonify({"error": "Processo não encontrado."}), 404
    itens = svc.listar_itens_po(processo)
    return jsonify({"itens": [_item_payload(it) for it in itens]})


@comex_bp.route("/api/comex/processos/<int:processo_id>/po/itens", methods=["POST"])
@permission_required(PERMISSION)
def api_salvar_itens_po(processo_id):
    """Substitui a lista de itens de linha da PO (código/NCM/PN/descrição/
    quantidade/valores) — preenchidos manualmente pelo operador enquanto o
    ERP não expõe preço unitário/NCM por item via bridge."""
    processo = ComexProcesso.query.get(processo_id)
    if not processo:
        return jsonify({"error": "Processo não encontrado."}), 404
    payload = request.get_json(silent=True) or {}
    itens = payload.get("itens") or []
    itens_salvos = svc.salvar_itens_po(processo, itens)
    return jsonify({"message": "Itens da PO salvos.", "itens": [_item_payload(it) for it in itens_salvos]})


@comex_bp.route("/api/comex/processos/<int:processo_id>/oc-itens-erp", methods=["GET"])
@permission_required(PERMISSION)
def api_buscar_itens_oc_erp(processo_id):
    """Puxa do ERP os itens da OC do processo (código/NCM/PN/descrição/
    quantidade/valores, quando encontrados) para pré-preencher a tabela de
    itens da PO. São só sugestões — não salva nada sozinho, o operador
    revisa e clica em Salvar.

    `outras_ocs_ids` (query string, ids separados por vírgula) traz as
    outras OCs do mesmo fornecedor marcadas na tela agora - quando várias
    OCs viram uma única PO/embarque, os itens de todas elas entram juntos
    na lista."""
    processo = ComexProcesso.query.get(processo_id)
    if not processo:
        return jsonify({"error": "Processo não encontrado."}), 404
    outras_raw = request.args.get("outras_ocs_ids") or ""
    outras_ocs_ids = [int(v) for v in outras_raw.split(",") if v.strip().isdigit()]
    try:
        itens = svc.buscar_itens_oc_no_erp(processo, outras_ocs_ids=outras_ocs_ids or None)
    except Exception as exc:
        current_app.logger.exception("Falha ao buscar itens da OC %s no ERP", processo.cod_ordem_compra)
        return jsonify({"error": f"Falha ao consultar o ERP: {exc}"}), 502
    return jsonify({"itens": itens})


@comex_bp.route("/api/comex/processos/<int:processo_id>/estornar", methods=["POST"])
@permission_required(PERMISSION)
def api_estornar(processo_id):
    processo = ComexProcesso.query.get(processo_id)
    if not processo:
        return jsonify({"error": "Processo não encontrado."}), 404
    usuario = session.get("username", "desconhecido")
    try:
        processo = svc.estornar(processo, usuario)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": "Processo estornado.", "processo": _processo_payload(processo)})


@comex_bp.route("/api/comex/processos/<int:processo_id>/avancar", methods=["POST"])
@permission_required(PERMISSION)
@exige_trilha("comex-processos")
def api_avancar_status(processo_id):
    """"Avançar" - avanço normal (validado) pro próximo módulo, disponível
    pra qualquer operador com acesso ao Comex."""
    processo = ComexProcesso.query.get(processo_id)
    if not processo:
        return jsonify({"error": "Processo não encontrado."}), 404
    usuario = session.get("username", "desconhecido")
    try:
        processo = svc.avancar_status(processo, usuario)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": f"Status avançado para {processo.status_modulo}.", "processo": _processo_payload(processo)})


@comex_bp.route("/api/comex/processos/<int:processo_id>/pular-status", methods=["POST"])
@permission_required(PERMISSION)
def api_pular_status(processo_id):
    """"Pular Status" - avanço SEM validação nenhuma, reservado pra
    processos excepcionais (iniciados fora do sistema, acompanhamento
    manual). Exige permissão extra de gerência (PAGE_COMEX_PULAR_STATUS),
    além do acesso normal ao Comex."""
    if not has_permission("PAGE_COMEX_PULAR_STATUS"):
        return jsonify({"error": "Você não tem permissão pra usar o Pular Status - fale com a gerência."}), 403
    processo = ComexProcesso.query.get(processo_id)
    if not processo:
        return jsonify({"error": "Processo não encontrado."}), 404
    usuario = session.get("username", "desconhecido")
    try:
        processo = svc.pular_status(processo, usuario)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": f"Status avançado para {processo.status_modulo}.", "processo": _processo_payload(processo)})


def _lista_ocs_texto(numeros: list[str]) -> str:
    """Formata uma lista de numeros de OC separados por "/" (ex.:
    "12302/12097") - usado no e-mail e no PDF da PO pra listar todas as
    OCs combinadas (a principal + as vinculadas), mesmo formato nos dois
    lugares."""
    numeros = [str(n) for n in numeros if n]
    return "/".join(numeros) if numeros else "—"


def _ocs_vinculadas_do_processo(processo: ComexProcesso) -> list[ComexProcesso]:
    if not processo.po_ocs_vinculadas:
        return []
    try:
        codigos = json.loads(processo.po_ocs_vinculadas)
    except (TypeError, ValueError):
        return []
    outras = [c for c in codigos if c != processo.cod_ordem_compra]
    if not outras:
        return []
    return ComexProcesso.query.filter(
        ComexProcesso.cod_ordem_compra.in_(outras),
        ComexProcesso.fornecedor == processo.fornecedor,
    ).all()


@comex_bp.route("/api/comex/processos/<int:processo_id>/po.pdf")
@permission_required(PERMISSION)
def api_po_pdf(processo_id):
    processo = ComexProcesso.query.get(processo_id)
    if not processo:
        return jsonify({"error": "Processo não encontrado."}), 404
    if not processo.po_numero:
        return jsonify({"error": "Este processo ainda não tem uma PO criada."}), 400

    ocs_vinculadas = _ocs_vinculadas_do_processo(processo)
    itens = svc.listar_itens_po(processo)
    pdf_bytes = comex_po_pdf.gerar_po_pdf(processo, ocs_vinculadas, itens)
    return send_file(
        BytesIO(pdf_bytes),
        mimetype="application/pdf",
        as_attachment=False,
        download_name=f"{processo.po_numero}.pdf",
    )


@comex_bp.route("/api/comex/processos/<int:processo_id>/po/enviar-email", methods=["POST"])
@permission_required(PERMISSION)
def api_enviar_email_po(processo_id):
    """Envia a PO em PDF para o fornecedor por e-mail. Se o fornecedor nao
    tiver e-mail cadastrado, o operador informa na hora (payload
    `destinatarios`). Suporta multiplos destinatarios separados por ";" e
    sempre copia os e-mails fixos do Modulo 2."""
    processo = ComexProcesso.query.get(processo_id)
    if not processo:
        return jsonify({"error": "Processo não encontrado."}), 404
    if not processo.po_numero:
        return jsonify({"error": "Este processo ainda não tem uma PO criada."}), 400

    payload = request.get_json(silent=True) or {}
    destinatarios_raw = str(payload.get("destinatarios") or "").strip()
    destinatarios = [d.strip() for d in destinatarios_raw.split(";") if d.strip()]
    if not destinatarios:
        return jsonify({"error": "Informe ao menos um e-mail de destinatário."}), 400

    ocs_vinculadas = _ocs_vinculadas_do_processo(processo)
    itens = svc.listar_itens_po(processo)
    pdf_bytes = comex_po_pdf.gerar_po_pdf(processo, ocs_vinculadas, itens)

    msg = MIMEMultipart("mixed")
    msg["Subject"] = f"PO {processo.po_numero} — {processo.id_op} — Columbia Machine Brasil"
    remetente, smtp_kwargs = _remetente_comex()
    msg["From"] = remetente
    msg["To"] = ", ".join(destinatarios)
    cc = _cc_comex()
    if cc:
        msg["Cc"] = ", ".join(cc)

    numeros_oc = [processo.cod_ordem_compra] + [o.cod_ordem_compra for o in ocs_vinculadas]
    corpo = (
        f"<p>Dear,</p>"
        f"<p>Please see the attached new Purchase Orders (PO Nº {html.escape(_lista_ocs_texto(numeros_oc))}) for CMB.</p>"
        f"<p>Could you please confirm receipt and advise the expected readiness date?</p>"
        f"<p>Additionally, we kindly request the following information:</p>"
        f"<ul>"
        f"<li>Net Weight</li>"
        f"<li>Gross Weight</li>"
        f"<li>Packing dimensions</li>"
        f"<li>Manufacturer's name</li>"
        f"<li>Manufacturer's full address</li>"
        f"</ul>"
        f"<p>We look forward to your confirmation and the requested details.</p>"
        f"<p>Thank you in advance for your support.</p>"
    )
    msg.attach(MIMEText(corpo, "html", "utf-8"))

    parte_pdf = MIMEApplication(pdf_bytes, _subtype="pdf")
    parte_pdf.add_header("Content-Disposition", "attachment", filename=f"{processo.po_numero}.pdf")
    msg.attach(parte_pdf)

    todos_destinatarios = destinatarios + cc
    try:
        enviar_mensagem_smtp(current_app, msg, **smtp_kwargs)
    except Exception as exc:
        current_app.logger.exception("Falha ao enviar e-mail da PO %s", processo.po_numero)
        return jsonify({"error": f"Falha ao enviar e-mail: {exc}"}), 502

    agora = agora_br()
    processo.po_enviada_em = agora
    processo.po_enviada_por = session.get("username", "desconhecido")
    processo.po_destinatarios_email = "; ".join(destinatarios)
    processo.po_finalizada_sem_envio = False
    # Enviar o e-mail da PO finaliza ela (mesmo efeito de "Finalizar sem
    # enviar e-mail") e avanca o processo pro proximo modulo certo (Cotacao
    # se a Columbia paga o frete, Instrucao se nao paga).
    processo.po_status = "Finalizada"
    svc.avancar_modulo_apos_po_finalizada(processo)
    processo.atualizado_em = agora
    processo.atualizado_por = session.get("username", "desconhecido")
    db.session.commit()

    return jsonify({"message": "E-mail da PO enviado com sucesso.", "processo": _processo_payload(processo)})


# ── Anexo de documentos (requisito geral: todo modulo precisa ter uma ─────
# funcao de anexar documento) ───────────────────────────────────────────
def _documento_payload(d: ComexDocumento) -> dict:
    return {
        "id": d.id,
        "modulo": d.modulo,
        "titulo": d.titulo,
        "file_name": d.file_name,
        "uploaded_at": d.uploaded_at.strftime("%d/%m/%Y %H:%M") if d.uploaded_at else None,
        "uploaded_by": d.uploaded_by,
        "url": f"/api/comex/processos/{d.processo_id}/documentos/{d.id}",
    }


@comex_bp.route("/api/comex/processos/<int:processo_id>/documentos", methods=["GET"])
@permission_required(PERMISSION)
def api_listar_documentos(processo_id):
    processo = ComexProcesso.query.get(processo_id)
    if not processo:
        return jsonify({"error": "Processo não encontrado."}), 404
    modulo = request.args.get("modulo") or None
    documentos = svc.listar_documentos(processo, modulo=modulo)
    return jsonify({"documentos": [_documento_payload(d) for d in documentos]})


@comex_bp.route("/api/comex/processos/<int:processo_id>/documentos", methods=["POST"])
@permission_required(PERMISSION)
def api_anexar_documento(processo_id):
    """Anexa um documento ao processo. Funciona em qualquer modulo do
    workflow — o modulo de origem vem no campo `modulo` do form."""
    processo = ComexProcesso.query.get(processo_id)
    if not processo:
        return jsonify({"error": "Processo não encontrado."}), 404

    arquivo = request.files.get("arquivo")
    if not arquivo or not arquivo.filename:
        return jsonify({"error": "Nenhum arquivo recebido."}), 400
    modulo = str(request.form.get("modulo") or "").strip()
    titulo = request.form.get("titulo")
    usuario = session.get("username", "desconhecido")

    try:
        dados = arquivo.read()
        documento = svc.anexar_documento(
            processo,
            modulo=modulo,
            dados=dados,
            file_name=arquivo.filename,
            usuario=usuario,
            titulo=titulo,
            mimetype=arquivo.mimetype,
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        current_app.logger.exception("Falha ao anexar documento ao processo %s", processo.id_op)
        return jsonify({"error": f"Falha ao anexar documento: {exc}"}), 502

    return jsonify({"message": "Documento anexado.", "documento": _documento_payload(documento)})


@comex_bp.route("/api/comex/processos/<int:processo_id>/documentos/<int:documento_id>", methods=["GET"])
@permission_required(PERMISSION)
def api_baixar_documento(processo_id, documento_id):
    documento = ComexDocumento.query.filter_by(id=documento_id, processo_id=processo_id).first()
    if not documento:
        return jsonify({"error": "Documento não encontrado."}), 404

    # Documentos anexados a partir de 03/09 vao direto pro banco (coluna
    # `dados`) - sem Google Drive nem disco do servidor no meio. Documentos
    # mais antigos ainda tem file_path apontando pro Drive/disco local.
    if documento.dados:
        return send_file(
            BytesIO(documento.dados),
            download_name=documento.file_name,
            mimetype=documento.mimetype or "application/octet-stream",
        )

    pasta = current_app.config.get("COMEX_DOCUMENTOS_DIR", "") or None
    caminho = _resolver_foto_expedicao(pasta, documento.file_name, documento.file_path)
    if not caminho:
        return jsonify({"error": "Arquivo não encontrado."}), 404
    try:
        return _send_foto_expedicao(caminho, documento.file_name)
    except Exception as exc:
        current_app.logger.exception("Falha ao baixar documento Comex %s", documento_id)
        return jsonify({"error": f"Falha ao baixar documento: {exc}"}), 502


@comex_bp.route("/api/comex/processos/<int:processo_id>/documentos/<int:documento_id>", methods=["DELETE"])
@permission_required(PERMISSION)
def api_apagar_documento(processo_id, documento_id):
    documento = ComexDocumento.query.filter_by(id=documento_id, processo_id=processo_id).first()
    if not documento:
        return jsonify({"error": "Documento não encontrado."}), 404
    svc.apagar_documento(documento)
    return jsonify({"message": "Documento apagado."})


# ── Comentários (requisito geral: mesmo campo em qualquer módulo) ─────────
def _comentario_payload(c) -> dict:
    return {
        "id": c.id,
        "texto": c.texto,
        "criado_em": c.criado_em.strftime("%d/%m/%Y %H:%M") if c.criado_em else None,
        "criado_por": c.criado_por,
    }


@comex_bp.route("/api/comex/processos/<int:processo_id>/comentarios", methods=["GET"])
@permission_required(PERMISSION)
def api_listar_comentarios(processo_id):
    processo = ComexProcesso.query.get(processo_id)
    if not processo:
        return jsonify({"error": "Processo não encontrado."}), 404
    comentarios = svc.listar_comentarios(processo)
    return jsonify({"comentarios": [_comentario_payload(c) for c in comentarios]})


@comex_bp.route("/api/comex/processos/<int:processo_id>/comentarios", methods=["POST"])
@permission_required(PERMISSION)
def api_adicionar_comentario(processo_id):
    processo = ComexProcesso.query.get(processo_id)
    if not processo:
        return jsonify({"error": "Processo não encontrado."}), 404
    payload = request.get_json(silent=True) or {}
    usuario = session.get("username", "desconhecido")
    try:
        comentario = svc.adicionar_comentario(processo, payload.get("texto"), usuario)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": "Comentário adicionado.", "comentario": _comentario_payload(comentario)})


# ── Cotação (Módulo 3) — link público (sem login) para o prestador de ─────
# frete preencher, no formato do "modelo de cotação.xlsx" da empresa. ─────
def _cotacao_payload(c: ComexCotacao, cambio: dict | None = None) -> dict:
    """`cambio` (svc.cambio_da_cotacao) so' na analise interna - o link
    publico do prestador nao ve markup nem total em R$."""
    custos = {}
    for prefixo, _ in svc.ETAPAS_CUSTO_COTACAO:
        custos[f"{prefixo}_usd"] = getattr(c, f"{prefixo}_usd")
        custos[f"{prefixo}_brl"] = getattr(c, f"{prefixo}_brl")
    return {
        "id": c.id,
        "tipo_frete": c.tipo_frete,
        # LCL | AEREO quando o prestador informou (link LCL/Aereo).
        "modal_cotado": c.modal_cotado.modal if c.modal_cotado else None,
        # LCL | AEREO | AMBOS - o que a Columbia pediu ao gerar o link.
        "modal_solicitado": c.modal_solicitado.modal if c.modal_solicitado else None,
        "composicao": comex_embarque_service.composicao_da_cotacao(c),
        "status": c.status,
        "fornecedor_frete": c.fornecedor_frete,
        "origem": c.origem,
        "destino": c.destino,
        "incoterm": c.incoterm,
        "qtd_40hc": c.qtd_40hc,
        "qtd_20dry": c.qtd_20dry,
        "imo_classe": c.imo_classe,
        "un_numero": c.un_numero,
        "valor_mercadoria_usd": c.valor_mercadoria_usd,
        "transit_time": c.transit_time,
        "rota": c.rota,
        "validade": c.validade.isoformat() if c.validade else None,
        "ptax": c.ptax,
        **custos,
        "custo_total_usd": c.custo_total_usd,
        "custo_total_brl": c.custo_total_brl,
        "custo_total_consolidado_brl": None,
        **(cambio or {}),
        "is_sugerida_pelo_sistema": bool(c.is_sugerida_pelo_sistema),
        "is_escolhida": bool(c.is_escolhida),
        "proximas_saidas": c.proximas_saidas,
        "saida_escolhida": c.saida_escolhida,
        "email_instrucao_embarque": svc.emails_da_cotacao(c),
        "link_gerado_em": c.link_gerado_em.strftime("%d/%m/%Y %H:%M") if c.link_gerado_em else None,
        "recebida_em": c.recebida_em.strftime("%d/%m/%Y %H:%M") if c.recebida_em else None,
        "expirado": bool(c.token_publico_expira_em and c.token_publico_expira_em < agora_br() and c.status == "Pendente"),
        "criado_por": c.criado_por,
        "volumes": [
            {"numero": v.numero, "comprimento": v.comprimento, "largura": v.largura, "altura": v.altura, "peso": v.peso}
            for v in c.volumes
        ],
    }


def _texto_modal_solicitado(cotacao: ComexCotacao) -> str:
    modal = cotacao.modal_solicitado.modal if cotacao.modal_solicitado else None
    if modal == "AMBOS":
        return "<p><strong>Favor cotar as duas modalidades: LCL (marítimo) e Aéreo.</strong></p>"
    if modal:
        return f"<p>Modalidade: <strong>{svc.MODAIS_COTADOS[modal]}</strong>.</p>"
    return ""


def _enviar_email_link_cotacao(processo: ComexProcesso, cotacao: ComexCotacao, link: str, destinatario: str) -> None:
    msg = MIMEMultipart("mixed")
    msg["Subject"] = f"Solicitação de Cotação de Frete – {processo.id_op} – Columbia Machine Brasil"
    remetente, smtp_kwargs = _remetente_comex()
    msg["From"] = remetente
    msg["To"] = ", ".join(_separar_emails(destinatario))
    cc = _cc_comex()
    if cc:
        msg["Cc"] = ", ".join(cc)
    corpo = (
        f"<p>Prezados,</p>"
        f"<p>Solicitamos, por gentileza, a cotação de frete referente ao processo <strong>{processo.id_op}</strong>.</p>"
        f"{_texto_modal_solicitado(cotacao)}"
        f"{_texto_pos_embarque(processo)}"
        f"<p>A cotação deverá ser imputada através do link, acesse-o e preencha as informações solicitadas:</p>"
        f"<p><a href=\"{link}\">{link}</a></p>"
        f"<p>Agradecemos sua atenção e ficamos no aguardo do retorno dentro do prazo estabelecido.</p>"
        f"<p>Atenciosamente,</p>"
        f"<p>Columbia Machine Brasil</p>"
    )
    msg.attach(MIMEText(corpo, "html", "utf-8"))
    _anexar_pos_embarque(msg, processo)
    enviar_mensagem_smtp(current_app, msg, **smtp_kwargs)


@comex_bp.route("/api/comex/processos/<int:processo_id>/cotacoes", methods=["GET"])
@permission_required(PERMISSION)
def api_listar_cotacoes(processo_id):
    processo = ComexProcesso.query.get(processo_id)
    if not processo:
        return jsonify({"error": "Processo não encontrado."}), 404
    cotacoes = svc.listar_cotacoes(processo)
    ptax = comex_custo_service.ptax_do_dia()
    taxa = ptax["cotacao"] if ptax else None
    # PTAX e markup mudam depois que a cotacao chegou: a sugerida e'
    # reavaliada aqui pra bater com os totais da tela (depois da escolha,
    # fica congelada - a justificativa ja' foi dada contra ela).
    if not processo.cotacao_vencedora_id and svc.recalcular_sugerida(processo.id, taxa):
        db.session.commit()
    mapa = svc.forwarders_por_email()
    return jsonify({
        "ptax": ptax,
        "cotacoes": [_cotacao_payload(c, svc.cambio_da_cotacao(c, taxa, mapa)) for c in cotacoes],
    })


@comex_bp.route("/api/comex/processos/<int:processo_id>/taxa-cambio", methods=["POST"])
@permission_required(PERMISSION)
def api_definir_taxa_cambio(processo_id):
    """Taxa de câmbio de referência do processo (ex.: PTAX do dia) - usada
    pra comparar o custo total de todas as cotações na mesma moeda,
    independente da taxa que cada fornecedor informou por conta própria."""
    processo = ComexProcesso.query.get(processo_id)
    if not processo:
        return jsonify({"error": "Processo não encontrado."}), 404
    payload = request.get_json(silent=True) or {}
    usuario = session.get("username", "desconhecido")
    try:
        processo = svc.definir_taxa_cambio(processo, payload.get("taxa_cambio_referencia"), usuario)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": "Taxa de câmbio salva.", "processo": _processo_payload(processo)})


@comex_bp.route("/api/comex/processos/<int:processo_id>/cotacoes", methods=["POST"])
@permission_required(PERMISSION)
def api_criar_link_cotacao(processo_id):
    processo = ComexProcesso.query.get(processo_id)
    if not processo:
        return jsonify({"error": "Processo não encontrado."}), 404

    payload = request.get_json(silent=True) or {}
    tipo_frete = str(payload.get("tipo_frete") or "").strip().upper()
    usuario = session.get("username", "desconhecido")

    try:
        cotacao, token = svc.criar_link_cotacao(
            processo,
            tipo_frete=tipo_frete,
            usuario=usuario,
            email_instrucao_embarque=payload.get("email_instrucao_embarque"),
            pre_preenchido=payload,
            modal_solicitado=payload.get("modal_solicitado"),
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    link = url_for("comex.cotacao_publica_page", token=token, _external=True)

    destinatario = str(payload.get("enviar_para") or "").strip()
    email_enviado = None
    email_erro = None
    if destinatario:
        try:
            _enviar_email_link_cotacao(processo, cotacao, link, destinatario)
            email_enviado = True
        except Exception as exc:
            current_app.logger.exception("Falha ao enviar e-mail do link de cotação (processo %s)", processo.id_op)
            email_enviado = False
            email_erro = str(exc)

    if destinatario and email_enviado:
        mensagem = "Link de cotação gerado. E-mail enviado."
    elif destinatario:
        mensagem = f"Link de cotação gerado, mas o e-mail NÃO foi enviado: {email_erro}"
    else:
        mensagem = "Link de cotação gerado."

    return jsonify({
        "message": mensagem,
        "email_enviado": email_enviado,
        "email_erro": email_erro,
        "cotacao": _cotacao_payload(cotacao),
        "link": link,
        "processo": _processo_payload(processo),
    })


@comex_bp.route("/api/comex/cotacoes/<int:cotacao_id>/editar", methods=["POST"])
@permission_required(PERMISSION)
def api_editar_cotacao(cotacao_id):
    """Edita uma cotacao ainda Pendente (fornecedor de frete ainda nao
    respondeu) - mesmo link/token, so corrige os dados pre-preenchidos
    (tipo de frete, embarque, etc.). Ver comex_service.editar_cotacao_pendente."""
    cotacao = ComexCotacao.query.get(cotacao_id)
    if not cotacao:
        return jsonify({"error": "Cotação não encontrada."}), 404

    payload = request.get_json(silent=True) or {}
    tipo_frete = str(payload.get("tipo_frete") or "").strip().upper()
    usuario = session.get("username", "desconhecido")

    try:
        cotacao = svc.editar_cotacao_pendente(cotacao, tipo_frete=tipo_frete, dados=payload, usuario=usuario)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    return jsonify({"message": "Cotação atualizada.", "cotacao": _cotacao_payload(cotacao)})


@comex_bp.route("/api/comex/cotacoes/<int:cotacao_id>/escolher", methods=["POST"])
@permission_required(PERMISSION)
def api_escolher_cotacao(cotacao_id):
    """So registra a escolha internamente (nao envia e-mail nenhum) - o
    aviso ao prestador de que foi selecionado sai depois, quando o operador
    clicar em "Enviar Instrução de Embarque" (ver api_enviar_instrucao)."""
    cotacao = ComexCotacao.query.get(cotacao_id)
    if not cotacao:
        return jsonify({"error": "Cotação não encontrada."}), 404
    payload = request.get_json(silent=True) or {}
    usuario = session.get("username", "desconhecido")
    try:
        processo = svc.escolher_cotacao(
            cotacao,
            usuario=usuario,
            justificativa=payload.get("justificativa"),
            saida_escolhida=payload.get("saida_escolhida"),
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    return jsonify({"message": "Cotação escolhida.", "processo": _processo_payload(processo)})


@comex_bp.route("/api/comex/cotacoes/<int:cotacao_id>/reabrir", methods=["POST"])
@permission_required("PAGE_COMEX_REABRIR_COTACAO")
def api_reabrir_cotacao(cotacao_id):
    """Gestor reabre a cotacao recebida: o link original volta a valer pro
    prestador revisar o preco (ver comex_service.reabrir_cotacao)."""
    cotacao = ComexCotacao.query.get(cotacao_id)
    if not cotacao:
        return jsonify({"error": "Cotação não encontrada."}), 404
    try:
        cotacao = svc.reabrir_cotacao(cotacao, usuario=session.get("username", "desconhecido"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({
        "message": f"Cotação reaberta até {cotacao.token_publico_expira_em:%d/%m/%Y}. "
                   "O link do e-mail original voltou a valer - avise o prestador.",
        "cotacao": _cotacao_payload(cotacao),
    })


def _cotacao_anterior_publica(cotacao: ComexCotacao) -> dict | None:
    """Cotacao reaberta: o que o prestador enviou antes, pra ele so' revisar.
    Sem markup nem total em R$ (o link publico nao ve isso)."""
    if cotacao.status != "Pendente" or not cotacao.recebida_em:
        return None
    campos = ("fornecedor_frete", "transit_time", "rota", "ptax", "proximas_saidas") + svc._CAMPOS_COTACAO_CUSTO

    def dados(c):
        d = {k: getattr(c, k) for k in campos}
        d["validade"] = c.validade.isoformat() if c.validade else None
        return d

    irma = svc.irma_aereo(cotacao)
    return {
        **dados(cotacao),
        "modal_cotado": "AMBOS" if irma else (cotacao.modal_cotado.modal if cotacao.modal_cotado else None),
        "aereo": dados(irma) if irma else None,
    }


# ── Formulário público (sem login) ─────────────────────────────────────
@comex_bp.route("/cotacao-fornecedor/<token>")
def cotacao_publica_page(token):
    cotacao = svc.obter_cotacao_por_token(token)
    if not cotacao:
        return render_template("acesso_negado.html"), 404
    return render_template("comex_cotacao_publica.html", token=token)


@comex_bp.route("/api/cotacao-fornecedor/<token>")
def api_cotacao_publica_dados(token):
    cotacao = svc.obter_cotacao_por_token(token)
    if not cotacao:
        return jsonify({"error": "Link inválido ou expirado."}), 404
    processo = cotacao.processo
    return jsonify({
        "valido": svc.link_cotacao_valido(cotacao),
        "status": cotacao.status,
        "tipo_frete": cotacao.tipo_frete,
        "modal_solicitado": cotacao.modal_solicitado.modal if cotacao.modal_solicitado else None,
        "pos": [x["po_numero"] for x in (comex_embarque_service.composicao_da_cotacao(cotacao) or []) if x.get("po_numero")],
        "id_op": processo.id_op,
        "termos": svc.TERMOS_COTACAO,
        "etapas_custo": [{"campo": p, "label": l} for p, l in svc.ETAPAS_CUSTO_COTACAO],
        "cotacao": _cotacao_payload(cotacao) if cotacao.status == "Recebida" else None,
        "anterior": _cotacao_anterior_publica(cotacao),
        # Dados de embarque que a Columbia ja preencheu ao gerar o link -
        # aparecem mesmo antes da submissao, pra pre-preencher o formulario
        # do prestador (ele so confirma/ajusta, nao digita do zero).
        "pre_preenchido": {
            "origem": cotacao.origem,
            "destino": cotacao.destino,
            "incoterm": cotacao.incoterm,
            "imo_classe": cotacao.imo_classe,
            "un_numero": cotacao.un_numero,
            "qtd_40hc": cotacao.qtd_40hc,
            "qtd_20dry": cotacao.qtd_20dry,
            "valor_mercadoria_usd": cotacao.valor_mercadoria_usd,
            "moeda_mercadoria": svc.moeda_do_processo(cotacao.processo),
            "volumes": [
                {"comprimento": v.comprimento, "largura": v.largura, "altura": v.altura, "peso": v.peso}
                for v in cotacao.volumes
            ],
        },
    })


@comex_bp.route("/api/cotacao-fornecedor/<token>", methods=["POST"])
def api_cotacao_publica_submeter(token):
    cotacao = svc.obter_cotacao_por_token(token)
    if not cotacao:
        return jsonify({"error": "Link inválido ou expirado."}), 404
    payload = request.get_json(silent=True) or {}
    try:
        svc.submeter_cotacao_publica(cotacao, payload)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": "Cotação enviada com sucesso. Obrigado!"})


# ── Embarque com mais de uma PO (comex_embarque_service) ──────────────
def _embarque_payload(principal: ComexProcesso) -> dict:
    motivo = comex_embarque_service._motivo_principal(principal)
    return {
        "pos": comex_embarque_service.resumo_pos(principal),
        "subtotal_usd": comex_embarque_service.subtotal_embarque(principal),
        "moeda": svc.moeda_do_processo(principal),
        "editavel": motivo is None,
        "motivo": motivo,
        "candidatas": [] if motivo else [
            {"id": p.id, "id_op": p.id_op, "po_numero": p.po_numero, "cod_ordem_compra": p.cod_ordem_compra,
             "valor_usd": svc.subtotal_itens_po(p)}
            for p in comex_embarque_service.candidatas(principal)
        ],
    }


@comex_bp.route("/api/comex/processos/<int:processo_id>/embarque")
@permission_required(PERMISSION)
def api_embarque(processo_id):
    processo = ComexProcesso.query.get(processo_id)
    if not processo:
        return jsonify({"error": "Processo não encontrado."}), 404
    return jsonify(_embarque_payload(processo))


@comex_bp.route("/api/comex/processos/<int:processo_id>/embarque/pos", methods=["POST"])
@comex_bp.route("/api/comex/processos/<int:processo_id>/embarque/pos/<int:outro_id>/remover", methods=["POST"])
@permission_required(PERMISSION)
def api_alterar_embarque(processo_id, outro_id=None):
    """Inclui (sem `outro_id`, com `processo_id` no corpo) ou remove uma PO
    do embarque. 409 = ja' ha' cotacao gerada; a tela confirma e repete com
    `confirmar`."""
    principal = ComexProcesso.query.get(processo_id)
    payload = request.get_json(silent=True) or {}
    outro = ComexProcesso.query.get(outro_id or payload.get("processo_id") or 0)
    if not principal or not outro:
        return jsonify({"error": "Processo não encontrado."}), 404
    usuario = session.get("username", "desconhecido")
    acao = comex_embarque_service.remover_po if outro_id else comex_embarque_service.incluir_po
    try:
        acao(principal, outro, usuario, confirmar=bool(payload.get("confirmar")))
    except comex_embarque_service.ConfirmacaoNecessaria as exc:
        return jsonify({"error": str(exc), "confirmar": True}), 409
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": "PO removida do embarque." if outro_id else "PO incluída no embarque.",
                    "embarque": _embarque_payload(principal), "processo": _processo_payload(principal)})
