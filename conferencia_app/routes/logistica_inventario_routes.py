"""Rotas da funcionalidade de Inventario Inicial da Logistica."""

from __future__ import annotations

import json
import math
import os
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from io import BytesIO
from pathlib import Path
from urllib.parse import quote

from flask import Blueprint, current_app, jsonify, render_template, request, session, send_file
from openpyxl import Workbook
import requests

from ..auth import has_permission, permission_required, permission_required_any, roles_required, is_admin_session
from ..extensions import db
from ..models import (
    ChapaCalculo,
    ChapaCalculoLog,
    ChapaControleExclusao,
    ChapaAuditoria,
    ChapaLoteCorrecao,
    InventarioCiclicoItem,
    ItemNota,
    LogisticaInventarioAjuste,
    LogisticaInventarioAnaliseCausa,
    LogisticaInventarioInicial,
    LogisticaInventarioLote,
    LogisticaInventarioRelatorioAjuste,
    RELATORIO_AJUSTE_DEPOSITO_TIPOS,
    RELATORIO_AJUSTE_MOTIVOS,
    RELATORIO_AJUSTE_MOTIVOS_POR_TIPO,
    RELATORIO_AJUSTE_TIPOS,
)
from ..services.logistica_inventario_relatorio_pdf import gerar_relatorio_ajuste_pdf
from ..services import teams_service
from ..services.erp_estoque_service import (
    descricao_para,
    buscar_consumo_kardex_grv,
    buscar_fornecimentos_grv,
    buscar_fornecimentos_lote_grv,
    buscar_estoque_grv,
    buscar_ordens_compra_abertas_grv,
    buscar_planejamento_grv,
    buscar_reservas_produto_acabado_grv,
    cadastro_para,
    custo_medio_para,
    qtde_grv_para,
)
from ..services import logistica_inventario_ajuste_service as ajuste_svc
from ..services import inventario_ciclico_service as ciclico_svc
from ..services import inventario_painel_service as painel_svc
from ..services import estoque_planejamento_service as planejamento_svc
from ..services import estoque_foto_service as foto_svc
from ..services import estoque_em_processo_service as em_processo_svc
from ..services import estoque_cmv_service as cmv_svc
from ..services import estoque_consumo_service as consumo_svc
from ..services.estoque_analise_export import gerar_excel_analise
from ..tempo import agora_br


logistica_inventario_bp = Blueprint("logistica_inventario", __name__)

PERMISSION = "PAGE_LOGISTICA_INVENTARIO"
PERMISSION_VALIDACAO = "PAGE_LOGISTICA_INVENTARIO_VALIDACAO"
PERMISSION_FINANCE = "PAGE_LOGISTICA_INVENTARIO_FINANCE"
PERMISSION_FISCAL = "PAGE_LOGISTICA_INVENTARIO_FISCAL"
PERMISSION_PULAR_ETAPA = "PAGE_LOGISTICA_INVENTARIO_PULAR_ETAPA"
# Contagem marcada como transferencia de deposito: so' Admin ou quem tiver.
PERMISSION_TRANSF_DEPOSITO = "PAGE_LOGISTICA_INVENTARIO_TRANSF_DEPOSITO"
# Consulta da tela de Estoque sem a contagem de inventario nem o Controle de
# Chapas (que a PERMISSION base tambem abre). Quem tem a base continua vendo.
PERMISSION_ESTOQUE = "PAGE_LOGISTICA_ESTOQUE"
# Informar/corrigir o valor em estoque de meses fechados (grafico do painel).
PERMISSION_ESTOQUE_VALOR = "MANAGE_LOGISTICA_ESTOQUE_VALOR"
# Analisar (realizados/ajustes/analise de causa) exige permissao propria;
# a permissao base (PERMISSION) da acesso so a aba de contagem.
PERMISSOES_ANALISE = (PERMISSION_VALIDACAO, PERMISSION_FINANCE, PERMISSION_FISCAL)
# Abre SO a fila de Analise de Causa Raiz (ver e registrar), sem Realizados nem
# Ajuste de Estoque: e' pro conferente que investiga o motivo e devolve pro
# gestor. Quem ja tem PERMISSOES_ANALISE continua vendo a fila.
PERMISSION_ANALISE_CAUSA = "PAGE_LOGISTICA_INVENTARIO_ANALISE_CAUSA"
PERMISSOES_ANALISE_CAUSA = PERMISSOES_ANALISE + (PERMISSION_ANALISE_CAUSA,)
ABAS_INVENTARIO = ("painel", "inventariar", "realizados", "ajustes", "analise", "ciclico")
# Inventario ciclico dirigido: aba desta tela, regras em inventario_ciclico_routes/service.
PERMISSOES_CICLICO = ("PAGE_INVENTARIO_CICLICO_CONTAGEM", "PAGE_INVENTARIO_CICLICO_GESTAO")
# Painel do inventario: permissao propria, dada pessoa a pessoa (27/11/2026).
PERMISSION_PAINEL = "PAGE_LOGISTICA_INVENTARIO_PAINEL"
INVENTARIO_EXPORT_JSON_REL_PATH = "inventario_material_local.json"
UNIDADES_PADRAO = [
    "UN", "PC", "CX", "PCT", "RL", "KG", "G", "MG", "L", "ML", "M", "CM", "MM", "M2", "M3",
]
ESTOQUE_VISOES = {
    "materia_prima": {"label": "Matéria-prima", "familia": "N - 01 - MATÉRIA-PRIMA"},
    "revenda": {"label": "Material para revenda", "familia": "N - 00 - MERCADORIA PARA REVENDA"},
    "produto_acabado": {"label": "Produto acabado", "familia": "N - 04 - PRODUTOS"},
    "insumos": {"label": "Insumos da produção", "familia": "N - 06 - INSUMOS DA PRODUÇÃO"},
    # So' EPI (grupo 3) e uniformes (grupo 9), os mesmos do Facilities: o resto
    # da N-39 fica de fora (pedido da logistica em 17/11/2026).
    "uso_consumo": {"label": "EPI e uniformes", "familia": "N - 39 - USO E CONSUMO (C/ ESTOQUE)", "grupos": ["3", "9"]},
    # 21/11/2026. "familia_nome": casa pelo nome sem o prefixo "N - 00 - " (o
    # numero dessas familias no GRV nao foi conferido).
    "embalagem": {"label": "Embalagem", "familia": "EMBALAGEM", "familia_nome": True},
    # Material no terceiro para industrializar: so' saldo, de todos os
    # depositos (estoque_em_processo_service), sem planejamento.
    "em_processo": {"label": "Produtos em processo", "familia": "PRODUTO EM PROCESSO", "familia_nome": True},
    # Dez/2026: a contabilidade conta como estoque. So' saldo e valor, sem
    # planejamento (fora de VISOES_PLANEJAMENTO), como o produto acabado.
    "pecas_maquina": {"label": "Peças de máquinas", "familia": "N - 21 - PEÇAS DE MÁQUINAS"},
    "material_especifico": {"label": "Material específico", "familia": "N - 42 - MATÉRIA-PRIMA - MATERIAL ESPECÍFICO"},
}
# Visoes de material comprado e consumido: tem planejamento (minimo/lote) e OC.
# Produto acabado e produtos em processo ficam de fora - nao sao comprados.
VISOES_PLANEJAMENTO = {"materia_prima", "revenda", "insumos", "uso_consumo", "embalagem"}
# EPI e uniformes e' despesa, nao custo da mercadoria: fica fora do CMV.
VISOES_CMV = [v for v in ESTOQUE_VISOES if v != "uso_consumo"]
# Valor do estoque no painel = o da contabilidade (dez/2026): produto em
# processo e' WIP, nao e' estoque da logistica. A aba continua pra consulta.
VISOES_PAINEL = [v for v in ESTOQUE_VISOES if v != "em_processo"]
# A foto da tela guarda a serie dos ultimos 37 meses: a maior janela aceita
# (36) mais o mes corrente.
ESTOQUE_FOTO_MESES_SERIE = 37
# Gases da producao em N-41 (uso e consumo sem estoque): o GRV baixa na propria
# entrada da NF e a compra e' feita conforme a producao pede. Aparecem nos
# insumos so pra consulta - sem saldo, cobertura, curva ABC nem minimo
# (decisao da logistica em 22/10/2026).
INSUMOS_SEM_CONTROLE_ESTOQUE = {"28-12-00001", "28-12-00003", "28-12-00012"}
# Excel sem limite de itens (17/11/2026): fornecimentos vem numa consulta so'
# (bridge /fornecimentos-lote). Bridge antiga so' tem a consulta item a item
# (~1,5 s cada): acima disso as abas de fornecimento saem vazias, com aviso.
ESTOQUE_EXPORTAR_ITEM_A_ITEM_MAX = 200


def _normalizar_busca(texto: str | None) -> str:
    valor = unicodedata.normalize("NFKD", str(texto or "").strip().upper())
    valor = "".join(ch for ch in valor if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", valor)


def _nivel_cobertura(saldo_disponivel: float | None, consumo_diario: float) -> tuple[int | None, str, str]:
    if saldo_disponivel is None:
        return None, "sem_estoque", "Sem registro no GRV"
    if consumo_diario <= 0:
        return None, "sem_consumo", "Sem consumo no periodo"
    # Arredonda pra baixo: "3,2 dias" de saldo nao cobre o 4o dia. Arredondar
    # pra cima fazia o item parecer 1 dia mais seguro do que esta.
    dias = int(math.floor(float(saldo_disponivel or 0) / consumo_diario))
    critico = int(current_app.config.get("ESTOQUE_MATERIA_PRIMA_DIAS_CRITICOS", 7))
    atencao = int(current_app.config.get("ESTOQUE_MATERIA_PRIMA_DIAS_ATENCAO", 15))
    if dias <= critico:
        return dias, "critico", "Cobertura critica"
    if dias <= atencao:
        return dias, "atencao", "Monitorar cobertura"
    return dias, "normal", "Cobertura adequada"


def _fmt_registro(row: LogisticaInventarioInicial, incluir_grv: bool = False) -> dict:
    dados = {
        "id": row.id,
        "local_codigo": row.local_codigo,
        "codigo_produto": row.codigo_produto,
        "unidade_medida": row.unidade_medida,
        "quantidade": row.quantidade,
        "lote": row.lote or "",
        "lotes": [{"lote": item.lote, "quantidade": item.quantidade} for item in row.lotes],
        "observacao": row.observacao or "",
        "motivo": row.motivo or "",
        "criado_por": row.criado_por,
        "criado_em": row.criado_em.isoformat() if row.criado_em else None,
        "atualizado_em": row.atualizado_em.isoformat() if row.atualizado_em else None,
    }
    # So incluido quando explicitamente pedido (tela de consulta/revisao).
    # A tela de contagem (Novo Inventario) NUNCA pede isso, pra nao vesar a
    # conferencia com o saldo esperado - mesma logica da conferencia cega
    # usada no resto do sistema.
    #
    # O saldo do GRV usado aqui e' o SNAPSHOT gravado no momento da contagem
    # (ver criar_inventario_inicial), nao uma consulta em tempo real - senao
    # uma contagem que batia com o GRV na hora em que foi feita passaria a
    # aparecer como "divergente" so porque o estoque mudou depois (giro
    # normal), sem relacao nenhuma com erro de contagem.
    if incluir_grv:
        qtde_grv = row.qtde_grv_no_momento
        dados["qtde_grv"] = qtde_grv
        dados["grv_consultado_em"] = row.grv_consultado_em.isoformat() if row.grv_consultado_em else None
        dados["divergente"] = (qtde_grv is not None) and (abs(float(row.quantidade or 0) - qtde_grv) > ajuste_svc.TOLERANCIA_DIVERGENCIA)
    return dados


def _build_query(local: str = "", codigo: str = ""):
    query = LogisticaInventarioInicial.query
    if local:
        query = query.filter(LogisticaInventarioInicial.local_codigo.ilike(f"%{local}%"))
    if codigo:
        query = query.filter(LogisticaInventarioInicial.codigo_produto.ilike(f"%{codigo}%"))
    return query


def _token_integracao_inventario_recebido() -> str:
    token = str(request.headers.get("X-Integracao-Token") or "").strip()
    if token:
        return token
    auth = str(request.headers.get("Authorization") or "").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return str(request.args.get("token") or "").strip()


def _token_integracao_inventario_valido() -> bool:
    # Usa token proprio do inventario; se ausente, reaproveita token da integracao de expedicao.
    esperado = str(
        current_app.config.get("INVENTARIO_INTEGRACAO_TOKEN")
        or current_app.config.get("EXPEDICAO_INTEGRACAO_TOKEN")
        or ""
    ).strip()
    if not esperado:
        return True
    return _token_integracao_inventario_recebido() == esperado


def _gerar_dados_material_local(rows: list[LogisticaInventarioInicial]) -> list[dict]:
    # Mantem apenas a versao mais recente por par (material, local).
    mais_recente_por_chave: dict[tuple[str, str], LogisticaInventarioInicial] = {}
    for row in rows:
        codigo = str(row.codigo_produto or "").strip().upper()
        local = str(row.local_codigo or "").strip().upper()
        if not codigo or not local:
            continue
        chave = (codigo, local)
        atual = mais_recente_por_chave.get(chave)
        if not atual or (row.atualizado_em or row.criado_em or datetime.min) > (atual.atualizado_em or atual.criado_em or datetime.min):
            mais_recente_por_chave[chave] = row

    saida = []
    for (codigo, local), row in sorted(mais_recente_por_chave.items()):
        saida.append(
            {
                "codigo_material": codigo,
                "local": local,
                "quantidade": float(row.quantidade or 0),
                "unidade": str(row.unidade_medida or "UN"),
                "atualizado_em": (row.atualizado_em or row.criado_em).isoformat() if (row.atualizado_em or row.criado_em) else None,
            }
        )
    return saida


def _montar_payload_material_local() -> dict:
    rows = (
        LogisticaInventarioInicial.query
        .order_by(LogisticaInventarioInicial.atualizado_em.desc(), LogisticaInventarioInicial.id.desc())
        .all()
    )
    dados = _gerar_dados_material_local(rows)
    return {
        "sucesso": True,
        "gerado_em": agora_br().isoformat(),
        "total": len(dados),
        "dados": dados,
    }


def _salvar_snapshot_inventario_json(payload: dict) -> Path:
    static_dir = Path(__file__).resolve().parents[2] / "static"
    static_dir.mkdir(parents=True, exist_ok=True)
    out_path = static_dir / INVENTARIO_EXPORT_JSON_REL_PATH
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return out_path


def _enviar_para_grv(payload: dict) -> dict:
    api_url = str(
        os.environ.get("INVENTARIO_GRV_API_URL")
        or os.environ.get("ERP_LANCAMENTO_API_URL")
        or current_app.config.get("INVENTARIO_GRV_API_URL")
        or current_app.config.get("ERP_LANCAMENTO_API_URL")
        or ""
    ).strip()
    token = str(
        os.environ.get("INVENTARIO_GRV_API_TOKEN")
        or os.environ.get("ERP_LANCAMENTO_API_TOKEN")
        or current_app.config.get("INVENTARIO_GRV_API_TOKEN")
        or current_app.config.get("ERP_LANCAMENTO_API_TOKEN")
        or ""
    ).strip()
    timeout = int(
        os.environ.get("INVENTARIO_GRV_API_TIMEOUT")
        or os.environ.get("ERP_LANCAMENTO_API_TIMEOUT")
        or current_app.config.get("INVENTARIO_GRV_API_TIMEOUT")
        or current_app.config.get("ERP_LANCAMENTO_API_TIMEOUT")
        or 30
    )

    if not api_url:
        return {"enviado": False, "motivo": "INVENTARIO_GRV_API_URL nao configurada."}

    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "ngrok-skip-browser-warning": "true",
        "User-Agent": "ColumbiaSync/Inventario-GRV",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    resp = requests.post(api_url, headers=headers, json=payload, timeout=timeout)
    resp.raise_for_status()
    body = resp.json() if (resp.headers.get("content-type", "").lower().find("json") >= 0) else {}
    return {
        "enviado": True,
        "status_code": resp.status_code,
        "resposta": body if isinstance(body, dict) else {},
    }


def _pode_analisar() -> bool:
    return any(has_permission(p) for p in PERMISSOES_ANALISE)


def _ids_do_ciclico(rows) -> set[int]:
    """Quais contagens vieram do inventario ciclico (o resto e' avulso).
    Pelo vinculo do item, nao pelo motivo: antes de 03/11 o avulso tambem
    escolhia o motivo "Inventario Ciclico"."""
    ids = [row.id for row in rows]
    vinculados: set[int] = set()
    for i in range(0, len(ids), 500):
        vinculados.update(
            cid for (cid,) in db.session.query(InventarioCiclicoItem.contagem_id)
            .filter(InventarioCiclicoItem.contagem_id.in_(ids[i:i + 500]))
        )
    return vinculados


def _render_inventario(aba: str):
    """Tela unica do inventario: as abas visiveis dependem da permissao."""
    if aba not in ABAS_INVENTARIO:
        aba = "inventariar"
    return render_template(
        "logistica_inventario.html",
        user=session["username"],
        user_role=session.get("role", ""),
        aba_inicial=aba,
        pode_inventariar=has_permission(PERMISSION),
        pode_analisar=_pode_analisar(),
        pode_painel=has_permission(PERMISSION_PAINEL),
        pode_analise_causa=any(has_permission(p) for p in PERMISSOES_ANALISE_CAUSA),
        pode_validar=has_permission(PERMISSION_VALIDACAO),
        pode_finance=has_permission(PERMISSION_FINANCE),
        pode_fiscal=has_permission(PERMISSION_FISCAL),
        pode_pular_etapa=has_permission(PERMISSION_PULAR_ETAPA),
        pode_transf_deposito=has_permission(PERMISSION_TRANSF_DEPOSITO),
        pode_ciclico_contar=has_permission(PERMISSOES_CICLICO[0]),
        pode_ciclico_gestao=has_permission(PERMISSOES_CICLICO[1]),
    )


@logistica_inventario_bp.route("/logistica/inventario")
@permission_required_any(PERMISSION, *PERMISSOES_ANALISE_CAUSA, *PERMISSOES_CICLICO, PERMISSION_PAINEL)
def inventario_home_page():
    aba = str(request.args.get("aba") or "")
    if aba not in ABAS_INVENTARIO:
        # Quem ve o Painel abre nele (pedido da Logistica em 27/11/2026).
        if has_permission(PERMISSION_PAINEL):
            aba = "painel"
        elif has_permission(PERMISSION):
            aba = "inventariar"
        elif _pode_analisar():
            aba = "ajustes"
        elif any(has_permission(p) for p in PERMISSOES_ANALISE_CAUSA):
            aba = "analise"
        else:
            aba = "ciclico"
    return _render_inventario(aba)


@logistica_inventario_bp.route("/logistica/inventario/novo")
@permission_required(PERMISSION)
def inventario_novo_page():
    return _render_inventario("inventariar")


@logistica_inventario_bp.route("/logistica/inventario/consulta")
@permission_required_any(PERMISSION_VALIDACAO, PERMISSION_FINANCE, PERMISSION_FISCAL)
def inventario_consulta_page():
    return _render_inventario("realizados")


@logistica_inventario_bp.route("/logistica/estoque")
@logistica_inventario_bp.route("/logistica/estoque-materia-prima")
@permission_required_any(PERMISSION, PERMISSION_ESTOQUE)
def estoque_page():
    return render_template(
        "logistica_estoque_materia_prima.html",
        user=session["username"],
        user_role=session.get("role", ""),
    )


def _sim(valor) -> bool:
    return str(valor or "").strip().lower() in {"1", "true", "sim", "yes"}


def _filtros_estoque(args, limite_padrao: int | None = 300) -> dict:
    """Filtros da tela (query string da lista ou corpo do Excel). limite None = tudo."""
    limite = limite_padrao
    if limite_padrao is not None:
        try:
            limite = max(1, min(int(args.get("limit") or limite_padrao), 800))
        except (TypeError, ValueError):
            limite = limite_padrao
    return {
        "termo": _normalizar_busca(args.get("q")),
        "incluir_sem_saldo": _sim(args.get("incluir_sem_saldo")),
        "limite": limite,
        "nivel": str(args.get("nivel") or "").strip().lower(),
        "estoque_minimo": _sim(args.get("estoque_minimo")),
        "excedente": _sim(args.get("excedente")),
        "slow_mover": _sim(args.get("slow_mover")),
    }


def _nome_familia(familia: str | None) -> str:
    """'N - 05 - EMBALAGEM' -> 'EMBALAGEM'."""
    return re.sub(r"^[A-Z]\s*-\s*\d+\s*-\s*", "", _normalizar_busca(familia))


def _familia_da_visao(visao: str, familia: str | None, grupo: str | None) -> bool:
    cfg = ESTOQUE_VISOES[visao]
    if cfg.get("familia_nome"):
        if _nome_familia(familia) != _normalizar_busca(cfg["familia"]):
            return False
    elif _normalizar_busca(familia) != _normalizar_busca(cfg["familia"]):
        return False
    grupos = set(cfg.get("grupos") or [])
    return not grupos or str(grupo or "").strip() in grupos


def visao_da_familia(familia: str | None, grupo: str | None) -> str | None:
    """Visao do Estoque de um item pela familia/grupo do GRV (None = fora)."""
    return next((v for v in ESTOQUE_VISOES if _familia_da_visao(v, familia, grupo)), None)


def _itens_da_visao(visao: str, por_codigo: dict):
    """(codigo, item do GRV, sem_controle) de tudo o que a visao mostra."""
    for codigo, item in por_codigo.items():
        sem_controle = visao == "insumos" and codigo in INSUMOS_SEM_CONTROLE_ESTOQUE
        if not sem_controle and not _familia_da_visao(visao, item.get("familia"), item.get("grupo")):
            continue
        yield codigo, item, sem_controle


def _aparar_historicos(historicos: dict) -> dict:
    """So' os meses que a maior janela aceita usa: a serie vem desde 2019 e
    deixaria a foto varias vezes maior."""
    corte = planejamento_svc._meses_fechados(agora_br().date(), ESTOQUE_FOTO_MESES_SERIE)[0]
    return {
        codigo: {**hist, "serie_mensal": [m for m in hist.get("serie_mensal") or [] if str(m.get("mes") or "") >= corte]}
        for codigo, hist in (historicos or {}).items()
    }


def _coletar_visao(visao: str, anterior: dict | None, janela_meses: int) -> dict:
    """Tudo o que a tela da visao precisa do GRV, cru, para a foto. Sem o
    saldo a atualizacao falha (a foto anterior continua valendo); se outra
    consulta falhar, fica a parte da foto anterior e a foto sai "parcial"."""
    anterior = anterior or {}
    if visao == "em_processo":
        # So' saldo, de todos os depositos: nada de consumo, reserva, OC nem historico.
        return {"linhas": em_processo_svc.coletar(), "consumo": None, "reservas": {}, "ocs": {},
                "historicos": None, "historicos_em": None, "historicos_janela_pedida": None, "parcial": []}
    estoque = buscar_estoque_grv(forcar_atualizacao=True)
    if not estoque.get("por_codigo"):
        # Estoque vazio e' bridge respondendo errado: gravar zeraria a tela.
        raise RuntimeError("O GRV devolveu o estoque vazio.")
    linhas = []
    for codigo, item, sem_controle in _itens_da_visao(visao, estoque["por_codigo"]):
        linhas.append({
            "codigo": codigo,
            "descricao": str(item.get("item") or "").strip(),
            "familia": str(item.get("familia") or "").strip(),
            "grupo": str(item.get("grupo") or "").strip(),
            "unidade": str(item.get("unidade") or "UN").strip() or "UN",
            "saldo_disponivel": float(item.get("qtde_disponivel") or 0),
            "saldo_reservado": float(item.get("qtde_reservada") or 0),
            "saldo_total": float(item.get("qtde_total") or 0),
            "estoque_minimo": float(item.get("estoque_minimo") or 0),
            "lote_economico": float(item.get("lote_economico") or 0),
            "localizacoes": sorted(set(str(x or "").strip() for x in item.get("localizacoes") or [] if str(x or "").strip())),
            "sem_controle_estoque": sem_controle,
            "custo_medio": item.get("custo_medio"),
            # Valor do estoque: custo fiscal, o da contabilidade. None = bridge antiga.
            "custo_fiscal": item.get("custo_fiscal"),
        })
    codigos = [linha["codigo"] for linha in linhas]
    parcial = []

    def consultar(nome, consulta):
        try:
            return consulta()
        except Exception:
            current_app.logger.warning("Foto do estoque (%s): %s nao respondeu.", visao, nome, exc_info=True)
            parcial.append(nome)
            return None

    consumo = None
    reservas = None
    if codigos:
        # 90 dias (decisao da logistica em 25/09/2026): materia-prima baixa em
        # lotes e 30 dias oscilava demais e marcava "sem consumo" item de giro lento.
        consumo = consultar("consumo", lambda: buscar_consumo_kardex_grv(codigos=codigos, janela_dias=90, forcar_atualizacao=True))
        reservas = consultar("reservas", lambda: buscar_reservas_produto_acabado_grv(codigos=codigos, forcar_atualizacao=True))
    consumo = {"por_codigo": consumo.get("por_codigo") or {}, "janela_dias": int(consumo.get("janela_dias") or 90)} if consumo is not None else anterior.get("consumo")
    reservas = reservas if reservas is not None else anterior.get("reservas")

    historicos = None
    historicos_em = None
    janela_pedida = None
    if visao in VISOES_PLANEJAMENTO:
        planejaveis = [planejamento_svc.chave_codigo(linha["codigo"]) for linha in linhas if not linha["sem_controle_estoque"]]
        base = anterior.get("historicos") if foto_svc.historico_reaproveitavel(anterior, janela_meses) else None
        faltando = [c for c in planejaveis if c not in (base or {})]
        if base is not None and not faltando:
            novos = {}
        else:
            novos = consultar("historico", lambda: buscar_planejamento_grv(
                codigos=faltando if base is not None else planejaveis, meses=janela_meses,
            ))
        if novos is not None:
            historicos = {**(base or {}), **_aparar_historicos(novos)}
            historicos = {c: historicos[c] for c in planejaveis if c in historicos}
            historicos_em = anterior["historicos_em"] if base is not None else agora_br().isoformat(timespec="seconds")
            janela_pedida = janela_meses
        else:
            historicos = anterior.get("historicos")
            historicos_em = anterior.get("historicos_em")
            janela_pedida = anterior.get("historicos_janela_pedida")

    ocs = None
    if visao in VISOES_PLANEJAMENTO:
        # OC aberta so' interessa a item com consumo (a cobertura projetada).
        com_consumo = {c for c, d in ((consumo or {}).get("por_codigo") or {}).items() if float(d.get("consumo_medio_diario") or 0) > 0}
        com_consumo |= {c for c, h in (historicos or {}).items() if any(float(m.get("saida") or 0) > 0 for m in h.get("serie_mensal") or [])}
        codigos_oc = [linha["codigo"] for linha in linhas if planejamento_svc.chave_codigo(linha["codigo"]) in com_consumo]
        if codigos_oc:
            ocs = consultar("ocs", lambda: buscar_ordens_compra_abertas_grv(codigos=codigos_oc, forcar_atualizacao=True))
        ocs = ocs if ocs is not None else anterior.get("ocs") if "ocs" in parcial else {}
    return {
        "linhas": linhas,
        "consumo": consumo,
        "reservas": reservas or {},
        "ocs": ocs or {},
        "historicos": historicos,
        "historicos_em": historicos_em,
        "historicos_janela_pedida": janela_pedida,
        "parcial": parcial,
    }


# Contas da familia inteira por (foto, parametros, ajustes): ~0,5 s pra 2.500
# itens, e a busca da tela chama a rota a cada tecla.
_PLANEJAMENTO_CACHE: dict[str, dict] = {}


def _planejamento_da_foto(visao: str, versao: str | None, familia_itens: dict, historicos: dict, parametros: dict, ajustes: dict) -> dict:
    chave = json.dumps([visao, versao, parametros, ajustes, agora_br().date().isoformat()], sort_keys=True, default=str)
    if versao and chave in _PLANEJAMENTO_CACHE:
        return _PLANEJAMENTO_CACHE[chave]
    planejamento = planejamento_svc.calcular_planejamento(familia_itens, historicos, parametros, ajustes=ajustes)
    if versao:
        if len(_PLANEJAMENTO_CACHE) >= 8:
            _PLANEJAMENTO_CACHE.clear()
        _PLANEJAMENTO_CACHE[chave] = planejamento
    return planejamento


def _montar_estoque(visao: str, dados: dict, parametros: dict, versao: str | None = None, filtros: dict | None = None) -> dict:
    """A resposta da tela a partir da foto: filtros, contas e resumo."""
    visao_cfg = ESTOQUE_VISOES[visao]
    filtros = filtros or _filtros_estoque(request.args)
    termo = filtros["termo"]
    incluir_sem_saldo = filtros["incluir_sem_saldo"]
    limite = filtros["limite"]
    nivel_filtro = filtros["nivel"]
    somente_estoque_minimo = filtros["estoque_minimo"]
    somente_excedente = filtros["excedente"]
    somente_slow = filtros["slow_mover"]

    consumo = dados.get("consumo") or {}
    consumo_por_codigo = consumo.get("por_codigo") or {}
    janela_consumo_dias = int(consumo.get("janela_dias") or 90)
    reservas_por_codigo = dados.get("reservas") or {}
    ordens_compra_por_codigo = dados.get("ocs") or {}
    ajustes = planejamento_svc.obter_ajustes()

    # Familia inteira, antes da busca e do filtro de saldo: o prazo do ultimo
    # fornecedor sai das entregas da familia toda e nao pode mudar a cada busca.
    familia_itens = {}
    rows = []
    for linha in dados.get("linhas") or []:
        sem_controle = bool(linha.get("sem_controle_estoque"))
        if not sem_controle:
            familia_itens[planejamento_svc.chave_codigo(linha["codigo"])] = {
                "saldo_disponivel": float(linha.get("saldo_disponivel") or 0),
                "custo_medio": linha.get("custo_medio"),
                "unidade": linha.get("unidade"),
                "descricao": linha.get("descricao"),
            }
        haystack = _normalizar_busca(" ".join([linha["codigo"], linha.get("descricao") or "", str(linha.get("localizacoes") or "")]))
        if termo and termo not in haystack:
            continue
        if not sem_controle and not incluir_sem_saldo and linha["saldo_total"] <= 0 and linha["saldo_disponivel"] <= 0 and linha["saldo_reservado"] <= 0:
            continue
        rows.append(dict(linha))

    for row in rows:
        codigo_key = planejamento_svc.chave_codigo(row["codigo"])
        consumo_item = consumo_por_codigo.get(codigo_key) or {}
        # Sem arredondar o consumo de item em UN pra cima: 3 pecas em 30 dias
        # (0,1/dia) virava 1/dia e a cobertura ficava 10x menor que a real.
        consumo_diario = float(consumo_item.get("consumo_medio_diario") or 0)
        cobertura_dias, nivel, nivel_label = _nivel_cobertura(row["saldo_disponivel"], consumo_diario)
        if row["sem_controle_estoque"]:
            # Saldo sempre zero daria cobertura 0 e "critico" pra sempre.
            cobertura_dias, nivel, nivel_label = None, "sem_controle", "Não controla estoque"
        reservas = reservas_por_codigo.get(codigo_key, [])
        row["consumo_diario"] = consumo_diario
        # Expostos pra tela mostrar de onde veio a media: 1 saida grande no mes
        # e consumo continuo dao a mesma media, mas merecem leitura diferente.
        row["saida_total_periodo"] = float(consumo_item.get("saida_total_periodo") or 0)
        row["dias_com_saida"] = int(consumo_item.get("dias_com_saida") or 0)
        row["maior_saida"] = float(consumo_item.get("maior_saida") or 0)
        row["maior_saida_data"] = consumo_item.get("maior_saida_data") or None
        row["cobertura_dias"] = cobertura_dias
        row["nivel"] = nivel
        row["nivel_label"] = nivel_label
        row["ajuste"] = ajustes.get(codigo_key)
        row["reservas"] = [
            {
                "quantidade": float(reserva.get("qtde") or 0),
                "descricao": str(reserva.get("descricao") or "").strip(),
                "orcamento": str(reserva.get("numero_orcamento") or reserva.get("orcamento_descricao") or reserva.get("cod_orcamento") or "").strip(),
                "versao": str(reserva.get("versao_orcamento") or "").strip(),
                "cliente": str(reserva.get("cliente_orcamento") or reserva.get("cliente_os_orcamento") or reserva.get("cliente_os_descricao") or "").strip(),
                "os": str(reserva.get("os_descricao") or reserva.get("os_por_orcamento") or "").strip(),
                "cod_os": str(reserva.get("cod_os_descricao") or reserva.get("cod_os_por_orcamento") or "").strip(),
                "titulo_os": str(reserva.get("titulo_os_descricao") or "").strip(),
            }
            for reserva in reservas[:20]
        ]

    if visao == "em_processo":
        # Status = onde o material esta': no deposito 1 (nao deveria) ou ha
        # mais de 30 dias no terceiro. Calculado na leitura: os dias andam.
        hoje = agora_br().date()
        for row in rows:
            row.update(em_processo_svc.situacao(row, hoje))
            row["cobertura_dias"] = None

    # Planejamento (historico do GRV): quando ha, substitui a cobertura pela
    # media de 90 dias, que marcava item esporadico como critico. Sem
    # historico na foto, a tela segue no calculo de 90 dias e avisa.
    planejamento_ativo = False
    historicos = dados.get("historicos")
    if visao in VISOES_PLANEJAMENTO and familia_itens and historicos is not None:
        try:
            planejamento = _planejamento_da_foto(visao, versao, familia_itens, historicos, parametros, ajustes)
            planejamento_ativo = True
        except Exception:
            current_app.logger.warning("Nao foi possivel calcular o planejamento de estoque.", exc_info=True)
            planejamento = {}
        for row in rows:
            plano = planejamento.get(planejamento_svc.chave_codigo(row["codigo"]))
            if not plano:
                continue
            row["planejamento"] = plano
            row["consumo_diario"] = plano["consumo_diario"]
            row["cobertura_dias"] = plano["cobertura_dias"]
            row["nivel"] = plano["nivel"]
            row["nivel_label"] = plano["nivel_label"]

    for row in rows:
        codigo_key = planejamento_svc.chave_codigo(row["codigo"])
        # Todo item com consumo, nao so critico/atencao: a cobertura projetada
        # com OC precisa valer pra lista inteira.
        row["ordens_compra_abertas"] = ordens_compra_por_codigo.get(codigo_key, []) if visao in VISOES_PLANEJAMENTO and row["consumo_diario"] > 0 else []
        # Projetada = disponivel + pendente das OCs abertas. O nivel continua no
        # fisico: OC em aberto nao impede faltar material antes da entrega.
        pendente_oc = sum(float(oc.get("quantidade_pendente") or 0) for oc in row["ordens_compra_abertas"])
        row["quantidade_pendente_oc"] = pendente_oc
        row["cobertura_projetada_dias"] = (
            int(math.floor((float(row["saldo_disponivel"] or 0) + pendente_oc) / row["consumo_diario"]))
            # Item esporadico nao tem cobertura em dias; com OC tambem nao.
            if pendente_oc > 0 and row["consumo_diario"] > 0 and row["cobertura_dias"] is not None else None
        )

    if nivel_filtro:
        rows = [row for row in rows if str(row.get("nivel") or "") == nivel_filtro]
    if somente_estoque_minimo:
        rows = [row for row in rows if float(row.get("estoque_minimo") or 0) > 0]
    if somente_excedente:
        rows = [row for row in rows if float((row.get("planejamento") or {}).get("excedente") or 0) > 0]
    if somente_slow:
        rows = [row for row in rows if (row.get("planejamento") or {}).get("slow_mover")]

    prioridade_nivel = {"critico": 0, "atencao": 1, "esporadico": 2, "sem_consumo": 3, "sem_estoque": 4, "normal": 5, "novo": 6, "descontinuado": 7, "sem_controle": 8}
    rows.sort(key=lambda row: (
        0 if visao == "produto_acabado" and float(row.get("saldo_reservado") or 0) > 0 else 1,
        prioridade_nivel.get(str(row.get("nivel") or ""), 9),
        row.get("cobertura_dias") is None,
        row.get("cobertura_dias") or 999999,
        row["codigo"],
    ))
    # Contagens antes do corte do limite: senao "Itens" mostrava sempre o
    # proprio limite (300) e os demais KPIs ignoravam o que ficou de fora.
    resumo = {
        "itens": min(len(rows), limite) if limite else len(rows),
        "total_filtrado": len(rows),
        "criticos": sum(1 for row in rows if row.get("nivel") == "critico"),
        "criticos_sem_oc": sum(1 for row in rows if row.get("nivel") == "critico" and not row.get("ordens_compra_abertas")),
        "atencao": sum(1 for row in rows if row.get("nivel") == "atencao"),
        "sem_consumo": sum(1 for row in rows if row.get("nivel") == "sem_consumo"),
        "esporadicos": sum(1 for row in rows if row.get("nivel") == "esporadico"),
        "saldo_disponivel": sum(float(row.get("saldo_disponivel") or 0) for row in rows),
        "saldo_total": sum(float(row.get("saldo_total") or 0) for row in rows),
        "com_excedente": sum(1 for row in rows if float((row.get("planejamento") or {}).get("excedente") or 0) > 0),
        "excedente_valor": round(sum(float((row.get("planejamento") or {}).get("excedente_valor") or 0) for row in rows), 2),
        "slow": planejamento_svc.resumir_slow_mover([row["planejamento"] for row in rows if row.get("planejamento")]) if planejamento_ativo else None,
    }
    if limite:
        rows = rows[:limite]
    return {
        "visao": visao,
        "visao_label": visao_cfg["label"],
        "familia": visao_cfg["familia"],
        "visoes": ESTOQUE_VISOES,
        "resumo": resumo,
        "items": rows,
        "limit": limite,
        "janela_consumo_dias": janela_consumo_dias,
        "dias_critico": int(current_app.config.get("ESTOQUE_MATERIA_PRIMA_DIAS_CRITICOS", 7)),
        "dias_atencao": int(current_app.config.get("ESTOQUE_MATERIA_PRIMA_DIAS_ATENCAO", 15)),
        "planejamento_ativo": planejamento_ativo,
        # Aviso na tela quando a visao tem planejamento mas o historico nao veio.
        "planejamento_indisponivel": visao in VISOES_PLANEJAMENTO and bool(familia_itens) and not planejamento_ativo,
        "parametros_planejamento": parametros,
        "pode_editar_parametros": is_admin_session(),
        "foto_parcial": dados.get("parcial") or [],
    }


@logistica_inventario_bp.route("/api/logistica/estoque-materia-prima", methods=["GET"])
@logistica_inventario_bp.route("/api/logistica/estoque", methods=["GET"])
@permission_required_any(PERMISSION, PERMISSION_ESTOQUE)
def estoque_materia_prima_api():
    visao = str(request.args.get("visao") or "materia_prima").strip()
    if visao not in ESTOQUE_VISOES:
        visao = "materia_prima"
    parametros = planejamento_svc.obter_parametros()
    dados, foto = foto_svc.ler(visao)
    # Janela mudou: o historico da foto (retiradas, OCs) foi pedido com a
    # antiga. A tela segue com ele e pede outra foto.
    if dados and dados.get("historicos_janela_pedida") not in (None, int(parametros["janela_meses"])):
        foto["desatualizado"] = True
    return jsonify({**_montar_estoque(visao, dados or {}, parametros, foto["versao"]), "foto": foto})


@logistica_inventario_bp.route("/api/logistica/estoque/atualizar", methods=["POST"])
@permission_required_any(PERMISSION, PERMISSION_ESTOQUE)
def estoque_atualizar_foto():
    payload = request.get_json(silent=True) or {}
    visao = str(payload.get("visao") or "").strip()
    if visao not in ESTOQUE_VISOES:
        return jsonify({"error": "Visão inválida."}), 400
    usuario = session.get("username") or ""
    if not foto_svc.iniciar(visao, usuario):
        return jsonify({"ja_em_andamento": True, "foto": foto_svc.ler(visao)[1]})
    try:
        anterior, _ = foto_svc.ler(visao)
        dados = _coletar_visao(visao, anterior, int(planejamento_svc.obter_parametros()["janela_meses"]))
        foto_svc.concluir(visao, dados, usuario)
        foto_svc.registrar_valor(visao, dados)
    except Exception as exc:  # noqa: BLE001 - GRV fora nao pode deixar a foto travada "atualizando"
        current_app.logger.warning("Nao foi possivel atualizar a foto do estoque (%s).", visao, exc_info=True)
        foto_svc.falhar(visao, str(exc))
        return jsonify({
            "error": "Não deu para atualizar o estoque do GRV agora. Tente de novo em instantes.",
            "foto": foto_svc.ler(visao)[1],
        }), 400
    return jsonify({"sucesso": True, "parcial": dados["parcial"], "foto": foto_svc.ler(visao)[1]})


def _n(valor, casas: int = 2) -> str:
    """Número no formato brasileiro, sem casas quando é inteiro."""
    v = float(valor or 0)
    casas = 0 if abs(v - round(v)) < 1e-9 else casas
    return f"{v:,.{casas}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _filtros_painel(args) -> tuple[list[str], set[str]]:
    """Visoes e curvas escolhidas no painel. Nada escolhido = tudo."""
    visoes = [v for v in str(args.get("visoes") or "").split(",") if v in VISOES_PAINEL] or list(VISOES_PAINEL)
    curvas = {c for c in str(args.get("curvas") or "").upper().split(",") if c in {"A", "B", "C"}}
    return visoes, curvas


def _situacao_painel(row: dict, plano: dict) -> str | None:
    """Fatia da 'Saude do estoque'. None = fica de fora (item novo, ainda sem
    classificacao, ou sem saldo e sem giro)."""
    if plano["tipo_demanda"] == "novo":
        return None
    sem_saldo = float(row.get("saldo_disponivel") or 0) <= 0
    # Descontinuado sem saldo nao tem mais o que analisar; com saldo, e' excesso.
    if sem_saldo and (plano["tipo_demanda"] == "sem_giro" or plano.get("nao_comprar")):
        return None
    if plano["nivel"] == "critico":
        return "ruptura"
    if plano["nivel"] == "atencao":
        return "comprar"
    if float(plano.get("excedente") or 0) > 0:
        return "excesso"
    return "saudavel"


def _base_painel(visoes: list[str], curvas: set[str], parametros: dict, meses: list[str]) -> dict:
    """Linhas de todas as visoes escolhidas, das fotos, com as contas. Produto
    acabado entra so' no valor: e' fabricado, nao tem minimo, lote nem
    consumo de compra. Com filtro de curva ele sai (nao tem curva)."""
    mes_atual = agora_br().date().strftime("%Y-%m")
    tudo = _filtros_estoque({"incluir_sem_saldo": "1"}, None)
    base = {
        "fotos": {}, "valor_por_visao": {}, "consumo_anual_por_visao": {},
        "consumo_mes": {m: 0.0 for m in meses + [mes_atual]}, "planos": [],
    }
    for visao in visoes:
        cfg = ESTOQUE_VISOES[visao]
        dados, foto = foto_svc.ler(visao)
        base["fotos"][visao] = {**foto, "label": cfg["label"]}
        if not dados or (curvas and visao not in VISOES_PLANEJAMENTO):
            continue
        resposta = _montar_estoque(visao, dados, parametros, foto["versao"], tudo)
        historicos = dados.get("historicos") or {}
        valor = 0.0
        consumo_anual = 0.0
        for row in resposta["items"]:
            plano = row.get("planejamento")
            # Ativo da empresa cadastrado como produto: nao e' estoque (a
            # planilha de outubro tambem tirava do total). Desconsiderado da
            # contabilidade tambem sai do valor, mas segue no planejamento.
            ajuste_item = row.get("ajuste") or {}
            if ajuste_item.get("fora_analise"):
                continue
            if curvas and (not plano or plano.get("classe_abc") not in curvas):
                continue
            custo = float((plano or {}).get("custo_unitario") or row.get("custo_medio") or 0)
            # Valor pelo custo fiscal, como a contabilidade (dez/2026). O
            # consumo abaixo segue no custo do planejamento.
            custo_valor = custo if row.get("custo_fiscal") is None else float(row["custo_fiscal"] or 0)
            if not ajuste_item.get("desconsiderar_contabilidade"):
                valor += max(0.0, float(row.get("saldo_total") or 0)) * custo_valor
            if not plano or visao not in VISOES_PLANEJAMENTO:
                continue
            base["planos"].append({"visao": visao, "rotulo": cfg["label"], "row": row, "plano": plano, "custo": custo})
            # Consumo real (sem o crescimento previsto): giro e cobertura de hoje.
            if plano.get("meses_analisados"):
                consumo_anual += float(plano.get("consumo_janela") or 0) / plano["meses_analisados"] * 12 * custo
            serie = (historicos.get(planejamento_svc.chave_codigo(row["codigo"])) or {}).get("serie_mensal") or []
            for ponto in serie:
                if ponto.get("mes") in base["consumo_mes"]:
                    base["consumo_mes"][ponto["mes"]] += float(ponto.get("saida") or 0) * custo
        base["valor_por_visao"][visao] = valor
        if visao in VISOES_PLANEJAMENTO:
            base["consumo_anual_por_visao"][visao] = consumo_anual
    return base


def _comprar(item: dict) -> float:
    """Politica minimo/maximo: o que leva o saldo (com o que ja' esta' em OC)
    de volta ao maximo."""
    row, plano = item["row"], item["plano"]
    posicao = float(row.get("saldo_disponivel") or 0) + float(row.get("quantidade_pendente_oc") or 0)
    return planejamento_svc.quantidade_compra(plano, posicao)


def _motivo_painel(grupo: str, item: dict, parametros: dict) -> str:
    """Por que o item caiu naquele grupo, em uma frase."""
    row, plano = item["row"], item["plano"]
    un = row.get("unidade") or ""
    saldo = f"{_n(row.get('saldo_disponivel'))} {un}"
    minimo = _n(plano.get("estoque_minimo_sugerido"))
    maximo = _n(plano.get("estoque_maximo"))
    pendente = float(row.get("quantidade_pendente_oc") or 0)
    oc = f" Já há {_n(pendente)} {un} em OC aberta." if pendente > 0 else ""
    if grupo == "ruptura":
        return f"O saldo de {saldo} dura {plano.get('cobertura_dias')} dias e a reposição leva {_n(plano.get('lead_time_dias'), 0)} dias.{oc}"
    if grupo == "comprar":
        comprar = _comprar(item)
        sugestao = f" Comprar {_n(comprar)} {un}, sem passar do máximo de {maximo}." if comprar > 0 else " A OC aberta já cobre até o máximo."
        return f"Saldo de {saldo} abaixo do mínimo de {minimo}.{sugestao}{oc if comprar > 0 else ''}"
    if grupo == "excesso":
        if plano.get("nao_comprar"):
            return f"Não comprar mais: o saldo inteiro ({saldo}) sobra para consumir ou vender."
        if plano["tipo_demanda"] == "sem_giro":
            return f"Sem saída em {plano['janela_meses']} meses: o saldo inteiro ({saldo}) sobra."
        lote = _n(plano.get("lote_economico_sugerido"))
        return f"Saldo de {saldo} acima do máximo de {maximo} (mínimo {minimo} + lote {lote}): sobram {_n(plano.get('excedente'))} {un}."
    if grupo == "slow":
        if plano.get("nao_comprar"):
            return f"Não comprar mais: o saldo de {saldo} não será reposto."
        if plano.get("parado"):
            return f"Parado: sem saída em {plano['janela_meses']} meses."
        return f"O saldo de {saldo} dura {_n(plano.get('cobertura_meses'), 1)} meses no consumo médio (slow mover acima de {_n(parametros.get('slow_mover_meses'), 1)})."
    # saudavel
    if plano["tipo_demanda"] in ("intermitente", "esporadico"):
        return f"Demanda esporádica: o saldo de {saldo} está dentro do máximo de {maximo} e cobre {_n(plano.get('cobre_retirada_pct') or 0, 0)}% de uma retirada típica."
    return f"Saldo de {saldo} entre o mínimo de {minimo} e o máximo de {maximo}."


@logistica_inventario_bp.route("/api/logistica/estoque/painel", methods=["GET"])
@permission_required_any(PERMISSION, PERMISSION_ESTOQUE)
def estoque_painel():
    """Painel inicial do Estoque (pedido da logistica em 17/11/2026), das fotos
    de todas as visoes, filtravel por visao e curva."""
    parametros = planejamento_svc.obter_parametros()
    hoje = agora_br().date()
    meses = planejamento_svc._meses_fechados(hoje, 12)
    mes_atual = hoje.strftime("%Y-%m")
    visoes, curvas = _filtros_painel(request.args)
    base = _base_painel(visoes, curvas, parametros, meses)
    valor_por_visao = base["valor_por_visao"]
    consumo_anual_por_visao = base["consumo_anual_por_visao"]
    planos = base["planos"]

    valor_total = sum(valor_por_visao.values())
    valor_comprado = sum(v for k, v in valor_por_visao.items() if k in VISOES_PLANEJAMENTO)
    consumo_anual = sum(consumo_anual_por_visao.values())

    # Valor em estoque mes a mes: o ultimo dia gravado de cada visao no mes
    # (gravado desde 17/11/2026), por visao - com filtro de curva nao da'
    # pra separar o passado. O mes corrente e' o de agora.
    serie_valor = [None] * len(meses)
    variacao_pct = None
    if not curvas:
        historico_valor = foto_svc.valores_por_mes(visoes, meses)
        serie_valor = [round(sum(historico_valor[m].values()), 2) if historico_valor.get(m) else None for m in meses]
        anterior = historico_valor.get(meses[-1]) or {}
        if anterior and sum(anterior.values()) > 0:
            # So' as visoes que existem nos dois meses, senao uma visao sem
            # registro no mes passado pareceria crescimento.
            agora_comparavel = sum(valor_por_visao.get(v, 0.0) for v in anterior)
            variacao_pct = round((agora_comparavel / sum(anterior.values()) - 1) * 100, 1)
    serie_valor.append(round(valor_total, 2) if valor_por_visao else None)

    # CMV = EI + C + DV - DC - EF (estoque_cmv_service). EF e' o valor em
    # estoque do mes (o do mes corrente e' o de agora); EI, o do mes anterior.
    serie_cmv = [None] * (len(meses) + 1)
    visoes_cmv = [v for v in visoes if v in VISOES_CMV]
    if not curvas and visoes_cmv:
        abertura = planejamento_svc._meses_fechados(hoje, len(meses) + 1)[0]
        estoque_fim = foto_svc.valores_por_mes(visoes_cmv, [abertura] + meses)
        estoque_fim[mes_atual] = {v: valor_por_visao[v] for v in visoes_cmv if v in valor_por_visao}
        movimentos = cmv_svc.movimentos_por_mes(visoes_cmv, meses + [mes_atual])
        serie_cmv = cmv_svc.calcular([abertura] + meses + [mes_atual], estoque_fim, movimentos, visoes_cmv)

    # Consumo do mes: espelho do kardex (com OS, avulsa e NF). Antes da 1a
    # carga (ou bridge sem a consulta), a soma antiga, das fotos.
    consumo_partes = consumo_svc.por_mes(
        meses + [mes_atual],
        (set(visoes) & VISOES_PLANEJAMENTO) | ({consumo_svc.OUTRAS} if set(visoes) == set(VISOES_PAINEL) else set()),
        {planejamento_svc.chave_codigo(i["row"]["codigo"]) for i in planos} if curvas else None,
        {planejamento_svc.chave_codigo(c) for c, a in planejamento_svc.obter_ajustes().items() if a.get("fora_analise")},
        planejamento_svc.chave_codigo,
    )

    saude = {"saudavel": 0, "comprar": 0, "ruptura": 0, "excesso": 0}
    for item in planos:
        grupo = _situacao_painel(item["row"], item["plano"])
        if grupo:
            saude[grupo] += 1

    # Curva ABC pelo valor consumido no ano (a da tabela e' pelo giro).
    por_valor = []
    for item in planos:
        plano, custo = item["plano"], item["custo"]
        if plano.get("tipo_demanda") != "novo" and plano.get("meses_analisados") and custo > 0:
            anual = float(plano.get("consumo_janela") or 0) / plano["meses_analisados"] * 12 * custo
            if anual > 0:
                por_valor.append((anual, item))
    por_valor.sort(key=lambda x: -x[0])
    total_valor = sum(v for v, _ in por_valor) or 1.0
    acumulado = 0.0
    pareto = []
    classes = {"A": 0, "B": 0, "C": 0}
    for anual, item in por_valor:
        antes = acumulado / total_valor * 100
        acumulado += anual
        classes["A" if antes < 80 else ("B" if antes < 95 else "C")] += 1
        if len(pareto) < 20:
            row = item["row"]
            pareto.append({
                "codigo": row["codigo"], "descricao": row.get("descricao") or "", "visao": item["visao"],
                "valor": round(anual, 2), "acumulado_pct": round(acumulado / total_valor * 100, 1),
            })

    cobertura_por_visao = [
        {
            "visao": visao,
            "label": ESTOQUE_VISOES[visao]["label"],
            "dias": round(valor_por_visao[visao] / (consumo_anual_por_visao[visao] / 365), 0) if consumo_anual_por_visao.get(visao) else None,
            "valor": round(valor_por_visao[visao], 2),
        }
        for visao in visoes if visao in consumo_anual_por_visao
    ]

    prioridade = {"critico": 0, "atencao": 1}
    em_acao = [i for i in planos if i["plano"]["nivel"] in prioridade]
    acoes = []
    for item in sorted(em_acao, key=lambda i: (
        prioridade[i["plano"]["nivel"]],
        i["plano"].get("cobertura_dias") if i["plano"].get("cobertura_dias") is not None else 999999,
    ))[:20]:
        row, plano, custo = item["row"], item["plano"], item["custo"]
        comprar = _comprar(item)
        acoes.append({
            "codigo": row["codigo"], "descricao": row.get("descricao") or "", "visao": item["visao"], "visao_label": item["rotulo"],
            "unidade": row.get("unidade") or "", "curva": plano.get("classe_abc"), "saldo": row.get("saldo_disponivel"),
            "consumo_mensal": plano.get("consumo_mensal"), "lead_time_dias": plano.get("lead_time_dias"),
            "estoque_seguranca": plano.get("estoque_seguranca"), "minimo": plano.get("estoque_minimo_sugerido"),
            "maximo": plano.get("estoque_maximo"), "cobertura_dias": plano.get("cobertura_dias"),
            "pendente_oc": float(row.get("quantidade_pendente_oc") or 0), "comprar": round(comprar, 3),
            "comprar_valor": round(comprar * custo, 2) if custo else None, "nivel": plano["nivel"],
        })

    slow = planejamento_svc.resumir_slow_mover([i["plano"] for i in planos])
    return jsonify({
        "fotos": base["fotos"],
        "visoes_disponiveis": {v: ESTOQUE_VISOES[v]["label"] for v in VISOES_PAINEL},
        "filtro": {"visoes": visoes, "curvas": sorted(curvas)},
        "parametros": parametros,
        "kpis": {
            "valor_estoque": round(valor_total, 2),
            "valor_variacao_pct": variacao_pct,
            "necessario_medio_valor": slow["necessario_medio_valor"],
            "necessario_medio_valor_base": slow["necessario_medio_valor_base"],
            "giro_anual": round(consumo_anual / valor_comprado, 1) if valor_comprado else None,
            "cobertura_dias": round(valor_comprado / (consumo_anual / 365)) if consumo_anual else None,
            "para_comprar": saude["comprar"] + saude["ruptura"],
            "criticos": saude["ruptura"],
            "criticos_sem_oc": sum(1 for i in planos if i["plano"]["nivel"] == "critico" and not i["row"].get("ordens_compra_abertas")),
            "slow_mover_valor": slow["slow_mover_valor"],
            "slow_mover_itens": slow["slow_mover_itens"],
            "parado_valor": slow["parado_valor"],
            "excedente_valor": slow["excedente_valor"],
        },
        "meses": meses + [mes_atual],
        "serie_valor": serie_valor,
        "serie_consumo": [p["total"] for p in consumo_partes] if consumo_partes is not None
        else [round(base["consumo_mes"][m], 2) for m in meses + [mes_atual]],
        "consumo_partes": consumo_partes,
        "consumo": consumo_svc.status(),
        "serie_cmv": serie_cmv,
        "cmv": {**cmv_svc.status(), "visoes": {v: ESTOQUE_VISOES[v]["label"] for v in visoes_cmv}},
        "saude": saude,
        "pareto": pareto,
        "pareto_classes": classes,
        "pareto_total_itens": len(por_valor),
        "cobertura_por_visao": cobertura_por_visao,
        "acoes": acoes,
        "acoes_total": len(em_acao),
    })


@logistica_inventario_bp.route("/api/logistica/estoque/cmv/atualizar", methods=["POST"])
@permission_required_any(PERMISSION, PERMISSION_ESTOQUE)
def estoque_cmv_atualizar():
    """Compras e devolucoes do GRV para o CMV do painel. A tela pede quando
    o espelho passa de IDADE_MAXIMA_H, como as fotos."""
    try:
        res = cmv_svc.atualizar(session.get("username") or "", visao_da_familia)
    except ValueError as exc:
        return jsonify({"error": str(exc), "cmv": cmv_svc.status()}), 400
    return jsonify({**res, "cmv": cmv_svc.status()})


@logistica_inventario_bp.route("/api/logistica/estoque/consumo/atualizar", methods=["POST"])
@permission_required_any(PERMISSION, PERMISSION_ESTOQUE)
def estoque_consumo_atualizar():
    try:
        res = consumo_svc.atualizar(session.get("username") or "", visao_da_familia, VISOES_PLANEJAMENTO)
    except ValueError as exc:
        return jsonify({"error": str(exc), "consumo": consumo_svc.status()}), 400
    return jsonify({**res, "consumo": consumo_svc.status()})


@logistica_inventario_bp.route("/api/logistica/estoque/valor-mensal", methods=["GET"])
@permission_required(PERMISSION_ESTOQUE_VALOR)
def estoque_valor_mensal():
    try:
        valores = foto_svc.valores_do_mes(request.args.get("mes"), list(VISOES_PAINEL))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"visoes": [{"visao": v, "label": ESTOQUE_VISOES[v]["label"], **valores[v]} for v in VISOES_PAINEL]})


@logistica_inventario_bp.route("/api/logistica/estoque/valor-mensal", methods=["PUT"])
@permission_required(PERMISSION_ESTOQUE_VALOR)
def estoque_valor_mensal_salvar():
    p = request.get_json(silent=True) or {}
    try:
        foto_svc.informar_valores(p.get("mes"), p.get("valores"), list(VISOES_PAINEL), session.get("username") or "")
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"sucesso": True})


# Grupos que o painel abre em lista ao clicar: as fatias da saude, "itens para
# comprar" (ruptura + comprar) e "capital parado" (slow mover).
GRUPOS_PAINEL = {
    "saudavel": "Saudável", "comprar": "Comprar agora", "ruptura": "Ruptura iminente", "excesso": "Excesso",
    "para_comprar": "Itens para comprar", "slow": "Capital parado (slow mover)",
}


@logistica_inventario_bp.route("/api/logistica/estoque/painel/itens", methods=["GET"])
@permission_required_any(PERMISSION, PERMISSION_ESTOQUE)
def estoque_painel_itens():
    """Os itens de um grupo do painel, com o motivo de cada um."""
    grupo = str(request.args.get("grupo") or "").strip()
    if grupo not in GRUPOS_PAINEL:
        return jsonify({"error": "Grupo inválido."}), 400
    parametros = planejamento_svc.obter_parametros()
    visoes, curvas = _filtros_painel(request.args)
    base = _base_painel(visoes, curvas, parametros, planejamento_svc._meses_fechados(agora_br().date(), 12))
    itens = []
    for item in base["planos"]:
        row, plano = item["row"], item["plano"]
        situacao = _situacao_painel(row, plano)
        if grupo == "slow":
            dentro, motivo_grupo = bool(plano.get("slow_mover")), "slow"
        elif grupo == "para_comprar":
            dentro, motivo_grupo = situacao in ("ruptura", "comprar"), situacao
        else:
            dentro, motivo_grupo = situacao == grupo, grupo
        if not dentro:
            continue
        custo = item["custo"]
        valor = plano.get("excedente_valor") if motivo_grupo == "excesso" else (
            round(_comprar(item) * custo, 2) if motivo_grupo in ("ruptura", "comprar") and custo else plano.get("valor_saldo")
        )
        itens.append({
            "codigo": row["codigo"], "descricao": row.get("descricao") or "", "visao": item["visao"], "visao_label": item["rotulo"],
            "unidade": row.get("unidade") or "", "curva": plano.get("classe_abc"), "saldo": row.get("saldo_disponivel"),
            "minimo": plano.get("estoque_minimo_sugerido"), "maximo": plano.get("estoque_maximo"),
            "valor": valor, "situacao": motivo_grupo, "motivo": _motivo_painel(motivo_grupo, item, parametros),
            "cobertura_dias": plano.get("cobertura_dias"),
        })
    if grupo in ("ruptura", "comprar", "para_comprar"):
        ordem = {"ruptura": 0, "comprar": 1}
        itens.sort(key=lambda i: (ordem.get(i["situacao"], 9), i["cobertura_dias"] if i["cobertura_dias"] is not None else 999999))
    elif grupo == "saudavel":
        itens.sort(key=lambda i: i["codigo"])
    else:
        itens.sort(key=lambda i: -(i["valor"] or 0))
    rotulo_valor = {"excesso": "Excedente", "ruptura": "Para comprar", "comprar": "Para comprar", "para_comprar": "Para comprar"}.get(grupo, "Valor do saldo")
    return jsonify({
        "grupo": grupo, "titulo": GRUPOS_PAINEL[grupo], "rotulo_valor": rotulo_valor,
        "itens": itens, "total_valor": round(sum(float(i["valor"] or 0) for i in itens), 2),
    })


@logistica_inventario_bp.route("/api/logistica/estoque/ajuste-item", methods=["PUT"])
@permission_required_any(PERMISSION, PERMISSION_ESTOQUE)
def estoque_ajuste_item_salvar():
    # Mesma regra dos parametros gerais: muda a sugestao de compra de todo mundo.
    if not is_admin_session():
        return jsonify({"error": "Apenas administradores podem ajustar o planejamento do item."}), 403
    payload = request.get_json(silent=True) or {}
    try:
        ajuste = planejamento_svc.salvar_ajuste(payload.get("codigo"), payload, session.get("username") or "")
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"sucesso": True, "ajuste": ajuste})


@logistica_inventario_bp.route("/api/logistica/estoque/ajuste-itens", methods=["PUT"])
@permission_required_any(PERMISSION, PERMISSION_ESTOQUE)
def estoque_ajuste_itens_salvar():
    if not is_admin_session():
        return jsonify({"error": "Apenas administradores podem ajustar o planejamento do item."}), 403
    payload = request.get_json(silent=True) or {}
    codigos = payload.pop("codigos", None)
    try:
        total = planejamento_svc.salvar_ajuste_em_massa(codigos, payload, session.get("username") or "")
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"sucesso": True, "total": total})


@logistica_inventario_bp.route("/api/logistica/estoque/fornecimentos", methods=["GET"])
@permission_required_any(PERMISSION, PERMISSION_ESTOQUE)
def estoque_fornecimentos():
    codigo = str(request.args.get("codigo") or "").strip()
    if not codigo:
        return jsonify({"error": "Informe o código do item."}), 400
    try:
        linhas = buscar_fornecimentos_grv(codigo)
    except Exception as exc:
        # GRV fora do ar nao derruba a tela: a aba avisa e fica vazia. O motivo
        # separa "VM sem o endpoint novo" (404 do proprio bridge) de tunel ou
        # bridge fora do ar - a mensagem generica escondia isso (29/09/2026).
        current_app.logger.warning("Nao foi possivel consultar fornecimentos de %s.", codigo, exc_info=True)
        resp = getattr(exc, "response", None)
        corpo = (resp.text or "")[:2000] if resp is not None else ""
        if resp is not None and resp.status_code == 404 and "ERR_NGROK" not in corpo:
            motivo = "bridge_desatualizado"
        elif isinstance(exc, (requests.ConnectionError, requests.Timeout)) or "ERR_NGROK" in corpo:
            motivo = "bridge_fora"
        else:
            motivo = "erro"
        return jsonify({"disponivel": False, "motivo": motivo, "fornecedores": [], "fornecimentos": []})
    meses = int(planejamento_svc.obter_parametros()["janela_meses"])
    return jsonify({"disponivel": True, **planejamento_svc.resumir_fornecimentos(linhas, meses=meses)})


def _fornecimentos_para_exportar(codigos: list[str], meses: int) -> dict[str, dict | None]:
    """Fornecimentos de cada item para o Excel. Uma consulta so' na bridge
    nova; na antiga, item a item (~1,5 s cada, 4 por vez) ate'
    ESTOQUE_EXPORTAR_ITEM_A_ITEM_MAX itens. Item sem resposta volta None e a
    planilha avisa - nao derruba o arquivo."""
    try:
        lote = buscar_fornecimentos_lote_grv(codigos, meses=meses)
        return {
            codigo: planejamento_svc.resumir_fornecimentos(lote.get(planejamento_svc.chave_codigo(codigo)) or [], meses=meses)
            for codigo in codigos
        }
    except Exception:
        current_app.logger.warning("Fornecimentos em lote indisponiveis; tentando item a item.", exc_info=True)
    if len(codigos) > ESTOQUE_EXPORTAR_ITEM_A_ITEM_MAX:
        return {codigo: None for codigo in codigos}
    app = current_app._get_current_object()

    def consultar(codigo: str) -> dict | None:
        with app.app_context():
            try:
                return planejamento_svc.resumir_fornecimentos(buscar_fornecimentos_grv(codigo), meses=meses)
            except Exception:
                app.logger.warning("Nao foi possivel consultar fornecimentos de %s para exportar.", codigo, exc_info=True)
                return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        return dict(zip(codigos, pool.map(consultar, codigos)))


def _historicos_das_fotos() -> dict:
    """Historico de todas as visoes com planejamento, das fotos (sem ir no GRV)."""
    historicos = {}
    for visao in VISOES_PLANEJAMENTO:
        dados, _ = foto_svc.ler(visao)
        historicos.update((dados or {}).get("historicos") or {})
    return historicos


@logistica_inventario_bp.route("/api/logistica/estoque/exportar", methods=["POST"])
@permission_required_any(PERMISSION, PERMISSION_ESTOQUE)
def estoque_exportar_excel():
    # Duas formas: os itens marcados na tela (como a tela os mostrou, de
    # qualquer visao) ou "tudo" - a visao inteira com os filtros da tela,
    # montada da foto, sem o limite de linhas da lista.
    payload = request.get_json(silent=True) or {}
    parametros = planejamento_svc.obter_parametros()
    meses = int(parametros["janela_meses"])
    if payload.get("tudo"):
        visao = str(payload.get("visao") or "").strip()
        if visao not in ESTOQUE_VISOES:
            return jsonify({"error": "Visão inválida."}), 400
        dados, foto = foto_svc.ler(visao)
        if not dados:
            return jsonify({"error": "O estoque desta visão ainda não foi buscado no GRV. Aguarde a atualização e tente de novo."}), 400
        resposta = _montar_estoque(visao, dados, parametros, foto["versao"], _filtros_estoque(payload.get("filtros") or {}, None))
        itens = [{**item, "visao": resposta["visao_label"]} for item in resposta["items"]]
    else:
        itens = [i for i in payload.get("itens") or [] if isinstance(i, dict) and str(i.get("codigo") or "").strip()]
    if not itens:
        return jsonify({"error": "Nenhum item para exportar."}), 400
    try:
        janela_dias = int(payload.get("janela_dias") or 90)
    except (TypeError, ValueError):
        janela_dias = 90
    codigos = [str(i["codigo"]).strip() for i in itens]
    # Consumo mes a mes: da foto; so' o que faltar (item de outra visao sem
    # foto) vai no GRV.
    series = _historicos_das_fotos()
    faltando = [c for c in codigos if planejamento_svc.chave_codigo(c) not in series]
    if faltando:
        try:
            series.update(buscar_planejamento_grv(codigos=faltando, meses=meses))
        except Exception:
            current_app.logger.warning("Nao foi possivel consultar o consumo mensal para exportar.", exc_info=True)
            if not series:
                series = None
    stream = gerar_excel_analise(
        itens, series, _fornecimentos_para_exportar(codigos, meses), janela_dias=janela_dias, hoje=agora_br().date(), meses=meses,
    )
    return send_file(
        stream,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=f"analise_estoque_{agora_br().strftime('%Y%m%d_%H%M%S')}.xlsx",
    )


@logistica_inventario_bp.route("/api/logistica/estoque/planejamento/parametros", methods=["GET"])
@permission_required_any(PERMISSION, PERMISSION_ESTOQUE)
def estoque_planejamento_parametros():
    return jsonify({
        "parametros": planejamento_svc.obter_parametros(),
        "ajustes": sorted(planejamento_svc.obter_ajustes().values(), key=lambda a: a["codigo"]),
        "pode_editar": is_admin_session(),
    })


@logistica_inventario_bp.route("/api/logistica/estoque/planejamento/parametros", methods=["PUT"])
@permission_required_any(PERMISSION, PERMISSION_ESTOQUE)
def estoque_planejamento_parametros_salvar():
    # Custo do pedido e niveis de servico mudam a sugestao de compra de todo
    # mundo: so' Admin mexe (pedido da logistica em 28/09/2026).
    if not is_admin_session():
        return jsonify({"error": "Apenas administradores podem alterar os parâmetros do planejamento."}), 403
    try:
        parametros = planejamento_svc.salvar_parametros(request.get_json(silent=True) or {}, session.get("username") or "")
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"sucesso": True, "parametros": parametros})


@logistica_inventario_bp.route("/logistica/inventario-inicial")
@permission_required(PERMISSION)
def inventario_inicial_legacy_redirect():
    return inventario_novo_page()


@logistica_inventario_bp.route("/api/logistica/inventario-inicial/unidades", methods=["GET"])
@permission_required(PERMISSION)
def listar_unidades_padrao():
    return jsonify({"unidades": UNIDADES_PADRAO})


@logistica_inventario_bp.route("/api/logistica/inventario-inicial/produto", methods=["GET"])
@permission_required(PERMISSION)
def consultar_cadastro_produto():
    """Unidade e controle de lote do GRV pro codigo que esta sendo contado.
    So cadastro - o saldo nunca sai daqui (conferencia cega)."""
    codigo = (request.args.get("codigo") or "").strip().upper()
    if not codigo:
        return jsonify({"error": "Informe o codigo."}), 400
    try:
        cadastro = cadastro_para(codigo, buscar_estoque_grv())
    except Exception as exc:  # noqa: BLE001
        current_app.logger.warning("Falha ao consultar cadastro no GRV (código=%s): %s", codigo, exc)
        return jsonify({"disponivel": False, "encontrado": False})
    if not cadastro:
        return jsonify({"disponivel": True, "encontrado": False})
    return jsonify({"disponivel": True, "encontrado": True, **cadastro})


@logistica_inventario_bp.route("/api/logistica/inventario-inicial/depositos", methods=["GET"])
@permission_required(PERMISSION_TRANSF_DEPOSITO)
def consultar_depositos_produto():
    """Depositos fora do 1 com saldo do codigo, pra contagem marcada como
    transferencia de deposito. So' codigo e nome: a contagem e' cega."""
    codigo = (request.args.get("codigo") or "").strip().upper()
    if not codigo:
        return jsonify({"error": "Informe o codigo."}), 400
    try:
        depositos = ajuste_svc.depositos_fora_do_principal(codigo)
    except Exception as exc:  # noqa: BLE001
        current_app.logger.warning("Falha ao consultar depositos no GRV (código=%s): %s", codigo, exc)
        return jsonify({"disponivel": False, "depositos": []})
    return jsonify({"disponivel": True, "depositos": [{"codigo": d["codigo"], "nome": d["nome"]} for d in depositos]})


@logistica_inventario_bp.route("/api/logistica/inventario-inicial/contagem-recente", methods=["GET"])
@permission_required(PERMISSION)
def consultar_contagem_recente():
    """Se o codigo ja foi contado nos ultimos dias, a tela pede confirmacao
    antes de recontar. Sem a quantidade: a contagem e' cega."""
    codigo = (request.args.get("codigo") or "").strip().upper()
    if not codigo:
        return jsonify({"error": "Informe o codigo."}), 400
    row = ciclico_svc.contagens_recentes([codigo]).get(codigo)
    resposta = {"recente": bool(row), "dias": ciclico_svc.DIAS_CONTAGEM_RECENTE}
    if row:
        resposta.update({
            "criado_em": row.criado_em.strftime("%d/%m/%Y %H:%M") if row.criado_em else None,
            "criado_por": row.criado_por,
            "local_codigo": row.local_codigo or "",
            "tipo": "Cíclico" if row.id in _ids_do_ciclico([row]) else "Avulso",
        })
    return jsonify(resposta)


@logistica_inventario_bp.route("/api/logistica/inventario-inicial", methods=["GET"])
@permission_required_any(PERMISSION, PERMISSION_VALIDACAO, PERMISSION_FINANCE, PERMISSION_FISCAL, PERMISSOES_CICLICO[1])
def listar_inventario_inicial():
    limite = request.args.get("limit", type=int) or 100
    limite = max(1, min(limite, 500))
    local = (request.args.get("local") or "").strip().lower()
    codigo = (request.args.get("codigo") or "").strip().lower()

    query = _build_query(local=local, codigo=codigo)

    rows = query.order_by(LogisticaInventarioInicial.criado_em.desc()).limit(limite).all()

    # A comparacao com o GRV so e incluida quando explicitamente pedida
    # (tela de consulta) - a tela de contagem nunca passa esse parametro,
    # entao nunca recebe o saldo esperado antes de fechar a contagem.
    # O valor usado e' o snapshot gravado no momento de cada contagem (ver
    # criar_inventario_inicial), nao uma consulta em tempo real - o
    # "forcar_grv"/cache do buscar_estoque_grv() nao se aplica mais aqui.
    # A comparacao exige permissao de analise (nao vaza pro conferente).
    # A lista de realizados fica na Gestao do ciclico, que tambem ve o GRV.
    incluir_grv = request.args.get("comparar_grv") == "1" and (
        _pode_analisar() or has_permission(PERMISSOES_CICLICO[1])
    )

    do_ciclico = _ids_do_ciclico(rows)
    registros = []
    for row in rows:
        dados = _fmt_registro(row, incluir_grv)
        dados["tipo"] = "Cíclico" if row.id in do_ciclico else "Avulso"
        registros.append(dados)
    resposta = {"registros": registros}
    if incluir_grv:
        # Quantas contagens retornadas nao conseguiram capturar o saldo do
        # GRV no momento em que foram feitas (API fora do ar naquela hora,
        # ou codigo nao encontrado no GRV) - a coluna "Qtd GRV" fica vazia
        # pra essas, sem tentar reconsultar agora.
        resposta["sem_grv_no_momento"] = sum(1 for row in rows if row.qtde_grv_no_momento is None)
    return jsonify(resposta)


@logistica_inventario_bp.route("/api/logistica/inventario-inicial/exportar", methods=["GET"])
@permission_required_any(PERMISSION, PERMISSION_VALIDACAO, PERMISSION_FINANCE, PERMISSION_FISCAL, PERMISSOES_CICLICO[1])
def exportar_inventario_inicial_excel():
    local = (request.args.get("local") or "").strip().lower()
    codigo = (request.args.get("codigo") or "").strip().lower()
    comparar_grv = request.args.get("comparar_grv") == "1" and (
        _pode_analisar() or has_permission(PERMISSOES_CICLICO[1])
    )

    query = _build_query(local=local, codigo=codigo)
    rows = query.order_by(LogisticaInventarioInicial.criado_em.desc()).all()
    do_ciclico = _ids_do_ciclico(rows)

    wb = Workbook()
    ws = wb.active
    ws.title = "Inventario"

    headers = [
        "Data",
        "Tipo",
        "Local",
        "Codigo Produto",
        "Unidade",
        "Quantidade",
        "Lote",
        "Observacao",
        "Criado Por",
        "Motivo",
    ]
    if comparar_grv:
        headers += ["Qtde GRV", "Divergente"]
    ws.append(headers)

    for row in rows:
        linha = [
            row.criado_em.strftime("%d/%m/%Y %H:%M:%S") if row.criado_em else "",
            "Cíclico" if row.id in do_ciclico else "Avulso",
            row.local_codigo,
            row.codigo_produto,
            row.unidade_medida,
            float(row.quantidade or 0),
            ("; ".join(f"{item.lote}: {item.quantidade:g}" for item in row.lotes) if row.lotes else (row.lote or "")),
            row.observacao or "",
            row.criado_por,
            row.motivo or "",
        ]
        if comparar_grv:
            qtde_grv = row.qtde_grv_no_momento
            divergente = (qtde_grv is not None) and (abs(float(row.quantidade or 0) - qtde_grv) > ajuste_svc.TOLERANCIA_DIVERGENCIA)
            linha += [qtde_grv if qtde_grv is not None else "N/D", "SIM" if divergente else "NAO"]
        ws.append(linha)

    for col in ws.columns:
        max_len = 0
        col_letter = col[0].column_letter
        for cell in col:
            val = "" if cell.value is None else str(cell.value)
            max_len = max(max_len, len(val))
        ws.column_dimensions[col_letter].width = min(max(12, max_len + 2), 60)

    stream = BytesIO()
    wb.save(stream)
    stream.seek(0)

    nome_arquivo = f"inventario_logistica_{agora_br().strftime('%Y%m%d_%H%M%S')}.xlsx"
    return send_file(
        stream,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=nome_arquivo,
    )


@logistica_inventario_bp.route("/api/logistica/inventario-inicial", methods=["POST"])
@permission_required(PERMISSION)
def criar_inventario_inicial():
    payload = request.get_json(silent=True) or {}

    local_codigo = str(payload.get("local_codigo") or "").strip().upper()
    codigo_produto = str(payload.get("codigo_produto") or "").strip().upper()
    unidade_medida = str(payload.get("unidade_medida") or "UN").strip().upper() or "UN"
    lote = str(payload.get("lote") or "").strip()
    observacao = str(payload.get("observacao") or "").strip()

    # Motivo saiu da contagem (decisao da logistica em 03/11/2026): quem
    # define o Tipo de Ajuste e' o gestor, ao gerar o FORM-08.52.
    # Local e' opcional (decisao da logistica em 08/10/2026): sem ele a
    # contagem compara com o saldo total do codigo no GRV.
    if not codigo_produto:
        return jsonify({"error": "Codigo do produto e obrigatorio."}), 400

    # Varios lotes na mesma contagem: cada linha e' validada e a quantidade
    # da contagem passa a ser a SOMA - e' esse total que vai contra o GRV.
    lotes = []
    lotes_payload = payload.get("lotes")
    if isinstance(lotes_payload, list) and lotes_payload:
        vistos = set()
        for idx, entrada in enumerate(lotes_payload, start=1):
            entrada = entrada if isinstance(entrada, dict) else {}
            nome = str(entrada.get("lote") or "").strip()[:120]
            if not nome:
                return jsonify({"error": f"Informe o lote da linha {idx}."}), 400
            try:
                qtd = float(str(entrada.get("quantidade") or "0").replace(",", "."))
            except (TypeError, ValueError):
                return jsonify({"error": f"Quantidade invalida no lote {nome}."}), 400
            if not math.isfinite(qtd) or qtd <= 0:
                return jsonify({"error": f"Quantidade do lote {nome} deve ser maior que zero."}), 400
            if nome.upper() in vistos:
                return jsonify({"error": f"Lote {nome} informado duas vezes - some as quantidades numa linha so."}), 400
            vistos.add(nome.upper())
            lotes.append((nome, qtd))
        quantidade = sum(q for _, q in lotes)
        lote = ", ".join(n for n, _ in lotes)
    else:
        try:
            quantidade = float(str(payload.get("quantidade") or "0").replace(",", "."))
        except (TypeError, ValueError):
            return jsonify({"error": "Quantidade invalida."}), 400

    # Zero e' contagem valida: o item nao estava no local (perda total).
    if not math.isfinite(quantidade) or quantidade < 0:
        return jsonify({"error": "Quantidade não pode ser negativa."}), 400

    # Unidade e exigencia de lote vem do cadastro do GRV, nao do que foi
    # escolhido na tela - e' o que evita contar em UN um item que o GRV
    # controla em KG. Com o GRV fora do ar, vale o que veio da tela (a
    # contagem nao pode parar por causa da integracao).
    try:
        cadastro = cadastro_para(codigo_produto, buscar_estoque_grv())
    except Exception as exc:  # noqa: BLE001
        current_app.logger.warning("GRV indisponivel ao validar a contagem (código=%s): %s", codigo_produto, exc)
        cadastro = None
    if cadastro:
        if cadastro["unidade"]:
            unidade_medida = cadastro["unidade"]
        if cadastro["controla_lote"] and not lote:
            return jsonify({"error": "Item controlado por lote no GRV: informe o lote."}), 400

    # Transferencia de deposito: o saldo do outro deposito e' lido de novo
    # aqui (a tela so' mandou o codigo do deposito). Sem o GRV a contagem nao
    # salva, senao a transferencia se perderia sem ninguem saber.
    transferencia = None
    if payload.get("transferencia_deposito") not in (None, ""):
        if not has_permission(PERMISSION_TRANSF_DEPOSITO):
            return jsonify({"error": "Você não tem permissão para contar com transferência de depósito."}), 403
        try:
            dep_codigo = int(payload.get("transferencia_deposito"))
        except (TypeError, ValueError):
            return jsonify({"error": "Depósito de origem inválido."}), 400
        try:
            depositos = ajuste_svc.depositos_fora_do_principal(codigo_produto)
        except Exception as exc:  # noqa: BLE001
            current_app.logger.warning("Falha ao consultar depositos no GRV (código=%s): %s", codigo_produto, exc)
            return jsonify({"error": "Não consegui consultar os depósitos no GRV. Tente de novo."}), 400
        transferencia = next((d for d in depositos if d["codigo"] == dep_codigo), None)
        if not transferencia:
            return jsonify({"error": f"{codigo_produto} não tem saldo no depósito {dep_codigo}."}), 400

    row = LogisticaInventarioInicial(
        local_codigo=local_codigo,
        codigo_produto=codigo_produto,
        unidade_medida=unidade_medida[:20],
        quantidade=quantidade,
        lote=lote[:120] if lote else None,
        observacao=observacao[:800] if observacao else None,
        criado_por=session.get("username", "sistema"),
        atualizado_em=agora_br(),
    )
    for nome, qtd in lotes:
        row.lotes.append(LogisticaInventarioLote(lote=nome, quantidade=qtd))
    db.session.add(row)
    db.session.commit()

    # A contagem nao grava mais a localizacao no GRV (decisao da logistica em
    # 03/11/2026): endereco so' muda pela tela de Movimentacao. O local aqui
    # serve apenas pra comparar com o saldo do GRV.

    # Consulta o saldo e o custo medio do GRV UMA VEZ, no exato momento da
    # contagem, e grava esse snapshot no proprio registro
    # (qtde_grv_no_momento/custo_medio_no_momento/grv_consultado_em) - a
    # tela de consulta (Inventario Realizado) usa esse valor gravado em vez
    # de reconsultar o GRV em tempo real depois, senao uma contagem que
    # batia com o GRV na hora em que foi feita passaria a aparecer como
    # divergente so porque o estoque girou normalmente depois. Tambem
    # detecta divergencia e, se houver, abre automaticamente um ajuste no
    # Modulo 02 (Validacao) pro gestor revisar, com o custo medio junto pra
    # calcular o impacto financeiro (R$) - nao falha a contagem se o GRV
    # estiver indisponivel, so fica sem snapshot e sem ajuste.
    ajuste_aberto = None
    transferencia_resp = None
    try:
        estoque_grv = buscar_estoque_grv()
        qtde_grv = qtde_grv_para(row.codigo_produto, row.local_codigo, estoque_grv)
        custo_medio = custo_medio_para(row.codigo_produto, row.local_codigo, estoque_grv)
        row.qtde_grv_no_momento = qtde_grv
        row.custo_medio_no_momento = custo_medio
        row.grv_consultado_em = agora_br()
        db.session.commit()
        descricao_produto = descricao_para(row.codigo_produto, estoque_grv)
        ajuste = ajuste_svc.detectar_divergencia(row, qtde_grv, custo_medio, descricao_produto, transferencia)
        if ajuste:
            ajuste_aberto = {"id": ajuste.id, "diferenca": ajuste.diferenca}
        if transferencia:
            transferencia_resp = (
                {"qtde": ajuste.transf_deposito_qtde, "deposito": ajuste.transf_deposito_codigo}
                if ajuste and ajuste.transf_deposito_codigo else None
            )
        if ajuste:
            # Aviso no Teams pro gestor validar - assincrono, nao afeta a contagem.
            base = str(current_app.config.get("PUBLIC_BASE_URL") or "").strip().rstrip("/") or request.url_root.rstrip("/")
            teams_service.notificar_divergencia_inventario_gestor(
                ajuste.codigo_produto,
                ajuste.local_codigo,
                ajuste.diferenca,
                descricao=ajuste.descricao_produto,
                unidade=ajuste.unidade_medida,
                qtde_contada=ajuste.qtde_contada,
                qtde_sistema=ajuste.qtde_estoque_no_momento,
                custo_medio=ajuste.custo_medio,
                contado_por=row.criado_por,
                link=f"{base}/logistica/inventario/ajustes",
            )
    except Exception as exc:  # noqa: BLE001
        current_app.logger.warning(
            "Falha ao consultar o GRV pra gravar snapshot/detectar divergencia (código=%s, local=%s): %s",
            codigo_produto, local_codigo, exc,
        )

    return jsonify({
        "sucesso": True,
        "registro": _fmt_registro(row),
        "ajuste_aberto": ajuste_aberto,
        # Pedida e nao registrada: sem sobra no deposito 1, ajuste ja aberto
        # pro item ou GRV fora do ar. A tela avisa.
        **({"transferencia": transferencia_resp} if transferencia else {}),
    }), 201


@logistica_inventario_bp.route("/api/integracao/inventario/material-local", methods=["GET"])
def inventario_material_local_integracao():
    if not _token_integracao_inventario_valido():
        return jsonify({"sucesso": False, "erro": "Token de integracao invalido."}), 401
    return jsonify(_montar_payload_material_local())


@logistica_inventario_bp.route("/api/logistica/inventario-inicial/sincronizar-grv", methods=["POST"])
@permission_required_any(PERMISSION_VALIDACAO, PERMISSION_FINANCE, PERMISSION_FISCAL)
def sincronizar_inventario_grv():
    payload = _montar_payload_material_local()
    _salvar_snapshot_inventario_json(payload)

    grv = {}
    try:
        grv = _enviar_para_grv(payload)
    except Exception as exc:
        grv = {"enviado": False, "erro": str(exc)}

    base_url = request.url_root.rstrip("/")
    return jsonify(
        {
            "sucesso": True,
            "total": payload.get("total", 0),
            "snapshot_url": f"{base_url}/static/{INVENTARIO_EXPORT_JSON_REL_PATH}",
            "integracao_url": f"{base_url}/api/integracao/inventario/material-local",
            "grv": grv,
        }
    )


# ── Fluxo de ajuste de estoque (Modulos 02-04, itens divergentes) ─────────
# Permissoes PERMISSION_VALIDACAO/FINANCE/FISCAL/PULAR_ETAPA definidas no topo.

# Mesmos rotulos exibidos na tela (ver LABEL_STATUS em
# logistica_inventario_ajustes.html) - usado na exportacao Excel pra nao
# mostrar o nome interno do status_modulo pro usuario final.
LABEL_STATUS_AJUSTE = {
    "Validacao": "Validação de Suprimentos",
    "Relatorio": "Emissão do Formulário",
    "Finance": "Ajuste do Financeiro",
    "Fiscal": "Emissão Fiscal (NF)",
    "Concluido": "Concluído",
    "Descartado": "Improcedente",
}


def _fmt_ajuste(a) -> dict:
    # Impacto financeiro (R$) da divergencia = diferenca (qtde) * custo
    # medio - calculado aqui na hora, nao armazenado (evita duplicar dado
    # derivado). Fica None se o GRV nao tinha custo pro codigo naquele
    # momento (custo_medio None) - a tela mostra "—" nesse caso, sem tentar
    # adivinhar um valor.
    # A parte que e' transferencia de deposito nao e' ganho: fica fora do R$.
    diferenca_valor = ((a.diferenca - (a.transf_deposito_qtde or 0)) * a.custo_medio) if a.custo_medio is not None else None
    return {
        "id": a.id,
        "codigo_produto": a.codigo_produto,
        "descricao_produto": a.descricao_produto or "",
        "local_codigo": a.local_codigo,
        "motivo_inventario": a.motivo_inventario or "",
        "unidade_medida": a.unidade_medida,
        "qtde_contada": a.qtde_contada,
        "qtde_estoque_no_momento": a.qtde_estoque_no_momento,
        "diferenca": a.diferenca,
        "custo_medio": a.custo_medio,
        "diferenca_valor": diferenca_valor,
        # Recontagem no dia da validacao (ver ajuste_svc.registrar_recontagem).
        "recontagem_qtde": a.recontagem_qtde,
        "recontagem_estoque": a.recontagem_estoque,
        "recontagem_diferenca": a.recontagem_diferenca,
        "recontagem_em": a.recontagem_em.strftime("%d/%m/%Y %H:%M") if a.recontagem_em else None,
        "recontagem_por": a.recontagem_por,
        "recontagem_divergente": bool(a.recontagem_divergente),
        "recontagem_justificativa": a.recontagem_justificativa,
        # O mais atual que se sabe do item - e' o que vai pro relatorio.
        "qtde_contada_vigente": a.qtde_contada_vigente,
        "qtde_estoque_vigente": a.qtde_estoque_vigente,
        "diferenca_vigente": a.diferenca_vigente,
        "status_modulo": a.status_modulo,
        "status_slug": a.status_slug,
        "criado_em": a.criado_em.strftime("%d/%m/%Y %H:%M") if a.criado_em else None,
        "gestor_justificativa": a.gestor_justificativa,
        "gestor_confirmado_em": a.gestor_confirmado_em.strftime("%d/%m/%Y %H:%M") if a.gestor_confirmado_em else None,
        "gestor_confirmado_por": a.gestor_confirmado_por,
        "saida_avulsa_numero": a.saida_avulsa_numero,
        "saida_avulsa_em": a.saida_avulsa_em.strftime("%d/%m/%Y %H:%M") if a.saida_avulsa_em else None,
        "saida_avulsa_por": a.saida_avulsa_por,
        "transf_deposito_codigo": a.transf_deposito_codigo,
        "transf_deposito_nome": a.transf_deposito_nome,
        "transf_qtde": a.transf_qtde_vigente,
        "finance_observacao": a.finance_observacao,
        "finance_documento_grv": a.finance_documento_grv,
        "finance_concluido_em": a.finance_concluido_em.strftime("%d/%m/%Y %H:%M") if a.finance_concluido_em else None,
        "finance_concluido_por": a.finance_concluido_por,
        "fiscal_nf_numero": a.fiscal_nf_numero,
        "fiscal_concluido_em": a.fiscal_concluido_em.strftime("%d/%m/%Y %H:%M") if a.fiscal_concluido_em else None,
        "fiscal_concluido_por": a.fiscal_concluido_por,
        # So indica se tem analise de causa raiz pendente/concluida - a
        # tela de Ajuste de Estoque mostra so um badge, os detalhes ficam
        # na tela dedicada de Analise de Causa Raiz.
        "analise_causa_status": a.analise_causa.status if a.analise_causa else None,
        "relatorio_id": a.relatorio_id,
        "relatorio_numero_documento": a.relatorio.numero_documento if a.relatorio else None,
        # Cabecalho do FORM-08.52 - a etapa do Financeiro lista por formulario.
        "relatorio_criado_em": a.relatorio.criado_em.strftime("%d/%m/%Y %H:%M") if a.relatorio and a.relatorio.criado_em else None,
        "relatorio_criado_por": a.relatorio.criado_por if a.relatorio else None,
        "relatorio_tipo_ajuste": a.relatorio.tipo_ajuste if a.relatorio else None,
        "relatorio_motivo_ajuste": a.relatorio.motivo_ajuste if a.relatorio else None,
        "justificativa_imagem_nome": a.justificativa_imagem_nome,
        "justificativa_imagem_url": f"/api/logistica/inventario-ajustes/{a.id}/justificativa-imagem" if a.justificativa_imagem else None,
    }


def _fmt_analise_causa(a: LogisticaInventarioAnaliseCausa) -> dict:
    ajuste = a.ajuste
    return {
        "id": a.id,
        "ajuste_id": a.ajuste_id,
        "status": a.status,
        "motivo_causa_raiz": a.motivo_causa_raiz,
        "solicitado_por": a.solicitado_por,
        "solicitado_em": a.solicitado_em.strftime("%d/%m/%Y %H:%M") if a.solicitado_em else None,
        "analisado_por": a.analisado_por,
        "analisado_em": a.analisado_em.strftime("%d/%m/%Y %H:%M") if a.analisado_em else None,
        "codigo_produto": ajuste.codigo_produto if ajuste else None,
        "local_codigo": ajuste.local_codigo if ajuste else None,
        "unidade_medida": ajuste.unidade_medida if ajuste else None,
        "qtde_contada": ajuste.qtde_contada if ajuste else None,
        "qtde_estoque_no_momento": ajuste.qtde_estoque_no_momento if ajuste else None,
        "diferenca": ajuste.diferenca if ajuste else None,
        "ajuste_status_modulo": ajuste.status_modulo if ajuste else None,
    }


@logistica_inventario_bp.route("/logistica/inventario/ajustes")
@permission_required_any(PERMISSION_VALIDACAO, PERMISSION_FINANCE, PERMISSION_FISCAL)
def inventario_ajustes_page():
    return _render_inventario("ajustes")


@logistica_inventario_bp.route("/api/logistica/inventario-painel", methods=["GET"])
@permission_required(PERMISSION_PAINEL)
def api_inventario_painel():
    dados = painel_svc.montar(request.args.get("periodo"))
    dados.pop("ajustados_periodo", None)  # a lista inteira so' vai no Excel
    return jsonify(dados)


@logistica_inventario_bp.route("/api/logistica/inventario-painel/exportar", methods=["GET"])
@permission_required(PERMISSION_PAINEL)
def api_inventario_painel_exportar():
    conteudo, periodo = painel_svc.gerar_excel(request.args.get("periodo"))
    nome = f"painel_inventario_{periodo}_{agora_br().strftime('%Y%m%d_%H%M')}.xlsx"
    return send_file(
        BytesIO(conteudo),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=nome,
    )


@logistica_inventario_bp.route("/api/logistica/inventario-ajustes", methods=["GET"])
@permission_required_any(PERMISSION_VALIDACAO, PERMISSION_FINANCE, PERMISSION_FISCAL)
def api_listar_ajustes():
    status_modulo = request.args.get("status") or None
    ajustes = ajuste_svc.listar_ajustes(status_modulo=status_modulo)
    # Ajuste aberto pelo inventario ciclico pode voltar pra la' (ver
    # ciclico_svc.voltar_do_ajuste). Uma consulta so' pra lista toda.
    do_ciclico = {
        ajuste_id for (ajuste_id,) in db.session.query(InventarioCiclicoItem.ajuste_id)
        .filter(InventarioCiclicoItem.ajuste_id.in_([a.id for a in ajustes])).all()
    } if ajustes else set()
    return jsonify({
        "ajustes": [{**_fmt_ajuste(a), "do_ciclico": a.id in do_ciclico} for a in ajustes],
        "pode_pular_etapa": has_permission(PERMISSION_PULAR_ETAPA),
        "pode_validar": has_permission(PERMISSION_VALIDACAO),
        "pode_finance": has_permission(PERMISSION_FINANCE),
        "pode_fiscal": has_permission(PERMISSION_FISCAL),
    })


@logistica_inventario_bp.route("/api/logistica/inventario-ajustes/exportar", methods=["GET"])
@permission_required_any(PERMISSION_VALIDACAO, PERMISSION_FINANCE, PERMISSION_FISCAL)
def exportar_inventario_ajustes_excel():
    status_modulo = request.args.get("status") or None
    busca = request.args.get("busca") or ""
    ajustes = ajuste_svc.listar_ajustes(status_modulo=status_modulo, busca=busca)
    # Ajuste antigo pode nao ter a descricao gravada - completa pelo GRV
    # (best-effort: ERP fora do ar so' deixa a coluna em branco).
    ajuste_svc.garantir_descricoes(ajustes)

    wb = Workbook()
    ws = wb.active
    ws.title = "Ajustes de Estoque"

    headers = [
        "Detectado em",
        "Local",
        "Cód. Produto",
        "Descrição",
        "Unidade",
        "Qtd Contada",
        "Qtd Estoque",
        "Diferença",
        "Custo Médio",
        "Diferença R$",
        "Status",
        "Suprimentos - Justificativa",
        "Suprimentos - Confirmado em",
        "Suprimentos - Confirmado por",
        "Saída avulsa - Nº da baixa",
        "Financeiro - Observação",
        "Financeiro - Concluído em",
        "Financeiro - Concluído por",
        "Fiscal - NF",
        "Fiscal - Concluído em",
        "Fiscal - Concluído por",
    ]
    ws.append(headers)

    # Mesmo formato de moeda com sinal (+/-) que a tela mostra (ex.: "+R$
    # 69,96" / "-R$ 205,82") - sem isso o Excel exibe so o numero cru
    # (69.96), o que parecia "sem valor" comparado com a tela.
    FORMATO_MOEDA_SEM_SINAL = '"R$" #,##0.00'
    FORMATO_MOEDA_COM_SINAL = '+"R$" #,##0.00;-"R$" #,##0.00'
    COL_CUSTO_MEDIO = 9   # I
    COL_DIFERENCA_VALOR = 10  # J

    for a in ajustes:
        diferenca_valor = ((a.diferenca - (a.transf_deposito_qtde or 0)) * a.custo_medio) if a.custo_medio is not None else None
        linha = ws.max_row + 1
        ws.append([
            a.criado_em.strftime("%d/%m/%Y %H:%M:%S") if a.criado_em else "",
            a.local_codigo,
            a.codigo_produto,
            a.descricao_produto or "",
            a.unidade_medida,
            float(a.qtde_contada or 0),
            float(a.qtde_estoque_no_momento or 0),
            float(a.diferenca or 0),
            a.custo_medio if a.custo_medio is not None else "—",
            diferenca_valor if diferenca_valor is not None else "—",
            LABEL_STATUS_AJUSTE.get(a.status_modulo, a.status_modulo),
            a.gestor_justificativa or "",
            a.gestor_confirmado_em.strftime("%d/%m/%Y %H:%M:%S") if a.gestor_confirmado_em else "",
            a.gestor_confirmado_por or "",
            a.saida_avulsa_numero or "",
            a.finance_observacao or "",
            a.finance_concluido_em.strftime("%d/%m/%Y %H:%M:%S") if a.finance_concluido_em else "",
            a.finance_concluido_por or "",
            a.fiscal_nf_numero or "",
            a.fiscal_concluido_em.strftime("%d/%m/%Y %H:%M:%S") if a.fiscal_concluido_em else "",
            a.fiscal_concluido_por or "",
        ])
        if a.custo_medio is not None:
            ws.cell(row=linha, column=COL_CUSTO_MEDIO).number_format = FORMATO_MOEDA_SEM_SINAL
        if diferenca_valor is not None:
            ws.cell(row=linha, column=COL_DIFERENCA_VALOR).number_format = FORMATO_MOEDA_COM_SINAL

    for col in ws.columns:
        max_len = 0
        col_letter = col[0].column_letter
        for cell in col:
            val = "" if cell.value is None else str(cell.value)
            max_len = max(max_len, len(val))
        ws.column_dimensions[col_letter].width = min(max(12, max_len + 2), 60)

    stream = BytesIO()
    wb.save(stream)
    stream.seek(0)

    nome_arquivo = f"ajustes_estoque_{agora_br().strftime('%Y%m%d_%H%M%S')}.xlsx"
    return send_file(
        stream,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=nome_arquivo,
    )


@logistica_inventario_bp.route("/api/logistica/inventario-ajustes/<int:ajuste_id>/confirmar", methods=["POST"])
@permission_required_any(PERMISSION_VALIDACAO, PERMISSION_FINANCE, PERMISSION_FISCAL)
def api_confirmar_ajuste(ajuste_id):
    if not has_permission(PERMISSION_VALIDACAO):
        return jsonify({"error": "Você não tem permissão pra validar divergências - fale com a gerência."}), 403
    ajuste = db.session.get(LogisticaInventarioAjuste, ajuste_id)
    if not ajuste:
        return jsonify({"error": "Ajuste não encontrado."}), 404
    payload = request.get_json(silent=True) or {}
    try:
        ajuste = ajuste_svc.confirmar_divergencia(
            ajuste,
            session.get("username", "desconhecido"),
            payload.get("justificativa"),
            solicitar_analise_causa=bool(payload.get("solicitar_analise_causa")),
            recontagem_justificativa=payload.get("recontagem_justificativa"),
            saida_avulsa_numero=payload.get("saida_avulsa_numero"),
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    mensagem = "Divergência confirmada - segue para Emissão do Formulário (FORM-08.52)."
    if payload.get("solicitar_analise_causa"):
        mensagem += " Análise de causa raiz solicitada."
    return jsonify({"message": mensagem, "ajuste": _fmt_ajuste(ajuste)})


@logistica_inventario_bp.route("/api/logistica/inventario-ajustes/<int:ajuste_id>/saldo-atual", methods=["GET"])
@permission_required_any(PERMISSION, PERMISSION_VALIDACAO)
def api_saldo_atual_ajuste(ajuste_id):
    """Saldo do item no GRV agora - pre-preenche a recontagem. Devolve
    null (sem erro) quando o ERP nao responde: o gestor digita na mao."""
    ajuste = db.session.get(LogisticaInventarioAjuste, ajuste_id)
    if not ajuste:
        return jsonify({"error": "Ajuste não encontrado."}), 404
    return jsonify({"saldo_sistemico_atual": ajuste_svc.saldo_sistemico_atual(ajuste)})


@logistica_inventario_bp.route("/api/logistica/inventario-ajustes/<int:ajuste_id>/recontagem", methods=["POST"])
@permission_required_any(PERMISSION, PERMISSION_VALIDACAO)
def api_registrar_recontagem(ajuste_id):
    """Recontagem fisica no dia da validacao + saldo sistemico do momento.
    Compara a diferenca com a apurada originalmente: se bater, comprova que
    a contagem original estava certa."""
    if not has_permission(PERMISSION_VALIDACAO):
        return jsonify({"error": "Você não tem permissão pra validar divergências - fale com a gerência."}), 403
    ajuste = db.session.get(LogisticaInventarioAjuste, ajuste_id)
    if not ajuste:
        return jsonify({"error": "Ajuste não encontrado."}), 404
    payload = request.get_json(silent=True) or {}
    try:
        ajuste = ajuste_svc.registrar_recontagem(
            ajuste,
            payload.get("qtde_recontada"),
            session.get("username", "desconhecido"),
            qtde_estoque_atual=payload.get("qtde_estoque_atual"),
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    if ajuste.recontagem_divergente:
        mensagem = (
            f"Recontagem registrada, mas a diferença mudou: apurada {ajuste.diferenca:g}, "
            f"recontada {ajuste.recontagem_diferenca:g}. Justifique para adotar a nova ou descarte o item."
        )
    else:
        mensagem = (
            f"Recontagem confere - a diferença de {ajuste.diferenca:g} se manteve. "
            "Pode confirmar a divergência."
        )
    return jsonify({"message": mensagem, "ajuste": _fmt_ajuste(ajuste)})


# ── Imagem de apoio da justificativa (foto do material/avaria/prateleira) ──
# disponivel enquanto o item ainda esta em Validacao ou Relatorio.
@logistica_inventario_bp.route("/api/logistica/inventario-ajustes/<int:ajuste_id>/justificativa-imagem", methods=["POST"])
@permission_required_any(PERMISSION_VALIDACAO, PERMISSION_FINANCE, PERMISSION_FISCAL)
def api_anexar_imagem_justificativa(ajuste_id):
    if not has_permission(PERMISSION_VALIDACAO):
        return jsonify({"error": "Você não tem permissão pra validar divergências - fale com a gerência."}), 403
    ajuste = db.session.get(LogisticaInventarioAjuste, ajuste_id)
    if not ajuste:
        return jsonify({"error": "Ajuste não encontrado."}), 404
    arquivo = request.files.get("arquivo")
    if not arquivo or not arquivo.filename:
        return jsonify({"error": "Nenhum arquivo recebido."}), 400
    try:
        ajuste = ajuste_svc.anexar_imagem_justificativa(
            ajuste, arquivo.read(), arquivo.filename, mimetype=arquivo.mimetype,
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": "Imagem anexada.", "ajuste": _fmt_ajuste(ajuste)})


@logistica_inventario_bp.route("/api/logistica/inventario-ajustes/<int:ajuste_id>/justificativa-imagem", methods=["GET"])
@permission_required_any(PERMISSION_VALIDACAO, PERMISSION_FINANCE, PERMISSION_FISCAL)
def api_baixar_imagem_justificativa(ajuste_id):
    ajuste = db.session.get(LogisticaInventarioAjuste, ajuste_id)
    if not ajuste or not ajuste.justificativa_imagem:
        return jsonify({"error": "Imagem não encontrada."}), 404
    return send_file(
        BytesIO(ajuste.justificativa_imagem),
        mimetype=ajuste.justificativa_imagem_mimetype or "application/octet-stream",
        download_name=ajuste.justificativa_imagem_nome or "justificativa.jpg",
    )


@logistica_inventario_bp.route("/api/logistica/inventario-ajustes/<int:ajuste_id>/justificativa-imagem", methods=["DELETE"])
@permission_required_any(PERMISSION_VALIDACAO, PERMISSION_FINANCE, PERMISSION_FISCAL)
def api_remover_imagem_justificativa(ajuste_id):
    if not has_permission(PERMISSION_VALIDACAO):
        return jsonify({"error": "Você não tem permissão pra validar divergências - fale com a gerência."}), 403
    ajuste = db.session.get(LogisticaInventarioAjuste, ajuste_id)
    if not ajuste:
        return jsonify({"error": "Ajuste não encontrado."}), 404
    ajuste = ajuste_svc.remover_imagem_justificativa(ajuste)
    return jsonify({"message": "Imagem removida.", "ajuste": _fmt_ajuste(ajuste)})


# ── Relatorio de Ajuste (FORM-08.52 "Ajuste para Faturamento") - gera o ───
# formulario formal em PDF pra um LOTE de divergencias de uma vez, e ja
# confirma todas pro Finance juntas (substitui o "Confirmar divergencia"
# item a item quando o gestor precisa mandar varias juntas com o mesmo
# documento).
@logistica_inventario_bp.route("/api/logistica/inventario-ajustes/relatorio/opcoes", methods=["GET"])
@permission_required_any(PERMISSION_VALIDACAO, PERMISSION_FINANCE, PERMISSION_FISCAL)
def api_relatorio_ajuste_opcoes():
    return jsonify({
        "tipos_ajuste": RELATORIO_AJUSTE_TIPOS,
        "motivos_ajuste": RELATORIO_AJUSTE_MOTIVOS,
        "motivos_por_tipo": RELATORIO_AJUSTE_MOTIVOS_POR_TIPO,
        "deposito_tipos": RELATORIO_AJUSTE_DEPOSITO_TIPOS,
    })


@logistica_inventario_bp.route("/api/logistica/inventario-ajustes/relatorio", methods=["POST"])
@permission_required_any(PERMISSION_VALIDACAO, PERMISSION_FINANCE, PERMISSION_FISCAL)
def api_gerar_relatorio_ajuste():
    if not has_permission(PERMISSION_VALIDACAO):
        return jsonify({"error": "Você não tem permissão pra validar divergências - fale com a gerência."}), 403
    payload = request.get_json(silent=True) or {}
    ajuste_ids = payload.get("ajuste_ids") or []
    try:
        ajuste_ids = [int(i) for i in ajuste_ids]
    except (TypeError, ValueError):
        return jsonify({"error": "Lista de itens inválida."}), 400

    try:
        relatorio = ajuste_svc.gerar_relatorio_ajuste(
            ajuste_ids,
            session.get("username", "desconhecido"),
            tipo_ajuste=payload.get("tipo_ajuste"),
            tipo_ajuste_detalhe=payload.get("tipo_ajuste_detalhe"),
            motivo_ajuste=payload.get("motivo_ajuste"),
            motivo_ajuste_detalhe=payload.get("motivo_ajuste_detalhe"),
            justificativas=payload.get("justificativas") or {},
            deposito_tipo=payload.get("deposito_tipo"),
            deposito_local=payload.get("deposito_local"),
            responsavel=payload.get("responsavel"),
            solicitante=payload.get("solicitante"),
            depto=payload.get("depto"),
            observacoes_ajuste=payload.get("observacoes_ajuste"),
            observacoes_itens=payload.get("observacoes_itens"),
            solicitar_analise_causa=bool(payload.get("solicitar_analise_causa")),
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    pdf_url = f"/api/logistica/inventario-ajustes/relatorio/{relatorio.id}.pdf"
    # Lote baixado por saida avulsa nao vai pro Financeiro - nada a avisar.
    if all(a.status_modulo == "Concluido" for a in relatorio.ajustes):
        return jsonify({
            "message": f"FORM-08.52 {relatorio.numero_documento} emitido - {len(ajuste_ids)} item(ns) concluído(s) (baixados por saída avulsa).",
            "relatorio_id": relatorio.id,
            "numero_documento": relatorio.numero_documento,
            "pdf_url": pdf_url,
        })

    # Aviso no Teams pro Finance - assincrono, falha no webhook nao afeta o relatorio.
    base =str(current_app.config.get("PUBLIC_BASE_URL") or "").strip().rstrip("/") or request.url_root.rstrip("/")
    teams_service.notificar_relatorio_ajuste_inventario(
        relatorio.numero_documento,
        len(ajuste_ids),
        session.get("username", "desconhecido"),
        tipo_ajuste=relatorio.tipo_ajuste,
        motivo_ajuste=relatorio.motivo_ajuste,
        deposito=" - ".join(x for x in (relatorio.deposito_tipo, relatorio.deposito_local) if x),
        itens=[
            {
                "codigo": a.codigo_produto,
                "descricao": a.descricao_produto,
                "local": a.local_codigo,
                "unidade": a.unidade_medida,
                "diferenca": a.diferenca_vigente or 0,
                "custo_medio": a.custo_medio,
            }
            for a in relatorio.ajustes
        ],
        # Abre a tela ja filtrada nos itens deste relatorio.
        link=f"{base}/logistica/inventario/ajustes?relatorio={quote(relatorio.numero_documento, safe='')}",
    )

    return jsonify({
        "message": f"FORM-08.52 {relatorio.numero_documento} emitido - {len(ajuste_ids)} item(ns) enviado(s) ao Financeiro.",
        "relatorio_id": relatorio.id,
        "numero_documento": relatorio.numero_documento,
        "pdf_url": pdf_url,
    })


@logistica_inventario_bp.route("/api/logistica/inventario-ajustes/relatorio/<int:relatorio_id>.pdf", methods=["GET"])
@permission_required_any(PERMISSION_VALIDACAO, PERMISSION_FINANCE, PERMISSION_FISCAL)
def api_relatorio_ajuste_pdf(relatorio_id):
    relatorio = ajuste_svc.buscar_relatorio_ajuste(relatorio_id)
    if not relatorio:
        return jsonify({"error": "Relatório não encontrado."}), 404
    # Relatorio antigo pode ter itens sem a descricao (campo criado depois) -
    # completa antes de gerar, pra o documento nao sair capenga.
    ajuste_svc.garantir_descricoes(relatorio.ajustes)
    try:
        pdf_bytes = gerar_relatorio_ajuste_pdf(relatorio, relatorio.ajustes)
    except Exception as exc:
        current_app.logger.exception("Falha ao gerar PDF do relatório de ajuste %s", relatorio_id)
        return jsonify({"error": f"Falha ao gerar PDF: {exc}"}), 502
    nome_arquivo = f"FORM-08.52_{relatorio.numero_documento.replace('/', '-')}.pdf"
    return send_file(
        BytesIO(pdf_bytes),
        mimetype="application/pdf",
        as_attachment=False,
        download_name=nome_arquivo,
    )


@logistica_inventario_bp.route("/api/logistica/inventario-ajustes/<int:ajuste_id>/descartar", methods=["POST"])
@permission_required_any(PERMISSION_VALIDACAO, PERMISSION_FINANCE, PERMISSION_FISCAL)
def api_descartar_ajuste(ajuste_id):
    if not has_permission(PERMISSION_VALIDACAO):
        return jsonify({"error": "Você não tem permissão pra validar divergências - fale com a gerência."}), 403
    ajuste = db.session.get(LogisticaInventarioAjuste, ajuste_id)
    if not ajuste:
        return jsonify({"error": "Ajuste não encontrado."}), 404
    payload = request.get_json(silent=True) or {}
    try:
        ajuste = ajuste_svc.descartar_divergencia(ajuste, session.get("username", "desconhecido"), payload.get("motivo"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": "Diferença marcada como improcedente.", "ajuste": _fmt_ajuste(ajuste)})


@logistica_inventario_bp.route("/api/logistica/inventario-ajustes/voltar-inventario", methods=["POST"])
@permission_required_any(PERMISSION_VALIDACAO, PERMISSION_FINANCE, PERMISSION_FISCAL)
def api_voltar_ajuste_inventario():
    if not has_permission(PERMISSION_VALIDACAO):
        return jsonify({"error": "Você não tem permissão pra validar divergências - fale com a gerência."}), 403
    payload = request.get_json(silent=True) or {}
    try:
        r = ciclico_svc.voltar_do_ajuste(payload.get("ajuste_ids") or [], session.get("username", "desconhecido"), payload.get("motivo"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if not r["feitos"]:
        return jsonify({"error": "Nenhum item voltou: " + "; ".join(f"{e['codigo']}: {e['erro']}" for e in r["erros"])}), 400
    msg = f"{r['feitos']} item(ns) voltaram para o inventário cíclico."
    if r["erros"]:
        msg += " Não voltaram: " + "; ".join(f"{e['codigo']}: {e['erro']}" for e in r["erros"])
    return jsonify({"message": msg, **r})


@logistica_inventario_bp.route("/api/logistica/inventario-ajustes/saida-avulsa", methods=["POST"])
@permission_required_any(PERMISSION_VALIDACAO, PERMISSION_FINANCE, PERMISSION_FISCAL)
def api_marcar_saida_avulsa():
    if not has_permission(PERMISSION_VALIDACAO):
        return jsonify({"error": "Você não tem permissão pra validar divergências - fale com a gerência."}), 403
    payload = request.get_json(silent=True) or {}
    try:
        ajustes = ajuste_svc.marcar_saida_avulsa(
            payload.get("ajuste_ids") or [],
            session.get("username", "desconhecido"),
            payload.get("numero"),
        )
    except (TypeError, ValueError) as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({
        "message": f"{len(ajustes)} item(ns) marcado(s) como baixado(s) por saída avulsa.",
        "ajustes": [_fmt_ajuste(a) for a in ajustes],
    })


@logistica_inventario_bp.route("/api/logistica/inventario-ajustes/<int:ajuste_id>/saida-avulsa", methods=["DELETE"])
@permission_required_any(PERMISSION_VALIDACAO, PERMISSION_FINANCE, PERMISSION_FISCAL)
def api_remover_saida_avulsa(ajuste_id):
    if not has_permission(PERMISSION_VALIDACAO):
        return jsonify({"error": "Você não tem permissão pra validar divergências - fale com a gerência."}), 403
    ajuste = db.session.get(LogisticaInventarioAjuste, ajuste_id)
    if not ajuste:
        return jsonify({"error": "Ajuste não encontrado."}), 404
    try:
        ajuste = ajuste_svc.remover_saida_avulsa(ajuste)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": "Baixa por saída avulsa removida.", "ajuste": _fmt_ajuste(ajuste)})

@logistica_inventario_bp.route("/api/logistica/inventario-ajustes/<int:ajuste_id>/finance-concluir", methods=["POST"])
@permission_required_any(PERMISSION_VALIDACAO, PERMISSION_FINANCE, PERMISSION_FISCAL)
def api_finance_concluir_ajuste(ajuste_id):
    if not has_permission(PERMISSION_FINANCE):
        return jsonify({"error": "Você não tem permissão de Finance nesse fluxo - fale com a gerência."}), 403
    ajuste = LogisticaInventarioAjuste.query.get(ajuste_id)
    if not ajuste:
        return jsonify({"error": "Ajuste não encontrado."}), 404
    payload = request.get_json(silent=True) or {}
    try:
        ajuste = ajuste_svc.concluir_finance(
            ajuste,
            session.get("username", "desconhecido"),
            payload.get("documento_grv"),
            payload.get("observacao"),
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": "Ajuste de estoque confirmado. Liberado pro Fiscal.", "ajuste": _fmt_ajuste(ajuste)})


@logistica_inventario_bp.route("/api/logistica/inventario-ajustes/finance-concluir-lote", methods=["POST"])
@permission_required_any(PERMISSION_VALIDACAO, PERMISSION_FINANCE, PERMISSION_FISCAL)
def api_finance_concluir_ajuste_lote():
    """Confirma o ajuste de varios itens de uma vez: na pratica um unico
    documento do GRV cobre o lote inteiro do FORM-08.52."""
    if not has_permission(PERMISSION_FINANCE):
        return jsonify({"error": "Você não tem permissão de Finance nesse fluxo - fale com a gerência."}), 403
    payload = request.get_json(silent=True) or {}
    try:
        ajustes = ajuste_svc.concluir_finance_em_lote(
            payload.get("ajuste_ids") or [],
            session.get("username", "desconhecido"),
            payload.get("documento_grv"),
            payload.get("observacao"),
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({
        "message": f"{len(ajustes)} item(ns) confirmado(s) com o documento GRV {ajustes[0].finance_documento_grv}. Liberados pro Fiscal.",
        "ajustes": [_fmt_ajuste(a) for a in ajustes],
    })


@logistica_inventario_bp.route("/api/logistica/inventario-ajustes/<int:ajuste_id>/fiscal-concluir", methods=["POST"])
@permission_required_any(PERMISSION_VALIDACAO, PERMISSION_FINANCE, PERMISSION_FISCAL)
def api_fiscal_concluir_ajuste(ajuste_id):
    if not has_permission(PERMISSION_FISCAL):
        return jsonify({"error": "Você não tem permissão de Fiscal nesse fluxo - fale com a gerência."}), 403
    ajuste = LogisticaInventarioAjuste.query.get(ajuste_id)
    if not ajuste:
        return jsonify({"error": "Ajuste não encontrado."}), 404
    payload = request.get_json(silent=True) or {}
    try:
        ajuste = ajuste_svc.concluir_fiscal(ajuste, session.get("username", "desconhecido"), payload.get("nf_numero"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": "NF de ajuste confirmada. Processo concluído.", "ajuste": _fmt_ajuste(ajuste)})


@logistica_inventario_bp.route("/api/logistica/inventario-ajustes/<int:ajuste_id>/atualizar-grv", methods=["POST"])
@roles_required("Admin")
def api_atualizar_grv_ajuste(ajuste_id):
    ajuste = db.session.get(LogisticaInventarioAjuste, ajuste_id)
    if not ajuste:
        return jsonify({"error": "Ajuste não encontrado."}), 404
    try:
        estoque_grv = buscar_estoque_grv(forcar_atualizacao=True)
        qtde_grv = qtde_grv_para(ajuste.codigo_produto, ajuste.local_codigo, estoque_grv)
        if qtde_grv is None:
            return jsonify({"error": "Produto não encontrado no estoque atual do GRV."}), 404
        custo_medio = custo_medio_para(ajuste.codigo_produto, ajuste.local_codigo, estoque_grv)
        # A diferenca apurada e' estatica: o saldo novo entra e a quantidade
        # contada acompanha o movimento (ver atualizar_saldo_grv).
        movimento = ajuste_svc.atualizar_saldo_grv(ajuste, qtde_grv, custo_medio)
        if ajuste.contagem_id:
            contagem = db.session.get(LogisticaInventarioInicial, ajuste.contagem_id)
            if contagem:
                contagem.qtde_grv_no_momento = qtde_grv
                contagem.custo_medio_no_momento = custo_medio
                contagem.grv_consultado_em = agora_br()
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        return jsonify({"error": f"Não foi possível atualizar o GRV: {exc}"}), 502
    if movimento:
        mensagem = (
            f"Saldo do GRV atualizado ({movimento:+g} de movimento). "
            f"A quantidade contada acompanhou e a diferença apurada continua {ajuste.diferenca:g}."
        )
    else:
        mensagem = "Saldo do GRV atualizado - não houve movimento desde a contagem."
    return jsonify({"message": mensagem, "ajuste": _fmt_ajuste(ajuste)})


@logistica_inventario_bp.route("/api/logistica/inventario-ajustes/<int:ajuste_id>/estornar", methods=["POST"])
@roles_required("Admin")
def api_estornar_ajuste(ajuste_id):
    ajuste = db.session.get(LogisticaInventarioAjuste, ajuste_id)
    if not ajuste:
        return jsonify({"error": "Ajuste não encontrado."}), 404
    try:
        ajuste = ajuste_svc.estornar_etapa(ajuste)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": f"Ajuste estornado para \"{LABEL_STATUS_AJUSTE.get(ajuste.status_modulo, ajuste.status_modulo)}\".",
                    "ajuste": _fmt_ajuste(ajuste)})


@logistica_inventario_bp.route("/api/logistica/inventario-ajustes/<int:ajuste_id>/pular-etapa", methods=["POST"])
@permission_required_any(PERMISSION_VALIDACAO, PERMISSION_FINANCE, PERMISSION_FISCAL, PERMISSION_PULAR_ETAPA)
def api_pular_etapa_ajuste(ajuste_id):
    """"Pular Etapa" - avanço SEM validação nenhuma pra próxima etapa do
    ajuste, reservado pra casos excepcionais. Exige permissão extra de
    gerência (PAGE_LOGISTICA_INVENTARIO_PULAR_ETAPA), além do acesso normal
    ao módulo."""
    if not has_permission(PERMISSION_PULAR_ETAPA):
        return jsonify({"error": "Você não tem permissão pra usar o Pular Etapa - fale com a gerência."}), 403
    ajuste = LogisticaInventarioAjuste.query.get(ajuste_id)
    if not ajuste:
        return jsonify({"error": "Ajuste não encontrado."}), 404
    usuario = session.get("username", "desconhecido")
    try:
        ajuste = ajuste_svc.pular_etapa(ajuste, usuario)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": f"Etapa avançada para {ajuste.status_modulo}.", "ajuste": _fmt_ajuste(ajuste)})


# ── Analise de Causa Raiz (fila separada, nao bloqueia Finance/Fiscal) ────
@logistica_inventario_bp.route("/logistica/inventario/analise-causa")
@permission_required_any(*PERMISSOES_ANALISE_CAUSA)
def inventario_analise_causa_page():
    return _render_inventario("analise")


@logistica_inventario_bp.route("/api/logistica/inventario-analise-causa", methods=["GET"])
@permission_required_any(*PERMISSOES_ANALISE_CAUSA)
def api_listar_analise_causa():
    status = request.args.get("status") or None
    analises = ajuste_svc.listar_analises_causa(status=status)
    return jsonify({"analises": [_fmt_analise_causa(a) for a in analises]})


@logistica_inventario_bp.route("/api/logistica/inventario-analise-causa/<int:analise_id>/preencher", methods=["POST"])
@permission_required_any(*PERMISSOES_ANALISE_CAUSA)
def api_preencher_analise_causa(analise_id):
    analise = db.session.get(LogisticaInventarioAnaliseCausa, analise_id)
    if not analise:
        return jsonify({"error": "Análise não encontrada."}), 404
    payload = request.get_json(silent=True) or {}
    try:
        analise = ajuste_svc.preencher_analise_causa(analise, payload.get("motivo"), session.get("username", "desconhecido"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": "Análise de causa raiz registrada.", "analise": _fmt_analise_causa(analise)})


# ===================================================================
# Controle de Chapas
# ===================================================================
_FATOR_PESO_KG = {
    "KG": 1.0, "KGM": 1.0,
    "T": 1000.0, "TO": 1000.0, "TON": 1000.0, "TONELADA": 1000.0, "TONELADAS": 1000.0,
}

# Densidades (g/cm3) - mesmas famílias da calculadora Vimetal.
CHAPA_DENSIDADES = {
    "aco_carbono": 7.85, "inox": 8.00, "aluminio": 2.71,
    "cobre": 8.96, "latao": 8.53, "bronze": 8.80,
}


# Diferença aceitável entre peso calculado (peso/peça × UND) e o peso recebido.
CHAPA_TOLERANCIA_PCT = 5.0
# Lote vai pro histórico (zerados) quando o que sobra pelas baixas é menor que
# este % do peso da NF - diferença entre peso da NF e peso real baixado.
CHAPA_LOTE_ZERADO_PCT = 1.0


def _chapa_kg_do_item(item) -> float:
    """Peso da NF em KG (a NF de chapa vem em KG ou T; T converte para KG)."""
    unidade = re.sub(r"[^A-Z]", "", str(item.unidade_comercial or "").upper())
    return float(item.qtd_real or 0) * _FATOR_PESO_KG.get(unidade, 1.0)


def _chapa_buscar_entradas(itens) -> list[dict]:
    try:
        from ..services.erp_lancamento_service import buscar_entradas_chapa_lote
        return buscar_entradas_chapa_lote(itens) or []
    except Exception:
        return []


def _chapa_lotes_por_item(itens, entradas=None) -> dict[int, str]:
    """Best-effort: mapa item_id -> lote (do GRV). Fallback fica com a AR."""
    if entradas is None:
        entradas = _chapa_buscar_entradas(itens)
    # O GRV tem um lote por LINHA (NF 71663: 00549 nos lotes -1 a -5). Guardar
    # um lote por (NF, código) dava o último lote a todas as linhas do código.
    # Cada linha do GRV entra numa lista por (NF, código/descrição) - o mesmo
    # objeto nas duas chaves, pra que usar por uma chave valha pra outra.
    linhas: dict[tuple[str, str], list[dict]] = {}
    vistas: set[tuple[str, str, str]] = set()
    for entrada in entradas:
        nota = str(entrada.get("numero_nota") or "").strip()
        for it in entrada.get("itens") or []:
            lote = str(it.get("lote") or "").strip()
            if not lote:
                continue
            identidade = (nota, lote, _normalizar_busca(it.get("cod_interno")))
            if identidade in vistas:
                continue
            vistas.add(identidade)
            try:
                qtd = float(it.get("quantidade") or 0)
            except (TypeError, ValueError):
                qtd = 0.0
            linha = {"lote": lote, "qtd": qtd, "usada": False}
            for campo in (it.get("cod_interno"), it.get("descricao")):
                chave = _normalizar_busca(campo)
                if chave:
                    linhas.setdefault((nota, chave), []).append(linha)
    saida: dict[int, str] = {}
    # Ordem de id: com quantidades iguais (dois 1,35 t), a primeira linha da NF
    # fica com o primeiro lote - determinístico entre recargas.
    for item in sorted(itens, key=lambda i: i.id):
        nota = str(item.numero_nota or "").strip()
        qtd = float(item.qtd_real or 0)
        for campo in (item.codigo_grv, item.codigo, item.descricao):
            candidatas = linhas.get((nota, _normalizar_busca(campo))) or []
            if not candidatas:
                continue
            livres = [l for l in candidatas if not l["usada"]] or candidatas
            linha = next((l for l in livres if abs(l["qtd"] - qtd) < 1e-6), livres[0])
            linha["usada"] = True
            saida[item.id] = linha["lote"]
            break
    return saida


def _chapa_codnorm(c) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(c or "").upper())


def _chapa_montar_lotes(itens, entradas) -> list[dict] | None:
    """Um registro por LOTE do GRV, com as linhas do XML (Sync) penduradas nele.

    O GRV é a fonte do código, do lote e do peso que entrou no lote
    (tcom_aux_loteserie.qtde_movimentada, em unidade de estoque). O Sync só
    traz o que o GRV não tem: UND contada, conferente e cálculo de peso.
    Antes a tela partia do XML e adivinhava o lote, o que dava peso do XML
    (1.350 no lugar de 1.345), lote repetido e NF de N linhas lançada em 1
    linha no GRV aparecendo como dois materiais.

    Devolve None se a bridge não trouxe os campos de lote (fora do ar ou ainda
    não atualizada): aí a rota usa a montagem antiga.
    """
    if not any("lote_qtde_movimentada" in it for e in entradas for it in (e.get("itens") or [])):
        return None

    # Linhas do GRV por NF. A consulta devolve uma linha por lote e a mesma
    # entrada vem repetida quando pedida por mais de uma linha do XML.
    linhas_por_nota: dict[str, dict[str, dict]] = {}
    lotes_vistos: set[tuple[str, str, str]] = set()
    for entrada in entradas:
        nota = str(entrada.get("numero_nota") or "").strip()
        for it in entrada.get("itens") or []:
            chave_linha = str(it.get("guid_linha") or it.get("numero_item") or "")
            lote = str(it.get("lote") or "").strip()
            if not lote or (nota, chave_linha, lote) in lotes_vistos:
                continue
            lotes_vistos.add((nota, chave_linha, lote))
            linha = linhas_por_nota.setdefault(nota, {}).setdefault(chave_linha, {
                "codigo": str(it.get("cod_interno") or "").strip(),
                "descricao": str(it.get("descricao") or "").strip(),
                "chaves": {_chapa_codnorm(it.get("cod_interno")), _chapa_codnorm(it.get("codigo_na_fabrica"))} - {""},
                "qtd_compra": float(it.get("quantidade") or 0),
                "ar": str(entrada.get("codigo_lancamento") or entrada.get("numero_ar") or "").strip(),
                "dt_lancamento": entrada.get("dt_lancamento"),
                "usuario_grv": str(it.get("usuario_lancamento") or "").strip(),
                "lotes": [], "itens": [],
            })
            fator = _FATOR_PESO_KG.get(re.sub(r"[^A-Z]", "", str(it.get("unidade_estoque") or "KG").upper()), 1.0)
            qtd_lote = it.get("lote_qtde_movimentada")
            if not qtd_lote:
                # Lote sem quantidade própria: vale o total da linha em unidade de estoque.
                qtd_lote = it.get("qtde_estoque") or 0
            linha["lotes"].append({"lote": lote, "kg": float(qtd_lote) * fator})

    # Liga cada linha do XML a uma linha do GRV da mesma NF. item.codigo é o
    # código do fornecedor (= codigo_na_fabrica) ou o código GRV já aplicado
    # pela sincronização com o GRV; codigo_grv fica por último porque o
    # pareamento com o pedido de compra já o gravou errado (NF 71663).
    # Quantidade igual desempata linhas do mesmo código (dois lotes de 1,35 t);
    # sem quantidade igual, várias linhas do XML podem cair numa só do GRV.
    orfaos = []
    for item in sorted(itens, key=lambda i: i.id):
        linhas = list((linhas_por_nota.get(str(item.numero_nota or "").strip()) or {}).values())
        qtd = float(item.qtd_real or 0)
        escolhida = None
        for campo in (item.codigo, item.codigo_grv):
            chave = _chapa_codnorm(campo)
            candidatas = [l for l in linhas if chave and chave in l["chaves"]]
            if not candidatas:
                continue
            ordem = sorted(candidatas, key=lambda l: (abs(l["qtd_compra"] - qtd) >= 1e-6, bool(l["itens"])))
            escolhida = ordem[0]
            break
        if escolhida is None:
            orfaos.append(item)
        else:
            escolhida["itens"].append(item)

    lotes = []
    for nota, linhas in linhas_por_nota.items():
        for linha in linhas.values():
            if not linha["itens"]:
                continue  # só entra o que o conferente marcou como chapa
            for n, lote in enumerate(linha["lotes"]):
                lotes.append({
                    "codigo": linha["codigo"], "descricao": linha["descricao"], "numero_nota": nota,
                    "ar": linha["ar"], "lote": lote["lote"], "kg": lote["kg"], "fonte": "grv",
                    "dt_lancamento": linha["dt_lancamento"], "usuario_grv": linha["usuario_grv"],
                    # Linha com mais de um lote: UND e cálculo ficam no primeiro.
                    "itens": linha["itens"] if n == 0 else [],
                })
    for item in orfaos:
        lotes.append({
            "codigo": item.codigo_grv or item.codigo, "descricao": item.descricao,
            "numero_nota": item.numero_nota, "ar": item.numero_lancamento or "",
            "lote": item.numero_lancamento or "", "kg": _chapa_kg_do_item(item),
            "fonte": "xml", "itens": [item],
        })
    return lotes


def _chapa_serializar_calculo(calc: ChapaCalculo | None) -> dict:
    if not calc:
        return {"material": "", "formato": "", "dimensoes": None, "peso_por_peca": None, "calculo_id": None,
                "atualizado_por": "", "atualizado_em": None}
    try:
        dimensoes = json.loads(calc.dimensoes) if calc.dimensoes else None
    except Exception:
        dimensoes = None
    return {
        "material": calc.material or "",
        "formato": calc.formato or "",
        "dimensoes": dimensoes,
        "peso_por_peca": calc.peso_por_peca,
        "calculo_id": calc.id,
        "atualizado_por": calc.atualizado_por or calc.criado_por or "",
        "atualizado_em": calc.atualizado_em.isoformat() if calc.atualizado_em else None,
    }


@logistica_inventario_bp.route("/logistica/estoque/chapas")
@permission_required(PERMISSION)
def estoque_chapas_page():
    return render_template(
        "logistica_estoque_chapas.html",
        user=session["username"],
        user_role=session.get("role", ""),
        pode_excluir_chapas=is_admin_session(),
        tolerancia_pct=CHAPA_TOLERANCIA_PCT,
    )


@logistica_inventario_bp.route("/api/logistica/chapas", methods=["GET"])
@permission_required(PERMISSION)
def api_chapas_listar():
    termo = _normalizar_busca(request.args.get("q"))
    # Chapas = itens que passaram pela conferência cega marcados como chapa
    # (o conferente selecionou "é chapa" e informou a UND -> qtd_chapas_und) E
    # que estão LANÇADOS no Sync. Ao estornar o lançamento/conferência, o item
    # sai daqui automaticamente (deixa de estar "Lançado") e só volta ao ser
    # lançado de novo.
    itens = (
        ItemNota.query
        .filter(ItemNota.qtd_chapas_und.isnot(None))
        .filter(ItemNota.qtd_chapas_und > 0)
        .filter(ItemNota.status == "Lançado")
        .filter(~db.session.query(ChapaControleExclusao.id).filter(
            ChapaControleExclusao.item_nota_id == ItemNota.id).exists())
        .order_by(ItemNota.id.desc())
        .all()
    )
    calc_por_item = {c.item_nota_id: c for c in ChapaCalculo.query.all() if c.item_nota_id is not None}
    entradas = _chapa_buscar_entradas(itens)
    lotes = _chapa_montar_lotes(itens, entradas)
    if lotes is None:
        # Bridge fora ou sem os campos de lote: uma linha por item do XML, como antes.
        lote_por_item = _chapa_lotes_por_item(itens, entradas)
        lotes = [{
            "codigo": i.codigo_grv or i.codigo, "descricao": i.descricao, "numero_nota": i.numero_nota,
            "ar": i.numero_lancamento or "", "lote": lote_por_item.get(i.id) or i.numero_lancamento or "",
            "kg": _chapa_kg_do_item(i), "fonte": "xml", "itens": [i],
        } for i in itens]
    fonte_grv = any(l["fonte"] == "grv" for l in lotes)
    correcoes = {(c.numero_nota, _chapa_codnorm(c.codigo), c.lote_original): c.lote_corrigido
                 for c in ChapaLoteCorrecao.query.all()}
    for lt in lotes:
        lt["lote_original"] = lt["lote"]
        lt["lote"] = correcoes.get((str(lt["numero_nota"] or ""), _chapa_codnorm(lt["codigo"]), lt["lote"]), lt["lote"])

    # Saldo/saída/reservado por LOTE (best-effort do GRV; vazio se a bridge não responder).
    try:
        from ..services.erp_estoque_service import buscar_saldo_chapa_por_lote
        saldo_info = buscar_saldo_chapa_por_lote([l["codigo"] for l in lotes])
    except Exception:
        saldo_info = {"por_lote": [], "por_codigo": {}, "fontes": {}}

    _codnorm = _chapa_codnorm

    # Saída/reservado SÓ por lote exato. Nada de distribuir o total do código
    # (isso somava o histórico inteiro do GRV num lote novo e zerava ele).
    por_lote = {}
    for r in saldo_info.get("por_lote") or []:
        chave = (_codnorm(r.get("codigo")), str(r.get("lote") or "").strip())
        por_lote[chave] = {"kg_saida": float(r.get("kg_saida") or 0), "kg_reservado": float(r.get("kg_reservado") or 0)}

    # Saldo REAL por código (GRV, depósito principal). É a informação básica:
    # em estoque / reservado / disponível de verdade. A baixa já vem refletida
    # aqui (o GRV decrementa o saldo), então não recalculamos nada por fora.
    saldo_cod = {_codnorm(c): v for c, v in (saldo_info.get("saldo_codigo") or {}).items()}
    reservas_os_map = {_codnorm(c): (lst or []) for c, lst in (saldo_info.get("reservas_os") or {}).items()}

    linhas = []
    for lt in lotes:
        do_lote = lt["itens"]
        # Principal = a linha do XML que carrega o cálculo (e recebe as ações);
        # as demais só somam UND. Lote extra de uma linha do GRV não tem nenhuma.
        principal = next((i for i in do_lote if i.id in calc_por_item), do_lote[0] if do_lote else None)
        calc = calc_por_item.get(principal.id) if principal else None
        und = sum(float(i.qtd_chapas_und or 0) for i in do_lote)
        info = por_lote.get((_codnorm(lt["codigo"]), str(lt["lote"]).strip()), {})
        linhas.append({
            "item_id": principal.id if principal else None,
            "itens_ids": [i.id for i in do_lote],
            "und_outros": und - float(principal.qtd_chapas_und or 0) if principal else 0.0,
            "fonte": lt["fonte"],
            "numero_nota": lt["numero_nota"], "codigo": lt["codigo"],
            "codigo_norm": _codnorm(lt["codigo"]), "descricao": lt["descricao"],
            "fornecedor": (principal.fornecedor if principal else "") or "", "ar": lt["ar"],
            "lote": lt["lote"], "lote_original": lt["lote_original"],
            "dt_lancamento": lt.get("dt_lancamento"), "usuario_grv": lt.get("usuario_grv") or "",
            "conferente": ", ".join(dict.fromkeys(i.usuario_conferencia for i in do_lote if i.usuario_conferencia)),
            "unidade_nf": (principal.unidade_comercial if principal else "") or "",
            "kg_nf": lt["kg"], "und": und,
            "peso": float(calc.peso_por_peca) if (calc and calc.peso_por_peca) else None,
            "kg_saida": info.get("kg_saida", 0.0), "kg_reservado": info.get("kg_reservado", 0.0),
            **_chapa_serializar_calculo(calc),
        })

    itens_out = []
    for l in linhas:
        kg_nf = l["kg_nf"]; und = l["und"]; peso = l["peso"]
        real_cod = saldo_cod.get(l["codigo_norm"])
        kg_saida = float(l.get("kg_saida") or 0)
        kg_res = float(l.get("kg_reservado") or 0)
        kg_saldo = max(kg_nf - kg_saida, 0.0)
        kg_disp = max(kg_saldo - kg_res, 0.0)
        peso_calc_total = (peso * und) if (peso and und > 0) else None
        pct_diff = ((peso_calc_total - kg_nf) / kg_nf * 100.0) if (peso_calc_total is not None and kg_nf > 0) else None
        # nº de chapas = UND informada menos as baixadas (kg que saiu ÷ peso da peça).
        chapas_baixadas = (kg_saida / peso) if peso else None
        chapas_estoque = max(und - chapas_baixadas, 0.0) if chapas_baixadas is not None else None
        chapas_reservadas = (kg_res / peso) if peso else None
        chapas_disp = max(chapas_estoque - chapas_reservadas, 0.0) if (chapas_estoque is not None and chapas_reservadas is not None) else None
        # Histórico = o código não tem mais saldo real no GRV (tudo consumido)
        # OU este lote foi consumido: um lote antigo zerado não pode ficar na
        # lista só porque outro lote do mesmo código ainda tem saldo. As baixas
        # nunca somam o peso exato da NF, daí a sobra tolerada. Sem dado do GRV
        # (bridge fora) kg_saida é 0 e mantém em estoque (nunca falso-histórico).
        codigo_zerado = real_cod is not None and float(real_cod.get("qtde_total") or 0) <= 0.0001
        lote_zerado = kg_nf > 0 and kg_saida > 0 and kg_saldo <= kg_nf * CHAPA_LOTE_ZERADO_PCT / 100.0
        historico = bool(codigo_zerado or lote_zerado)
        out = {
            "item_id": l["item_id"], "itens_ids": l["itens_ids"], "und_outros": l["und_outros"],
            "fonte": l["fonte"], "numero_nota": l["numero_nota"], "codigo": l["codigo"],
            "descricao": l["descricao"], "fornecedor": l["fornecedor"], "ar": l["ar"],
            "lote": l["lote"], "lote_original": l["lote_original"],
            "dt_lancamento": l["dt_lancamento"], "usuario_grv": l["usuario_grv"],
            "conferente": l["conferente"], "unidade_nf": l["unidade_nf"],
            "kg_nf": kg_nf, "und": und,
            "kg_saida": round(kg_saida, 2), "kg_saldo": round(kg_saldo, 2),
            "kg_reservado": round(kg_res, 2), "kg_disponivel": round(kg_disp, 2),
            "chapas_em_estoque": chapas_estoque,
            "chapas_baixadas": chapas_baixadas,
            "chapas_reservadas": chapas_reservadas,
            "chapas_disponiveis": chapas_disp,
            "peso_calculado_total": peso_calc_total, "pct_diferenca": pct_diff,
            "historico": historico,
            "material": l.get("material", ""), "formato": l.get("formato", ""),
            "dimensoes": l.get("dimensoes"), "peso_por_peca": l.get("peso_por_peca"),
            "calculo_id": l.get("calculo_id"), "atualizado_por": l.get("atualizado_por", ""),
            "atualizado_em": l.get("atualizado_em"),
        }
        if termo:
            alvo = _normalizar_busca(" ".join(str(v) for v in [
                out["codigo"], out["descricao"], out["lote"], out["lote_original"],
                out["numero_nota"], out["ar"], out["fornecedor"], out["conferente"],
            ]))
            if termo not in alvo:
                continue
        itens_out.append(out)

    # Saldo real e reservas por OS agrupados por código (pro cabeçalho do item).
    saldo_codigo_out = {}
    reservas_os_out = {}
    for l in itens_out:
        cn = _codnorm(l["codigo"])
        r = saldo_cod.get(cn)
        if r is not None and l["codigo"] not in saldo_codigo_out:
            saldo_codigo_out[l["codigo"]] = {
                "em_estoque_kg": round(float(r.get("qtde_total") or 0), 2),
                "reservado_kg": round(float(r.get("qtde_reservada") or 0), 2),
                "disponivel_kg": round(float(r.get("qtde_disponivel") or 0), 2),
                "unidade": r.get("unidade") or "KG",
                "terceiro": bool(r.get("terceiro")),
                "cliente": r.get("cliente") or "",
            }
        ros = reservas_os_map.get(cn)
        if ros and l["codigo"] not in reservas_os_out:
            reservas_os_out[l["codigo"]] = ros

    ativos = [l for l in itens_out if not l["historico"]]
    codigos_ativos = {l["codigo"] for l in ativos}
    if saldo_codigo_out:
        total_estoque_kg = round(sum(saldo_codigo_out.get(c, {}).get("em_estoque_kg", 0.0) for c in codigos_ativos), 2)
        total_reservado_kg = round(sum(saldo_codigo_out.get(c, {}).get("reservado_kg", 0.0) for c in codigos_ativos), 2)
        total_disponivel_kg = round(sum(saldo_codigo_out.get(c, {}).get("disponivel_kg", 0.0) for c in codigos_ativos), 2)
    else:
        total_estoque_kg = round(sum(l["kg_saldo"] for l in ativos), 2)
        total_reservado_kg = round(sum(l["kg_reservado"] for l in ativos), 2)
        total_disponivel_kg = round(sum(l["kg_disponivel"] for l in ativos), 2)
    resumo = {
        "chapas": len(ativos),
        "codigos": len(codigos_ativos),
        "total_kg": total_estoque_kg,
        "reservado_kg": total_reservado_kg,
        "disponivel_kg": total_disponivel_kg,
        "com_divergencia": sum(1 for l in itens_out if l["pct_diferenca"] is not None and abs(l["pct_diferenca"]) > CHAPA_TOLERANCIA_PCT),
    }
    return jsonify({
        "resumo": resumo, "densidades": CHAPA_DENSIDADES,
        "itens": itens_out, "saldo_codigo": saldo_codigo_out,
        "reservas_os": reservas_os_out, "fontes": saldo_info.get("fontes") or {},
        "lotes_do_grv": fonte_grv,
    })


@logistica_inventario_bp.route("/api/logistica/chapas/diagnostico", methods=["GET"])
@permission_required(PERMISSION)
def api_chapas_diagnostico():
    """Diagnóstico saída->lote / reservas-OS no GRV. Abrir logado, ex.:
    /api/logistica/chapas/diagnostico?saida=54087&codigo=19-01-00564"""
    saida = (request.args.get("saida") or "").strip()
    codigo = (request.args.get("codigo") or "").strip()
    from ..services.erp_estoque_service import diagnosticar_chapa_lote
    return jsonify(diagnosticar_chapa_lote(saida, codigo))


@logistica_inventario_bp.route('/api/logistica/chapas/<int:item_id>', methods=['DELETE'])
@roles_required('Admin')
def api_chapas_excluir(item_id):
    dados = request.get_json(silent=True)
    if not isinstance(dados, dict) or dados.get('confirmacao_item_id') != item_id:
        return jsonify(error='Confirme o item que deseja excluir do controle de chapas.'), 400
    item = ItemNota.query.filter_by(id=item_id).with_for_update().first()
    if not item:
        return jsonify(error='Item não encontrado.'), 404
    if not item.qtd_chapas_und or item.qtd_chapas_und <= 0:
        return jsonify(error='Este item não faz parte do controle de chapas.'), 409
    if not ChapaControleExclusao.query.filter_by(item_nota_id=item.id).first():
        db.session.add(ChapaControleExclusao(item_nota_id=item.id, usuario=session['username']))
        from ..services.chapa_auditoria_service import registrar
        registrar(item, 'Exclusão do controle', session['username'],
                  {'no_controle': True, 'und': item.qtd_chapas_und, 'kg_nf': _chapa_kg_do_item(item)},
                  {'no_controle': False})
    db.session.commit()
    return jsonify(sucesso=True, message='Item excluído do controle de chapas.')


@logistica_inventario_bp.route('/api/logistica/chapas/<int:item_id>/und', methods=['PATCH'])
@roles_required('Admin')
def api_chapas_alterar_und(item_id):
    # Grava no mesmo campo que o conferente preenche (ItemNota.qtd_chapas_und):
    # a conferência de recebimento passa a mostrar o valor corrigido sem cópia.
    dados = request.get_json(silent=True) or {}
    try:
        und = float(str(dados.get('und') or '').replace(',', '.'))
    except ValueError:
        und = 0.0
    motivo = str(dados.get('motivo') or '').strip()[:300]
    if not und > 0:
        return jsonify(error='Informe uma quantidade de chapas maior que zero.'), 400
    if not motivo:
        return jsonify(error='Informe o motivo da alteração.'), 400
    item = ItemNota.query.filter_by(id=item_id).with_for_update().first()
    if not item:
        return jsonify(error='Item não encontrado.'), 404
    if not item.qtd_chapas_und or item.qtd_chapas_und <= 0:
        return jsonify(error='Este item não faz parte do controle de chapas.'), 409
    anterior = item.qtd_chapas_und
    if anterior != und:
        from ..services.chapa_auditoria_service import registrar
        item.qtd_chapas_und = und
        registrar(item, 'Unidades alteradas no controle', session['username'],
                  {'und': anterior}, {'und': und, 'motivo': motivo})
    db.session.commit()
    return jsonify(sucesso=True, und=und)


@logistica_inventario_bp.route('/api/logistica/chapas/movimentos', methods=['GET'])
@permission_required(PERMISSION)
def api_chapas_movimentos():
    codigo = str(request.args.get('codigo') or '').strip()
    lote = str(request.args.get('lote') or '').strip()
    if not codigo or not lote:
        return jsonify(error='Informe código e lote.'), 400
    from ..services.erp_estoque_service import buscar_movimentos_chapa_lote
    return jsonify(buscar_movimentos_chapa_lote(codigo, lote))


@logistica_inventario_bp.route('/api/logistica/chapas/lote', methods=['PUT'])
@roles_required('Admin')
def api_chapas_corrigir_lote():
    """Corrige o nº do lote na tela (só no Sync). Lote vazio ou igual ao do GRV desfaz."""
    dados = request.get_json(silent=True) or {}
    nota = str(dados.get('numero_nota') or '').strip()[:20]
    codigo = str(dados.get('codigo') or '').strip()[:120]
    original = str(dados.get('lote_original') or '').strip()[:100]
    novo = str(dados.get('lote') or '').strip()[:100] or original
    motivo = str(dados.get('motivo') or '').strip()[:300]
    if not nota or not codigo or not original:
        return jsonify(error='Lote não identificado. Recarregue a tela e tente de novo.'), 400
    if not motivo:
        return jsonify(error='Informe o motivo da correção.'), 400
    # A auditoria é por linha da NF; o lote precisa ter uma no Sync (a principal).
    item = db.session.get(ItemNota, dados.get('item_id')) if isinstance(dados.get('item_id'), int) else None
    if not item or str(item.numero_nota or '').strip() != nota:
        return jsonify(error='Item não encontrado para este lote.'), 404
    correcao = ChapaLoteCorrecao.query.filter_by(numero_nota=nota, codigo=codigo, lote_original=original).first()
    anterior = correcao.lote_corrigido if correcao else original
    if novo == anterior:
        return jsonify(sucesso=True, lote=novo)
    if novo == original:
        db.session.delete(correcao)
    elif correcao:
        correcao.lote_corrigido = novo
        correcao.usuario = session['username']
    else:
        db.session.add(ChapaLoteCorrecao(numero_nota=nota, codigo=codigo, lote_original=original,
                                         lote_corrigido=novo, usuario=session['username']))
    from ..services.chapa_auditoria_service import registrar
    registrar(item, 'Lote corrigido', session['username'],
              {'lote': anterior}, {'lote': novo, 'lote_grv': original, 'motivo': motivo})
    db.session.commit()
    return jsonify(sucesso=True, lote=novo)


@logistica_inventario_bp.route("/api/logistica/chapas/calculo", methods=["POST"])
@permission_required(PERMISSION)
def api_chapas_salvar_calculo():
    from ..services.chapa_auditoria_service import registrar, estado_calculo
    data = request.get_json(silent=True) or {}
    try:
        item_id = int(data.get("item_id"))
    except (TypeError, ValueError):
        return jsonify({"error": "Item inválido."}), 400

    item = ItemNota.query.get(item_id)
    if not item:
        return jsonify({"error": "Item não encontrado."}), 404

    material = str(data.get("material") or "").strip()[:40]
    formato = str(data.get("formato") or "").strip()[:40]
    dimensoes = data.get("dimensoes") if isinstance(data.get("dimensoes"), dict) else {}
    try:
        peso_por_peca = float(data.get("peso_por_peca"))
    except (TypeError, ValueError):
        return jsonify({"error": "Peso por peça inválido."}), 400
    if not math.isfinite(peso_por_peca) or peso_por_peca <= 0:
        return jsonify({"error": "Peso por peça deve ser maior que zero."}), 400

    usuario = session.get("username", "desconhecido")
    dimensoes_json = json.dumps(dimensoes, ensure_ascii=False)

    calc = ChapaCalculo.query.filter_by(numero_nota=item.numero_nota, item_nota_id=item.id).first()
    estado_anterior = _chapa_serializar_calculo(calc) if calc else None
    auditoria_anterior = estado_calculo(calc)
    if not calc:
        calc = ChapaCalculo(
            numero_nota=item.numero_nota,
            item_nota_id=item.id,
            codigo=item.codigo_grv or item.codigo,
            criado_por=usuario,
        )
        db.session.add(calc)
    calc.material = material
    calc.formato = formato
    calc.dimensoes = dimensoes_json
    calc.peso_por_peca = peso_por_peca
    calc.atualizado_por = usuario
    calc.atualizado_em = agora_br()
    db.session.flush()

    db.session.add(ChapaCalculoLog(
        chapa_calculo_id=calc.id,
        alterado_por=usuario,
        dados_anteriores=json.dumps(estado_anterior, ensure_ascii=False) if estado_anterior else "",
        dados_novos=json.dumps(_chapa_serializar_calculo(calc), ensure_ascii=False),
    ))
    registrar(item, 'Cálculo criado' if auditoria_anterior is None else 'Cálculo alterado',
              usuario, auditoria_anterior, estado_calculo(calc))
    db.session.commit()

    kg_nf = _chapa_kg_do_item(item)
    und = float(item.qtd_chapas_und or 0)
    peso_total = peso_por_peca * und if und > 0 else None
    pct = ((peso_total - kg_nf) / kg_nf * 100.0) if (peso_total is not None and kg_nf > 0) else None
    return jsonify({
        "message": "Cálculo salvo.",
        "calculo_id": calc.id,
        "peso_calculado_total": peso_total,
        "pct_diferenca": pct,
    })


@logistica_inventario_bp.route("/api/logistica/chapas/calculo/<int:calculo_id>/logs", methods=["GET"])
@permission_required(PERMISSION)
def api_chapas_calculo_logs(calculo_id):
    calc = ChapaCalculo.query.get(calculo_id)
    if not calc:
        return jsonify({"logs": []})
    logs = (
        ChapaCalculoLog.query
        .filter_by(chapa_calculo_id=calculo_id)
        .order_by(ChapaCalculoLog.alterado_em.desc(), ChapaCalculoLog.id.desc())
        .all()
    )
    def _parse(txt):
        try:
            return json.loads(txt) if txt else None
        except Exception:
            return None
    return jsonify({
        "logs": [
            {
                "alterado_por": lg.alterado_por or "",
                "alterado_em": lg.alterado_em.strftime("%d/%m/%Y %H:%M") if lg.alterado_em else "",
                "antes": _parse(lg.dados_anteriores),
                "depois": _parse(lg.dados_novos),
            }
            for lg in logs
        ]
    })


@logistica_inventario_bp.route('/api/logistica/chapas/auditoria', methods=['GET'])
@permission_required(PERMISSION)
def api_chapas_auditoria():
    from sqlalchemy import or_
    query = ChapaAuditoria.query
    termo = str(request.args.get('q') or '').strip()[:100]
    if termo:
        query = query.filter(or_(*[campo.contains(termo, autoescape=True) for campo in (
            ChapaAuditoria.numero_nota, ChapaAuditoria.codigo, ChapaAuditoria.descricao,
            ChapaAuditoria.ar, ChapaAuditoria.usuario, ChapaAuditoria.acao)]))
    item_id = request.args.get('item_id', type=int)
    if item_id is not None:
        query = query.filter_by(item_nota_id=item_id)
    pagina = max(1, request.args.get('pagina', 1, type=int))
    total = query.count()
    logs = query.order_by(ChapaAuditoria.criado_em.desc(), ChapaAuditoria.id.desc()).offset((pagina-1)*40).limit(40).all()
    return jsonify(total=total, pagina=pagina, logs=[dict(
        id=log.id, item_id=log.item_nota_id, nf=log.numero_nota,
        codigo=log.codigo, descricao=log.descricao, ar=log.ar,
        acao=log.acao, usuario=log.usuario, data=log.criado_em.isoformat(),
        antes=log.antes, depois=log.depois) for log in logs])
