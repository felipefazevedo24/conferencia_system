"""Funcionarios do GRV (tfuncion), usados por Ferramentas e Solicitacao de NF.

Sobrou do modulo Facilities (removido); o nome do arquivo, o endpoint da
bridge e as variaveis FACILITIES_GRV_* ficaram para nao quebrar quem ja usa.
"""
from __future__ import annotations

import json
import os
import unicodedata
from pathlib import Path
from typing import Any

from flask import current_app
import requests


def normalizar_nome(valor: str) -> str:
    text = unicodedata.normalize("NFD", valor or "")
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Mn")
    return " ".join(text.lower().split())


def _config() -> dict[str, Any]:
    arquivo = {}
    try:
        path = Path(current_app.instance_path) / "erp_lancamento_config.json"
        if path.exists():
            arquivo = json.loads(path.read_text(encoding="utf-8")) or {}
            if not isinstance(arquivo, dict):
                arquivo = {}
    except Exception:
        arquivo = {}
    return {
        "host": str(os.environ.get("FACILITIES_GRV_PG_HOST") or os.environ.get("ERP_LANCAMENTO_PG_HOST") or arquivo.get("host") or "").strip(),
        "port": int(os.environ.get("FACILITIES_GRV_PG_PORT") or os.environ.get("ERP_LANCAMENTO_PG_PORT") or arquivo.get("port") or 5432),
        "database": str(os.environ.get("FACILITIES_GRV_PG_DB") or os.environ.get("ERP_LANCAMENTO_PG_DB") or arquivo.get("database") or "").strip(),
        "user": str(os.environ.get("FACILITIES_GRV_PG_USER") or os.environ.get("ERP_LANCAMENTO_PG_USER") or arquivo.get("user") or "").strip(),
        "password": str(os.environ.get("FACILITIES_GRV_PG_PASSWORD") or os.environ.get("ERP_LANCAMENTO_PG_PASSWORD") or arquivo.get("password") or ""),
        "connect_timeout": int(os.environ.get("FACILITIES_GRV_CONNECT_TIMEOUT") or os.environ.get("ERP_LANCAMENTO_CONNECT_TIMEOUT") or 8),
        "empresa": int(os.environ.get("FACILITIES_GRV_EMPRESA") or os.environ.get("ERP_ESTOQUE_PG_COMPANY") or 1),
        "api_url": str(os.environ.get("FACILITIES_GRV_API_URL") or os.environ.get("ERP_LANCAMENTO_API_URL") or arquivo.get("api_url") or "").strip().rstrip("/"),
        "api_token": str(os.environ.get("FACILITIES_GRV_API_TOKEN") or os.environ.get("ERP_LANCAMENTO_API_TOKEN") or arquivo.get("api_token") or ""),
        "api_timeout": int(os.environ.get("FACILITIES_GRV_API_TIMEOUT") or os.environ.get("ERP_LANCAMENTO_API_TIMEOUT") or arquivo.get("api_timeout") or 30),
    }


def _conectar(cfg: dict[str, Any]):
    import psycopg2  # type: ignore

    return psycopg2.connect(
        host=cfg["host"],
        port=cfg["port"],
        dbname=cfg["database"],
        user=cfg["user"],
        password=cfg["password"],
        connect_timeout=cfg.get("connect_timeout") or 8,
    )


def _post_bridge(cfg: dict[str, Any], path: str, payload: dict[str, Any]) -> dict[str, Any]:
    url = f"{cfg['api_url']}{path}"
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "ngrok-skip-browser-warning": "true",
        "User-Agent": "ColumbiaSync/Facilities-GRV",
    }
    if cfg.get("api_token"):
        headers["Authorization"] = f"Bearer {cfg['api_token']}"
    current_app.logger.info("Facilities GRV via bridge: POST %s", path)
    resp = requests.post(url, headers=headers, json=payload, timeout=cfg.get("api_timeout") or 30)
    resp.raise_for_status()
    data = resp.json()
    if not isinstance(data, dict) or not data.get("sucesso"):
        raise RuntimeError(str((data or {}).get("erro") or "Resposta invalida da API Facilities GRV"))
    return data


class FacilitiesGRVService:
    @staticmethod
    def listar_funcionarios(ativos: bool = True) -> list[dict[str, Any]]:
        cfg = _config()
        if cfg.get("api_url"):
            data = _post_bridge(cfg, "/api/erp/facilities/funcionarios", {"ativos": bool(ativos)})
            rows = data.get("funcionarios") or []
            return rows if isinstance(rows, list) else []
        return FacilitiesGRVService._listar_funcionarios_postgres(cfg, ativos=ativos)

    @staticmethod
    def _listar_funcionarios_postgres(cfg: dict[str, Any] | None = None, ativos: bool = True) -> list[dict[str, Any]]:
        cfg = cfg or _config()
        if not cfg["host"] or not cfg["database"] or not cfg["user"]:
            return []
        where_ativo = "and coalesce(inativo, 0) = 0" if ativos else ""
        sql = f"""
            select
                cod_empresa,
                codigo,
                coalesce(nullif(trim(indentificacao), ''), '') as identificacao,
                coalesce(nullif(trim(apelido), ''), '') as apelido,
                coalesce(nullif(trim(nome), ''), '') as nome,
                coalesce(nullif(trim(cargo), ''), '') as cargo,
                coalesce(nullif(trim(setor), ''), '') as setor,
                cod_setor,
                coalesce(nullif(trim(e_mail_corporativo), ''), nullif(trim(e_mail_pessoal), ''), '') as email,
                coalesce(inativo, 0) as inativo
            from public.tfuncion
            where cod_empresa = %s
              and coalesce(nullif(trim(nome), ''), '') <> ''
              {where_ativo}
            order by nome
        """
        with _conectar(cfg) as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (cfg["empresa"],))
                cols = [desc[0] for desc in cur.description]
                return [dict(zip(cols, row)) for row in cur.fetchall()]
