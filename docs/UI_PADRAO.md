# Padrão de telas do Sync (UI/UX)

Regra de ouro: **qualquer pessoa da fábrica abre a tela e, em 5 segundos,
sabe o que ela mostra e o que dá pra fazer nela.** Toda tela segue o mesmo
desenho; quem aprendeu uma, sabe usar todas.

Componentes: `static/css/erp-ui.css` (classes `eui-*`) e `static/js/eui.js`
(`window.eui`), carregados pelo `base.html`. **Use o componente; não copie
CSS pra dentro da tela.** O `<style>` da tela é só pro que é exclusivo dela.

---

## 1. Anatomia da tela

Sempre nesta ordem, de cima pra baixo:

```
┌──────────────────────────────────────────────────────────────┐
│ MÓDULO · GRUPO                                   [+ Ação]    │  1. cabeçalho
│ Título da tela                                               │
│ O que a tela mostra, em uma linha.                           │
├──────────────────────────────────────────────────────────────┤
│ ⚠ GRV fora do ar. Mostrando os dados de 28/12.               │  2. aviso (só se houver)
├──────────────────────────────────────────────────────────────┤
│ Abertas 4 │ Histórico │ Cadastro                             │  3. abas (se houver)
│ [01/12 até 29/12] [Todas|Entradas|Saídas] [Tipo ▾] [Buscar…] │  4. filtros
│ ↓ Entradas R$ 2,0 mi · ↑ Saídas R$ 2,1 mi                    │  5. totais (opcional)
│ ITEM               QTDE     STATUS       DOCUMENTO       ⋮   │  6. tabela
└──────────────────────────────────────────────────────────────┘
```

1. **Cabeçalho** (`eui-page-header`)
   - Sobretítulo (`__eyebrow`) = o caminho no menu: `Intralog · Estoque`.
   - Título = **o mesmo nome do item do menu**. A pessoa clicou em
     "Ferramentas"; a tela se chama "Ferramentas".
   - Subtítulo: uma linha, o que a tela mostra. Nada de manual de instrução.
   - **Uma** ação principal à direita (`eui-btn--primary`). Ex.: "Emprestar",
     "Nova cotação".
2. **Aviso** (`eui-banner`): só quando algo está fora do normal (integração
   fora, dado antigo). A tela continua funcionando com o que tem.
3. **Abas** (`eui-tabs`), dentro do card. Máximo 4. A primeira é o trabalho
   do dia; cadastro e configuração ficam por último.
4. **Filtros** (`eui-filterbar`): uma linha só.
5. **Totais** (`eui-totals`): uma linha de texto. Cards grandes de número
   (`eui-stats`) só em tela de painel/indicador, nunca em tela de operação.
6. **Tabela** (`erp-table`).

Tudo do 3 ao 6 vai num único `eui-card` com `padding:0`.

## 2. Ações e botões

- **Uma ação principal por tela**, no cabeçalho. Se tudo é primário, nada é.
- **Ação de linha**: o clique na linha abre o detalhe (`tr.is-clickable` +
  seta `eui-row-arrow`). Outras ações da linha vão no menu ⋮ (`eui-kebab`).
  Nunca uma fileira de botões por linha.
- Ação que apaga, cancela ou avisa alguém de fora: botão `eui-btn--danger`
  **e** confirmação (`eui.confirmar`).
- Nome do botão = **verbo** do que acontece: "Emprestar", "Salvar", "Enviar
  aos fornecedores". Nunca "OK", "Sim", "Processar".
- No diálogo: "Cancelar" à esquerda (`ghost`), a ação à direita (`primary`).
- Enquanto salva: botão desabilitado; volta ao normal no fim, deu certo ou não.

## 3. Filtros

- Ordem: **período → situação → tipo → busca → (ações extras à direita)**.
- 2 a 4 opções exclusivas: segmentado (`eui-seg`). Mais que isso: `select`.
- Busca livre por último, ocupando o resto (`eui-filterbar__grow`), com
  placeholder dizendo o que acha: "Código, descrição, documento…".
- Filtro aplica na hora. Sem botão "Filtrar"/"Consultar" — a não ser quando
  a consulta é pesada (ERP); aí o botão é "Consultar".
- Padrão do período: o que a pessoa mais olha (hoje, ou o mês corrente).

## 4. Tabelas

- **No máximo 7 colunas.** O que não cabe vai pra segunda linha da célula
  (`eui-sub`) ou pro detalhe.
- Item = código em negrito (`eui-code`) com a descrição embaixo (`eui-sub`).
  Pessoa = nome com o setor embaixo. Data = `dd/mm/aaaa` com a hora embaixo.
- Número: à direita (`eui-num`), com a unidade (`3 PC`), formato brasileiro
  (`1.234,56`). Entrada/positivo em `eui-pos`, saída/negativo em `eui-neg`.
- Valor: `R$ 1.234,56`. Vazio: `—`.
- Status: sempre `eui-badge` com a cor da seção 5.
- Ordem padrão: o que precisa de atenção primeiro (mais antigo pendente, ou
  mais recente).
- Estados, sempre com texto (`eui-state`):
  - carregando: "Carregando…"
  - vazio: diz o que não tem — "Nenhuma ferramenta emprestada."
  - vazio por filtro: "Nada encontrado."
  - erro: a mensagem do servidor, em português.
- Mais de 2.000 linhas: corta e avisa "Mostrando 2.000 de 5.310. Use os filtros."

## 5. Cores de status

As cores têm significado fixo. Mesma situação, mesma cor, em qualquer tela.

| Cor | Classe | Quando |
|---|---|---|
| Verde | `eui-badge--success` | concluído, aprovado, OK, entregue, dentro do prazo |
| Amarelo | `eui-badge--warning` | aguardando, pendente, aberto, atenção |
| Vermelho | `eui-badge--danger` | atrasado, erro, bloqueado, recusado, divergente |
| Azul | `eui-badge--info` | em andamento, em separação, em trânsito |
| Cinza | `eui-badge--neutral` | cancelado, inativo, rascunho |

Nunca cor fixa no código (`#b45309`): só as variáveis `--eui-*`. Assim a tela
funciona no tema claro e no escuro.

## 6. Diálogos

- `<dialog class="eui-dialog">` + `dialog.showModal()`. Nada de modal do
  Bootstrap ou `div` posicionada à mão.
- Partes: `eui-dialog__head` (título = a ação: "Emprestar ferramenta"),
  `__body` (campos), `__foot` (botões). Botão com `data-eui-fechar` fecha.
- Erro de validação dentro do diálogo (`eui-dialog__error`), não em toast:
  a pessoa está olhando pro diálogo.
- Formulário curto. Campo obrigatório sem asterisco espalhado: valide e diga
  o que falta ("Escolha quem está retirando.").
- Diálogo grande (`eui-dialog--lg`) só pra detalhe/comparativo.

## 7. Confirmação e avisos

- **Nunca `alert()`, `confirm()` ou `prompt()` do navegador.**
- Confirmar: `const r = await eui.confirmar({ titulo, texto, botao, perigo })`
  → `null` se a pessoa voltou. Com `campo: "Justificativa"` pede um texto
  obrigatório e devolve o que foi digitado.
- Confirme só o irreversível ou o que avisa gente de fora (e-mail a
  fornecedor). O texto diz a **consequência**: "Os links dos fornecedores
  deixam de valer."
- Depois de uma ação dar certo: `eui.toast("Empréstimo registrado.")`.
  Erro: `eui.toast(msg, "error")`.

## 8. Textos

Escreva pra quem nunca viu a tela.

- Palavra do chão de fábrica, não do sistema: "quem retirou", não
  "funcionário responsável"; "voltou", não "quantidade devolvida".
- Nada de sigla técnica na tela (API, bridge, endpoint, payload, ID). Nome de
  sistema que a fábrica usa (GRV, CPS) pode.
- Frase curta. Sem "Por favor", sem "Atenção:", sem ponto de exclamação.
- Placeholder com exemplo real: "Ex.: 28-01-00768".
- Mensagem de erro diz o que fazer: "Informe a quantidade." e não
  "Valor inválido".
- Primeira letra maiúscula, o resto minúsculo ("Nova cotação", não "Nova
  Cotação").

Termos padronizados (use sempre o mesmo):

| Use | Não use |
|---|---|
| Salvar | Gravar, Confirmar alterações |
| Cancelar (fecha sem fazer nada) | Fechar, Sair, Abortar |
| Excluir | Deletar, Remover registro |
| Buscar | Pesquisar, Procurar, Filtrar |
| Nova / Novo … | Adicionar, Incluir, Cadastrar |
| Histórico | Log, Registros antigos |

## 9. Integração com ERP / sistemas de fora

- A tela **nunca quebra** porque o GRV/CPS caiu: mostra o que tem e um
  `eui-banner` dizendo o que está faltando e de quando é o dado.
- Consulta pesada: guarde uma cópia e atualize com frequência combinada
  (ex.: Ferramentas, 1x por dia), mostrando "GRV de 29/12, 07:02".

## 10. Permissão

- Quem não pode fazer algo **não vê** o botão (esconda no Jinja). Botão
  desabilitado sem explicação confunde.
- Aba inteira de gestão some pra quem não gerencia.

## 11. Menu

- Item do menu = nome da tela. Agrupado em subgrupos (`submenu-subgroup`)
  quando o módulo passa de ~5 itens.
- Ordem dentro do grupo: o mais usado primeiro.

## 12. Checklist antes do push

- [ ] Cabeçalho com sobretítulo = caminho do menu e título = nome do menu
- [ ] Uma ação principal só
- [ ] Filtros em uma linha; tabela com até 7 colunas
- [ ] Ações de linha no ⋮ ou no clique da linha
- [ ] Status com as cores da seção 5
- [ ] Nenhum `alert`/`confirm`/`prompt`; diálogos com `eui-dialog`
- [ ] Estados de carregando, vazio e erro com texto
- [ ] Nenhuma cor fixa; conferido no tema claro **e** escuro
- [ ] Texto lido como leigo: entende sem perguntar?
- [ ] Print da tela de verdade (`test_client` ou navegador) antes de subir
