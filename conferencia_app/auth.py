from .models import ActiveSession
from .extensions import db
from .tempo import agora_br
from flask import abort
from sqlalchemy.exc import OperationalError
import unicodedata
# Middleware para atualizar sessão ativa e forçar logout se necessário
def _recover_db_connection():
    # Invalida a conexão defeituosa sem tentar rollback no socket fora de sincronia.
    db.session.invalidate()


def _load_and_touch_active_session(session_id):
    sessao = ActiveSession.query.filter_by(session_id=session_id).first()
    if sessao and sessao.is_active:
        sessao.last_activity = agora_br()
        db.session.commit()
    return sessao


def check_active_session():
    session_id = session.get("session_id")
    if not session_id:
        return
    try:
        sessao = _load_and_touch_active_session(session_id)
    except OperationalError:
        # PythonAnywhere/MySQL pode fechar uma conexão ociosa entre o
        # checkout e a primeira consulta. Descarta a conexão e tenta uma vez
        # com uma conexão nova, sem derrubar a requisição inteira.
        _recover_db_connection()
        sessao = _load_and_touch_active_session(session_id)
    if not sessao or not sessao.is_active:
        session.clear()
        abort(401, description="Sessão expirada ou removida pelo administrador.")

from functools import wraps

from flask import g, jsonify, redirect, render_template, request, session, url_for


# ATENCAO: as CHAVES nunca mudam (renomear revoga acesso de quem ja tem).
# Rotulos no formato "Departamento > Subarea > Pagina" (subarea opcional);
# a Gestao de Acessos agrupa pelo texto EXATO - manter grafia unica.
PERMISSION_CATALOG = {
    "PAGE_RECEBIMENTO_ENDERECAMENTO": "Logística > Recebimento > Endereçamento e movimentações",
    "MANAGE_RECEBIMENTO_ENDERECAMENTO": "Logística > Recebimento > Conferir saldos, gerenciar locais e autorizar destino alternativo",
    "PEDIR_INVENTARIO_ENDERECAMENTO": "Logística > Recebimento > Endereçamento: abrir inventário de material endereçado",
    "PAGE_CONFERENCIA": "Logística > Recebimento > Conferência cega",
    "PAGE_PORTARIA": "Logística > Recebimento > Inclusão XML (Portaria)",
    "PAGE_FISCAL_LIBERADAS": "Logística > Recebimento > NF-e liberadas",
    "PAGE_UPLOAD": "Compras > Pré-nota de entrada",
    "PAGE_XML_AUDITOR": "Compras > Auditor XML",
    "PAGE_LANCAMENTO": "Compras > Documento de entrada",
    "PAGE_DOCUMENTO_ENTRADA_RELATORIO": "Compras > Documento de entrada > Baixar relatório (sem nomes de comprador, solicitante e quem fez)",
    "PAGE_DOCUMENTO_ENTRADA_RELATORIO_GERENCIAL": "Compras > Documento de entrada > Baixar relatório gerencial (com comprador, solicitante e quem fez)",
    "PAGE_COMPRAS_CPS": "Compras > Compras CPS",
    "PAGE_COMPRAS_SPEND": "Compras > Spend de Compras (gasto por classificação, base de notas e Excel)",
    # Dado financeiro: fora de qualquer cargo, liberado usuario a usuario (pedido de 19/11/2026).
    "PAGE_FATURAMENTO": "Faturamento > Faturamento x Custo (bruto e net por mês)",
    "PAGE_COMPRAS_SOLICITACOES": "Compras > Solicitações de compra (se faz sentido comprar, pelo planejamento do Estoque)",
    "PAGE_COMPRAS_HOMOLOGACAO": "Compras > Homologação de fornecedores",
    "PAGE_COMPRAS_HOMOLOGACAO_FINANCEIRO": "Compras > Homologação de fornecedores > Validação financeira (parecer do Financeiro)",
    "PAGE_COMPRAS_DIVERGENCIA_RECEBIMENTO": "Compras > Divergências de recebimento (ver o painel)",
    "MANAGE_COMPRAS_DIVERGENCIA_RECEBIMENTO": "Compras > Divergências de recebimento > Tratar (o que será feito e situação)",
    "PAGE_COMEX_FINANCEIRO_CONSULTA": "Comex > Gestão financeira > Consultar provisão x realizado (só leitura)",
    "PAGE_COMPRAS_ST_COTACAO": "Compras > Serviço terceiro > Criar e enviar cotação com desenho (Engenharia)",
    "PAGE_COMPRAS_ST_ANALISE": "Compras > Serviço terceiro > Analisar propostas, escolher vencedor e cadastros",
    "PAGE_COMPRAS_ST_FORNECEDOR_SEM_HOMOLOGACAO": "Compras > Serviço terceiro > Cadastrar fornecedor sem homologação",
    "PAGE_CADASTRO_WORKFLOW": "Cadastros ERP > Workflow de cadastro",
    "PAGE_EXPEDICAO_CONFERENCIA": "Logística > Expedição > Conferência",
    "PAGE_EXPEDICAO_CONF_CEGA": "Logística > Expedição > Conferência de Expedição (cega)",
    "PAGE_EXPEDICAO_CONF_CEGA_RELATORIO": "Logística > Expedição > Conferência de Expedição > Baixar relatório (sem nomes de conferente e quem fez)",
    "PAGE_EXPEDICAO_CONF_CEGA_RELATORIO_GERENCIAL": "Logística > Expedição > Conferência de Expedição > Baixar relatório gerencial (com conferente e quem fez)",
    # Ações que eram só do Admin (ninguém ganha por cargo: dá-se por função/pessoa).
    "MANAGE_EXPEDICAO_NF_MANUAL": "Logística > Expedição > Conferência de Expedição > Informar ou corrigir o número da NF à mão",
    "MANAGE_EXPEDICAO_ESTORNAR_CONFERENCIA": "Logística > Expedição > Conferência de Expedição > Estornar conferência",
    "MANAGE_EXPEDICAO_FINALIZAR_SEM_CONFERENCIA": "Logística > Expedição > Conferência de Expedição > Finalizar sem conferir",
    "MANAGE_EXPEDICAO_SEGUIR_SEM_CONTAGEM": "Logística > Expedição > Conferência de Expedição > Seguir para faturamento sem contagem",
    "MANAGE_EXPEDICAO_EXCLUIR_ORDEM": "Logística > Expedição > Conferência de Expedição > Excluir ordem",
    "MANAGE_EXPEDICAO_REGISTRO_ESTORNO": "Logística > Expedição > Registro de expedição > Voltar para pendente e aprovar estorno",
    "MANAGE_EXPEDICAO_REGISTRO_EXCLUIR": "Logística > Expedição > Registro de expedição > Excluir registro",
    "MANAGE_EXPEDICAO_REGISTRO_ANEXOS": "Logística > Expedição > Registro de expedição > Excluir fotos e canhoto",
    "PAGE_ASSISTENCIA_TECNICA": "Assistência Técnica > Solicitações de NF (separação, faturamento e retorno)",
    "PAGE_ASSISTENCIA_PRODUCAO_PECAS": "Assistência Técnica > Solicitação de Produção de Peças (efetivar, estornar e cancelar)",
    "MANAGE_EXPEDICAO_ROMANEIO": "Logística > Expedição > Gerenciar romaneios (editar, estornar e excluir)",
    "PAGE_EXPEDICAO_ROMANEIO": "Logística > Expedição > Romaneios",
    "PAGE_ADMIN_CONFIGURACAO": "Administração > Configuração",
    "PAGE_ADMIN_ATUALIZACOES": "Administração > Avisos de atualizações",
    "PAGE_ADMIN_ATUALIZACOES_CADASTRAIS": "Administração > Atualizações cadastrais recebidas",
    "PAGE_ADMIN_USUARIOS": "Administração > Gestão de acessos",
    "PAGE_ADMIN_EMAILS_NFE": "Administração > E-mails de NF-e",
    "MANAGE_COMUNICADOS": "Administração > Mural de avisos > Publicar avisos na tela inicial",
    "PAGE_LOGISTICA_AGENDAMENTO": "Logística > Transporte > Gestão de Rotas",
    "PAGE_LOGISTICA_SOLICITACAO": "Logística > Transporte > Solicitar Coleta/Entrega",
    "PAGE_LOGISTICA_MOTORISTA": "Logística > Transporte > Painel do Motorista",  # motorista
    "PAGE_LOGISTICA_RASTREAMENTO": "Logística > Transporte > Rastreamento de Veículos",
    "PAGE_LOGISTICA_FROTA": "Logística > Transporte > Gestão de Frota",
    "PAGE_LOGISTICA_VIAGEM": "Logística > Transporte > Gestão de Viagens",
    "MANAGE_LOGISTICA_VIAGEM_EXCLUIR": "Logística > Transporte > Central de Viagens > Apagar viagens e solicitações",
    "MANAGE_LOGISTICA_VIAGEM_CADASTROS": "Logística > Transporte > Central de Viagens > Cadastrar e gerenciar veículos e motoristas",
    "PAGE_LOGISTICA_VIAGEM_RELATORIO": "Logística > Transporte > Central de Viagens > Baixar relatório",
    "PAGE_LOGISTICA_VIAGEM_PAINEL": "Logística > Transporte > Central de Viagens > Painel (viagens, combustível, prazo e custo)",
    "PAGE_LOGISTICA_INVENTARIO": "Logística > Inventário > Inventariar (contagem)",
    "PAGE_LOGISTICA_ESTOQUE": "Logística > Estoque (consulta: saldo, mínimo/lote sugeridos e fornecimentos)",
    "MANAGE_LOGISTICA_ESTOQUE_VALOR": "Logística > Estoque > Informar valor em estoque dos meses (gráfico do painel)",
    "MANAGE_ESTOQUE_MINIMO_LOTE_GRV": "Logística > Estoque > Autorizar a gravação de estoque mínimo e lote econômico no GRV",
    "PAGE_QUALIDADE": "Qualidade > Análise de certificados no recebimento",
    "PAGE_QUALIDADE_APROVAR": "Qualidade > Aprovar laudo (supervisor/gerente)",
    "PAGE_PLANEJAMENTO_TAREFAS": "Planejamento > Board de tarefas (Kanban)",
    "PAGE_MINHAS_TAREFAS": "Planejamento > Minhas tarefas (quadro pessoal)",
    "PAGE_COMEX": "Comex > Processos de importação/exportação",
    "PAGE_COMEX_PULAR_STATUS": "Comex > Pular Status (gerência)",
    "PAGE_COMEX_REABRIR_COTACAO": "Comex > Reabrir cotação para o fornecedor revisar o preço (gestor)",
    "PAGE_LOGISTICA_INVENTARIO_VALIDACAO": "Logística > Inventário > Validação de diferenças (gestor)",
    "PAGE_LOGISTICA_INVENTARIO_FINANCE": "Logística > Inventário > Ajuste de estoque (Finance)",
    "PAGE_LOGISTICA_INVENTARIO_FISCAL": "Logística > Inventário > Emissão de NF de ajuste (Fiscal)",
    "PAGE_LOGISTICA_INVENTARIO_PULAR_ETAPA": "Logística > Inventário > Pular Etapa (gerência)",
    "PAGE_LOGISTICA_INVENTARIO_TRANSF_DEPOSITO": "Logística > Inventário > Contagem com transferência de depósito",
    "PAGE_LOGISTICA_INVENTARIO_ANALISE_CAUSA": "Logística > Inventário > Análise de Causa Raiz (ver a fila e registrar a análise)",
    "PAGE_LOGISTICA_INVENTARIO_PAINEL": "Logística > Inventário > Painel (valor ajustado, acuracidade e Excel)",
    "PAGE_INVENTARIO_GERAL_CONTAGEM": "Logística > Inventário geral > Contar (2ª e 3ª contagem, cega)",
    "PAGE_INVENTARIO_GERAL_GESTAO": "Logística > Inventário geral > Gestão (abrir, resultado, recontagem e envio ao ERP)",
    "INVENTARIO_GERAL_EXCLUIR_HISTORICO": "Logística > Inventário geral > Excluir do histórico (cancelado ou não enviado ao ERP)",
    "PAGE_INVENTARIO_CICLICO_CONTAGEM": "Logística > Inventário cíclico > Contar os itens distribuídos para mim (cega)",
    "PAGE_INVENTARIO_CICLICO_GESTAO": "Logística > Inventário cíclico > Gestão (distribuir, liberar 2ª contagem e fazer a 3ª)",
    "PAGE_LOGISTICA_CARDEX": "Logística > Inventário > Cardex (movimento valorizado, Modelo 7)",
    "PAGE_LOGISTICA_CARDEX_FECHAR": "Logística > Inventário > Cardex > Fechar e reabrir mês",
    "PAGE_LOGISTICA_MOVIMENTACAO": "Logística > Inventário > Movimentação de estoque (entradas e saídas do depósito 1)",
    "PAGE_LOGISTICA_CONSUMO_CHAPA": "Logística > Intralog > Consumo de Chapa (Nesting)",
    "PAGE_INTRALOG_PICKING": "Logística > Intralog > Picking Almoxarifado",
    "PAGE_INTRALOG_FERRAMENTAS": "Logística > Intralog > Ferramentas (empréstimo e devolução)",
    "PAGE_PRODUCAO": "Produção > Acompanhamento de OS",
    "EXECUTE_RPA_GRV": "Produção > Executar apontamento agrupado no GRV",
    "PAGE_PROJETOS": "Projetos > Ver projetos e atualizar tarefas (iniciar, concluir, observação)",
    "PAGE_PROJETOS_GESTAO": "Projetos > Gestão (criar/editar projetos e tarefas, dependências, importar planilha)",
}


BASE_ROLE_PERMISSIONS = {
    "Conferente": {"PAGE_CONFERENCIA", "PAGE_RECEBIMENTO_ENDERECAMENTO"},
    "Admin": set(PERMISSION_CATALOG.keys()),
    "Fiscal": {
        "PAGE_RECEBIMENTO_ENDERECAMENTO",
        "PAGE_CONFERENCIA",
        "PAGE_FISCAL_LIBERADAS",
        "PAGE_XML_AUDITOR",
        "PAGE_LANCAMENTO",
        "PAGE_EXPEDICAO_CONFERENCIA",
        "PAGE_EXPEDICAO_CONF_CEGA",
        "PAGE_ASSISTENCIA_TECNICA",
        "PAGE_CADASTRO_WORKFLOW",
    },
    "Financeiro": {
        "PAGE_FISCAL_LIBERADAS",
        "PAGE_LANCAMENTO",
        "PAGE_COMPRAS_HOMOLOGACAO_FINANCEIRO",
    },
    "Controladoria": {
        "PAGE_FISCAL_LIBERADAS",
        "PAGE_LANCAMENTO",
        # A Contabilidade é quem pediu o Cardex e quem fecha o mês.
        "PAGE_LOGISTICA_CARDEX",
        "PAGE_LOGISTICA_CARDEX_FECHAR",
        # Consulta a provisao x realizado das importacoes (Comex edita).
        "PAGE_COMEX_FINANCEIRO_CONSULTA",
    },
    "Logística": {
        "PAGE_RECEBIMENTO_ENDERECAMENTO",
        "PAGE_CONFERENCIA",
        "PAGE_FISCAL_LIBERADAS",
        "PAGE_EXPEDICAO_CONFERENCIA",
        "PAGE_EXPEDICAO_CONF_CEGA",
        "PAGE_ASSISTENCIA_TECNICA",
        "PAGE_EXPEDICAO_ROMANEIO",
        "PAGE_LOGISTICA_AGENDAMENTO",
        "PAGE_LOGISTICA_SOLICITACAO",
        "PAGE_LOGISTICA_RASTREAMENTO",
        "PAGE_LOGISTICA_FROTA",
        "PAGE_LOGISTICA_VIAGEM",
        "PAGE_LOGISTICA_INVENTARIO",
        "PAGE_LOGISTICA_MOVIMENTACAO",
        "PAGE_PRODUCAO",
        "PAGE_CADASTRO_WORKFLOW",
        "PAGE_INVENTARIO_GERAL_CONTAGEM",
        "PAGE_INVENTARIO_CICLICO_CONTAGEM",
    },
    "Comex": {
        "PAGE_COMEX",
    },
    "Portaria": {
        "PAGE_PORTARIA",
        "PAGE_FISCAL_LIBERADAS",
    },
    "Motorista": {
        "PAGE_LOGISTICA_MOTORISTA",
    },
    "Compras": {
        "PAGE_UPLOAD",
        "PAGE_COMPRAS_HOMOLOGACAO",
        # Painel das divergências da conferência física: Compras vê e trata.
        "PAGE_COMPRAS_DIVERGENCIA_RECEBIMENTO",
        "MANAGE_COMPRAS_DIVERGENCIA_RECEBIMENTO",
        "PAGE_XML_AUDITOR",
        "PAGE_COMPRAS_CPS",
        "PAGE_COMPRAS_SPEND",
        "PAGE_COMPRAS_SOLICITACOES",
        "PAGE_PRODUCAO",
        "PAGE_FISCAL_LIBERADAS",
        "PAGE_LOGISTICA_SOLICITACAO",
        "PAGE_CADASTRO_WORKFLOW",
        # Só a consulta de estoque: PAGE_LOGISTICA_INVENTARIO abriria também a
        # contagem de inventário e o Controle de Chapas (pedido de 28/09/2026).
        "PAGE_LOGISTICA_ESTOQUE",
        "PAGE_COMPRAS_ST_COTACAO",
        "PAGE_COMPRAS_ST_ANALISE",
        "PAGE_COMPRAS_ST_FORNECEDOR_SEM_HOMOLOGACAO",
    },
    # Cria a cotacao de servico terceiro (desenhos); Compras escolhe.
    "Engenharia": {
        "PAGE_COMPRAS_ST_COTACAO",
    },
    "Produção": {
        "PAGE_PRODUCAO",
        "EXECUTE_RPA_GRV",
    },
    "Solicitante": {
        "PAGE_LOGISTICA_SOLICITACAO",
        "PAGE_CADASTRO_WORKFLOW",
    },
    "Qualidade": {
        "PAGE_QUALIDADE",
    },
}


def get_permission_catalog() -> dict:
    return dict(PERMISSION_CATALOG)


def listar_cargos() -> list[str]:
    """Cargos fixos do codigo + os criados na Gestao de Acessos (CargoAcesso)."""
    cargos = list(BASE_ROLE_PERMISSIONS.keys())
    try:
        from .models import CargoAcesso

        existentes = {_normalize_role_key(c) for c in cargos}
        for row in CargoAcesso.query.order_by(CargoAcesso.nome).all():
            if _normalize_role_key(row.nome) not in existentes:
                cargos.append(row.nome)
    except Exception:
        # Tabela ainda nao criada/banco fora: os cargos fixos continuam valendo.
        pass
    return cargos


def _normalize_role_key(role: str | None) -> str:
    txt = unicodedata.normalize("NFKD", str(role or ""))
    txt = "".join(ch for ch in txt if not unicodedata.combining(ch))
    return txt.strip().casefold()


def canonicalize_role(role: str | None) -> str:
    """Retorna o nome atual do perfil, aceitando nomes legados do banco."""
    role = str(role or "").strip()
    if _normalize_role_key(role) == "pcp":
        return "Produção"
    return role


def get_base_role_permissions(role: str) -> dict:
    role = canonicalize_role(role)
    allowed = BASE_ROLE_PERMISSIONS.get(role)
    if allowed is None:
        target = _normalize_role_key(role)
        match = next((k for k in BASE_ROLE_PERMISSIONS.keys() if _normalize_role_key(k) == target), None)
        allowed = BASE_ROLE_PERMISSIONS.get(match, set())
    return {key: key in allowed for key in PERMISSION_CATALOG.keys()}


def is_admin_role(role: str | None) -> bool:
    """Avalia papel administrativo de forma tolerante a caixa/variações."""
    role_txt = _normalize_role_key(role)
    return "admin" in role_txt


def is_admin_session() -> bool:
    return is_admin_role(session.get("role"))


def funcao_id_do_usuario(username: str | None) -> int | None:
    from .models import UsuarioFuncao

    if not username:
        return None
    row = UsuarioFuncao.query.filter_by(username=username).first()
    return row.funcao_id if row else None


def get_funcao_permissions(funcao_id: int) -> dict:
    from .models import PermissaoAcesso

    liberadas = {
        row.permission_key
        for row in PermissaoAcesso.query.filter_by(scope_type="FUNCAO", scope_id=str(funcao_id), allow=True).all()
    }
    return {key: key in liberadas for key in PERMISSION_CATALOG.keys()}


def get_base_user_permissions(username: str | None, role: str | None) -> dict:
    """O acesso da pessoa antes das exceções dela (scope USER): o da função,
    se já tiver uma; senão o do cargo antigo (padrão do código + ajustes do
    cargo). Pode levantar erro de banco - quem chama trata."""
    funcao_id = funcao_id_do_usuario(username)
    if funcao_id:
        return get_funcao_permissions(funcao_id)

    from .models import PermissaoAcesso

    effective = get_base_role_permissions(role)
    for row in PermissaoAcesso.query.filter_by(scope_type="ROLE", scope_id=role).all():
        if row.permission_key in PERMISSION_CATALOG:
            effective[row.permission_key] = bool(row.allow)
    return effective


def _resolve_permissions(username: str | None = None, role: str | None = None) -> dict:
    role = (role or session.get("role") or "").strip()
    username = (username or session.get("username") or "").strip()

    # Sincroniza role com o banco para evitar sessão stale (ex.: usuário foi
    # promovido a Admin, mas ainda está com role antiga na sessão atual).
    if username:
        try:
            from .models import Usuario

            user = Usuario.query.filter_by(username=username).first()
            if user and user.role:
                role_db = str(user.role).strip()
                if not role or _normalize_role_key(role) != _normalize_role_key(role_db):
                    role = role_db
        except Exception:
            role = role or ""

    # Admin sempre tem acesso total para evitar lockout operacional.
    if is_admin_role(role):
        return {key: True for key in PERMISSION_CATALOG.keys()}

    effective = get_base_role_permissions(role)
    try:
        from .models import PermissaoAcesso

        effective = get_base_user_permissions(username, role)

        for row in PermissaoAcesso.query.filter_by(scope_type="USER", scope_id=username).all():
            if row.permission_key in PERMISSION_CATALOG:
                effective[row.permission_key] = bool(row.allow)
    except Exception:
        # Em caso de falha de banco/configuracao, cai para o baseline por role.
        return effective

    return effective


def get_effective_permissions(username: str | None = None, role: str | None = None) -> dict:
    cache_key = f"{username or session.get('username', '')}::{role or session.get('role', '')}"
    cached = getattr(g, "_perm_cache", {})
    if cache_key in cached:
        return cached[cache_key]

    resolved = _resolve_permissions(username=username, role=role)
    if not hasattr(g, "_perm_cache"):
        g._perm_cache = {}
    g._perm_cache[cache_key] = resolved
    return resolved


def has_permission(permission_key: str, username: str | None = None, role: str | None = None) -> bool:
    permission_key = (permission_key or "").strip()
    if not permission_key:
        return False
    perms = get_effective_permissions(username=username, role=role)
    return bool(perms.get(permission_key, False))


def _registrar_acesso_admin(path: str, method: str) -> None:
    if not is_admin_session():
        return
    if not (path.startswith("/admin") or path.startswith("/api/admin")):
        return

    db = None
    try:
        from .extensions import db
        from .models import LogAcessoAdministrativo

        db.session.add(
            LogAcessoAdministrativo(
                usuario=session.get("username", "admin"),
                rota=path,
                metodo=method,
            )
        )
        db.session.commit()
    except Exception:
        if db is not None:
            db.session.rollback()


def login_required(fn):
    @wraps(fn)
    def decorated_function(*args, **kwargs):
        if "username" not in session:
            if request.path.startswith("/api") or request.path == "/validar":
                return jsonify({"error": "Login necessário"}), 401
            # Guarda pra onde ia (ex.: link de aviso do Teams): depois de
            # entrar, a tela de login devolve pra ca' (ver login.html).
            destino = request.full_path.rstrip("?") if request.method == "GET" else None
            return redirect(url_for("auth.login_page", next=destino))
        check_active_session()
        return fn(*args, **kwargs)

    return decorated_function


def roles_required(*roles):
    def wrapper(fn):
        @wraps(fn)
        @login_required
        def decorated_view(*args, **kwargs):
            if is_admin_session():
                _registrar_acesso_admin(path=request.path, method=request.method)
                return fn(*args, **kwargs)

            if session.get("role") not in roles:
                if request.path.startswith("/api") or request.path == "/validar":
                    return jsonify({"error": "Acesso negado", "msg": f"Requer role: {roles}"}), 403
                return render_template("acesso_negado.html", user=session.get("username")), 403

            _registrar_acesso_admin(path=request.path, method=request.method)

            return fn(*args, **kwargs)

        return decorated_view

    return wrapper


def permission_required(permission_key: str, *roles):
    def wrapper(fn):
        @wraps(fn)
        @login_required
        def decorated_view(*args, **kwargs):
            is_api = request.path.startswith("/api") or request.path == "/validar"
            if is_admin_session():
                _registrar_acesso_admin(path=request.path, method=request.method)
                return fn(*args, **kwargs)

            if roles and session.get("role") not in roles:
                if is_api:
                    return jsonify({"error": "Acesso negado"}), 403
                return render_template("acesso_negado.html", user=session.get("username")), 403
            if not has_permission(permission_key):
                if is_api:
                    return jsonify({"error": "Acesso negado", "msg": f"Permissão necessária: {permission_key}"}), 403
                return render_template("acesso_negado.html", user=session.get("username")), 403

            _registrar_acesso_admin(path=request.path, method=request.method)
            return fn(*args, **kwargs)

        return decorated_view

    return wrapper


def permission_required_any(*permission_keys: str):
    """Como ``permission_required``, mas libera acesso se o usuário tiver
    QUALQUER UMA das permissões informadas (OR), não todas. Usado por
    páginas que unificam fluxos antes atendidos por permissões distintas
    (ex.: Documento de Entrada, que reúne Pré-Nota + Auditor XML +
    Lançamento) sem precisar criar uma permissão nova nem re-conceder nada
    no catálogo de acessos."""

    def wrapper(fn):
        @wraps(fn)
        @login_required
        def decorated_view(*args, **kwargs):
            is_api = request.path.startswith("/api") or request.path == "/validar"
            if is_admin_session():
                _registrar_acesso_admin(path=request.path, method=request.method)
                return fn(*args, **kwargs)

            if not any(has_permission(key) for key in permission_keys):
                if is_api:
                    return jsonify({"error": "Acesso negado", "msg": f"Permissão necessária: {permission_keys}"}), 403
                return render_template("acesso_negado.html", user=session.get("username")), 403

            _registrar_acesso_admin(path=request.path, method=request.method)
            return fn(*args, **kwargs)

        return decorated_view

    return wrapper
