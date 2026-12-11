<!-- permissoes: PAGE_LOGISTICA_INVENTARIO, PAGE_LOGISTICA_ESTOQUE, PAGE_INVENTARIO_GERAL_CONTAGEM, PAGE_INVENTARIO_GERAL_GESTAO, PAGE_INVENTARIO_CICLICO_CONTAGEM, PAGE_INVENTARIO_CICLICO_GESTAO, PAGE_LOGISTICA_INVENTARIO_VALIDACAO, PAGE_LOGISTICA_INVENTARIO_FINANCE, PAGE_LOGISTICA_INVENTARIO_FISCAL, PAGE_LOGISTICA_INVENTARIO_ANALISE_CAUSA, PAGE_LOGISTICA_INVENTARIO_PAINEL, PAGE_LOGISTICA_CARDEX -->
# Inventário e Estoque (Logística)

> Base escrita a partir do sistema em 11/12/2026 — a equipe da Logística revisa.

## Onde fica cada tela de inventário e estoque
- **Logística > Inventário**: abas Painel, Inventariar (contagem avulsa/rotativa e inventário cíclico), Ajuste de Estoque e Análise de Causa Raiz. Cada aba aparece conforme a permissão.
- **Logística > Inventário geral**: o inventário de tudo, com o estoque parado (abas Gestão, Resultado, Distribuição ou Locais, Passagem e Contar).
- **Logística > Estoque**: visões por tipo de material (matéria-prima, revenda, produto acabado, insumos, uso e consumo, embalagem, peças de máquina, material específico, em processo), Painel e a aba Mín. e lote.
- **Logística > Relatório de baixas avulsas**: saídas do GRV sem OS, com filtro por família e grupo e Excel.
- **Logística > Cardex**: movimento do estoque valorizado pelo custo médio (Registro de Inventário Modelo 7 da Contabilidade).
- **Logística > Movimentação de estoque**: transferências entre depósitos.

## Contagem avulsa (Inventariar)
O conferente lê o local, o código e a quantidade (e o lote, se o item for controlado por lote). O Sync guarda o saldo do GRV no momento da contagem. Se a contagem não bate com o GRV, abre automaticamente um item em **Ajuste de Estoque**, na etapa Validação.

## Inventário cíclico (contagem dirigida)
- O gestor distribui por código, família, grupo, família + grupo ou endereço do GRV para um conferente. A lista fica congelada na hora.
- **1ª contagem** (conferente, cega): bateu com o GRV → Confere; não bateu → Divergente na 1ª, e o gestor libera a 2ª.
- **2ª contagem**: outro conferente, escolhido pelo gestor, também cega. Bateu → Confere; não bateu → Aguardando 3ª.
- **3ª contagem**: feita pelo gestor, que não pode ter feito a 1ª nem a 2ª. Bateu → Confere; não bateu → Divergência confirmada e abre o Ajuste de Estoque.
- O gestor pode pular a recontagem e mandar direto para o ajuste com a última contagem.
- Quem conta de novo é sempre outra pessoa.

## Ajuste de Estoque (etapas)
Fluxo do item divergente: **Validação → Relatório → Finance → Fiscal → Concluído** (ou Descartado).
- **Validação**: o gestor confirma que a divergência é real, ou descarta.
- **Relatório**: o gestor seleciona vários itens confirmados e gera o FORM-08.52 (Ajuste para Faturamento) em PDF; só então vão juntos para o Finance.
- **Finance**: o ajuste é feito no ERP, fora do Sync; aqui só se confirma que foi feito.
- **Fiscal**: a NF de ajuste é emitida fora do Sync; aqui só se confirma a emissão.
- O custo do ajuste é o custo médio do Cardex no mês, não o preço de custo do cadastro.
- **Pular etapa** exige a permissão de gerência.

## Análise de Causa Raiz
Quando o gestor marca um ajuste para análise, ele entra na fila de Análise de Causa Raiz (Pendente → Concluída). Quem tem a permissão registra a causa.

## Inventário geral — regras por item (modo padrão)
- Na abertura, o Sync lê o saldo do ERP (CPS) e congela: essa é a 1ª contagem.
- A 2ª e a 3ª contagens são cegas e feitas por pessoas diferentes. A contagem do item é a soma de todos os locais onde ele foi lido (o ERP não tem saldo por local).
- Todo item passa pela 2ª e pela 3ª. Resultado: 3ª = 2ª = sistema → Confere; 3ª = 2ª ≠ sistema → Divergência confirmada (vale o contado); uma das duas = sistema → Confere; nenhuma bate → Sem correspondência (limpar e recontar).
- No fim, o resultado vai para o CPS pela API: primeiro **Simular**, depois **Aplicar**.

## Inventário geral — por local (contagem cega)
- O modo é escolhido na abertura. A gestão distribui **locais** na aba Locais; o operador vê só a lista de locais dele, começa um local (bipando ou tocando), conta tudo o que vê e **finaliza o local**. Local vazio também se finaliza.
- O operador não vê o que era esperado no local.
- Encerrar a 1ª contagem dos locais: o que bateu com o sistema fica Confere; o resto vai para recontagem.
- A gestão vê por local o esperado (endereço do cadastro do GRV) x o encontrado, com sobras e faltas, e manda **recontar o local** por outra pessoa.
- Encerrar a recontagem: igual ao sistema → Confere; igual à contagem anterior → Divergência confirmada; diferente das duas → Sem correspondência (recontar mais locais e encerrar de novo).

## Histórico de passagem (Inventário geral > Passagem)
Busca por código do item ou por local (ou o começo dele, como a rua). Mostra quando, onde, quanto e quem contou, juntando os inventários gerais e os cíclicos. Serve para rastrear por onde um item passou e o que já esteve numa posição.

## Estoque mínimo e lote econômico (Estoque > Mín. e lote)
- Lista os itens em que o mínimo/lote sugerido pelo Sync difere do que está no GRV.
- Só vai para o GRV o que alguém com a permissão de autorizar aprovar; quem autoriza pode mudar o valor antes de enviar.
- Item marcado como automático é gravado pela rotina diária, a não ser que o sugerido venha de algo fora do comum.
- A Bia avisa quem autoriza quando há item perto do mínimo com mínimo/lote desatualizado.

## Baixas avulsas
Baixa avulsa é uma saída concluída na tela Saída do GRV cujo item não tem OS. O relatório mostra família, grupo, depósito de origem e destino e quem retirou. O valor é quantidade × custo atual do cadastro do produto (não o custo do dia da saída).

## Treinamento do conferente (trilha da Bia)
- Quem vai contar no inventário geral faz a trilha "Contar no inventário geral" com a Bia: basta pedir no chat ("Bia, me treina no inventário geral").
- A trilha abre a tela em MODO TREINO: inventário e locais fictícios, nada é gravado. A Bia destaca na tela o campo de cada passo e só avança quando o passo é feito.
- No fim há um quiz; acertando todas, o treinamento fica registrado.
- A gestão vê quem está treinado na aba Gestão (card Treinamento dos conferentes) e pode exigir o treinamento para contar. Com a exigência ligada, quem não tem o treinamento não consegue contar no inventário real. Quem já contava antes pode ser registrado como treinado pela gestão, com o motivo.
