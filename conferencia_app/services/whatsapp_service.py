"""Envio de WhatsApp via Meta Cloud API.

Mensagem que A EMPRESA inicia (aviso de coleta, lembrete) so' sai por
TEMPLATE aprovado no WhatsApp Manager: texto livre a Meta so' aceita
dentro da janela de 24 h depois que o cliente escreveu. Por isso os avisos
usam enviar_template_whatsapp; enviar_texto_whatsapp fica para resposta
dentro da janela.

Configuracao (variaveis de ambiente no WSGI, nunca no git):
WHATSAPP_FOB_ENABLED, WHATSAPP_META_ACCESS_TOKEN (token permanente de
usuario do sistema), WHATSAPP_META_PHONE_NUMBER_ID, WHATSAPP_META_API_VERSION,
WHATSAPP_DEFAULT_COUNTRY_CODE, WHATSAPP_TIMEOUT_SECONDS.
"""
from __future__ import annotations

import re
from typing import Any

import requests
from flask import current_app


def _somente_digitos(valor: str | None) -> str:
    return "".join(ch for ch in str(valor or "") if ch.isdigit())


def _normalizar_destino(destino: str | None) -> str:
    numero = _somente_digitos(destino)
    if not numero:
        return ""
    ddd_padrao = str(current_app.config.get("WHATSAPP_DEFAULT_COUNTRY_CODE", "55") or "55").strip()
    ddd_padrao = _somente_digitos(ddd_padrao) or "55"
    if not numero.startswith(ddd_padrao):
        numero = ddd_padrao + numero
    return numero


def _parametro(valor) -> str:
    """Regra da Meta para campo de template: sem quebra de linha, sem tab,
    no maximo 4 espacos seguidos e nunca vazio."""
    texto = re.sub(r"[\r\n\t]+", " ", str(valor if valor is not None else "")).strip()
    texto = re.sub(r" {4,}", "   ", texto)
    return texto[:1000] or "-"


def _enviar(destino: str, corpo: dict, *, contexto: str) -> dict[str, Any]:
    """Validacoes comuns + POST. Retorna sucesso, status_code, provider_id,
    destino, erro (ou ignorado + motivo)."""
    app = current_app._get_current_object()

    if not app.config.get("WHATSAPP_FOB_ENABLED", False):
        return {"sucesso": False, "ignorado": True, "motivo": "WhatsApp desligado (WHATSAPP_FOB_ENABLED=0)."}

    provider = str(app.config.get("WHATSAPP_PROVIDER", "META_CLOUD") or "META_CLOUD").strip().upper()
    if provider != "META_CLOUD":
        return {"sucesso": False, "ignorado": True, "motivo": f"Provider nao suportado: {provider}"}

    token = str(app.config.get("WHATSAPP_META_ACCESS_TOKEN") or "").strip()
    phone_number_id = str(app.config.get("WHATSAPP_META_PHONE_NUMBER_ID") or "").strip()
    api_version = str(app.config.get("WHATSAPP_META_API_VERSION") or "v21.0").strip()
    timeout = int(app.config.get("WHATSAPP_TIMEOUT_SECONDS", 15))

    if not token or not phone_number_id:
        return {"sucesso": False, "ignorado": True,
                "motivo": "Token/Phone number ID nao configurados (WHATSAPP_META_ACCESS_TOKEN/WHATSAPP_META_PHONE_NUMBER_ID)."}

    destino_norm = _normalizar_destino(destino)
    if not destino_norm:
        return {"sucesso": False, "ignorado": True, "motivo": "Sem telefone de destino."}

    url = f"https://graph.facebook.com/{api_version}/{phone_number_id}/messages"
    payload = {"messaging_product": "whatsapp", "to": destino_norm, **corpo}
    try:
        resp = requests.post(url, headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                             json=payload, timeout=timeout)
        data = resp.json() if resp.content else {}
    except Exception as exc:  # noqa: BLE001 - WhatsApp nunca derruba o fluxo do e-mail
        app.logger.warning("WhatsApp: falha de transporte em %s: %s", contexto or "envio", exc)
        return {"sucesso": False, "destino": destino_norm, "erro": f"Falha de conexão com a Meta: {exc}"}

    if not resp.ok:
        erro = (data.get("error") or {}) if isinstance(data, dict) else {}
        detalhe = erro.get("error_data", {}).get("details") if isinstance(erro.get("error_data"), dict) else None
        mensagem = " - ".join(str(x) for x in (erro.get("code"), erro.get("message"), detalhe) if x) or str(data)[:300]
        app.logger.warning("WhatsApp: falha %s em %s -> %s", resp.status_code, contexto or "envio", data)
        return {"sucesso": False, "status_code": resp.status_code, "destino": destino_norm, "erro": mensagem[:500]}

    msgs = data.get("messages") if isinstance(data, dict) else None
    provider_id = msgs[0].get("id") if isinstance(msgs, list) and msgs else None
    app.logger.info("WhatsApp: enviado em %s para %s (msg_id=%s)", contexto or "envio", destino_norm, provider_id or "-")
    return {"sucesso": True, "status_code": resp.status_code, "provider": provider, "provider_id": provider_id,
            "destino": destino_norm}


def enviar_template_whatsapp(destino: str, template: str, parametros: list, *, idioma: str = "pt_BR",
                             contexto: str = "") -> dict[str, Any]:
    """Template aprovado no WhatsApp Manager. `parametros` preenche {{1}},
    {{2}}... do corpo, na ordem."""
    nome = str(template or "").strip()
    if not nome:
        return {"sucesso": False, "ignorado": True, "motivo": "Template nao configurado."}
    corpo = {
        "type": "template",
        "template": {
            "name": nome,
            "language": {"code": str(idioma or "pt_BR").strip()},
            "components": [{"type": "body", "parameters": [{"type": "text", "text": _parametro(p)} for p in parametros]}],
        },
    }
    return _enviar(destino, corpo, contexto=contexto)


def enviar_texto_whatsapp(destino: str, mensagem: str, *, contexto: str = "") -> dict[str, Any]:
    """Texto livre: so' entrega se o cliente escreveu nas ultimas 24 h."""
    texto = str(mensagem or "").strip()
    if not texto:
        return {"sucesso": False, "ignorado": True, "motivo": "Mensagem vazia."}
    return _enviar(destino, {"type": "text", "text": {"preview_url": False, "body": texto}}, contexto=contexto)
