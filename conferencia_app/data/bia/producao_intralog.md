<!-- permissoes: PAGE_PRODUCAO, PAGE_INTRALOG_PICKING, PAGE_LOGISTICA_CONSUMO_CHAPA, PAGE_ASSISTENCIA_PRODUCAO_PECAS -->
# Produção e Intralog

> Base escrita a partir do sistema em 11/12/2026 — a equipe de Produção/Intralog revisa.

## Onde fica cada tela de Produção e Intralog
- **Produção > Acompanhamento de OS**: andamento das ordens de serviço, observações e sequência de montagem.
- **Produção > RPA agrupamento**: agrupamento de processos feito por robô.
- **Intralog > Picking Almoxarifado**: lista de material a separar por OS.
- **Logística > Consumo de Chapa (Nesting)**: programas de corte importados do relatório de nesting.

## Picking do almoxarifado
- A lista de material a separar vem ao vivo do ERP (API do picking); nada é copiado para o Sync.
- A mesma combinação OS + material aparece várias vezes na API (uma por demanda); o Sync soma e mostra o total daquele material para aquela OS.
- O Sync guarda só a **confirmação de separação** do almoxarifado, presa ao par OS + código do material.

## Consumo de chapa (Nesting) — etapas
- **Nesting**: recém-importado do relatório HTML do PCP, ainda não conferido pela Logística. Só existe a ação "Confirmar recebimento".
- **Nesting Liberado**: a Logística confirmou o recebimento da lista. Libera observação, baixa e divergência por peça, e o "Concluir".
- **Concluído**: confirmação manual depois (ex.: baixa de estoque conferida).
- **Erro**: o gestor marca uma divergência com motivo obrigatório a partir do Nesting Liberado. Isso trava o "Concluir" até ser resolvida (volta para Nesting Liberado).
- O relatório traz data do corte, peso e percentual de retalho.
