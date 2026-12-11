<!-- permissoes: PAGE_COMEX, PAGE_COMEX_FINANCEIRO_CONSULTA -->
# Comex (Importação e Exportação)

> Base escrita a partir do sistema em 11/12/2026 — a equipe de Comex revisa.

## Onde fica cada tela do Comex
- **Comex > Processos de Importação/Exportação**: o workflow de cada processo, etapa por etapa.
- **Comex > Fornecedores**: cadastro de fornecedores e forwarders.
- **Comex > Simulador de custo**: simula impostos e custo de uma importação.
- **Comex > Gestão financeira**: provisão x realizado de cada processo.

## Etapas do processo
Sequência oficial: **OC → PO → Cotação → Instrução → Coleta → Em Trânsito → Desembarque → Desembaraço → Transporte → NF/Câmbio → Concluído** (ou Cancelado).
- O processo nasce de uma OC do ERP. O número do processo (ex.: IA-2026-00024) começa pelo tipo de operação (IM ou IA).
- **PO**: a Purchase Order é montada e enviada ao fornecedor; várias OCs do mesmo fornecedor podem ir numa PO.
- **Cotação**: cotação de frete com os forwarders por link; a sugerida é a de menor custo total. O gestor pode reabrir uma cotação recebida para o forwarder revisar o preço (permissão própria).
- **Instrução**: instrução de embarque ao fornecedor/forwarder. Nessa etapa se grava a **provisão** de custo.
- **Coleta / Em Trânsito**: datas de coleta, ETD e ETA.
- **Desembarque / Desembaraço**: numerário, DUIMP e liberação.
- **Transporte**: entrega na Columbia.
- **NF/Câmbio**: nota fiscal de entrada e fechamento do câmbio.
- **Pular status** exige permissão própria.

## Provisão de custo e gestão financeira
- Feita na instrução de embarque, só para importação, com a cotação escolhida. Uma provisão por processo: gravar de novo atualiza a mesma. O e-mail para a Controladoria é um botão à parte.
- Impostos calculados na PTAX (taxa fiscal). O frete na base é a cotação inteira em R$, com o markup do forwarder aplicado só sobre os valores em US$.
- Base CIF = FOB + frete + seguro + acréscimos, rateados por FOB. O ICMS é calculado "por dentro".
- NCM sem alíquota cadastrada bloqueia a provisão.
- **Realizado**: impostos federais lidos da DUIMP/DIR; ICMS, fatura do frete e despesas são digitados. A Gestão financeira compara provisão x realizado.
