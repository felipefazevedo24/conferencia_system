"""Administração > Configuração: o lugar único dos parâmetros e cadastros
que valem para vários usuários, fora das telas de operação.

Cada seção usa a API e a permissão do próprio módulo; aqui ficam só a lista
de seções (que monta o menu lateral de todas elas, inclusive das telas que
moram em outros blueprints, como usuários e e-mails de NF-e), as páginas das
seções pequenas e os departamentos (regra em services/departamento_service.py)."""
from __future__ import annotations

from flask import Blueprint, abort, jsonify, render_template, request, session

from ..auth import has_permission, is_admin_session, permission_required, permission_required_any
from ..services import departamento_service as dep_svc
from ..services import empresa_service as empresa_svc

configuracao_bp = Blueprint("configuracao", __name__)

PERM = "PAGE_ADMIN_CONFIGURACAO"
PERM_FROTA = "MANAGE_LOGISTICA_VIAGEM_CADASTROS"

# (grupo, chave, url, ícone, título, descrição, quem vê)
_SECOES = [
    ("Geral", "usuarios", "/admin/usuarios", "fa-user-lock", "Usuários e acessos",
     "Quem entra no Sync e o que cada um pode fazer.", lambda: has_permission("PAGE_ADMIN_USUARIOS")),
    ("Geral", "departamentos", "/admin/configuracao/departamentos", "fa-building", "Departamentos e funções",
     "Cargos, funções e o que cada função acessa.", lambda: has_permission(PERM)),
    ("Geral", "empresa", "/admin/configuracao/empresa", "fa-id-card", "Dados da empresa",
     "Razão social, CNPJ e endereço do romaneio.", lambda: has_permission(PERM)),
    ("Geral", "avisos", "/admin/atualizacoes", "fa-bullhorn", "Avisos de atualização",
     "Comunicado que aparece no login.", lambda: has_permission("PAGE_ADMIN_ATUALIZACOES")),
    ("Geral", "alertas", "/admin/configuracao/alertas", "fa-bell", "Alertas da Bia",
     "Quem recebe os alertas de tela cheia.", lambda: has_permission(PERM)),
    ("Logística", "frota", "/admin/configuracao/frota", "fa-truck", "Veículos e motoristas",
     "Frota, motoristas e o app do motorista.", lambda: has_permission(PERM_FROTA)),
    # A rota PUT dos parâmetros só aceita Admin: quem não pode salvar nem vê.
    ("Logística", "estoque", "/admin/configuracao/estoque", "fa-boxes-stacked", "Planejamento do estoque",
     "Mínimo, lote e nível de serviço de todos os itens.", lambda: has_permission(PERM) and is_admin_session()),
    ("Faturamento", "emails_nfe", "/faturamento/emails-nfe", "fa-envelope-open-text", "E-mails de NF-e",
     "Envio da nota ao cliente, automático e manual.", lambda: has_permission("PAGE_ADMIN_EMAILS_NFE")),
]
_PERMS_ALGUMA_SECAO = (PERM, PERM_FROTA, "PAGE_ADMIN_USUARIOS", "PAGE_ADMIN_ATUALIZACOES", "PAGE_ADMIN_EMAILS_NFE")


def secoes_visiveis() -> list[dict]:
    if "username" not in session:
        return []
    return [
        {"grupo": g, "chave": k, "url": u, "icone": i, "titulo": t, "descricao": d}
        for g, k, u, i, t, d, pode in _SECOES
        if pode()
    ]


@configuracao_bp.app_context_processor
def _injetar_secoes():
    # Função, não lista: só é avaliada nas páginas que estendem config_base.
    return {"config_secoes": secoes_visiveis}


def _pagina(template: str, secao: str):
    return render_template(template, user=session["username"], cfg_secao=secao)


@configuracao_bp.route("/admin/configuracao")
@permission_required_any(*_PERMS_ALGUMA_SECAO)
def configuracao_page():
    return _pagina("config_inicio.html", "inicio")


@configuracao_bp.route("/admin/configuracao/departamentos")
@permission_required(PERM)
def configuracao_departamentos():
    return _pagina("config_departamentos.html", "departamentos")


@configuracao_bp.route("/admin/configuracao/alertas")
@permission_required(PERM)
def configuracao_alertas():
    return _pagina("config_alertas.html", "alertas")


@configuracao_bp.route("/admin/configuracao/empresa")
@permission_required(PERM)
def configuracao_empresa():
    return _pagina("config_empresa.html", "empresa")


@configuracao_bp.route("/api/admin/empresa")
@permission_required(PERM)
def api_empresa():
    return jsonify(empresa_svc.dados())


@configuracao_bp.route("/api/admin/empresa", methods=["PUT"])
@permission_required(PERM)
def api_salvar_empresa():
    try:
        return jsonify(empresa_svc.salvar(request.get_json(silent=True) or {}, session["username"]))
    except ValueError as exc:
        return jsonify({"msg": str(exc)}), 400


@configuracao_bp.route("/api/admin/empresa/cnpj/<cnpj>")
@permission_required(PERM)
def api_empresa_por_cnpj(cnpj: str):
    try:
        return jsonify(empresa_svc.buscar_pelo_cnpj(cnpj))
    except ValueError as exc:
        return jsonify({"msg": str(exc)}), 400


@configuracao_bp.route("/admin/configuracao/estoque")
@permission_required(PERM)
def configuracao_estoque():
    if not is_admin_session():
        abort(403)
    return _pagina("config_estoque.html", "estoque")


@configuracao_bp.route("/admin/configuracao/frota")
@permission_required(PERM_FROTA)
def configuracao_frota():
    return _pagina("config_frota.html", "frota")


@configuracao_bp.route("/api/admin/departamentos")
@permission_required(PERM)
def api_listar_departamentos():
    return jsonify({"departamentos": dep_svc.listar()})


@configuracao_bp.route("/api/admin/departamentos", methods=["POST"])
@permission_required(PERM)
def api_criar_departamento():
    payload = request.get_json(silent=True) or {}
    try:
        dep_svc.criar(payload.get("nome"), session["username"])
    except ValueError as exc:
        return jsonify({"msg": str(exc)}), 400
    return jsonify({"departamentos": dep_svc.listar()})


@configuracao_bp.route("/api/admin/departamentos/<int:dep_id>", methods=["PATCH"])
@permission_required(PERM)
def api_ativar_departamento(dep_id: int):
    payload = request.get_json(silent=True) or {}
    try:
        dep = dep_svc.definir_ativo(dep_id, bool(payload.get("ativo")))
    except ValueError as exc:
        return jsonify({"msg": str(exc)}), 400
    if not dep:
        return jsonify({"msg": "Departamento não encontrado."}), 404
    return jsonify({"departamentos": dep_svc.listar()})
