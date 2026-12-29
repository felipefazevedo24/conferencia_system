from marshmallow import Schema, fields, validate


class LoginSchema(Schema):
    username = fields.Str(required=True, validate=validate.Length(min=1, max=80))
    password = fields.Str(load_default="", validate=validate.Length(max=120))


class RegisterSchema(Schema):
    username = fields.Str(required=True, validate=validate.Length(min=3, max=80))
    email = fields.Email(required=True, validate=validate.Length(min=5, max=160))
    # Lista de cargos validada na rota (inclui os criados na Gestão de Acessos).
    role = fields.Str(required=True, validate=validate.Length(min=1, max=60))
    ativo = fields.Bool(required=False, load_default=True)


class ConsysteDownloadSchema(Schema):
    modelo = fields.Str(required=False, load_default="nfe", validate=validate.OneOf(["nfe", "nfse"]))
    chave = fields.Str(required=False, load_default="", validate=validate.Length(max=80))
    documento_id = fields.Str(required=False, load_default="", validate=validate.Length(max=120))


class ValidarSchema(Schema):
    nota = fields.Raw(required=True)
    documento_ref = fields.Str(required=False, load_default="", validate=validate.Length(max=80))
    chave_acesso = fields.Str(required=False, load_default="", validate=validate.Length(max=60))
    contagens = fields.Dict(required=True)
    motivos_itens = fields.Dict(required=False, load_default={})
    motivos_tipos = fields.Dict(required=False, load_default={})
    motivos_observacoes = fields.Dict(required=False, load_default={})
    destinos_itens = fields.Dict(required=False, load_default={})
    evidencias_itens = fields.Dict(required=False, load_default={})
    conversoes_itens = fields.Dict(required=False, load_default={})
    chapas_itens = fields.Dict(required=False, load_default={})
    checklist = fields.Dict(required=False, load_default={})
    forcar_pendencia = fields.Bool(required=False, load_default=False)
    observacao_pendencia = fields.Str(required=False, load_default="", validate=validate.Length(max=500))


class DevolverMaterialSchema(Schema):
    nota = fields.Raw(required=True)
    documento_ref = fields.Str(required=False, load_default="", validate=validate.Length(max=80))
    chave_acesso = fields.Str(required=False, load_default="", validate=validate.Length(max=60))
    motivo = fields.Str(required=True, validate=validate.Length(min=1, max=500))


class AprovarSolicitacaoDevolucaoSchema(Schema):
    solicitacao_id = fields.Int(required=True, validate=validate.Range(min=1))
    observacao_admin = fields.Str(required=False, load_default="", validate=validate.Length(max=500))


class ResetNotaSchema(Schema):
    nota = fields.Raw(required=True)
    motivo = fields.Str(required=True, validate=validate.Length(min=3, max=500))


class CodigoMaterialItemSchema(Schema):
    item_id = fields.Int(required=True, validate=validate.Range(min=1))
    codigo_material = fields.Str(required=True, validate=validate.Length(min=1, max=50))


class ConfirmarLancamentoSchema(Schema):
    nota = fields.Raw(required=True)
    documento_ref = fields.Str(required=False, load_default="", validate=validate.Length(max=80))
    chave_acesso = fields.Str(required=False, load_default="", validate=validate.Length(max=60))
    codigo = fields.Str(required=True, validate=validate.Length(min=1, max=80))
    codigo_material = fields.Str(required=False, load_default="", validate=validate.Length(max=50))
    codigos_materiais = fields.List(fields.Nested(CodigoMaterialItemSchema), required=False, load_default=[])
    manifestar_destinatario = fields.Bool(required=False, load_default=True)
    idempotency_key = fields.Str(required=False, load_default="", validate=validate.Length(max=120))
    cnpj_emitente = fields.Str(required=False, load_default="", validate=validate.Length(max=20))
    fornecedor = fields.Str(required=False, load_default="", validate=validate.Length(max=160))


class ManifestarDestinatarioSchema(Schema):
    nota = fields.Raw(required=True)
    documento_ref = fields.Str(required=False, load_default="", validate=validate.Length(max=80))
    chave_acesso = fields.Str(required=False, load_default="", validate=validate.Length(max=60))
    idempotency_key = fields.Str(required=False, load_default="", validate=validate.Length(max=120))
    cnpj_emitente = fields.Str(required=False, load_default="", validate=validate.Length(max=20))
    fornecedor = fields.Str(required=False, load_default="", validate=validate.Length(max=160))


class EstornoLancamentoSchema(Schema):
    nota = fields.Raw(required=True)
    documento_ref = fields.Str(required=False, load_default="", validate=validate.Length(max=80))
    chave_acesso = fields.Str(required=False, load_default="", validate=validate.Length(max=60))
    motivo = fields.Str(required=True, validate=validate.Length(min=3, max=500))
    motivo_padrao = fields.Str(required=False, load_default="", validate=validate.Length(max=120))
    complemento = fields.Str(required=False, load_default="", validate=validate.Length(max=300))
    cnpj_emitente = fields.Str(required=False, load_default="", validate=validate.Length(max=20))
    fornecedor = fields.Str(required=False, load_default="", validate=validate.Length(max=160))


class NotaSchema(Schema):
    nota = fields.Raw(required=True)
    documento_ref = fields.Str(required=False, load_default="", validate=validate.Length(max=80))
    chave_acesso = fields.Str(required=False, load_default="", validate=validate.Length(max=60))
    cnpj_emitente = fields.Str(required=False, load_default="", validate=validate.Length(max=20))
    fornecedor = fields.Str(required=False, load_default="", validate=validate.Length(max=160))


class ExcluirNotaPendenteSchema(Schema):
    nota = fields.Raw(required=True)
    documento_ref = fields.Str(required=False, load_default="", validate=validate.Length(max=80))
    chave_acesso = fields.Str(required=False, load_default="", validate=validate.Length(max=60))
    confirmacao_nota = fields.Raw(required=True)
    motivo = fields.Str(required=True, validate=validate.Length(min=5, max=500))
    cnpj_emitente = fields.Str(required=False, load_default="", validate=validate.Length(max=20))
    fornecedor = fields.Str(required=False, load_default="", validate=validate.Length(max=160))
