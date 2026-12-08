"""Fluxo de ajuste de estoque do Inventario (Logistica) - mesma ideia de
workflow por status_modulo do modulo Comex:

    Modulo 01 (Contagem inicial) -> ja existe (LogisticaInventarioInicial).
    Modulo 02 (Validacao) -> gestor confirma que a divergencia detectada
        automaticamente contra o GRV e' de verdade (ou descarta, se nao
        for) - ainda NAO gera o relatorio formal.
    Modulo 03 (Relatorio) -> itens ja confirmados como divergencia real,
        aguardando entrar num FORM-08.52 (Ajuste para Faturamento): o
        gestor seleciona varios de uma vez (checkbox) e gera o PDF - so'
        ai' vao pro Finance juntos (ver gerar_relatorio_ajuste).
    Modulo 04 (Finance) -> so tracking de status: ajuste de estoque
        acontece FORA do sync (direto no ERP); aqui so confirma execucao.
    Modulo 05 (Fiscal) -> so tracking de status: emissao de NF de ajuste
        acontece FORA do sync; aqui so confirma emissao.

Ver COMEX_ESPECIFICACAO.md pro workflow que serviu de modelo.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import func

from ..extensions import db
from ..models import (
    LogisticaInventarioAjuste,
    LogisticaInventarioAnaliseCausa,
    LogisticaInventarioInicial,
    LogisticaInventarioRelatorioAjuste,
    RELATORIO_AJUSTE_DEPOSITO_TIPOS,
    RELATORIO_AJUSTE_MOTIVOS,
    RELATORIO_AJUSTE_MOTIVOS_POR_TIPO,
    RELATORIO_AJUSTE_TIPOS,
)
from ..tempo import agora_br

STATUS_SLUGS = {
    "Validacao": "validacao",
    "Relatorio": "relatorio",
    "Finance": "finance",
    "Fiscal": "fiscal",
    "Concluido": "concluido",
    "Descartado": "descartado",
}

# Sequencia oficial do workflow (usada pela funcao "Pular Etapa" - mesma
# ideia do "Pular Status" do Comex). "Descartado" fica de fora: e' um ramo
# terminal que so sai de "Validacao" via descartar_divergencia, nao faz
# parte do avanco normal.
MODULOS_SEQUENCIA = ["Validacao", "Relatorio", "Finance", "Fiscal", "Concluido"]

TOLERANCIA_DIVERGENCIA = 0.001


def status_slug(status_modulo: str) -> str:
    return STATUS_SLUGS.get(status_modulo, "validacao")


def _proximo_modulo(atual: str) -> str | None:
    try:
        idx = MODULOS_SEQUENCIA.index(atual)
    except ValueError:
        return None
    if idx + 1 >= len(MODULOS_SEQUENCIA):
        return None
    return MODULOS_SEQUENCIA[idx + 1]


def ajuste_aberto_para(codigo_produto: str, local_codigo: str) -> LogisticaInventarioAjuste | None:
    """Ajuste ja em andamento (nao concluido/descartado) pro mesmo
    codigo+local - evita abrir duplicado se o item continuar divergente em
    contagens seguintes enquanto o primeiro ainda esta em analise."""
    return (
        LogisticaInventarioAjuste.query
        .filter_by(codigo_produto=codigo_produto, local_codigo=local_codigo)
        .filter(LogisticaInventarioAjuste.status_modulo.notin_(("Concluido", "Descartado")))
        .order_by(LogisticaInventarioAjuste.id.desc())
        .first()
    )


def gravar_saldos_grv(ajuste: LogisticaInventarioAjuste, total) -> None:
    """Disponivel e Reservada do GRV pro FORM-08.52, lidas na mesma consulta
    do Total. So' grava quando o GRV agora tem esse mesmo Total (o do
    ajuste); se o saldo ja' mudou, ficam vazias e o PDF mostra "—"."""
    ajuste.qtde_disponivel = ajuste.qtde_reservada = None
    try:
        from . import erp_estoque_service as erp

        try:
            estoque = erp.buscar_estoque_produtos_grv([ajuste.codigo_produto])
        except LookupError:
            estoque = erp.buscar_estoque_grv()
        saldos = erp.saldos_grv_para(ajuste.codigo_produto, ajuste.local_codigo, estoque)
    except Exception:
        return
    if saldos and abs(saldos["qtde_total"] - float(total or 0)) <= TOLERANCIA_DIVERGENCIA:
        ajuste.qtde_disponivel = saldos["qtde_disponivel"]
        ajuste.qtde_reservada = saldos["qtde_reservada"]


def depositos_fora_do_principal(codigo_produto: str) -> list[dict]:
    """Depositos (fora o 1) onde o GRV tem saldo do codigo: codigo, nome e
    qtde. Vai pelo catalogo de SQL da bridge; quem chama trata a falha."""
    from ..compras import db as grv
    from ..compras import queries
    from ..compras.config import get_settings

    linhas = grv.fetch_all(queries.SQL_ESTOQUE_SALDO_DEPOSITOS_CODIGO, {
        "cod_empresa": get_settings().PG_COD_EMPRESA,
        "codigo": str(codigo_produto or "").strip().upper(),
    })
    return [
        {"codigo": int(l["codigo"]), "nome": str(l.get("nome") or "").strip(), "qtde": float(l.get("qtde") or 0)}
        for l in linhas
    ]


def detectar_divergencia(
    contagem: LogisticaInventarioInicial,
    qtde_grv: float | None,
    custo_medio: float | None = None,
    descricao_produto: str | None = None,
    transferencia: dict | None = None,
) -> LogisticaInventarioAjuste | None:
    """Chamado logo apos salvar uma contagem (Modulo 01). Se `qtde_grv` for
    None (codigo nao encontrado no GRV, ou API do GRV fora do ar), nao ha
    base de comparacao - nao cria ajuste. Se ja existir um ajuste aberto
    pro mesmo item+local, nao duplica (so o primeiro fica em fila pro
    gestor). O custo do ajuste e' o custo medio do Cardex no mes; `custo_medio`
    (o que veio do GRV) so' vale quando o Cardex nao tem custo pro item. Vira
    snapshot no ajuste pra calcular o impacto financeiro (R$) da divergencia.

    So' abre ajuste quando a quantidade difere do GRV, qualquer que seja o
    motivo da contagem: sem diferenca nao ha o que o gestor validar (decisao
    da logistica em 14/10/2026 - de 08/10 a 14/10 os motivos diferentes de
    "Item sem Saldo" abriam ajuste mesmo batendo)."""
    if qtde_grv is None:
        return None
    diferenca = float(contagem.quantidade or 0) - float(qtde_grv)
    if abs(diferenca) <= TOLERANCIA_DIVERGENCIA:
        return None
    if ajuste_aberto_para(contagem.codigo_produto, contagem.local_codigo):
        return None

    # Custo de inventario e' o custo medio do Cardex, nao o preco_custo do
    # cadastro (custo fiscal, zerado em muitos itens - pedido da Logistica em
    # 04/11/2026). Sem custo no Cardex, fica o que veio do GRV.
    from . import logistica_cardex_service as cardex
    custo_cardex = cardex.custo_medio_inventario(contagem.codigo_produto)
    if custo_cardex is not None:
        custo_medio = custo_cardex

    ajuste = LogisticaInventarioAjuste(
        contagem_id=contagem.id,
        codigo_produto=contagem.codigo_produto,
        descricao_produto=(descricao_produto or "").strip()[:200] or None,
        local_codigo=contagem.local_codigo,
        unidade_medida=contagem.unidade_medida,
        qtde_contada=float(contagem.quantidade or 0),
        qtde_estoque_no_momento=float(qtde_grv),
        diferenca=diferenca,
        custo_medio=float(custo_medio) if custo_medio is not None else None,
        motivo_inventario=contagem.motivo,
        status_modulo="Validacao",
        status_slug=status_slug("Validacao"),
    )
    # Transferencia de deposito (`transferencia`: codigo, nome, qtde do outro
    # deposito): so' sobra no 1 vem de outro deposito.
    if transferencia and diferenca > TOLERANCIA_DIVERGENCIA:
        ajuste.transf_deposito_codigo = int(transferencia["codigo"])
        ajuste.transf_deposito_nome = (transferencia.get("nome") or "")[:120] or None
        ajuste.transf_deposito_qtde = min(diferenca, float(transferencia.get("qtde") or 0))
    gravar_saldos_grv(ajuste, qtde_grv)
    db.session.add(ajuste)
    db.session.commit()
    return ajuste


def garantir_descricoes(ajustes: list[LogisticaInventarioAjuste]) -> None:
    """Completa a descricao dos ajustes que ainda nao tem snapshot -
    ajustes criados antes desse campo existir. Consulta o GRV UMA vez
    (cache do proprio erp_estoque_service) e grava, pra o relatorio sair
    completo e nao precisar consultar de novo nas proximas vezes.

    Best-effort: ERP fora do ar apenas deixa a descricao em branco, nunca
    impede a geracao do documento."""
    faltando = [a for a in ajustes if not a.descricao_produto]
    if not faltando:
        return
    try:
        from . import erp_estoque_service

        estoque = erp_estoque_service.buscar_estoque_grv()
        achou = False
        for ajuste in faltando:
            descricao = erp_estoque_service.descricao_para(ajuste.codigo_produto, estoque)
            if descricao:
                ajuste.descricao_produto = descricao[:200]
                achou = True
        if achou:
            db.session.commit()
    except Exception:
        db.session.rollback()


def atualizar_saldo_grv(
    ajuste: LogisticaInventarioAjuste, qtde_grv: float, custo_medio: float | None = None
) -> float:
    """Atualiza o saldo sistemico do ajuste SEM mexer na diferenca apurada.

    A diferenca e' justamente o que o gestor valida (segundo par de olhos).
    Ela nao pode se perder por causa de movimentacao de entrada/saida que
    aconteceu DEPOIS da contagem - o item continua divergente na mesma
    medida. Entao o saldo novo entra e a quantidade contada anda JUNTO:

        01/07  contado 2200  x  sistemico  300  ->  diferenca 1900
        05/07  entram 2000 kg
               contado 4200  x  sistemico 2300  ->  diferenca 1900

    A contagem fisica original nao se perde: continua em
    LogisticaInventarioInicial.quantidade (o ajuste passa a carregar a
    projecao dela pro saldo de hoje). Devolve o movimento aplicado.
    """
    novo_saldo = float(qtde_grv)
    movimento = novo_saldo - float(ajuste.qtde_estoque_no_momento or 0)

    ajuste.qtde_estoque_no_momento = novo_saldo
    ajuste.qtde_contada = float(ajuste.qtde_contada or 0) + movimento
    # `diferenca` NAO e' recalculada de proposito - e' o dado que precisa
    # sobreviver ate' a validacao do gestor.
    ajuste.custo_medio = custo_medio
    # Disponivel/Reservada acompanham o Total vigente (com recontagem, vale a dela).
    if not ajuste.recontagem_em:
        gravar_saldos_grv(ajuste, novo_saldo)
    return movimento


def listar_ajustes(status_modulo: str | None = None, busca: str = "") -> list[LogisticaInventarioAjuste]:
    query = LogisticaInventarioAjuste.query
    if status_modulo:
        query = query.filter_by(status_modulo=status_modulo)
    busca = (busca or "").strip()
    if busca:
        termo = f"%{busca}%"
        # Numero do relatorio tambem: o link do aviso do Finance abre a tela
        # ja buscando por ele, e o Excel tem que sair com os mesmos itens.
        query = query.outerjoin(
            LogisticaInventarioRelatorioAjuste,
            LogisticaInventarioAjuste.relatorio_id == LogisticaInventarioRelatorioAjuste.id,
        ).filter(
            db.or_(
                LogisticaInventarioAjuste.local_codigo.ilike(termo),
                LogisticaInventarioAjuste.codigo_produto.ilike(termo),
                LogisticaInventarioRelatorioAjuste.numero_documento.ilike(termo),
            )
        )
    return query.order_by(LogisticaInventarioAjuste.criado_em.desc()).all()


# ── Recontagem no dia da validacao ──────────────────────────────────────
# O gestor valida dias depois da contagem e o item continua se movimentando
# nesse meio tempo. Recontar prova que a apuracao original estava certa: se
# o saldo sistemico e o fisico andaram JUNTOS, a diferenca se mantem.
#   01/07 -> sistemico 10, fisico 7, diferenca 3
#   04/07 -> sistemico  8, fisico 5, diferenca 3  -> inventario confirmado
# Tolerancia pequena so' pra absorver arredondamento de fracionado (ex.: KG).
TOLERANCIA_DIFERENCA = 0.001


def saldo_sistemico_atual(ajuste: LogisticaInventarioAjuste) -> float | None:
    """Saldo do item no GRV AGORA, pra pre-preencher a recontagem. Nunca
    estoura: se o ERP estiver fora do ar devolve None e o gestor digita."""
    try:
        from . import erp_estoque_service

        estoque = erp_estoque_service.buscar_estoque_grv()
        return erp_estoque_service.qtde_grv_para(
            ajuste.codigo_produto, ajuste.local_codigo, estoque
        )
    except Exception:
        return None


def registrar_recontagem(
    ajuste: LogisticaInventarioAjuste,
    qtde_recontada,
    usuario: str,
    qtde_estoque_atual=None,
) -> LogisticaInventarioAjuste:
    """Registra a contagem física do dia da validação + o saldo sistêmico
    do momento, e compara a diferença com a apurada originalmente.

    `qtde_estoque_atual` vem do GRV quando disponível; se vier None, tenta
    buscar sozinho - e o gestor pode sobrescrever informando o valor."""
    if ajuste.status_modulo != "Validacao":
        raise ValueError("Só dá pra recontar enquanto o item está em Validação de Suprimentos.")

    try:
        recontada = float(qtde_recontada)
    except (TypeError, ValueError):
        raise ValueError("Informe a quantidade física recontada.")

    if qtde_estoque_atual in (None, ""):
        qtde_estoque_atual = saldo_sistemico_atual(ajuste)
    if qtde_estoque_atual in (None, ""):
        raise ValueError(
            "Não foi possível obter o saldo sistêmico atual do ERP - informe o valor manualmente."
        )
    try:
        estoque = float(qtde_estoque_atual)
    except (TypeError, ValueError):
        raise ValueError("Saldo sistêmico atual inválido.")

    ajuste.recontagem_qtde = recontada
    ajuste.recontagem_estoque = estoque
    ajuste.recontagem_diferenca = recontada - estoque
    ajuste.recontagem_em = agora_br()
    ajuste.recontagem_por = usuario
    # A recontagem vira o Total vigente: Disponivel/Reservada passam a ser as dela.
    gravar_saldos_grv(ajuste, estoque)
    # A diferenca se manteve? E' isso que valida a contagem original.
    ajuste.recontagem_divergente = (
        abs((ajuste.recontagem_diferenca or 0) - (ajuste.diferenca or 0)) > TOLERANCIA_DIFERENCA
    )
    db.session.commit()
    return ajuste


def confirmar_divergencia(
    ajuste: LogisticaInventarioAjuste,
    usuario: str,
    justificativa: str | None = None,
    solicitar_analise_causa: bool = False,
    recontagem_justificativa: str | None = None,
    saida_avulsa_numero: str | None = None,
) -> LogisticaInventarioAjuste:
    """Modulo 02 -> Modulo 03. Gestor confirma que a diferenca e' real -
    NAO manda direto pro Finance: entra na fila de "Relatorio", aguardando
    ser agrupada num FORM-08.52 (ver gerar_relatorio_ajuste) antes de
    seguir pro Finance de verdade.

    `solicitar_analise_causa`: o gestor pode marcar, no mesmo passo, que
    esse item precisa de uma investigacao mais profunda do motivo (causa
    raiz). Isso NAO muda o fluxo normal do ajuste - so cria (ou reaproveita,
    se ja existir) uma entrada na fila separada de Analise de Causa Raiz,
    pro operador/gestor preencherem a analise detalhada depois, na propria
    tela, no ritmo deles, sem competir com Relatorio/Finance/Fiscal."""
    if ajuste.status_modulo != "Validacao":
        raise ValueError("Este ajuste não está em Validação de Suprimentos.")

    # Sem recontar, nao da' pra afirmar que a diferenca se manteve - e e'
    # isso que valida a contagem original (ver registrar_recontagem).
    if not ajuste.recontagem_em:
        raise ValueError(
            "Faça a recontagem física antes de confirmar a divergência - "
            "é ela que comprova que a diferença apurada se manteve."
        )

    # Diferenca mudou: a contagem original pode ter errado, ou aconteceu
    # outra coisa no meio do caminho. Nao passa no automatico - o gestor
    # tem que assumir a nova diferenca por escrito (ou descartar o item
    # pra recontagem, ver descartar_divergencia).
    if ajuste.recontagem_divergente:
        texto = (recontagem_justificativa or "").strip()
        if not texto:
            raise ValueError(
                "A diferença da recontagem "
                f"({ajuste.recontagem_diferenca:g}) não bate com a apurada "
                f"({ajuste.diferenca:g}). Justifique para adotar a diferença nova "
                "ou descarte o item para recontagem."
            )
        ajuste.recontagem_justificativa = texto[:500]

    if (saida_avulsa_numero or "").strip():
        _aplicar_saida_avulsa(ajuste, usuario, _validar_numero_baixa(saida_avulsa_numero))

    ajuste.gestor_justificativa = (justificativa or "").strip()[:500] or None
    ajuste.gestor_confirmado_em = agora_br()
    ajuste.gestor_confirmado_por = usuario
    ajuste.status_modulo = "Relatorio"
    ajuste.status_slug = status_slug("Relatorio")

    if solicitar_analise_causa and not ajuste.analise_causa:
        db.session.add(LogisticaInventarioAnaliseCausa(
            ajuste_id=ajuste.id,
            status="Pendente",
            solicitado_por=usuario,
        ))

    db.session.commit()
    return ajuste


def _validar_numero_baixa(numero: str | None) -> str:
    texto = (numero or "").strip()
    if not texto:
        raise ValueError("Informe o número da baixa (saída avulsa).")
    return texto[:60]


def _aplicar_saida_avulsa(ajuste: LogisticaInventarioAjuste, usuario: str, numero: str) -> None:
    """Sem commit. So' perda: sobra de estoque nao sai por saida avulsa."""
    if not (ajuste.diferenca_vigente or 0) < 0:
        raise ValueError(
            f"O item {ajuste.codigo_produto} não é perda de estoque - "
            "só diferença negativa pode ser baixada por saída avulsa."
        )
    ajuste.saida_avulsa_numero = numero
    ajuste.saida_avulsa_em = agora_br()
    ajuste.saida_avulsa_por = usuario


def marcar_saida_avulsa(ajuste_ids: list[int], usuario: str, numero: str | None) -> list[LogisticaInventarioAjuste]:
    """Na Emissao do Formulario: marca um ou varios itens como ja baixados
    por saida avulsa (mesmo numero pra todos). Remarcar troca o numero.
    Ou passa tudo, ou nada."""
    numero = _validar_numero_baixa(numero)
    ids = [int(i) for i in (ajuste_ids or [])]
    if not ids:
        raise ValueError("Selecione ao menos um item.")
    ajustes = LogisticaInventarioAjuste.query.filter(LogisticaInventarioAjuste.id.in_(ids)).all()
    if len(ajustes) != len(set(ids)):
        raise ValueError("Algum item selecionado não foi encontrado - atualize a lista.")
    for ajuste in ajustes:
        if ajuste.status_modulo != "Relatorio":
            raise ValueError(f"O item {ajuste.codigo_produto} não está em Emissão do Formulário.")
        _aplicar_saida_avulsa(ajuste, usuario, numero)
    db.session.commit()
    return ajustes


def remover_saida_avulsa(ajuste: LogisticaInventarioAjuste) -> LogisticaInventarioAjuste:
    if ajuste.status_modulo != "Relatorio":
        raise ValueError("Só dá pra remover a baixa por saída avulsa em Emissão do Formulário.")
    _limpar_saida_avulsa(ajuste)
    db.session.commit()
    return ajuste


def _limpar_saida_avulsa(ajuste: LogisticaInventarioAjuste) -> None:
    ajuste.saida_avulsa_numero = None
    ajuste.saida_avulsa_em = None
    ajuste.saida_avulsa_por = None


def confirmar_pelo_inventario_ciclico(ajuste: LogisticaInventarioAjuste, usuario: str, justificativa: str) -> None:
    """Ajuste que veio do inventario ciclico ja foi validado pelo gestor la
    (3a contagem ou recontagem dispensada): pula a Validacao de Suprimentos
    e entra direto em Emissao do Formulario. Sem recontagem aqui - ela ja
    aconteceu (ou foi dispensada) no ciclico."""
    if ajuste.status_modulo != "Validacao":
        return
    ajuste.gestor_justificativa = (justificativa or "").strip()[:500] or None
    ajuste.gestor_confirmado_em = agora_br()
    ajuste.gestor_confirmado_por = usuario
    ajuste.status_modulo = "Relatorio"
    ajuste.status_slug = status_slug("Relatorio")
    db.session.commit()


# ── Imagem de apoio da justificativa (foto do material/avaria/prateleira) ──
# Guardada direto no banco (coluna `justificativa_imagem`), mesmo padrao do
# ComexDocumento - sem Google Drive nem disco do servidor. Uma so' por
# ajuste; anexavel enquanto o item ainda esta sendo tratado pelo gestor
# (Validacao ou Relatorio - depois de ir pro Finance, fica so leitura).
TAMANHO_MAXIMO_IMAGEM_JUSTIFICATIVA = 8 * 1024 * 1024  # 8 MB
_ETAPAS_PERMITEM_IMAGEM_JUSTIFICATIVA = ("Validacao", "Relatorio")


def anexar_imagem_justificativa(
    ajuste: LogisticaInventarioAjuste, dados: bytes, file_name: str, mimetype: str | None = None
) -> LogisticaInventarioAjuste:
    """Anexa (ou substitui) a foto de apoio da justificativa desse ajuste -
    disponivel enquanto o gestor ainda esta com o item em maos (Validacao
    ou Relatorio, antes de ir pro Finance)."""
    if ajuste.status_modulo not in _ETAPAS_PERMITEM_IMAGEM_JUSTIFICATIVA:
        raise ValueError(
            "Só dá pra anexar imagem enquanto o item está em Validação de Suprimentos ou Emissão do Formulário."
        )
    if not dados:
        raise ValueError("Arquivo vazio.")
    if not file_name:
        raise ValueError("Nome de arquivo inválido.")
    if len(dados) > TAMANHO_MAXIMO_IMAGEM_JUSTIFICATIVA:
        raise ValueError(
            f"Imagem muito grande ({len(dados) / 1024 / 1024:.1f} MB) - o limite é "
            f"{TAMANHO_MAXIMO_IMAGEM_JUSTIFICATIVA // 1024 // 1024} MB."
        )
    mimetype = (mimetype or "").strip().lower()
    if not mimetype.startswith("image/"):
        raise ValueError("Só é permitido anexar imagens (JPG, PNG, etc.).")

    ajuste.justificativa_imagem = dados
    ajuste.justificativa_imagem_mimetype = mimetype
    ajuste.justificativa_imagem_nome = file_name[:260]
    db.session.commit()
    return ajuste


def remover_imagem_justificativa(ajuste: LogisticaInventarioAjuste) -> LogisticaInventarioAjuste:
    ajuste.justificativa_imagem = None
    ajuste.justificativa_imagem_mimetype = None
    ajuste.justificativa_imagem_nome = None
    db.session.commit()
    return ajuste


def _proximo_numero_documento(mes: int, ano: int) -> tuple[int, str]:
    """Sequencial do FORM-08.52 reinicia a cada mes/ano - ex.: "09/2026-001",
    "09/2026-002", ..., depois "10/2026-001" no mes seguinte."""
    ultimo = (
        db.session.query(func.max(LogisticaInventarioRelatorioAjuste.sequencial))
        .filter_by(mes_referencia=mes, ano_referencia=ano)
        .scalar()
    )
    sequencial = (ultimo or 0) + 1
    return sequencial, f"{mes:02d}/{ano}-{sequencial:03d}"


def gerar_relatorio_ajuste(
    ajuste_ids: list[int],
    usuario: str,
    *,
    tipo_ajuste: str,
    motivo_ajuste: str,
    deposito_tipo: str,
    justificativas: dict | None = None,
    tipo_ajuste_detalhe: str | None = None,
    motivo_ajuste_detalhe: str | None = None,
    deposito_local: str | None = None,
    responsavel: str | None = None,
    solicitante: str | None = None,
    depto: str | None = None,
    observacoes_ajuste: str | None = None,
    observacoes_itens: str | None = None,
    solicitar_analise_causa: bool = False,
) -> LogisticaInventarioRelatorioAjuste:
    """Gera o FORM-08.52 (Ajuste para Faturamento) pra um LOTE de itens JA
    CONFIRMADOS como divergencia real (Modulo 03 - Relatorio, ver
    confirmar_divergencia) - o gestor seleciona varios de uma vez
    (checkbox), preenche esse formulario uma unica vez pro lote inteiro, e
    so' ENTAO todos vao pro Finance juntos, com o mesmo numero de
    documento (ver _proximo_numero_documento).

    O motivo detalhado NAO e' generico pro lote inteiro - e' atrelado a
    CADA item (`justificativas`: dict ajuste_id -> texto). Pre-carrega da
    justificativa dada na aprovacao (Modulo 02 - ver confirmar_divergencia,
    campo `gestor_justificativa`) quando o gestor nao mandar um texto novo
    pra aquele item; se o gestor editar aqui, o `gestor_justificativa` do
    ajuste e' atualizado com o texto final. Cada item selecionado PRECISA
    terminar com uma justificativa preenchida (existente ou nova) - e' isso
    que aparece atrelado ao item no PDF, nao mais um texto unico e generico
    pro documento inteiro. `motivo_ajuste_detalhe` (se informado) vira so'
    uma observacao geral/opcional do lote.

    `solicitar_analise_causa` se aplica a TODOS os ajustes do lote (mesma
    ideia de confirmar_divergencia, so que em lote - util quando o gestor
    so' percebe que precisa de investigacao mais profunda na hora de
    agrupar o relatorio, nao antes)."""
    # Sem limite de itens: o modelo em papel tinha 13 linhas, mas o PDF quebra
    # a tabela em quantas paginas precisar (pedido da Logistica em 04/11/2026).
    if not ajuste_ids:
        raise ValueError("Selecione ao menos um item pra gerar o relatório.")

    ajustes = (
        LogisticaInventarioAjuste.query
        .filter(LogisticaInventarioAjuste.id.in_(ajuste_ids))
        .all()
    )
    if len(ajustes) != len(set(ajuste_ids)):
        raise ValueError("Um ou mais itens selecionados não foram encontrados.")
    fora_do_relatorio = [a for a in ajustes if a.status_modulo != "Relatorio"]
    if fora_do_relatorio:
        raise ValueError(
            "Um ou mais itens selecionados não estão mais em Emissão do Formulário "
            "(ainda não foram validados, já entraram em outro formulário, "
            "ou estão em outra etapa)."
        )

    # Lote baixado por saida avulsa vai direto pra Concluido; o resto vai pro
    # Financeiro. Um mesmo formulario nao pode ter os dois destinos.
    com_saida_avulsa = [a for a in ajustes if a.saida_avulsa_numero]
    if com_saida_avulsa and len(com_saida_avulsa) != len(ajustes):
        raise ValueError(
            "Não dá pra misturar itens baixados por saída avulsa com itens que vão pro "
            "Financeiro no mesmo formulário - gere formulários separados."
        )
    destino = "Concluido" if com_saida_avulsa else "Finance"

    # O Tipo de Ajuste e' um so' pro lote e quem escolhe e' o gestor, aqui no
    # formulario (o motivo saiu da contagem em 03/11/2026).

    # Justificativa por item: usa a que o gestor mandar agora (edicao no
    # relatorio) ou, se nao mandar, a que ja tinha sido dada na aprovacao
    # (Modulo 02). Nunca fica generica - cada item precisa da sua.
    justificativas = justificativas or {}
    justificativas_finais: dict[int, str] = {}
    sem_justificativa = []
    for ajuste in ajustes:
        texto = str(justificativas.get(str(ajuste.id), justificativas.get(ajuste.id, "")) or "").strip()
        if not texto:
            texto = (ajuste.gestor_justificativa or "").strip()
        if not texto:
            sem_justificativa.append(f"{ajuste.codigo_produto} ({ajuste.local_codigo})")
        justificativas_finais[ajuste.id] = texto
    if sem_justificativa:
        raise ValueError(
            "Preencha a justificativa (motivo) de cada item antes de gerar o relatório - faltando: "
            + ", ".join(sem_justificativa) + "."
        )

    tipo_ajuste = (tipo_ajuste or "").strip()
    if tipo_ajuste not in RELATORIO_AJUSTE_TIPOS:
        raise ValueError("Selecione um Tipo de Ajuste válido.")
    if tipo_ajuste == "Outros" and not (tipo_ajuste_detalhe or "").strip():
        raise ValueError("Detalhe o Tipo de Ajuste quando selecionar 'Outros'.")

    motivo_ajuste = (motivo_ajuste or "").strip()
    if motivo_ajuste not in RELATORIO_AJUSTE_MOTIVOS_POR_TIPO.get(tipo_ajuste, RELATORIO_AJUSTE_MOTIVOS):
        raise ValueError(f"Selecione um Motivo do Ajuste que combine com {tipo_ajuste}.")
    motivo_ajuste_detalhe = (motivo_ajuste_detalhe or "").strip()

    deposito_tipo = (deposito_tipo or "").strip()
    if deposito_tipo not in RELATORIO_AJUSTE_DEPOSITO_TIPOS:
        raise ValueError("Selecione um tipo de Depósito/Local válido.")

    agora = agora_br()
    sequencial, numero_documento = _proximo_numero_documento(agora.month, agora.year)

    relatorio = LogisticaInventarioRelatorioAjuste(
        mes_referencia=agora.month,
        ano_referencia=agora.year,
        sequencial=sequencial,
        numero_documento=numero_documento,
        tipo_ajuste=tipo_ajuste,
        tipo_ajuste_detalhe=(tipo_ajuste_detalhe or "").strip()[:300] or None,
        motivo_ajuste=motivo_ajuste,
        motivo_ajuste_detalhe=motivo_ajuste_detalhe,
        deposito_tipo=deposito_tipo,
        deposito_local=(deposito_local or "").strip()[:200] or None,
        responsavel=(responsavel or "").strip()[:100] or None,
        solicitante=(solicitante or "").strip()[:100] or None,
        depto=(depto or "").strip()[:100] or None,
        observacoes_ajuste=(observacoes_ajuste or "").strip() or None,
        observacoes_itens=(observacoes_itens or "").strip() or None,
        criado_por=usuario,
    )
    db.session.add(relatorio)
    db.session.flush()  # ganha relatorio.id antes de linkar os ajustes

    for ajuste in ajustes:
        ajuste.relatorio_id = relatorio.id
        # Ajuste aberto antes de Disponivel/Reservada existirem: tenta agora, so' se
        # o GRV ainda tiver o mesmo Total (senao o PDF sai com "—").
        if ajuste.qtde_reservada is None:
            gravar_saldos_grv(ajuste, ajuste.qtde_estoque_vigente)
        # Justificativa final (atrelada a ESSE item, ver bloco acima) -
        # atualiza gestor_justificativa com o texto que efetivamente vai
        # pro PDF, seja o original da aprovacao ou uma edicao feita agora.
        ajuste.gestor_justificativa = justificativas_finais[ajuste.id][:500]
        # gestor_confirmado_em/por ja foram gravados quando o item entrou
        # em "Relatorio" (ver confirmar_divergencia) - so preenche aqui se
        # por algum motivo ainda estiver em branco (ex.: chegou via Pular
        # Etapa, que ignora essa validacao).
        ajuste.gestor_confirmado_em = ajuste.gestor_confirmado_em or agora
        ajuste.gestor_confirmado_por = ajuste.gestor_confirmado_por or usuario
        ajuste.status_modulo = destino
        ajuste.status_slug = status_slug(destino)
        if solicitar_analise_causa and not ajuste.analise_causa:
            db.session.add(LogisticaInventarioAnaliseCausa(
                ajuste_id=ajuste.id,
                status="Pendente",
                solicitado_por=usuario,
            ))

    db.session.commit()
    return relatorio


def buscar_relatorio_ajuste(relatorio_id: int) -> LogisticaInventarioRelatorioAjuste | None:
    return db.session.get(LogisticaInventarioRelatorioAjuste, relatorio_id)


def descartar_divergencia(ajuste: LogisticaInventarioAjuste, usuario: str, motivo: str) -> LogisticaInventarioAjuste:
    """Modulo 02 -> Descartado. Pra quando a divergencia nao e' real (ex.:
    erro de contagem) e nao precisa de ajuste nenhum - encerra sem passar
    por Finance/Fiscal."""
    if ajuste.status_modulo != "Validacao":
        raise ValueError("Este ajuste não está em Validação de Suprimentos.")
    motivo = (motivo or "").strip()
    if not motivo:
        raise ValueError("Informe o motivo pra marcar como improcedente.")
    ajuste.gestor_justificativa = motivo[:500]
    ajuste.gestor_confirmado_em = agora_br()
    ajuste.gestor_confirmado_por = usuario
    ajuste.status_modulo = "Descartado"
    ajuste.status_slug = status_slug("Descartado")
    db.session.commit()
    return ajuste


def _aplicar_conclusao_finance(
    ajuste: LogisticaInventarioAjuste, usuario: str, documento_grv: str, observacao: str | None
) -> None:
    """Grava a conclusao do Finance num ajuste (sem commit - quem chama
    decide se e' um item so' ou o lote inteiro)."""
    if ajuste.status_modulo != "Finance":
        raise ValueError(f"O item {ajuste.codigo_produto} não está em Ajuste do Financeiro.")
    ajuste.finance_documento_grv = documento_grv
    ajuste.finance_observacao = (observacao or "").strip()[:500] or None
    ajuste.finance_concluido_em = agora_br()
    ajuste.finance_concluido_por = usuario
    ajuste.status_modulo = "Fiscal"
    ajuste.status_slug = status_slug("Fiscal")


def _validar_documento_grv(documento_grv: str | None) -> str:
    """O numero do documento do GRV e' a prova de que o ajuste foi lancado
    no ERP - por isso e' exigido pra concluir a etapa (nao da' pra so'
    marcar como feito)."""
    texto = (documento_grv or "").strip()
    if not texto:
        raise ValueError("Informe o número do documento do GRV referente ao ajuste.")
    return texto[:60]


def concluir_finance(
    ajuste: LogisticaInventarioAjuste,
    usuario: str,
    documento_grv: str | None = None,
    observacao: str | None = None,
) -> LogisticaInventarioAjuste:
    """Modulo 03 -> Modulo 04. So tracking: confirma que o ajuste de
    estoque foi executado fora do sync e libera pro Fiscal, registrando o
    documento do GRV que comprova o lancamento."""
    documento = _validar_documento_grv(documento_grv)
    _aplicar_conclusao_finance(ajuste, usuario, documento, observacao)
    db.session.commit()
    return ajuste


def concluir_finance_em_lote(
    ajuste_ids: list[int],
    usuario: str,
    documento_grv: str | None = None,
    observacao: str | None = None,
) -> list[LogisticaInventarioAjuste]:
    """Mesma conclusao, para varios itens de uma vez: na pratica um unico
    documento do GRV cobre o lote inteiro do FORM-08.52, entao digitar o
    numero item a item seria so' repeticao. Ou passa tudo, ou nada (um
    item fora do Finance aborta o lote inteiro)."""
    documento = _validar_documento_grv(documento_grv)
    ids = [int(i) for i in (ajuste_ids or [])]
    if not ids:
        raise ValueError("Selecione ao menos um item.")

    ajustes = LogisticaInventarioAjuste.query.filter(LogisticaInventarioAjuste.id.in_(ids)).all()
    if len(ajustes) != len(set(ids)):
        raise ValueError("Algum item selecionado não foi encontrado - atualize a lista.")

    for ajuste in ajustes:
        _aplicar_conclusao_finance(ajuste, usuario, documento, observacao)
    db.session.commit()
    return ajustes


def concluir_fiscal(ajuste: LogisticaInventarioAjuste, usuario: str, nf_numero: str | None = None) -> LogisticaInventarioAjuste:
    """Modulo 04 -> Concluido. So tracking: confirma que a NF de ajuste foi
    emitida fora do sync."""
    if ajuste.status_modulo != "Fiscal":
        raise ValueError("Este ajuste não está em Emissão Fiscal (NF).")
    ajuste.fiscal_nf_numero = (nf_numero or "").strip()[:60] or None
    ajuste.fiscal_concluido_em = agora_br()
    ajuste.fiscal_concluido_por = usuario
    ajuste.status_modulo = "Concluido"
    ajuste.status_slug = status_slug("Concluido")
    db.session.commit()
    return ajuste


def etapa_anterior(atual: str) -> str | None:
    # Descartado sai de Validacao (descartar_divergencia), entao volta pra ela.
    if atual == "Descartado":
        return "Validacao"
    try:
        idx = MODULOS_SEQUENCIA.index(atual)
    except ValueError:
        return None
    return MODULOS_SEQUENCIA[idx - 1] if idx > 0 else None


def estornar_etapa(ajuste: LogisticaInventarioAjuste) -> LogisticaInventarioAjuste:
    """Volta o ajuste SEMPRE uma etapa so' (espelho do Pular Etapa), limpando
    apenas o que a etapa desfeita gravou - as anteriores ficam intactas.

    Finance -> Relatorio mantem o vinculo com o FORM-08.52 ja' gerado (o PDF
    do documento nao muda); o item so' troca de documento se entrar num
    relatorio novo."""
    anterior = etapa_anterior(ajuste.status_modulo)
    if anterior is None:
        raise ValueError("Este ajuste já está na primeira etapa (Validação de Suprimentos) - não há como estornar.")

    atual = ajuste.status_modulo
    # Concluido por saida avulsa nao passou por Financeiro/Fiscal: volta
    # pra Emissao do Formulario, de onde saiu.
    if atual == "Concluido" and ajuste.saida_avulsa_numero and not ajuste.fiscal_concluido_em:
        anterior = "Relatorio"
    elif atual == "Concluido":
        ajuste.fiscal_nf_numero = None
        ajuste.fiscal_concluido_em = None
        ajuste.fiscal_concluido_por = None
    elif atual == "Fiscal":
        ajuste.finance_documento_grv = None
        ajuste.finance_observacao = None
        ajuste.finance_concluido_em = None
        ajuste.finance_concluido_por = None
    elif atual in ("Relatorio", "Descartado"):
        ajuste.gestor_justificativa = None
        ajuste.gestor_confirmado_em = None
        ajuste.gestor_confirmado_por = None
        _limpar_saida_avulsa(ajuste)

    ajuste.status_modulo = anterior
    ajuste.status_slug = status_slug(anterior)
    db.session.commit()
    return ajuste


def pular_etapa(ajuste: LogisticaInventarioAjuste, usuario: str) -> LogisticaInventarioAjuste:
    """Funcao "Pular Etapa" (requisito geral do Inventario, espelho do
    "Pular Status" do Comex): avanca o ajuste manualmente pra proxima etapa
    do workflow (Validacao -> Relatorio -> Finance -> Fiscal -> Concluido),
    IGNORANDO as validacoes normais de cada modulo (justificativa do
    gestor, preenchimento do FORM-08.52, observacao do Finance, numero da
    NF do Fiscal) - reservada pra ajustes excepcionais (ex.: decisao
    tomada fora do sistema, correcao rapida de fluxo) e exige permissao
    extra de gerencia (PAGE_LOGISTICA_INVENTARIO_PULAR_ETAPA), alem do
    acesso normal ao modulo. Nao pula pra fora do fluxo (nao reabre um
    "Descartado")."""
    if ajuste.status_modulo == "Descartado":
        raise ValueError("Essa diferença foi marcada como improcedente - não há como avançar.")
    proximo = _proximo_modulo(ajuste.status_modulo)
    if proximo is None:
        raise ValueError("Este ajuste já está na última etapa (Concluído) - não há como avançar mais.")

    agora = agora_br()
    usuario = usuario or "desconhecido"
    # Preenche os campos de rastreio da etapa que esta sendo pulada, so pra
    # nao deixar a auditoria com "quem/quando" em branco pra uma etapa que
    # o registro diz ter passado - mesma logica de nao perder historico que
    # o restante do fluxo normal já segue.
    if proximo == "Relatorio" or proximo == "Finance":
        ajuste.gestor_confirmado_em = ajuste.gestor_confirmado_em or agora
        ajuste.gestor_confirmado_por = ajuste.gestor_confirmado_por or usuario
    elif proximo == "Fiscal":
        ajuste.finance_concluido_em = ajuste.finance_concluido_em or agora
        ajuste.finance_concluido_por = ajuste.finance_concluido_por or usuario
    elif proximo == "Concluido":
        ajuste.fiscal_concluido_em = ajuste.fiscal_concluido_em or agora
        ajuste.fiscal_concluido_por = ajuste.fiscal_concluido_por or usuario

    ajuste.status_modulo = proximo
    ajuste.status_slug = status_slug(proximo)
    db.session.commit()
    return ajuste


# ── Analise de Causa Raiz (fila separada, ver LogisticaInventarioAnaliseCausa) ──
def listar_analises_causa(status: str | None = None) -> list[LogisticaInventarioAnaliseCausa]:
    query = LogisticaInventarioAnaliseCausa.query
    if status:
        query = query.filter_by(status=status)
    return query.order_by(LogisticaInventarioAnaliseCausa.solicitado_em.desc()).all()


def preencher_analise_causa(
    analise: LogisticaInventarioAnaliseCausa, motivo: str, usuario: str
) -> LogisticaInventarioAnaliseCausa:
    """Operador ou gestor registra a analise detalhada do motivo e marca a
    entrada como Concluida - nao afeta o status_modulo do ajuste (Finance/
    Fiscal/Concluido continuam seguindo seu proprio ritmo, independente
    dessa analise)."""
    motivo = (motivo or "").strip()
    if not motivo:
        raise ValueError("Informe a análise detalhada do motivo.")
    analise.motivo_causa_raiz = motivo
    analise.status = "Concluida"
    analise.analisado_por = usuario
    analise.analisado_em = agora_br()
    db.session.commit()
    return analise
