
from datetime import datetime
from sqlalchemy.dialects.mysql import LONGBLOB
from .extensions import db
from .tempo import agora_br

class ActiveSession(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(100), nullable=False, index=True)
    session_id = db.Column(db.String(128), nullable=False, unique=True, index=True)
    created_at = db.Column(db.DateTime, default=agora_br, nullable=False)
    last_activity = db.Column(db.DateTime, default=agora_br, nullable=False)
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    ip_address = db.Column(db.String(64), nullable=True)
    user_agent = db.Column(db.String(400), nullable=True)


class Usuario(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False, index=True)
    email = db.Column(db.String(160), unique=True, nullable=True, index=True)
    password = db.Column(db.String(255), nullable=True)
    role = db.Column(db.String(60), default="Logística")
    ativo = db.Column(db.Boolean, nullable=False, default=True, index=True)
    nome_exibicao = db.Column(db.String(120), nullable=True)
    telefone = db.Column(db.String(40), nullable=True)
    tema = db.Column(db.String(10), nullable=True)  # 'claro' | 'escuro'
    senha_atualizada_em = db.Column(db.DateTime, nullable=True)
    ultimo_login_em = db.Column(db.DateTime, nullable=True, index=True)
    convite_token_hash = db.Column(db.String(64), nullable=True, index=True)
    convite_expires_at = db.Column(db.DateTime, nullable=True, index=True)
    convite_enviado_em = db.Column(db.DateTime, nullable=True)
    convite_aceito_em = db.Column(db.DateTime, nullable=True)
    forcar_troca_senha = db.Column(db.Boolean, nullable=False, default=False)
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    criado_por = db.Column(db.String(100), nullable=True)
    atualizado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    atualizado_por = db.Column(db.String(100), nullable=True)


class UsuarioGestaoAuditoria(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    ator_username = db.Column(db.String(100), nullable=False, index=True)
    alvo_username = db.Column(db.String(80), nullable=False, index=True)
    acao = db.Column(db.String(60), nullable=False, index=True)
    detalhes = db.Column(db.Text, nullable=True)
    ip_address = db.Column(db.String(64), nullable=True)
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)


class AvisoAtualizacao(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    titulo = db.Column(db.String(160), nullable=False)
    conteudo = db.Column(db.Text, nullable=False)
    ativo = db.Column(db.Boolean, nullable=False, default=True, index=True)
    exibir_ate = db.Column(db.DateTime, nullable=True, index=True)
    criado_por = db.Column(db.String(100))
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    atualizado_por = db.Column(db.String(100))
    atualizado_em = db.Column(db.DateTime, default=agora_br, nullable=False)


class Departamento(db.Model):
    """Departamentos da empresa (Administração > Configuração): quem paga a
    viagem (departamento_solicitante) e o combustível no rateio.

    Solicitações e NFC-e guardam o NOME, não o id: por isso departamento não
    se apaga nem se renomeia, só se desativa — o histórico continua batendo.
    """
    __tablename__ = "departamento"

    id = db.Column(db.Integer, primary_key=True)
    nome = db.Column(db.String(50), nullable=False, unique=True, index=True)
    ativo = db.Column(db.Boolean, nullable=False, default=True, index=True)
    criado_por = db.Column(db.String(100))
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)


class DepartamentoCargo(db.Model):
    """Cargo dentro de um departamento (Gerente, Analista...). Só organiza a
    árvore Departamento > Cargo > Função: a permissão fica na Função."""
    __tablename__ = "departamento_cargo"

    id = db.Column(db.Integer, primary_key=True)
    departamento_id = db.Column(db.Integer, db.ForeignKey("departamento.id"), nullable=False, index=True)
    nome = db.Column(db.String(60), nullable=False)
    criado_por = db.Column(db.String(100))
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)

    departamento = db.relationship("Departamento")

    __table_args__ = (db.UniqueConstraint("departamento_id", "nome", name="uq_departamento_cargo"),)


class Funcao(db.Model):
    """Função da pessoa (ex.: Analista de Compras), dentro de um cargo.

    É ela que carrega as permissões: PermissaoAcesso com scope_type="FUNCAO"
    e scope_id=str(id), só as liberadas. Mesma função = mesmo acesso; o que
    for diferente para uma pessoa é exceção (scope USER), marcada na lista.
    Substitui aos poucos o cargo antigo (usuario.role), que segue valendo
    para quem ainda não tem função (pedido de 28/12/2026)."""
    __tablename__ = "funcao"

    id = db.Column(db.Integer, primary_key=True)
    cargo_id = db.Column(db.Integer, db.ForeignKey("departamento_cargo.id"), nullable=False, index=True)
    nome = db.Column(db.String(120), nullable=False, unique=True)
    criado_por = db.Column(db.String(100))
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)

    cargo = db.relationship("DepartamentoCargo")


class UsuarioFuncao(db.Model):
    """Função de cada pessoa. Tabela à parte pelo mesmo motivo de
    UsuarioFuncionario: coluna nova em `usuario` derrubaria o boot até a
    migração rodar.

    perfil_anterior: o cargo antigo de quem ganhou "Acesso total" - por
    enquanto acesso total ainda é usuario.role = "Admin" (o código checa esse
    nome em centenas de pontos); ao tirar, a pessoa volta para ele."""
    __tablename__ = "usuario_funcao"

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False, index=True)
    funcao_id = db.Column(db.Integer, db.ForeignKey("funcao.id"), nullable=True, index=True)
    perfil_anterior = db.Column(db.String(60))
    atualizado_por = db.Column(db.String(100))
    atualizado_em = db.Column(db.DateTime, default=agora_br, nullable=False)

    funcao = db.relationship("Funcao")


class PermissaoAcesso(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    scope_type = db.Column(db.String(10), nullable=False, index=True)  # ROLE|USER|FUNCAO
    scope_id = db.Column(db.String(80), nullable=False, index=True)  # role name, username or funcao.id
    permission_key = db.Column(db.String(80), nullable=False, index=True)
    allow = db.Column(db.Boolean, nullable=False, default=True)
    updated_by = db.Column(db.String(100))
    updated_at = db.Column(db.DateTime, default=agora_br, nullable=False)

    __table_args__ = (
        db.UniqueConstraint("scope_type", "scope_id", "permission_key", name="_perm_scope_key_uc"),
    )


class CadastroWorkflowSolicitacao(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    numero = db.Column(db.String(12), nullable=False, unique=True, index=True)
    tipo = db.Column(db.String(30), nullable=False, index=True)
    status = db.Column(db.String(40), nullable=False, default="Rascunho", index=True)
    etapa_atual = db.Column(db.String(30), nullable=False, default="Solicitante", index=True)
    solicitante = db.Column(db.String(100), nullable=False, index=True)
    responsavel_atual = db.Column(db.String(100), nullable=True, index=True)
    departamento_atual = db.Column(db.String(30), nullable=False, default="Solicitante", index=True)
    dados_json = db.Column(db.Text, nullable=False, default="{}")
    anexos = db.Column(db.Text)
    alerta_duplicidade = db.Column(db.Text)
    data_abertura = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    data_ultima_movimentacao = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    etapa_iniciada_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    concluido_em = db.Column(db.DateTime, nullable=True)
    cancelado_em = db.Column(db.DateTime, nullable=True)

    historicos = db.relationship(
        "CadastroWorkflowHistorico",
        backref="solicitacao",
        cascade="all, delete-orphan",
        order_by="CadastroWorkflowHistorico.data_hora.desc()",
    )
    checklists = db.relationship(
        "CadastroWorkflowChecklist",
        backref="solicitacao",
        cascade="all, delete-orphan",
    )
    notificacoes = db.relationship(
        "CadastroWorkflowNotificacao",
        backref="solicitacao",
        cascade="all, delete-orphan",
    )


class CadastroWorkflowHistorico(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    solicitacao_id = db.Column(db.Integer, db.ForeignKey("cadastro_workflow_solicitacao.id"), nullable=False, index=True)
    data_hora = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    usuario = db.Column(db.String(100), nullable=False)
    departamento = db.Column(db.String(30), nullable=False)
    acao = db.Column(db.String(80), nullable=False, index=True)
    comentario = db.Column(db.String(1000))


class CadastroWorkflowChecklist(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    solicitacao_id = db.Column(db.Integer, db.ForeignKey("cadastro_workflow_solicitacao.id"), nullable=False, index=True)
    departamento = db.Column(db.String(30), nullable=False, index=True)
    item = db.Column(db.String(120), nullable=False)
    valor = db.Column(db.String(20), nullable=False, default="Nao se aplica")
    atualizado_por = db.Column(db.String(100))
    atualizado_em = db.Column(db.DateTime, default=agora_br, nullable=False)

    __table_args__ = (
        db.UniqueConstraint("solicitacao_id", "departamento", "item", name="ux_cadastro_checklist_item"),
    )


class CadastroWorkflowNotificacao(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    solicitacao_id = db.Column(db.Integer, db.ForeignKey("cadastro_workflow_solicitacao.id"), nullable=False, index=True)
    usuario = db.Column(db.String(100), nullable=False, index=True)
    mensagem = db.Column(db.String(240), nullable=False)
    lida = db.Column(db.Boolean, nullable=False, default=False, index=True)
    criada_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)


class CadastroWorkflowSLAConfig(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    departamento = db.Column(db.String(30), nullable=False, unique=True, index=True)
    horas = db.Column(db.Integer, nullable=False, default=48)
    atualizado_por = db.Column(db.String(100))
    atualizado_em = db.Column(db.DateTime, default=agora_br, nullable=False)


class ItemNota(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    tipo_documento = db.Column(db.String(10), nullable=False, default="NFE", index=True)
    documento_externo_id = db.Column(db.String(120), index=True)
    codigo_verificacao = db.Column(db.String(40), index=True)
    numero_nota = db.Column(db.String(20), index=True)
    chave_acesso = db.Column(db.String(44))
    cfop = db.Column(db.String(4), index=True)
    fornecedor = db.Column(db.String(100))
    codigo = db.Column(db.String(50))
    codigo_grv = db.Column(db.String(80), index=True)
    cfop_descricao_grv = db.Column(db.String(180))
    descricao = db.Column(db.String(200))
    qtd_real = db.Column(db.Float)
    status = db.Column(db.String(20), default="Pendente", index=True)
    usuario_importacao = db.Column(db.String(100))
    data_importacao = db.Column(db.DateTime, default=agora_br)
    usuario_conferencia = db.Column(db.String(100))
    inicio_conferencia = db.Column(db.DateTime)
    fim_conferencia = db.Column(db.DateTime)
    usuario_lancamento = db.Column(db.String(100))
    data_lancamento = db.Column(db.DateTime)
    numero_lancamento = db.Column(db.String(80))
    valor_total = db.Column(db.String(50))
    valor_imposto = db.Column(db.String(50))
    unidade_comercial = db.Column(db.String(20))
    cnpj_emitente = db.Column(db.String(14), index=True)
    cnpj_destinatario = db.Column(db.String(14), index=True)
    ncm = db.Column(db.String(8), index=True)
    cst_icms = db.Column(db.String(3), index=True)
    cst_pis = db.Column(db.String(2), index=True)
    cst_cofins = db.Column(db.String(2), index=True)
    valor_produto = db.Column(db.Float)
    valor_nf = db.Column(db.Float)
    icms_base_calculo = db.Column(db.Float)
    icms_aliquota = db.Column(db.Float)
    icms_valor = db.Column(db.Float)
    pis_base_calculo = db.Column(db.Float)
    pis_aliquota = db.Column(db.Float)
    pis_valor_credito = db.Column(db.Float)
    cofins_base_calculo = db.Column(db.Float)
    cofins_aliquota = db.Column(db.Float)
    cofins_valor_credito = db.Column(db.Float)
    tributos_origem = db.Column(db.String(20), index=True)
    tributos_grv_atualizado_em = db.Column(db.DateTime)
    pagamento_xml = db.Column(db.Boolean, nullable=False, default=False, index=True)
    tipo_pagamento_xml = db.Column(db.String(100))
    valor_pagamento_xml = db.Column(db.Float)
    vencimento_pagamento_xml = db.Column(db.DateTime)
    pedido_compra = db.Column(db.String(50), index=True)
    linha_po_vinculada = db.Column(db.Integer, nullable=True, comment="Índice 0-based da linha do PO vinculada manualmente")
    material_cliente = db.Column(db.Boolean, nullable=False, default=False, index=True)
    remessa = db.Column(db.Boolean, nullable=False, default=False, index=True)
    sem_conferencia_logistica = db.Column(db.Boolean, nullable=False, default=False, index=True)
    # Compra via Mercado Livre: o pedido continua obrigatório, mas qtd/valor do
    # XML não batem com o pedido por natureza, então a divergência não bloqueia.
    mercado_livre = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    # Retorno de industrialização (NF só com CFOP 5902/5903), marcado pelo
    # auditor: exige pedido como qualquer NF, mas vai direto para lançamento,
    # sem conferência física - e sem ninguém registrado como conferente.
    retorno_industrializacao = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    auditor_status = db.Column(db.String(30), default="NaoAuditado", index=True)
    auditor_decisao = db.Column(db.String(20), default="PendenteDecisao", index=True)
    auditor_diagnostico = db.Column(db.String(4000))
    auditor_inconsistencias = db.Column(db.String(1000))
    auditor_justificativa = db.Column(db.String(500))
    auditor_observacao = db.Column(db.String(500))
    auditor_usuario = db.Column(db.String(100))
    auditor_data = db.Column(db.DateTime)
    # Data de emissao da NF (dhEmi do XML). Usada para integracao com ERP
    # (matching n_nf + dt_nf na tabela tcompras do Postgres).
    data_emissao = db.Column(db.DateTime, nullable=True, index=True)
    # Quantidade de chapas em UND informada pelo conferente para material
    # recebido em peso (KG). Auditavel e enviada no aviso de entrada de chapa.
    qtd_chapas_und = db.Column(db.Float, nullable=True)
    # Caminho relativo ao instance_path do anexo para documentos não fiscais
    # (faturas, contas, notas de débito etc.). Ex: "doc_entrada_anexos/42/42_FATURA.pdf"
    anexo_path = db.Column(db.String(300), nullable=True)


class ConferenciaRecebimento(db.Model):
    """Identificador sequencial e rastreável por NF na conferência de recebimento.

    Espelha o padrão da conferência de expedição (código interno por ordem):
    cada NF que passa pela fila recebe um código estável ``RC-000123`` usado
    na tela como "ID da conferência".
    """

    id = db.Column(db.Integer, primary_key=True)
    numero_nota = db.Column(db.String(20), unique=True, index=True, nullable=False)
    created_at = db.Column(db.DateTime, default=agora_br, nullable=False)

    @property
    def codigo(self):
        return f"RC-{self.id:06d}"


class ClassificacaoContabilPadrao(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    fornecedor_norm = db.Column(db.String(180), nullable=False, default="", index=True)
    cfop = db.Column(db.String(10), nullable=False, default="", index=True)
    codigo_norm = db.Column(db.String(80), nullable=False, default="", index=True)
    descricao_norm = db.Column(db.String(260), nullable=False, default="", index=True)
    conta = db.Column(db.String(30), nullable=False, index=True)
    nome_conta = db.Column(db.String(180), nullable=False)
    comentario = db.Column(db.String(500))
    ocorrencias = db.Column(db.Integer, nullable=False, default=0)
    origem = db.Column(db.String(120))
    atualizado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)

    __table_args__ = (
        db.UniqueConstraint(
            "fornecedor_norm",
            "cfop",
            "codigo_norm",
            "descricao_norm",
            "conta",
            name="ux_classificacao_padrao_chave_conta",
        ),
    )


class PlanoContaDominio(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    codigo_conta = db.Column(db.String(30), nullable=False, unique=True, index=True)
    classificacao_conta = db.Column(db.String(60), index=True)
    nome_conta = db.Column(db.String(180), nullable=False)
    tipo_conta = db.Column(db.String(20))
    origem = db.Column(db.String(160))
    atualizado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)


class ClassificacaoContabilItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    item_nota_id = db.Column(db.Integer, db.ForeignKey("item_nota.id"), nullable=False, unique=True, index=True)
    numero_nota = db.Column(db.String(20), nullable=False, index=True)
    fornecedor = db.Column(db.String(180))
    codigo_item = db.Column(db.String(80), index=True)
    descricao_item = db.Column(db.String(260))
    cfop = db.Column(db.String(10), index=True)
    conta = db.Column(db.String(30), index=True)
    nome_conta = db.Column(db.String(180))
    comentario = db.Column(db.String(500))
    confianca = db.Column(db.Integer, nullable=False, default=0, index=True)
    metodo = db.Column(db.String(40), nullable=False, default="Pendente", index=True)
    status = db.Column(db.String(20), nullable=False, default="Pendente", index=True)
    motivo_pendencia = db.Column(db.String(80), index=True)
    tipo_regra = db.Column(db.String(30), index=True)
    regra_id = db.Column(db.Integer, db.ForeignKey("classificacao_contabil_padrao.id"), nullable=True)
    revisado_por = db.Column(db.String(100))
    revisado_em = db.Column(db.DateTime)
    aprovado_por = db.Column(db.String(100))
    aprovado_em = db.Column(db.DateTime)
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    atualizado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)

    item_nota = db.relationship("ItemNota", backref=db.backref("classificacao_contabil", uselist=False))


class ClassificacaoContabilCompetencia(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    competencia = db.Column(db.String(7), nullable=False, unique=True, index=True)
    status = db.Column(db.String(20), nullable=False, default="Aberta", index=True)
    aprovado_por = db.Column(db.String(100))
    aprovado_em = db.Column(db.DateTime)
    fechado_por = db.Column(db.String(100))
    fechado_em = db.Column(db.DateTime)
    reaberto_por = db.Column(db.String(100))
    reaberto_em = db.Column(db.DateTime)
    motivo_reabertura = db.Column(db.String(500))
    atualizado_em = db.Column(db.DateTime, default=agora_br, nullable=False)


class LogClassificacaoContabil(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    classificacao_id = db.Column(db.Integer, db.ForeignKey("classificacao_contabil_item.id"), nullable=True, index=True)
    numero_nota = db.Column(db.String(20), index=True)
    competencia = db.Column(db.String(7), index=True)
    evento = db.Column(db.String(40), nullable=False, index=True)
    valor_anterior = db.Column(db.Text)
    valor_novo = db.Column(db.Text)
    motivo = db.Column(db.String(500))
    usuario = db.Column(db.String(100))
    data = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)


class LogDivergencia(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    numero_nota = db.Column(db.String(20), index=True)
    item_descricao = db.Column(db.String(200))
    qtd_esperada = db.Column(db.Float)
    qtd_contada = db.Column(db.Float)
    usuario_erro = db.Column(db.String(100))
    data_erro = db.Column(db.DateTime, default=agora_br)
    motivo_tipo = db.Column(db.String(80))
    destino_fisico = db.Column(db.String(80))
    evidencia_path = db.Column(db.String(300))
    tentativa_numero = db.Column(db.Integer, default=1)


class LogTentativaConferencia(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    numero_nota = db.Column(db.String(20), index=True, nullable=False)
    item_id = db.Column(db.Integer, nullable=False)
    tentativa_numero = db.Column(db.Integer, nullable=False)
    qtd_esperada = db.Column(db.Float, nullable=False)
    qtd_digitada = db.Column(db.Float)
    qtd_convertida = db.Column(db.Float)
    unidade_informada = db.Column(db.String(20))
    fator_conversao = db.Column(db.Float, default=1.0)
    status_item = db.Column(db.String(20), nullable=False)
    motivo = db.Column(db.String(500))
    usuario = db.Column(db.String(100), nullable=False)
    data = db.Column(db.DateTime, default=agora_br, nullable=False)


class ChecklistRecebimento(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    numero_nota = db.Column(db.String(20), index=True, nullable=False, unique=True)
    usuario = db.Column(db.String(100), nullable=False)
    lacre_ok = db.Column(db.Boolean, nullable=False, default=False)
    volumes_ok = db.Column(db.Boolean, nullable=False, default=False)
    avaria_visual = db.Column(db.Boolean, nullable=False, default=False)
    etiqueta_ok = db.Column(db.Boolean, nullable=False, default=False)
    observacao = db.Column(db.String(500))
    data = db.Column(db.DateTime, default=agora_br, nullable=False)


class LogReversaoConferencia(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    numero_nota = db.Column(db.String(20), index=True, nullable=False)
    usuario_reversao = db.Column(db.String(100), nullable=False)
    motivo = db.Column(db.String(500), nullable=False)
    data_reversao = db.Column(db.DateTime, default=agora_br, nullable=False)


class LogEstornoLancamento(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    numero_nota = db.Column(db.String(20), index=True, nullable=False)
    usuario_estorno = db.Column(db.String(100), nullable=False)
    motivo = db.Column(db.String(500), nullable=False)
    data_estorno = db.Column(db.DateTime, default=agora_br, nullable=False)


class LogManifestacaoDestinatario(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    numero_nota = db.Column(db.String(20), index=True, nullable=False)
    chave_acesso = db.Column(db.String(44))
    manifestacao = db.Column(db.String(40), nullable=False, default="confirmada")
    status = db.Column(db.String(20), nullable=False, default="Sucesso")
    detalhe = db.Column(db.String(500))
    usuario = db.Column(db.String(100), nullable=False)
    data = db.Column(db.DateTime, default=agora_br, nullable=False)


class LogEventoFiscalNota(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    numero_nota = db.Column(db.String(20), index=True, nullable=False)
    evento = db.Column(db.String(60), nullable=False, index=True)
    etapa = db.Column(db.String(30), index=True)
    status = db.Column(db.String(20), index=True)
    detalhe = db.Column(db.String(1000))
    payload_json = db.Column(db.Text)
    usuario = db.Column(db.String(100), nullable=False)
    data = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)


class ProcessoRecebimentoEvento(db.Model):
    __tablename__ = "processo_recebimento_evento"

    id = db.Column(db.Integer, primary_key=True)
    numero_nota = db.Column(db.String(20), nullable=False, index=True)
    cnpj_emitente = db.Column(db.String(20), index=True)
    fornecedor = db.Column(db.String(200), index=True)
    categoria = db.Column(db.String(40), nullable=False, index=True)
    acao = db.Column(db.String(80), nullable=False, index=True)
    descricao = db.Column(db.String(500), nullable=False)
    usuario = db.Column(db.String(100), nullable=False, index=True)
    dados_json = db.Column(db.Text)
    ip_address = db.Column(db.String(64))
    user_agent = db.Column(db.String(400))
    created_at = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)


class BoletoContaReceber(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    numero_nota = db.Column(db.String(20), nullable=False, unique=True, index=True)
    chave_acesso = db.Column(db.String(44), index=True)
    banco = db.Column(db.String(80), nullable=False, default="Banco do Brasil")
    valor = db.Column(db.Float, nullable=False, default=0.0)
    nosso_numero = db.Column(db.String(40), nullable=False, unique=True, index=True)
    linha_digitavel = db.Column(db.String(120), nullable=False)
    codigo_barras = db.Column(db.String(120), nullable=False)
    status = db.Column(db.String(20), nullable=False, default="Gerado", index=True)
    usuario_geracao = db.Column(db.String(100), nullable=False)
    data_geracao = db.Column(db.DateTime, default=agora_br, nullable=False)
    cpf_cnpj_pagador = db.Column(db.String(18), index=True)
    nome_pagador = db.Column(db.String(200))
    vencimento = db.Column(db.Date)
    data_pagamento = db.Column(db.Date)
    bofa_id = db.Column(db.String(100))


class LogExclusaoNota(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    numero_nota = db.Column(db.String(20), index=True, nullable=False)
    fornecedor = db.Column(db.String(100))
    usuario_exclusao = db.Column(db.String(100), nullable=False)
    motivo = db.Column(db.String(500), nullable=False)
    data_exclusao = db.Column(db.DateTime, default=agora_br, nullable=False)


class SolicitacaoDevolucaoRecebimento(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    numero_nota = db.Column(db.String(20), index=True, nullable=False)
    fornecedor = db.Column(db.String(100))
    chave_acesso = db.Column(db.String(44))
    usuario_solicitante = db.Column(db.String(100), nullable=False)
    motivo = db.Column(db.String(500), nullable=False)
    status = db.Column(db.String(20), nullable=False, default="Pendente", index=True)
    observacao_admin = db.Column(db.String(500))
    usuario_aprovador = db.Column(db.String(100))
    data_solicitacao = db.Column(db.DateTime, default=agora_br, nullable=False)
    data_decisao = db.Column(db.DateTime)
    ativa = db.Column(db.Boolean, nullable=False, default=True)


class ConferenciaLock(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    numero_nota = db.Column(db.String(20), unique=True, nullable=False, index=True)
    usuario = db.Column(db.String(100), nullable=False)
    lock_until = db.Column(db.DateTime, nullable=False)
    heartbeat_at = db.Column(db.DateTime, nullable=False, default=agora_br)


class LogAcessoAdministrativo(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    usuario = db.Column(db.String(100), nullable=False)
    rota = db.Column(db.String(200), nullable=False)
    metodo = db.Column(db.String(10), nullable=False)
    data = db.Column(db.DateTime, default=agora_br, nullable=False)


class ExpedicaoConferencia(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    report_file_name = db.Column(db.String(260), nullable=False, unique=True, index=True)
    report_file_path = db.Column(db.String(500), nullable=False)
    status = db.Column(db.String(20), default="Aberta", nullable=False, index=True)
    created_by = db.Column(db.String(100), nullable=False)
    created_at = db.Column(db.DateTime, default=agora_br, nullable=False)
    updated_at = db.Column(db.DateTime, default=agora_br, nullable=False)
    closed_by = db.Column(db.String(100))
    closed_at = db.Column(db.DateTime)


class ExpedicaoConferenciaDecisao(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    conferencia_id = db.Column(db.Integer, db.ForeignKey("expedicao_conferencia.id"), nullable=False, index=True)
    tipo = db.Column(db.String(20), nullable=False)  # Recontar|Pendencia
    motivo = db.Column(db.String(500), nullable=False)
    usuario = db.Column(db.String(100), nullable=False)
    data = db.Column(db.DateTime, default=agora_br, nullable=False)
    ativa = db.Column(db.Boolean, nullable=False, default=True)


class ExpedicaoConferenciaItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    conferencia_id = db.Column(db.Integer, db.ForeignKey("expedicao_conferencia.id"), nullable=False, index=True)
    item_index = db.Column(db.Integer, nullable=False)
    codigo = db.Column(db.String(120), nullable=False, index=True)
    nome_peca = db.Column(db.String(200), nullable=False)
    dimensao = db.Column(db.String(120))
    os_numero = db.Column(db.String(120), index=True)
    cliente = db.Column(db.String(120), index=True)
    imagem = db.Column(db.String(200))
    qtd_html = db.Column(db.Integer, nullable=False, default=0)
    qtd_conferida = db.Column(db.Integer, nullable=False, default=0)
    qtd_faturada = db.Column(db.Integer, nullable=False, default=0)
    divergente = db.Column(db.Boolean, nullable=False, default=False)


class ExpedicaoFaturamento(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    conferencia_id = db.Column(db.Integer, db.ForeignKey("expedicao_conferencia.id"), nullable=False, index=True)
    numero_nf = db.Column(db.String(40), nullable=False, index=True)
    tipo = db.Column(db.String(10), nullable=False)  # Parcial|Total
    transporte_tipo = db.Column(db.String(20), nullable=False, default="Proprio")  # Proprio|Transportadora
    transportadora = db.Column(db.String(120))
    placa = db.Column(db.String(20))
    motorista = db.Column(db.String(120))
    peso_bruto = db.Column(db.Float)
    observacao = db.Column(db.String(300))
    usuario = db.Column(db.String(100), nullable=False)
    data = db.Column(db.DateTime, default=agora_br, nullable=False)
    ativo = db.Column(db.Boolean, nullable=False, default=True)


class ExpedicaoFaturamentoItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    faturamento_id = db.Column(db.Integer, db.ForeignKey("expedicao_faturamento.id"), nullable=False, index=True)
    conferencia_item_id = db.Column(db.Integer, db.ForeignKey("expedicao_conferencia_item.id"), nullable=False, index=True)
    qtd_enviada = db.Column(db.Integer, nullable=False, default=0)
    foto_path = db.Column(db.String(400))
    ativo = db.Column(db.Boolean, nullable=False, default=True)


class ExpedicaoEstorno(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    conferencia_id = db.Column(db.Integer, db.ForeignKey("expedicao_conferencia.id"), nullable=False, index=True)
    faturamento_id = db.Column(db.Integer, db.ForeignKey("expedicao_faturamento.id"), index=True)
    conferencia_item_id = db.Column(db.Integer, db.ForeignKey("expedicao_conferencia_item.id"), index=True)
    tipo = db.Column(db.String(10), nullable=False)  # Parcial|Total
    motivo = db.Column(db.String(500), nullable=False)
    usuario = db.Column(db.String(100), nullable=False)
    data = db.Column(db.DateTime, default=agora_br, nullable=False)


class ExpedicaoConferenciaSimples(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    orcamento = db.Column(db.String(80), nullable=False, index=True)
    tipo_referencia = db.Column(db.String(20), nullable=False, default="Orcamento")
    numero_os = db.Column(db.String(80), index=True)
    ordem_compra = db.Column(db.String(80), index=True)
    conferente = db.Column(db.String(100), nullable=False, index=True)
    data_conferencia = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    numero_nf = db.Column(db.String(160), index=True)
    nome_cliente = db.Column(db.String(160))
    cliente_origem = db.Column(db.String(20), nullable=False, default="Manual")
    nf_origem = db.Column(db.String(20), nullable=False, default="Manual")  # Manual | Consyste (quem preencheu a NF)
    # Origem do registro: Manual (criado na tela) | Romaneio (nasceu da
    # conferencia de expedicao/romaneio, ja finalizado, canhoto = romaneio).
    origem = db.Column(db.String(20), nullable=False, default="Manual", index=True)
    consyste_document_id = db.Column(db.String(120), index=True)
    consyste_chave = db.Column(db.String(50), index=True)
    transportadora = db.Column(db.String(160))
    placa = db.Column(db.String(20))
    motorista = db.Column(db.String(160))
    sem_conferencia = db.Column(db.Boolean, nullable=False, default=False)  # Expedição avulsa sem conferência
    sem_conferencia_motivo = db.Column(db.String(60))  # Motivo da expedição sem conferência
    # Texto livre de quem liberou a expedição sem conferência (o motivo acima
    # é curto demais para a justificativa exigida na Conferência de Expedição).
    sem_conferencia_justificativa = db.Column(db.String(500))
    retirado_por = db.Column(db.String(160))  # Quem retirou (quando aplicável)
    retirada_justificativa = db.Column(db.String(500))  # Justificativa opcional da retirada
    status = db.Column(db.String(30), nullable=False, default="Pendente de expedição", index=True)
    created_at = db.Column(db.DateTime, default=agora_br, nullable=False)
    updated_at = db.Column(db.DateTime, default=agora_br, nullable=False)
    expedido_at = db.Column(db.DateTime)
    expedido_by = db.Column(db.String(100))
    # Canhoto - foto obrigatória para finalizar
    canhoto_file_name = db.Column(db.String(260))
    canhoto_file_path = db.Column(db.String(500))
    canhoto_uploaded_at = db.Column(db.DateTime)
    canhoto_uploaded_by = db.Column(db.String(100))
    # Foto destinada ao cliente (capturada no registro, para envio posterior)
    foto_cliente_file_name = db.Column(db.String(260))
    foto_cliente_file_path = db.Column(db.String(500))
    foto_cliente_uploaded_at = db.Column(db.DateTime)
    foto_cliente_uploaded_by = db.Column(db.String(100))
    finalizado_at = db.Column(db.DateTime)
    finalizado_by = db.Column(db.String(100))


class ExpedicaoConferenciaSimplesFoto(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    conferencia_id = db.Column(
        db.Integer,
        db.ForeignKey("expedicao_conferencia_simples.id"),
        nullable=False,
        index=True,
    )
    file_name = db.Column(db.String(260), nullable=False)
    file_path = db.Column(db.String(500), nullable=False)
    created_at = db.Column(db.DateTime, default=agora_br, nullable=False)


class ExpedicaoConferenciaSimplesEstorno(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    conferencia_id = db.Column(
        db.Integer,
        db.ForeignKey("expedicao_conferencia_simples.id"),
        nullable=False,
        index=True,
    )
    solicitante = db.Column(db.String(100), nullable=False)
    motivo = db.Column(db.String(500), nullable=False)
    status = db.Column(db.String(30), nullable=False, default="Pendente")  # Pendente | Aprovado | Rejeitado
    admin_usuario = db.Column(db.String(100))
    admin_observacao = db.Column(db.String(500))
    resolvido_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=agora_br, nullable=False)


class ExpedicaoOrdemFat(db.Model):
    """Cabecalho de uma ordem de faturamento (cod_ordem_fat) para a
    Conferencia de Expedicao. Origem dos dados: API externa de faturamento."""

    __tablename__ = "expedicao_ordem_fat"

    id = db.Column(db.Integer, primary_key=True)
    # ID interno permanente e rastreavel (ex.: OF-000123), gerado uma unica
    # vez na criacao e nunca mais alterado - permite localizar a ordem no
    # Sync mesmo que ela suma da origem (API de faturamento).
    codigo_interno = db.Column(db.String(20), unique=True, index=True)
    cod_ordem_fat = db.Column(db.Integer, nullable=False, unique=True, index=True)
    cliente = db.Column(db.String(160))
    orcamento = db.Column(db.String(80), index=True)
    pedido = db.Column(db.String(80))
    liberado_faturar = db.Column(db.String(10), default="nao")
    origem_status = db.Column(db.String(40))  # status bruto vindo da API (em_aberto, faturado...)
    dt_solicitacao_fat = db.Column(db.DateTime)
    dt_previsao_entrega = db.Column(db.DateTime)

    # Pendente de conferência | Conferido | Faturado | Expedido
    status = db.Column(db.String(40), nullable=False, default="Pendente de conferência", index=True)

    # Tipo de operacao definido pelo conferente: nacional | internacional.
    # Quando internacional, o conferente informa medidas/volumes por item.
    operacao_tipo = db.Column(db.String(20), nullable=False, default="nacional")

    # Dados de volume/peso (cabecalho) preenchidos ao concluir a conferencia
    peso_liquido = db.Column(db.String(40))
    peso_bruto = db.Column(db.String(40))
    qtde_volumes = db.Column(db.String(40))
    especie_volumes = db.Column(db.String(80))
    marca_volumes = db.Column(db.String(120))

    # Conferencia
    conferente = db.Column(db.String(100))
    conferido_at = db.Column(db.DateTime)
    divergente = db.Column(db.Boolean, nullable=False, default=False)
    # Registro para consulta futura: a conferencia foi feita APOS o
    # faturamento (NF ja emitida quando o material foi conferido).
    conferido_pos_faturamento = db.Column(db.Boolean, nullable=False, default=False)

    # Expedicao liberada SEM conferencia cega: a NF saiu faturada sem o
    # material ter sido conferido e a logistica decidiu expedir assim mesmo,
    # com justificativa obrigatoria. E este flag que dispensa a foto do
    # cliente exigida para a NF entrar no romaneio e faz o Registro de
    # expedicao nascer Finalizado (nao existe foto nem canhoto a esperar).
    expedido_sem_conferencia = db.Column(db.Boolean, nullable=False, default=False)
    expedido_sem_conferencia_motivo = db.Column(db.String(500))

    # Faturamento (NF preenchida na origem)
    numero_nf = db.Column(db.String(80), index=True)
    faturado_at = db.Column(db.DateTime)

    # Expedicao (finalizacao no Registro de expedicao)
    expedido_at = db.Column(db.DateTime)
    expedido_by = db.Column(db.String(100))
    expedicao_registro_id = db.Column(db.Integer, index=True)

    # Exclusao (Admin): a ordem some do dashboard/fila normal, mas a linha e
    # todo o historico de conferencia continuam no banco - nunca e apagada
    # de fato.
    excluido = db.Column(db.Boolean, nullable=False, default=False, index=True)
    excluido_at = db.Column(db.DateTime)
    excluido_by = db.Column(db.String(100))
    excluido_motivo = db.Column(db.String(300))

    created_at = db.Column(db.DateTime, default=agora_br, nullable=False)
    updated_at = db.Column(db.DateTime, default=agora_br, nullable=False)

    itens = db.relationship(
        "ExpedicaoOrdemFatItem",
        backref="ordem",
        cascade="all, delete-orphan",
        order_by="ExpedicaoOrdemFatItem.linha",
    )

    # Volumes do embarque (operacao internacional) — lista adicionada
    # manualmente pelo conferente, com medidas e peso de cada volume.
    volumes = db.relationship(
        "ExpedicaoOrdemFatVolume",
        backref="ordem",
        cascade="all, delete-orphan",
        order_by="ExpedicaoOrdemFatVolume.linha",
    )


class ExpedicaoOrdemFatVolume(db.Model):
    """Volume do embarque de uma ordem de faturamento (operacao internacional).

    Cada linha e um volume fisico adicionado manualmente pelo conferente, com
    especie/descricao, quantidade e medidas (cm) + peso (kg)."""

    __tablename__ = "expedicao_ordem_fat_volume"

    id = db.Column(db.Integer, primary_key=True)
    ordem_id = db.Column(
        db.Integer,
        db.ForeignKey("expedicao_ordem_fat.id"),
        nullable=False,
        index=True,
    )
    linha = db.Column(db.Integer, nullable=False, default=0)
    especie = db.Column(db.String(120))
    quantidade = db.Column(db.Integer)
    altura_cm = db.Column(db.Float)
    comprimento_cm = db.Column(db.Float)
    largura_cm = db.Column(db.Float)
    peso_kg = db.Column(db.Float)


class ExpedicaoOrdemFatItem(db.Model):
    __tablename__ = "expedicao_ordem_fat_item"

    id = db.Column(db.Integer, primary_key=True)
    ordem_id = db.Column(
        db.Integer,
        db.ForeignKey("expedicao_ordem_fat.id"),
        nullable=False,
        index=True,
    )
    linha = db.Column(db.Integer, nullable=False, default=0)
    cod_interno = db.Column(db.String(80), index=True)
    item = db.Column(db.String(200))
    n_os = db.Column(db.String(80), index=True)
    # Quantidade esperada (resultado da conferencia) - NUNCA exibida ao conferente
    qtde_a_faturar = db.Column(db.Integer, nullable=False, default=0)
    qtde_conferida = db.Column(db.Integer)
    divergente = db.Column(db.Boolean, nullable=False, default=False)


class ExpedicaoEtiquetaSerie(db.Model):
    """Etiqueta de numero de serie de cada OS de uma ordem de faturamento.

    Requisito do romaneio: a NF so' entra no romaneio quando toda OS da
    ordem tem a etiqueta impressa ou foi marcada "Nao aplicavel" (uma linha
    por OS; reimprimir atualiza a mesma linha). Ordem sem OS usa n_os = "".
    """

    __tablename__ = "expedicao_etiqueta_serie"
    __table_args__ = (db.UniqueConstraint("ordem_id", "n_os", name="uq_etiqueta_serie_ordem_os"),)

    id = db.Column(db.Integer, primary_key=True)
    ordem_id = db.Column(db.Integer, db.ForeignKey("expedicao_ordem_fat.id"), nullable=False, index=True)
    n_os = db.Column(db.String(80), nullable=False, default="")
    situacao = db.Column(db.String(20), nullable=False)  # Impressa | Não aplicável
    cliente = db.Column(db.String(120))
    monte = db.Column(db.String(120))
    produto = db.Column(db.String(120))
    serie = db.Column(db.String(120))
    usuario = db.Column(db.String(100), nullable=False)
    registrado_em = db.Column(db.DateTime, default=agora_br, nullable=False)


class ExpedicaoFatComparacaoNF(db.Model):
    """Resultado da comparação entre o que foi conferido e o que saiu na NF
    (código e quantidade de cada item) de uma ordem de faturamento.

    Fica gravado porque a lista da Conferência de Expedição precisa do
    triângulo de divergência e não dá pra baixar o XML de cada NF a cada
    carga. Não sai de sincronia: a NF autorizada não muda, e a linha só vale
    enquanto `numero_nf` e `conferido_at` forem os da ordem - refez a
    conferência ou trocou a NF, a comparação é refeita.
    """

    __tablename__ = "expedicao_fat_comparacao_nf"

    id = db.Column(db.Integer, primary_key=True)
    ordem_id = db.Column(db.Integer, db.ForeignKey("expedicao_ordem_fat.id"), nullable=False, unique=True, index=True)
    numero_nf = db.Column(db.String(80))
    conferido_at = db.Column(db.DateTime)
    divergente = db.Column(db.Boolean, nullable=False, default=False)
    detalhes = db.Column(db.Text)  # JSON: lista de divergências
    # Preenchido quando a NF não pôde ser lida no ERP; aí tenta de novo depois.
    erro = db.Column(db.String(200))
    verificado_em = db.Column(db.DateTime, default=agora_br, nullable=False)


class ExpedicaoOrdemST(db.Model):
    """Cabecalho de uma Ordem de Compra com material de Servico de Terceiro (ST)
    a faturar, para a Conferencia de Expedicao (aba ST). A cadeia de origem e:
    Ordem de Compra -> Servico de Terceiro -> OS -> material enviado para ST."""

    __tablename__ = "expedicao_ordem_st"

    id = db.Column(db.Integer, primary_key=True)
    # ID interno permanente e rastreavel (ex.: OC-000123), gerado uma unica
    # vez na criacao e nunca mais alterado - mesmo proposito do
    # ExpedicaoOrdemFat.codigo_interno, para a aba de Servico de Terceiro.
    codigo_interno = db.Column(db.String(20), unique=True, index=True)
    cod_ordem_compra = db.Column(db.String(80), nullable=False, unique=True, index=True)
    fornecedor = db.Column(db.String(160))
    n_os = db.Column(db.String(120))  # pode agregar varias OS separadas por virgula
    origem_status = db.Column(db.String(40))
    dt_solicitacao = db.Column(db.DateTime)
    dt_prevista_entrega = db.Column(db.DateTime)

    # Pendente de conferência | Conferido/Ag. Fat | Faturado | Expedido
    status = db.Column(db.String(40), nullable=False, default="Pendente de conferência", index=True)

    # Dados de volume/peso (cabecalho) preenchidos ao concluir a conferencia
    peso_liquido = db.Column(db.String(40))
    peso_bruto = db.Column(db.String(40))
    qtde_volumes = db.Column(db.String(40))
    especie_volumes = db.Column(db.String(80))

    # Conferencia
    conferente = db.Column(db.String(100))
    conferido_at = db.Column(db.DateTime)
    divergente = db.Column(db.Boolean, nullable=False, default=False)
    # Registro para consulta futura: conferencia feita APOS o faturamento.
    conferido_pos_faturamento = db.Column(db.Boolean, nullable=False, default=False)

    # Mesmo caminho de excecao do ExpedicaoOrdemFat: a NF saiu faturada sem
    # conferencia cega e a logistica expede assim mesmo, com justificativa
    # obrigatoria. Dispensa a foto do cliente para entrar no romaneio, tira a
    # NF da conta da carta de correcao de frete e faz o Registro de expedicao
    # nascer Finalizado.
    expedido_sem_conferencia = db.Column(db.Boolean, nullable=False, default=False)
    expedido_sem_conferencia_motivo = db.Column(db.String(500))

    # Faturamento (NF de envio/retorno preenchida na origem)
    numero_nf = db.Column(db.String(80), index=True)
    faturado_at = db.Column(db.DateTime)

    # Expedicao
    expedido_at = db.Column(db.DateTime)
    expedido_by = db.Column(db.String(100))
    expedicao_registro_id = db.Column(db.Integer, index=True)

    # Exclusao (Admin): mesma logica do FAT - some do dashboard, mas fica
    # no banco.
    excluido = db.Column(db.Boolean, nullable=False, default=False, index=True)
    excluido_at = db.Column(db.DateTime)
    excluido_by = db.Column(db.String(100))
    excluido_motivo = db.Column(db.String(300))

    created_at = db.Column(db.DateTime, default=agora_br, nullable=False)
    updated_at = db.Column(db.DateTime, default=agora_br, nullable=False)

    itens = db.relationship(
        "ExpedicaoOrdemSTItem",
        backref="ordem",
        cascade="all, delete-orphan",
        order_by="ExpedicaoOrdemSTItem.linha",
    )


class ExpedicaoOrdemSTItem(db.Model):
    __tablename__ = "expedicao_ordem_st_item"

    id = db.Column(db.Integer, primary_key=True)
    ordem_id = db.Column(
        db.Integer,
        db.ForeignKey("expedicao_ordem_st.id"),
        nullable=False,
        index=True,
    )
    linha = db.Column(db.Integer, nullable=False, default=0)
    cod_interno = db.Column(db.String(80), index=True)
    item = db.Column(db.String(200))
    n_os = db.Column(db.String(80), index=True)
    # Quantidade enviada/esperada para o ST - NUNCA exibida ao conferente
    qtde_a_faturar = db.Column(db.Integer, nullable=False, default=0)
    qtde_conferida = db.Column(db.Integer)
    divergente = db.Column(db.Boolean, nullable=False, default=False)


class ExpedicaoConferenciaLog(db.Model):
    """Trilha de auditoria das conferencias de expedicao (FAT e ST).

    Registra cada conferencia ou edicao posterior, guardando o que mudou
    (cabecalho e itens) para consultas futuras. Usado tanto quando a
    conferencia e feita no momento correto (fila pendente) quanto quando e
    feita/corrigida apos o faturamento."""

    __tablename__ = "expedicao_conferencia_log"

    id = db.Column(db.Integer, primary_key=True)
    # ID interno permanente e rastreavel (ex.: CNF-000123) para citar/buscar
    # este evento de conferencia especifico.
    codigo_interno = db.Column(db.String(20), unique=True, index=True)
    origem = db.Column(db.String(10), nullable=False, index=True)  # "fat" | "st"
    ordem_id = db.Column(db.Integer, nullable=False, index=True)
    cod_ordem = db.Column(db.String(80), nullable=False, index=True)
    # "conferencia" (primeira) | "edicao" (alteracao posterior)
    acao = db.Column(db.String(20), nullable=False, default="conferencia")
    usuario = db.Column(db.String(100))
    status_anterior = db.Column(db.String(40))
    status_novo = db.Column(db.String(40))
    divergente = db.Column(db.Boolean, nullable=False, default=False)
    pos_faturamento = db.Column(db.Boolean, nullable=False, default=False)
    # JSON com o detalhamento das alteracoes (cabecalho + itens).
    detalhes = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)


class ExpedicaoTrilhaLog(db.Model):
    """Trilha de auditoria do Registro de expedicao e do Romaneio.

    Diferente do ExpedicaoConferenciaLog (gravado rota a rota), esta trilha e'
    gravada AUTOMATICAMENTE a cada insert/update/delete nas tabelas auditadas
    (ver services/expedicao_trilha_service.py). Registros e romaneios sao
    criados e alterados por varios modulos (conferencia, romaneio, assistencia
    tecnica, solicitacao de NF): logar na camada do banco garante que nenhuma
    tela, atual ou futura, grave sem deixar rastro. Nunca e' editada nem
    apagada pelo sistema."""

    __tablename__ = "expedicao_trilha_log"

    id = db.Column(db.Integer, primary_key=True)
    # "registro" (Registro de expedicao) | "romaneio"
    entidade = db.Column(db.String(20), nullable=False, index=True)
    entidade_id = db.Column(db.Integer, nullable=False, index=True)
    # Tabela e linha que de fato mudaram (ex.: uma NF dentro do romaneio).
    tabela = db.Column(db.String(60), nullable=False)
    registro_id = db.Column(db.Integer)
    # criado | alterado | excluido
    operacao = db.Column(db.String(10), nullable=False)
    # NF(s) envolvidas, para a busca na auditoria.
    numero_nf = db.Column(db.String(160), index=True)
    usuario = db.Column(db.String(100))
    # De onde veio a gravacao (ex.: "POST expedicao_romaneio.expedir_romaneio").
    rota = db.Column(db.String(160))
    # JSON: [{campo, de, para}]
    detalhes = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)


class SolicitacaoNF(db.Model):
    """Solicitacao de saida de material sem venda direta (garantia,
    bonificacao, teste ou atendimento tecnico), aberta por qualquer
    funcionario via formulario publico (sem login), separada pela
    logistica/fiscal/admin e faturada pelo fiscal."""

    __tablename__ = "solicitacao_nf"

    id = db.Column(db.Integer, primary_key=True)
    protocolo = db.Column(db.String(20), unique=True, index=True)

    solicitante_codigo = db.Column(db.String(40))
    solicitante_nome = db.Column(db.String(160), nullable=False)
    solicitante_setor = db.Column(db.String(120))

    # Garantia | Bonificação | Teste | Atendimento técnico
    tipo_operacao = db.Column(db.String(40), nullable=False)
    # Indica se havera retorno do material ao estoque + orcamento de venda
    # posterior (acompanhado manualmente fora deste modulo por enquanto).
    venda_posterior = db.Column(db.Boolean, nullable=False, default=False)

    cliente_codigo = db.Column(db.String(40))
    cliente_nome = db.Column(db.String(160), nullable=False)
    cliente_documento = db.Column(db.String(30))

    # Solicitado | Expedido sem nota fiscal | Notas fiscais emitidas |
    # Estoque em poder de terceiros | Estoque em poder da Assistência
    # técnica | Estoque retornado
    status = db.Column(db.String(60), nullable=False, default="Solicitado", index=True)

    separado_por = db.Column(db.String(100))
    separado_at = db.Column(db.DateTime)
    observacoes_separacao = db.Column(db.String(500))

    faturado_por = db.Column(db.String(100))
    faturado_at = db.Column(db.DateTime)
    numero_nf = db.Column(db.String(80))
    observacoes_faturamento = db.Column(db.String(500))

    # Retorno do material (Teste / Atendimento técnico) apos uso "emprestado"
    numero_nf_retorno = db.Column(db.String(80))
    retorno_por = db.Column(db.String(100))
    retorno_at = db.Column(db.DateTime)
    observacoes_retorno = db.Column(db.String(500))

    # Dados do parceiro puxados da NF na bridge (Remessa para Conserto):
    # para quem o material foi enviado (destinatario) e o endereco.
    nf_parceiro_nome = db.Column(db.String(200))
    nf_parceiro_endereco = db.Column(db.String(400))

    # Ordem de faturamento (cod_ordem_fat) do ERP vinculada a esta expedicao
    # sem NF. Quando a OF for faturada (numero_nf preenchido), a solicitacao
    # avanca automaticamente para o status final conforme o tipo.
    ordem_faturamento = db.Column(db.Integer, index=True)

    # Recado de quem abriu o pedido. As outras observacoes desta tabela sao do
    # time interno; sem esta, o solicitante nao tinha onde explicar o caso.
    observacoes = db.Column(db.String(500))

    # Quando o solicitante precisa do material: hoje ou uma data futura. Junto
    # com o horario da solicitacao (created_at), decide se o pedido cai fora
    # do horario comercial com necessidade no mesmo dia - caso em que a NF so'
    # sai no proximo dia util e um romaneio de seguranca e' gerado (ver
    # romaneio_id abaixo).
    data_necessidade = db.Column(db.Date)

    # Preenchido quando a solicitacao foi criada fora do horario comercial com
    # necessidade no mesmo dia: aponta para o romaneio de expedicao gerado
    # automaticamente para acompanhar o material que sai sem NF ainda emitida.
    romaneio_id = db.Column(db.Integer, db.ForeignKey("expedicao_romaneio.id"), index=True)

    ip_solicitante = db.Column(db.String(64))
    created_at = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    updated_at = db.Column(db.DateTime, default=agora_br, nullable=False)

    itens = db.relationship(
        "SolicitacaoNFItem",
        backref="solicitacao",
        cascade="all, delete-orphan",
        order_by="SolicitacaoNFItem.linha",
    )


class SolicitacaoNFItem(db.Model):
    __tablename__ = "solicitacao_nf_item"

    id = db.Column(db.Integer, primary_key=True)
    solicitacao_id = db.Column(
        db.Integer,
        db.ForeignKey("solicitacao_nf.id"),
        nullable=False,
        index=True,
    )
    linha = db.Column(db.Integer, nullable=False, default=0)
    material_codigo = db.Column(db.String(80), index=True)
    material_nome = db.Column(db.String(200))
    # Local de estoque (endereco) do material no ERP (tproduto.localizacao_estoque),
    # congelado no momento em que a solicitacao e criada.
    material_local = db.Column(db.String(160))
    # Unidade do material no ERP, congelada junto: sem ela a quantidade fica
    # ambigua ("100" de cabo e 100 metros, nao 100 pecas).
    material_unidade = db.Column(db.String(20))
    quantidade = db.Column(db.Float, nullable=False, default=0)
    separado = db.Column(db.Boolean, nullable=False, default=False)

    # --- Assistencia Tecnica: operacao, NF e retorno por item ---------------
    # O tipo de operacao saiu do cabecalho para o item: itens de tipos
    # diferentes nao entram na mesma nota, entao e o item que carrega a
    # operacao, a NF e o controle de retorno. O `separado` acima continua
    # sendo gravado, mas quem manda no fluxo agora e o `status`.
    tipo_operacao = db.Column(db.String(60))
    sera_vendido = db.Column(db.Boolean, nullable=False, default=False)
    # Sugerido pelo tipo de operacao e ajustavel item a item no processamento:
    # material de apoio a AT pode voltar ou ser consumido no atendimento.
    necessita_retorno = db.Column(db.Boolean, nullable=False, default=False)
    status = db.Column(db.String(40), nullable=False, default="Solicitado", index=True)
    numero_nf = db.Column(db.String(80), index=True)
    data_emissao_nf = db.Column(db.DateTime)
    data_prevista_retorno = db.Column(db.Date)
    data_efetiva_retorno = db.Column(db.Date)
    # Permite retorno parcial: o item so fecha quando a soma devolvida bate.
    quantidade_retornada = db.Column(db.Float, nullable=False, default=0)
    numero_nf_retorno = db.Column(db.String(80))


class SolicitacaoNFLog(db.Model):
    """Trilha de auditoria da solicitacao de NF (criacao, separacao,
    faturamento, cancelamento)."""

    __tablename__ = "solicitacao_nf_log"

    id = db.Column(db.Integer, primary_key=True)
    solicitacao_id = db.Column(db.Integer, nullable=False, index=True)
    # Preenchido quando a mudanca foi de um item, e nao da solicitacao inteira.
    item_id = db.Column(db.Integer, index=True)
    acao = db.Column(db.String(30), nullable=False)  # criada|separada|faturada|cancelada
    usuario = db.Column(db.String(100))
    status_anterior = db.Column(db.String(20))
    status_novo = db.Column(db.String(20))
    detalhes = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)


class UsuarioFuncionario(db.Model):
    """Liga a conta do Sync ao funcionario do GRV.

    A Solicitacao de NF e aberta por um formulario publico, onde a pessoa se
    identifica escolhendo o proprio nome na lista de funcionarios — a conta do
    Sync nao sabe, sozinha, de quem sao as solicitacoes. Este vinculo e o que
    permite a consulta "minhas solicitacoes" exigir login.

    Tabela separada de propria: `usuario` e consultada no boot da aplicacao
    (_ensure_default_admin_user), entao coluna nova la derrubaria o sistema
    inteiro ate a migracao rodar. Tabela nova o create_all() cria sozinho.
    """

    __tablename__ = "usuario_funcionario"

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False, index=True)
    funcionario_codigo = db.Column(db.String(40), nullable=False, index=True)
    # 'email' quando o vinculo saiu do e-mail corporativo, 'manual' quando a
    # pessoa escolheu o proprio nome na tela.
    origem = db.Column(db.String(20), nullable=False, default="email")
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)


class SolicitacaoNFAnexo(db.Model):
    """Laudo, foto do defeito ou protocolo de teste anexado a solicitacao.

    Arquivo vai para o banco, e nao para drive externo, como o resto do
    sistema faz."""

    __tablename__ = "solicitacao_nf_anexo"

    id = db.Column(db.Integer, primary_key=True)
    solicitacao_id = db.Column(db.Integer, db.ForeignKey("solicitacao_nf.id"),
                               nullable=False, index=True)
    nome_arquivo = db.Column(db.String(260), nullable=False)
    mimetype = db.Column(db.String(120))
    tamanho = db.Column(db.Integer, nullable=False, default=0)
    dados = db.Column(db.LargeBinary().with_variant(LONGBLOB, "mysql"))
    enviado_por = db.Column(db.String(160))
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)


class TipoOperacaoNF(db.Model):
    """Tipos de operacao da Solicitacao de NF (modulo Assistencia Tecnica).

    A tabela guarda o que e' apresentacao: nome, texto de ajuda ao solicitante
    e se o retorno vem sugerido. As REGRAS DE FLUXO de cada tipo continuam no
    servico (se a NF sai antes ou depois do material, para qual estado de
    retorno o item vai, se puxa o parceiro da NF na bridge) — um tipo novo
    cadastrado aqui aparece na tela, mas o fluxo dele ainda precisa ser
    decidido em codigo."""

    __tablename__ = "tipo_operacao_nf"

    id = db.Column(db.Integer, primary_key=True)
    nome = db.Column(db.String(60), unique=True, nullable=False)
    descricao_ajuda = db.Column(db.Text)
    requer_retorno_padrao = db.Column(db.Boolean, nullable=False, default=False)
    ativo = db.Column(db.Boolean, nullable=False, default=True, index=True)
    ordem_exibicao = db.Column(db.Integer, nullable=False, default=0)


class AgendamentoVeiculo(db.Model):
    __tablename__ = "agendamento_veiculo"

    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(20), nullable=False, unique=True, index=True)
    nome_exibicao = db.Column(db.String(60), nullable=False)
    placa = db.Column(db.String(12))
    cor_kanban = db.Column(db.String(20))
    janela_conflito_min = db.Column(db.Integer, nullable=False, default=30)
    duracao_padrao_min = db.Column(db.Integer, nullable=False, default=120)
    ordem_exibicao = db.Column(db.Integer, nullable=False, default=0)
    ativo = db.Column(db.Boolean, nullable=False, default=True, index=True)
    created_at = db.Column(db.DateTime, default=agora_br, nullable=False)
    updated_at = db.Column(db.DateTime, default=agora_br, nullable=False)


class AgendamentoMotorista(db.Model):
    __tablename__ = "agendamento_motorista"

    id = db.Column(db.Integer, primary_key=True)
    nome = db.Column(db.String(160), nullable=False, index=True)
    telefone = db.Column(db.String(40))
    cnh = db.Column(db.String(40), index=True)
    observacoes = db.Column(db.String(500))
    ativo = db.Column(db.Boolean, nullable=False, default=True, index=True)
    usuario_username = db.Column(db.String(80), index=True)
    created_at = db.Column(db.DateTime, default=agora_br, nullable=False)
    updated_at = db.Column(db.DateTime, default=agora_br, nullable=False)


class AgendamentoFornecedor(db.Model):
    __tablename__ = "agendamento_fornecedor"

    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(50), index=True)
    nome = db.Column(db.String(160), nullable=False, index=True)
    razao_social = db.Column(db.String(220))
    cnpj_cpf = db.Column(db.String(20), index=True)
    tipo_pessoa = db.Column(db.String(30))
    contato = db.Column(db.String(120))
    telefone = db.Column(db.String(40))
    telefone_secundario = db.Column(db.String(40))
    email = db.Column(db.String(160))
    logradouro = db.Column(db.String(180))
    numero = db.Column(db.String(30))
    complemento = db.Column(db.String(80))
    bairro = db.Column(db.String(80))
    cidade = db.Column(db.String(80), index=True)
    uf = db.Column(db.String(2), index=True)
    cep = db.Column(db.String(10))
    observacoes = db.Column(db.String(500))
    janela_atendimento = db.Column(db.String(120))
    transportadora = db.Column(db.String(160))
    codigo_integracao = db.Column(db.String(80), index=True)
    ativo = db.Column(db.Boolean, nullable=False, default=True, index=True)
    fonte_arquivo = db.Column(db.String(260))
    importado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)


class AgendamentoCliente(db.Model):
    __tablename__ = "agendamento_cliente"

    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(50), index=True)
    nome = db.Column(db.String(160), nullable=False, index=True)
    razao_social = db.Column(db.String(220))
    cnpj_cpf = db.Column(db.String(20), index=True)
    tipo_pessoa = db.Column(db.String(30))
    contato = db.Column(db.String(120))
    telefone = db.Column(db.String(40))
    telefone_secundario = db.Column(db.String(40))
    email = db.Column(db.String(160))
    logradouro = db.Column(db.String(180))
    numero = db.Column(db.String(30))
    complemento = db.Column(db.String(80))
    bairro = db.Column(db.String(80))
    cidade = db.Column(db.String(80), index=True)
    uf = db.Column(db.String(2), index=True)
    cep = db.Column(db.String(10))
    observacoes = db.Column(db.String(500))
    municipio_entrega = db.Column(db.String(120))
    codigo_integracao = db.Column(db.String(80), index=True)
    ativo = db.Column(db.Boolean, nullable=False, default=True, index=True)
    fonte_arquivo = db.Column(db.String(260))
    importado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)


class AgendamentoSolicitacao(db.Model):
    __tablename__ = "agendamento_solicitacao"

    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(30), unique=True, index=True)
    tipo = db.Column(db.String(10), nullable=False, index=True)  # COLETA | ENTREGA
    status = db.Column(db.String(20), nullable=False, default="Pendente", index=True)
    prioridade = db.Column(db.String(20), nullable=False, default="Media", index=True)
    prazo_limite = db.Column(db.DateTime, index=True)
    solicitante = db.Column(db.String(100), nullable=False, index=True)
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    atualizado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    documento_tipo = db.Column(db.String(10), nullable=False, index=True)  # OC | NF
    documento_numero = db.Column(db.String(60), nullable=False, index=True)
    numero_oc = db.Column(db.String(60), index=True)
    numero_nf = db.Column(db.String(60), index=True)
    orcamento = db.Column(db.String(80), index=True)
    origem_documento = db.Column(db.String(20), nullable=False, default="Manual")
    parceiro_tipo = db.Column(db.String(20), nullable=False)  # Fornecedor | Cliente
    parceiro_codigo = db.Column(db.String(50), index=True)
    parceiro_nome = db.Column(db.String(160), nullable=False, index=True)
    parceiro_razao_social = db.Column(db.String(220))
    parceiro_documento = db.Column(db.String(20), index=True)
    contato = db.Column(db.String(120))
    telefone = db.Column(db.String(40))
    email = db.Column(db.String(160))
    logradouro = db.Column(db.String(180), nullable=False)
    numero = db.Column(db.String(30))
    complemento = db.Column(db.String(80))
    bairro = db.Column(db.String(80))
    cidade = db.Column(db.String(80), nullable=False, index=True)
    uf = db.Column(db.String(2), nullable=False, index=True)
    cep = db.Column(db.String(10))
    observacoes_endereco = db.Column(db.String(500))
    observacoes_solicitante = db.Column(db.String(500))
    observacoes_logistica = db.Column(db.String(500))
    veiculo_id = db.Column(db.Integer, db.ForeignKey("agendamento_veiculo.id"), index=True)
    motorista_id = db.Column(db.Integer, db.ForeignKey("agendamento_motorista.id"), index=True)
    motorista_nome = db.Column(db.String(160), index=True)
    data_hora_saida_prevista = db.Column(db.DateTime, index=True)
    data_hora_retorno_prevista = db.Column(db.DateTime)
    data_hora_saida_real = db.Column(db.DateTime)
    data_hora_retorno_real = db.Column(db.DateTime)
    origem_latitude = db.Column(db.Float)
    origem_longitude = db.Column(db.Float)
    destino_latitude = db.Column(db.Float)
    destino_longitude = db.Column(db.Float)
    km_estimado = db.Column(db.Float)
    km_estimado_retorno = db.Column(db.Float)
    alocado_por = db.Column(db.String(100))
    alocado_em = db.Column(db.DateTime)
    concluido_por = db.Column(db.String(100))
    concluido_em = db.Column(db.DateTime)
    cancelado_por = db.Column(db.String(100))
    cancelado_em = db.Column(db.DateTime)
    motivo_cancelamento = db.Column(db.String(500))
    data_desejada = db.Column(db.DateTime, index=True)
    cancelamento_pendente = db.Column(db.Boolean, nullable=False, default=False)
    cancelamento_solicitado_por = db.Column(db.String(100))
    cancelamento_motivo_pendente = db.Column(db.String(500))
    departamento_solicitante = db.Column(db.String(50), index=True)  # COMPRAS, ASSISTÊNCIA TÉCNICA, ENGENHARIA/PCP, LOGÍSTICA, FACILITIES
    tempo_estimado_min = db.Column(db.Integer)
    qtd_itens = db.Column(db.Integer, nullable=False, default=0)
    qtd_volumes = db.Column(db.Float, nullable=False, default=0.0)
    resumo_itens = db.Column(db.String(100), nullable=False, default="0 itens / 0 volumes")
    payload_origem = db.Column(db.Text)


class AgendamentoSolicitacaoItem(db.Model):
    __tablename__ = "agendamento_solicitacao_item"

    id = db.Column(db.Integer, primary_key=True)
    solicitacao_id = db.Column(
        db.Integer,
        db.ForeignKey("agendamento_solicitacao.id"),
        nullable=False,
        index=True,
    )
    sequencia = db.Column(db.Integer, nullable=False, default=1)
    codigo_item = db.Column(db.String(60), index=True)
    descricao = db.Column(db.String(255), nullable=False)
    quantidade = db.Column(db.Float, nullable=False, default=0.0)
    unidade = db.Column(db.String(20))
    volumes = db.Column(db.Float, nullable=False, default=0.0)
    observacoes = db.Column(db.String(500))


class AgendamentoSolicitacaoHistorico(db.Model):
    __tablename__ = "agendamento_solicitacao_historico"

    id = db.Column(db.Integer, primary_key=True)
    solicitacao_id = db.Column(
        db.Integer,
        db.ForeignKey("agendamento_solicitacao.id"),
        nullable=False,
        index=True,
    )
    evento = db.Column(db.String(40), nullable=False, index=True)
    status_anterior = db.Column(db.String(20))
    status_novo = db.Column(db.String(20))
    usuario = db.Column(db.String(100), nullable=False, index=True)
    detalhe = db.Column(db.String(500))
    payload_json = db.Column(db.Text)
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)


# ============================================================================
# VIAGENS - rastreamento consolidado por viagem (paradas, GPS, eventos)
# ============================================================================

class Viagem(db.Model):
    __tablename__ = "viagem"

    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(30), unique=True, index=True)  # VG-2026-0001
    veiculo_id = db.Column(db.Integer, db.ForeignKey("agendamento_veiculo.id"), nullable=False, index=True)
    motorista_id = db.Column(db.Integer, db.ForeignKey("agendamento_motorista.id"), index=True)
    motorista_nome = db.Column(db.String(160))
    tipo = db.Column(db.String(20), nullable=False, default="MISTA", index=True)  # COLETA|ENTREGA|MISTA|ALEATORIA
    status = db.Column(db.String(20), nullable=False, default="Planejada", index=True)  # Planejada|EmAndamento|Concluida|Cancelada
    titulo = db.Column(db.String(200))
    observacao = db.Column(db.String(600))
    # Previsão
    saida_prevista = db.Column(db.DateTime, index=True)
    retorno_previsto = db.Column(db.DateTime)
    km_previsto = db.Column(db.Float)
    # Execução
    saida_real = db.Column(db.DateTime, index=True)
    retorno_real = db.Column(db.DateTime, index=True)
    km_inicial = db.Column(db.Integer)
    km_final = db.Column(db.Integer)
    # Origem/Destino resumidos
    origem_label = db.Column(db.String(200))
    origem_lat = db.Column(db.Float)
    origem_lng = db.Column(db.Float)
    destino_label = db.Column(db.String(200))
    destino_lat = db.Column(db.Float)
    destino_lng = db.Column(db.Float)
    # Totais (calculados ao concluir)
    km_percorrido = db.Column(db.Float, default=0)
    total_litros = db.Column(db.Float, default=0)
    total_gasto = db.Column(db.Float, default=0)
    tempo_total_min = db.Column(db.Integer, default=0)
    # Auditoria
    criado_por = db.Column(db.String(100))
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    atualizado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    iniciado_por = db.Column(db.String(100))
    concluido_por = db.Column(db.String(100))
    cancelado_por = db.Column(db.String(100))
    motivo_cancelamento = db.Column(db.String(500))
    # Liberacao para motorista (gate do gestor)
    liberada = db.Column(db.Boolean, default=False, nullable=False, index=True)
    liberada_em = db.Column(db.DateTime)
    liberada_por = db.Column(db.String(100))
    destino_unico = db.Column(db.Boolean, default=False, nullable=False)
    # Viagem avulsa: veiculo sai sem solicitacoes/paradas, apenas com o funcionario responsavel
    avulsa = db.Column(db.Boolean, default=False, nullable=False, index=True)
    funcionario_responsavel = db.Column(db.String(160))


class ViagemParada(db.Model):
    """Paradas da viagem - cada parada pode ser livre ou atrelada a uma solicitacao."""
    __tablename__ = "viagem_parada"

    id = db.Column(db.Integer, primary_key=True)
    viagem_id = db.Column(db.Integer, db.ForeignKey("viagem.id"), nullable=False, index=True)
    sequencia = db.Column(db.Integer, nullable=False, default=1)
    solicitacao_id = db.Column(db.Integer, db.ForeignKey("agendamento_solicitacao.id"), index=True)
    tipo = db.Column(db.String(20), nullable=False, default="ENTREGA")  # COLETA|ENTREGA|PARADA|ABASTECIMENTO|REFEICAO
    parceiro_nome = db.Column(db.String(200))
    endereco = db.Column(db.String(400))
    cidade = db.Column(db.String(100))
    uf = db.Column(db.String(2))
    latitude = db.Column(db.Float)
    longitude = db.Column(db.Float)
    previsao_chegada = db.Column(db.DateTime)
    chegada_real = db.Column(db.DateTime)
    saida_real = db.Column(db.DateTime)
    status = db.Column(db.String(20), nullable=False, default="Pendente", index=True)  # Pendente|EmAndamento|Concluida|Nao_realizada|Cancelada
    resultado = db.Column(db.String(30))  # Entregue|Coletado|Recusado|AusenciaRecebedor|Outros
    observacao = db.Column(db.String(500))
    assinatura_path = db.Column(db.String(400))  # foto/assinatura digital
    foto_paths = db.Column(db.Text)  # json lista
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)


class ViagemPosicao(db.Model):
    """Breadcrumb GPS - ponto de posicionamento registrado durante a viagem."""
    __tablename__ = "viagem_posicao"

    id = db.Column(db.Integer, primary_key=True)
    viagem_id = db.Column(db.Integer, db.ForeignKey("viagem.id"), nullable=False, index=True)
    latitude = db.Column(db.Float, nullable=False)
    longitude = db.Column(db.Float, nullable=False)
    velocidade_kmh = db.Column(db.Float)
    rumo = db.Column(db.Float)  # graus (0-360)
    precisao_m = db.Column(db.Float)
    bateria_pct = db.Column(db.Integer)
    registrado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    origem = db.Column(db.String(20), default="manual")  # manual|gps|locartrack|motorista_app


class ViagemEvento(db.Model):
    """Timeline de eventos da viagem (inicio, chegada, abastecimento, ocorrencia, foto)."""
    __tablename__ = "viagem_evento"

    id = db.Column(db.Integer, primary_key=True)
    viagem_id = db.Column(db.Integer, db.ForeignKey("viagem.id"), nullable=False, index=True)
    parada_id = db.Column(db.Integer, db.ForeignKey("viagem_parada.id"), index=True)
    tipo = db.Column(db.String(30), nullable=False, index=True)  # INICIO|FIM|CHEGADA|SAIDA_PARADA|ABASTECIMENTO|OCORRENCIA|FOTO|PARADA_EXTRA|OBSERVACAO|CHECKLIST
    titulo = db.Column(db.String(200), nullable=False)
    descricao = db.Column(db.String(800))
    latitude = db.Column(db.Float)
    longitude = db.Column(db.Float)
    km = db.Column(db.Integer)
    foto_path = db.Column(db.String(400))
    severidade = db.Column(db.String(20), default="info")  # info|warning|danger|success
    registrado_por = db.Column(db.String(100))
    registrado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)


# ============================================================================
# GESTAO DE FROTA - documentos, manutencao, abastecimento, multas, checklist
# ============================================================================

class FrotaDocumento(db.Model):
    """Documentos do veiculo (CRLV, seguro, licenciamento) ou motorista (CNH)."""
    __tablename__ = "frota_documento"

    id = db.Column(db.Integer, primary_key=True)
    # Exatamente um dos dois deve estar preenchido
    veiculo_id = db.Column(db.Integer, db.ForeignKey("agendamento_veiculo.id"), index=True)
    motorista_id = db.Column(db.Integer, db.ForeignKey("agendamento_motorista.id"), index=True)
    tipo = db.Column(db.String(40), nullable=False, index=True)  # CRLV|SEGURO|IPVA|LICENCIAMENTO|CNH|OUTRO
    numero = db.Column(db.String(80))
    emitido_em = db.Column(db.Date)
    vencimento = db.Column(db.Date, index=True)
    observacao = db.Column(db.String(500))
    anexo_path = db.Column(db.String(400))
    criado_por = db.Column(db.String(100))
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    atualizado_em = db.Column(db.DateTime, default=agora_br, nullable=False)


class FrotaManutencao(db.Model):
    """Registro de manutencao (preventiva/corretiva) com alerta de proxima."""
    __tablename__ = "frota_manutencao"

    id = db.Column(db.Integer, primary_key=True)
    veiculo_id = db.Column(db.Integer, db.ForeignKey("agendamento_veiculo.id"), nullable=False, index=True)
    tipo = db.Column(db.String(40), nullable=False, index=True)  # PREVENTIVA|CORRETIVA|REVISAO|TROCA_OLEO|PNEUS|FREIOS|OUTRO
    data = db.Column(db.Date, nullable=False, index=True)
    km_atual = db.Column(db.Integer)
    custo = db.Column(db.Float, default=0)
    fornecedor = db.Column(db.String(160))
    nota_fiscal = db.Column(db.String(80))
    descricao = db.Column(db.String(500), nullable=False)
    # Alerta de proxima manutencao
    proxima_data = db.Column(db.Date, index=True)
    proxima_km = db.Column(db.Integer)
    status = db.Column(db.String(20), nullable=False, default="Realizada", index=True)  # Realizada|Agendada|Cancelada
    anexo_path = db.Column(db.String(400))
    criado_por = db.Column(db.String(100))
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)


class FrotaAbastecimento(db.Model):
    """Registro de abastecimento para calcular consumo medio (km/l) e custo/km."""
    __tablename__ = "frota_abastecimento"

    id = db.Column(db.Integer, primary_key=True)
    veiculo_id = db.Column(db.Integer, db.ForeignKey("agendamento_veiculo.id"), nullable=False, index=True)
    motorista_id = db.Column(db.Integer, db.ForeignKey("agendamento_motorista.id"), index=True)
    viagem_id = db.Column(db.Integer, db.ForeignKey("viagem.id"), index=True)
    data = db.Column(db.DateTime, nullable=False, index=True)
    km_atual = db.Column(db.Integer, nullable=False)
    litros = db.Column(db.Float, nullable=False)
    valor_litro = db.Column(db.Float, nullable=False, default=0)
    valor_total = db.Column(db.Float, nullable=False, default=0)
    combustivel = db.Column(db.String(20), default="Diesel")  # Diesel|Gasolina|Etanol|Flex
    posto = db.Column(db.String(160))
    tanque_cheio = db.Column(db.Boolean, nullable=False, default=True)
    observacao = db.Column(db.String(400))
    criado_por = db.Column(db.String(100))
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    # Preenchidos quando o abastecimento vem do XML da NFC-e do posto. A chave
    # é o que liga a NFC-e à NF-e semanal (FrotaFaturaCombustivel).
    chave_nfce = db.Column(db.String(44), index=True)
    numero_nfce = db.Column(db.String(20))
    placa_nota = db.Column(db.String(12))
    operador = db.Column(db.String(120))
    xml_nfce = db.Column(db.LargeBinary().with_variant(LONGBLOB, "mysql"))


class FrotaFaturaCombustivel(db.Model):
    """NF-e semanal do posto (CFOP 5929) que fatura as NFC-e da semana.

    As NFC-e cobertas vêm do NFref do próprio XML. Enquanto aberta, conferência
    (o que falta lançar, diferença de valor) e rateio por departamento são
    calculados na hora: lançar uma NFC-e atrasada corrige a fatura sozinho.
    Ao fechar, os dois ficam congelados em fechamento_json.
    """
    __tablename__ = "frota_fatura_combustivel"

    id = db.Column(db.Integer, primary_key=True)
    chave = db.Column(db.String(44), nullable=False, unique=True, index=True)
    numero = db.Column(db.String(20), nullable=False)
    serie = db.Column(db.String(5))
    emitida_em = db.Column(db.DateTime, nullable=False, index=True)
    cnpj_emitente = db.Column(db.String(14), index=True)
    emitente_nome = db.Column(db.String(160))
    valor_total = db.Column(db.Float, nullable=False, default=0)
    litros_total = db.Column(db.Float, nullable=False, default=0)
    chaves_referenciadas = db.Column(db.Text, nullable=False, default="[]")  # json
    xml = db.Column(db.LargeBinary().with_variant(LONGBLOB, "mysql"))
    criado_por = db.Column(db.String(100))
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    # Fechar congela conferência e rateio (json): depois disso editar viagem ou
    # lançar NFC-e não muda mais o que já foi passado ao financeiro.
    fechada_em = db.Column(db.DateTime, index=True)
    fechada_por = db.Column(db.String(100))
    fechamento_json = db.Column(db.Text)
    # Desde 11/12/2026 (reforma tributária) o posto emite uma NF-e por
    # abastecimento, sem NF-e semanal. O fechamento vira um período escolhido
    # no Sync: sem XML, chave "PERIODO...", e as notas são as NF-e de
    # abastecimento emitidas no período (calculadas enquanto aberto).
    periodo_inicio = db.Column(db.Date)
    periodo_fim = db.Column(db.Date)


class FrotaCompraPosto(db.Model):
    """NFC-e do posto que NÃO é abastecimento (ex.: óleo lubrificante para uma
    máquina). Entra na conferência da NF-e semanal como as outras NFC-e, mas no
    rateio vai inteira para o departamento escolhido, sem passar por km.
    Enquanto não tiver departamento, a NF-e que a fatura não fecha."""
    __tablename__ = "frota_compra_posto"

    id = db.Column(db.Integer, primary_key=True)
    chave_nfce = db.Column(db.String(44), nullable=False, unique=True, index=True)
    numero_nfce = db.Column(db.String(20))
    data = db.Column(db.DateTime, nullable=False, index=True)
    descricao = db.Column(db.String(400))
    valor_total = db.Column(db.Float, nullable=False, default=0)
    posto = db.Column(db.String(160))
    departamento = db.Column(db.String(50), index=True)
    departamento_por = db.Column(db.String(100))
    xml_nfce = db.Column(db.LargeBinary().with_variant(LONGBLOB, "mysql"))
    criado_por = db.Column(db.String(100))
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)


class FrotaMulta(db.Model):
    """Multa/infracao de transito."""
    __tablename__ = "frota_multa"

    id = db.Column(db.Integer, primary_key=True)
    veiculo_id = db.Column(db.Integer, db.ForeignKey("agendamento_veiculo.id"), nullable=False, index=True)
    motorista_id = db.Column(db.Integer, db.ForeignKey("agendamento_motorista.id"), index=True)
    auto_infracao = db.Column(db.String(80), index=True)
    data_infracao = db.Column(db.DateTime, nullable=False, index=True)
    local = db.Column(db.String(300))
    descricao = db.Column(db.String(500), nullable=False)
    valor = db.Column(db.Float, nullable=False, default=0)
    pontos = db.Column(db.Integer, nullable=False, default=0)
    gravidade = db.Column(db.String(20))  # Leve|Media|Grave|Gravissima
    vencimento = db.Column(db.Date, index=True)
    status = db.Column(db.String(20), nullable=False, default="Pendente", index=True)  # Pendente|Paga|Recorrida|Cancelada
    anexo_path = db.Column(db.String(400))
    observacao = db.Column(db.String(400))
    criado_por = db.Column(db.String(100))
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)


class FrotaChecklistDiario(db.Model):
    """Checklist de saida (pneus, farol, freio, documentos, etc.)."""
    __tablename__ = "frota_checklist_diario"

    id = db.Column(db.Integer, primary_key=True)
    veiculo_id = db.Column(db.Integer, db.ForeignKey("agendamento_veiculo.id"), nullable=False, index=True)
    motorista_id = db.Column(db.Integer, db.ForeignKey("agendamento_motorista.id"), index=True)
    viagem_id = db.Column(db.Integer, db.ForeignKey("viagem.id"), index=True)
    data = db.Column(db.DateTime, nullable=False, default=agora_br, index=True)
    km_atual = db.Column(db.Integer)
    itens_json = db.Column(db.Text, nullable=False)  # [{"item":"Pneus","status":"OK"|"ATENCAO"|"NAO_OK","obs":""}, ...]
    status_geral = db.Column(db.String(20), nullable=False, default="OK", index=True)  # OK|ATENCAO|BLOQUEADO
    observacao = db.Column(db.String(500))
    foto_paths = db.Column(db.Text)  # lista json de paths
    criado_por = db.Column(db.String(100))
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)


class ViagemRetiradaVeiculo(db.Model):
    """Termo de retirada de veículo por funcionário que não é motorista.

    Fluxo: a Central gera o termo com os dados da retirada e as cláusulas,
    imprime, liberador e solicitante assinam no papel e a foto/PDF assinado
    volta para cá. A devolução é preenchida à mão no papel: o arquivo
    assinado é o registro. "Assinado" se calcula pela presença do arquivo.
    """
    __tablename__ = "viagem_retirada_veiculo"

    id = db.Column(db.Integer, primary_key=True)
    veiculo_id = db.Column(db.Integer, db.ForeignKey("agendamento_veiculo.id"), nullable=False, index=True)
    retirado_por = db.Column(db.String(160), nullable=False, index=True)
    retirada_em = db.Column(db.DateTime, nullable=False, index=True)
    km_retirada = db.Column(db.Integer, nullable=False)
    local = db.Column(db.String(200), nullable=False)
    liberado_por = db.Column(db.String(160), nullable=False)
    criado_por = db.Column(db.String(100))
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    assinado_arquivo = db.Column(db.LargeBinary().with_variant(LONGBLOB, "mysql"))
    assinado_nome = db.Column(db.String(200))
    assinado_mime = db.Column(db.String(100))
    assinado_em = db.Column(db.DateTime)
    assinado_por = db.Column(db.String(100))


# ============================================================================
# MODELOS WMS - WAREHOUSE MANAGEMENT SYSTEM
# ============================================================================

class RecebimentoEnderecamento(db.Model):
    """Uma tarefa por item conferido; a confirmação no GRV é independente da NF."""
    id = db.Column(db.Integer, primary_key=True)
    item_nota_id = db.Column(db.Integer, db.ForeignKey("item_nota.id"), unique=True, nullable=False)
    sku = db.Column(db.String(80), nullable=False, index=True)
    quantidade = db.Column(db.Float, nullable=False)
    versao_leitura = db.Column(db.Integer, nullable=False, default=1)
    unidade = db.Column(db.String(20))
    status = db.Column(db.String(40), nullable=False, default="Pendente", index=True)
    criado_em = db.Column(db.DateTime, nullable=False, default=agora_br)
    criado_por = db.Column(db.String(100), nullable=False)
    concluido_em = db.Column(db.DateTime)
    alocacoes = db.Column(db.JSON)
    motivo = db.Column(db.String(30))
    justificativa = db.Column(db.String(500))
    confirmado_por = db.Column(db.String(100))
    enderecos_antes = db.Column(db.JSON)
    enderecos_enviados = db.Column(db.Text)
    erro = db.Column(db.Text)
    executando_em = db.Column(db.DateTime)
    item = db.relationship("ItemNota")


class RecebimentoEnderecamentoTrava(db.Model):
    sku = db.Column(db.String(80), primary_key=True)
    token = db.Column(db.String(36))
    expira_em = db.Column(db.DateTime)


class RecebimentoEnderecamentoEvento(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    tarefa_id = db.Column(db.Integer, db.ForeignKey("recebimento_enderecamento.id"), nullable=False, index=True)
    tipo = db.Column(db.String(40), nullable=False)
    usuario = db.Column(db.String(100), nullable=False)
    criado_em = db.Column(db.DateTime, nullable=False, default=agora_br)
    detalhes = db.Column(db.JSON)


class EnderecoSaldo(db.Model):
    """Saldo físico do Sync; não representa o saldo agregado do ERP."""
    id = db.Column(db.Integer, primary_key=True)
    sku = db.Column(db.String(80), nullable=False, index=True)
    endereco = db.Column(db.String(80), nullable=False, index=True)
    unidade = db.Column(db.String(20), nullable=False)
    quantidade = db.Column(db.Numeric(18, 6), nullable=False, default=0)
    conferido = db.Column(db.Boolean, nullable=False, default=False)
    atualizado_em = db.Column(db.DateTime, nullable=False, default=agora_br)
    __table_args__ = (db.UniqueConstraint('sku', 'endereco', name='uq_endereco_saldo'),)


class EnderecoMovimento(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    chave = db.Column(db.String(100), nullable=False, unique=True)
    sku = db.Column(db.String(80), nullable=False, index=True)
    unidade = db.Column(db.String(20), nullable=False)
    tipo = db.Column(db.String(30), nullable=False)
    origem = db.Column(db.String(80))
    destino = db.Column(db.String(80))
    quantidade = db.Column(db.Numeric(18, 6), nullable=False)
    usuario = db.Column(db.String(100), nullable=False)
    motivo = db.Column(db.String(500))
    detalhes = db.Column(db.JSON)
    criado_em = db.Column(db.DateTime, nullable=False, default=agora_br, index=True)
    sincronizado_em = db.Column(db.DateTime)
    erro = db.Column(db.String(500))


class LocalizacaoArmazem(db.Model):
    """Localização física no armazém (Rua-Prédio-Nível-Apartamento)"""
    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(80), unique=True, nullable=False, index=True)  # Ex: R1-PD1-N2-AP03
    deposito_id = db.Column(db.Integer, db.ForeignKey("deposito_wms.id"), index=True)
    rua = db.Column(db.String(30), index=True)
    predio = db.Column(db.String(30), index=True)
    nivel = db.Column(db.String(30), index=True)
    apartamento = db.Column(db.String(30), index=True)
    corredor = db.Column(db.String(10), nullable=False)  # Ex: C1
    prateleira = db.Column(db.String(10), nullable=False)  # Ex: P1
    posicao = db.Column(db.String(10), nullable=False)  # Ex: 1
    capacidade_maxima = db.Column(db.Float, nullable=False, default=100.0)  # kg ou unidades
    capacidade_atual = db.Column(db.Float, nullable=False, default=0.0)
    ativo = db.Column(db.Boolean, nullable=False, default=True)
    data_criacao = db.Column(db.DateTime, default=agora_br, nullable=False)


class ItemWMS(db.Model):
    """Rastreamento de itens no armazém (liga item de nota com localização)"""
    id = db.Column(db.Integer, primary_key=True)
    numero_nota = db.Column(db.String(20), index=True, nullable=False)
    chave_acesso = db.Column(db.String(44))
    fornecedor = db.Column(db.String(100))
    codigo_item = db.Column(db.String(50), nullable=False, index=True)
    descricao = db.Column(db.String(200))
    qtd_recebida = db.Column(db.Float, nullable=False)
    qtd_atual = db.Column(db.Float, nullable=False)
    unidade = db.Column(db.String(20))
    lote = db.Column(db.String(50))
    data_validade = db.Column(db.Date)
    codigo_grv = db.Column(db.String(80), index=True)
    ordem_servico = db.Column(db.String(80), index=True)
    ordem_compra = db.Column(db.String(80), index=True)
    unidade_logistica_id = db.Column(db.Integer, db.ForeignKey("wms_unidade_logistica.id"), index=True)
    status_estoque = db.Column(db.String(30), nullable=False, default="Disponivel", index=True)  # Disponivel|Bloqueado|Quarentena|Avaria|Qualidade
    localizacao_id = db.Column(db.Integer, db.ForeignKey("localizacao_armazem.id"), index=True)
    usuario_armazenamento = db.Column(db.String(100))
    data_armazenamento = db.Column(db.DateTime)
    status = db.Column(db.String(20), nullable=False, default="Armazenado", index=True)  # Armazenado|Separado|Enviado
    deposito_id = db.Column(db.Integer, db.ForeignKey("deposito_wms.id"), index=True)  # DEP 01, 02, 03, CLIENTE, TERCEIROS
    origem_estoque_inicial = db.Column(db.Boolean, nullable=False, default=False, index=True)
    ativo = db.Column(db.Boolean, nullable=False, default=True)
    data_criacao = db.Column(db.DateTime, default=agora_br, nullable=False)


class MovimentacaoWMS(db.Model):
    """Log de movimentações de itens no armazém (rastreabilidade completa)"""
    id = db.Column(db.Integer, primary_key=True)
    item_wms_id = db.Column(db.Integer, db.ForeignKey("item_wms.id"), nullable=False, index=True)
    numero_nota = db.Column(db.String(20), index=True, nullable=False)
    tipo_movimentacao = db.Column(db.String(30), nullable=False)  # Armazenamento|Reposicionamento|Separacao|Devolucao
    localizacao_origem_id = db.Column(db.Integer, db.ForeignKey("localizacao_armazem.id"))
    localizacao_destino_id = db.Column(db.Integer, db.ForeignKey("localizacao_armazem.id"))
    qtd_movimentada = db.Column(db.Float, nullable=False)
    motivo = db.Column(db.String(300))
    usuario = db.Column(db.String(100), nullable=False)
    data_movimentacao = db.Column(db.DateTime, default=agora_br, nullable=False)


class EstoqueWMS(db.Model):
    """Consolidação de estoque por localização e SKU (para relatórios rápidos)"""
    id = db.Column(db.Integer, primary_key=True)
    codigo_item = db.Column(db.String(50), nullable=False, index=True)
    localizacao_id = db.Column(db.Integer, db.ForeignKey("localizacao_armazem.id"), nullable=False, index=True)
    qtd_total = db.Column(db.Float, nullable=False, default=0.0)
    qtd_separada = db.Column(db.Float, nullable=False, default=0.0)  # Reservada para separação/despacho
    qtd_bloqueada = db.Column(db.Float, nullable=False, default=0.0)  # Quarentena, avaria, qualidade
    data_atualizacao = db.Column(db.DateTime, default=agora_br, nullable=False, onupdate=agora_br)
    __table_args__ = (db.UniqueConstraint("codigo_item", "localizacao_id", name="_sku_localizacao_uc"),)


class WMSUnidadeLogistica(db.Model):
    """Unidade logistica rastreavel: pallet, caixa, gaiola ou volume interno."""
    __tablename__ = "wms_unidade_logistica"

    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(80), nullable=False, unique=True, index=True)
    tipo = db.Column(db.String(20), nullable=False, default="PALLET", index=True)  # PALLET|CAIXA|GAIOLA|VOLUME
    status = db.Column(db.String(20), nullable=False, default="Aberta", index=True)  # Aberta|Fechada|Movimentando|Concluida|Cancelada
    deposito_id = db.Column(db.Integer, db.ForeignKey("deposito_wms.id"), index=True)
    localizacao_id = db.Column(db.Integer, db.ForeignKey("localizacao_armazem.id"), index=True)
    observacao = db.Column(db.String(400))
    criado_por = db.Column(db.String(100))
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    fechado_em = db.Column(db.DateTime)


class WMSTarefaOperacional(db.Model):
    """Tarefa guiada para coletor WMS (enderecamento, movimentacao, inventario, separacao)."""
    __tablename__ = "wms_tarefa_operacional"

    id = db.Column(db.Integer, primary_key=True)
    tipo = db.Column(db.String(30), nullable=False, index=True)  # ENDERECAMENTO|MOVIMENTACAO|INVENTARIO|SEPARACAO
    status = db.Column(db.String(20), nullable=False, default="PENDENTE", index=True)  # PENDENTE|EM_EXECUCAO|CONCLUIDA|CANCELADA
    item_wms_id = db.Column(db.Integer, db.ForeignKey("item_wms.id"), index=True)
    localizacao_origem_id = db.Column(db.Integer, db.ForeignKey("localizacao_armazem.id"), index=True)
    localizacao_destino_id = db.Column(db.Integer, db.ForeignKey("localizacao_armazem.id"), index=True)
    qtd_planejada = db.Column(db.Float)
    qtd_executada = db.Column(db.Float)
    prioridade = db.Column(db.String(10), nullable=False, default="MEDIA", index=True)  # BAIXA|MEDIA|ALTA|CRITICA
    atribuido_para = db.Column(db.String(100), index=True)
    criado_por = db.Column(db.String(100))
    iniciado_por = db.Column(db.String(100))
    concluido_por = db.Column(db.String(100))
    observacao = db.Column(db.String(500))
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    iniciado_em = db.Column(db.DateTime)
    concluido_em = db.Column(db.DateTime)


class WMSInventarioCiclico(db.Model):
    """Contagem ciclica operacional por SKU/local."""
    __tablename__ = "wms_inventario_ciclico"

    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(80), nullable=False, unique=True, index=True)
    status = db.Column(db.String(20), nullable=False, default="Aberto", index=True)  # Aberto|Contado|Aprovado|Rejeitado|Cancelado
    localizacao_id = db.Column(db.Integer, db.ForeignKey("localizacao_armazem.id"), nullable=False, index=True)
    codigo_item = db.Column(db.String(50), nullable=False, index=True)
    qtd_sistema = db.Column(db.Float, nullable=False, default=0.0)
    qtd_contada = db.Column(db.Float)
    diferenca = db.Column(db.Float)
    tarefa_id = db.Column(db.Integer, db.ForeignKey("wms_tarefa_operacional.id"), index=True)
    criado_por = db.Column(db.String(100))
    contado_por = db.Column(db.String(100))
    aprovado_por = db.Column(db.String(100))
    motivo = db.Column(db.String(400))
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    contado_em = db.Column(db.DateTime)
    aprovado_em = db.Column(db.DateTime)


# Motivo da contagem, escolhido por quem conta (obrigatorio desde 08/10/2026;
# contagens anteriores ficam sem). As opcoes sao as MESMAS do "Tipo de
# Ajuste" do FORM-08.52 (RELATORIO_AJUSTE_TIPOS, mais abaixo): o relatorio ja'
# abre com o tipo igual ao motivo da contagem. Em qualquer motivo, so' abre
# ajuste quando a quantidade difere do GRV (desde 14/10/2026).
INVENTARIO_MOTIVO_SO_DIVERGENCIA = "Item sem Saldo"
INVENTARIO_MOTIVOS = [
    "Inventário Cíclico",
    "Inventário Geral",
    INVENTARIO_MOTIVO_SO_DIVERGENCIA,
    "Transferência de Código",
    "Outros",
]


class LogisticaInventarioInicial(db.Model):
    """Inventario inicial simplificado da operacao de Logistica."""

    __tablename__ = "logistica_inventario_inicial"

    id = db.Column(db.Integer, primary_key=True)
    local_codigo = db.Column(db.String(120), nullable=False, index=True)
    codigo_produto = db.Column(db.String(120), nullable=False, index=True)
    unidade_medida = db.Column(db.String(20), nullable=False, default="UN")
    quantidade = db.Column(db.Float, nullable=False, default=0)
    lote = db.Column(db.String(120))
    observacao = db.Column(db.String(800))
    motivo = db.Column(db.String(60))  # um de INVENTARIO_MOTIVOS
    criado_por = db.Column(db.String(100), nullable=False, index=True)
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    atualizado_em = db.Column(db.DateTime, default=agora_br, nullable=False)

    # Snapshot do saldo do GRV consultado no exato momento da contagem (logo
    # apos salvar o registro) - null se o codigo nao existe no GRV ou se a
    # API estava fora do ar naquele momento. Usado pela tela de consulta
    # (Inventario Realizado) em vez de uma consulta em tempo real, pra nao
    # mostrar como "divergente" uma contagem que batia com o GRV na hora em
    # que foi feita mas o saldo mudou depois (movimentacao normal de estoque).
    qtde_grv_no_momento = db.Column(db.Float)
    grv_consultado_em = db.Column(db.DateTime)

    # Custo medio (tproduto.preco_custo, vindo do bridge do ERP) no mesmo
    # momento/mesma consulta acima - usado pra calcular o impacto financeiro (R$) de uma
    # divergencia na tela de Ajuste de Estoque.
    custo_medio_no_momento = db.Column(db.Float)

    # Item controlado por lote contado em mais de um lote na mesma contagem:
    # o detalhe fica aqui e `quantidade` e' a SOMA dos lotes (e' o total que
    # vai contra o GRV - a validacao e' so' pelo total). `lote` guarda os
    # nomes juntos, pras telas/exportacao que ja' mostram esse campo.
    lotes = db.relationship(
        "LogisticaInventarioLote",
        backref="contagem",
        cascade="all, delete-orphan",
        order_by="LogisticaInventarioLote.id",
    )


class LogisticaInventarioLote(db.Model):
    """Uma linha de lote de uma contagem do inventario (ver
    LogisticaInventarioInicial.lotes)."""

    __tablename__ = "logistica_inventario_lote"

    id = db.Column(db.Integer, primary_key=True)
    contagem_id = db.Column(
        db.Integer, db.ForeignKey("logistica_inventario_inicial.id"), nullable=False, index=True
    )
    lote = db.Column(db.String(120), nullable=False)
    quantidade = db.Column(db.Float, nullable=False)


class LogisticaInventarioAjuste(db.Model):
    """Fluxo de ajuste de estoque pra itens divergentes do Inventario
    (mesma ideia de workflow por status_modulo do modulo Comex):

    Modulo 01 (Contagem inicial) - LogisticaInventarioInicial, ja existente.
    Modulo 02 (Validacao) - criado AQUI automaticamente quando uma contagem
        e' comparada com o GRV e da divergente; o gestor confirma que a
        diferenca e' de verdade (ou descarta, se nao for) - so' isso, ainda
        NAO gera o relatorio formal.
    Modulo 03 (Relatorio) - itens ja confirmados como divergencia real,
        aguardando entrar num FORM-08.52 (Ajuste para Faturamento): o
        gestor seleciona varios de uma vez (checkbox), preenche o
        formulario uma unica vez pro lote inteiro e gera o PDF - so' ai'
        os itens vao pro Finance juntos (ver
        logistica_inventario_ajuste_service.gerar_relatorio_ajuste).
    Modulo 04 (Finance) - so tracking de status: confirma que o ajuste de
        estoque foi executado FORA do sync (direto no ERP) e libera pro Fiscal.
    Modulo 05 (Fiscal) - so tracking de status: confirma que a NF de ajuste
        foi emitida FORA do sync.

    qtde_contada/qtde_estoque_no_momento/diferenca/custo_medio sao um
    SNAPSHOT de quando a divergencia foi detectada - nao recalculados
    depois, pra o gestor sempre ver os mesmos numeros que geraram o alerta,
    mesmo que o saldo/custo do GRV mude enquanto o ajuste ainda esta em
    aberto."""

    __tablename__ = "logistica_inventario_ajuste"

    id = db.Column(db.Integer, primary_key=True)
    contagem_id = db.Column(db.Integer, db.ForeignKey("logistica_inventario_inicial.id"), nullable=True, index=True)
    codigo_produto = db.Column(db.String(120), nullable=False, index=True)
    # Descricao do produto (tproduto.nome no ERP) no momento da deteccao -
    # snapshot, como as quantidades: o FORM-08.52 e documento formal e nao
    # pode depender do ERP estar no ar pra sair completo.
    descricao_produto = db.Column(db.String(200))
    local_codigo = db.Column(db.String(120), nullable=False, index=True)
    unidade_medida = db.Column(db.String(20), nullable=False, default="UN")
    # Snapshot do motivo da contagem que abriu o ajuste (INVENTARIO_MOTIVOS).
    motivo_inventario = db.Column(db.String(60))

    qtde_contada = db.Column(db.Float, nullable=False)
    qtde_estoque_no_momento = db.Column(db.Float, nullable=False)
    diferenca = db.Column(db.Float, nullable=False)  # qtde_contada - qtde_estoque_no_momento

    # Custo medio (tproduto.preco_custo) no mesmo snapshot acima -
    # null se o GRV nao tinha custo pro codigo. diferenca * custo_medio =
    # impacto financeiro (R$) da divergencia, calculado na hora de exibir
    # (nao armazenado, pra nao duplicar dado derivado).
    custo_medio = db.Column(db.Float)

    status_modulo = db.Column(db.String(20), nullable=False, default="Validacao", index=True)  # Validacao|Relatorio|Finance|Fiscal|Concluido
    status_slug = db.Column(db.String(20), nullable=False, default="validacao", index=True)

    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)

    # ── Recontagem no dia da validacao ──────────────────────────────────
    # A validacao acontece dias depois da contagem, e nesse meio tempo o
    # item continua se movimentando. Recontar confirma que a apuracao
    # original estava certa: se o saldo sistemico e o fisico andaram JUNTOS,
    # a diferenca se mantem e o inventario do dia 01 estava correto.
    #   ex.: 01/07 -> sistemico 10, fisico 7, diferenca 3
    #        04/07 -> sistemico  8, fisico 5, diferenca 3  (confere)
    # Os campos do snapshot acima continuam intactos (historico do que
    # gerou o alerta); estes guardam o dia da validacao.
    recontagem_qtde = db.Column(db.Float)
    recontagem_estoque = db.Column(db.Float)
    recontagem_diferenca = db.Column(db.Float)
    recontagem_em = db.Column(db.DateTime)
    recontagem_por = db.Column(db.String(100))
    # True quando a diferenca NAO se manteve - nesse caso a confirmacao
    # exige justificativa explicita (ver confirmar_divergencia).
    recontagem_divergente = db.Column(db.Boolean, nullable=False, default=False)
    recontagem_justificativa = db.Column(db.String(500))

    # Valores "vigentes": o mais atual que se sabe do item. Quando houve
    # recontagem, e' ela que vale (relatorio/Finance usam o estoque mais
    # recente); sem recontagem, cai no snapshot original.
    @property
    def qtde_estoque_vigente(self) -> float:
        return self.recontagem_estoque if self.recontagem_em else self.qtde_estoque_no_momento

    @property
    def qtde_contada_vigente(self) -> float:
        return self.recontagem_qtde if self.recontagem_em else self.qtde_contada

    @property
    def diferenca_vigente(self) -> float:
        return self.recontagem_diferenca if self.recontagem_em else self.diferenca

    gestor_justificativa = db.Column(db.String(500))
    gestor_confirmado_em = db.Column(db.DateTime)
    gestor_confirmado_por = db.Column(db.String(100))

    # Perda (diferenca negativa) ja baixada no ERP por uma saida avulsa: o
    # item ainda sai no FORM-08.52, mas vai direto pra Concluido, sem
    # Financeiro/Fiscal - nao ha ajuste pra lancar. Marcado = numero preenchido.
    saida_avulsa_numero = db.Column(db.String(60))
    saida_avulsa_em = db.Column(db.DateTime)
    saida_avulsa_por = db.Column(db.String(100))

    # Contagem marcada como transferencia de deposito (pedido da Logistica em
    # 08/12/2026): o material contado esta' no deposito 1, mas o GRV o tem em
    # outro. O Sync so' registra; quem lanca a transferencia e' o Financeiro.
    # A quantidade e' a sobra contada, limitada ao saldo do outro deposito na
    # hora da contagem - o que passar disso e' divergencia normal.
    transf_deposito_codigo = db.Column(db.Integer)
    transf_deposito_nome = db.Column(db.String(120))
    transf_deposito_qtde = db.Column(db.Float)
    # Disponivel e Reservada do GRV na mesma consulta do Total vigente
    # (contagem, recontagem ou atualizacao de saldo). None quando nao deu pra
    # ler junto (PDF mostra "—").
    qtde_disponivel = db.Column(db.Float)
    qtde_reservada = db.Column(db.Float)

    @property
    def transf_qtde_vigente(self) -> float:
        """Recontagem pode diminuir a sobra: nunca transfere mais que ela."""
        if not self.transf_deposito_codigo:
            return 0.0
        return max(0.0, min(float(self.transf_deposito_qtde or 0), float(self.diferenca_vigente or 0)))

    # Imagem de apoio da justificativa (ex.: foto do material, da avaria,
    # da prateleira vazia) - guardada direto no banco, mesmo padrao do
    # ComexDocumento (sem Google Drive nem disco do servidor). Uma so' por
    # ajuste; anexada/trocada enquanto o item ainda esta em Validacao ou
    # Relatorio (ver logistica_inventario_ajuste_service).
    justificativa_imagem = db.Column(db.LargeBinary().with_variant(LONGBLOB, "mysql"))
    justificativa_imagem_mimetype = db.Column(db.String(120))
    justificativa_imagem_nome = db.Column(db.String(260))

    finance_concluido_em = db.Column(db.DateTime)
    finance_concluido_por = db.Column(db.String(100))
    finance_observacao = db.Column(db.String(500))
    # Numero do documento gerado no GRV ao lancar o ajuste no ERP - e' a
    # prova de que o ajuste foi executado, entao e' exigido pra concluir a
    # etapa Finance (ver concluir_finance). Normalmente um mesmo documento
    # cobre o lote inteiro do FORM-08.52.
    finance_documento_grv = db.Column(db.String(60))

    fiscal_concluido_em = db.Column(db.DateTime)
    fiscal_concluido_por = db.Column(db.String(100))
    fiscal_nf_numero = db.Column(db.String(60))

    relatorio_id = db.Column(
        db.Integer, db.ForeignKey("logistica_inventario_relatorio_ajuste.id"),
        nullable=True, index=True,
    )


# Opcoes fixas do formulario FORM-08.52 (Ajuste para Faturamento / Ajuste de
# Inventario) - mesmo texto/ordem do modelo em Excel usado ate hoje em
# papel (DOC_INVENT_2025_Rev_00), pra o PDF gerado bater com o documento
# que a empresa ja usa.
# "Transferência de Código" saiu em 08/12/2026 (pedido da Logistica); os
# formularios antigos com ele continuam saindo marcados (ver o PDF).
RELATORIO_AJUSTE_TIPOS = [
    "Inventário Cíclico",
    "Inventário Geral",
    "Item sem Saldo",
    "Transferência de Depósito",
    "Outros",
]
# Perdas e ganhos (antes so' havia perdas). "Erro de contagem" virou
# "Erro de contagem anterior" em 08/12/2026.
_MOTIVOS_PERDA = [
    "Perda por quebra/avaria",
    "Vencimento de produtos",
    "Furto/Extravio",
    "Consumo/baixa não registrada",
]
_MOTIVOS_GANHO = [
    "Entrada não registrada",
    "Devolução não Registrada",
    "Baixa indevida/em duplicidade",
]
_MOTIVOS_TRANSFERENCIA = [
    "Retorno de terceiro não registrado",
    "Material no depósito errado no GRV",
]
RELATORIO_AJUSTE_MOTIVOS = (
    _MOTIVOS_PERDA + _MOTIVOS_GANHO + ["Erro de contagem anterior"] + _MOTIVOS_TRANSFERENCIA + ["Outros"]
)
# O formulario so' oferece os motivos que fazem sentido pro Tipo escolhido.
RELATORIO_AJUSTE_MOTIVOS_POR_TIPO = {
    "Inventário Cíclico": _MOTIVOS_PERDA + _MOTIVOS_GANHO + ["Erro de contagem anterior", "Outros"],
    "Inventário Geral": _MOTIVOS_PERDA + _MOTIVOS_GANHO + ["Erro de contagem anterior", "Outros"],
    "Item sem Saldo": _MOTIVOS_GANHO + ["Outros"],
    "Transferência de Depósito": _MOTIVOS_TRANSFERENCIA + ["Outros"],
    "Outros": RELATORIO_AJUSTE_MOTIVOS,
}
RELATORIO_AJUSTE_DEPOSITO_TIPOS = [
    "Depósito - Principal",
    "Depósito - Em Poder de Terceiros (Fornecedor)",
    "Depósito - Em Produção (Produto)",
    "Depósito - Em Produção (Mão de Obra)",
    "Depósito - De Terceiros em Meu Poder (Cliente)",
]


class LogisticaInventarioRelatorioAjuste(db.Model):
    """Formulario FORM-08.52 ("Ajuste para Faturamento" / Formulario para
    Ajuste de Inventario) - documento formal gerado em PDF pra um LOTE de
    itens ja confirmados como divergencia real (Modulo 03 - Relatorio), no
    fluxo antes do Finance (ver
    logistica_inventario_ajuste_service.gerar_relatorio_ajuste).

    Tipo de Ajuste/Motivo do Ajuste/Deposito sao classificacoes do LOTE
    inteiro (mesmas caixinhas do formulario em papel). O MOTIVO DETALHADO
    (justificativa) e' por ITEM, nao generico - fica em
    LogisticaInventarioAjuste.gestor_justificativa de cada ajuste
    vinculado, pre-carregado da justificativa dada na aprovacao (Modulo
    02) e editavel na hora de gerar o relatorio.

    numero_documento segue mes+ano+sequencial (ex.: "09/2026-001") -
    sequencial reinicia a cada mes/ano (ver _proximo_numero_documento)."""

    __tablename__ = "logistica_inventario_relatorio_ajuste"

    id = db.Column(db.Integer, primary_key=True)

    mes_referencia = db.Column(db.Integer, nullable=False)
    ano_referencia = db.Column(db.Integer, nullable=False)
    sequencial = db.Column(db.Integer, nullable=False)
    numero_documento = db.Column(db.String(20), nullable=False, unique=True, index=True)

    tipo_ajuste = db.Column(db.String(60), nullable=False)
    tipo_ajuste_detalhe = db.Column(db.String(300))  # obrigatorio quando tipo_ajuste == "Outros"

    motivo_ajuste = db.Column(db.String(60), nullable=False)
    # Observacao GERAL/opcional do lote - o motivo de verdade fica por item
    # (ver LogisticaInventarioAjuste.gestor_justificativa), nao aqui.
    motivo_ajuste_detalhe = db.Column(db.Text, nullable=False, default="")

    deposito_tipo = db.Column(db.String(80), nullable=False)
    deposito_local = db.Column(db.String(200))

    responsavel = db.Column(db.String(100))
    solicitante = db.Column(db.String(100))
    depto = db.Column(db.String(100))

    observacoes_ajuste = db.Column(db.Text)
    observacoes_itens = db.Column(db.Text)

    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    criado_por = db.Column(db.String(100), nullable=False)  # "Solicitado por" no rodape do PDF

    ajustes = db.relationship("LogisticaInventarioAjuste", backref="relatorio", order_by="LogisticaInventarioAjuste.id")


class LogisticaInventarioAnaliseCausa(db.Model):
    """Fila de Analise de Causa Raiz do Inventario - quando o gestor marca,
    ao confirmar uma divergencia (Modulo 02), que aquele item precisa de
    investigacao mais profunda do motivo. NAO bloqueia o fluxo normal do
    ajuste - Finance/Fiscal/Concluido seguem em paralelo, no seu proprio
    ritmo (ver logistica_inventario_ajuste_service.confirmar_divergencia).
    E' so' uma fila separada, numa tela propria, pro operador ou o gestor
    registrarem a analise detalhada depois, sem competir com a tela
    principal de Ajuste de Estoque."""

    __tablename__ = "logistica_inventario_analise_causa"

    id = db.Column(db.Integer, primary_key=True)
    ajuste_id = db.Column(
        db.Integer, db.ForeignKey("logistica_inventario_ajuste.id"),
        nullable=False, unique=True, index=True,
    )

    status = db.Column(db.String(20), nullable=False, default="Pendente", index=True)  # Pendente | Concluida

    motivo_causa_raiz = db.Column(db.Text)

    solicitado_por = db.Column(db.String(100), nullable=False)
    solicitado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)

    analisado_por = db.Column(db.String(100))
    analisado_em = db.Column(db.DateTime)

    ajuste = db.relationship(
        "LogisticaInventarioAjuste",
        backref=db.backref("analise_causa", uselist=False),
    )


class LogisticaCardexFechamento(db.Model):
    """Fechamento (congelamento) mensal do Cardex para a Contabilidade.

    O Cardex é calculado ao vivo a partir do kardex do GRV, mas o GRV aceita
    lançamento retroativo (tipo 8): o mês de agosto visto hoje pode não ser o
    mesmo visto em 01/09. Fechar grava a foto do mês (uma linha por item em
    LogisticaCardexFechamentoItem) e essa foto passa a ser (1) o que a tela e
    as exportações mostram para aquele mês e (2) a abertura do mês seguinte.
    "Conferir com o GRV" recalcula e mostra o que mudou desde o fechamento.

    Reabrir não apaga o cabeçalho (fica o histórico de quem fechou/reabriu e
    por quê), só as linhas; e só é permitido no último mês fechado, senão a
    abertura dos meses seguintes perderia a base."""

    __tablename__ = "logistica_cardex_fechamento"

    id = db.Column(db.Integer, primary_key=True)
    ano = db.Column(db.Integer, nullable=False, index=True)
    mes = db.Column(db.Integer, nullable=False, index=True)
    data_inicio = db.Column(db.Date, nullable=False)
    data_fim = db.Column(db.Date, nullable=False, index=True)
    status = db.Column(db.String(20), nullable=False, default="fechado", index=True)  # fechado|reaberto
    # "ancora" = abriu pelo fechamento do mês anterior; "grv" = saldo inicial
    # recalculado de trás pra frente a partir do saldo atual do GRV.
    origem_abertura = db.Column(db.String(20), nullable=False, default="grv")
    total_itens = db.Column(db.Integer, nullable=False, default=0)
    valor_inicial = db.Column(db.Float, nullable=False, default=0)
    valor_entradas = db.Column(db.Float, nullable=False, default=0)
    valor_saidas = db.Column(db.Float, nullable=False, default=0)
    valor_ajustes = db.Column(db.Float, nullable=False, default=0)
    valor_final = db.Column(db.Float, nullable=False, default=0)
    meta_json = db.Column(db.Text)  # depositos (codigo -> nome) e avisos do calculo

    fechado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    fechado_por = db.Column(db.String(100), nullable=False)
    reaberto_em = db.Column(db.DateTime)
    reaberto_por = db.Column(db.String(100))
    motivo_reabertura = db.Column(db.String(500))

    itens = db.relationship(
        "LogisticaCardexFechamentoItem",
        backref="fechamento",
        cascade="all, delete-orphan",
        lazy="dynamic",
    )


class LogisticaCardexFechamentoItem(db.Model):
    """Foto de um item no fechamento do Cardex. `dados` é o JSON (zlib) com a
    abertura por depósito, as linhas do mês já valorizadas e o fechamento -
    o suficiente para remontar o Modelo 7 de qualquer combinação de
    depósitos sem voltar ao GRV. As colunas soltas são o total de todos os
    depósitos, para somar o mês sem descompactar item por item."""

    __tablename__ = "logistica_cardex_fechamento_item"

    id = db.Column(db.Integer, primary_key=True)
    fechamento_id = db.Column(db.Integer, db.ForeignKey("logistica_cardex_fechamento.id"), nullable=False, index=True)
    codigo = db.Column(db.String(60), nullable=False, index=True)  # codigo_interno normalizado (so' A-Z0-9)
    codigo_interno = db.Column(db.String(60))
    descricao = db.Column(db.String(300))
    familia = db.Column(db.String(120), index=True)
    qtde_final = db.Column(db.Float, nullable=False, default=0)
    valor_final = db.Column(db.Float, nullable=False, default=0)
    custo_medio_final = db.Column(db.Float)
    dados = db.Column(db.LargeBinary().with_variant(LONGBLOB, "mysql"), nullable=False)


class LogisticaCardexDesconsiderado(db.Model):
    """Item ou família que a Contabilidade mandou desconsiderar no Cardex.

    O item continua aparecendo na tela e nas exportações (quantidade e valor
    visíveis), mas sai dos indicadores, dos subtotais e do total geral. Vale
    "a partir de agora, até alguém desfazer": não tem período. Mês já fechado
    não é afetado - a foto do fechamento guarda a marca que valia na hora.

    Desfazer não apaga a linha (ativo=False + quem/quando), para ficar o
    histórico de quem tirou o quê do total e por quê."""

    __tablename__ = "logistica_cardex_desconsiderado"

    id = db.Column(db.Integer, primary_key=True)
    tipo = db.Column(db.String(10), nullable=False, index=True)  # ITEM | FAMILIA
    # ITEM: codigo_interno normalizado (so' A-Z0-9); FAMILIA: o nome da familia como vem do GRV.
    chave = db.Column(db.String(120), nullable=False, index=True)
    descricao = db.Column(db.String(300))
    motivo = db.Column(db.String(500), nullable=False)
    ativo = db.Column(db.Boolean, nullable=False, default=True, index=True)
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    criado_por = db.Column(db.String(100), nullable=False)
    removido_em = db.Column(db.DateTime)
    removido_por = db.Column(db.String(100))


class LogisticaConsumoChapaNesting(db.Model):
    """Um "Nesting" (Programa de corte) importado do relatorio HTML gerado
    pela maquina de corte a laser/plasma (FastReport 5.0 - ver
    logistica_consumo_chapa_parser.py). Cada arquivo .HTML exportado pode
    ter varios Nestings (uma pagina = um Programa = um LogisticaConsumo
    ChapaNesting) - o operador faz upload manual do arquivo, ja que o Sync
    roda na nuvem e nao enxerga a rede local onde a maquina salva o export.

    Workflow: Nesting (recem importado - lista gerada pelo PCP, ainda NAO
    conferida pela logistica; nenhuma acao por peca disponivel, so' o
    "Confirmar Recebimento") -> Nesting Liberado (logistica confirmou que
    recebeu a lista de separacao - libera a tratativa por peca:
    observacao/baixa/divergencia, e o Concluir) -> Concluido (confirmacao
    manual depois, ex.: baixa de estoque conferida). Ramo lateral "Erro":
    o gestor pode marcar uma divergencia (motivo obrigatorio) a partir do
    Nesting Liberado - TRAVA o "Concluir" ate' resolver (volta pra
    Nesting Liberado)."""

    __tablename__ = "logistica_consumo_chapa_nesting"

    id = db.Column(db.Integer, primary_key=True)

    numero_programa = db.Column(db.String(30), nullable=False, unique=True, index=True)
    pagina_atual = db.Column(db.Integer)
    pagina_total = db.Column(db.Integer)

    programador = db.Column(db.String(100))
    maquina = db.Column(db.String(120))
    data_corte = db.Column(db.Date)
    hora_corte = db.Column(db.String(10))
    tempo_corte = db.Column(db.String(20))

    material = db.Column(db.String(200))         # texto bruto do relatorio, ex.: "ASTM_A36/ 19-01-00549"
    codigo_material = db.Column(db.String(60), index=True)  # extraido do material (depois da "/")
    espessura_mm = db.Column(db.Float)

    nome_tarefa = db.Column(db.String(100))

    qtde_chapas = db.Column(db.Integer)  # "x 14" -> quantas chapas fisicas esse Nesting consumiu
    peso_sucata_kg = db.Column(db.Float)
    peso_pecas_kg = db.Column(db.Float)
    peso_retalho_kg = db.Column(db.Float)
    peso_total_kg = db.Column(db.Float)
    aproveitamento_pct = db.Column(db.Float)
    retalho_pct = db.Column(db.Float)
    sucata_pct = db.Column(db.Float)

    status = db.Column(db.String(20), nullable=False, default="Nesting", index=True)  # Nesting | Nesting Liberado | Erro | Concluido

    arquivo_origem = db.Column(db.String(260))

    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    criado_por = db.Column(db.String(100))
    concluido_em = db.Column(db.DateTime)
    concluido_por = db.Column(db.String(100))

    # Confirmacao de recebimento pela logistica (Nesting -> Nesting Liberado)
    # - so' depois disso a tratativa por peca fica disponivel.
    confirmado_em = db.Column(db.DateTime)
    confirmado_por = db.Column(db.String(100))

    # Ramo lateral "Erro" (divergencia) - trava o Concluir ate' ser resolvido.
    motivo_erro = db.Column(db.Text)
    erro_marcado_em = db.Column(db.DateTime)
    erro_marcado_por = db.Column(db.String(100))
    erro_resolvido_em = db.Column(db.DateTime)
    erro_resolvido_por = db.Column(db.String(100))

    pecas = db.relationship(
        "LogisticaConsumoChapaPeca",
        backref="nesting",
        cascade="all, delete-orphan",
        order_by="LogisticaConsumoChapaPeca.id",
    )


class LogisticaConsumoChapaPeca(db.Model):
    """Uma peca cortada dentro de um Nesting - rastreabilidade (qual OS/
    cliente consumiu aquela chapa). Varias por Nesting."""

    __tablename__ = "logistica_consumo_chapa_peca"

    id = db.Column(db.Integer, primary_key=True)
    nesting_id = db.Column(
        db.Integer, db.ForeignKey("logistica_consumo_chapa_nesting.id"),
        nullable=False, index=True,
    )

    peca_numero = db.Column(db.String(20))
    nome_peca = db.Column(db.String(200))
    qtd_requerida = db.Column(db.Float)
    qtd_arranjada = db.Column(db.Float)
    peso_liquido_kg = db.Column(db.Float)
    prox_operacao = db.Column(db.String(60))
    cliente = db.Column(db.String(150))
    os_orcamento = db.Column(db.String(60))   # texto bruto, ex.: "OS 9776 - 7083"
    os_numero = db.Column(db.String(20), index=True)  # so o numero da OS, extraido de os_orcamento

    observacao = db.Column(db.Text)

    # Confirmacao de baixa POR PECA/OS - independente da conclusao do
    # Nesting inteiro (ver LogisticaConsumoChapaNesting.status): o gestor
    # pode confirmar a baixa de estoque de cada peca conforme vai
    # conferindo, sem precisar esperar o Nesting inteiro ser concluido.
    baixado = db.Column(db.Boolean, nullable=False, default=False, index=True)
    baixado_em = db.Column(db.DateTime)
    baixado_por = db.Column(db.String(100))


class ComprasHomologacaoFornecedor(db.Model):
    """Homologacao de fornecedor - formulario F-COM-001-01 (Compras).

    Substitui a planilha Excel que Compras preenchia a mao. A definicao do
    formulario (secoes, perguntas e pesos) fica em
    services/compras_homologacao_form.py; aqui ficam os dados preenchidos.

    Workflow: Rascunho (Compras preenche, pode salvar e voltar depois) ->
    [opcional: Com fornecedor - self assessment pelo link publico, volta
    pra Rascunho quando o fornecedor envia] -> Em aprovacao (nota ja calculada, aguardando o gestor) -> Homologado ou
    Reprovado. A nota/classificacao e' calculada pelo service a cada
    salvamento, seguindo a regra de pontuacao da planilha.
    """

    __tablename__ = "compras_homologacao_fornecedor"

    STATUS_RASCUNHO = "Rascunho"
    STATUS_EM_APROVACAO = "Em aprovação"
    STATUS_HOMOLOGADO = "Homologado"
    STATUS_REPROVADO = "Reprovado"
    # Self assessment: link publico aberto, fornecedor preenchendo. Cabe no
    # String(20) da coluna ("Aguardando fornecedor" nao caberia).
    STATUS_COM_FORNECEDOR = "Com fornecedor"
    # F 066 rev. 04: parecer do Financeiro antes de ir pro gestor (20
    # caracteres - o limite da coluna). Reprovado aqui volta pra Rascunho.
    STATUS_VALIDACAO_FINANCEIRA = "Validação financeira"

    id = db.Column(db.Integer, primary_key=True)

    # 1. Dados do fornecedor
    razao_social = db.Column(db.String(200), nullable=False, index=True)
    cnpj = db.Column(db.String(20), index=True)
    nome_fantasia = db.Column(db.String(200))
    inscricao_estadual = db.Column(db.String(40))
    endereco = db.Column(db.String(250))
    cidade_estado = db.Column(db.String(120))
    contato_principal = db.Column(db.String(120))
    telefone = db.Column(db.String(40))
    email = db.Column(db.String(120))
    website = db.Column(db.String(150))

    # 2. Escopo de fornecimento
    categoria_compra = db.Column(db.String(150))
    descricao_produto_servico = db.Column(db.Text)

    # 3. Resultado da auditoria (texto livre do formulario)
    resultado_auditoria = db.Column(db.Text)

    # 4. Conformidade legal - observacao geral da secao
    obs_conformidade_legal = db.Column(db.Text)

    # 9. Comentario final
    comentario = db.Column(db.Text)

    # Versao do formulario (ver compras_homologacao_service.formulario_da).
    # NULL = F-COM-001-01, o modelo das homologacoes anteriores a rev. 04.
    formulario_versao = db.Column(db.String(20))

    # F 066 rev. 04: ISO 9001 vigente dispensa o questionario (com o
    # certificado anexado como evidencia da secao "ISO 9001").
    iso9001_certificado = db.Column(db.Boolean)
    iso9001_validade = db.Column(db.Date)
    # F 066 rev. 04 - "Para uso exclusivo da Columbia" (Sim/Nao + obs.).
    # O resultado da visita tecnica usa resultado_auditoria.
    amostra_necessaria = db.Column(db.String(3))
    amostra_obs = db.Column(db.String(500))
    visita_necessaria = db.Column(db.String(3))
    visita_obs = db.Column(db.String(500))

    # Nota calculada (0 a 1) + classificacao pelas faixas do formulario.
    nota = db.Column(db.Float)
    classificacao = db.Column(db.String(40), index=True)

    status = db.Column(db.String(20), nullable=False, default=STATUS_RASCUNHO, index=True)

    # Validade da homologacao (conta a partir da decisao).
    validade_meses = db.Column(db.Integer, nullable=False, default=12)
    valido_ate = db.Column(db.Date, index=True)

    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    criado_por = db.Column(db.String(100))
    atualizado_em = db.Column(db.DateTime, default=agora_br, onupdate=agora_br)

    enviado_em = db.Column(db.DateTime)
    enviado_por = db.Column(db.String(100))

    decidido_em = db.Column(db.DateTime)
    decidido_por = db.Column(db.String(100))
    justificativa_decisao = db.Column(db.Text)

    respostas = db.relationship(
        "ComprasHomologacaoResposta",
        backref="homologacao",
        cascade="all, delete-orphan",
        order_by="ComprasHomologacaoResposta.id",
    )
    fotos = db.relationship(
        "ComprasHomologacaoFoto",
        backref="homologacao",
        cascade="all, delete-orphan",
        order_by="ComprasHomologacaoFoto.id",
    )
    evidencias = db.relationship(
        "ComprasHomologacaoEvidencia",
        backref="homologacao",
        cascade="all, delete-orphan",
        order_by="ComprasHomologacaoEvidencia.id",
    )
    responsaveis = db.relationship(
        "ComprasHomologacaoResponsavel",
        backref="homologacao",
        cascade="all, delete-orphan",
        order_by="ComprasHomologacaoResponsavel.id",
    )
    convites = db.relationship(
        "ComprasHomologacaoConvite",
        backref="homologacao",
        cascade="all, delete-orphan",
        order_by="ComprasHomologacaoConvite.id",
    )
    validacoes_financeiras = db.relationship(
        "ComprasHomologacaoFinanceiro",
        backref="homologacao",
        cascade="all, delete-orphan",
        order_by="ComprasHomologacaoFinanceiro.id",
    )
    planos_acao = db.relationship(
        "ComprasHomologacaoPlanoAcao",
        backref="homologacao",
        cascade="all, delete-orphan",
        order_by="ComprasHomologacaoPlanoAcao.id",
    )


class ComprasHomologacaoResposta(db.Model):
    """Uma resposta do formulario de homologacao (um item de uma secao)."""

    __tablename__ = "compras_homologacao_resposta"
    __table_args__ = (
        db.UniqueConstraint("homologacao_id", "secao", "item", name="uq_homologacao_item"),
    )

    id = db.Column(db.Integer, primary_key=True)
    homologacao_id = db.Column(
        db.Integer, db.ForeignKey("compras_homologacao_fornecedor.id"), nullable=False, index=True
    )
    secao = db.Column(db.String(60), nullable=False)   # ver compras_homologacao_form.SECOES
    item = db.Column(db.Integer, nullable=False)       # 1-based, dentro da secao
    resposta = db.Column(db.String(20))                # Sim|Parcial|Nao|Nao Aplicavel|Conforme|Nao Conforme
    comentario = db.Column(db.Text)


class ComprasHomologacaoFoto(db.Model):
    """Foto da visita/auditoria (secao 8 do formulario), guardada no banco -
    mesmo padrao do Comex/Inventario, sem depender de drive externo."""

    __tablename__ = "compras_homologacao_foto"

    id = db.Column(db.Integer, primary_key=True)
    homologacao_id = db.Column(
        db.Integer, db.ForeignKey("compras_homologacao_fornecedor.id"), nullable=False, index=True
    )
    nome_arquivo = db.Column(db.String(260))
    content_type = db.Column(db.String(80))
    tamanho_bytes = db.Column(db.Integer)
    dados = db.Column(db.LargeBinary().with_variant(LONGBLOB, "mysql"))
    legenda = db.Column(db.String(250))
    enviado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    enviado_por = db.Column(db.String(100))


class ComprasHomologacaoConvite(db.Model):
    """Link de self assessment enviado ao fornecedor (mesmo padrao do link
    de cotacao do Comex): so' o hash do token fica salvo, o token bruto so'
    existe no e-mail. Reenviar gera um convite novo e cancela o anterior -
    no maximo um convite "vivo" por homologacao.

    Situacao (pendente/respondido/cancelado/expirado) e' derivada das datas,
    nao gravada."""

    __tablename__ = "compras_homologacao_convite"

    id = db.Column(db.Integer, primary_key=True)
    homologacao_id = db.Column(
        db.Integer, db.ForeignKey("compras_homologacao_fornecedor.id"), nullable=False, index=True
    )
    email = db.Column(db.String(120), nullable=False)
    token_hash = db.Column(db.String(64), nullable=False, unique=True, index=True)
    expira_em = db.Column(db.DateTime, nullable=False)
    enviado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    enviado_por = db.Column(db.String(100))
    respondido_em = db.Column(db.DateTime)
    # Preenchido so' quando o comprador concluiu no lugar do fornecedor
    # (ele respondeu pelo link mas nao clicou em Enviar). Vazio = o proprio
    # fornecedor enviou.
    respondido_por = db.Column(db.String(100))
    cancelado_em = db.Column(db.DateTime)


class ComprasHomologacaoFinanceiro(db.Model):
    """Validacao financeira de uma homologacao (F 066 rev. 04) - uma linha por
    rodada: cada envio de Compras abre uma nova, e as anteriores ficam como
    historico (ex.: reprovada, corrigida e reenviada).

    Pendente -> Aprovado (segue pro gestor) | Reprovado (volta pra Rascunho,
    com o motivo) | Cancelado (Compras recolheu o envio)."""

    __tablename__ = "compras_homologacao_financeiro"

    STATUS_PENDENTE = "Pendente"
    STATUS_APROVADO = "Aprovado"
    STATUS_REPROVADO = "Reprovado"
    STATUS_CANCELADO = "Cancelado"

    id = db.Column(db.Integer, primary_key=True)
    homologacao_id = db.Column(
        db.Integer, db.ForeignKey("compras_homologacao_fornecedor.id"), nullable=False, index=True
    )
    status = db.Column(db.String(20), nullable=False, default=STATUS_PENDENTE, index=True)
    solicitado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    solicitado_por = db.Column(db.String(100))

    # Campos de analise (todos opcionais - o parecer e' o que decide).
    restricao_serasa = db.Column(db.String(3))  # Sim | Não
    score = db.Column(db.String(40))
    limite_credito = db.Column(db.Float)
    condicao_pagamento = db.Column(db.String(160))
    observacao = db.Column(db.Text)

    decidido_em = db.Column(db.DateTime)
    decidido_por = db.Column(db.String(100))

    anexos = db.relationship(
        "ComprasHomologacaoFinanceiroAnexo",
        backref="validacao",
        cascade="all, delete-orphan",
        order_by="ComprasHomologacaoFinanceiroAnexo.id",
    )


class ComprasHomologacaoFinanceiroAnexo(db.Model):
    """Documento da analise financeira (consulta de credito, Serasa, balanco),
    guardado no banco como as demais evidencias da homologacao."""

    __tablename__ = "compras_homologacao_financeiro_anexo"

    id = db.Column(db.Integer, primary_key=True)
    validacao_id = db.Column(
        db.Integer, db.ForeignKey("compras_homologacao_financeiro.id"), nullable=False, index=True
    )
    nome_arquivo = db.Column(db.String(260))
    content_type = db.Column(db.String(80))
    tamanho_bytes = db.Column(db.Integer)
    dados = db.Column(db.LargeBinary().with_variant(LONGBLOB, "mysql"))
    enviado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    enviado_por = db.Column(db.String(100))


class ComprasHomologacaoPlanoAcao(db.Model):
    """Plano de acao de um fornecedor homologado (F 066 rev. 04) - corre em
    paralelo, depois da homologacao, pros itens que nao pontuaram cheio
    (Atende Parcial, Nao Atende, Atende sem evidencia).

    Rascunho (comprador revisa o relatorio gerado pela IA ou pelo modelo
    padrao) -> Com fornecedor (link enviado; o fornecedor anexa as
    evidencias) -> Concluido (Columbia aceitou todos os itens). Reabrir a
    homologacao cancela o plano em aberto. A nota da homologacao nao muda:
    a avaliacao e' o retrato de quando foi feita."""

    __tablename__ = "compras_homologacao_plano_acao"

    STATUS_RASCUNHO = "Rascunho"
    STATUS_COM_FORNECEDOR = "Com fornecedor"
    STATUS_CONCLUIDO = "Concluído"
    STATUS_CANCELADO = "Cancelado"

    id = db.Column(db.Integer, primary_key=True)
    homologacao_id = db.Column(
        db.Integer, db.ForeignKey("compras_homologacao_fornecedor.id"), nullable=False, index=True
    )
    status = db.Column(db.String(20), nullable=False, default=STATUS_RASCUNHO, index=True)
    relatorio = db.Column(db.Text)
    relatorio_origem = db.Column(db.String(10))  # ia | modelo
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    criado_por = db.Column(db.String(100))
    # Link do fornecedor: so' o hash do token (mesmo padrao do convite).
    token_hash = db.Column(db.String(64), unique=True, index=True)
    email = db.Column(db.String(120))
    enviado_em = db.Column(db.DateTime)
    enviado_por = db.Column(db.String(100))
    concluido_em = db.Column(db.DateTime)

    itens = db.relationship(
        "ComprasHomologacaoPlanoItem",
        backref="plano",
        cascade="all, delete-orphan",
        order_by="ComprasHomologacaoPlanoItem.id",
    )


class ComprasHomologacaoPlanoItem(db.Model):
    """Item do plano de acao: retrato da pendencia (texto e resposta da
    avaliacao) + acao/prazo combinados + evidencia do fornecedor.

    Pendente -> Em análise (fornecedor anexou) -> Aceito, ou volta pra
    Pendente com o motivo da recusa."""

    __tablename__ = "compras_homologacao_plano_item"

    STATUS_PENDENTE = "Pendente"
    STATUS_EM_ANALISE = "Em análise"
    STATUS_ACEITO = "Aceito"

    id = db.Column(db.Integer, primary_key=True)
    plano_id = db.Column(
        db.Integer, db.ForeignKey("compras_homologacao_plano_acao.id"), nullable=False, index=True
    )
    secao = db.Column(db.String(60), nullable=False)
    item = db.Column(db.Integer, nullable=False)
    texto = db.Column(db.Text, nullable=False)
    resposta = db.Column(db.String(20))
    motivo = db.Column(db.String(30), nullable=False)  # Atende Parcial | Não Atende | Sem evidência
    acao = db.Column(db.Text)
    prazo = db.Column(db.Date)
    status = db.Column(db.String(20), nullable=False, default=STATUS_PENDENTE, index=True)
    comentario_fornecedor = db.Column(db.Text)
    enviado_em = db.Column(db.DateTime)
    motivo_recusa = db.Column(db.String(500))
    decidido_em = db.Column(db.DateTime)
    decidido_por = db.Column(db.String(100))

    evidencias = db.relationship(
        "ComprasHomologacaoPlanoEvidencia",
        backref="plano_item",
        cascade="all, delete-orphan",
        order_by="ComprasHomologacaoPlanoEvidencia.id",
    )


class ComprasHomologacaoPlanoEvidencia(db.Model):
    """Evidencia do plano de acao anexada pelo fornecedor (no banco, mesmo
    padrao das evidencias da autoavaliacao)."""

    __tablename__ = "compras_homologacao_plano_evidencia"

    id = db.Column(db.Integer, primary_key=True)
    plano_item_id = db.Column(
        db.Integer, db.ForeignKey("compras_homologacao_plano_item.id"), nullable=False, index=True
    )
    nome_arquivo = db.Column(db.String(260))
    content_type = db.Column(db.String(80))
    tamanho_bytes = db.Column(db.Integer)
    dados = db.Column(db.LargeBinary().with_variant(LONGBLOB, "mysql"))
    enviado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    enviado_por = db.Column(db.String(100))


class ComprasHomologacaoResponsavel(db.Model):
    """Responsaveis do fornecedor por setor (F 066 rev. 04: Diretoria,
    Vendas, Financeiro, Qualidade) - preenchidos pelo comprador ou pelo
    proprio fornecedor no link de autoavaliacao."""

    __tablename__ = "compras_homologacao_responsavel"

    id = db.Column(db.Integer, primary_key=True)
    homologacao_id = db.Column(
        db.Integer, db.ForeignKey("compras_homologacao_fornecedor.id"), nullable=False, index=True
    )
    setor = db.Column(db.String(40), nullable=False)
    nome = db.Column(db.String(120))
    cargo = db.Column(db.String(80))
    telefone = db.Column(db.String(40))
    email = db.Column(db.String(120))


class ComprasHomologacaoEvidencia(db.Model):
    """Evidencia de um item do formulario (PDF/imagem), enviada pelo
    fornecedor no self assessment. Obrigatoria quando a resposta e'
    Sim, Parcial ou Conforme. Guardada no banco, como as fotos."""

    __tablename__ = "compras_homologacao_evidencia"

    id = db.Column(db.Integer, primary_key=True)
    homologacao_id = db.Column(
        db.Integer, db.ForeignKey("compras_homologacao_fornecedor.id"), nullable=False, index=True
    )
    secao = db.Column(db.String(60), nullable=False)
    item = db.Column(db.Integer, nullable=False)
    nome_arquivo = db.Column(db.String(260))
    content_type = db.Column(db.String(80))
    tamanho_bytes = db.Column(db.Integer)
    dados = db.Column(db.LargeBinary().with_variant(LONGBLOB, "mysql"))
    enviado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    enviado_por = db.Column(db.String(100))


class IntralogPickingSeparacao(db.Model):
    """Confirmacao de separacao do almoxarifado (Intralog > Picking).

    A lista de material a separar vem AO VIVO da API do ERP
    (INTRALOG_PICKING_API_URL) - nao copiamos as linhas pro banco. Aqui
    fica SO' o controle do almoxarifado: o que ja foi separado, por quem,
    quando, e a observacao.

    Chave: (cod_os_completo, cod_interno). A API nao tem id de linha - o
    mesmo material aparece varias vezes pra mesma OS (ate' 10x), uma por
    demanda. Prender a confirmacao a "uma linha" seria furado (qualquer
    reordenacao da API faria a confirmacao pular de linha), entao o
    servico AGREGA por esse par e o almoxarifado confirma o TOTAL daquele
    material pra aquela OS - que e' como a separacao acontece na pratica.
    """

    __tablename__ = "intralog_picking_separacao"
    __table_args__ = (
        db.UniqueConstraint("cod_os_completo", "cod_interno", name="uq_intralog_picking_os_material"),
    )

    id = db.Column(db.Integer, primary_key=True)

    # OS Pai (servico_raiz da API) - guardado pra permitir consulta/relatorio
    # por OS Pai sem depender da API estar no ar.
    servico_raiz = db.Column(db.String(30), index=True)
    cod_os_completo = db.Column(db.String(40), nullable=False, index=True)  # ex.: "7847/001"
    cod_interno = db.Column(db.String(40), nullable=False, index=True)      # ex.: "19-01-00558"

    # Snapshot do que foi separado (a demanda na API pode mudar depois -
    # guardando aqui da' pra sinalizar divergencia na tela).
    qtde_snapshot = db.Column(db.Float)
    unidade_snapshot = db.Column(db.String(10))

    separado = db.Column(db.Boolean, nullable=False, default=False, index=True)
    separado_em = db.Column(db.DateTime)
    separado_por = db.Column(db.String(100))

    observacao = db.Column(db.Text)

    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    atualizado_em = db.Column(db.DateTime, default=agora_br, onupdate=agora_br)


class FerramentaRegra(db.Model):
    """O que conta como ferramenta no Intralog > Ferramentas.

    tipo 'termo': palavra no nome do item (BROCA, FRESA...). Pelo nome e nao
    pela familia: as familias do GRV nao sao confiaveis (usuario, 29/12/2026).
    tipo 'incluir' / 'excluir': codigo avulso que entra ou sai da lista,
    alem do que os termos trazem."""

    __tablename__ = "ferramenta_regra"
    __table_args__ = (db.UniqueConstraint("tipo", "valor", name="uq_ferramenta_regra"),)

    id = db.Column(db.Integer, primary_key=True)
    tipo = db.Column(db.String(10), nullable=False)
    valor = db.Column(db.String(120), nullable=False)
    criado_por = db.Column(db.String(100))
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)


class FerramentaItem(db.Model):
    """Copia dos itens da familia INSUMOS DA PRODUCAO do GRV, com o saldo
    do deposito 1. Atualiza 1x por dia (no primeiro acesso do dia): a tela
    abre na hora, sem esperar o GRV. Termo/incluir/excluir se aplicam em
    cima desta copia, entao mudar regra nao precisa ir ao GRV."""

    __tablename__ = "ferramenta_item"

    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(40), nullable=False, unique=True)
    descricao = db.Column(db.String(200))
    unidade = db.Column(db.String(10))
    familia = db.Column(db.String(120))
    saldo = db.Column(db.Float, nullable=False, default=0)
    atualizado_em = db.Column(db.DateTime, nullable=False, default=agora_br)


class FerramentaEmprestimo(db.Model):
    """Ferramenta que saiu do almoxarifado e tem que voltar.

    So' no Sync: no GRV a ferramenta continua com saldo enquanto esta'
    emprestada. Baixa no GRV = consumida de verdade (quebrou/gastou).

    Controle por codigo e quantidade (nao ha numero de serie). Encerra
    quando devolvida + consumida = quantidade; aberto se calcula, nao se
    grava. O almoxarife lanca e escolhe o funcionario na lista do GRV."""

    __tablename__ = "ferramenta_emprestimo"

    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(40), nullable=False, index=True)
    descricao = db.Column(db.String(200))
    unidade = db.Column(db.String(10))
    quantidade = db.Column(db.Float, nullable=False)

    funcionario_codigo = db.Column(db.String(40), index=True)
    funcionario_nome = db.Column(db.String(150), nullable=False)
    funcionario_setor = db.Column(db.String(100))

    retirado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    retirado_por = db.Column(db.String(100), nullable=False)
    observacao = db.Column(db.Text)

    quantidade_devolvida = db.Column(db.Float, nullable=False, default=0)
    # Quebrou/gastou: nao volta e tem que ser baixada no GRV.
    quantidade_consumida = db.Column(db.Float, nullable=False, default=0)
    encerrado_em = db.Column(db.DateTime, index=True)
    devolucao_por = db.Column(db.String(100))
    devolucao_obs = db.Column(db.Text)

    @property
    def pendente(self) -> float:
        return round((self.quantidade or 0) - (self.quantidade_devolvida or 0) - (self.quantidade_consumida or 0), 4)


class ConsertoEstoque(db.Model):
    __tablename__ = 'conserto_estoque'
    id = db.Column(db.Integer, primary_key=True)
    tipo_controle = db.Column(db.String(50), nullable=False, default="Meu em poder de terceiros", index=True)
    tipo_operacao = db.Column(db.String(30), nullable=False, default="Conserto", index=True)
    cfop_remessa = db.Column(db.String(4), nullable=True, index=True)
    numero_nf_remessa = db.Column(db.String(20), index=True)
    chave_nf_remessa = db.Column(db.String(44), nullable=False, index=True)
    data_emissao = db.Column(db.DateTime, nullable=False)
    fornecedor_cnpj = db.Column(db.String(14), nullable=False, index=True)
    fornecedor_nome = db.Column(db.String(100), nullable=False)
    produto_codigo = db.Column(db.String(50), nullable=False, index=True)
    produto_descricao = db.Column(db.String(200), nullable=False)
    quantidade_enviada = db.Column(db.Float, nullable=False)
    quantidade_saldo = db.Column(db.Float, nullable=False)
    status = db.Column(db.String(30), nullable=False, default="Em conserto", index=True)
    data_criacao = db.Column(db.DateTime, default=agora_br, nullable=False)
    usuario_criacao = db.Column(db.String(100), nullable=False)

    baixas = db.relationship('ConsertoBaixa', backref='estoque', lazy=True)

class ConsertoBaixa(db.Model):
    __tablename__ = 'conserto_baixa'
    id = db.Column(db.Integer, primary_key=True)
    conserto_estoque_id = db.Column(db.Integer, db.ForeignKey('conserto_estoque.id'), nullable=False)
    cfop_retorno = db.Column(db.String(4), nullable=True, index=True)
    numero_nf_retorno = db.Column(db.String(20), index=True)
    chave_nf_retorno = db.Column(db.String(44), nullable=True, index=True)
    data_nf_retorno = db.Column(db.DateTime, nullable=True)
    quantidade_baixada = db.Column(db.Float, nullable=False)
    tipo_vinculo = db.Column(db.String(20), nullable=False)  # automatico/manual
    status_baixa = db.Column(db.String(30), nullable=False, default="Pendente de confirmação", index=True)
    usuario_confirmacao = db.Column(db.String(100), nullable=True)
    data_confirmacao = db.Column(db.DateTime, nullable=True)
    observacoes = db.Column(db.String(500), nullable=True)

class ConsertoAuditoria(db.Model):
    __tablename__ = 'conserto_auditoria'
    id = db.Column(db.Integer, primary_key=True)
    acao = db.Column(db.String(50), nullable=False)
    referencia_id = db.Column(db.Integer, nullable=False)
    referencia_tipo = db.Column(db.String(30), nullable=False)  # estoque/baixa
    usuario = db.Column(db.String(100), nullable=False)
    data_hora = db.Column(db.DateTime, default=agora_br, nullable=False)
    detalhes = db.Column(db.String(1000), nullable=True)

class DepositoWMS(db.Model):
    """Depósitos fixos para armazenagem: DEP 01, 02, 03, CLIENTE, TERCEIROS"""
    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(30), unique=True, nullable=False, index=True)  # Ex: DEP_01, DEP_02, DEP_03, CLIENTE, TERCEIROS
    nome = db.Column(db.String(100), nullable=False)  # Ex: "DEP 01 - Almoxarifado"
    descricao = db.Column(db.String(300))
    ativo = db.Column(db.Boolean, nullable=False, default=True)
    data_criacao = db.Column(db.DateTime, default=agora_br, nullable=False)


# ============================================================================
# MODELOS FACILITIES - GESTÃO DE OBRAS, EPI, LIMPEZA
# ============================================================================

class FacilitiesColaborador(db.Model):
    """Colaboradores internos (para solicitações - não precisa login no sistema)"""
    __tablename__ = "facilities_colaborador"
    id = db.Column(db.Integer, primary_key=True)
    nome = db.Column(db.String(100), nullable=False, index=True)
    cargo = db.Column(db.String(80))
    setor = db.Column(db.String(80), index=True)
    telefone = db.Column(db.String(20))
    email = db.Column(db.String(160), index=True)
    nivel_acesso = db.Column(db.String(20), nullable=False, default="solicitante", index=True)  # solicitante|gestor
    ativo = db.Column(db.Boolean, nullable=False, default=True)
    origem = db.Column(db.String(20), nullable=False, default="Local", index=True)
    grv_cod_empresa = db.Column(db.Integer, index=True)
    grv_codigo = db.Column(db.Integer, index=True)
    grv_identificacao = db.Column(db.String(30), index=True)
    grv_apelido = db.Column(db.String(100), index=True)
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)


class FacilitiesProjeto(db.Model):
    """Projetos/Obras para acompanhamento"""
    __tablename__ = "facilities_projeto"
    id = db.Column(db.Integer, primary_key=True)
    nome = db.Column(db.String(150), nullable=False, index=True)
    cliente_nome = db.Column(db.String(150))
    cliente_telefone = db.Column(db.String(20))
    cliente_endereco = db.Column(db.String(300))
    observacoes = db.Column(db.Text)
    status = db.Column(db.String(30), nullable=False, default="Em andamento", index=True)  # Em andamento|Pausado|Concluído
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)

    tarefas = db.relationship("FacilitiesTarefa", backref="projeto", lazy=True)


class FacilitiesTarefa(db.Model):
    """Tarefas de um projeto/obra"""
    __tablename__ = "facilities_tarefa"
    id = db.Column(db.Integer, primary_key=True)
    projeto_id = db.Column(db.Integer, db.ForeignKey("facilities_projeto.id"), nullable=False, index=True)
    titulo = db.Column(db.String(150), nullable=False)
    local = db.Column(db.String(100))  # sala, ambiente
    descricao = db.Column(db.Text)
    status = db.Column(db.String(30), nullable=False, default="nao_planejado", index=True)  # nao_planejado|planejado|em_andamento|pausado|concluido
    observacao = db.Column(db.Text)
    impedimento = db.Column(db.Text)
    foto_path = db.Column(db.String(500))
    data_inicio_prevista = db.Column(db.Date)
    data_fim_prevista = db.Column(db.Date)
    atualizado_em = db.Column(db.DateTime)
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)


class FacilitiesLimpeza(db.Model):
    """Cronograma de limpeza"""
    __tablename__ = "facilities_limpeza"
    id = db.Column(db.Integer, primary_key=True)
    colaborador_id = db.Column(db.Integer, db.ForeignKey("facilities_colaborador.id"), index=True)
    titulo = db.Column(db.String(150), nullable=False)
    local = db.Column(db.String(150))
    data_agendada = db.Column(db.Date, nullable=False, index=True)
    hora_inicio = db.Column(db.String(5))  # HH:MM
    hora_fim = db.Column(db.String(5))
    observacoes = db.Column(db.Text)
    concluido = db.Column(db.Boolean, nullable=False, default=False)
    concluido_em = db.Column(db.DateTime)
    concluido_por = db.Column(db.String(100))
    evidencia_foto_path = db.Column(db.String(500))
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)

    colaborador = db.relationship("FacilitiesColaborador", backref="limpezas")


class FacilitiesEpiMaterial(db.Model):
    """Catálogo de EPIs e Uniformes disponíveis"""
    __tablename__ = "facilities_epi_material"
    id = db.Column(db.Integer, primary_key=True)
    codigo_interno = db.Column(db.String(30), nullable=False, index=True)
    nome = db.Column(db.String(150), nullable=False)
    tipo = db.Column(db.String(20), nullable=False, default="epi", index=True)  # epi|uniforme
    numero_ca = db.Column(db.String(20))  # Certificado de Aprovação (NR-6)
    qtd_estoque = db.Column(db.Integer, nullable=False, default=0)
    qtd_minima = db.Column(db.Integer, nullable=False, default=0)
    ativo = db.Column(db.Boolean, nullable=False, default=True)
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)


class FacilitiesEpiSolicitacao(db.Model):
    """Solicitações de EPI/Uniforme"""
    __tablename__ = "facilities_epi_solicitacao"
    id = db.Column(db.Integer, primary_key=True)
    colaborador_id = db.Column(db.Integer, db.ForeignKey("facilities_colaborador.id"), nullable=False, index=True)
    solicitante_id = db.Column(db.Integer, db.ForeignKey("facilities_colaborador.id"), index=True)  # quem abriu a solicitação
    solicitante_nome = db.Column(db.String(120))  # sempre preenchido (fallback ao username quando sem FacilitiesColaborador)
    liberador_id = db.Column(db.Integer, db.ForeignKey("facilities_colaborador.id"), index=True)  # gestor que aprovou/negou
    tipo = db.Column(db.String(20), nullable=False, default="epi", index=True)  # epi|uniforme
    codigo_item = db.Column(db.String(30), nullable=False, index=True)
    nome_item = db.Column(db.String(150), nullable=False)
    tamanho = db.Column(db.String(20))
    quantidade = db.Column(db.Integer, nullable=False, default=1)
    motivo = db.Column(db.Text)
    status = db.Column(db.String(20), nullable=False, default="solicitado", index=True)  # solicitado|liberado|retirado|negado|cancelado
    motivo_recusa = db.Column(db.Text)
    solicitado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    liberado_em = db.Column(db.DateTime)
    liberado_por_username = db.Column(db.String(100))  # auditoria: quem clicou aprovar/negar
    retirado_em = db.Column(db.DateTime)
    retirado_por = db.Column(db.String(100))  # username de quem entregou
    numero_ca_entregue = db.Column(db.String(20))
    assinatura_path = db.Column(db.String(500))  # PNG da assinatura digital
    cancelado_em = db.Column(db.DateTime)
    cancelado_por = db.Column(db.String(100))
    motivo_cancelamento = db.Column(db.Text)
    proxima_troca_em = db.Column(db.Date, index=True)  # calculado na retirada (vencimento do EPI)
    lembrete_retirada_enviado_em = db.Column(db.DateTime)
    estoque_grv_antes = db.Column(db.Float)
    estoque_grv_depois = db.Column(db.Float)
    estoque_grv_baixado = db.Column(db.Boolean)
    estoque_grv_verificado_em = db.Column(db.DateTime)
    estoque_grv_mensagem = db.Column(db.String(300))
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)

    colaborador = db.relationship("FacilitiesColaborador", foreign_keys=[colaborador_id], backref="solicitacoes_epi")
    solicitante = db.relationship("FacilitiesColaborador", foreign_keys=[solicitante_id])
    liberador = db.relationship("FacilitiesColaborador", foreign_keys=[liberador_id])


class FacilitiesEpiCicloTroca(db.Model):
    """Ciclo de troca (validade) padrao por tipo/codigo de EPI em meses.
    Ex: 'BOTINA' = 6 meses, codigo_interno='25-01-00001' = 12 meses."""
    __tablename__ = "facilities_epi_ciclo_troca"
    id = db.Column(db.Integer, primary_key=True)
    codigo_interno = db.Column(db.String(30), index=True)
    palavra_chave = db.Column(db.String(100), index=True)  # match no nome_item (case-insensitive)
    meses_validade = db.Column(db.Integer, nullable=False, default=6)
    descricao = db.Column(db.String(200))
    ativo = db.Column(db.Boolean, nullable=False, default=True)
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)


class FacilitiesAuditLog(db.Model):
    """Log de auditoria para acoes administrativas no modulo Facilities."""
    __tablename__ = "facilities_audit_log"
    id = db.Column(db.Integer, primary_key=True)
    ts = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    usuario = db.Column(db.String(100), index=True)
    entidade = db.Column(db.String(40), nullable=False, index=True)  # epi_solicitacao|limpeza|projeto|tarefa|material|colaborador
    entidade_id = db.Column(db.Integer, index=True)
    acao = db.Column(db.String(40), nullable=False, index=True)  # criar|aprovar|negar|retirar|cancelar|concluir|editar|excluir
    detalhes = db.Column(db.Text)
    ip = db.Column(db.String(45))


class FacilitiesLimpezaTemplate(db.Model):
    """Template de limpeza recorrente (ex: 'Banheiro - diario'). Usado para gerar agendamentos em lote."""
    __tablename__ = "facilities_limpeza_template"
    id = db.Column(db.Integer, primary_key=True)
    nome = db.Column(db.String(150), nullable=False)
    local = db.Column(db.String(150))
    recorrencia = db.Column(db.String(20), nullable=False, default="diaria", index=True)  # diaria|semanal|quinzenal|mensal
    dias_semana = db.Column(db.String(20))  # "1,2,3,4,5" (0=domingo)
    hora_inicio = db.Column(db.String(5))
    hora_fim = db.Column(db.String(5))
    colaborador_id = db.Column(db.Integer, db.ForeignKey("facilities_colaborador.id"), index=True)
    checklist_json = db.Column(db.Text)  # JSON array de strings
    qr_code = db.Column(db.String(40), unique=True, index=True)  # token QR do ambiente
    ativo = db.Column(db.Boolean, nullable=False, default=True)
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)

    colaborador = db.relationship("FacilitiesColaborador")


class FacilitiesProjetoTarefa(db.Model):
    """Tarefas em estilo kanban para projetos Facilities."""
    __tablename__ = "facilities_projeto_tarefa"
    id = db.Column(db.Integer, primary_key=True)
    projeto_id = db.Column(db.Integer, db.ForeignKey("facilities_projeto.id"), nullable=False, index=True)
    titulo = db.Column(db.String(200), nullable=False)
    descricao = db.Column(db.Text)
    status = db.Column(db.String(30), nullable=False, default="nao_planejado", index=True)
    ordem = db.Column(db.Integer, nullable=False, default=0)
    responsavel_id = db.Column(db.Integer, db.ForeignKey("facilities_colaborador.id"), index=True)
    data_inicio = db.Column(db.Date)
    data_fim = db.Column(db.Date)
    impedimento = db.Column(db.Text)
    impedimento_em = db.Column(db.DateTime)
    foto_path = db.Column(db.String(500))
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    atualizado_em = db.Column(db.DateTime)
    concluido_em = db.Column(db.DateTime)

    projeto = db.relationship("FacilitiesProjeto", backref="tarefas_kanban")
    responsavel = db.relationship("FacilitiesColaborador")


class FacilitiesEstoqueItem(db.Model):
    """Controle de estoque de EPIs e uniformes no almoxarifado."""
    __tablename__ = "facilities_estoque_item"
    id = db.Column(db.Integer, primary_key=True)
    material_id = db.Column(db.Integer, db.ForeignKey("facilities_epi_material.id"), nullable=False, index=True)
    numero_ca = db.Column(db.String(20))           # Certificado de Aprovação (NR-6)
    lote = db.Column(db.String(50))
    data_validade = db.Column(db.Date)
    localizacao = db.Column(db.String(100))        # Ex: Prateleira A3
    quantidade = db.Column(db.Integer, nullable=False, default=0)
    qtd_minima = db.Column(db.Integer, nullable=False, default=5)
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    atualizado_em = db.Column(db.DateTime)

    material = db.relationship("FacilitiesEpiMaterial")


class FacilitiesChamado(db.Model):
    """Chamado de Facilities: manutenção, limpeza, reposição, etc."""
    __tablename__ = "facilities_chamado"
    id = db.Column(db.Integer, primary_key=True)
    titulo = db.Column(db.String(200), nullable=False)
    descricao = db.Column(db.Text)
    categoria = db.Column(db.String(30), nullable=False, default="outros", index=True)  # manutencao|limpeza|reposicao|outros
    prioridade = db.Column(db.String(15), nullable=False, default="media", index=True)  # baixa|media|alta|urgente
    status = db.Column(db.String(20), nullable=False, default="aberto", index=True)     # aberto|em_analise|aprovado|em_execucao|concluido|cancelado
    local = db.Column(db.String(150))
    aberto_por = db.Column(db.String(100))         # nome ou usuario
    responsavel = db.Column(db.String(100))        # responsável pela execução
    observacao = db.Column(db.Text)                # última observação de atualização
    aberto_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    atualizado_em = db.Column(db.DateTime)
    concluido_em = db.Column(db.DateTime)


class WhatsAppEnvio(db.Model):
    """WhatsApp do aviso/lembrete de coleta FOB (Meta Cloud API, por
    template), ligado ao log do e-mail da mesma NF. Ignorado = nao tentou
    (desligado, sem celular no cadastro...); Falha = a Meta recusou, com o
    motivo. Tabela a parte pra nao precisar de migration em email_nf_enviado."""

    __tablename__ = "whatsapp_envio"

    id = db.Column(db.Integer, primary_key=True)
    email_log_id = db.Column(db.Integer, index=True)
    numero_nf = db.Column(db.String(60), index=True)
    tipo = db.Column(db.String(30), nullable=False)  # aviso_coleta | lembrete_coleta
    template = db.Column(db.String(80))
    destino = db.Column(db.String(20))  # para onde foi de fato (no modo teste, o numero de teste)
    destino_real = db.Column(db.String(20))  # telefone do cadastro do cliente
    modo_teste = db.Column(db.Boolean, nullable=False, default=False)
    status = db.Column(db.String(20), nullable=False)  # Enviado | Falha | Ignorado
    motivo = db.Column(db.String(500))
    provider_id = db.Column(db.String(120))
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)


class EmailNFEnviado(db.Model):
    """Log/idempotencia de envio de NF-e (XML + DANFE) por e-mail ao cliente/destinatario."""
    __tablename__ = "email_nf_enviado"

    id = db.Column(db.Integer, primary_key=True)
    numero_nf = db.Column(db.String(60), nullable=False, index=True)
    chave_acesso = db.Column(db.String(44), index=True)
    destinatario_email = db.Column(db.String(200), nullable=False, index=True)
    destinatario_nome = db.Column(db.String(200))
    destinatario_cnpj = db.Column(db.String(20), index=True)
    cc_emails = db.Column(db.String(500))
    assunto = db.Column(db.String(300))
    fonte_email = db.Column(db.String(20))  # Manual | Cadastro | XML
    origem = db.Column(db.String(20), nullable=False, default="Manual", index=True)  # Manual | Auto | Sync
    status = db.Column(db.String(20), nullable=False, default="Pendente", index=True)  # Pendente | Enviado | Falha
    tentativas = db.Column(db.Integer, nullable=False, default=0)
    erro_mensagem = db.Column(db.String(800))
    anexou_xml = db.Column(db.Boolean, nullable=False, default=False)
    anexou_pdf = db.Column(db.Boolean, nullable=False, default=False)
    conferencia_id = db.Column(db.Integer, index=True)
    faturamento_id = db.Column(db.Integer, index=True)
    disparado_por = db.Column(db.String(100))
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    enviado_em = db.Column(db.DateTime)


class NfeEmailTentativa(db.Model):
    """Última vez que o envio automático tentou cada NF.

    Sem isto, NF que saía sem log (ERP fora, NF não autorizada) era
    reconsultada no GRV a cada ciclo, para sempre. Com a marca, o ciclo só
    consulta NF nova e repete a que falhou no máximo uma vez por hora.
    """
    __tablename__ = "nfe_email_tentativa"

    id = db.Column(db.Integer, primary_key=True)
    numero_nf = db.Column(db.String(60), nullable=False, unique=True)
    tentado_em = db.Column(db.DateTime, default=agora_br, nullable=False)


class EmailEntradaChapa(db.Model):
    """Log/idempotencia do aviso de NF de entrada de chapa/barra com lote."""
    __tablename__ = "email_entrada_chapa"

    id = db.Column(db.Integer, primary_key=True)
    numero_nota = db.Column(db.String(60), nullable=False, index=True)
    chave_acesso = db.Column(db.String(44), index=True)
    numero_ar = db.Column(db.String(80), nullable=False, index=True)
    parceiro_nome = db.Column(db.String(220))
    cfops = db.Column(db.String(120))
    destinatarios = db.Column(db.String(800), nullable=False)
    assunto = db.Column(db.String(300))
    status = db.Column(db.String(20), nullable=False, default="Pendente", index=True)
    tentativas = db.Column(db.Integer, nullable=False, default=0)
    erro_mensagem = db.Column(db.String(800))
    disparado_por = db.Column(db.String(100))
    origem = db.Column(db.String(20), nullable=False, default="Sistema", index=True)
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    enviado_em = db.Column(db.DateTime)

    __table_args__ = (
        db.UniqueConstraint("numero_nota", "numero_ar", name="ux_email_entrada_chapa_nota_ar"),
    )


class CadastroAtualizacaoPublica(db.Model):
    """Atualizacao cadastral enviada pelo proprio cliente/fornecedor via pagina
    publica (sem login). Fica em fila de revisao interna."""
    __tablename__ = "cadastro_atualizacao_publica"

    id = db.Column(db.Integer, primary_key=True)
    tipo = db.Column(db.String(20), nullable=False, index=True)  # cliente | fornecedor
    documento = db.Column(db.String(20), nullable=False, index=True)  # CNPJ
    razao_social = db.Column(db.String(220))
    nome_fantasia = db.Column(db.String(220))
    inscricao_estadual = db.Column(db.String(40))
    regime_tributario = db.Column(db.String(40), nullable=False)
    contribuinte_icms = db.Column(db.String(60))
    possui_beneficios_fiscais = db.Column(db.Boolean, nullable=False, default=False)
    beneficios_fiscais_descricao = db.Column(db.String(500))
    endereco = db.Column(db.String(300))
    cep = db.Column(db.String(12))
    municipio = db.Column(db.String(120))
    uf = db.Column(db.String(2))
    telefone = db.Column(db.String(40))
    email = db.Column(db.String(160))
    email_confirmado = db.Column(db.Boolean, nullable=False, default=False)
    contato = db.Column(db.String(120))
    observacoes = db.Column(db.String(500))
    situacao_cadastral = db.Column(db.String(60))
    fonte_cnpj = db.Column(db.String(40))
    dados_json = db.Column(db.Text)
    status = db.Column(db.String(40), nullable=False, default="Pendente de revisão", index=True)
    origem_ip = db.Column(db.String(60))
    created_at = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)


class QualidadeCertificado(db.Model):
    """Análise de qualidade disparada após a conferência de recebimento quando o
    remetente da NF é um fornecedor de tratamento térmico (Brasimet, Metal
    Paulista ou Friese). O analista de qualidade anexa a foto do certificado e
    preenche os dados do laudo técnico (linhas Grid e Sapatas)."""
    __tablename__ = "qualidade_certificado"

    id = db.Column(db.Integer, primary_key=True)
    numero_nota = db.Column(db.String(20), nullable=False, index=True)
    os_referencia = db.Column(db.String(120), nullable=False, default="", index=True)
    chave_acesso = db.Column(db.String(44), index=True)
    fornecedor = db.Column(db.String(100))

    # Campos preenchidos pelo analista de qualidade
    numero_orcamento = db.Column(db.String(120))  # Orçamento vinculado ao modelo
    numero_certificado = db.Column(db.String(120))  # Nº Laudo do Material (célula N25)
    os = db.Column(db.String(120))  # Campo legado compartilhado; mantido por compatibilidade

    # Linha GRID (registro dos resultados do corpo de prova)
    grid_os = db.Column(db.String(120))       # OS / Lote-CP da linha Grid
    grid_numero_certificado = db.Column(db.String(120))
    grid_dureza = db.Column(db.String(120))   # F35
    grid_chd = db.Column(db.String(120))      # I35
    grid_resultado = db.Column(db.String(20))  # L35 - Conforme | Não Conforme

    # Linha SAPATAS
    sapatas_os = db.Column(db.String(120))       # OS / Lote-CP da linha Sapatas
    sapatas_numero_certificado = db.Column(db.String(120))
    sapatas_dureza = db.Column(db.String(120))   # F36
    sapatas_chd = db.Column(db.String(120))      # I36
    sapatas_resultado = db.Column(db.String(20))  # L36 - Conforme | Não Conforme

    foto_path = db.Column(db.String(255))

    status = db.Column(db.String(30), nullable=False, default="Pendente de análise", index=True)
    # Status: "Pendente de análise" | "Laudo emitido" | "Laudo aprovado"
    analista = db.Column(db.String(100))
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    analisado_em = db.Column(db.DateTime)   # data de emissão do laudo (execução)
    aprovado_em = db.Column(db.DateTime)    # data de aprovação pelo supervisor/gerente
    aprovado_por = db.Column(db.String(100))

    componentes = db.relationship(
        "QualidadeCertificadoComponente",
        backref="certificado",
        cascade="all, delete-orphan",
        lazy=True,
        order_by="QualidadeCertificadoComponente.ordem",
    )

    __table_args__ = (
        db.UniqueConstraint("numero_nota", "os_referencia", name="ux_qualidade_certificado_nota_os"),
    )


class QualidadeCertificadoComponente(db.Model):
    __tablename__ = "qualidade_certificado_componente"

    id = db.Column(db.Integer, primary_key=True)
    certificado_id = db.Column(db.Integer, db.ForeignKey("qualidade_certificado.id"), nullable=False, index=True)
    ordem = db.Column(db.Integer, nullable=False, default=1)
    tipo = db.Column(db.String(20), nullable=False, default="Grid")
    os = db.Column(db.String(120))
    numero_certificado = db.Column(db.String(120))
    dureza = db.Column(db.String(120))
    chd = db.Column(db.String(120))
    resultado = db.Column(db.String(20))


class ExpedicaoRomaneio(db.Model):
    """Romaneio de Expedição - documento que agrupa múltiplas NFes que serão expedidas juntas.
    Permite definir tipo de frete (FOB/CIF) e gerenciar informações consolidadas."""

    __tablename__ = "expedicao_romaneio"

    id = db.Column(db.Integer, primary_key=True)
    numero_romaneio = db.Column(db.String(40), nullable=False, unique=True, index=True)
    data_romaneio = db.Column(db.Date, nullable=False, default=agora_br, index=True)
    orcamento = db.Column(db.String(80), index=True)
    cliente = db.Column(db.String(160))
    
    # Tipo de frete: FOB (Frete por conta do cliente) ou CIF (Frete por conta do fornecedor)
    tipo_frete = db.Column(db.String(10), nullable=False, default="FOB", index=True)

    # Dados do transportador (preenchidos no formulario do romaneio) — copiados
    # para o Registro de Expedicao quando o romaneio e expedido.
    transportadora = db.Column(db.String(160))
    placa = db.Column(db.String(20))
    motorista = db.Column(db.String(160))
    motorista_documento = db.Column(db.String(40))

    # Transportadora do frete FOB: a logistica digita apenas o CNPJ e o Sync
    # puxa os dados pelo cartao CNPJ (BrasilAPI), gravando um snapshot aqui.
    transportadora_documento = db.Column(db.String(40))
    transportadora_dados_json = db.Column(db.Text)

    # Dados consolidados das NFes
    peso_bruto_total = db.Column(db.Float, nullable=False, default=0)
    qtde_volumes_total = db.Column(db.Integer, nullable=False, default=0)
    
    # Campos livres para observações (conforme modelo do romaneio)
    observacao_1 = db.Column(db.String(500))
    observacao_2 = db.Column(db.String(500))
    observacao_3 = db.Column(db.String(500))
    
    # Assinatura do transportador (foto/imagem)
    assinatura_transportador_file_name = db.Column(db.String(260))
    assinatura_transportador_file_path = db.Column(db.String(500))
    assinatura_uploadado_em = db.Column(db.DateTime)
    assinatura_uploadado_por = db.Column(db.String(100))

    # Assinatura do conferente/responsavel (foto/imagem)
    assinatura_conferente_file_name = db.Column(db.String(260))
    assinatura_conferente_file_path = db.Column(db.String(500))
    assinatura_conferente_uploadado_em = db.Column(db.DateTime)
    assinatura_conferente_uploadado_por = db.Column(db.String(100))

    # Foto do carregamento (tirada durante o carregamento do caminhao, com o
    # romaneio ja Pronto)
    foto_carregamento_file_name = db.Column(db.String(260))
    foto_carregamento_file_path = db.Column(db.String(500))
    foto_carregamento_uploadado_em = db.Column(db.DateTime)
    foto_carregamento_uploadado_por = db.Column(db.String(100))

    # Status: Rascunho (em construção), Pronto (finalizado), Expedido (já expedido)
    status = db.Column(db.String(30), nullable=False, default="Rascunho", index=True)

    # Romaneio gerado automaticamente pela Assistencia Tecnica (solicitacao
    # fora do horario comercial, com necessidade no mesmo dia): a NF ainda nao
    # existe quando o romaneio nasce - ver SolicitacaoNF.romaneio_id.
    origem_assistencia_tecnica = db.Column(db.Boolean, nullable=False, default=False)

    # Carta de correção (CC-e) da modalidade de frete: marcado quando o
    # operador finaliza o romaneio mesmo com NF cuja modalidade declarada
    # diverge do tipo_frete do romaneio. Fica pendente até o Faturamento
    # emitir a CC-e.
    cce_modalidade_pendente = db.Column(db.Boolean, nullable=False, default=False)
    cce_modalidade_aprovado_por = db.Column(db.String(100))
    cce_modalidade_aprovado_em = db.Column(db.DateTime)
    cce_modalidade_detalhe = db.Column(db.String(1000))

    # Auditoria
    criado_por = db.Column(db.String(100), nullable=False)
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    atualizado_por = db.Column(db.String(100))
    atualizado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    expedido_por = db.Column(db.String(100))
    expedido_em = db.Column(db.DateTime)
    
    # Relacionamento com as NFes do romaneio
    nfs = db.relationship(
        "ExpedicaoRomaneioNF",
        backref="romaneio",
        cascade="all, delete-orphan",
        order_by="ExpedicaoRomaneioNF.numero_nf",
    )


class ExpedicaoRomaneioNF(db.Model):
    """Linhas do Romaneio - NFes que fazem parte de um romaneio de expedição."""

    __tablename__ = "expedicao_romaneio_nf"

    id = db.Column(db.Integer, primary_key=True)
    romaneio_id = db.Column(
        db.Integer,
        db.ForeignKey("expedicao_romaneio.id"),
        nullable=False,
        index=True,
    )
    
    # Informações da NF
    numero_nf = db.Column(db.String(160), nullable=False, index=True)
    orcamento = db.Column(db.String(80), index=True)
    # Ordem de compra (fluxo ST/Serviço de Terceiro). Orçamento e OC são
    # mutuamente exclusivos por NF: FAT preenche orcamento, ST preenche
    # ordem_compra. Um romaneio pode misturar NFs dos dois tipos.
    ordem_compra = db.Column(db.String(80), index=True)
    cliente = db.Column(db.String(160))
    
    # Dados da expedição
    peso_bruto = db.Column(db.Float, nullable=False, default=0)
    qtde_volumes = db.Column(db.Integer, nullable=False, default=0)
    especie_volumes = db.Column(db.String(80))
    
    # Relação de OSs desta NF (comma-separated ou JSON)
    numeros_os = db.Column(db.String(500))

    # Modalidade de frete declarada na própria NF-e (código modFrete do XML:
    # 0/3 = remetente (CIF), 1/4 = destinatário (FOB), 2 = terceiros,
    # 9 = sem frete). Preenchido na inclusão da NF e usado para detectar
    # divergência com o tipo_frete do romaneio na finalização.
    modfrete_nf = db.Column(db.String(4))

    # Copia do flag da ordem no momento da inclusao: esta NF entrou no
    # romaneio sem conferencia cega. Fica gravado aqui para que o romaneio
    # (tela e impressao) mostre a marca sem depender da ordem de origem.
    sem_conferencia = db.Column(db.Boolean, nullable=False, default=False)
    sem_conferencia_motivo = db.Column(db.String(500))

    # Auditoria
    adicionado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    adicionado_por = db.Column(db.String(100), nullable=False)
    
    __table_args__ = (
        db.UniqueConstraint(
            "romaneio_id",
            "numero_nf",
            name="ux_romaneio_nf_unique",
        ),
    )


class ExpedicaoRomaneioExclusao(db.Model):
    """Solicitacao de exclusao de um romaneio em Rascunho feita por quem nao
    e Admin — precisa de aprovacao. Mesmo padrao de
    ExpedicaoConferenciaSimplesEstorno."""

    __tablename__ = "expedicao_romaneio_exclusao"

    id = db.Column(db.Integer, primary_key=True)
    romaneio_id = db.Column(
        db.Integer,
        db.ForeignKey("expedicao_romaneio.id"),
        nullable=False,
        index=True,
    )
    solicitante = db.Column(db.String(100), nullable=False)
    motivo = db.Column(db.String(500), nullable=False)
    # Pendente | Aprovado | Rejeitado
    status = db.Column(db.String(20), nullable=False, default="Pendente", index=True)
    admin_usuario = db.Column(db.String(100))
    admin_observacao = db.Column(db.String(500))
    resolvido_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)


class ExpedicaoRomaneioEstorno(db.Model):
    """Solicitacao de estorno de um romaneio ja finalizado (Pronto/Expedido)
    para voltar a Rascunho e permitir edicao — pedida pela Bia por quem nao e
    Admin. Precisa de aprovacao de um Admin. Mesmo padrao de
    ExpedicaoRomaneioExclusao."""

    __tablename__ = "expedicao_romaneio_estorno"

    id = db.Column(db.Integer, primary_key=True)
    romaneio_id = db.Column(
        db.Integer,
        db.ForeignKey("expedicao_romaneio.id"),
        nullable=False,
        index=True,
    )
    solicitante = db.Column(db.String(100), nullable=False)
    motivo = db.Column(db.String(500), nullable=False)
    # Estado do romaneio no momento do pedido (Pronto | Expedido) — informativo.
    status_romaneio = db.Column(db.String(20))
    # Pendente | Aprovado | Rejeitado
    status = db.Column(db.String(20), nullable=False, default="Pendente", index=True)
    admin_usuario = db.Column(db.String(100))
    admin_observacao = db.Column(db.String(500))
    resolvido_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)


class BiaMensagem(db.Model):
    """Aviso/recado enviado por um Admin (via chat da Bia) para um usuario
    especifico, um cargo inteiro ou todos (broadcast). A Bia entrega in-app:
    toast + registro no painel. A leitura por usuario fica em BiaMensagemLeitura
    (uma mensagem de cargo/broadcast atinge varias pessoas)."""

    __tablename__ = "bia_mensagem"

    id = db.Column(db.Integer, primary_key=True)
    remetente = db.Column(db.String(100), nullable=False, index=True)
    remetente_nome = db.Column(db.String(160))
    # usuario | cargo | broadcast
    destino_tipo = db.Column(db.String(20), nullable=False, index=True)
    # username (usuario) | role (cargo) | "" (broadcast)
    destino_valor = db.Column(db.String(120), nullable=False, default="", index=True)
    texto = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)


class BiaTrilhaRegistro(db.Model):
    """Treinamento numa trilha da Bia (11/12/2026): cada tentativa do quiz no
    fim da trilha vira uma linha (historico). tipo "dispensa" = a gestao
    registrou como treinado quem ja' trabalhava antes da exigencia, com o
    motivo. Treinado = tem linha aprovada. Regras em bia_trilha_service."""

    __tablename__ = "bia_trilha_registro"

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), nullable=False, index=True)
    trilha = db.Column(db.String(60), nullable=False, index=True)
    versao = db.Column(db.Integer, nullable=False, default=1)
    tipo = db.Column(db.String(20), nullable=False, default="concluida")  # concluida | dispensa
    acertos = db.Column(db.Integer)
    total = db.Column(db.Integer)
    aprovado = db.Column(db.Boolean, nullable=False, default=False)
    motivo = db.Column(db.String(300))
    registrado_por = db.Column(db.String(100))
    registrado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)


class BiaTrilhaExigencia(db.Model):
    """Chave da gestao: ligada, quem nao fez a trilha nao opera a tela que
    ela libera (ex.: contar no inventario geral). Desligada por padrao pra
    nao travar no deploy quem ja' trabalha."""

    __tablename__ = "bia_trilha_exigencia"

    id = db.Column(db.Integer, primary_key=True)
    trilha = db.Column(db.String(60), nullable=False, unique=True)
    ligado = db.Column(db.Boolean, nullable=False, default=False)
    atualizado_por = db.Column(db.String(100))
    atualizado_em = db.Column(db.DateTime, default=agora_br, nullable=False)


class BiaMensagemLeitura(db.Model):
    """Marca que um usuario ja recebeu/leu uma BiaMensagem (para nao reentregar).
    Uma linha por (mensagem, usuario)."""

    __tablename__ = "bia_mensagem_leitura"

    id = db.Column(db.Integer, primary_key=True)
    mensagem_id = db.Column(
        db.Integer,
        db.ForeignKey("bia_mensagem.id"),
        nullable=False,
        index=True,
    )
    username = db.Column(db.String(100), nullable=False, index=True)
    lida_em = db.Column(db.DateTime, default=agora_br, nullable=False)

    __table_args__ = (
        db.UniqueConstraint("mensagem_id", "username", name="ux_bia_mensagem_leitura"),
    )


class BiaAlertaAssinatura(db.Model):
    """Quem recebe cada tipo de alerta "escandaloso" da Bia (tela cheia + som +
    notificação). Escolhido em Configuração > Alertas da Bia; quem não está
    aqui não recebe, mesmo tendo a permissão do módulo."""

    __tablename__ = "bia_alerta_assinatura"

    id = db.Column(db.Integer, primary_key=True)
    tipo = db.Column(db.String(40), nullable=False, index=True)
    username = db.Column(db.String(100), nullable=False, index=True)
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    criado_por = db.Column(db.String(100))

    __table_args__ = (
        db.UniqueConstraint("tipo", "username", name="ux_bia_alerta_assinatura"),
    )


class BiaAlerta(db.Model):
    """Um alerta da Bia (ex.: NF lançada com material liberado para endereçar).

    `chave` evita gerar o mesmo alerta duas vezes (ex.: uma por NF). Quem
    recebe é decidido na geração, pelas assinaturas daquele momento, e fica
    em BiaAlertaEntrega - assim "Ciente" é por pessoa."""

    __tablename__ = "bia_alerta"

    id = db.Column(db.Integer, primary_key=True)
    tipo = db.Column(db.String(40), nullable=False, index=True)
    chave = db.Column(db.String(200), nullable=False, unique=True)
    titulo = db.Column(db.String(200), nullable=False)
    texto = db.Column(db.Text, nullable=False, default="")
    itens = db.Column(db.JSON)
    link = db.Column(db.String(300))
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)


class BiaAlertaEntrega(db.Model):
    """Um alerta para uma pessoa. Fica aparecendo (tela cheia) até `ciente_em`."""

    __tablename__ = "bia_alerta_entrega"

    id = db.Column(db.Integer, primary_key=True)
    alerta_id = db.Column(db.Integer, db.ForeignKey("bia_alerta.id"), nullable=False, index=True)
    username = db.Column(db.String(100), nullable=False, index=True)
    ciente_em = db.Column(db.DateTime, index=True)
    alerta = db.relationship("BiaAlerta")

    __table_args__ = (
        db.UniqueConstraint("alerta_id", "username", name="ux_bia_alerta_entrega"),
    )


class ExpedicaoRomaneioFotoCarregamento(db.Model):
    """Fotos do carregamento do romaneio (multiplas, tiradas durante o
    carregamento do caminhao). Complementa as colunas legadas
    foto_carregamento_* de ExpedicaoRomaneio, que guardavam so uma foto."""

    __tablename__ = "expedicao_romaneio_foto_carregamento"

    id = db.Column(db.Integer, primary_key=True)
    romaneio_id = db.Column(
        db.Integer,
        db.ForeignKey("expedicao_romaneio.id"),
        nullable=False,
        index=True,
    )
    file_name = db.Column(db.String(260), nullable=False)
    file_path = db.Column(db.String(500), nullable=False)
    uploaded_at = db.Column(db.DateTime, default=agora_br, nullable=False)
    uploaded_by = db.Column(db.String(100))


class ExpedicaoCobranca(db.Model):
    """Follow-up (cobrança) da Bia sobre uma pendência de expedição. Uma linha
    por pendência acompanhada, identificada por (ref_tipo, ref_id). A Bia
    pergunta o motivo do atraso, registra a resposta e refaz o follow-up a cada
    24h enquanto a pendência continuar em aberto."""

    __tablename__ = "expedicao_cobranca"

    id = db.Column(db.Integer, primary_key=True)
    # Identidade da pendência (bate com os itens do insights do assistente).
    ref_tipo = db.Column(db.String(20), nullable=False, index=True)   # fat/st/romaneio/registro
    ref_id = db.Column(db.String(60), nullable=False, index=True)     # cod_ordem/numero/id

    # Snapshot da pendência (atualizado a cada sincronização).
    categoria = db.Column(db.String(40), nullable=False, default="")  # chave do card
    titulo = db.Column(db.String(160), default="")
    referencia = db.Column(db.String(200), default="")                # cliente/fornecedor
    numero_nf = db.Column(db.String(40), default="")
    severidade = db.Column(db.String(10), default="media")

    # aberta (nunca respondida) | respondida | resolvida (saiu da lista) |
    # ignorada (backlog anterior à ativação — acompanhada, mas nunca cobrada)
    status = db.Column(db.String(20), nullable=False, default="aberta", index=True)
    motivo = db.Column(db.String(1000), default="")                   # último motivo informado

    primeira_cobranca_em = db.Column(db.DateTime)
    ultima_cobranca_em = db.Column(db.DateTime)
    proxima_cobranca_em = db.Column(db.DateTime, index=True)          # None = perguntar já
    respondida_por = db.Column(db.String(100))
    respondida_em = db.Column(db.DateTime)

    criada_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    atualizada_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    resolvida_em = db.Column(db.DateTime)

    __table_args__ = (
        db.UniqueConstraint("ref_tipo", "ref_id", name="uq_expedicao_cobranca_ref"),
    )

    logs = db.relationship(
        "ExpedicaoCobrancaLog",
        backref="cobranca",
        cascade="all, delete-orphan",
        order_by="ExpedicaoCobrancaLog.criado_em",
    )


class ExpedicaoCobrancaLog(db.Model):
    """Histórico de interações de uma cobrança (perguntas da Bia e respostas)."""

    __tablename__ = "expedicao_cobranca_log"

    id = db.Column(db.Integer, primary_key=True)
    cobranca_id = db.Column(
        db.Integer,
        db.ForeignKey("expedicao_cobranca.id"),
        nullable=False,
        index=True,
    )
    # cobranca (Bia perguntou) | resposta (usuário respondeu) | sistema
    tipo = db.Column(db.String(20), nullable=False, default="resposta")
    texto = db.Column(db.String(1000), nullable=False, default="")
    autor = db.Column(db.String(100), default="")
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)


class ExpedicaoDesenhoFoto(db.Model):
    """Foto dos desenhos de uma OS para a Conferencia de Expedicao: buscar no
    ERP a cada Nº OS da tela demorava. Vale 1h (expedicao_desenho_service);
    vencida, a proxima consulta refaz. Foto sem arquivo = OS sem desenho."""

    __tablename__ = "expedicao_desenho_foto"

    id = db.Column(db.Integer, primary_key=True)
    n_os = db.Column(db.String(40), nullable=False, unique=True)
    foto_em = db.Column(db.DateTime, nullable=False, index=True)

    arquivos = db.relationship(
        "ExpedicaoDesenhoFotoArquivo",
        backref="foto",
        cascade="all, delete-orphan",
        order_by="ExpedicaoDesenhoFotoArquivo.posicao",
    )


class ExpedicaoDesenhoFotoArquivo(db.Model):
    """Um desenho da foto, com a referencia de onde ele esta' no ERP. O PDF
    (conteudo) so' vem no primeiro clique: assim o link aparece sem esperar
    baixar todos."""

    __tablename__ = "expedicao_desenho_foto_arquivo"

    id = db.Column(db.Integer, primary_key=True)
    foto_id = db.Column(db.Integer, db.ForeignKey("expedicao_desenho_foto.id"), nullable=False, index=True)
    posicao = db.Column(db.Integer, nullable=False, default=0)
    nome_arquivo = db.Column(db.String(260), nullable=False, default="")
    subdivisao = db.Column(db.String(20), nullable=False, default="")
    # Referencia no ERP (tos_aux_desenhos/anexos/imagens)
    tipo = db.Column(db.String(20), nullable=False)
    documento_id = db.Column(db.Integer, nullable=False)
    aux_code = db.Column(db.Integer, nullable=False)
    origem_cod_os = db.Column(db.Integer, nullable=False)
    origem_aux_code = db.Column(db.Integer, nullable=False)
    # xmin da linha no ERP: igual na foto nova = mesmo arquivo, o PDF ja' baixado e' aproveitado.
    revisao_conteudo = db.Column(db.String(40))
    conteudo = db.deferred(db.Column(db.LargeBinary().with_variant(LONGBLOB, "mysql")))


class PlannerBoard(db.Model):
    __tablename__ = "planner_board"

    id = db.Column(db.Integer, primary_key=True)
    nome = db.Column(db.String(120), nullable=False, unique=True, index=True)
    criado_por = db.Column(db.String(100), nullable=False)
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    atualizado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)

    colunas = db.relationship(
        "PlannerColumn",
        backref="board",
        cascade="all, delete-orphan",
        order_by="PlannerColumn.order_index.asc(), PlannerColumn.id.asc()",
    )
    labels = db.relationship(
        "PlannerLabel",
        backref="board",
        cascade="all, delete-orphan",
        order_by="PlannerLabel.order_index.asc(), PlannerLabel.id.asc()",
    )


class PlannerColumn(db.Model):
    __tablename__ = "planner_column"

    id = db.Column(db.Integer, primary_key=True)
    board_id = db.Column(db.Integer, db.ForeignKey("planner_board.id"), nullable=False, index=True)
    titulo = db.Column(db.String(80), nullable=False)
    color = db.Column(db.String(20), nullable=False, default="#0f62c9")
    is_done = db.Column(db.Boolean, nullable=False, default=False, index=True)
    order_index = db.Column(db.Integer, nullable=False, default=0, index=True)
    criado_por = db.Column(db.String(100), nullable=False)
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    atualizado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)

    cards = db.relationship(
        "PlannerCard",
        backref="column",
        cascade="all, delete-orphan",
        order_by="PlannerCard.order_index.asc(), PlannerCard.id.asc()",
    )


class PlannerCard(db.Model):
    __tablename__ = "planner_card"

    id = db.Column(db.Integer, primary_key=True)
    column_id = db.Column(db.Integer, db.ForeignKey("planner_column.id"), nullable=False, index=True)
    titulo = db.Column(db.String(180), nullable=False)
    descricao = db.Column(db.Text)
    prioridade = db.Column(db.String(20), nullable=False, default="Media", index=True)
    responsavel = db.Column(db.String(100), index=True)
    prazo = db.Column(db.Date, index=True)
    order_index = db.Column(db.Integer, nullable=False, default=0, index=True)
    criado_por = db.Column(db.String(100), nullable=False)
    atualizado_por = db.Column(db.String(100))
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    atualizado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    concluido_em = db.Column(db.DateTime, index=True)

    labels = db.relationship(
        "PlannerCardLabel",
        backref="card",
        cascade="all, delete-orphan",
        order_by="PlannerCardLabel.id.asc()",
    )
    comentarios = db.relationship(
        "PlannerCardComment",
        backref="card",
        cascade="all, delete-orphan",
        order_by="PlannerCardComment.criado_em.asc(), PlannerCardComment.id.asc()",
    )
    checklist_itens = db.relationship(
        "PlannerChecklistItem",
        backref="card",
        cascade="all, delete-orphan",
        order_by="PlannerChecklistItem.order_index.asc(), PlannerChecklistItem.id.asc()",
    )


class PlannerLabel(db.Model):
    __tablename__ = "planner_label"

    id = db.Column(db.Integer, primary_key=True)
    board_id = db.Column(db.Integer, db.ForeignKey("planner_board.id"), nullable=False, index=True)
    nome = db.Column(db.String(60), nullable=False)
    color = db.Column(db.String(20), nullable=False, default="#0f62c9")
    order_index = db.Column(db.Integer, nullable=False, default=0, index=True)
    criado_por = db.Column(db.String(100), nullable=False)
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)


class PlannerCardLabel(db.Model):
    __tablename__ = "planner_card_label"

    id = db.Column(db.Integer, primary_key=True)
    card_id = db.Column(db.Integer, db.ForeignKey("planner_card.id"), nullable=False, index=True)
    label_id = db.Column(db.Integer, db.ForeignKey("planner_label.id"), nullable=False, index=True)
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)

    label = db.relationship("PlannerLabel")

    __table_args__ = (
        db.UniqueConstraint("card_id", "label_id", name="ux_planner_card_label"),
    )


class PlannerCardComment(db.Model):
    __tablename__ = "planner_card_comment"

    id = db.Column(db.Integer, primary_key=True)
    card_id = db.Column(db.Integer, db.ForeignKey("planner_card.id"), nullable=False, index=True)
    texto = db.Column(db.Text, nullable=False)
    criado_por = db.Column(db.String(100), nullable=False)
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)


class PlannerChecklistItem(db.Model):
    __tablename__ = "planner_checklist_item"

    id = db.Column(db.Integer, primary_key=True)
    card_id = db.Column(db.Integer, db.ForeignKey("planner_card.id"), nullable=False, index=True)
    texto = db.Column(db.String(240), nullable=False)
    is_done = db.Column(db.Boolean, nullable=False, default=False, index=True)
    order_index = db.Column(db.Integer, nullable=False, default=0, index=True)
    criado_por = db.Column(db.String(100), nullable=False)
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    atualizado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)


class PlannerBoardPessoal(db.Model):
    """Dono de um board pessoal ("Minhas tarefas"). Tabela a parte (em vez
    de uma coluna "dono" no planner_board) pra nao exigir migration: board
    sem linha aqui e' o board compartilhado da equipe. Um board por usuario,
    visivel so' pro dono - nem o Admin enxerga o dos outros pela tela."""

    __tablename__ = "planner_board_pessoal"

    id = db.Column(db.Integer, primary_key=True)
    board_id = db.Column(db.Integer, db.ForeignKey("planner_board.id"), nullable=False, unique=True, index=True)
    username = db.Column(db.String(80), nullable=False, unique=True, index=True)
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)

    board = db.relationship("PlannerBoard")


# ═══════════════════════════════════════════════════════════════════════════
# COMEX — Gestao de processos de importacao/exportacao
# ═══════════════════════════════════════════════════════════════════════════
#
# Workflow: OC -> PO -> Cotacao -> Instrucao e Documentacao -> Coleta ->
# Em Transito -> Desembarque -> Desembaraco -> Transporte -> NF/Cambio.
#
# ComexProcesso e uma tabela larga unica que atravessa todo o workflow: cada
# etapa so preenche suas proprias colunas na mesma linha (identificada pela
# Ref FF), evitando "colcha de retalhos" de varias tabelas por modulo. Ver
# COMEX_ESPECIFICACAO.md na raiz do repo para a especificacao completa.
#
# Tabelas satelite existem so onde a relacao e genuinamente 1:N: cotacoes
# recebidas (todas, nao so a vencedora - auditoria), follow-up (historico de
# comentarios reutilizado por varios modulos, mesmo molde de
# ExpedicaoCobranca/ExpedicaoCobrancaLog), lembretes automaticos e fotos de
# divergencia na entrega (mesmo molde de ExpedicaoRomaneioFotoCarregamento).


class ComexProcesso(db.Model):
    """Processo de importacao/exportacao - tabela central que atravessa todo
    o workflow (OC -> PO -> Cotacao -> ... -> NF/Cambio). O ID OP (`id_op`)
    e o identificador unico gerado pelo sistema, usado em todos os modulos.
    `ref_ff` e um campo separado, preenchido manualmente mais adiante (a
    partir do Modulo 3/Cotacao) com a referencia que o proprio freight
    forward atribui ao processo - nao e gerado pelo sistema. Nesta primeira
    leva apenas os modulos OC e PO sao operados pela UI; os campos dos
    demais modulos ja existem no schema para as proximas levas."""

    __tablename__ = "comex_processo"

    id = db.Column(db.Integer, primary_key=True)

    # ── Identificacao ────────────────────────────────────────────────────
    id_op = db.Column(db.String(30), nullable=False, unique=True, index=True)
    # Referencia freight forward - atribuida pelo freight forward (Modulo 3
    # em diante), nao gerada pelo sistema. Fica em branco ate la.
    ref_ff = db.Column(db.String(80), index=True)
    tipo_operacao = db.Column(db.String(2), nullable=False, default="IM")  # IM | IA
    status_modulo = db.Column(db.String(40), nullable=False, default="OC", index=True)
    status_slug = db.Column(db.String(40), nullable=False, default="oc", index=True)
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    criado_por = db.Column(db.String(100), nullable=False)
    atualizado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    atualizado_por = db.Column(db.String(100))

    # ── Modulo 1: OC (espelha SQL_HIST_OC_HEADER do bridge GRV/Compras) ───
    cod_empresa = db.Column(db.Integer, index=True)
    cod_ordem_compra = db.Column(db.Integer, index=True)
    cod_compra = db.Column(db.String(40))
    numero_os = db.Column(db.String(200))
    fornecedor = db.Column(db.String(200), index=True)
    comprador = db.Column(db.String(100))
    dt_lancamento_oc = db.Column(db.DateTime)
    dt_recebimento_oc = db.Column(db.DateTime)
    total_produtos_oc = db.Column(db.Float)
    total_oc = db.Column(db.Float)
    qtd_linhas_oc = db.Column(db.Integer)
    qtd_produtos_oc = db.Column(db.Integer)
    situacao_oc = db.Column(db.String(20))
    oc_origem_payload = db.Column(db.Text)  # JSON bruto da consulta ao ERP, para auditoria

    # ── Modulo 2: PO ────────────────────────────────────────────────────
    po_numero = db.Column(db.String(40), index=True)
    po_ocs_vinculadas = db.Column(db.Text)  # JSON: lista de cod_ordem_compra (mesmo fornecedor)
    # Preenchido nas OCs "secundarias" quando combinadas na PO de outro
    # processo (a dona da PO/itens continua sendo o processo principal -
    # ver salvar_po). Marca que esta OC nao segue mais sozinha no workflow;
    # a tela mostra "Combinada com {principal}" em vez do status OC parado.
    po_processo_principal_id = db.Column(db.Integer, db.ForeignKey("comex_processo.id"), index=True)
    pagador_frete = db.Column(db.String(20))  # Columbia | Cliente-Fornecedor
    po_status = db.Column(db.String(20), default="Rascunho")  # Rascunho | Finalizada
    po_pdf_file_name = db.Column(db.String(260))
    po_pdf_file_path = db.Column(db.String(500))
    po_enviada_em = db.Column(db.DateTime)
    po_enviada_por = db.Column(db.String(100))
    po_destinatarios_email = db.Column(db.String(500))  # separados por ";"
    po_finalizada_sem_envio = db.Column(db.Boolean, default=False)

    # ── Dados gerais de operacao (visiveis a partir da PO, editaveis pelo ──
    # operador ao longo de todo o processo - nao sao exclusivos de um so
    # modulo, por isso ficam fora dos blocos "Modulo N"). `direcao_operacao`
    # e `modal_transporte` juntos determinam o prefixo do ID OP (ver
    # comex_service._derivar_tipo_operacao): IMPO+Maritimo=IM,
    # IMPO+Aereo=IA, EXPO+Maritimo=EM, EXPO+Aereo=EA.
    direcao_operacao = db.Column(db.String(4))  # IMPO | EXPO
    modal_transporte = db.Column(db.String(20))  # Aereo | Maritimo
    po_data = db.Column(db.Date)
    ref_despachante = db.Column(db.String(40))
    bl_awb = db.Column(db.String(40))
    invoice_numero = db.Column(db.String(40))
    etd = db.Column(db.Date)
    previsao_entrega = db.Column(db.Date)
    entrega_real = db.Column(db.String(40))
    nf_impo = db.Column(db.String(40))
    # Aposentado: saiu do formulario a pedido do Comex. A coluna fica no
    # banco so' pra preservar o historico ja preenchido - nada escreve nela.
    nf_recebimento = db.Column(db.String(40))

    # Numerario (adiantamento ao despachante) - abre no Desembarque.
    numerario_numero = db.Column(db.String(40))
    numerario_valor = db.Column(db.Float)
    numerario_data_pagamento = db.Column(db.Date)

    # DI (Declaracao de Importacao) - abre no Desembaraco.
    di_numero = db.Column(db.String(40))
    di_data = db.Column(db.Date)

    # Data em que o processo foi efetivamente fechado. Nasce preenchida com
    # a data da conclusao e continua editavel no Concluido (o fechamento
    # contabil pode ter sido em outra data).
    data_fechamento = db.Column(db.Date)

    # ── Modulo 3: Cotacao (resumo; detalhe/historico em ComexCotacao) ──────
    frete_aplicavel = db.Column(db.Boolean)  # deriva de pagador_frete == "Columbia"
    cotacao_vencedora_id = db.Column(db.Integer, db.ForeignKey("comex_cotacao.id"))
    cotacao_justificativa = db.Column(db.Text)
    # Taxa de cambio de referencia (ex.: PTAX do dia), digitada uma vez pelo
    # operador e usada pra converter o custo total de TODAS as cotacoes
    # desse processo pra um total consolidado em BRL - garante que a
    # comparacao entre fornecedores use a mesma taxa, nao a que cada um
    # informou por conta propria.
    taxa_cambio_referencia = db.Column(db.Float)
    # Moeda da mercadoria (itens da PO, valor da mercadoria na cotacao,
    # base da provisao). Vazio = USD, o padrao de sempre. O frete do
    # forwarder continua em USD/BRL independente disso.
    moeda = db.Column(db.String(3))

    # ── Modulo 4: Instrucao de Embarque (versao minima) ────────────────────
    # So depois que a instrucao e enviada (cotacao ja escolhida) que os
    # campos "Dados gerais de operacao" acima (ref_despachante, bl_awb,
    # invoice_numero, etd, previsao_entrega, entrega_real, nf_impo,
    # nf_recebimento; ETA reaproveita em_transito_eta) ficam liberados para
    # edicao - antes disso ainda nao sao conhecidos.
    instrucao_enviada_em = db.Column(db.DateTime)
    instrucao_enviada_por = db.Column(db.String(100))

    # ── Modulos 4-7: datas/flags rapidos (detalhe no Follow-up) ───────────
    coleta_data = db.Column(db.DateTime)
    em_transito_eta = db.Column(db.Date)
    desembarque_data = db.Column(db.DateTime)
    numero_duimp = db.Column(db.String(60))
    data_duimp = db.Column(db.Date)

    # ── Modulo 8: Transporte/Entrega ────────────────────────────────────
    entrega_recebida = db.Column(db.Boolean, default=False)
    entrega_recebida_em = db.Column(db.DateTime)
    entrega_comentario = db.Column(db.Text)
    entrega_divergencias = db.Column(db.Text)

    # ── Modulo 9: NF/Cambio ─────────────────────────────────────────────
    nf_numero = db.Column(db.String(40))
    nf_data_emissao = db.Column(db.Date)
    cambio_valor_final = db.Column(db.Float)
    documento_consolidado_file_name = db.Column(db.String(260))
    documento_consolidado_file_path = db.Column(db.String(500))
    processo_concluido_em = db.Column(db.DateTime)
    extra_texto_14 = db.Column(db.String(255))
    extra_texto_15 = db.Column(db.String(255))
    extra_texto_16 = db.Column(db.String(255))
    extra_texto_17 = db.Column(db.String(255))
    extra_texto_18 = db.Column(db.String(255))
    extra_texto_19 = db.Column(db.String(255))
    extra_texto_20 = db.Column(db.String(255))
    extra_texto_21 = db.Column(db.String(255))
    extra_texto_22 = db.Column(db.String(255))
    extra_texto_23 = db.Column(db.String(255))
    extra_texto_24 = db.Column(db.String(255))
    extra_texto_25 = db.Column(db.String(255))
    extra_texto_26 = db.Column(db.String(255))
    extra_texto_27 = db.Column(db.String(255))
    extra_texto_28 = db.Column(db.String(255))
    extra_texto_29 = db.Column(db.String(255))
    extra_texto_30 = db.Column(db.String(255))
    extra_texto_31 = db.Column(db.String(255))
    extra_texto_32 = db.Column(db.String(255))
    extra_texto_33 = db.Column(db.String(255))
    extra_texto_34 = db.Column(db.String(255))
    extra_texto_35 = db.Column(db.String(255))
    extra_texto_36 = db.Column(db.String(255))
    extra_texto_37 = db.Column(db.String(255))
    extra_texto_38 = db.Column(db.String(255))
    extra_texto_39 = db.Column(db.String(255))
    extra_texto_40 = db.Column(db.String(255))
    extra_texto_41 = db.Column(db.String(255))
    extra_texto_42 = db.Column(db.String(255))
    extra_texto_43 = db.Column(db.String(255))
    extra_texto_44 = db.Column(db.String(255))
    extra_texto_45 = db.Column(db.String(255))
    extra_texto_46 = db.Column(db.String(255))
    extra_texto_47 = db.Column(db.String(255))
    extra_texto_48 = db.Column(db.String(255))
    extra_texto_49 = db.Column(db.String(255))
    extra_texto_50 = db.Column(db.String(255))
    extra_numero_01 = db.Column(db.Float)
    extra_numero_02 = db.Column(db.Float)
    extra_numero_03 = db.Column(db.Float)
    extra_numero_04 = db.Column(db.Float)
    extra_numero_05 = db.Column(db.Float)
    extra_numero_06 = db.Column(db.Float)
    extra_numero_07 = db.Column(db.Float)
    extra_numero_08 = db.Column(db.Float)
    extra_numero_09 = db.Column(db.Float)
    extra_numero_10 = db.Column(db.Float)
    extra_numero_11 = db.Column(db.Float)
    extra_numero_12 = db.Column(db.Float)
    extra_numero_13 = db.Column(db.Float)
    extra_numero_14 = db.Column(db.Float)
    extra_numero_15 = db.Column(db.Float)
    extra_numero_16 = db.Column(db.Float)
    extra_numero_17 = db.Column(db.Float)
    extra_numero_18 = db.Column(db.Float)
    extra_numero_19 = db.Column(db.Float)
    extra_numero_20 = db.Column(db.Float)
    extra_data_01 = db.Column(db.DateTime)
    extra_data_02 = db.Column(db.DateTime)
    extra_data_03 = db.Column(db.DateTime)
    extra_data_04 = db.Column(db.DateTime)
    extra_data_05 = db.Column(db.DateTime)
    extra_data_06 = db.Column(db.DateTime)
    extra_data_07 = db.Column(db.DateTime)
    extra_data_08 = db.Column(db.DateTime)
    extra_data_09 = db.Column(db.DateTime)
    extra_data_10 = db.Column(db.DateTime)
    extra_data_11 = db.Column(db.DateTime)
    extra_data_12 = db.Column(db.DateTime)
    extra_data_13 = db.Column(db.DateTime)
    extra_data_14 = db.Column(db.DateTime)
    extra_data_15 = db.Column(db.DateTime)
    extra_data_16 = db.Column(db.DateTime)
    extra_data_17 = db.Column(db.DateTime)
    extra_data_18 = db.Column(db.DateTime)
    extra_data_19 = db.Column(db.DateTime)
    extra_data_20 = db.Column(db.DateTime)
    extra_flag_01 = db.Column(db.Boolean)
    extra_flag_02 = db.Column(db.Boolean)
    extra_flag_03 = db.Column(db.Boolean)
    extra_flag_04 = db.Column(db.Boolean)
    extra_flag_05 = db.Column(db.Boolean)
    extra_flag_06 = db.Column(db.Boolean)
    extra_flag_07 = db.Column(db.Boolean)
    extra_flag_08 = db.Column(db.Boolean)
    extra_flag_09 = db.Column(db.Boolean)
    extra_flag_10 = db.Column(db.Boolean)

    po_itens = db.relationship(
        "ComexPoItem",
        backref="processo",
        cascade="all, delete-orphan",
        order_by="ComexPoItem.order_index",
    )
    cotacoes = db.relationship(
        "ComexCotacao",
        backref="processo",
        cascade="all, delete-orphan",
        order_by="ComexCotacao.link_gerado_em",
        foreign_keys="ComexCotacao.processo_id",
    )
    follow_ups = db.relationship(
        "ComexFollowUp",
        backref="processo",
        cascade="all, delete-orphan",
    )
    fotos_entrega = db.relationship(
        "ComexEntregaFoto",
        backref="processo",
        cascade="all, delete-orphan",
        order_by="ComexEntregaFoto.id",
    )
    documentos = db.relationship(
        "ComexDocumento",
        backref="processo",
        cascade="all, delete-orphan",
        order_by="ComexDocumento.id.desc()",
    )


class ComexProcessoOrdemFat(db.Model):
    """Origem de um processo de EXPORTACAO: a ordem de faturamento ja'
    conferida na Conferencia de Expedicao, puxada no Comex pelo numero da
    ordem ou do orcamento. Uma ordem gera no maximo um processo. Tabela a
    parte (em vez de coluna em comex_processo) pra nao precisar de migration;
    a direcao em si fica em ComexProcesso.direcao_operacao = "EXPO"."""

    __tablename__ = "comex_processo_ordem_fat"

    id = db.Column(db.Integer, primary_key=True)
    processo_id = db.Column(db.Integer, db.ForeignKey("comex_processo.id"), nullable=False, unique=True)
    cod_ordem_fat = db.Column(db.Integer, nullable=False, unique=True, index=True)
    orcamento = db.Column(db.String(80), index=True)
    pedido = db.Column(db.String(80))
    cliente = db.Column(db.String(160))
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)

    processo = db.relationship("ComexProcesso", backref=db.backref("ordem_fat", uselist=False))


class ComexExportacaoAntecipada(db.Model):
    """Exportacao aberta pelo ORCAMENTO, antes de existir ordem de
    faturamento conferida - pra antecipar a cotacao do frete. Fica presa na
    Cotacao ate' o operador vincular a ordem de faturamento (conferida) do
    orcamento, que entra em ComexProcessoOrdemFat. Esta linha fica como
    registro de que o processo nasceu antecipado. Tabela a parte pra nao
    precisar de migration."""

    __tablename__ = "comex_exportacao_antecipada"

    id = db.Column(db.Integer, primary_key=True)
    processo_id = db.Column(db.Integer, db.ForeignKey("comex_processo.id"), nullable=False, unique=True)
    orcamento = db.Column(db.String(80), nullable=False, index=True)
    cliente = db.Column(db.String(160))
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)

    processo = db.relationship("ComexProcesso", backref=db.backref("exportacao_antecipada", uselist=False))


class ComexPoItem(db.Model):
    """Item de linha da PO (Modulo 2) - codigo, NCM/HS code, part number,
    descricao, quantidade e valores, no formato do modelo de PO usado hoje
    (Purchase Order em PDF). Preenchido manualmente pelo operador enquanto
    o ERP nao expoe preco unitario/NCM por item via bridge; a ideia e que
    no futuro esses campos venham pre-preenchidos da OC."""

    __tablename__ = "comex_po_item"

    id = db.Column(db.Integer, primary_key=True)
    processo_id = db.Column(db.Integer, db.ForeignKey("comex_processo.id"), nullable=False, index=True)

    order_index = db.Column(db.Integer, nullable=False, default=0)
    oc_origem = db.Column(db.String(80))          # numero da OC de onde este item veio (PO agrupada)
    codigo = db.Column(db.String(60))            # CODE (codigo interno do produto)
    ncm = db.Column(db.String(20))                # NCM / HS CODE
    pn = db.Column(db.String(80))                 # PN (part number)
    descricao = db.Column(db.String(500))          # DESCRIPTION
    quantidade = db.Column(db.Float)
    valor_unitario = db.Column(db.Float)           # UNIT US$
    valor_total = db.Column(db.Float)               # Line Total USD

    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    atualizado_em = db.Column(db.DateTime, default=agora_br, nullable=False)


class ComexCotacao(db.Model):
    """Uma cotacao de frete para um processo (Modulo 3), no formato do
    "modelo de cotação.xlsx" usado hoje pela empresa - dois formularios
    possiveis (`tipo_frete`): FCL (container fechado) ou LCL_AEREO (volumes
    soltos/aereo, mesma estrutura para os dois). Todas as cotacoes recebidas
    ficam registradas aqui, nao so a vencedora - historico completo para
    auditoria. `is_escolhida` marca a selecionada pelo operador (pode ou nao
    ser a `is_sugerida_pelo_sistema`, a de menor custo total)."""

    __tablename__ = "comex_cotacao"

    id = db.Column(db.Integer, primary_key=True)
    processo_id = db.Column(db.Integer, db.ForeignKey("comex_processo.id"), nullable=False, index=True)

    tipo_frete = db.Column(db.String(12), nullable=False)  # FCL | LCL_AEREO
    status = db.Column(db.String(20), nullable=False, default="Pendente")  # Pendente | Recebida

    fornecedor_frete = db.Column(db.String(200))  # preenchido pelo prestador no formulario publico
    origem = db.Column(db.String(120))
    destino = db.Column(db.String(120))
    incoterm = db.Column(db.String(20))  # so LCL_AEREO

    # FCL - equipamento (container)
    qtd_40hc = db.Column(db.Integer)
    qtd_20dry = db.Column(db.Integer)

    # Carga perigosa - ambos os formularios ("NA" quando nao aplicavel)
    imo_classe = db.Column(db.String(20))
    un_numero = db.Column(db.String(20))

    # Valor da mercadoria (USD) - essencial pro prestador de frete calcular o
    # seguro (Ensurance); sugerido automaticamente a partir do subtotal dos
    # itens da PO, mas o operador pode ajustar.
    valor_mercadoria_usd = db.Column(db.Float)

    # LCL_AEREO - logistica (volumes em ComexCotacaoVolume)
    transit_time = db.Column(db.String(60))
    rota = db.Column(db.String(200))
    validade = db.Column(db.Date)
    ptax = db.Column(db.Float)

    # Custos por etapa, em USD e BRL - mesmas 6 linhas nos dois formularios
    pick_up_usd = db.Column(db.Float)
    pick_up_brl = db.Column(db.Float)
    origem_charges_usd = db.Column(db.Float)
    origem_charges_brl = db.Column(db.Float)
    frete_internacional_usd = db.Column(db.Float)
    frete_internacional_brl = db.Column(db.Float)
    seguro_usd = db.Column(db.Float)
    seguro_brl = db.Column(db.Float)
    destination_charges_usd = db.Column(db.Float)
    destination_charges_brl = db.Column(db.Float)
    docs_release_usd = db.Column(db.Float)
    docs_release_brl = db.Column(db.Float)
    delivery_usd = db.Column(db.Float)
    delivery_brl = db.Column(db.Float)
    custo_total_usd = db.Column(db.Float)  # calculado na submissao
    custo_total_brl = db.Column(db.Float)  # calculado na submissao

    # Termos de consentimento (ver COMEX_ESPECIFICACAO.md / modelo de
    # cotação.xlsx linhas 37-49) - aceite obrigatorio para submeter.
    termos_aceitos = db.Column(db.Boolean, default=False)
    termos_aceitos_em = db.Column(db.DateTime)

    is_sugerida_pelo_sistema = db.Column(db.Boolean, default=False)
    is_escolhida = db.Column(db.Boolean, default=False)

    # Texto livre do prestador com as proximas saidas/embarques disponiveis
    # (aceita colar tabela do Excel/planilha - so texto corrido, sem parsing).
    proximas_saidas = db.Column(db.Text)
    # Saida especifica que o operador confirmou com o prestador ao escolher
    # esta cotacao como vencedora - obrigatoria nesse momento (ver
    # comex_service.escolher_cotacao) e enviada no e-mail de selecao.
    saida_escolhida = db.Column(db.Text)

    # Link publico e temporario para o fornecedor preencher a cotacao sem
    # login completo. O token em si nunca e persistido em claro, so o hash
    # (mesmo padrao do convite de usuario em Usuario.convite_token_hash).
    token_publico_hash = db.Column(db.String(64), index=True)
    token_publico_expira_em = db.Column(db.DateTime)
    email_instrucao_embarque = db.Column(db.String(255))  # e-mail do contato do fornecedor de frete

    link_gerado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    criado_por = db.Column(db.String(100))
    recebida_em = db.Column(db.DateTime)

    volumes = db.relationship(
        "ComexCotacaoVolume",
        backref="cotacao",
        cascade="all, delete-orphan",
        order_by="ComexCotacaoVolume.numero",
    )


class ComexCotacaoDestinatarios(db.Model):
    """Lista completa de e-mails do prestador quando ela nao cabe em
    ComexCotacao.email_instrucao_embarque (255). O cadastro de fornecedor
    aceita 300 e o MySQL recusava a cotacao inteira (aconteceu com a Proway:
    o link nem era criado). Tabela a parte pra nao precisar de migration."""

    __tablename__ = "comex_cotacao_destinatarios"

    id = db.Column(db.Integer, primary_key=True)
    cotacao_id = db.Column(db.Integer, db.ForeignKey("comex_cotacao.id"), nullable=False, unique=True)
    emails = db.Column(db.Text, nullable=False)

    cotacao = db.relationship("ComexCotacao", backref=db.backref("destinatarios_completos", uselist=False))


class ComexCotacaoModal(db.Model):
    """Modal que o prestador cotou num link LCL/Aereo: "LCL" (maritimo) ou
    "AEREO". Quando ele cota os dois no mesmo link, a cotacao do link fica
    LCL e a de Aereo nasce como outra ComexCotacao Recebida do mesmo
    processo - cada uma com seus custos, pra comparar e escolher. Tabela a
    parte pra nao precisar de migration em comex_cotacao."""

    __tablename__ = "comex_cotacao_modal"

    id = db.Column(db.Integer, primary_key=True)
    cotacao_id = db.Column(db.Integer, db.ForeignKey("comex_cotacao.id"), nullable=False, unique=True)
    modal = db.Column(db.String(10), nullable=False)  # LCL | AEREO

    cotacao = db.relationship("ComexCotacao", backref=db.backref("modal_cotado", uselist=False))


class ComexCotacaoModalSolicitado(db.Model):
    """O que a Columbia pediu ao gerar o link LCL/Aereo: "LCL", "AEREO" ou
    "AMBOS" (quando ainda vai decidir entre maritimo e aereo). O link
    publico ja abre com isso selecionado; o prestador pode responder menos
    do que foi pedido, mas confirma antes. Links antigos nao tem registro
    aqui e o prestador escolhe livremente."""

    __tablename__ = "comex_cotacao_modal_solicitado"

    id = db.Column(db.Integer, primary_key=True)
    cotacao_id = db.Column(db.Integer, db.ForeignKey("comex_cotacao.id"), nullable=False, unique=True)
    modal = db.Column(db.String(10), nullable=False)  # LCL | AEREO | AMBOS

    cotacao = db.relationship("ComexCotacao", backref=db.backref("modal_solicitado", uselist=False))


class ComexCotacaoVolume(db.Model):
    """Dimensoes/peso de um volume da cotacao LCL/Aereo (ate 5 no modelo
    original, mas sem limite fixo aqui)."""

    __tablename__ = "comex_cotacao_volume"

    id = db.Column(db.Integer, primary_key=True)
    cotacao_id = db.Column(db.Integer, db.ForeignKey("comex_cotacao.id"), nullable=False, index=True)
    numero = db.Column(db.Integer, nullable=False, default=1)
    comprimento = db.Column(db.Float)
    largura = db.Column(db.Float)
    altura = db.Column(db.Float)
    peso = db.Column(db.Float)


class ComexFollowUp(db.Model):
    """Follow-up de acompanhamento reutilizado pelos modulos 3
    (Instrucao/Documentacao), 4 (Coleta), 5 (Em Transito), 6 (Desembarque) e
    7 (Desembaraco) - mesmo molde de ExpedicaoCobranca/ExpedicaoCobrancaLog:
    uma linha de status por (processo, modulo) + historico append-only de
    comentarios em ComexFollowUpLog."""

    __tablename__ = "comex_follow_up"

    id = db.Column(db.Integer, primary_key=True)
    processo_id = db.Column(db.Integer, db.ForeignKey("comex_processo.id"), nullable=False, index=True)
    # instrucao | coleta | em_transito | desembarque | desembaraco
    modulo = db.Column(db.String(30), nullable=False, index=True)
    status_ok = db.Column(db.Boolean, nullable=False, default=False)

    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    atualizado_em = db.Column(db.DateTime, default=agora_br, nullable=False)

    __table_args__ = (
        db.UniqueConstraint("processo_id", "modulo", name="uq_comex_follow_up_processo_modulo"),
    )

    logs = db.relationship(
        "ComexFollowUpLog",
        backref="follow_up",
        cascade="all, delete-orphan",
        order_by="ComexFollowUpLog.criado_em",
    )


class ComexFollowUpLog(db.Model):
    """Historico append-only de comentarios/anexos de um ComexFollowUp -
    nunca sobrescreve, cada acao do operador vira uma linha nova."""

    __tablename__ = "comex_follow_up_log"

    id = db.Column(db.Integer, primary_key=True)
    follow_up_id = db.Column(db.Integer, db.ForeignKey("comex_follow_up.id"), nullable=False, index=True)
    texto = db.Column(db.Text, default="")
    documento_file_name = db.Column(db.String(260))
    documento_file_path = db.Column(db.String(500))
    autor = db.Column(db.String(100), default="")
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)


class ComexLembrete(db.Model):
    """Lembrete automatico disparado ao concluir uma etapa (ex.: Desembarque
    concluido dispara lembrete de inicio de desembaraco; Desembaraco
    concluido dispara lembrete de entrega)."""

    __tablename__ = "comex_lembrete"

    id = db.Column(db.Integer, primary_key=True)
    processo_id = db.Column(db.Integer, db.ForeignKey("comex_processo.id"), nullable=False, index=True)
    tipo = db.Column(db.String(40), nullable=False)  # inicio_desembaraco | entrega
    destinatario = db.Column(db.String(255))
    enviado_em = db.Column(db.DateTime, default=agora_br, nullable=False)


class ComexEntregaFoto(db.Model):
    """Fotos de divergencia registradas no Modulo 8 (Transporte/Entrega) -
    mesmo molde de ExpedicaoRomaneioFotoCarregamento (multiplas fotos por
    processo)."""

    __tablename__ = "comex_entrega_foto"

    id = db.Column(db.Integer, primary_key=True)
    processo_id = db.Column(db.Integer, db.ForeignKey("comex_processo.id"), nullable=False, index=True)
    file_name = db.Column(db.String(260), nullable=False)
    file_path = db.Column(db.String(500), nullable=False)
    uploaded_at = db.Column(db.DateTime, default=agora_br, nullable=False)
    uploaded_by = db.Column(db.String(100))


class ComexFornecedor(db.Model):
    """Cadastro de fornecedores do Comex - compartilhado entre modulos.
    Modulo 2 (PO): qualquer fornecedor ativo pode ser selecionado pra
    pre-preencher o(s) e-mail(s) de envio. Modulo 3 (Cotacao): a selecao
    multipla pro envio em lote filtra so os do tipo "Freight Forwarder"."""

    __tablename__ = "comex_fornecedor"

    id = db.Column(db.Integer, primary_key=True)
    razao_social = db.Column(db.String(200), nullable=False, index=True)
    nome_fantasia = db.Column(db.String(200), index=True)
    cnpj = db.Column(db.String(20), index=True)
    # Um ou mais enderecos separados por ";" - mesmo padrao ja usado em
    # ComexProcesso.po_destinatarios_email.
    email = db.Column(db.String(300))
    telefone = db.Column(db.String(40))
    # Freight Forwarder | Transportador | Prod/Dist (ver TIPOS_FORNECEDOR
    # em comex_fornecedor_service.py)
    tipo_fornecedor = db.Column(db.String(30), nullable=False, index=True)
    ativo = db.Column(db.Boolean, nullable=False, default=True, index=True)
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    criado_por = db.Column(db.String(100))
    atualizado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    atualizado_por = db.Column(db.String(100))


class ComexEmbarquePo(db.Model):
    """PO de outro processo incluida no embarque/cotacao de um processo
    principal (mesmo fornecedor, PO finalizada, antes da Instrucao). O
    incluido some da lista e segue o principal - um embarque so'. Remover
    devolve ele ao proprio status (que nunca e' alterado enquanto incluido).
    Diferente das OCs combinadas na PO (po_processo_principal_id): aqui cada
    processo mantem a sua PO."""

    __tablename__ = "comex_embarque_po"

    id = db.Column(db.Integer, primary_key=True)
    principal_id = db.Column(db.Integer, db.ForeignKey("comex_processo.id"), nullable=False, index=True)
    processo_id = db.Column(db.Integer, db.ForeignKey("comex_processo.id"), nullable=False, unique=True)
    incluido_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    incluido_por = db.Column(db.String(100))

    principal = db.relationship("ComexProcesso", foreign_keys=[principal_id],
                                backref=db.backref("pos_embarque", order_by="ComexEmbarquePo.id"))
    processo = db.relationship("ComexProcesso", foreign_keys=[processo_id],
                               backref=db.backref("embarque_principal", uselist=False))


class ComexCotacaoComposicao(db.Model):
    """POs que faziam parte do embarque quando o link de cotacao foi gerado
    (JSON: [{processo_id, id_op, po_numero, valor_usd}]) - pra saber com que
    base o forwarder cotou se POs entrarem/sairem depois."""

    __tablename__ = "comex_cotacao_composicao"

    id = db.Column(db.Integer, primary_key=True)
    cotacao_id = db.Column(db.Integer, db.ForeignKey("comex_cotacao.id"), nullable=False, unique=True)
    pos = db.Column(db.Text, nullable=False)

    cotacao = db.relationship("ComexCotacao", backref=db.backref("composicao", uselist=False))


class ComexProvisao(db.Model):
    """Provisao de custo da importacao, gravada como retrato (cambio,
    aliquotas e valores da epoca). Recalcular cria nova versao; a ultima e'
    a vigente. Resumo em colunas (pra gestao financeira somar) e o calculo
    completo dos dois modelos em `resultado` (JSON)."""

    __tablename__ = "comex_provisao"

    id = db.Column(db.Integer, primary_key=True)
    processo_id = db.Column(db.Integer, db.ForeignKey("comex_processo.id"), nullable=False, index=True)
    versao = db.Column(db.Integer, nullable=False)
    modelo = db.Column(db.String(12), nullable=False)  # despachante | courier
    incoterm = db.Column(db.String(10))
    ptax = db.Column(db.Float, nullable=False)
    impostos_brl = db.Column(db.Float, nullable=False)  # II+IPI+PIS+COFINS+ICMS+taxas
    frete_brl = db.Column(db.Float)                     # cotacao escolhida (PTAX + markup)
    despesas_brl = db.Column(db.Float)
    parametros = db.Column(db.Text)
    resultado = db.Column(db.Text)
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    criado_por = db.Column(db.String(100))
    email_enviado = db.Column(db.Boolean)
    email_erro = db.Column(db.String(500))

    processo = db.relationship("ComexProcesso", backref=db.backref("provisoes", order_by="ComexProvisao.versao"))


class ComexRealizado(db.Model):
    """Custo realizado da importacao. Impostos federais lidos da DUIMP
    (formal) ou DIR (courier); ICMS, fatura do frete e despesas digitados
    (nao vem na DUIMP/DIR). Um por processo, editavel."""

    __tablename__ = "comex_realizado"

    id = db.Column(db.Integer, primary_key=True)
    processo_id = db.Column(db.Integer, db.ForeignKey("comex_processo.id"), nullable=False, unique=True)
    documento_tipo = db.Column(db.String(6))  # DUIMP | DIR
    documento_numero = db.Column(db.String(40))
    documento_nome = db.Column(db.String(255))
    documento_arquivo = db.Column(db.LargeBinary().with_variant(LONGBLOB, "mysql"))
    referencia_importador = db.Column(db.String(80))
    cambio = db.Column(db.Float)
    ii = db.Column(db.Float)
    ipi = db.Column(db.Float)
    pis = db.Column(db.Float)
    cofins = db.Column(db.Float)
    taxa_siscomex = db.Column(db.Float)
    afrmm = db.Column(db.Float)
    cbs_ibs = db.Column(db.Float)
    multas = db.Column(db.Float)
    icms = db.Column(db.Float)
    icms_guia_nome = db.Column(db.String(255))
    icms_guia_arquivo = db.Column(db.LargeBinary().with_variant(LONGBLOB, "mysql"))
    frete_fatura_brl = db.Column(db.Float)
    frete_fatura_nome = db.Column(db.String(255))
    frete_fatura_arquivo = db.Column(db.LargeBinary().with_variant(LONGBLOB, "mysql"))
    despesa_despachante = db.Column(db.Float)
    despesa_armazenagem = db.Column(db.Float)
    despesa_capatazia = db.Column(db.Float)
    despesa_outras = db.Column(db.Float)
    despesas_nome = db.Column(db.String(255))
    despesas_arquivo = db.Column(db.LargeBinary().with_variant(LONGBLOB, "mysql"))
    atualizado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    atualizado_por = db.Column(db.String(100))

    processo = db.relationship("ComexProcesso", backref=db.backref("realizado", uselist=False))


class ComexForwarderMarkup(db.Model):
    """Markup (%) que o Freight Forwarder cobra sobre a PTAX pra converter o
    frete. A analise de propostas e a provisao convertem o frete por
    PTAX x (1 + markup); impostos usam a PTAX pura. Tabela a parte pra nao
    precisar de migration em comex_fornecedor."""

    __tablename__ = "comex_forwarder_markup"

    id = db.Column(db.Integer, primary_key=True)
    fornecedor_id = db.Column(db.Integer, db.ForeignKey("comex_fornecedor.id"), nullable=False, unique=True)
    markup_pct = db.Column(db.Float, nullable=False)  # 3.0 = 3%

    fornecedor = db.relationship("ComexFornecedor", backref=db.backref("markup", uselist=False))


class ComexDocumento(db.Model):
    """Documento anexado ao processo em QUALQUER modulo do workflow (nota
    fiscal, BL/AWB, invoice, packing list, comprovante etc.) - requisito
    geral do Comex: todo modulo precisa ter uma funcao de anexar documento.

    Guardado direto no banco (coluna `dados`, BLOB) - decisao deliberada pra
    nao depender de credencial/quota de Google Drive nem de disco persistente
    no servidor (ver conversa de 03/09: service account sem cota propria
    quebrava o upload). `file_path`/`file_name` continuam existindo so pra
    documentos antigos, anexados antes dessa mudanca, que ainda apontam pro
    Google Drive ou disco local (ver expedicao_photo_storage.py) - por isso
    `file_path` fica "" (nao NULL) nos anexados via banco."""

    __tablename__ = "comex_documento"

    id = db.Column(db.Integer, primary_key=True)
    processo_id = db.Column(db.Integer, db.ForeignKey("comex_processo.id"), nullable=False, index=True)
    modulo = db.Column(db.String(20), nullable=False, index=True)  # OC | PO | Cotacao | ... (ver MODULOS_SEQUENCIA)
    titulo = db.Column(db.String(200))  # descricao livre opcional (ex.: "Invoice assinada")
    file_name = db.Column(db.String(260), nullable=False)
    file_path = db.Column(db.String(500), nullable=False)  # "" para documentos guardados em `dados`
    dados = db.Column(db.LargeBinary().with_variant(LONGBLOB, "mysql"))  # conteudo do arquivo, direto no banco
    mimetype = db.Column(db.String(120))
    uploaded_at = db.Column(db.DateTime, default=agora_br, nullable=False)
    uploaded_by = db.Column(db.String(100))


class ComexComentario(db.Model):
    """Comentario livre do operador sobre o processo (requisito geral do
    Comex) - NAO e por modulo: e um unico historico append-only por
    processo, exibido igual em qualquer modal do workflow (OC, PO,
    Cotacao, Instrucao, ...), pra registrar o que aconteceu ao longo do
    processo sem depender de em qual etapa ele esta agora."""

    __tablename__ = "comex_comentario"

    id = db.Column(db.Integer, primary_key=True)
    processo_id = db.Column(db.Integer, db.ForeignKey("comex_processo.id"), nullable=False, index=True)
    texto = db.Column(db.Text, nullable=False)
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    criado_por = db.Column(db.String(100))


class DivergenciaPedidoAprovacao(db.Model):
    """Aprovacao de Compras (via Teams) para NF com divergencia de
    quantidade/valor entre XML e pedido de compra. Enquanto status=='Pendente'
    a NF fica bloqueada em /api/xml_auditor/liberar. Resposta chega via
    webhook do Power Automate (POST /api/xml_auditor/divergencia/webhook-decisao)."""

    __tablename__ = "divergencia_pedido_aprovacao"

    id = db.Column(db.Integer, primary_key=True)
    numero_nota = db.Column(db.String(20), nullable=False, index=True)
    pedido_compra = db.Column(db.String(200))
    fornecedor = db.Column(db.String(100))
    detalhe = db.Column(db.Text)  # resumo textual das linhas divergentes, para o card do Teams
    status = db.Column(db.String(20), nullable=False, default="Pendente", index=True)  # Pendente | Aprovado | Rejeitado
    solicitado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    respondido_por = db.Column(db.String(160))
    respondido_em = db.Column(db.DateTime)
    motivo_resposta = db.Column(db.String(500))
    # Confirma que o aviso REALMENTE saiu pro Teams (envio sincrono). Se False,
    # a proxima consulta tenta reenviar em vez de desistir pra sempre.
    teams_notificado = db.Column(db.Boolean, nullable=False, default=False)
    # Token da URL publica de aprovacao (o link enviado no Teams). Quem tem o
    # link ve a NF; alem disso a tela exige login+senha do Sync pra aprovar.
    token = db.Column(db.String(64), unique=True, index=True)
    # Numero de NF nao e unico entre fornecedores: sem o CNPJ a tela de
    # aprovacao misturava itens de NFs homonimas. Nulo em registros antigos.
    cnpj_emitente = db.Column(db.String(14), index=True)


class OcorrenciaRecebimento(db.Model):
    """Divergência encontrada na conferência física, tratada por Compras.

    Abre sozinha quando o conferente grava a conferência com divergência
    (falta, sobra, avaria...), registra divergência de produto ou recusa a
    mercadoria - e avisa no mesmo grupo do Teams da divergência XML x pedido.
    Compras diz o que será feito (acao) e vai atualizando a situação (status);
    cada mudança vira um OcorrenciaRecebimentoEvento (linha do tempo).

    Se Compras decide "Devolver totalmente", a ocorrência passa para
    AguardandoFiscal: o Fiscal informa a recusa da NF ou a NF de devolução
    emitida, e só então ela fecha. Enquanto Compras não escolhe a ação
    (acao vazia), a NF não pode ser lançada.

    Uma ocorrência aberta por NF (numero + CNPJ): nova divergência na mesma NF
    (recontagem depois de estorno) entra como item na ocorrência aberta."""

    __tablename__ = "ocorrencia_recebimento"

    id = db.Column(db.Integer, primary_key=True)
    numero_nota = db.Column(db.String(20), nullable=False, index=True)
    cnpj_emitente = db.Column(db.String(14), index=True)
    fornecedor = db.Column(db.String(160))
    pedido_compra = db.Column(db.String(200))
    origem = db.Column(db.String(30), nullable=False, default="Conferencia")  # Conferencia | DivergenciaProduto | Recusa
    # Aberta | EmTratativa | AguardandoFornecedor | AguardandoFiscal | Resolvida | Cancelada
    status = db.Column(db.String(30), nullable=False, default="Aberta", index=True)
    # Reposicao | NotaDebito | DevolucaoTotal | AceitarDiferenca | Outro (vazio até Compras decidir)
    acao = db.Column(db.String(30))
    responsavel = db.Column(db.String(100))
    previsao = db.Column(db.Date)
    aberta_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    aberta_por = db.Column(db.String(100))
    atualizado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    atualizado_por = db.Column(db.String(100))
    resolvida_em = db.Column(db.DateTime)
    ultimo_lembrete_em = db.Column(db.DateTime)
    # Etapa do Fiscal (só quando acao == DevolucaoTotal)
    fiscal_tipo = db.Column(db.String(20))  # Recusa | NFDevolucao
    fiscal_numero_nf = db.Column(db.String(30))
    fiscal_data = db.Column(db.Date)
    fiscal_observacao = db.Column(db.String(500))
    fiscal_por = db.Column(db.String(100))
    fiscal_em = db.Column(db.DateTime)

    itens = db.relationship("OcorrenciaRecebimentoItem", backref="ocorrencia", cascade="all, delete-orphan",
                            order_by="OcorrenciaRecebimentoItem.id")
    eventos = db.relationship("OcorrenciaRecebimentoEvento", backref="ocorrencia", cascade="all, delete-orphan",
                              order_by="OcorrenciaRecebimentoEvento.id")


class OcorrenciaRecebimentoItem(db.Model):
    __tablename__ = "ocorrencia_recebimento_item"

    id = db.Column(db.Integer, primary_key=True)
    ocorrencia_id = db.Column(db.Integer, db.ForeignKey("ocorrencia_recebimento.id"), nullable=False, index=True)
    log_divergencia_id = db.Column(db.Integer, index=True)  # LogDivergencia de origem (evita duplicar)
    descricao = db.Column(db.String(300))
    qtd_esperada = db.Column(db.Float)
    qtd_contada = db.Column(db.Float)
    motivo_tipo = db.Column(db.String(80))
    destino_fisico = db.Column(db.String(80))
    evidencia_path = db.Column(db.String(300))
    registrado_por = db.Column(db.String(100))
    registrado_em = db.Column(db.DateTime, default=agora_br, nullable=False)


class OcorrenciaRecebimentoEvento(db.Model):
    __tablename__ = "ocorrencia_recebimento_evento"

    id = db.Column(db.Integer, primary_key=True)
    ocorrencia_id = db.Column(db.Integer, db.ForeignKey("ocorrencia_recebimento.id"), nullable=False, index=True)
    em = db.Column(db.DateTime, default=agora_br, nullable=False)
    usuario = db.Column(db.String(100))
    tipo = db.Column(db.String(20), nullable=False)  # Abertura | NovosItens | Atualizacao | Fiscal | Lembrete | Estorno | Reabertura
    status_anterior = db.Column(db.String(30))
    status_novo = db.Column(db.String(30))
    acao = db.Column(db.String(30))
    comentario = db.Column(db.String(1000))


class DivergenciaVinculoAjuste(db.Model):
    """Historico dos ajustes de vinculo NF x pedido feitos por Compras na tela
    de aprovacao da divergencia (/aprovar-divergencia/<token>). Uma linha por
    mudanca: troca do conjunto de pedidos da NF ou da linha de OC de um item.
    Textos de/para ja legiveis ("OC 12717 · linha 2 · COD") porque o indice
    gravado no item so faz sentido junto com o conjunto de pedidos da epoca."""

    __tablename__ = "divergencia_vinculo_ajuste"

    id = db.Column(db.Integer, primary_key=True)
    divergencia_id = db.Column(db.Integer, nullable=False, index=True)
    numero_nota = db.Column(db.String(20), nullable=False, index=True)
    item_nota_id = db.Column(db.Integer, index=True)  # None = mudanca do conjunto de pedidos
    item_codigo = db.Column(db.String(80))
    de = db.Column(db.String(300))
    para = db.Column(db.String(300))
    usuario = db.Column(db.String(160), nullable=False)
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)


class ChapaAuditoria(db.Model):
    """Histórico permanente; sem FK para sobreviver à exclusão da NF e do cálculo."""
    id = db.Column(db.Integer, primary_key=True)
    item_nota_id = db.Column(db.Integer, nullable=False, index=True)
    numero_nota = db.Column(db.String(20), index=True)
    codigo = db.Column(db.String(120), index=True)
    descricao = db.Column(db.String(200))
    ar = db.Column(db.String(100))
    acao = db.Column(db.String(60), nullable=False)
    usuario = db.Column(db.String(100), nullable=False)
    criado_em = db.Column(db.DateTime, nullable=False, default=agora_br, index=True)
    antes = db.Column(db.JSON)
    depois = db.Column(db.JSON)


class ChapaControleExclusao(db.Model):
    """Exclusão manual da visualização, preservando o recebimento e seus cálculos."""
    id = db.Column(db.Integer, primary_key=True)
    item_nota_id = db.Column(db.Integer, db.ForeignKey('item_nota.id', ondelete='CASCADE'),
                             nullable=False, unique=True)
    usuario = db.Column(db.String(100), nullable=False)
    criado_em = db.Column(db.DateTime, nullable=False, default=agora_br)


class ChapaLoteCorrecao(db.Model):
    """Nº de lote corrigido pelo Admin no Controle de Chapas (só no Sync; o GRV não muda).

    Presa ao lote como o GRV o devolve (NF + código + lote original), não à
    linha do XML: o vínculo XML -> lote é recalculado a cada carga. O lote
    corrigido é o que a tela mostra e o usado pra achar consumo/reserva do lote.
    """
    id = db.Column(db.Integer, primary_key=True)
    numero_nota = db.Column(db.String(20), nullable=False)
    codigo = db.Column(db.String(120), nullable=False)
    lote_original = db.Column(db.String(100), nullable=False)
    lote_corrigido = db.Column(db.String(100), nullable=False)
    usuario = db.Column(db.String(100), nullable=False)
    atualizado_em = db.Column(db.DateTime, nullable=False, default=agora_br, onupdate=agora_br)

    __table_args__ = (
        db.UniqueConstraint('numero_nota', 'codigo', 'lote_original', name='ux_chapa_lote_correcao'),
    )


class ChapaCalculo(db.Model):
    """Cálculo de peso de uma chapa (por lote/NF) no Controle de Chapas.

    Só existe para itens que passaram pela conferência cega marcados como chapa
    (ItemNota.qtd_chapas_und). Guarda os parâmetros do cálculo estilo Vimetal
    (tipo de aço + formato + dimensões) e o peso por peça resultante, para
    comparar o peso calculado (peso/peça × UND) com o peso da NF (KG)."""

    __tablename__ = "chapa_calculo"

    id = db.Column(db.Integer, primary_key=True)
    numero_nota = db.Column(db.String(20), nullable=False, index=True)
    item_nota_id = db.Column(db.Integer, index=True)
    codigo = db.Column(db.String(120), index=True)
    material = db.Column(db.String(40))          # aco_carbono | inox | aluminio | cobre | latao | bronze
    formato = db.Column(db.String(40))           # chapa | bobina | barra_redonda | ...
    dimensoes = db.Column(db.Text)               # JSON {espessura, largura, comprimento, diametro, ...}
    peso_por_peca = db.Column(db.Float)          # kg por peça (saída da calculadora)
    criado_por = db.Column(db.String(100))
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    atualizado_por = db.Column(db.String(100))
    atualizado_em = db.Column(db.DateTime, default=agora_br, onupdate=agora_br)

    __table_args__ = (
        db.UniqueConstraint("numero_nota", "item_nota_id", name="ux_chapa_calculo_item"),
    )

    logs = db.relationship(
        "ChapaCalculoLog",
        backref="calculo",
        cascade="all, delete-orphan",
        order_by="ChapaCalculoLog.alterado_em.desc()",
    )


class ChapaCalculoLog(db.Model):
    """Histórico de alterações dos parâmetros de cálculo de uma chapa."""

    __tablename__ = "chapa_calculo_log"

    id = db.Column(db.Integer, primary_key=True)
    chapa_calculo_id = db.Column(db.Integer, db.ForeignKey("chapa_calculo.id"), nullable=False, index=True)
    alterado_por = db.Column(db.String(100))
    alterado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    dados_anteriores = db.Column(db.Text)  # JSON do estado anterior (vazio na criação)
    dados_novos = db.Column(db.Text)       # JSON do estado novo


class EstoquePlanejamentoParametro(db.Model):
    """Parâmetros do estoque mínimo / lote econômico sugeridos na tela de Estoque.

    Linha única, editada só por Admin. As sugestões em si não são gravadas:
    saem do histórico do GRV a cada carga, então nunca ficam fora de sincronia.
    Os padrões (custo do pedido, 25% a.a., 98/95/90% por curva ABC) foram
    combinados com a logística em 28/09/2026; o custo do pedido é provisório.
    """

    __tablename__ = "estoque_planejamento_parametro"

    id = db.Column(db.Integer, primary_key=True)
    custo_pedido = db.Column(db.Float, nullable=False, default=150.0)
    taxa_manutencao_pct = db.Column(db.Float, nullable=False, default=25.0)
    nivel_servico_a_pct = db.Column(db.Float, nullable=False, default=98.0)
    nivel_servico_b_pct = db.Column(db.Float, nullable=False, default=95.0)
    nivel_servico_c_pct = db.Column(db.Float, nullable=False, default=90.0)
    lead_time_padrao_dias = db.Column(db.Integer, nullable=False, default=15)
    # Pedido da logística em 17/11/2026 (colunas criadas no bootstrap):
    # janela de meses fechados de todas as contas; lote limitado a N meses de
    # consumo (o teto é mínimo + lote); slow mover = saldo para mais de N
    # meses; crescimento de vendas previsto, que escala o consumo.
    janela_meses = db.Column(db.Integer, nullable=False, default=12)
    cobertura_lote_meses = db.Column(db.Float, nullable=False, default=3.0)
    slow_mover_meses = db.Column(db.Float, nullable=False, default=6.0)
    crescimento_vendas_pct = db.Column(db.Float, nullable=False, default=0.0)
    atualizado_por = db.Column(db.String(100))
    atualizado_em = db.Column(db.DateTime, default=agora_br, onupdate=agora_br)


class EstoqueParametroItem(db.Model):
    """Ajuste do planejamento de um item, por cima do parâmetro geral (só Admin).

    `cobertura_lote_meses` vazio = vale o geral. `fora_analise` tira o item do
    slow mover e do excedente: é ativo da empresa cadastrado como produto
    (o misturador planetário somava R$ 219 mil de "excesso" na análise de
    outubro/2026).
    """

    __tablename__ = "estoque_parametro_item"

    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(60), nullable=False, unique=True)  # sem pontuação, igual ao kardex
    codigo_exibicao = db.Column(db.String(60))
    cobertura_lote_meses = db.Column(db.Float)
    fora_analise = db.Column(db.Boolean, nullable=False, default=False)
    # Descontinuado (17/11/2026): minimo, lote e maximo zero - nunca mais
    # pede compra nem alerta, e o saldo que restar e' todo excedente.
    nao_comprar = db.Column(db.Boolean, nullable=False, default=False)
    # Múltiplo de compra na unidade do item (18/11/2026): barra só vem em
    # 6.000 mm. Vazio = o lido da descrição ("6M", "X 1000MM"), se houver.
    multiplo_compra = db.Column(db.Float)
    # Desconsiderar da contabilidade (dez/2026): sai do valor do estoque, como
    # na planilha da contabilidade, mas segue no planejamento de compra.
    desconsiderar_contabilidade = db.Column(db.Boolean, nullable=False, default=False)
    observacao = db.Column(db.String(300))
    atualizado_por = db.Column(db.String(100))
    atualizado_em = db.Column(db.DateTime, default=agora_br, onupdate=agora_br)


class EstoqueMinimoLoteGrvEnvio(db.Model):
    """Log de cada envio de estoque mínimo/lote econômico ao GRV (04/12/2026).

    Nada vai para o GRV sem alguém autorizar na aba "Mínimo e lote" do
    Estoque: o Sync só lista onde o sugerido difere do GRV. Cada autorização
    vira uma linha aqui, com quem autorizou, o valor que o GRV tinha, o
    sugerido e o que foi enviado (quem autoriza pode mudar o sugerido), e a
    resposta do GRV. Campo não enviado fica nulo nas três colunas dele.

    Também serve de valor atual do GRV enquanto a foto do Estoque é anterior
    ao envio: sem isso o item voltaria para a lista até a próxima foto.
    """

    __tablename__ = "estoque_minimo_lote_grv_envio"

    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(60), nullable=False, index=True)  # como no GRV (28-02-00071)
    descricao = db.Column(db.String(300))
    unidade = db.Column(db.String(10))
    visao = db.Column(db.String(30))
    minimo_anterior = db.Column(db.Float)
    minimo_sugerido = db.Column(db.Float)
    minimo_enviado = db.Column(db.Float)
    lote_anterior = db.Column(db.Float)
    lote_sugerido = db.Column(db.Float)
    lote_enviado = db.Column(db.Float)
    autorizado_por = db.Column(db.String(100), nullable=False)
    autorizado_em = db.Column(db.DateTime, nullable=False, default=agora_br, index=True)
    sucesso = db.Column(db.Boolean, nullable=False, default=False)
    erro = db.Column(db.String(500))


class EstoqueMinimoLoteAutomatico(db.Model):
    """Item cujo mínimo/lote o Sync grava no GRV sozinho, todo dia (04/12/2026).

    Quem tem a permissão de autorizar escolhe os itens em que confia no
    cálculo. A rotina diária (scripts/minimo_lote_diario.py) grava o sugerido
    sem pedir autorização e registra em EstoqueMinimoLoteGrvEnvio em nome de
    quem ligou. Item que fica fora do comum não vai sozinho: espera alguém.
    Desligar não apaga a linha (ativo=False): fica quem ligou e quem desligou.
    """

    __tablename__ = "estoque_minimo_lote_automatico"

    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(60), nullable=False, unique=True)  # como no GRV
    ativo = db.Column(db.Boolean, nullable=False, default=True)
    ligado_por = db.Column(db.String(100))
    ligado_em = db.Column(db.DateTime)
    desligado_por = db.Column(db.String(100))
    desligado_em = db.Column(db.DateTime)


class EstoqueMinimoLoteAviso(db.Model):
    """O que a Bia já avisou a cada pessoa sobre mínimo/lote (04/12/2026).

    `chave`: "dia:<aaaa-mm-dd>" para o resumo do dia e
    "fora:<código>:<mínimo>:<lote>" para item fora do comum - se o sugerido
    mudar, a chave muda e ela avisa de novo - e "perto:<aaaa-mm-dd>:<código>"
    para curva A perto do mínimo, lembrado todo dia. Uma linha por pessoa: quem
    autoriza são poucos e cada um precisa receber o aviso uma vez.
    """

    __tablename__ = "estoque_minimo_lote_aviso"
    __table_args__ = (db.UniqueConstraint("username", "chave", name="ux_estoque_minimo_lote_aviso"),)

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(100), nullable=False, index=True)
    chave = db.Column(db.String(150), nullable=False)
    avisado_em = db.Column(db.DateTime, nullable=False, default=agora_br)


class EstoqueTelaFoto(db.Model):
    """Foto do que a tela de Estoque busca no GRV, uma linha por visão.

    Saldo, consumo, reservas, OCs e histórico atravessam a bridge e levavam
    minutos; a tela abre com a foto e pede a atualização por trás quando ela
    envelhece. Guarda o dado cru, não o resultado: as contas (parâmetros e
    ajustes por item) rodam na leitura e mudam na hora.
    """

    __tablename__ = "estoque_tela_foto"

    id = db.Column(db.Integer, primary_key=True)
    visao = db.Column(db.String(40), nullable=False, unique=True)
    dados = db.Column(db.LargeBinary().with_variant(LONGBLOB, "mysql"))  # JSON comprimido (zlib)
    gerado_em = db.Column(db.DateTime)
    gerado_por = db.Column(db.String(100))
    # Trava da atualização: preenchido enquanto alguém atualiza.
    atualizando_desde = db.Column(db.DateTime)
    atualizando_por = db.Column(db.String(100))
    erro = db.Column(db.String(500))
    erro_em = db.Column(db.DateTime)


class EstoqueValorDiario(db.Model):
    """Valor do estoque de cada visão, um por dia: a linha "valor em estoque"
    do painel. O GRV não guarda o saldo de meses passados; aqui ele começa a
    ser gravado em 17/11/2026, sempre que a foto da visão é atualizada (o
    último do dia vale). Dia em que ninguém abre a tela fica sem registro.
    """

    __tablename__ = "estoque_valor_diario"
    __table_args__ = (db.UniqueConstraint("data", "visao", name="ux_estoque_valor_diario_data_visao"),)

    id = db.Column(db.Integer, primary_key=True)
    data = db.Column(db.Date, nullable=False)
    visao = db.Column(db.String(40), nullable=False)
    valor = db.Column(db.Float, nullable=False)  # saldo total x custo do GRV
    itens = db.Column(db.Integer, nullable=False, default=0)  # itens com saldo
    atualizado_em = db.Column(db.DateTime, default=agora_br, onupdate=agora_br)


class EstoqueValorMensalInformado(db.Model):
    """Valor em estoque de um mês fechado, informado à mão por visão. Cobre
    os meses de antes da gravação automática (17/11/2026) e corrige mês
    gravado: quando existe, vale no lugar do EstoqueValorDiario daquele mês."""

    __tablename__ = "estoque_valor_mensal_informado"
    __table_args__ = (db.UniqueConstraint("mes", "visao", name="ux_estoque_valor_mensal_informado_mes_visao"),)

    id = db.Column(db.Integer, primary_key=True)
    mes = db.Column(db.String(7), nullable=False)  # AAAA-MM
    visao = db.Column(db.String(40), nullable=False)
    valor = db.Column(db.Float, nullable=False)
    informado_por = db.Column(db.String(100))
    informado_em = db.Column(db.DateTime, default=agora_br, onupdate=agora_br)


class EstoqueCmvMes(db.Model):
    """Compras (C), devolução de vendas (DV) e devolução de compras (DC) do
    mês por visão do Estoque, do GRV: as partes do CMV do painel que não são
    estoque (CMV = EI + C + DV - DC - EF). Espelho regravado pela
    atualização (services/estoque_cmv_service); a tela só lê daqui."""

    __tablename__ = "estoque_cmv_mes"
    __table_args__ = (db.UniqueConstraint("competencia", "visao", name="ux_estoque_cmv_mes_competencia_visao"),)

    id = db.Column(db.Integer, primary_key=True)
    competencia = db.Column(db.String(7), nullable=False, index=True)  # AAAA-MM
    visao = db.Column(db.String(40), nullable=False)
    compras = db.Column(db.Float, nullable=False, default=0)
    devolucao_vendas = db.Column(db.Float, nullable=False, default=0)
    devolucao_compras = db.Column(db.Float, nullable=False, default=0)
    linhas = db.Column(db.Integer, nullable=False, default=0)
    atualizado_em = db.Column(db.DateTime, default=agora_br, onupdate=agora_br)


class EstoqueCmvSync(db.Model):
    """Cada atualização do EstoqueCmvMes: quando, desde que mês e se deu erro."""

    __tablename__ = "estoque_cmv_sync"

    STATUS_ANDAMENTO = "Em andamento"
    STATUS_OK = "OK"
    STATUS_ERRO = "Erro"

    id = db.Column(db.Integer, primary_key=True)
    status = db.Column(db.String(20), nullable=False, default=STATUS_ANDAMENTO, index=True)
    iniciado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    concluido_em = db.Column(db.DateTime)
    iniciado_por = db.Column(db.String(100))
    desde = db.Column(db.String(7))
    linhas = db.Column(db.Integer)
    erro = db.Column(db.String(500))


class EstoqueConsumoMes(db.Model):
    """Consumo em R$ por mês, item e tipo (com OS, avulsa, NF), do kardex do
    GRV pelo custo da data. Espelho regravado inteiro pela atualização
    (services/estoque_consumo_service); o painel só lê daqui."""

    __tablename__ = "estoque_consumo_mes"

    id = db.Column(db.Integer, primary_key=True)
    competencia = db.Column(db.String(7), nullable=False, index=True)  # AAAA-MM
    codigo = db.Column(db.String(60), nullable=False)
    visao = db.Column(db.String(40), nullable=False)  # visao do Estoque ou "outras"
    tipo = db.Column(db.String(10), nullable=False)  # os | avulsa | nf
    valor = db.Column(db.Float, nullable=False, default=0)
    sem_custo = db.Column(db.Integer, nullable=False, default=0)


class EstoqueConsumoSync(db.Model):
    """Cada atualização do EstoqueConsumoMes."""

    __tablename__ = "estoque_consumo_sync"

    STATUS_ANDAMENTO = "Em andamento"
    STATUS_OK = "OK"
    STATUS_ERRO = "Erro"

    id = db.Column(db.Integer, primary_key=True)
    status = db.Column(db.String(20), nullable=False, default=STATUS_ANDAMENTO, index=True)
    iniciado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    concluido_em = db.Column(db.DateTime)
    iniciado_por = db.Column(db.String(100))
    linhas = db.Column(db.Integer)
    erro = db.Column(db.String(500))


class EstoqueAlertaEstado(db.Model):
    """O que o aviso de estoque por e-mail já comunicou: 1 linha por item em alerta.

    Reserva sem saldo e curva A em alerta são estado do GRV, calculados a cada
    verificação e nunca gravados. Aqui fica só a memória do que já foi avisado:
    sem ela a checagem de reservas (a cada 5 min) mandaria o mesmo e-mail o dia
    inteiro, e o resumo não saberia marcar o que é novo. A linha some quando o
    item sai do alerta - se ele voltar, avisa de novo.
    """

    __tablename__ = "estoque_alerta_estado"
    __table_args__ = (
        db.UniqueConstraint("tipo", "codigo", name="ux_estoque_alerta_estado_tipo_codigo"),
    )

    id = db.Column(db.Integer, primary_key=True)
    tipo = db.Column(db.String(20), nullable=False)  # reserva | curva_a
    codigo = db.Column(db.String(60), nullable=False)  # sem pontuação, igual ao kardex
    # curva_a: visão do item. Se o histórico de uma família não responder, as
    # linhas dela ficam como estão em vez de sumirem e voltarem como "novo".
    visao = db.Column(db.String(30))
    situacao = db.Column(db.String(20))  # curva_a: abaixo_minimo | critico | zerado
    quantidade = db.Column(db.Float)  # reserva: total reservado no último aviso
    desde = db.Column(db.DateTime, default=agora_br, nullable=False)


class ProducaoObservacao(db.Model):
    """Observacao operacional da estrutura, mantida no banco do Sync."""

    __tablename__ = "producao_observacao"

    id = db.Column(db.Integer, primary_key=True)
    numero_os = db.Column(db.String(80), nullable=False, index=True)
    aux_code = db.Column(db.Integer, nullable=False, index=True)
    texto = db.Column(db.Text, nullable=False)
    autor = db.Column(db.String(100), nullable=False)
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)


class ProducaoSequencia(db.Model):
    """Etapa manual de montagem, mantida no banco do Sync."""

    __tablename__ = "producao_sequencia"
    id = db.Column(db.Integer, primary_key=True)
    numero_os = db.Column(db.String(80), nullable=False, index=True)
    aux_code = db.Column(db.Integer, nullable=True, index=True)
    posicao = db.Column(db.Integer, nullable=False)
    titulo = db.Column(db.String(240), nullable=False)
    instrucoes = db.Column(db.Text)
    criado_por = db.Column(db.String(100), nullable=False)
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)


class ProducaoOrcamentoArquivo(db.Model):
    """Preferencia reversivel do usuario para o cronograma de entregas."""

    __tablename__ = "producao_orcamento_arquivo"

    id = db.Column(db.Integer, primary_key=True)
    usuario = db.Column(db.String(100), nullable=False, index=True)
    numero_orcamento = db.Column(db.String(80), nullable=False, index=True)
    versao = db.Column(db.String(30), nullable=False, default="")
    ativo = db.Column(db.Boolean, nullable=False, default=True, index=True)
    arquivado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    restaurado_em = db.Column(db.DateTime, nullable=True)
    atualizado_em = db.Column(db.DateTime, default=agora_br, onupdate=agora_br, nullable=False)

    __table_args__ = (
        db.UniqueConstraint(
            "usuario", "numero_orcamento", "versao",
            name="uq_producao_orcamento_arquivo_usuario_orcamento",
        ),
    )


class ProducaoOrcamentoArquivoBloco(db.Model):
    """Arquivamento reversivel de um bloco exato do cronograma."""

    __tablename__ = "producao_orcamento_arquivo_bloco"

    id = db.Column(db.Integer, primary_key=True)
    usuario = db.Column(db.String(100), nullable=False, index=True)
    orcamento_id = db.Column(db.String(80), nullable=False, index=True)
    numero_orcamento = db.Column(db.String(80), nullable=False, index=True)
    versao = db.Column(db.String(30), nullable=False, default="")
    data_entrega = db.Column(db.String(10), nullable=False, default="")
    ativo = db.Column(db.Boolean, nullable=False, default=True, index=True)
    arquivado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    restaurado_em = db.Column(db.DateTime, nullable=True)
    atualizado_em = db.Column(db.DateTime, default=agora_br, onupdate=agora_br, nullable=False)

    __table_args__ = (
        db.UniqueConstraint(
            "usuario", "orcamento_id", "data_entrega",
            name="uq_producao_orcamento_arquivo_bloco_registro_data",
        ),
    )


class RpaExecutor(db.Model):
    __tablename__ = "rpa_executor"

    id = db.Column(db.String(100), primary_key=True)
    ambiente = db.Column(db.String(40), nullable=False, index=True)
    hostname = db.Column(db.String(160), nullable=False)
    usuario_windows = db.Column(db.String(160), nullable=False)
    versao = db.Column(db.String(80))
    desktop_interativo = db.Column(db.Boolean, nullable=False, default=False)
    grv_disponivel = db.Column(db.Boolean, nullable=False, default=False)
    janela_titulo = db.Column(db.String(300))
    janela_hwnd = db.Column(db.String(40))
    erro = db.Column(db.Text)
    ultima_comunicacao = db.Column(db.DateTime, nullable=False, default=agora_br, index=True)
    atualizado_em = db.Column(db.DateTime, nullable=False, default=agora_br, onupdate=agora_br)


class RpaExecucao(db.Model):
    __tablename__ = "rpa_execucao"

    id = db.Column(db.String(36), primary_key=True)
    ambiente = db.Column(db.String(40), nullable=False, index=True)
    usuario_solicitante = db.Column(db.String(100), nullable=False, index=True)
    descricao = db.Column(db.String(80), nullable=False)
    fingerprint = db.Column(db.String(64), nullable=False, index=True)
    payload_json = db.Column(db.Text, nullable=False)
    status = db.Column(db.String(20), nullable=False, default="PENDING", index=True)
    executor_id = db.Column(db.String(100), db.ForeignKey("rpa_executor.id"), index=True)
    tentativas = db.Column(db.Integer, nullable=False, default=0)
    erro = db.Column(db.Text)
    resultado_json = db.Column(db.Text)
    criada_em = db.Column(db.DateTime, nullable=False, default=agora_br, index=True)
    reivindicada_em = db.Column(db.DateTime)
    iniciada_em = db.Column(db.DateTime)
    finalizada_em = db.Column(db.DateTime)
    atualizada_em = db.Column(db.DateTime, nullable=False, default=agora_br, onupdate=agora_br)

    __table_args__ = (
        db.Index("ix_rpa_execucao_fila", "ambiente", "status", "criada_em"),
    )


class AssistenciaProducaoPeca(db.Model):
    """Solicitacao de Producao de Pecas (Assistencia Tecnica).

    Nasce so' pelo EDI (POST /api/edi/assistencia-tecnica/producao-pecas, com
    token) - nao ha cadastro manual na tela. Depois a equipe so' efetiva o
    status: Pendente -> Em andamento -> Em producao -> Concluido. Da pra
    estornar uma etapa (engano) e cancelar com motivo enquanto nao concluiu.
    Cada movimento fica em AssistenciaProducaoPecaHistorico.

    Os dados do EDI sao gravados como vieram. A consulta ao ERP (codigo da
    peca e, se veio, codigo do cliente) e' feita no recebimento e so'
    complementa: `erp_verificado_em` nulo = ERP indisponivel na hora;
    preenchido com `descricao_erp` nulo = codigo nao encontrado no ERP.
    """

    __tablename__ = "assistencia_producao_peca"

    STATUS_PENDENTE = "Pendente"
    STATUS_EM_ANDAMENTO = "Em andamento"
    STATUS_EM_PRODUCAO = "Em produção"
    STATUS_CONCLUIDO = "Concluído"
    STATUS_CANCELADO = "Cancelado"

    id = db.Column(db.Integer, primary_key=True)
    # Identificador do sistema de origem - evita duplicar quando o EDI reenvia.
    id_externo = db.Column(db.String(100), unique=True, index=True)

    cliente = db.Column(db.String(200), nullable=False)
    cliente_codigo = db.Column(db.String(40))
    maquina = db.Column(db.String(200), nullable=False)
    codigo = db.Column(db.String(60), nullable=False, index=True)
    descricao = db.Column(db.String(300), nullable=False)
    motivo = db.Column(db.String(300), nullable=False)
    comentario = db.Column(db.Text)
    prazo = db.Column(db.Date, nullable=False)
    solicitante = db.Column(db.String(120), nullable=False)

    imagem = db.Column(db.LargeBinary().with_variant(LONGBLOB, "mysql"))
    imagem_nome = db.Column(db.String(260))
    imagem_content_type = db.Column(db.String(80))

    descricao_erp = db.Column(db.String(300))
    cliente_nome_erp = db.Column(db.String(200))
    erp_verificado_em = db.Column(db.DateTime)

    status = db.Column(db.String(20), nullable=False, default=STATUS_PENDENTE, index=True)
    recebido_em = db.Column(db.DateTime, nullable=False, default=agora_br)
    atualizado_em = db.Column(db.DateTime)
    atualizado_por = db.Column(db.String(100))
    motivo_cancelamento = db.Column(db.String(500))

    historico = db.relationship(
        "AssistenciaProducaoPecaHistorico",
        backref="solicitacao",
        cascade="all, delete-orphan",
        order_by="AssistenciaProducaoPecaHistorico.id",
    )
    anexos = db.relationship(
        "AssistenciaProducaoPecaAnexo",
        backref="solicitacao",
        cascade="all, delete-orphan",
        order_by="AssistenciaProducaoPecaAnexo.id",
    )


class AssistenciaProducaoPecaHistorico(db.Model):
    """Cada efetivacao/estorno/cancelamento de uma Solicitacao de Producao de
    Pecas - quem, quando, de onde pra onde e o motivo (quando ha)."""

    __tablename__ = "assistencia_producao_peca_historico"

    id = db.Column(db.Integer, primary_key=True)
    solicitacao_id = db.Column(
        db.Integer, db.ForeignKey("assistencia_producao_peca.id"), nullable=False, index=True
    )
    acao = db.Column(db.String(20), nullable=False)  # recebido / efetivado / estornado / cancelado
    status_de = db.Column(db.String(20))
    status_para = db.Column(db.String(20), nullable=False)
    motivo = db.Column(db.String(500))
    usuario = db.Column(db.String(100), nullable=False)
    criado_em = db.Column(db.DateTime, nullable=False, default=agora_br)


class AssistenciaProducaoPecaAnexo(db.Model):
    """Documento de uma Solicitacao de Producao de Pecas (desenho, CAD, PDF,
    foto...). Chega pelo EDI (origem "EDI") ou pela tela (origem "Sync").
    Limite: 10 MB somando os anexos da solicitacao.

    O conteudo fica no banco em partes (AssistenciaProducaoPecaAnexoParte):
    um blob unico grande arrisca o max_allowed_packet do MySQL."""

    __tablename__ = "assistencia_producao_peca_anexo"

    ORIGEM_EDI = "EDI"
    ORIGEM_SYNC = "Sync"

    id = db.Column(db.Integer, primary_key=True)
    solicitacao_id = db.Column(
        db.Integer, db.ForeignKey("assistencia_producao_peca.id"), nullable=False, index=True
    )
    nome = db.Column(db.String(260), nullable=False)
    content_type = db.Column(db.String(120), nullable=False)
    tamanho = db.Column(db.BigInteger, nullable=False, default=0)
    origem = db.Column(db.String(10), nullable=False)
    enviado_por = db.Column(db.String(100), nullable=False)
    enviado_em = db.Column(db.DateTime, nullable=False, default=agora_br)


class AssistenciaProducaoPecaAnexoParte(db.Model):
    """Pedaco (ate' 2 MB) do conteudo de um anexo, na ordem. Sem relationship
    de proposito: carregar as partes junto com o anexo traria o arquivo inteiro pra
    memoria so' pra listar - o service le e apaga por consulta."""

    __tablename__ = "assistencia_producao_peca_anexo_parte"

    id = db.Column(db.Integer, primary_key=True)
    anexo_id = db.Column(
        db.Integer, db.ForeignKey("assistencia_producao_peca_anexo.id"), nullable=False, index=True
    )
    ordem = db.Column(db.Integer, nullable=False)
    dados = db.Column(db.LargeBinary().with_variant(LONGBLOB, "mysql"), nullable=False)


class CargoAcesso(db.Model):
    """Cargo (perfil de acesso) criado pela Gestao de Acessos, alem dos
    fixos de auth.BASE_ROLE_PERMISSIONS. Nasce sem permissao nenhuma: o que
    ele pode fazer vem so' das excecoes por cargo em PermissaoAcesso."""

    __tablename__ = "cargo_acesso"

    id = db.Column(db.Integer, primary_key=True)
    nome = db.Column(db.String(60), nullable=False, unique=True, index=True)
    criado_por = db.Column(db.String(100))
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)


class InventarioGeral(db.Model):
    """Inventario geral (Logistica > Inventario) - conta todos os itens com
    saldo no deposito principal de uma vez, com o estoque parado.

    A 1a contagem e' o saldo do CPS lido pela API na abertura (estatico); a
    2a e a 3a sao cegas e de pessoas diferentes. Duas contagens iguais
    encerram o item (ver services/inventario_geral_service). Sem fluxo de
    gestor/Finance: no fim o resultado vai pro CPS pela API (/simular e
    /aplicar) e o retorno fica registrado em InventarioGeralEnvio."""

    __tablename__ = "inventario_geral"

    STATUS_ABERTO = "Em contagem"
    STATUS_FINALIZADO = "Finalizado"
    STATUS_ENVIADO = "Enviado ao ERP"
    STATUS_ENCERRADO = "Encerrado"  # ultimo passo - com ou sem envio ao ERP
    STATUS_CANCELADO = "Cancelado"  # desistiu antes de aplicar no ERP (motivo em InventarioGeralCancelamento)

    id = db.Column(db.Integer, primary_key=True)
    descricao = db.Column(db.String(160))
    status = db.Column(db.String(20), nullable=False, default=STATUS_ABERTO, index=True)
    aberto_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    aberto_por = db.Column(db.String(100))
    finalizado_em = db.Column(db.DateTime)
    finalizado_por = db.Column(db.String(100))

    itens = db.relationship("InventarioGeralItem", backref="inventario", cascade="all, delete-orphan",
                            order_by="InventarioGeralItem.id")
    envios = db.relationship("InventarioGeralEnvio", backref="inventario", cascade="all, delete-orphan",
                             order_by="InventarioGeralEnvio.id")


class InventarioGeralItem(db.Model):
    """Uma linha a contar: produto (sem lote) ou produto + lote. A 1a contagem
    (qtde_sistema) e' o retrato da API na abertura; achado no fisico sem
    saldo entra com qtde_sistema = 0 (adicionado_manual)."""

    __tablename__ = "inventario_geral_item"

    STATUS_PENDENTE = "Pendente"                 # falta a 2a contagem
    STATUS_AGUARDA_3A = "Aguardando 3ª"          # 2a nao bateu com o sistema
    STATUS_CONFERE = "Confere com o sistema"     # 2a ou 3a = 1a
    STATUS_DIVERGENCIA = "Divergência confirmada"  # 3a = 2a (!= 1a)
    STATUS_SEM_CORRESPONDENCIA = "Sem correspondência"  # nenhuma bateu

    id = db.Column(db.Integer, primary_key=True)
    inventario_id = db.Column(db.Integer, db.ForeignKey("inventario_geral.id"), nullable=False, index=True)
    cod_produto = db.Column(db.Integer, nullable=False, index=True)
    codigo_interno = db.Column(db.String(60), index=True)
    descricao = db.Column(db.String(300))
    unidade = db.Column(db.String(20))
    tipo_controle = db.Column(db.Integer, nullable=False, default=0)
    lote = db.Column(db.String(120))
    qtde_sistema = db.Column(db.Float, nullable=False, default=0)  # 1a contagem
    adicionado_manual = db.Column(db.Boolean, nullable=False, default=False)
    adicionado_por = db.Column(db.String(100))

    contagem2 = db.Column(db.Float)
    contagem2_por = db.Column(db.String(100))
    contagem2_em = db.Column(db.DateTime)
    contagem3 = db.Column(db.Float)
    contagem3_por = db.Column(db.String(100))
    contagem3_em = db.Column(db.DateTime)
    recontagens = db.Column(db.Integer, nullable=False, default=0)

    status = db.Column(db.String(30), nullable=False, default=STATUS_PENDENTE, index=True)
    qtde_final = db.Column(db.Float)


class InventarioGeralProduto(db.Model):
    """Retrato da API de TODOS os produtos elegiveis na abertura (inclusive
    sem saldo): serve pra achar o item encontrado no fisico sem saldo e
    guarda a versao/saldo que o /aplicar exige."""

    __tablename__ = "inventario_geral_produto"

    id = db.Column(db.Integer, primary_key=True)
    inventario_id = db.Column(db.Integer, db.ForeignKey("inventario_geral.id"), nullable=False, index=True)
    cod_produto = db.Column(db.Integer, nullable=False, index=True)
    codigo_interno = db.Column(db.String(60), index=True)
    descricao = db.Column(db.String(300))
    unidade = db.Column(db.String(20))
    tipo_controle = db.Column(db.Integer, nullable=False, default=0)
    qtde_total = db.Column(db.Float, nullable=False, default=0)
    versao = db.Column(db.String(80))

    __table_args__ = (db.UniqueConstraint("inventario_id", "cod_produto", name="uq_inv_geral_produto"),)


class InventarioGeralEnvio(db.Model):
    """Cada chamada de /simular ou /aplicar no CPS: payload enviado e retorno.
    O payload fica gravado ANTES do /aplicar - se der timeout, reenvia o
    mesmo JSON com a mesma referencia (regra da API, nao duplica)."""

    __tablename__ = "inventario_geral_envio"

    id = db.Column(db.Integer, primary_key=True)
    inventario_id = db.Column(db.Integer, db.ForeignKey("inventario_geral.id"), nullable=False, index=True)
    tipo = db.Column(db.String(10), nullable=False)  # simular | aplicar
    referencia = db.Column(db.String(80), nullable=False, index=True)
    payload = db.Column(db.Text, nullable=False)
    resposta = db.Column(db.Text)
    http_status = db.Column(db.Integer)
    status = db.Column(db.String(30))  # SIMULADO_SEM_GRAVAR | APLICADO | ERRO
    enviado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    enviado_por = db.Column(db.String(100))


class InventarioGeralLeitura(db.Model):
    """Uma leitura do operador: local + item (+ lote) + quantidade. A 2a e a
    3a contagem do item sao a SOMA das leituras de todos os locais na rodada
    (o ERP nao tem saldo por local - o local nasce aqui). Leitura de outra
    recontagem fica guardada so' como historico dos locais."""

    __tablename__ = "inventario_geral_leitura"

    id = db.Column(db.Integer, primary_key=True)
    inventario_id = db.Column(db.Integer, db.ForeignKey("inventario_geral.id"), nullable=False, index=True)
    item_id = db.Column(db.Integer, db.ForeignKey("inventario_geral_item.id"), nullable=False, index=True)
    rodada = db.Column(db.Integer, nullable=False)  # 2 ou 3
    recontagem = db.Column(db.Integer, nullable=False, default=0)  # item.recontagens na hora da leitura
    local = db.Column(db.String(80), nullable=False, index=True)
    quantidade = db.Column(db.Float, nullable=False)
    lido_por = db.Column(db.String(100), nullable=False)
    lido_em = db.Column(db.DateTime, default=agora_br, nullable=False)

    item = db.relationship("InventarioGeralItem",
                           backref=db.backref("leituras", cascade="all, delete-orphan", order_by="InventarioGeralLeitura.id"))


class InventarioGeralDistribuicao(db.Model):
    """Parte do inventario geral entregue pelo gestor a um conferente, no
    molde do ciclico: filtro (codigo, familia, grupo, familia + grupo ou
    endereco do GRV) e as linhas codigo + endereco escolhidas. So' orienta:
    o conferente ve a lista dele, mas a leitura continua livre em qualquer
    local (pedido da Logistica em 23/11/2026). Andamento e' calculado das
    leituras, nao gravado."""

    __tablename__ = "inventario_geral_distribuicao"

    id = db.Column(db.Integer, primary_key=True)
    inventario_id = db.Column(db.Integer, db.ForeignKey("inventario_geral.id"), nullable=False, index=True)
    criterio = db.Column(db.String(20), nullable=False)  # codigo | familia | grupo | familia_grupo | endereco
    familia = db.Column(db.String(160))
    grupo = db.Column(db.String(160))
    codigos = db.Column(db.Text)  # criterio "codigo": um por linha
    endereco = db.Column(db.String(120))  # criterio "endereco"
    conferente = db.Column(db.String(80), nullable=False, index=True)
    criado_por = db.Column(db.String(100))
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    cancelado_por = db.Column(db.String(100))
    cancelado_em = db.Column(db.DateTime)

    inventario = db.relationship("InventarioGeral")
    itens = db.relationship("InventarioGeralDistribuicaoItem", backref="distribuicao", cascade="all, delete-orphan",
                            order_by="InventarioGeralDistribuicaoItem.id")


class InventarioGeralDistribuicaoItem(db.Model):
    """Linha distribuida: codigo + endereco do GRV (endereco vazio = codigo
    sem localizacao no GRV)."""

    __tablename__ = "inventario_geral_distribuicao_item"

    id = db.Column(db.Integer, primary_key=True)
    distribuicao_id = db.Column(db.Integer, db.ForeignKey("inventario_geral_distribuicao.id"), nullable=False, index=True)
    codigo = db.Column(db.String(60), nullable=False, index=True)
    descricao = db.Column(db.String(300))
    unidade = db.Column(db.String(20))
    endereco = db.Column(db.String(120), nullable=False, default="")


class InventarioGeralTransferencia(db.Model):
    """Lista passada do 1o para o 2o conferente: quem fez a primeira contagem
    nao faz a segunda (30/11/2026). A ultima linha da distribuicao e' a que
    vale (da' pra trocar o 2o conferente). Tabela a parte pra nao precisar de
    migration."""

    __tablename__ = "inventario_geral_transferencia"

    id = db.Column(db.Integer, primary_key=True)
    distribuicao_id = db.Column(db.Integer, db.ForeignKey("inventario_geral_distribuicao.id"), nullable=False, index=True)
    de = db.Column(db.String(80), nullable=False)
    para = db.Column(db.String(80), nullable=False, index=True)
    nao_lidos = db.Column(db.Integer, nullable=False, default=0)  # linhas sem leitura quando transferiu
    transferido_por = db.Column(db.String(100))
    transferido_em = db.Column(db.DateTime, default=agora_br, nullable=False)

    distribuicao = db.relationship(
        "InventarioGeralDistribuicao",
        backref=db.backref("transferencias", cascade="all, delete-orphan", order_by="InventarioGeralTransferencia.id"))


class InventarioGeralResultado(db.Model):
    """Indicadores congelados no encerramento do inventario geral (tela de
    gestao). Base: linhas concluidas (confere / divergencia confirmada);
    valor = quantidade x custo medio do ERP lido no encerramento. Tabela a
    parte pra nao precisar de migration em inventario_geral."""

    __tablename__ = "inventario_geral_resultado"

    id = db.Column(db.Integer, primary_key=True)
    inventario_id = db.Column(db.Integer, db.ForeignKey("inventario_geral.id"), nullable=False, unique=True)
    encerrado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    encerrado_por = db.Column(db.String(100))
    enviado_ao_erp = db.Column(db.Boolean, nullable=False, default=False)
    linhas_total = db.Column(db.Integer, nullable=False, default=0)
    linhas_contadas = db.Column(db.Integer, nullable=False, default=0)  # concluidas
    linhas_conferem = db.Column(db.Integer, nullable=False, default=0)
    linhas_sem_custo = db.Column(db.Integer, nullable=False, default=0)
    financeiro_inicial = db.Column(db.Float, nullable=False, default=0)
    financeiro_final = db.Column(db.Float, nullable=False, default=0)
    diferenca_absoluta = db.Column(db.Float, nullable=False, default=0)  # sobra e falta nao se compensam
    acuracidade_itens = db.Column(db.Float)       # % - None sem linha concluida
    acuracidade_financeira = db.Column(db.Float)  # % - None sem financeiro inicial
    custos = db.Column(db.Text)  # JSON {codigo_interno: custo medio} usado no calculo

    inventario = db.relationship("InventarioGeral",
                                 backref=db.backref("resultado", uselist=False, cascade="all, delete-orphan"))


class InventarioGeralRetratoErp(db.Model):
    """Produtos que ja' vieram inconsistentes no print da abertura (estoque
    geral do ERP != soma dos depositos): o CPS recusa esses (409) e um
    recusado derruba o lote de 500 inteiro. O envio usa so' o print do Sync,
    sem reler o ERP - entao a lista fica gravada aqui. Uma linha por
    inventario; sem ela (aberto antes desta tabela) o 1o Simular le o ERP uma
    vez pra montar a lista. Tabela a parte pra nao precisar de migration."""

    __tablename__ = "inventario_geral_retrato_erp"

    id = db.Column(db.Integer, primary_key=True)
    inventario_id = db.Column(db.Integer, db.ForeignKey("inventario_geral.id"), nullable=False, unique=True)
    inconsistentes = db.Column(db.Text, nullable=False, default="[]")  # JSON: [cod_produto, ...]
    lido_em = db.Column(db.DateTime, default=agora_br, nullable=False)


class InventarioGeralRetratoGrv(db.Model):
    """Foto do estoque do GRV (espelho) tirada na abertura do inventario:
    endereco, familia e grupo de cada codigo do inventario. A distribuicao
    usa so' ela ate' o fim - o espelho segue se atualizando por causa do
    ciclico, mas o inventario aberto as 13:17 continua vendo o estoque das
    13:17 (pedido da Logistica em 26/11/2026). Tabela a parte pra nao
    precisar de migration."""

    __tablename__ = "inventario_geral_retrato_grv"

    id = db.Column(db.Integer, primary_key=True)
    inventario_id = db.Column(db.Integer, db.ForeignKey("inventario_geral.id"), nullable=False, index=True)
    codigo = db.Column(db.String(60), nullable=False)
    localizacao = db.Column(db.String(120), nullable=False, default="")
    descricao = db.Column(db.String(300))
    unidade = db.Column(db.String(20))
    familia = db.Column(db.String(160))
    grupo = db.Column(db.String(20))
    grupo_nome = db.Column(db.String(160))
    qtde_total = db.Column(db.Float, nullable=False, default=0)
    foto_em = db.Column(db.DateTime, nullable=False)  # quando o espelho copiado foi lido do GRV


class InventarioGeralRecusa(db.Model):
    """Produto que o proprio Sync deixou fora do envio ao ERP na ultima
    simulacao (saldo mudou, geral != depositos, sumiu do ERP). Retrato da
    ultima rodada: cada simulacao apaga e regrava. Tabela a parte pra nao
    precisar de migration."""

    __tablename__ = "inventario_geral_recusa"

    id = db.Column(db.Integer, primary_key=True)
    inventario_id = db.Column(db.Integer, db.ForeignKey("inventario_geral.id"), nullable=False, index=True)
    cod_produto = db.Column(db.Integer, nullable=False)
    codigo_interno = db.Column(db.String(60))
    descricao = db.Column(db.String(300))
    motivo = db.Column(db.String(300), nullable=False)
    simulado_em = db.Column(db.DateTime, default=agora_br, nullable=False)


class InventarioGeralTesteApi(db.Model):
    """Teste da API de inventario do CPS com 1 a 5 itens, fora de qualquer
    inventario (o envio real so' sai no fim, em lotes de 500). Cada chamada
    vira uma linha: o /aplicar reenvia o payload de um /simular OK com a
    mesma referencia, e o que foi gravado no ERP fica rastreado aqui."""

    __tablename__ = "inventario_geral_teste_api"

    id = db.Column(db.Integer, primary_key=True)
    tipo = db.Column(db.String(10), nullable=False)  # simular | aplicar
    referencia = db.Column(db.String(80), nullable=False, index=True)
    simulacao_id = db.Column(db.Integer, db.ForeignKey("inventario_geral_teste_api.id"))  # aplicar -> simular de origem
    payload = db.Column(db.Text, nullable=False)
    resposta = db.Column(db.Text)
    http_status = db.Column(db.Integer)
    status = db.Column(db.String(30))  # SIMULADO_SEM_GRAVAR | APLICADO | ERRO
    enviado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    enviado_por = db.Column(db.String(100))


class InventarioGeralCancelamento(db.Model):
    """Quem cancelou o inventario geral, quando e por que. O inventario fica
    no historico com status Cancelado (numero, linhas e leituras mantidos),
    fora dos indicadores. Tabela a parte pra nao precisar de migration."""

    __tablename__ = "inventario_geral_cancelamento"

    id = db.Column(db.Integer, primary_key=True)
    inventario_id = db.Column(db.Integer, db.ForeignKey("inventario_geral.id"), nullable=False, unique=True)
    motivo = db.Column(db.Text, nullable=False)
    cancelado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    cancelado_por = db.Column(db.String(100))

    inventario = db.relationship("InventarioGeral",
                                 backref=db.backref("cancelamento", uselist=False, cascade="all, delete-orphan"))


class InventarioGeralExclusao(db.Model):
    """Inventario geral tirado do historico (testes). So' esconde: linhas e
    leituras ficam no banco - apagar esta linha traz de volta. Sai tambem da
    numeracao, entao os seguintes renumeram. Tabela a parte pra nao precisar
    de migration."""

    __tablename__ = "inventario_geral_exclusao"

    id = db.Column(db.Integer, primary_key=True)
    inventario_id = db.Column(db.Integer, db.ForeignKey("inventario_geral.id"), nullable=False, unique=True)
    excluido_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    excluido_por = db.Column(db.String(100))


class InventarioGeralPausa(db.Model):
    """Contagem pausada pela gestao (pedido 15/12/2026: so' se conta com um
    gestor acompanhando). Pausa vigente = linha sem liberado_em; as linhas
    ficam como historico. Tabela a parte pra nao precisar de migration."""

    __tablename__ = "inventario_geral_pausa"

    id = db.Column(db.Integer, primary_key=True)
    inventario_id = db.Column(db.Integer, db.ForeignKey("inventario_geral.id"), nullable=False, index=True)
    pausado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    pausado_por = db.Column(db.String(100))
    liberado_em = db.Column(db.DateTime)
    liberado_por = db.Column(db.String(100))


class InventarioGeralItemFora(db.Model):
    """Linha tirada da contagem pela gestao (pedido 16/12/2026): nao entra no
    resultado, na acuracidade, no Excel nem no ajuste do ERP; as leituras
    continuam gravadas. Sempre o produto inteiro (todos os lotes): um lote so'
    fora faria o envio zerar esse lote no ERP. Voltar = apagar a linha."""

    __tablename__ = "inventario_geral_item_fora"

    id = db.Column(db.Integer, primary_key=True)
    inventario_id = db.Column(db.Integer, db.ForeignKey("inventario_geral.id"), nullable=False, index=True)
    item_id = db.Column(db.Integer, db.ForeignKey("inventario_geral_item.id"), nullable=False, unique=True)
    fora_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    fora_por = db.Column(db.String(100))


class InventarioGeralItemSemContabil(db.Model):
    """Linha desconsiderada da contabilidade (pedido 17/12/2026): segue na
    contagem e no ajuste do ERP (o saldo e' zerado/acertado), mas sai de todo
    indicador - acuracidade, financeiro, ranking dos conferentes - e dos R$ do
    Excel. Marca so' deste inventario (a do Estoque e' outra). Sempre o produto
    inteiro, como ItemFora. Voltar = apagar a linha."""

    __tablename__ = "inventario_geral_item_sem_contabil"

    id = db.Column(db.Integer, primary_key=True)
    inventario_id = db.Column(db.Integer, db.ForeignKey("inventario_geral.id"), nullable=False, index=True)
    item_id = db.Column(db.Integer, db.ForeignKey("inventario_geral_item.id"), nullable=False, unique=True)
    marcado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    marcado_por = db.Column(db.String(100))


class InventarioGeralConfig(db.Model):
    """Configuracao do inventario geral (chave/valor). Hoje so' a chave
    "preparacao": ligada, os PROXIMOS inventarios abrem como simulacao."""

    __tablename__ = "inventario_geral_config"

    CHAVE_PREPARACAO = "preparacao"

    id = db.Column(db.Integer, primary_key=True)
    chave = db.Column(db.String(60), nullable=False, unique=True)
    valor = db.Column(db.String(200), nullable=False, default="")
    atualizado_por = db.Column(db.String(100))
    atualizado_em = db.Column(db.DateTime, default=agora_br, nullable=False)


class EmpresaDados(db.Model):
    """Dados da nossa empresa (uma linha só), editados em Configuração >
    Dados da empresa. É o remetente do romaneio de expedição. Sem linha
    gravada, o romaneio continua com o padrão antigo + cartão CNPJ."""

    __tablename__ = "empresa_dados"

    id = db.Column(db.Integer, primary_key=True)
    razao_social = db.Column(db.String(160), nullable=False, default="")
    nome_fantasia = db.Column(db.String(160), nullable=False, default="")
    cnpj = db.Column(db.String(14), nullable=False, default="")
    inscricao_estadual = db.Column(db.String(30), nullable=False, default="")
    endereco = db.Column(db.String(255), nullable=False, default="")
    municipio = db.Column(db.String(100), nullable=False, default="")
    uf = db.Column(db.String(2), nullable=False, default="")
    cep = db.Column(db.String(9), nullable=False, default="")
    telefone = db.Column(db.String(40), nullable=False, default="")
    email_logistica = db.Column(db.String(160), nullable=False, default="")
    email_fiscal = db.Column(db.String(160), nullable=False, default="")
    atualizado_por = db.Column(db.String(100))
    atualizado_em = db.Column(db.DateTime, default=agora_br, nullable=False)


class InventarioGeralPreparacao(db.Model):
    """Carimbo de simulacao: o inventario com esta linha nasceu em modo
    Preparacao e fica assim ate' o fim, mesmo que a chave seja desligada.
    Nunca grava no ERP e so' avalia o que foi distribuido. Tabela a parte pra
    nao precisar de migration."""

    __tablename__ = "inventario_geral_preparacao"

    id = db.Column(db.Integer, primary_key=True)
    inventario_id = db.Column(db.Integer, db.ForeignKey("inventario_geral.id"), nullable=False, unique=True)
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)

    inventario = db.relationship("InventarioGeral",
                                 backref=db.backref("preparacao", uselist=False, cascade="all, delete-orphan"))


class InventarioGeralChaparia(db.Model):
    """Linha do inventario geral fechada na 1a contagem fisica por ser
    chaparia: todos os locais do item (lidos e esperados pelo GRV) comecam
    com "CH". Sem 2a contagem - aprovado pelo auditor em 16/12/2026. Fica o
    registro para a auditoria ver por que nao houve recontagem. Tabela a
    parte pra nao precisar de migration."""

    __tablename__ = "inventario_geral_chaparia"

    id = db.Column(db.Integer, primary_key=True)
    item_id = db.Column(db.Integer, db.ForeignKey("inventario_geral_item.id"), nullable=False, unique=True)
    inventario_id = db.Column(db.Integer, db.ForeignKey("inventario_geral.id"), nullable=False, index=True)
    locais = db.Column(db.String(500))
    fechado_em = db.Column(db.DateTime, default=agora_br, nullable=False)


class InventarioGeralReapuracao(db.Model):
    """Linha ja' fechada (Confere/Divergencia) que foi contada de novo depois,
    em local finalizado apos o fechamento: vale a ultima contagem (pedido
    17/12/2026 - 19-01-00129 fechou com 12.400 em CH-BR-03 e depois contaram
    12.700 em BR-03, o mesmo lugar com dois nomes). Guarda o antes e o
    depois para a auditoria. Tabela a parte pra nao precisar de migration."""

    __tablename__ = "inventario_geral_reapuracao"

    id = db.Column(db.Integer, primary_key=True)
    inventario_id = db.Column(db.Integer, db.ForeignKey("inventario_geral.id"), nullable=False, index=True)
    item_id = db.Column(db.Integer, db.ForeignKey("inventario_geral_item.id"), nullable=False, index=True)
    anterior = db.Column(db.Float)
    nova = db.Column(db.Float, nullable=False)
    locais = db.Column(db.String(500))
    feito_em = db.Column(db.DateTime, default=agora_br, nullable=False)


class InventarioGeralLeituraOutroLocal(db.Model):
    """Resposta do operador quando o item ja' tinha contagem em outro local
    (pedido 17/12/2026): "somar" (material a mais, os dois valem) ou
    "substituir" (o mesmo material com outro nome de local - vale so' esta;
    as do outro local vao para LeituraSubstituida). Tabela a parte pra nao
    precisar de migration."""

    __tablename__ = "inventario_geral_leitura_outro_local"

    id = db.Column(db.Integer, primary_key=True)
    leitura_id = db.Column(db.Integer, db.ForeignKey("inventario_geral_leitura.id"), nullable=False, unique=True)
    acao = db.Column(db.String(12), nullable=False)
    locais = db.Column(db.String(500))
    decidido_por = db.Column(db.String(100))
    decidido_em = db.Column(db.DateTime, default=agora_br, nullable=False)

    leitura = db.relationship("InventarioGeralLeitura",
                              backref=db.backref("outro_local", uselist=False, cascade="all, delete-orphan"))


class InventarioGeralLeituraSubstituida(db.Model):
    """Leitura de outro local que deixou de contar porque uma leitura nova a
    substituiu (ver LeituraOutroLocal). Nao se apaga: fica no historico de
    passagem; so' sai da soma. Some junto se a leitura nova for excluida."""

    __tablename__ = "inventario_geral_leitura_substituida"

    id = db.Column(db.Integer, primary_key=True)
    leitura_id = db.Column(db.Integer, db.ForeignKey("inventario_geral_leitura.id"), nullable=False, unique=True)
    por_leitura_id = db.Column(db.Integer, db.ForeignKey("inventario_geral_leitura.id"), nullable=False, index=True)
    substituida_em = db.Column(db.DateTime, default=agora_br, nullable=False)

    leitura = db.relationship("InventarioGeralLeitura", foreign_keys=[leitura_id],
                              backref=db.backref("substituida", uselist=False, cascade="all, delete-orphan"))
    por_leitura = db.relationship("InventarioGeralLeitura", foreign_keys=[por_leitura_id],
                                  backref=db.backref("substituiu", cascade="all, delete-orphan"))


class InventarioGeralLocalAjuste(db.Model):
    """Local criado fora do GRV so' para acertar a contagem de itens (pedido
    18/12/2026): a gestao marca. Item lido num local de ajuste vale so' o
    ajuste (o valor certo) - os outros locais dele saem da soma - e fecha
    direto, sem 3a. Desmarcar volta ao que era: nenhuma leitura e' apagada.
    Tabela a parte pra nao precisar de migration."""

    __tablename__ = "inventario_geral_local_ajuste"
    __table_args__ = (db.UniqueConstraint("inventario_id", "local", name="uq_inventario_geral_local_ajuste"),)

    id = db.Column(db.Integer, primary_key=True)
    inventario_id = db.Column(db.Integer, db.ForeignKey("inventario_geral.id"), nullable=False, index=True)
    local = db.Column(db.String(80), nullable=False)
    marcado_por = db.Column(db.String(100))
    marcado_em = db.Column(db.DateTime, default=agora_br, nullable=False)


class InventarioGeralModo(db.Model):
    """Modo de contagem escolhido na abertura (08/12/2026). Sem linha = por
    item, o de sempre (lista codigo + endereco). "local": o gestor distribui
    LOCAIS e o operador conta cego tudo o que ve no local - sem indicacao de
    item. Regras em services/inventario_geral_local_service.py. Tabela a
    parte pra nao precisar de migration."""

    __tablename__ = "inventario_geral_modo"

    POR_LOCAL = "local"

    id = db.Column(db.Integer, primary_key=True)
    inventario_id = db.Column(db.Integer, db.ForeignKey("inventario_geral.id"), nullable=False, unique=True)
    modo = db.Column(db.String(20), nullable=False)

    inventario = db.relationship("InventarioGeral",
                                 backref=db.backref("modo_contagem", uselist=False, cascade="all, delete-orphan"))


class InventarioGeralLocalTarefa(db.Model):
    """Um local entregue a um conferente no inventario por local. passada 1
    e' a primeira contagem do local; 2, 3... sao as recontagens que a gestao
    manda fazer, sempre por outra pessoa. Contado = o conferente finalizou
    (local vazio tambem). A ultima passada contada e' a que vale."""

    __tablename__ = "inventario_geral_local_tarefa"

    DISTRIBUIDO = "Distribuído"
    EM_CONTAGEM = "Em contagem"
    CONTADO = "Contado"
    CANCELADO = "Cancelado"

    id = db.Column(db.Integer, primary_key=True)
    inventario_id = db.Column(db.Integer, db.ForeignKey("inventario_geral.id"), nullable=False, index=True)
    local = db.Column(db.String(80), nullable=False, index=True)
    passada = db.Column(db.Integer, nullable=False, default=1)
    conferente = db.Column(db.String(80), nullable=False, index=True)
    status = db.Column(db.String(20), nullable=False, default=DISTRIBUIDO, index=True)
    criado_por = db.Column(db.String(100))
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    iniciado_em = db.Column(db.DateTime)
    finalizado_em = db.Column(db.DateTime)
    cancelado_por = db.Column(db.String(100))
    cancelado_em = db.Column(db.DateTime)


class InventarioGeralLocalTarefaItem(db.Model):
    """Recontagem de ITEM no local (pedido 16/12/2026): a tarefa com linhas
    aqui so' conta esses codigos, e so' para eles substitui a passada
    anterior; o resto do local segue valendo como estava. Tabela a parte pra
    nao precisar de migration em inventario_geral_local_tarefa."""

    __tablename__ = "inventario_geral_local_tarefa_item"

    id = db.Column(db.Integer, primary_key=True)
    tarefa_id = db.Column(db.Integer, db.ForeignKey("inventario_geral_local_tarefa.id"), nullable=False, index=True)
    codigo = db.Column(db.String(60), nullable=False)


class InventarioGeralLeituraTarefa(db.Model):
    """Liga a leitura ao local (tarefa) em que foi feita. Tabela a parte pra
    nao precisar de migration em inventario_geral_leitura; some junto com a
    leitura quando ela e' excluida."""

    __tablename__ = "inventario_geral_leitura_tarefa"

    id = db.Column(db.Integer, primary_key=True)
    leitura_id = db.Column(db.Integer, db.ForeignKey("inventario_geral_leitura.id"), nullable=False, unique=True)
    tarefa_id = db.Column(db.Integer, db.ForeignKey("inventario_geral_local_tarefa.id"), nullable=False, index=True)

    leitura = db.relationship("InventarioGeralLeitura",
                              backref=db.backref("tarefa_link", uselist=False, cascade="all, delete-orphan"))
    tarefa = db.relationship("InventarioGeralLocalTarefa")


class InventarioGeralLeituraForaApi(db.Model):
    """Leitura de item que existe no GRV mas nao veio na API de inventario do
    CPS (consultoriarf) - sem ela o item nem tem versao pro /aplicar. A
    contagem aceita e guarda aqui, a parte: fica fora da apuracao e do envio
    e sobe pro GRV depois, por fora. saldo_grv/custo_medio: do momento da
    leitura (bridge). Tabela nova pra nao precisar de migration."""

    __tablename__ = "inventario_geral_leitura_fora_api"

    id = db.Column(db.Integer, primary_key=True)
    inventario_id = db.Column(db.Integer, db.ForeignKey("inventario_geral.id"), nullable=False, index=True)
    tarefa_id = db.Column(db.Integer, db.ForeignKey("inventario_geral_local_tarefa.id"), index=True)
    local = db.Column(db.String(80), nullable=False)
    codigo_interno = db.Column(db.String(60), nullable=False, index=True)
    descricao = db.Column(db.String(300))
    unidade = db.Column(db.String(20))
    lote = db.Column(db.String(120))
    quantidade = db.Column(db.Float, nullable=False)
    saldo_grv = db.Column(db.Float)
    custo_medio = db.Column(db.Float)
    lido_por = db.Column(db.String(100), nullable=False)
    lido_em = db.Column(db.DateTime, default=agora_br, nullable=False)

    tarefa = db.relationship("InventarioGeralLocalTarefa")


class InventarioGeralEvento(db.Model):
    """O que a leitura sozinha nao guarda, gravado so' na Preparacao: entrada
    na contagem, tentativa com erro, leitura excluida (com a hora original),
    fechamento de rodada, queda de rede e saldo que mudou no ERP durante a
    simulacao. E' a base das metricas de tempo e retrabalho."""

    __tablename__ = "inventario_geral_evento"

    ENTRADA = "entrada"
    ERRO = "erro"
    EXCLUSAO = "exclusao"
    RODADA = "rodada"          # rodada encerrada (campo rodada: 2 ou 3)
    TRANSFERENCIA = "transferencia"
    REDE = "rede"              # quantidade = tentativas que nao chegaram ao servidor
    MOVIMENTO = "movimento"    # saldo do ERP mudou (codigo = cod_produto, quantidade = saldo novo)
    MOVIMENTO_OK = "movimento_ok"        # conferencia de movimento feita
    MOVIMENTO_FALHOU = "movimento_falhou"

    id = db.Column(db.Integer, primary_key=True)
    inventario_id = db.Column(db.Integer, db.ForeignKey("inventario_geral.id"), nullable=False, index=True)
    tipo = db.Column(db.String(20), nullable=False, index=True)
    usuario = db.Column(db.String(100))
    em = db.Column(db.DateTime, default=agora_br, nullable=False)
    codigo = db.Column(db.String(60))
    local = db.Column(db.String(80))
    quantidade = db.Column(db.Float)
    rodada = db.Column(db.Integer)
    lido_em = db.Column(db.DateTime)  # exclusao: quando a leitura apagada tinha sido feita
    detalhe = db.Column(db.String(300))


class InventarioCiclicoDistribuicao(db.Model):
    """Inventario ciclico dirigido: o gestor separa codigo, familia, grupo ou
    familia + grupo do GRV e entrega para um conferente contar.

    A lista de itens e' congelada na distribuicao (InventarioCiclicoItem). A
    1a e a 2a contagem sao do conferente, cegas; a 3a e' do gestor. Linha
    fechada vira uma LogisticaInventarioInicial normal (aparece em
    Realizados) e so' abre ajuste se a 3a ainda divergir do GRV. Regras em
    services/inventario_ciclico_service.py."""

    __tablename__ = "inventario_ciclico_distribuicao"

    id = db.Column(db.Integer, primary_key=True)
    criterio = db.Column(db.String(20), nullable=False)  # codigo | familia | grupo | familia_grupo
    familia = db.Column(db.String(160))
    grupo = db.Column(db.String(160))
    codigos = db.Column(db.Text)  # criterio "codigo": um por linha
    endereco = db.Column(db.String(120))  # criterio "endereco"
    conferente = db.Column(db.String(80), nullable=False, index=True)
    criado_por = db.Column(db.String(100))
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    cancelado_por = db.Column(db.String(100))
    cancelado_em = db.Column(db.DateTime)

    itens = db.relationship("InventarioCiclicoItem", backref="distribuicao", cascade="all, delete-orphan",
                            order_by="InventarioCiclicoItem.id")


class InventarioCiclicoItem(db.Model):
    """Uma linha a contar: codigo + endereco do GRV (endereco vazio = codigo
    sem localizacao; compara com o total). Cada rodada guarda a contagem e o
    saldo do GRV no momento dela."""

    __tablename__ = "inventario_ciclico_item"

    STATUS_AGUARDA_1A = "Aguardando 1ª"
    STATUS_DIVERGENTE_1A = "Divergente na 1ª"   # gestor libera a 2a
    STATUS_AGUARDA_2A = "Aguardando 2ª"
    STATUS_AGUARDA_3A = "Aguardando 3ª"         # 2a divergiu: conta o gestor
    STATUS_CONFERE = "Confere"
    STATUS_AJUSTE = "Divergência confirmada"    # 3a divergiu: foi pro Ajuste de Estoque
    STATUS_MANTIDA = "Divergência mantida"      # gestor decidiu nao ajustar (ex.: chapa), com justificativa
    STATUS_CANCELADO = "Cancelado"

    id = db.Column(db.Integer, primary_key=True)
    distribuicao_id = db.Column(db.Integer, db.ForeignKey("inventario_ciclico_distribuicao.id"), nullable=False, index=True)
    codigo = db.Column(db.String(60), nullable=False, index=True)
    descricao = db.Column(db.String(300))
    unidade = db.Column(db.String(20))
    endereco = db.Column(db.String(120), nullable=False, default="", index=True)
    status = db.Column(db.String(30), nullable=False, default=STATUS_AGUARDA_1A, index=True)

    contagem1 = db.Column(db.Float)
    contagem1_por = db.Column(db.String(100))
    contagem1_em = db.Column(db.DateTime)
    grv1 = db.Column(db.Float)
    recontagem_liberada_por = db.Column(db.String(100))
    recontagem_liberada_em = db.Column(db.DateTime)
    # A 2a e' de outro conferente, escolhido pelo gestor ao liberar. Nulo nos
    # itens liberados antes dessa regra: ficam com o conferente da distribuicao.
    conferente2 = db.Column(db.String(80))
    contagem2 = db.Column(db.Float)
    contagem2_por = db.Column(db.String(100))
    contagem2_em = db.Column(db.DateTime)
    grv2 = db.Column(db.Float)
    contagem3 = db.Column(db.Float)
    contagem3_por = db.Column(db.String(100))
    contagem3_em = db.Column(db.DateTime)
    grv3 = db.Column(db.Float)

    contagem_id = db.Column(db.Integer, db.ForeignKey("logistica_inventario_inicial.id"))  # registro em Realizados
    ajuste_id = db.Column(db.Integer, db.ForeignKey("logistica_inventario_ajuste.id"))

    divergencia_mantida_justificativa = db.Column(db.String(500))
    divergencia_mantida_por = db.Column(db.String(100))
    divergencia_mantida_em = db.Column(db.DateTime)


class EstoqueGrvEspelho(db.Model):
    """Copia do estoque do GRV (/api/erp/estoque) no banco do Sync, uma linha
    por codigo + localizacao. Baixar o estoque inteiro pela bridge demora; a
    tela le daqui e a atualizacao (services/estoque_espelho_service) so'
    grava o que mudou. Por enquanto so' o inventario ciclico usa."""

    __tablename__ = "estoque_grv_espelho"

    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(60), nullable=False, index=True)
    localizacao = db.Column(db.String(120), nullable=False, default="")
    descricao = db.Column(db.String(300))
    unidade = db.Column(db.String(20))
    familia = db.Column(db.String(160), index=True)
    grupo = db.Column(db.String(20))  # codigo do grupo (tproduto.cod_grupo)
    grupo_nome = db.Column(db.String(160))  # tfamgrp.nome
    qtde_total = db.Column(db.Float, nullable=False, default=0)
    qtde_disponivel = db.Column(db.Float, nullable=False, default=0)
    qtde_reservada = db.Column(db.Float, nullable=False, default=0)
    custo_medio = db.Column(db.Float)
    tipo_controle = db.Column(db.String(40))
    atualizado_em = db.Column(db.DateTime, default=agora_br, nullable=False)

    __table_args__ = (db.UniqueConstraint("codigo", "localizacao", name="uq_estoque_grv_espelho"),)


class EstoqueGrvEspelhoSync(db.Model):
    """Cada atualizacao do espelho: quando, quanto mudou e se deu erro. A
    ultima com status OK diz de quando e' o estoque que a tela mostra."""

    __tablename__ = "estoque_grv_espelho_sync"

    STATUS_ANDAMENTO = "Em andamento"
    STATUS_OK = "OK"
    STATUS_ERRO = "Erro"

    id = db.Column(db.Integer, primary_key=True)
    status = db.Column(db.String(20), nullable=False, default=STATUS_ANDAMENTO, index=True)
    iniciado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    concluido_em = db.Column(db.DateTime)
    iniciado_por = db.Column(db.String(100))
    linhas = db.Column(db.Integer)
    inseridas = db.Column(db.Integer)
    alteradas = db.Column(db.Integer)
    removidas = db.Column(db.Integer)
    erro = db.Column(db.String(500))


class Comunicado(db.Model):
    """Aviso da Columbia no mural da tela inicial, igual para todo mundo.

    Quem tem MANAGE_COMUNICADOS publica, edita e remove pela própria home.
    `expira_em` (opcional) tira o aviso do mural sozinho no dia seguinte;
    remover só desliga `ativo`, o texto fica guardado.
    """

    __tablename__ = "comunicado"

    id = db.Column(db.Integer, primary_key=True)
    titulo = db.Column(db.String(160), nullable=False)
    texto = db.Column(db.Text, nullable=False)
    expira_em = db.Column(db.Date, nullable=True, index=True)
    ativo = db.Column(db.Boolean, nullable=False, default=True, index=True)
    criado_por = db.Column(db.String(100))
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    atualizado_por = db.Column(db.String(100))
    atualizado_em = db.Column(db.DateTime, default=agora_br, nullable=False)


class ComexNcmAliquota(db.Model):
    """Aliquotas de importacao por NCM (Comex > Simulador de custo). Nasce
    com a planilha "base imposto impo" da Controladoria (ver
    comex_custo_service.BASE_INICIAL) e e' mantida pela tela. ICMS com base
    reduzida: vale o menor entre icms e icms_reduzido (regra da planilha)."""

    __tablename__ = "comex_ncm_aliquota"

    id = db.Column(db.Integer, primary_key=True)
    ncm = db.Column(db.String(20), nullable=False, unique=True, index=True)  # so' digitos
    descricao = db.Column(db.String(300))
    ii = db.Column(db.Float, nullable=False, default=0)
    ipi = db.Column(db.Float, nullable=False, default=0)
    pis = db.Column(db.Float, nullable=False, default=0)
    cofins = db.Column(db.Float, nullable=False, default=0)
    icms = db.Column(db.Float, nullable=False, default=0)
    icms_reduzido = db.Column(db.Float)
    observacao = db.Column(db.Text)
    atualizado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    atualizado_por = db.Column(db.String(100))


class SpendEntradaGrv(db.Model):
    """Espelho dos itens de NF de entrada do GRV (tcompras + tcom_aux) que
    alimenta o Spend de Compras. A tela le daqui; o GRV so' e' consultado na
    atualizacao (compras_spend_service.atualizar), que regrava os meses
    mais recentes a cada rodada.

    Guarda toda entrada: o filtro de compra (CFOP) e o intercompany saem na
    leitura. A classificacao de suprimentos tambem: e' calculada dos
    exemplos (SpendClassificacaoExemplo), nunca gravada aqui.
    `valor` = total + IPI - desconto do item."""

    __tablename__ = "spend_entrada_grv"

    id = db.Column(db.Integer, primary_key=True)
    competencia = db.Column(db.String(7), nullable=False, index=True)  # mes do lancamento, "2026-10"
    data_lancamento = db.Column(db.Date, nullable=False, index=True)
    data_nf = db.Column(db.Date)
    nota_fiscal = db.Column(db.String(60))
    cod_fornecedor = db.Column(db.Integer, index=True)
    fornecedor = db.Column(db.String(200))
    cfop = db.Column(db.String(10))  # so' digitos
    codigo_item = db.Column(db.String(80), index=True)
    descricao = db.Column(db.String(400))
    valor = db.Column(db.Float, nullable=False, default=0)
    conta = db.Column(db.String(60))  # plano de contas do GRV
    nome_conta = db.Column(db.String(200))
    familia = db.Column(db.String(160))
    grupo = db.Column(db.String(160))
    # OC (pode ser mais de uma, "123, 456"): a vinculada no recebimento do GRV
    # (tcom_ordem_compra); sem ela, a da conferencia do Sync
    # (ItemNota.pedido_compra). oc_origem diz qual: "recebimento",
    # "conferencia", "" = sem OC, NULL = linha gravada antes disso.
    # Comprador do cabecalho da NF; SC e requisitante da OC (ver
    # SQL_SPEND_REQUISITANTES).
    cnpj_fornecedor = db.Column(db.String(14))
    ordem_compra = db.Column(db.String(200))
    oc_origem = db.Column(db.String(20))
    comprador = db.Column(db.String(100))
    solicitacao = db.Column(db.String(200))
    requisitante = db.Column(db.String(300))


class SpendEntradaGrvSync(db.Model):
    """Cada atualizacao do espelho de entradas: quando, a partir de que data
    regravou e se deu erro. A ultima OK diz de quando e' o Spend da tela."""

    __tablename__ = "spend_entrada_grv_sync"

    STATUS_ANDAMENTO = "Em andamento"
    STATUS_OK = "OK"
    STATUS_ERRO = "Erro"

    id = db.Column(db.Integer, primary_key=True)
    status = db.Column(db.String(20), nullable=False, default=STATUS_ANDAMENTO, index=True)
    iniciado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    concluido_em = db.Column(db.DateTime)
    iniciado_por = db.Column(db.String(100))
    desde = db.Column(db.Date)
    linhas = db.Column(db.Integer)
    erro = db.Column(db.String(500))


class SpendInclusaoManual(db.Model):
    """Decisao manual de Compras se um fornecedor + item entra ou nao no
    Spend, passando por cima do filtro automatico (CFOP de compra e
    intercompany). Vale para todas as notas desse fornecedor + item,
    inclusive as futuras. Apagar a linha volta a regra automatica."""

    __tablename__ = "spend_inclusao_manual"
    __table_args__ = (db.UniqueConstraint("cod_fornecedor", "codigo_item", name="uq_spend_inclusao_forn_item"),)

    id = db.Column(db.Integer, primary_key=True)
    cod_fornecedor = db.Column(db.Integer, nullable=False, index=True)
    codigo_item = db.Column(db.String(80), nullable=False, default="")
    incluir = db.Column(db.Boolean, nullable=False)
    motivo = db.Column(db.String(500), nullable=False)
    atualizado_por = db.Column(db.String(100))
    atualizado_em = db.Column(db.DateTime, default=agora_br, nullable=False)


class SpendClassificacaoExemplo(db.Model):
    """Exemplo que ensina a classificacao de suprimentos do Spend.

    origem "planilha": semente da planilha "Spend baseline Oct" do Custos
    (jan-out/2026) casada com o GRV, carregada uma vez de
    conferencia_app/data/spend_classificacao_planilha.json.
    origem "manual": confirmacao/correcao feita na tela; vale para o
    fornecedor + item e ganha de qualquer palpite."""

    __tablename__ = "spend_classificacao_exemplo"

    ORIGEM_PLANILHA = "planilha"
    ORIGEM_MANUAL = "manual"

    id = db.Column(db.Integer, primary_key=True)
    origem = db.Column(db.String(20), nullable=False, index=True)
    cod_fornecedor = db.Column(db.Integer, index=True)
    codigo_item = db.Column(db.String(80), nullable=False, default="", index=True)
    conta = db.Column(db.String(60))
    familia = db.Column(db.String(160))
    grupo = db.Column(db.String(160))
    cfop = db.Column(db.String(10))
    classificacao = db.Column(db.String(120), nullable=False)
    peso = db.Column(db.Integer, nullable=False, default=1)  # linhas da planilha que deram o exemplo
    atualizado_por = db.Column(db.String(100))
    atualizado_em = db.Column(db.DateTime, default=agora_br, nullable=False)


# ── Faturamento ───────────────────────────────────────────────────────
# Espelho dos endpoints /custo_faturamento e /custo_recebimento da API do
# ERP (faturamento_service). A API devolve o ano inteiro, sem filtro, e o
# recebimento leva ~3 min: a tela le daqui e a atualizacao regrava do
# primeiro mes da resposta em diante. Totais por mes sao calculados na leitura.
class FaturamentoSaida(db.Model):
    """Item de NF de saida. valor_net = vl_faturado - impostos (vem pronto
    da API, impostos ja deduzidos na origem)."""

    __tablename__ = "faturamento_saida"

    id = db.Column(db.Integer, primary_key=True)
    competencia = db.Column(db.String(7), nullable=False, index=True)  # mes da emissao, "2026-10"
    data_emissao = db.Column(db.Date, nullable=False)
    nota_fiscal = db.Column(db.String(20))
    orcamento = db.Column(db.String(40))
    cliente = db.Column(db.String(200))
    codigo = db.Column(db.String(80))
    produto = db.Column(db.String(400))
    segmento = db.Column(db.String(80))
    valor_bruto = db.Column(db.Float, nullable=False, default=0)  # vl_faturado
    impostos = db.Column(db.Float, nullable=False, default=0)
    valor_net = db.Column(db.Float, nullable=False, default=0)  # faturado_menos_impostos


class FaturamentoCustoEntrada(db.Model):
    """Item de NF de entrada (custo). valor_bruto = vl_produto (sem IPI);
    custo_net = custo_total da API = vl_produto + IPI - ICMS - PIS - COFINS."""

    __tablename__ = "faturamento_custo_entrada"

    id = db.Column(db.Integer, primary_key=True)
    competencia = db.Column(db.String(7), nullable=False, index=True)  # mes do lancamento
    data_lancamento = db.Column(db.Date, nullable=False)
    nota_fiscal = db.Column(db.String(60))
    fornecedor = db.Column(db.String(200))
    familia = db.Column(db.String(160))
    grupo = db.Column(db.String(160))
    codigo_interno = db.Column(db.String(80))
    item = db.Column(db.String(400))
    unidade = db.Column(db.String(20))
    quantidade = db.Column(db.Float)
    valor_bruto = db.Column(db.Float, nullable=False, default=0)  # vl_produto
    icms = db.Column(db.Float, nullable=False, default=0)
    pis = db.Column(db.Float, nullable=False, default=0)
    cofins = db.Column(db.Float, nullable=False, default=0)
    ipi = db.Column(db.Float, nullable=False, default=0)
    custo_net = db.Column(db.Float, nullable=False, default=0)  # custo_total
    os_rastreada = db.Column(db.String(60))
    segmento = db.Column(db.String(80))


class FaturamentoSync(db.Model):
    """Cada atualizacao do espelho do Faturamento. A ultima OK diz de quando
    sao os dados da tela."""

    __tablename__ = "faturamento_sync"

    STATUS_ANDAMENTO = "Em andamento"
    STATUS_OK = "OK"
    STATUS_ERRO = "Erro"

    id = db.Column(db.Integer, primary_key=True)
    status = db.Column(db.String(20), nullable=False, default=STATUS_ANDAMENTO, index=True)
    iniciado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    concluido_em = db.Column(db.DateTime)
    iniciado_por = db.Column(db.String(100))
    linhas_faturamento = db.Column(db.Integer)
    linhas_custo = db.Column(db.Integer)
    erro = db.Column(db.String(500))


# ── Compras > Servico terceiro ─────────────────────────────────────────
# Workflow: a Engenharia cria a cotacao (tipo de servico, itens com
# desenho tecnico, texto livre) e escolhe fornecedores do cadastro de
# servico terceiro que estejam com a homologacao vigente; cada fornecedor
# recebe um link publico (e-mail com os desenhos anexos) e responde preco
# por peca (net, IPI/ICMS/ISS, bruto). Compras analisa, escolhe o vencedor
# (sugerida = menor total net) e informa a OC do CPS - a ordem do Servico
# Terceiro da expedicao acha a cotacao por essa OC ou pela OS dos itens.
compra_st_fornecedor_tipo = db.Table(
    "compra_st_fornecedor_tipo",
    db.Column("fornecedor_id", db.Integer, db.ForeignKey("compra_st_fornecedor.id"), primary_key=True),
    db.Column("tipo_id", db.Integer, db.ForeignKey("compra_st_tipo_servico.id"), primary_key=True),
)


class CompraStTipoServico(db.Model):
    """Tipo de servico terceiro (Pintura, Usinagem...) - lista editavel por Compras."""

    __tablename__ = "compra_st_tipo_servico"

    id = db.Column(db.Integer, primary_key=True)
    nome = db.Column(db.String(80), nullable=False, unique=True)
    ativo = db.Column(db.Boolean, nullable=False, default=True)
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    criado_por = db.Column(db.String(100))


class CompraStFornecedor(db.Model):
    """Fornecedor de servico terceiro, ligado a uma homologacao. So' entra
    numa cotacao se a homologacao estiver Homologado e dentro da validade
    (calculado na hora - ver compras_st_service.motivo_nao_autorizado).

    Sem homologacao (homologacao_id nulo, pedido de 13/11/2026): so' quem tem
    PAGE_COMPRAS_ST_FORNECEDOR_SEM_HOMOLOGACAO cadastra, com razao social,
    CNPJ, justificativa e validade proprios; recebe cotacao ate' valido_ate.
    Colunas novas e o NULL em homologacao_id: bootstrap
    _ensure_compra_st_fornecedor_sem_homologacao."""

    __tablename__ = "compra_st_fornecedor"

    id = db.Column(db.Integer, primary_key=True)
    homologacao_id = db.Column(db.Integer, db.ForeignKey("compras_homologacao_fornecedor.id"), nullable=True, index=True)
    razao_social = db.Column(db.String(200))
    cnpj = db.Column(db.String(14), index=True)
    justificativa = db.Column(db.Text)
    valido_ate = db.Column(db.Date)
    emails = db.Column(db.String(300), nullable=False)
    contato = db.Column(db.String(120))
    telefone = db.Column(db.String(40))
    ativo = db.Column(db.Boolean, nullable=False, default=True)
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    criado_por = db.Column(db.String(100))
    atualizado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    atualizado_por = db.Column(db.String(100))

    homologacao = db.relationship("ComprasHomologacaoFornecedor")
    tipos = db.relationship("CompraStTipoServico", secondary=compra_st_fornecedor_tipo, order_by="CompraStTipoServico.nome")


class CompraStCotacao(db.Model):
    """Pedido de cotacao de servico terceiro. Status: Aberta -> Fechada
    (vencedor escolhido) | Cancelada."""

    __tablename__ = "compra_st_cotacao"

    id = db.Column(db.Integer, primary_key=True)
    tipo_id = db.Column(db.Integer, db.ForeignKey("compra_st_tipo_servico.id"), nullable=False)
    texto_fornecedor = db.Column(db.Text)
    status = db.Column(db.String(20), nullable=False, default="Aberta", index=True)
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False, index=True)
    criado_por = db.Column(db.String(100))

    vencedora_id = db.Column(db.Integer, db.ForeignKey("compra_st_resposta.id", use_alter=True, name="fk_compra_st_cot_vencedora"))
    justificativa = db.Column(db.Text)
    escolhida_em = db.Column(db.DateTime)
    escolhida_por = db.Column(db.String(100))
    # OC de servico gerada no CPS depois da escolha - liga a ordem do
    # Servico Terceiro da expedicao (ExpedicaoOrdemST.cod_ordem_compra).
    cod_ordem_compra = db.Column(db.String(40), index=True)

    tipo = db.relationship("CompraStTipoServico")
    itens = db.relationship("CompraStCotacaoItem", backref="cotacao", cascade="all, delete-orphan", order_by="CompraStCotacaoItem.ordem")
    respostas = db.relationship("CompraStResposta", backref="cotacao", cascade="all, delete-orphan",
                                order_by="CompraStResposta.id", foreign_keys="CompraStResposta.cotacao_id")
    vencedora = db.relationship("CompraStResposta", foreign_keys=[vencedora_id], post_update=True)
    anexos = db.relationship("CompraStAnexo", backref="cotacao", cascade="all, delete-orphan", order_by="CompraStAnexo.id")


class CompraStCotacaoItem(db.Model):
    __tablename__ = "compra_st_cotacao_item"

    id = db.Column(db.Integer, primary_key=True)
    cotacao_id = db.Column(db.Integer, db.ForeignKey("compra_st_cotacao.id"), nullable=False, index=True)
    ordem = db.Column(db.Integer, nullable=False, default=0)
    codigo = db.Column(db.String(60))
    descricao = db.Column(db.String(300), nullable=False)
    quantidade = db.Column(db.Float, nullable=False)
    n_os = db.Column(db.String(40), index=True)

    desenhos = db.relationship("CompraStDesenho", backref="item", cascade="all, delete-orphan", order_by="CompraStDesenho.id")


class CompraStAnexo(db.Model):
    """Anexo geral da cotacao (norma, especificacao...): vale para todas as
    pecas, vai uma vez no e-mail e aparece no link. Pode entrar depois de
    enviada, enquanto a cotacao esta' Aberta (pedido de 07/12/2026)."""

    __tablename__ = "compra_st_anexo"

    id = db.Column(db.Integer, primary_key=True)
    cotacao_id = db.Column(db.Integer, db.ForeignKey("compra_st_cotacao.id"), nullable=False, index=True)
    nome_arquivo = db.Column(db.String(255), nullable=False)
    content_type = db.Column(db.String(100))
    tamanho = db.Column(db.Integer)
    conteudo = db.Column(db.LargeBinary().with_variant(LONGBLOB, "mysql"), nullable=False)
    incluido_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    incluido_por = db.Column(db.String(100))


class CompraStDesenho(db.Model):
    """Desenho tecnico do item - vai no banco (padrao do projeto)."""

    __tablename__ = "compra_st_desenho"

    id = db.Column(db.Integer, primary_key=True)
    item_id = db.Column(db.Integer, db.ForeignKey("compra_st_cotacao_item.id"), nullable=False, index=True)
    nome_arquivo = db.Column(db.String(255), nullable=False)
    content_type = db.Column(db.String(100))
    tamanho = db.Column(db.Integer)
    conteudo = db.Column(db.LargeBinary().with_variant(LONGBLOB, "mysql"), nullable=False)


class CompraStResposta(db.Model):
    """Um link por fornecedor. So' o hash do token fica salvo."""

    __tablename__ = "compra_st_resposta"

    id = db.Column(db.Integer, primary_key=True)
    cotacao_id = db.Column(db.Integer, db.ForeignKey("compra_st_cotacao.id"), nullable=False, index=True)
    fornecedor_id = db.Column(db.Integer, db.ForeignKey("compra_st_fornecedor.id"), nullable=False)
    emails = db.Column(db.String(300))
    token_hash = db.Column(db.String(64), nullable=False, unique=True)
    expira_em = db.Column(db.DateTime, nullable=False)
    status = db.Column(db.String(20), nullable=False, default="Pendente")  # Pendente | Recebida
    email_enviado = db.Column(db.Boolean)
    email_erro = db.Column(db.String(500))
    recebida_em = db.Column(db.DateTime)

    prazo_entrega = db.Column(db.String(80))
    condicao_pagamento = db.Column(db.String(120))
    validade_proposta = db.Column(db.Date)
    frete_tipo = db.Column(db.String(3))  # CIF | FOB
    frete_valor = db.Column(db.Float)
    observacoes = db.Column(db.Text)
    proposta_nome = db.Column(db.String(255))
    proposta_content_type = db.Column(db.String(100))
    proposta_arquivo = db.Column(db.LargeBinary().with_variant(LONGBLOB, "mysql"))

    # Fotografia do que o fornecedor mandou (a proposta dele, nao estado
    # derivado de sistema externo).
    total_net = db.Column(db.Float)
    total_bruto = db.Column(db.Float)
    divergencia_bruto = db.Column(db.Boolean, default=False)
    is_sugerida = db.Column(db.Boolean, default=False)

    fornecedor = db.relationship("CompraStFornecedor")
    itens = db.relationship("CompraStRespostaItem", backref="resposta", cascade="all, delete-orphan", order_by="CompraStRespostaItem.id")


class CompraStRespostaItem(db.Model):
    __tablename__ = "compra_st_resposta_item"

    id = db.Column(db.Integer, primary_key=True)
    resposta_id = db.Column(db.Integer, db.ForeignKey("compra_st_resposta.id"), nullable=False, index=True)
    item_id = db.Column(db.Integer, db.ForeignKey("compra_st_cotacao_item.id"), nullable=False)
    preco_net = db.Column(db.Float, nullable=False)
    ipi_pct = db.Column(db.Float, nullable=False, default=0)
    icms_pct = db.Column(db.Float, nullable=False, default=0)
    iss_pct = db.Column(db.Float, nullable=False, default=0)
    preco_bruto = db.Column(db.Float, nullable=False)
    bruto_calculado = db.Column(db.Float)

    item = db.relationship("CompraStCotacaoItem")


class Projeto(db.Model):
    """Gestao de projetos (menu Projetos): um projeto tem tarefas com datas,
    responsaveis e dependencias.

    Uma tarefa so' pode ser iniciada ou concluida depois que TODAS as tarefas
    de que ela depende estiverem concluidas. A situacao da tarefa (concluida,
    concluida com atraso, bloqueada, atrasada) e' calculada na leitura a partir
    de `status`, `termino_real`, das datas e das dependencias - nao e' gravada,
    pra nunca sair de sincronia."""
    __tablename__ = "projeto"

    id = db.Column(db.Integer, primary_key=True)
    nome = db.Column(db.String(160), nullable=False)
    descricao = db.Column(db.Text)
    criado_por = db.Column(db.String(100))
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    atualizado_em = db.Column(db.DateTime, default=agora_br, nullable=False)

    tarefas = db.relationship("ProjetoTarefa", backref="projeto", cascade="all, delete-orphan",
                              order_by="ProjetoTarefa.numero")


class ProjetoTarefa(db.Model):
    __tablename__ = "projeto_tarefa"

    id = db.Column(db.Integer, primary_key=True)
    projeto_id = db.Column(db.Integer, db.ForeignKey("projeto.id"), nullable=False, index=True)
    numero = db.Column(db.Integer, nullable=False)  # o "#" da planilha, por projeto
    grupo = db.Column(db.String(80))
    descricao = db.Column(db.String(500), nullable=False)
    data_inicio = db.Column(db.Date, nullable=False)
    data_fim = db.Column(db.Date, nullable=False)
    termino_real = db.Column(db.Date)  # preenchido = concluida
    area = db.Column(db.String(120))
    observacao = db.Column(db.Text)
    status = db.Column(db.String(20), nullable=False, default="nao_iniciada")  # nao_iniciada | em_andamento
    iniciado_em = db.Column(db.DateTime)
    concluido_por = db.Column(db.String(100))
    # Avisos do Teams ja' mandados (nao repetir)
    aviso_liberada_em = db.Column(db.DateTime)
    aviso_prazo_em = db.Column(db.Date)
    criado_por = db.Column(db.String(100))
    criado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
    atualizado_em = db.Column(db.DateTime, default=agora_br, nullable=False)

    responsaveis = db.relationship("ProjetoTarefaResponsavel", backref="tarefa", cascade="all, delete-orphan",
                                   order_by="ProjetoTarefaResponsavel.id")
    dependencias = db.relationship("ProjetoTarefaDependencia", foreign_keys="ProjetoTarefaDependencia.tarefa_id",
                                   backref="tarefa", cascade="all, delete-orphan")
    sucessoras = db.relationship("ProjetoTarefaDependencia", foreign_keys="ProjetoTarefaDependencia.depende_de_id",
                                 backref="depende_de", cascade="all, delete-orphan")


class ProjetoTarefaResponsavel(db.Model):
    """Usuario do Sync (username) ou nome digitado de quem nao tem login."""
    __tablename__ = "projeto_tarefa_responsavel"

    id = db.Column(db.Integer, primary_key=True)
    tarefa_id = db.Column(db.Integer, db.ForeignKey("projeto_tarefa.id"), nullable=False, index=True)
    username = db.Column(db.String(80), index=True)
    nome = db.Column(db.String(120), nullable=False)


class ProjetoTarefaDependencia(db.Model):
    """`tarefa` so' pode comecar depois que `depende_de` estiver concluida."""
    __tablename__ = "projeto_tarefa_dependencia"
    __table_args__ = (db.UniqueConstraint("tarefa_id", "depende_de_id", name="uq_projeto_tarefa_dependencia"),)

    id = db.Column(db.Integer, primary_key=True)
    tarefa_id = db.Column(db.Integer, db.ForeignKey("projeto_tarefa.id"), nullable=False, index=True)
    depende_de_id = db.Column(db.Integer, db.ForeignKey("projeto_tarefa.id"), nullable=False, index=True)


class CompraImportadoAviso(db.Model):
    """Linha de solicitação de compra de item importado já avisada no grupo
    de Supply Chain do Teams (07/12/2026). A rotina de hora em hora
    (scripts/aviso_solicitacao_importado.py) avisa só o que não está aqui.
    Importado = última NF de entrada do item com CFOP 3.xxx."""

    __tablename__ = "compra_importado_aviso"
    __table_args__ = (db.UniqueConstraint("cod_solicitacao", "guid_linha", name="uq_compra_importado_aviso"),)

    id = db.Column(db.Integer, primary_key=True)
    cod_solicitacao = db.Column(db.Integer, nullable=False)
    guid_linha = db.Column(db.String(64), nullable=False)
    codigo = db.Column(db.String(60))
    avisado_em = db.Column(db.DateTime, default=agora_br, nullable=False)
