"""Rotas da Conferencia de Expedicao (dashboard + conferencia cega)."""

import os
from datetime import datetime
from io import BytesIO

from flask import (
    Blueprint,
    current_app,
    jsonify,
    render_template,
    request,
    send_file,
    session,
)
from sqlalchemy.exc import IntegrityError
from werkzeug.utils import secure_filename

from ..auth import has_permission, permission_required, permission_required_any, roles_required
from ..extensions import db
from ..models import (
    ExpedicaoRomaneio,
    ExpedicaoOrdemFat,
    ExpedicaoOrdemFatItem,
    ExpedicaoOrdemFatVolume,
    ExpedicaoConferenciaSimples,
    ExpedicaoConferenciaSimplesFoto,
)
from ..services import expedicao_desenho_service as desenho_svc
from ..services import expedicao_etiqueta_pdf as etiqueta_pdf
from ..services import expedicao_etiqueta_serie as etiqueta_serie
from ..services import expedicao_etiqueta_service as etiqueta_svc
from ..services import expedicao_fat_comparacao_nf_service as comparacao_nf_svc
from ..services import expedicao_fat_service as svc
from ..services import expedicao_grv_trilha_service as grv_trilha_svc
from ..services import expedicao_log_service as log_svc
from ..services import expedicao_pendentes_pdf as pendentes_pdf
from ..services import expedicao_relatorio_service as relatorio_svc
from ..services import expedicao_triangulacao_service as triangulacao_svc
from ..services.expedicao_photo_storage import using_drive, upload_to_drive
from ..tempo import agora_br
from .bia_trilha_routes import exige_trilha


expedicao_fat_bp = Blueprint("expedicao_fat", __name__)

PERMISSION = "PAGE_EXPEDICAO_CONF_CEGA"
# Relatório simples: dados sem nomes. O gerencial mostra quanto cada conferente
# conferiu. Os dois só para Admin, ou quem ganhar a permissão na Gestão de acessos.
PERMISSION_RELATORIO = "PAGE_EXPEDICAO_CONF_CEGA_RELATORIO"
PERMISSION_RELATORIO_GERENCIAL = "PAGE_EXPEDICAO_CONF_CEGA_RELATORIO_GERENCIAL"
ROLES = ("Conferente", "Admin", "Fiscal", "Logística", "Comex")

# "Faturado sem conferência": exibe apenas a partir desta solicitação de
# faturamento (cod_ordem_fat). O backlog antigo (NFs emitidas na origem antes
# do uso da conferência cega) fica oculto para não poluir a fila.
FAT_SEM_CONF_COD_MINIMO = 1594


def _iso(value):
    return value.isoformat() if value else None


def _ordem_editavel(ordem: ExpedicaoOrdemFat) -> bool:
    """Permite conferir/editar enquanto a expedicao nao foi concluida.

    - Pendente: primeira conferencia.
    - Conferido/Ag. Fat: pode reeditar a conferencia (corrigir contagem/pesos)
      antes de emitir a NF.
    - Faturado sem conferência: NF emitida na origem sem conferencia; a
      conferencia cega e OBRIGATORIA para liberar a expedicao.
    - Faturado + conferido apos o faturamento: a conferencia foi feita tardia
      (registro conferido_pos_faturamento); permite corrigir a contagem
      enquanto a ordem ainda nao foi expedida.
    - Expedida: bloqueada (fluxo ja concluido)."""
    if ordem.status in (
        svc.STATUS_PENDENTE,
        svc.STATUS_CONFERIDO,
        svc.STATUS_FATURADO_SEM_CONF,
    ):
        return True
    if ordem.status == svc.STATUS_FATURADO and ordem.conferido_pos_faturamento:
        return True
    return False


def _ordem_resumo(ordem: ExpedicaoOrdemFat, total_itens: int | None = None) -> dict:
    if total_itens is None:
        total_itens = ExpedicaoOrdemFatItem.query.filter_by(ordem_id=ordem.id).count()
    return {
        "id": ordem.id,
        "codigo_interno": ordem.codigo_interno,
        "cod_ordem_fat": ordem.cod_ordem_fat,
        "nf_manual": svc.eh_nf_manual(ordem),
        "cliente": ordem.cliente,
        "orcamento": ordem.orcamento,
        "pedido": ordem.pedido,
        "liberado_faturar": ordem.liberado_faturar,
        "status": ordem.status,
        "status_slug": svc.status_slug(ordem.status),
        "divergente": bool(ordem.divergente),
        "editavel": _ordem_editavel(ordem),
        "numero_nf": ordem.numero_nf,
        "triangulacao": ordem.triangulacao,
        "numero_nf_entrega": ordem.numero_nf_entrega,
        "cliente_entrega": ordem.cliente_entrega,
        "conferente": ordem.conferente,
        "conferido_pos_faturamento": bool(ordem.conferido_pos_faturamento),
        "total_itens": total_itens,
        "operacao_tipo": ordem.operacao_tipo or "nacional",
        "peso_liquido": ordem.peso_liquido,
        "peso_bruto": ordem.peso_bruto,
        "qtde_volumes": ordem.qtde_volumes,
        "especie_volumes": ordem.especie_volumes,
        "marca_volumes": ordem.marca_volumes,
        "dt_solicitacao_fat": _iso(ordem.dt_solicitacao_fat),
        "dt_previsao_entrega": _iso(ordem.dt_previsao_entrega),
        "conferido_at": _iso(ordem.conferido_at),
        "faturado_at": _iso(ordem.faturado_at),
        "expedido_at": _iso(ordem.expedido_at),
        "expedicao_registro_id": ordem.expedicao_registro_id,
        "expedido_sem_conferencia": bool(ordem.expedido_sem_conferencia),
        "expedido_sem_conferencia_motivo": ordem.expedido_sem_conferencia_motivo,
    }


@expedicao_fat_bp.route("/expedicao/conferencia-cega")
@permission_required(PERMISSION)
def conferencia_expedicao_page():
    gerencial = has_permission(PERMISSION_RELATORIO_GERENCIAL)
    return render_template(
        "expedicao_conf_cega.html",
        user=session["username"],
        user_role=session.get("role", ""),
        is_admin=session.get("role") == "Admin",
        relatorio_opcoes=relatorio_svc.opcoes(gerencial) if gerencial or has_permission(PERMISSION_RELATORIO) else None,
    )


@expedicao_fat_bp.route("/api/expedicao/conf-cega/relatorio.xlsx")
@permission_required_any(PERMISSION_RELATORIO, PERMISSION_RELATORIO_GERENCIAL)
def relatorio_conf_cega():
    try:
        stream, nome = relatorio_svc.gerar_excel(
            request.args, session.get("username") or "desconhecido", com_nomes=has_permission(PERMISSION_RELATORIO_GERENCIAL)
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return send_file(
        stream,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=nome,
    )


@expedicao_fat_bp.route("/api/expedicao/conf-cega/desenho/<n_os>")
@permission_required(PERMISSION)
def consultar_desenho_os(n_os):
    """A OS do item tem desenho no ERP? Atende as abas FAT e ST. A tela chama
    depois de montar os itens: se o ERP estiver fora, o Nº OS so' nao vira
    link - a conferencia segue normalmente."""
    try:
        documento = desenho_svc.localizar(n_os)
    except Exception:  # noqa: BLE001
        current_app.logger.warning("Desenho da OS %s indisponivel (ERP fora)", n_os, exc_info=True)
        return jsonify({"tem_desenho": False, "erp_indisponivel": True})
    if not documento:
        return jsonify({"tem_desenho": False})
    base = f"/api/expedicao/conf-cega/desenho/{documento['numero_os']}/arquivo"
    desenhos = [
        {"arquivo": f"{d['subdivisao']} – {d['filename']}" if d.get("subdivisao") else d["filename"],
         "url": f"{base}?i={i}" if i else base}
        for i, d in enumerate(documento["documentos"])
    ]
    return jsonify({
        "tem_desenho": True,
        "arquivo": desenhos[0]["arquivo"],
        "url": desenhos[0]["url"],
        "desenhos": desenhos,
    })


@expedicao_fat_bp.route("/api/expedicao/conf-cega/os-filhas/<n_os>")
@permission_required(PERMISSION)
def consultar_os_filhas(n_os):
    """OS dependentes da OS do item (abas FAT e ST). Mesmo trato do desenho:
    ERP fora so' esconde as filhas, a conferencia segue."""
    try:
        filhas = desenho_svc.os_filhas(n_os)
    except Exception:  # noqa: BLE001
        current_app.logger.warning("OS filhas da OS %s indisponiveis (ERP fora)", n_os, exc_info=True)
        return jsonify({"filhas": [], "erp_indisponivel": True})
    return jsonify({"filhas": filhas})


@expedicao_fat_bp.route("/api/expedicao/conf-cega/desenho/<n_os>/arquivo")
@permission_required(PERMISSION)
def abrir_desenho_os(n_os):
    try:
        conteudo, nome = desenho_svc.obter_arquivo(n_os, request.args.get("i", 0, type=int))
    except LookupError as exc:
        return jsonify({"error": str(exc)}), 404
    except Exception:  # noqa: BLE001
        current_app.logger.exception("Falha ao buscar o desenho da OS %s", n_os)
        return jsonify({"error": "Não foi possível buscar o desenho no ERP agora. Tente de novo em instantes."}), 503
    tipo = "application/pdf" if nome.lower().endswith(".pdf") else (
        "image/png" if nome.lower().endswith(".png") else "application/octet-stream")
    return current_app.response_class(conteudo, mimetype=tipo, headers={
        "Content-Disposition": f'inline; filename="{secure_filename(nome) or "desenho"}"',
    })


@expedicao_fat_bp.route("/api/expedicao/conf-cega/sync", methods=["POST"])
@roles_required(*ROLES)
def sincronizar_conf_cega():
    try:
        resumo = svc.sincronizar_ordens()
    except Exception as exc:  # noqa: BLE001 - retorna erro amigavel ao front
        current_app.logger.error("Falha ao sincronizar conferencia de expedicao: %s", exc)
        return jsonify({"error": f"Nao foi possivel consultar a API: {exc}"}), 502
    return jsonify({"sucesso": True, **resumo})


@expedicao_fat_bp.route("/api/expedicao/conf-cega/ordens/<int:cod_ordem_fat>/nf-entrega", methods=["POST"])
@permission_required(PERMISSION)
def definir_nf_entrega_conf_cega(cod_ordem_fat):
    """NF de entrega da triangulacao informada a mao (quando a ligacao
    automatica nao achou a remessa). Vazio desfaz."""
    ordem = ExpedicaoOrdemFat.query.filter_by(cod_ordem_fat=cod_ordem_fat, excluido=False).first()
    if not ordem:
        return jsonify({"error": "Ordem de faturamento nao encontrada."}), 404
    payload = request.get_json(silent=True) or {}
    try:
        triangulacao_svc.definir_nf_entrega(ordem, payload.get("numero_nf"), session.get("username") or "desconhecido")
    except ValueError as exc:
        db.session.rollback()
        return jsonify({"error": str(exc)}), 400
    return jsonify({"sucesso": True, "ordem": _ordem_resumo(ordem)})


@expedicao_fat_bp.route("/api/expedicao/conf-cega/nf-manual", methods=["POST"])
@roles_required(*ROLES)
def adicionar_nf_manual_conf_cega():
    """"Adicionar manualmente": NF sem ordem de faturamento na API (veio do
    romaneio pra ca). Entra como "Faturado sem conferência" pra ter conferencia,
    foto e acompanhamento, com a mesma trava pro romaneio."""
    payload = request.get_json(silent=True) or {}
    usuario = session.get("username") or "desconhecido"
    try:
        ordem = svc.registrar_nf_manual(payload.get("numero_nf"), usuario)
    except ValueError as exc:
        db.session.rollback()
        return jsonify({"error": str(exc)}), 400
    log_svc.registrar_log(
        origem="fat",
        ordem_id=ordem.id,
        cod_ordem=ordem.cod_ordem_fat,
        acao="nf_manual",
        usuario=usuario,
        status_anterior="",
        status_novo=ordem.status,
        divergente=False,
        pos_faturamento=False,
        diff_cabecalho=[{
            "campo": "acao", "label": "Ação", "de": "",
            "para": f"NF {ordem.numero_nf} incluída manualmente (dados do ERP)",
        }],
        diff_itens=[],
    )
    db.session.commit()
    return jsonify({"sucesso": True, "ordem": _ordem_resumo(ordem)}), 201


@expedicao_fat_bp.route("/api/expedicao/conf-cega/ordens", methods=["GET"])
@permission_required(PERMISSION)
def listar_ordens_conf_cega():
    slug = (request.args.get("status") or "").strip().lower()
    busca = (request.args.get("q") or "").strip().lower()

    ordens = ExpedicaoOrdemFat.query.filter_by(excluido=False).order_by(
        ExpedicaoOrdemFat.cod_ordem_fat.desc(),
    ).all()

    # Conferido x faturado: so' o que ja' esta' guardado, sem ir no ERP.
    divergentes_nf = comparacao_nf_svc.ordens_divergentes(ordens)

    # Contagem de itens em lote para evitar N+1
    contagens: dict[int, int] = {}
    for oid, total in (
        db.session.query(ExpedicaoOrdemFatItem.ordem_id, db.func.count(ExpedicaoOrdemFatItem.id))
        .group_by(ExpedicaoOrdemFatItem.ordem_id)
        .all()
    ):
        contagens[oid] = total

    # OS por ordem (para permitir busca por numero de OS) - carga em lote.
    os_por_ordem: dict[int, set[str]] = {}
    if busca:
        for oid, n_os in (
            db.session.query(ExpedicaoOrdemFatItem.ordem_id, ExpedicaoOrdemFatItem.n_os).all()
        ):
            os_por_ordem.setdefault(oid, set()).add(str(n_os or "").strip().lower())

    def _match_busca(ordem: ExpedicaoOrdemFat) -> bool:
        campos = " ".join([
            str(ordem.cod_ordem_fat or ""),
            str(ordem.orcamento or ""),
            str(ordem.pedido or ""),
            str(ordem.cliente or ""),
            str(ordem.numero_nf or ""),
        ]).lower()
        if busca in campos:
            return True
        return any(busca in os_val for os_val in os_por_ordem.get(ordem.id, ()))

    resumos = []
    metricas = {"pendente": 0, "conferido": 0, "faturado_sem_conf": 0, "faturado": 0, "romaneio": 0, "expedido": 0}

    # Mapeia numero_nf -> romaneio mais recente que a contém. O agrupamento em
    # romaneio é feito por NF (não por orçamento), pois um mesmo romaneio pode
    # reunir NFes de orçamentos/ordens diferentes. Usado apenas para exibir a
    # composição (badge) nas etapas "Em Romaneio" e "Expedido".
    from ..models import ExpedicaoRomaneio, ExpedicaoRomaneioNF

    nf_para_romaneio = {}
    linhas_nf = (
        db.session.query(ExpedicaoRomaneioNF, ExpedicaoRomaneio)
        .join(ExpedicaoRomaneio, ExpedicaoRomaneioNF.romaneio_id == ExpedicaoRomaneio.id)
        .all()
    )
    for nf_row, rom in linhas_nf:
        chave = str(nf_row.numero_nf or "").strip()
        if not chave:
            continue
        existente = nf_para_romaneio.get(chave)
        if not existente or rom.id > existente.id:
            nf_para_romaneio[chave] = rom

    for ordem in ordens:
        sl = svc.status_slug(ordem.status)
        # Faturado sem conferência: oculta o backlog antigo, exibindo apenas as
        # solicitações a partir de FAT_SEM_CONF_COD_MINIMO (não conta nem lista).
        if sl == "faturado_sem_conf" and (ordem.cod_ordem_fat or 0) < FAT_SEM_CONF_COD_MINIMO:
            continue
        metricas[sl] = metricas.get(sl, 0) + 1

        romaneio_info = None
        if sl in ("romaneio", "expedido"):
            rom = nf_para_romaneio.get(str(ordem.numero_nf or "").strip())
            if rom:
                romaneio_info = {
                    "id": rom.id,
                    "numero_romaneio": rom.numero_romaneio,
                    "status": rom.status,
                    "tipo_frete": rom.tipo_frete,
                }
                if sl == "expedido" and ordem.expedicao_registro_id:
                    registro = ExpedicaoConferenciaSimples.query.get(ordem.expedicao_registro_id)
                    if registro is not None:
                        romaneio_info["canhoto_pendente"] = registro.status == "Expedido" and not bool(registro.canhoto_file_name)

        # Busca por OS/orcamento percorre TODOS os status; ignora o filtro de
        # status enquanto houver termo de busca.
        if busca:
            if not _match_busca(ordem):
                continue
        elif slug and sl != slug:
            continue
        resumo = _ordem_resumo(ordem, contagens.get(ordem.id, 0))
        resumo["divergente_nf"] = ordem.id in divergentes_nf
        if sl in ("romaneio", "expedido"):
            resumo["romaneio"] = romaneio_info
        resumos.append(resumo)


    return jsonify({"ordens": resumos, "metricas": metricas})


@expedicao_fat_bp.route("/api/expedicao/conf-cega/ordens/<int:cod_ordem_fat>", methods=["GET"])
@permission_required(PERMISSION)
def obter_ordem_conf_cega(cod_ordem_fat):
    ordem = ExpedicaoOrdemFat.query.filter_by(cod_ordem_fat=cod_ordem_fat, excluido=False).first()
    if not ordem:
        return jsonify({"error": "Ordem de faturamento nao encontrada."}), 404

    conferido = ordem.status != svc.STATUS_PENDENTE
    editavel = _ordem_editavel(ordem)
    itens = []
    for it in ordem.itens:
        dados = {
            "id": it.id,
            "linha": it.linha,
            "cod_interno": it.cod_interno,
            "item": it.item,
            "n_os": it.n_os,
        }
        # Conferencia CEGA: a quantidade esperada (qtde_a_faturar) NUNCA e
        # enviada ao front-end. Ela existe apenas no back-end para validar a
        # contagem. Apos conferir, expomos o que o operador contou
        # (qtde_conferida) e se houve divergencia (booleano) — sem revelar
        # o numero esperado. ANTES de conferir, se ja existir uma contagem
        # PARCIAL salva (ver /salvar-parcial), devolve ela tambem pro campo
        # vir pre-preenchido - mas sem "divergente" (isso so' e' calculado
        # na conferencia oficial, nunca antes, senao vaza a resposta certa).
        if it.qtde_conferida is not None:
            dados["qtde_conferida"] = it.qtde_conferida
        if conferido:
            dados["divergente"] = bool(it.divergente)
        itens.append(dados)

    volumes = [
        {
            "especie": v.especie,
            "quantidade": v.quantidade,
            "altura_cm": v.altura_cm,
            "comprimento_cm": v.comprimento_cm,
            "largura_cm": v.largura_cm,
            "peso_kg": v.peso_kg,
        }
        for v in ordem.volumes
    ]

    resumo = _ordem_resumo(ordem, len(itens))
    resumo["itens"] = itens
    resumo["volumes"] = volumes
    resumo["conferido"] = conferido
    resumo["editavel"] = editavel
    resumo["historico"] = log_svc.listar_logs("fat", ordem.id)
    return jsonify(resumo)


@expedicao_fat_bp.route("/api/expedicao/conf-cega/ordens/<int:cod_ordem_fat>/etiqueta-red-molds.pdf")
@permission_required(PERMISSION)
def etiqueta_red_molds_pdf(cod_ordem_fat):
    """Etiqueta de expedicao (Identificacao de Volume), modelo Red Molds
    (105 x 200 mm), pra impressao termica Zebra - uma pagina por volume. So
    disponivel a partir do faturamento (a ordem precisa ter NF)."""
    return _etiqueta_pdf(cod_ordem_fat, etiqueta_pdf.RED_MOLDS, "etiqueta_red_molds")


@expedicao_fat_bp.route("/api/expedicao/conf-cega/ordens/<int:cod_ordem_fat>/etiqueta-columbia.pdf")
@permission_required(PERMISSION)
def etiqueta_columbia_pdf(cod_ordem_fat):
    """Mesma etiqueta no modelo Columbia (80 x 120 mm, sem OS)."""
    return _etiqueta_pdf(cod_ordem_fat, etiqueta_pdf.COLUMBIA, "etiqueta_columbia")


@expedicao_fat_bp.route("/api/expedicao/conf-cega/ordens/<int:cod_ordem_fat>/pendentes.pdf")
@permission_required(PERMISSION)
def pendentes_pdf_fat(cod_ordem_fat):
    """Itens sem contagem na tela (ids em ?itens=) + desenho de cada OS."""
    ordem = ExpedicaoOrdemFat.query.filter_by(cod_ordem_fat=cod_ordem_fat, excluido=False).first()
    if not ordem:
        return jsonify({"error": "Ordem de faturamento nao encontrada."}), 404
    itens = pendentes_pdf.filtrar_itens(ordem.itens, request.args.get("itens"))
    if not itens:
        return jsonify({"error": "Nenhum item pendente para imprimir."}), 400
    cabecalho = [
        ("Ordem de faturamento", str(ordem.cod_ordem_fat)),
        ("Código", ordem.codigo_interno),
        ("Cliente", ordem.cliente),
    ]
    pdf = pendentes_pdf.gerar_pdf(cabecalho, itens, len(ordem.itens), session["username"])
    return current_app.response_class(pdf, mimetype="application/pdf", headers={
        "Content-Disposition": f'inline; filename="pendentes_{cod_ordem_fat}.pdf"',
    })


# ZPL: impressao direta na Zebra (Zebra Browser Print) com o tamanho da
# etiqueta embutido (^PW/^LL) - o PDF fica como alternativa.
_MODELOS_ETIQUETA = {"red-molds": etiqueta_pdf.RED_MOLDS, "columbia": etiqueta_pdf.COLUMBIA}


@expedicao_fat_bp.route("/api/expedicao/conf-cega/ordens/<int:cod_ordem_fat>/etiqueta-<modelo>.zpl")
@permission_required(PERMISSION)
def etiqueta_zpl(cod_ordem_fat, modelo):
    from ..services import expedicao_etiqueta_zpl as etiqueta_zpl_svc

    modelo_etiqueta = _MODELOS_ETIQUETA.get(modelo)
    if modelo_etiqueta is None:
        return jsonify({"error": "Modelo de etiqueta desconhecido."}), 404
    dados, erro = _dados_etiqueta(cod_ordem_fat)
    if erro:
        return erro
    try:
        dpi = int(request.args.get("dpi") or etiqueta_zpl_svc.DPI_PADRAO)
    except (TypeError, ValueError):
        dpi = etiqueta_zpl_svc.DPI_PADRAO
    zpl = etiqueta_zpl_svc.gerar_etiqueta_zpl(modelo_etiqueta, dpi=dpi, **dados)
    return current_app.response_class(zpl, mimetype="text/plain; charset=utf-8")


# Etiqueta de numero de serie (50 x 150 mm), uma por OS: OS e data vem da
# conferencia; cliente (unico) e monte/produto/serie (listas paralelas a
# ?os=, uma posicao por OS a imprimir) sao digitados na tela.
def _etiqueta_serie(cod_ordem_fat):
    """(etiquetas, None) ou (None, resposta de erro)."""
    ordem = ExpedicaoOrdemFat.query.filter_by(cod_ordem_fat=cod_ordem_fat, excluido=False).first()
    if not ordem:
        return None, (jsonify({"error": "Ordem de faturamento nao encontrada."}), 404)
    if not ordem.conferido_at:
        return None, (jsonify({"error": "Conclua a conferencia antes de imprimir a etiqueta."}), 400)
    os_da_ordem = [os_ for os_ in etiqueta_serie.os_da_ordem(ordem) if os_]
    limpo = lambda v: str(v or "").strip()[:120]
    pedidas = [limpo(v) for v in request.args.getlist("os")] or os_da_ordem or [""]
    if any(os_ not in os_da_ordem for os_ in pedidas if os_):
        return None, (jsonify({"error": "OS nao pertence a esta ordem."}), 400)
    montes, produtos, series = ([limpo(v) for v in request.args.getlist(nome)] for nome in ("monte", "produto", "serie"))
    pos = lambda valores, i: valores[i] if i < len(valores) else ""
    data = ordem.conferido_at.strftime("%d/%m/%Y")
    return [
        etiqueta_serie.Etiqueta(cliente=limpo(request.args.get("cliente")), monte=pos(montes, i),
                                produto=pos(produtos, i), os=os_, data=data, serie=pos(series, i))
        for i, os_ in enumerate(pedidas)
    ], None


@expedicao_fat_bp.route("/api/expedicao/conf-cega/ordens/<int:cod_ordem_fat>/etiqueta-serie/registro")
@permission_required(PERMISSION)
def etiqueta_serie_registros(cod_ordem_fat):
    """O que ja' foi impresso/marcado por OS - a janela reabre preenchida."""
    ordem = ExpedicaoOrdemFat.query.filter_by(cod_ordem_fat=cod_ordem_fat, excluido=False).first()
    if not ordem:
        return jsonify({"error": "Ordem de faturamento nao encontrada."}), 404
    feitos = etiqueta_serie.registros(ordem)
    # Campo ainda vazio (OS pendente ou "Nao aplicavel") vem com a sugestao
    # tirada da descricao do item e da OS; o que ja' foi impresso prevalece.
    return jsonify({"os": [
        {"os": os_, "situacao": r.situacao if r else None,
         "monte": (r and r.monte) or sug["monte"], "produto": (r and r.produto) or sug["produto"],
         "serie": (r and r.serie) or sug["serie"],
         "cliente": r.cliente if r else "", "usuario": r.usuario if r else None,
         "registrado_em": _iso(r.registrado_em) if r else None}
        for os_ in etiqueta_serie.os_da_ordem(ordem)
        for r, sug in [(feitos.get(os_), etiqueta_serie.sugestao(ordem, os_))]
    ], "pendentes": etiqueta_serie.os_pendentes(ordem)})


@expedicao_fat_bp.route("/api/expedicao/conf-cega/ordens/<int:cod_ordem_fat>/etiqueta-serie/registro", methods=["POST"])
@permission_required(PERMISSION)
def etiqueta_serie_registrar(cod_ordem_fat):
    """Chamado pela tela depois de imprimir: grava cada OS como Impressa ou
    Nao aplicavel (requisito pra NF entrar no romaneio)."""
    ordem = ExpedicaoOrdemFat.query.filter_by(cod_ordem_fat=cod_ordem_fat, excluido=False).first()
    if not ordem:
        return jsonify({"error": "Ordem de faturamento nao encontrada."}), 404
    payload = request.get_json(silent=True) or {}
    linhas = payload.get("linhas")
    if not isinstance(linhas, list) or not linhas:
        return jsonify({"error": "Nenhuma OS informada."}), 400
    try:
        etiqueta_serie.registrar(ordem, linhas, payload.get("cliente"), session["username"])
    except ValueError as exc:
        db.session.rollback()
        return jsonify({"error": str(exc)}), 400
    return jsonify({"pendentes": etiqueta_serie.os_pendentes(ordem)})


@expedicao_fat_bp.route("/api/expedicao/conf-cega/ordens/<int:cod_ordem_fat>/etiqueta-serie.zpl")
@permission_required(PERMISSION)
def etiqueta_serie_zpl(cod_ordem_fat):
    etiquetas, erro = _etiqueta_serie(cod_ordem_fat)
    if erro:
        return erro
    try:
        dpi = int(request.args.get("dpi") or etiqueta_serie.DPI_PADRAO)
    except (TypeError, ValueError):
        dpi = etiqueta_serie.DPI_PADRAO
    return current_app.response_class(etiqueta_serie.gerar_zpl(etiquetas, dpi), mimetype="text/plain; charset=utf-8")


@expedicao_fat_bp.route("/api/expedicao/conf-cega/ordens/<int:cod_ordem_fat>/etiqueta-serie.pdf")
@permission_required(PERMISSION)
def etiqueta_serie_pdf(cod_ordem_fat):
    etiquetas, erro = _etiqueta_serie(cod_ordem_fat)
    if erro:
        return erro
    return current_app.response_class(etiqueta_serie.gerar_pdf(etiquetas), mimetype="application/pdf", headers={
        "Content-Disposition": f'inline; filename="etiqueta_serie_{cod_ordem_fat}.pdf"',
    })


def _dados_etiqueta(cod_ordem_fat):
    """(dados da etiqueta, None) ou (None, resposta de erro)."""
    ordem = ExpedicaoOrdemFat.query.filter_by(cod_ordem_fat=cod_ordem_fat, excluido=False).first()
    if not ordem:
        return None, (jsonify({"error": "Ordem de faturamento nao encontrada."}), 404)
    if not ordem.numero_nf:
        return None, (jsonify({"error": "Essa ordem ainda nao tem NF - etiqueta disponivel so apos o faturamento."}), 400)
    if ordem.triangulacao and not ordem.numero_nf_entrega:
        return None, (jsonify({"error": "Triangulação: informe a NF de entrega antes de imprimir a etiqueta."}), 400)

    os_texto = "/".join(
        dict.fromkeys(str(it.n_os).strip() for it in ordem.itens if str(it.n_os or "").strip())
    )

    try:
        qtde_volumes = int(float(str(ordem.qtde_volumes or "1").strip().replace(",", ".")))
    except (TypeError, ValueError):
        qtde_volumes = 1

    # Endereco do destinatario da propria NF; sem ela (bridge fora, NF sem
    # XML), cai na busca do cliente pelo nome no ERP, como antes.
    dados_nf = etiqueta_svc.dados_da_nf(ordem.nf_fisica)
    cliente = (ordem.cliente_entrega if ordem.numero_nf_entrega else "") or ordem.cliente or ""
    endereco_linhas = dados_nf.get("endereco_linhas") or etiqueta_svc.montar_endereco_formatado(
        etiqueta_svc.buscar_endereco_cliente(cliente)
    )

    return {
        "numero_nf": ordem.nf_fisica,
        "orcamento": ordem.orcamento or dados_nf.get("orcamento") or "",
        "os_texto": os_texto or dados_nf.get("os") or "",
        "cliente": cliente,
        "endereco_linhas": endereco_linhas,
        "qtde_volumes": qtde_volumes,
    }, None


def _etiqueta_pdf(cod_ordem_fat, modelo, prefixo_arquivo: str):
    dados, erro = _dados_etiqueta(cod_ordem_fat)
    if erro:
        return erro
    pdf_bytes = etiqueta_pdf.gerar_etiqueta_pdf(modelo, **dados)

    return send_file(
        BytesIO(pdf_bytes),
        mimetype="application/pdf",
        as_attachment=False,
        download_name=f"{prefixo_arquivo}_{cod_ordem_fat}.pdf",
    )


def _fotos_dir() -> str:
    fotos_dir = current_app.config.get("EXPEDICAO_CONFERENCIA_FOTOS_DIR", "")
    if not fotos_dir:
        fotos_dir = os.path.join(current_app.instance_path, "expedicao_conferencia_simples")
    return fotos_dir


def _is_drive_quota_service_account_error(exc):
    """Detecta o erro de service account sem cota de armazenamento no Drive."""
    msg = str(exc).lower()
    return (
        "service account" in msg
        and (
            "cota" in msg
            or "quota" in msg
            or "storage" in msg
            or "drive compartilhado" in msg
        )
    )


def _salvar_foto_expedicao(foto, fotos_dir, prefix, registro_id):
    """Persiste um FileStorage (Drive ou disco) e retorna (nome, caminho).

    Quando o Drive esta configurado mas a service account nao tem cota de
    armazenamento, faz fallback para salvar a foto localmente em vez de falhar.
    """
    ext = os.path.splitext(secure_filename(foto.filename or ""))[1] or ".jpg"
    nome = f"{prefix}_reg{registro_id}_{agora_br().strftime('%Y%m%d_%H%M%S_%f')}{ext}"
    if using_drive():
        try:
            stored = upload_to_drive(foto, nome)
            return nome, stored.file_path
        except Exception as exc:  # noqa: BLE001
            if not _is_drive_quota_service_account_error(exc):
                raise
            current_app.logger.warning(
                "Drive sem cota para service account; salvando foto de pre-expedicao localmente: %s",
                exc,
            )
            try:
                foto.stream.seek(0)
            except Exception:  # noqa: BLE001
                pass
    os.makedirs(fotos_dir, exist_ok=True)
    caminho = os.path.join(fotos_dir, nome)
    foto.save(caminho)
    return nome, caminho


def _obter_ou_criar_registro_rascunho(ordem, usuario):
    """Localiza (ou cria) o Registro de Expedicao vinculado a uma ordem
    faturada, para armazenar as fotos de material/cliente tiradas ANTES da
    expedicao. Fica como rascunho ('Pendente de expedicao', origem Romaneio)
    ate o romaneio ser expedido, quando entao vira 'Finalizado'."""
    registro = None
    if ordem.expedicao_registro_id:
        registro = ExpedicaoConferenciaSimples.query.get(ordem.expedicao_registro_id)
    if registro is None and ordem.nf_fisica:
        registro = (
            ExpedicaoConferenciaSimples.query
            .filter_by(numero_nf=ordem.nf_fisica, origem="Romaneio")
            .filter(ExpedicaoConferenciaSimples.status.in_(
                ["Pendente de expedição", "Pendente de expedicao"]))
            .order_by(ExpedicaoConferenciaSimples.id.desc())
            .first()
        )
    if registro is not None and not str(registro.numero_nf or "").strip() and ordem.nf_fisica:
        # Rascunho criado antes da nota sair: assume a NF assim que ela existe.
        registro.numero_nf = ordem.nf_fisica
    if registro is None:
        registro = ExpedicaoConferenciaSimples(
            orcamento=ordem.orcamento or "",
            tipo_referencia="Orcamento",
            conferente=usuario,
            numero_nf=ordem.numero_nf or "",
            nome_cliente=ordem.cliente or "",
            cliente_origem="Consyste",
            nf_origem="Consyste",
            origem="Romaneio",
            status="Pendente de expedição",
        )
        db.session.add(registro)
        db.session.flush()
        ordem.expedicao_registro_id = registro.id
    return registro


def _fotos_preexpedicao_payload(registro):
    """Serializa as fotos ja anexadas ao registro (material + cliente)."""
    if registro is None:
        return {"fotos_material": [], "foto_cliente_url": None}
    fotos = (
        ExpedicaoConferenciaSimplesFoto.query
        .filter_by(conferencia_id=registro.id)
        .order_by(ExpedicaoConferenciaSimplesFoto.id.asc())
        .all()
    )
    return {
        "registro_id": registro.id,
        "fotos_material": [
            {"id": f.id, "url": f"/api/expedicao/conferencia-simples/{registro.id}/foto/{f.id}"}
            for f in fotos
        ],
        "foto_cliente_url": (
            f"/api/expedicao/conferencia-simples/{registro.id}/foto-cliente"
            if registro.foto_cliente_file_name else None
        ),
    }


@expedicao_fat_bp.route(
    "/api/expedicao/conf-cega/ordens/<int:cod_ordem_fat>/fotos-preexpedicao",
    methods=["GET"],
)
@permission_required(PERMISSION)
def listar_fotos_preexpedicao(cod_ordem_fat):
    ordem = ExpedicaoOrdemFat.query.filter_by(cod_ordem_fat=cod_ordem_fat).first()
    if not ordem:
        return jsonify({"error": "Ordem de faturamento nao encontrada."}), 404
    registro = None
    if ordem.expedicao_registro_id:
        registro = ExpedicaoConferenciaSimples.query.get(ordem.expedicao_registro_id)
    elif ordem.nf_fisica:
        registro = (
            ExpedicaoConferenciaSimples.query
            .filter_by(numero_nf=ordem.nf_fisica, origem="Romaneio")
            .order_by(ExpedicaoConferenciaSimples.id.desc())
            .first()
        )
    return jsonify(_fotos_preexpedicao_payload(registro))


@expedicao_fat_bp.route(
    "/api/expedicao/conf-cega/ordens/<int:cod_ordem_fat>/fotos-preexpedicao",
    methods=["POST"],
)
@roles_required(*ROLES)
def upload_fotos_preexpedicao(cod_ordem_fat):
    """Anexa fotos do material e/ou do cliente a uma ordem ja Faturada, ANTES
    da expedicao. As fotos ficam num Registro de Expedicao em rascunho e sao
    reaproveitadas quando o romaneio for expedido (registro vira Finalizado)."""
    ordem = ExpedicaoOrdemFat.query.filter_by(cod_ordem_fat=cod_ordem_fat).first()
    if not ordem:
        return jsonify({"error": "Ordem de faturamento nao encontrada."}), 404
    if ordem.status == svc.STATUS_EXPEDIDO:
        return jsonify({"error": "As fotos não podem mais ser alteradas após a expedição."}), 400

    fotos_material = [f for f in request.files.getlist("fotos_material") if f and f.filename]
    foto_cliente = request.files.get("foto_cliente")
    if not fotos_material and not (foto_cliente and foto_cliente.filename):
        return jsonify({"error": "Envie ao menos uma foto do material ou do cliente."}), 400

    usuario = session.get("username", "desconhecido")
    agora = agora_br()

    try:
        registro = _obter_ou_criar_registro_rascunho(ordem, usuario)
        fotos_dir = _fotos_dir()
        diff_fotos = []
        for foto in fotos_material:
            nome, caminho = _salvar_foto_expedicao(foto, fotos_dir, "material", registro.id)
            diff_fotos.append(log_svc.mudanca("foto_material", "Foto do material", "", nome))
            db.session.add(ExpedicaoConferenciaSimplesFoto(
                conferencia_id=registro.id, file_name=nome, file_path=caminho,
            ))
        if foto_cliente and foto_cliente.filename:
            nome, caminho = _salvar_foto_expedicao(foto_cliente, fotos_dir, "cliente", registro.id)
            # "de" preenchido = a foto anterior do cliente foi substituida.
            diff_fotos.append(log_svc.mudanca(
                "foto_cliente", "Foto do cliente", registro.foto_cliente_file_name, nome,
            ))
            registro.foto_cliente_file_name = nome
            registro.foto_cliente_file_path = caminho
            registro.foto_cliente_uploaded_at = agora
            registro.foto_cliente_uploaded_by = usuario
        registro.updated_at = agora
        log_svc.registrar_evento(
            origem="fat",
            ordem=ordem,
            cod_ordem=ordem.cod_ordem_fat,
            acao="fotos",
            usuario=usuario,
            status_anterior=ordem.status,
            diff_cabecalho=diff_fotos,
        )
        db.session.commit()
    except Exception as exc:  # noqa: BLE001
        db.session.rollback()
        current_app.logger.exception("Falha ao salvar fotos de pre-expedicao")
        return jsonify({"error": f"Falha ao salvar as fotos: {exc}"}), 502

    return jsonify({"sucesso": True, **_fotos_preexpedicao_payload(registro)})


@expedicao_fat_bp.route("/api/expedicao/conf-cega/ordens/<int:cod_ordem_fat>/comparacao-nf", methods=["GET"])
@permission_required(PERMISSION)
def comparacao_nf_ordem_conf_cega(cod_ordem_fat):
    # Rota separada do detalhe: pode precisar baixar o XML da NF no ERP. So'
    # devolve quantidade da nota depois da conferencia oficial (ver o service).
    ordem = ExpedicaoOrdemFat.query.filter_by(cod_ordem_fat=cod_ordem_fat, excluido=False).first()
    if not ordem:
        return jsonify({"error": "Ordem de faturamento nao encontrada."}), 404
    return jsonify(comparacao_nf_svc.verificar(ordem))


@expedicao_fat_bp.route("/api/expedicao/conf-cega/ordens/<int:cod_ordem_fat>/trilha-grv", methods=["GET"])
@permission_required(PERMISSION)
def trilha_grv_ordem_conf_cega(cod_ordem_fat):
    # Rota separada do detalhe da ordem: a consulta vai no GRV e a tela da
    # conferencia nao pode ficar esperando o bridge pra abrir.
    ordem = ExpedicaoOrdemFat.query.filter_by(cod_ordem_fat=cod_ordem_fat, excluido=False).first()
    if not ordem:
        return jsonify({"error": "Ordem de faturamento nao encontrada."}), 404
    if svc.eh_nf_manual(ordem):
        # NF lancada a mao no Sync: o cod_ordem_fat nao e' uma OF do GRV.
        return jsonify({"disponivel": False, "motivo": "nf_manual", "eventos": []})
    return jsonify(grv_trilha_svc.buscar_trilha_grv(cod_ordem_fat))


@expedicao_fat_bp.route("/api/expedicao/conf-cega/ordens/<int:cod_ordem_fat>", methods=["DELETE"])
@permission_required("MANAGE_EXPEDICAO_EXCLUIR_ORDEM")
def excluir_ordem_conf_cega(cod_ordem_fat):
    """Exclui (soft-delete) uma ordem de faturamento do dashboard/fila.

    A linha e todo o historico de conferencia NAO sao apagados do banco -
    apenas somem da fila normal. Continuam localizaveis pela Auditoria de
    Expedicao (codigo interno, cliente, ordem etc.), garantindo que a ordem
    permaneca rastreavel mesmo apos a exclusao."""
    ordem = ExpedicaoOrdemFat.query.filter_by(cod_ordem_fat=cod_ordem_fat, excluido=False).first()
    if not ordem:
        return jsonify({"error": "Ordem de faturamento nao encontrada."}), 404

    payload = request.get_json(silent=True) or {}
    motivo = str(payload.get("motivo") or "").strip()
    if not motivo:
        return jsonify({"error": "Informe o motivo da exclusão."}), 400

    usuario = session.get("username", "desconhecido")
    agora = agora_br()
    ordem.excluido = True
    ordem.excluido_at = agora
    ordem.excluido_by = usuario
    ordem.excluido_motivo = motivo
    ordem.updated_at = agora

    log_svc.registrar_log(
        origem="fat",
        ordem_id=ordem.id,
        cod_ordem=ordem.cod_ordem_fat,
        acao="exclusao",
        usuario=usuario,
        status_anterior=ordem.status,
        status_novo=ordem.status,
        divergente=bool(ordem.divergente),
        pos_faturamento=bool(ordem.conferido_pos_faturamento),
        diff_cabecalho=[{"campo": "excluido", "label": "Exclusão", "de": "Não", "para": motivo}],
        diff_itens=[],
    )
    db.session.commit()
    return jsonify({"sucesso": True})


@expedicao_fat_bp.route("/api/expedicao/conf-cega/ordens/<int:cod_ordem_fat>/conferir", methods=["POST"])
@roles_required(*ROLES)
@exige_trilha("expedicao-conferir")
def conferir_ordem_conf_cega(cod_ordem_fat):
    ordem = ExpedicaoOrdemFat.query.filter_by(cod_ordem_fat=cod_ordem_fat).first()
    if not ordem:
        return jsonify({"error": "Ordem de faturamento nao encontrada."}), 404
    if not _ordem_editavel(ordem):
        return jsonify({
            "error": f"Ordem '{ordem.status}' nao pode ser editada."
        }), 400

    payload = request.get_json(silent=True) or {}
    itens_payload = payload.get("itens") or []
    peso_liquido = str(payload.get("peso_liquido") or "").strip()
    peso_bruto = str(payload.get("peso_bruto") or "").strip()
    qtde_volumes = str(payload.get("qtde_volumes") or "").strip()
    especie_volumes = str(payload.get("especie_volumes") or "").strip()
    operacao_tipo = str(payload.get("operacao_tipo") or "nacional").strip().lower()

    if operacao_tipo not in ("nacional", "internacional"):
        return jsonify({"error": "Selecione se a operacao e nacional ou internacional."}), 400

    if not (peso_liquido and peso_bruto and qtde_volumes and especie_volumes):
        return jsonify({
            "error": "Preencha peso liquido, peso bruto, qtde de volumes e especie dos volumes."
        }), 400

    def _parse_float_pos(valor):
        try:
            num = float(str(valor).strip().replace(",", "."))
        except (TypeError, ValueError):
            return None
        return num if num > 0 else None

    # Mapa item_id -> quantidade conferida
    contagens = {}
    for entry in itens_payload:
        try:
            item_id = int(entry.get("id"))
        except (TypeError, ValueError):
            continue
        contagens[item_id] = svc._parse_int(entry.get("qtde_conferida"), None)

    itens = list(ordem.itens)
    faltando = [it for it in itens if contagens.get(it.id) is None]
    if faltando:
        nomes = [
            (it.cod_interno or it.item or f"item {it.id}")
            for it in faltando
        ]
        detalhe = ", ".join(str(n) for n in nomes[:5])
        if len(nomes) > 5:
            detalhe += f" (+{len(nomes) - 5})"
        return jsonify({
            "error": f"Informe a quantidade conferida de todos os itens. Pendentes: {detalhe}.",
            "itens_faltando": [it.id for it in faltando],
        }), 400

    # Operacao internacional: o conferente adiciona manualmente a lista de
    # volumes do embarque. Cada volume exige especie, quantidade e as medidas
    # (altura, comprimento, largura em cm) + peso (kg).
    volumes_limpos = []
    if operacao_tipo == "internacional":
        volumes_payload = payload.get("volumes") or []
        if not isinstance(volumes_payload, list) or not volumes_payload:
            return jsonify({
                "error": "Operacao internacional: adicione ao menos um volume do embarque."
            }), 400
        for idx, vol in enumerate(volumes_payload):
            if not isinstance(vol, dict):
                continue
            especie = str(vol.get("especie") or "").strip()
            quantidade = svc._parse_int(vol.get("quantidade"), None)
            altura = _parse_float_pos(vol.get("altura_cm"))
            comprimento = _parse_float_pos(vol.get("comprimento_cm"))
            largura = _parse_float_pos(vol.get("largura_cm"))
            peso = _parse_float_pos(vol.get("peso_kg"))
            if not (especie and quantidade and quantidade > 0 and altura
                    and comprimento and largura and peso):
                return jsonify({
                    "error": (
                        "Operacao internacional: preencha especie, quantidade, "
                        "altura, comprimento, largura (cm) e peso (kg) de todos os volumes."
                    ),
                    "volume_incompleto": idx + 1,
                }), 400
            volumes_limpos.append({
                "especie": especie[:120],
                "quantidade": quantidade,
                "altura_cm": altura,
                "comprimento_cm": comprimento,
                "largura_cm": largura,
                "peso_kg": peso,
            })

    # Snapshot ANTES das alteracoes (para a trilha de auditoria).
    era_conferido = ordem.conferido_at is not None
    status_anterior = ordem.status
    header_antes = {
        "operacao_tipo": ordem.operacao_tipo,
        "peso_liquido": ordem.peso_liquido,
        "peso_bruto": ordem.peso_bruto,
        "qtde_volumes": ordem.qtde_volumes,
        "especie_volumes": ordem.especie_volumes,
    }
    qtd_antes = {it.id: it.qtde_conferida for it in itens}

    ordem_divergente = False
    resultado_itens = []
    diff_itens = []
    tentativa_itens = []
    for it in itens:
        qtd = contagens.get(it.id)
        de = qtd_antes.get(it.id)
        if de != qtd:
            diff_itens.append({
                "id": it.id,
                "cod_interno": it.cod_interno,
                "item": it.item,
                "n_os": it.n_os,
                "de": de,
                "para": qtd,
            })
        it.qtde_conferida = qtd
        it.divergente = (qtd != it.qtde_a_faturar)
        if it.divergente:
            ordem_divergente = True
        tentativa_itens.append({
            "id": it.id,
            "cod_interno": it.cod_interno,
            "item": it.item,
            "n_os": it.n_os,
            "de": de,
            "para": qtd,
            "divergente": it.divergente,
        })
        resultado_itens.append({
            "id": it.id,
            "cod_interno": it.cod_interno,
            "item": it.item,
            "n_os": it.n_os,
            "qtde_conferida": qtd,
            "divergente": it.divergente,
        })

    # Bloqueio: nao permite salvar/finalizar a conferencia enquanto houver
    # divergencia entre o conferido e o previsto. Desfaz as alteracoes em
    # memoria (rollback) e devolve os itens divergentes para o front destacar.
    if ordem_divergente:
        db.session.rollback()
        # A tentativa nao grava contagem nenhuma, mas fica na trilha: numa
        # conferencia cega, redigitar ate' a quantidade passar precisa deixar
        # rastro do que foi informado em cada tentativa.
        log_svc.registrar_evento(
            origem="fat",
            ordem=ordem,
            cod_ordem=ordem.cod_ordem_fat,
            acao="tentativa_bloqueada",
            usuario=session.get("username") or "desconhecido",
            status_anterior=status_anterior,
            diff_itens=tentativa_itens,
            divergente=True,
        )
        db.session.commit()
        return jsonify({
            "sucesso": False,
            "bloqueado": True,
            "divergente": True,
            "mensagem": (
                "Conferencia bloqueada: ha divergencia entre a quantidade "
                "conferida e a prevista. Reveja os itens destacados antes de "
                "finalizar."
            ),
            "itens": resultado_itens,
        }), 200

    agora = agora_br()
    ordem.divergente = ordem_divergente
    ordem.operacao_tipo = operacao_tipo
    ordem.peso_liquido = peso_liquido

    # Volumes do embarque: regrava a lista (internacional) ou limpa (nacional).
    ExpedicaoOrdemFatVolume.query.filter_by(ordem_id=ordem.id).delete()
    if operacao_tipo == "internacional":
        for idx, vol in enumerate(volumes_limpos):
            db.session.add(ExpedicaoOrdemFatVolume(
                ordem_id=ordem.id,
                linha=idx,
                especie=vol["especie"],
                quantidade=vol["quantidade"],
                altura_cm=vol["altura_cm"],
                comprimento_cm=vol["comprimento_cm"],
                largura_cm=vol["largura_cm"],
                peso_kg=vol["peso_kg"],
            ))
    ordem.peso_bruto = peso_bruto
    ordem.qtde_volumes = qtde_volumes
    ordem.especie_volumes = especie_volumes
    ordem.conferente = session.get("username") or "desconhecido"
    ordem.conferido_at = agora
    # Se a ordem ja estava faturada SEM conferencia (NF emitida na origem), a
    # conferencia agora realizada libera a expedicao: volta ao fluxo normal como
    # "Faturado". Se ja estava "Faturado" (edicao de uma conferencia feita apos
    # o faturamento), mantem o status. Caso contrario, segue para
    # "Conferido/Ag. Fat".
    if ordem.status == svc.STATUS_FATURADO_SEM_CONF:
        ordem.status = svc.STATUS_FATURADO
        if not ordem.faturado_at:
            ordem.faturado_at = agora
        # Registro permanente para consultas futuras: conferencia feita APOS o
        # faturamento (NF ja emitida no momento da conferencia).
        ordem.conferido_pos_faturamento = True
    elif ordem.status == svc.STATUS_FATURADO:
        # Edicao de uma conferencia pos-faturamento: preserva o status Faturado
        # e o registro de conferencia tardia.
        ordem.conferido_pos_faturamento = True
    else:
        ordem.status = svc.STATUS_CONFERIDO
    ordem.updated_at = agora

    # Trilha de auditoria: registra a conferencia ou a edicao posterior com o
    # detalhamento do que mudou (cabecalho + itens).
    diff_cabecalho = log_svc.montar_diff_cabecalho(header_antes, {
        "operacao_tipo": operacao_tipo,
        "peso_liquido": peso_liquido,
        "peso_bruto": peso_bruto,
        "qtde_volumes": qtde_volumes,
        "especie_volumes": especie_volumes,
    })
    log_svc.registrar_log(
        origem="fat",
        ordem_id=ordem.id,
        cod_ordem=ordem.cod_ordem_fat,
        acao="edicao" if era_conferido else "conferencia",
        usuario=ordem.conferente,
        status_anterior=status_anterior,
        status_novo=ordem.status,
        divergente=ordem_divergente,
        pos_faturamento=bool(ordem.conferido_pos_faturamento),
        diff_cabecalho=diff_cabecalho,
        diff_itens=diff_itens,
    )

    db.session.commit()

    # Devolve peso/volumes + liberacao pro faturamento pra API do emitente
    # (assincrono, best-effort - nunca bloqueia o salvamento local). Envia em
    # toda conferencia salva (primeira vez ou edicao), pra manter o dado deles
    # atualizado com o que foi de fato conferido.
    try:
        from ..services import erp_ordem_fat_client as erp_fat_svc

        erp_fat_svc.atualizar_ordem_faturamento(
            ordem.cod_ordem_fat,
            especie_volumes=ordem.especie_volumes,
            qtde_volumes=ordem.qtde_volumes,
            peso_liquido=ordem.peso_liquido,
            peso_bruto=ordem.peso_bruto,
            liberado_para_faturamento=1,
        )
    except Exception:
        current_app.logger.exception(
            "Falha ao acionar atualizacao de ordem-faturamento no emitente (%s)", cod_ordem_fat
        )

    # Aviso no Teams apenas na primeira conferencia concluida. Edicoes
    # posteriores (inclusive correcao administrativa em Faturado) nao reenviam.
    # NF manual ja chega faturada: nao ha o que avisar ao Faturamento.
    if not era_conferido and not svc.eh_nf_manual(ordem):
        try:
            from ..services.teams_service import notificar_expedicao_conferida

            notificar_expedicao_conferida(
                ordem.cliente or "Cliente não informado",
                f"Orçamento {ordem.orcamento or '—'}",
                conferente=ordem.conferente,
                volumes=ordem.qtde_volumes,
                peso_liquido=ordem.peso_liquido,
                peso_bruto=ordem.peso_bruto,
                especie_volumes=ordem.especie_volumes,
            )
        except Exception:
            current_app.logger.exception("Falha ao notificar Teams (conf-cega FAT %s)", cod_ordem_fat)

    return jsonify({
        "sucesso": True,
        "divergente": ordem_divergente,
        "ordem": _ordem_resumo(ordem, len(itens)),
        "itens": resultado_itens,
        "historico": log_svc.listar_logs("fat", ordem.id),
    })


@expedicao_fat_bp.route(
    "/api/expedicao/conf-cega/ordens/<int:cod_ordem_fat>/salvar-parcial", methods=["POST"]
)
@roles_required(*ROLES)
def salvar_parcial_conf_cega(cod_ordem_fat):
    """Salva o PROGRESSO da conferencia (contagem de itens ja feita + peso/
    volumes ja preenchidos) sem exigir todos os itens nem checar
    divergencia - serve pro conferente que precisa parar no meio (ex.:
    item parcial, precisa ir procurar o que falta) sem perder o que ja
    digitou. NAO muda o status da ordem, NAO calcula/revela divergencia
    (mantem a conferencia cega) e NAO dispara notificacao nenhuma - e' so'
    um checkpoint. Itens nao enviados ou com valor vazio ficam como
    estavam (nunca apaga um valor ja salvo com null)."""
    ordem = ExpedicaoOrdemFat.query.filter_by(cod_ordem_fat=cod_ordem_fat).first()
    if not ordem:
        return jsonify({"error": "Ordem de faturamento nao encontrada."}), 404
    if not _ordem_editavel(ordem):
        return jsonify({"error": f"Ordem '{ordem.status}' nao pode ser editada."}), 400

    payload = request.get_json(silent=True) or {}
    itens_payload = payload.get("itens") or []
    itens_por_id = {it.id: it for it in ordem.itens}

    # Snapshot ANTES das alteracoes (para a trilha de auditoria).
    header_antes = {
        "peso_liquido": ordem.peso_liquido,
        "peso_bruto": ordem.peso_bruto,
        "qtde_volumes": ordem.qtde_volumes,
        "especie_volumes": ordem.especie_volumes,
    }
    diff_itens = []

    salvos = 0
    for entry in itens_payload:
        try:
            item_id = int(entry.get("id"))
        except (TypeError, ValueError):
            continue
        item = itens_por_id.get(item_id)
        if not item:
            continue
        qtd = svc._parse_int(entry.get("qtde_conferida"), None)
        if qtd is None:
            continue
        if item.qtde_conferida != qtd:
            diff_itens.append({
                "id": item.id,
                "cod_interno": item.cod_interno,
                "item": item.item,
                "n_os": item.n_os,
                "de": item.qtde_conferida,
                "para": qtd,
            })
        item.qtde_conferida = qtd
        salvos += 1

    # Cabecalho (peso/volumes): so' grava o que ja foi preenchido, sem
    # exigir tudo - igual aos itens, um checkpoint parcial.
    peso_liquido = str(payload.get("peso_liquido") or "").strip()
    peso_bruto = str(payload.get("peso_bruto") or "").strip()
    qtde_volumes = str(payload.get("qtde_volumes") or "").strip()
    especie_volumes = str(payload.get("especie_volumes") or "").strip()
    if peso_liquido:
        ordem.peso_liquido = peso_liquido
    if peso_bruto:
        ordem.peso_bruto = peso_bruto
    if qtde_volumes:
        ordem.qtde_volumes = qtde_volumes
    if especie_volumes:
        ordem.especie_volumes = especie_volumes

    ordem.updated_at = agora_br()
    # O checkpoint grava contagem de verdade: sem este log, os itens salvos
    # aqui chegavam ao fim da conferencia sem rastro de quem contou e quando.
    log_svc.registrar_evento(
        origem="fat",
        ordem=ordem,
        cod_ordem=ordem.cod_ordem_fat,
        acao="salvar_parcial",
        usuario=session.get("username") or "desconhecido",
        status_anterior=ordem.status,
        diff_cabecalho=log_svc.montar_diff_cabecalho(header_antes, {
            "peso_liquido": ordem.peso_liquido,
            "peso_bruto": ordem.peso_bruto,
            "qtde_volumes": ordem.qtde_volumes,
            "especie_volumes": ordem.especie_volumes,
        }),
        diff_itens=diff_itens,
    )
    db.session.commit()

    return jsonify({
        "sucesso": True,
        "mensagem": f"Progresso salvo — {salvos} item(ns) com quantidade contada até agora.",
    })


@expedicao_fat_bp.route(
    "/api/expedicao/conf-cega/ordens/<int:cod_ordem_fat>/finalizar-sem-conferencia",
    methods=["POST"],
)
@permission_required("MANAGE_EXPEDICAO_FINALIZAR_SEM_CONFERENCIA")
def finalizar_sem_conferencia_fat(cod_ordem_fat):
    """Encerra a ordem SEM conferencia fisica (acao exclusiva de Admin).

    A ordem sai da fila de pendentes e NAO segue para o Registro de expedicao.
    """
    ordem = ExpedicaoOrdemFat.query.filter_by(cod_ordem_fat=cod_ordem_fat).first()
    if not ordem:
        return jsonify({"error": "Ordem de faturamento nao encontrada."}), 404
    if ordem.status in (svc.STATUS_EXPEDIDO, svc.STATUS_FINALIZADO_SEM_CONF):
        return jsonify({"error": f"Ordem '{ordem.status}' nao pode ser finalizada."}), 400

    payload = request.get_json(silent=True) or {}
    motivo = str(payload.get("motivo") or "").strip()

    agora = agora_br()
    usuario = session.get("username") or "desconhecido"
    status_anterior = ordem.status
    ordem.status = svc.STATUS_FINALIZADO_SEM_CONF
    ordem.conferente = usuario
    ordem.updated_at = agora

    diff_cab = [{"campo": "motivo", "label": "Motivo", "de": "", "para": motivo}] if motivo else []
    log_svc.registrar_log(
        origem="fat",
        ordem_id=ordem.id,
        cod_ordem=ordem.cod_ordem_fat,
        acao="finalizacao_sem_conferencia",
        usuario=usuario,
        status_anterior=status_anterior,
        status_novo=ordem.status,
        divergente=False,
        pos_faturamento=bool(ordem.conferido_pos_faturamento),
        diff_cabecalho=diff_cab,
        diff_itens=[],
    )
    db.session.commit()

    return jsonify({
        "sucesso": True,
        "status": ordem.status,
        "status_slug": svc.status_slug(ordem.status),
    })


@expedicao_fat_bp.route(
    "/api/expedicao/conf-cega/ordens/<int:cod_ordem_fat>/seguir-sem-contagem",
    methods=["POST"],
)
@permission_required("MANAGE_EXPEDICAO_SEGUIR_SEM_CONTAGEM")
def seguir_sem_contagem_fat(cod_ordem_fat):
    """Admin: pula a contagem e envia a ordem direto para 'Aguardando faturamento'.

    Diferente de 'finalizar sem conferencia' (que encerra a ordem), esta acao
    apenas dispensa a contagem fisica e mantem a ordem no fluxo normal, seguindo
    para 'Conferido/Ag. Fat' (ou 'Faturado', quando a NF ja foi emitida).
    """
    ordem = ExpedicaoOrdemFat.query.filter_by(cod_ordem_fat=cod_ordem_fat).first()
    if not ordem:
        return jsonify({"error": "Ordem de faturamento nao encontrada."}), 404
    if ordem.status not in (svc.STATUS_PENDENTE, svc.STATUS_FATURADO_SEM_CONF):
        return jsonify({
            "error": f"Ordem '{ordem.status}' nao pode seguir para faturamento sem contagem."
        }), 400

    payload = request.get_json(silent=True) or {}
    motivo = str(payload.get("motivo") or "").strip()

    agora = agora_br()
    usuario = session.get("username") or "desconhecido"
    status_anterior = ordem.status
    ordem.conferente = usuario
    ordem.conferido_at = agora
    if ordem.status == svc.STATUS_FATURADO_SEM_CONF:
        ordem.status = svc.STATUS_FATURADO
        if not ordem.faturado_at:
            ordem.faturado_at = agora
        ordem.conferido_pos_faturamento = True
    else:
        ordem.status = svc.STATUS_CONFERIDO
    ordem.updated_at = agora

    diff_cab = [{
        "campo": "acao",
        "label": "Ação",
        "de": "",
        "para": "Seguiu para faturamento sem contagem (Admin)",
    }]
    if motivo:
        diff_cab.append({"campo": "motivo", "label": "Motivo", "de": "", "para": motivo})
    log_svc.registrar_log(
        origem="fat",
        ordem_id=ordem.id,
        cod_ordem=ordem.cod_ordem_fat,
        acao="seguir_sem_contagem",
        usuario=usuario,
        status_anterior=status_anterior,
        status_novo=ordem.status,
        divergente=False,
        pos_faturamento=bool(ordem.conferido_pos_faturamento),
        diff_cabecalho=diff_cab,
        diff_itens=[],
    )
    db.session.commit()

    # Aviso no Teams: mesmo sem contagem fisica, a ordem segue para faturamento.
    # NF manual ja chega faturada: nao ha o que avisar ao Faturamento.
    if not svc.eh_nf_manual(ordem):
        try:
            from ..services.teams_service import notificar_expedicao_conferida

            observacao = "Sem contagem física (Admin)" + (f" — {motivo}" if motivo else "")
            notificar_expedicao_conferida(
                ordem.cliente or "Cliente não informado",
                f"Orçamento {ordem.orcamento or '—'}",
                conferente=ordem.conferente,
                observacao=observacao,
                titulo="⏭️ Expedição seguiu sem contagem",
            )
        except Exception:
            current_app.logger.exception("Falha ao notificar Teams (seguir sem contagem FAT %s)", cod_ordem_fat)

    return jsonify({
        "sucesso": True,
        "status": ordem.status,
        "status_slug": svc.status_slug(ordem.status),
    })


@expedicao_fat_bp.route(
    "/api/expedicao/conf-cega/ordens/<int:cod_ordem_fat>/expedir-sem-conferencia",
    methods=["POST"],
)
@permission_required(PERMISSION)
def expedir_sem_conferencia_fat(cod_ordem_fat):
    """Cria o romaneio de uma ordem que ja saiu faturada SEM conferencia cega.

    Caminho de excecao: como nao houve conferencia, tambem nao existe foto da
    mercadoria nem do cliente — e e justamente a foto do cliente que bloqueia
    a NF de entrar num romaneio pelo caminho normal. Em troca, exigimos a
    justificativa de quem liberou, que acompanha a NF ate o romaneio e ate o
    Registro de expedicao (que nasce Finalizado, sem canhoto a esperar).
    """
    ordem = ExpedicaoOrdemFat.query.filter_by(cod_ordem_fat=cod_ordem_fat).first()
    if not ordem:
        return jsonify({"error": "Ordem de faturamento nao encontrada."}), 404
    if ordem.status != svc.STATUS_FATURADO_SEM_CONF:
        return jsonify({
            "error": f"Ordem '{ordem.status}' nao esta faturada sem conferencia.",
        }), 400

    numero_nf = str(ordem.numero_nf or "").strip()
    if not numero_nf:
        return jsonify({"error": "A ordem ainda nao tem NF emitida."}), 400

    payload = request.get_json(silent=True) or {}
    motivo = str(payload.get("motivo") or "").strip()
    if not motivo:
        return jsonify({
            "error": "Explique por que a ordem foi faturada/expedida sem conferência.",
        }), 400
    motivo = motivo[:500]

    # Import local: expedicao_romaneio_routes importa deste modulo em outros
    # pontos, entao o import no topo fecharia um ciclo.
    from .expedicao_romaneio_routes import incluir_nf_no_romaneio, proximo_numero_romaneio

    agora = agora_br()
    usuario = session.get("username") or "desconhecido"
    status_anterior = ordem.status

    # A ordem volta ao fluxo normal ja marcada. E o flag que, na inclusao da
    # NF, dispensa a foto do cliente e carimba o romaneio.
    ordem.expedido_sem_conferencia = True
    ordem.expedido_sem_conferencia_motivo = motivo
    ordem.status = svc.STATUS_FATURADO
    if not ordem.faturado_at:
        ordem.faturado_at = agora
    ordem.updated_at = agora

    romaneio = ExpedicaoRomaneio(
        numero_romaneio=proximo_numero_romaneio(),
        data_romaneio=agora.date(),
        status="Rascunho",
        tipo_frete="FOB",
        orcamento=ordem.orcamento or "",
        cliente=ordem.cliente or "",
        observacao_1=f"Expedido sem conferência: {motivo}"[:500],
        criado_por=usuario,
    )
    try:
        db.session.add(romaneio)
        db.session.flush()
        # commit=False: ordem, romaneio e NF entram na mesma transacao — se a
        # inclusao falhar, a ordem nao fica marcada sem romaneio nenhum.
        _, erro = incluir_nf_no_romaneio(romaneio, numero_nf, usuario, commit=False)
        if erro:
            db.session.rollback()
            return jsonify({"error": erro}), 400

        log_svc.registrar_log(
            origem="fat",
            ordem_id=ordem.id,
            cod_ordem=ordem.cod_ordem_fat,
            acao="expedicao_sem_conferencia",
            usuario=usuario,
            status_anterior=status_anterior,
            status_novo=ordem.status,
            divergente=False,
            pos_faturamento=bool(ordem.conferido_pos_faturamento),
            diff_cabecalho=[
                {"campo": "acao", "label": "Ação", "de": "",
                 "para": f"Romaneio {romaneio.numero_romaneio} criado sem conferência"},
                {"campo": "motivo", "label": "Motivo", "de": "", "para": motivo},
            ],
            diff_itens=[],
        )
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({
            "error": "Conflito ao montar romaneio. Atualize a tela e tente novamente.",
        }), 409

    return jsonify({
        "sucesso": True,
        "romaneio_id": romaneio.id,
        "numero_romaneio": romaneio.numero_romaneio,
        "numero_nf": numero_nf,
        "status": ordem.status,
        "status_slug": svc.status_slug(ordem.status),
    })


@expedicao_fat_bp.route(
    "/api/expedicao/conf-cega/ordens/<int:cod_ordem_fat>/estornar-conferencia",
    methods=["POST"],
)
@permission_required("MANAGE_EXPEDICAO_ESTORNAR_CONFERENCIA")
def estornar_conferencia_fat(cod_ordem_fat):
    """Estorna a conferencia de uma ordem (acao exclusiva de Admin).

    - Conferido/Ag. Fat  -> volta para Pendente de conferencia.
    - Faturado (conferido)-> volta para "Faturado sem conferência" (mantem NF).
    - Finalizada sem conferência -> volta para Pendente de conferencia.
    Limpa a contagem e os dados de conferencia para permitir refazer.
    """
    ordem = ExpedicaoOrdemFat.query.filter_by(cod_ordem_fat=cod_ordem_fat).first()
    if not ordem:
        return jsonify({"error": "Ordem de faturamento nao encontrada."}), 404

    slug = svc.status_slug(ordem.status)
    if slug not in ("conferido", "faturado", "finalizado_sem_conf"):
        # Regra de workflow: so se pode estornar a ULTIMA etapa concluida, na
        # ordem inversa. Se ha uma etapa posterior ativa (Romaneio/Expedido),
        # orienta o usuario a estornar primeiro a etapa mais recente.
        if slug == "romaneio":
            return jsonify({
                "error": "Nao e possivel estornar a Nota Fiscal, pois existe uma etapa posterior ativa (Romaneio). "
                         "Realize primeiro o estorno do Romaneio (remova a NF do romaneio ou delete o romaneio)."
            }), 400
        if slug == "expedido":
            return jsonify({
                "error": "Nao e possivel estornar a Nota Fiscal, pois existe uma etapa posterior ativa (Expedicao). "
                         "Realize primeiro o estorno da Expedicao e depois do Romaneio."
            }), 400
        return jsonify({"error": "Nao ha conferencia para estornar nesta ordem."}), 400

    payload = request.get_json(silent=True) or {}
    motivo = str(payload.get("motivo") or "").strip()

    agora = agora_br()
    usuario = session.get("username") or "desconhecido"
    status_anterior = ordem.status

    if slug == "faturado":
        # Em Faturado, o estorno vira "modo correcao": habilita edicao de
        # peso/volumes sem desmontar a conferencia e sem retroceder etapa.
        ordem.status = svc.STATUS_FATURADO
        ordem.divergente = False
        ordem.conferido_pos_faturamento = True
        if not ordem.conferido_at:
            ordem.conferido_at = agora
        for it in ordem.itens:
            if it.qtde_conferida is None:
                it.qtde_conferida = it.qtde_a_faturar
            it.divergente = False
    else:
        ordem.status = svc.STATUS_PENDENTE
        ordem.conferente = None
        ordem.conferido_at = None
        ordem.divergente = False
        ordem.conferido_pos_faturamento = False
        ordem.peso_liquido = None
        ordem.peso_bruto = None
        ordem.qtde_volumes = None
        ordem.especie_volumes = None
        ordem.marca_volumes = None
        for it in ordem.itens:
            it.qtde_conferida = None
            it.divergente = False
    ordem.updated_at = agora

    diff_cab = [{"campo": "motivo", "label": "Motivo", "de": "", "para": motivo}] if motivo else []
    log_svc.registrar_log(
        origem="fat",
        ordem_id=ordem.id,
        cod_ordem=ordem.cod_ordem_fat,
        acao="estorno_para_correcao_faturado" if slug == "faturado" else "estorno_conferencia",
        usuario=usuario,
        status_anterior=status_anterior,
        status_novo=ordem.status,
        divergente=False,
        pos_faturamento=bool(ordem.conferido_pos_faturamento),
        diff_cabecalho=diff_cab,
        diff_itens=[],
    )
    db.session.commit()

    return jsonify({
        "sucesso": True,
        "status": ordem.status,
        "status_slug": svc.status_slug(ordem.status),
        "modo_correcao": bool(slug == "faturado"),
    })


@expedicao_fat_bp.route("/api/expedicao/conf-cega/ordens/<int:cod_ordem_fat>/corrigir-nf", methods=["POST"])
@permission_required("MANAGE_EXPEDICAO_NF_MANUAL")
def corrigir_nf_ordem_fat(cod_ordem_fat):
    """Corrige o numero da NF de uma ordem ja Faturada (ex.: NF cancelada e
    reemitida com numero novo) SEM desfazer a conferencia/pesos ja
    registrados — diferente de 'estornar', que reabre a conferencia inteira.

    A sincronizacao automatica so grava numero_nf na transicao para
    Faturado (expedicao_fat_service.py); uma vez Faturado, ela nunca mais
    sobrescreve o campo — a correcao manual feita aqui e definitiva."""
    ordem = ExpedicaoOrdemFat.query.filter_by(cod_ordem_fat=cod_ordem_fat).first()
    if not ordem:
        return jsonify({"error": "Ordem de faturamento nao encontrada."}), 404

    if ordem.status != svc.STATUS_FATURADO:
        return jsonify({"error": "Só é possível corrigir a NF de ordens no status Faturado."}), 400

    payload = request.get_json(silent=True) or {}
    numero_novo = str(payload.get("numero_nf_novo") or "").strip()
    if not numero_novo:
        return jsonify({"error": "Informe o número da nova NF."}), 400

    from ..services.erp_nfe_emitidas_service import buscar_nfe_emitida_erp

    try:
        nota = buscar_nfe_emitida_erp(numero_nf=numero_novo)
    except Exception as exc:
        current_app.logger.exception("Falha ao consultar NF %s no ERP para corrigir-nf", numero_novo)
        return jsonify({"error": f"Falha ao consultar a NF no ERP: {exc}"}), 502

    if not nota or not nota.get("autorizada"):
        return jsonify({
            "error": f"NF {numero_novo} não encontrada ou não autorizada no ERP. Confira o número antes de corrigir."
        }), 400

    numero_anterior = ordem.numero_nf
    agora = agora_br()
    usuario = session.get("username") or "desconhecido"

    ordem.numero_nf = str(nota.get("numero") or numero_novo).strip()
    ordem.updated_at = agora

    log_svc.registrar_log(
        origem="fat",
        ordem_id=ordem.id,
        cod_ordem=ordem.cod_ordem_fat,
        acao="corrigir_nf",
        usuario=usuario,
        status_anterior=ordem.status,
        status_novo=ordem.status,
        divergente=False,
        pos_faturamento=False,
        diff_cabecalho=[{"campo": "numero_nf", "label": "Número da NF", "de": numero_anterior or "", "para": ordem.numero_nf}],
        diff_itens=[],
    )
    db.session.commit()

    return jsonify({"sucesso": True, "numero_nf": ordem.numero_nf})


@expedicao_fat_bp.route("/api/expedicao/conf-cega/ordens/<int:cod_ordem_fat>/alterar-volumes", methods=["POST"])
@roles_required(*ROLES)
def alterar_volumes_ordem_fat(cod_ordem_fat):
    """Muda SO' a quantidade de volumes da ordem (ex.: volume refeito ou
    dividido depois da conferencia), sem reabrir a conferencia nem mexer em
    pesos/itens. Se a NF ja esta num romaneio em Rascunho, a linha dela e os
    totais do romaneio acompanham - senao os dois ficariam divergentes."""
    from ..models import ExpedicaoRomaneio, ExpedicaoRomaneioNF
    from .expedicao_romaneio_routes import _recalcular_totais_romaneio

    ordem = ExpedicaoOrdemFat.query.filter_by(cod_ordem_fat=cod_ordem_fat, excluido=False).first()
    if not ordem:
        return jsonify({"error": "Ordem de faturamento nao encontrada."}), 404
    if ordem.status in (svc.STATUS_EXPEDIDO, svc.STATUS_FINALIZADO_SEM_CONF):
        return jsonify({"error": f"Ordem '{ordem.status}' não pode mais ter os volumes alterados."}), 400

    payload = request.get_json(silent=True) or {}
    try:
        novo = int(str(payload.get("qtde_volumes") or "").strip())
    except (TypeError, ValueError):
        novo = 0
    if not (1 <= novo <= 9999):
        return jsonify({"error": "Informe a quantidade de volumes (número inteiro, a partir de 1)."}), 400

    # Internacional: a quantidade sai da lista de volumes do embarque.
    if ExpedicaoOrdemFatVolume.query.filter_by(ordem_id=ordem.id).count():
        return jsonify({
            "error": "Operação internacional: os volumes são detalhados na conferência - altere por lá."
        }), 400

    linhas_romaneio = []
    if ordem.numero_nf:
        linhas_romaneio = (
            db.session.query(ExpedicaoRomaneioNF, ExpedicaoRomaneio)
            .join(ExpedicaoRomaneio, ExpedicaoRomaneioNF.romaneio_id == ExpedicaoRomaneio.id)
            .filter(ExpedicaoRomaneioNF.numero_nf == ordem.numero_nf)
            .all()
        )
    travado = next((rom for _, rom in linhas_romaneio if rom.status != "Rascunho"), None)
    if travado is not None:
        return jsonify({
            "error": f"A NF já está no romaneio {travado.numero_romaneio} ({travado.status}) - "
                     "volte o romaneio para Rascunho antes de alterar os volumes."
        }), 400

    anterior = ordem.qtde_volumes
    agora = agora_br()
    usuario = session.get("username") or "desconhecido"
    ordem.qtde_volumes = str(novo)
    ordem.updated_at = agora
    for linha, romaneio in linhas_romaneio:
        linha.qtde_volumes = novo
        _recalcular_totais_romaneio(romaneio)
        romaneio.atualizado_em = agora

    log_svc.registrar_log(
        origem="fat",
        ordem_id=ordem.id,
        cod_ordem=ordem.cod_ordem_fat,
        acao="alterar_volumes",
        usuario=usuario,
        status_anterior=ordem.status,
        status_novo=ordem.status,
        divergente=bool(ordem.divergente),
        pos_faturamento=bool(ordem.conferido_pos_faturamento),
        diff_cabecalho=[{"campo": "qtde_volumes", "label": "Qtde. de volumes", "de": anterior or "", "para": str(novo)}],
        diff_itens=[],
    )
    db.session.commit()

    # O ERP guarda a quantidade que a conferencia mandou: avisa a mudanca
    # (assincrono, best-effort, igual a conferencia). NF incluida manualmente
    # nao tem ordem de faturamento no ERP.
    if not svc.eh_nf_manual(ordem):
        try:
            from ..services import erp_ordem_fat_client as erp_fat_svc

            erp_fat_svc.atualizar_ordem_faturamento(ordem.cod_ordem_fat, qtde_volumes=ordem.qtde_volumes)
        except Exception:
            current_app.logger.exception(
                "Falha ao acionar atualizacao de volumes no emitente (%s)", cod_ordem_fat
            )

    return jsonify({
        "sucesso": True,
        "qtde_volumes": ordem.qtde_volumes,
        "romaneios_atualizados": [rom.numero_romaneio for _, rom in linhas_romaneio],
    })


@expedicao_fat_bp.route("/api/expedicao/conf-cega/ordens/<int:cod_ordem_fat>/informar-nf", methods=["POST"])
@permission_required("MANAGE_EXPEDICAO_NF_MANUAL")
def informar_nf_ordem_fat(cod_ordem_fat):
    """Informa manualmente o numero da NF de uma ordem ja Conferida, faturando-a
    (acao exclusiva de Admin).

    A sincronizacao automatica so grava numero_nf e avanca para Faturado
    quando a API externa de faturamento reporta a NF (expedicao_fat_service.py).
    Se a solicitacao de faturamento for excluida na origem antes da NF ser
    emitida, a ordem fica presa em 'Conferido/Ag. Fat' para sempre — esta acao
    destrava manualmente, buscando a NF diretamente no ERP para confirmar que
    ela realmente existe e esta autorizada antes de faturar a ordem."""
    ordem = ExpedicaoOrdemFat.query.filter_by(cod_ordem_fat=cod_ordem_fat).first()
    if not ordem:
        return jsonify({"error": "Ordem de faturamento nao encontrada."}), 404

    if ordem.status != svc.STATUS_CONFERIDO:
        return jsonify({"error": "Só é possível informar a NF manualmente de ordens no status Conferido/Ag. Fat."}), 400

    payload = request.get_json(silent=True) or {}
    numero_nf = str(payload.get("numero_nf") or "").strip()
    if not numero_nf:
        return jsonify({"error": "Informe o número da NF."}), 400

    from ..services.erp_nfe_emitidas_service import buscar_nfe_emitida_erp

    try:
        nota = buscar_nfe_emitida_erp(numero_nf=numero_nf)
    except Exception as exc:
        current_app.logger.exception("Falha ao consultar NF %s no ERP para informar-nf", numero_nf)
        return jsonify({"error": f"Falha ao consultar a NF no ERP: {exc}"}), 502

    if not nota or not nota.get("autorizada"):
        return jsonify({
            "error": f"NF {numero_nf} não encontrada ou não autorizada no ERP. Confira o número antes de informar."
        }), 400

    agora = agora_br()
    usuario = session.get("username") or "desconhecido"
    status_anterior = ordem.status

    ordem.numero_nf = str(nota.get("numero") or numero_nf).strip()
    ordem.status = svc.STATUS_FATURADO
    ordem.faturado_at = agora
    ordem.updated_at = agora

    log_svc.registrar_log(
        origem="fat",
        ordem_id=ordem.id,
        cod_ordem=ordem.cod_ordem_fat,
        acao="informar_nf_manual",
        usuario=usuario,
        status_anterior=status_anterior,
        status_novo=ordem.status,
        divergente=False,
        pos_faturamento=False,
        diff_cabecalho=[{"campo": "numero_nf", "label": "Número da NF", "de": "", "para": ordem.numero_nf}],
        diff_itens=[],
    )
    db.session.commit()

    return jsonify({
        "sucesso": True,
        "numero_nf": ordem.numero_nf,
        "status": ordem.status,
        "status_slug": svc.status_slug(ordem.status),
    })


@expedicao_fat_bp.route("/api/expedicao/conf-cega/lookup", methods=["GET"])
@roles_required(*ROLES)
def lookup_ordem_conf_cega():
    """Prefill para o Registro de expedicao a partir do cod_ordem_fat."""
    cod = (request.args.get("cod") or "").strip()
    if not cod:
        return jsonify({"error": "Informe o codigo da ordem de faturamento."}), 400
    try:
        cod_int = int(cod)
    except (TypeError, ValueError):
        return jsonify({"error": "Codigo de ordem de faturamento invalido."}), 400

    ordem = ExpedicaoOrdemFat.query.filter_by(cod_ordem_fat=cod_int).first()
    if not ordem:
        return jsonify({"error": "Ordem de faturamento nao encontrada."}), 404

    os_lista = sorted({(it.n_os or "").strip() for it in ordem.itens if (it.n_os or "").strip()})
    return jsonify({
        "cod_ordem_fat": ordem.cod_ordem_fat,
        "orcamento": ordem.orcamento,
        "cliente": ordem.cliente,
        "numero_nf": ordem.numero_nf,
        "status": ordem.status,
        "status_slug": svc.status_slug(ordem.status),
        "n_os": os_lista,
        "numero_os": ", ".join(os_lista),
    })


@expedicao_fat_bp.route("/api/expedicao/dados-envio", methods=["GET"])
def dados_envio_expedicao():
    """Endpoint público de consulta para sistemas externos - SEM autenticação necessária.

    GATILHOS:
    1. Após CONFERÊNCIA: Retorna dados EXCETO data_expedicao (null)
    2. Após EXPEDIÇÃO: Retorna dados COM data_expedicao preenchida
    3. Após 10 DIAS DE EXPEDIÇÃO: Remove da API automaticamente

    Parâmetros opcionais (query string):
        status  — filtra pelo status: conferido | faturado | expedido (padrão: todos)
        desde   — data mínima de atualização no formato YYYY-MM-DD
        limite  — máximo de registros (padrão 200, máximo 1000)
        offset  — paginação - número de registros a pular (padrão 0)

    Exemplo:
        GET /api/expedicao/dados-envio?status=expedido&desde=2026-07-01&limite=50
    """
    from datetime import datetime as _datetime, date as _date, timedelta

    try:
        status_filtro = (request.args.get("status") or "").strip().lower()
        desde_str = (request.args.get("desde") or "").strip()
        limite = min(int(request.args.get("limite", 200)), 1000)
        offset = max(int(request.args.get("offset", 0)), 0)

        query = ExpedicaoOrdemFat.query

        # Filtra apenas ordens que já têm dados de conferência (descarta Pendentes)
        status_validos = {
            "conferido": svc.STATUS_CONFERIDO,
            "faturado": svc.STATUS_FATURADO,
            "expedido": svc.STATUS_EXPEDIDO,
        }
        if status_filtro and status_filtro in status_validos:
            query = query.filter(ExpedicaoOrdemFat.status == status_validos[status_filtro])
        else:
            query = query.filter(
                ExpedicaoOrdemFat.status.in_(list(status_validos.values()))
            )

        if desde_str:
            try:
                desde = _date.fromisoformat(desde_str)
                query = query.filter(ExpedicaoOrdemFat.updated_at >= desde)
            except ValueError:
                return jsonify({
                    "success": False,
                    "error": "Parâmetro 'desde' inválido. Use YYYY-MM-DD.",
                    "timestamp": _datetime.utcnow().isoformat() + "Z"
                }), 400

        ordens_brutos = (
            query
            .order_by(ExpedicaoOrdemFat.updated_at.desc())
            .all()
        )

        # FILTRO DE EXPIRAÇÃO: Remove ordens que foram expedidas há mais de 10 dias
        agora = _datetime.utcnow()
        ordens_filtradas = []
        
        for ordem in ordens_brutos:
            if ordem.status == svc.STATUS_EXPEDIDO and ordem.expedido_at:
                dias_desde_expedicao = (agora - ordem.expedido_at).days
                if dias_desde_expedicao > 10:
                    # Passou 10 dias, não incluir na API
                    continue
            
            ordens_filtradas.append(ordem)

        # Conta total de registros disponíveis (após filtro de expiração)
        total_available = len(ordens_filtradas)

        # Aplica paginação
        ordens = ordens_filtradas[offset:offset + limite]

        resultado = []
        for ordem in ordens:
            os_lista = sorted({
                (it.n_os or "").strip()
                for it in ordem.itens
                if (it.n_os or "").strip()
            })
            # Extrai últimos 4 dígitos de OS e Orçamento
            os_ultimos = ", ".join([os[-4:] if len(os) >= 4 else os for os in os_lista])
            orcamento_ultimos = ordem.orcamento[-4:] if ordem.orcamento and len(str(ordem.orcamento)) >= 4 else ordem.orcamento
            
            item = {
                "n_os": os_ultimos,
                "orcamento": orcamento_ultimos,
                "n_ordem_faturamento": f"#{ordem.cod_ordem_fat}",
                "peso_liquido": ordem.peso_liquido,
                "peso_bruto": ordem.peso_bruto,
                "qtde_volumes": ordem.qtde_volumes,
                "especie_volumes": ordem.especie_volumes,
            }
            
            # GATILHO 1: Se conferido/faturado (NÃO expedido) → data_expedicao = None
            # GATILHO 2: Se expedido → data_expedicao com a data
            if ordem.status == svc.STATUS_EXPEDIDO:
                item["data_expedicao"] = _iso(ordem.expedido_at)
            else:
                item["data_expedicao"] = None
            
            resultado.append(item)

        resposta = {
            "success": True,
            "data": resultado,
            "count": len(resultado),
            "total_available": total_available,
            "offset": offset,
            "limit": limite,
            "timestamp": _datetime.utcnow().isoformat() + "Z"
        }

        return jsonify(resposta), 200

    except Exception as e:
        from datetime import datetime as _datetime
        return jsonify({
            "success": False,
            "error": str(e),
            "timestamp": _datetime.utcnow().isoformat() + "Z"
        }), 500
