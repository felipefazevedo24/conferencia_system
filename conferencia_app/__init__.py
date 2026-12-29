from flask import Flask
from flask import g, jsonify, render_template, request, session
import os
import subprocess
import sys
import time
import warnings
from datetime import datetime, timedelta
from .tempo import agora_br


def _compute_build_info() -> str:
    # Le o commit atual do HEAD uma unica vez, no import do modulo (nao a
    # cada request) - serve pra confirmar visualmente (rodape) se um deploy
    # (ex.: PythonAnywhere) de fato reiniciou o processo apos um git pull,
    # ja que so atualizar os arquivos no disco nao troca o codigo em memoria.
    try:
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        commit = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=repo_root, stderr=subprocess.DEVNULL, timeout=3,
        ).decode().strip()
        commit_date = subprocess.check_output(
            ["git", "log", "-1", "--format=%cd", "--date=format:%d/%m %H:%M"],
            cwd=repo_root, stderr=subprocess.DEVNULL, timeout=3,
        ).decode().strip()
        return f"{commit} · {commit_date}"
    except Exception:
        return "dev"


_BUILD_INFO = _compute_build_info()

# Silencia warning cosmético do openpyxl ("Workbook contains no default style")
# emitido ao ler XLSX gerados por ferramentas que não preenchem o style default.
warnings.filterwarnings(
    "ignore",
    message="Workbook contains no default style",
    category=UserWarning,
    module="openpyxl.styles.stylesheet",
)

from .bootstrap import initialize_database
from .config import Config
from .error_handlers import register_error_handlers
from .extensions import db, migrate
from .routes.api_routes import api_bp
from .routes.agendamento_routes import agendamento_bp
from .routes.atualizacao_cadastral_routes import atualizacao_cadastral_bp
from .routes.auth_routes import auth_bp
from .routes.boleto_routes import boleto_bp
from .routes.cadastro_workflow_routes import cadastro_workflow_bp
from .routes.coleta_routes import coleta_bp
from .routes.compras_routes import compras_bp
from .routes.compras_spend_routes import compras_spend_bp
from .routes.faturamento_routes import faturamento_bp
from .routes.compras_solicitacoes_routes import compras_solicitacoes_bp
from .routes.expedicao_avulso_routes import expedicao_avulso_bp
from .routes.assistencia_tecnica_routes import assistencia_tecnica_bp
from .routes.assistencia_producao_peca_routes import assistencia_producao_peca_bp
from .routes.expedicao_fat_routes import expedicao_fat_bp
from .routes.expedicao_st_routes import expedicao_st_bp
from .routes.expedicao_romaneio_routes import expedicao_romaneio_bp
# A trilha de auditoria do Registro de expedição e do Romaneio é gravada por
# listeners que se registram no import deste service.
from .services import expedicao_trilha_service  # noqa: F401
from .routes.expedicao_assistente_routes import expedicao_assistente_bp
from .routes.facilities_routes import facilities_bp
from .routes.nfe_email_routes import nfe_email_bp
from .routes.page_routes import page_bp
from .routes.painel_tv_routes import painel_tv_bp
from .routes.planner_routes import planner_bp
from .routes.qualidade_routes import qualidade_bp
from .routes.rastreamento_routes import rastreamento_bp
from .routes.frota_routes import frota_bp
from .routes.solicitacao_nf_routes import solicitacao_nf_bp
from .routes.logistica_inventario_routes import logistica_inventario_bp
from .routes.estoque_minimo_lote_routes import estoque_minimo_lote_bp
from .routes.etiqueta_recebimento_routes import etiqueta_recebimento_bp
from .routes.inventario_geral_routes import inventario_geral_bp
from .routes.inventario_geral_local_routes import inventario_geral_local_bp
from .routes.bia_trilha_routes import bia_trilha_bp
from .routes.inventario_ciclico_routes import inventario_ciclico_bp
from .routes.logistica_cardex_routes import logistica_cardex_bp
from .routes.logistica_movimentacao_routes import logistica_movimentacao_bp
from .routes.recebimento_enderecamento_routes import recebimento_enderecamento_bp
from .routes.logistica_consumo_chapa_routes import logistica_consumo_chapa_bp
from .routes.intralog_picking_routes import intralog_picking_bp
from .routes.ferramenta_routes import ferramenta_bp
from .routes.projetos_routes import projetos_bp
from .routes.estoque_baixas_avulsas_routes import estoque_baixas_bp
from .routes.compras_homologacao_routes import compras_homologacao_bp
from .routes.compras_st_routes import compras_st_bp
from .routes.compras_divergencia_recebimento_routes import compras_divergencia_recebimento_bp
from .routes.producao_routes import producao_bp
from .routes.viagem_routes import viagem_bp, motorista_bp
from .routes.viagem_retirada_routes import retirada_bp
from .routes.comex_routes import comex_bp
from .routes.comex_custo_routes import comex_custo_bp
from .routes.comex_financeiro_routes import comex_financeiro_bp
from .routes.comex_fornecedor_routes import comex_fornecedor_bp
from .routes.divergencia_aprovacao_routes import divergencia_aprovacao_bp
from .routes.comunicado_routes import comunicado_bp
from .routes.configuracao_routes import configuracao_bp
from .routes.bia_alerta_routes import bia_alerta_bp
from .routes.funcao_routes import funcao_bp


def create_app(test_config=None) -> Flask:
    app = Flask(__name__, template_folder="../templates", static_folder="../static", instance_relative_config=True)
    app.config.from_object(Config)
    if test_config:
        app.config.update(test_config)

    # PythonAnywhere é IPv4-only; se a bridge for um Tailscale Funnel (.ts.net),
    # força IPv4 pra não tentar o IPv6 (inalcançável) do resolver interno.
    from .net_ipv4_bridge import forcar_ipv4_bridge
    forcar_ipv4_bridge()

    os.makedirs(app.instance_path, exist_ok=True)

    db.init_app(app)
    from .extensions import proteger_pool_entre_processos
    with app.app_context():
        for engine in db.engines.values():
            proteger_pool_entre_processos(engine)
    migrate.init_app(app, db)

    app.register_blueprint(auth_bp)
    app.register_blueprint(page_bp)
    app.register_blueprint(planner_bp)
    app.register_blueprint(painel_tv_bp)
    app.register_blueprint(atualizacao_cadastral_bp)
    app.register_blueprint(api_bp)
    app.register_blueprint(agendamento_bp)
    app.register_blueprint(boleto_bp)
    app.register_blueprint(cadastro_workflow_bp)
    app.register_blueprint(coleta_bp)
    app.register_blueprint(compras_bp)
    app.register_blueprint(compras_spend_bp)
    app.register_blueprint(faturamento_bp)
    app.register_blueprint(compras_solicitacoes_bp)
    app.register_blueprint(expedicao_fat_bp)
    app.register_blueprint(expedicao_st_bp)
    app.register_blueprint(expedicao_avulso_bp)
    app.register_blueprint(assistencia_tecnica_bp)
    app.register_blueprint(assistencia_producao_peca_bp)
    app.register_blueprint(expedicao_romaneio_bp)
    app.register_blueprint(expedicao_assistente_bp)
    app.register_blueprint(comex_bp)
    app.register_blueprint(comex_custo_bp)
    app.register_blueprint(comex_financeiro_bp)
    app.register_blueprint(comex_fornecedor_bp)
    app.register_blueprint(qualidade_bp)
    app.register_blueprint(facilities_bp)
    app.register_blueprint(nfe_email_bp)
    app.register_blueprint(rastreamento_bp)
    app.register_blueprint(frota_bp)
    app.register_blueprint(logistica_inventario_bp)
    app.register_blueprint(estoque_minimo_lote_bp)
    app.register_blueprint(etiqueta_recebimento_bp)
    app.register_blueprint(inventario_geral_bp)
    app.register_blueprint(inventario_geral_local_bp)
    app.register_blueprint(bia_trilha_bp)
    app.register_blueprint(inventario_ciclico_bp)
    app.register_blueprint(logistica_cardex_bp)
    app.register_blueprint(logistica_movimentacao_bp)
    app.register_blueprint(recebimento_enderecamento_bp)
    app.register_blueprint(logistica_consumo_chapa_bp)
    app.register_blueprint(intralog_picking_bp)
    app.register_blueprint(ferramenta_bp)
    app.register_blueprint(projetos_bp)
    app.register_blueprint(estoque_baixas_bp)
    app.register_blueprint(compras_homologacao_bp)
    app.register_blueprint(compras_st_bp)
    app.register_blueprint(compras_divergencia_recebimento_bp)
    app.register_blueprint(producao_bp)
    app.register_blueprint(viagem_bp)
    app.register_blueprint(retirada_bp)
    app.register_blueprint(motorista_bp)
    app.register_blueprint(solicitacao_nf_bp)
    app.register_blueprint(divergencia_aprovacao_bp)
    app.register_blueprint(comunicado_bp)
    app.register_blueprint(configuracao_bp)
    app.register_blueprint(bia_alerta_bp)
    app.register_blueprint(funcao_bp)

    register_error_handlers(app)

    # Modo treino das trilhas da Bia: antes dos outros hooks, pra que tudo
    # no request (inclusive a checagem de manutencao) ja' veja a base certa.
    from . import treino
    treino.instalar(app)

    @app.before_request
    def before_request_logging():
        g.start_time = time.perf_counter()

        # Modo manutencao: apenas Admin segue acessando o sistema.
        try:
            from .auth import is_admin_role
            from .services.maintenance_mode_service import get_maintenance_state

            maintenance = get_maintenance_state()
            if maintenance.get("enabled"):
                path = request.path or ""
                is_admin = is_admin_role(session.get("role"))
                if "username" in session and not is_admin:
                    session.clear()

                allowed_public_paths = {
                    "/login",
                    "/cadastrar-senha",
                    "/api/convite/validar",
                    "/api/maintenance/state",
                    "/manutencao",
                }
                allowed_prefixes = (
                    "/static/",
                    "/api/rpa/agent/",
                )

                if not is_admin:
                    if (
                        path.startswith("/api")
                        and path != "/api/convite/validar"
                        and not path.startswith("/api/rpa/agent/")
                    ):
                        return jsonify({
                            "error": "Sistema em manutenção.",
                            "maintenance": True,
                            "message": maintenance.get("message"),
                        }), 503

                    if path not in allowed_public_paths and not path.startswith(allowed_prefixes):
                        return render_template("maintenance.html", maintenance=maintenance), 503
        except Exception:
            pass

        if "username" in session:
            now = agora_br()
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
        # Garante charset=utf-8 explicito para text/html e application/json
        ctype = response.headers.get("Content-Type", "")
        if ctype.startswith("text/html") and "charset" not in ctype.lower():
            response.headers["Content-Type"] = "text/html; charset=utf-8"
        elif ctype.startswith("application/json") and "charset" not in ctype.lower():
            response.headers["Content-Type"] = "application/json; charset=utf-8"
        return response

    @app.context_processor
    def inject_access_control_helpers():
        from .auth import get_effective_permissions, has_permission, is_admin_session

        perms = get_effective_permissions() if "username" in session else {}
        return {
            "can_access": lambda key: has_permission(key),
            "access_permissions": perms,
            "bia_is_admin": is_admin_session() if "username" in session else False,
        }

    @app.context_processor
    def inject_current_user_prefs():
        from .models import Usuario

        if "username" not in session:
            return {"current_user_display": None, "current_user_tema": "claro"}
        try:
            user = Usuario.query.filter_by(username=session["username"]).first()
        except Exception:
            user = None
        if not user:
            return {"current_user_display": None, "current_user_tema": "claro"}
        return {
            "current_user_display": user.nome_exibicao or user.username,
            "current_user_tema": user.tema or "claro",
        }

    @app.context_processor
    def inject_asset_version():
        # Cache-busting baseado no mtime mais recente da pasta static/css.
        # Garante que deploys de produção (PythonAnywhere) sirvam a versão
        # atualizada de qualquer CSS sem depender de Ctrl+F5 dos usuários.
        # O JS entra tambem: so' com CSS, um deploy que mexia so' em JS
        # mantinha o ?v= e o navegador seguia com o script antigo.
        try:
            mtimes = []
            for pasta in ("css", "js"):
                for root_, _dirs, files in os.walk(os.path.join(app.static_folder, pasta)):
                    for fn in files:
                        if fn.endswith((".css", ".js")):
                            mtimes.append(os.path.getmtime(os.path.join(root_, fn)))
            asset_version = str(int(max(mtimes))) if mtimes else str(int(time.time()))
        except Exception:
            asset_version = str(int(time.time()))
        return {"asset_version": asset_version, "build_info": _BUILD_INFO}

    skip_bootstrap = str(os.environ.get("SKIP_APP_BOOTSTRAP", "")).strip().lower() in {"1", "true", "yes", "on"}
    if not skip_bootstrap:
        initialize_database(app)
    else:
        app.logger.warning("SKIP_APP_BOOTSTRAP ativo: inicializacao de bootstrap de banco foi ignorada.")

    # Config persistida da automacao de e-mails de NF-e (sobrepoe env vars se salvo)
    try:
        from .services.nfe_email_config_store import carregar_persistido
        with app.app_context():
            carregar_persistido(app)
    except Exception:
        app.logger.exception("Falha ao carregar nfe_email_config.json")

    # Define data-corte default (hoje) se nao foi configurada ainda
    if not app.config.get("NFE_EMAIL_AUTO_DESDE"):
        from datetime import date
        app.config["NFE_EMAIL_AUTO_DESDE"] = date.today().isoformat()

    # Em hospedagens WSGI como PythonAnywhere, background threads podem nascer em
    # mais de um worker e deixar a pagina lenta. Por padrao, rode NF-e por tarefa agendada.
    if (
        app.config.get("NFE_EMAIL_AUTO_ENABLED")
        and app.config.get("NFE_EMAIL_BACKGROUND_SCHEDULER_ENABLED")
        and not app.config.get("TESTING")
    ):
        try:
            from .services.nfe_email_scheduler import iniciar_scheduler
            iniciar_scheduler(app)
        except Exception:
            app.logger.exception("Falha ao iniciar scheduler NF-e")

    # Scheduler de lancamento automatico via ERP (Postgres tcompras)
    if app.config.get("ERP_LANCAMENTO_AUTO_ENABLED") and not app.config.get("TESTING"):
        try:
            from .services.erp_lancamento_scheduler import iniciar_scheduler as iniciar_erp_lancamento
            iniciar_erp_lancamento(app)
        except Exception:
            app.logger.exception("Falha ao iniciar scheduler ERP Lancamento")

    # Scheduler de sincronizacao das ordens de Conferencia de Expedicao
    # (Faturamento + ST). Solucao satelite: busca continua no servidor para
    # nao perder ordens no intervalo entre solicitacao e faturamento.
    if app.config.get("EXPEDICAO_SYNC_AUTO_ENABLED") and not app.config.get("TESTING"):
        try:
            from .services.expedicao_sync_scheduler import iniciar_scheduler as iniciar_expedicao_sync
            iniciar_expedicao_sync(app)
        except Exception:
            app.logger.exception("Falha ao iniciar scheduler Expedicao Sync")

    # Lembretes FOB: reenviar aviso de coleta a cada 2 dias enquanto o
    # romaneio nao estiver expedido.
    if app.config.get("ROMANEIO_FOB_REMINDER_ENABLED") and not app.config.get("TESTING"):
        try:
            from .services.romaneio_fob_reminder_scheduler import iniciar_scheduler as iniciar_romaneio_fob_reminder
            iniciar_romaneio_fob_reminder(app)
        except Exception:
            app.logger.exception("Falha ao iniciar scheduler Romaneio FOB")

    # Automacao de Solicitacoes Logisticas por frete CIF: Coleta (OC CIF) e
    # Entrega (Romaneio de saida CIF em Pronto/Expedido). Roda periodicamente
    # sem intervencao do usuario.
    if app.config.get("SOLICITACAO_CIF_AUTO_ENABLED") and not app.config.get("TESTING"):
        try:
            from .services.solicitacao_logistica_cif_scheduler import iniciar_scheduler as iniciar_solicitacao_cif
            iniciar_solicitacao_cif(app)
        except Exception:
            app.logger.exception("Falha ao iniciar scheduler Solicitacoes CIF")

    # Retry automatico da sincronizacao de enderecamentos com o GRV.
    if app.config.get("ENDERECAMENTO_RETRY_AUTO_ENABLED") and not app.config.get("TESTING"):
        try:
            from .services.recebimento_enderecamento_scheduler import iniciar_scheduler as iniciar_enderecamento_retry
            iniciar_enderecamento_retry(app)
        except Exception:
            app.logger.exception("Falha ao iniciar scheduler Enderecamento Retry")

    if not app.config.get("TESTING"):
        from .services import rpa_grv_service, rpa_queue_service

        with app.app_context():
            status_provider = (
                rpa_queue_service.status
                if rpa_queue_service.agent_mode_enabled()
                else rpa_grv_service.status
            )
            rpa_status = status_provider(
                os.environ.get("USERNAME") or os.environ.get("USER") or "usuario_local", True
            )
        app.logger.warning(
            "SYNC - DIAGNOSTICO DE RPA | pid=%s | python=%s | diretorio=%s | argumentos=%s | env=%s | cli=%s | habilitado=%s | desktop_interativo=%s | disponivel=%s | host=%s | porta=%s | launcher=%s | usuario=%s",
            os.getpid(),
            sys.executable,
            os.getcwd(),
            sys.argv,
            os.environ.get("GRV_WEB_RPA_ENABLED", ""),
            "--habilitar-rpa" in sys.argv,
            "SIM" if rpa_status["rpa_habilitado"] else "NAO",
            "SIM" if rpa_status["desktop_interativo"] else "NAO",
            "SIM" if rpa_status["rpa_disponivel"] else "NAO",
            os.environ.get("APP_HOST", ""),
            os.environ.get("APP_PORT", ""),
            os.environ.get("SYNC_LAUNCHER") or "entrypoint sem identificação",
            rpa_status["usuario"],
        )

    return app
