"""Dados da nossa empresa (Configuração > Dados da empresa).

Uma linha só em EmpresaDados. Enquanto ninguém salvar, `dados()` devolve o
padrão que estava fixo no romaneio, para nada mudar até a primeira edição."""
from __future__ import annotations

import re

from flask import current_app

from ..extensions import db
from ..models import EmpresaDados
from ..tempo import agora_br
from . import cadastro_workflow_service as cad_svc

CAMPOS = (
    "razao_social", "nome_fantasia", "cnpj", "inscricao_estadual", "endereco",
    "municipio", "uf", "cep", "telefone", "email_logistica", "email_fiscal",
)

_PADRAO = {
    "razao_social": "COLUMBIA MACHINE BRASIL",
    "endereco": "RUA CARLOS ROBERTO PRATAVIEIRA, 600 - JD. NOVA EUROPA - HORTOLÂNDIA BRAZIL - SP",
    "email_logistica": "logistica@colmac.com",
    "email_fiscal": "fiscal@colmac.com",
}

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _registro() -> EmpresaDados | None:
    return EmpresaDados.query.order_by(EmpresaDados.id).first()


def configurado() -> bool:
    return _registro() is not None


def dados() -> dict:
    """Valores atuais; sem cadastro salvo, o padrão antigo."""
    reg = _registro()
    if reg:
        out = {c: getattr(reg, c) or "" for c in CAMPOS}
        out["atualizado_por"] = reg.atualizado_por or ""
        out["atualizado_em"] = reg.atualizado_em.strftime("%d/%m/%Y %H:%M") if reg.atualizado_em else ""
        return out
    out = {c: _PADRAO.get(c, "") for c in CAMPOS}
    out["cnpj"] = cad_svc.normalizar_documento(current_app.config.get("EMPRESA_CNPJ", ""))
    out["atualizado_por"] = ""
    out["atualizado_em"] = ""
    return out


def salvar(payload: dict, usuario: str) -> dict:
    limpo = {c: str(payload.get(c) or "").strip() for c in CAMPOS}
    limpo["cnpj"] = cad_svc.normalizar_documento(limpo["cnpj"])
    limpo["uf"] = limpo["uf"].upper()
    limpo["cep"] = re.sub(r"\D", "", limpo["cep"])
    if limpo["cep"]:
        limpo["cep"] = f"{limpo['cep'][:5]}-{limpo['cep'][5:8]}"

    if not limpo["razao_social"]:
        raise ValueError("Informe a razão social.")
    if not cad_svc.cnpj_valido(limpo["cnpj"]):
        raise ValueError("Informe um CNPJ válido com 14 dígitos.")
    if not limpo["endereco"]:
        raise ValueError("Informe o endereço.")
    if limpo["uf"] and len(limpo["uf"]) != 2:
        raise ValueError("A UF tem 2 letras. Ex.: SP")
    if limpo["cep"] and len(limpo["cep"]) != 9:
        raise ValueError("O CEP tem 8 números. Ex.: 13184-000")
    for campo, nome in (("email_logistica", "logística"), ("email_fiscal", "fiscal")):
        if limpo[campo] and not _EMAIL.match(limpo[campo]):
            raise ValueError(f"O e-mail da {nome} não parece válido.")

    reg = _registro() or EmpresaDados()
    for c, v in limpo.items():
        setattr(reg, c, v)
    reg.atualizado_por = usuario
    reg.atualizado_em = agora_br()
    db.session.add(reg)
    db.session.commit()
    return dados()


def buscar_pelo_cnpj(cnpj: str) -> dict:
    """Cartão CNPJ (BrasilAPI) só nos campos desta tela. Não grava."""
    cartao = cad_svc.consultar_cartao_cnpj(cnpj)
    return {
        "razao_social": cartao.get("razao_social") or "",
        "nome_fantasia": cartao.get("nome_fantasia") or "",
        "cnpj": cad_svc.normalizar_documento(cartao.get("documento") or cnpj),
        "inscricao_estadual": cartao.get("inscricao_estadual") or "",
        "endereco": cartao.get("endereco") or "",
        "municipio": cartao.get("municipio") or "",
        "uf": cartao.get("uf") or "",
        "cep": cartao.get("cep") or "",
        "telefone": cartao.get("telefone") or "",
    }
