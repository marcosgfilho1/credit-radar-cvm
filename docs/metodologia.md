# Metodologia e decisões

Regras de dados e decisões metodológicas do Credit Radar. As decisões D1 a D6 foram aprovadas em 27/11/2026 e só são reabertas com evidência nova.

## 1. Regras de dados

1. **Ausência não é zero.** Um valor que a companhia não reportou fica `NULL`. Indicador que depende dele fica `missing`, com o motivo. Zero só quando a companhia reportou zero.
2. **O dado publicado é imutável.** As linhas da CVM ficam em `raw_facts` exatamente como publicadas. Ajustes de analista ficam separados, com motivo, autor, data e reversão auditável.
3. **Nenhuma versão é apagada.** Cada entrega e cada reapresentação ficam guardadas com documento, versão e data de entrega. A versão vem do índice oficial da CVM.
4. **Unidade explícita.** Valores em R$ mil, convertidos pela escala informada pela CVM. Moeda diferente de real ou escala desconhecida ficam nulas.
5. **Período como publicado.** Cada linha guarda ordem do exercício, datas de início e fim, demonstração e escopo (consolidado ou individual). Consolidado é preferido; individual só com rótulo, sem misturar escopos numa mesma série.
6. **Identificadores como texto.** CNPJ com 14 dígitos e código CVM normalizado, mantendo os valores brutos.

## 2. Decisões metodológicas

| ID | Tema | Decisão |
|---|---|---|
| D1 | Fluxo de caixa livre | Duas métricas separadas. **FCL reportado** = FCO + Capex, principal. **FCL ajustado** = FCO + juros pagos no financiamento + arrendamentos pagos + Capex, complementar e só para companhia elegível (seção 3) |
| D2 | Arrendamentos na dívida | Dívida bruta e líquida em duas versões, com e sem arrendamentos, classificadas conta a conta. Nunca somar arrendamento sem verificar se ele já está nos empréstimos; sem segregação na fonte, mostrar só a versão sustentada |
| D3 | Equivalência patrimonial | EBITDA contábil como principal, incluindo equivalência. EBITDA sem equivalência como complementar, só quando o valor estiver isolado na fonte |
| D4 | EBITDA zero ou negativo | Alavancagem (dívida líquida / EBITDA) com status `not_meaningful`, nunca um múltiplo negativo. EBITDA ausente gera `missing`. Dívida líquida negativa com EBITDA positivo é válida (caixa líquido) |
| D5 | Histórico e reapresentações | Série trimestral como originalmente reportada. Visão anual com o comparativo reapresentado, marcado. Nunca derivar um trimestre misturando as duas bases |
| D6 | Situação cadastral | Companhias canceladas, suspensas ou sem situação ficam fora da watchlist padrão. Na consulta explícita, a situação aparece em destaque, com data e histórico |

**Por que duas métricas de FCL (D1).** As companhias classificam juros pagos de formas diferentes: algumas no fluxo operacional, outras no de financiamento. Pelo FCO + Capex, quem classifica juros no financiamento parece gerar mais caixa. O FCL ajustado corrige isso, mas só é confiável quando os pagamentos são identificados sem dupla contagem. Por isso ele nunca substitui o reportado numa mesma coluna ou num mesmo ranking.

**Por que D5 importa.** Na DFP 2025 da Motiva (CVM 18821), a receita de 2024 passou de R$ 21.783.791 mil para R$ 18.115.933 mil, porque R$ 191.172 mil de resultado foram reclassificados como operações descontinuadas; o lucro consolidado não mudou. Derivar o 4º trimestre de 2024 com esse comparativo e o ITR de nove meses original daria R$ 2.544.891 mil, em vez dos R$ 6.212.749 mil corretos. Ver `docs/fontes_cvm.md`.

## 3. Elegibilidade ao FCL ajustado (D1)

Verificada **por trimestre**, sobre as linhas originais da DFC:

1. FCL reportado disponível e, para LTM, quatro trimestres contíguos na mesma base e no mesmo escopo.
2. Juros pagos identificados, ou companhia sem dívida.
3. Pagamento de arrendamento identificado quando houver saldo de arrendamento.
4. Cada desembolso contado uma vez: sem somar conta pai e conta filha, sem a prestação integral e seus juros em linhas separadas, sem rubrica no bloco errado da DFC.
5. Nenhuma linha que misture principal e juros sem segregação; nesse caso, `ambiguous`.
6. Sinais coerentes: pagamentos negativos.

A regra da linha mista também vale para prestação de arrendamento. Um bloco de juros identificado em apenas um de dois acumulados impede o total do trimestre. O LTM acumula os juros e o FCL ajustado já verificados em cada trimestre.

Sem elegibilidade, o FCL ajustado fica `n/d` com o motivo.

## 4. Controles de qualidade

- **Validar contra totais reportados**, nunca contra a própria fórmula. Ex.: ativo total calculado × conta `1`; lucro × DRE `3.11`; variação de caixa × DFC.
- **4º trimestre derivado não prova reconciliação.** Se 4T = anual − 9M, a soma dos trimestres sempre fecha. Usar controles independentes: 9M do ITR contra 1T + 2T + 3T e trimestre direto quando publicado.
- **D&A conferida com a DVA.** A conta `7.04.01` da DVA (depreciação, amortização e exaustão) é um controle independente da D&A extraída da DFC, e cobre companhias com DFC pelo método direto. Na Motiva 2024, as duas fontes coincidem: R$ 1.716.427 mil.
- **Alertas, não correções automáticas:** D&A trimestral negativa, resíduo material em linhas "outros", balanço que não fecha, escopo que muda entre períodos e trimestre possivelmente acumulado.
- **Materialidade de “outros” na DFC.** Em cada bloco operacional, de investimento ou de financiamento, usar o acumulado do documento. Somar em módulo as contas-folha da rubrica e comparar com a movimentação absoluta das contas-folha do bloco. Emitir alerta acima de 10% e de R$ 1 mil, quando todas as folhas puderem ser convertidas. O alerta informa os dois valores. Este limiar operacional é revisável e não altera o FCL.
- **Instituições financeiras** (bancos, seguradoras, securitizadoras, intermediação e arrendamento mercantil) não recebem indicadores de crédito não financeiro, nem na tela nem na exportação.

## 5. Como os indicadores são calculados

1. **Documento vigente:** para cada entrega (tipo e data de referência), a maior versão confirmada no índice do lote aplicado para a companhia. As linhas vêm desse único hash. Um CSV sem confirmação no índice conserva a última entrega confirmada para a data. A volta a um hash anterior reaplica o índice e suas linhas. Escopo consolidado quando o documento o traz; senão individual. Um trimestre nunca é derivado subtraindo documentos de escopos diferentes. Cada indicador guarda o escopo dos documentos que o sustentam: um saldo da data tem o escopo do balanço; um fluxo de 12 meses que atravessa a troca é `misto`. Um indicador que combinaria documentos consolidados e individuais, como a alavancagem de um exercício reapresentado sem balanço comparativo, fica `ambiguous`. O painel mostra o escopo e marca comparações entre escopos diferentes.
2. **Contas padronizadas** (`ST_CONTA_FIXA = S`): totais da DRE (3.01 a 3.11), do balanço (1, 1.01, 1.01.01, 1.01.02, 2, 2.01, 2.01.04, 2.02, 2.02.01, 2.03), da DFC (6.01 a 6.05) e da DVA (7.04.01 D&A, 7.08.03.01 juros). Têm o mesmo código em todo documento e são desacumuladas conta a conta.
3. **Linhas analíticas** (capex, juros pagos, arrendamentos pagos, D&A da DFC, passivo de arrendamento) mudam de código e de conteúdo entre ITR e DFP. São classificadas pela descrição em cada documento, só as contas mais específicas (sem somar pai e filha), e só depois desacumuladas. Linha que junta principal e juros torna o valor `ambiguous`.

   Em 6.03, “amortizações de juros” de financiamentos conta como juros pagos. A amortização de arrendamento conta como pagamento. Quando o principal ou a amortização do passivo está identificado e os juros estão segregados, o FCL ajustado deduz uma vez cada saída do financiamento. Os juros pagos no operacional já passaram pelo FCO. A prestação genérica com juros em linha separada continua ambígua. Em 6.02, uma folha negativa denominada apenas “Imobilizado” ou “Intangível” entra no capex. A falta de conversão em reais nessa folha impede publicar um total parcial.

   No bloco 6.01.01 de reconciliação do lucro, juros e arrendamentos só contam como pagamentos quando a rubrica identifica diretamente o desembolso. “Juros Pagos” da CELESC entra no cálculo. Provisões sem pagamento, alterações contratuais e encargos sobre pagamentos em atraso ficam fora.

4. **Trimestre:** 1T = acumulado do ITR; 2T e 3T = diferença de acumulados; 4T = DFP original − 9M do ITR (D5). Sem um dos acumulados, o trimestre fica `missing`. Se a linha de operações descontinuadas aparece num documento e não no anterior, as linhas de operações continuadas do trimestre ficam `ambiguous`: a diferença misturaria bases. O lucro líquido total continua válido.
5. **LTM:** soma de quatro trimestres consecutivos com o mesmo escopo; qualquer trimestre indisponível torna o LTM indisponível, com o motivo.
6. **Exercício:** comparativo reapresentado da DFP seguinte quando existe (D5), com `basis = reapresentado`; senão a DFP original. Quando o comparativo separa operações descontinuadas, o balanço não é reapresentado e a alavancagem anual daquele exercício não é comparável à trimestral: o sistema emite o alerta `base_mista_descontinuadas`.
7. **D&A:** DVA `7.04.01`, conta padronizada, com sinal invertido. Se a DVA faltar, usa-se a D&A classificada na DFC, marcada. A diferença entre as duas acima de 5% gera alerta.
8. **Dívida:** empréstimos e financiamentos CP + LP (2.01.04 + 2.02.01). O passivo de arrendamento é identificado conta a conta: o que está dentro de empréstimos sai da dívida sem arrendamento; o que está fora entra só na dívida com arrendamento (D2). Sem arrendamento identificado, a versão com arrendamento fica `missing`.
9. **Status:** `reported` (conta publicada), `derived` (calculado), `estimated` (estimado e sinalizado, §5.11), `override` (ajuste do analista, §6), `missing`, `ambiguous` e `not_meaningful` (D4). Os indicadores são tabelas derivadas, recalculadas por `creditradar rebuild`; os dados brutos nunca mudam.
10. **Capex com ativo biológico (decisão de 30/11/2026).** O capex soma aquisições de imobilizado e intangível e os investimentos em **ativo biológico não circulante**. Isso inclui matrizes e rebanho na proteína animal (BRF e Marfrig), florestas plantadas (Suzano, Eldorado, Dexco) e cana (Raízen). O ativo biológico circulante é estoque e fica fora, por exemplo animais para abate e cana em pé, em qualquer grafia ("circulante", "circulantes", "corrente"; "não-circulante" com hífen continua dentro), assim como vendas, adiantamentos e "outras variações". Quando o capex de uma companhia inclui essa rubrica, o sistema emite a observação `capex_ativo_biologico` com o valor. A tabela de indicadores marca o capex com uma nota. Na DFP 2025, a BRF passa de R$ 2.503.370 mil para R$ 4.170.017 mil.
11. **Lucro líquido (decisão de 01/12/2026).** O lucro líquido consolidado (3.11) inclui os minoritários e é coerente com a dívida e o EBITDA consolidados. O lucro dos controladores (3.11.01) é o que o mercado costuma divulgar, e o painel mostra os dois. Na demonstração só individual, o lucro do período já é o da controladora. Quando a companhia publica 3.11 com 3.11.01 e 3.11.02 zerados (sem preencher a divisão), o lucro dos controladores usa o lucro do período com status `estimated` e motivo visível, e o sistema emite a observação `lucro_sem_atribuicao`. A marca e a observação usam a demonstração selecionada em cada período.

## 6. Ajustes do analista

1. **O que se ajusta.** Um fluxo do trimestre (`Q`, por exemplo capex ou D&A) ou um saldo de balanço no fim do período (`BP`, por exemplo empréstimos de longo prazo). O ajuste entra no cálculo no lugar do valor derivado da CVM. Trimestre, LTM e indicadores que dependem dele são recalculados na hora. Um saldo `BP` no fim do exercício vale também para a visão anual. Um ajuste de fluxo trimestral não altera o exercício, que usa a DFP inteira.
2. **Entrada.** O valor é digitado em R$ milhões, no formato brasileiro estrito: `1.234,5`, `-12,3` ou `(12,3)`. Unidades e texto (`100 mil`, `1,5 bi`) são recusados.
3. **Trilha.** Cada ajuste guarda o valor calculado da CVM, o status original, o novo valor, o motivo (ao menos 10 caracteres), a referência opcional, o autor e a data. O autor vem de `--author`, do campo do painel ou de `CREDITRADAR_ANALYST`. É uma identificação local, não uma autenticação.
4. **Base do ajuste.** Cada ajuste guarda a base em que foi feito: consolidado ou individual. Se o valor da data passar a vir de outra base, porque a CVM publicou o documento em outro escopo ou porque a visão anual usa um comparativo reapresentado, o ajuste continua na trilha, mas não é aplicado, e o sistema emite `ajuste_outro_escopo`. Essa regra vale inclusive quando a conta está ausente na nova demonstração. A migração 0011 examina os documentos e hashes já conhecidos na criação do ajuste. A 0012 reexamina saldos de contas fixas cujo original foi reportado pela CVM. Recupera a base se o original distingue a maior versão confirmada na data do ajuste das demonstrações na outra base, com proveniência completa. Originais potencialmente herdados de uma revisão anterior e fluxos calculados continuam sujeitos à reconciliação se a 0011 os deixou pendentes. Se a origem permanece inconclusiva, o sistema guarda o ajuste pendente e emite um único aviso `ajuste_base_desconhecida` por ajuste. O analista pode conferir a fonte e registrar um novo ajuste na base vigente.
5. **Um ativo por chave.** Um novo ajuste na mesma companhia, período e conta substitui o anterior. A substituição é registrada como reversão automática. Se o ajuste anterior estava aplicado, a trilha conserva o original. Se estava bloqueado, o novo registro guarda o valor e o status da demonstração vigente.
6. **Reversão.** A reversão é um evento novo, com motivo e autor. Reverter o ajuste ativo restitui o valor da CVM, mesmo em bases antigas com ajustes duplicados (migração 0009). Um ajuste conserva a identificação de principal de arrendamento segregado na fonte. Nada é apagado: `creditradar override list` e o painel mostram o histórico inteiro.
7. **Marcação.** O valor ajustado tem status `override`. Todo indicador que depende dele fica `adjusted = 1`. No painel, o número aparece sublinhado em pontilhado; no CSV, sai na coluna `adjusted`.
