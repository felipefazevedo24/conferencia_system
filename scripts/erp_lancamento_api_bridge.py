"""API bridge para o ERP Lancamento rodar em uma VM com acesso ao Postgres.

Uso local/VM:
    set ERP_BRIDGE_TOKEN=troque-por-um-token-forte
    set ERP_LANCAMENTO_PG_HOST=10.250.100.251
    set ERP_LANCAMENTO_PG_DB=CPS
    set ERP_LANCAMENTO_PG_USER=DevLeitura
    set ERP_LANCAMENTO_PG_PASSWORD=...
    python scripts/erp_lancamento_api_bridge.py

Endpoint:
    POST /api/erp/lancamentos
    Authorization: Bearer <ERP_BRIDGE_TOKEN>
"""
from __future__ import annotations

import base64
from contextlib import closing, nullcontext
import hashlib
import io
import os
import re
import sys
import threading
import time
import unicodedata
import zipfile
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from xml.etree import ElementTree as et

# Quando a bridge e executada direto por:
#   python .\scripts\erp_lancamento_api_bridge.py
# o Python coloca apenas a pasta scripts/ no sys.path. O bloco abaixo procura
# a raiz real do projeto e injeta antes dos imports de conferencia_app.
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.abspath(os.path.join(SCRIPT_DIR, os.pardir))
if not os.path.isdir(os.path.join(ROOT_DIR, "conferencia_app")):
    ROOT_DIR = os.getcwd()
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from flask import Blueprint, Flask, g, jsonify, request, session
import psycopg2  # type: ignore

from conferencia_app.bootstrap import initialize_database
from conferencia_app.config import Config
from conferencia_app.error_handlers import register_error_handlers
from conferencia_app.extensions import db, migrate
from conferencia_app.routes.auth_routes import auth_bp
from conferencia_app.routes.facilities_routes import facilities_bp


def _env(name: str, default: str = "") -> str:
    return str(os.environ.get(name, default) or "").strip()


def _env_int(name: str, default: str) -> int:
    try:
        return int(_env(name, default))
    except ValueError:
        return int(default)


def _config() -> dict[str, Any]:
    return {
        "host": _env("ERP_LANCAMENTO_PG_HOST"),
        "port": _env_int("ERP_LANCAMENTO_PG_PORT", "5432"),
        "database": _env("ERP_LANCAMENTO_PG_DB"),
        "user": _env("ERP_LANCAMENTO_PG_USER"),
        "password": os.environ.get("ERP_LANCAMENTO_PG_PASSWORD", ""),
        "table": _env("ERP_LANCAMENTO_PG_TABLE", "tcompras"),
        "connect_timeout": _env_int("ERP_BRIDGE_CONNECT_TIMEOUT", "15"),
        "token": os.environ.get("ERP_BRIDGE_TOKEN", ""),
    }


def _validar_table(table: str) -> str:
    table = str(table or "").strip()
    if not table.replace("_", "").isalnum():
        raise ValueError(f"Nome de tabela invalido: {table}")
    return table


_PRODUCAO_QUERY_SLOTS = threading.BoundedSemaphore(4)


def _conectar(cfg: dict[str, Any], *, readonly: bool = False):
    return psycopg2.connect(
        host=cfg["host"],
        port=cfg["port"],
        dbname=cfg["database"],
        user=cfg["user"],
        password=cfg["password"],
        connect_timeout=cfg["connect_timeout"],
        **({"options": "-c default_transaction_read_only=on -c statement_timeout=15000"} if readonly else {}),
    )


def _parse_data(valor: Any) -> date | None:
    if not valor:
        return None
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    texto = str(valor).strip()
    if not texto:
        return None
    return datetime.fromisoformat(texto[:10]).date()


def _iso_dt(valor: Any) -> str | None:
    if valor is None:
        return None
    if hasattr(valor, "isoformat"):
        return valor.isoformat()
    return str(valor)


def _normalizar_linhas_lancamento(rows: list[tuple[Any, ...]]) -> tuple[str, Any, str, str, str] | None:
    linhas_validas = [
        (
            str(row[0]).strip(),
            row[1],
            str(row[2] or "").strip(),
            str(row[3] or "").strip() if len(row) > 3 else "",
            str(row[4] or "").strip() if len(row) > 4 else "",
        )
        for row in rows
        if row and row[0] is not None and str(row[0]).strip()
    ]
    if not linhas_validas:
        return None

    chaves = {chv_nfe for _codigo, _dt_nf, chv_nfe, _cnpj, _nome in linhas_validas if chv_nfe}
    if len(chaves) == 1:
        return linhas_validas[0]

    # Fallback para bases antigas/linhas sem chave: so aceita se codigo e data tambem forem identicos.
    assinaturas = {(codigo, _iso_dt(dt_nf)) for codigo, dt_nf, _chv_nfe, _cnpj, _nome in linhas_validas}
    if not chaves and len(assinaturas) == 1:
        return linhas_validas[0]
    return None


PEDIDOS_SQL = """
    with pedidos(numero) as (
        select unnest(%s::text[])
    ),
    oc_base as (
        select
            oc.cod_empresa,
            oc.codigo,
            oc.cod_fornecedor,
            coalesce(nullif(oc.fornecedor, ''), f.nome, f.razao_social) as fornecedor,
            coalesce(nullif(oc.fornecedor_cnpj, ''), f.cgc) as fornecedor_cnpj,
            coalesce(nullif(oc.contato_fornecedor, ''), f.contato, f.nome_vendedor) as contato,
            coalesce(nullif(oc.fornecedor_telefone, ''), f.fone1, f.fone2) as telefone,
            f.e_mail as email,
            coalesce(nullif(oc.fornecedor_endeferco, ''), f.endereco) as logradouro,
            coalesce(nullif(oc.fornecedor_numero, ''), f.numero_imovel) as numero,
            coalesce(nullif(oc.fornecedor_complento, ''), f.endereco_complemento) as complemento,
            coalesce(nullif(oc.fornecedor_bairro, ''), f.bairro) as bairro,
            coalesce(nullif(oc.fornecedor_cidade, ''), f.cidade) as cidade,
            coalesce(nullif(oc.fornecedor_uf, ''), f.uf) as uf,
            coalesce(nullif(oc.fornecedor_cep, ''), f.cep) as cep,
            oc.prazo_entrega as observacoes
        from public.tord_com oc
        left join public.tfornece f
          on f.cod_empresa = oc.cod_empresa
         and f.codigo = oc.cod_fornecedor
        join pedidos p on p.numero = oc.codigo::text
    )
    select
        oc.codigo::text as ordem_compra,
        oc.cod_fornecedor,
        oc.fornecedor,
        item.cod_interno,
        item.descricao,
        greatest(coalesce(item.qtde_compra, item.qtde, 0) - coalesce(item.qtde_entregue, 0), 0) as pendente,
        coalesce(item.preco_unitario, 0) as preco_unitario,
        greatest(coalesce(item.qtde_compra, item.qtde, 0) - coalesce(item.qtde_entregue, 0), 0) * coalesce(item.preco_unitario, 0) as vl_pendente,
        coalesce(item.total, coalesce(item.qtde_compra, item.qtde, 0) * coalesce(item.preco_unitario, 0)) as total_item,
        oc.fornecedor_cnpj, oc.contato, oc.telefone, oc.email, oc.logradouro, oc.numero, oc.complemento,
        oc.bairro, oc.cidade, oc.uf, oc.cep, oc.observacoes,
        'CompraFornecedor' as tipo_pedido,
        'MaterialCompra' as classificacao_item,
        null::text as cfop_entrada_esperado,
        null::text as cfop_envio_origem,
        null::text as cod_os,
        null::text as cod_os_aux,
        null::text as cod_os_completo,
        null::text as grupo_serv_ter,
        null::text as sub_grupo_serv_ter,
        10 as ordem_tipo,
        item.item as ordem_item
    from oc_base oc
    join public.tord_aux item
      on item.cod_empresa = oc.cod_empresa
     and item.cod_ord_compra = oc.codigo

    union all

    select
        oc.codigo::text as ordem_compra,
        oc.cod_fornecedor,
        oc.fornecedor,
        mat.cod_interno,
        mat.produto as descricao,
        coalesce(mat.qtde, 0) as pendente,
        0::double precision as preco_unitario,
        0::double precision as vl_pendente,
        0::double precision as total_item,
        oc.fornecedor_cnpj, oc.contato, oc.telefone, oc.email, oc.logradouro, oc.numero, oc.complemento,
        oc.bairro, oc.cidade, oc.uf, oc.cep, oc.observacoes,
        'ServicoTerceiros' as tipo_pedido,
        'ProducaoPropria' as classificacao_item,
        '5902' as cfop_entrada_esperado,
        coalesce(aux.cfop_envio_nf, '5901') as cfop_envio_origem,
        serv.cod_os::text as cod_os,
        serv.cod_os_aux::text as cod_os_aux,
        serv.cod_os_completo,
        serv.grupo_serv_ter,
        serv.sub_grupo_serv_ter,
        20 as ordem_tipo,
        0 as ordem_item
    from oc_base oc
    join public.tord_serv serv
      on serv.cod_empresa = oc.cod_empresa
     and serv.cod_ordem_compra = oc.codigo
    join public.tserv_te_mat mat
      on mat.cod_empresa = serv.cod_empresa
     and mat.cod_os = serv.cod_os
     and mat.cod_os_aux = serv.cod_os_aux
    left join public.tcom_aux_os aux
      on aux.cod_empresa = serv.cod_empresa
     and aux.cod_os = serv.cod_os
     and aux.cod_os_aux = serv.cod_os_aux
     and aux.cod_produto = mat.cod_produto
     and coalesce(aux.cfop_envio_nf, '') <> ''
    where coalesce(mat.cod_interno, '') <> ''

    union all

    select
        oc.codigo::text as ordem_compra,
        oc.cod_fornecedor,
        oc.fornecedor,
        retorno.cod_interno_retorno_indu as cod_interno,
        retorno.produto_retorno_indu as descricao,
        coalesce(retorno.qtde, serv.qtde, 0) as pendente,
        coalesce(serv.vl_unitario, 0) as preco_unitario,
        coalesce(retorno.qtde, serv.qtde, 0) * coalesce(serv.vl_unitario, 0) as vl_pendente,
        coalesce(serv.vl_total, coalesce(retorno.qtde, serv.qtde, 0) * coalesce(serv.vl_unitario, 0)) as total_item,
        oc.fornecedor_cnpj, oc.contato, oc.telefone, oc.email, oc.logradouro, oc.numero, oc.complemento,
        oc.bairro, oc.cidade, oc.uf, oc.cep, oc.observacoes,
        'ServicoTerceiros' as tipo_pedido,
        'ProducaoTerceiros' as classificacao_item,
        '5124' as cfop_entrada_esperado,
        null::text as cfop_envio_origem,
        serv.cod_os::text as cod_os,
        serv.cod_os_aux::text as cod_os_aux,
        serv.cod_os_completo,
        serv.grupo_serv_ter,
        serv.sub_grupo_serv_ter,
        30 as ordem_tipo,
        0 as ordem_item
    from oc_base oc
    join public.tord_serv serv
      on serv.cod_empresa = oc.cod_empresa
     and serv.cod_ordem_compra = oc.codigo
    join public.tserv_te retorno
      on retorno.cod_empresa = serv.cod_empresa
     and retorno.cod_os = serv.cod_os
     and retorno.cod_os_aux = serv.cod_os_aux
    where coalesce(retorno.cod_interno_retorno_indu, '') <> ''
    order by ordem_compra, ordem_tipo, cod_os, cod_os_aux, ordem_item, descricao
"""


# Impressao da ordem de compra igual ao relatorio do GRV (anexo do e-mail da
# NF-e). Conferido contra a OC 13074 em 24/11/2026: cabecalho/rodape sao RTF
# gravados na propria OC; servicos de terceiros ficam em tord_serv com a OS.
PEDIDO_IMPRESSAO_CABECALHO_SQL = """
    select
        oc.cod_empresa, oc.codigo::text as numero, oc.data, oc.cond_pagamento, oc.forma_pgto,
        oc.frete_por_conta, oc.transportadora, oc.dt_prevista_entrega, oc.solicitante,
        oc.contato, oc.obs, oc.cabecalho, oc.rodape, oc.endereco_entrega, oc.endereco_cobranca,
        coalesce(oc.subtotal, 0) as subtotal, coalesce(oc.totalgeral, 0) as totalgeral,
        coalesce(oc.vl_frete, 0) as vl_frete, coalesce(oc.vl_seguro, 0) as vl_seguro,
        coalesce(oc.vl_outras_despesas, 0) as vl_outras_despesas,
        coalesce(oc.vl_desconto, 0) as vl_desconto,
        coalesce(oc.icms, 0) as vl_icms, coalesce(oc.ipi, 0) as vl_ipi,
        coalesce(nullif(oc.fornecedor_razao, ''), nullif(oc.fornecedor, ''), f.razao_social, f.nome) as fornecedor,
        coalesce(nullif(oc.fornecedor_cnpj, ''), f.cgc) as fornecedor_cnpj,
        coalesce(nullif(oc.fornecedor_ie, ''), f.ie) as fornecedor_ie,
        coalesce(nullif(oc.fornecedor_endeferco, ''), f.endereco) as fornecedor_endereco,
        coalesce(nullif(oc.fornecedor_numero, ''), f.numero_imovel) as fornecedor_numero,
        coalesce(nullif(oc.fornecedor_bairro, ''), f.bairro) as fornecedor_bairro,
        coalesce(nullif(oc.fornecedor_cidade, ''), f.cidade) as fornecedor_cidade,
        coalesce(nullif(oc.fornecedor_uf, ''), f.uf) as fornecedor_uf,
        coalesce(nullif(oc.fornecedor_cep, ''), f.cep) as fornecedor_cep,
        coalesce(nullif(oc.fornecedor_telefone, ''), f.fone1, f.fone2) as fornecedor_telefone,
        coalesce(nullif(oc.fornecedor_fax, ''), f.fax) as fornecedor_fax,
        f.e_mail as fornecedor_email,
        f.regime_federal as fornecedor_regime_federal,
        e.nome as empresa_nome, e.endereco as empresa_endereco, e.numero as empresa_numero,
        e.bairro as empresa_bairro, e.cidade as empresa_cidade, e.estado as empresa_uf,
        e.cep as empresa_cep, e.cgc as empresa_cnpj, e.ie as empresa_ie,
        e.telefones as empresa_telefone, e.site as empresa_site, e.logotipo as empresa_logo,
        (select string_agg(a.usuario, ', ' order by a.data, a.hora)
           from public.tord_aprovacao a
          where a.cod_empresa = oc.cod_empresa and a.cod_ord_compra = oc.codigo) as aprovado_por
    from public.tord_com oc
    left join public.tfornece f on f.cod_empresa = oc.cod_empresa and f.codigo = oc.cod_fornecedor
    left join public.tempresa e on e.codigo = oc.cod_empresa
    where oc.codigo::text = %s
    order by oc.cod_empresa
    limit 1
"""

PEDIDO_IMPRESSAO_SERVICOS_SQL = """
    select grupo_serv_ter, sub_grupo_serv_ter, descricao, coalesce(qtde, 0) as qtde, unidade,
           coalesce(iss, 0) as iss, coalesce(icms, 0) as icms, coalesce(ipi, 0) as ipi,
           coalesce(vl_unitario, 0) as vl_unitario, coalesce(vl_total_iss, 0) as vl_iss,
           coalesce(vl_total, 0) as vl_total, cod_os_completo, descricao_os, posicao_os
    from public.tord_serv
    where cod_empresa = %s and cod_ordem_compra::text = %s and coalesce(cancelado, 0) = 0
    order by aut_
"""

PEDIDO_IMPRESSAO_MATERIAIS_SQL = """
    select cod_interno, descricao, coalesce(qtde_compra, qtde, 0) as qtde, unidade,
           coalesce(icms, 0) as icms, coalesce(ipi, 0) as ipi,
           coalesce(preco_unitario, 0) as vl_unitario,
           coalesce(total, coalesce(qtde_compra, qtde, 0) * coalesce(preco_unitario, 0)) as vl_total
    from public.tord_aux
    where cod_empresa = %s and cod_ord_compra::text = %s
    order by item
"""


def _texto_bytea(valor: Any) -> str:
    """RTF/texto gravado em bytea: o RTF e ASCII com escapes \\'xx (cp1252)."""
    if isinstance(valor, (bytes, bytearray, memoryview)):
        return bytes(valor).decode("latin-1", "replace")
    return str(valor or "")


NFE_EMAIL_DATA_MINIMA = date(2026, 5, 13)


def _date_to_api(valor: Any) -> str | None:
    if valor is None:
        return None
    if isinstance(valor, datetime):
        return valor.isoformat()
    if isinstance(valor, date):
        return valor.isoformat()
    return str(valor)


def _b64(valor: Any) -> str:
    if not valor:
        return ""
    if isinstance(valor, memoryview):
        valor = valor.tobytes()
    if isinstance(valor, bytearray):
        valor = bytes(valor)
    if isinstance(valor, str):
        valor = valor.encode("utf-8")
    if not isinstance(valor, bytes):
        return ""
    return base64.b64encode(valor).decode("ascii")


def _xml_bytes(valor: Any) -> bytes:
    if not valor:
        return b""
    if isinstance(valor, memoryview):
        return valor.tobytes()
    if isinstance(valor, bytearray):
        return bytes(valor)
    if isinstance(valor, bytes):
        return valor
    if isinstance(valor, str):
        return valor.encode("utf-8", errors="ignore")
    return b""


def _extrair_refs_nfe_xml(valor: Any) -> list[str]:
    dados = _xml_bytes(valor)
    if not dados:
        return []
    try:
        root = et.fromstring(dados)
    except Exception:
        return []
    ns = {"nfe": "http://www.portalfiscal.inf.br/nfe"}
    refs = []
    for ref in root.findall(".//nfe:NFref/nfe:refNFe", ns):
        texto = "".join(ch for ch in str(ref.text or "") if ch.isdigit())
        if len(texto) == 44:
            refs.append(texto)
    return refs


def _extrair_numeros_ref_texto(*valores: Any) -> list[str]:
    texto = " ".join(str(v or "") for v in valores)
    candidatos = re.findall(r"(?<!\d)(\d{4,6})(?!\d)", texto)
    vistos: set[str] = set()
    refs = []
    for candidato in candidatos:
        normalizado = candidato.lstrip("0") or "0"
        if normalizado not in vistos:
            vistos.add(normalizado)
            refs.append(normalizado)
    return refs


def _aplicar_retornos_conserto(remessas: list[dict[str, Any]], retornos: list[dict[str, Any]]) -> None:
    por_chave_produto: dict[tuple[str, str], dict[str, Any]] = {}
    por_numero_produto: dict[tuple[str, str], dict[str, Any]] = {}
    for remessa in remessas:
        remessa["quantidade_retornada"] = 0.0
        remessa["retornos"] = []
        produto = str(remessa.get("produto_codigo") or "").strip()
        chave = str(remessa.get("chave_nf_remessa") or "").strip()
        numero = str(remessa.get("numero_nf_remessa") or "").strip().lstrip("0")
        if chave and produto:
            por_chave_produto[(chave, produto)] = remessa
        if numero and produto:
            por_numero_produto[(numero, produto)] = remessa

    for retorno in retornos:
        produto = str(retorno.get("produto_codigo") or "").strip()
        if not produto:
            continue
        refs_chave = set()
        rastreio_chave = "".join(ch for ch in str(retorno.get("chave_nf_remessa_rastreio") or "") if ch.isdigit())
        if len(rastreio_chave) == 44:
            refs_chave.add(rastreio_chave)
        refs_chave.update(_extrair_refs_nfe_xml(retorno.pop("nfe_arquivo_xml", None)))
        chave_ref = "".join(ch for ch in str(retorno.get("chave_nf_remessa_ref") or "") if ch.isdigit())
        if len(chave_ref) == 44:
            refs_chave.add(chave_ref)

        refs_numero = set()
        numero_rastreio = str(retorno.get("numero_nf_remessa_rastreio") or "").strip().lstrip("0")
        if numero_rastreio:
            refs_numero.add(numero_rastreio)
        refs_numero.update(_extrair_numeros_ref_texto(retorno.get("referencia"), retorno.get("infadprod_v01")))
        numero_ref = str(retorno.get("numero_nf_remessa_ref") or "").strip().lstrip("0")
        if numero_ref and numero_ref != "None":
            refs_numero.add(numero_ref)

        remessa = None
        if rastreio_chave:
            remessa = por_chave_produto.get((rastreio_chave, produto))
        if not remessa and numero_rastreio:
            remessa = por_numero_produto.get((numero_rastreio, produto))
        if not remessa:
            remessa = next((por_chave_produto.get((ref, produto)) for ref in refs_chave if por_chave_produto.get((ref, produto))), None)
        if not remessa:
            remessa = next((por_numero_produto.get((ref, produto)) for ref in refs_numero if por_numero_produto.get((ref, produto))), None)
        if not remessa:
            continue

        quantidade = float(retorno.get("quantidade_rastreio") or retorno.get("quantidade_retornada") or 0)
        remessa["quantidade_retornada"] = float(remessa.get("quantidade_retornada") or 0) + quantidade
        remessa["retornos"].append({
            "codigo_entrada": retorno.get("codigo_entrada"),
            "numero_nf_retorno": retorno.get("numero_nf_retorno"),
            "chave_nf_retorno": retorno.get("chave_nf_retorno"),
            "data_nf_retorno": _date_to_api(retorno.get("data_nf_retorno")),
            "quantidade": quantidade,
            "cfop_retorno": retorno.get("cfop_retorno"),
            "origem_vinculo": "rastreio_servico" if (rastreio_chave or numero_rastreio) else "nf_entrada_referenciada",
        })


def _parse_data_minima(valor: Any) -> date:
    data = _parse_data(valor) or NFE_EMAIL_DATA_MINIMA
    return data if data >= NFE_EMAIL_DATA_MINIMA else NFE_EMAIL_DATA_MINIMA


NFE_EMITIDAS_SQL = """
    select
        numero::text as numero,
        chv_nfe as chave,
        dt_emissao as emitido_em,
        cod_cliente,
        coalesce(nullif(cliente, ''), nullif(razao_social, '')) as dest_nome,
        cgc_cpf as dest_cnpj,
        vl_total_nf as valor,
        modelo,
        serie,
        sub_serie,
        nfe_cod_status,
        nfe_desc_status,
        email_danfe,
        case when nfe_arquivo_xml is null then 0 else octet_length(nfe_arquivo_xml) end as xml_len,
        case when pdf_danfe is null then 0 else octet_length(pdf_danfe) end as pdf_len
    from public.tnota_fiscal
    where dt_emissao::date >= %s
      and coalesce(nfe, 0) = 1
      and coalesce(modelo, '') = '55'
    order by dt_emissao desc, numero desc
    limit %s
"""


NFE_EMITIDA_SQL = """
    select
        numero::text as numero,
        chv_nfe as chave,
        dt_emissao as emitido_em,
        cod_cliente,
        coalesce(nullif(cliente, ''), nullif(razao_social, '')) as dest_nome,
        cgc_cpf as dest_cnpj,
        vl_total_nf as valor,
        modelo,
        serie,
        sub_serie,
        nfe_cod_status,
        nfe_desc_status,
        email_danfe,
        nfe_arquivo_xml,
        pdf_danfe
    from public.tnota_fiscal
    where dt_emissao::date >= %s
      and coalesce(nfe, 0) = 1
      and coalesce(modelo, '') = '55'
      and (
        (%s <> '' and numero::text = %s)
        or (%s <> '' and regexp_replace(coalesce(chv_nfe, ''), '\\D', '', 'g') = %s)
      )
    order by dt_emissao desc, numero desc
    limit 1
"""


CADASTRO_EMAIL_POR_CNPJ_SQL = """
    with cliente as (
        select
            'cliente'::text as origem,
            coalesce(to_jsonb(c)->>'codigo', '') as codigo,
            coalesce(
                nullif(to_jsonb(c)->>'razao_social', ''),
                nullif(to_jsonb(c)->>'nome', ''),
                nullif(to_jsonb(c)->>'fantasia', ''),
                ''
            ) as nome,
            regexp_replace(
                coalesce(
                    to_jsonb(c)->>'rg_cgc',
                    to_jsonb(c)->>'cgc',
                    to_jsonb(c)->>'cnpj_cpf',
                    ''
                ),
                '\\D',
                '',
                'g'
            ) as documento,
            coalesce(
                nullif(to_jsonb(c)->>'e_mail', ''),
                nullif(to_jsonb(c)->>'email', ''),
                nullif(to_jsonb(c)->>'email_danfe', ''),
                ''
            ) as email
        from public.tcliente c
        where regexp_replace(
            coalesce(
                to_jsonb(c)->>'rg_cgc',
                to_jsonb(c)->>'cgc',
                to_jsonb(c)->>'cnpj_cpf',
                ''
            ),
            '\\D',
            '',
            'g'
        ) = %s
    ),
    fornecedor as (
        select
            'fornecedor'::text as origem,
            coalesce(to_jsonb(f)->>'codigo', '') as codigo,
            coalesce(
                nullif(to_jsonb(f)->>'razao_social', ''),
                nullif(to_jsonb(f)->>'nome', ''),
                nullif(to_jsonb(f)->>'fantasia', ''),
                ''
            ) as nome,
            regexp_replace(
                coalesce(
                    to_jsonb(f)->>'cgc',
                    to_jsonb(f)->>'rg_cgc',
                    to_jsonb(f)->>'cnpj_cpf',
                    ''
                ),
                '\\D',
                '',
                'g'
            ) as documento,
            coalesce(
                nullif(to_jsonb(f)->>'e_mail', ''),
                nullif(to_jsonb(f)->>'email', ''),
                nullif(to_jsonb(f)->>'email_danfe', ''),
                ''
            ) as email
        from public.tfornece f
        where regexp_replace(
            coalesce(
                to_jsonb(f)->>'cgc',
                to_jsonb(f)->>'rg_cgc',
                to_jsonb(f)->>'cnpj_cpf',
                ''
            ),
            '\\D',
            '',
            'g'
        ) = %s
    ),
    candidatos as (
        select * from cliente
        union all
        select * from fornecedor
    )
    select origem, codigo, nome, documento, email
    from candidatos
    where coalesce(email, '') <> ''
    order by case origem when 'cliente' then 1 else 2 end, codigo
    limit 1
"""


# Endereco do cliente pra etiqueta de expedicao (Identificacao de Volume) -
# so tem o NOME do cliente disponivel no Sync (nao tem codigo/CNPJ vindos da
# API de faturamento), entao o casamento e' por nome (ilike, melhor match
# primeiro). Nomes de coluna de endereco variam bastante entre instalacoes
# de ERP - por isso o to_jsonb(c)->>'coluna' com varios candidatos, mesmo
# padrao ja usado em CADASTRO_EMAIL_POR_CNPJ_SQL acima.
CLIENTE_ENDERECO_POR_NOME_SQL = """
    select
        coalesce(to_jsonb(c)->>'codigo', '') as codigo,
        coalesce(
            nullif(to_jsonb(c)->>'razao_social', ''),
            nullif(to_jsonb(c)->>'nome', ''),
            nullif(to_jsonb(c)->>'fantasia', ''),
            ''
        ) as nome,
        coalesce(
            nullif(to_jsonb(c)->>'endereco', ''),
            nullif(to_jsonb(c)->>'logradouro', ''),
            nullif(to_jsonb(c)->>'rua', ''),
            ''
        ) as endereco,
        coalesce(
            nullif(to_jsonb(c)->>'numero', ''),
            nullif(to_jsonb(c)->>'nro', ''),
            nullif(to_jsonb(c)->>'numero_endereco', ''),
            ''
        ) as numero,
        coalesce(nullif(to_jsonb(c)->>'complemento', ''), '') as complemento,
        coalesce(nullif(to_jsonb(c)->>'bairro', ''), '') as bairro,
        coalesce(
            nullif(to_jsonb(c)->>'cidade', ''),
            nullif(to_jsonb(c)->>'municipio', ''),
            ''
        ) as cidade,
        coalesce(
            nullif(to_jsonb(c)->>'uf', ''),
            nullif(to_jsonb(c)->>'estado', ''),
            ''
        ) as uf,
        regexp_replace(
            coalesce(
                to_jsonb(c)->>'cep',
                to_jsonb(c)->>'cep_endereco',
                ''
            ),
            '\\D',
            '',
            'g'
        ) as cep
    from public.tcliente c
    where upper(
        coalesce(to_jsonb(c)->>'razao_social', '') || ' ' ||
        coalesce(to_jsonb(c)->>'nome', '') || ' ' ||
        coalesce(to_jsonb(c)->>'fantasia', '')
    ) like upper(%s)
    order by length(
        coalesce(
            nullif(to_jsonb(c)->>'razao_social', ''),
            nullif(to_jsonb(c)->>'nome', ''),
            nullif(to_jsonb(c)->>'fantasia', ''),
            ''
        )
    ) asc
    limit 1
"""


CONTAS_RECEBER_ABERTO_SQL = """
    select
        r.codigo::text as codigo,
        r.cod_cliente,
        coalesce(nullif(r.cliente, ''), nullif(c.razao_social, ''), nullif(c.nome, ''), nullif(nf.razao_social, ''), nullif(nf.cliente, '')) as nome_pagador,
        coalesce(nullif(c.rg_cgc, ''), nullif(nf.cgc_cpf, '')) as cpf_cnpj_pagador,
        r.n_nf::text as numero_nota,
        coalesce(nullif(r.documento, ''), r.n_nf::text, r.codigo::text) as documento,
        coalesce(r.n_orcamento::text, r.cod_orcamento::text, '') as orcamento,
        r.dt_vencimento as vencimento_raw,
        coalesce(r.valor, 0) as valor,
        coalesce(r.valor_pago, 0) as valor_pago,
        coalesce(r.pago, 0) as pago,
        r.dt_pagamento as data_pagamento,
        r.parcela,
        r.n_parcelas,
        coalesce(r.nossonumero, '') as nossonumero,
        coalesce(r.boleto_gerado, 0) as boleto_gerado,
        coalesce(r.boleto_situacao, '') as boleto_situacao,
        coalesce(nf.chv_nfe, '') as chave_acesso
    from public.treceber r
    left join public.tcliente c
      on c.cod_empresa = r.cod_empresa
     and c.codigo = r.cod_cliente
    left join public.tnota_fiscal nf
      on nf.cod_empresa = r.cod_empresa
     and nf.numero = r.n_nf
     and nf.cod_cliente = r.cod_cliente
        where (
                %s = true
                or (coalesce(r.pago, 0) = 0 and r.dt_pagamento is null and coalesce(r.valor, 0) > coalesce(r.valor_pago, 0))
            )
      and (
        (%s <> '' and regexp_replace(coalesce(c.rg_cgc, nf.cgc_cpf, ''), '\\D', '', 'g') = %s)
        or (%s <> '' and (r.n_nf::text = %s or coalesce(r.documento, '') ilike %s))
        or (%s <> '' and (r.n_orcamento::text = %s or r.cod_orcamento::text = %s))
      )
    order by r.dt_vencimento asc nulls last, r.codigo asc
    limit %s
"""


CONTAS_RECEBER_BOLETO_PDF_SQL = """
    select
        r.codigo::text as codigo,
        r.n_nf::text as numero_nota,
        coalesce(r.nossonumero, '') as nossonumero,
        coalesce(r.boleto_situacao, '') as boleto_situacao,
        boleto_pdf
    from public.treceber r
    where r.codigo::text = %s
    limit 1
"""


ENTRADA_CHAPA_SQL = """
    select
        c.codigo::text as codigo_lancamento,
        coalesce(nullif(c.romaneio, ''), nullif(lot.descricao, ''), '') as numero_ar,
        c.n_nf::text as numero_nota,
        c.dt_nf,
        c.dt_recebimento,
        c.dt_lancamento,
        coalesce(nullif(c.chv_nfe, ''), '') as chave_acesso,
        coalesce(nullif(f.razao_social, ''), nullif(f.nome, ''), nullif(c.fornecedor, '')) as fornecedor_nome,
        coalesce(nullif(cli.razao_social, ''), nullif(cli.nome, ''), nullif(c.cliente, '')) as cliente_nome,
        case
            when left(coalesce(nullif(a.cfop, ''), nullif(c.cfop, ''), ''), 4) = '1924'
                then coalesce(nullif(cli.razao_social, ''), nullif(cli.nome, ''), nullif(c.cliente, ''), nullif(f.razao_social, ''), nullif(f.nome, ''), nullif(c.fornecedor, ''))
            else coalesce(nullif(f.razao_social, ''), nullif(f.nome, ''), nullif(c.fornecedor, ''), nullif(cli.razao_social, ''), nullif(cli.nome, ''), nullif(c.cliente, ''))
        end as parceiro_nome,
        case
            when left(coalesce(nullif(a.cfop, ''), nullif(c.cfop, ''), ''), 4) = '1924'
                then coalesce(nullif(cli.rg_cgc, ''), nullif(f.cgc, ''))
            else coalesce(nullif(f.cgc, ''), nullif(cli.rg_cgc, ''))
        end as parceiro_documento,
        coalesce(nullif(c.cfop, ''), '') as cfop_cabecalho,
        a.numero_item,
        coalesce(nullif(a.cfop, ''), nullif(c.cfop, '')) as cfop_item,
        coalesce(nullif(a.descricao_cfop, ''), nullif(c.tipo_movimento, ''), nullif(c.codigo_movimentacao, '')) as natureza_operacao,
        coalesce(nullif(a.cod_interno, ''), nullif(p.codigo_interno, '')) as cod_interno,
        coalesce(nullif(a.produto, ''), nullif(p.nome, '')) as descricao,
        coalesce(a.qtde, 0) as quantidade,
        coalesce(nullif(a.unidade, ''), nullif(p.unidade, ''), nullif(p.unidade_compra, '')) as unidade,
        coalesce(fam.nome, '') as familia,
        coalesce(p.cod_grupo::text, '') as grupo,
        coalesce(nullif(p.localizacao_estoque, ''), '') as localizacao_estoque,
        coalesce(a.tipo_controle, p.tipo_controle, 0) as tipo_controle,
        coalesce(p.controle_lote_serie, 0) as controle_lote_serie,
        coalesce(nullif(a.lote, ''), nullif(lot.descricao, '')) as lote,
        a.guid_linha,
        -- Controle de Chapas: o peso que entrou no LOTE (unidade de estoque) e o
        -- código do fornecedor, que liga a linha do XML à linha do GRV. A qtde
        -- acima é a da unidade de compra (1,35 T), não a do lote (1.345 KG).
        a.qtde_estoque,
        a.unidade_estoque,
        a.codigo_na_fabrica,
        lot.qtde_movimentada as lote_qtde_movimentada,
        a.usuario as usuario_lancamento
    from public.tcompras c
    left join public.tfornece f
      on f.cod_empresa = c.cod_empresa
     and f.codigo = c.cod_fornecedor
    left join public.tcliente cli
      on cli.cod_empresa = c.cod_empresa
     and cli.codigo = c.cod_cliente
    left join public.tcom_aux a
      on a.cod_empresa = c.cod_empresa
     and a.realciona_auto = c.codigo
    left join public.tproduto p
      on p.cod_empresa = a.cod_empresa
     and p.codigo = a.cod_produto
    left join public.tfamilia fam
      on fam.cod_empresa = p.cod_empresa
     and fam.codigo = p.cod_familia
    left join public.tcom_aux_loteserie lot
      on lot.cod_empresa = a.cod_empresa
     and lot.guid_pai = a.guid_linha
    where (
        (%s <> '' and c.codigo::text = %s)
        or (%s = '' and %s <> '' and c.n_nf::text = %s)
        or (%s = '' and %s = '' and %s <> '' and regexp_replace(coalesce(c.chv_nfe, ''), '\\D', '', 'g') = %s)
    )
    order by c.dt_lancamento desc nulls last, c.dt_nf desc nulls last, c.codigo desc, a.numero_item, a.guid_linha
    limit 200
"""


ENTRADAS_CHAPA_DESDE_SQL = """
    select
        c.codigo::text as codigo_lancamento,
        coalesce(nullif(c.romaneio, ''), nullif(lot.descricao, ''), '') as numero_ar,
        c.n_nf::text as numero_nota,
        c.dt_nf,
        c.dt_recebimento,
        c.dt_lancamento,
        coalesce(nullif(c.chv_nfe, ''), '') as chave_acesso,
        coalesce(nullif(f.razao_social, ''), nullif(f.nome, ''), nullif(c.fornecedor, '')) as fornecedor_nome,
        coalesce(nullif(cli.razao_social, ''), nullif(cli.nome, ''), nullif(c.cliente, '')) as cliente_nome,
        case
            when left(coalesce(nullif(a.cfop, ''), nullif(c.cfop, ''), ''), 4) = '1924'
                then coalesce(nullif(cli.razao_social, ''), nullif(cli.nome, ''), nullif(c.cliente, ''), nullif(f.razao_social, ''), nullif(f.nome, ''), nullif(c.fornecedor, ''))
            else coalesce(nullif(f.razao_social, ''), nullif(f.nome, ''), nullif(c.fornecedor, ''), nullif(cli.razao_social, ''), nullif(cli.nome, ''), nullif(c.cliente, ''))
        end as parceiro_nome,
        case
            when left(coalesce(nullif(a.cfop, ''), nullif(c.cfop, ''), ''), 4) = '1924'
                then coalesce(nullif(cli.rg_cgc, ''), nullif(f.cgc, ''))
            else coalesce(nullif(f.cgc, ''), nullif(cli.rg_cgc, ''))
        end as parceiro_documento,
        coalesce(nullif(c.cfop, ''), '') as cfop_cabecalho,
        a.numero_item,
        coalesce(nullif(a.cfop, ''), nullif(c.cfop, '')) as cfop_item,
        coalesce(nullif(a.descricao_cfop, ''), nullif(c.tipo_movimento, ''), nullif(c.codigo_movimentacao, '')) as natureza_operacao,
        coalesce(nullif(a.cod_interno, ''), nullif(p.codigo_interno, '')) as cod_interno,
        coalesce(nullif(a.produto, ''), nullif(p.nome, '')) as descricao,
        coalesce(a.qtde, 0) as quantidade,
        coalesce(nullif(a.unidade, ''), nullif(p.unidade, ''), nullif(p.unidade_compra, '')) as unidade,
        coalesce(fam.nome, '') as familia,
        coalesce(p.cod_grupo::text, '') as grupo,
        coalesce(nullif(p.localizacao_estoque, ''), '') as localizacao_estoque,
        coalesce(a.tipo_controle, p.tipo_controle, 0) as tipo_controle,
        coalesce(p.controle_lote_serie, 0) as controle_lote_serie,
        coalesce(nullif(a.lote, ''), nullif(lot.descricao, '')) as lote,
        a.guid_linha
    from public.tcompras c
    left join public.tfornece f
      on f.cod_empresa = c.cod_empresa
     and f.codigo = c.cod_fornecedor
    left join public.tcliente cli
      on cli.cod_empresa = c.cod_empresa
     and cli.codigo = c.cod_cliente
    left join public.tcom_aux a
      on a.cod_empresa = c.cod_empresa
     and a.realciona_auto = c.codigo
    left join public.tproduto p
      on p.cod_empresa = a.cod_empresa
     and p.codigo = a.cod_produto
    left join public.tfamilia fam
      on fam.cod_empresa = p.cod_empresa
     and fam.codigo = p.cod_familia
    left join public.tcom_aux_loteserie lot
      on lot.cod_empresa = a.cod_empresa
     and lot.guid_pai = a.guid_linha
    where c.dt_recebimento::date >= %s
      and (
        coalesce(p.controle_lote_serie, 0)::text = any(%s)
        or coalesce(a.tipo_controle, 0)::text = any(%s)
      )
    order by c.dt_recebimento desc nulls last, c.codigo desc, a.numero_item, a.guid_linha
    limit %s
"""


ESTOQUE_SQL_BASE = """
    with estoque_deposito as (
        select
            cod_empresa,
            cod_produto,
            sum(coalesce(qtde_total, 0)) as qtde_total,
            sum(coalesce(qtde_reservada, 0)) as qtde_reservada,
            sum(coalesce(qtde_disponivel, 0)) as qtde_disponivel,
            max(coalesce(estoque_minimo, 0)) as estoque_minimo,
            max(coalesce(lote_economico, 0)) as lote_economico
        from public.tproduto_deposito
        -- So o deposito PRINCIPAL (cod_deposito = 1) conta pro saldo do
        -- inventario - depositos como "EM PRODUCAO (MAO DE OBRA)" (3),
        -- "EM PRODUCAO (PRODUTO)" (2) e "MEU EM PODER DE TERCEIROS" (140)
        -- ficam de fora, senao o saldo esperado vem inflado com material
        -- que fisicamente nao esta na prateleira do inventario.
        where cod_deposito = 1
        group by cod_empresa, cod_produto
    )
    select
        p.codigo_interno,
        p.nome as item,
        coalesce(nullif(p.unidade, ''), nullif(p.unidade_compra, ''), 'UN') as unidade,
        coalesce(d.qtde_total, 0) as qtde_total,
        coalesce(d.qtde_reservada, 0) as qtde_reservada,
        coalesce(d.qtde_disponivel, 0) as qtde_disponivel,
        coalesce(nullif(d.estoque_minimo, 0), p.estoque_minimo, 0) as estoque_minimo,
        case
            when upper(trim(coalesce(p.unidade, ''))) = 'MM'
             and coalesce(nullif(d.lote_economico, 0), p.lote_economico, 0) > 0
             and coalesce(nullif(d.lote_economico, 0), p.lote_economico, 0) < 1000
                then coalesce(nullif(d.lote_economico, 0), p.lote_economico, 0) * 1000
            else coalesce(nullif(d.lote_economico, 0), p.lote_economico, 0)
        end as lote_economico,
        p.preco_custo as custo_medio,
        -- Valor do estoque igual ao da contabilidade (custo fiscal).
        p.preco_custo_fiscal as custo_fiscal,
        p.localizacao_estoque,
        coalesce(f.nome, '') as familia,
        coalesce(p.cod_grupo::text, '') as grupo,
        -- Nome do grupo (tfamgrp e' por familia). "grupo" segue sendo o
        -- codigo: Enderecamento e Facilities comparam pelo numero.
        coalesce(g.nome, '') as grupo_nome,
        -- Inventario exige o lote na contagem quando o item e' controlado
        -- por lote no GRV.
        coalesce(p.tipo_controle::text, '') as tipo_controle,
        coalesce(p.controle_lote_serie::text, '') as controle_lote_serie,
        -- Endereçamento: item que não controla estoque não tem endereço.
        coalesce(p.controla_estoque, 0) as controla_estoque
    from public.tproduto p
    left join estoque_deposito d
      on d.cod_empresa = p.cod_empresa
     and d.cod_produto = p.codigo
    left join public.tfamilia f
      on f.cod_empresa = p.cod_empresa
     and f.codigo = p.cod_familia
    left join public.tfamgrp g
      on g.cod_empresa = p.cod_empresa
     and g.cod_familia = p.cod_familia
     and g.codigo = p.cod_grupo
    where p.cod_empresa = %s
      and coalesce(nullif(trim(p.codigo_interno), ''), '') <> ''
      and coalesce(p.inativo, 0) = 0
      {filtro}
        order by coalesce(p.localizacao_estoque, ''), p.codigo_interno
"""
ESTOQUE_SQL = ESTOQUE_SQL_BASE.format(filtro="")
# Mesmas colunas, so' dos codigos pedidos: a contagem do inventario ciclico
# compara com o saldo do momento sem baixar o estoque inteiro.
ESTOQUE_PRODUTOS_SQL = ESTOQUE_SQL_BASE.format(filtro="and upper(trim(p.codigo_interno)) = any(%s)")


ESTOQUE_CODIGOS_ATIVOS_SQL = """
    select distinct p.codigo_interno
    from public.tproduto p
    where p.cod_empresa = %s
      and coalesce(nullif(trim(p.codigo_interno), ''), '') <> ''
      and coalesce(p.inativo, 0) = 0
"""


CONSERTO_REMESSAS_SQL = """
    select
        nf.numero::text as numero_nf_remessa,
        nf.dt_emissao as data_emissao,
        nf.chv_nfe as chave_nf_remessa,
        regexp_replace(coalesce(nf.cgc_cpf, ''), '[^0-9]', '', 'g') as fornecedor_cnpj,
        coalesce(nullif(nf.cliente, ''), nullif(nf.razao_social, ''), 'Fornecedor nao informado') as fornecedor_nome,
        coalesce(nullif(i.nitem_vc03, ''), '0') as numero_item_remessa,
        i.codigo as produto_codigo,
        i.produto as produto_descricao,
        coalesce(i.qtde, 0) as quantidade_enviada,
        i.cfop as cfop_remessa,
        0::double precision as quantidade_retornada,
        'Conserto' as tipo_operacao
    from public.tnota_fiscal nf
    join public.tnota_fiscal_item i
      on i.cod_empresa = nf.cod_empresa
     and i.modelo = nf.modelo
     and i.serie = nf.serie
     and i.sub_serie = nf.sub_serie
     and i.numero_nf = nf.numero
    where nf.cod_empresa = %s
      and coalesce(nf.cancelada, 0) = 0
      and nf.dt_emissao::date >= %s
      and i.cfop in ('5915', '6915')
      and coalesce(nullif(trim(i.codigo), ''), '') <> ''
    order by nf.dt_emissao desc nulls last, nf.numero desc, coalesce(nullif(i.nitem_vc03, ''), '0')
    limit %s
"""


CONSERTO_RETORNOS_SQL = """
    select
        c.codigo::text as codigo_entrada,
        c.n_nf::text as numero_nf_retorno,
        c.dt_nf as data_nf_retorno,
        c.dt_recebimento,
        c.chv_nfe as chave_nf_retorno,
        regexp_replace(coalesce(f.cgc, ''), '[^0-9]', '', 'g') as fornecedor_cnpj,
        coalesce(nullif(c.fornecedor, ''), nullif(f.razao_social, ''), nullif(f.nome, ''), 'Fornecedor nao informado') as fornecedor_nome,
        coalesce(ref.entraref_numero_nf, c.num_doc_ref::text) as numero_nf_remessa_ref,
        coalesce(ref.entraref_chave_nf, c.hash_doc_ref) as chave_nf_remessa_ref,
        a.cod_interno as produto_codigo,
        a.produto as produto_descricao,
        coalesce(a.qtde, 0) as quantidade_retornada,
        a.cfop as cfop_retorno,
        a.referencia,
        a.infadprod_v01,
        os.numero_nf_envio::text as numero_nf_remessa_rastreio,
        os.chave_envio_nf as chave_nf_remessa_rastreio,
        os.numero_item_envio_nf as numero_item_remessa_rastreio,
        os.qtde as quantidade_rastreio,
        os.cfop_envio_nf as cfop_remessa_rastreio,
        c.nfe_arquivo_xml
    from public.tcompras c
    join public.tcom_aux a
      on a.cod_empresa = c.cod_empresa
     and a.realciona_auto = c.codigo
    left join public.tcom_aux_os os
      on os.cod_empresa = a.cod_empresa
     and os.guid_pai = a.guid_linha
     and coalesce(os.cancelado, 0) = 0
    left join public.tnota_fiscal_entraref ref
      on ref.cod_empresa = c.cod_empresa
     and ref.cod_compra = c.codigo
     and coalesce(nullif(ref.entraref_numero_nf, ''), nullif(ref.entraref_chave_nf, '')) is not null
    left join public.tfornece f
      on f.cod_empresa = c.cod_empresa
     and f.codigo = c.cod_fornecedor
    where c.cod_empresa = %s
      and c.dt_nf::date >= %s
      and a.cfop in ('1916', '2916')
      and coalesce(nullif(trim(a.cod_interno), ''), '') <> ''
    order by c.dt_nf desc nulls last, c.codigo desc
    limit %s
"""


_CAMPOS_LOTE_CHAPA = ("guid_linha", "qtde_estoque", "unidade_estoque", "codigo_na_fabrica", "lote_qtde_movimentada", "usuario_lancamento")


# Baixas de um lote de chapa (kardex do lote no Controle de Chapas), mapeado
# contra os dados reais em 25/09/2026: a saída amarra o lote na
# tsaida_loteserie (descricao = lote, qtde_movimentada = o que saiu DESTE lote;
# qtde é o total do lote, não serve), guid_pai -> tsaidaax (linha: OS, depósitos)
# e tsaidaax.cod_rel -> tsaida_e (cabeçalho: data e quem retirou). O GRV não
# guarda o usuário do sistema que digitou a saída, só o funcionário que retirou.
SQL_MOVIMENTOS_CHAPA_LOTE = """
    select s.codigo as saida,
           coalesce(s.dt_efetiva, s.data) as data,
           coalesce(nullif(s.tipo_movimento_estoque, ''), '') as tipo,
           coalesce(nullif(s.funcionario_retirou, ''), '') as retirado_por,
           coalesce(nullif(i.cod_os_completo, ''), '') as os,
           coalesce(nullif(i.descricao_os, ''), '') as descricao_os,
           i.cod_deposito as deposito,
           i.cod_deposito_destino as deposito_destino,
           coalesce(nullif(i.unidade, ''), 'KG') as unidade,
           coalesce(ls.qtde_movimentada, 0)::double precision as qtde
    from public.tsaida_loteserie ls
    join public.tsaidaax i on i.cod_empresa = ls.cod_empresa and i.guid_linha = ls.guid_pai
    join public.tproduto p on p.cod_empresa = i.cod_empresa and p.codigo = i.cod_produto
    left join public.tsaida_e s on s.cod_empresa = i.cod_empresa and s.codigo = i.cod_rel
    where ls.cod_empresa = %s
      and regexp_replace(upper(trim(p.codigo_interno::text)), '[^A-Z0-9]', '', 'g') = %s
      and trim(ls.descricao::text) = %s
      and coalesce(ls.qtde_movimentada, 0) <> 0
    order by coalesce(s.dt_efetiva, s.data) nulls last, s.codigo
    limit 500
"""


def _montar_entrada_chapa(rows: list[dict[str, Any]], numero_ar: str = "", numero_nota: str = "", chave: str = "") -> dict[str, Any] | None:
    if not rows:
        return None
    cab = rows[0]
    row_1924 = next(
        (
            r for r in rows
            if str(r.get("cfop_item") or r.get("cfop_cabecalho") or "").strip()[:4] == "1924"
            and (r.get("cliente_nome") or r.get("parceiro_nome"))
        ),
        None,
    )
    parceiro_nome = (row_1924.get("cliente_nome") or row_1924.get("parceiro_nome")) if row_1924 else cab.get("parceiro_nome")
    parceiro_documento = row_1924.get("parceiro_documento") if row_1924 else cab.get("parceiro_documento")
    itens = []
    for row in rows:
        if not row.get("cod_interno") and not row.get("descricao"):
            continue
        itens.append({
            "numero_item": row.get("numero_item"),
            "cfop": row.get("cfop_item") or row.get("cfop_cabecalho") or "",
            "natureza_operacao": row.get("natureza_operacao") or "",
            "cod_interno": row.get("cod_interno") or "",
            "descricao": row.get("descricao") or "",
            "quantidade": row.get("quantidade") or 0,
            "unidade": row.get("unidade") or "",
            "familia": row.get("familia") or "",
            "grupo": row.get("grupo") or "",
            "localizacao_estoque": row.get("localizacao_estoque") or "",
            "valor_unitario": row.get("valor_unitario") or 0,
            "valor_total_linha": row.get("valor_total_linha") or 0,
            "icms_base_calculo": row.get("icms_base_calculo") or 0,
            "icms_aliquota": row.get("icms_aliquota") or 0,
            "icms_cst": row.get("icms_cst") or "",
            "icms_valor": row.get("icms_valor") or 0,
            "pis_base_calculo": row.get("pis_base_calculo") or 0,
            "pis_aliquota": row.get("pis_aliquota") or 0,
            "pis_cst": row.get("pis_cst") or "",
            "pis_valor_credito": row.get("pis_valor_credito") or 0,
            "cofins_base_calculo": row.get("cofins_base_calculo") or 0,
            "cofins_aliquota": row.get("cofins_aliquota") or 0,
            "cofins_cst": row.get("cofins_cst") or "",
            "cofins_valor_credito": row.get("cofins_valor_credito") or 0,
            "tipo_controle": row.get("tipo_controle") or 0,
            "controle_lote_serie": row.get("controle_lote_serie") or 0,
            "lote": row.get("lote") or "",
            # Só a consulta de entrada traz estes campos; a de "desde" segue igual.
            **{campo: row.get(campo) for campo in _CAMPOS_LOTE_CHAPA if campo in row},
        })
    return {
        "codigo_lancamento": cab.get("codigo_lancamento") or numero_ar,
        "numero_ar": next((r.get("numero_ar") for r in rows if r.get("numero_ar")), ""),
        "numero_nota": cab.get("numero_nota") or numero_nota,
        "dt_nf": _date_to_api(cab.get("dt_nf")),
        "dt_recebimento": _date_to_api(cab.get("dt_recebimento")),
        "dt_lancamento": _date_to_api(cab.get("dt_lancamento")),
        "chave_acesso": cab.get("chave_acesso") or chave,
        "parceiro_nome": parceiro_nome or "",
        "parceiro_documento": parceiro_documento or "",
        "cfop_cabecalho": cab.get("cfop_cabecalho") or "",
        "itens": itens,
    }


def _enriquecer_valores_entrada(cur, rows: list[dict[str, Any]]) -> None:
    guids = [str(row.get("guid_linha") or "").strip() for row in rows if str(row.get("guid_linha") or "").strip()]
    if not guids:
        return
    cur.execute("select column_name from information_schema.columns where table_schema = 'public' and table_name = 'tcom_aux'")
    cols_aux = {str(row[0]).lower() for row in cur.fetchall()}

    def col(alias: str, *candidates: str) -> str:
        existentes = [name for name in candidates if name.lower() in cols_aux]
        if not existentes:
            return f"0 as {alias}"
        exprs = [f"nullif({name}, 0)" for name in existentes]
        return f"coalesce({', '.join(exprs)}, 0) as {alias}"

    valor_unitario = col("valor_unitario", "valor_unitario", "vl_unitario", "vlr_unitario", "preco_unitario", "preco", "unitario")
    valor_total = col("valor_total_linha", "valor_total", "vl_total", "vlr_total", "total", "valor_produto", "vprod", "vl_item", "vlr_item")
    cur.execute(
        f"""
        select guid_linha::text as guid_linha, {valor_unitario}, {valor_total}
        from public.tcom_aux
        where guid_linha::text = any(%s)
        """,
        (guids,),
    )
    por_guid = {str(row[0]): {"valor_unitario": row[1] or 0, "valor_total_linha": row[2] or 0} for row in cur.fetchall()}
    for row in rows:
        valores = por_guid.get(str(row.get("guid_linha") or ""))
        if valores:
            row.update(valores)


def _enriquecer_tributos_entrada(cur, rows: list[dict[str, Any]]) -> None:
    guids = [str(row.get("guid_linha") or "").strip() for row in rows if str(row.get("guid_linha") or "").strip()]
    if not guids:
        return
    cur.execute("select column_name from information_schema.columns where table_schema = 'public' and table_name = 'tcom_aux'")
    cols_aux = {str(row[0]).lower() for row in cur.fetchall()}

    def col(alias: str, *candidates: str, default: str = "null") -> str:
        existentes = [name for name in candidates if name.lower() in cols_aux]
        if not existentes:
            return f"{default} as {alias}"
        if default == "0":
            exprs = [f"nullif(a.{name}, 0)" for name in existentes]
            return f"coalesce({', '.join(exprs)}, 0) as {alias}"
        exprs = [f"nullif(a.{name}::text, '')" for name in existentes]
        return f"coalesce({', '.join(exprs)}, {default}) as {alias}"

    tax_select = ",\n            ".join([
        col("icms_base_calculo", "icms_base_calculo", "base_icms", "base_calculo_icms", "vl_base_calc_icms", "vl_base_icms", "vlr_base_icms", "vbc_icms", "bc_icms", "bcicms", default="0"),
        col("icms_aliquota", "icms_aliquota", "aliquota_icms", "aliq_icms", "percentual_icms", "perc_icms", "per_icms", "p_icms", default="0"),
        col("icms_cst", "icms_cst", "cst_icms", "cst_n12", "sit_trib_icms", "situacao_tributaria_icms", "cst", "sit_trib", default="''"),
        col("icms_valor", "icms_valor", "valor_icms", "vl_icms", "vlr_icms", "v_icms", "icms", default="0"),
        col("pis_base_calculo", "pis_base_calculo", "base_pis", "base_calculo_pis", "vl_base_calc_pis", "vl_base_pis", "vlr_base_pis", "vbc_pis", "vbc_q07", "bc_pis", default="0"),
        col("pis_aliquota", "pis_aliquota", "aliquota_pis", "aliq_pis", "aliq_perc_pis", "perc_pis", "per_pis", "ppis_q08", "ppis_r03", "p_pis", default="0"),
        col("pis_cst", "pis_cst", "cst_pis", "cst_q06", "sit_trib_pis", "situacao_tributaria_pis", default="''"),
        col("pis_valor_credito", "pis_valor_credito", "valor_pis", "vl_pis", "vlr_pis", "vl_reais_pis", "vpis_q09", "vpis_r06", "v_pis", "pis", default="0"),
        col("cofins_base_calculo", "cofins_base_calculo", "base_cofins", "base_calculo_cofins", "vl_base_calc_cofins", "vl_base_cofins", "vlr_base_cofins", "vbc_cofins", "vbc_s07", "bc_cofins", default="0"),
        col("cofins_aliquota", "cofins_aliquota", "aliquota_cofins", "aliq_cofins", "aliq_perc_cofins", "perc_cofins", "per_cofins", "pcofins_s08", "pcofins_t03", "p_cofins", default="0"),
        col("cofins_cst", "cofins_cst", "cst_cofins", "cst_s06", "sit_trib_cofins", "situacao_tributaria_cofins", default="''"),
        col("cofins_valor_credito", "cofins_valor_credito", "valor_cofins", "vl_cofins", "vlr_cofins", "vl_reais_cofins", "vl_reias_cofins", "vcofins_s11", "vcofins_t06", "v_cofins", "cofins", default="0"),
    ])
    cur.execute(
        f"""
        select a.guid_linha::text as guid_linha, {tax_select}
        from public.tcom_aux a
        where a.guid_linha::text = any(%s)
        """,
        (guids,),
    )
    cols = [desc[0] for desc in cur.description]
    por_guid = {str(row[0]): dict(zip(cols, row)) for row in cur.fetchall()}
    for row in rows:
        guid = str(row.get("guid_linha") or "")
        row.update(por_guid.get(guid, {}))


def _authorized(cfg: dict[str, Any]) -> bool:
    token = str(cfg.get("token") or "")
    if not token:
        return False
    auth = request.headers.get("Authorization", "")
    return auth == f"Bearer {token}"


def _local_request() -> bool:
    host = (request.remote_addr or "").strip()
    return host in {"127.0.0.1", "::1", "localhost"}


def _json_safe(value: Any) -> Any:
    if isinstance(value, list):
        return [_json_safe(item) for item in value]
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return base64.b64encode(bytes(value)).decode("ascii")

    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


def _safe_ident(name: str) -> str:
    ident = str(name or "").strip()
    if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", ident):
        raise ValueError(f"Identificador inválido: {name}")
    return ident


# Consumo pelo kardex do GRV (public.tproduto_cardex), mapeado contra os dados
# reais em 25/09/2026. tipo_movimento e' numerico:
#   0 entrada | 1 saida | 2 transferencia | 3-6 reserva/solicitacao (nao move
#   estoque) | 8 inventario retroativo | 9 troca de material.
# Entra como consumo, so' no deposito 1 (o mesmo do saldo da tela):
#   - saida e transferencia de TSAIDA_E, TOS, TPRODUTO e TNOTA_FISCAL. A
#     transferencia 1 -> 2/3 ("em producao") E' o consumo da fabrica. O estorno
#     vem com sinal positivo no mesmo tipo e abate sozinho na soma;
#   - ajuste de inventario (TINVENT_DEP): o GRV zera o saldo (tipo 1) e lanca o
#     contado (tipo 0), entao so' o LIQUIDO negativo e' consumo. Somar so' o
#     tipo 1 contaria o estoque inteiro como consumido.
# Fica de fora: entrada de compra/producao, cancelamento de NF de ENTRADA
# (desfaz um recebimento, nao e' consumo) e estorno de entrada de orcamento.
SQL_CONSUMO_CARDEX = """
    with mov as (
        select
            regexp_replace(upper(trim(p.codigo_interno::text)), '[^A-Z0-9]', '', 'g') as codigo,
            c.dt_hora_movimentacao::date as dia,
            coalesce(c.qtde_movimentada, 0)::double precision as qtde,
            -- Documento da saida: o estorno cita o mesmo "SAIDA COD. N" da
            -- saida original, entao agrupar por ele desconta o estorno.
            coalesce(
                substring(upper(coalesce(c.obs, '')) from 'SA.DA C.D[.] ([0-9]+)'),
                c.chave_primaria_link,
                c.id
            ) as documento,
            case
                when upper(coalesce(c.tabela_link, '')) = 'TINVENT_DEP' and c.tipo_movimento in (0, 1)
                    then 'ajuste'
                when c.tipo_movimento in (1, 2)
                     and upper(coalesce(c.tabela_link, '')) in ('TSAIDA_E', 'TOS', 'TPRODUTO')
                    then 'saida'
                when c.tipo_movimento in (1, 2)
                     and upper(coalesce(c.tabela_link, '')) = 'TNOTA_FISCAL'
                     and position('NF DE ENTRADA' in upper(coalesce(c.obs, ''))) = 0
                    then 'saida'
            end as classe
        from public.tproduto_cardex c
        join public.tproduto p
          on p.cod_empresa = c.cod_empresa and p.codigo = c.cod_produto
        where c.cod_empresa = %s
          and c.cod_deposito = 1
          and c.tipo_movimento in (0, 1, 2)
          and c.dt_hora_movimentacao >= %s::date
          and c.dt_hora_movimentacao < (%s::date + 1)
          and regexp_replace(upper(trim(p.codigo_interno::text)), '[^A-Z0-9]', '', 'g') = any(%s::text[])
    )
    ,
    totais as (
        select
            codigo,
            sum(case when classe = 'saida' then qtde else 0 end) as saida_liquida,
            sum(case when classe = 'ajuste' then qtde else 0 end) as ajuste_liquido,
            count(distinct case when classe = 'saida' and qtde < 0 then dia end) as dias_saida
        from mov
        where classe is not null
        group by codigo
    ),
    por_documento as (
        select codigo, documento, sum(qtde) as liquido, max(dia) as dia
        from mov
        where classe = 'saida'
        group by codigo, documento
    ),
    maior as (
        -- Maior saida que ficou (ja sem estorno): a tela mostra pra explicar
        -- quando um lancamento pontual puxa a media de consumo.
        select distinct on (codigo) codigo, -liquido as maior_saida, dia as maior_saida_dia
        from por_documento
        where liquido < 0
        order by codigo, liquido asc
    )
    select t.codigo, t.saida_liquida, t.ajuste_liquido, t.dias_saida, m.maior_saida, m.maior_saida_dia
    from totais t
    left join maior m on m.codigo = t.codigo
"""


def _consumo_cardex(
    cur,
    *,
    data_inicio: date,
    data_fim: date,
    empresa: int,
    codigos: list[str],
    janela_dias: int,
) -> dict[str, dict[str, Any]] | None:
    """Consumo por codigo lido do kardex. None se a tabela nao existir."""
    cur.execute("select to_regclass('public.tproduto_cardex') is not null")
    linha = cur.fetchone()
    if not linha or not linha[0]:
        return None
    cur.execute(SQL_CONSUMO_CARDEX, (empresa, data_inicio, data_fim, codigos))
    por_codigo = {}
    for codigo, saida_liquida, ajuste_liquido, dias_saida, maior_saida, maior_saida_dia in cur.fetchall():
        por_codigo[str(codigo or "")] = (
            float(saida_liquida or 0),
            float(ajuste_liquido or 0),
            int(dias_saida or 0),
            float(maior_saida or 0),
            maior_saida_dia.isoformat() if maior_saida_dia else None,
        )

    consumos: dict[str, dict[str, Any]] = {}
    for codigo in codigos:
        saida_liquida, ajuste_liquido, dias_saida, maior_saida, maior_saida_data = por_codigo.get(
            codigo, (0.0, 0.0, 0, 0.0, None)
        )
        # Saida e ajuste separados: um ajuste positivo (achou material no
        # inventario) nao pode apagar o consumo real do periodo.
        saida_total = max(0.0, -saida_liquida) + max(0.0, -ajuste_liquido)
        consumos[codigo] = {
            "consumo_medio_diario": round(saida_total / float(janela_dias), 6),
            "saida_total_periodo": round(saida_total, 6),
            "dias_com_saida": dias_saida,
            "estoque_medio_periodo": 0.0,
            "maior_saida": round(maior_saida, 6),
            "maior_saida_data": maior_saida_data,
        }
    return consumos


# Planejamento de estoque (minimo sugerido / lote economico no Sync). Mesma
# regra de consumo do SQL_CONSUMO_CARDEX, mas mes a mes desde o inicio do
# kardex (18/06/2019), e marcando a saida para OS cujo material foi COMPRADO
# para aquela OS (tcom_aux_os liga OC, OS e produto): a logistica quer ver
# quanto do consumo e' compra sob encomenda (decisao de 28/09/2026).
_SQL_PLANEJAMENTO_BASE = """
    with prod as (
        select p.codigo as cod_produto,
               regexp_replace(upper(trim(p.codigo_interno::text)), '[^A-Z0-9]', '', 'g') as codigo
        from public.tproduto p
        where p.cod_empresa = %(empresa)s
          and regexp_replace(upper(trim(p.codigo_interno::text)), '[^A-Z0-9]', '', 'g') = any(%(codigos)s::text[])
    ),
    mov as (
        select
            pr.codigo,
            c.cod_produto,
            c.dt_hora_movimentacao::date as dia,
            coalesce(c.qtde_movimentada, 0)::double precision as qtde,
            coalesce(
                substring(upper(coalesce(c.obs, '')) from 'SA.DA C.D[.] ([0-9]+)'),
                c.chave_primaria_link,
                c.id
            ) as documento,
            substring(upper(coalesce(c.obs, '')) from 'OS: ?([0-9]+/[0-9]+)') as os,
            case
                when upper(coalesce(c.tabela_link, '')) = 'TINVENT_DEP' and c.tipo_movimento in (0, 1)
                    then 'ajuste'
                when c.tipo_movimento in (1, 2)
                     and upper(coalesce(c.tabela_link, '')) in ('TSAIDA_E', 'TOS', 'TPRODUTO')
                    then 'saida'
                when c.tipo_movimento in (1, 2)
                     and upper(coalesce(c.tabela_link, '')) = 'TNOTA_FISCAL'
                     and position('NF DE ENTRADA' in upper(coalesce(c.obs, ''))) = 0
                    then 'saida'
            end as classe
        from public.tproduto_cardex c
        join prod pr on pr.cod_produto = c.cod_produto
        where c.cod_empresa = %(empresa)s
          and c.cod_deposito = 1
          and c.tipo_movimento in (0, 1, 2)
          and c.dt_hora_movimentacao >= %(inicio)s::date
    ),
    os_compra as (
        select distinct x.cod_produto, x.cod_os_completo as os
        from public.tcom_aux_os x
        join prod pr on pr.cod_produto = x.cod_produto
        where x.cod_empresa = %(empresa)s
          and coalesce(x.cancelado, 0) = 0
          and coalesce(x.cod_ord_compra, 0) <> 0
          and x.cod_os_completo is not null
    ),
    doc as (
        -- Por documento de saida, como no SQL_CONSUMO_CARDEX: o estorno cita a
        -- saida original e se anula na soma.
        select m.codigo, m.documento, max(m.dia) as dia, sum(m.qtde) as liquido,
               bool_or(oc.os is not null) as para_os
        from mov m
        left join os_compra oc on oc.cod_produto = m.cod_produto and oc.os = m.os
        where m.classe = 'saida'
        group by m.codigo, m.documento
    )
"""

SQL_PLANEJAMENTO_MENSAL = _SQL_PLANEJAMENTO_BASE + """
    ,
    ajuste as (
        -- Inventario: so' o liquido negativo do mes e' perda (o GRV zera o
        -- saldo e lanca o contado; somar so' a baixa contaria o estoque todo).
        -- Vai separado da saida desde 23/11/2026: uma baixa de inventario
        -- caia inteira num mes e inflava o desvio e o minimo do ano todo
        -- (11 -> 39 num item de 10/mes). O Sync mostra, nao soma.
        select codigo, to_char(dia, 'YYYY-MM') as mes, sum(qtde) as liquido
        from mov where classe = 'ajuste'
        group by codigo, to_char(dia, 'YYYY-MM')
    )
    select codigo, mes, sum(saida) as saida, sum(saida_os) as saida_os, sum(perda_inventario) as perda_inventario
    from (
        select codigo, to_char(dia, 'YYYY-MM') as mes, -liquido as saida,
               case when para_os then -liquido else 0 end as saida_os, 0 as perda_inventario
        from doc where liquido < 0
        union all
        select codigo, mes, 0, 0, -liquido from ajuste where liquido < 0
    ) s
    group by codigo, mes
    order by codigo, mes
"""

SQL_PLANEJAMENTO_RETIRADAS = _SQL_PLANEJAMENTO_BASE + """
    -- Tamanho de uma retirada na janela do Sync (12 meses por padrao): e' o
    -- que dimensiona o minimo de item esporadico, onde media diaria nao
    -- significa nada.
    select codigo, count(*) as retiradas,
           percentile_cont(0.5) within group (order by -liquido) as p50,
           percentile_cont(0.8) within group (order by -liquido) as p80
    from doc
    where liquido < 0 and dia >= (current_date - make_interval(months => %(meses)s::int))
    group by codigo
"""

# Lead time = data da OC ate a entrada no deposito 1. A entrada (TCOMPRAS no
# kardex) liga na OC por tcom_ordem_compra - tcompras.cod_ordem_compra quase
# nunca vem preenchido (2 de 16.260 em 28/09/2026).
SQL_PLANEJAMENTO_LEAD_TIME = """
    with prod as (
        select p.codigo as cod_produto,
               regexp_replace(upper(trim(p.codigo_interno::text)), '[^A-Z0-9]', '', 'g') as codigo
        from public.tproduto p
        where p.cod_empresa = %(empresa)s
          and regexp_replace(upper(trim(p.codigo_interno::text)), '[^A-Z0-9]', '', 'g') = any(%(codigos)s::text[])
    ),
    entrada as (
        -- O estorno da entrada vem no mesmo documento com sinal negativo:
        -- entrada estornada inteira some.
        select pr.codigo, c.cod_produto,
               split_part(c.chave_primaria_link, ';', 2)::int as cod_compra,
               max(c.dt_hora_movimentacao) as dt_entrada
        from public.tproduto_cardex c
        join prod pr on pr.cod_produto = c.cod_produto
        where c.cod_empresa = %(empresa)s
          and c.cod_deposito = 1
          and c.tipo_movimento = 0
          and upper(coalesce(c.tabela_link, '')) = 'TCOMPRAS'
          and c.chave_primaria_link ~ '^[0-9]+;[0-9]+$'
          and c.dt_hora_movimentacao >= %(inicio)s::date
        group by pr.codigo, c.cod_produto, split_part(c.chave_primaria_link, ';', 2)
        having sum(coalesce(c.qtde_movimentada, 0)) > 0
    )
    select e.codigo, e.dt_entrada::date as dt_entrada, oc.dt_oc::date as dt_oc,
           (e.dt_entrada::date - oc.dt_oc::date) as dias, oc.codigo_oc, oc.fornecedor, oc.para_os
    from entrada e
    join lateral (
        -- NF com mais de uma OC do mesmo produto (4%% dos casos): a mais
        -- recente anterior a entrada e' a que foi atendida por ela.
        select o.codigo as codigo_oc, o.data as dt_oc,
               coalesce(nullif(trim(o.fornecedor), ''), '') as fornecedor,
               exists (
                   select 1 from public.tcom_aux_os x
                   where x.cod_empresa = o.cod_empresa and x.cod_ord_compra = o.codigo
                     and x.cod_produto = e.cod_produto and coalesce(x.cancelado, 0) = 0
                     and coalesce(x.cod_os, 0) <> 0
               ) as para_os
        from public.tcom_ordem_compra co
        join public.tord_com o on o.cod_empresa = co.cod_empresa and o.codigo = co.cod_ordem_compra
        where co.cod_empresa = %(empresa)s
          and co.cod_compra = e.cod_compra
          and coalesce(o.cancelado, 0) = 0
          and o.data <= e.dt_entrada
          and exists (
              select 1 from public.tord_aux a
              where a.cod_empresa = o.cod_empresa and a.cod_ord_compra = o.codigo and a.cod_produto = e.cod_produto
          )
        order by o.data desc
        limit 1
    ) oc on true
    order by e.codigo, e.dt_entrada
"""

SQL_PLANEJAMENTO_CADASTRO = """
    with prod as (
        select p.codigo as cod_produto, p.preco_custo, p.unidade,
               regexp_replace(upper(trim(p.codigo_interno::text)), '[^A-Z0-9]', '', 'g') as codigo
        from public.tproduto p
        where p.cod_empresa = %(empresa)s
          and regexp_replace(upper(trim(p.codigo_interno::text)), '[^A-Z0-9]', '', 'g') = any(%(codigos)s::text[])
    ),
    oc_12m as (
        select a.cod_produto, o.codigo,
               exists (
                   select 1 from public.tcom_aux_os x
                   where x.cod_empresa = o.cod_empresa and x.cod_ord_compra = o.codigo
                     and x.cod_produto = a.cod_produto and coalesce(x.cancelado, 0) = 0
                     and coalesce(x.cod_os, 0) <> 0
               ) as para_os
        from public.tord_aux a
        join prod pr on pr.cod_produto = a.cod_produto
        join public.tord_com o on o.cod_empresa = a.cod_empresa and o.codigo = a.cod_ord_compra
        where a.cod_empresa = %(empresa)s
          and coalesce(o.cancelado, 0) = 0
          and o.data >= (current_date - make_interval(months => %(meses)s::int))
        group by a.cod_produto, o.codigo, o.cod_empresa
    ),
    primeiro as (
        select c.cod_produto, min(c.dt_hora_movimentacao)::date as primeira_mov
        from public.tproduto_cardex c
        join prod pr on pr.cod_produto = c.cod_produto
        where c.cod_empresa = %(empresa)s and c.cod_deposito = 1 and c.tipo_movimento in (0, 1, 2)
        group by c.cod_produto
    )
    select pr.codigo, pr.preco_custo, pr.unidade, pm.primeira_mov,
           count(o.codigo) filter (where not o.para_os) as oc_estoque_12m,
           count(o.codigo) filter (where o.para_os) as oc_para_os_12m
    from prod pr
    left join primeiro pm on pm.cod_produto = pr.cod_produto
    left join oc_12m o on o.cod_produto = pr.cod_produto
    group by pr.codigo, pr.preco_custo, pr.unidade, pm.primeira_mov
"""


# Todos os fornecimentos (itens de OC) de um produto, com a 1a entrada no
# deposito 1 de cada OC. preco_unitario e' da UNIDADE DE COMPRA (PC de 6 m,
# CX com 12): o Sync converte por qtde_compra/qtde pra comparar fornecedores.
# Entrada estornada inteira (liquido <= 0 no documento) nao conta.
# A mesma consulta em lote (Excel da tela de Estoque com todos os itens, 17/11/2026):
# 1 consulta por item levava ~1,5 s e 1.300 itens passavam do limite do
# PythonAnywhere. `filtro` escolhe 1 codigo ou a lista.
_SQL_FORNECIMENTOS_BASE = """
    with prod as (
        select p.codigo as cod_produto,
               regexp_replace(upper(trim(p.codigo_interno::text)), '[^A-Z0-9]', '', 'g') as codigo
        from public.tproduto p
        where p.cod_empresa = %(empresa)s
          and regexp_replace(upper(trim(p.codigo_interno::text)), '[^A-Z0-9]', '', 'g') {filtro}
    )
    select pr.codigo as codigo_produto, o.codigo as ordem_compra, o.data::date as dt_oc, o.cod_fornecedor,
           coalesce(nullif(trim(f.razao_social), ''), nullif(trim(f.nome), ''), nullif(trim(o.fornecedor), ''), 'Fornecedor nao informado') as fornecedor,
           regexp_replace(coalesce(f.cgc, ''), '[^0-9]', '', 'g') as cnpj,
           a.qtde, a.qtde_compra, a.unidade as unidade_compra, a.unidade_est, a.preco_unitario, a.qtde_entregue,
           exists (
               select 1 from public.tcom_aux_os x
               where x.cod_empresa = o.cod_empresa and x.cod_ord_compra = o.codigo
                 and x.cod_produto = a.cod_produto and coalesce(x.cancelado, 0) = 0
                 and coalesce(x.cod_os, 0) <> 0
           ) as para_os,
           ent.dt_entrada
    from public.tord_aux a
    join prod pr on pr.cod_produto = a.cod_produto
    join public.tord_com o on o.cod_empresa = a.cod_empresa and o.codigo = a.cod_ord_compra
    left join public.tfornece f on f.cod_empresa = o.cod_empresa and f.codigo = o.cod_fornecedor
    left join lateral (
        select min(e.dt) as dt_entrada
        from (
            select min(k.dt_hora_movimentacao)::date as dt, sum(coalesce(k.qtde_movimentada, 0)) as liquido
            from public.tcom_ordem_compra co
            join public.tproduto_cardex k
              on k.cod_empresa = co.cod_empresa
             and upper(coalesce(k.tabela_link, '')) = 'TCOMPRAS'
             and k.chave_primaria_link = co.cod_empresa::text || ';' || co.cod_compra::text
             and k.cod_produto = a.cod_produto
             and k.cod_deposito = 1
             and k.tipo_movimento = 0
            where co.cod_empresa = o.cod_empresa and co.cod_ordem_compra = o.codigo
              and k.dt_hora_movimentacao >= o.data
            group by co.cod_compra
        ) e
        where e.liquido > 0
    ) ent on true
    where a.cod_empresa = %(empresa)s
      and coalesce(o.cancelado, 0) = 0
      and o.data >= %(inicio)s::date
    order by o.data desc, o.codigo desc
"""
SQL_FORNECIMENTOS_PRODUTO = _SQL_FORNECIMENTOS_BASE.format(filtro="= %(codigo)s")
SQL_FORNECIMENTOS_PRODUTOS = _SQL_FORNECIMENTOS_BASE.format(filtro="= any(%(codigos)s::text[])")


# Cardex (Logistica > Inventario > Cardex). A bridge so' devolve o movimento
# cru; saldo, custo medio e valorizacao sao calculados no Sync, que pode
# mudar a regra sem redeploy da VM. Tipos 3-6 (reserva/solicitacao) nao
# movem estoque e ficam de fora; 8 e 9 vem para o Sync decidir.
# O custo NAO esta no kardex: vem da NF de entrada (tcompras + tcom_aux). As
# colunas de valor/imposto da tcom_aux ainda nao foram confirmadas no GRV
# real, entao vao como jsonb filtrado por nome (mesmo recurso do Comex) e o
# Sync escolhe - ver /api/erp/estoque/cardex-diag para calibrar.
_CARDEX_TIPOS = "(0, 1, 2, 8, 9)"
# Nomes reais conferidos em 02/10/2026: total, qtde_estoque, vl_icms, vpis_q09,
# vcofins_s11, vfrete_i15, vseg_i16 (seguro) e vdesc_i17 (desconto) - os dois
# ultimos nao casavam com "seguro"/"desconto" e ficavam de fora.
_CARDEX_CHAVES_NF = (
    r"^(cod_produto|cod_interno|qtde|qtde_compra|qtde_estoque|qcom|quantidade|unidade|unidade_est|numero_item|cfop|produto|cst_n12)$"
    r"|valor|vl_|vlr|preco|custo|total|icms|pis|cofins|ipi|ibs|cbs|frete|seguro|vseg|desconto|vdesc|despesa|outras"
)

SQL_CARDEX_PRODUTOS = """
    with saldo as (
        select d.cod_produto, d.cod_deposito, sum(coalesce(d.qtde_total, 0))::double precision as qtde
        from public.tproduto_deposito d
        where d.cod_empresa = %(empresa)s
        group by d.cod_produto, d.cod_deposito
    ),
    com_mov as (
        select distinct c.cod_produto
        from public.tproduto_cardex c
        where c.cod_empresa = %(empresa)s
          and c.tipo_movimento in """ + _CARDEX_TIPOS + """
          and c.dt_hora_movimentacao >= %(desde)s::date
    )
    select p.codigo as cod_produto,
           trim(p.codigo_interno::text) as codigo_interno,
           regexp_replace(upper(trim(p.codigo_interno::text)), '[^A-Z0-9]', '', 'g') as codigo,
           coalesce(p.nome, '') as descricao,
           coalesce(nullif(p.unidade, ''), nullif(p.unidade_compra, ''), 'UN') as unidade,
           coalesce(f.nome, '') as familia,
           coalesce(p.cod_grupo::text, '') as grupo,
           p.preco_custo::double precision as preco_custo,
           (select jsonb_object_agg(e.k, e.v) from jsonb_each(to_jsonb(p)) as e(k, v) where e.k ~* '(ncm|fiscal)') as fiscal,
           coalesce(
               (select jsonb_object_agg(s.cod_deposito::text, s.qtde) from saldo s where s.cod_produto = p.codigo),
               '{}'::jsonb
           ) as saldos
    from public.tproduto p
    left join public.tfamilia f on f.cod_empresa = p.cod_empresa and f.codigo = p.cod_familia
    where p.cod_empresa = %(empresa)s
      and coalesce(nullif(trim(p.codigo_interno), ''), '') <> ''
      {filtro}
"""
_CARDEX_FILTRO_TODOS = """
      and (
          exists (select 1 from saldo s where s.cod_produto = p.codigo and abs(s.qtde) > 0.000001)
          or p.codigo in (select cod_produto from com_mov)
      )
"""
_CARDEX_FILTRO_CODIGO = """
      and regexp_replace(upper(trim(p.codigo_interno::text)), '[^A-Z0-9]', '', 'g') = %(codigo)s
"""

# saldo / saldo_ant: o GRV grava em cada linha o qtde_total do deposito DEPOIS
# dela. A variacao entre a linha e a anterior (qualquer tipo, mesmo produto e
# deposito) e' o que realmente mexeu no estoque - o Sync usa isso em vez da
# quantidade lancada (ver _qtde_efetiva no logistica_cardex_service). O lag
# olha 400 dias para tras: produto parado ha mais que isso vem com saldo_ant
# nulo e o Sync cai na quantidade lancada.
SQL_CARDEX_MOVIMENTOS = """
    select c.id, c.cod_produto, c.cod_deposito, c.data, c.tipo, c.qtde, c.tabela, c.chave, c.obs, c.saldo, c.saldo_ant
    from (
        select k.id::text as id,
               k.cod_produto,
               k.cod_deposito,
               k.dt_hora_movimentacao as data,
               k.tipo_movimento as tipo,
               coalesce(k.qtde_movimentada, 0)::double precision as qtde,
               upper(coalesce(k.tabela_link, '')) as tabela,
               coalesce(k.chave_primaria_link::text, '') as chave,
               coalesce(k.obs, '') as obs,
               k.qtde_total::double precision as saldo,
               lag(k.qtde_total) over (
                   partition by k.cod_produto, k.cod_deposito order by k.dt_hora_movimentacao, k.id
               )::double precision as saldo_ant
        from public.tproduto_cardex k
        where k.cod_empresa = %(empresa)s
          and k.dt_hora_movimentacao >= (%(desde)s::date - 400)
          {filtro_ate}
          {filtro_produto}
    ) c
    where c.tipo in """ + _CARDEX_TIPOS + """
      and c.data >= %(desde)s::date
    order by c.data, c.id
"""

# Abertura do Cardex quando nao ha mes fechado: a ultima linha do kardex do
# deposito 1 ANTES do periodo traz o saldo (qtde_total) e o custo do GRV
# naquele momento. E' como a Contabilidade abre a ficha (19-01-00564 em
# 09/2026: 4.518,62 kg a 4,14 = saldo e vl_custo da ultima linha de 31/08).
# Deposito 1 fixo: e' o deposito do Cardex (DEPOSITO_CARDEX no Sync).
SQL_CARDEX_ABERTURA = """
    select distinct on (k.cod_produto)
           k.cod_produto,
           k.qtde_total::double precision as qtde,
           coalesce(nullif(k.vl_custo, 0), k.vl_custo_fiscal)::double precision as custo,
           k.dt_hora_movimentacao as data
    from public.tproduto_cardex k
    where k.cod_empresa = %(empresa)s
      and k.cod_deposito = 1
      and k.dt_hora_movimentacao < %(desde)s::date
      {filtro_produto}
    order by k.cod_produto, k.dt_hora_movimentacao desc, k.id desc
"""

# Soma de tudo o que o kardex ja' moveu (desde 18/06/2019), por deposito e
# tipo: comparada com o saldo do tproduto_deposito diz se o kardex fecha.
SQL_CARDEX_HISTORICO = """
    select c.cod_produto, c.cod_deposito, c.tipo_movimento,
           sum(coalesce(c.qtde_movimentada, 0))::double precision as qtde
    from public.tproduto_cardex c
    where c.cod_empresa = %(empresa)s
      and c.tipo_movimento in """ + _CARDEX_TIPOS + """
      {filtro_produto}
    group by c.cod_produto, c.cod_deposito, c.tipo_movimento
"""

SQL_CARDEX_NF_CABECALHO = """
    select tc.codigo as cod_compra, tc.n_nf, tc.dt_nf,
           coalesce(nullif(trim(tc.fornecedor), ''), '') as fornecedor,
           coalesce(tc.chv_nfe, '') as chave_nfe,
           coalesce(tc.cfop::text, '') as cfop
    from public.tcompras tc
    where tc.cod_empresa = %(empresa)s and tc.codigo = any(%(compras)s)
"""

SQL_CARDEX_NF_ITENS = """
    select a.realciona_auto as cod_compra,
           (select jsonb_object_agg(e.k, e.v) from jsonb_each(to_jsonb(a)) as e(k, v) where e.k ~* %(chaves)s) as campos
    from public.tcom_aux a
    where a.cod_empresa = %(empresa)s and a.realciona_auto = any(%(compras)s)
"""


# Movimentacao de estoque do dia (Logistica > Inventario > Movimentacao). So'
# o deposito 1 e so' o que mexe em quantidade: 0 entrada, 1 saida, 2
# transferencia (sai de um deposito e entra no outro) e 9 transformacao.
# Reserva/solicitacao (3-6), custo (7) e retroativo (8) ficam de fora. A
# classificacao (NF, producao, saida p/ OS...) e' feita no Sync.
SQL_ESTOQUE_MOVIMENTOS = """
    select k.id::text as id,
           k.dt_hora_movimentacao as data,
           k.tipo_movimento as tipo,
           coalesce(k.qtde_movimentada, 0)::double precision as qtde,
           k.qtde_total::double precision as saldo,
           upper(coalesce(k.tabela_link, '')) as tabela,
           coalesce(k.chave_primaria_link::text, '') as chave,
           coalesce(k.obs, '') as obs,
           coalesce(k.usuario, '') as usuario,
           coalesce(nullif(k.vl_custo_fiscal, 0), nullif(k.vl_custo, 0), p.preco_custo_fiscal, p.preco_custo, 0)::double precision as custo,
           trim(p.codigo_interno::text) as codigo,
           coalesce(p.nome, '') as descricao,
           coalesce(nullif(p.unidade, ''), 'UN') as unidade,
           coalesce(f.nome, '') as familia
    from public.tproduto_cardex k
    join public.tproduto p on p.cod_empresa = k.cod_empresa and p.codigo = k.cod_produto
    left join public.tfamilia f on f.cod_empresa = p.cod_empresa and f.codigo = p.cod_familia
    where k.cod_empresa = %(empresa)s
      and k.cod_deposito = 1
      and k.tipo_movimento in (0, 1, 2, 9)
      and k.dt_hora_movimentacao >= %(inicio)s::date
      and k.dt_hora_movimentacao < %(fim)s::date + 1
      and abs(coalesce(k.qtde_movimentada, 0)) > 0.000001
    order by k.dt_hora_movimentacao, k.id
"""


def _cardex_grv(
    cur,
    *,
    empresa: int,
    desde: date,
    ate: date | None,
    codigo: str | None,
    conciliar: bool,
    apenas_historico: bool = False,
) -> dict[str, Any]:
    params: dict[str, Any] = {"empresa": empresa, "desde": desde, "ate": ate, "codigo": codigo}
    cur.execute(
        SQL_CARDEX_PRODUTOS.replace("{filtro}", _CARDEX_FILTRO_CODIGO if codigo else _CARDEX_FILTRO_TODOS),
        params,
    )
    cols = [desc[0] for desc in cur.description]
    produtos = [dict(zip(cols, row)) for row in cur.fetchall()]

    filtro_produto = ""
    if codigo:
        if not produtos:
            return {"produtos": [], "movimentos": [], "notas": {}, "historico": [], "depositos": []}
        params["produtos"] = [p["cod_produto"] for p in produtos]
        filtro_produto = "and c.cod_produto = any(%(produtos)s)"
    movimentos: list[dict[str, Any]] = []
    if not apenas_historico:
        cur.execute(SQL_CARDEX_ABERTURA.replace("{filtro_produto}", filtro_produto.replace("c.cod_produto", "k.cod_produto")), params)
        aberturas = {
            cod: {"qtde": qtde, "custo": custo, "data": data.isoformat() if data else None}
            for cod, qtde, custo, data in cur.fetchall()
        }
        for produto in produtos:
            produto["abertura"] = aberturas.get(produto["cod_produto"])
        cur.execute(
            SQL_CARDEX_MOVIMENTOS
            .replace("{filtro_ate}", "and k.dt_hora_movimentacao < (%(ate)s::date + 1)" if ate else "")
            .replace("{filtro_produto}", filtro_produto.replace("c.cod_produto", "k.cod_produto")),
            params,
        )
        cols = [desc[0] for desc in cur.description]
        movimentos = [dict(zip(cols, row)) for row in cur.fetchall()]

    # Entrada de compra: chave_primaria_link = "empresa;cod_compra".
    compras = sorted({
        int(m["chave"].split(";")[1])
        for m in movimentos
        if m["tabela"] == "TCOMPRAS" and re.match(r"^\d+;\d+$", m["chave"] or "")
    })
    notas: dict[str, dict[str, Any]] = {}
    if compras:
        cur.execute(SQL_CARDEX_NF_CABECALHO, {"empresa": empresa, "compras": compras})
        cols = [desc[0] for desc in cur.description]
        for row in cur.fetchall():
            nf = dict(zip(cols, row))
            notas[str(nf["cod_compra"])] = {**nf, "itens": []}
        cur.execute(SQL_CARDEX_NF_ITENS, {"empresa": empresa, "compras": compras, "chaves": _CARDEX_CHAVES_NF})
        for cod_compra, campos in cur.fetchall():
            notas.setdefault(str(cod_compra), {"cod_compra": cod_compra, "itens": []})["itens"].append(campos or {})

    historico = []
    if conciliar or apenas_historico:
        cur.execute(SQL_CARDEX_HISTORICO.replace("{filtro_produto}", filtro_produto), params)
        historico = [
            {"cod_produto": cod, "deposito": dep, "tipo": tipo, "qtde": float(qt or 0)}
            for cod, dep, tipo, qt in cur.fetchall()
        ]

    cur.execute("select to_jsonb(d) from public.tdeposito d")
    depositos = []
    for (linha,) in cur.fetchall():
        linha = linha or {}
        if linha.get("cod_empresa") not in (None, empresa):
            continue
        depositos.append({
            "codigo": linha.get("codigo"),
            "nome": next(
                (str(linha[k]).strip() for k in ("descricao", "nome", "deposito", "nome_deposito") if str(linha.get(k) or "").strip()),
                "",
            ),
        })

    return {"produtos": produtos, "movimentos": movimentos, "notas": notas, "historico": historico, "depositos": depositos}


# Trilha de uma ordem de faturamento. O GRV NAO grava quem criou a OF
# (tordem_fat nao tem usuario e thistorico_alteracoes nao cobre a tabela -
# conferido em 13/10/2026 com a OF 1724), entao a trilha e' o que existe em
# volta dela: os estagios do orcamento e os movimentos de kardex dos itens.
SQL_TRILHA_OF_CABECALHO = """
    select codigo, cliente, numero_nf, u_dt_solicitacao_fat
    from public.tordem_fat
    where cod_empresa = %(empresa)s and codigo = %(of)s
"""

SQL_TRILHA_OF_ESTAGIOS = """
    select distinct o.n_orcamento::text as orcamento, e.estagio, e.data, e.usuario
    from public.tordem_fat_itens i
    join public.torcamento o
      on o.cod_empresa = i.cod_empresa and o.n_orcamento::text = i.n_orcamento::text
    join public.torcamento_estagios e
      on e.cod_empresa = o.cod_empresa and e.cod_orcamento = o.codigo
    where i.cod_empresa = %(empresa)s and i.cod_ordem_fat = %(of)s
      and coalesce(i.n_orcamento::text, '') <> ''
    order by e.data
"""

# So' os movimentos dos itens da OF que citam o orcamento dela (entrada de
# producao, solicitacao de material) ou a NF dela. Um evento gera varias
# linhas no kardex (fisico, reservado, solicitado, 1 por item) com
# milissegundos de diferenca: fica 1 por documento/usuario/dia, com a hora da
# primeira e a observacao mais informativa.
SQL_TRILHA_OF_KARDEX = """
    with itens as (
        select distinct i.cod_produto, i.cod_interno, coalesce(i.n_orcamento::text, '') as orcamento
        from public.tordem_fat_itens i
        where i.cod_empresa = %(empresa)s and i.cod_ordem_fat = %(of)s
    )
    select min(c.dt_hora_movimentacao) as data,
           c.tabela_link, c.chave_primaria_link, c.usuario,
           count(distinct c.cod_produto) as itens,
           max(c.obs) filter (where c.tipo_movimento in (0, 1)) as obs_principal,
           max(c.obs) as obs
    from public.tproduto_cardex c
    join itens it on it.cod_produto = c.cod_produto
    where c.cod_empresa = %(empresa)s
      and (
        (c.tabela_link = 'TNOTA_FISCAL' and %(nf)s <> '' and split_part(c.chave_primaria_link, ';', 5) = %(nf)s)
        or (it.orcamento <> '' and c.obs ~* ('OR[ÇC]AMENTO:? *' || it.orcamento || '([^0-9]|$)'))
      )
    group by c.tabela_link, c.chave_primaria_link, c.usuario, c.dt_hora_movimentacao::date
    order by 1
"""


# Sugestao de mascara de imposto no Documento de Entrada. A entrada no GRV nao
# guarda o codigo da mascara, so os impostos que ela aplicou; o Sync compara
# esses impostos com as mascaras pra descobrir qual foi usada.
SQL_FISCAL_MASCARAS = """
    select codigo, descricao, cod_situacao_tributaria, icms, cst_ipi, cst_pis, aliquota_pis,
           cst_cofins, aliquota_cofins, numero_plano_contas
    from public.tmascara_impostos
    where cod_empresa = %(empresa)s
"""

SQL_FISCAL_FAMILIAS = """
    select regexp_replace(upper(trim(p.codigo_interno::text)), '[^A-Z0-9]', '', 'g') as produto, fam.nome as familia
    from public.tproduto p
    left join public.tfamilia fam on fam.cod_empresa = p.cod_empresa and fam.codigo = p.cod_familia
    where p.cod_empresa = %(empresa)s
      and regexp_replace(upper(trim(p.codigo_interno::text)), '[^A-Z0-9]', '', 'g') = any(%(produtos)s::text[])
"""

# Impostos de cada item ja lancado dos produtos pedidos. So 4 meses: o
# criterio do fiscal muda e, no teste de 19/10/2026, historico de 2 anos
# acertou menos que o de 4 meses.
SQL_FISCAL_HISTORICO = """
    select regexp_replace(upper(trim(p.codigo_interno::text)), '[^A-Z0-9]', '', 'g') as produto,
           regexp_replace(coalesce(f.cgc, ''), '[^0-9]', '', 'g') as cnpj,
           c.dt_lancamento, a.cfop, a.cst_n12, a.percentual_icms, a.cst_ipi, a.cst_q06, a.cst_s06,
           a.numero_plano_contas
    from public.tcompras c
    join public.tcom_aux a on a.cod_empresa = c.cod_empresa and a.realciona_auto = c.codigo
    join public.tproduto p on p.cod_empresa = a.cod_empresa and p.codigo = a.cod_produto
    left join public.tfornece f on f.cod_empresa = c.cod_empresa and f.codigo = c.cod_fornecedor
    where c.cod_empresa = %(empresa)s
      and c.dt_lancamento >= current_date - 120
      and regexp_replace(upper(trim(p.codigo_interno::text)), '[^A-Z0-9]', '', 'g') = any(%(produtos)s::text[])
    order by c.dt_lancamento desc
    limit 5000
"""

# Produto sem lancamento: o que a mesma familia costuma receber (1 ano, por
# mes - o criterio do fiscal muda e o Sync pesa mais o recente).
SQL_FISCAL_USO_FAMILIA = """
    select fam.nome as familia, date_trunc('month', c.dt_lancamento)::date as mes,
           a.cfop, a.cst_n12, a.percentual_icms, a.cst_ipi, a.cst_q06, a.cst_s06,
           a.numero_plano_contas, count(*) as n
    from public.tcompras c
    join public.tcom_aux a on a.cod_empresa = c.cod_empresa and a.realciona_auto = c.codigo
    join public.tproduto p on p.cod_empresa = a.cod_empresa and p.codigo = a.cod_produto
    join public.tfamilia fam on fam.cod_empresa = p.cod_empresa and fam.codigo = p.cod_familia
    where c.cod_empresa = %(empresa)s
      and c.dt_lancamento >= current_date - 365
      and fam.nome = any(%(familias)s::text[])
    group by 1, 2, 3, 4, 5, 6, 7, 8, 9
"""

_FISCAL_COLUNAS = ("cfop", "cst", "icms", "cst_ipi", "cst_pis", "cst_cofins", "conta")


def _fiscal_mascaras_sugestao(cur, empresa: int, produtos: list[str]) -> dict[str, Any]:
    params = {"empresa": empresa, "produtos": produtos}
    cur.execute(SQL_FISCAL_MASCARAS, params)
    mascaras = [
        {"codigo": cod, "descricao": desc, "cst": cst, "icms": icms, "cst_ipi": cst_ipi, "cst_pis": cst_pis,
         "aliquota_pis": apis, "cst_cofins": cst_cof, "aliquota_cofins": acof, "conta": conta}
        for cod, desc, cst, icms, cst_ipi, cst_pis, apis, cst_cof, acof, conta in cur.fetchall()
    ]
    familias: dict[str, str] = {}
    historico: list[dict[str, Any]] = []
    uso_familia: list[dict[str, Any]] = []
    if produtos:
        cur.execute(SQL_FISCAL_FAMILIAS, params)
        familias = {produto: familia or "" for produto, familia in cur.fetchall()}
        cur.execute(SQL_FISCAL_HISTORICO, params)
        historico = [
            {"produto": produto, "cnpj": cnpj, "dt_lancamento": dt, **dict(zip(_FISCAL_COLUNAS, resto))}
            for produto, cnpj, dt, *resto in cur.fetchall()
        ]
        nomes = sorted({f for f in familias.values() if f})
        if nomes:
            cur.execute(SQL_FISCAL_USO_FAMILIA, {"empresa": empresa, "familias": nomes})
            uso_familia = [
                {"familia": familia, "mes": mes, **dict(zip(_FISCAL_COLUNAS, resto[:-1])), "n": int(resto[-1] or 0)}
                for familia, mes, *resto in cur.fetchall()
            ]
    return {"mascaras": mascaras, "familias": familias, "historico": historico, "uso_familia": uso_familia}


def _trilha_ordem_fat(cur, empresa: int, cod_ordem_fat: int) -> dict[str, Any] | None:
    params = {"empresa": empresa, "of": cod_ordem_fat}
    cur.execute(SQL_TRILHA_OF_CABECALHO, params)
    cabecalho = cur.fetchone()
    if not cabecalho:
        return None
    _, cliente, numero_nf, dt_solicitacao = cabecalho
    nf = str(numero_nf or "").strip()
    nf = "" if nf == "0" else nf

    cur.execute(SQL_TRILHA_OF_ESTAGIOS, params)
    estagios = [
        {"orcamento": orcamento, "estagio": estagio, "data": data, "usuario": usuario}
        for orcamento, estagio, data, usuario in cur.fetchall()
    ]
    cur.execute(SQL_TRILHA_OF_KARDEX, {**params, "nf": nf})
    movimentos = [
        {
            "data": data,
            "tabela": tabela,
            "chave": chave,
            "usuario": usuario,
            "itens": int(itens or 0),
            "obs": obs_principal or obs,
        }
        for data, tabela, chave, usuario, itens, obs_principal, obs in cur.fetchall()
    ]
    return {
        "cod_ordem_fat": cod_ordem_fat,
        "cliente": cliente,
        "numero_nf": nf,
        "dt_solicitacao_fat": dt_solicitacao,
        "estagios": estagios,
        "movimentos": movimentos,
    }


def _planejamento_estoque(cur, *, empresa: int, codigos: list[str], inicio: date, meses: int = 12) -> dict[str, dict[str, Any]]:
    """Historico cru por codigo; as contas (classificacao, minimo, lote) ficam
    no Sync, que tem os parametros e pode mudar sem redeploy da VM. `meses` e'
    a janela das retiradas e das OCs; os nomes "_12m" ficaram por
    compatibilidade com o Sync antigo."""
    params = {"empresa": empresa, "codigos": codigos, "inicio": inicio, "meses": meses}
    por_codigo: dict[str, dict[str, Any]] = {
        codigo: {
            "serie_mensal": [],
            "retiradas_12m": {"quantidade": 0, "p50": None, "p80": None},
            "lead_times": [],
            "preco_custo": None,
            "unidade": "",
            "primeira_movimentacao": None,
            "oc_estoque_12m": 0,
            "oc_para_os_12m": 0,
        }
        for codigo in codigos
    }

    cur.execute(SQL_PLANEJAMENTO_MENSAL, params)
    for codigo, mes, saida, saida_os, perda_inventario in cur.fetchall():
        if codigo in por_codigo:
            por_codigo[codigo]["serie_mensal"].append({
                "mes": mes, "saida": round(float(saida or 0), 6), "saida_os": round(float(saida_os or 0), 6),
                "perda_inventario": round(float(perda_inventario or 0), 6),
            })

    cur.execute(SQL_PLANEJAMENTO_RETIRADAS, params)
    for codigo, retiradas, p50, p80 in cur.fetchall():
        if codigo in por_codigo:
            por_codigo[codigo]["retiradas_12m"] = {
                "quantidade": int(retiradas or 0),
                "p50": round(float(p50), 6) if p50 is not None else None,
                "p80": round(float(p80), 6) if p80 is not None else None,
            }

    cur.execute(SQL_PLANEJAMENTO_LEAD_TIME, params)
    for codigo, dt_entrada, dt_oc, dias, codigo_oc, fornecedor, para_os in cur.fetchall():
        if codigo in por_codigo:
            por_codigo[codigo]["lead_times"].append({
                "dt_entrada": dt_entrada.isoformat() if dt_entrada else None,
                "dt_oc": dt_oc.isoformat() if dt_oc else None,
                "dias": int(dias or 0),
                "ordem_compra": str(codigo_oc or ""),
                "fornecedor": str(fornecedor or ""),
                "para_os": bool(para_os),
            })

    cur.execute(SQL_PLANEJAMENTO_CADASTRO, params)
    for codigo, preco_custo, unidade, primeira_mov, oc_estoque, oc_para_os in cur.fetchall():
        if codigo in por_codigo:
            por_codigo[codigo].update({
                "preco_custo": float(preco_custo) if preco_custo is not None else None,
                "unidade": str(unidade or "").strip(),
                "primeira_movimentacao": primeira_mov.isoformat() if primeira_mov else None,
                "oc_estoque_12m": int(oc_estoque or 0),
                "oc_para_os_12m": int(oc_para_os or 0),
            })
    return por_codigo


def _detectar_fonte_kardex(
    cur,
    *,
    data_inicio: date,
    data_fim: date,
    empresa: int,
    codigos: list[str],
) -> dict[str, Any] | None:
    candidatos = [
        "tkardex",
        "t_kardex",
        "tkardex_produto",
        "tmov_estoque",
        "tmovimento_estoque",
        "tproduto_movimento",
        "tproduto_mov",
        "tmov_produto",
    ]
    code_cols = ["codigo_interno", "cod_interno", "codigo", "cod_produto", "produto"]
    date_cols = ["data_movimento", "dt_movimento", "data", "dt_lancamento", "dt_emissao", "dt"]
    qty_cols = ["qtde", "quantidade", "qtd", "qtde_movimentada", "volume"]
    tipo_cols = ["tipo_movimento", "tp_movimento", "movimento", "operacao", "natureza"]
    saldo_cols = ["saldo", "qtde_saldo", "saldo_atual"]
    empresa_cols = ["cod_empresa", "empresa"]

    codigo_produto_normalizado = "regexp_replace(upper(trim(p.codigo_interno::text)), '[^A-Z0-9]', '', 'g')"
    sql_saida_industrial = f"""
        select
            {codigo_produto_normalizado} as codigo_interno,
            coalesce(h.dt_efetiva::date, h.data::date) as data_movimento,
            coalesce(i.qtde, 0)::double precision as quantidade,
            coalesce(h.tipo_movimento_estoque, '')::text as tipo_movimento,
            null::double precision as saldo
        from public.tsaidaax i
        join public.tsaida_e h
          on h.cod_empresa = i.cod_empresa and h.codigo = i.cod_rel
        join public.tproduto p
          on p.cod_empresa = i.cod_empresa and p.codigo = i.cod_produto
        where coalesce(h.dt_efetiva::date, h.data::date) between %s and %s
          and i.cod_empresa = %s
          -- So saida do deposito 1, o mesmo do saldo da tela. A transferencia
          -- 1 -> 2/3 ("em producao") E' o consumo da fabrica e entra; saida de
          -- outros depositos nao mexe no saldo mostrado e nao pode entrar.
          and i.cod_deposito = 1
          and {codigo_produto_normalizado} = any(%s::text[])
    """
    fontes = [{
        "tabela": "public.tsaida_e + public.tsaidaax",
        "sql": sql_saida_industrial,
        "tem_empresa": True,
    }]

    def contar_movimentos(fonte: dict) -> int:
        parametros = [data_inicio, data_fim]
        if fonte["tem_empresa"]:
            parametros.append(empresa)
        parametros.append(codigos)
        try:
            cur.execute("SAVEPOINT fonte_kardex")
            cur.execute(f"select count(*) from ({fonte['sql']}) as movimentos", tuple(parametros))
            total = int(cur.fetchone()[0] or 0)
            cur.execute("RELEASE SAVEPOINT fonte_kardex")
            return total
        except Exception:
            cur.execute("ROLLBACK TO SAVEPOINT fonte_kardex")
            cur.execute("RELEASE SAVEPOINT fonte_kardex")
            return 0

    for tabela in candidatos:
        cur.execute(
            """
            select column_name
            from information_schema.columns
            where table_schema = 'public' and table_name = %s
            """,
            (tabela,),
        )
        cols = {str(row[0]).strip().lower() for row in cur.fetchall() if row and row[0]}
        if not cols:
            continue

        code_col = next((c for c in code_cols if c in cols), None)
        date_col = next((c for c in date_cols if c in cols), None)
        qty_col = next((c for c in qty_cols if c in cols), None)
        if not code_col or not date_col or not qty_col:
            continue

        tipo_col = next((c for c in tipo_cols if c in cols), None)
        saldo_col = next((c for c in saldo_cols if c in cols), None)
        empresa_col = next((c for c in empresa_cols if c in cols), None)

        select_tipo = f"{_safe_ident(tipo_col)}::text" if tipo_col else "''::text"
        select_saldo = f"{_safe_ident(saldo_col)}::double precision" if saldo_col else "null::double precision"

        filtros = [f"{_safe_ident(date_col)}::date between %s and %s"]
        if empresa_col:
            filtros.append(f"{_safe_ident(empresa_col)} = %s")
        codigo_normalizado = f"regexp_replace(upper(trim({_safe_ident(code_col)}::text)), '[^A-Z0-9]', '', 'g')"
        filtros.append(f"{codigo_normalizado} = any(%s::text[])")

        sql = f"""
            select
                {codigo_normalizado} as codigo_interno,
                {_safe_ident(date_col)}::date as data_movimento,
                coalesce({_safe_ident(qty_col)}, 0)::double precision as quantidade,
                {select_tipo} as tipo_movimento,
                {select_saldo} as saldo
            from public.{_safe_ident(tabela)}
            where {' and '.join(filtros)}
        """
        fonte = {
            "tabela": f"public.{tabela}",
            "sql": sql,
            "tem_empresa": bool(empresa_col),
        }
        fonte["movimentos_encontrados"] = contar_movimentos(fonte)
        fontes.append(fonte)

    for fonte in fontes:
        fonte["movimentos_encontrados"] = contar_movimentos(fonte)

    if not fontes:
        return None
    fontes.sort(key=lambda fonte: int(fonte.get("movimentos_encontrados") or 0), reverse=True)
    return fontes[0]


def _compras_query_catalog() -> dict[str, str]:
    from conferencia_app.compras import queries as compras_queries

    return {
        name: value
        for name, value in vars(compras_queries).items()
        if name.startswith("SQL_") and isinstance(value, str)
    }


def _solicitacao_nf_query_catalog() -> dict[str, str]:
    from conferencia_app.services import solicitacao_nf_service

    return {
        name: value
        for name, value in vars(solicitacao_nf_service).items()
        if name.startswith("SQL_") and isinstance(value, str)
    }


def _registrar_facilities_na_bridge(app: Flask) -> None:
    app.config.from_object(Config)
    os.makedirs(app.instance_path, exist_ok=True)
    db.init_app(app)
    migrate.init_app(app, db)

    pages_bp = Blueprint("pages", __name__)

    @pages_bp.route("/")
    def home():
        return jsonify({"ok": True, "service": "erp-lancamento-api-bridge", "facilities": True})

    app.register_blueprint(auth_bp)
    app.register_blueprint(pages_bp)
    app.register_blueprint(facilities_bp)
    register_error_handlers(app)

    @app.before_request
    def before_request_logging():
        g.start_time = time.perf_counter()
        if "username" in session:
            now = datetime.now()
            last_activity_raw = session.get("last_activity")
            if last_activity_raw:
                last_activity = datetime.fromisoformat(last_activity_raw)
                timeout = timedelta(minutes=app.config.get("SESSION_TIMEOUT_MINUTES", 30))
                if now - last_activity > timeout:
                    session.clear()
            session["last_activity"] = now.isoformat()
            session.permanent = True

    @app.after_request
    def after_request_logging(response):
        elapsed_ms = (time.perf_counter() - g.start_time) * 1000
        app.logger.info("%s %s %s %.2fms", request.method, request.path, response.status_code, elapsed_ms)
        ctype = response.headers.get("Content-Type", "")
        if ctype.startswith("text/html") and "charset" not in ctype.lower():
            response.headers["Content-Type"] = "text/html; charset=utf-8"
        elif ctype.startswith("application/json") and "charset" not in ctype.lower():
            response.headers["Content-Type"] = "application/json; charset=utf-8"
        return response

    @app.context_processor
    def inject_access_control_helpers():
        from conferencia_app.auth import get_effective_permissions, has_permission

        perms = get_effective_permissions() if "username" in session else {}
        return {
            "can_access": lambda key: has_permission(key),
            "access_permissions": perms,
        }

    @app.context_processor
    def inject_asset_version():
        try:
            css_dir = os.path.join(app.static_folder or "", "css")
            mtimes = []
            for root_, _dirs, files in os.walk(css_dir):
                for fn in files:
                    if fn.endswith(".css"):
                        mtimes.append(os.path.getmtime(os.path.join(root_, fn)))
            asset_version = str(int(max(mtimes))) if mtimes else str(int(time.time()))
        except Exception:
            asset_version = str(int(time.time()))
        return {"asset_version": asset_version}

    # A bridge (VM ERP + ngrok) usa Postgres direto para ERP/Facilities e NAO
    # depende do banco da aplicacao (MySQL). Se esse banco estiver ausente ou
    # com schema desatualizado, o bootstrap nao deve derrubar a inicializacao.
    try:
        initialize_database(app)
    except Exception as exc:
        app.logger.warning(
            "initialize_database ignorado na bridge (%s: %s). "
            "A bridge ERP/Facilities usa Postgres direto e continua ativa.",
            type(exc).__name__,
            str(exc).splitlines()[0] if str(exc) else "sem detalhe",
        )


def create_app() -> Flask:
    app = Flask(
        __name__,
        template_folder=os.path.join(ROOT_DIR, "templates"),
        static_folder=os.path.join(ROOT_DIR, "static"),
        instance_path=os.path.join(ROOT_DIR, "instance"),
        instance_relative_config=True,
    )
    _registrar_facilities_na_bridge(app)

    @app.get("/health")
    def health():
        return jsonify({"ok": True, "service": "erp-lancamento-api-bridge", "facilities": True})

    @app.get("/api/erp/facilities-diagnostico")
    def facilities_diagnostico():
        cfg = _config()
        if not _authorized(cfg) and not _local_request():
            return jsonify({"erro": "nao_autorizado"}), 401
        try:
            from conferencia_app.services.facilities_grv_service import FacilitiesGRVService

            if hasattr(FacilitiesGRVService, "_listar_funcionarios_postgres"):
                funcionarios = FacilitiesGRVService._listar_funcionarios_postgres(ativos=True)
            else:
                funcionarios = FacilitiesGRVService.listar_funcionarios(ativos=True)
            if hasattr(FacilitiesGRVService, "_listar_materiais_epi_uniforme_postgres"):
                materiais = FacilitiesGRVService._listar_materiais_epi_uniforme_postgres(com_saldo=True)
            else:
                materiais = FacilitiesGRVService.listar_materiais_epi_uniforme(com_saldo=True)
            epi = next((m for m in materiais if m.get("tipo") == "epi"), None)
            uniforme = next((m for m in materiais if m.get("tipo") == "uniforme"), None)
            funcionario = next((f for f in funcionarios if str(f.get("codigo")) != "240"), None)
            return jsonify({
                "sucesso": True,
                "instance_path": app.instance_path,
                "postgres_configurado": bool(cfg.get("host") and cfg.get("database") and cfg.get("user")),
                "postgres_host": cfg.get("host") or "",
                "postgres_database": cfg.get("database") or "",
                "funcionarios_total": len(funcionarios),
                "materiais_total": len(materiais),
                "funcionario_exemplo": funcionario,
                "epi_exemplo": epi,
                "uniforme_exemplo": uniforme,
            })
        except Exception as exc:
            app.logger.exception("Falha no diagnostico Facilities GRV")
            return jsonify({"sucesso": False, "erro": str(exc), "instance_path": app.instance_path}), 500

    @app.post("/api/erp/facilities/funcionarios")
    def facilities_funcionarios_grv():
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 500
        try:
            payload = request.get_json(silent=True) or {}
            ativos = bool(payload.get("ativos", True))
            from conferencia_app.services.facilities_grv_service import FacilitiesGRVService

            app.logger.info("Facilities GRV: consultando funcionarios ativos=%s", ativos)
            if hasattr(FacilitiesGRVService, "_listar_funcionarios_postgres"):
                funcionarios = FacilitiesGRVService._listar_funcionarios_postgres(ativos=ativos)
            else:
                funcionarios = FacilitiesGRVService.listar_funcionarios(ativos=ativos)
            return jsonify({"sucesso": True, "funcionarios": funcionarios})
        except Exception as exc:
            app.logger.exception("Falha ao consultar funcionarios Facilities no GRV")
            return jsonify({"sucesso": False, "erro": str(exc)}), 500

    @app.post("/api/erp/facilities/materiais")
    def facilities_materiais_grv():
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 500
        try:
            payload = request.get_json(silent=True) or {}
            com_saldo = bool(payload.get("com_saldo", True))
            from conferencia_app.services.facilities_grv_service import FacilitiesGRVService

            app.logger.info("Facilities GRV: consultando materiais com_saldo=%s", com_saldo)
            if hasattr(FacilitiesGRVService, "_listar_materiais_epi_uniforme_postgres"):
                materiais = FacilitiesGRVService._listar_materiais_epi_uniforme_postgres(com_saldo=com_saldo)
            else:
                materiais = FacilitiesGRVService.listar_materiais_epi_uniforme(com_saldo=com_saldo)
            return jsonify({"sucesso": True, "materiais": materiais})
        except Exception as exc:
            app.logger.exception("Falha ao consultar materiais Facilities no GRV")
            return jsonify({"sucesso": False, "erro": str(exc)}), 500

    @app.post("/api/erp/facilities/saldo")
    def facilities_saldo_grv():
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 500
        try:
            payload = request.get_json(silent=True) or {}
            codigo = str(payload.get("codigo_interno") or "").strip()
            if not codigo:
                return jsonify({"sucesso": False, "erro": "codigo_interno_obrigatorio"}), 400
            from conferencia_app.services.facilities_grv_service import FacilitiesGRVService

            app.logger.info("Facilities GRV: consultando saldo codigo_interno=%s", codigo)
            if hasattr(FacilitiesGRVService, "_saldo_material_postgres"):
                saldo = FacilitiesGRVService._saldo_material_postgres(codigo)
            else:
                saldo = FacilitiesGRVService.saldo_material(codigo)
            return jsonify({"sucesso": True, "codigo_interno": codigo, "saldo": saldo})
        except Exception as exc:
            app.logger.exception("Falha ao consultar saldo Facilities no GRV")
            return jsonify({"sucesso": False, "erro": str(exc)}), 500

    @app.post("/api/erp/cadastro-workflow/materiais/buscar")
    def cadastro_workflow_buscar_materiais_grv():
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 500
        try:
            payload = request.get_json(silent=True) or {}
            codigo = str(payload.get("codigo") or "").strip().lower()
            descricao = str(payload.get("descricao") or "").strip().lower()
            limite = max(1, min(int(payload.get("limite") or 12), 30))
            if not codigo and not descricao:
                return jsonify({"sucesso": True, "materiais": []})

            filtros = []
            params: list[Any] = [1]
            if codigo:
                filtros.append("lower(coalesce(nullif(trim(p.codigo_interno), ''), p.codigo::text, '')) like %s")
                params.append(f"%{codigo}%")
            if descricao:
                filtros.append("lower(coalesce(nullif(trim(p.nome), ''), '')) like %s")
                params.append(f"%{descricao}%")
            params.append(limite)

            sql = f"""
                select
                    p.codigo::text as codigo_grv,
                    coalesce(nullif(trim(p.codigo_interno), ''), p.codigo::text) as codigo_material,
                    coalesce(nullif(trim(p.nome), ''), '') as descricao,
                    coalesce(nullif(trim(p.unidade), ''), nullif(trim(p.unidade_compra), ''), '') as unidade,
                    coalesce(f.nome, '') as familia,
                    coalesce(p.cod_grupo::text, '') as grupo,
                    coalesce(nullif(trim(p.localizacao_estoque), ''), '') as localizacao_estoque,
                    coalesce(p.inativo, 0) as inativo
                from public.tproduto p
                left join public.tfamilia f
                  on f.cod_empresa = p.cod_empresa
                 and f.codigo = p.cod_familia
                where p.cod_empresa = %s
                  and coalesce(nullif(trim(p.nome), ''), '') <> ''
                  and ({' or '.join(filtros)})
                order by coalesce(p.inativo, 0), p.codigo desc
                limit %s
            """

            with _conectar(cfg) as conn:
                with conn.cursor() as cur:
                    cur.execute(sql, tuple(params))
                    cols = [desc[0] for desc in cur.description]
                    rows = [dict(zip(cols, row)) for row in cur.fetchall()]

            return jsonify({"sucesso": True, "materiais": rows})
        except Exception as exc:
            app.logger.exception("Falha ao consultar materiais do cadastro workflow no GRV")
            return jsonify({"sucesso": False, "erro": str(exc)}), 500

    @app.post("/api/erp/lancamentos")
    def consultar_lancamentos():
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 500

        try:
            table = _validar_table(cfg["table"])
            payload = request.get_json(silent=True) or {}
            chaves = payload.get("chaves") or []
            if not isinstance(chaves, list):
                return jsonify({"erro": "chaves_deve_ser_lista"}), 400

            resultados: dict[str, dict[str, Any]] = {}
            status: dict[str, str] = {}
            sql_com_data = f"""
                SELECT c.codigo, c.dt_nf, c.chv_nfe,
                       regexp_replace(coalesce(f.cgc, ''), '\\D', '', 'g') as fornecedor_cnpj,
                       coalesce(nullif(c.fornecedor, ''), f.razao_social, f.nome) as fornecedor_nome
                FROM {table} c
                LEFT JOIN public.tfornece f
                  ON f.cod_empresa = c.cod_empresa AND f.codigo = c.cod_fornecedor
                WHERE c.n_nf = %s AND c.dt_nf::date = %s LIMIT 50
            """
            sql_sem_data = f"""
                SELECT c.codigo, c.dt_nf, c.chv_nfe,
                       regexp_replace(coalesce(f.cgc, ''), '\\D', '', 'g') as fornecedor_cnpj,
                       coalesce(nullif(c.fornecedor, ''), f.razao_social, f.nome) as fornecedor_nome
                FROM {table} c
                LEFT JOIN public.tfornece f
                  ON f.cod_empresa = c.cod_empresa AND f.codigo = c.cod_fornecedor
                WHERE c.n_nf = %s LIMIT 50
            """

            def _linha_para_resultado(row: tuple[str, Any, str, str, str]) -> dict[str, Any]:
                return {
                    "codigo": row[0],
                    "dt_nf": _iso_dt(row[1]),
                    "chv_nfe": row[2],
                    "fornecedor_cnpj": row[3],
                    "fornecedor_nome": row[4],
                }

            with _conectar(cfg) as conn:
                with conn.cursor() as cur:
                    for item in chaves:
                        if not isinstance(item, dict):
                            continue
                        n_nf = str(item.get("n_nf") or "").strip()
                        if not n_nf:
                            continue
                        data_emissao = _parse_data(item.get("data_emissao"))
                        if data_emissao:
                            cur.execute(sql_com_data, (n_nf, data_emissao))
                            row = _normalizar_linhas_lancamento(cur.fetchall())
                            if row:
                                resultados[n_nf] = _linha_para_resultado(row)
                            else:
                                # Fallback seguro: se a dt_nf do ERP nao for a emissao
                                # do XML, tenta por numero e aceita apenas retorno unico.
                                cur.execute(sql_sem_data, (n_nf,))
                                rows_sem_data = cur.fetchall()
                                row_sem_data = _normalizar_linhas_lancamento(rows_sem_data)
                                if row_sem_data:
                                    resultados[n_nf] = _linha_para_resultado(row_sem_data)
                                elif rows_sem_data:
                                    status[n_nf] = "ERP encontrou o numero, mas com multiplas chaves/datas - confirme manualmente"
                                else:
                                    status[n_nf] = "Aguardando lancamento no ERP"
                        else:
                            cur.execute(sql_sem_data, (n_nf,))
                            rows = cur.fetchall()
                            row = _normalizar_linhas_lancamento(rows)
                            if row:
                                resultados[n_nf] = _linha_para_resultado(row)
                            elif rows:
                                status[n_nf] = "Multiplas chaves de acesso para esse numero no ERP - vincule manualmente"
                            else:
                                status[n_nf] = "Aguardando lancamento no ERP"

            return jsonify({"sucesso": True, "resultados": resultados, "status": status})
        except Exception as exc:
            app.logger.exception("Falha ao consultar lancamentos no ERP")
            return jsonify({"sucesso": False, "erro": str(exc)}), 500

    @app.post("/api/erp/producao/preview")
    def producao_preview():
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 503

        from conferencia_app.services import producao_service

        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"erro": "parametros_invalidos"}), 400
        queries_by_kind = {
            "drawing": "SQL_PRODUCAO_DESENHO_ARQUIVO",
            "attachment": "SQL_PRODUCAO_ANEXO_ARQUIVO",
            "image": "SQL_PRODUCAO_IMAGEM_ARQUIVO",
        }
        try:
            params = {name: int(payload[name]) for name in ("cod_empresa", "cod_os", "cod_os_aux", "document_id")}
        except (KeyError, TypeError, ValueError, OverflowError):
            return jsonify({"erro": "parametros_invalidos"}), 400
        if params["cod_empresa"] != 1:
            return jsonify({"erro": "empresa_nao_permitida"}), 403
        kind = str(payload.get("kind") or "")
        revision = str(payload.get("content_revision") or "")
        if kind not in queries_by_kind or not revision or any(value < 0 for value in params.values()):
            return jsonify({"erro": "parametros_invalidos"}), 400
        if payload.get("renderer_version") != producao_service._PREVIEW_CACHE_VERSION:
            return jsonify({"erro": "renderizador_incompativel"}), 409
        if producao_service.fitz is None:
            return jsonify({"erro": "renderizador_nao_instalado"}), 501
        try:
            from conferencia_app.services import production_images
        except ImportError:
            return jsonify({"erro": "renderizador_nao_instalado"}), 501
        if not callable(getattr(production_images, "render_variants", None)):
            return jsonify({"erro": "renderizador_nao_instalado"}), 501

        started = time.perf_counter()
        catalog = _compras_query_catalog()

        def read_rows(query_name, *, one=False):
            with _PRODUCAO_QUERY_SLOTS:
                with closing(_conectar(cfg, readonly=True)) as conn, conn, conn.cursor() as cur:
                    cur.execute(catalog[query_name], {**params, "max_bytes": producao_service._MAX_DOCUMENT_BYTES})
                    columns = [column[0] for column in cur.description]
                    if one:
                        row = cur.fetchone()
                        return dict(zip(columns, row)) if row else None
                    return [dict(zip(columns, row)) for row in cur.fetchall()]

        try:
            rows = read_rows("SQL_PRODUCAO_DOCUMENTOS_ITEM")
            document = next((row for row in rows if row["kind"] == kind and int(row["document_id"]) == params["document_id"]), None)
            if document is None:
                return jsonify({"erro": "documento_nao_encontrado"}), 404
            if str(document.get("content_revision")) != revision:
                return jsonify({"erro": "documento_alterado"}), 409
            if int(document.get("size_bytes") or 0) > producao_service._MAX_DOCUMENT_BYTES:
                return jsonify({"erro": "documento_muito_grande"}), 413
            identity = "|".join((
                "bridge", str(id(app)), str(cfg["host"]), str(cfg["database"]),
                kind, *(str(params[name]) for name in ("cod_empresa", "cod_os", "cod_os_aux", "document_id")),
                revision, producao_service._PREVIEW_CACHE_VERSION,
            ))
            cache_key = hashlib.sha256(identity.encode("utf-8")).hexdigest()

            def load_document():
                row = read_rows(queries_by_kind[kind], one=True)
                if row is None or str(row.get("content_revision")) != revision:
                    raise LookupError("Documento alterado durante o carregamento")
                content = row.get("anexo")
                if not isinstance(content, (bytes, bytearray, memoryview)) or not content:
                    raise LookupError("Documento sem conteudo disponivel")
                if len(content) > producao_service._MAX_DOCUMENT_BYTES:
                    raise LookupError("Documento excede o limite da previa")
                return bytes(content), str(row.get("nome_arquivo") or "documento")

            previews = producao_service._previews_em_cache(cache_key, document_loader=load_document)
            if previews is None:
                return jsonify({"erro": "previa_em_processamento"}), 503
            output = io.BytesIO()
            with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
                for variant in ("thumbnail", "detail"):
                    archive.writestr(f"{variant}.png", previews[variant])
            body = output.getvalue()
            elapsed_ms = (time.perf_counter() - started) * 1000
            app.logger.info("producao_preview_bridge elapsed_ms=%.2f original_bytes=%s preview_bytes=%s", elapsed_ms, document["size_bytes"], len(body))
            response = app.response_class(body, mimetype="application/zip", headers={
                "Cache-Control": "private, no-store",
                "X-ERP-Read-Only": "true",
                "X-Production-Preview-Version": producao_service._PREVIEW_CACHE_VERSION,
                "X-Original-Bytes": str(document["size_bytes"]),
                "Server-Timing": f"preview;dur={elapsed_ms:.1f}",
            })
            response.set_etag(cache_key)
            return response
        except LookupError as exc:
            reason = {
                "Vista isometrica nao identificada com confianca": "vista_isometrica_nao_identificada",
                "Documento PDF invalido ou ilegivel": "pdf_invalido_ou_ilegivel",
                "Documento sem paginas": "documento_sem_paginas",
                "Imagem invalida ou ilegivel": "imagem_invalida_ou_ilegivel",
                "Formato sem suporte para previa isometrica": "formato_nao_suportado",
                "Documento alterado durante o carregamento": "documento_alterado",
                "Documento sem conteudo disponivel": "documento_sem_conteudo",
                "Documento excede o limite da previa": "documento_muito_grande",
                "Renderizador de PDF nao instalado": "renderizador_nao_instalado",
                "Renderizador de imagem nao instalado": "renderizador_nao_instalado",
            }.get(str(exc), "falha_ao_processar_documento")
            app.logger.warning(
                "producao_preview_indisponivel os=%s item=%s documento=%s tipo=%s motivo=%s elapsed_ms=%.2f error_type=%s",
                params["cod_os"], params["cod_os_aux"], params["document_id"], kind, reason,
                (time.perf_counter() - started) * 1000, type(exc).__name__,
            )
            return jsonify({"erro": "previa_indisponivel", "motivo": reason}), 422
        except Exception:
            app.logger.exception("Falha ao gerar previa de Producao na bridge")
            return jsonify({"erro": "previa_bridge_indisponivel"}), 503

    @app.post("/api/erp/compras/query")
    def compras_query():
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 500

        production = False
        try:
            payload = request.get_json(silent=True) or {}
            query_name = str(payload.get("query") or "").strip()
            params = payload.get("params") or {}
            one = bool(payload.get("one"))
            catalog = _compras_query_catalog()
            sql = catalog.get(query_name)
            if not sql:
                return jsonify({"sucesso": False, "erro": "query_nao_permitida"}), 400
            if not isinstance(params, dict):
                return jsonify({"sucesso": False, "erro": "params_deve_ser_objeto"}), 400

            production = query_name.startswith("SQL_PRODUCAO_")
            if production and int(params.get("cod_empresa") or 0) != 1:
                return jsonify({"sucesso": False, "erro": "empresa_nao_permitida"}), 403
            guard = _PRODUCAO_QUERY_SLOTS if production else nullcontext()
            with guard:
                with _conectar(cfg, readonly=production) as conn:
                    with conn.cursor() as cur:
                        cur.execute(sql, params)
                        cols = [desc[0] for desc in (cur.description or [])]
                        if one:
                            row = cur.fetchone()
                            return jsonify({
                                "sucesso": True,
                                "row": _json_safe(dict(zip(cols, row)) if row else None),
                                "read_only": production,
                            })
                        rows = [dict(zip(cols, row)) for row in cur.fetchall()]
                        return jsonify({"sucesso": True, "rows": _json_safe(rows), "read_only": production})
        except psycopg2.Error as exc:
            app.logger.exception("Falha SQL na consulta de Compras da bridge")
            if production:
                code = "sql_error" if isinstance(exc, (psycopg2.ProgrammingError, psycopg2.DataError)) else "grv_unavailable"
                return jsonify({"sucesso": False, "erro": code}), 500
            return jsonify({"sucesso": False, "erro": str(exc)}), 500
        except Exception as exc:
            app.logger.exception("Falha ao executar query de Compras na bridge")
            return jsonify({"sucesso": False, "erro": str(exc)}), 500

    @app.post("/api/erp/solicitacao-nf/query")
    def solicitacao_nf_query():
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 500

        try:
            payload = request.get_json(silent=True) or {}
            query_name = str(payload.get("query") or "").strip()
            params = payload.get("params") or {}
            catalog = _solicitacao_nf_query_catalog()
            sql = catalog.get(query_name)
            if not sql:
                return jsonify({"sucesso": False, "erro": "query_nao_permitida"}), 400
            if not isinstance(params, dict):
                return jsonify({"sucesso": False, "erro": "params_deve_ser_objeto"}), 400

            with _conectar(cfg) as conn:
                with conn.cursor() as cur:
                    cur.execute(sql, params)
                    cols = [desc[0] for desc in (cur.description or [])]
                    rows = [dict(zip(cols, row)) for row in cur.fetchall()]
                    return jsonify({"sucesso": True, "rows": _json_safe(rows)})
        except Exception as exc:
            app.logger.exception("Falha ao executar query da Solicitacao de NF na bridge")
            return jsonify({"sucesso": False, "erro": str(exc)}), 500

    @app.post("/api/erp/lancamentos-periodo")
    def consultar_lancamentos_periodo():
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 500

        try:
            table = _validar_table(cfg["table"])
            payload = request.get_json(silent=True) or {}
            inicio = _parse_data(payload.get("inicio"))
            fim = _parse_data(payload.get("fim")) or inicio
            if not inicio or not fim:
                return jsonify({"sucesso": False, "erro": "inicio_e_fim_obrigatorios"}), 400
            try:
                limite = int(payload.get("limite") or 2000)
            except (TypeError, ValueError):
                limite = 2000
            limite = max(1, min(limite, 5000))

            sql = f"""
                select
                    c.codigo::text as codigo,
                    c.n_nf::text as numero_nota,
                    c.dt_nf,
                    c.dt_lancamento,
                    coalesce(nullif(c.chv_nfe, ''), '') as chave_acesso,
                    regexp_replace(coalesce(f.cgc, ''), '\\D', '', 'g') as fornecedor_cnpj,
                    coalesce(nullif(c.fornecedor, ''), f.razao_social, f.nome) as fornecedor_nome
                from {table} c
                left join public.tfornece f
                  on f.cod_empresa = c.cod_empresa and f.codigo = c.cod_fornecedor
                where c.dt_lancamento::date >= %s
                  and c.dt_lancamento::date <= %s
                  and coalesce(c.codigo::text, '') <> ''
                  and coalesce(c.n_nf::text, '') <> ''
                order by c.dt_lancamento desc nulls last, c.codigo desc
                limit %s
            """
            with _conectar(cfg) as conn:
                with conn.cursor() as cur:
                    cur.execute(sql, (inicio, fim, limite))
                    cols = [desc[0] for desc in cur.description]
                    rows = []
                    for row in cur.fetchall():
                        item = dict(zip(cols, row))
                        item["dt_nf"] = _iso_dt(item.get("dt_nf"))
                        item["dt_lancamento"] = _iso_dt(item.get("dt_lancamento"))
                        rows.append(item)

            return jsonify({"sucesso": True, "lancamentos": rows})
        except Exception as exc:
            app.logger.exception("Falha ao consultar lancamentos por periodo no ERP")
            return jsonify({"sucesso": False, "erro": str(exc)}), 500

    @app.post("/api/erp/pedidos")
    def consultar_pedidos():
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 500

        try:
            payload = request.get_json(silent=True) or {}
            pedidos_raw = payload.get("pedidos") or []
            if not isinstance(pedidos_raw, list):
                return jsonify({"erro": "pedidos_deve_ser_lista"}), 400

            pedidos = []
            vistos = set()
            for pedido in pedidos_raw:
                numero = str(pedido or "").strip()
                if numero and numero not in vistos:
                    vistos.add(numero)
                    pedidos.append(numero)

            if not pedidos:
                return jsonify({"sucesso": True, "linhas": []})

            with _conectar(cfg) as conn:
                with conn.cursor() as cur:
                    cur.execute(PEDIDOS_SQL, (pedidos,))
                    cols = [desc[0] for desc in cur.description]
                    linhas = [dict(zip(cols, row)) for row in cur.fetchall()]

            return jsonify({"sucesso": True, "linhas": linhas})
        except Exception as exc:
            app.logger.exception("Falha ao consultar pedidos no ERP")
            return jsonify({"sucesso": False, "erro": str(exc)}), 500

    @app.post("/api/erp/pedido-compra-impressao")
    def pedido_compra_impressao():
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 500

        numero = str((request.get_json(silent=True) or {}).get("pedido") or "").strip()
        if not numero.isdigit():
            return jsonify({"sucesso": False, "erro": "pedido_invalido"}), 400
        try:
            with _conectar(cfg, readonly=True) as conn:
                with conn.cursor() as cur:
                    cur.execute(PEDIDO_IMPRESSAO_CABECALHO_SQL, (numero,))
                    cols = [d[0] for d in cur.description]
                    row = cur.fetchone()
                    if not row:
                        return jsonify({"sucesso": False, "erro": "pedido_nao_encontrado"}), 404
                    cabecalho = dict(zip(cols, row))
                    for campo in ("cabecalho", "rodape", "obs", "endereco_entrega", "endereco_cobranca"):
                        cabecalho[campo] = _texto_bytea(cabecalho.get(campo))
                    empresa = cabecalho["cod_empresa"]

                    cur.execute(PEDIDO_IMPRESSAO_SERVICOS_SQL, (empresa, numero))
                    cols = [d[0] for d in cur.description]
                    servicos = [dict(zip(cols, r)) for r in cur.fetchall()]
                    for servico in servicos:
                        servico["descricao"] = _texto_bytea(servico.get("descricao"))

                    cur.execute(PEDIDO_IMPRESSAO_MATERIAIS_SQL, (empresa, numero))
                    cols = [d[0] for d in cur.description]
                    materiais = [dict(zip(cols, r)) for r in cur.fetchall()]
                    for material in materiais:
                        material["descricao"] = _texto_bytea(material.get("descricao"))

            return jsonify(_json_safe({
                "sucesso": True,
                "pedido": cabecalho,
                "servicos": servicos,
                "materiais": materiais,
            }))
        except Exception as exc:
            app.logger.exception("Falha ao montar impressao do pedido %s", numero)
            return jsonify({"sucesso": False, "erro": str(exc)}), 500

    @app.post("/api/erp/estoque")
    def consultar_estoque():
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 500

        try:
            payload = request.get_json(silent=True) or {}
            try:
                empresa = int(payload.get("empresa") or 1)
            except (TypeError, ValueError):
                empresa = 1

            with _conectar(cfg) as conn:
                with conn.cursor() as cur:
                    cur.execute(ESTOQUE_SQL, (empresa,))
                    cols = [desc[0] for desc in cur.description]
                    itens = [dict(zip(cols, row)) for row in cur.fetchall()]
                    cur.execute(ESTOQUE_CODIGOS_ATIVOS_SQL, (empresa,))
                    codigos_ativos = [str(row[0]).strip() for row in cur.fetchall() if row and row[0]]

            return jsonify({"sucesso": True, "empresa": empresa, "itens": itens, "codigos_ativos": codigos_ativos})
        except Exception as exc:
            app.logger.exception("Falha ao consultar estoque no ERP")
            return jsonify({"sucesso": False, "erro": str(exc)}), 500

    @app.post("/api/erp/estoque/produtos")
    def consultar_estoque_produtos():
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 500

        try:
            payload = request.get_json(silent=True) or {}
            try:
                empresa = int(payload.get("empresa") or 1)
            except (TypeError, ValueError):
                empresa = 1
            codigos = sorted({str(c or "").strip().upper() for c in (payload.get("codigos") or []) if str(c or "").strip()})
            if not codigos:
                return jsonify({"sucesso": False, "erro": "informe_codigos"}), 400
            if len(codigos) > 500:
                return jsonify({"sucesso": False, "erro": "maximo_500_codigos"}), 400

            with _conectar(cfg) as conn:
                with conn.cursor() as cur:
                    cur.execute(ESTOQUE_PRODUTOS_SQL, (empresa, codigos))
                    cols = [desc[0] for desc in cur.description]
                    itens = [dict(zip(cols, row)) for row in cur.fetchall()]

            return jsonify({"sucesso": True, "empresa": empresa, "itens": itens})
        except Exception as exc:
            app.logger.exception("Falha ao consultar estoque de produtos no ERP")
            return jsonify({"sucesso": False, "erro": str(exc)}), 500

    @app.post("/api/erp/estoque/reservas-produto-acabado")
    def consultar_reservas_produto_acabado():
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 500

        try:
            payload = request.get_json(silent=True) or {}
            try:
                empresa = int(payload.get("empresa") or 1)
            except (TypeError, ValueError):
                empresa = 1

            codigos_raw = payload.get("codigos") or []
            if not isinstance(codigos_raw, list):
                return jsonify({"sucesso": False, "erro": "codigos_deve_ser_lista"}), 400
            codigos = []
            vistos = set()
            for codigo in codigos_raw:
                chave = re.sub(r"[^A-Z0-9]", "", str(codigo or "").strip().upper())
                if chave and chave not in vistos:
                    vistos.add(chave)
                    codigos.append(chave)
            if not codigos:
                return jsonify({"sucesso": True, "reservas": []})

            sql = """
                select
                    regexp_replace(upper(trim(p.codigo_interno::text)), '[^A-Z0-9]', '', 'g') as codigo_key,
                    p.codigo_interno,
                    p.nome as item,
                    coalesce(r.qtde, 0)::double precision as qtde,
                    coalesce(r.origem::text, '') as origem,
                    coalesce(r.descricao, '') as descricao,
                    coalesce(r.guid_lm, '') as guid_lm,
                    oi.cod_orcamento::text as cod_orcamento,
                    o.n_orcamento::text as numero_orcamento,
                    o.versao::text as versao_orcamento,
                    o.cliente as cliente_orcamento,
                    substring(coalesce(r.descricao, '') from 'Orçamento:\\s*([^ ]+)') as orcamento_descricao,
                    substring(coalesce(r.descricao, '') from 'OS\\.?:\\s*([^ ]+)') as os_descricao,
                    os_orc.cliente as cliente_os_orcamento,
                    os_orc.n_os::text as os_por_orcamento,
                    os_orc.codigo::text as cod_os_por_orcamento,
                    os_desc.codigo::text as cod_os_descricao,
                    os_desc.cliente as cliente_os_descricao,
                    os_desc.titulo as titulo_os_descricao
                from public.tproduto_dep_reserva r
                join public.tproduto p
                  on p.cod_empresa = r.cod_empresa and p.codigo = r.cod_produto
                left join public.torcamento_itens oi
                  on oi.cod_empresa = r.cod_empresa and oi.guid_linha = r.guid_lm
                left join public.torcamento o
                  on o.cod_empresa = oi.cod_empresa and o.codigo = oi.cod_orcamento
                left join public.tos os_orc
                  on os_orc.cod_empresa = oi.cod_empresa and os_orc.cod_orcamento = oi.cod_orcamento
                left join public.tos os_desc
                  on os_desc.cod_empresa = r.cod_empresa and os_desc.n_os::text = substring(coalesce(r.descricao, '') from 'OS\\.?:\\s*([^ ]+)')
                where r.cod_empresa = %s
                  and r.cod_deposito = 1
                  and coalesce(r.qtde, 0) <> 0
                  and regexp_replace(upper(trim(p.codigo_interno::text)), '[^A-Z0-9]', '', 'g') = any(%s::text[])
                order by p.codigo_interno, r.qtde desc
            """
            with _conectar(cfg) as conn:
                with conn.cursor() as cur:
                    cur.execute(sql, (empresa, codigos))
                    cols = [desc[0] for desc in cur.description]
                    rows = [_json_safe(dict(zip(cols, row))) for row in cur.fetchall()]
            return jsonify({"sucesso": True, "reservas": rows})
        except Exception as exc:
            app.logger.exception("Falha ao consultar reservas de produto acabado")
            return jsonify({"sucesso": False, "erro": str(exc)}), 500

    @app.post("/api/erp/estoque/ordens-compra-abertas")
    def consultar_ordens_compra_abertas_estoque():
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 500

        try:
            payload = request.get_json(silent=True) or {}
            try:
                empresa = int(payload.get("empresa") or 1)
            except (TypeError, ValueError):
                empresa = 1
            codigos = []
            vistos = set()
            for codigo in payload.get("codigos") or []:
                chave = re.sub(r"[^A-Z0-9]", "", str(codigo or "").strip().upper())
                if chave and chave not in vistos:
                    vistos.add(chave)
                    codigos.append(chave)
            if not codigos:
                return jsonify({"sucesso": True, "ordens_compra": []})

            sql = """
                select
                    regexp_replace(upper(trim(item.cod_interno::text)), '[^A-Z0-9]', '', 'g') as codigo_key,
                    item.cod_interno as codigo_interno,
                    oc.codigo::text as ordem_compra,
                    coalesce(nullif(oc.fornecedor, ''), f.nome, f.razao_social, 'Fornecedor nao informado') as fornecedor,
                    oc.prazo_entrega as prazo_entrega,
                    -- qtde e qtde_entregue estão na unidade do ESTOQUE; qtde_compra é
                    -- a de compra (1 PÇ = 5.999,88 mm). Misturar as duas dava pendente
                    -- "1" em barra controlada em mm e 98 CX fantasma em OC já entregue.
                    sum(greatest(coalesce(item.qtde, 0) - coalesce(item.qtde_entregue, 0), 0))::double precision as quantidade_pendente
                from public.tord_com oc
                join public.tord_aux item
                  on item.cod_empresa = oc.cod_empresa
                 and item.cod_ord_compra = oc.codigo
                left join public.tfornece f
                  on f.cod_empresa = oc.cod_empresa
                 and f.codigo = oc.cod_fornecedor
                where oc.cod_empresa = %s
                  and coalesce(oc.cancelado, 0) = 0
                  and regexp_replace(upper(trim(item.cod_interno::text)), '[^A-Z0-9]', '', 'g') = any(%s::text[])
                  and coalesce(item.qtde, 0) - coalesce(item.qtde_entregue, 0) > 0.000001
                group by item.cod_interno, oc.codigo, oc.fornecedor, f.nome, f.razao_social, oc.prazo_entrega
                order by item.cod_interno, oc.prazo_entrega nulls last, oc.codigo desc
            """
            with _conectar(cfg) as conn:
                with conn.cursor() as cur:
                    cur.execute(sql, (empresa, codigos))
                    cols = [desc[0] for desc in cur.description]
                    rows = [_json_safe(dict(zip(cols, row))) for row in cur.fetchall()]
            return jsonify({"sucesso": True, "ordens_compra": rows})
        except Exception as exc:
            app.logger.exception("Falha ao consultar ordens de compra abertas para estoque")
            return jsonify({"sucesso": False, "erro": str(exc)}), 500

    @app.post("/api/erp/estoque/kardex-consumo")
    def consultar_estoque_kardex_consumo():
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 500

        try:
            payload = request.get_json(silent=True) or {}
            try:
                empresa = int(payload.get("empresa") or 1)
            except (TypeError, ValueError):
                empresa = 1
            try:
                janela_dias = int(payload.get("janela_dias") or 30)
            except (TypeError, ValueError):
                janela_dias = 30
            janela_dias = max(7, min(janela_dias, 180))

            codigos_raw = payload.get("codigos") or []
            if not isinstance(codigos_raw, list):
                return jsonify({"sucesso": False, "erro": "codigos_deve_ser_lista"}), 400

            codigos = []
            vistos = set()
            for codigo in codigos_raw:
                chave = re.sub(r"[^A-Z0-9]", "", str(codigo or "").strip().upper())
                if chave and chave not in vistos:
                    vistos.add(chave)
                    codigos.append(chave)
            if not codigos:
                return jsonify({"sucesso": True, "consumos": {}, "janela_dias": janela_dias, "fonte": "sem_codigos"})

            data_fim = date.today()
            data_inicio = data_fim - timedelta(days=janela_dias - 1)

            with _conectar(cfg) as conn:
                with conn.cursor() as cur:
                    consumos_cardex = _consumo_cardex(
                        cur,
                        data_inicio=data_inicio,
                        data_fim=data_fim,
                        empresa=empresa,
                        codigos=codigos,
                        janela_dias=janela_dias,
                    )
                    if consumos_cardex is not None:
                        return jsonify(
                            {
                                "sucesso": True,
                                "empresa": empresa,
                                "janela_dias": janela_dias,
                                "inicio": data_inicio.isoformat(),
                                "fim": data_fim.isoformat(),
                                "fonte": "public.tproduto_cardex",
                                "consumos": consumos_cardex,
                            }
                        )
                    fonte = _detectar_fonte_kardex(
                        cur,
                        data_inicio=data_inicio,
                        data_fim=data_fim,
                        empresa=empresa,
                        codigos=codigos,
                    )
                    if not fonte:
                        return jsonify(
                            {
                                "sucesso": True,
                                "consumos": {},
                                "janela_dias": janela_dias,
                                "fonte": "indisponivel",
                                "mensagem": "Nenhuma tabela de kardex/movimentação compatível foi encontrada.",
                            }
                        )

                    params = [data_inicio, data_fim]
                    if fonte["tem_empresa"]:
                        params.append(empresa)
                    params.append(codigos)
                    cur.execute(fonte["sql"], tuple(params))
                    rows = cur.fetchall()

            agregados: dict[str, dict[str, Any]] = {}
            for row in rows:
                codigo = re.sub(r"[^A-Z0-9]", "", str(row[0] or "").strip().upper())
                if not codigo:
                    continue
                data_mov = row[1]
                quantidade = float(row[2] or 0)
                tipo_mov = str(row[3] or "").strip().upper()
                saldo = row[4]

                slot = agregados.setdefault(codigo, {"saida_total": 0.0, "dias_saida": set(), "saldos": []})
                tokens_saida = (
                    "SAIDA",
                    "CONSUMO",
                    "BAIXA",
                    "EXPED",
                    "VENDA",
                    "REQUIS",
                    "REMESSA",
                    "TRANSFERENCIA SAIDA",
                    "AJUSTE SAIDA",
                )
                tokens_entrada = (
                    "ENTRADA",
                    "COMPRA",
                    "RETORNO",
                    "AJUSTE ENTRADA",
                    "TRANSFERENCIA ENTRADA",
                    "DEVOLUCAO FORNECEDOR",
                )
                tokens_nao_mov_estoque = (
                    "RESERVA",
                    "RESERVADO",
                    "SOLICITACAO",
                    "SOLICITAÇÃO",
                    "SC ",
                    "COTACAO",
                    "COTAÇÃO",
                    "ORCAMENTO",
                    "ORÇAMENTO",
                    "PREVISAO",
                    "PREVISAO",
                    "PEDIDO DE COMPRA",
                    "PED_COMPRA",
                    "EM ANALISE",
                    "PLANEJADO",
                    # Na tsaida_e o tipo e' o status do documento: so "CONCLUSAO
                    # SAIDA" baixou estoque; "DIGITACAO DA SAIDA" ainda e' rascunho.
                    "DIGITACAO",
                )
                texto_mov = unicodedata.normalize("NFKD", tipo_mov)
                texto_mov = "".join(char for char in texto_mov if not unicodedata.combining(char))
                texto_mov = re.sub(r"\s+", " ", texto_mov)
                is_nao_mov = bool(texto_mov and any(tok in texto_mov for tok in tokens_nao_mov_estoque))

                is_saida = False
                if not is_nao_mov:
                    # Quantidade negativa e movimento de saida explicito contam como consumo real.
                    if quantidade < 0:
                        is_saida = True
                    if texto_mov:
                        if any(tok in texto_mov for tok in tokens_entrada):
                            is_saida = False
                        elif any(tok in texto_mov for tok in tokens_saida):
                            is_saida = True
                if is_saida and quantidade != 0:
                    slot["saida_total"] += abs(quantidade)
                    if data_mov is not None:
                        slot["dias_saida"].add(str(data_mov))

                if saldo is not None:
                    try:
                        slot["saldos"].append(float(saldo))
                    except (TypeError, ValueError):
                        pass

            consumos: dict[str, dict[str, Any]] = {}
            for codigo in codigos:
                slot = agregados.get(codigo) or {"saida_total": 0.0, "dias_saida": set(), "saldos": []}
                saida_total = float(slot.get("saida_total") or 0)
                dias_saida = len(slot.get("dias_saida") or set())
                saldos = [float(v) for v in (slot.get("saldos") or [])]
                estoque_medio = (sum(saldos) / len(saldos)) if saldos else 0.0
                consumos[codigo] = {
                    "consumo_medio_diario": round(saida_total / float(janela_dias), 6),
                    "saida_total_periodo": round(saida_total, 6),
                    "dias_com_saida": dias_saida,
                    "estoque_medio_periodo": round(estoque_medio, 6),
                }

            return jsonify(
                {
                    "sucesso": True,
                    "empresa": empresa,
                    "janela_dias": janela_dias,
                    "inicio": data_inicio.isoformat(),
                    "fim": data_fim.isoformat(),
                    "fonte": fonte["tabela"],
                    "movimentos_encontrados": fonte.get("movimentos_encontrados", 0),
                    "consumos": consumos,
                }
            )
        except Exception as exc:
            app.logger.exception("Falha ao consultar consumo do kardex no ERP")
            return jsonify({"sucesso": False, "erro": str(exc)}), 500

    @app.post("/api/erp/estoque/planejamento")
    def consultar_estoque_planejamento():
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 500

        try:
            payload = request.get_json(silent=True) or {}
            try:
                empresa = int(payload.get("empresa") or 1)
            except (TypeError, ValueError):
                empresa = 1
            codigos_raw = payload.get("codigos") or []
            if not isinstance(codigos_raw, list):
                return jsonify({"sucesso": False, "erro": "codigos_deve_ser_lista"}), 400
            codigos = []
            vistos = set()
            for codigo in codigos_raw:
                chave = re.sub(r"[^A-Z0-9]", "", str(codigo or "").strip().upper())
                if chave and chave not in vistos:
                    vistos.add(chave)
                    codigos.append(chave)
            if not codigos:
                return jsonify({"sucesso": True, "itens": {}})
            # Janela configuravel no Sync (17/11/2026). Sync antigo nao manda: 12.
            try:
                meses = min(max(int(payload.get("meses") or 12), 1), 120)
            except (TypeError, ValueError):
                meses = 12

            # Historico inteiro do kardex (comeca em 18/06/2019). As contas no
            # Sync usam so' os ultimos 12 meses (22/10/2026), mas precisam da
            # primeira movimentacao real: com inicio recente, item antigo
            # pareceria novo e a media mensal dividiria por menos meses.
            inicio = date(2019, 1, 1)
            with _conectar(cfg, readonly=True) as conn:
                with conn.cursor() as cur:
                    itens = _planejamento_estoque(cur, empresa=empresa, codigos=codigos, inicio=inicio, meses=meses)
            return jsonify({
                "sucesso": True,
                "empresa": empresa,
                "meses": meses,
                "inicio": inicio.isoformat(),
                "gerado_em": date.today().isoformat(),
                "itens": itens,
            })
        except Exception as exc:
            app.logger.exception("Falha ao consultar planejamento de estoque no ERP")
            return jsonify({"sucesso": False, "erro": str(exc)}), 500

    @app.post("/api/erp/produtos-familia")
    def consultar_produtos_familia():
        """Família de cada código (a conferência da Aços Radial precisa só disso).
        A consulta de estoque completa trazia ~3,4 MB pra PythonAnywhere a cada
        abertura de conferência; esta devolve só os códigos pedidos."""
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 500
        try:
            payload = request.get_json(silent=True) or {}
            try:
                empresa = int(payload.get("empresa") or 1)
            except (TypeError, ValueError):
                empresa = 1
            codigos = sorted({
                re.sub(r"[^A-Z0-9]", "", str(c or "").strip().upper()) for c in (payload.get("codigos") or [])
            } - {""})[:500]
            if not codigos:
                return jsonify({"sucesso": True, "familias": {}})
            with _conectar(cfg, readonly=True) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        select regexp_replace(upper(trim(p.codigo_interno::text)), '[^A-Z0-9]', '', 'g') as codigo,
                               coalesce(f.nome, '') as familia
                        from public.tproduto p
                        left join public.tfamilia f on f.cod_empresa = p.cod_empresa and f.codigo = p.cod_familia
                        where p.cod_empresa = %s
                          and coalesce(p.inativo, 0) = 0
                          and regexp_replace(upper(trim(p.codigo_interno::text)), '[^A-Z0-9]', '', 'g') = any(%s::text[])
                        """,
                        (empresa, codigos),
                    )
                    familias = {codigo: familia for codigo, familia in cur.fetchall()}
            return jsonify({"sucesso": True, "familias": familias})
        except Exception as exc:
            app.logger.exception("Falha ao consultar família dos produtos no ERP")
            return jsonify({"sucesso": False, "erro": str(exc)}), 500

    @app.post("/api/erp/estoque/fornecimentos")
    def consultar_estoque_fornecimentos():
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 500

        try:
            payload = request.get_json(silent=True) or {}
            try:
                empresa = int(payload.get("empresa") or 1)
            except (TypeError, ValueError):
                empresa = 1
            codigo = re.sub(r"[^A-Z0-9]", "", str(payload.get("codigo") or "").strip().upper())
            if not codigo:
                return jsonify({"sucesso": False, "erro": "codigo_obrigatorio"}), 400
            with _conectar(cfg, readonly=True) as conn:
                with conn.cursor() as cur:
                    cur.execute(SQL_FORNECIMENTOS_PRODUTO, {"empresa": empresa, "codigo": codigo, "inicio": date(2019, 1, 1)})
                    cols = [desc[0] for desc in cur.description]
                    linhas = [_json_safe(dict(zip(cols, row))) for row in cur.fetchall()]
            return jsonify({"sucesso": True, "codigo": codigo, "fornecimentos": linhas})
        except Exception as exc:
            app.logger.exception("Falha ao consultar fornecimentos do produto no ERP")
            return jsonify({"sucesso": False, "erro": str(exc)}), 500

    @app.post("/api/erp/estoque/fornecimentos-lote")
    def consultar_estoque_fornecimentos_lote():
        """Fornecimentos de varios produtos de uma vez, so' da janela pedida
        (o Sync so' mostra OC dos ultimos `meses`)."""
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 500

        try:
            payload = request.get_json(silent=True) or {}
            try:
                empresa = int(payload.get("empresa") or 1)
            except (TypeError, ValueError):
                empresa = 1
            try:
                meses = min(max(int(payload.get("meses") or 12), 1), 120)
            except (TypeError, ValueError):
                meses = 12
            codigos_raw = payload.get("codigos") or []
            if not isinstance(codigos_raw, list):
                return jsonify({"sucesso": False, "erro": "codigos_deve_ser_lista"}), 400
            codigos = sorted({re.sub(r"[^A-Z0-9]", "", str(c or "").strip().upper()) for c in codigos_raw} - {""})
            if not codigos:
                return jsonify({"sucesso": True, "fornecimentos": {}})
            hoje = date.today()
            ano, mes = divmod(hoje.year * 12 + hoje.month - 1 - meses, 12)
            inicio = date(ano, mes + 1, 1)
            por_codigo: dict[str, list] = {c: [] for c in codigos}
            with _conectar(cfg, readonly=True) as conn:
                with conn.cursor() as cur:
                    cur.execute(SQL_FORNECIMENTOS_PRODUTOS, {"empresa": empresa, "codigos": codigos, "inicio": inicio})
                    cols = [desc[0] for desc in cur.description]
                    for row in cur.fetchall():
                        linha = _json_safe(dict(zip(cols, row)))
                        por_codigo.setdefault(linha.get("codigo_produto") or "", []).append(linha)
            return jsonify({"sucesso": True, "inicio": inicio.isoformat(), "fornecimentos": por_codigo})
        except Exception as exc:
            app.logger.exception("Falha ao consultar fornecimentos em lote no ERP")
            return jsonify({"sucesso": False, "erro": str(exc)}), 500

    @app.post("/api/erp/fiscal/mascaras-sugestao")
    def consultar_mascaras_sugestao():
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 500

        try:
            payload = request.get_json(silent=True) or {}
            try:
                empresa = int(payload.get("empresa") or 1)
            except (TypeError, ValueError):
                empresa = 1
            produtos_raw = payload.get("produtos") or []
            if not isinstance(produtos_raw, list):
                return jsonify({"sucesso": False, "erro": "produtos_deve_ser_lista"}), 400
            produtos = sorted({re.sub(r"[^A-Z0-9]", "", str(p or "").upper()) for p in produtos_raw} - {""})[:200]
            with _conectar(cfg, readonly=True) as conn:
                with conn.cursor() as cur:
                    dados = _fiscal_mascaras_sugestao(cur, empresa, produtos)
            return jsonify({"sucesso": True, **_json_safe(dados)})
        except Exception as exc:
            app.logger.exception("Falha ao consultar mascaras de imposto no ERP")
            return jsonify({"sucesso": False, "erro": str(exc)}), 500

    @app.post("/api/erp/expedicao/trilha-ordem-fat")
    def consultar_trilha_ordem_fat():
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 500

        try:
            payload = request.get_json(silent=True) or {}
            try:
                empresa = int(payload.get("empresa") or 1)
                cod_ordem_fat = int(payload.get("cod_ordem_fat") or 0)
            except (TypeError, ValueError):
                return jsonify({"sucesso": False, "erro": "cod_ordem_fat_invalido"}), 400
            if cod_ordem_fat <= 0:
                return jsonify({"sucesso": False, "erro": "cod_ordem_fat_obrigatorio"}), 400
            with _conectar(cfg, readonly=True) as conn:
                with conn.cursor() as cur:
                    trilha = _trilha_ordem_fat(cur, empresa, cod_ordem_fat)
            return jsonify({"sucesso": True, "encontrada": trilha is not None, "trilha": _json_safe(trilha)})
        except Exception as exc:
            app.logger.exception("Falha ao consultar a trilha da ordem de faturamento no ERP")
            return jsonify({"sucesso": False, "erro": str(exc)}), 500

    @app.post("/api/erp/estoque/cardex")
    def consultar_estoque_cardex():
        """Movimento cru do kardex a partir de `desde` (ate' hoje, ou ate' `ate`).
        Entrada: {"desde": "2026-09-01", "ate": null, "codigo": null, "conciliar": false}.
        Sem `codigo` traz todo produto com saldo ou com movimento no periodo."""
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 500
        payload = request.get_json(silent=True) or {}
        try:
            desde = _parse_data(payload.get("desde"))
            ate = _parse_data(payload.get("ate"))
        except ValueError:
            return jsonify({"sucesso": False, "erro": "data_invalida"}), 400
        if not desde:
            return jsonify({"sucesso": False, "erro": "desde_obrigatorio"}), 400
        codigo = re.sub(r"[^A-Z0-9]", "", str(payload.get("codigo") or "").strip().upper()) or None
        try:
            empresa = int(payload.get("empresa") or 1)
        except (TypeError, ValueError):
            empresa = 1
        try:
            with _conectar(cfg, readonly=True) as conn:
                with conn.cursor() as cur:
                    # O resumo do mes inteiro passa dos 15 s do readonly padrao.
                    cur.execute("set local statement_timeout = 170000")
                    dados = _cardex_grv(
                        cur, empresa=empresa, desde=desde, ate=ate, codigo=codigo,
                        conciliar=bool(payload.get("conciliar")),
                        apenas_historico=bool(payload.get("apenas_historico")),
                    )
            return jsonify({"sucesso": True, "empresa": empresa, "desde": desde.isoformat(), **_json_safe(dados)})
        except Exception as exc:
            app.logger.exception("Falha ao consultar o cardex no ERP")
            return jsonify({"sucesso": False, "erro": str(exc)}), 500

    @app.post("/api/erp/estoque/cardex-diag")
    def diagnostico_estoque_cardex():
        """Diagnostico SO-LEITURA para calibrar o custo do Cardex: colunas reais
        das tabelas envolvidas e, para um produto, os movimentos do periodo com
        a NF de entrada crua (tcompras + tcom_aux inteiros). Nao altera nada.

        Entrada: {"codigo": "19-01-00564", "desde": "2026-09-01", "ate": "2026-09-30"}
        """
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 500
        payload = request.get_json(silent=True) or {}
        codigo = re.sub(r"[^A-Z0-9]", "", str(payload.get("codigo") or "").strip().upper())
        desde = _parse_data(payload.get("desde")) or (date.today() - timedelta(days=30))
        ate = _parse_data(payload.get("ate")) or date.today()
        try:
            empresa = int(payload.get("empresa") or 1)
        except (TypeError, ValueError):
            empresa = 1
        out: dict[str, Any] = {"sucesso": True, "codigo": codigo, "colunas": {}, "produto": None, "movimentos": [], "notas": []}
        try:
            with _conectar(cfg, readonly=True) as conn:
                with conn.cursor() as cur:
                    for tabela in ("tproduto_cardex", "tcompras", "tcom_aux", "tdeposito", "tproduto_deposito"):
                        cur.execute(
                            "select column_name from information_schema.columns "
                            "where table_schema='public' and table_name=%s order by ordinal_position",
                            (tabela,),
                        )
                        out["colunas"][tabela] = [str(r[0]) for r in cur.fetchall() if r and r[0]]
                    if codigo:
                        cur.execute(
                            "select to_jsonb(p) from public.tproduto p where p.cod_empresa = %s "
                            "and regexp_replace(upper(trim(p.codigo_interno::text)), '[^A-Z0-9]', '', 'g') = %s",
                            (empresa, codigo),
                        )
                        linha = cur.fetchone()
                        out["produto"] = linha[0] if linha else None
                        cur.execute(
                            """
                            select to_jsonb(c) from public.tproduto_cardex c
                            join public.tproduto p on p.cod_empresa = c.cod_empresa and p.codigo = c.cod_produto
                            where c.cod_empresa = %s
                              and regexp_replace(upper(trim(p.codigo_interno::text)), '[^A-Z0-9]', '', 'g') = %s
                              and c.dt_hora_movimentacao >= %s::date and c.dt_hora_movimentacao < (%s::date + 1)
                            order by c.dt_hora_movimentacao, c.id
                            limit 60
                            """,
                            (empresa, codigo, desde, ate),
                        )
                        out["movimentos"] = [r[0] for r in cur.fetchall()]
                        compras = sorted({
                            int(str(m.get("chave_primaria_link") or "").split(";")[1])
                            for m in out["movimentos"]
                            if str(m.get("tabela_link") or "").upper() == "TCOMPRAS"
                            and re.match(r"^\d+;\d+$", str(m.get("chave_primaria_link") or ""))
                        })[:5]
                        for cod_compra in compras:
                            cur.execute("select to_jsonb(tc) from public.tcompras tc where tc.cod_empresa = %s and tc.codigo = %s", (empresa, cod_compra))
                            cab = cur.fetchone()
                            cur.execute("select to_jsonb(a) from public.tcom_aux a where a.cod_empresa = %s and a.realciona_auto = %s", (empresa, cod_compra))
                            out["notas"].append({
                                "cod_compra": cod_compra,
                                "tcompras": (cab[0] if cab else None),
                                "tcom_aux": [r[0] for r in cur.fetchall()],
                            })
            return jsonify(_json_safe(out))
        except Exception as exc:
            app.logger.exception("Falha no diagnostico do cardex")
            return jsonify({"sucesso": False, "erro": str(exc)}), 500

    @app.post("/api/erp/estoque/movimentos")
    def consultar_estoque_movimentos():
        """Movimentacao do deposito 1 num periodo (Logistica > Inventario >
        Movimentacao de estoque e TV). Entrada: {"inicio": "2026-12-08", "fim": "2026-12-08"}."""
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 500
        payload = request.get_json(silent=True) or {}
        try:
            inicio = _parse_data(payload.get("inicio"))
            fim = _parse_data(payload.get("fim")) or inicio
        except ValueError:
            return jsonify({"sucesso": False, "erro": "data_invalida"}), 400
        if not inicio or fim < inicio or (fim - inicio).days > 31:
            return jsonify({"sucesso": False, "erro": "periodo_invalido"}), 400
        try:
            empresa = int(payload.get("empresa") or 1)
        except (TypeError, ValueError):
            empresa = 1
        try:
            with _conectar(cfg, readonly=True) as conn:
                with conn.cursor() as cur:
                    cur.execute(SQL_ESTOQUE_MOVIMENTOS, {"empresa": empresa, "inicio": inicio, "fim": fim})
                    cols = [c[0] for c in cur.description]
                    movimentos = [dict(zip(cols, r)) for r in cur.fetchall()]
                    cur.execute(
                        "select codigo, coalesce(nome, '') from public.tdeposito where cod_empresa = %(empresa)s",
                        {"empresa": empresa},
                    )
                    depositos = {str(r[0]): r[1] for r in cur.fetchall()}
            return jsonify({"sucesso": True, "movimentos": _json_safe(movimentos), "depositos": depositos})
        except Exception as exc:
            app.logger.exception("Falha ao consultar a movimentacao de estoque no ERP")
            return jsonify({"sucesso": False, "erro": str(exc)}), 500

    @app.post("/api/erp/conserto")
    def consultar_conserto():
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 500

        try:
            payload = request.get_json(silent=True) or {}
            try:
                empresa = int(payload.get("empresa") or 1)
            except (TypeError, ValueError):
                empresa = 1

            data_inicial = _parse_data(payload.get("data_inicial")) or date(datetime.now().year, 3, 1)
            try:
                limite = int(payload.get("limite") or 5000)
            except (TypeError, ValueError):
                limite = 5000
            limite = max(1, min(limite, 20000))

            with _conectar(cfg) as conn:
                with conn.cursor() as cur:
                    cur.execute(CONSERTO_REMESSAS_SQL, (empresa, data_inicial, limite))
                    cols = [desc[0] for desc in cur.description]
                    remessas = []
                    for row in cur.fetchall():
                        item = dict(zip(cols, row))
                        item["data_emissao"] = _date_to_api(item.get("data_emissao"))
                        item["data_nf_retorno"] = _date_to_api(item.get("data_nf_retorno"))
                        remessas.append(item)
                    cur.execute(CONSERTO_RETORNOS_SQL, (empresa, data_inicial, limite))
                    cols = [desc[0] for desc in cur.description]
                    retornos = [dict(zip(cols, row)) for row in cur.fetchall()]

            _aplicar_retornos_conserto(remessas, retornos)

            return jsonify({
                "sucesso": True,
                "empresa": empresa,
                "data_inicial": data_inicial.isoformat(),
                "remessas": remessas,
                "retornos_lidos": len(retornos),
            })
        except Exception as exc:
            app.logger.exception("Falha ao consultar conserto no ERP")
            return jsonify({"sucesso": False, "erro": str(exc)}), 500

    @app.post("/api/erp/nfe-emitidas")
    def consultar_nfe_emitidas():
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 500

        try:
            payload = request.get_json(silent=True) or {}
            data_inicial = _parse_data_minima(payload.get("data_inicial"))
            try:
                limite = int(payload.get("limite") or 300)
            except (TypeError, ValueError):
                limite = 300
            limite = max(1, min(limite, 1000))

            with _conectar(cfg) as conn:
                with conn.cursor() as cur:
                    cur.execute(NFE_EMITIDAS_SQL, (data_inicial, limite))
                    cols = [desc[0] for desc in cur.description]
                    notas = []
                    for row in cur.fetchall():
                        item = dict(zip(cols, row))
                        item["emitido_em"] = _date_to_api(item.get("emitido_em"))
                        item["autorizada"] = str(item.get("nfe_cod_status") or "").strip() == "100"
                        notas.append(item)

            return jsonify({
                "sucesso": True,
                "data_inicial": data_inicial.isoformat(),
                "notas": notas,
            })
        except Exception as exc:
            app.logger.exception("Falha ao consultar NF-e emitidas no ERP")
            return jsonify({"sucesso": False, "erro": str(exc)}), 500

    @app.post("/api/erp/produto-localizacao")
    def consultar_produto_localizacao():
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        payload = request.get_json(silent=True) or {}
        codigo = str(payload.get("codigo_interno") or "").strip()
        try:
            empresa = int(payload.get("empresa") or 1)
        except (TypeError, ValueError):
            empresa = 1
        if not codigo or len(codigo) > 80:
            return jsonify({"erro": "codigo_interno_invalido"}), 400
        try:
            with _conectar(cfg) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT localizacao_estoque FROM tproduto"
                        " WHERE cod_empresa = %s AND btrim(codigo_interno) = btrim(%s) LIMIT 2",
                        (empresa, codigo),
                    )
                    rows = cur.fetchall()
            if len(rows) > 1:
                return jsonify({"sucesso": False, "erro": "codigo_ambiguo"}), 409
            return jsonify({"sucesso": True, "encontrado": bool(rows),
                            "localizacao_estoque": (rows[0][0] or "") if rows else ""})
        except Exception:
            app.logger.exception("Falha ao consultar localização do produto")
            return jsonify({"sucesso": False, "erro": "consulta_indisponivel"}), 502

    @app.post("/api/erp/nfe-emitida")
    def consultar_nfe_emitida():
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 500

        try:
            payload = request.get_json(silent=True) or {}
            data_minima = _parse_data_minima(payload.get("data_minima"))
            numero = str(payload.get("numero") or "").strip()
            chave = "".join(ch for ch in str(payload.get("chave") or "") if ch.isdigit())
            if not numero and not chave:
                return jsonify({"sucesso": False, "erro": "numero_ou_chave_obrigatorio"}), 400

            with _conectar(cfg) as conn:
                with conn.cursor() as cur:
                    cur.execute(NFE_EMITIDA_SQL, (data_minima, numero, numero, chave, chave))
                    row = cur.fetchone()
                    if not row:
                        return jsonify({"sucesso": True, "nota": None})
                    cols = [desc[0] for desc in cur.description]
                    nota = dict(zip(cols, row))

            xml = nota.pop("nfe_arquivo_xml", None)
            pdf = nota.pop("pdf_danfe", None)
            nota["emitido_em"] = _date_to_api(nota.get("emitido_em"))
            nota["autorizada"] = str(nota.get("nfe_cod_status") or "").strip() == "100"
            nota["xml_base64"] = _b64(xml)
            nota["pdf_base64"] = _b64(pdf)
            return jsonify({"sucesso": True, "nota": nota})
        except Exception as exc:
            app.logger.exception("Falha ao consultar NF-e emitida no ERP")
            return jsonify({"sucesso": False, "erro": str(exc)}), 500

    @app.post("/api/erp/cadastro-email-por-cnpj")
    def consultar_cadastro_email_por_cnpj():
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 500

        try:
            payload = request.get_json(silent=True) or {}
            cnpj = "".join(ch for ch in str(payload.get("cnpj") or payload.get("cpf_cnpj") or "") if ch.isdigit())
            if not cnpj:
                return jsonify({"sucesso": False, "erro": "cnpj_obrigatorio"}), 400

            with _conectar(cfg) as conn:
                with conn.cursor() as cur:
                    cur.execute(CADASTRO_EMAIL_POR_CNPJ_SQL, (cnpj, cnpj))
                    row = cur.fetchone()
                    if not row:
                        return jsonify({"sucesso": True, "encontrado": False, "email": ""})

                    cols = [desc[0] for desc in cur.description]
                    item = dict(zip(cols, row))
                    return jsonify({
                        "sucesso": True,
                        "encontrado": True,
                        "cnpj": cnpj,
                        **item,
                    })
        except Exception as exc:
            app.logger.exception("Falha ao consultar e-mail de cadastro no ERP")
            return jsonify({"sucesso": False, "erro": str(exc)}), 500

    @app.post("/api/erp/cliente-endereco")
    def consultar_cliente_endereco():
        """Endereco do cliente por nome (melhor match) - usado pra montar a
        etiqueta de expedicao (Identificacao de Volume)."""
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 500

        try:
            payload = request.get_json(silent=True) or {}
            nome = str(payload.get("nome") or "").strip()
            if not nome:
                return jsonify({"sucesso": False, "erro": "nome_obrigatorio"}), 400

            with _conectar(cfg) as conn:
                with conn.cursor() as cur:
                    cur.execute(CLIENTE_ENDERECO_POR_NOME_SQL, (f"%{nome}%",))
                    row = cur.fetchone()
                    if not row:
                        return jsonify({"sucesso": True, "encontrado": False})

                    cols = [desc[0] for desc in cur.description]
                    cliente = dict(zip(cols, row))
                    return jsonify({"sucesso": True, "encontrado": True, "cliente": cliente})
        except Exception as exc:
            app.logger.exception("Falha ao consultar endereco do cliente no ERP")
            return jsonify({"sucesso": False, "erro": str(exc)}), 500

    @app.post("/api/erp/contas-receber-aberto")
    def consultar_contas_receber_aberto():
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 500

        try:
            payload = request.get_json(silent=True) or {}
            cpf_cnpj = "".join(ch for ch in str(payload.get("cpf_cnpj") or "") if ch.isdigit())
            numero_nota = str(payload.get("numero_nota") or "").strip()
            orcamento = str(payload.get("orcamento") or "").strip()
            incluir_pagos = bool(payload.get("incluir_pagos"))
            if not cpf_cnpj and not numero_nota and not orcamento:
                return jsonify({"sucesso": False, "erro": "cpf_cnpj_numero_nota_ou_orcamento_obrigatorio"}), 400
            try:
                limite = int(payload.get("limite") or 200)
            except (TypeError, ValueError):
                limite = 200
            limite = max(1, min(limite, 500))

            with _conectar(cfg) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        CONTAS_RECEBER_ABERTO_SQL,
                        (
                            incluir_pagos,
                            cpf_cnpj,
                            cpf_cnpj,
                            numero_nota,
                            numero_nota,
                            f"%{numero_nota}%",
                            orcamento,
                            orcamento,
                            orcamento,
                            limite,
                        ),
                    )
                    cols = [desc[0] for desc in cur.description]
                    titulos = []
                    for row in cur.fetchall():
                        item = dict(zip(cols, row))
                        item["vencimento_raw"] = _date_to_api(item.get("vencimento_raw"))
                        titulos.append(item)

            return jsonify({"sucesso": True, "titulos": titulos})
        except Exception as exc:
            app.logger.exception("Falha ao consultar contas a receber em aberto no ERP")
            return jsonify({"sucesso": False, "erro": str(exc)}), 500

    @app.post("/api/erp/contas-receber-boleto-pdf")
    def consultar_contas_receber_boleto_pdf():
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 500

        try:
            payload = request.get_json(silent=True) or {}
            codigo = str(payload.get("codigo") or "").strip()
            if not codigo:
                return jsonify({"sucesso": False, "erro": "codigo_obrigatorio"}), 400

            with _conectar(cfg) as conn:
                with conn.cursor() as cur:
                    cur.execute(CONTAS_RECEBER_BOLETO_PDF_SQL, (codigo,))
                    row = cur.fetchone()
                    if not row:
                        return jsonify({"sucesso": True, "encontrado": False, "pdf_base64": None})

                    cols = [desc[0] for desc in cur.description]
                    item = dict(zip(cols, row))
                    pdf = item.pop("boleto_pdf", None)
                    item["encontrado"] = True
                    item["pdf_base64"] = _b64(pdf)
                    item["pdf_len"] = len(bytes(pdf)) if pdf is not None else 0
                    return jsonify({"sucesso": True, **item})
        except Exception as exc:
            app.logger.exception("Falha ao consultar boleto PDF no contas a receber")
            return jsonify({"sucesso": False, "erro": str(exc)}), 500

    @app.post("/api/erp/entrada-chapa")
    def consultar_entrada_chapa():
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 500

        try:
            payload = request.get_json(silent=True) or {}
            numero_ar = str(payload.get("numero_ar") or payload.get("codigo_lancamento") or "").strip()
            numero_nota = str(payload.get("numero_nota") or "").strip()
            chave = "".join(ch for ch in str(payload.get("chave") or "") if ch.isdigit())
            if not numero_ar and not numero_nota and not chave:
                return jsonify({"sucesso": False, "erro": "numero_ar_numero_nota_ou_chave_obrigatorio"}), 400

            with _conectar(cfg) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        ENTRADA_CHAPA_SQL,
                        (
                            numero_ar,
                            numero_ar,
                            numero_ar,
                            numero_nota,
                            numero_nota,
                            numero_ar,
                            numero_nota,
                            chave,
                            chave,
                        ),
                    )
                    cols = [desc[0] for desc in cur.description]
                    rows = [dict(zip(cols, row)) for row in cur.fetchall()]
                    _enriquecer_valores_entrada(cur, rows)
                    _enriquecer_tributos_entrada(cur, rows)

            entrada = _montar_entrada_chapa(rows, numero_ar, numero_nota, chave)
            return jsonify({"sucesso": True, "entrada": entrada})
        except Exception as exc:
            app.logger.exception("Falha ao consultar entrada de chapa no ERP")
            return jsonify({"sucesso": False, "erro": str(exc)}), 500

    @app.post("/api/erp/entradas-chapa-lote")
    def consultar_entradas_chapa_lote():
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 500

        try:
            payload = request.get_json(silent=True) or {}
            entradas_payload = payload.get("entradas") or []
            if not isinstance(entradas_payload, list):
                return jsonify({"sucesso": False, "erro": "entradas_deve_ser_lista"}), 400
            entradas_payload = entradas_payload[:500]
            entradas = []

            with _conectar(cfg) as conn:
                with conn.cursor() as cur:
                    for item in entradas_payload:
                        if not isinstance(item, dict):
                            continue
                        numero_ar = str(item.get("numero_ar") or item.get("codigo_lancamento") or "").strip()
                        numero_nota = str(item.get("numero_nota") or "").strip()
                        chave = "".join(ch for ch in str(item.get("chave") or "") if ch.isdigit())
                        if not numero_ar and not numero_nota and not chave:
                            continue
                        cur.execute(
                            ENTRADA_CHAPA_SQL,
                            (
                                numero_ar,
                                numero_ar,
                                numero_ar,
                                numero_nota,
                                numero_nota,
                                numero_ar,
                                numero_nota,
                                chave,
                                chave,
                            ),
                        )
                        cols = [desc[0] for desc in cur.description]
                        rows = [dict(zip(cols, row)) for row in cur.fetchall()]
                        _enriquecer_valores_entrada(cur, rows)
                        _enriquecer_tributos_entrada(cur, rows)
                        entrada = _montar_entrada_chapa(rows, numero_ar, numero_nota, chave)
                        if entrada:
                            entradas.append(entrada)

            return jsonify({"sucesso": True, "entradas": entradas})
        except Exception as exc:
            app.logger.exception("Falha ao consultar entradas de chapa em lote no ERP")
            return jsonify({"sucesso": False, "erro": str(exc)}), 500

    @app.post("/api/erp/estoque-chapa-lote-saldo")
    def consultar_estoque_chapa_lote_saldo():
        """Saldo/saida/reservado por LOTE para as chapas do Controle de Chapas.

        Auto-descobre como o GRV amarra o lote na saida (coluna direta em
        tsaidaax OU tabela lote-serie via guid_linha) e no saldo/reserva
        (tabela de saldo por lote). Best-effort: campos que nao forem
        descobertos voltam vazios e o app usa o fallback por codigo.

        Entrada: {"codigos": ["19-01-00603", ...], "empresa": 1}
        Saida: {
          "por_lote": [{"codigo","lote","kg_saida","kg_reservado","kg_saldo"}],
          "por_codigo": {codigo: {"kg_saida","kg_reservado"}},
          "fontes": {"saida_lote": "...", "reservado_lote": "..."}
        }
        """
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 500
        try:
            payload = request.get_json(silent=True) or {}
            empresa = int(payload.get("empresa") or 1)
            codigos = []
            vistos = set()
            for c in payload.get("codigos") or []:
                chave = re.sub(r"[^A-Z0-9]", "", str(c or "").strip().upper())
                if chave and chave not in vistos:
                    vistos.add(chave)
                    codigos.append(chave)
            if not codigos:
                return jsonify({"sucesso": True, "por_lote": [], "por_codigo": {}, "fontes": {}})

            cod_norm = "regexp_replace(upper(trim(p.codigo_interno::text)), '[^A-Z0-9]', '', 'g')"
            por_lote: dict[tuple[str, str], dict[str, float]] = {}
            por_codigo: dict[str, dict[str, float]] = {c: {"kg_saida": 0.0, "kg_reservado": 0.0} for c in codigos}
            saldo_codigo: dict[str, dict[str, float]] = {}
            reservas_os: dict[str, list] = {}
            fontes = {"saida_lote": None, "reservado_lote": None, "saldo_codigo": None, "reservas_os": None}

            def _cols(cur, tabela):
                cur.execute(
                    "select column_name from information_schema.columns where table_schema='public' and table_name=%s",
                    (tabela,),
                )
                return {str(r[0]).strip().lower() for r in cur.fetchall() if r and r[0]}

            with _conectar(cfg) as conn:
                with conn.cursor() as cur:
                    # ---- BAIXA (saida) por lote: tsaida_loteserie.qtde_movimentada ----
                    # A saida amarra o lote na tsaida_loteserie: descricao = lote,
                    # qtde_movimentada = kg que saiu de fato (qtde = total do lote,
                    # nao serve). guid_pai liga no item da saida (tsaidaax.guid_linha)
                    # e tsaidaax.cod_produto -> tproduto.codigo_interno.
                    try:
                        cur.execute(
                            f"""
                            select {cod_norm} as codigo, trim(ls.descricao::text) as lote,
                                   sum(coalesce(ls.qtde_movimentada, 0))::double precision as kg_saida
                            from public.tsaida_loteserie ls
                            join public.tsaidaax i on i.cod_empresa = ls.cod_empresa and i.guid_linha = ls.guid_pai
                            join public.tproduto p on p.cod_empresa = i.cod_empresa and p.codigo = i.cod_produto
                            where ls.cod_empresa = %s and {cod_norm} = any(%s::text[])
                              and trim(coalesce(ls.descricao, '')) <> ''
                            group by 1, 2
                            """,
                            (empresa, codigos),
                        )
                        for cod, lote, kg in cur.fetchall():
                            cod = str(cod or "").strip()
                            lote = str(lote or "").strip()
                            kg = float(kg or 0)
                            if kg <= 0:
                                continue
                            por_lote.setdefault((cod, lote), {"kg_saida": 0.0, "kg_reservado": 0.0})["kg_saida"] += kg
                            por_codigo.setdefault(cod, {"kg_saida": 0.0, "kg_reservado": 0.0})["kg_saida"] += kg
                        fontes["saida_lote"] = "tsaida_loteserie.qtde_movimentada"
                    except Exception:
                        app.logger.exception("Falha na baixa por lote (tsaida_loteserie)")

                    # ---- Reservado: tabela saldo-por-lote (descoberta) senao por codigo ----
                    reservado_lote_ok = False
                    for tab in ("tproduto_lote", "testoque_lote", "tsaldo_lote", "tproduto_deposito_lote", "tprodutolote", "tsaldo_produto_lote"):
                        lcols = _cols(cur, tab)
                        if not lcols:
                            continue
                        res_col = next((c for c in ("qtde_reservada", "reservada", "qtd_reservada") if c in lcols), None)
                        lote_col = next((c for c in ("lote", "descricao", "num_lote", "lote_serie") if c in lcols), None)
                        prod_col = next((c for c in ("cod_produto", "codigo_produto") if c in lcols), None)
                        if res_col and lote_col and prod_col:
                            try:
                                cur.execute(
                                    f"""
                                    select {cod_norm} as codigo, trim(l.{_safe_ident(lote_col)}::text) as lote,
                                           sum(coalesce(l.{_safe_ident(res_col)}, 0))::double precision as kg_res
                                    from public.{_safe_ident(tab)} l
                                    join public.tproduto p on p.cod_empresa = l.cod_empresa and p.codigo = l.{_safe_ident(prod_col)}
                                    where l.cod_empresa = %s and {cod_norm} = any(%s::text[])
                                    group by 1, 2
                                    """,
                                    (empresa, codigos),
                                )
                                for cod, lote, kg in cur.fetchall():
                                    cod = str(cod or "").strip()
                                    lote = str(lote or "").strip()
                                    kg = float(kg or 0)
                                    por_lote.setdefault((cod, lote), {"kg_saida": 0.0, "kg_reservado": 0.0})["kg_reservado"] += kg
                                    por_codigo.setdefault(cod, {"kg_saida": 0.0, "kg_reservado": 0.0})["kg_reservado"] += kg
                                fontes["reservado_lote"] = f"{tab}.{res_col}"
                                reservado_lote_ok = True
                                break
                            except Exception:
                                app.logger.exception("Falha no reservado por lote (%s)", tab)
                    if not reservado_lote_ok:
                        try:
                            cur.execute(
                                f"""
                                select {cod_norm} as codigo, sum(coalesce(d.qtde_reservada, 0))::double precision as kg_res
                                from public.tproduto_deposito d
                                join public.tproduto p on p.cod_empresa = d.cod_empresa and p.codigo = d.cod_produto
                                where d.cod_empresa = %s and d.cod_deposito = 1 and {cod_norm} = any(%s::text[])
                                group by 1
                                """,
                                (empresa, codigos),
                            )
                            for cod, kg in cur.fetchall():
                                cod = str(cod or "").strip()
                                por_codigo.setdefault(cod, {"kg_saida": 0.0, "kg_reservado": 0.0})["kg_reservado"] = float(kg or 0)
                            fontes["reservado_lote"] = "tproduto_deposito.qtde_reservada (por codigo)"
                        except Exception:
                            app.logger.exception("Falha no reservado por codigo")

                    # ---- Saldo REAL por codigo ----
                    # Materia-prima fica no deposito 1. Material de TERCEIRO
                    # (cliente, familia N-37) fica espalhado nos depositos de
                    # cada cliente -> pra esses, soma TODOS os depositos. A
                    # familia (nome com "TERCEIRO") marca isso; terceiro=flag
                    # pra UI mostrar que e' material de cliente.
                    try:
                        cur.execute(
                            f"""
                            select {cod_norm} as codigo,
                                   sum(coalesce(d.qtde_total, 0))::double precision as qtde_total,
                                   sum(coalesce(d.qtde_reservada, 0))::double precision as qtde_reservada,
                                   sum(coalesce(d.qtde_disponivel, 0))::double precision as qtde_disponivel,
                                   max(coalesce(nullif(p.unidade, ''), nullif(p.unidade_compra, ''), 'KG')) as unidade,
                                   bool_or(upper(coalesce(f.nome, '')) like '%%TERCEIRO%%') as terceiro,
                                   (array_agg(dep.nome_pn order by d.qtde_total desc nulls last)
                                      filter (where coalesce(btrim(dep.nome_pn), '') <> ''))[1] as cliente
                            from public.tproduto_deposito d
                            join public.tproduto p on p.cod_empresa = d.cod_empresa and p.codigo = d.cod_produto
                            left join public.tfamilia f on f.cod_empresa = p.cod_empresa and f.codigo = p.cod_familia
                            left join public.tdeposito dep on dep.cod_empresa = d.cod_empresa and dep.codigo = d.cod_deposito
                            where d.cod_empresa = %s and {cod_norm} = any(%s::text[])
                              and (
                                d.cod_deposito = 1
                                or upper(coalesce(f.nome, '')) like '%%TERCEIRO%%'
                              )
                            group by 1
                            """,
                            (empresa, codigos),
                        )
                        for cod, qt, qr, qd, un, terceiro, cliente in cur.fetchall():
                            saldo_codigo[str(cod or "").strip()] = {
                                "qtde_total": round(float(qt or 0), 4),
                                "qtde_reservada": round(float(qr or 0), 4),
                                "qtde_disponivel": round(float(qd or 0), 4),
                                "unidade": str(un or "KG").strip().upper(),
                                "terceiro": bool(terceiro),
                                "cliente": (str(cliente).strip() if cliente else ""),
                            }
                        if saldo_codigo:
                            fontes["saldo_codigo"] = "tproduto_deposito (dep.1 + todos p/ terceiro)"
                    except Exception:
                        app.logger.exception("Falha no saldo real por codigo de chapa")

            saida_por_lote = [
                {
                    "codigo": cod,
                    "lote": lote,
                    "kg_saida": round(v.get("kg_saida", 0.0), 4),
                    "kg_reservado": round(v.get("kg_reservado", 0.0), 4),
                }
                for (cod, lote), v in por_lote.items()
            ]
            return jsonify({
                "sucesso": True,
                "por_lote": saida_por_lote,
                "por_codigo": {c: {
                    "kg_saida": round(v.get("saida_total_codigo", v.get("kg_saida", 0.0)), 4),
                    "kg_reservado": round(v.get("kg_reservado", 0.0), 4),
                } for c, v in por_codigo.items()},
                "saldo_codigo": saldo_codigo,
                "reservas_os": reservas_os,
                "fontes": fontes,
            })
        except Exception as exc:
            app.logger.exception("Falha ao consultar saldo de chapa por lote no ERP")
            return jsonify({"sucesso": False, "erro": str(exc)}), 500

    @app.post("/api/erp/chapa-lote-movimentos")
    def consultar_movimentos_chapa_lote():
        """Baixas de UM lote de chapa. Entrada: {"codigo", "lote", "empresa"}."""
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 500
        payload = request.get_json(silent=True) or {}
        codigo = re.sub(r"[^A-Z0-9]", "", str(payload.get("codigo") or "").strip().upper())
        lote = str(payload.get("lote") or "").strip()
        if not codigo or not lote:
            return jsonify({"sucesso": False, "erro": "codigo_e_lote_obrigatorios"}), 400
        try:
            with _conectar(cfg, readonly=True) as conn:
                with conn.cursor() as cur:
                    cur.execute(SQL_MOVIMENTOS_CHAPA_LOTE, (int(payload.get("empresa") or 1), codigo, lote))
                    cols = [desc[0] for desc in cur.description]
                    rows = [dict(zip(cols, row)) for row in cur.fetchall()]
            for row in rows:
                row["data"] = _date_to_api(row.get("data"))
            return jsonify({"sucesso": True, "movimentos": _json_safe(rows)})
        except Exception as exc:
            app.logger.exception("Falha ao consultar movimentos do lote de chapa")
            return jsonify({"sucesso": False, "erro": str(exc)}), 500

    @app.post("/api/erp/chapa-diag")
    def diagnostico_chapa_lote():
        """Diagnostico SO-LEITURA pra descobrir, no GRV real, (1) em que tabela
        e coluna a SAIDA guarda o numero/lote e (2) onde ficam as reservas por
        OS. Rodar uma vez com um numero de saida real e o codigo; devolve os
        metadados (tabelas/colunas candidatas) e onde o numero da saida aparece.
        Nao altera nada.

        Entrada: {"saida_numero": "54085", "codigo": "19-01-00564", "empresa": 1}
        """
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 500
        payload = request.get_json(silent=True) or {}
        saida_numero = str(payload.get("saida_numero") or "").strip()
        codigo = re.sub(r"[^A-Z0-9]", "", str(payload.get("codigo") or "").strip().upper())
        empresa = int(payload.get("empresa") or 1)
        out = {
            "sucesso": True, "saida_numero": saida_numero, "codigo": codigo,
            "tabelas": [], "colunas_lote_candidatas": {},
            "achados_numero_saida": [], "saldo_deposito": None,
        }
        try:
            with _conectar(cfg) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        select table_name from information_schema.tables
                        where table_schema = 'public' and (
                            table_name ilike '%saida%' or table_name ilike '%reserv%'
                            or table_name ilike '%requis%' or table_name ilike '%ordem%'
                            or table_name ilike '%loteserie%' or table_name ilike '%producao%'
                            or table_name ilike '%apontament%' or table_name ilike '%movto%'
                            or table_name ilike '%movim%'
                        )
                        order by table_name
                        """
                    )
                    nomes = [str(r[0]) for r in cur.fetchall() if r and r[0]]
                    for n in nomes:
                        cur.execute(
                            "select column_name from information_schema.columns "
                            "where table_schema='public' and table_name=%s order by ordinal_position",
                            (n,),
                        )
                        cols = [str(r[0]) for r in cur.fetchall() if r and r[0]]
                        out["tabelas"].append({"tabela": n, "colunas": cols})
                        loteish = [c for c in cols if any(k in c.lower() for k in ("lote", "serie", "os", "ordem", "requis"))]
                        if loteish:
                            out["colunas_lote_candidatas"][n] = loteish
                    # Onde o numero da saida aparece? (acha a tabela header da saida)
                    if saida_numero:
                        for n in nomes:
                            cur.execute(
                                "select column_name from information_schema.columns "
                                "where table_schema='public' and table_name=%s",
                                (n,),
                            )
                            numcols = [
                                str(r[0]) for r in cur.fetchall()
                                if r and r[0] and any(k in str(r[0]).lower() for k in ("numero", "num_", "documento", "doc", "codigo"))
                            ]
                            for cc in numcols:
                                try:
                                    cur.execute(
                                        f"select count(*) from public.{_safe_ident(n)} "
                                        f"where {_safe_ident(cc)}::text = %s",
                                        (saida_numero,),
                                    )
                                    qt = int((cur.fetchone() or [0])[0] or 0)
                                    if qt > 0:
                                        out["achados_numero_saida"].append({"tabela": n, "coluna": cc, "linhas": qt})
                                except Exception:
                                    pass
                    # Saldo do deposito pro codigo (confirma a base do saldo real)
                    if codigo:
                        try:
                            cur.execute(
                                """
                                select d.cod_deposito,
                                       sum(coalesce(d.qtde_total, 0))::double precision,
                                       sum(coalesce(d.qtde_reservada, 0))::double precision,
                                       sum(coalesce(d.qtde_disponivel, 0))::double precision
                                from public.tproduto_deposito d
                                join public.tproduto p on p.cod_empresa = d.cod_empresa and p.codigo = d.cod_produto
                                where d.cod_empresa = %s
                                  and regexp_replace(upper(trim(p.codigo_interno::text)), '[^A-Z0-9]', '', 'g') = %s
                                group by d.cod_deposito order by d.cod_deposito
                                """,
                                (empresa, codigo),
                            )
                            out["saldo_deposito"] = [
                                {"cod_deposito": int(dep or 0), "qtde_total": round(float(qt or 0), 3),
                                 "qtde_reservada": round(float(qr or 0), 3), "qtde_disponivel": round(float(qd or 0), 3)}
                                for dep, qt, qr, qd in cur.fetchall()
                            ]
                        except Exception:
                            app.logger.exception("Falha no saldo_deposito do diagnostico")
            return jsonify(out)
        except Exception as exc:
            app.logger.exception("Falha no diagnostico de chapa")
            return jsonify({"sucesso": False, "erro": str(exc)}), 500

    @app.post("/api/erp/entrada-chapa-desde")
    def consultar_entradas_chapa_desde():
        cfg = _config()
        if not _authorized(cfg):
            return jsonify({"erro": "nao_autorizado"}), 401
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return jsonify({"erro": "postgres_nao_configurado"}), 500

        try:
            payload = request.get_json(silent=True) or {}
            data_minima = _parse_data_minima(payload.get("data_recebimento_minima"))
            cfops = [str(c).strip()[:4] for c in (payload.get("cfops") or ["1901", "1915", "1924"]) if str(c).strip()]
            controles = [str(c).strip() for c in (payload.get("controles_lote") or ["1", "3"]) if str(c).strip()]
            if not cfops:
                cfops = ["1901", "1915", "1924"]
            if not controles:
                controles = ["1", "3"]
            try:
                limite = int(payload.get("limite") or 500)
            except (TypeError, ValueError):
                limite = 500
            limite = max(1, min(limite, 1000))

            with _conectar(cfg) as conn:
                with conn.cursor() as cur:
                    cur.execute(ENTRADAS_CHAPA_DESDE_SQL, (data_minima, controles, controles, limite))
                    cols = [desc[0] for desc in cur.description]
                    rows = [dict(zip(cols, row)) for row in cur.fetchall()]
                    _enriquecer_valores_entrada(cur, rows)
                    _enriquecer_tributos_entrada(cur, rows)

            grupos: dict[str, list[dict[str, Any]]] = {}
            for row in rows:
                chave_grupo = str(row.get("codigo_lancamento") or row.get("numero_nota") or row.get("chave_acesso") or "")
                if chave_grupo:
                    grupos.setdefault(chave_grupo, []).append(row)

            entradas = []
            for grupo_rows in grupos.values():
                entrada = _montar_entrada_chapa(grupo_rows)
                if entrada:
                    entradas.append(entrada)

            return jsonify({
                "sucesso": True,
                "data_recebimento_minima": data_minima.isoformat(),
                "entradas": entradas,
            })
        except Exception as exc:
            app.logger.exception("Falha ao consultar entradas de chapa desde data no ERP")
            return jsonify({"sucesso": False, "erro": str(exc)}), 500

    return app


app = create_app()


if __name__ == "__main__":
    host = _env("ERP_BRIDGE_HOST", "0.0.0.0")
    port = _env_int("ERP_BRIDGE_PORT", "8088")
    app.run(host=host, port=port)
