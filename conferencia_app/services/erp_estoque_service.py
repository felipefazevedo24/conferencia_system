"""Consulta o saldo de estoque do GRV via API bridge do ERP.

Usado para comparar o inventario fisico feito pela Logistica (Modulo de
Inventario) com o saldo que o GRV tem registrado. A consulta acontece uma
unica vez, no servidor, logo apos salvar cada contagem (Novo Inventario) -
o resultado e' gravado como snapshot no proprio registro
(LogisticaInventarioInicial.qtde_grv_no_momento) e e' isso que a tela de
consulta/revisao exibe depois, nunca uma nova consulta em tempo real. O
usuario que esta contando nunca ve esse valor na hora (mesma logica da
conferencia cega usada no resto do sistema) - ele so aparece depois, na
tela de consulta, como o saldo que o GRV tinha NAQUELE momento."""
from __future__ import annotations

import os
import re
import time
from typing import Any
from urllib.parse import quote

import requests
from flask import current_app

_CACHE: dict[str, Any] = {"dados": None, "expira_em": 0.0}
_CACHE_TTL_SEGUNDOS = 300
_KARDEX_CACHE_TTL_SEGUNDOS = 900
# Reserva e OC em aberto mudam ao longo do dia: mesmo prazo do saldo (_CACHE),
# e o "Atualizar" da tela forca a consulta.
_RESERVAS_OC_CACHE_TTL_SEGUNDOS = 300
# Consumo, reservas e OCs ficam em cache POR CODIGO. A tela de estoque filtra a
# lista a cada busca; com a chave sendo a lista inteira o cache nunca repetia
# e toda tecla digitada virava consulta nova no ERP.
_POR_CODIGO_CACHE: dict[tuple, tuple[float, Any]] = {}
# Historico mensal desde 2019: muda devagar e a consulta e' pesada. Uma vez
# por dia basta (o "Atualizar" da tela nao forca esta).
_PLANEJAMENTO_CACHE: dict[str, Any] = {}
_PLANEJAMENTO_CACHE_TTL_SEGUNDOS = 12 * 3600


def _bridge_config() -> dict[str, Any]:
    app = current_app._get_current_object()
    api_url = (
        os.environ.get("ERP_LANCAMENTO_API_URL")
        or app.config.get("ERP_LANCAMENTO_API_URL")
        or ""
    )
    api_token = (
        os.environ.get("ERP_LANCAMENTO_API_TOKEN")
        or app.config.get("ERP_LANCAMENTO_API_TOKEN")
        or ""
    )
    try:
        timeout = int(
            os.environ.get("ERP_LANCAMENTO_API_TIMEOUT")
            or app.config.get("ERP_LANCAMENTO_API_TIMEOUT")
            or 30
        )
    except (TypeError, ValueError):
        timeout = 30
    return {
        "api_url": str(api_url or "").strip().rstrip("/"),
        "api_token": str(api_token or ""),
        "timeout": timeout,
    }


def _headers(cfg: dict[str, Any]) -> dict[str, str]:
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "ngrok-skip-browser-warning": "true",
        "User-Agent": "ColumbiaSync/Inventario-Estoque",
    }
    if cfg.get("api_token"):
        headers["Authorization"] = f"Bearer {cfg['api_token']}"
    return headers


def buscar_localizacao_produto_grv(codigo_interno: str) -> str:
    """Consulta direta, sem cache e inclusive para produtos sem saldo.

    Falhas viram ValueError com a causa real para o operador/suporte, em vez
    de um 502 genérico na tela de endereçamento."""
    if _em_treino():
        agregado = (_estoque_do_treino().get("por_codigo") or {}).get(str(codigo_interno or "").strip().upper()) or {}
        return ";".join(agregado.get("localizacoes") or [])
    cfg = _bridge_config()
    if not cfg["api_url"]:
        raise ValueError("Consulta ao GRV não configurada (ERP_LANCAMENTO_API_URL ausente).")
    try:
        empresa = int(current_app.config.get("ERP_ESTOQUE_PG_COMPANY") or 1)
    except (TypeError, ValueError):
        empresa = 1
    try:
        response = requests.post(
            f"{cfg['api_url']}/api/erp/produto-localizacao",
            json={"codigo_interno": codigo_interno, "empresa": empresa},
            headers=_headers(cfg), timeout=cfg["timeout"],
        )
    except requests.RequestException:
        raise ValueError("Bridge do ERP inacessível para consultar o endereço. Verifique se a bridge está no ar e tente novamente.")
    if response.status_code == 404:
        raise ValueError("Bridge do ERP desatualizada: falta o endpoint de localização. Atualize (git pull) e reinicie a bridge na VM.")
    if response.status_code == 401:
        raise ValueError("Bridge do ERP recusou o acesso (token). Confira o ERP_LANCAMENTO_API_TOKEN.")
    if response.status_code == 409:
        raise ValueError(f"SKU {codigo_interno} cadastrado mais de uma vez no ERP (empresa {empresa}). Regularize o cadastro no GRV antes de endereçar.")
    if response.status_code >= 400:
        raise ValueError(f"Consulta de endereço no GRV falhou (HTTP {response.status_code}). Tente novamente.")
    dados = response.json()
    if dados.get("sucesso") is not True or not dados.get("encontrado"):
        raise ValueError("SKU não encontrado no GRV ou consulta indisponível.")
    return str(dados.get("localizacao_estoque") or "")


def _em_treino() -> bool:
    from .. import treino
    return treino.ativo()


def _estoque_do_treino() -> dict[str, Any]:
    """Modo treino das trilhas da Bia: o "GRV" e' o espelho da base de
    treino (saldos ficticios da trilha). Nao passa pelo _CACHE, que e' o
    mesmo de quem esta' no sistema de verdade."""
    from . import estoque_espelho_service
    return estoque_espelho_service.carregar()


def buscar_estoque_grv(empresa: int = 1, forcar_atualizacao: bool = False) -> dict[str, Any]:
    """Retorna o saldo do GRV, cacheado por alguns minutos (a consulta traz
    o estoque inteiro de uma vez, entao nao vale a pena bater a cada request).

    Formato do retorno:
        {
            "por_local": {"CODIGO|LOCAL": item_bruto, ...},
            "por_codigo": {"CODIGO": {"qtde_total", "qtde_disponivel",
                "qtde_reservada", "unidade", "item", "localizacoes": [...]}},
        }
    """
    if _em_treino():
        return _estoque_do_treino()
    agora = time.monotonic()
    if not forcar_atualizacao and _CACHE["dados"] is not None and agora < _CACHE["expira_em"]:
        return _CACHE["dados"]

    cfg = _bridge_config()
    if not cfg["api_url"]:
        raise ValueError("ERP_LANCAMENTO_API_URL nao configurada para consultar estoque no GRV.")

    resp = requests.post(
        f"{cfg['api_url']}/api/erp/estoque",
        headers=_headers(cfg),
        json={"empresa": empresa},
        timeout=cfg["timeout"],
    )
    resp.raise_for_status()
    data = resp.json()
    if not isinstance(data, dict) or not data.get("sucesso"):
        raise RuntimeError(str((data or {}).get("erro") or "Resposta invalida da API de estoque."))

    resultado = _agregar_itens(data.get("itens") or [])
    _CACHE["dados"] = resultado
    _CACHE["expira_em"] = agora + _CACHE_TTL_SEGUNDOS
    return resultado


def buscar_estoque_produtos_grv(codigos: list[str], empresa: int = 1) -> dict[str, Any]:
    """Mesmo formato do buscar_estoque_grv, so' dos codigos pedidos e sempre
    na hora (sem cache): a contagem compara com o saldo do momento sem baixar
    o estoque inteiro. Bridge sem o endpoint levanta LookupError - quem chama
    cai no buscar_estoque_grv."""
    if _em_treino():
        return _estoque_do_treino()
    cfg = _bridge_config()
    if not cfg["api_url"]:
        raise ValueError("ERP_LANCAMENTO_API_URL nao configurada para consultar estoque no GRV.")
    resp = requests.post(
        f"{cfg['api_url']}/api/erp/estoque/produtos",
        headers=_headers(cfg),
        json={"empresa": empresa, "codigos": [str(c or "").strip().upper() for c in codigos]},
        timeout=cfg["timeout"],
    )
    if resp.status_code == 404:
        raise LookupError("Bridge sem /api/erp/estoque/produtos.")
    resp.raise_for_status()
    data = resp.json()
    if not isinstance(data, dict) or not data.get("sucesso"):
        raise RuntimeError(str((data or {}).get("erro") or "Resposta invalida da API de estoque."))
    return _agregar_itens(data.get("itens") or [])


def _agregar_itens(itens: list[dict[str, Any]]) -> dict[str, Any]:
    por_local: dict[str, Any] = {}
    por_codigo: dict[str, Any] = {}
    for item in itens:
        codigo = str(item.get("codigo_interno") or "").strip().upper()
        if not codigo:
            continue
        local = str(item.get("localizacao_estoque") or "").strip().upper()
        if local:
            por_local[f"{codigo}|{local}"] = item

        agregado = por_codigo.setdefault(codigo, {
            "qtde_total": 0.0,
            "qtde_disponivel": 0.0,
            "qtde_reservada": 0.0,
            "item": item.get("item") or "",
            "unidade": item.get("unidade") or "",
            "familia": item.get("familia") or "",
            "grupo": item.get("grupo") or "",
            # Bridge antiga nao manda: fica vazio e a tela mostra so' o codigo.
            "grupo_nome": item.get("grupo_nome") or "",
            "estoque_minimo": float(item.get("estoque_minimo") or 0),
            "lote_economico": float(item.get("lote_economico") or 0),
            # None = bridge antiga, que ainda nao manda o campo (nao da pra
            # afirmar que o item NAO controla lote).
            "tipo_controle": item.get("tipo_controle"),
            # None = bridge antiga, sem o campo: aí vale só a regra por família.
            "controla_estoque": item.get("controla_estoque"),
            # Custo fiscal do cadastro (valor do estoque, igual a contabilidade).
            # None = bridge antiga, sem o campo.
            "custo_fiscal": item.get("custo_fiscal"),
            # Custo medio do cadastro (tproduto.preco_custo) como veio, mesmo
            # com saldo 0 - o custo_medio abaixo fica None sem quantidade.
            "custo_cadastro": item.get("custo_medio"),
            "localizacoes": [],
            "_custo_total": 0.0,  # acumulador interno pra media ponderada - nao exposto
        })
        qtde_item = float(item.get("qtde_total") or 0)
        agregado["qtde_total"] += qtde_item
        agregado["qtde_disponivel"] += float(item.get("qtde_disponivel") or 0)
        agregado["qtde_reservada"] += float(item.get("qtde_reservada") or 0)
        agregado["_custo_total"] += float(item.get("custo_medio") or 0) * qtde_item
        if local:
            agregado["localizacoes"].append(local)

    # Custo medio ponderado pela quantidade em cada localizacao (nao da pra
    # so somar custo_medio de linhas diferentes) - vira None se nao tiver
    # quantidade nenhuma pra ponderar (custo indefinido nesse caso).
    for agregado in por_codigo.values():
        custo_total = agregado.pop("_custo_total")
        qtde = agregado["qtde_total"]
        agregado["custo_medio"] = (custo_total / qtde) if qtde else None

    return {"por_local": por_local, "por_codigo": por_codigo}


def estoque_grv_em_cache() -> dict[str, Any] | None:
    """Snapshot do estoque só se ele já estiver em cache, sem nunca ir na bridge.

    Para tela que se atualiza sozinha em intervalo: esperar a bridge a cada
    poll arriscaria prender os workers do PythonAnywhere quando o ERP demora."""
    if _CACHE["dados"] is not None and time.monotonic() < _CACHE["expira_em"]:
        return _CACHE["dados"]
    return None


def _com_cache_por_codigo(
    prefixo: tuple,
    codigos: list[str],
    ttl: float,
    forcar_atualizacao: bool,
    consultar,
) -> dict[str, Any]:
    """Devolve {codigo: valor} consultando a bridge so' pelos codigos que nao
    estao em cache. Codigo sem resposta tambem fica guardado (como None), senao
    item sem reserva/OC seria consultado de novo a cada carga."""
    agora = time.monotonic()
    resultado: dict[str, Any] = {}
    faltando = []
    for codigo in codigos:
        em_cache = _POR_CODIGO_CACHE.get((*prefixo, codigo))
        if not forcar_atualizacao and em_cache and agora < em_cache[0]:
            if em_cache[1] is not None:
                resultado[codigo] = em_cache[1]
        else:
            faltando.append(codigo)
    if faltando:
        novos = consultar(faltando)
        for codigo in faltando:
            valor = novos.get(codigo)
            _POR_CODIGO_CACHE[(*prefixo, codigo)] = (agora + ttl, valor)
            if valor is not None:
                resultado[codigo] = valor
    return resultado


def buscar_consumo_kardex_grv(
    codigos: list[str],
    empresa: int = 1,
    janela_dias: int = 30,
    forcar_atualizacao: bool = False,
) -> dict[str, Any]:
    codigos_norm = []
    vistos = set()
    for codigo in codigos or []:
        chave = re.sub(r"[^A-Z0-9]", "", str(codigo or "").strip().upper())
        if chave and chave not in vistos:
            vistos.add(chave)
            codigos_norm.append(chave)

    if not codigos_norm:
        return {"por_codigo": {}, "fonte": "sem_codigos", "janela_dias": janela_dias}

    try:
        janela = int(janela_dias or 30)
    except (TypeError, ValueError):
        janela = 30
    janela = max(7, min(janela, 180))

    meta = {"fonte": "cache", "janela_dias": janela}

    def _consultar(faltando: list[str]) -> dict[str, dict[str, float]]:
        cfg = _bridge_config()
        if not cfg["api_url"]:
            raise ValueError("ERP_LANCAMENTO_API_URL nao configurada para consultar kardex no GRV.")

        resp = requests.post(
            f"{cfg['api_url']}/api/erp/estoque/kardex-consumo",
            headers=_headers(cfg),
            json={"empresa": empresa, "janela_dias": janela, "codigos": faltando},
            timeout=cfg["timeout"],
        )
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict) or not data.get("sucesso"):
            raise RuntimeError(str((data or {}).get("erro") or "Resposta invalida da API de kardex."))

        por_codigo: dict[str, dict[str, float]] = {}
        raw = data.get("consumos") or {}
        if isinstance(raw, dict):
            for codigo, payload in raw.items():
                if not isinstance(payload, dict):
                    continue
                chave = re.sub(r"[^A-Z0-9]", "", str(codigo or "").strip().upper())
                if not chave:
                    continue
                por_codigo[chave] = {
                    "consumo_medio_diario": float(payload.get("consumo_medio_diario") or 0),
                    "saida_total_periodo": float(payload.get("saida_total_periodo") or 0),
                    "dias_com_saida": float(payload.get("dias_com_saida") or 0),
                    "estoque_medio_periodo": float(payload.get("estoque_medio_periodo") or 0),
                    "maior_saida": float(payload.get("maior_saida") or 0),
                    "maior_saida_data": payload.get("maior_saida_data") or None,
                }
        meta["fonte"] = str(data.get("fonte") or "")
        meta["janela_dias"] = int(data.get("janela_dias") or janela)
        return por_codigo

    por_codigo = _com_cache_por_codigo(
        ("kardex", empresa, janela), codigos_norm, _KARDEX_CACHE_TTL_SEGUNDOS, forcar_atualizacao, _consultar
    )
    return {"por_codigo": por_codigo, "fonte": meta["fonte"], "janela_dias": meta["janela_dias"]}


def buscar_planejamento_grv(codigos: list[str], empresa: int = 1, meses: int = 12) -> dict[str, dict[str, Any]]:
    """Historico por codigo pro planejamento (serie mensal de consumo, tamanho
    das retiradas, lead times OC -> entrada, custo). Chave = codigo sem
    pontuacao, igual ao kardex. Levanta excecao se a bridge nao responder -
    quem chama decide o fallback.

    `meses` e' a janela das retiradas e das OCs. Cada item volta com
    `meses_retiradas`, a janela que a bridge usou de fato: bridge antiga
    ignora o pedido e usa 12."""
    codigos_norm = sorted({
        re.sub(r"[^A-Z0-9]", "", str(codigo or "").strip().upper()) for codigo in codigos or []
    } - {""})
    if not codigos_norm:
        return {}

    cache_key = f"{empresa}:{meses}:{'|'.join(codigos_norm)}"
    agora = time.monotonic()
    em_cache = _PLANEJAMENTO_CACHE.get(cache_key)
    if em_cache and agora < em_cache["expira_em"]:
        return em_cache["dados"]

    cfg = _bridge_config()
    if not cfg["api_url"]:
        raise ValueError("ERP_LANCAMENTO_API_URL nao configurada para consultar planejamento no GRV.")

    resp = requests.post(
        f"{cfg['api_url']}/api/erp/estoque/planejamento",
        headers=_headers(cfg),
        json={"empresa": empresa, "codigos": codigos_norm, "meses": meses},
        # A consulta desde 2019 leva ~5 s no GRV; o timeout padrao da bridge e' curto pra ela.
        timeout=max(float(cfg["timeout"] or 0), 60.0),
    )
    resp.raise_for_status()
    data = resp.json()
    if not isinstance(data, dict) or not data.get("sucesso"):
        raise RuntimeError(str((data or {}).get("erro") or "Resposta invalida da API de planejamento."))

    dados = data.get("itens") or {}
    meses_usados = int(data.get("meses") or 12)
    for item in dados.values():
        if isinstance(item, dict):
            item["meses_retiradas"] = meses_usados
    # A rota sempre pede a familia inteira (1 chave por visao); o limite so'
    # evita acumular memoria se um dia vier outra combinacao de codigos.
    if len(_PLANEJAMENTO_CACHE) > 4:
        _PLANEJAMENTO_CACHE.clear()
    _PLANEJAMENTO_CACHE[cache_key] = {"dados": dados, "expira_em": agora + _PLANEJAMENTO_CACHE_TTL_SEGUNDOS}
    return dados


# Família de produto quase nunca muda: guarda por 12 h por código.
_FAMILIA_CACHE: dict[str, tuple[float, str]] = {}
_FAMILIA_CACHE_TTL_SEGUNDOS = 12 * 3600


def buscar_familias_grv(codigos: list[str], empresa: int = 1) -> dict[str, str]:
    """codigo (sem pontuação) -> nome da família no GRV, só dos códigos pedidos.

    Ordem: cache por código -> estoque completo se já estiver em cache (sem
    rede) -> endpoint enxuto da bridge. Bridge antiga (404 do próprio Flask,
    não do túnel) cai na consulta de estoque completa, mais lenta mas que já
    existe na VM. Código inexistente/inativo fica fora do resultado."""
    chaves = sorted({re.sub(r"[^A-Z0-9]", "", str(c or "").upper()) for c in codigos or []} - {""})
    agora = time.monotonic()
    resultado = {c: _FAMILIA_CACHE[c][1] for c in chaves if c in _FAMILIA_CACHE and _FAMILIA_CACHE[c][0] > agora}
    faltando = [c for c in chaves if c not in resultado]
    if not faltando:
        return resultado

    def _do_estoque(estoque: dict[str, Any]) -> dict[str, str]:
        por_codigo = {re.sub(r"[^A-Z0-9]", "", k.upper()): str(v.get("familia") or "") for k, v in (estoque.get("por_codigo") or {}).items()}
        return {c: por_codigo[c] for c in faltando if c in por_codigo}

    em_cache = estoque_grv_em_cache()
    if em_cache is not None:
        novos = _do_estoque(em_cache)
    else:
        cfg = _bridge_config()
        if not cfg["api_url"]:
            raise ValueError("ERP_LANCAMENTO_API_URL nao configurada para consultar familia no GRV.")
        resp = requests.post(
            f"{cfg['api_url']}/api/erp/produtos-familia",
            headers=_headers(cfg),
            json={"empresa": empresa, "codigos": faltando},
            timeout=cfg["timeout"],
        )
        if resp.status_code == 404 and "ERR_NGROK" not in (resp.text or "")[:2000]:
            novos = _do_estoque(buscar_estoque_grv())
        else:
            resp.raise_for_status()
            data = resp.json()
            if not isinstance(data, dict) or not data.get("sucesso"):
                raise RuntimeError(str((data or {}).get("erro") or "Resposta invalida da API de familias."))
            novos = {str(k): str(v or "") for k, v in (data.get("familias") or {}).items()}
    for codigo, familia in novos.items():
        _FAMILIA_CACHE[codigo] = (agora + _FAMILIA_CACHE_TTL_SEGUNDOS, familia)
    resultado.update(novos)
    return resultado


def buscar_fornecimentos_grv(codigo: str, empresa: int = 1) -> list[dict[str, Any]]:
    """Todos os itens de OC do produto desde 2019, com a data da 1a entrada
    de cada OC. Consulta de 1 item, sob demanda (botao na tela): sem cache."""
    chave = re.sub(r"[^A-Z0-9]", "", str(codigo or "").strip().upper())
    if not chave:
        return []
    cfg = _bridge_config()
    if not cfg["api_url"]:
        raise ValueError("ERP_LANCAMENTO_API_URL nao configurada para consultar fornecimentos no GRV.")
    resp = requests.post(
        f"{cfg['api_url']}/api/erp/estoque/fornecimentos",
        headers=_headers(cfg),
        json={"empresa": empresa, "codigo": chave},
        timeout=cfg["timeout"],
    )
    resp.raise_for_status()
    data = resp.json()
    if not isinstance(data, dict) or not data.get("sucesso"):
        raise RuntimeError(str((data or {}).get("erro") or "Resposta invalida da API de fornecimentos."))
    return data.get("fornecimentos") or []


def buscar_fornecimentos_lote_grv(codigos: list[str], meses: int = 12, empresa: int = 1) -> dict[str, list[dict[str, Any]]]:
    """codigo (sem pontuacao) -> itens de OC dos ultimos `meses`, numa
    consulta so'. Bridge antiga (sem o endpoint) devolve 404: levanta, e
    quem chama decide o fallback."""
    chaves = sorted({re.sub(r"[^A-Z0-9]", "", str(c or "").strip().upper()) for c in codigos or []} - {""})
    if not chaves:
        return {}
    cfg = _bridge_config()
    if not cfg["api_url"]:
        raise ValueError("ERP_LANCAMENTO_API_URL nao configurada para consultar fornecimentos no GRV.")
    resp = requests.post(
        f"{cfg['api_url']}/api/erp/estoque/fornecimentos-lote",
        headers=_headers(cfg),
        json={"empresa": empresa, "codigos": chaves, "meses": meses},
        timeout=max(float(cfg["timeout"] or 0), 120.0),
    )
    resp.raise_for_status()
    data = resp.json()
    if not isinstance(data, dict) or not data.get("sucesso"):
        raise RuntimeError(str((data or {}).get("erro") or "Resposta invalida da API de fornecimentos em lote."))
    return data.get("fornecimentos") or {}


def buscar_reservas_produto_acabado_grv(
    codigos: list[str],
    empresa: int = 1,
    forcar_atualizacao: bool = False,
) -> dict[str, list[dict[str, Any]]]:
    codigos_norm = []
    vistos = set()
    for codigo in codigos or []:
        chave = re.sub(r"[^A-Z0-9]", "", str(codigo or "").strip().upper())
        if chave and chave not in vistos:
            vistos.add(chave)
            codigos_norm.append(chave)
    if not codigos_norm:
        return {}

    def _consultar(faltando: list[str]) -> dict[str, list[dict[str, Any]]]:
        cfg = _bridge_config()
        if not cfg["api_url"]:
            raise ValueError("ERP_LANCAMENTO_API_URL nao configurada para consultar reservas no GRV.")

        resp = requests.post(
            f"{cfg['api_url']}/api/erp/estoque/reservas-produto-acabado",
            headers=_headers(cfg),
            json={"empresa": empresa, "codigos": faltando},
            timeout=cfg["timeout"],
        )
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict) or not data.get("sucesso"):
            raise RuntimeError(str((data or {}).get("erro") or "Resposta invalida da API de reservas."))

        por_codigo: dict[str, list[dict[str, Any]]] = {}
        for row in data.get("reservas") or []:
            codigo = re.sub(r"[^A-Z0-9]", "", str(row.get("codigo_key") or row.get("codigo_interno") or "").upper())
            if codigo:
                por_codigo.setdefault(codigo, []).append(row)
        return por_codigo

    return _com_cache_por_codigo(
        ("reservas", empresa), codigos_norm, _RESERVAS_OC_CACHE_TTL_SEGUNDOS, forcar_atualizacao, _consultar
    )


def buscar_ordens_compra_abertas_grv(
    codigos: list[str],
    empresa: int = 1,
    forcar_atualizacao: bool = False,
) -> dict[str, list[dict[str, Any]]]:
    codigos_norm = []
    vistos = set()
    for codigo in codigos or []:
        chave = re.sub(r"[^A-Z0-9]", "", str(codigo or "").strip().upper())
        if chave and chave not in vistos:
            vistos.add(chave)
            codigos_norm.append(chave)
    if not codigos_norm:
        return {}

    def _consultar(faltando: list[str]) -> dict[str, list[dict[str, Any]]]:
        cfg = _bridge_config()
        if not cfg["api_url"]:
            raise ValueError("ERP_LANCAMENTO_API_URL nao configurada para consultar OCs abertas no GRV.")

        resp = requests.post(
            f"{cfg['api_url']}/api/erp/estoque/ordens-compra-abertas",
            headers=_headers(cfg),
            json={"empresa": empresa, "codigos": faltando},
            timeout=cfg["timeout"],
        )
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict) or not data.get("sucesso"):
            raise RuntimeError(str((data or {}).get("erro") or "Resposta invalida da API de OCs abertas."))

        por_codigo: dict[str, list[dict[str, Any]]] = {}
        for row in data.get("ordens_compra") or []:
            codigo = re.sub(r"[^A-Z0-9]", "", str(row.get("codigo_key") or row.get("codigo_interno") or "").upper())
            if codigo:
                por_codigo.setdefault(codigo, []).append(row)
        return por_codigo

    return _com_cache_por_codigo(
        ("ocs", empresa), codigos_norm, _RESERVAS_OC_CACHE_TTL_SEGUNDOS, forcar_atualizacao, _consultar
    )


def buscar_saldo_chapa_por_lote(codigos: list[str], empresa: int = 1) -> dict[str, Any]:
    """Saldo/saida/reservado por LOTE (e fallback por codigo) das chapas.
    Best-effort: retorna estrutura vazia se a bridge nao responder."""
    codigos_norm = []
    vistos: set[str] = set()
    for c in codigos or []:
        chave = re.sub(r"[^A-Z0-9]", "", str(c or "").strip().upper())
        if chave and chave not in vistos:
            vistos.add(chave)
            codigos_norm.append(chave)
    vazio = {"por_lote": [], "por_codigo": {}, "saldo_codigo": {}, "reservas_os": {}, "fontes": {}}
    if not codigos_norm:
        return vazio
    try:
        cfg = _bridge_config()
        if not cfg["api_url"]:
            return vazio
        resp = requests.post(
            f"{cfg['api_url']}/api/erp/estoque-chapa-lote-saldo",
            headers=_headers(cfg),
            json={"empresa": empresa, "codigos": codigos_norm},
            timeout=cfg["timeout"],
        )
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict) or not data.get("sucesso"):
            return vazio
        return {
            "por_lote": data.get("por_lote") or [],
            "por_codigo": data.get("por_codigo") or {},
            "saldo_codigo": data.get("saldo_codigo") or {},
            "reservas_os": data.get("reservas_os") or {},
            "fontes": data.get("fontes") or {},
        }
    except Exception:
        current_app.logger.warning("Nao foi possivel consultar saldo de chapa por lote.", exc_info=True)
        return vazio


def buscar_movimentos_chapa_lote(codigo: str, lote: str, empresa: int = 1) -> dict[str, Any]:
    """Baixas de um lote de chapa no GRV (kardex do lote). Nunca lança:
    bridge fora ou desatualizada devolve {"disponivel": False} e a tela avisa."""
    try:
        cfg = _bridge_config()
        if not cfg["api_url"]:
            return {"disponivel": False, "movimentos": []}
        resp = requests.post(
            f"{cfg['api_url']}/api/erp/chapa-lote-movimentos",
            headers=_headers(cfg),
            json={"empresa": empresa, "codigo": codigo, "lote": lote},
            timeout=cfg["timeout"],
        )
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict) or not data.get("sucesso"):
            return {"disponivel": False, "movimentos": []}
        return {"disponivel": True, "movimentos": data.get("movimentos") or []}
    except Exception:
        current_app.logger.warning("Nao foi possivel consultar movimentos do lote de chapa.", exc_info=True)
        return {"disponivel": False, "movimentos": []}


def buscar_cardex_grv(
    desde,
    ate=None,
    codigo: str | None = None,
    conciliar: bool = False,
    empresa: int = 1,
    apenas_historico: bool = False,
) -> dict[str, Any]:
    """Movimento cru do kardex (ver /api/erp/estoque/cardex na bridge). Nunca
    lança: devolve {"disponivel": False, "erro": ...} e a tela avisa."""
    try:
        cfg = _bridge_config()
        if not cfg["api_url"]:
            return {"disponivel": False, "erro": "Consulta ao GRV não configurada (ERP_LANCAMENTO_API_URL ausente)."}
        resp = requests.post(
            f"{cfg['api_url']}/api/erp/estoque/cardex",
            headers=_headers(cfg),
            json={
                "empresa": empresa,
                "desde": desde.isoformat(),
                "ate": ate.isoformat() if ate else None,
                "codigo": codigo or None,
                "conciliar": bool(conciliar),
                "apenas_historico": bool(apenas_historico),
            },
            # O mes inteiro de todos os itens e' uma consulta pesada.
            timeout=max(cfg["timeout"], 180),
        )
        if resp.status_code == 404:
            return {"disponivel": False, "erro": "Bridge do ERP desatualizada: falta o endpoint do Cardex. Atualize (git pull) e reinicie a bridge na VM."}
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict) or not data.get("sucesso"):
            return {"disponivel": False, "erro": str((data or {}).get("erro") or "Resposta inválida da bridge.")}
        return {"disponivel": True, **data}
    except requests.Timeout:
        current_app.logger.warning("Timeout ao consultar o cardex no GRV.", exc_info=True)
        return {"disponivel": False, "erro": "O GRV demorou demais para responder. Tente um período menor ou um item só."}
    except Exception as exc:
        current_app.logger.warning("Nao foi possivel consultar o cardex no GRV.", exc_info=True)
        return {"disponivel": False, "erro": f"Não foi possível consultar o GRV: {exc}"}


def buscar_movimentos_estoque(inicio, fim, empresa: int = 1) -> dict[str, Any]:
    """Movimentação do depósito 1 no período (ver /api/erp/estoque/movimentos
    na bridge). Nunca lança: devolve {"disponivel": False, "erro": ...}."""
    try:
        cfg = _bridge_config()
        if not cfg["api_url"]:
            return {"disponivel": False, "erro": "Consulta ao GRV não configurada (ERP_LANCAMENTO_API_URL ausente)."}
        resp = requests.post(
            f"{cfg['api_url']}/api/erp/estoque/movimentos",
            headers=_headers(cfg),
            json={"empresa": empresa, "inicio": inicio.isoformat(), "fim": fim.isoformat()},
            timeout=max(cfg["timeout"], 60),
        )
        if resp.status_code == 404:
            return {"disponivel": False, "erro": "Bridge do ERP desatualizada: falta o endpoint de movimentação. Atualize e reinicie a bridge na VM."}
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict) or not data.get("sucesso"):
            return {"disponivel": False, "erro": str((data or {}).get("erro") or "Resposta inválida da bridge.")}
        return {"disponivel": True, "movimentos": data.get("movimentos") or [], "depositos": data.get("depositos") or {}}
    except Exception as exc:
        current_app.logger.warning("Nao foi possivel consultar a movimentacao de estoque no GRV.", exc_info=True)
        return {"disponivel": False, "erro": f"Não foi possível consultar o GRV: {exc}"}


def diagnosticar_chapa_lote(saida_numero: str, codigo: str, empresa: int = 1) -> dict[str, Any]:
    """Chama o diagnostico da bridge pra descobrir, no GRV real, a tabela que
    amarra a SAIDA ao LOTE e as reservas por OS. So leitura de metadados."""
    try:
        cfg = _bridge_config()
        if not cfg["api_url"]:
            return {"sucesso": False, "erro": "bridge_nao_configurada"}
        resp = requests.post(
            f"{cfg['api_url']}/api/erp/chapa-diag",
            headers=_headers(cfg),
            json={
                "saida_numero": str(saida_numero or "").strip(),
                "codigo": str(codigo or "").strip(),
                "empresa": empresa,
            },
            timeout=cfg["timeout"],
        )
        resp.raise_for_status()
        return resp.json()
    except Exception as exc:
        current_app.logger.warning("Falha no diagnostico de chapa por lote.", exc_info=True)
        return {"sucesso": False, "erro": str(exc)}



class LocalizacaoEstoqueNaoEncontrada(Exception):
    """codigo_interno nao encontrado na tabela tproduto do ERP (HTTP 404)."""


def atualizar_localizacao_estoque(codigo_interno: str, localizacao_estoque: str, *, permitir_vazio: bool = False) -> dict:
    """Atualiza a localizacao de estoque (rua/prateleira) de um produto
    direto no ERP: PATCH .../producao/estoque/{codigo_interno}/localizacao,
    body {"localizacao_estoque": "..."}.

    Chamada sempre que o Modulo de Inventario registra ou recontа um item
    com uma localizacao - sem isso, o campo no ERP fica desatualizado e
    `qtde_grv_para` pode nao conseguir casar item+local (cai no fallback:
    total agregado do codigo em todas as localizacoes, que aparenta
    "quantidade de GRV errada" pra quem espera o saldo so daquele local)."""
    codigo_interno = str(codigo_interno or "").strip()
    localizacao_estoque = str(localizacao_estoque or "").strip()
    if not codigo_interno:
        raise ValueError("codigo_interno é obrigatório.")
    # Vazio só quando pedido explicitamente (desativação de endereço). A API
    # aceita "" e limpa o campo - testado em 06/10/2026 no 27-08-00147 (200,
    # empresas 1 e 2) -, mas fora desse caso vazio é erro de quem chamou.
    if not localizacao_estoque and not permitir_vazio:
        raise ValueError("localizacao_estoque é obrigatório.")

    app = current_app._get_current_object()
    base_url = str(
        os.environ.get("INVENTARIO_LOCALIZACAO_API_URL")
        or app.config.get("INVENTARIO_LOCALIZACAO_API_URL")
        or ""
    ).strip().rstrip("/")
    if not base_url:
        raise ValueError("INVENTARIO_LOCALIZACAO_API_URL nao configurada.")
    try:
        timeout = int(
            os.environ.get("INVENTARIO_LOCALIZACAO_API_TIMEOUT")
            or app.config.get("INVENTARIO_LOCALIZACAO_API_TIMEOUT")
            or 30
        )
    except (TypeError, ValueError):
        timeout = 30

    url = f"{base_url}/{quote(codigo_interno, safe='')}/localizacao"
    resp = requests.patch(
        url,
        headers={"Content-Type": "application/json"},
        json={"localizacao_estoque": localizacao_estoque},
        timeout=timeout,
    )
    if resp.status_code == 404:
        raise LocalizacaoEstoqueNaoEncontrada(f"Código interno '{codigo_interno}' não encontrado no ERP (tproduto).")
    if resp.status_code == 422:
        detalhe = ""
        try:
            detalhe = str(resp.json())
        except ValueError:
            pass
        raise ValueError(f"Localização de estoque inválida ou não informada.{(' ' + detalhe) if detalhe else ''}")
    resp.raise_for_status()
    return resp.json() if resp.content else {}


def atualizar_minimo_lote_estoque(codigo_interno: str, campos: dict[str, float]) -> dict:
    """Grava estoque_minimo e/ou lote_economico no GRV (empresa 1, depósito 1,
    fixos na API). Mesmo PATCH da localização: a API só altera os campos que
    vêm no corpo (04/12/2026). Só chamar depois de alguém autorizar - ver
    estoque_minimo_lote_service."""
    codigo_interno = str(codigo_interno or "").strip()
    if not codigo_interno:
        raise ValueError("codigo_interno é obrigatório.")
    corpo = {c: v for c, v in (campos or {}).items() if c in ("estoque_minimo", "lote_economico")}
    if not corpo:
        raise ValueError("Nada a alterar.")

    app = current_app._get_current_object()
    base_url = str(
        os.environ.get("INVENTARIO_LOCALIZACAO_API_URL")
        or app.config.get("INVENTARIO_LOCALIZACAO_API_URL")
        or ""
    ).strip().rstrip("/")
    if not base_url:
        raise ValueError("INVENTARIO_LOCALIZACAO_API_URL nao configurada.")
    try:
        timeout = int(
            os.environ.get("INVENTARIO_LOCALIZACAO_API_TIMEOUT")
            or app.config.get("INVENTARIO_LOCALIZACAO_API_TIMEOUT")
            or 30
        )
    except (TypeError, ValueError):
        timeout = 30

    resp = requests.patch(
        f"{base_url}/{quote(codigo_interno, safe='')}/localizacao",
        headers={"Content-Type": "application/json"},
        json=corpo,
        timeout=timeout,
    )
    if resp.status_code == 404:
        raise ValueError(f"Código interno '{codigo_interno}' não encontrado no GRV.")
    if resp.status_code == 422:
        detalhe = ""
        try:
            detalhe = str(resp.json())
        except ValueError:
            pass
        raise ValueError(f"O GRV recusou os valores.{(' ' + detalhe) if detalhe else ''}")
    resp.raise_for_status()
    return resp.json() if resp.content else {}


def qtde_grv_para(codigo_produto: str, local_codigo: str, estoque: dict[str, Any]) -> float | None:
    """Resolve a quantidade do GRV para um item do inventario: tenta casar
    por codigo+local primeiro (mais preciso); se o local nao bater com o
    formato do GRV, cai no total agregado do codigo em todas as localizacoes.
    Retorna None se o codigo simplesmente nao existir no GRV."""
    codigo = str(codigo_produto or "").strip().upper()
    local = str(local_codigo or "").strip().upper()
    if not codigo:
        return None

    chave_local = f"{codigo}|{local}"
    if local and chave_local in estoque.get("por_local", {}):
        return float(estoque["por_local"][chave_local].get("qtde_total") or 0)

    agregado = estoque.get("por_codigo", {}).get(codigo)
    if agregado is None:
        return None
    return float(agregado.get("qtde_total") or 0)


def saldos_grv_para(codigo_produto: str, local_codigo: str, estoque: dict[str, Any]) -> dict[str, float] | None:
    """Total, disponivel e reservada do GRV, com o mesmo casamento do
    qtde_grv_para (local primeiro, senao o codigo todo). None se o codigo
    nao existir no GRV."""
    codigo = str(codigo_produto or "").strip().upper()
    local = str(local_codigo or "").strip().upper()
    if not codigo:
        return None
    chave_local = f"{codigo}|{local}"
    if local and chave_local in estoque.get("por_local", {}):
        fonte = estoque["por_local"][chave_local]
    else:
        fonte = estoque.get("por_codigo", {}).get(codigo)
    if fonte is None:
        return None
    return {k: float(fonte.get(k) or 0) for k in ("qtde_total", "qtde_disponivel", "qtde_reservada")}


def descricao_para(codigo_produto: str, estoque: dict[str, Any]) -> str | None:
    """Descricao do produto (tproduto.nome, campo "item" do GRV) pra um
    codigo do inventario. A descricao nao varia por localizacao, entao
    basta o agregado por codigo. Retorna None se o codigo nao existir."""
    codigo = str(codigo_produto or "").strip().upper()
    if not codigo:
        return None
    agregado = estoque.get("por_codigo", {}).get(codigo)
    if not agregado:
        return None
    return str(agregado.get("item") or "").strip() or None


def controla_lote(tipo_controle: Any) -> bool | None:
    """tproduto.tipo_controle indica controle por lote? None quando o valor
    nao veio (bridge antiga) - quem chama decide o que fazer sem o dado.

    Os valores que significam "lote" vem de INVENTARIO_CONTROLE_LOTE_VALORES
    (config), comparados sem diferenciar maiuscula."""
    if tipo_controle is None:
        return None
    valores = {
        v.strip().upper()
        for v in str(current_app.config.get("INVENTARIO_CONTROLE_LOTE_VALORES") or "").split(",")
        if v.strip()
    }
    return str(tipo_controle).strip().upper() in valores


def cadastro_para(codigo_produto: str, estoque: dict[str, Any]) -> dict[str, Any] | None:
    """Dados de CADASTRO do produto no GRV (unidade, descricao, controle de
    lote) - nunca o saldo, pra poder ser mostrado a quem esta contando sem
    furar a conferencia cega. None se o codigo nao existir no GRV."""
    codigo = str(codigo_produto or "").strip().upper()
    agregado = estoque.get("por_codigo", {}).get(codigo) if codigo else None
    if not agregado:
        return None
    return {
        "codigo": codigo,
        "descricao": str(agregado.get("item") or "").strip(),
        "unidade": str(agregado.get("unidade") or "").strip().upper(),
        "tipo_controle": agregado.get("tipo_controle"),
        "controla_lote": controla_lote(agregado.get("tipo_controle")),
    }


def custo_medio_para(codigo_produto: str, local_codigo: str, estoque: dict[str, Any]) -> float | None:
    """Resolve o custo medio (tproduto.preco_custo, vindo do bridge do ERP)
    do GRV pra um item do inventario, mesma logica de casamento do
    qtde_grv_para: codigo+local primeiro (mais preciso), senao a media
    ponderada pela quantidade em cada localizacao (ver buscar_estoque_grv).
    Retorna None se o codigo nao existir no GRV ou nao tiver quantidade
    nenhuma pra calcular a media."""
    codigo = str(codigo_produto or "").strip().upper()
    local = str(local_codigo or "").strip().upper()
    if not codigo:
        return None

    chave_local = f"{codigo}|{local}"
    if local and chave_local in estoque.get("por_local", {}):
        custo = estoque["por_local"][chave_local].get("custo_medio")
        return float(custo) if custo is not None else None

    agregado = estoque.get("por_codigo", {}).get(codigo)
    if agregado is None:
        return None
    custo = agregado.get("custo_medio")
    return float(custo) if custo is not None else None
