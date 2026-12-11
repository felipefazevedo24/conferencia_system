"""Rotas HTTP para envio de NF-e por e-mail ao destinatario."""
from __future__ import annotations

from datetime import datetime, timedelta

from flask import Blueprint, current_app, jsonify, render_template, request, session
from sqlalchemy import desc, or_

from ..auth import roles_required
from ..extensions import db
from ..models import EmailEntradaChapa, EmailNFEnviado
from ..services.nfe_email_service import (
    PREFIXO_ORIGEM_AVISO,
    enviar_nfe_por_email,
    filtro_envio_nfe,
    regras_cfop,
    resolver_destinatario,
)
from .comex_routes import _cc_comex
from ..services.erp_nfe_emitidas_service import buscar_email_cadastro_erp, listar_nfes_emitidas_erp, normalizar_data_minima

nfe_email_bp = Blueprint("nfe_email", __name__)




def _whatsapp_por_log(ids: list[int]) -> dict[int, dict]:
    """Ultimo WhatsApp de cada log de e-mail (aviso/lembrete de coleta FOB)."""
    from ..models import WhatsAppEnvio
    if not ids:
        return {}
    resultado: dict[int, dict] = {}
    for w in WhatsAppEnvio.query.filter(WhatsAppEnvio.email_log_id.in_(ids)).order_by(WhatsAppEnvio.id).all():
        resultado[w.email_log_id] = {"status": w.status, "destino": w.destino, "destino_real": w.destino_real,
                                     "modo_teste": w.modo_teste, "motivo": w.motivo}
    return resultado

@nfe_email_bp.route("/api/nfe/email/destinatario-sugerido", methods=["POST"])
@roles_required("Fiscal", "Admin", "Conferente")
def api_nfe_email_destinatario_sugerido():
    payload = request.get_json(silent=True) or {}
    numero_nf = str(payload.get("numero_nf") or "").strip()
    chave = str(payload.get("chave") or "").strip()
    override_email = str(payload.get("email") or "").strip() or None
    if not numero_nf and not chave:
        return jsonify({"error": "Informe numero_nf ou chave."}), 400
    dados = resolver_destinatario(numero_nf, chave=chave or None, override_email=override_email)
    dados["modo_teste"] = bool(current_app.config.get("NFE_EMAIL_MODO_TESTE", True))
    dados["destino_teste"] = current_app.config.get("NFE_EMAIL_TESTE_DESTINO") if dados["modo_teste"] else None
    return jsonify(dados)


@nfe_email_bp.route("/api/nfe/email/enviar", methods=["POST"])
@roles_required("Fiscal", "Admin")
def api_nfe_email_enviar():
    payload = request.get_json(silent=True) or {}
    numero_nf = str(payload.get("numero_nf") or "").strip()
    chave = str(payload.get("chave") or "").strip() or None
    override_email = str(payload.get("email") or "").strip() or None
    cc_raw = payload.get("cc") or []
    if isinstance(cc_raw, str):
        cc_emails = [e.strip() for e in cc_raw.split(",") if e.strip()]
    elif isinstance(cc_raw, list):
        cc_emails = [str(e).strip() for e in cc_raw if str(e).strip()]
    else:
        cc_emails = []
    if not numero_nf:
        return jsonify({"error": "numero_nf e obrigatorio."}), 400

    conferencia_id = payload.get("conferencia_id")
    faturamento_id = payload.get("faturamento_id")
    try:
        conferencia_id = int(conferencia_id) if conferencia_id else None
    except (TypeError, ValueError):
        conferencia_id = None
    try:
        faturamento_id = int(faturamento_id) if faturamento_id else None
    except (TypeError, ValueError):
        faturamento_id = None

    resultado = enviar_nfe_por_email(
        numero_nf=numero_nf,
        chave=chave,
        override_email=override_email,
        cc_emails=cc_emails or None,
        disparado_por=session.get("username", "sistema"),
        origem="Manual",
        conferencia_id=conferencia_id,
        faturamento_id=faturamento_id,
    )
    code = 200 if resultado.get("sucesso") else 400
    return jsonify(resultado), code


def _tipo_envio(origem: str | None) -> tuple[str, str]:
    """(chave, rotulo) do tipo de e-mail a partir da origem gravada no log."""
    origem = origem or ""
    if not origem.startswith(PREFIXO_ORIGEM_AVISO):
        return "nfe", "NF-e"
    if origem.endswith("-Lembrete"):
        return "lembrete", "Lembrete de coleta"
    if origem.endswith("-SaiuEntrega"):
        return "saiu_entrega", "Saiu para entrega"
    modalidade = origem[len(PREFIXO_ORIGEM_AVISO):] or "FOB"
    return "aviso_romaneio", f"Aviso de romaneio {modalidade}"


def _iso(valor):
    return valor.isoformat() if valor else None


@nfe_email_bp.route("/api/nfe/email/historico", methods=["GET"])
@roles_required("Fiscal", "Admin", "Conferente")
def api_nfe_email_historico():
    """Todo e-mail ligado a NF: NF-e, avisos do romaneio e aviso de chapas."""
    texto = (request.args.get("q") or request.args.get("numero_nf") or "").strip()
    status = (request.args.get("status") or "").strip()
    tipo = (request.args.get("tipo") or "").strip()
    data_de = (request.args.get("data_de") or "").strip()
    data_ate = (request.args.get("data_ate") or "").strip()
    limite = request.args.get("limit", type=int) or 300
    limite = max(1, min(limite, 1000))

    def _periodo(coluna):
        filtros = []
        try:
            if data_de:
                filtros.append(coluna >= datetime.strptime(data_de, "%Y-%m-%d"))
            if data_ate:
                filtros.append(coluna < datetime.strptime(data_ate, "%Y-%m-%d") + timedelta(days=1))
        except ValueError:
            pass
        return filtros

    registros: list[dict] = []

    if tipo != "chapa":
        q = EmailNFEnviado.query.filter(*_periodo(EmailNFEnviado.criado_em))
        if texto:
            like = f"%{texto}%"
            q = q.filter(or_(
                EmailNFEnviado.numero_nf.ilike(like),
                EmailNFEnviado.destinatario_nome.ilike(like),
                EmailNFEnviado.destinatario_email.ilike(like),
                EmailNFEnviado.cc_emails.ilike(like),
            ))
        if status:
            q = q.filter(EmailNFEnviado.status == status)
        if tipo == "nfe":
            q = q.filter(filtro_envio_nfe())
        elif tipo == "lembrete":
            q = q.filter(EmailNFEnviado.origem.like("%-Lembrete"))
        elif tipo == "saiu_entrega":
            q = q.filter(EmailNFEnviado.origem.like("%-SaiuEntrega"))
        elif tipo == "aviso_romaneio":
            q = q.filter(
                EmailNFEnviado.origem.like(f"{PREFIXO_ORIGEM_AVISO}%"),
                ~EmailNFEnviado.origem.like("%-%"),
            )
        linhas_email = q.order_by(desc(EmailNFEnviado.criado_em)).limit(limite).all()
        whats = _whatsapp_por_log([r.id for r in linhas_email])
        for r in linhas_email:
            chave_tipo, rotulo = _tipo_envio(r.origem)
            registros.append({
                "id": r.id,
                "tipo": chave_tipo,
                "tipo_label": rotulo,
                "numero_nf": r.numero_nf,
                "chave_acesso": r.chave_acesso,
                "destinatario_email": r.destinatario_email,
                "destinatario_nome": r.destinatario_nome,
                "destinatario_cnpj": r.destinatario_cnpj,
                "cc_emails": r.cc_emails,
                "assunto": r.assunto,
                "fonte_email": r.fonte_email,
                "origem": r.origem,
                "status": r.status,
                "tentativas": r.tentativas,
                "erro_mensagem": r.erro_mensagem,
                "anexou_xml": r.anexou_xml,
                "anexou_pdf": r.anexou_pdf,
                "disparado_por": r.disparado_por,
                "criado_em": _iso(r.criado_em),
                "enviado_em": _iso(r.enviado_em),
                "pode_reenviar": chave_tipo == "nfe",
                "whatsapp": whats.get(r.id),
            })

    if tipo in ("", "chapa"):
        q = EmailEntradaChapa.query.filter(*_periodo(EmailEntradaChapa.criado_em))
        if texto:
            like = f"%{texto}%"
            q = q.filter(or_(
                EmailEntradaChapa.numero_nota.ilike(like),
                EmailEntradaChapa.numero_ar.ilike(like),
                EmailEntradaChapa.parceiro_nome.ilike(like),
                EmailEntradaChapa.destinatarios.ilike(like),
            ))
        if status:
            q = q.filter(EmailEntradaChapa.status == status)
        for r in q.order_by(desc(EmailEntradaChapa.criado_em)).limit(limite).all():
            registros.append({
                "id": r.id,
                "tipo": "chapa",
                "tipo_label": "Aviso de chapas",
                "numero_nf": r.numero_nota,
                "chave_acesso": r.chave_acesso,
                # O log do aviso guarda Para + CC juntos numa coluna so.
                "destinatario_email": r.destinatarios,
                "destinatario_nome": r.parceiro_nome,
                "destinatario_cnpj": None,
                "cc_emails": None,
                "assunto": r.assunto,
                "fonte_email": None,
                "origem": r.origem,
                "status": r.status,
                "tentativas": r.tentativas,
                "erro_mensagem": r.erro_mensagem,
                "anexou_xml": False,
                "anexou_pdf": False,
                "disparado_por": r.disparado_por,
                "criado_em": _iso(r.criado_em),
                "enviado_em": _iso(r.enviado_em),
                "numero_ar": r.numero_ar,
                "cfops": r.cfops,
                "pode_reenviar": False,
            })

    registros.sort(key=lambda r: r["criado_em"] or "", reverse=True)
    registros = registros[:limite]
    resumo = {"total": len(registros), "Enviado": 0, "Pendente": 0, "Falha": 0, "AguardandoManual": 0}
    for r in registros:
        if r["status"] in resumo:
            resumo[r["status"]] += 1
    return jsonify({"registros": registros, "resumo": resumo})


@nfe_email_bp.route("/api/nfe/email/<int:log_id>/reenviar", methods=["POST"])
@roles_required("Fiscal", "Admin")
def api_nfe_email_reenviar(log_id: int):
    log = db.session.get(EmailNFEnviado, log_id)
    if not log:
        return jsonify({"error": "Registro nao encontrado."}), 404
    # Reenviar um aviso de romaneio mandava a NF-e no lugar do aviso.
    if _tipo_envio(log.origem)[0] != "nfe":
        return jsonify({"sucesso": False, "erro": "Reenvio disponível só para e-mail de NF-e."}), 400
    resultado = enviar_nfe_por_email(
        numero_nf=log.numero_nf,
        chave=log.chave_acesso,
        override_email=log.destinatario_email or None,
        cc_emails=[e.strip() for e in (log.cc_emails or "").split(",") if e.strip()] or None,
        disparado_por=session.get("username", "sistema"),
        origem="Reenvio",
        conferencia_id=log.conferencia_id,
        faturamento_id=log.faturamento_id,
    )
    code = 200 if resultado.get("sucesso") else 400
    return jsonify(resultado), code


@nfe_email_bp.route("/api/nfe/email/config", methods=["GET", "POST"])
@roles_required("Admin")
def api_nfe_email_config():
    from ..services.nfe_email_config_store import salvar_persistido

    if request.method == "POST":
        payload = request.get_json(silent=True) or {}
        parcial: dict = {}
        if "modo_teste" in payload:
            parcial["NFE_EMAIL_MODO_TESTE"] = bool(payload["modo_teste"])
        if "destino_teste" in payload:
            parcial["NFE_EMAIL_TESTE_DESTINO"] = str(payload["destino_teste"] or "").strip()
        if "auto_no_faturamento" in payload:
            parcial["NFE_EMAIL_AUTO_NO_FATURAMENTO"] = bool(payload["auto_no_faturamento"])
        if "auto_enabled" in payload:
            parcial["NFE_EMAIL_AUTO_ENABLED"] = bool(payload["auto_enabled"])
        if "auto_desde" in payload:
            parcial["NFE_EMAIL_AUTO_DESDE"] = normalizar_data_minima(str(payload["auto_desde"] or "").strip())
        if "cc" in payload:
            valor = payload["cc"]
            if isinstance(valor, list):
                valor = ", ".join([str(e).strip() for e in valor if str(e).strip()])
            parcial["NFE_EMAIL_CC"] = str(valor or "").strip()
        if "poll_intervalo" in payload:
            try:
                parcial["NFE_EMAIL_POLL_INTERVAL_SECONDS"] = int(payload["poll_intervalo"])
            except (TypeError, ValueError):
                pass
        if "smtp_timeout" in payload:
            try:
                parcial["MAIL_SMTP_TIMEOUT"] = max(1, int(payload["smtp_timeout"]))
            except (TypeError, ValueError):
                pass
        if "cfops_especiais" in payload:
            valor = payload["cfops_especiais"]
            if isinstance(valor, list):
                valor = ", ".join([str(c).strip() for c in valor if str(c).strip()])
            # Mantem apenas digitos por CFOP (CFOPs sao 4 digitos)
            import re as _re
            cfops = [
                c for c in _re.split(r"[,;\s]+", str(valor or ""))
                if c and c.strip().isdigit()
            ]
            parcial["NFE_EMAIL_CFOPS_ESPECIAIS"] = ", ".join(cfops)
        if "destinatarios_especiais" in payload:
            valor = payload["destinatarios_especiais"]
            if isinstance(valor, list):
                valor = ", ".join([str(e).strip() for e in valor if str(e).strip()])
            parcial["NFE_EMAIL_DESTINATARIOS_ESPECIAIS"] = str(valor or "").strip()
        if "regras_cfop" in payload:
            regras = regras_cfop({"NFE_EMAIL_REGRAS_CFOP": payload["regras_cfop"] or []})
            for i, regra in enumerate(regras, start=1):
                nome = regra["nome"] or f"Regra {i}"
                if not regra["cfops"]:
                    return jsonify({"error": f"{nome}: informe ao menos um CFOP."}), 400
                if not regra["emails"]:
                    return jsonify({"error": f"{nome}: informe ao menos um e-mail."}), 400
            parcial["NFE_EMAIL_REGRAS_CFOP"] = regras
        if "entrada_chapa_enabled" in payload:
            parcial["ENTRADA_CHAPA_EMAIL_ENABLED"] = bool(payload["entrada_chapa_enabled"])
        if "entrada_chapa_destinatarios" in payload:
            valor = payload["entrada_chapa_destinatarios"]
            if isinstance(valor, list):
                valor = ", ".join([str(e).strip() for e in valor if str(e).strip()])
            parcial["ENTRADA_CHAPA_EMAIL_DESTINATARIOS"] = str(valor or "").strip()
        if "entrada_chapa_cc" in payload:
            valor = payload["entrada_chapa_cc"]
            if isinstance(valor, list):
                valor = ", ".join([str(e).strip() for e in valor if str(e).strip()])
            parcial["ENTRADA_CHAPA_EMAIL_CC"] = str(valor or "").strip()
        if "entrada_chapa_cfops" in payload:
            valor = payload["entrada_chapa_cfops"]
            if isinstance(valor, list):
                valor = ", ".join([str(c).strip() for c in valor if str(c).strip()])
            parcial["ENTRADA_CHAPA_CFOPS"] = str(valor or "").strip()
        if "entrada_chapa_controles" in payload:
            valor = payload["entrada_chapa_controles"]
            if isinstance(valor, list):
                valor = ", ".join([str(c).strip() for c in valor if str(c).strip()])
            parcial["ENTRADA_CHAPA_CONTROLE_LOTE_VALORES"] = str(valor or "").strip()
        if "comex_cc" in payload:
            valor = payload["comex_cc"]
            if isinstance(valor, list):
                valor = ", ".join([str(e).strip() for e in valor if str(e).strip()])
            parcial["COMEX_EMAIL_CC"] = str(valor or "").strip()
        salvar_persistido(parcial)

        # Se ligou/desligou auto_enabled, garante que o scheduler esta na situacao correta
        from ..services.nfe_email_scheduler import iniciar_scheduler, parar_scheduler
        if current_app.config.get("NFE_EMAIL_AUTO_ENABLED"):
            iniciar_scheduler(current_app._get_current_object())
        else:
            parar_scheduler()

        if parcial.get("ENTRADA_CHAPA_EMAIL_ENABLED"):
            try:
                from ..services.entrada_chapa_email_service import executar_varredura_entradas_chapa
                executar_varredura_entradas_chapa(usuario=session.get("username", "Sistema"), origem="Config")
            except Exception:
                current_app.logger.exception("Falha ao executar varredura de aviso de chapas apos salvar config")

    # Lê sempre do disco para evitar divergência entre workers (cada worker tem seu
    # próprio app.config em memória; sem isso, o worker que não salvou devolve valores
    # desatualizados logo após um POST de outro worker).
    from ..services.nfe_email_config_store import carregar_persistido
    carregar_persistido()  # sincroniza app.config deste worker com o JSON em disco

    return jsonify({
        "modo_teste": bool(current_app.config.get("NFE_EMAIL_MODO_TESTE", False)),
        "destino_teste": current_app.config.get("NFE_EMAIL_TESTE_DESTINO"),
        "auto_no_faturamento": bool(current_app.config.get("NFE_EMAIL_AUTO_NO_FATURAMENTO", True)),
        "auto_enabled": bool(current_app.config.get("NFE_EMAIL_AUTO_ENABLED", True)),
        "auto_desde": normalizar_data_minima(current_app.config.get("NFE_EMAIL_AUTO_DESDE")),
        "cc": current_app.config.get("NFE_EMAIL_CC", ""),
        "poll_intervalo": int(current_app.config.get("NFE_EMAIL_POLL_INTERVAL_SECONDS", 300)),
        "smtp_timeout": int(current_app.config.get("MAIL_SMTP_TIMEOUT") or 90),
        "cfops_especiais": current_app.config.get("NFE_EMAIL_CFOPS_ESPECIAIS", ""),
        "destinatarios_especiais": current_app.config.get("NFE_EMAIL_DESTINATARIOS_ESPECIAIS", ""),
        "regras_cfop": regras_cfop(current_app.config),
        "entrada_chapa_enabled": bool(current_app.config.get("ENTRADA_CHAPA_EMAIL_ENABLED", True)),
        "entrada_chapa_destinatarios": current_app.config.get("ENTRADA_CHAPA_EMAIL_DESTINATARIOS", ""),
        "entrada_chapa_cc": current_app.config.get("ENTRADA_CHAPA_EMAIL_CC", ""),
        "entrada_chapa_cfops": current_app.config.get("ENTRADA_CHAPA_CFOPS", "1901,1915,1924"),
        "entrada_chapa_controles": current_app.config.get("ENTRADA_CHAPA_CONTROLE_LOTE_VALORES", "1,3"),
        "comex_cc": ", ".join(_cc_comex()),
    })


@nfe_email_bp.route("/api/nfe/email/scheduler/status", methods=["GET"])
@roles_required("Admin", "Fiscal")
def api_nfe_email_scheduler_status():
    from ..services.nfe_email_scheduler import status_scheduler
    return jsonify(status_scheduler())


@nfe_email_bp.route("/api/nfe/email/scheduler/run-now", methods=["POST"])
@roles_required("Admin")
def api_nfe_email_scheduler_run_now():
    from ..services.nfe_email_scheduler import executar_ciclo
    resumo = executar_ciclo(current_app._get_current_object())
    return jsonify(resumo)


@nfe_email_bp.route("/api/nfe/email/entrada-chapa/run-now", methods=["POST"])
@roles_required("Admin")
def api_entrada_chapa_run_now():
    from ..services.entrada_chapa_email_service import executar_varredura_entradas_chapa
    resumo = executar_varredura_entradas_chapa(usuario=session.get("username", "Sistema"), origem="Manual")
    return jsonify({"ok": True, **resumo})


@nfe_email_bp.route("/faturamento/emails-nfe", methods=["GET"])
@roles_required("Fiscal", "Admin", "Conferente")
def pagina_emails_nfe():
    from ..services.nfe_email_config_store import carregar_persistido
    carregar_persistido()
    return render_template(
        "emails_nfe.html",
        modo_teste=bool(current_app.config.get("NFE_EMAIL_MODO_TESTE", True)),
        destino_teste=current_app.config.get("NFE_EMAIL_TESTE_DESTINO") or "",
    )


@nfe_email_bp.route("/api/nfe/email/emitidas", methods=["GET"])
@roles_required("Fiscal", "Admin", "Conferente")
def api_nfe_email_emitidas():
    """Lista NFs emitidas no ERP a partir de 13/05/2026.

    Para cada NF retorna numero, chave, destinatario e e-mail sugerido (GRV/Postgres)
    e se ja foi enviado por e-mail. O XML NAO e baixado aqui (performance);
    isso acontece no clique de "Enviar".
    """
    data_inicial = (request.args.get("data_inicial") or "").strip()
    if not data_inicial:
        data_inicial = "2026-05-13"

    # Valida data
    try:
        datetime.strptime(data_inicial, "%Y-%m-%d")
    except ValueError:
        return jsonify({"error": "data_inicial invalida (use YYYY-MM-DD)."}), 400
    data_inicial = normalizar_data_minima(data_inicial)

    try:
        documentos = listar_nfes_emitidas_erp(data_inicial)
    except Exception as exc:
        current_app.logger.exception("Falha ao consultar NF-e emitidas no ERP")
        return jsonify({"error": f"Falha ao consultar ERP bridge: {exc}"}), 502

    # Historico ja registrado (para marcar "ja enviado")
    enviados = {
        row.numero_nf: row
        for row in (
            EmailNFEnviado.query
            .filter(EmailNFEnviado.status == "Enviado", filtro_envio_nfe())
            .order_by(desc(EmailNFEnviado.enviado_em))
            .all()
        )
    }
    # NFs aguardando e-mail manual (origem Auto sem e-mail encontrado)
    pendentes_manual = {
        row.numero_nf: row
        for row in (
            EmailNFEnviado.query
            .filter(EmailNFEnviado.status == "AguardandoManual", filtro_envio_nfe())
            .order_by(desc(EmailNFEnviado.criado_em))
            .all()
        )
    }

    resultado = []
    import re as _re
    cache_email_cnpj: dict[str, dict] = {}

    def _somente_digitos(valor):
        return _re.sub(r"\D", "", str(valor or ""))

    for doc in documentos:
        chave = str(doc.get("chave") or "").strip()
        numero = str(doc.get("numero") or "").strip()
        if not chave or not numero:
            continue
        emitido_em = doc.get("emitido_em") or ""
        if emitido_em and emitido_em[:10] < data_inicial:
            continue

        cnpj_dest = _somente_digitos(doc.get("dest_cnpj"))
        nome_dest = str(doc.get("dest_nome") or "").strip()

        sugestao_email = ""
        sugestao_fonte = ""
        if cnpj_dest:
            if cnpj_dest not in cache_email_cnpj:
                cache_email_cnpj[cnpj_dest] = buscar_email_cadastro_erp(cnpj_dest)
            hit = cache_email_cnpj.get(cnpj_dest) or {}
            if hit.get("email"):
                sugestao_email = hit["email"]
                sugestao_fonte = "GRVPostgres"

        envio = enviados.get(numero)
        aguardando = pendentes_manual.get(numero) if not envio else None
        resultado.append({
            "numero": numero,
            "chave": chave,
            "emitido_em": emitido_em,
            "valor_total": doc.get("valor"),
            "emit_nome": doc.get("emit_nome") or "COLUMBIA MACHINE BRASIL",
            "dest_nome": nome_dest,
            "dest_cnpj": cnpj_dest,
            "autorizada": bool(doc.get("autorizada")),
            "tem_xml": bool(doc.get("xml_len")),
            "tem_pdf": bool(doc.get("pdf_len")),
            "status_nfe": doc.get("nfe_desc_status") or doc.get("nfe_cod_status") or "",
            "email_sugerido": sugestao_email,
            "fonte_sugestao": sugestao_fonte,
            "ja_enviado": bool(envio),
            "aguardando_manual": bool(aguardando),
            "ultimo_envio_em": envio.enviado_em.isoformat() if (envio and envio.enviado_em) else None,
            "ultimo_envio_para": envio.destinatario_email if envio else None,
        })

    resultado.sort(key=lambda r: r["emitido_em"] or "", reverse=True)
    return jsonify({
        "data_inicial": data_inicial,
        "total": len(resultado),
        "notas": resultado,
    })
