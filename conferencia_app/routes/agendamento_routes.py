from __future__ import annotations

from calendar import monthrange
import csv
import io
import json
import math
import os
import re
from datetime import date, datetime, timedelta

from flask import Blueprint, current_app, jsonify, request, session, send_file
from sqlalchemy import or_, true
from werkzeug.utils import secure_filename

from ..auth import has_permission, is_admin_session, permission_required, permission_required_any
from ..extensions import db
from ..models import (
    AgendamentoCliente,
    AgendamentoFornecedor,
    AgendamentoMotorista,
    AgendamentoSolicitacao,
    AgendamentoSolicitacaoHistorico,
    AgendamentoSolicitacaoItem,
    AgendamentoVeiculo,
    ExpedicaoRomaneio,
    Viagem,
    ViagemParada,
    Usuario,
)
from ..services.email_service import enviar_email_agendamento_update
from ..services.viagem_vinculo_service import filtro_vinculo_solicitacao
from ..services import departamento_service as departamento_svc
from ..compras.services import compras_service
from ..services.erp_estoque_service import buscar_consumo_kardex_grv, buscar_estoque_grv
from ..services.agendamento_service import (
    PRIORIDADES_SOLICITACAO,
    STATUS_ATIVOS,
    STATUS_SOLICITACAO,
    TIPOS_SOLICITACAO,
    VEICULOS_KANBAN,
    consultar_nf_agendamento,
    consultar_oc_agendamento,
    estimar_rota_agendamento,
    ensure_cadastros_base_carregados,
    formatar_endereco_logistico,
    importar_cadastros_excel,
    listar_cadastros,
    listar_motoristas_agendamento,
    listar_veiculos_agendamento,
    montar_waze_url_agendamento,
    prioridade_label_agendamento,
    resumo_cadastros,
    salvar_motorista_agendamento,
    sincronizar_motoristas_usuarios,
    serializar_cadastro,
    serializar_motorista,
    status_label_agendamento,
)
from ..services.agendamento_ordem_coleta_pdf import gerar_ordem_coleta_pdf
from ..services.solicitacao_coleta_service import (
    coleta_aguardando_liberacao,
    criar_ou_atualizar_detalhes_coleta,
    obter_detalhes_coleta,
    validar_liberacao_coleta,
)
from ..tempo import agora_br

try:
    from openpyxl import load_workbook
except Exception:  # pragma: no cover
    load_workbook = None


agendamento_bp = Blueprint("agendamento", __name__)

PRIORIDADE_ORDEM = {"Critica": 0, "Alta": 1, "Media": 2, "Baixa": 3}
ANEXO_SOLICITACAO_SUBDIR = "agendamento_solicitacoes_anexos"
_RECEBIMENTO_CACHE: dict[str, dict] = {}
_RECEBIMENTO_RISCO_CACHE: dict[str, dict] = {}


def _solicitacao_anexo_dir() -> str:
    pasta = os.path.join(current_app.instance_path, ANEXO_SOLICITACAO_SUBDIR)
    os.makedirs(pasta, exist_ok=True)
    return pasta


def _extrair_anexo_payload(payload_origem: dict) -> dict:
    anexo = payload_origem.get("anexo")
    return anexo if isinstance(anexo, dict) else {}


def _salvar_anexo_solicitacao(arquivo, solicitacao_id: int) -> dict | None:
    if not arquivo or not getattr(arquivo, "filename", ""):
        return None
    nome = secure_filename(arquivo.filename)
    extensao = nome.rsplit(".", 1)[-1].lower() if "." in nome else ""
    if extensao not in {"pdf", "jpg", "jpeg", "png", "webp"}:
        return None
    stamp = agora_br().strftime("%Y%m%d_%H%M%S")
    nome_final = f"solicitacao_{solicitacao_id}_{stamp}_{nome}"
    caminho = os.path.join(_solicitacao_anexo_dir(), nome_final)
    arquivo.save(caminho)
    return {
        "nome_original": str(arquivo.filename or "").strip(),
        "nome_arquivo": nome_final,
        "caminho_relativo": os.path.join(ANEXO_SOLICITACAO_SUBDIR, nome_final).replace("\\", "/"),
        "mimetype": str(getattr(arquivo, "mimetype", "") or "").strip() or None,
    }


def _atualizar_payload_origem_anexo(registro: AgendamentoSolicitacao, anexo_meta: dict | None) -> None:
    if not anexo_meta:
        return
    payload = {}
    if registro.payload_origem:
        try:
            payload = json.loads(registro.payload_origem) or {}
        except Exception:
            payload = {}
    payload["anexo"] = anexo_meta
    registro.payload_origem = _json_text(payload)


def _notificar_solicitante_agendamento(row: AgendamentoSolicitacao, titulo: str, detalhe: str = "") -> None:
    try:
        usuario = Usuario.query.filter_by(username=row.solicitante).first()
        if not usuario or not usuario.email:
            return
        veiculo = AgendamentoVeiculo.query.get(row.veiculo_id) if row.veiculo_id else None
        url = request.url_root.rstrip("/") + "/logistica/solicitar-transporte"
        enviar_email_agendamento_update(
            usuario.email,
            f"[Transporte] {titulo} - {row.codigo or 'solicitacao'}",
            titulo,
            [
                ("Codigo", row.codigo or f"#{row.id}"),
                ("Tipo", {"COLETA": "Coleta", "ENTREGA": "Entrega", "AVULSA": "Avulsa"}.get(row.tipo, row.tipo or "")),
                ("Status", status_label_agendamento(row.status)),
                ("Documento", f"{row.documento_tipo or ''} {row.documento_numero or ''}".strip()),
                ("Veiculo", veiculo.nome_exibicao if veiculo else ""),
                ("Motorista", row.motorista_nome or ""),
                ("Saida", row.data_hora_saida_prevista.strftime("%d/%m/%Y %H:%M") if row.data_hora_saida_prevista else ""),
                ("Detalhe", detalhe),
            ],
            url,
        )
    except Exception:
        current_app.logger.exception("Falha ao notificar solicitante da solicitacao %s", getattr(row, "id", None))


def _json_text(payload) -> str | None:
    if payload is None:
        return None
    try:
        import json

        return json.dumps(payload, ensure_ascii=False, default=str)[:4000]
    except Exception:
        return str(payload)[:4000]


def _parse_datetime(value, field_name: str, required: bool = False) -> datetime | None:
    raw = str(value or "").strip()
    if not raw:
        if required:
            raise ValueError(f"Informe {field_name}.")
        return None
    try:
        return datetime.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError(f"{field_name} inválido.") from exc


def _origem_documento_label(origem: str | None) -> str:
    mapping = {
        "GoogleSheets": "Google Sheets",
        "Consyste": "Consyste",
        "ERPPostgres": "ERP/Postgres",
        "Manual": "Manual",
        "AutoCIF": "Automático (CIF)",
        "AutoDAP": "Automático (DAP)",
        "ORDEM_DE_COMPRA": "Ordem de Compra",
        "ROMANEIO": "Romaneio",
    }
    return mapping.get(str(origem or "").strip(), str(origem or "").strip() or "---")


def _is_admin_or_compras() -> bool:
    return session.get("role") in {"Admin", "Compras"}


_FRETE_KEY_TOKENS = (
    "frete_por_conta",
    "fretepconta",
    "frete_conta",
    "conta_frete",
    "modalidade_frete",
    "frete_modalidade",
    "tipo_frete",
    "modfrete",
    "mod_frete",
    "incoterm",
    "frete",
)


def _tokens_cif() -> list[str]:
    raw = current_app.config.get("SOLICITACAO_CIF_VALORES_CIF") or ("CIF", "REMETENTE", "EMITENTE", "FORNECEDOR")
    if isinstance(raw, str):
        vals = [tok.strip().upper() for tok in raw.split(",") if tok and tok.strip()]
    else:
        vals = [str(tok).strip().upper() for tok in raw if str(tok).strip()]
    return vals or ["CIF", "REMETENTE", "EMITENTE", "FORNECEDOR"]


def _oc_modalidade_cif(oc_json) -> bool:
    if isinstance(oc_json, str):
        try:
            oc_json = json.loads(oc_json)
        except Exception:
            oc_json = {}
    if not isinstance(oc_json, dict):
        return False

    lowered = {str(k).lower(): v for k, v in oc_json.items()}
    valor = ""
    for token in _FRETE_KEY_TOKENS:
        if token in lowered:
            valor = str(lowered[token] or "").strip().upper()
            break
    if not valor:
        for key, raw_val in lowered.items():
            if "frete" in key and any(t in key for t in ("conta", "modalidade", "tipo", "cif", "incoterm")):
                valor = str(raw_val or "").strip().upper()
                break
    if not valor:
        return False

    for token in _tokens_cif():
        if valor == token or token in valor:
            return True
    return False


def _to_date(value) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%Y-%m-%d %H:%M:%S", "%d/%m/%Y %H:%M:%S"):
        try:
            return datetime.strptime(text[:19], fmt).date()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text.replace("Z", "").split("+")[0]).date()
    except ValueError:
        return None


def _to_float(value) -> float:
    text = str(value or "").strip()
    if not text:
        return 0.0
    text = text.replace(" ", "")
    if "," in text and "." in text:
        text = text.replace(".", "").replace(",", ".")
    elif "," in text:
        text = text.replace(",", ".")
    try:
        return float(text)
    except (TypeError, ValueError):
        return 0.0


def _codigo_item_oc(item: dict) -> str:
    for key in (
        "cod_interno",
        "codigo",
        "codigo_produto",
        "produto_codigo",
        "codigo_item",
        "codigo_material",
        "item_codigo",
        "material",
    ):
        code = re.sub(r"[^A-Z0-9]", "", str(item.get(key) or "").strip().upper())
        if code:
            return code
    return ""


def _mapa_estoque_aliases(estoque_por_codigo: dict[str, dict]) -> dict[str, dict]:
    aliases: dict[str, dict] = {}
    for codigo, payload in (estoque_por_codigo or {}).items():
        bruto = str(codigo or "").strip().upper()
        normalizado = re.sub(r"[^A-Z0-9]", "", bruto)
        if not bruto and not normalizado:
            continue

        chaves = {bruto, normalizado}
        sem_zero = normalizado.lstrip("0")
        if sem_zero:
            chaves.add(sem_zero)

        somente_digitos = re.sub(r"\D", "", normalizado)
        if somente_digitos:
            chaves.add(somente_digitos)
            chaves.add(somente_digitos.lstrip("0") or "0")

        for chave in chaves:
            if chave:
                aliases.setdefault(chave, payload)
    return aliases


def _unidade_estoque_discreta(unidade: str | None) -> bool:
    codigo = re.sub(r"[^A-Z]", "", str(unidade or "").upper())
    return codigo in {"UN", "UND", "UNIDADE", "PC", "PCA", "PECA", "CX", "CAIXA", "KIT"}


def _oc_ja_recebida(status_oc_nome: str) -> bool:
    status = str(status_oc_nome or "").strip().upper()
    if not status:
        return False
    return bool(re.search(r"RECEB|ENCERR|CONCL|FINAL|ATEND", status))


def _calcular_risco_estoque_oc(
    numero_oc: str,
    estoque_aliases: dict[str, dict],
    consumo_kardex_por_codigo: dict[str, dict] | None = None,
    consulta_oc: dict | None = None,
) -> dict:
    try:
        dias_criticos = int(current_app.config.get("RECEBIMENTO_ESTOQUE_DIAS_CRITICOS", 2))
    except (TypeError, ValueError):
        dias_criticos = 2
    dias_criticos = max(1, min(dias_criticos, 30))

    risco_estoque = "sem_base_calculo"
    risco_estoque_label = "Sem base de cálculo"
    risco_estoque_detalhe = "Sem itens válidos da OC para cálculo de cobertura."

    if not numero_oc or not estoque_aliases:
        return {
            "risco_estoque": risco_estoque,
            "risco_estoque_label": risco_estoque_label,
            "risco_estoque_detalhe": risco_estoque_detalhe,
        }

    consulta = consulta_oc
    if not isinstance(consulta, dict):
        try:
            consulta = consultar_oc_agendamento(numero_oc)
        except Exception:
            return {
                "risco_estoque": risco_estoque,
                "risco_estoque_label": risco_estoque_label,
                "risco_estoque_detalhe": risco_estoque_detalhe,
            }

    itens = consulta.get("itens") if isinstance(consulta, dict) else []
    if not isinstance(itens, list):
        itens = []

    consumo_kardex_por_codigo = consumo_kardex_por_codigo or {}
    resumo_itens: dict[str, dict[str, float]] = {}
    for item in itens:
        if not isinstance(item, dict):
            continue
        codigo = _codigo_item_oc(item)
        if not codigo:
            continue
        qtd = _to_float(item.get("quantidade") or item.get("qtde") or item.get("qtd") or item.get("volume") or 0)
        if qtd <= 0:
            qtd = 1.0
        consumo_item = _to_float(item.get("consumo_diario") or item.get("consumo_medio_diario") or 0)
        consumo_kardex = float((consumo_kardex_por_codigo.get(codigo) or {}).get("consumo_medio_diario") or 0)
        estoque_medio = float((consumo_kardex_por_codigo.get(codigo) or {}).get("estoque_medio_periodo") or 0)

        consumo = consumo_kardex if consumo_kardex > 0 else consumo_item
        slot = resumo_itens.setdefault(codigo, {"qtd": 0.0, "consumo": 0.0, "estoque_medio": 0.0})
        slot["qtd"] += qtd
        if consumo > 0:
            slot["consumo"] = max(slot["consumo"], consumo)
        if estoque_medio > 0:
            slot["estoque_medio"] = max(slot["estoque_medio"], estoque_medio)

    if not resumo_itens:
        return {
            "risco_estoque": risco_estoque,
            "risco_estoque_label": risco_estoque_label,
            "risco_estoque_detalhe": risco_estoque_detalhe,
        }

    cobertura_critica = False
    faltas = 0
    sem_cadastro_estoque = 0
    itens_com_estoque = 0
    itens_com_consumo_kardex = 0
    menor_cobertura = None
    for codigo_item, vals in resumo_itens.items():
        qtd_oc = float(vals.get("qtd") or 0)
        consumo_diario = float(vals.get("consumo") or 0)
        estoque_medio = float(vals.get("estoque_medio") or 0)
        estoque_item = estoque_aliases.get(codigo_item) or {}
        if not estoque_item:
            sem_cadastro_estoque += 1
            continue

        itens_com_estoque += 1
        saldo_atual = float(estoque_item.get("qtde_disponivel") or 0)
        saldo_referencia = estoque_medio if estoque_medio > 0 else saldo_atual
        if consumo_diario > 0 and _unidade_estoque_discreta(estoque_item.get("unidade")):
            consumo_diario = float(math.ceil(consumo_diario))
        if consumo_diario > 0:
            if float((consumo_kardex_por_codigo.get(codigo_item) or {}).get("consumo_medio_diario") or 0) > 0:
                itens_com_consumo_kardex += 1
            dias_cobertura = saldo_referencia / consumo_diario if consumo_diario else 0
            menor_cobertura = dias_cobertura if menor_cobertura is None else min(menor_cobertura, dias_cobertura)
            if dias_cobertura < float(dias_criticos):
                cobertura_critica = True
                faltas += 1
            continue

        if saldo_referencia + 0.0001 < qtd_oc:
            cobertura_critica = True
            faltas += 1

    if sem_cadastro_estoque > 0 and itens_com_estoque == 0:
        risco_estoque = "sem_estoque"
        risco_estoque_label = "Sem estoque"
        risco_estoque_detalhe = (
            f"{sem_cadastro_estoque} item(ns) sem registro de estoque no GRV (nunca tiveram saldo registrado)."
        )
    elif cobertura_critica:
        risco_estoque = "critico"
        risco_estoque_label = "Estoque crítico"
        if menor_cobertura is not None:
            risco_estoque_detalhe = (
                f"Cobertura mínima de {menor_cobertura:.1f} dia(s); {faltas} item(ns) abaixo de {dias_criticos} dia(s)."
            )
        else:
            risco_estoque_detalhe = f"{faltas} item(ns) sem cobertura de saldo para esta OC."
        if sem_cadastro_estoque > 0:
            risco_estoque_detalhe += f" {sem_cadastro_estoque} item(ns) sem registro no estoque GRV."
    elif sem_cadastro_estoque > 0:
        risco_estoque = "sem_estoque"
        risco_estoque_label = "Sem estoque"
        risco_estoque_detalhe = f"{sem_cadastro_estoque} item(ns) sem registro de estoque no GRV."
    elif itens_com_consumo_kardex == 0:
        risco_estoque = "sem_base_calculo"
        risco_estoque_label = "Sem base de cálculo"
        risco_estoque_detalhe = "Sem histórico de consumo do kardex para calcular cobertura diária."
    else:
        risco_estoque = "normal"
        risco_estoque_label = "Estoque normal"
        if menor_cobertura is not None:
            risco_estoque_detalhe = (
                f"Cobertura mínima de {menor_cobertura:.1f} dia(s), com consumo médio diário pelo kardex."
            )
        else:
            risco_estoque_detalhe = "Itens da OC com cobertura de estoque no momento."

    return {
        "risco_estoque": risco_estoque,
        "risco_estoque_label": risco_estoque_label,
        "risco_estoque_detalhe": risco_estoque_detalhe,
    }


def _estoque_por_item_oc(consulta_oc: dict) -> tuple[list[dict], str]:
    itens = consulta_oc.get("itens") if isinstance(consulta_oc, dict) else []
    if not isinstance(itens, list):
        return [], ""

    codigos = [_codigo_item_oc(item) for item in itens if isinstance(item, dict)]
    codigos = [codigo for codigo in dict.fromkeys(codigos) if codigo]
    if not codigos:
        return [], ""

    try:
        estoque = buscar_estoque_grv(forcar_atualizacao=False)
        estoque_por_codigo = _mapa_estoque_aliases(estoque.get("por_codigo") or {})
    except Exception:
        current_app.logger.warning("Nao foi possivel consultar o estoque GRV para a OC.", exc_info=True)
        return [], "Estoque GRV indisponivel no momento."

    try:
        consumo = buscar_consumo_kardex_grv(codigos=codigos, forcar_atualizacao=True)
        consumo_por_codigo = _mapa_estoque_aliases(consumo.get("por_codigo") or {})
    except Exception:
        consumo_por_codigo = {}

    saida = []
    for item in itens:
        if not isinstance(item, dict):
            continue
        codigo = _codigo_item_oc(item)
        if not codigo:
            continue
        quantidade_oc = _to_float(item.get("quantidade") or item.get("qtde") or item.get("qtd"))
        estoque_item = estoque_por_codigo.get(codigo)
        consumo_item = consumo_por_codigo.get(codigo) or {}
        unidade = str((estoque_item or {}).get("unidade") or item.get("unidade") or "UN").strip() or "UN"
        saldo_bruto = estoque_item.get("qtde_disponivel") if estoque_item else None
        saldo = float(saldo_bruto or 0) if estoque_item else None
        consumo_diario = float(consumo_item.get("consumo_medio_diario") or 0)
        if consumo_diario > 0 and _unidade_estoque_discreta(unidade):
            consumo_diario = float(math.ceil(consumo_diario))
        cobertura = math.ceil(saldo / consumo_diario) if saldo is not None and consumo_diario else None
        if saldo is None:
            nivel, nivel_label = "sem_estoque", "Sem registro no GRV"
        elif cobertura is not None and cobertura < 2:
            nivel, nivel_label = "critico", "Estoque critico"
        elif cobertura is None:
            nivel, nivel_label = "sem_consumo", "Sem consumo no periodo"
        else:
            nivel, nivel_label = "normal", "Cobertura adequada"
        saida.append({
            "codigo_item": codigo,
            "descricao": str(item.get("descricao") or "").strip(),
            "quantidade_oc": quantidade_oc,
            "unidade": unidade,
            "saldo_grv": saldo,
            "consumo_diario": consumo_diario,
            "cobertura_dias": cobertura,
            "nivel": nivel,
            "nivel_label": nivel_label,
        })
    return saida, ""


def _calcular_risco_estoque_por_ocs(ocs: list[str]) -> dict[str, dict]:
    numeros = []
    vistos: set[str] = set()
    for oc in ocs:
        numero = str(oc or "").strip()
        if not numero or numero in vistos:
            continue
        vistos.add(numero)
        numeros.append(numero)

    riscos: dict[str, dict] = {}
    pendentes: list[str] = []
    for numero in numeros:
        cached = _RECEBIMENTO_RISCO_CACHE.get(numero)
        if isinstance(cached, dict):
            riscos[numero] = dict(cached)
        else:
            pendentes.append(numero)

    if not pendentes:
        return riscos

    consultas_por_oc: dict[str, dict] = {}
    codigos_itens: set[str] = set()
    for numero in pendentes:
        try:
            consulta = consultar_oc_agendamento(numero)
        except Exception:
            continue
        if not isinstance(consulta, dict):
            continue
        consultas_por_oc[numero] = consulta
        itens = consulta.get("itens") if isinstance(consulta, dict) else []
        if not isinstance(itens, list):
            continue
        for item in itens:
            if not isinstance(item, dict):
                continue
            codigo_item = _codigo_item_oc(item)
            if codigo_item:
                codigos_itens.add(codigo_item)

    consumo_kardex_por_codigo: dict[str, dict] = {}
    if codigos_itens:
        try:
            consumo_payload = buscar_consumo_kardex_grv(codigos=list(codigos_itens), forcar_atualizacao=False)
            consumo_kardex_por_codigo = consumo_payload.get("por_codigo") or {}
        except Exception:
            current_app.logger.warning("Calendário de recebimento sem base kardex: histórico de consumo indisponível")

    try:
        estoque_payload = buscar_estoque_grv(forcar_atualizacao=False)
        estoque_aliases = _mapa_estoque_aliases(estoque_payload.get("por_codigo") or {})
    except Exception:
        return riscos

    for numero in pendentes:
        risco_payload = _calcular_risco_estoque_oc(
            numero,
            estoque_aliases,
            consumo_kardex_por_codigo=consumo_kardex_por_codigo,
            consulta_oc=consultas_por_oc.get(numero),
        )
        riscos[numero] = risco_payload
        _RECEBIMENTO_RISCO_CACHE[numero] = dict(risco_payload)

    return riscos


def _payload_vazio_recebimento(ano: int, mes: int, inicio: date, fim: date, aviso: str = "") -> dict:
    dias = []
    cursor = inicio
    while cursor <= fim:
        dias.append(
            {
                "data": cursor.isoformat(),
                "qtd_total": 0,
                "qtd_coletas": 0,
                "qtd_entregas": 0,
                "qtd_sem_viagem": 0,
                "qtd_atrasadas": 0,
                "qtd_recebidas": 0,
                "qtd_pendentes": 0,
            }
        )
        cursor += timedelta(days=1)
    return {
        "visao": "mes",
        "modo_mensal_habilitado": False,
        "mes": f"{ano:04d}-{mes:02d}",
        "data_ref": inicio.isoformat(),
        "inicio": inicio.isoformat(),
        "fim": fim.isoformat(),
        "resumo": {
            "total": 0,
            "coletas": 0,
            "entregas": 0,
            "coletas_sem_viagem": 0,
            "atrasadas": 0,
            "pico_dia": 0,
            "dias_com_recebimento": 0,
        },
        "dias": dias,
        "eventos": [],
        "aviso": aviso,
    }


def _periodo_recebimento(visao: str, mes_ref: str, data_ref: str) -> tuple[date, date, date]:
    if visao == "mes":
        try:
            mes_base = datetime.strptime(mes_ref or agora_br().strftime("%Y-%m"), "%Y-%m")
        except ValueError as exc:
            raise ValueError("Parâmetro 'mes' inválido. Use YYYY-MM.") from exc
        ano = mes_base.year
        mes = mes_base.month
        fim_mes = monthrange(ano, mes)[1]
        inicio = date(ano, mes, 1)
        fim = date(ano, mes, fim_mes)
        return inicio, fim, inicio

    texto_ref = str(data_ref or "").strip()
    if texto_ref:
        ref = _to_date(texto_ref)
        if ref is None:
            raise ValueError("Parâmetro 'data_ref' inválido. Use YYYY-MM-DD.")
    else:
        ref = date.today()
    inicio = ref - timedelta(days=ref.weekday())
    fim = inicio + timedelta(days=6)
    return inicio, fim, ref


@agendamento_bp.route("/api/logistica/recebimento/calendario")
@permission_required_any("PAGE_LOGISTICA_AGENDAMENTO", "PAGE_LOGISTICA_SOLICITACAO")
def recebimento_calendario_dados():
    visao_req = str(request.args.get("visao") or "").strip().lower()
    admin_mode = session.get("role") == "Admin"
    visao = "mes" if (visao_req == "mes" and admin_mode) else "semana"
    mes_ref = str(request.args.get("mes") or "").strip()
    data_ref = str(request.args.get("data_ref") or "").strip()
    try:
        inicio, fim, referencia = _periodo_recebimento(visao, mes_ref, data_ref)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    ano = inicio.year
    mes = inicio.month
    hoje = date.today()
    cache_key = f"{visao}:{inicio.isoformat()}:{fim.isoformat()}"

    try:
        ocs = compras_service.ordens_compra_entregas(limite=5000)
        cif_rows = compras_service.ordens_compra_cif_recentes(janela_dias=730, limite=5000)
    except Exception:
        current_app.logger.exception("Falha ao consultar OCs para calendário de recebimento")
        cached = _RECEBIMENTO_CACHE.get(cache_key)
        if cached:
            resp = dict(cached)
            resp["aviso"] = ""
            resp["fonte_dados"] = "cache"
            return jsonify(resp)
        return jsonify(
            _payload_vazio_recebimento(
                ano,
                mes,
                inicio,
                fim,
                "Nao foi possivel consultar o ERP agora. Tente recarregar em alguns instantes.",
            )
        )
    cif_por_oc: dict[str, bool] = {}
    for row in cif_rows:
        oc_num = str(row.get("cod_ordem_compra") or "").strip()
        if not oc_num or oc_num in cif_por_oc:
            continue
        cif_por_oc[oc_num] = _oc_modalidade_cif(row.get("oc_json"))

    eventos_base: list[dict] = []
    for row in ocs:
        previsao = _to_date(row.get("previsao_entrega"))
        if not previsao or previsao < inicio or previsao > fim:
            continue
        numero_oc = str(row.get("cod_ordem_compra") or "").strip()
        if not numero_oc:
            continue
        is_coleta = bool(cif_por_oc.get(numero_oc, False))
        eventos_base.append(
            {
                "numero_oc": numero_oc,
                "fornecedor": str(row.get("fornecedor") or "").strip() or "(Sem fornecedor)",
                "status_oc_nome": str(row.get("status_oc_nome") or "").strip(),
                "previsao": previsao,
                "tipo_logistico": "COLETA" if is_coleta else "ENTREGA",
            }
        )

    ocs_mes = sorted({e["numero_oc"] for e in eventos_base})

    solicitacao_por_oc: dict[str, AgendamentoSolicitacao] = {}
    if ocs_mes:
        try:
            solicitacoes = (
                _query_solicitacoes_visiveis()
                .filter(AgendamentoSolicitacao.tipo == "COLETA")
                .filter(AgendamentoSolicitacao.numero_oc.in_(ocs_mes))
                .filter(AgendamentoSolicitacao.status != "Cancelada")
                .order_by(AgendamentoSolicitacao.id.desc())
                .all()
            )
            for sol in solicitacoes:
                oc_num = str(sol.numero_oc or "").strip()
                if oc_num and oc_num not in solicitacao_por_oc:
                    solicitacao_por_oc[oc_num] = sol
        except Exception:
            current_app.logger.exception("Falha ao consultar solicitacoes de coleta no calendário de recebimento")

    viagem_por_solicitacao: dict[int, dict] = {}
    if solicitacao_por_oc:
        ids = [int(sol.id) for sol in solicitacao_por_oc.values()]
        vinculos = (
            db.session.query(
                ViagemParada.solicitacao_id,
                ViagemParada.status,
                Viagem.id,
                Viagem.codigo,
                Viagem.status,
                Viagem.liberada,
            )
            .join(Viagem, Viagem.id == ViagemParada.viagem_id)
            .filter(ViagemParada.solicitacao_id.in_(ids))
            .filter(filtro_vinculo_solicitacao())
            .order_by(Viagem.id.desc())
            .all()
        )
        for solicitacao_id, parada_status, viagem_id, viagem_codigo, viagem_status, viagem_liberada in vinculos:
            sid = int(solicitacao_id)
            if sid in viagem_por_solicitacao:
                continue
            viagem_por_solicitacao[sid] = {
                "id": int(viagem_id),
                "codigo": str(viagem_codigo or "").strip() or f"VG-{viagem_id}",
                "status": str(viagem_status or "").strip(),
                "parada_status": str(parada_status or "").strip(),
                "liberada": bool(viagem_liberada),
            }

    eventos: list[dict] = []
    dias: dict[str, dict] = {}
    total_coletas = total_entregas = sem_viagem = atrasadas = 0
    for row in eventos_base:
        previsao = row["previsao"]
        numero_oc = row["numero_oc"]
        status_oc_nome = row["status_oc_nome"]
        oc_recebida = _oc_ja_recebida(status_oc_nome)
        solicitacao = solicitacao_por_oc.get(numero_oc)
        viagem = viagem_por_solicitacao.get(int(solicitacao.id)) if solicitacao else None
        risco = "normal"
        if previsao < hoje:
            risco = "atrasado"
            atrasadas += 1
        elif previsao == hoje:
            risco = "hoje"
        elif previsao <= (hoje + timedelta(days=3)):
            risco = "proximos_3"

        tipo_logistico = row["tipo_logistico"]
        if tipo_logistico == "COLETA":
            total_coletas += 1
            if not viagem:
                sem_viagem += 1
        else:
            total_entregas += 1

        can_schedule = bool(tipo_logistico == "COLETA" and not viagem and not oc_recebida and _is_admin_or_compras())
        data_key = previsao.isoformat()

        cached_risco = _RECEBIMENTO_RISCO_CACHE.get(numero_oc) if numero_oc else None
        if isinstance(cached_risco, dict):
            risco_estoque = str(cached_risco.get("risco_estoque") or "sem_base_calculo")
            risco_estoque_label = str(cached_risco.get("risco_estoque_label") or "Sem base de cálculo")
            risco_estoque_detalhe = str(
                cached_risco.get("risco_estoque_detalhe") or "Sem itens válidos da OC para cálculo de cobertura."
            )
        else:
            risco_estoque = "pendente"
            risco_estoque_label = "Calculando..."
            risco_estoque_detalhe = "Risco de estoque será carregado ao abrir o dia."
        dia_ref = dias.setdefault(
            data_key,
            {
                "data": data_key,
                "qtd_total": 0,
                "qtd_coletas": 0,
                "qtd_entregas": 0,
                "qtd_sem_viagem": 0,
                "qtd_atrasadas": 0,
                "qtd_recebidas": 0,
                "qtd_pendentes": 0,
            },
        )
        dia_ref["qtd_total"] += 1
        if oc_recebida:
            dia_ref["qtd_recebidas"] += 1
        else:
            dia_ref["qtd_pendentes"] += 1
        if tipo_logistico == "COLETA":
            dia_ref["qtd_coletas"] += 1
        else:
            dia_ref["qtd_entregas"] += 1
        if tipo_logistico == "COLETA" and not viagem:
            dia_ref["qtd_sem_viagem"] += 1
        if risco == "atrasado":
            dia_ref["qtd_atrasadas"] += 1

        eventos.append(
            {
                "data": data_key,
                "numero_oc": numero_oc,
                "fornecedor": row["fornecedor"],
                "status_oc": status_oc_nome,
                "oc_recebida": oc_recebida,
                "oc_recebida_label": "Recebida" if oc_recebida else "Pendente",
                "tipo_logistico": tipo_logistico,
                "tipo_logistico_label": "Coleta (nossa frota)" if tipo_logistico == "COLETA" else "Entrega do fornecedor",
                "risco": risco,
                "risco_estoque": risco_estoque,
                "risco_estoque_label": risco_estoque_label,
                "risco_estoque_detalhe": risco_estoque_detalhe,
                "solicitacao": {
                    "id": int(solicitacao.id),
                    "codigo": str(solicitacao.codigo or f"LOG-{solicitacao.id}").strip(),
                    "status": str(solicitacao.status or "").strip(),
                } if solicitacao else None,
                "viagem": viagem,
                "pode_programar_coleta": can_schedule,
                "programar_hint": "Cria solicitação de coleta na Central de Viagens" if can_schedule else "",
            }
        )

    pico_dia = max((d["qtd_total"] for d in dias.values()), default=0)
    payload = {
        "visao": visao,
        "modo_mensal_habilitado": bool(admin_mode),
        "mes": f"{ano:04d}-{mes:02d}",
        "data_ref": referencia.isoformat(),
        "inicio": inicio.isoformat(),
        "fim": fim.isoformat(),
        "resumo": {
            "total": len(eventos),
            "coletas": total_coletas,
            "entregas": total_entregas,
            "coletas_sem_viagem": sem_viagem,
            "atrasadas": atrasadas,
            "pico_dia": pico_dia,
            "dias_com_recebimento": sum(1 for d in dias.values() if int(d.get("qtd_total") or 0) > 0),
        },
        "dias": sorted(dias.values(), key=lambda d: d["data"]),
        "eventos": sorted(eventos, key=lambda e: (e["data"], e["tipo_logistico"], e["numero_oc"])),
        "aviso": "",
    }
    _RECEBIMENTO_CACHE[cache_key] = dict(payload)
    return jsonify(payload)


@agendamento_bp.route("/api/logistica/recebimento/calendario/risco-estoque", methods=["POST"])
@permission_required_any("PAGE_LOGISTICA_AGENDAMENTO", "PAGE_LOGISTICA_SOLICITACAO")
def recebimento_calendario_risco_estoque():
    payload = request.get_json(silent=True) or {}
    ocs = payload.get("ocs") if isinstance(payload, dict) else None
    if not isinstance(ocs, list):
        return jsonify({"error": "Informe uma lista de OCs em 'ocs'."}), 400

    ocs_limpo = [str(oc or "").strip() for oc in ocs if str(oc or "").strip()][:300]
    riscos = _calcular_risco_estoque_por_ocs(ocs_limpo)
    return jsonify({"sucesso": True, "riscos": riscos})


@agendamento_bp.route("/api/logistica/recebimento/calendario/relatorio-dia")
@permission_required_any("PAGE_LOGISTICA_AGENDAMENTO", "PAGE_LOGISTICA_SOLICITACAO")
def recebimento_calendario_relatorio_dia():
    data_ref = str(request.args.get("data") or "").strip()
    alvo = _to_date(data_ref)
    if not alvo:
        return jsonify({"error": "Parâmetro 'data' inválido. Use YYYY-MM-DD."}), 400

    inicio = alvo
    fim = alvo
    ocs = compras_service.ordens_compra_entregas(limite=5000)
    cif_rows = compras_service.ordens_compra_cif_recentes(janela_dias=730, limite=5000)
    cif_por_oc: dict[str, bool] = {}
    for row in cif_rows:
        oc_num = str(row.get("cod_ordem_compra") or "").strip()
        if not oc_num or oc_num in cif_por_oc:
            continue
        cif_por_oc[oc_num] = _oc_modalidade_cif(row.get("oc_json"))

    eventos = []
    for row in ocs:
        previsao = _to_date(row.get("previsao_entrega"))
        if not previsao or previsao < inicio or previsao > fim:
            continue
        numero_oc = str(row.get("cod_ordem_compra") or "").strip()
        if not numero_oc:
            continue
        is_coleta = bool(cif_por_oc.get(numero_oc, False))
        eventos.append(
            {
                "data": previsao.isoformat(),
                "numero_oc": numero_oc,
                "fornecedor": str(row.get("fornecedor") or "").strip() or "(Sem fornecedor)",
                "status_oc": str(row.get("status_oc_nome") or "").strip(),
                "programacao": "Coleta" if is_coleta else "Entrega fornecedor",
            }
        )

    nome_arquivo = f"recebimento_{alvo.strftime('%Y%m%d')}.csv"
    stream = io.StringIO()
    writer = csv.writer(stream, delimiter=";")
    writer.writerow(["Data", "OC", "Fornecedor", "Programacao", "Status OC"])
    for evento in sorted(eventos, key=lambda e: e["numero_oc"]):
        writer.writerow(
            [
                evento.get("data") or "",
                evento.get("numero_oc") or "",
                evento.get("fornecedor") or "",
                evento.get("programacao") or "",
                evento.get("status_oc") or "",
            ]
        )

    payload = ("\ufeff" + stream.getvalue()).encode("utf-8")
    return send_file(
        io.BytesIO(payload),
        mimetype="text/csv; charset=utf-8",
        as_attachment=True,
        download_name=nome_arquivo,
    )


@agendamento_bp.route("/api/logistica/recebimento/calendario/programar-coleta", methods=["POST"])
@permission_required_any("PAGE_LOGISTICA_AGENDAMENTO", "PAGE_LOGISTICA_SOLICITACAO")
def recebimento_calendario_programar_coleta():
    if not _is_admin_or_compras():
        return jsonify({"error": "Somente Compras e Administrador podem programar coleta."}), 403

    payload = request.get_json(silent=True) or {}
    numero_oc = str(payload.get("numero_oc") or "").strip()
    if not numero_oc:
        return jsonify({"error": "Informe o número da OC."}), 400

    existente = (
        _query_solicitacoes_visiveis()
        .filter(
            AgendamentoSolicitacao.tipo == "COLETA",
            AgendamentoSolicitacao.numero_oc == numero_oc,
            AgendamentoSolicitacao.status != "Cancelada",
        )
        .first()
    )
    if existente:
        return jsonify(
            {
                "sucesso": True,
                "ja_existia": True,
                "mensagem": f"A OC {numero_oc} já está na Central ({existente.codigo or ('LOG-' + str(existente.id))}).",
                "solicitacao_id": int(existente.id),
                "central_url": f"/logistica/viagens?tab=COLETA&q={numero_oc}",
            }
        )

    consulta = consultar_oc_agendamento(numero_oc)
    if not consulta.get("encontrada"):
        return jsonify({"error": consulta.get("error") or "OC não encontrada na bridge."}), 404

    parceiro = consulta.get("fornecedor") if isinstance(consulta.get("fornecedor"), dict) else {}
    parceiro_payload = {
        "codigo": str(parceiro.get("codigo") or "").strip(),
        "nome": str(parceiro.get("nome") or parceiro.get("razao_social") or "").strip(),
        "razao_social": str(parceiro.get("razao_social") or parceiro.get("nome") or "").strip(),
        "cnpj_cpf": str(parceiro.get("cnpj_cpf") or "").strip(),
        "contato": str(parceiro.get("contato") or "").strip(),
        "telefone": str(parceiro.get("telefone") or "").strip(),
        "email": str(parceiro.get("email") or "").strip(),
        "logradouro": str(parceiro.get("logradouro") or "").strip() or "Endereço de coleta a confirmar",
        "numero": str(parceiro.get("numero") or "").strip(),
        "complemento": str(parceiro.get("complemento") or "").strip(),
        "bairro": str(parceiro.get("bairro") or "").strip(),
        "cidade": str(parceiro.get("cidade") or "").strip() or "A confirmar",
        "uf": (str(parceiro.get("uf") or "").strip()[:2] or "SP").upper(),
        "cep": str(parceiro.get("cep") or "").strip(),
        "observacoes": str(consulta.get("warning") or "").strip(),
    }

    try:
        data_liberacao = _parse_datetime(payload.get("data_liberacao"), "a data de liberação")
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    observacao_coleta = str(payload.get("observacao") or "").strip()
    usuario = session.get("username", "sistema")
    agora = agora_br()
    fonte = consulta.get("fonte") if isinstance(consulta.get("fonte"), dict) else {}
    sol = AgendamentoSolicitacao(
        tipo="COLETA",
        status="Pendente",
        prioridade="Media",
        prazo_limite=None,
        data_desejada=None,
        solicitante=usuario,
        criado_em=agora,
        atualizado_em=agora,
        documento_tipo="OC",
        documento_numero=numero_oc,
        numero_oc=numero_oc,
        origem_documento="ORDEM_DE_COMPRA",
        observacoes_solicitante=observacao_coleta or "Coleta gerada automaticamente pelo calendário de recebimento.",
        observacoes_logistica=(f"Bridge: {fonte.get('label')}" if fonte.get("label") else "Gerada via bridge de compras."),
        payload_origem=_json_text(
            {
                "origem": "calendario_recebimento",
                "numero_oc": numero_oc,
                "fonte": fonte,
                "warning": consulta.get("warning") or "",
            }
        ),
    )
    ok, msg = _aplicar_parceiro(sol, parceiro_payload, "Fornecedor")
    if not ok:
        return jsonify({"error": msg or "Não foi possível aplicar os dados do fornecedor retornados pela bridge."}), 409

    db.session.add(sol)
    db.session.flush()
    sol.codigo = f"LOG-{agora.strftime('%Y%m%d')}-{sol.id:04d}"

    itens = consulta.get("itens") if isinstance(consulta.get("itens"), list) else []
    if not _sincronizar_itens(sol, itens):
        _sincronizar_itens(
            sol,
            [
                {
                    "descricao": f"Coleta referente à OC {numero_oc}",
                    "quantidade": 1,
                    "unidade": "UN",
                    "volumes": 1,
                    "observacoes": "Item padrão criado automaticamente.",
                }
            ],
        )

    _registrar_historico(
        sol.id,
        evento="CRIADA_OC_BRIDGE",
        usuario=usuario,
        status_novo="Pendente",
        detalhe=f"Solicitação criada a partir da OC {numero_oc} via calendário de recebimento.",
        payload={"numero_oc": numero_oc, "fonte": fonte},
    )
    if data_liberacao or observacao_coleta:
        detalhes_salvos = criar_ou_atualizar_detalhes_coleta(
            solicitacao_id=sol.id,
            data_liberacao=data_liberacao,
            observacao=observacao_coleta,
            usuario=usuario,
        )
        if not detalhes_salvos:
            return jsonify({"error": "A coleta foi criada, mas não foi possível salvar os detalhes de liberação."}), 500
    else:
        db.session.commit()
    return jsonify(
        {
            "sucesso": True,
            "ja_existia": False,
            "mensagem": f"Coleta da OC {numero_oc} criada na Central.",
            "solicitacao_id": int(sol.id),
            "solicitacao_codigo": str(sol.codigo or "").strip(),
            "central_url": f"/logistica/viagens?tab=COLETA&q={numero_oc}",
        }
    )


def _is_origem_automatica(row: AgendamentoSolicitacao) -> bool:
    origem = str(row.origem_documento or "").strip()
    if str(row.tipo or "").strip() == "COLETA":
        return origem in {"ORDEM_DE_COMPRA", "AutoCIF"}
    if str(row.tipo or "").strip() == "ENTREGA":
        return origem in {"AutoCIF", "AutoDAP", "ROMANEIO"}
    return False


def _is_origem_central_solicitante(row: AgendamentoSolicitacao) -> bool:
    return str(row.origem_documento or "").strip() == "SOLICITACAO_USUARIO"


def _filtro_solicitacao_visivel():
    return true()


def _query_solicitacoes_visiveis():
    return AgendamentoSolicitacao.query.filter(_filtro_solicitacao_visivel())


def _get_solicitacao_visivel(solicitacao_id: int) -> AgendamentoSolicitacao | None:
    return _query_solicitacoes_visiveis().filter(AgendamentoSolicitacao.id == solicitacao_id).first()


def _normalizar_cabecalho(texto: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(texto or "").strip().lower())


def _parse_float_br(valor) -> float | None:
    texto = str(valor or "").strip()
    if not texto:
        return None
    texto = texto.replace(".", "").replace(",", ".") if "," in texto else texto
    try:
        return float(texto)
    except (TypeError, ValueError):
        return None


def _parse_data_livre(valor) -> datetime | None:
    if isinstance(valor, datetime):
        return valor
    texto = str(valor or "").strip()
    if not texto:
        return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d/%m/%Y %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(texto[:19], fmt)
        except ValueError:
            continue
    return None


def _extrair_linhas_oc_upload(file_storage) -> list[dict]:
    nome = str(getattr(file_storage, "filename", "") or "").strip()
    ext = nome.rsplit(".", 1)[-1].lower() if "." in nome else ""
    if ext not in {"csv", "xlsx", "xls"}:
        raise ValueError("Formato inválido. Envie arquivo XLSX, XLS ou CSV.")

    rows: list[list] = []
    if ext == "csv":
        raw = file_storage.read()
        try:
            file_storage.seek(0)
        except Exception:
            pass
        text = raw.decode("utf-8-sig", errors="ignore")
        reader = csv.reader(io.StringIO(text), delimiter=";")
        rows = [list(r) for r in reader]
        if len(rows) <= 1 or len(rows[0]) == 1:
            reader = csv.reader(io.StringIO(text), delimiter=",")
            rows = [list(r) for r in reader]
    else:
        if load_workbook is None:
            raise ValueError("Dependência openpyxl indisponível para leitura de XLSX/XLS.")
        data = file_storage.read()
        try:
            file_storage.seek(0)
        except Exception:
            pass
        wb = load_workbook(filename=io.BytesIO(data), read_only=True, data_only=True)
        try:
            ws = wb.active
            rows = [list(r) for r in ws.iter_rows(values_only=True)]
        finally:
            wb.close()

    if not rows:
        raise ValueError("Arquivo vazio.")

    header = [_normalizar_cabecalho(c) for c in rows[0]]
    idx = {h: i for i, h in enumerate(header) if h}

    def col(*aliases):
        for alias in aliases:
            if alias in idx:
                return idx[alias]
        return None

    c_oc = col("oc", "numerooc", "ordemdecompra", "ordemcompra", "nrooc")
    c_forn = col("fornecedor", "nomefornecedor", "razaosocial", "parceiro")
    c_cid = col("cidade", "cidadeorigem")
    c_uf = col("uf", "estado")
    c_val = col("valor", "valoroc", "valortotal", "total")
    c_data = col("dataprevista", "previsao", "previsaodeentrega", "dataentrega")
    c_transp = col("transportadora", "transporte")
    c_end = col("endereco", "logradouro", "localcoleta")

    parsed: list[dict] = []
    for line_no, row in enumerate(rows[1:], start=2):
        if not row or not any(str(v or "").strip() for v in row):
            continue
        numero_oc = str(row[c_oc] if c_oc is not None and c_oc < len(row) else "").strip()
        fornecedor = str(row[c_forn] if c_forn is not None and c_forn < len(row) else "").strip()
        cidade = str(row[c_cid] if c_cid is not None and c_cid < len(row) else "").strip()
        uf = str(row[c_uf] if c_uf is not None and c_uf < len(row) else "").strip().upper()[:2]
        valor_raw = row[c_val] if c_val is not None and c_val < len(row) else ""
        data_raw = row[c_data] if c_data is not None and c_data < len(row) else ""
        transportadora = str(row[c_transp] if c_transp is not None and c_transp < len(row) else "").strip()
        endereco = str(row[c_end] if c_end is not None and c_end < len(row) else "").strip()

        valor = _parse_float_br(valor_raw)
        data_prevista = _parse_data_livre(data_raw)
        parsed.append(
            {
                "line": line_no,
                "numero_oc": numero_oc,
                "fornecedor": fornecedor,
                "cidade": cidade,
                "uf": uf,
                "valor": valor,
                "valor_raw": str(valor_raw or "").strip(),
                "data_prevista": data_prevista,
                "data_prevista_raw": str(data_raw or "").strip(),
                "transportadora": transportadora,
                "endereco": endereco,
            }
        )
    return parsed


def _validar_linhas_oc(rows: list[dict]) -> tuple[list[dict], list[str]]:
    validas: list[dict] = []
    erros: list[str] = []
    for row in rows:
        faltas = []
        if not row.get("numero_oc"):
            faltas.append("Número da OC")
        if not row.get("fornecedor"):
            faltas.append("Fornecedor")
        if not row.get("cidade"):
            faltas.append("Cidade")
        if not row.get("uf"):
            faltas.append("UF")
        if row.get("valor") is None:
            faltas.append("Valor")
        if row.get("data_prevista") is None:
            faltas.append("Data Prevista")
        if faltas:
            erros.append(f"Linha {row.get('line')}: faltando/invalidos -> {', '.join(faltas)}")
            continue
        validas.append(row)
    return validas, erros


def _kanban_coluna(registro: AgendamentoSolicitacao, veiculo: AgendamentoVeiculo | None) -> str:
    status = str(registro.status or "").strip()
    if status == "Concluida":
        return "concluido"
    if status == "Cancelada":
        return "cancelada"
    if status in {"Alocada", "EmAndamento", "EmRota"} and veiculo and str(veiculo.codigo or "").strip().upper() in VEICULOS_KANBAN:
        return str(veiculo.codigo or "").strip().upper()
    return "pendentes"


def _intervalo_planejado(
    registro: AgendamentoSolicitacao,
    *,
    veiculo: AgendamentoVeiculo | None = None,
    inicio_override: datetime | None = None,
    fim_override: datetime | None = None,
) -> tuple[datetime | None, datetime | None]:
    inicio = inicio_override or registro.data_hora_saida_prevista
    if not inicio:
        return None, None
    fim = fim_override or registro.data_hora_retorno_prevista
    if fim and fim > inicio:
        return inicio, fim
    veiculo_ref = veiculo or (AgendamentoVeiculo.query.get(registro.veiculo_id) if registro.veiculo_id else None)
    duracao = int(
        getattr(veiculo_ref, "duracao_padrao_min", 0)
        or current_app.config.get("AGENDAMENTO_DURACAO_PADRAO_MINUTOS", 120)
    )
    return inicio, inicio + timedelta(minutes=max(30, duracao))


def _serializar_item(item: AgendamentoSolicitacaoItem) -> dict:
    return {
        "id": item.id,
        "sequencia": int(item.sequencia or 0),
        "codigo_item": str(item.codigo_item or "").strip(),
        "descricao": str(item.descricao or "").strip(),
        "quantidade": float(item.quantidade or 0.0),
        "unidade": str(item.unidade or "").strip(),
        "volumes": float(item.volumes or 0.0),
        "observacoes": str(item.observacoes or "").strip(),
    }


def _serializar_historico(item: AgendamentoSolicitacaoHistorico) -> dict:
    return {
        "id": item.id,
        "evento": str(item.evento or "").strip(),
        "status_anterior": str(item.status_anterior or "").strip(),
        "status_novo": str(item.status_novo or "").strip(),
        "usuario": str(item.usuario or "").strip(),
        "detalhe": str(item.detalhe or "").strip(),
        "criado_em": item.criado_em.strftime("%d/%m/%Y %H:%M") if item.criado_em else "",
    }


def _serializar_solicitacao(
    registro: AgendamentoSolicitacao,
    *,
    veiculo: AgendamentoVeiculo | None = None,
    itens: list[AgendamentoSolicitacaoItem] | None = None,
    historico: list[AgendamentoSolicitacaoHistorico] | None = None,
) -> dict:
    payload_origem = {}
    if registro.payload_origem:
        try:
            payload_origem = json.loads(registro.payload_origem)
        except Exception:
            payload_origem = {}
    anexo = _extrair_anexo_payload(payload_origem)
    tipo = str(registro.tipo or "").strip()
    detalhes_coleta = obter_detalhes_coleta(registro.id) if tipo == "COLETA" else None
    responsavel_origem = str(registro.solicitante or "").strip()
    responsavel_origem_label = "Coleta inserida por" if tipo == "COLETA" else "Solicitacao inserida por"
    if tipo == "ENTREGA":
        responsavel_origem_label = "Romaneio autorizado por"
        try:
            romaneio_id = int(payload_origem.get("romaneio_id") or 0)
        except (TypeError, ValueError):
            romaneio_id = 0
        romaneio = db.session.get(ExpedicaoRomaneio, romaneio_id) if romaneio_id else None
        responsavel_origem = str(
            getattr(romaneio, "expedido_por", None)
            or getattr(romaneio, "atualizado_por", None)
            or getattr(romaneio, "criado_por", None)
            or payload_origem.get("responsavel_emissao")
            or responsavel_origem
        ).strip()
    endereco = {
        "logradouro": str(registro.logradouro or "").strip(),
        "numero": str(registro.numero or "").strip(),
        "complemento": str(registro.complemento or "").strip(),
        "bairro": str(registro.bairro or "").strip(),
        "cidade": str(registro.cidade or "").strip(),
        "uf": str(registro.uf or "").strip(),
        "cep": str(registro.cep or "").strip(),
        "observacoes": str(registro.observacoes_endereco or "").strip(),
    }
    prazo = registro.prazo_limite
    atrasada = bool(prazo and prazo < agora_br() and str(registro.status or "").strip() not in {"Concluida", "Cancelada"})
    return {
        "id": registro.id,
        "codigo": str(registro.codigo or f"LOG-{registro.id}").strip(),
        "tipo": tipo,
        "tipo_label": {"COLETA": "Coleta", "ENTREGA": "Entrega", "AVULSA": "Avulsa"}.get(tipo, tipo),
        "status": str(registro.status or "").strip(),
        "status_label": status_label_agendamento(registro.status),
        "prioridade": str(registro.prioridade or "").strip(),
        "prioridade_label": prioridade_label_agendamento(registro.prioridade),
        "solicitante": str(registro.solicitante or "").strip(),
        "responsavel_origem": responsavel_origem,
        "responsavel_origem_label": responsavel_origem_label,
        "criado_em": registro.criado_em.strftime("%d/%m/%Y %H:%M") if registro.criado_em else "",
        "documento_tipo": str(registro.documento_tipo or "").strip(),
        "documento_numero": str(registro.documento_numero or "").strip(),
        "numero_oc": str(registro.numero_oc or "").strip(),
        "numero_nf": str(registro.numero_nf or "").strip(),
        "orcamento": str(getattr(registro, "orcamento", "") or "").strip(),
        "romaneio_numero": str(payload_origem.get("romaneio_numero") or "").strip(),
        "origem_documento": str(registro.origem_documento or "").strip(),
        "origem_documento_label": _origem_documento_label(registro.origem_documento),
        "parceiro_tipo": str(registro.parceiro_tipo or "").strip(),
        "parceiro_codigo": str(registro.parceiro_codigo or "").strip(),
        "parceiro_nome": str(registro.parceiro_nome or "").strip(),
        "parceiro_razao_social": str(registro.parceiro_razao_social or "").strip(),
        "parceiro_documento": str(registro.parceiro_documento or "").strip(),
        "contato": str(registro.contato or "").strip(),
        "telefone": str(registro.telefone or "").strip(),
        "email": str(registro.email or "").strip(),
        "endereco": endereco,
        "endereco_formatado": formatar_endereco_logistico(endereco),
        "observacoes_solicitante": str(registro.observacoes_solicitante or "").strip(),
        "observacao_coleta": str((detalhes_coleta or {}).get("observacao") or "").strip(),
        "data_liberacao": (
            detalhes_coleta["data_liberacao"].isoformat(timespec="minutes")
            if detalhes_coleta and detalhes_coleta.get("data_liberacao") else ""
        ),
        "data_liberacao_label": (
            detalhes_coleta["data_liberacao"].strftime("%d/%m/%Y %H:%M")
            if detalhes_coleta and detalhes_coleta.get("data_liberacao") else ""
        ),
        "status_liberacao": str((detalhes_coleta or {}).get("status_liberacao") or "").strip(),
        "aguardando_liberacao": coleta_aguardando_liberacao(detalhes_coleta),
        "correios": bool(payload_origem.get("correios")),
        "correios_codigo_retirada": str(payload_origem.get("correios_codigo_retirada") or "").strip(),
        "coleta_parcial": bool(payload_origem.get("coleta_parcial")),
        "observacoes_logistica": str(registro.observacoes_logistica or "").strip(),
        "motivo_cancelamento": str(registro.motivo_cancelamento or "").strip(),
        "data_desejada": registro.data_desejada.isoformat(timespec="minutes") if registro.data_desejada else "",
        "data_desejada_label": registro.data_desejada.strftime("%d/%m/%Y %H:%M") if registro.data_desejada else "",
        "cancelamento_pendente": bool(registro.cancelamento_pendente),
        "cancelamento_solicitado_por": str(registro.cancelamento_solicitado_por or "").strip(),
        "cancelamento_motivo_pendente": str(registro.cancelamento_motivo_pendente or "").strip(),
        "departamento_solicitante": str(registro.departamento_solicitante or "").strip(),
        "tempo_estimado_min": int(registro.tempo_estimado_min) if registro.tempo_estimado_min else None,
        "prazo_limite": prazo.isoformat(timespec="minutes") if prazo else "",
        "prazo_limite_label": prazo.strftime("%d/%m/%Y %H:%M") if prazo else "",
        "data_hora_saida_prevista": registro.data_hora_saida_prevista.isoformat(timespec="minutes") if registro.data_hora_saida_prevista else "",
        "data_hora_saida_prevista_label": registro.data_hora_saida_prevista.strftime("%d/%m/%Y %H:%M") if registro.data_hora_saida_prevista else "",
        "data_hora_retorno_prevista": registro.data_hora_retorno_prevista.isoformat(timespec="minutes") if registro.data_hora_retorno_prevista else "",
        "data_hora_retorno_prevista_label": registro.data_hora_retorno_prevista.strftime("%d/%m/%Y %H:%M") if registro.data_hora_retorno_prevista else "",
        "data_hora_saida_real": registro.data_hora_saida_real.isoformat(timespec="minutes") if registro.data_hora_saida_real else "",
        "data_hora_saida_real_label": registro.data_hora_saida_real.strftime("%d/%m/%Y %H:%M") if registro.data_hora_saida_real else "",
        "data_hora_retorno_real": registro.data_hora_retorno_real.isoformat(timespec="minutes") if registro.data_hora_retorno_real else "",
        "data_hora_retorno_real_label": registro.data_hora_retorno_real.strftime("%d/%m/%Y %H:%M") if registro.data_hora_retorno_real else "",
        "qtd_itens": int(registro.qtd_itens or 0),
        "qtd_volumes": float(registro.qtd_volumes or 0.0),
        "resumo_itens": str(registro.resumo_itens or "").strip(),
        "motorista": {
            "id": registro.motorista_id,
            "nome": str(registro.motorista_nome or "").strip(),
        } if registro.motorista_id or str(registro.motorista_nome or "").strip() else None,
        "km_estimado": float(registro.km_estimado) if registro.km_estimado is not None else None,
        "km_estimado_retorno": float(registro.km_estimado_retorno) if registro.km_estimado_retorno is not None else None,
        "waze_url": montar_waze_url_agendamento(
            {
                **endereco,
                "latitude": registro.destino_latitude,
                "longitude": registro.destino_longitude,
            }
        ),
        "google_maps_url": montar_waze_url_agendamento(
            {
                **endereco,
                "latitude": registro.destino_latitude,
                "longitude": registro.destino_longitude,
            }
        ),
        "veiculo": {
            "id": veiculo.id,
            "codigo": str(veiculo.codigo or "").strip(),
            "nome": str(veiculo.nome_exibicao or veiculo.codigo or "").strip(),
            "cor": str(veiculo.cor_kanban or "").strip(),
        } if veiculo else None,
        "kanban_coluna": _kanban_coluna(registro, veiculo),
        "atrasada": atrasada,
        "itens": [_serializar_item(item) for item in itens or []],
        "historico": [_serializar_historico(item) for item in historico or []],
        "anexo": {
            "nome_original": str(anexo.get("nome_original") or "").strip(),
            "nome_arquivo": str(anexo.get("nome_arquivo") or "").strip(),
            "caminho_relativo": str(anexo.get("caminho_relativo") or "").strip(),
            "mimetype": str(anexo.get("mimetype") or "").strip(),
            "url": f"/api/logistica/central-viagens/solicitacoes/{registro.id}/anexo" if anexo.get("caminho_relativo") else "",
        },
    }


def _ordenar_cards(cards: list[dict]) -> list[dict]:
    return sorted(
        cards,
        key=lambda card: (
            PRIORIDADE_ORDEM.get(str(card.get("prioridade") or ""), 99),
            str(card.get("prazo_limite") or "9999-12-31T23:59"),
            str(card.get("data_hora_saida_prevista") or "9999-12-31T23:59"),
            str(card.get("codigo") or ""),
        ),
    )


@agendamento_bp.route("/api/logistica/agendamento-veiculos/dashboard")
@permission_required("PAGE_LOGISTICA_AGENDAMENTO")
def dashboard_agendamento_veiculos():
    ensure_cadastros_base_carregados()
    sincronizar_motoristas_usuarios(commit=True)
    _auto_transicao_em_andamento()
    termo = str(request.args.get("q") or "").strip()
    status = str(request.args.get("status") or "").strip()
    tipo = str(request.args.get("tipo") or "").strip().upper()
    prioridade = str(request.args.get("prioridade") or "").strip()
    incluir_canceladas = str(request.args.get("incluir_canceladas") or "").strip().lower() in {"1", "true", "sim"}

    query = _query_solicitacoes_visiveis()
    if not incluir_canceladas:
        query = query.filter(AgendamentoSolicitacao.status != "Cancelada")
    if status:
        query = query.filter(AgendamentoSolicitacao.status == status)
    if tipo:
        query = query.filter(AgendamentoSolicitacao.tipo == tipo)
    if prioridade:
        query = query.filter(AgendamentoSolicitacao.prioridade == prioridade)
    if termo:
        like = f"%{termo}%"
        query = query.filter(
            or_(
                AgendamentoSolicitacao.codigo.ilike(like),
                AgendamentoSolicitacao.documento_numero.ilike(like),
                AgendamentoSolicitacao.numero_oc.ilike(like),
                AgendamentoSolicitacao.numero_nf.ilike(like),
                AgendamentoSolicitacao.orcamento.ilike(like),
                AgendamentoSolicitacao.parceiro_nome.ilike(like),
                AgendamentoSolicitacao.parceiro_razao_social.ilike(like),
                AgendamentoSolicitacao.parceiro_documento.ilike(like),
                AgendamentoSolicitacao.solicitante.ilike(like),
                AgendamentoSolicitacao.cidade.ilike(like),
            )
        )

    veiculos = {row.id: row for row in listar_veiculos_agendamento()}
    motoristas = listar_motoristas_agendamento()
    cards = [_serializar_solicitacao(row, veiculo=veiculos.get(row.veiculo_id)) for row in query.order_by(AgendamentoSolicitacao.criado_em.desc()).all()]
    colunas = {"pendentes": [], "IVECO": [], "SAVEIRO": [], "concluido": []}
    for card in cards:
        coluna = card.get("kanban_coluna")
        if coluna in colunas:
            colunas[coluna].append(card)
    return jsonify(
        {
            "resumo": {
                "total": len(cards),
                "pendentes": sum(1 for card in cards if card.get("status") in {"Pendente", "EmAnalise"}),
                "alocadas": sum(1 for card in cards if card.get("status") == "Alocada"),
                "em_andamento": sum(1 for card in cards if card.get("status") == "EmAndamento"),
                "em_rota": sum(1 for card in cards if card.get("status") == "EmRota"),
                "concluidas": sum(1 for card in cards if card.get("status") == "Concluida"),
                "cancelamentos_pendentes": sum(1 for card in cards if card.get("cancelamento_pendente")),
                "atrasadas": sum(1 for card in cards if card.get("atrasada")),
                "motoristas_ativos": len(motoristas),
            },
            "veiculos": [
                {
                    "id": row.id,
                    "codigo": str(row.codigo or "").strip(),
                    "nome": str(row.nome_exibicao or row.codigo or "").strip(),
                    "cor": str(row.cor_kanban or "").strip(),
                    "janela_conflito_min": int(row.janela_conflito_min or 0),
                    "duracao_padrao_min": int(row.duracao_padrao_min or 0),
                }
                for row in veiculos.values()
            ],
            "motoristas": motoristas,
            "cadastros": resumo_cadastros(),
            "colunas": {key: _ordenar_cards(value) for key, value in colunas.items()},
            "filtros": {"status": list(STATUS_SOLICITACAO), "tipos": list(TIPOS_SOLICITACAO), "prioridades": list(PRIORIDADES_SOLICITACAO)},
        }
    )


def _dia_da_busca(termo: str) -> date | None:
    """'15/11' ou '15/11/2026' -> data. Sem ano: o mais recente que não é futuro."""
    m = re.fullmatch(r"(\d{1,2})/(\d{1,2})(?:/(\d{2}|\d{4}))?", termo.strip())
    if not m:
        return None
    hoje = agora_br().date()
    ano = int(m.group(3)) if m.group(3) else hoje.year
    ano = ano + 2000 if ano < 100 else ano
    try:
        dia = date(ano, int(m.group(2)), int(m.group(1)))
    except ValueError:
        return None
    if not m.group(3) and dia > hoje:
        dia = dia.replace(year=ano - 1)
    return dia


@agendamento_bp.route("/api/logistica/central-viagens/historico")
@permission_required("PAGE_LOGISTICA_AGENDAMENTO")
def historico_central_viagens():
    """Busca em TODAS as solicitações (qualquer status e data), para saber se
    algo já foi coletado/entregue: por OC, NF, orçamento, parceiro, cidade,
    motorista, código da viagem ou por um dia (dd/mm ou dd/mm/aaaa)."""
    termo = str(request.args.get("q") or "").strip()
    if len(termo) < 2:
        return jsonify({"itens": [], "limite": False})
    base = AgendamentoSolicitacao.query.filter(AgendamentoSolicitacao.tipo.in_(["COLETA", "ENTREGA", "AVULSA"]))
    dia = _dia_da_busca(termo)
    if dia:
        conclusao = db.func.coalesce(ViagemParada.saida_real, ViagemParada.chegada_real)
        pela_viagem = db.session.query(ViagemParada.solicitacao_id).filter(
            ViagemParada.solicitacao_id.isnot(None), ViagemParada.status == "Concluida", db.func.date(conclusao) == dia)
        campos = (AgendamentoSolicitacao.concluido_em, AgendamentoSolicitacao.data_hora_saida_real,
                  AgendamentoSolicitacao.data_hora_saida_prevista, AgendamentoSolicitacao.data_desejada,
                  AgendamentoSolicitacao.prazo_limite, AgendamentoSolicitacao.criado_em)
        base = base.filter(or_(AgendamentoSolicitacao.id.in_(pela_viagem), *[db.func.date(c) == dia for c in campos]))
    else:
        like = f"%{termo}%"
        pela_viagem = (db.session.query(ViagemParada.solicitacao_id).join(Viagem, Viagem.id == ViagemParada.viagem_id)
                       .filter(ViagemParada.solicitacao_id.isnot(None), Viagem.codigo.ilike(like)))
        base = base.filter(or_(*[c.ilike(like) for c in (
            AgendamentoSolicitacao.numero_oc, AgendamentoSolicitacao.numero_nf, AgendamentoSolicitacao.documento_numero,
            AgendamentoSolicitacao.orcamento, AgendamentoSolicitacao.codigo, AgendamentoSolicitacao.parceiro_nome,
            AgendamentoSolicitacao.parceiro_razao_social, AgendamentoSolicitacao.parceiro_documento,
            AgendamentoSolicitacao.cidade, AgendamentoSolicitacao.motorista_nome,
        )], AgendamentoSolicitacao.id.in_(pela_viagem)))
    rows = [r for r in base.order_by(AgendamentoSolicitacao.criado_em.desc()).limit(300).all()
            if _is_origem_central_solicitante(r) or _is_origem_automatica(r)][:100]

    viagem_de: dict[int, tuple] = {}
    if rows:
        vinculos = (db.session.query(ViagemParada.solicitacao_id, ViagemParada.status, ViagemParada.saida_real,
                                     ViagemParada.chegada_real, Viagem.id, Viagem.codigo, Viagem.retorno_real)
                    .join(Viagem, Viagem.id == ViagemParada.viagem_id)
                    .filter(ViagemParada.solicitacao_id.in_([r.id for r in rows]), filtro_vinculo_solicitacao())
                    .order_by(Viagem.id.desc()).all())
        for sid, parada_status, saida, chegada, vid, codigo, retorno in vinculos:
            viagem_de.setdefault(int(sid), (parada_status, saida or chegada or (retorno if parada_status == "Concluida" else None), vid, codigo))

    def fmt(d):
        return d.strftime("%d/%m/%Y %H:%M") if isinstance(d, datetime) else (d.strftime("%d/%m/%Y") if d else None)

    itens = []
    for r in rows:
        parada_status, feito_em, vid, codigo = viagem_de.get(r.id, (None, None, None, None))
        if r.status == "Concluida":
            quando = ("Concluída em", fmt(feito_em or r.concluido_em or r.atualizado_em))
        elif r.status == "Cancelada":
            quando = ("Cancelada em", fmt(r.cancelado_em or r.atualizado_em))
        else:
            quando = ("Saída prevista", fmt(r.data_hora_saida_prevista or r.data_desejada or r.prazo_limite))
        itens.append({
            "id": r.id, "tipo": r.tipo, "status": r.status, "status_label": status_label_agendamento(r.status),
            "numero_oc": r.numero_oc, "numero_nf": r.numero_nf, "documento": r.documento_numero, "orcamento": r.orcamento,
            "parceiro": r.parceiro_nome, "cidade": "/".join(x for x in (r.cidade, r.uf) if x),
            "motorista": r.motorista_nome, "pedido_em": fmt(r.criado_em),
            "quando_label": quando[0], "quando": quando[1],
            "viagem": {"id": vid, "codigo": codigo} if vid else None,
        })
    return jsonify({"itens": itens, "limite": len(rows) >= 100, "dia": dia.strftime("%d/%m/%Y") if dia else None})


@agendamento_bp.route("/api/logistica/central-viagens/dashboard")
@permission_required("PAGE_LOGISTICA_AGENDAMENTO")
def dashboard_central_viagens():
    termo = str(request.args.get("q") or "").strip().lower()
    status = str(request.args.get("status") or "").strip()

    query = _query_solicitacoes_visiveis().filter(AgendamentoSolicitacao.tipo.in_(["COLETA", "ENTREGA", "AVULSA"]))
    rows = query.order_by(AgendamentoSolicitacao.criado_em.desc()).limit(800).all()

    # Exibir somente fluxos automaticos e o novo canal de solicitacao do usuario.
    # Isso evita trazer historico manual legado para a Central.
    automaticas = []
    for row in rows:
        if _is_origem_central_solicitante(row) or _is_origem_automatica(row):
            automaticas.append(row)
    if termo:
        def match(row: AgendamentoSolicitacao) -> bool:
            haystack = " ".join(
                [
                    str(row.numero_oc or ""),
                    str(row.numero_nf or ""),
                    str(row.documento_numero or ""),
                    str(row.parceiro_nome or ""),
                    str(row.cidade or ""),
                    str(row.uf or ""),
                    str(row.status or ""),
                    str(row.observacoes_logistica or ""),
                ]
            ).lower()
            return termo in haystack

        automaticas = [row for row in automaticas if match(row)]

    veiculos = {row.id: row for row in listar_veiculos_agendamento()}
    motoristas = listar_motoristas_agendamento()
    cards = [_serializar_solicitacao(row, veiculo=veiculos.get(row.veiculo_id)) for row in automaticas]

    viagem_por_solicitacao: dict[int, dict] = {}
    try:
        ids_solicitacao = [int(c.get("id")) for c in cards if c.get("id") is not None]
        if ids_solicitacao:
            vinculos = (
                db.session.query(
                    ViagemParada.solicitacao_id,
                    ViagemParada.status,
                    Viagem.id,
                    Viagem.codigo,
                    Viagem.status,
                    Viagem.liberada,
                )
                .join(Viagem, Viagem.id == ViagemParada.viagem_id)
                .filter(ViagemParada.solicitacao_id.in_(ids_solicitacao))
                .filter(filtro_vinculo_solicitacao())
                .order_by(Viagem.id.desc())
                .all()
            )
            for solicitacao_id, parada_status, viagem_id, viagem_codigo, viagem_status, viagem_liberada in vinculos:
                sid = int(solicitacao_id)
                if sid in viagem_por_solicitacao:
                    continue
                viagem_por_solicitacao[sid] = {
                    "id": int(viagem_id),
                    "codigo": str(viagem_codigo or "").strip() or f"VG-{viagem_id}",
                    "status": str(viagem_status or "").strip(),
                    "parada_status": str(parada_status or "").strip(),
                    "liberada": bool(viagem_liberada),
                }
    except Exception:
        # Compatibilidade defensiva: em ambientes legados, não quebrar dashboard.
        viagem_por_solicitacao = {}

    # Repara solicitações que o dashboard antigo recolocou em rota após
    # a tentativa frustrada, sem uma nova alocação de veículo/motorista.
    tentativas_nao_realizadas = {
        sid for (sid,) in db.session.query(ViagemParada.solicitacao_id).filter(
            ViagemParada.solicitacao_id.in_([r.id for r in automaticas]),
            ViagemParada.status == "Nao_realizada",
        ).distinct().all()
    }
    rows_por_id = {int(r.id): r for r in automaticas}
    alterou_status = False

    for card in cards:
        sid = int(card.get("id")) if card.get("id") is not None else None
        viagem = viagem_por_solicitacao.get(sid) if sid is not None else None
        card["viagem"] = viagem
        card["viagem_codigo"] = viagem.get("codigo") if viagem else ""
        row = rows_por_id.get(sid)
        if (not viagem and sid in tentativas_nao_realizadas and row
                and not row.veiculo_id and not row.alocado_em
                and card.get("status") in {"Alocada", "EmAndamento", "EmRota"}):
            row.status = card["status"] = "Pendente"
            card["status_label"] = status_label_agendamento("Pendente")
            row.atualizado_em = agora_br()
            alterou_status = True
        if viagem and card.get("status") in {"Pendente", "EmAnalise", "Alocada", "EmAndamento", "EmRota"}:
            status_viagem = str(viagem.get("status") or "").strip()
            status_parada = str(viagem.get("parada_status") or "").strip()
            status_novo = None
            if status_viagem == "Concluida":
                if status_parada == "Nao_realizada":
                    status_novo = "Pendente"
                else:
                    status_novo = "Concluida"
            elif status_viagem == "EmAndamento":
                status_novo = "EmRota"
            elif status_viagem == "Planejada" and card.get("status") in {"Pendente", "EmAnalise", "Alocada"}:
                status_novo = "Alocada"

            if status_novo and status_novo != card.get("status"):
                card["status"] = status_novo
                card["status_label"] = status_label_agendamento(status_novo)

                if sid is not None and sid in rows_por_id:
                    row = rows_por_id[sid]
                    row.status = status_novo
                    row.atualizado_em = agora_br()
                    alterou_status = True

    if alterou_status:
        db.session.commit()

    if status:
        cards = [card for card in cards if card.get("status") == status]

    # Sem aba AVULSA na Central, exibir AVULSA junto de Coletas para não ocultar solicitações.
    coletas = [c for c in cards if c.get("tipo") in {"COLETA", "AVULSA"}]
    entregas = [c for c in cards if c.get("tipo") == "ENTREGA"]
    avulsas = [c for c in cards if c.get("tipo") == "AVULSA"]

    def _pendentes(arr: list[dict]) -> int:
        return sum(1 for c in arr if c.get("status") in {"Pendente", "EmAnalise", "Aprovada", "Alocada"})

    resumo = {
        "coletas_pendentes": _pendentes(coletas),
        "entregas_pendentes": _pendentes(entregas),
        "avulsas_pendentes": _pendentes(avulsas),
        "em_andamento": Viagem.query.filter(Viagem.status == "EmAndamento").count(),
        "finalizadas": sum(1 for c in cards if c.get("status") == "Concluida"),
        "canceladas": sum(1 for c in cards if c.get("status") == "Cancelada"),
        "total": len(cards),
    }

    return jsonify(
        {
            "resumo": resumo,
            "coletas": coletas,
            "entregas": entregas,
            "avulsas": avulsas,
            "counts": {"coletas": len(coletas), "entregas": len(entregas), "avulsas": len(avulsas)},
            "veiculos": [
                {
                    "id": row.id,
                    "codigo": str(row.codigo or "").strip(),
                    "nome": str(row.nome_exibicao or row.codigo or "").strip(),
                }
                for row in veiculos.values()
            ],
            "motoristas": motoristas,
        }
    )


@agendamento_bp.route("/api/logistica/central-viagens/oc/<numero_oc>")
@permission_required_any("PAGE_LOGISTICA_AGENDAMENTO", "PAGE_LOGISTICA_SOLICITACAO")
def central_viagens_consultar_oc(numero_oc: str):
    numero_oc_limpo = str(numero_oc or "").strip()
    if not numero_oc_limpo:
        return jsonify({"error": "Informe o número da OC."}), 400
    resultado = consultar_oc_agendamento(numero_oc_limpo)
    if not resultado.get("encontrada"):
        return jsonify(resultado), 404

    parceiro = resultado.get("fornecedor") if isinstance(resultado.get("fornecedor"), dict) else {}
    estoque_itens, estoque_aviso = _estoque_por_item_oc(resultado)
    return jsonify(
        {
            "encontrada": True,
            "numero_oc": resultado.get("numero_oc") or numero_oc_limpo,
            "fornecedor": parceiro,
            "itens": resultado.get("itens") or [],
            "warning": resultado.get("warning") or "",
            "fonte": resultado.get("fonte") or {},
            "estoque_itens": estoque_itens,
            "estoque_aviso": estoque_aviso,
        }
    )


@agendamento_bp.route("/api/logistica/central-viagens/oc/criar", methods=["POST"])
@permission_required_any("PAGE_LOGISTICA_AGENDAMENTO", "PAGE_LOGISTICA_SOLICITACAO")
def central_viagens_criar_coleta_por_oc():
    if not _is_admin_or_compras():
        return jsonify({"error": "Somente Compras e Administrador podem gerar coleta por OC."}), 403

    payload = request.get_json(silent=True) or {}
    form = request.form if request.form else {}
    numero_oc = str((form.get("numero_oc") if form else None) or payload.get("numero_oc") or "").strip()
    prioridade = str((form.get("prioridade") if form else None) or payload.get("prioridade") or "Media").strip()
    data_liberacao_raw = str((form.get("data_liberacao") if form else None) or payload.get("data_liberacao") or "").strip()
    observacao_coleta = str((form.get("observacao") if form else None) or payload.get("observacao") or "").strip()
    correios_raw = (form.get("correios") if form else None) or payload.get("correios")
    correios = str(correios_raw or "").strip().lower() in {"1", "true", "on", "sim"}

    def _campo(nome: str) -> str:
        return str((form.get(nome) if form else None) or payload.get(nome) or "").strip()

    endereco_correios = {
        "logradouro": _campo("correios_logradouro"),
        "numero": _campo("correios_numero"),
        "bairro": _campo("correios_bairro"),
        "cidade": _campo("correios_cidade"),
        "uf": _campo("correios_uf")[:2].upper(),
        "cep": _campo("correios_cep"),
    }
    codigo_retirada = _campo("correios_codigo_retirada")
    if prioridade not in PRIORIDADES_SOLICITACAO:
        prioridade = "Media"
    if not numero_oc:
        return jsonify({"error": "Informe o número da OC."}), 400
    if correios:
        if not all(endereco_correios[c] for c in ("logradouro", "numero", "bairro", "cidade", "uf")):
            return jsonify({"error": "Informe o endereço completo da agência dos Correios."}), 400
        if not codigo_retirada:
            return jsonify({"error": "Informe o código para retirada do pacote nos Correios."}), 400
    try:
        data_liberacao = _parse_datetime(data_liberacao_raw, "a data de liberação")
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if not data_liberacao:
        return jsonify({"error": "Informe a data/hora em que a coleta estará liberada."}), 400

    existente = (
        _query_solicitacoes_visiveis()
        .filter(
            AgendamentoSolicitacao.tipo == "COLETA",
            AgendamentoSolicitacao.numero_oc == numero_oc,
            AgendamentoSolicitacao.status != "Cancelada",
        )
        .first()
    )

    consulta = consultar_oc_agendamento(numero_oc)
    if not consulta.get("encontrada"):
        return jsonify({"error": consulta.get("error") or "OC não encontrada na bridge."}), 404

    # Nem Compras sabe de antemão se a coleta é parcial. Quem decide é o saldo
    # da OC no ERP: a quantidade dos itens que vem da bridge já é o pendente
    # (comprado - entregue). Sobrou saldo, pode entrar outra coleta da mesma OC.
    coleta_parcial = existente is not None
    if coleta_parcial:
        itens_oc = consulta.get("itens") if isinstance(consulta.get("itens"), list) else []
        saldo_oc = sum(float(item.get("quantidade") or 0) for item in itens_oc if isinstance(item, dict))
        if saldo_oc <= 0:
            return jsonify({"error": f"A OC {numero_oc} já possui coleta na Central e não tem saldo no ERP."}), 409

    parceiro = consulta.get("fornecedor") if isinstance(consulta.get("fornecedor"), dict) else {}
    parceiro_payload = {
        "codigo": str(parceiro.get("codigo") or "").strip(),
        "nome": str(parceiro.get("nome") or parceiro.get("razao_social") or "").strip(),
        "razao_social": str(parceiro.get("razao_social") or parceiro.get("nome") or "").strip(),
        "cnpj_cpf": str(parceiro.get("cnpj_cpf") or "").strip(),
        "contato": str(parceiro.get("contato") or "").strip(),
        "telefone": str(parceiro.get("telefone") or "").strip(),
        "email": str(parceiro.get("email") or "").strip(),
        "logradouro": str(parceiro.get("logradouro") or "").strip() or "Endereço de coleta a confirmar",
        "numero": str(parceiro.get("numero") or "").strip(),
        "complemento": str(parceiro.get("complemento") or "").strip(),
        "bairro": str(parceiro.get("bairro") or "").strip(),
        "cidade": str(parceiro.get("cidade") or "").strip() or "A confirmar",
        "uf": (str(parceiro.get("uf") or "").strip()[:2] or "SP").upper(),
        "cep": str(parceiro.get("cep") or "").strip(),
        "observacoes": str(consulta.get("warning") or "").strip(),
    }
    if correios:
        # O motorista vai até a agência, não ao fornecedor: o endereço da coleta
        # (mapa, rota, ordem de coleta) passa a ser o dos Correios.
        parceiro_payload.update(endereco_correios)
        parceiro_payload["complemento"] = "Agência dos Correios"
        parceiro_payload["observacoes"] = f"Retirada nos Correios. Código: {codigo_retirada}"

    usuario = session.get("username", "sistema")
    agora = agora_br()
    fonte = consulta.get("fonte") if isinstance(consulta.get("fonte"), dict) else {}
    sol = AgendamentoSolicitacao(
        tipo="COLETA",
        status="Pendente",
        prioridade=prioridade,
        prazo_limite=None,
        data_desejada=None,
        solicitante=usuario,
        criado_em=agora,
        atualizado_em=agora,
        documento_tipo="OC",
        documento_numero=numero_oc,
        numero_oc=numero_oc,
        origem_documento="ORDEM_DE_COMPRA",
        observacoes_solicitante=observacao_coleta or "Coleta gerada automaticamente pela Central de Viagens a partir de OC digitada.",
        observacoes_logistica=(f"Bridge: {fonte.get('label')}" if fonte.get("label") else "Gerada via bridge de compras."),
        payload_origem=_json_text(
            {
                "origem": "oc_digitada_central",
                "numero_oc": numero_oc,
                "fonte": fonte,
                "warning": consulta.get("warning") or "",
                # Fica no payload (e não numa coluna) só para a Central pintar a linha;
                # evita migration numa tabela de produção por um sinalizador visual.
                "correios": correios,
                "correios_codigo_retirada": codigo_retirada if correios else "",
                "coleta_parcial": coleta_parcial,
            }
        ),
    )

    ok, msg = _aplicar_parceiro(sol, parceiro_payload, "Fornecedor")
    if not ok:
        return jsonify({"error": msg or "Não foi possível aplicar os dados do fornecedor retornados pela bridge."}), 409

    db.session.add(sol)
    db.session.flush()
    sol.codigo = f"LOG-{agora.strftime('%Y%m%d')}-{sol.id:04d}"

    itens = consulta.get("itens") if isinstance(consulta.get("itens"), list) else []
    if not _sincronizar_itens(sol, itens):
        _sincronizar_itens(
            sol,
            [
                {
                    "descricao": f"Coleta referente à OC {numero_oc}",
                    "quantidade": 1,
                    "unidade": "UN",
                    "volumes": 1,
                    "observacoes": "Item padrão criado automaticamente.",
                }
            ],
        )

    anexo_meta = _salvar_anexo_solicitacao(request.files.get("anexo"), sol.id)
    if anexo_meta:
        _atualizar_payload_origem_anexo(sol, anexo_meta)

    _registrar_historico(
        sol.id,
        evento="CRIADA_OC_BRIDGE",
        usuario=usuario,
        status_novo="Pendente",
        detalhe=f"Solicitação {'de coleta parcial ' if coleta_parcial else ''}criada a partir da OC {numero_oc} via bridge.",
        payload={"numero_oc": numero_oc, "fonte": fonte, "coleta_parcial": coleta_parcial},
    )
    detalhes_salvos = criar_ou_atualizar_detalhes_coleta(
        solicitacao_id=sol.id,
        data_liberacao=data_liberacao,
        observacao=observacao_coleta,
        usuario=usuario,
    )
    if not detalhes_salvos:
        return jsonify({"error": "A coleta foi criada, mas não foi possível salvar a data de liberação e a observação."}), 500

    veiculo = AgendamentoVeiculo.query.get(sol.veiculo_id) if sol.veiculo_id else None
    return jsonify(
        {
            "sucesso": True,
            "solicitacao": _serializar_solicitacao(sol, veiculo=veiculo),
            "pdf_url": f"/api/logistica/central-viagens/solicitacoes/{sol.id}/ordem-coleta.pdf",
        }
    )


@agendamento_bp.route("/api/logistica/central-viagens/solicitacoes/<int:solicitacao_id>/anexo")
@permission_required_any("PAGE_LOGISTICA_AGENDAMENTO", "PAGE_LOGISTICA_SOLICITACAO")
def central_viagens_anexo_solicitacao(solicitacao_id: int):
    row = AgendamentoSolicitacao.query.get(solicitacao_id)
    if not row:
        return jsonify({"error": "Solicitação não encontrada."}), 404

    payload_origem = {}
    if row.payload_origem:
        try:
            payload_origem = json.loads(row.payload_origem) or {}
        except Exception:
            payload_origem = {}
    anexo = _extrair_anexo_payload(payload_origem)
    caminho_relativo = str(anexo.get("caminho_relativo") or "").strip()
    if not caminho_relativo:
        return jsonify({"error": "Esta solicitação não possui anexo."}), 404

    caminho = os.path.join(current_app.instance_path, caminho_relativo)
    if not os.path.isfile(caminho):
        return jsonify({"error": "Arquivo do anexo não encontrado."}), 404

    return send_file(
        caminho,
        mimetype=str(anexo.get("mimetype") or "application/octet-stream") or "application/octet-stream",
        as_attachment=False,
        download_name=str(anexo.get("nome_original") or os.path.basename(caminho)),
    )


@agendamento_bp.route("/api/logistica/central-viagens/solicitacoes/<int:solicitacao_id>/ordem-coleta.pdf")
@permission_required_any("PAGE_LOGISTICA_AGENDAMENTO", "PAGE_LOGISTICA_SOLICITACAO")
def central_viagens_ordem_coleta_pdf(solicitacao_id: int):
    row = AgendamentoSolicitacao.query.get(solicitacao_id)
    if not row:
        return jsonify({"error": "Solicitação não encontrada."}), 404
    if str(row.tipo or "").strip() != "COLETA":
        return jsonify({"error": "Ordem de coleta disponível apenas para solicitações de coleta."}), 409

    itens = (
        AgendamentoSolicitacaoItem.query
        .filter_by(solicitacao_id=row.id)
        .order_by(AgendamentoSolicitacaoItem.sequencia.asc())
        .all()
    )
    pdf_bytes = gerar_ordem_coleta_pdf(row, itens)
    nome = f"ordem_coleta_{str(row.numero_oc or row.id).replace(' ', '_')}.pdf"
    return send_file(
        io.BytesIO(pdf_bytes),
        mimetype="application/pdf",
        as_attachment=True,
        download_name=nome,
    )


@agendamento_bp.route("/api/logistica/central-viagens/importar-oc/preview", methods=["POST"])
@permission_required("PAGE_LOGISTICA_AGENDAMENTO")
def central_viagens_importar_oc_preview():
    if not _is_admin_or_compras():
        return jsonify({"error": "Somente Compras e Administrador podem importar OC."}), 403
    arquivo = request.files.get("arquivo")
    if not arquivo or not getattr(arquivo, "filename", ""):
        return jsonify({"error": "Selecione um arquivo para importar."}), 400
    try:
        linhas = _extrair_linhas_oc_upload(arquivo)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    validas, erros = _validar_linhas_oc(linhas)
    preview = [
        {
            "line": row["line"],
            "numero_oc": row["numero_oc"],
            "fornecedor": row["fornecedor"],
            "cidade": row["cidade"],
            "uf": row["uf"],
            "valor": row["valor"],
            "data_prevista": row["data_prevista"].strftime("%Y-%m-%d") if row.get("data_prevista") else "",
            "transportadora": row.get("transportadora") or "",
            "endereco": row.get("endereco") or "",
        }
        for row in validas[:300]
    ]
    return jsonify(
        {
            "preview": preview,
            "totais": {
                "lidas": len(linhas),
                "validas": len(validas),
                "invalidas": len(erros),
            },
            "erros": erros[:200],
        }
    )


@agendamento_bp.route("/api/logistica/central-viagens/importar-oc/confirmar", methods=["POST"])
@permission_required("PAGE_LOGISTICA_AGENDAMENTO")
def central_viagens_importar_oc_confirmar():
    if not _is_admin_or_compras():
        return jsonify({"error": "Somente Compras e Administrador podem importar OC."}), 403

    payload = request.get_json(silent=True) or {}
    rows = payload.get("rows") if isinstance(payload.get("rows"), list) else []
    if not rows:
        return jsonify({"error": "Nenhum registro enviado para importação."}), 400

    parsed = []
    for idx, raw in enumerate(rows, start=1):
        parsed.append(
            {
                "line": int(raw.get("line") or idx),
                "numero_oc": str(raw.get("numero_oc") or "").strip(),
                "fornecedor": str(raw.get("fornecedor") or "").strip(),
                "cidade": str(raw.get("cidade") or "").strip(),
                "uf": str(raw.get("uf") or "").strip().upper()[:2],
                "valor": _parse_float_br(raw.get("valor")),
                "data_prevista": _parse_data_livre(raw.get("data_prevista")),
                "transportadora": str(raw.get("transportadora") or "").strip(),
                "endereco": str(raw.get("endereco") or "").strip(),
            }
        )
    validas, erros = _validar_linhas_oc(parsed)
    if not validas:
        return jsonify({"error": "Nenhuma linha válida para importar.", "erros": erros}), 400

    usuario = session.get("username", "sistema")
    criadas = 0
    ignoradas = 0
    for row in validas:
        numero_oc = row["numero_oc"]
        existente = (
            _query_solicitacoes_visiveis()
            .filter(
                AgendamentoSolicitacao.tipo == "COLETA",
                AgendamentoSolicitacao.numero_oc == numero_oc,
                AgendamentoSolicitacao.status != "Cancelada",
            )
            .first()
        )
        if existente:
            ignoradas += 1
            continue

        agora = agora_br()
        sol = AgendamentoSolicitacao(
            tipo="COLETA",
            status="Pendente",
            prioridade="Media",
            prazo_limite=row.get("data_prevista"),
            data_desejada=row.get("data_prevista"),
            solicitante=usuario,
            criado_em=agora,
            atualizado_em=agora,
            documento_tipo="OC",
            documento_numero=numero_oc,
            numero_oc=numero_oc,
            origem_documento="ORDEM_DE_COMPRA",
            observacoes_solicitante=f"Coleta gerada automaticamente pela importação de OC. Valor informado: {row.get('valor')}",
            observacoes_logistica=(f"Transportadora: {row.get('transportadora')}" if row.get("transportadora") else None),
            payload_origem=_json_text({"origem": "importacao_oc", "valor": row.get("valor"), "line": row.get("line")}),
        )
        ok, msg = _aplicar_parceiro(
            sol,
            {
                "nome": row.get("fornecedor"),
                "logradouro": row.get("endereco") or "A definir",
                "cidade": row.get("cidade"),
                "uf": row.get("uf"),
            },
            "Fornecedor",
        )
        if not ok:
            ignoradas += 1
            continue

        db.session.add(sol)
        db.session.flush()
        sol.codigo = f"LOG-{agora.strftime('%Y%m%d')}-{sol.id:04d}"
        _sincronizar_itens(
            sol,
            [
                {
                    "descricao": f"Coleta referente à OC {numero_oc}",
                    "quantidade": 1,
                    "unidade": "UN",
                    "volumes": 1,
                    "observacoes": f"Fornecedor: {row.get('fornecedor')}",
                }
            ],
        )
        _registrar_historico(
            sol.id,
            evento="CRIADA_IMPORT_OC",
            usuario=usuario,
            status_novo="Pendente",
            detalhe=f"Solicitação criada automaticamente pela importação da OC {numero_oc}.",
            payload=row,
        )
        criadas += 1

    db.session.commit()
    return jsonify({"sucesso": True, "criadas": criadas, "ignoradas": ignoradas, "erros": erros[:100]})


@agendamento_bp.route("/api/logistica/central-viagens/solicitacoes/<int:solicitacao_id>/prioridade", methods=["POST"])
@permission_required("PAGE_LOGISTICA_AGENDAMENTO")
def central_viagens_alterar_prioridade(solicitacao_id: int):
    row = _get_solicitacao_visivel(solicitacao_id)
    if not row or not _is_origem_automatica(row):
        return jsonify({"error": "Viagem não encontrada."}), 404
    payload = request.get_json(silent=True) or {}
    prioridade = str(payload.get("prioridade") or "").strip()
    if prioridade not in PRIORIDADES_SOLICITACAO:
        return jsonify({"error": "Prioridade inválida."}), 400
    anterior = row.prioridade
    row.prioridade = prioridade
    row.atualizado_em = agora_br()
    _registrar_historico(
        row.id,
        evento="PRIORIDADE_ALTERADA",
        usuario=session.get("username", "sistema"),
        detalhe=f"Prioridade alterada de {anterior} para {prioridade}.",
    )
    db.session.commit()
    return jsonify({"sucesso": True})


@agendamento_bp.route("/api/logistica/central-viagens/solicitacoes/<int:solicitacao_id>/data-liberacao", methods=["POST"])
@permission_required("PAGE_LOGISTICA_AGENDAMENTO")
def central_viagens_alterar_data_liberacao(solicitacao_id: int):
    """Altera (ou remove, com valor vazio) a data "coleta liberada a partir de"."""
    row = _get_solicitacao_visivel(solicitacao_id)
    if not row or str(row.tipo or "").strip() != "COLETA":
        return jsonify({"error": "Coleta não encontrada."}), 404
    if str(row.status or "").strip() in {"EmRota", "Concluida", "Cancelada"}:
        return jsonify({"error": "Não é possível alterar a liberação de uma coleta em rota, concluída ou cancelada."}), 409
    payload = request.get_json(silent=True) or {}
    try:
        nova = _parse_datetime(payload.get("data_liberacao"), "a data de liberação")
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    usuario = session.get("username", "sistema")
    detalhes = obter_detalhes_coleta(row.id) or {}
    anterior = detalhes.get("data_liberacao")
    # O serviço regrava a observação junto com a data: repassa a atual, senão
    # alterar só a data apagaria a observação da coleta.
    salvo = criar_ou_atualizar_detalhes_coleta(
        solicitacao_id=row.id,
        data_liberacao=nova,
        observacao=detalhes.get("observacao"),
        usuario=usuario,
    )
    if not salvo:
        return jsonify({"error": "Não foi possível salvar a data de liberação."}), 500

    def _fmt(valor):
        return valor.strftime("%d/%m/%Y %H:%M") if isinstance(valor, datetime) else "sem data"

    row.atualizado_em = agora_br()
    _registrar_historico(
        row.id,
        evento="DATA_LIBERACAO_ALTERADA",
        usuario=usuario,
        detalhe=f"Data de liberação da coleta alterada de {_fmt(anterior)} para {_fmt(nova)}.",
    )
    db.session.commit()
    return jsonify({"sucesso": True, "data_liberacao_label": _fmt(nova) if nova else ""})


@agendamento_bp.route("/api/logistica/central-viagens/solicitacoes/<int:solicitacao_id>/reorganizar", methods=["POST"])
@permission_required("PAGE_LOGISTICA_AGENDAMENTO")
def central_viagens_reorganizar(solicitacao_id: int):
    row = _get_solicitacao_visivel(solicitacao_id)
    if not row or not _is_origem_automatica(row):
        return jsonify({"error": "Viagem não encontrada."}), 404
    payload = request.get_json(silent=True) or {}
    regra = str(payload.get("regra") or "").strip()
    agrupamento = str(payload.get("agrupamento") or "").strip()
    prioridade = str(payload.get("prioridade") or "").strip()
    if prioridade and prioridade in PRIORIDADES_SOLICITACAO:
        row.prioridade = prioridade
    row.atualizado_em = agora_br()
    _registrar_historico(
        row.id,
        evento="REORGANIZADA_CENTRAL",
        usuario=session.get("username", "sistema"),
        detalhe=f"Reorganização aplicada. Regra: {regra or 'manual'} · Agrupamento: {agrupamento or 'nenhum'}.",
        payload=payload,
    )
    db.session.commit()
    return jsonify({"sucesso": True})


@agendamento_bp.route("/api/logistica/central-viagens/solicitacoes/<int:solicitacao_id>/cancelar", methods=["POST"])
@permission_required("PAGE_LOGISTICA_AGENDAMENTO")
def central_viagens_cancelar(solicitacao_id: int):
    row = _get_solicitacao_visivel(solicitacao_id)
    if not row or not (_is_origem_automatica(row) or _is_origem_central_solicitante(row)):
        return jsonify({"error": "Viagem não encontrada."}), 404
    if row.status in {"Concluida", "Cancelada"}:
        return jsonify({"error": "Viagem já finalizada."}), 409
    payload = request.get_json(silent=True) or {}
    motivo = str(payload.get("motivo") or "").strip()
    if not motivo:
        return jsonify({"error": "Informe o motivo do cancelamento."}), 400
    row.status = "Cancelada"
    row.cancelado_por = session.get("username", "sistema")
    row.cancelado_em = agora_br()
    row.motivo_cancelamento = motivo
    row.cancelamento_pendente = False
    row.atualizado_em = agora_br()
    _registrar_historico(
        row.id,
        evento="CANCELAMENTO_CENTRAL",
        usuario=session.get("username", "sistema"),
        status_anterior="",
        status_novo="Cancelada",
        detalhe=motivo,
    )
    db.session.commit()
    return jsonify({"sucesso": True})


@agendamento_bp.route("/api/logistica/central-viagens/solicitacoes/<int:solicitacao_id>/excluir", methods=["DELETE"])
@permission_required("PAGE_LOGISTICA_AGENDAMENTO")
def central_viagens_excluir(solicitacao_id: int):
    if not has_permission("MANAGE_LOGISTICA_VIAGEM_EXCLUIR"):
        return jsonify({"error": "Você não tem permissão para apagar solicitações na Central de Viagens."}), 403
    row = _get_solicitacao_visivel(solicitacao_id)
    if not row or not (_is_origem_automatica(row) or _is_origem_central_solicitante(row)):
        return jsonify({"error": "Viagem não encontrada."}), 404
    if row.status == "EmRota":
        return jsonify({"error": "Não é possível excluir viagem em rota."}), 409
    payload = request.get_json(silent=True) or {}
    usuario = session.get("username", "sistema")
    motivo = str(payload.get("motivo") or "").strip() or "Excluida na Central de Viagens."
    status_anterior = str(row.status or "").strip()
    row.atualizado_em = agora_br()
    if status_anterior not in {"Concluida", "Cancelada"}:
        row.status = "Cancelada"
    if not row.cancelado_em:
        row.cancelado_em = agora_br()
    if not row.cancelado_por:
        row.cancelado_por = usuario
    if not row.motivo_cancelamento:
        row.motivo_cancelamento = motivo
    _registrar_historico(
        row.id,
        evento="EXCLUIDA_CENTRAL",
        usuario=usuario,
        status_anterior=status_anterior,
        status_novo=str(row.status or "").strip(),
        detalhe=motivo,
        payload=payload,
    )
    db.session.commit()
    return jsonify({"sucesso": True})


@agendamento_bp.route("/api/logistica/central-viagens/solicitacoes/excluir-lote", methods=["POST", "DELETE"])
@permission_required("PAGE_LOGISTICA_AGENDAMENTO")
def central_viagens_excluir_lote():
    if not has_permission("MANAGE_LOGISTICA_VIAGEM_EXCLUIR"):
        return jsonify({"error": "Você não tem permissão para apagar solicitações na Central de Viagens."}), 403

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        payload = {}

    ids_raw = payload.get("ids") if isinstance(payload.get("ids"), list) else []
    if not ids_raw:
        ids_query = str(request.args.get("ids") or "").strip()
        if ids_query:
            ids_raw = [item.strip() for item in ids_query.split(",") if item.strip()]

    ids: list[int] = []
    for item in ids_raw:
        try:
            sid = int(str(item).strip())
        except (TypeError, ValueError):
            continue
        if sid > 0 and sid not in ids:
            ids.append(sid)

    if not ids:
        return jsonify({"error": "Informe ao menos uma solicitação para excluir."}), 400

    usuario = session.get("username", "sistema")
    motivo = str(payload.get("motivo") or "").strip() or "Excluida em massa na Central de Viagens."
    excluidas = 0
    falhas: list[dict] = []

    for sid in ids:
        row = _get_solicitacao_visivel(sid)
        if not row or not (_is_origem_automatica(row) or _is_origem_central_solicitante(row)):
            falhas.append({"id": sid, "erro": "Viagem não encontrada."})
            continue
        if row.status == "EmRota":
            falhas.append({"id": sid, "erro": "Não é possível excluir viagem em rota."})
            continue

        status_anterior = str(row.status or "").strip()
        row.atualizado_em = agora_br()
        if status_anterior not in {"Concluida", "Cancelada"}:
            row.status = "Cancelada"
        if not row.cancelado_em:
            row.cancelado_em = agora_br()
        if not row.cancelado_por:
            row.cancelado_por = usuario
        if not row.motivo_cancelamento:
            row.motivo_cancelamento = motivo

        _registrar_historico(
            row.id,
            evento="EXCLUIDA_CENTRAL_LOTE",
            usuario=usuario,
            status_anterior=status_anterior,
            status_novo=str(row.status or "").strip(),
            detalhe=motivo,
            payload={"origem": "lote", "ids_total": len(ids)},
        )
        excluidas += 1

    db.session.commit()
    return jsonify({
        "sucesso": True,
        "total": len(ids),
        "excluidas": excluidas,
        "falhas": falhas,
    })


@agendamento_bp.route("/api/logistica/agendamento-veiculos/minhas-solicitacoes")
@permission_required("PAGE_LOGISTICA_SOLICITACAO")
def minhas_solicitacoes_agendamento():
    usuario = session.get("username", "desconhecido")
    rows = (
        _query_solicitacoes_visiveis()
        .filter(AgendamentoSolicitacao.solicitante == usuario)
        .order_by(AgendamentoSolicitacao.criado_em.desc())
        .limit(30)
        .all()
    )
    veiculos = {row.id: row for row in listar_veiculos_agendamento()}
    return jsonify({"rows": [_serializar_solicitacao(row, veiculo=veiculos.get(row.veiculo_id)) for row in rows]})


@agendamento_bp.route("/api/logistica/agendamento-veiculos/agenda")
@permission_required("PAGE_LOGISTICA_AGENDAMENTO")
def agenda_agendamento_veiculos():
    modo = str(request.args.get("modo") or "semana").strip().lower()
    if modo not in {"dia", "semana"}:
        modo = "semana"
    data_raw = str(request.args.get("data") or "").strip()
    try:
        data_base = datetime.fromisoformat(f"{data_raw}T00:00" if data_raw else agora_br().strftime("%Y-%m-%dT00:00"))
    except ValueError:
        data_base = agora_br().replace(hour=0, minute=0, second=0, microsecond=0)
    inicio = data_base.replace(hour=0, minute=0, second=0, microsecond=0)
    fim = inicio + timedelta(days=1 if modo == "dia" else 7)
    veiculos = {row.id: row for row in listar_veiculos_agendamento()}
    rows = (
        _query_solicitacoes_visiveis()
        .filter(
            AgendamentoSolicitacao.status.in_(list(STATUS_ATIVOS) + ["Concluida"]),
            AgendamentoSolicitacao.data_hora_saida_prevista.isnot(None),
            AgendamentoSolicitacao.data_hora_saida_prevista >= inicio,
            AgendamentoSolicitacao.data_hora_saida_prevista < fim,
        )
        .order_by(AgendamentoSolicitacao.data_hora_saida_prevista.asc())
        .all()
    )
    agenda = []
    for row in rows:
        veiculo = veiculos.get(row.veiculo_id)
        if not veiculo:
            continue
        agenda.append(
            {
                "id": row.id,
                "codigo": str(row.codigo or f"LOG-{row.id}").strip(),
                "veiculo_codigo": str(veiculo.codigo or "").strip(),
                "veiculo_nome": str(veiculo.nome_exibicao or veiculo.codigo or "").strip(),
                "tipo": str(row.tipo or "").strip(),
                "status": str(row.status or "").strip(),
                "status_label": status_label_agendamento(row.status),
                "documento": str(row.documento_numero or "").strip(),
                "parceiro_nome": str(row.parceiro_nome or "").strip(),
                "motorista_nome": str(row.motorista_nome or "").strip(),
                "km_estimado": float(row.km_estimado) if row.km_estimado is not None else None,
                "data": row.data_hora_saida_prevista.strftime("%Y-%m-%d"),
                "saida_label": row.data_hora_saida_prevista.strftime("%d/%m/%Y %H:%M"),
                "retorno_label": row.data_hora_retorno_prevista.strftime("%d/%m/%Y %H:%M") if row.data_hora_retorno_prevista else "",
                "resumo_itens": str(row.resumo_itens or "").strip(),
            }
        )
    return jsonify({"modo": modo, "data_base": inicio.strftime("%Y-%m-%d"), "agenda": agenda})


@agendamento_bp.route("/api/logistica/agendamento-veiculos/cadastros")
@permission_required("PAGE_LOGISTICA_AGENDAMENTO")
def listar_cadastros_agendamento():
    tipo = str(request.args.get("tipo") or "").strip().lower()
    if tipo not in {"fornecedor", "cliente"}:
        return jsonify({"error": "Informe o tipo do cadastro."}), 400
    q = str(request.args.get("q") or "").strip()
    limit = max(1, min(int(request.args.get("limit") or 30), 100))
    return jsonify({"rows": listar_cadastros(tipo, q=q, limit=limit)})


@agendamento_bp.route("/api/logistica/agendamento-veiculos/cadastros/importar", methods=["POST"])
@permission_required("PAGE_LOGISTICA_AGENDAMENTO")
def importar_cadastros_agendamento():
    tipo = str(request.form.get("tipo") or "").strip().lower()
    if tipo not in {"fornecedor", "cliente"}:
        return jsonify({"error": "Tipo de cadastro inválido."}), 400
    arquivo = request.files.get("arquivo")
    try:
        resumo = importar_cadastros_excel(tipo, arquivo=arquivo, nome_arquivo=str(getattr(arquivo, "filename", "") or ""))
    except Exception as exc:
        db.session.rollback()
        return jsonify({"error": str(exc)}), 400
    return jsonify({"sucesso": True, "resumo": resumo, "cadastros": resumo_cadastros()})


@agendamento_bp.route("/api/logistica/agendamento-veiculos/motoristas")
@permission_required("PAGE_LOGISTICA_AGENDAMENTO")
def listar_motoristas_endpoint():
    sincronizar_motoristas_usuarios(commit=True)
    q = str(request.args.get("q") or "").strip()
    incluir_inativos = str(request.args.get("incluir_inativos") or "").strip().lower() in {"1", "true", "sim"}
    return jsonify({"rows": listar_motoristas_agendamento(q=q, incluir_inativos=incluir_inativos)})


@agendamento_bp.route("/api/logistica/agendamento-veiculos/motoristas", methods=["POST"])
@permission_required("PAGE_LOGISTICA_AGENDAMENTO")
def salvar_motoristas_endpoint():
    payload = request.get_json(silent=True) or {}
    try:
        row = salvar_motorista_agendamento(payload)
        db.session.commit()
    except ValueError as exc:
        db.session.rollback()
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        db.session.rollback()
        return jsonify({"error": str(exc)}), 500
    return jsonify({"sucesso": True, "motorista": serializar_motorista(row)})


@agendamento_bp.route("/api/logistica/agendamento-veiculos/referencia/oc/<numero_oc>")
def consultar_oc_agendamento_endpoint(numero_oc: str):
    from conferencia_app.auth import has_permission
    if not (has_permission("PAGE_LOGISTICA_SOLICITACAO") or has_permission("PAGE_LOGISTICA_AGENDAMENTO")):
        return jsonify({"error": "Acesso negado."}), 403
    resultado = consultar_oc_agendamento(numero_oc)
    return jsonify(resultado), (200 if resultado.get("encontrada") else 404)


@agendamento_bp.route("/api/logistica/agendamento-veiculos/referencia/nf/<numero_nf>")
def consultar_nf_agendamento_endpoint(numero_nf: str):
    from conferencia_app.auth import has_permission
    if not (has_permission("PAGE_LOGISTICA_SOLICITACAO") or has_permission("PAGE_LOGISTICA_AGENDAMENTO")):
        return jsonify({"error": "Acesso negado."}), 403
    resultado = consultar_nf_agendamento(numero_nf)
    return jsonify(resultado), (200 if resultado.get("encontrada") else 404)


@agendamento_bp.route("/api/logistica/agendamento-veiculos/cif/reprocessar", methods=["POST"])
@permission_required("PAGE_LOGISTICA_AGENDAMENTO")
def reprocessar_solicitacoes_cif():
    """Reprocessamento manual da automacao de Solicitacoes Logisticas CIF.

    Executa as duas regras (Coleta a partir de OC CIF e Entrega a partir de
    Romaneio CIF). Util quando o scheduler falhou ou para forcar a geracao.
    Aceita opcional {"regra": "coleta"|"entrega"} para rodar apenas uma.
    """
    from ..services.solicitacao_logistica_cif_service import (
        executar_ciclo,
        gerar_solicitacoes_coleta_cif,
        gerar_solicitacoes_entrega_cif,
    )

    regra = str((request.get_json(silent=True) or {}).get("regra") or "").strip().lower()
    if regra == "coleta" and not current_app.config.get("SOLICITACAO_CIF_COLETA_ENABLED", False):
        # Desligada desde 14/10/2026: OC com frete CIF nao gera coleta.
        return jsonify({"error": "A coleta automática de OC CIF está desligada."}), 400
    try:
        if regra == "coleta":
            resultado = {"coleta": gerar_solicitacoes_coleta_cif()}
        elif regra == "entrega":
            resultado = {"entrega": gerar_solicitacoes_entrega_cif()}
        else:
            resultado = executar_ciclo()
    except Exception as exc:
        current_app.logger.exception("Falha no reprocessamento manual de Solicitacoes CIF")
        return jsonify({"error": f"Falha ao reprocessar: {exc}"}), 500
    return jsonify({"sucesso": True, "resultado": resultado})


def _registrar_historico(
    solicitacao_id: int,
    *,
    evento: str,
    usuario: str,
    status_anterior: str | None = None,
    status_novo: str | None = None,
    detalhe: str | None = None,
    payload=None,
) -> None:
    db.session.add(
        AgendamentoSolicitacaoHistorico(
            solicitacao_id=solicitacao_id,
            evento=evento,
            status_anterior=status_anterior,
            status_novo=status_novo,
            usuario=usuario,
            detalhe=str(detalhe or "").strip() or None,
            payload_json=_json_text(payload),
            criado_em=agora_br(),
        )
    )


def _aplicar_parceiro(registro: AgendamentoSolicitacao, parceiro: dict, parceiro_tipo: str) -> tuple[bool, str]:
    nome = str(parceiro.get("nome") or parceiro.get("razao_social") or "").strip()
    logradouro = str(parceiro.get("logradouro") or "").strip()
    cidade = str(parceiro.get("cidade") or "").strip()
    uf = str(parceiro.get("uf") or "").strip()
    if not nome:
        return False, f"Informe o nome do {parceiro_tipo.lower()}."
    if not logradouro or not cidade or not uf:
        return False, "Preencha o endereco completo antes de salvar."
    registro.parceiro_tipo = parceiro_tipo
    registro.parceiro_codigo = str(parceiro.get("codigo") or "").strip() or None
    registro.parceiro_nome = nome
    registro.parceiro_razao_social = str(parceiro.get("razao_social") or nome).strip() or None
    registro.parceiro_documento = re.sub(r"\D", "", str(parceiro.get("cnpj_cpf") or parceiro.get("documento") or "")) or None
    registro.contato = str(parceiro.get("contato") or "").strip() or None
    registro.telefone = str(parceiro.get("telefone") or "").strip() or None
    registro.email = str(parceiro.get("email") or "").strip() or None
    registro.logradouro = logradouro
    registro.numero = str(parceiro.get("numero") or "").strip() or None
    registro.complemento = str(parceiro.get("complemento") or "").strip() or None
    registro.bairro = str(parceiro.get("bairro") or "").strip() or None
    registro.cidade = cidade
    registro.uf = uf[:2].upper()
    registro.cep = re.sub(r"\D", "", str(parceiro.get("cep") or "")) or None
    registro.observacoes_endereco = str(parceiro.get("observacoes") or "").strip() or None
    return True, ""


def _resolver_parceiro_payload(payload: dict, tipo_cadastro: str) -> dict:
    cadastro_id = payload.get("cadastro_id")
    model = AgendamentoFornecedor if tipo_cadastro == "fornecedor" else AgendamentoCliente
    if cadastro_id not in (None, ""):
        try:
            cadastro = model.query.get(int(cadastro_id))
        except (TypeError, ValueError):
            cadastro = None
        if cadastro:
            return serializar_cadastro(cadastro, tipo_cadastro)
    parceiro = payload.get("parceiro")
    return parceiro if isinstance(parceiro, dict) else {}


def _sincronizar_itens(registro: AgendamentoSolicitacao, itens_payload: list[dict]) -> bool:
    AgendamentoSolicitacaoItem.query.filter_by(solicitacao_id=registro.id).delete()
    validos = 0
    total_volumes = 0.0
    for idx, item in enumerate(itens_payload, start=1):
        descricao = str(item.get("descricao") or "").strip()
        try:
            quantidade = float(str(item.get("quantidade") or 0).replace(",", "."))
        except (TypeError, ValueError):
            quantidade = 0.0
        if not descricao or quantidade <= 0:
            continue
        try:
            volumes = float(str(item.get("volumes") or 0).replace(",", "."))
        except (TypeError, ValueError):
            volumes = 0.0
        total_volumes += volumes
        validos += 1
        db.session.add(
            AgendamentoSolicitacaoItem(
                solicitacao_id=registro.id,
                sequencia=idx,
                codigo_item=str(item.get("codigo_item") or "").strip() or None,
                descricao=descricao,
                quantidade=quantidade,
                unidade=str(item.get("unidade") or "").strip() or None,
                volumes=volumes,
                observacoes=str(item.get("observacoes") or "").strip() or None,
            )
        )
    registro.qtd_itens = validos
    registro.qtd_volumes = total_volumes
    volumes_label = int(total_volumes) if float(total_volumes).is_integer() else round(total_volumes, 2)
    registro.resumo_itens = f"{validos} item(ns) / {volumes_label} volume(s)"
    return validos > 0


@agendamento_bp.route("/api/logistica/agendamento-veiculos/solicitacoes/<int:solicitacao_id>")
@permission_required("PAGE_LOGISTICA_AGENDAMENTO")
def obter_solicitacao_agendamento(solicitacao_id: int):
    row = AgendamentoSolicitacao.query.get(solicitacao_id)
    if not row:
        return jsonify({"error": "Solicitação não encontrada."}), 404
    itens = AgendamentoSolicitacaoItem.query.filter_by(solicitacao_id=row.id).order_by(AgendamentoSolicitacaoItem.sequencia.asc()).all()
    historico = AgendamentoSolicitacaoHistorico.query.filter_by(solicitacao_id=row.id).order_by(AgendamentoSolicitacaoHistorico.criado_em.desc()).all()
    veiculo = AgendamentoVeiculo.query.get(row.veiculo_id) if row.veiculo_id else None
    return jsonify({"solicitacao": _serializar_solicitacao(row, veiculo=veiculo, itens=itens, historico=historico)})


@agendamento_bp.route("/api/logistica/agendamento-veiculos/solicitacoes/<int:solicitacao_id>/documento", methods=["PATCH"])
@permission_required("PAGE_LOGISTICA_AGENDAMENTO")
def atualizar_documento_solicitacao(solicitacao_id: int):
    """Gestor informa/corrige OC ou NF — salva e enriquece automaticamente com dados do pedido."""
    row = _get_solicitacao_visivel(solicitacao_id)
    if not row:
        return jsonify({"error": "Solicitação não encontrada."}), 404
    if row.status in ("Cancelada",):
        return jsonify({"error": "Não é possível editar uma solicitação cancelada."}), 400

    payload = request.get_json(silent=True) or {}
    numero_oc = str(payload.get("numero_oc") or "").strip()
    numero_nf = re.sub(r"\D", "", str(payload.get("numero_nf") or ""))

    if not numero_oc and not numero_nf:
        return jsonify({"error": "Informe a OC ou a NF."}), 400

    usuario = session.get("username", "sistema")

    # ── 1. Salva o número no registro ──────────────────────────────────────
    if numero_oc and row.tipo == "COLETA":
        row.numero_oc = numero_oc
        row.documento_numero = numero_oc
        row.documento_tipo = "OC"
    elif numero_nf and row.tipo == "ENTREGA":
        row.numero_nf = numero_nf
        row.documento_numero = numero_nf
        row.documento_tipo = "NF"
    else:
        # AVULSA ou campo não corresponde ao tipo — aceita o que vier
        if numero_oc:
            row.numero_oc = numero_oc
            if not row.documento_numero:
                row.documento_numero = numero_oc
                row.documento_tipo = "OC"
        if numero_nf:
            row.numero_nf = numero_nf
            if not row.documento_numero or row.documento_tipo == "OC":
                row.documento_numero = numero_nf
                row.documento_tipo = "NF"

    # ── 2. Enriquece com dados do pedido/NF ───────────────────────────────
    enriquecido = False
    aviso_enriquecimento = ""
    parceiro_nome_aplicado = ""
    itens_aplicados = 0
    try:
        consulta = (
            consultar_oc_agendamento(numero_oc) if numero_oc
            else consultar_nf_agendamento(numero_nf)
        )
        if consulta.get("encontrada"):
            # OC retorna "fornecedor"; NF retorna "cliente"
            parceiro = consulta.get("fornecedor") or consulta.get("cliente") or {}

            if parceiro.get("nome"):
                row.parceiro_nome = parceiro["nome"]
                parceiro_nome_aplicado = parceiro["nome"]
            if parceiro.get("razao_social"):
                row.parceiro_razao_social = parceiro["razao_social"]
            if parceiro.get("cnpj_cpf"):
                row.parceiro_documento = re.sub(r"\D", "", str(parceiro["cnpj_cpf"]))
            if parceiro.get("codigo"):
                row.parceiro_codigo = str(parceiro["codigo"])
            if parceiro.get("logradouro"):
                row.logradouro = parceiro["logradouro"]
            if parceiro.get("numero"):
                row.numero = parceiro["numero"]
            if parceiro.get("complemento"):
                row.complemento = parceiro["complemento"]
            if parceiro.get("bairro"):
                row.bairro = parceiro["bairro"]
            if parceiro.get("cidade"):
                row.cidade = parceiro["cidade"]
            if parceiro.get("uf"):
                row.uf = str(parceiro["uf"])[:2].upper()
            if parceiro.get("cep"):
                row.cep = parceiro["cep"]
            if parceiro.get("telefone") and not row.telefone:
                row.telefone = parceiro["telefone"]
            if parceiro.get("email") and not row.email:
                row.email = parceiro["email"]

            # Substitui itens existentes pelos do pedido/NF
            itens_novos = consulta.get("itens") or []
            if itens_novos:
                AgendamentoSolicitacaoItem.query.filter_by(solicitacao_id=row.id).delete()
                for seq, it in enumerate(itens_novos, start=1):
                    db.session.add(AgendamentoSolicitacaoItem(
                        solicitacao_id=row.id,
                        sequencia=seq,
                        codigo_item=str(it.get("codigo_item") or "").strip(),
                        descricao=str(it.get("descricao") or f"Item {seq}").strip(),
                        quantidade=float(it.get("quantidade") or 0.0),
                        unidade=str(it.get("unidade") or "").strip(),
                        volumes=float(it.get("volumes") or 0.0),
                        observacoes=str(it.get("observacoes") or "").strip() or None,
                    ))
                row.qtd_itens = len(itens_novos)
                total_vol = sum(float(i.get("volumes") or 0.0) for i in itens_novos)
                row.resumo_itens = f"{len(itens_novos)} item(ns) / {total_vol:.0f} vol."
                itens_aplicados = len(itens_novos)

            if consulta.get("warning"):
                aviso_enriquecimento = consulta["warning"]
            enriquecido = True
        else:
            aviso_enriquecimento = consulta.get("error") or "Documento não encontrado na base de dados."
    except Exception as exc:
        current_app.logger.warning("Enriquecimento de documento falhou: %s", exc)
        aviso_enriquecimento = "Número salvo, mas não foi possível buscar os dados automaticamente."

    detalhe_hist = (
        f"{'OC' if numero_oc else 'NF'} {numero_oc or numero_nf} informada pelo gestor."
        + (" Dados aplicados automaticamente." if enriquecido else f" {aviso_enriquecimento}")
    )
    _registrar_historico(row.id, evento="DOCUMENTO_ATUALIZADO", usuario=usuario, detalhe=detalhe_hist)

    row.atualizado_em = agora_br()
    db.session.commit()

    itens = (
        AgendamentoSolicitacaoItem.query
        .filter_by(solicitacao_id=row.id)
        .order_by(AgendamentoSolicitacaoItem.sequencia.asc())
        .all()
    )
    veiculo = AgendamentoVeiculo.query.get(row.veiculo_id) if row.veiculo_id else None
    return jsonify({
        "sucesso": True,
        "enriquecido": enriquecido,
        "parceiro_nome": parceiro_nome_aplicado,
        "itens_aplicados": itens_aplicados,
        "aviso": aviso_enriquecimento,
        "solicitacao": _serializar_solicitacao(row, veiculo=veiculo, itens=itens),
    })


@agendamento_bp.route("/api/logistica/agendamento-veiculos/solicitacoes", methods=["POST"])
@permission_required("PAGE_LOGISTICA_SOLICITACAO")
def criar_solicitacao_agendamento():
    payload = request.get_json(silent=True) or {}
    tipo = str(payload.get("tipo") or "").strip().upper()
    prioridade = str(payload.get("prioridade") or "Media").strip()
    if tipo not in TIPOS_SOLICITACAO:
        return jsonify({"error": "Tipo de solicitação inválido."}), 400
    if prioridade not in PRIORIDADES_SOLICITACAO:
        return jsonify({"error": "Prioridade inválida."}), 400

    avulsa = payload.get("avulsa") if isinstance(payload.get("avulsa"), dict) else {}

    numero_oc = str(payload.get("numero_oc") or "").strip()
    numero_nf = re.sub(r"\D", "", str(payload.get("numero_nf") or ""))
    referencia_avulsa = str(payload.get("referencia_avulsa") or "").strip()
    try:
        prazo_limite = _parse_datetime(payload.get("prazo_limite"), "o prazo")
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    try:
        data_desejada = _parse_datetime(payload.get("data_desejada"), "a data desejada")
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    observacoes_solicitante = str(payload.get("observacoes_solicitante") or "").strip()
    try:
        data_liberacao = _parse_datetime(payload.get("data_liberacao"), "a data de liberação")
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if tipo == "AVULSA":
        extras_avulsa = []
        for label, value in [
            ("Finalidade", avulsa.get("finalidade")),
            ("Centro de custo", avulsa.get("centro_custo")),
            ("Responsavel", avulsa.get("responsavel")),
            ("Local de retirada", avulsa.get("local_retirada")),
            ("Previsao de devolucao", avulsa.get("previsao_devolucao")),
        ]:
            value = str(value or "").strip()
            if value:
                extras_avulsa.append(f"{label}: {value}")
        if extras_avulsa:
            observacoes_solicitante = "\n".join([observacoes_solicitante, *extras_avulsa]).strip()

    if tipo == "AVULSA":
        consulta = {"encontrada": False, "itens": []}
        parceiro = {
            "nome": "Uso avulso de veículo",
            "logradouro": "Sem destino definido",
            "cidade": "A definir",
            "uf": "NA",
            "observacoes": observacoes_solicitante,
        }
    else:
        if (tipo == "COLETA" and numero_oc) or (tipo == "ENTREGA" and numero_nf):
            consulta = consultar_oc_agendamento(numero_oc) if tipo == "COLETA" else consultar_nf_agendamento(numero_nf)
        else:
            consulta = {"encontrada": False, "itens": []}
        parceiro = _resolver_parceiro_payload(payload, "fornecedor" if tipo == "COLETA" else "cliente")
        if not parceiro:
            parceiro = consulta.get("fornecedor") or consulta.get("cliente") or {}
        local_solicitante = str(payload.get("local_solicitante") or "").strip()
        if local_solicitante and not parceiro.get("logradouro"):
            parceiro["logradouro"] = local_solicitante
            if not parceiro.get("cidade"):
                parceiro["cidade"] = local_solicitante.split("/")[-1].strip() if "/" in local_solicitante else "A definir"
            if not parceiro.get("uf"):
                parceiro["uf"] = "--"
        if not (parceiro.get("nome") or parceiro.get("razao_social")):
            parceiro["nome"] = "A definir"
        if not parceiro.get("logradouro"):
            parceiro["logradouro"] = str(payload.get("local_solicitante") or "A definir").strip() or "A definir"
        if not parceiro.get("cidade"):
            parceiro["cidade"] = "A definir"
        if not parceiro.get("uf"):
            parceiro["uf"] = "--"

    origem_documento = "SOLICITACAO_USUARIO"

    usuario = session.get("username", "desconhecido")
    agora = agora_br()
    row = AgendamentoSolicitacao(
        tipo=tipo,
        status="Pendente",
        prioridade=prioridade,
        prazo_limite=prazo_limite,
        data_desejada=data_desejada,
        solicitante=usuario,
        criado_em=agora,
        atualizado_em=agora,
        documento_tipo="OC" if tipo == "COLETA" else ("NF" if tipo == "ENTREGA" else "AVULSO"),
        documento_numero=numero_oc if tipo == "COLETA" else (numero_nf if tipo == "ENTREGA" else (referencia_avulsa or f"AVULSO-{agora.strftime('%Y%m%d%H%M')}")),
        numero_oc=numero_oc or None,
        numero_nf=numero_nf or None,
        origem_documento=origem_documento,
        observacoes_solicitante=observacoes_solicitante or None,
        observacoes_logistica=str(payload.get("observacoes_logistica") or "").strip() or None,
        payload_origem=_json_text({"request": payload, "consulta": {"encontrada": consulta.get("encontrada"), "fonte": consulta.get("fonte")}}),
    )
    ok, msg = _aplicar_parceiro(row, parceiro, "Fornecedor" if tipo == "COLETA" else ("Cliente" if tipo == "ENTREGA" else "Avulso"))
    if not ok:
        return jsonify({"error": msg}), 400

    rota = estimar_rota_agendamento(
        {
            "logradouro": row.logradouro,
            "numero": row.numero,
            "bairro": row.bairro,
            "cidade": row.cidade,
            "uf": row.uf,
            "cep": row.cep,
        }
    )
    if rota.get("km_estimado") is not None:
        row.origem_latitude = rota.get("origem_latitude")
        row.origem_longitude = rota.get("origem_longitude")
        row.destino_latitude = rota.get("destino_latitude")
        row.destino_longitude = rota.get("destino_longitude")
        row.km_estimado = rota.get("km_estimado")
        row.km_estimado_retorno = rota.get("km_estimado_retorno")

    itens = payload.get("itens")
    if not isinstance(itens, list) or not itens:
        itens = list(consulta.get("itens") or [])
    if tipo == "AVULSA" and (
        not isinstance(itens, list)
        or not any(str(item.get("descricao") or "").strip() for item in itens if isinstance(item, dict))
    ):
        itens = [{"descricao": "Reserva avulsa de veículo", "quantidade": 1, "unidade": "UN", "volumes": 0}]
    if not isinstance(itens, list) or not itens:
        itens = [{"descricao": "A definir pela logística", "quantidade": 1, "unidade": "UN", "volumes": 0}]

    db.session.add(row)
    db.session.flush()
    row.codigo = f"LOG-{agora.strftime('%Y%m%d')}-{row.id:04d}"
    if not _sincronizar_itens(row, itens):
        db.session.rollback()
        return jsonify({"error": "Adicione pelo menos 1 item válido para continuar."}), 400
    _registrar_historico(
        row.id,
        evento="CRIADA",
        usuario=usuario,
        status_novo="Pendente",
        detalhe=f"Solicitação criada via {row.documento_tipo} {row.documento_numero}.",
        payload=payload,
    )
    observacao_coleta = str(payload.get("observacao_coleta") or observacoes_solicitante).strip()
    if tipo == "COLETA" and (data_liberacao or observacao_coleta):
        detalhes_salvos = criar_ou_atualizar_detalhes_coleta(
            solicitacao_id=row.id,
            data_liberacao=data_liberacao,
            observacao=observacao_coleta,
            usuario=usuario,
        )
        if not detalhes_salvos:
            return jsonify({"error": "A solicitação foi criada, mas não foi possível salvar os detalhes de coleta."}), 500
    else:
        db.session.commit()
    _notificar_solicitante_agendamento(row, "Solicitacao de transporte criada", "Sua solicitacao foi enviada para a logistica.")
    return jsonify({"sucesso": True, "solicitacao": _serializar_solicitacao(row)}), 201


@agendamento_bp.route("/api/logistica/agendamento-veiculos/solicitacoes/<int:solicitacao_id>/aprovar-avulsa", methods=["POST"])
@permission_required("PAGE_LOGISTICA_AGENDAMENTO")
def aprovar_solicitacao_avulsa(solicitacao_id: int):
    row = _get_solicitacao_visivel(solicitacao_id)
    if not row:
        return jsonify({"error": "Solicitação não encontrada."}), 404
    if not is_admin_session():
        return jsonify({"error": "Somente administrador pode aprovar solicitação avulsa."}), 403
    if str(row.tipo or "").strip().upper() != "AVULSA":
        return jsonify({"error": "Aprovação disponível apenas para solicitações AVULSAS."}), 409
    status_atual = str(row.status or "").strip()
    if status_atual in {"Concluida", "Cancelada"}:
        return jsonify({"error": "Não é possível aprovar uma solicitação finalizada."}), 409
    if status_atual == "Aprovada":
        veiculo = AgendamentoVeiculo.query.get(row.veiculo_id) if row.veiculo_id else None
        return jsonify({"sucesso": True, "solicitacao": _serializar_solicitacao(row, veiculo=veiculo)})

    usuario = session.get("username", "desconhecido")
    row.status = "Aprovada"
    row.atualizado_em = agora_br()
    _registrar_historico(
        row.id,
        evento="APROVADA_ADMIN_AVULSA",
        usuario=usuario,
        status_anterior=status_atual,
        status_novo="Aprovada",
        detalhe="Solicitação avulsa aprovada por administrador para liberação na montagem de viagem.",
    )
    db.session.commit()
    veiculo = AgendamentoVeiculo.query.get(row.veiculo_id) if row.veiculo_id else None
    return jsonify({"sucesso": True, "solicitacao": _serializar_solicitacao(row, veiculo=veiculo)})


@agendamento_bp.route("/api/logistica/agendamento-veiculos/solicitacoes/<int:solicitacao_id>/alocar", methods=["POST"])
@permission_required("PAGE_LOGISTICA_AGENDAMENTO")
def alocar_solicitacao_agendamento(solicitacao_id: int):
    row = _get_solicitacao_visivel(solicitacao_id)
    if not row:
        return jsonify({"error": "Solicitação não encontrada."}), 404
    if str(row.status or "").strip() in {"Concluida", "Cancelada"}:
        return jsonify({"error": "Não é possível alocar uma solicitação finalizada."}), 409
    bloqueio_liberacao = validar_liberacao_coleta(row)
    if bloqueio_liberacao:
        return jsonify({"error": bloqueio_liberacao}), 409

    payload = request.get_json(silent=True) or {}
    try:
        veiculo_id = int(payload.get("veiculo_id")) if payload.get("veiculo_id") not in (None, "") else None
    except (TypeError, ValueError):
        veiculo_id = None
    veiculo = AgendamentoVeiculo.query.get(veiculo_id) if veiculo_id else None
    if not veiculo:
        codigo = str(payload.get("veiculo_codigo") or "").strip().upper()
        veiculo = AgendamentoVeiculo.query.filter_by(codigo=codigo, ativo=True).first() if codigo else None
    if not veiculo:
        return jsonify({"error": "Selecione um veículo válido."}), 400

    try:
        saida = _parse_datetime(payload.get("data_hora_saida_prevista"), "a data e hora de saída", required=True)
        retorno = _parse_datetime(payload.get("data_hora_retorno_prevista"), "a previsão de retorno")
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if retorno and retorno <= saida:
        return jsonify({"error": "A previsão de retorno deve ser maior que a saída."}), 400

    motorista = None
    try:
        motorista_id = int(payload.get("motorista_id")) if payload.get("motorista_id") not in (None, "") else None
    except (TypeError, ValueError):
        motorista_id = None
    if not motorista_id and str(row.tipo or "").strip() != "AVULSA":
        return jsonify({"error": "Selecione um motorista para a viagem."}), 400
    motorista = AgendamentoMotorista.query.get(motorista_id) if motorista_id else None
    if motorista_id and not motorista:
        return jsonify({"error": "Selecione um motorista válido."}), 400

    departamento = str(payload.get("departamento_solicitante") or "").strip().upper()
    departamentos_validos = departamento_svc.nomes_ativos()
    if not departamento or departamento not in departamentos_validos:
        return jsonify({"error": "Selecione o departamento solicitante."}), 400

    buffer_min = int(
        getattr(veiculo, "janela_conflito_min", 0)
        or current_app.config.get("AGENDAMENTO_CONFLITO_MINUTOS", 30)
    )
    query = _query_solicitacoes_visiveis().filter(
        AgendamentoSolicitacao.veiculo_id == veiculo.id,
        AgendamentoSolicitacao.status.in_(["Alocada", "EmRota"]),
        AgendamentoSolicitacao.id != row.id,
    )
    inicio_atual, fim_atual = _intervalo_planejado(AgendamentoSolicitacao(), veiculo=veiculo, inicio_override=saida, fim_override=retorno)
    for existente in query.all():
        outro_inicio, outro_fim = _intervalo_planejado(existente)
        if not outro_inicio or not outro_fim:
            continue
        mesma_janela = (
            inicio_atual == outro_inicio
            and (
                (fim_atual is None and outro_fim is None)
                or (fim_atual is not None and outro_fim is not None and fim_atual == outro_fim)
            )
        )
        if motorista and mesma_janela and int(existente.motorista_id or 0) == int(motorista.id):
            # Permite consolidar multiplas solicitacoes na mesma saida operacional.
            continue
        if (inicio_atual - timedelta(minutes=buffer_min)) < (outro_fim + timedelta(minutes=buffer_min)) and (
            fim_atual + timedelta(minutes=buffer_min)
        ) > (outro_inicio - timedelta(minutes=buffer_min)):
            return jsonify({"error": f"{veiculo.nome_exibicao} já possui uma saída programada para {outro_inicio.strftime('%d/%m/%Y %H:%M')}."}), 409

    if motorista:
        query_motorista = _query_solicitacoes_visiveis().filter(
            AgendamentoSolicitacao.motorista_id == motorista.id,
            AgendamentoSolicitacao.status.in_(["Alocada", "EmAndamento", "EmRota"]),
            AgendamentoSolicitacao.id != row.id,
        )
        for existente in query_motorista.all():
            outro_inicio, outro_fim = _intervalo_planejado(existente)
            if not outro_inicio or not outro_fim:
                continue
            mesma_janela = (
                inicio_atual == outro_inicio
                and (
                    (fim_atual is None and outro_fim is None)
                    or (fim_atual is not None and outro_fim is not None and fim_atual == outro_fim)
                )
            )
            if mesma_janela and int(existente.veiculo_id or 0) == int(veiculo.id):
                continue
            if (inicio_atual - timedelta(minutes=buffer_min)) < (outro_fim + timedelta(minutes=buffer_min)) and (
                fim_atual + timedelta(minutes=buffer_min)
            ) > (outro_inicio - timedelta(minutes=buffer_min)):
                return jsonify({"error": f"{motorista.nome} ja possui uma viagem programada para {outro_inicio.strftime('%d/%m/%Y %H:%M')}."}), 409

    status_anterior = str(row.status or "").strip()
    row.veiculo_id = veiculo.id
    row.motorista_id = motorista.id if motorista else None
    row.motorista_nome = (str(motorista.nome or "").strip() or None) if motorista else None
    row.data_hora_saida_prevista = saida
    row.data_hora_retorno_prevista = retorno
    row.alocado_por = session.get("username", "desconhecido")
    row.alocado_em = agora_br()
    row.status = "Alocada"
    row.atualizado_em = agora_br()
    row.departamento_solicitante = departamento
    observacao = str(payload.get("observacoes_logistica") or "").strip()
    if observacao:
        row.observacoes_logistica = observacao

    rota = estimar_rota_agendamento(
        {
            "logradouro": row.logradouro,
            "numero": row.numero,
            "bairro": row.bairro,
            "cidade": row.cidade,
            "uf": row.uf,
            "cep": row.cep,
            "latitude": row.destino_latitude,
            "longitude": row.destino_longitude,
        },
        origem_latitude=payload.get("origem_latitude"),
        origem_longitude=payload.get("origem_longitude"),
    )
    row.origem_latitude = rota.get("origem_latitude")
    row.origem_longitude = rota.get("origem_longitude")
    row.destino_latitude = rota.get("destino_latitude")
    row.destino_longitude = rota.get("destino_longitude")
    row.km_estimado = rota.get("km_estimado")
    row.km_estimado_retorno = rota.get("km_estimado_retorno")

    detalhe = f"Alocada no veículo {veiculo.nome_exibicao} para {saida.strftime('%d/%m/%Y %H:%M')}."
    if motorista:
        detalhe += f" Motorista: {motorista.nome}."
    if rota.get("km_estimado") is not None:
        detalhe += f" Estimativa: {rota['km_estimado']:.1f} km ida / {rota['km_estimado_retorno']:.1f} km ida e volta."
    _registrar_historico(
        row.id,
        evento="ALOCADA",
        usuario=session.get("username", "desconhecido"),
        status_anterior=status_anterior,
        status_novo="Alocada",
        detalhe=detalhe,
        payload=payload,
    )
    db.session.commit()
    _notificar_solicitante_agendamento(row, "Solicitacao de transporte alocada", detalhe)
    return jsonify({"sucesso": True, "solicitacao": _serializar_solicitacao(row, veiculo=veiculo)})


@agendamento_bp.route("/api/logistica/agendamento-veiculos/solicitacoes/alocar-lote", methods=["POST"])
@permission_required("PAGE_LOGISTICA_AGENDAMENTO")
def alocar_solicitacoes_lote_agendamento():
    payload = request.get_json(silent=True) or {}
    ids_raw = payload.get("ids") if isinstance(payload.get("ids"), list) else []
    ids: list[int] = []
    for item in ids_raw:
        try:
            sid = int(item)
        except (TypeError, ValueError):
            continue
        if sid > 0 and sid not in ids:
            ids.append(sid)
    if not ids:
        return jsonify({"error": "Informe as solicitações para alocação em lote."}), 400

    try:
        veiculo_id = int(payload.get("veiculo_id")) if payload.get("veiculo_id") not in (None, "") else None
    except (TypeError, ValueError):
        veiculo_id = None
    veiculo = AgendamentoVeiculo.query.get(veiculo_id) if veiculo_id else None
    if not veiculo:
        codigo = str(payload.get("veiculo_codigo") or "").strip().upper()
        veiculo = AgendamentoVeiculo.query.filter_by(codigo=codigo, ativo=True).first() if codigo else None
    if not veiculo:
        return jsonify({"error": "Selecione um veículo válido."}), 400

    try:
        motorista_id = int(payload.get("motorista_id")) if payload.get("motorista_id") not in (None, "") else None
    except (TypeError, ValueError):
        motorista_id = None
    motorista = AgendamentoMotorista.query.get(motorista_id) if motorista_id else None
    if not motorista:
        return jsonify({"error": "Selecione um motorista válido."}), 400

    try:
        saida = _parse_datetime(payload.get("data_hora_saida_prevista"), "a data e hora de saída", required=True)
        retorno = _parse_datetime(payload.get("data_hora_retorno_prevista"), "a previsão de retorno")
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if retorno and retorno <= saida:
        return jsonify({"error": "A previsão de retorno deve ser maior que a saída."}), 400

    departamento = str(payload.get("departamento_solicitante") or "").strip().upper()
    departamentos_validos = departamento_svc.nomes_ativos()
    # Departamento por solicitação (lote com departamentos diferentes); o
    # campo único continua valendo para quem não veio no mapa.
    mapa_raw = payload.get("departamentos") if isinstance(payload.get("departamentos"), dict) else {}
    departamento_por_id = {str(k): str(v or "").strip().upper() for k, v in mapa_raw.items()}
    for sid in ids:
        dep = departamento_por_id.get(str(sid)) or departamento
        if not dep or dep not in departamentos_validos:
            return jsonify({"error": "Selecione o departamento de cada solicitação."}), 400

    rows = _query_solicitacoes_visiveis().filter(AgendamentoSolicitacao.id.in_(ids)).all()
    found_ids = {int(r.id) for r in rows}
    missing = [sid for sid in ids if sid not in found_ids]
    if missing:
        return jsonify({"error": f"Solicitações não encontradas: {', '.join(str(x) for x in missing)}."}), 404

    for row in rows:
        if str(row.status or "").strip() in {"Concluida", "Cancelada"}:
            return jsonify({"error": f"Solicitação {row.codigo or row.id} já está finalizada e não pode ser alocada."}), 409
        bloqueio_liberacao = validar_liberacao_coleta(row)
        if bloqueio_liberacao:
            return jsonify({"error": bloqueio_liberacao}), 409

    buffer_min = int(
        getattr(veiculo, "janela_conflito_min", 0)
        or current_app.config.get("AGENDAMENTO_CONFLITO_MINUTOS", 30)
    )
    inicio_atual, fim_atual = _intervalo_planejado(AgendamentoSolicitacao(), veiculo=veiculo, inicio_override=saida, fim_override=retorno)

    query_veiculo = _query_solicitacoes_visiveis().filter(
        AgendamentoSolicitacao.veiculo_id == veiculo.id,
        AgendamentoSolicitacao.status.in_(["Alocada", "EmRota"]),
        AgendamentoSolicitacao.id.notin_(ids),
    )
    for existente in query_veiculo.all():
        outro_inicio, outro_fim = _intervalo_planejado(existente)
        if not outro_inicio or not outro_fim:
            continue
        mesma_janela = (
            inicio_atual == outro_inicio
            and (
                (fim_atual is None and outro_fim is None)
                or (fim_atual is not None and outro_fim is not None and fim_atual == outro_fim)
            )
        )
        if mesma_janela and int(existente.motorista_id or 0) == int(motorista.id):
            continue
        if (inicio_atual - timedelta(minutes=buffer_min)) < (outro_fim + timedelta(minutes=buffer_min)) and (
            fim_atual + timedelta(minutes=buffer_min)
        ) > (outro_inicio - timedelta(minutes=buffer_min)):
            return jsonify({"error": f"{veiculo.nome_exibicao} já possui uma saída programada para {outro_inicio.strftime('%d/%m/%Y %H:%M')}."}), 409

    query_motorista = _query_solicitacoes_visiveis().filter(
        AgendamentoSolicitacao.motorista_id == motorista.id,
        AgendamentoSolicitacao.status.in_(["Alocada", "EmAndamento", "EmRota"]),
        AgendamentoSolicitacao.id.notin_(ids),
    )
    for existente in query_motorista.all():
        outro_inicio, outro_fim = _intervalo_planejado(existente)
        if not outro_inicio or not outro_fim:
            continue
        mesma_janela = (
            inicio_atual == outro_inicio
            and (
                (fim_atual is None and outro_fim is None)
                or (fim_atual is not None and outro_fim is not None and fim_atual == outro_fim)
            )
        )
        if mesma_janela and int(existente.veiculo_id or 0) == int(veiculo.id):
            continue
        if (inicio_atual - timedelta(minutes=buffer_min)) < (outro_fim + timedelta(minutes=buffer_min)) and (
            fim_atual + timedelta(minutes=buffer_min)
        ) > (outro_inicio - timedelta(minutes=buffer_min)):
            return jsonify({"error": f"{motorista.nome} ja possui uma viagem programada para {outro_inicio.strftime('%d/%m/%Y %H:%M')}."}), 409

    observacao = str(payload.get("observacoes_logistica") or "").strip()
    usuario = session.get("username", "desconhecido")
    atualizados = 0
    for row in rows:
        status_anterior = str(row.status or "").strip()
        row.veiculo_id = veiculo.id
        row.motorista_id = motorista.id
        row.motorista_nome = str(motorista.nome or "").strip() or None
        row.data_hora_saida_prevista = saida
        row.data_hora_retorno_prevista = retorno
        row.alocado_por = usuario
        row.alocado_em = agora_br()
        row.status = "Alocada"
        row.atualizado_em = agora_br()
        row.departamento_solicitante = departamento_por_id.get(str(row.id)) or departamento
        if observacao:
            row.observacoes_logistica = observacao

        rota = estimar_rota_agendamento(
            {
                "logradouro": row.logradouro,
                "numero": row.numero,
                "bairro": row.bairro,
                "cidade": row.cidade,
                "uf": row.uf,
                "cep": row.cep,
                "latitude": row.destino_latitude,
                "longitude": row.destino_longitude,
            },
            origem_latitude=payload.get("origem_latitude"),
            origem_longitude=payload.get("origem_longitude"),
        )
        row.origem_latitude = rota.get("origem_latitude")
        row.origem_longitude = rota.get("origem_longitude")
        row.destino_latitude = rota.get("destino_latitude")
        row.destino_longitude = rota.get("destino_longitude")
        row.km_estimado = rota.get("km_estimado")
        row.km_estimado_retorno = rota.get("km_estimado_retorno")

        detalhe = f"Alocada em lote no veículo {veiculo.nome_exibicao} para {saida.strftime('%d/%m/%Y %H:%M')}. Motorista: {motorista.nome}."
        _registrar_historico(
            row.id,
            evento="ALOCADA",
            usuario=usuario,
            status_anterior=status_anterior,
            status_novo="Alocada",
            detalhe=detalhe,
            payload={
                "lote": True,
                "ids": ids,
                "veiculo_id": veiculo.id,
                "motorista_id": motorista.id,
                "data_hora_saida_prevista": payload.get("data_hora_saida_prevista"),
                "data_hora_retorno_prevista": payload.get("data_hora_retorno_prevista"),
            },
        )
        atualizados += 1

    db.session.commit()
    return jsonify({"sucesso": True, "total": atualizados})


@agendamento_bp.route("/api/logistica/agendamento-veiculos/solicitacoes/<int:solicitacao_id>/status", methods=["POST"])
@permission_required("PAGE_LOGISTICA_AGENDAMENTO")
def atualizar_status_agendamento(solicitacao_id: int):
    row = _get_solicitacao_visivel(solicitacao_id)
    if not row:
        return jsonify({"error": "Solicitação não encontrada."}), 404
    status_atual = str(row.status or "").strip()
    if status_atual in {"Cancelada", "Concluida"}:
        return jsonify({"error": "A solicitação já está encerrada."}), 409

    payload = request.get_json(silent=True) or {}
    novo_status = str(payload.get("status") or "").strip()
    if novo_status not in STATUS_SOLICITACAO:
        return jsonify({"error": "Status inválido."}), 400
    if novo_status == "Cancelada":
        return jsonify({"error": "Use a ação de cancelamento."}), 400
    if novo_status == "Alocada":
        return jsonify({"error": "Use a ação de alocação para definir veículo e horário."}), 400
    if novo_status == "EmAndamento" and status_atual not in {"Alocada", "EmAndamento"}:
        return jsonify({"error": "A solicitação precisa estar alocada antes de entrar em andamento."}), 409
    if novo_status == "EmRota" and status_atual not in {"Alocada", "EmAndamento", "EmRota"}:
        return jsonify({"error": "A solicitação precisa estar alocada antes de entrar em rota."}), 409
    if novo_status == "Concluida" and status_atual not in {"Alocada", "EmAndamento", "EmRota"}:
        return jsonify({"error": "A solicitação precisa estar alocada ou em andamento antes da conclusão."}), 409
    if novo_status == "Concluida":
        username = session.get("username", "")
        role = session.get("role", "")
        is_motorista_desta_viagem = False
        if row.motorista_id:
            mot = AgendamentoMotorista.query.get(row.motorista_id)
            if mot and mot.usuario_username == username:
                is_motorista_desta_viagem = True
        if role != "Admin" and not is_motorista_desta_viagem:
            return jsonify({"error": "Somente o motorista da viagem ou admin pode concluir."}), 403
    if novo_status == "Pendente" and status_atual in {"EmRota", "EmAndamento"}:
        return jsonify({"error": "Não é possível voltar uma solicitação em andamento para pendente."}), 409

    row.status = novo_status
    row.atualizado_em = agora_br()
    observacao = str(payload.get("observacoes_logistica") or "").strip()
    if observacao:
        row.observacoes_logistica = observacao
    if novo_status == "Pendente":
        row.veiculo_id = None
        row.motorista_id = None
        row.motorista_nome = None
        row.data_hora_saida_prevista = None
        row.data_hora_retorno_prevista = None
        row.origem_latitude = None
        row.origem_longitude = None
        row.destino_latitude = None
        row.destino_longitude = None
        row.km_estimado = None
        row.km_estimado_retorno = None
        row.alocado_por = None
        row.alocado_em = None
    if novo_status == "Concluida":
        try:
            row.data_hora_saida_real = _parse_datetime(payload.get("data_hora_saida_real"), "a saída real")
            row.data_hora_retorno_real = _parse_datetime(payload.get("data_hora_retorno_real"), "o retorno real")
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        row.concluido_por = session.get("username", "desconhecido")
        row.concluido_em = agora_br()

    _registrar_historico(row.id, evento="STATUS_ALTERADO", usuario=session.get("username", "desconhecido"), status_anterior=status_atual, status_novo=novo_status, detalhe=observacao or f"Status alterado para {status_label_agendamento(novo_status)}.", payload=payload)
    db.session.commit()
    _notificar_solicitante_agendamento(row, "Status da solicitacao atualizado", observacao or f"Status alterado para {status_label_agendamento(novo_status)}.")
    veiculo = AgendamentoVeiculo.query.get(row.veiculo_id) if row.veiculo_id else None
    return jsonify({"sucesso": True, "solicitacao": _serializar_solicitacao(row, veiculo=veiculo)})


@agendamento_bp.route("/api/logistica/agendamento-veiculos/solicitacoes/<int:solicitacao_id>/cancelar", methods=["POST"])
@permission_required("PAGE_LOGISTICA_AGENDAMENTO")
def cancelar_solicitacao_agendamento(solicitacao_id: int):
    """Logística solicita cancelamento — o solicitante precisa aprovar."""
    row = _get_solicitacao_visivel(solicitacao_id)
    if not row:
        return jsonify({"error": "Solicitação não encontrada."}), 404
    if str(row.status or "").strip() == "Concluida":
        return jsonify({"error": "Não é possível cancelar uma solicitação concluída."}), 409
    if str(row.status or "").strip() == "Cancelada":
        return jsonify({"error": "Solicitação já cancelada."}), 409
    if str(row.status or "").strip() == "EmRota" and session.get("role") != "Admin":
        return jsonify({"error": "Somente admin pode cancelar uma solicitação em rota."}), 403

    payload = request.get_json(silent=True) or {}
    motivo = str(payload.get("motivo") or "").strip()
    if not motivo:
        return jsonify({"error": "Informe o motivo do cancelamento."}), 400

    usuario = session.get("username", "desconhecido")
    status_anterior = str(row.status or "").strip()
    if session.get("role") == "Admin":
        row.status = "Cancelada"
        row.cancelado_por = usuario
        row.cancelado_em = agora_br()
        row.motivo_cancelamento = motivo
        row.cancelamento_pendente = False
        row.cancelamento_solicitado_por = None
        row.cancelamento_motivo_pendente = None
        row.atualizado_em = agora_br()
        _registrar_historico(
            row.id,
            evento="CANCELAMENTO_ADMIN",
            usuario=usuario,
            status_anterior=status_anterior,
            status_novo="Cancelada",
            detalhe=f"Cancelada diretamente por admin. Motivo: {motivo}",
            payload=payload,
        )
        db.session.commit()
        _notificar_solicitante_agendamento(row, "Solicitacao cancelada", f"Cancelada diretamente por admin. Motivo: {motivo}")
        veiculo = AgendamentoVeiculo.query.get(row.veiculo_id) if row.veiculo_id else None
        return jsonify({"sucesso": True, "mensagem": "Solicitacao cancelada diretamente pelo admin.", "solicitacao": _serializar_solicitacao(row, veiculo=veiculo)})

    row.cancelamento_pendente = True
    row.cancelamento_solicitado_por = usuario
    row.cancelamento_motivo_pendente = motivo
    row.atualizado_em = agora_br()
    _registrar_historico(row.id, evento="CANCELAMENTO_SOLICITADO", usuario=usuario, status_anterior=status_anterior, detalhe=f"Cancelamento solicitado. Motivo: {motivo}", payload=payload)
    db.session.commit()
    _notificar_solicitante_agendamento(row, "Aprovacao de cancelamento solicitada", f"A logistica solicitou cancelamento. Motivo: {motivo}")
    veiculo = AgendamentoVeiculo.query.get(row.veiculo_id) if row.veiculo_id else None
    return jsonify({"sucesso": True, "mensagem": "Cancelamento solicitado. Aguardando aprovação do solicitante.", "solicitacao": _serializar_solicitacao(row, veiculo=veiculo)})


@agendamento_bp.route("/api/logistica/agendamento-veiculos/solicitacoes/<int:solicitacao_id>/aprovar-cancelamento", methods=["POST"])
@permission_required("PAGE_LOGISTICA_SOLICITACAO")
def aprovar_cancelamento_solicitacao(solicitacao_id: int):
    """Solicitante aprova o cancelamento pedido pela logistica."""
    row = _get_solicitacao_visivel(solicitacao_id)
    if not row:
        return jsonify({"error": "Solicitação não encontrada."}), 404
    if not row.cancelamento_pendente:
        return jsonify({"error": "Não há cancelamento pendente para esta solicitação."}), 409
    username = session.get("username", "")
    if row.solicitante != username and session.get("role") != "Admin":
        return jsonify({"error": "Somente o solicitante original ou admin pode aprovar."}), 403

    status_anterior = str(row.status or "").strip()
    motivo_aprovado = row.cancelamento_motivo_pendente
    row.status = "Cancelada"
    row.cancelado_por = row.cancelamento_solicitado_por
    row.cancelado_em = agora_br()
    row.motivo_cancelamento = motivo_aprovado
    row.cancelamento_pendente = False
    row.cancelamento_solicitado_por = None
    row.cancelamento_motivo_pendente = None
    row.atualizado_em = agora_br()
    _registrar_historico(row.id, evento="CANCELAMENTO_APROVADO", usuario=username, status_anterior=status_anterior, status_novo="Cancelada", detalhe=f"Cancelamento aprovado por {username}. Motivo: {motivo_aprovado}")
    db.session.commit()
    _notificar_solicitante_agendamento(row, "Cancelamento aprovado", f"Cancelamento aprovado por {username}.")
    veiculo = AgendamentoVeiculo.query.get(row.veiculo_id) if row.veiculo_id else None
    return jsonify({"sucesso": True, "solicitacao": _serializar_solicitacao(row, veiculo=veiculo)})


@agendamento_bp.route("/api/logistica/agendamento-veiculos/solicitacoes/<int:solicitacao_id>/rejeitar-cancelamento", methods=["POST"])
@permission_required("PAGE_LOGISTICA_SOLICITACAO")
def rejeitar_cancelamento_solicitacao(solicitacao_id: int):
    """Solicitante rejeita o cancelamento pedido pela logistica."""
    row = _get_solicitacao_visivel(solicitacao_id)
    if not row:
        return jsonify({"error": "Solicitação não encontrada."}), 404
    if not row.cancelamento_pendente:
        return jsonify({"error": "Não há cancelamento pendente para esta solicitação."}), 409
    username = session.get("username", "")
    if row.solicitante != username and session.get("role") != "Admin":
        return jsonify({"error": "Somente o solicitante original ou admin pode rejeitar."}), 403

    row.cancelamento_pendente = False
    row.cancelamento_solicitado_por = None
    row.cancelamento_motivo_pendente = None
    row.atualizado_em = agora_br()
    _registrar_historico(row.id, evento="CANCELAMENTO_REJEITADO", usuario=username, detalhe=f"Cancelamento rejeitado por {username}.")
    db.session.commit()
    _notificar_solicitante_agendamento(row, "Cancelamento rejeitado", f"Cancelamento rejeitado por {username}.")
    veiculo = AgendamentoVeiculo.query.get(row.veiculo_id) if row.veiculo_id else None
    return jsonify({"sucesso": True, "solicitacao": _serializar_solicitacao(row, veiculo=veiculo)})


@agendamento_bp.route("/api/logistica/agendamento-veiculos/disponibilidade")
@permission_required("PAGE_LOGISTICA_SOLICITACAO")
def disponibilidade_veiculos():
    """Retorna blocos ocupados por veículo para um intervalo de datas."""
    data_inicio_str = request.args.get("data_inicio", "")
    data_fim_str = request.args.get("data_fim", "")
    try:
        data_inicio = datetime.strptime(data_inicio_str, "%Y-%m-%d") if data_inicio_str else agora_br().replace(hour=0, minute=0, second=0, microsecond=0)
        data_fim = datetime.strptime(data_fim_str, "%Y-%m-%d").replace(hour=23, minute=59, second=59) if data_fim_str else data_inicio + timedelta(days=7)
    except ValueError:
        data_inicio = agora_br().replace(hour=0, minute=0, second=0, microsecond=0)
        data_fim = data_inicio + timedelta(days=7)

    veiculos = AgendamentoVeiculo.query.filter_by(ativo=True).order_by(AgendamentoVeiculo.ordem_exibicao).all()
    solicitacoes = AgendamentoSolicitacao.query.filter(
        AgendamentoSolicitacao.veiculo_id.isnot(None),
        AgendamentoSolicitacao.data_hora_saida_prevista.isnot(None),
        AgendamentoSolicitacao.status.in_(["Alocada", "EmAndamento", "EmRota"]),
        _filtro_solicitacao_visivel(),
        AgendamentoSolicitacao.data_hora_saida_prevista >= data_inicio,
        AgendamentoSolicitacao.data_hora_saida_prevista <= data_fim,
    ).all()

    blocos_por_veiculo = {}
    for v in veiculos:
        blocos_por_veiculo[v.id] = {
            "veiculo_id": v.id,
            "nome": v.nome_exibicao,
            "placa": v.placa or "",
            "duracao_padrao_min": v.duracao_padrao_min,
            "blocos": [],
        }

    for s in solicitacoes:
        vid = s.veiculo_id
        if vid not in blocos_por_veiculo:
            continue
        inicio = s.data_hora_saida_prevista
        duracao = s.tempo_estimado_min or blocos_por_veiculo[vid]["duracao_padrao_min"] or 120
        fim = inicio + timedelta(minutes=duracao)
        blocos_por_veiculo[vid]["blocos"].append({
            "solicitacao_id": s.id,
            "codigo": s.codigo or "",
            "tipo": s.tipo or "",
            "parceiro": s.parceiro_nome or "",
            "status": s.status,
            "inicio": inicio.strftime("%Y-%m-%d %H:%M"),
            "fim": fim.strftime("%Y-%m-%d %H:%M"),
            "duracao_min": duracao,
        })

    for vid in blocos_por_veiculo:
        blocos_por_veiculo[vid]["blocos"].sort(key=lambda b: b["inicio"])

    return jsonify({
        "veiculos": list(blocos_por_veiculo.values()),
        "data_inicio": data_inicio.strftime("%Y-%m-%d"),
        "data_fim": data_fim.strftime("%Y-%m-%d"),
    })


@agendamento_bp.route("/api/logistica/agendamento-veiculos/sugestao-rota")
@permission_required("PAGE_LOGISTICA_AGENDAMENTO")
def sugestao_rota():
    """Sugere a ordem das coletas/entregas de um dia usando nearest-neighbor."""
    from math import radians, sin, cos, sqrt, atan2
    data_str = request.args.get("data", "")
    veiculo_id = request.args.get("veiculo_id", "")
    try:
        data = datetime.strptime(data_str, "%Y-%m-%d") if data_str else agora_br()
    except ValueError:
        data = agora_br()
    dia_inicio = data.replace(hour=0, minute=0, second=0, microsecond=0)
    dia_fim = dia_inicio + timedelta(days=1)

    q = AgendamentoSolicitacao.query.filter(
        AgendamentoSolicitacao.status.in_(["Alocada", "EmAndamento"]),
        _filtro_solicitacao_visivel(),
        AgendamentoSolicitacao.data_hora_saida_prevista.isnot(None),
        AgendamentoSolicitacao.data_hora_saida_prevista >= dia_inicio,
        AgendamentoSolicitacao.data_hora_saida_prevista < dia_fim,
    )
    if veiculo_id:
        q = q.filter(AgendamentoSolicitacao.veiculo_id == int(veiculo_id))
    rows = q.all()

    if not rows:
        return jsonify({"sugestao": [], "mensagem": "Nenhuma solicitação alocada para este dia."})

    from conferencia_app.config import Config
    base_lat = Config.AGENDAMENTO_BASE_LAT
    base_lng = Config.AGENDAMENTO_BASE_LNG

    def haversine(lat1, lon1, lat2, lon2):
        R = 6371
        dlat = radians(lat2 - lat1)
        dlon = radians(lon2 - lon1)
        a = sin(dlat / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(dlon / 2) ** 2
        return R * 2 * atan2(sqrt(a), sqrt(1 - a))

    pontos = []
    for r in rows:
        lat = r.destino_latitude or 0
        lng = r.destino_longitude or 0
        pontos.append({
            "id": r.id,
            "codigo": r.codigo or "",
            "tipo": r.tipo or "",
            "parceiro": r.parceiro_nome or "",
            "cidade": r.cidade_destino or "",
            "uf": r.uf_destino or "",
            "lat": float(lat),
            "lng": float(lng),
            "km_estimado": float(r.km_estimado or 0),
            "saida_prevista": r.data_hora_saida_prevista.strftime("%Y-%m-%d %H:%M") if r.data_hora_saida_prevista else "",
        })

    # Nearest-neighbor a partir da base
    ordenados = []
    restantes = list(pontos)
    cur_lat, cur_lng = base_lat, base_lng
    velocidade_media_kmh = 50
    tempo_parada_min = 30

    while restantes:
        melhor = None
        melhor_dist = float("inf")
        for p in restantes:
            if p["lat"] == 0 and p["lng"] == 0:
                d = 9999
            else:
                d = haversine(cur_lat, cur_lng, p["lat"], p["lng"])
            if d < melhor_dist:
                melhor_dist = d
                melhor = p
        restantes.remove(melhor)
        km_trecho = round(melhor_dist * 1.28, 1) if melhor_dist < 9000 else 0
        tempo_trecho_min = round((km_trecho / velocidade_media_kmh) * 60) if km_trecho > 0 else 0
        melhor["ordem"] = len(ordenados) + 1
        melhor["km_trecho"] = km_trecho
        melhor["tempo_trecho_min"] = tempo_trecho_min
        melhor["tempo_parada_min"] = tempo_parada_min
        melhor["tempo_total_min"] = tempo_trecho_min + tempo_parada_min
        ordenados.append(melhor)
        if melhor["lat"] != 0 or melhor["lng"] != 0:
            cur_lat, cur_lng = melhor["lat"], melhor["lng"]

    tempo_acumulado = 0
    for p in ordenados:
        tempo_acumulado += p["tempo_total_min"]
        p["tempo_acumulado_min"] = tempo_acumulado

    return jsonify({"sugestao": ordenados, "data": data.strftime("%Y-%m-%d"), "veiculo_id": veiculo_id or None})


def _auto_transicao_em_andamento():
    """Muda Alocada -> EmAndamento quando a data de saída prevista chegou."""
    hoje = agora_br().replace(hour=0, minute=0, second=0, microsecond=0)
    rows = AgendamentoSolicitacao.query.filter(
        AgendamentoSolicitacao.status == "Alocada",
        _filtro_solicitacao_visivel(),
        AgendamentoSolicitacao.data_hora_saida_prevista.isnot(None),
        AgendamentoSolicitacao.data_hora_saida_prevista < hoje + timedelta(days=1),
    ).all()
    for row in rows:
        row.status = "EmAndamento"
        row.atualizado_em = agora_br()
        _registrar_historico(
            row.id,
            evento="AUTO_EM_ANDAMENTO",
            usuario="sistema",
            status_anterior="Alocada",
            status_novo="EmAndamento",
            detalhe="Status alterado automaticamente: dia da viagem chegou.",
        )
    if rows:
        db.session.commit()


@agendamento_bp.route("/api/logistica/motorista/minhas-viagens")
@permission_required("PAGE_LOGISTICA_MOTORISTA")
def minhas_viagens_motorista():
    """Retorna viagens do motorista logado (usa usuario_username)."""
    username = session.get("username", "")
    sincronizar_motoristas_usuarios(commit=True)
    motorista = AgendamentoMotorista.query.filter_by(usuario_username=username).first()
    if not motorista:
        return jsonify({"viagens": [], "motorista": None})
    rows = (
        _query_solicitacoes_visiveis()
        .filter(
            AgendamentoSolicitacao.motorista_id == motorista.id,
            AgendamentoSolicitacao.status.in_(STATUS_ATIVOS | {"Concluida"}),
        )
        .order_by(AgendamentoSolicitacao.data_hora_saida_prevista.asc())
        .all()
    )
    viagens = []
    for row in rows:
        veiculo = AgendamentoVeiculo.query.get(row.veiculo_id) if row.veiculo_id else None
        viagens.append(_serializar_solicitacao(row, veiculo=veiculo))
    return jsonify({
        "viagens": viagens,
        "motorista": serializar_motorista(motorista),
    })


@agendamento_bp.route("/api/logistica/motorista/finalizar/<int:solicitacao_id>", methods=["POST"])
@permission_required("PAGE_LOGISTICA_MOTORISTA")
def motorista_finalizar_viagem(solicitacao_id: int):
    """Motorista marca viagem como Concluída."""
    username = session.get("username", "")
    sincronizar_motoristas_usuarios(commit=True)
    motorista = AgendamentoMotorista.query.filter_by(usuario_username=username).first()
    if not motorista:
        return jsonify({"error": "Motorista não encontrado para este usuário."}), 404
    row = _get_solicitacao_visivel(solicitacao_id)
    if not row:
        return jsonify({"error": "Solicitação não encontrada."}), 404
    if row.motorista_id != motorista.id:
        return jsonify({"error": "Esta viagem não pertence a você."}), 403
    status_atual = str(row.status or "").strip()
    if status_atual in {"Concluida", "Cancelada"}:
        return jsonify({"error": "Viagem já encerrada."}), 409
    if status_atual not in {"EmRota"}:
        return jsonify({"error": "Você precisa iniciar a viagem antes de finalizar."}), 409
    row.status = "Concluida"
    row.concluido_por = username
    row.concluido_em = agora_br()
    row.data_hora_retorno_real = agora_br()
    row.atualizado_em = agora_br()
    _registrar_historico(
        row.id,
        evento="CONCLUIDA_MOTORISTA",
        usuario=username,
        status_anterior=status_atual,
        status_novo="Concluida",
        detalhe=f"Viagem finalizada pelo motorista {motorista.nome}.",
    )
    db.session.commit()
    veiculo = AgendamentoVeiculo.query.get(row.veiculo_id) if row.veiculo_id else None
    return jsonify({"sucesso": True, "solicitacao": _serializar_solicitacao(row, veiculo=veiculo)})


@agendamento_bp.route("/api/logistica/motorista/iniciar/<int:solicitacao_id>", methods=["POST"])
@permission_required("PAGE_LOGISTICA_MOTORISTA")
def motorista_iniciar_viagem(solicitacao_id: int):
    """Motorista confirma que iniciou a viagem (Alocada/EmAndamento -> EmRota)."""
    username = session.get("username", "")
    sincronizar_motoristas_usuarios(commit=True)
    motorista = AgendamentoMotorista.query.filter_by(usuario_username=username).first()
    if not motorista:
        return jsonify({"error": "Motorista não encontrado para este usuário."}), 404
    row = _get_solicitacao_visivel(solicitacao_id)
    if not row:
        return jsonify({"error": "Solicitação não encontrada."}), 404
    if row.motorista_id != motorista.id:
        return jsonify({"error": "Esta viagem não pertence a você."}), 403
    status_atual = str(row.status or "").strip()
    if status_atual in {"Concluida", "Cancelada"}:
        return jsonify({"error": "Viagem já encerrada."}), 409
    if status_atual not in {"Alocada", "EmAndamento"}:
        return jsonify({"error": "Viagem precisa estar alocada para iniciar."}), 409
    row.status = "EmRota"
    row.data_hora_saida_real = agora_br()
    row.atualizado_em = agora_br()
    _registrar_historico(
        row.id,
        evento="INICIADA_MOTORISTA",
        usuario=username,
        status_anterior=status_atual,
        status_novo="EmRota",
        detalhe=f"Viagem iniciada pelo motorista {motorista.nome}.",
    )
    db.session.commit()
    veiculo = AgendamentoVeiculo.query.get(row.veiculo_id) if row.veiculo_id else None
    return jsonify({"sucesso": True, "solicitacao": _serializar_solicitacao(row, veiculo=veiculo)})
