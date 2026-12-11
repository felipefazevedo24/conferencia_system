<!-- permissoes: PAGE_COMPRAS_CPS, PAGE_COMPRAS_SPEND, PAGE_COMPRAS_SOLICITACOES, PAGE_COMPRAS_HOMOLOGACAO, PAGE_COMPRAS_HOMOLOGACAO_FINANCEIRO, PAGE_COMPRAS_ST_COTACAO, PAGE_COMPRAS_ST_ANALISE, PAGE_COMPRAS_DIVERGENCIA_RECEBIMENTO -->
# Compras

> Base escrita a partir do sistema em 11/12/2026 — a equipe de Compras revisa.

## Onde fica cada tela de Compras
- **Compras > Compras CPS**: consulta de ordens de compra do ERP.
- **Compras > Spend de Compras**: análise de gasto.
- **Compras > Solicitações de compra**: as solicitações abertas no GRV analisadas pelo Sync.
- **Compras > Homologação de fornecedores**: formulário de homologação, aprovação, validade e plano de ação.
- **Compras > Serviço terceiro**: cotação de serviço (pintura, usinagem, tratamento térmico…) com desenho técnico.
- **Compras > Divergências de recebimento**: divergências apontadas na conferência do recebimento.

## Solicitações de compra (análise)
- Mostra as mesmas solicitações da tela do GRV (pendentes e aprovadas ainda sem cotação). É só leitura: a correção continua no GRV.
- Para cada uma: tempo em aberto, destino (OS ou estoque), última compra (e por ela se o item é importado) e se faz sentido pelo planejamento do Estoque.
- Regra: posição = disponível agora + pendente das OCs abertas. Só faz sentido comprar se a posição estiver abaixo do mínimo sugerido; o certo é o que leva a posição ao máximo. Várias solicitações do mesmo item dividem esse certo, da mais antiga para a mais nova.

## Homologação de fornecedores (fluxo)
- Formulário atual: F 066 rev. 04 (as homologações antigas continuam no F-COM-001-01).
- Fluxo: **Rascunho → Validação financeira → Em aprovação → Homologado** (ou Reprovado). Em aprovação, o gestor pode devolver para Rascunho. Homologado e Reprovado podem ser reabertos.
- Opcional: a partir do Rascunho, enviar o formulário ao fornecedor (**Com fornecedor**); ele responde pelo link e volta para Rascunho para o comprador revisar.
- A homologação tem **validade**: depois do vencimento, o fornecedor precisa ser homologado de novo.
- **Plano de ação**: para o fornecedor homologado com pontos a melhorar. Rascunho → Com fornecedor → Concluído (ou Cancelado). O texto do plano pode ser gerado com ajuda de IA.

## Serviço terceiro (cotação)
- A Engenharia cria a cotação: tipo de serviço, fornecedores, peças (código, descrição, quantidade, OS) com **desenho técnico obrigatório** e uma mensagem ao fornecedor.
- **Anexos gerais**: arquivo que vale para todas as peças (norma, especificação). Pode ser incluído na criação ou depois, enquanto a cotação está Aberta, com aviso por e-mail a quem ainda não respondeu.
- Só recebe cotação o fornecedor **homologado e dentro da validade** (ou liberado sem homologação por Compras, com justificativa).
- Cada fornecedor recebe um link por e-mail e informa por peça: preço net, % IPI, ICMS e ISS e o preço bruto; mais prazo, condição de pagamento, validade, frete e observações.
- O sistema confere o bruto pela fórmula da nota (ICMS/ISS por dentro, IPI por fora) e avisa se diferir mais de 1%.
- A **sugerida** é a de menor total net; escolher outra exige justificativa. Depois da escolha, o vencedor é avisado por e-mail e Compras informa o nº da OC, que liga a cotação à ordem de Serviço Terceiro da expedição.
