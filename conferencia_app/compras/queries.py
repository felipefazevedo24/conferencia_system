"""Queries SQL centralizadas para o ERP CPS (PostgreSQL).

Usam diretamente as tabelas reais do ERP (tos, tlis_mat, tcom_aux_os,
tnota_fiscal_item, tproduto, tstat_os).
"""

# -------------------------------------------------------------------
# Cobertura por estoque com alocação (CTE compartilhada; sem prefixo SQL_
# para a bridge não expor como consulta avulsa).
# O disponível do depósito 1 é consumido pelas linhas de OS abertas por
# ordem de necessidade. Comparar cada linha sozinha contra o saldo dava
# "coberto" para todas as OS que disputam o mesmo material (05/10/2026:
# 317 linhas; Chapa A36 1/2" tinha 358 kg para 1.340 kg de demanda).
# tproduto.estoque_disponivel_uso não serve: nulo em 8.095 produtos (todas
# as chapas) e desatualizado em outros 2.602.
# precisa = o que a linha ainda tira do estoque livre: pendente menos o que
# já está reservado para ela; linha com OC/SC não tira nada.
# -------------------------------------------------------------------
_ALOCACAO_ESTOQUE_CTE = """
estoque_alocado AS (
    SELECT a.cod_empresa, a.cod_os, a.cod_os_aux, a.guid_linha, a.precisa, a.disponivel,
           (a.precisa > 0 AND a.acumulado <= a.disponivel) AS coberto_estoque
    FROM (
        SELECT l.*,
               SUM(l.precisa) OVER (
                   PARTITION BY l.cod_empresa, l.cod_produto
                   ORDER BY l.dt_necessidade NULLS LAST, l.dt_entrada, l.cod_os, l.cod_os_aux, l.guid_linha
                   ROWS UNBOUNDED PRECEDING) AS acumulado
        FROM (
            SELECT lm.cod_empresa, lm.cod_os, lm.cod_os_aux, lm.guid_linha, lm.cod_produto,
                   lm.dt_necessidade, os.dt_entrada,
                   COALESCE(pd.qtde_disponivel, 0) AS disponivel,
                   CASE WHEN EXISTS (
                            SELECT 1 FROM public.tcom_aux_os x
                            WHERE x.cod_empresa = lm.cod_empresa AND x.cod_os = lm.cod_os
                              AND x.cod_os_aux = lm.cod_os_aux AND x.cod_produto = lm.cod_produto
                              AND COALESCE(x.cancelado, 0) = 0)
                        THEN 0
                        ELSE GREATEST(COALESCE(lm.qtde,0) - COALESCE(lm.qtde_entregue,0) - COALESCE(lm.qtde_reservada,0), 0)
                   END AS precisa
            FROM public.tlis_mat lm
            JOIN public.tos os ON os.cod_empresa = lm.cod_empresa AND os.codigo = lm.cod_os
            LEFT JOIN public.tproduto_deposito pd
                   ON pd.cod_empresa = lm.cod_empresa AND pd.cod_produto = lm.cod_produto AND pd.cod_deposito = 1
            WHERE lm.cod_empresa = %(cod_empresa)s
              AND COALESCE(os.cancelado, 0) = 0
              AND COALESCE(os.concluido, 0) = 0
        ) l
    ) a
)"""

# -------------------------------------------------------------------
# Lista materiais de uma OS espec?fica (filtro pelo n_os vis?vel)
# -------------------------------------------------------------------
SQL_MATERIAIS_POR_OS = """
WITH """ + _ALOCACAO_ESTOQUE_CTE + """,
oc_sc AS (
    SELECT cod_empresa,
           cod_os,
           cod_os_aux,
           cod_produto,
           STRING_AGG(DISTINCT NULLIF(cod_ord_compra::text, '0'), ', ' ORDER BY NULLIF(cod_ord_compra::text, '0')) AS n_oc,
           STRING_AGG(DISTINCT NULLIF(cod_solicitacao::text, '0'), ', ' ORDER BY NULLIF(cod_solicitacao::text, '0')) AS n_sc
    FROM public.tcom_aux_os
    WHERE COALESCE(cancelado, 0) = 0
    GROUP BY cod_empresa, cod_os, cod_os_aux, cod_produto
),
orc_link AS (
    SELECT DISTINCT ON (sg.cod_empresa, sg.cod_os)
           sg.cod_empresa, sg.cod_os, sg.cod_orcamento
    FROM public.torcamento_servico_gerados sg
    WHERE COALESCE(sg.cancelado, 0) = 0
    ORDER BY sg.cod_empresa, sg.cod_os, sg.cod_orcamento DESC
)
SELECT
    os.cod_empresa,
    os.codigo AS cod_os,
    os.n_os AS n_os,
    lm.cod_os_completo AS cod_os_completo,
    os.titulo AS titulo_os,
    os.u_classificacao AS classificacao,
    st.nome AS status_os,
    lm.cod_os_aux,
    lm.cod_produto,
    p.codigo_interno AS cod_interno,
    COALESCE(p.nome, lm.produto) AS material_descricao,
    lm.unidade,
    lm.qtde AS qtde_necessaria,
    COALESCE(lm.qtde_solicitada, 0) AS qtde_solicitada,
    COALESCE(lm.qtde_reservada, 0) AS qtde_reservada,
    COALESCE(lm.qtde_entregue, 0) AS qtde_entregue,
    COALESCE(lm.qtde_utilizada, 0) AS qtde_utilizada,
    lm.dt_necessidade,
    p.tipo_producao AS metodo_reposicao,
    oc.n_oc,
    oc.n_sc,
    CASE
        WHEN COALESCE(lm.qtde_entregue,0) >= COALESCE(lm.qtde,0) THEN 'ENTREGUE'
        WHEN oc.n_oc IS NOT NULL THEN 'OC EMITIDA'
        WHEN oc.n_sc IS NOT NULL THEN 'SOLICITACAO'
        -- Reserva antes da cobertura: linha já reservada não disputa o saldo livre.
        WHEN COALESCE(lm.qtde_reservada,0) >= COALESCE(lm.qtde,0) - COALESCE(lm.qtde_entregue,0) THEN 'RESERVADO'
        WHEN al.coberto_estoque THEN 'COBERTO ESTOQUE'
        ELSE 'A COMPRAR'
    END AS status_material,
    COALESCE(orc.dt_aprovacao, os.dt_aprovacao, os.dt_entrada)::timestamp AS engenharia_inicio,
    (COALESCE(orc.dt_aprovacao, os.dt_aprovacao, os.dt_entrada) + ((os.dt_prevista - COALESCE(orc.dt_aprovacao, os.dt_aprovacao, os.dt_entrada)) * 0.25))::timestamp AS engenharia_prazo,
    (COALESCE(orc.dt_aprovacao, os.dt_aprovacao, os.dt_entrada) + ((os.dt_prevista - COALESCE(orc.dt_aprovacao, os.dt_aprovacao, os.dt_entrada)) * 0.25))::timestamp AS compras_inicio,
    (COALESCE(orc.dt_aprovacao, os.dt_aprovacao, os.dt_entrada) + ((os.dt_prevista - COALESCE(orc.dt_aprovacao, os.dt_aprovacao, os.dt_entrada)) * 0.50))::timestamp AS compras_prazo,
    (COALESCE(orc.dt_aprovacao, os.dt_aprovacao, os.dt_entrada) + ((os.dt_prevista - COALESCE(orc.dt_aprovacao, os.dt_aprovacao, os.dt_entrada)) * 0.50))::timestamp AS producao_inicio,
    os.dt_prevista AS producao_prazo
FROM public.tos os
INNER JOIN public.tlis_mat lm ON lm.cod_empresa = os.cod_empresa AND lm.cod_os = os.codigo
LEFT JOIN public.tproduto p ON p.cod_empresa = lm.cod_empresa AND p.codigo = lm.cod_produto
LEFT JOIN estoque_alocado al ON al.cod_empresa = lm.cod_empresa AND al.cod_os = lm.cod_os
                            AND al.cod_os_aux = lm.cod_os_aux AND al.guid_linha = lm.guid_linha
LEFT JOIN public.tstat_os st ON st.cod_empresa = os.cod_empresa AND st.codigo = os.cod_status
LEFT JOIN oc_sc oc ON oc.cod_empresa = lm.cod_empresa AND oc.cod_os = lm.cod_os AND oc.cod_os_aux = lm.cod_os_aux AND oc.cod_produto = lm.cod_produto
LEFT JOIN orc_link ol ON ol.cod_empresa = os.cod_empresa AND ol.cod_os = os.codigo
LEFT JOIN public.torcamento orc ON orc.cod_empresa = os.cod_empresa AND orc.codigo = COALESCE(os.cod_orcamento, ol.cod_orcamento)
WHERE os.cod_empresa = %(cod_empresa)s
  AND (%(n_os_list)s::text[] IS NULL OR os.n_os = ANY(%(n_os_list)s::text[]))
  AND (%(classificacao)s::text IS NULL OR os.u_classificacao = %(classificacao)s::text)
  AND (CASE %(data_campo)s
            WHEN 'dt_aprovacao' THEN os.dt_aprovacao
            WHEN 'dt_prevista'  THEN os.dt_prevista
            ELSE os.dt_entrada
       END)::date BETWEEN COALESCE(%(data_de)s::date, '1900-01-01'::date)
                      AND COALESCE(%(data_ate)s::date, '9999-12-31'::date)
ORDER BY os.n_os, lm.cod_os_aux, p.codigo_interno
LIMIT %(limite)s;
"""

# -------------------------------------------------------------------
# Produção: estrutura e processos da OS (somente leitura no GRV).
# -------------------------------------------------------------------
# Consulta isolada do RPA de agrupamento. Mantem os filtros da consulta
# operacional do projeto de referencia e nunca modifica o GRV.
SQL_PRODUCAO_RPA_AGRUPAMENTO = """
SELECT tos.n_os, item.cod_os_completo, processo.codigo,
       tos.u_classificacao, item.subtitulo AS descricao,
       material.produto AS material, material.d1 AS largura_mm,
       material.d2 AS altura_mm, material.d3 AS comprimento_mm,
       material.qtde_formato_total AS qtde_formato,
       convert_from(processo.obs, 'LATIN1') AS obs,
       tos.cliente, tos.status_servico AS status_origem,
       processo.tiposervico AS tipo_servico,
       processo.finalizado AS processo_finalizado,
       tos.cancelado AS cancelada,
       CASE WHEN tos.cancelado <> 0 THEN 'CANCELADA'
            WHEN tos.concluido <> 0 THEN 'CONCLUIDA'
            WHEN tos.aprovado <> 1 THEN 'NAO APROVADA'
            ELSE 'ABERTA' END AS status_os
FROM public.tlis_mat material
JOIN public.tos_aux item ON item.cod_empresa = material.cod_empresa
    AND item.cod_os = material.cod_os AND item.codigo = material.cod_os_aux
JOIN public.tos tos ON tos.cod_empresa = item.cod_empresa AND tos.codigo = item.cod_os
JOIN public.tpro_pro processo ON processo.cod_empresa = item.cod_empresa
    AND processo.cod_os = item.cod_os AND processo.cod_os_aux = item.codigo
WHERE tos.cod_empresa = %(cod_empresa)s
  AND tos.n_os NOT LIKE 'E%%'
  AND tos.concluido = 0 AND tos.cancelado = 0 AND tos.aprovado = 1
  AND processo.finalizado = 0
  AND UPPER(COALESCE(processo.tiposervico, '')) LIKE 'CORTE LASER%%'
  AND UPPER(BTRIM(material.produto)) LIKE 'CHAPA%%'
  AND (%(busca)s = '' OR tos.n_os ILIKE %(busca_like)s
       OR item.cod_os_completo ILIKE %(busca_like)s
       OR processo.codigo::text = %(busca)s
       OR material.produto ILIKE %(busca_like)s
       OR tos.cliente ILIKE %(busca_like)s
       OR item.subtitulo ILIKE %(busca_like)s)
ORDER BY tos.n_os DESC, item.cod_os_completo, processo.codigo, material.produto
LIMIT %(limite)s
"""
# Consultas de rastreio do projeto Estrutura, adaptadas para o catalogo da bridge.
SQL_PRODUCAO_BUSCAR_OS = """
WITH budget_order_links AS (
    SELECT DISTINCT
        budget.cod_empresa,
        necessity.cod_os,
        budget.numero_orcamento AS n_orcamento
    FROM public.tsol_max_os budget
    JOIN public.tos_solicitacao_necessidade necessity
      ON necessity.cod_empresa = budget.cod_empresa
     AND necessity.guid_solicitacao = budget.guid_pai
    WHERE budget.cod_empresa = %(cod_empresa)s
      AND budget.numero_orcamento::text LIKE %(busca)s
),
matched_budgets AS (
    SELECT
        cod_empresa,
        cod_os,
        MIN(n_orcamento) AS n_orcamento
    FROM budget_order_links
    GROUP BY cod_empresa, cod_os
)
SELECT
    o.cod_empresa,
    o.codigo,
    o.n_os,
    o.titulo,
    o.status_servico,
    o.dt_prevista,
    o.n_desenho,
    o.u_classificacao,
    matched_item.cod_os_completo AS matched_item_code,
    matched_item.subtitulo AS matched_item_description,
    matched_budget.n_orcamento AS matched_budget_number
FROM public.tos o
LEFT JOIN LATERAL (
    SELECT
        a.codigo,
        a.cod_os_completo,
        a.subtitulo
    FROM public.tos_aux a
    WHERE a.cod_empresa = o.cod_empresa
      AND a.cod_os = o.codigo
      AND (
        a.cod_os_completo ILIKE %(busca)s
        OR a.subtitulo ILIKE %(busca)s
        OR a.n_desenho ILIKE %(busca)s
        OR a.posicao_desenho ILIKE %(busca)s
      )
    ORDER BY
        CASE
            WHEN LOWER(BTRIM(a.cod_os_completo)) = LOWER(BTRIM(%(termo)s))
            THEN 0
            ELSE 1
        END,
        a.codigo
    LIMIT 1
) matched_item ON TRUE
LEFT JOIN matched_budgets matched_budget
  ON matched_budget.cod_empresa = o.cod_empresa
 AND matched_budget.cod_os = o.codigo
WHERE o.cod_empresa = %(cod_empresa)s
  AND UPPER(BTRIM(o.n_os)) NOT LIKE 'E%%'
  AND (
    o.n_os ILIKE %(busca)s
    OR o.titulo ILIKE %(busca)s
    OR o.n_desenho ILIKE %(busca)s
    OR matched_item.codigo IS NOT NULL
    OR matched_budget.n_orcamento IS NOT NULL
  )
ORDER BY
    CASE
        WHEN LOWER(BTRIM(o.n_os)) = LOWER(BTRIM(%(termo)s)) THEN 0
        WHEN LOWER(BTRIM(matched_item.cod_os_completo)) = LOWER(BTRIM(%(termo)s))
        THEN 1
        WHEN BTRIM(matched_budget.n_orcamento::text) = BTRIM(%(termo)s)
        THEN 2
        ELSE 3
    END,
    o.n_os DESC
LIMIT %(limite)s
"""

SQL_PRODUCAO_OBTER_OS = """
SELECT
    cod_empresa,
    codigo,
    n_os,
    titulo,
    status_servico,
    dt_prevista,
    n_desenho,
    u_classificacao
FROM public.tos
WHERE cod_empresa = %(cod_empresa)s AND n_os = %(numero_os)s
ORDER BY codigo DESC
LIMIT 1
"""

SQL_PRODUCAO_ORCAMENTO_OS = """
WITH RECURSIVE origin_orders AS (
    SELECT %(cod_os)s::integer AS cod_os
    UNION
    SELECT request.cod_os
    FROM origin_orders origin
    JOIN public.tos_solicitacao_necessidade necessity
      ON necessity.cod_empresa = %(cod_empresa)s AND necessity.cod_os = origin.cod_os
    JOIN public.tsol_max_os request
      ON request.cod_empresa = necessity.cod_empresa
     AND request.guid_pai = necessity.guid_solicitacao
    WHERE request.cod_os IS NOT NULL
)
SELECT DISTINCT budget.numero_orcamento AS budget_number
FROM public.tsol_max_os budget
JOIN public.tos_solicitacao_necessidade necessity
  ON necessity.cod_empresa = budget.cod_empresa
 AND necessity.guid_solicitacao = budget.guid_pai
WHERE budget.cod_empresa = %(cod_empresa)s
  AND necessity.cod_os IN (SELECT cod_os FROM origin_orders)
  AND budget.numero_orcamento > 0
ORDER BY budget.numero_orcamento DESC
LIMIT 1
"""

SQL_PRODUCAO_DEPENDENCIAS_OS = """
WITH RECURSIVE budget_roots AS (
    SELECT DISTINCT necessity.cod_os
    FROM public.tsol_max_os budget
    JOIN public.tos_solicitacao_necessidade necessity
      ON necessity.cod_empresa = budget.cod_empresa
     AND necessity.guid_solicitacao = budget.guid_pai
    WHERE budget.cod_empresa = %(cod_empresa)s
      AND budget.numero_orcamento = %(numero_orcamento)s
),
dependency_walk AS (
    SELECT
        root.cod_os AS node_cod_os,
        NULL::integer AS dependent_cod_os
    FROM budget_roots root

    UNION

    SELECT
        generated_order.cod_os,
        dependency_walk.node_cod_os
    FROM dependency_walk
    JOIN public.tsol_max_os request
      ON request.cod_empresa = %(cod_empresa)s
     AND request.cod_os = dependency_walk.node_cod_os
    JOIN public.tos_solicitacao_necessidade generated_order
      ON generated_order.cod_empresa = request.cod_empresa
     AND generated_order.guid_solicitacao = request.guid_pai
    WHERE generated_order.cod_os <> dependency_walk.node_cod_os
)
SELECT DISTINCT
    service.cod_empresa,
    service.codigo,
    service.n_os,
    service.titulo,
    service.status_servico,
    service.dt_prevista,
    service.n_desenho,
    service.u_classificacao,
    dependency_walk.dependent_cod_os,
    service.codigo IN (SELECT cod_os FROM budget_roots) AS is_budget_order
FROM dependency_walk
JOIN public.tos service
  ON service.cod_empresa = %(cod_empresa)s
 AND service.codigo = dependency_walk.node_cod_os
WHERE UPPER(BTRIM(service.n_os)) NOT LIKE 'E%%'
ORDER BY service.n_os, dependency_walk.dependent_cod_os NULLS FIRST
"""

# Cronograma do painel visual: cada OS usa a data renegociada quando informada
# e, na ausencia dela, a data de entrega original. O vinculo com o orcamento
# usa as chaves oficiais do GRV e percorre as solicitacoes das dependencias.
SQL_PRODUCAO_CRONOGRAMA_ENTREGAS = """
WITH RECURSIVE due_orders AS (
    SELECT codigo AS cod_os,
           COALESCE(u_data_renegociacao, dt_prevista) AS dt_entrega_cronograma
    FROM public.tos
    WHERE cod_empresa = %(cod_empresa)s
      AND UPPER(BTRIM(n_os)) NOT LIKE 'E%%'
      AND COALESCE(u_data_renegociacao, dt_prevista) >= %(inicio)s::date
      AND COALESCE(u_data_renegociacao, dt_prevista) < %(fim)s::date
),
ancestor_orders AS (
    SELECT cod_os, cod_os AS due_cod_os, 0 AS depth,
           ARRAY[cod_os]::integer[] AS path
    FROM due_orders
    UNION ALL
    SELECT request.cod_os, ancestor.due_cod_os, ancestor.depth + 1,
           ancestor.path || request.cod_os
    FROM ancestor_orders ancestor
    JOIN public.tos_solicitacao_necessidade necessity
      ON necessity.cod_empresa = %(cod_empresa)s
     AND necessity.cod_os = ancestor.cod_os
    JOIN public.tsol_max_os request
      ON request.cod_empresa = necessity.cod_empresa
     AND request.guid_pai = necessity.guid_solicitacao
    WHERE request.cod_os IS NOT NULL
      AND NOT request.cod_os = ANY(ancestor.path)
),
budget_candidates AS (
    -- Vinculo exato registrado quando o orcamento gerou a OS.
    SELECT ancestor.due_cod_os, generated.cod_orcamento,
           ancestor.depth, 1 AS source_priority
    FROM ancestor_orders ancestor
    JOIN public.torcamento_servico_gerados generated
      ON generated.cod_empresa = %(cod_empresa)s
     AND generated.cod_os = ancestor.cod_os
     AND COALESCE(generated.cancelado, 0) = 0
    WHERE generated.cod_orcamento IS NOT NULL
    UNION ALL
    -- Vinculo direto gravado na propria OS (quando existente).
    SELECT ancestor.due_cod_os, service.cod_orcamento,
           ancestor.depth, 2 AS source_priority
    FROM ancestor_orders ancestor
    JOIN public.tos service
      ON service.cod_empresa = %(cod_empresa)s
     AND service.codigo = ancestor.cod_os
    WHERE service.cod_orcamento IS NOT NULL
    UNION ALL
    -- Fallback para OS gerada por solicitacao; escolhe a revisao mais recente.
    SELECT ancestor.due_cod_os, budget.codigo,
           ancestor.depth, 3 AS source_priority
    FROM ancestor_orders ancestor
    JOIN public.tos_solicitacao_necessidade necessity
      ON necessity.cod_empresa = %(cod_empresa)s
     AND necessity.cod_os = ancestor.cod_os
    JOIN public.tsol_max_os request
      ON request.cod_empresa = necessity.cod_empresa
     AND request.guid_pai = necessity.guid_solicitacao
    JOIN LATERAL (
        SELECT candidate.codigo
        FROM public.torcamento candidate
        WHERE candidate.cod_empresa = %(cod_empresa)s
          AND candidate.n_orcamento = request.numero_orcamento
        ORDER BY candidate.codigo DESC
        LIMIT 1
    ) budget ON TRUE
    WHERE request.numero_orcamento > 0
),
ranked_budget_ids AS (
    SELECT candidate.*,
           ROW_NUMBER() OVER (
               PARTITION BY candidate.due_cod_os
               ORDER BY candidate.depth, candidate.source_priority,
                        candidate.cod_orcamento DESC
           ) AS link_rank
    FROM budget_candidates candidate
),
resolved_budget_orders AS (
    SELECT due_cod_os AS cod_os, cod_orcamento
    FROM ranked_budget_ids
    WHERE link_rank = 1
),
budget_ids AS (
    SELECT DISTINCT cod_orcamento
    FROM resolved_budget_orders
),
budgets AS (
    SELECT budget.codigo, budget.n_orcamento, budget.versao
    FROM public.torcamento budget
    JOIN budget_ids selected ON selected.cod_orcamento = budget.codigo
    WHERE budget.cod_empresa = %(cod_empresa)s
),
seed AS (
    SELECT b.codigo AS cod_orcamento, os.codigo AS cod_os, FALSE AS principal
    FROM budgets b
    JOIN public.tos os ON os.cod_empresa = %(cod_empresa)s
                      AND os.cod_orcamento = b.codigo
    UNION
    SELECT b.codigo, sg.cod_os, FALSE
    FROM budgets b
    JOIN public.torcamento_servico_gerados sg
      ON sg.cod_empresa = %(cod_empresa)s AND sg.cod_orcamento = b.codigo
     AND COALESCE(sg.cancelado, 0) = 0
    UNION
    SELECT b.codigo, necessity.cod_os, TRUE
    FROM budgets b
    JOIN public.tsol_max_os request
      ON request.cod_empresa = %(cod_empresa)s
     AND request.numero_orcamento = b.n_orcamento
    JOIN public.tos_solicitacao_necessidade necessity
      ON necessity.cod_empresa = request.cod_empresa
     AND necessity.guid_solicitacao = request.guid_pai
    WHERE necessity.cod_os IS NOT NULL
),
linked AS (
    SELECT cod_orcamento, cod_os, principal FROM seed
    UNION
    SELECT linked.cod_orcamento, generated.cod_os, FALSE
    FROM linked
    JOIN public.tsol_max_os request
      ON request.cod_empresa = %(cod_empresa)s AND request.cod_os = linked.cod_os
    JOIN public.tos_solicitacao_necessidade generated
      ON generated.cod_empresa = request.cod_empresa
     AND generated.guid_solicitacao = request.guid_pai
    WHERE generated.cod_os IS NOT NULL
),
orders AS (
    SELECT cod_orcamento, cod_os, BOOL_OR(principal) AS principal
    FROM linked GROUP BY cod_orcamento, cod_os
),
scheduled_orders AS (
    SELECT resolved.cod_orcamento, resolved.cod_os,
           COALESCE(orders.principal, FALSE) AS principal,
           due.dt_entrega_cronograma
    FROM resolved_budget_orders resolved
    JOIN due_orders due ON due.cod_os = resolved.cod_os
    LEFT JOIN orders ON orders.cod_orcamento = resolved.cod_orcamento
                    AND orders.cod_os = resolved.cod_os
),
operation_counts AS (
    SELECT process.cod_os,
           COUNT(*)::integer AS total,
           COUNT(*) FILTER (WHERE process.finalizado = 1
                            OR process.concluido = 1
                            OR process.dt_finalizacao IS NOT NULL)::integer AS concluidas
    FROM public.tpro_pro process
    WHERE process.cod_empresa = %(cod_empresa)s
      AND process.cod_os IN (SELECT cod_os FROM scheduled_orders)
    GROUP BY process.cod_os
)
SELECT b.codigo AS cod_orcamento, b.n_orcamento, b.versao,
       scheduled.dt_entrega_cronograma, os.codigo AS cod_os, os.n_os,
       os.cliente, os.titulo, os.u_classificacao,
       os.status_servico, COALESCE(scheduled.principal, FALSE) AS principal,
       COALESCE(op.total, 0) AS operacoes_total,
       COALESCE(op.concluidas, 0) AS operacoes_concluidas
FROM budgets b
JOIN scheduled_orders scheduled ON scheduled.cod_orcamento = b.codigo
JOIN public.tos os ON os.cod_empresa = %(cod_empresa)s
                  AND os.codigo = scheduled.cod_os
LEFT JOIN operation_counts op ON op.cod_os = os.codigo
WHERE (%(classificacao)s::text IS NULL OR EXISTS (
    SELECT 1 FROM scheduled_orders class_orders
    JOIN public.tos class_os ON class_os.cod_empresa = %(cod_empresa)s
                            AND class_os.codigo = class_orders.cod_os
    WHERE class_orders.cod_orcamento = b.codigo
      AND class_orders.dt_entrega_cronograma = scheduled.dt_entrega_cronograma
      AND UPPER(BTRIM(class_os.u_classificacao)) = UPPER(BTRIM(%(classificacao)s::text))
))
AND (%(pesquisa)s::text IS NULL OR b.n_orcamento::text ILIKE %(pesquisa)s
     OR EXISTS (
       SELECT 1 FROM scheduled_orders search_orders
       JOIN public.tos search_os ON search_os.cod_empresa = %(cod_empresa)s
                                AND search_os.codigo = search_orders.cod_os
       WHERE search_orders.cod_orcamento = b.codigo
         AND search_orders.dt_entrega_cronograma = scheduled.dt_entrega_cronograma
         AND (search_os.n_os ILIKE %(pesquisa)s
              OR search_os.cliente ILIKE %(pesquisa)s
              OR search_os.titulo ILIKE %(pesquisa)s
              OR EXISTS (SELECT 1 FROM public.tos_aux item
                         WHERE item.cod_empresa = search_os.cod_empresa
                           AND item.cod_os = search_os.codigo
                           AND item.subtitulo ILIKE %(pesquisa)s))
     ))
ORDER BY scheduled.dt_entrega_cronograma, b.n_orcamento, principal DESC, os.codigo
"""

SQL_PRODUCAO_OS_ABERTAS = """
SELECT cod_empresa, codigo, n_os, titulo, status_servico, dt_prevista,
             n_desenho, u_classificacao
FROM public.tos
WHERE cod_empresa = %(cod_empresa)s
    AND UPPER(BTRIM(n_os)) NOT LIKE 'E%%'
    AND COALESCE(status_servico, '') !~* '(conclu|finaliz|cancel|encerr|fechad)'
ORDER BY dt_prevista NULLS LAST, n_os DESC
LIMIT %(limite)s
"""

SQL_PRODUCAO_ESTRUTURA_OS = """
SELECT codigo AS aux_code, cod_os_completo, subtitulo, n_desenho,
             revisao_desenho, posicao_desenho, qtde_pecas, qtde_un, os_pai,
             predecessora1, predecessora2, status, cod_staus, dt_entrada,
             dt_prevista, dt_final, cod_produto_mat_padrao, cod_interno_mat_padrao,
             desc_mat_padrao
FROM public.tos_aux
WHERE cod_empresa = %(cod_empresa)s AND cod_os = %(cod_os)s
ORDER BY codigo
"""

SQL_PRODUCAO_OPERACOES_OS = """
WITH reported_machines AS (
        SELECT cod_empresa, cod_os, cod_os_aux, seq_processo_prod,
                     string_agg(machine, ' / ' ORDER BY machine) AS machine
        FROM (
                SELECT DISTINCT cod_empresa, cod_os, cod_os_aux, seq_processo_prod,
                             btrim(maquina) AS machine
                FROM public.tctrl_ph
                WHERE cod_empresa = %(cod_empresa)s AND cod_os = %(cod_os)s
                    AND NULLIF(btrim(maquina), '') IS NOT NULL
        ) machines
        GROUP BY cod_empresa, cod_os, cod_os_aux, seq_processo_prod
)
SELECT process.cod_os_aux, process.codigo, process.tiposervico,
             process.cod_tp_servico, process.seq, process.finalizado,
             process.concluido, process.processo_travado, process.data_inicio,
             process.dt_incio_previsto, process.dt_termino_previsto,
             process.dt_finalizacao, process.hs_realizadas,
             process.maquina, process.pcp_dt_primeiro_apont,
             process.pcp_dt_ultimo_apont,
             COALESCE(reported_machines.machine, NULLIF(btrim(process.maquina), '')) AS maquina_real
FROM public.tpro_pro process
LEFT JOIN reported_machines
    ON reported_machines.cod_empresa = process.cod_empresa
 AND reported_machines.cod_os = process.cod_os
 AND reported_machines.cod_os_aux = process.cod_os_aux
 AND reported_machines.seq_processo_prod = process.seq
WHERE process.cod_empresa = %(cod_empresa)s AND process.cod_os = %(cod_os)s
ORDER BY process.cod_os_aux, process.seq NULLS LAST, process.codigo
"""

# Previsao de Servico de Terceiro (Logistica > Viagens). As datas previstas
# do PCP (dt_incio_previsto) nao servem: a producao roda atrasada. A
# previsao sai de onde o item esta no roteiro - quais processos ainda
# faltam antes do ST - somada ao tempo historico de cada um
# (SQL_PRODUCAO_ST_LEAD_TIME).
SQL_PRODUCAO_ST_PREVISAO = """
SELECT os.n_os, item.cod_os_completo, item.subtitulo, os.cliente,
       st.codigo AS processo_st, st.seq AS seq_st, st.tiposervico AS servico_st,
       antes.pendentes_antes, antes.pronto_desde, antes.pendentes_lista,
       serv.solicitado, serv.enviado, serv.dt_envio, serv.fornecedor,
       fora.fornecedor AS fora_fornecedor, fora.dt_envio AS fora_dt_envio,
       fora.dt_prevista_entrega AS fora_retorno_previsto,
       atual.tiposervico AS processo_atual,
       -- pcp_dt_primeiro_apont/data_inicio vem vazios no ERP mesmo com
       -- processo apontado; hs_realizadas e o que de fato se move.
       (COALESCE(atual.hs_realizadas, 0) > 0 OR EXISTS (
            SELECT 1 FROM public.taponta_aberto aberto
            WHERE aberto.cod_empresa = atual.cod_empresa
              AND aberto.cod_os = atual.cod_os
              AND aberto.cod_os_aux = atual.cod_os_aux
              AND aberto.seq_processo_prod = atual.seq)) AS atual_iniciado
FROM public.tpro_pro st
JOIN public.tos os ON os.cod_empresa = st.cod_empresa AND os.codigo = st.cod_os
JOIN public.tos_aux item ON item.cod_empresa = st.cod_empresa
    AND item.cod_os = st.cod_os AND item.codigo = st.cod_os_aux
CROSS JOIN LATERAL (
    -- pronto_desde separa demanda nova de ST antigo nunca finalizado no ERP.
    SELECT COUNT(*) FILTER (WHERE COALESCE(prev.finalizado, 0) = 0)::integer AS pendentes_antes,
           MAX(prev.dt_finalizacao) AS pronto_desde,
           ARRAY_AGG(UPPER(BTRIM(prev.tiposervico)) ORDER BY prev.seq)
               FILTER (WHERE COALESCE(prev.finalizado, 0) = 0) AS pendentes_lista
    FROM public.tpro_pro prev
    WHERE prev.cod_empresa = st.cod_empresa AND prev.cod_os = st.cod_os
      AND prev.cod_os_aux = st.cod_os_aux AND prev.seq < st.seq
) antes
LEFT JOIN LATERAL (
    SELECT prev.cod_empresa, prev.cod_os, prev.cod_os_aux, prev.seq,
           prev.tiposervico, prev.hs_realizadas
    FROM public.tpro_pro prev
    WHERE prev.cod_empresa = st.cod_empresa AND prev.cod_os = st.cod_os
      AND prev.cod_os_aux = st.cod_os_aux AND prev.seq < st.seq
      AND COALESCE(prev.finalizado, 0) = 0
    ORDER BY prev.seq
    LIMIT 1
) atual ON TRUE
-- Linha do ST na tela de Servico de Terceiro do ERP: cod_relaciona aponta
-- para tpro_pro.codigo (ex.: 10780/002 -> 183338). Comparado como texto
-- porque ha linhas antigas com valor solto (ex.: '2').
LEFT JOIN LATERAL (
    SELECT te.solicitado, te.enviado, te.dt_envio, te.fornecedor
    FROM public.tserv_te te
    WHERE te.cod_empresa = st.cod_empresa AND te.cod_os = st.cod_os
      AND te.cod_os_aux = st.cod_os_aux
      AND te.cod_relaciona::text = st.codigo::text
    ORDER BY te.aut_ DESC
    LIMIT 1
) serv ON TRUE
-- Item fisicamente em outro fornecedor (enviado e nao recebido): o proximo
-- ST so sai quando ele voltar.
LEFT JOIN LATERAL (
    SELECT te.fornecedor, te.dt_envio, te.dt_prevista_entrega
    FROM public.tserv_te te
    WHERE te.cod_empresa = st.cod_empresa AND te.cod_os = st.cod_os
      AND te.cod_os_aux = st.cod_os_aux
      AND COALESCE(te.enviado, 0) = 1 AND COALESCE(te.recebido, 0) = 0
      AND COALESCE(te.cod_relaciona::text, '') <> st.codigo::text
    ORDER BY te.dt_envio DESC NULLS LAST
    LIMIT 1
) fora ON TRUE
WHERE st.cod_empresa = %(cod_empresa)s
  AND COALESCE(st.finalizado, 0) = 0
  AND UPPER(COALESCE(st.tiposervico, '')) LIKE '%%TERCEIRO%%'
  -- A Logistica so planeja os envios de molde.
  AND UPPER(BTRIM(COALESCE(os.u_classificacao, ''))) = 'MOLDE'
  AND os.n_os NOT LIKE 'E%%'
  AND os.concluido = 0 AND os.cancelado = 0 AND os.aprovado = 1
ORDER BY antes.pendentes_antes, os.n_os, item.cod_os_completo, st.seq
LIMIT 3000
"""

# Tempo real de passagem de cada processo nos ultimos 180 dias: dias entre
# a finalizacao do processo anterior do item e a dele (fila + execucao).
# Validado em 16/10/2026: USINAGEM 3 = 6 dias, CORTE LASER = 4-5; processos
# de papelada (projeto, conferencia) dao 0 porque o PCP fecha em lote.
SQL_PRODUCAO_ST_LEAD_TIME = """
WITH fin AS (
    SELECT UPPER(BTRIM(p.tiposervico)) AS servico,
           p.dt_finalizacao::date AS fim,
           LAG(p.dt_finalizacao::date) OVER (
               PARTITION BY p.cod_os, p.cod_os_aux ORDER BY p.seq) AS fim_anterior
    FROM public.tpro_pro p
    WHERE p.cod_empresa = %(cod_empresa)s AND p.finalizado = 1
      AND p.dt_finalizacao IS NOT NULL
)
SELECT servico, COUNT(*)::integer AS qtd,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY fim - fim_anterior) AS mediana_dias
FROM fin
WHERE fim_anterior IS NOT NULL
  AND fim >= CURRENT_DATE - 180
  AND fim >= fim_anterior
GROUP BY servico
HAVING COUNT(*) >= 5
"""

SQL_PRODUCAO_MATERIAIS_ITEM = """
SELECT material.guid_linha::text AS line_id, material.cod_interno,
             material.produto, material.unidade, material.qtde,
             COALESCE(material.qtde_utilizada, 0) AS qtde_utilizada,
             material.cod_os_completo, stock.qtde_disponivel
FROM public.tlis_mat material
LEFT JOIN public.tproduto_deposito stock
    ON stock.cod_empresa = material.cod_empresa
 AND stock.cod_produto = material.cod_produto
 AND stock.cod_deposito = material.cod_deposito
WHERE material.cod_empresa = %(cod_empresa)s
    AND material.cod_os = %(cod_os)s
    AND material.cod_os_aux = %(cod_os_aux)s
ORDER BY material.cod_interno, material.produto, material.guid_linha
"""

SQL_PRODUCAO_APONTAMENTOS_ITEM = """
SELECT pointing.cod_os_aux, process.codigo AS operation_code,
             pointing.seq_processo_prod,
             CASE WHEN pointing.data IS NOT NULL AND pointing.inicio IS NOT NULL
                        THEN pointing.data::date + pointing.inicio::time
                        ELSE COALESCE(pointing.data, pointing.inicio) END AS started_at,
             COALESCE(NULLIF(btrim(pointing.maquina), ''), NULLIF(btrim(process.maquina), '')) AS machine,
             COALESCE(NULLIF(btrim(employee.nome), ''), 'Operador nao identificado') AS operator_name,
             ((pointing.parada1_ini IS NOT NULL AND pointing.parada1_fim IS NULL)
                OR (pointing.parada2_ini IS NOT NULL AND pointing.parada2_fim IS NULL)
                OR (pointing.parada3_ini IS NOT NULL AND pointing.parada3_fim IS NULL)
                OR (pointing.parada4_ini IS NOT NULL AND pointing.parada4_fim IS NULL)
                OR (pointing.parada5_ini IS NOT NULL AND pointing.parada5_fim IS NULL)
                OR (pointing.parada6_ini IS NOT NULL AND pointing.parada6_fim IS NULL)) AS paused
FROM public.taponta_aberto pointing
LEFT JOIN public.tpro_pro process
    ON process.cod_empresa = pointing.cod_empresa AND process.cod_os = pointing.cod_os
 AND process.cod_os_aux = pointing.cod_os_aux AND process.seq = pointing.seq_processo_prod
LEFT JOIN public.tfuncion employee
    ON employee.cod_empresa = pointing.cod_empresa AND employee.codigo = pointing.cod_funcionario
WHERE pointing.cod_empresa = %(cod_empresa)s AND pointing.cod_os = %(cod_os)s
    AND pointing.cod_os_aux = %(cod_os_aux)s
ORDER BY pointing.seq_processo_prod NULLS LAST, started_at, pointing.codigo
"""

SQL_PRODUCAO_RNCS_OS = """
SELECT cod_os_aux, codigo, titulo, status_rnc, dt_fechamento
FROM public.tn_conformidade
WHERE cod_empresa = %(cod_empresa)s AND cod_os = %(cod_os)s
ORDER BY codigo
"""

SQL_PRODUCAO_DOCUMENTOS_ITEM = """
SELECT codigo AS document_id, cod_os_aux, nome_arquivo, descricao,
             octet_length(anexo) AS size_bytes, 'drawing' AS kind,
             xmin::text AS content_revision
FROM public.tos_aux_desenhos
WHERE cod_empresa = %(cod_empresa)s AND cod_os = %(cod_os)s AND cod_os_aux = %(cod_os_aux)s
UNION ALL
SELECT codigo, cod_os_aux, nome_arquivo, descricao,
             octet_length(anexo), 'attachment', xmin::text
FROM public.tos_aux_anexos
WHERE cod_empresa = %(cod_empresa)s AND cod_os = %(cod_os)s AND cod_os_aux = %(cod_os_aux)s
UNION ALL
SELECT codigo, cod_os_aux, nome_arquivo, descricao,
             octet_length(anexo), 'image', xmin::text
FROM public.tos_aux_imagens
WHERE cod_empresa = %(cod_empresa)s AND cod_os = %(cod_os)s AND cod_os_aux = %(cod_os_aux)s
ORDER BY kind, document_id
"""

SQL_PRODUCAO_DOCUMENTOS_OS = SQL_PRODUCAO_DOCUMENTOS_ITEM.replace(
    " AND cod_os_aux = %(cod_os_aux)s", ""
)

SQL_PRODUCAO_ITEM_PREVIEW_CONTEXT = """
WITH orc_link AS (
    SELECT DISTINCT ON (sg.cod_empresa, sg.cod_os)
        sg.cod_empresa, sg.cod_os, sg.cod_orcamento
    FROM public.torcamento_servico_gerados sg
    WHERE COALESCE(sg.cancelado, 0) = 0
    ORDER BY sg.cod_empresa, sg.cod_os, sg.cod_orcamento DESC
)
SELECT item.codigo AS aux_code, item.cod_os_completo, item.subtitulo,
    item.n_desenho, item.revisao_desenho, item.posicao_desenho,
    COALESCE(os.cod_orcamento, orc_link.cod_orcamento) AS cod_orcamento,
    COALESCE(os.n_orcamento, orc.n_orcamento) AS n_orcamento,
    os.u_classificacao AS segmento, os.titulo
FROM public.tos os
INNER JOIN public.tos_aux item
     ON item.cod_empresa = os.cod_empresa AND item.cod_os = os.codigo
LEFT JOIN orc_link
    ON orc_link.cod_empresa = os.cod_empresa AND orc_link.cod_os = os.codigo
LEFT JOIN public.torcamento orc
    ON orc.cod_empresa = os.cod_empresa
      AND orc.codigo = COALESCE(os.cod_orcamento, orc_link.cod_orcamento)
WHERE os.cod_empresa = %(cod_empresa)s AND os.codigo = %(cod_os)s
  AND item.codigo = %(cod_os_aux)s
LIMIT 1
"""

SQL_PRODUCAO_DESENHO_ARQUIVO = """
SELECT codigo AS document_id, nome_arquivo, octet_length(anexo) AS size_bytes,
    xmin::text AS content_revision,
    CASE WHEN octet_length(anexo) <= %(max_bytes)s THEN anexo END AS anexo
FROM public.tos_aux_desenhos
WHERE cod_empresa = %(cod_empresa)s AND cod_os = %(cod_os)s
    AND cod_os_aux = %(cod_os_aux)s AND codigo = %(document_id)s
LIMIT 1
"""

SQL_PRODUCAO_ANEXO_ARQUIVO = SQL_PRODUCAO_DESENHO_ARQUIVO.replace("tos_aux_desenhos", "tos_aux_anexos")
SQL_PRODUCAO_IMAGEM_ARQUIVO = SQL_PRODUCAO_DESENHO_ARQUIVO.replace("tos_aux_desenhos", "tos_aux_imagens")

SQL_PRODUCAO_ORIGEM_SCHEMA = """
SELECT count(*) = 2 AS supported
FROM information_schema.columns
WHERE table_schema = 'public' AND table_name = 'tos_aux'
    AND column_name IN ('cod_os_orig', 'cod_os_aux_orig')
    AND %(cod_empresa)s > 0
"""

SQL_PRODUCAO_ITEM_ORIGEM = """
SELECT origin.cod_os, origin.codigo AS cod_os_aux,
       origin.n_desenho, origin.revisao_desenho
FROM public.tos_aux item
INNER JOIN public.tos_aux origin
    ON origin.cod_empresa = item.cod_empresa
   AND origin.cod_os = item.cod_os_orig
   AND origin.codigo = item.cod_os_aux_orig
WHERE item.cod_empresa = %(cod_empresa)s
  AND item.cod_os = %(cod_os)s
  AND item.codigo = %(cod_os_aux)s
  AND (origin.cod_os <> item.cod_os OR origin.codigo <> item.codigo)
LIMIT 1
"""

# -------------------------------------------------------------------
# Indicadores de GAP de compras (necessidade x em OC x recebido)
# -------------------------------------------------------------------
SQL_GAP_COMPRAS = """
WITH necessidade AS (
    SELECT lm.cod_empresa,
           lm.cod_produto,
           SUM(lm.qtde) AS qtd_necessaria,
           SUM(COALESCE(lm.qtde_solicitada, 0)) AS qtd_solicitada,
           SUM(COALESCE(lm.qtde_entregue, 0)) AS qtd_recebida_lm,
           STRING_AGG(DISTINCT os.u_classificacao, ', ' ORDER BY os.u_classificacao) AS classificacoes,
           STRING_AGG(DISTINCT os.n_os, ', ' ORDER BY os.n_os) AS os_lista,
           STRING_AGG(DISTINCT lm.cod_os_completo, ', ' ORDER BY lm.cod_os_completo) AS cod_os_completo_lista,
           COUNT(DISTINCT os.codigo) AS qtd_os
    FROM public.tlis_mat lm
    INNER JOIN public.tos os ON os.cod_empresa = lm.cod_empresa AND os.codigo = lm.cod_os
    WHERE os.cod_empresa = %(cod_empresa)s
      AND COALESCE(os.cancelado, 0) = 0
      AND COALESCE(os.concluido, 0) = 0
      AND (%(classificacao)s::text IS NULL OR os.u_classificacao = %(classificacao)s::text)
      AND (%(n_os_list)s::text[] IS NULL OR os.n_os = ANY(%(n_os_list)s::text[]))
      AND (CASE %(data_campo)s
                WHEN 'dt_aprovacao' THEN os.dt_aprovacao
                WHEN 'dt_prevista'  THEN os.dt_prevista
                ELSE os.dt_entrada
           END)::date BETWEEN COALESCE(%(data_de)s::date, '1900-01-01'::date)
                          AND COALESCE(%(data_ate)s::date, '9999-12-31'::date)
    GROUP BY lm.cod_empresa, lm.cod_produto
),
em_oc AS (
    SELECT c.cod_empresa,
           c.cod_produto,
           SUM(COALESCE(c.qtde, 0) - COALESCE(c.qtde_devolucao, 0)) AS qtd_em_oc
    FROM public.tcom_aux_os c
    WHERE c.cod_empresa = %(cod_empresa)s
    GROUP BY c.cod_empresa, c.cod_produto
),
recebido_nf AS (
    SELECT nfi.cod_empresa,
           nfi.cod_produto,
           SUM(COALESCE(nfi.qtde, 0)) AS qtd_recebida_nf
    FROM public.tnota_fiscal_item nfi
    WHERE nfi.cod_empresa = %(cod_empresa)s
      AND nfi.cod_ordem_compra IS NOT NULL
    GROUP BY nfi.cod_empresa, nfi.cod_produto
)
SELECT
    n.cod_empresa,
    n.cod_produto,
    p.codigo_interno AS cod_interno,
    p.nome AS material_descricao,
    p.metodo_reposicao AS metodo_reposicao,
    n.classificacoes AS classificacao,
    n.os_lista AS n_os,
    n.cod_os_completo_lista AS cod_os_completo,
    n.qtd_os,
    n.qtd_necessaria,
    n.qtd_solicitada,
    COALESCE(o.qtd_em_oc, 0) AS qtd_em_oc,
    COALESCE(r.qtd_recebida_nf, n.qtd_recebida_lm, 0) AS qtd_recebida,
    n.qtd_necessaria - COALESCE(o.qtd_em_oc, 0) - COALESCE(r.qtd_recebida_nf, n.qtd_recebida_lm, 0) AS gap
FROM necessidade n
LEFT JOIN em_oc o ON o.cod_empresa = n.cod_empresa AND o.cod_produto = n.cod_produto
LEFT JOIN recebido_nf r ON r.cod_empresa = n.cod_empresa AND r.cod_produto = n.cod_produto
LEFT JOIN public.tproduto p ON p.cod_empresa = n.cod_empresa AND p.codigo = n.cod_produto
WHERE (%(metodo)s::int IS NULL OR p.metodo_reposicao = %(metodo)s::int)
  AND n.qtd_necessaria - COALESCE(o.qtd_em_oc, 0) - COALESCE(r.qtd_recebida_nf, n.qtd_recebida_lm, 0) > 0
ORDER BY gap DESC NULLS LAST
LIMIT 1000;
"""

SQL_HEALTHCHECK = "SELECT 1 AS ok;"

# -------------------------------------------------------------------
# Endereçamento: OS -> produto acabado (tos.cod_produto). Produto acabado =
# tipo_item '04' (SPED); com o tipo em branco (cadastro novo, ex.: OS 11078
# -> 23-01-05879), vale a família "N - 04 - PRODUTOS". Serviço/insumo com
# tipo preenchido fica de fora. n_os é único (conferido em 06/10/2026).
# -------------------------------------------------------------------
SQL_OS_PRODUTO_ACABADO = """
SELECT os.n_os, p.codigo_interno, p.nome, os.titulo,
       COALESCE(os.concluido, 0) AS concluido, COALESCE(os.cancelado, 0) AS cancelado
FROM public.tos os
JOIN public.tproduto p ON p.cod_empresa = os.cod_empresa AND p.codigo = os.cod_produto
LEFT JOIN public.tfamilia f ON f.cod_empresa = p.cod_empresa AND f.codigo = p.cod_familia
WHERE os.cod_empresa = %(cod_empresa)s
  AND os.n_os = %(n_os)s
  AND (TRIM(COALESCE(p.tipo_item, '')) = '04'
       OR (TRIM(COALESCE(p.tipo_item, '')) = '' AND COALESCE(f.nome, '') ~ '^[A-Z]+ - 04 - '))
LIMIT 5;
"""

# -------------------------------------------------------------------
# Endereçamento: saídas concluídas do depósito 1 (prateleira), para baixar a
# quantidade por endereço. Mapeado nos dados reais em 17/11/2026:
# guid_linha é único por linha (103 mil linhas, nenhum repetido) e é a chave
# da baixa; tsaida_e.estoque_baixado = 1 é a saída concluída (a digitação
# fica nula). A data não tem hora. localizacao_estoque vem COPIADA do
# cadastro do produto - com 2+ endereços chega a lista inteira.
# -------------------------------------------------------------------
# Estorno de saída no depósito 1, pelo kardex (enderecamento_service.
# tratar_estornos). Saída e transferência saem com qtde negativa; o estorno
# vem positivo no mesmo tipo e a obs cita a saída original ("SAÍDA COD. N"),
# como no consumo da bridge (SQL_CONSUMO_CARDEX). Transferência de volta da
# produção (2 -> 1) também entra: é o material voltando.
SQL_ENDERECAMENTO_ESTORNOS = """
SELECT c.id AS id_kardex, UPPER(TRIM(p.codigo_interno)) AS codigo,
       c.dt_hora_movimentacao AS quando,
       COALESCE(c.qtde_movimentada, 0)::double precision AS qtde,
       substring(UPPER(COALESCE(c.obs, '')) from 'SA.DA C.D[.] ([0-9]+)') AS saida,
       LEFT(COALESCE(c.obs, ''), 200) AS obs
FROM public.tproduto_cardex c
JOIN public.tproduto p ON p.cod_empresa = c.cod_empresa AND p.codigo = c.cod_produto
WHERE c.cod_empresa = %(cod_empresa)s
  AND c.cod_deposito = 1
  AND c.tipo_movimento IN (1, 2)
  AND UPPER(COALESCE(c.tabela_link, '')) IN ('TSAIDA_E', 'TOS', 'TPRODUTO')
  AND COALESCE(c.qtde_movimentada, 0) > 0
  AND c.dt_hora_movimentacao >= %(desde)s
  AND UPPER(TRIM(p.codigo_interno)) = ANY(%(codigos)s)
ORDER BY c.dt_hora_movimentacao, c.id
LIMIT 2000;
"""

SQL_ENDERECAMENTO_SAIDAS = """
SELECT i.guid_linha, UPPER(TRIM(p.codigo_interno)) AS codigo, i.cod_rel AS saida,
       COALESCE(h.dt_efetiva, h.data)::date AS data,
       COALESCE(i.qtde, 0)::double precision AS qtde,
       COALESCE(TRIM(i.unidade), '') AS unidade,
       COALESCE(TRIM(i.localizacao_estoque), '') AS localizacao
FROM public.tsaidaax i
JOIN public.tsaida_e h ON h.cod_empresa = i.cod_empresa AND h.codigo = i.cod_rel
JOIN public.tproduto p ON p.cod_empresa = i.cod_empresa AND p.codigo = i.cod_produto
WHERE i.cod_empresa = %(cod_empresa)s
  AND i.cod_deposito = 1
  AND COALESCE(h.estoque_baixado, 0) = 1
  AND COALESCE(h.dt_efetiva, h.data) >= %(desde)s
  AND UPPER(TRIM(p.codigo_interno)) = ANY(%(codigos)s)
ORDER BY i.cod_rel, i.guid_linha
LIMIT 2000;
"""

SQL_CLASSIFICACOES = """
SELECT u_classificacao AS classificacao, COUNT(*) AS qtd
FROM public.tos
WHERE cod_empresa = %(cod_empresa)s
  AND u_classificacao IS NOT NULL
GROUP BY u_classificacao
ORDER BY qtd DESC;
"""


# -------------------------------------------------------------------
# Painel OS (PCP) — colunas conforme tela do ERP + planilha apiclumbia.xlsx.
# Campos sem fonte confirmada no schema CPS (possui_engenharia,
# engf1_finalizada, tp_dt_finalizacao, det_finalizado,
# status_disponibilidade) retornam NULL.
# Fases (engenharia/compras/producao) são derivadas por proporção do
# período entre dt_entrada e dt_prevista (25% / 50% / 100%).
# -------------------------------------------------------------------
SQL_OS_PAINEL = """
WITH """ + _ALOCACAO_ESTOQUE_CTE + """,
tp AS (
    -- tos_aux agregado: tipo de molde, contagens de lista_materiais_ok
    -- (usado para 'Com lista' / 'sem lista') e processo_produtivo_ok
    -- (usado para distinguir 'sem processos' / 'não' em producao).
    SELECT cod_empresa, cod_os,
           STRING_AGG(DISTINCT sistema_molde, ', ' ORDER BY sistema_molde) AS tp_molde,
           MAX(cod_os_completo)                                            AS cod_os_completo,
           COUNT(*)                                                       AS n_aux,
           COUNT(*) FILTER (WHERE COALESCE(lista_materiais_ok,0)=1)       AS n_lm_ok,
           COUNT(*) FILTER (WHERE COALESCE(processo_produtivo_ok,0)=1)    AS n_pp_ok
    FROM   public.tos_aux
    GROUP  BY cod_empresa, cod_os
),
pp AS (
    -- Processos produtivos cadastrados (tpro_pro): existencia e
    -- finalizacao de todos. Usado para producao_finalizada='sim'.
    SELECT cod_empresa, cod_os,
           COUNT(*)                                           AS n_pp,
           BOOL_AND(COALESCE(finalizado,0)=1)                 AS pp_all_fin
    FROM   public.tpro_pro
    GROUP  BY cod_empresa, cod_os
),
oc AS (
    SELECT cod_empresa, cod_os,
           COUNT(*) FILTER (WHERE COALESCE(cancelado,0)=0)             AS qtd_oc_ativas,
           COUNT(*) FILTER (WHERE COALESCE(cod_ord_compra,0)<>0
                            AND COALESCE(cancelado,0)=0)               AS qtd_oc_emitida
    FROM   public.tcom_aux_os
    GROUP  BY cod_empresa, cod_os
),
disp AS (
    -- status_disponibilidade: checa se o estoque disponivel de cada item
    -- da lista de materiais cobre a necessidade liquida (qtde - entregue -
    -- compra ja contratada). Quando TODO item esta coberto, o ERP entende
    -- que nao precisa gerar OC para essa OS.
    -- Aderencia observada: 73 pct das OS DISPONIVEL nao tem OC ativa
    -- (medida com tproduto.estoque_disponivel_uso; desde 05/10/2026 a
    -- cobertura vem da alocação do depósito 1 - ver estoque_alocado).
    SELECT lm.cod_empresa, lm.cod_os,
           COUNT(*)                                              AS n_itens_lm,
           COUNT(*) FILTER (
               WHERE COALESCE(al.precisa, 0) > 0 AND NOT COALESCE(al.coberto_estoque, FALSE)
           )                                                     AS n_itens_descobertos
    FROM   public.tlis_mat lm
    LEFT   JOIN estoque_alocado al
           ON al.cod_empresa = lm.cod_empresa
          AND al.cod_os      = lm.cod_os
          AND al.cod_os_aux  = lm.cod_os_aux
          AND al.guid_linha  = lm.guid_linha
    GROUP  BY lm.cod_empresa, lm.cod_os
),
-- Liga OS ao orçamento que a gerou (cod_orcamento aponta para torcamento.codigo).
-- Quando 1 OS é gerada por mais de 1 orçamento (raro), pega o mais recente aprovado.
orc_link AS (
    SELECT DISTINCT ON (sg.cod_empresa, sg.cod_os)
           sg.cod_empresa, sg.cod_os, sg.cod_orcamento
    FROM   public.torcamento_servico_gerados sg
    WHERE  COALESCE(sg.cancelado, 0) = 0
    ORDER  BY sg.cod_empresa, sg.cod_os, sg.cod_orcamento DESC
)
SELECT
    os.cod_empresa,
    os.codigo                                            AS cod_os,
    os.dt_entrada,
    os.n_os,
    tp.cod_os_completo                                   AS cod_os_completo,
    os.titulo,
    COALESCE(os.n_orcamento, orc.n_orcamento)            AS n_orcamento,
    COALESCE(NULLIF(os.versao_orcamento, ''), orc.versao) AS versao,
    os.cliente,
    COALESCE(os.dt_aprovacao, orc.dt_aprovacao)          AS dt_aprovacao,
    orc.dt_previsao_entrega                              AS dt_previsao_entrega,
    os.dt_prevista,
    NULL::timestamp                                      AS prazo_entrega,
    os.dt_inicio_mais_cedo                               AS dt_inicio,
    EXTRACT(WEEK FROM os.dt_entrada)::int                AS semana_os,
    os.classificacao,
    os.u_classificacao,
    os.u_classificacao_ii,
    os.u_complexibilidade_do_pro,
    os.u_complexibilidade_produc,
    NULL::text                                           AS possui_engenharia,
    NULL::text                                           AS engf1_finalizada,
    NULL::timestamp                                      AS tp_dt_finalizacao,
    tp.tp_molde,
    NULL::text                                           AS det_finalizado,
    -- 'Com lista' quando algum tos_aux tem lista_materiais_ok=1
    -- (mesma semantica observada na planilha apiclumbia, ~87 pct de aderencia).
    CASE WHEN COALESCE(tp.n_lm_ok, 0) > 0 THEN 'Com lista'
         ELSE 'sem lista'
    END                                                  AS status_lis_material,
    -- Mantida a regra atual (EMITIDA/SEM OC) ate que a logica de
    -- 'Sem necessidade de compra' / 'Todos com OC' do gerador externo
    -- seja decifrada. Investigacao em aberto.
    CASE WHEN oc.qtd_oc_emitida > 0 THEN 'EMITIDA'
         WHEN oc.qtd_oc_ativas  > 0 THEN 'EM ABERTO'
         ELSE 'SEM OC'
    END                                                  AS status_ordem_compra,
    os.status_servico                                    AS status_processamento,
    -- status_disponibilidade: 'DISPONIVEL' quando o estoque cobre todos os
    -- itens da lista; 'INDISPONIVEL' caso falte algum; NULL quando nao ha
    -- lista de materiais cadastrada (logo, sem como avaliar).
    CASE WHEN COALESCE(disp.n_itens_lm,0) = 0           THEN NULL
         WHEN COALESCE(disp.n_itens_descobertos,0) = 0  THEN 'DISPONIVEL'
         ELSE 'INDISPONIVEL'
    END                                                  AS status_disponibilidade,
    -- perc_real: tkpi_os.pcp_serv_percentual ja vem em base 100;
    -- convertemos para fracao (0..1) como na planilha apiclumbia.
    ROUND((kpi.pcp_serv_percentual / 100.0)::numeric, 4) AS perc_real,
    -- producao_finalizada em 3 niveis (mesma nomenclatura do apiclumbia):
    --   'sim'           : OS concluida OU todos tpro_pro finalizados.
    --   'sem processos' : sem nenhum apontamento real (pcp_serv_percentual nulo ou 0).
    --   'n\u00e3o'           : caso contrario (em andamento, ja apontou algo).
    -- Acerto vs xls = 85 pct (sim=100 pct, sem processos=~80 pct).
    CASE WHEN COALESCE(os.concluido,0) = 1
           OR (COALESCE(pp.n_pp,0) > 0 AND pp.pp_all_fin)            THEN 'sim'
         WHEN COALESCE(kpi.pcp_serv_percentual, 0) = 0               THEN 'sem processos'
         ELSE 'não'
    END                                                  AS producao_finalizada,
    kpi.pcp_os_dt_primeiro_apont                         AS primeiro_apontamento,
    kpi.pcp_os_dt_ultimo_apont                           AS ultimo_apontamento,
    CASE WHEN os.dt_prevista IS NOT NULL AND os.dt_entrada IS NOT NULL
         THEN ROUND(EXTRACT(EPOCH FROM (os.dt_prevista - os.dt_entrada))::numeric / 604800.0, 2)
    END                                                  AS prazo_semanas,
    -- origem: identificador do orçamento que originou a OS.
    CASE WHEN COALESCE(os.n_orcamento, orc.n_orcamento) IS NOT NULL
         THEN 'ORÇ.: ' || COALESCE(os.n_orcamento, orc.n_orcamento)::text
    END                                                  AS origem,
    -- Fases derivadas: 25%% engenharia / 25%% compras / 50%% producao do
    -- intervalo entre a aprovacao do orcamento (ou criacao da OS, quando
    -- nao ha orcamento) e a previsao de entrega (os.dt_prevista).
    COALESCE(orc.dt_aprovacao, os.dt_aprovacao, os.dt_entrada)::timestamp AS engenharia_inicio,
    (COALESCE(orc.dt_aprovacao, os.dt_aprovacao, os.dt_entrada)
        + ((os.dt_prevista - COALESCE(orc.dt_aprovacao, os.dt_aprovacao, os.dt_entrada)) * 0.25))::timestamp AS engenharia_prazo,
    (COALESCE(orc.dt_aprovacao, os.dt_aprovacao, os.dt_entrada)
        + ((os.dt_prevista - COALESCE(orc.dt_aprovacao, os.dt_aprovacao, os.dt_entrada)) * 0.25))::timestamp AS compras_inicio,
    (COALESCE(orc.dt_aprovacao, os.dt_aprovacao, os.dt_entrada)
        + ((os.dt_prevista - COALESCE(orc.dt_aprovacao, os.dt_aprovacao, os.dt_entrada)) * 0.50))::timestamp AS compras_prazo,
    (COALESCE(orc.dt_aprovacao, os.dt_aprovacao, os.dt_entrada)
        + ((os.dt_prevista - COALESCE(orc.dt_aprovacao, os.dt_aprovacao, os.dt_entrada)) * 0.50))::timestamp AS producao_inicio,
    os.dt_prevista                                       AS producao_prazo
FROM       public.tos os
LEFT JOIN  orc_link ol ON ol.cod_empresa = os.cod_empresa AND ol.cod_os = os.codigo
LEFT JOIN  public.torcamento orc
        ON orc.cod_empresa = os.cod_empresa
       AND orc.codigo      = COALESCE(os.cod_orcamento, ol.cod_orcamento)
LEFT JOIN  tp ON tp.cod_empresa = os.cod_empresa AND tp.cod_os = os.codigo
LEFT JOIN  pp ON pp.cod_empresa = os.cod_empresa AND pp.cod_os = os.codigo
LEFT JOIN  oc ON oc.cod_empresa = os.cod_empresa AND oc.cod_os = os.codigo
LEFT JOIN  disp ON disp.cod_empresa = os.cod_empresa AND disp.cod_os = os.codigo
LEFT JOIN  public.tkpi_os kpi
        ON kpi.cod_empresa = os.cod_empresa AND kpi.cod_os = os.codigo
WHERE  os.cod_empresa = %(cod_empresa)s
  AND  COALESCE(os.cancelado, 0) = 0
  AND  (%(somente_abertas)s::int = 0 OR COALESCE(os.concluido, 0) = 0)
  AND  (%(classificacao)s::text IS NULL OR os.u_classificacao = %(classificacao)s::text)
  AND  (%(n_os_list)s::text[] IS NULL OR os.n_os = ANY(%(n_os_list)s::text[]))
  AND  (CASE %(data_campo)s
            WHEN 'dt_aprovacao' THEN COALESCE(os.dt_aprovacao, orc.dt_aprovacao)
            WHEN 'dt_prevista'  THEN os.dt_prevista
            ELSE os.dt_entrada
        END)::date BETWEEN COALESCE(%(data_de)s::date,  '1900-01-01'::date)
                       AND COALESCE(%(data_ate)s::date, '9999-12-31'::date)
ORDER BY os.dt_entrada DESC NULLS LAST, os.n_os
LIMIT %(limite)s;
"""


# -------------------------------------------------------------------
# Historico de ordens de compra (abertas e encerradas)
# - Header: 1 linha por cod_ordem_compra
# - Itens: detalhe por OS/produto da OC
# -------------------------------------------------------------------
SQL_HIST_OC_HEADER = """
WITH compras_ref AS (
    SELECT DISTINCT ON (c.cod_empresa, c.cod_ordem_compra)
           c.cod_empresa,
           c.cod_ordem_compra,
           c.codigo                                AS cod_compra,
           c.dt_lancamento,
           c.dt_recebimento,
           c.status                                AS cod_status_oc,
           c.fornecedor,
           c.total_produtos,
           c.total,
           c.comprador
    FROM   public.tcompras c
    WHERE  c.cod_empresa = %(cod_empresa)s
      AND  COALESCE(c.cod_ordem_compra, 0) <> 0
    ORDER  BY c.cod_empresa, c.cod_ordem_compra,
              COALESCE(c.dt_lancamento, c.dt_recebimento) DESC NULLS LAST,
              c.codigo DESC
),
base AS (
    SELECT
        ao.cod_empresa,
        ao.cod_ord_compra                          AS cod_ordem_compra,
        os.u_classificacao                         AS classificacao,
        os.n_os                                    AS n_os,
        ao.cod_produto,
        COALESCE(ao.qtde, 0)                       AS qtde,
        COALESCE(ao.qtde_devolucao, 0)             AS qtde_devolucao,
        cr.cod_compra,
        cr.dt_lancamento,
        cr.dt_recebimento,
        COALESCE(
            cr.dt_lancamento::date,
            (CASE %(data_campo)s
                WHEN 'dt_aprovacao' THEN os.dt_aprovacao
                WHEN 'dt_prevista'  THEN os.dt_prevista
                ELSE os.dt_entrada
            END)::date
        )                                           AS data_referencia,
        cr.cod_status_oc,
        cr.fornecedor,
        cr.total_produtos,
        cr.total,
        cr.comprador,
        st.nome                                    AS status_oc_nome,
        CASE
            WHEN cr.dt_recebimento IS NOT NULL THEN 'ENCERRADA'
            WHEN COALESCE(st.nome, '') ~* '(ENCERR|CONCL|FECH|FINAL|RECEB)' THEN 'ENCERRADA'
            ELSE 'ABERTA'
        END                                        AS situacao_oc
    FROM   public.tcom_aux_os ao
    LEFT   JOIN public.tos os
           ON os.cod_empresa = ao.cod_empresa
          AND os.codigo      = ao.cod_os
    LEFT   JOIN compras_ref cr
           ON cr.cod_empresa      = ao.cod_empresa
          AND cr.cod_ordem_compra = ao.cod_ord_compra
    LEFT   JOIN public.tstat_oc st
           ON st.cod_empresa = cr.cod_empresa
          AND st.codigo      = cr.cod_status_oc
    WHERE  ao.cod_empresa = %(cod_empresa)s
      AND  COALESCE(ao.cancelado, 0) = 0
      AND  COALESCE(ao.cod_ord_compra, 0) <> 0
      AND  (%(classificacao)s::text IS NULL OR os.u_classificacao = %(classificacao)s::text)
      AND  (%(n_os_list)s::text[] IS NULL OR os.n_os = ANY(%(n_os_list)s::text[]))
      AND  (
            (%(data_de)s::date IS NULL AND %(data_ate)s::date IS NULL)
            OR COALESCE(
                cr.dt_lancamento::date,
                (CASE %(data_campo)s
                    WHEN 'dt_aprovacao' THEN os.dt_aprovacao
                    WHEN 'dt_prevista'  THEN os.dt_prevista
                    ELSE os.dt_entrada
                END)::date
            ) BETWEEN COALESCE(%(data_de)s::date,  '1900-01-01'::date)
                AND COALESCE(%(data_ate)s::date, '9999-12-31'::date)
      )
)
SELECT
    cod_empresa,
    cod_ordem_compra,
    MAX(cod_compra)                                 AS cod_compra,
    MAX(dt_lancamento)                              AS dt_lancamento,
    MAX(dt_recebimento)                             AS dt_recebimento,
    MIN(data_referencia)                            AS data_referencia,
    MAX(cod_status_oc)                              AS cod_status_oc,
    MAX(status_oc_nome)                             AS status_oc_nome,
    MAX(situacao_oc)                                AS situacao_oc,
    MAX(fornecedor)                                 AS fornecedor,
    MAX(comprador)                                  AS comprador,
    MAX(total_produtos)                             AS total_produtos,
    MAX(total)                                      AS total,
    COUNT(*)                                        AS qtd_linhas,
    COUNT(DISTINCT cod_produto)                     AS qtd_produtos,
    COUNT(DISTINCT n_os)                            AS qtd_os,
    SUM(qtde)                                       AS qtd_bruta,
    SUM(qtde - qtde_devolucao)                      AS qtd_liquida
FROM base
WHERE (
    %(situacao)s::text IS NULL
    OR %(situacao)s::text = 'todas'
    OR (%(situacao)s::text = 'abertas'   AND situacao_oc = 'ABERTA')
    OR (%(situacao)s::text = 'encerradas' AND situacao_oc = 'ENCERRADA')
)
GROUP BY cod_empresa, cod_ordem_compra
ORDER BY COALESCE(MAX(dt_lancamento), MAX(dt_recebimento)) DESC NULLS LAST, cod_ordem_compra DESC
LIMIT %(limite)s;
"""


SQL_HIST_OC_ITENS = """
WITH compras_ref AS (
    SELECT DISTINCT ON (c.cod_empresa, c.cod_ordem_compra)
           c.cod_empresa,
           c.cod_ordem_compra,
           c.codigo                                AS cod_compra,
           c.dt_lancamento,
           c.dt_recebimento,
           c.status                                AS cod_status_oc,
           c.fornecedor,
           c.comprador
    FROM   public.tcompras c
    WHERE  c.cod_empresa = %(cod_empresa)s
      AND  COALESCE(c.cod_ordem_compra, 0) <> 0
    ORDER  BY c.cod_empresa, c.cod_ordem_compra,
              COALESCE(c.dt_lancamento, c.dt_recebimento) DESC NULLS LAST,
              c.codigo DESC
)
SELECT
    ao.cod_empresa,
    ao.cod_ord_compra                              AS cod_ordem_compra,
    cr.cod_compra,
    cr.dt_lancamento,
    cr.dt_recebimento,
    COALESCE(
        cr.dt_lancamento::date,
        (CASE %(data_campo)s
            WHEN 'dt_aprovacao' THEN os.dt_aprovacao
            WHEN 'dt_prevista'  THEN os.dt_prevista
            ELSE os.dt_entrada
        END)::date
    )                                              AS data_referencia,
    cr.cod_status_oc,
    st.nome                                        AS status_oc_nome,
    CASE
        WHEN cr.dt_recebimento IS NOT NULL THEN 'ENCERRADA'
        WHEN COALESCE(st.nome, '') ~* '(ENCERR|CONCL|FECH|FINAL|RECEB)' THEN 'ENCERRADA'
        ELSE 'ABERTA'
    END                                            AS situacao_oc,
    os.n_os,
    ao.cod_os_completo,
    os.u_classificacao                             AS classificacao,
    ao.cod_os,
    ao.cod_os_aux,
    ao.cod_produto,
    p.codigo_interno                               AS cod_interno,
    COALESCE(p.nome, lm.produto)                   AS material_descricao,
    COALESCE(ao.qtde, 0)                           AS qtde,
    COALESCE(ao.qtde_devolucao, 0)                 AS qtde_devolucao,
    COALESCE(ao.qtde, 0) - COALESCE(ao.qtde_devolucao, 0) AS qtde_liquida,
    cr.fornecedor,
    cr.comprador
FROM   public.tcom_aux_os ao
LEFT   JOIN public.tos os
       ON os.cod_empresa = ao.cod_empresa
      AND os.codigo      = ao.cod_os
LEFT   JOIN public.tlis_mat lm
       ON lm.cod_empresa = ao.cod_empresa
      AND lm.cod_os      = ao.cod_os
      AND lm.cod_os_aux  = ao.cod_os_aux
      AND lm.cod_produto = ao.cod_produto
LEFT   JOIN public.tproduto p
       ON p.cod_empresa  = ao.cod_empresa
      AND p.codigo       = ao.cod_produto
LEFT   JOIN compras_ref cr
       ON cr.cod_empresa      = ao.cod_empresa
      AND cr.cod_ordem_compra = ao.cod_ord_compra
LEFT   JOIN public.tstat_oc st
       ON st.cod_empresa = cr.cod_empresa
      AND st.codigo      = cr.cod_status_oc
WHERE  ao.cod_empresa = %(cod_empresa)s
  AND  COALESCE(ao.cancelado, 0) = 0
  AND  COALESCE(ao.cod_ord_compra, 0) <> 0
  AND  (%(classificacao)s::text IS NULL OR os.u_classificacao = %(classificacao)s::text)
  AND  (%(n_os_list)s::text[] IS NULL OR os.n_os = ANY(%(n_os_list)s::text[]))
    AND  (
                (%(data_de)s::date IS NULL AND %(data_ate)s::date IS NULL)
            OR COALESCE(
                cr.dt_lancamento::date,
                (CASE %(data_campo)s
                    WHEN 'dt_aprovacao' THEN os.dt_aprovacao
                    WHEN 'dt_prevista'  THEN os.dt_prevista
                    ELSE os.dt_entrada
                END)::date
            ) BETWEEN COALESCE(%(data_de)s::date,  '1900-01-01'::date)
                AND COALESCE(%(data_ate)s::date, '9999-12-31'::date)
    )
  AND (
    %(situacao)s::text IS NULL
    OR %(situacao)s::text = 'todas'
    OR (%(situacao)s::text = 'abertas'   AND (CASE
        WHEN cr.dt_recebimento IS NOT NULL THEN 'ENCERRADA'
        WHEN COALESCE(st.nome, '') ~* '(ENCERR|CONCL|FECH|FINAL|RECEB)' THEN 'ENCERRADA'
        ELSE 'ABERTA'
    END) = 'ABERTA')
    OR (%(situacao)s::text = 'encerradas' AND (CASE
        WHEN cr.dt_recebimento IS NOT NULL THEN 'ENCERRADA'
        WHEN COALESCE(st.nome, '') ~* '(ENCERR|CONCL|FECH|FINAL|RECEB)' THEN 'ENCERRADA'
        ELSE 'ABERTA'
    END) = 'ENCERRADA')
  )
ORDER BY COALESCE(cr.dt_lancamento, cr.dt_recebimento) DESC NULLS LAST,
         ao.cod_ord_compra DESC,
         os.n_os,
         p.codigo_interno
LIMIT %(limite)s;
"""


# -------------------------------------------------------------------
# Visibility (compras)
# - Header: solicitação, ordem de compra e status do fluxo
# - Detalhada: itens ainda "A COMPRAR"
#
# Tabelas-base avaliadas e usadas por aderência ao objetivo:
# - tcom_aux_os: vínculo SC/OC por OS/produto (fonte principal de SC/OC)
# - tos: contexto da OS (n_os/classificação e filtro de período)
# - tcompras + tstat_oc: status operacional da OC
# - tlis_mat + tproduto: item de material e estoque para detectar "A COMPRAR"
# -------------------------------------------------------------------
# OCs em aberto com a PREVISAO DE ENTREGA da propria ORDEM DE COMPRA.
# Regra de "em aberto": tem SALDO a receber (qtde - qtde_entregue > 0) somando
# os itens de material (tord_aux), servico (tord_serv) e material estrangeiro
# (tord_aux_me). So conta o item em aberto que TEM data de entrega prevista
# (dt_prevista_entrega no item); itens em aberto sem data ficam de fora. A
# previsao da OC e a menor data entre os itens em aberto datados. OCs ja
# recebidas (saldo 0) ou sem nenhum item em aberto datado nao aparecem. O
# painel separa atrasadas (previsao < hoje) e a chegar na semana (hoje..hoje+7).
SQL_OC_ENTREGAS = """
WITH itens AS (
    SELECT cod_empresa, cod_ord_compra   AS cod_ordem_compra, dt_prevista_entrega,
           COALESCE(qtde, 0) - COALESCE(qtde_entregue, 0) AS saldo
    FROM   public.tord_aux
    UNION ALL
    SELECT cod_empresa, cod_ordem_compra, dt_prevista_entrega,
           COALESCE(qtde, 0) - COALESCE(qtde_entregue, 0)
    FROM   public.tord_serv
    UNION ALL
    SELECT cod_empresa, cod_ord_compra, dt_prevista_entrega,
           COALESCE(qtde, 0) - COALESCE(qtde_entregue, 0)
    FROM   public.tord_aux_me
),
aberto AS (
    SELECT cod_empresa, cod_ordem_compra,
           MIN(dt_prevista_entrega) AS previsao
    FROM   itens
    WHERE  cod_empresa = %(cod_empresa)s
      AND  saldo > 0.0001
      AND  dt_prevista_entrega IS NOT NULL
    GROUP  BY cod_empresa, cod_ordem_compra
)
SELECT
    o.codigo                                        AS cod_ordem_compra,
    COALESCE(NULLIF(TRIM(MAX(o.fornecedor)), ''),
             NULLIF(TRIM(MAX(o.fornecedor_razao)), ''),
             '(Sem fornecedor)')                    AS fornecedor,
    MAX(o.status)                                   AS status_oc_nome,
    a.previsao                                      AS previsao_entrega
FROM   aberto a
JOIN   public.tord_com o
       ON o.cod_empresa = a.cod_empresa
      AND o.codigo      = a.cod_ordem_compra
WHERE  COALESCE(o.cancelado, 0) = 0
GROUP  BY o.codigo, a.previsao
ORDER  BY a.previsao ASC
LIMIT  %(limite)s;
"""


# -------------------------------------------------------------------
# OCs em aberto (com SALDO a receber) + previsao de entrega, incluindo o
# cabecalho COMPLETO da OC (to_jsonb) e o cadastro do fornecedor. Usada pela
# automacao de Solicitacoes Logisticas CIF: como o nome da coluna "frete por
# conta" no ERP nao e conhecido a priori, retornamos a linha inteira da OC como
# JSON para o Python identificar a modalidade de frete e classificar CIF.
# -------------------------------------------------------------------
SQL_OC_CIF_RECENTES = """
WITH itens AS (
    SELECT cod_empresa, cod_ord_compra   AS cod_ordem_compra, dt_prevista_entrega,
           COALESCE(qtde, 0) - COALESCE(qtde_entregue, 0) AS saldo
    FROM   public.tord_aux
    UNION ALL
    SELECT cod_empresa, cod_ordem_compra, dt_prevista_entrega,
           COALESCE(qtde, 0) - COALESCE(qtde_entregue, 0)
    FROM   public.tord_serv
    UNION ALL
    SELECT cod_empresa, cod_ord_compra, dt_prevista_entrega,
           COALESCE(qtde, 0) - COALESCE(qtde_entregue, 0)
    FROM   public.tord_aux_me
),
aberto AS (
    SELECT cod_empresa, cod_ordem_compra,
           MIN(dt_prevista_entrega) AS previsao
    FROM   itens
    WHERE  cod_empresa = %(cod_empresa)s
      AND  saldo > 0.0001
      AND  dt_prevista_entrega IS NOT NULL
    GROUP  BY cod_empresa, cod_ordem_compra
)
SELECT
    o.codigo::text                                  AS cod_ordem_compra,
    a.previsao                                      AS previsao_entrega,
    to_jsonb(o.*)                                   AS oc_json,
    (SELECT to_jsonb(f.*)
       FROM public.tfornece f
      WHERE f.cod_empresa = o.cod_empresa
        AND f.codigo = o.cod_fornecedor
      LIMIT 1)                                      AS fornecedor_json
FROM   aberto a
JOIN   public.tord_com o
       ON o.cod_empresa = a.cod_empresa
      AND o.codigo      = a.cod_ordem_compra
WHERE  COALESCE(o.cancelado, 0) = 0
  AND  a.previsao >= (CURRENT_DATE - (%(janela_dias)s::int))
ORDER  BY a.previsao ASC
LIMIT  %(limite)s;
"""


SQL_VISIBILITY_HEADER = """
WITH compras_ref AS (
    SELECT DISTINCT ON (c.cod_empresa, c.cod_ordem_compra)
           c.cod_empresa,
           c.cod_ordem_compra,
           c.codigo                                AS cod_compra,
           c.dt_lancamento,
           c.dt_recebimento,
           c.status                                AS cod_status_oc,
           c.fornecedor
    FROM   public.tcompras c
    WHERE  c.cod_empresa = %(cod_empresa)s
      AND  COALESCE(c.cod_ordem_compra, 0) <> 0
    ORDER  BY c.cod_empresa, c.cod_ordem_compra,
              COALESCE(c.dt_lancamento, c.dt_recebimento) DESC NULLS LAST,
              c.codigo DESC
), sc_aux AS (
    SELECT
        ao.cod_empresa,
        NULLIF(ao.cod_solicitacao, 0)               AS cod_solicitacao,
        ao.cod_produto,
        NULLIF(ao.cod_ord_compra, 0)                AS cod_ordem_compra,
        ao.cod_os
    FROM   public.tcom_aux_os ao
    WHERE  ao.cod_empresa = %(cod_empresa)s
      AND  COALESCE(ao.cancelado, 0) = 0
      AND  COALESCE(ao.cod_solicitacao, 0) <> 0
        UNION
        SELECT
                sm.cod_empresa,
                sm.cod_solicitacao,
                sm.cod_produto,
                NULL::int                                   AS cod_ordem_compra,
                NULL::int                                   AS cod_os
        FROM   public.tsol_max sm
        WHERE  sm.cod_empresa = %(cod_empresa)s
            AND  COALESCE(sm.cancelado, 0) = 0
            AND  NOT EXISTS (
                        SELECT 1
                        FROM   public.tcom_aux_os ao2
                        WHERE  ao2.cod_empresa = sm.cod_empresa
                            AND  COALESCE(ao2.cancelado, 0) = 0
                            AND  NULLIF(ao2.cod_solicitacao, 0) = sm.cod_solicitacao
                            AND  ao2.cod_produto = sm.cod_produto
            )
), sc_base AS (
    SELECT
        sa.cod_empresa,
        sa.cod_solicitacao,
        sa.cod_produto,
        sa.cod_ordem_compra,
        sa.cod_os,
        NULLIF(TRIM(sm.cod_interno), '')            AS cod_interno,
        sm.dt_solicitacao::date                     AS dt_solicitacao,
        sm.dt_necessidade::date                     AS dt_necessidade,
        UPPER(COALESCE(NULLIF(TRIM(sm.situacao), ''), 'NAO INFORMADA')) AS situacao_sc,
        CASE
            WHEN UPPER(COALESCE(NULLIF(TRIM(sm.situacao), ''), '')) IN ('PENDENTE', 'ABERTA', 'EM ABERTO', 'ABERTO') THEN 1
            ELSE 0
        END                                         AS situacao_sc_aberta
    FROM   sc_aux sa
    LEFT   JOIN public.tsol_max sm
           ON sm.cod_empresa     = sa.cod_empresa
          AND sm.cod_solicitacao = sa.cod_solicitacao
          AND sm.cod_produto     = sa.cod_produto
          AND COALESCE(sm.cancelado, 0) = 0
), base AS (
    SELECT
        sc.cod_empresa,
        sc.cod_solicitacao,
        sc.cod_ordem_compra,
        sc.cod_interno,
        sc.dt_solicitacao,
        sc.dt_necessidade,
        os.n_os,
        os.u_classificacao                         AS classificacao,
        sc.cod_produto,
        sc.situacao_sc,
        sc.situacao_sc_aberta,
        cr.cod_compra,
        cr.dt_lancamento,
        cr.dt_recebimento,
        cr.cod_status_oc,
        st.nome                                    AS status_oc_nome,
        cr.fornecedor,
        CASE
            WHEN sc.situacao_sc_aberta = 1 THEN 'SOLICITACAO ABERTA'
            WHEN sc.cod_ordem_compra IS NOT NULL THEN
                CASE
                    WHEN cr.dt_recebimento IS NOT NULL THEN 'ENCERRADA'
                    WHEN COALESCE(st.nome, '') ~* '(ENCERR|CONCL|FECH|FINAL|RECEB)' THEN 'ENCERRADA'
                    ELSE 'OC EMITIDA'
                END
            ELSE 'SOLICITACAO ENCERRADA'
        END                                         AS status_fluxo,
        COALESCE(
            sc.dt_solicitacao,
            (CASE %(data_campo)s
                WHEN 'dt_aprovacao' THEN os.dt_aprovacao
                WHEN 'dt_prevista'  THEN os.dt_prevista
                ELSE os.dt_entrada
            END)::date
        )                                           AS data_referencia
    FROM   sc_base sc
    LEFT   JOIN public.tos os
             ON os.cod_empresa = sc.cod_empresa
            AND os.codigo      = sc.cod_os
    LEFT   JOIN compras_ref cr
             ON cr.cod_empresa      = sc.cod_empresa
            AND cr.cod_ordem_compra = sc.cod_ordem_compra
    LEFT   JOIN public.tstat_oc st
           ON st.cod_empresa = cr.cod_empresa
          AND st.codigo      = cr.cod_status_oc
    WHERE  (%(classificacao)s::text IS NULL OR os.u_classificacao = %(classificacao)s::text)
      AND  (%(n_os_list)s::text[] IS NULL OR os.n_os = ANY(%(n_os_list)s::text[]))
)
SELECT
    cod_empresa,
    cod_solicitacao,
    cod_ordem_compra,
    MIN(dt_solicitacao)                             AS dt_solicitacao,
    MIN(dt_necessidade)                             AS dt_necessidade,
    CASE
        WHEN cod_solicitacao IS NOT NULL AND MAX(situacao_sc_aberta) = 1
            THEN (CURRENT_DATE - MIN(COALESCE(dt_solicitacao, data_referencia)))::int
        ELSE NULL
    END                                             AS dias_em_aberto,
    MAX(cod_compra)                                 AS cod_compra,
    MAX(dt_lancamento)                              AS dt_lancamento,
    MAX(dt_recebimento)                             AS dt_recebimento,
    MAX(cod_status_oc)                              AS cod_status_oc,
    MAX(status_oc_nome)                             AS status_oc_nome,
    MAX(situacao_sc)                                AS situacao_solicitacao,
    MAX(situacao_sc_aberta)                         AS solicitacao_aberta,
    MAX(status_fluxo)                               AS status_fluxo,
    MAX(fornecedor)                                 AS fornecedor,
    STRING_AGG(DISTINCT n_os, ', ' ORDER BY n_os)  AS n_os_lista,
    STRING_AGG(DISTINCT classificacao, ', ' ORDER BY classificacao) AS classificacao_lista,
    STRING_AGG(DISTINCT cod_interno::text, ', ' ORDER BY cod_interno::text) AS cod_interno_lista,
    COUNT(*)                                        AS qtd_linhas,
    COUNT(DISTINCT cod_produto)                     AS qtd_produtos,
    COUNT(*) FILTER (WHERE situacao_sc = 'PENDENTE') AS qtd_itens_pendentes
FROM base
WHERE (
    %(somente_sc_sem_oc)s::int = 0
    OR (cod_solicitacao IS NOT NULL AND cod_ordem_compra IS NULL)
)
  AND COALESCE(data_referencia, dt_solicitacao)
      BETWEEN COALESCE(%(data_de)s::date,  '1900-01-01'::date)
          AND COALESCE(%(data_ate)s::date, '9999-12-31'::date)
GROUP BY cod_empresa, cod_solicitacao, cod_ordem_compra
ORDER BY COALESCE(MAX(dt_lancamento), MAX(dt_recebimento)) DESC NULLS LAST,
         cod_ordem_compra DESC NULLS LAST,
         cod_solicitacao DESC NULLS LAST
LIMIT %(limite)s;
"""


SQL_VISIBILITY_DETALHADA = """
WITH """ + _ALOCACAO_ESTOQUE_CTE + """,
oc_sc AS (
    SELECT cod_empresa,
           cod_os,
           cod_os_aux,
           cod_produto,
           STRING_AGG(DISTINCT NULLIF(cod_ord_compra::text, '0'), ', '
                      ORDER BY NULLIF(cod_ord_compra::text, '0')) AS n_oc,
           STRING_AGG(DISTINCT NULLIF(cod_solicitacao::text, '0'), ', '
                      ORDER BY NULLIF(cod_solicitacao::text, '0')) AS n_sc
    FROM   public.tcom_aux_os
    WHERE  COALESCE(cancelado, 0) = 0
    GROUP  BY cod_empresa, cod_os, cod_os_aux, cod_produto
), base AS (
    SELECT
        os.cod_empresa,
        os.n_os,
        os.u_classificacao                           AS classificacao,
        lm.cod_os_completo,
        lm.cod_os_aux,
        lm.cod_produto,
        p.codigo_interno                             AS cod_interno,
        COALESCE(p.nome, lm.produto)                 AS material_descricao,
        lm.unidade,
        COALESCE(lm.qtde, 0)                         AS qtde_necessaria,
        COALESCE(lm.qtde_entregue, 0)                AS qtde_entregue,
        (COALESCE(lm.qtde, 0) - COALESCE(lm.qtde_entregue, 0)) AS qtde_pendente,
        COALESCE(pd.qtde_disponivel, 0)              AS estoque_disponivel_uso,
        oc.n_sc,
        oc.n_oc,
        CASE
            WHEN COALESCE(lm.qtde_entregue,0) >= COALESCE(lm.qtde,0)
                 THEN 'ENTREGUE'
            WHEN oc.n_oc IS NOT NULL
                 THEN 'OC EMITIDA'
            WHEN oc.n_sc IS NOT NULL
                 THEN 'SOLICITACAO'
            -- Reserva antes da cobertura: linha já reservada não disputa o saldo livre.
            WHEN COALESCE(lm.qtde_reservada,0)
                 >= COALESCE(lm.qtde,0) - COALESCE(lm.qtde_entregue,0)
                 THEN 'RESERVADO'
            WHEN al.coberto_estoque
                 THEN 'COBERTO ESTOQUE'
            ELSE 'A COMPRAR'
        END                                          AS status_material,
        (CASE %(data_campo)s
            WHEN 'dt_aprovacao' THEN os.dt_aprovacao
            WHEN 'dt_prevista'  THEN os.dt_prevista
            ELSE os.dt_entrada
        END)::date                                   AS data_referencia
    FROM       public.tlis_mat lm
    INNER JOIN public.tos os
            ON os.cod_empresa = lm.cod_empresa
           AND os.codigo      = lm.cod_os
    LEFT  JOIN public.tproduto p
            ON p.cod_empresa  = lm.cod_empresa
           AND p.codigo       = lm.cod_produto
    -- Saldo real do depósito 1; tproduto.estoque_disponivel_uso fica desatualizado.
    LEFT  JOIN public.tproduto_deposito pd
            ON pd.cod_empresa = lm.cod_empresa
           AND pd.cod_produto = lm.cod_produto
           AND pd.cod_deposito = 1
    LEFT  JOIN estoque_alocado al
            ON al.cod_empresa = lm.cod_empresa
           AND al.cod_os      = lm.cod_os
           AND al.cod_os_aux  = lm.cod_os_aux
           AND al.guid_linha  = lm.guid_linha
    LEFT  JOIN oc_sc           oc
            ON oc.cod_empresa = lm.cod_empresa
           AND oc.cod_os      = lm.cod_os
           AND oc.cod_os_aux  = lm.cod_os_aux
           AND oc.cod_produto = lm.cod_produto
    WHERE  os.cod_empresa = %(cod_empresa)s
      AND  COALESCE(os.cancelado, 0) = 0
      AND  COALESCE(os.concluido, 0) = 0
      AND  (%(classificacao)s::text IS NULL OR os.u_classificacao = %(classificacao)s::text)
      AND  (%(n_os_list)s::text[] IS NULL OR os.n_os = ANY(%(n_os_list)s::text[]))
      AND  (CASE %(data_campo)s
                WHEN 'dt_aprovacao' THEN os.dt_aprovacao
                WHEN 'dt_prevista'  THEN os.dt_prevista
                ELSE os.dt_entrada
            END)::date BETWEEN COALESCE(%(data_de)s::date,  '1900-01-01'::date)
                           AND COALESCE(%(data_ate)s::date, '9999-12-31'::date)
)
SELECT *
FROM base
WHERE status_material = 'A COMPRAR'
ORDER BY qtde_pendente DESC, n_os, cod_os_completo, cod_interno
LIMIT %(limite)s;
"""


# -------------------------------------------------------------------
# Itens de uma OC especifica, para o Comex pre-preencher a PO (codigo, NCM,
# PN, descricao, quantidade, valores). Usa to_jsonb(*) em vez de listar
# colunas explicitas porque nao temos confirmacao das colunas exatas de
# preco unitario/NCM em tord_aux/tord_aux_me/tproduto neste ambiente - o
# Python do lado de ca (comex_service._extrair_itens_erp) tenta varios
# nomes de campo prováveis dentro do JSON e deixa em branco (editavel na
# tela) o que nao encontrar. Cobre material nacional (tord_aux) e material
# estrangeiro (tord_aux_me, o mais provavel para processos de importacao).
# -------------------------------------------------------------------
SQL_COMEX_OC_ITENS = """
SELECT to_jsonb(t.*) AS item_json
FROM   public.tord_aux t
WHERE  t.cod_empresa = %(cod_empresa)s AND t.cod_ord_compra = %(cod_ordem_compra)s
ORDER  BY t.numero_item;
"""
# Colunas confirmadas em tord_aux (inspecionadas via SQL_COMEX_DIAG_TORD_AUX
# em 2026-08-07) que ja cobrem tudo que a PO precisa, sem precisar de join
# com tproduto: cod_interno (CODE), descricao (DESCRIPTION),
# codigo_na_fabrica (PN), classificacao_fiscal (NCM), qtde (Quantity),
# preco_unitario (UNIT US$), total (Line Total).
#
# tord_aux_me (material estrangeiro) tem schema diferente - nao tem
# cod_produto e provavelmente outras colunas tambem diferem - fica de fora
# por enquanto ate confirmarmos suas colunas reais (ver
# SQL_COMEX_DIAG_TORD_AUX_ME abaixo, mesma ideia da diagnostica de tord_aux).
SQL_COMEX_DIAG_TORD_AUX_ME = """
SELECT * FROM public.tord_aux_me
WHERE cod_empresa = %(cod_empresa)s AND cod_ord_compra = %(cod_ordem_compra)s
LIMIT 5;
"""


# -------------------------------------------------------------------
# DIAGNOSTICO TEMPORARIO - inspeciona colunas cruas de tord_aux/tproduto
# via bridge, caso SQL_COMEX_OC_ITENS acima nao encontre preco/NCM e seja
# preciso investigar manualmente os nomes reais das colunas.
# -------------------------------------------------------------------
SQL_COMEX_DIAG_TORD_AUX = """
SELECT * FROM public.tord_aux
WHERE cod_empresa = %(cod_empresa)s AND cod_ord_compra = %(cod_ordem_compra)s
LIMIT 5;
"""

SQL_COMEX_DIAG_TPRODUTO = """
SELECT * FROM public.tproduto
WHERE cod_empresa = %(cod_empresa)s AND codigo = %(cod_produto)s
LIMIT 1;
"""


# Busca de OC do Comex (Modulo 1). Filtra numero/fornecedor DENTRO do banco:
# a SQL_OC_CIF_RECENTES corta em N linhas pela previsao mais antiga e o
# filtro vinha depois, em Python - com mais OCs abertas que o corte, a OC
# recente sumia da busca (OC 12757, 22/10/2026). Numero exato traz a OC em
# qualquer situacao, com qtd_itens/itens_com_saldo pra tela explicar por que
# nao da pra importar. Sem exigir previsao de entrega (o CIF precisa dela; o
# Comex nao). Fornecedor via to_jsonb pra nao depender do nome das colunas.
SQL_COMEX_OC_BUSCA = """
WITH itens AS (
    SELECT cod_ord_compra AS cod_ordem_compra, dt_prevista_entrega,
           COALESCE(qtde, 0) - COALESCE(qtde_entregue, 0) AS saldo
    FROM   public.tord_aux
    WHERE  cod_empresa = %(cod_empresa)s
    UNION ALL
    SELECT cod_ordem_compra, dt_prevista_entrega,
           COALESCE(qtde, 0) - COALESCE(qtde_entregue, 0)
    FROM   public.tord_serv
    WHERE  cod_empresa = %(cod_empresa)s
    UNION ALL
    SELECT cod_ord_compra, dt_prevista_entrega,
           COALESCE(qtde, 0) - COALESCE(qtde_entregue, 0)
    FROM   public.tord_aux_me
    WHERE  cod_empresa = %(cod_empresa)s
),
resumo AS (
    SELECT cod_ordem_compra,
           COUNT(*)                                                AS qtd_itens,
           COUNT(*) FILTER (WHERE saldo > 0.0001)                  AS itens_com_saldo,
           MIN(dt_prevista_entrega) FILTER (WHERE saldo > 0.0001)  AS previsao
    FROM   itens
    GROUP  BY cod_ordem_compra
)
SELECT
    o.codigo::text                                  AS cod_ordem_compra,
    r.previsao                                      AS previsao_entrega,
    COALESCE(r.qtd_itens, 0)                        AS qtd_itens,
    COALESCE(r.itens_com_saldo, 0)                  AS itens_com_saldo,
    to_jsonb(o.*)                                   AS oc_json,
    (SELECT to_jsonb(f.*)
       FROM public.tfornece f
      WHERE f.cod_empresa = o.cod_empresa
        AND f.codigo = o.cod_fornecedor
      LIMIT 1)                                      AS fornecedor_json
FROM   public.tord_com o
LEFT   JOIN resumo r ON r.cod_ordem_compra = o.codigo
WHERE  o.cod_empresa = %(cod_empresa)s
  AND  (
         (%(cod_ordem_compra)s::int IS NOT NULL AND o.codigo = %(cod_ordem_compra)s::int)
      OR (%(cod_ordem_compra)s::int IS NULL
          AND COALESCE(o.cancelado, 0) = 0
          AND COALESCE(r.itens_com_saldo, 0) > 0
          AND (%(like)s::text IS NULL
               OR to_jsonb(o.*) ->> 'fornecedor' ILIKE %(like)s
               OR EXISTS (SELECT 1
                            FROM public.tfornece f
                           WHERE f.cod_empresa = o.cod_empresa
                             AND f.codigo = o.cod_fornecedor
                             AND (to_jsonb(f.*) ->> 'razao_social' ILIKE %(like)s
                                  OR to_jsonb(f.*) ->> 'nome' ILIKE %(like)s))))
       )
ORDER  BY r.previsao ASC NULLS LAST, o.codigo DESC
LIMIT  %(limite)s;
"""


# -------------------------------------------------------------------
# Ordens de compra do relatorio do Documento de Entrada: as OCs com data
# (tord_com.data) no periodo, mais as OCs citadas pelas notas do periodo
# (pra trazer o comprador delas mesmo quando a OC e' mais antiga).
# Comprador = Solicitante da OC, o mesmo campo que o Comex usa. Texto sai
# por to_jsonb: nao quebra se a coluna for de outro tipo. Situacao pelos
# itens (material, servico e material estrangeiro): saldo zero = recebido.
# -------------------------------------------------------------------
SQL_OC_RELATORIO_PERIODO = """
WITH ocs AS (
    SELECT o.*
    FROM   public.tord_com o
    WHERE  o.cod_empresa = %(cod_empresa)s
      AND  (o.data::date BETWEEN %(data_de)s::date AND %(data_ate)s::date
            OR o.codigo = ANY(%(codigos)s::int[]))
),
itens AS (
    SELECT a.cod_ord_compra AS cod_ordem_compra,
           COALESCE(a.qtde, 0) - COALESCE(a.qtde_entregue, 0) AS saldo
    FROM   public.tord_aux a
    JOIN   ocs ON ocs.codigo = a.cod_ord_compra
    WHERE  a.cod_empresa = %(cod_empresa)s
    UNION ALL
    SELECT s.cod_ordem_compra,
           COALESCE(s.qtde, 0) - COALESCE(s.qtde_entregue, 0)
    FROM   public.tord_serv s
    JOIN   ocs ON ocs.codigo = s.cod_ordem_compra
    WHERE  s.cod_empresa = %(cod_empresa)s
    UNION ALL
    SELECT m.cod_ord_compra,
           COALESCE(m.qtde, 0) - COALESCE(m.qtde_entregue, 0)
    FROM   public.tord_aux_me m
    JOIN   ocs ON ocs.codigo = m.cod_ord_compra
    WHERE  m.cod_empresa = %(cod_empresa)s
),
resumo AS (
    SELECT cod_ordem_compra,
           COUNT(*)                                AS qtd_itens,
           COUNT(*) FILTER (WHERE saldo > 0.0001)  AS itens_com_saldo
    FROM   itens
    GROUP  BY cod_ordem_compra
)
SELECT
    o.codigo::text                                          AS cod_ordem_compra,
    o.data                                                  AS data_oc,
    COALESCE(f.nome_fornecedor,
             NULLIF(TRIM(to_jsonb(o.*) ->> 'fornecedor'), ''),
             '')                                            AS fornecedor,
    COALESCE(f.cnpj, '')                                    AS cnpj,
    NULLIF(TRIM(to_jsonb(o.*) ->> 'solicitante'), '')       AS comprador,
    NULLIF(TRIM(to_jsonb(o.*) ->> 'status'), '')            AS status_oc,
    COALESCE(o.cancelado, 0) <> 0                           AS cancelada,
    COALESCE(o.totalgeral, 0)                               AS total,
    NULLIF(TRIM(to_jsonb(o.*) ->> 'cond_pagamento'), '')    AS cond_pagamento,
    NULLIF(TRIM(to_jsonb(o.*) ->> 'forma_pgto'), '')        AS forma_pgto,
    COALESCE(r.qtd_itens, 0)                                AS qtd_itens,
    COALESCE(r.itens_com_saldo, 0)                          AS itens_com_saldo
FROM   ocs o
LEFT   JOIN LATERAL (
    SELECT COALESCE(NULLIF(TRIM(fo.razao_social), ''), NULLIF(TRIM(fo.nome), '')) AS nome_fornecedor,
           regexp_replace(COALESCE(fo.cgc, ''), '[^0-9]', '', 'g')                   AS cnpj
    FROM   public.tfornece fo
    WHERE  fo.cod_empresa = o.cod_empresa
      AND  fo.codigo = o.cod_fornecedor
    LIMIT  1
) f ON true
LEFT   JOIN resumo r ON r.cod_ordem_compra = o.codigo
ORDER  BY o.data, o.codigo
LIMIT  %(limite)s;
"""


# -------------------------------------------------------------------
# Itens das OCs geradas no periodo, pro mesmo relatorio. Conferido no GRV
# real em 28/10/2026:
# - material (tord_aux): total = qtde_compra * preco_unitario, na unidade de
#   compra (a.unidade). Saldo em qtde - qtde_entregue, como nas outras queries.
# - a linha da OC chega na solicitacao pelo guid (tcom_aux_os.guid_ordem_compra
#   = tord_aux.guid_linha); por cod_produto mistura linhas repetidas do mesmo
#   produto. Uma linha pode juntar varias solicitacoes (compra consolidada).
# - quem pediu = tsol_max.solicitante; vazio na maioria das solicitacoes
#   digitadas, e ai vale tsol_max.usuario (quem criou).
# - servico (tord_serv) nao tem produto nem numero de item: grupo/subgrupo de
#   servico fazem papel de familia/grupo, e a solicitacao e' a tsol_aux_serv.
# - item sem tcom_aux_os foi digitado direto na OC, sem solicitacao.
# - tord_aux_me (material estrangeiro) esta vazia e fica de fora.
# -------------------------------------------------------------------
SQL_OC_ITENS_RELATORIO_PERIODO = """
WITH ocs AS (
    SELECT o.codigo
    FROM   public.tord_com o
    WHERE  o.cod_empresa = %(cod_empresa)s
      AND  o.data::date BETWEEN %(data_de)s::date AND %(data_ate)s::date
),
solicitacoes AS (
    SELECT x.cod_ord_compra,
           x.guid_ordem_compra,
           STRING_AGG(DISTINCT x.cod_solicitacao::text, ', ' ORDER BY x.cod_solicitacao::text) AS solicitacoes,
           STRING_AGG(DISTINCT COALESCE(NULLIF(TRIM(s.solicitante), ''), NULLIF(TRIM(s.usuario), '')), ', '
                      ORDER BY COALESCE(NULLIF(TRIM(s.solicitante), ''), NULLIF(TRIM(s.usuario), '')))  AS solicitante,
           MIN(s.dt_solicitacao)                                                     AS dt_solicitacao,
           STRING_AGG(DISTINCT NULLIF(TRIM(os.n_os), ''), ', ' ORDER BY NULLIF(TRIM(os.n_os), '')) AS os
    FROM   public.tcom_aux_os x
    JOIN   ocs ON ocs.codigo = x.cod_ord_compra
    LEFT   JOIN public.tsol_max s
           ON s.cod_empresa     = x.cod_empresa
          AND s.cod_solicitacao = x.cod_solicitacao
          AND s.guid_linha      = x.guid_solicitacao
    LEFT   JOIN public.tos os
           ON os.cod_empresa = x.cod_empresa
          AND os.codigo      = x.cod_os
    WHERE  x.cod_empresa = %(cod_empresa)s
      AND  COALESCE(x.cancelado, 0) = 0
      AND  COALESCE(x.cod_solicitacao, 0) <> 0
    GROUP  BY x.cod_ord_compra, x.guid_ordem_compra
)
SELECT a.cod_ord_compra::text                                      AS cod_ordem_compra,
       'Material'::text                                            AS tipo,
       a.numero_item::int                                          AS item,
       NULLIF(TRIM(a.cod_interno), '')::text                       AS codigo,
       NULLIF(TRIM(a.descricao), '')::text                         AS descricao,
       COALESCE(NULLIF(TRIM(f.nome), ''), NULLIF(TRIM(p.familia), ''))::text AS familia,
       NULLIF(TRIM(p.grupo), '')::text                             AS grupo,
       NULLIF(TRIM(a.unidade), '')::text                           AS unidade,
       COALESCE(a.qtde_compra, a.qtde, 0)::double precision        AS qtde,
       COALESCE(a.preco_unitario, 0)::double precision             AS valor_unitario,
       COALESCE(a.total, 0)::double precision                      AS total,
       COALESCE(a.vl_ipi, 0)::double precision                     AS ipi,
       sc.solicitacoes::text                                       AS solicitacao,
       sc.solicitante::text                                        AS solicitante,
       sc.dt_solicitacao::timestamp                                AS dt_solicitacao,
       sc.os::text                                                 AS os,
       false                                                       AS cancelado,
       (COALESCE(a.qtde, 0) - COALESCE(a.qtde_entregue, 0))::double precision AS saldo,
       COALESCE(a.qtde_entregue, 0)::double precision              AS entregue
FROM   public.tord_aux a
JOIN   ocs ON ocs.codigo = a.cod_ord_compra
LEFT   JOIN public.tproduto p
       ON p.cod_empresa = a.cod_empresa
      AND p.codigo      = a.cod_produto
LEFT   JOIN public.tfamilia f
       ON f.cod_empresa = p.cod_empresa
      AND f.codigo      = p.cod_familia
LEFT   JOIN solicitacoes sc
       ON sc.cod_ord_compra    = a.cod_ord_compra
      AND sc.guid_ordem_compra = a.guid_linha
WHERE  a.cod_empresa = %(cod_empresa)s
UNION ALL
SELECT s.cod_ordem_compra::text,
       'Serviço'::text,
       (ROW_NUMBER() OVER (PARTITION BY s.cod_ordem_compra ORDER BY s.aut_))::int,
       NULL::text,
       NULLIF(TRIM(s.titulo_servico), '')::text,
       NULLIF(TRIM(s.grupo_serv_ter), '')::text,
       NULLIF(TRIM(s.sub_grupo_serv_ter), '')::text,
       NULLIF(TRIM(s.unidade), '')::text,
       COALESCE(s.qtde, 0)::double precision,
       COALESCE(s.vl_unitario, 0)::double precision,
       COALESCE(s.vl_total, 0)::double precision,
       COALESCE(s.vl_ipi, 0)::double precision,
       NULLIF(s.cod_solicitacao, 0)::text,
       NULLIF(TRIM(t.usuario), '')::text,
       NULL::timestamp,
       NULLIF(TRIM(s.cod_os_completo), '')::text,
       COALESCE(s.cancelado, 0) <> 0,
       (COALESCE(s.qtde, 0) - COALESCE(s.qtde_entregue, 0))::double precision,
       COALESCE(s.qtde_entregue, 0)::double precision
FROM   public.tord_serv s
JOIN   ocs ON ocs.codigo = s.cod_ordem_compra
LEFT   JOIN public.tsol_aux_serv t
       ON t.cod_empresa     = s.cod_empresa
      AND t.cod_solicitacao = s.cod_solicitacao
      AND t.codigo          = s.cod_sol_serv_codigo
WHERE  s.cod_empresa = %(cod_empresa)s
ORDER  BY 1, 2, 3
LIMIT  %(limite)s;
"""

# -------------------------------------------------------------------
# Spend de Compras: itens de NF de entrada lancados no periodo.
# Uma linha por item de tcom_aux (ligado ao cabecalho tcompras por
# realciona_auto). valor = total + IPI - desconto, a mesma conta da
# planilha do Custos. So' entrada que lanca financeiro: fica de fora a
# digitacao ainda nao concluida e o material de cliente. CFOP e
# intercompany sao filtrados no Sync.
# -------------------------------------------------------------------
SQL_SPEND_ENTRADAS = """
SELECT c.dt_lancamento::date AS data_lancamento,
       c.dt_nf::date AS data_nf,
       NULLIF(TRIM(c.n_nf), '') AS nota_fiscal,
       c.cod_fornecedor,
       COALESCE(NULLIF(TRIM(f.razao_social), ''), NULLIF(TRIM(f.nome), ''), NULLIF(TRIM(c.fornecedor), '')) AS fornecedor,
       COALESCE(NULLIF(TRIM(a.cfop), ''), NULLIF(TRIM(c.cfop), '')) AS cfop,
       NULLIF(TRIM(a.cod_interno), '') AS codigo_item,
       NULLIF(TRIM(a.produto), '') AS descricao,
       (COALESCE(a.total, 0) + COALESCE(a.vl_ipi, 0) - COALESCE(a.vdesc_i17, 0))::numeric(18,2) AS valor,
       NULLIF(TRIM(a.numero_plano_contas), '') AS conta,
       NULLIF(TRIM(a.plano_contas), '') AS nome_conta,
       NULLIF(TRIM(fam.nome), '') AS familia,
       NULLIF(TRIM(g.nome), '') AS grupo,
       ARRAY_TO_STRING(oc.ocs, ', ') AS ordem_compra,
       oc.origem AS oc_origem,
       sc.solicitacao,
       sc.requisitante,
       NULLIF(TRIM(c.comprador::text), '') AS comprador,
       regexp_replace(COALESCE(f.cgc, ''), '[^0-9]', '', 'g') AS cnpj_fornecedor
FROM public.tcompras c
JOIN public.ttp_move tm
  ON tm.cod_empresa = c.cod_empresa AND tm.codigo = c.cod_tp_mov
JOIN public.tcom_aux a
  ON a.cod_empresa = c.cod_empresa AND a.realciona_auto = c.codigo
LEFT JOIN public.tfornece f
  ON f.cod_empresa = c.cod_empresa AND f.codigo = c.cod_fornecedor
LEFT JOIN public.tproduto p
  ON p.cod_empresa = a.cod_empresa AND p.codigo = a.cod_produto
LEFT JOIN public.tfamilia fam
  ON fam.cod_empresa = p.cod_empresa AND fam.codigo = p.cod_familia
LEFT JOIN public.tfamgrp g
  ON g.cod_empresa = p.cod_empresa AND g.cod_familia = p.cod_familia AND g.codigo = p.cod_grupo
-- OC do item, da fonte mais confiavel que tiver (validado no ERP em
-- 17/11/2026; tcompras.cod_ordem_compra quase nunca vem preenchido):
--   1) OC do XML da NF (xPed do item) que existe no ERP
--   2) OC vinculada no recebimento (tcom_ordem_compra) que tem o produto
--   3) OC vinculada no recebimento (NF inteira)
--   4) OC do cabecalho da NF
-- Empate na melhor fonte (item em mais de uma OC) vira lista, sem duplicar
-- a linha da NF.
LEFT JOIN LATERAL (
    SELECT ARRAY_AGG(DISTINCT r.ordem_compra ORDER BY r.ordem_compra) AS ocs, MIN(r.origem) AS origem
    FROM (
        SELECT t.*, RANK() OVER (ORDER BY t.prio) AS rk
        FROM (
            SELECT o.codigo AS ordem_compra, 'xml' AS origem, 1 AS prio
            FROM public.tord_com o
            WHERE o.cod_empresa = c.cod_empresa
              AND o.codigo = CASE WHEN regexp_replace(COALESCE(a.xped_i60, ''), '[^0-9]', '', 'g') ~ '^[0-9]{1,9}$'
                                  THEN regexp_replace(a.xped_i60, '[^0-9]', '', 'g')::int END
            UNION ALL
            SELECT co.cod_ordem_compra, 'recebimento',
                   CASE WHEN EXISTS (SELECT 1 FROM public.tord_aux oa
                                     WHERE oa.cod_empresa = co.cod_empresa
                                       AND oa.cod_ord_compra = co.cod_ordem_compra
                                       AND oa.cod_produto = a.cod_produto) THEN 2 ELSE 3 END
            FROM public.tcom_ordem_compra co
            WHERE co.cod_empresa = c.cod_empresa AND co.cod_compra = c.codigo
              AND COALESCE(co.cod_ordem_compra, 0) <> 0
            UNION ALL
            SELECT c.cod_ordem_compra, 'cabecalho', 4
            WHERE COALESCE(c.cod_ordem_compra, 0) <> 0
        ) t
    ) r
    WHERE r.rk = 1
) oc ON true
-- Solicitacao e requisitante da linha da OC que corresponde ao item:
--   1) mesmo n. de item do pedido do XML (nItemPed)  2) mesmo produto
--   3) a OC toda. Requisitante = solicitante da SC; vazio = quem criou.
--   Servico: tord_serv / tsol_aux_serv.
LEFT JOIN LATERAL (
    SELECT STRING_AGG(DISTINCT l.solicitacao::text, ', ') AS solicitacao,
           STRING_AGG(DISTINCT l.requisitante, ', ')      AS requisitante
    FROM (
        SELECT q.*, RANK() OVER (ORDER BY q.prio) AS rk
        FROM (
            SELECT x.cod_solicitacao AS solicitacao,
                   COALESCE(NULLIF(TRIM(s.solicitante), ''), NULLIF(TRIM(s.usuario), '')) AS requisitante,
                   CASE WHEN oc.origem = 'xml'
                             AND oa.numero_item = CASE WHEN regexp_replace(COALESCE(a.nitemped_i61, ''), '[^0-9]', '', 'g') ~ '^[0-9]{1,6}$'
                                                       THEN regexp_replace(a.nitemped_i61, '[^0-9]', '', 'g')::int END THEN 1
                        WHEN oa.cod_produto = a.cod_produto THEN 2
                        ELSE 3 END AS prio
            FROM public.tord_aux oa
            LEFT JOIN public.tcom_aux_os x
                   ON x.cod_empresa       = oa.cod_empresa
                  AND x.cod_ord_compra    = oa.cod_ord_compra
                  AND x.guid_ordem_compra = oa.guid_linha
                  AND COALESCE(x.cancelado, 0) = 0
                  AND COALESCE(x.cod_solicitacao, 0) <> 0
            LEFT JOIN public.tsol_max s
                   ON s.cod_empresa     = x.cod_empresa
                  AND s.cod_solicitacao = x.cod_solicitacao
                  AND s.guid_linha      = x.guid_solicitacao
            WHERE oa.cod_empresa = c.cod_empresa AND oa.cod_ord_compra = ANY(oc.ocs)
            UNION ALL
            SELECT NULLIF(sv.cod_solicitacao, 0), NULLIF(TRIM(t.usuario), ''), 3
            FROM public.tord_serv sv
            LEFT JOIN public.tsol_aux_serv t
                   ON t.cod_empresa     = sv.cod_empresa
                  AND t.cod_solicitacao = sv.cod_solicitacao
                  AND t.codigo          = sv.cod_sol_serv_codigo
            WHERE sv.cod_empresa = c.cod_empresa AND sv.cod_ordem_compra = ANY(oc.ocs)
              AND COALESCE(sv.cancelado, 0) = 0
        ) q
    ) l
    WHERE l.rk = 1
) sc ON true
WHERE c.cod_empresa = %(cod_empresa)s
  AND c.dt_lancamento >= %(data_de)s::date
  AND c.dt_lancamento <  %(data_ate)s::date
  AND COALESCE(tm.lancar_fincanceiro, 0) = 1
ORDER BY c.codigo, a.numero_item;
"""

# -------------------------------------------------------------------
# Spend: requisitante das OCs que as NFs atenderam. Mesmo caminho do
# relatorio de OC (SQL_OC_ITENS_RELATORIO_PERIODO): linha da OC ->
# tcom_aux_os -> tsol_max (solicitante; vazio = quem criou a SC). Servico
# vem de tord_serv/tsol_aux_serv. Uma linha por OC + codigo do item
# (servico sai com codigo NULL); o Sync casa com o item da NF pelo codigo
# e, sem casamento, usa todos os requisitantes da OC.
# -------------------------------------------------------------------
SQL_SPEND_REQUISITANTES = """
WITH linhas AS (
    SELECT a.cod_ord_compra                                   AS oc,
           UPPER(NULLIF(TRIM(a.cod_interno), ''))             AS codigo_item,
           x.cod_solicitacao                                  AS solicitacao,
           COALESCE(NULLIF(TRIM(s.solicitante), ''), NULLIF(TRIM(s.usuario), '')) AS requisitante
    FROM   public.tord_aux a
    JOIN   public.tcom_aux_os x
           ON x.cod_empresa       = a.cod_empresa
          AND x.cod_ord_compra    = a.cod_ord_compra
          AND x.guid_ordem_compra = a.guid_linha
    LEFT   JOIN public.tsol_max s
           ON s.cod_empresa     = x.cod_empresa
          AND s.cod_solicitacao = x.cod_solicitacao
          AND s.guid_linha      = x.guid_solicitacao
    WHERE  a.cod_empresa = %(cod_empresa)s
      AND  a.cod_ord_compra = ANY(%(ocs)s::int[])
      AND  COALESCE(x.cancelado, 0) = 0
      AND  COALESCE(x.cod_solicitacao, 0) <> 0
    UNION ALL
    SELECT s.cod_ordem_compra, NULL, NULLIF(s.cod_solicitacao, 0), NULLIF(TRIM(t.usuario), '')
    FROM   public.tord_serv s
    LEFT   JOIN public.tsol_aux_serv t
           ON t.cod_empresa     = s.cod_empresa
          AND t.cod_solicitacao = s.cod_solicitacao
          AND t.codigo          = s.cod_sol_serv_codigo
    WHERE  s.cod_empresa = %(cod_empresa)s
      AND  s.cod_ordem_compra = ANY(%(ocs)s::int[])
      AND  COALESCE(s.cancelado, 0) = 0
)
SELECT oc::text AS ordem_compra,
       codigo_item,
       STRING_AGG(DISTINCT solicitacao::text, ', ' ORDER BY solicitacao::text) AS solicitacao,
       STRING_AGG(DISTINCT requisitante, ', ' ORDER BY requisitante)           AS requisitante
FROM   linhas
GROUP  BY oc, codigo_item;
"""

# -------------------------------------------------------------------
# Solicitacoes de compra abertas (analise de Compras, 18/11/2026):
# o mesmo que a tela de solicitacoes do GRV mostra - pendentes e aprovadas
# que ainda nao foram para cotacao (07/12/2026: o painel contava tambem as
# aprovadas ja' em cotacao sem OC e dava 24 contra 19 do GRV). Item
# fabricado (metodo_repo_producao=1) e' solicitacao de producao, fica de fora.
# qtde e' na unidade de estoque (qtde_compra e' na de compra).
# Ultima compra = ultima NF de entrada do item que lanca financeiro; CFOP
# 3.xxx e' importacao. Preco por unidade de estoque, com IPI e sem desconto
# (a mesma conta do custo das baixas).
# -------------------------------------------------------------------
SQL_COMPRAS_SOLICITACOES_ABERTAS = """
SELECT m.cod_solicitacao,
       m.guid_linha,
       m.situacao,
       m.dt_solicitacao,
       m.dt_necessidade,
       COALESCE(NULLIF(TRIM(m.solicitante), ''), NULLIF(TRIM(s.solicitante), ''), m.usuario) AS solicitante,
       m.cod_interno AS codigo,
       COALESCE(p.nome, m.produto) AS descricao,
       COALESCE(NULLIF(TRIM(m.unidade_est), ''), m.unidade) AS unidade,
       m.qtde,
       COALESCE(m.qtde_entregue, 0) AS qtde_entregue,
       COALESCE(m.gerado_cotacao, 0) AS em_cotacao,
       m.obs,
       m.obs_sistema,
       NULLIF(s.cod_os, 0) AS cod_os,
       NULLIF(TRIM(os.n_os), '') AS n_os,
       p.familia,
       p.grupo,
       p.preco_custo,
       uc.dt_lancamento AS uc_data,
       uc.nf AS uc_nf,
       uc.fornecedor AS uc_fornecedor,
       uc.preco AS uc_preco,
       uc.cfop AS uc_cfop
FROM   public.tsol_max m
JOIN   public.tsol_mat s
       ON s.cod_empresa = m.cod_empresa
      AND s.codigo      = m.cod_solicitacao
LEFT   JOIN public.tproduto p
       ON p.cod_empresa = m.cod_empresa
      AND p.codigo      = m.cod_produto
LEFT   JOIN public.tos os
       ON os.cod_empresa = s.cod_empresa
      AND os.codigo      = s.cod_os
LEFT   JOIN LATERAL (
    SELECT c.dt_lancamento::date AS dt_lancamento,
           NULLIF(TRIM(c.n_nf), '') AS nf,
           COALESCE(NULLIF(TRIM(f.razao_social), ''), NULLIF(TRIM(f.nome), ''), NULLIF(TRIM(c.fornecedor), '')) AS fornecedor,
           ((COALESCE(a.total, 0) + COALESCE(a.vl_ipi, 0) - COALESCE(a.vdesc_i17, 0))
            / NULLIF(a.qtde_estoque, 0))::double precision AS preco,
           regexp_replace(COALESCE(NULLIF(TRIM(a.cfop), ''), NULLIF(TRIM(c.cfop), ''), ''), '[^0-9]', '', 'g') AS cfop
    FROM   public.tcom_aux a
    JOIN   public.tcompras c
           ON c.cod_empresa = a.cod_empresa AND c.codigo = a.realciona_auto
    JOIN   public.ttp_move tm
           ON tm.cod_empresa = c.cod_empresa AND tm.codigo = c.cod_tp_mov
    LEFT   JOIN public.tfornece f
           ON f.cod_empresa = c.cod_empresa AND f.codigo = c.cod_fornecedor
    WHERE  a.cod_empresa = m.cod_empresa
      AND  a.cod_produto = m.cod_produto
      AND  COALESCE(tm.lancar_fincanceiro, 0) = 1
      AND  COALESCE(a.qtde_estoque, 0) > 0
    ORDER  BY c.dt_lancamento DESC, c.codigo DESC
    LIMIT  1
) uc ON true
WHERE  m.cod_empresa = %(cod_empresa)s
  AND  COALESCE(m.cancelado, 0) = 0
  AND  COALESCE(s.cancelado, 0) = 0
  AND  COALESCE(m.metodo_repo_producao, 0) = 0
  AND  COALESCE(m.qtde_entregue, 0) < m.qtde
  AND  (m.situacao = 'PENDENTE'
        OR (m.situacao = 'APROVADO' AND COALESCE(m.gerado_cotacao, 0) = 0))
ORDER  BY m.dt_solicitacao DESC, m.cod_solicitacao DESC
LIMIT  3000;
"""

# -------------------------------------------------------------------
# Estoque > Produtos em processo (21/11/2026): material mandado para
# terceiro industrializar. O saldo da tela de Estoque (/api/erp/estoque) e'
# so' do deposito 1; aqui vem o saldo de TODOS os depositos, por deposito.
# A familia e' casada pelo nome sem o prefixo "N - 02 - " (o numero nao foi
# conferido no GRV).
# -------------------------------------------------------------------
SQL_ESTOQUE_SALDO_DEPOSITOS_FAMILIA = """
SELECT p.codigo                                                     AS cod_produto,
       TRIM(p.codigo_interno)                                       AS codigo_interno,
       COALESCE(p.nome, '')                                         AS item,
       COALESCE(NULLIF(p.unidade, ''), NULLIF(p.unidade_compra, ''), 'UN') AS unidade,
       COALESCE(f.nome, '')                                         AS familia,
       COALESCE(p.cod_grupo::text, '')                              AS grupo,
       p.preco_custo::double precision                              AS custo_medio,
       COALESCE((
           SELECT jsonb_object_agg(s.cod_deposito::text, s.qtde)
           FROM (
               SELECT d.cod_deposito, SUM(COALESCE(d.qtde_total, 0))::double precision AS qtde
               FROM   public.tproduto_deposito d
               WHERE  d.cod_empresa = p.cod_empresa AND d.cod_produto = p.codigo
               GROUP  BY d.cod_deposito
               HAVING ABS(SUM(COALESCE(d.qtde_total, 0))) > 0.000001
           ) s
       ), '{}'::jsonb)                                              AS saldos
FROM   public.tproduto p
JOIN   public.tfamilia f
       ON f.cod_empresa = p.cod_empresa AND f.codigo = p.cod_familia
WHERE  p.cod_empresa = %(cod_empresa)s
  AND  COALESCE(NULLIF(TRIM(p.codigo_interno), ''), '') <> ''
  AND  COALESCE(p.inativo, 0) = 0
  AND  UPPER(TRIM(regexp_replace(f.nome, '^[[:space:]]*[A-Za-z][[:space:]]*-[[:space:]]*[0-9]+[[:space:]]*-[[:space:]]*', ''))) = %(familia)s
ORDER  BY p.codigo_interno;
"""

SQL_ESTOQUE_DEPOSITOS = """
SELECT to_jsonb(d) AS deposito FROM public.tdeposito d;
"""

# Inventario: saldo de UM codigo nos depositos fora do 1, para a contagem
# marcada como transferencia de deposito saber de onde o material vem.
SQL_ESTOQUE_SALDO_DEPOSITOS_CODIGO = """
SELECT d.cod_deposito                                     AS codigo,
       COALESCE(MAX(t.nome), '')                          AS nome,
       SUM(COALESCE(d.qtde_total, 0))::double precision   AS qtde
FROM   public.tproduto p
JOIN   public.tproduto_deposito d
       ON d.cod_empresa = p.cod_empresa AND d.cod_produto = p.codigo
LEFT JOIN public.tdeposito t
       ON t.cod_empresa = d.cod_empresa AND t.codigo = d.cod_deposito
WHERE  p.cod_empresa = %(cod_empresa)s
  AND  UPPER(TRIM(p.codigo_interno)) = %(codigo)s
  AND  d.cod_deposito <> 1
GROUP  BY d.cod_deposito
HAVING SUM(COALESCE(d.qtde_total, 0)) > 0.000001
ORDER  BY d.cod_deposito;
"""

# Entradas em cada deposito (fora o 1) desde `desde`: a variacao do saldo
# que o GRV grava na linha do kardex (qtde_total depois dela) - o mesmo
# criterio do Cardex, que ignora linha que so' anota reserva. O Sync casa
# as entradas com o saldo de hoje (FIFO) para saber ha quanto tempo o
# material esta' no terceiro. Linha sem anterior em 400 dias conta como
# vinda do zero.
SQL_ESTOQUE_ENTRADAS_DEPOSITOS = """
SELECT x.cod_produto, x.cod_deposito, x.data::date AS data, x.variacao
FROM (
    SELECT k.cod_produto,
           k.cod_deposito,
           k.dt_hora_movimentacao AS data,
           (COALESCE(k.qtde_total, 0) - COALESCE(LAG(k.qtde_total) OVER (
               PARTITION BY k.cod_produto, k.cod_deposito ORDER BY k.dt_hora_movimentacao, k.id
           ), 0))::double precision AS variacao
    FROM   public.tproduto_cardex k
    WHERE  k.cod_empresa = %(cod_empresa)s
      AND  k.cod_produto = ANY(%(produtos)s)
      AND  k.cod_deposito <> 1
      AND  k.dt_hora_movimentacao >= (%(desde)s::date - 400)
) x
WHERE  x.data >= %(desde)s::date
  AND  x.variacao > 0.000001
ORDER  BY x.cod_produto, x.cod_deposito, x.data DESC;
"""

# -------------------------------------------------------------------
# CMV do painel de Estoque (21/11/2026): CMV = EI + C + DV - DC - EF.
# Entradas do mes (competencia = lancamento, igual ao Spend) de CFOP de
# entrada; o Sync separa compra (C) e devolucao de venda (DV) pelo sufixo.
# Os campos de valor da tcom_aux vao crus: o Sync tira os impostos
# recuperaveis com a mesma conta do Cardex (custo_da_nf), para C ficar na
# base do custo medio do estoque. DV volta ao estoque pelo custo: o do
# kardex da propria entrada (vl_custo), ou o custo medio atual.
# -------------------------------------------------------------------
SQL_ESTOQUE_CMV_ENTRADAS = """
SELECT TO_CHAR(c.dt_lancamento, 'YYYY-MM')                                       AS competencia,
       regexp_replace(COALESCE(NULLIF(TRIM(a.cfop), ''), NULLIF(TRIM(c.cfop), ''), ''), '[^0-9]', '', 'g') AS cfop,
       COALESCE(tm.lancar_fincanceiro, 0)                                        AS lancar_financeiro,
       NULLIF(TRIM(a.cod_interno), '')                                           AS codigo_item,
       COALESCE(fam.nome, '')                                                    AS familia,
       COALESCE(p.cod_grupo::text, '')                                           AS grupo,
       p.preco_custo::double precision                                           AS preco_custo,
       CASE WHEN SUBSTRING(regexp_replace(COALESCE(NULLIF(TRIM(a.cfop), ''), NULLIF(TRIM(c.cfop), ''), ''), '[^0-9]', '', 'g') FROM 2 FOR 3)
                 IN ('201', '202', '203', '204', '410', '411', '503', '504')
            THEN (SELECT MAX(COALESCE(NULLIF(k.vl_custo, 0), k.vl_custo_fiscal))::double precision
                  FROM   public.tproduto_cardex k
                  WHERE  k.cod_empresa = c.cod_empresa
                    AND  k.cod_produto = a.cod_produto
                    AND  UPPER(COALESCE(k.tabela_link, '')) = 'TCOMPRAS'
                    AND  k.chave_primaria_link::text = c.cod_empresa::text || ';' || c.codigo::text)
       END                                                                       AS custo_kardex,
       (SELECT jsonb_object_agg(e.k, e.v)
        FROM   jsonb_each(to_jsonb(a)) AS e(k, v)
        WHERE  e.k ~* '^(total|qtde|qtde_estoque|cfop|cst_n12)$|icms|pis|cofins|ipi|frete|vseg|seguro|vdesc|desconto|outras|despesa') AS campos
FROM   public.tcompras c
JOIN   public.ttp_move tm
       ON tm.cod_empresa = c.cod_empresa AND tm.codigo = c.cod_tp_mov
JOIN   public.tcom_aux a
       ON a.cod_empresa = c.cod_empresa AND a.realciona_auto = c.codigo
LEFT   JOIN public.tproduto p
       ON p.cod_empresa = a.cod_empresa AND p.codigo = a.cod_produto
LEFT   JOIN public.tfamilia fam
       ON fam.cod_empresa = p.cod_empresa AND fam.codigo = p.cod_familia
WHERE  c.cod_empresa = %(cod_empresa)s
  AND  c.dt_lancamento >= %(data_de)s::date
  AND  c.dt_lancamento <  %(data_ate)s::date
  AND  SUBSTRING(regexp_replace(COALESCE(NULLIF(TRIM(a.cfop), ''), NULLIF(TRIM(c.cfop), ''), ''), '[^0-9]', '', 'g') FROM 1 FOR 1) IN ('1', '2', '3');
"""

# Devolucao de compra (DC): NF de saida emitida (tnota_fiscal), CFOP
# x201/x202/x410/x411. Os campos de valor do item vao crus (nomes da
# tnota_fiscal_item nao conferidos): o Sync tira os impostos com a conta do
# Cardex e, sem valor reconhecido, usa quantidade x custo medio.
SQL_ESTOQUE_CMV_DEV_COMPRAS = """
SELECT TO_CHAR(nf.dt_emissao, 'YYYY-MM')                AS competencia,
       regexp_replace(COALESCE(i.cfop::text, ''), '[^0-9]', '', 'g') AS cfop,
       NULLIF(TRIM(i.codigo), '')                      AS codigo_item,
       COALESCE(fam.nome, '')                          AS familia,
       COALESCE(p.cod_grupo::text, '')                 AS grupo,
       COALESCE(i.qtde, 0)::double precision           AS qtde,
       p.preco_custo::double precision                 AS preco_custo,
       (SELECT jsonb_object_agg(e.k, e.v)
        FROM   jsonb_each(to_jsonb(i)) AS e(k, v)
        WHERE  e.k ~* '^(total|qtde|cfop|cst_n12)$|valor|vl_|vlr|vprod|icms|pis|cofins|ipi|frete|vseg|seguro|vdesc|desconto|outras|despesa') AS campos
FROM   public.tnota_fiscal nf
JOIN   public.tnota_fiscal_item i
       ON  i.cod_empresa = nf.cod_empresa
      AND  i.modelo = nf.modelo
      AND  i.serie = nf.serie
      AND  i.sub_serie = nf.sub_serie
      AND  i.numero_nf = nf.numero
LEFT   JOIN public.tproduto p
       ON p.cod_empresa = i.cod_empresa AND UPPER(TRIM(p.codigo_interno)) = UPPER(TRIM(i.codigo))
LEFT   JOIN public.tfamilia fam
       ON fam.cod_empresa = p.cod_empresa AND fam.codigo = p.cod_familia
WHERE  nf.cod_empresa = %(cod_empresa)s
  AND  COALESCE(nf.cancelada, 0) = 0
  AND  nf.dt_emissao >= %(data_de)s::date
  AND  nf.dt_emissao <  %(data_ate)s::date
  AND  regexp_replace(COALESCE(i.cfop::text, ''), '[^0-9]', '', 'g')
       IN ('5201', '5202', '6201', '6202', '5410', '5411', '6410', '6411', '7201', '7202');
"""


# -------------------------------------------------------------------
# Logistica > Estoque > Relatorio de baixas avulsas: saida concluida na tela
# Saida do GRV (tsaida_e.estoque_baixado = 1, como no Enderecamento) cujo
# item nao tem OS. Todos os depositos. Custo = o do kardex na saida; o do
# cadastro de hoje so' sem registro no kardex (a energia eletrica entra em
# unidades diferentes e o cadastro dava R$ 312 mil numa conta de R$ 6 mil).
# Sem nenhum dos dois, a ultima compra ate' a data: o GRV nao grava custo na
# saida de EPI e o cadastro de muitos esta' zerado (nov/2026: 30 de 86
# linhas saiam R$ 0, metade do valor real).
# -------------------------------------------------------------------
SQL_ESTOQUE_BAIXAS_AVULSAS = """
WITH kardex AS (
    SELECT c.cod_produto, c.cod_deposito,
           SUBSTRING(UPPER(COALESCE(c.obs, '')) FROM 'SA.DA C.D[.] ([0-9]+)') AS saida,
           SUM(c.qtde_movimentada * c.vl_custo) / NULLIF(SUM(c.qtde_movimentada), 0) AS custo
    FROM public.tproduto_cardex c
    WHERE c.cod_empresa = %(cod_empresa)s
      AND c.dt_hora_movimentacao >= %(desde)s::date
      AND UPPER(COALESCE(c.tabela_link, '')) = 'TSAIDA_E'
      AND c.tipo_movimento IN (1, 2)
      AND c.qtde_movimentada < 0
      AND COALESCE(c.vl_custo, 0) > 0
    GROUP BY 1, 2, 3
)
SELECT h.codigo AS saida,
       COALESCE(h.dt_efetiva, h.data)::date AS data,
       COALESCE(NULLIF(TRIM(h.funcionario_retirou), ''), '') AS retirado_por,
       TRIM(p.codigo_interno) AS codigo,
       COALESCE(p.nome, '') AS descricao,
       COALESCE(f.nome, '') AS familia,
       COALESCE(TRIM(g.nome), '') AS grupo,
       COALESCE(i.qtde, 0)::double precision AS qtde,
       COALESCE(NULLIF(TRIM(i.unidade), ''), NULLIF(TRIM(p.unidade), ''), 'UN') AS unidade,
       i.cod_deposito AS deposito,
       i.cod_deposito_destino AS deposito_destino,
       COALESCE(k.custo, NULLIF(p.preco_custo, 0),
                -- Servico (N-09) fica sem: codigo generico (LOCACAO), cada compra vale outra coisa.
                (SELECT (COALESCE(ca.total, 0) + COALESCE(ca.vl_ipi, 0) - COALESCE(ca.vdesc_i17, 0))
                        / ca.qtde_estoque
                 FROM public.tcom_aux ca
                 JOIN public.tcompras cc ON cc.cod_empresa = ca.cod_empresa AND cc.codigo = ca.realciona_auto
                 JOIN public.ttp_move tm ON tm.cod_empresa = cc.cod_empresa AND tm.codigo = cc.cod_tp_mov
                 WHERE ca.cod_empresa = i.cod_empresa AND ca.cod_produto = i.cod_produto
                   AND COALESCE(tm.lancar_fincanceiro, 0) = 1
                   AND ca.qtde_estoque > 0 AND COALESCE(ca.total, 0) > 0
                   AND cc.dt_lancamento::date <= COALESCE(h.dt_efetiva, h.data)::date
                   AND COALESCE(f.nome, '') NOT LIKE 'N - 09%%'
                 ORDER BY cc.dt_lancamento DESC, cc.codigo DESC
                 LIMIT 1))::double precision AS custo_unitario
FROM public.tsaidaax i
JOIN public.tsaida_e h ON h.cod_empresa = i.cod_empresa AND h.codigo = i.cod_rel
LEFT JOIN kardex k ON k.saida = h.codigo::text AND k.cod_produto = i.cod_produto AND k.cod_deposito = i.cod_deposito
JOIN public.tproduto p ON p.cod_empresa = i.cod_empresa AND p.codigo = i.cod_produto
LEFT JOIN public.tfamilia f ON f.cod_empresa = p.cod_empresa AND f.codigo = p.cod_familia
LEFT JOIN public.tfamgrp g
  ON g.cod_empresa = p.cod_empresa AND g.cod_familia = p.cod_familia AND g.codigo = p.cod_grupo
WHERE i.cod_empresa = %(cod_empresa)s
  AND COALESCE(h.estoque_baixado, 0) = 1
  AND COALESCE(h.dt_efetiva, h.data) >= %(desde)s::date
  AND COALESCE(h.dt_efetiva, h.data) < (%(ate)s::date + 1)
  AND COALESCE(TRIM(i.cod_os_completo), '') = ''
ORDER BY COALESCE(h.dt_efetiva, h.data), h.codigo, i.guid_linha
LIMIT 20000;
"""

# -------------------------------------------------------------------
# Logistica > Estoque > painel: consumo do mes em R$ (estoque_consumo_service).
# Saida do deposito 1 pelo kardex, no mes em que saiu do almoxarifado e pelo
# custo da data; o estorno cita a saida original e abate dela. A saida
# definitiva da OS (deposito 2) nao entra: e' o mesmo material, e o kardex a
# registra duas vezes. Ajuste de inventario nao e' consumo. Sem custo no
# kardex nem no cadastro, a ultima compra ate' a data (o EPI saia R$ 0).
# -------------------------------------------------------------------
SQL_ESTOQUE_CONSUMO_MES = """
WITH mov AS (
    SELECT c.cod_produto, c.dt_hora_movimentacao::date AS dia,
           COALESCE(c.qtde_movimentada, 0)::double precision AS qtde,
           COALESCE(NULLIF(c.vl_custo, 0), NULLIF(p.preco_custo, 0),
                    (SELECT (COALESCE(ca.total, 0) + COALESCE(ca.vl_ipi, 0) - COALESCE(ca.vdesc_i17, 0))
                            / ca.qtde_estoque
                     FROM public.tcom_aux ca
                     JOIN public.tcompras cc ON cc.cod_empresa = ca.cod_empresa AND cc.codigo = ca.realciona_auto
                     JOIN public.ttp_move tm ON tm.cod_empresa = cc.cod_empresa AND tm.codigo = cc.cod_tp_mov
                     WHERE ca.cod_empresa = c.cod_empresa AND ca.cod_produto = c.cod_produto
                       AND COALESCE(tm.lancar_fincanceiro, 0) = 1
                       AND ca.qtde_estoque > 0 AND COALESCE(ca.total, 0) > 0
                       AND cc.dt_lancamento::date <= c.dt_hora_movimentacao::date
                     ORDER BY cc.dt_lancamento DESC, cc.codigo DESC
                     LIMIT 1),
                    0)::double precision AS custo,
           UPPER(COALESCE(c.tabela_link, '')) AS origem,
           SUBSTRING(UPPER(COALESCE(c.obs, '')) FROM 'SA.DA C.D[.] ([0-9]+)') AS saida,
           COALESCE(SUBSTRING(UPPER(COALESCE(c.obs, '')) FROM 'SA.DA C.D[.] ([0-9]+)'),
                    c.chave_primaria_link::text, c.id::text) AS documento
    FROM public.tproduto_cardex c
    JOIN public.tproduto p ON p.cod_empresa = c.cod_empresa AND p.codigo = c.cod_produto
    WHERE c.cod_empresa = %(cod_empresa)s
      AND c.cod_deposito = 1
      AND c.tipo_movimento IN (1, 2)
      AND c.dt_hora_movimentacao >= %(desde)s::date
      AND (UPPER(COALESCE(c.tabela_link, '')) IN ('TSAIDA_E', 'TOS', 'TPRODUTO')
           OR (UPPER(COALESCE(c.tabela_link, '')) = 'TNOTA_FISCAL'
               AND POSITION('NF DE ENTRADA' IN UPPER(COALESCE(c.obs, ''))) = 0))
),
saida_os AS (
    SELECT DISTINCT i.cod_rel::text AS saida, i.cod_produto
    FROM public.tsaidaax i
    WHERE i.cod_empresa = %(cod_empresa)s
      AND COALESCE(TRIM(i.cod_os_completo::text), '') <> ''
),
doc AS (
    SELECT m.cod_produto, m.documento, MIN(m.dia) FILTER (WHERE m.qtde < 0) AS dia,
           -SUM(m.qtde) AS qtde, -SUM(m.qtde * m.custo) AS valor,
           CASE WHEN BOOL_OR(m.origem = 'TOS' OR so.saida IS NOT NULL) THEN 'os'
                WHEN BOOL_OR(m.origem = 'TNOTA_FISCAL') THEN 'nf'
                ELSE 'avulsa' END AS tipo
    FROM mov m
    LEFT JOIN saida_os so ON so.saida = m.saida AND so.cod_produto = m.cod_produto
    GROUP BY m.cod_produto, m.documento
    HAVING SUM(m.qtde) < 0
)
SELECT TO_CHAR(d.dia, 'YYYY-MM') AS competencia,
       TRIM(p.codigo_interno) AS codigo,
       COALESCE(f.nome, '') AS familia,
       COALESCE(p.cod_grupo::text, '') AS grupo,
       d.tipo,
       SUM(d.valor)::double precision AS valor,
       COUNT(*) FILTER (WHERE d.valor <= 0)::int AS sem_custo
FROM doc d
JOIN public.tproduto p ON p.cod_empresa = %(cod_empresa)s AND p.codigo = d.cod_produto
LEFT JOIN public.tfamilia f ON f.cod_empresa = p.cod_empresa AND f.codigo = p.cod_familia
WHERE COALESCE(TRIM(p.codigo_interno), '') <> ''
GROUP BY 1, 2, 3, 4, 5;
"""

# -------------------------------------------------------------------
# Etiquetas de recebimento e avulsa (07/12/2026). A OS da compra vem de
# tcom_aux_os (OC + produto); cod_os ali é o tos.codigo, o número que a
# fábrica usa é tos.n_os. A avulsa busca o produto e as OS abertas que o
# produzem (tos.cod_produto). Código comparado sem pontuação, como o resto.
# -------------------------------------------------------------------
SQL_ETIQUETA_OS_DA_OC = """
SELECT DISTINCT ao.cod_ord_compra::text AS oc,
       regexp_replace(upper(trim(p.codigo_interno::text)), '[^A-Z0-9]', '', 'g') AS codigo,
       os.n_os
FROM public.tcom_aux_os ao
JOIN public.tproduto p ON p.cod_empresa = ao.cod_empresa AND p.codigo = ao.cod_produto
JOIN public.tos os ON os.cod_empresa = ao.cod_empresa AND os.codigo = ao.cod_os
WHERE ao.cod_empresa = %(cod_empresa)s
  AND ao.cod_ord_compra = ANY(%(ocs)s::int[])
  AND COALESCE(ao.cancelado, 0) = 0
  AND COALESCE(ao.cod_os, 0) <> 0;
"""

SQL_ETIQUETA_PRODUTO = """
SELECT p.codigo_interno, p.nome, p.unidade
FROM public.tproduto p
WHERE p.cod_empresa = %(cod_empresa)s
  AND regexp_replace(upper(trim(p.codigo_interno::text)), '[^A-Z0-9]', '', 'g') = %(codigo)s
LIMIT 1;
"""

SQL_ETIQUETA_OS_ABERTAS_DO_PRODUTO = """
SELECT os.n_os, os.titulo
FROM public.tos os
JOIN public.tproduto p ON p.cod_empresa = os.cod_empresa AND p.codigo = os.cod_produto
WHERE os.cod_empresa = %(cod_empresa)s
  AND regexp_replace(upper(trim(p.codigo_interno::text)), '[^A-Z0-9]', '', 'g') = %(codigo)s
  AND COALESCE(os.concluido, 0) = 0 AND COALESCE(os.cancelado, 0) = 0
  AND os.n_os NOT LIKE 'E%%'
ORDER BY os.codigo DESC
LIMIT 10;
"""

# -------------------------------------------------------------------
# Intralog > Ferramentas (ferramenta_service). Todos os itens da familia
# INSUMOS DA PRODUCAO com o saldo do deposito 1; o Sync guarda uma copia
# por dia e filtra pelo nome (BROCA, FRESA...). LIKE sem o "CAO" final: o
# nome da familia pode ter ou nao o "N - xx" na frente e o acento varia.
# A ferramenta emprestada continua com saldo no GRV.
# -------------------------------------------------------------------

SQL_FERRAMENTAS_ITENS = """
SELECT UPPER(TRIM(p.codigo_interno)) AS codigo,
       COALESCE(p.nome, '') AS descricao,
       COALESCE(NULLIF(TRIM(p.unidade), ''), 'UN') AS unidade,
       COALESCE(TRIM(f.nome), '') AS familia,
       COALESCE(pd.qtde_disponivel, 0)::double precision AS saldo
FROM public.tproduto p
LEFT JOIN public.tfamilia f ON f.cod_empresa = p.cod_empresa AND f.codigo = p.cod_familia
LEFT JOIN public.tproduto_deposito pd
  ON pd.cod_empresa = p.cod_empresa AND pd.cod_produto = p.codigo AND pd.cod_deposito = 1
WHERE p.cod_empresa = %(cod_empresa)s
  AND COALESCE(TRIM(p.codigo_interno), '') <> ''
  AND UPPER(COALESCE(f.nome, '')) LIKE '%%INSUMOS DA PRODU%%'
ORDER BY p.nome
LIMIT 5000;
"""
