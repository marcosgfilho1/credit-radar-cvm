# Fontes oficiais da CVM

Fontes, formato observado nos arquivos reais e a amostra conciliada da primeira companhia. Verificação feita em 27 e 28/11/2026; o portal pode atualizar o conteúdo mantendo os endereços.

## Fontes

| Fonte | Organização | Uso no Credit Radar |
|---|---|---|
| [Cadastro de companhias abertas](https://dados.cvm.gov.br/dataset/cia_aberta-cad) | Um CSV, atualizado diariamente | Catálogo: código CVM, CNPJ, nome, setor e situação cadastral |
| [DFP](https://dados.cvm.gov.br/dataset/cia_aberta-doc-dfp) | Um ZIP por ano, atualização semanal | Demonstrações anuais e comparativo do exercício anterior |
| [ITR](https://dados.cvm.gov.br/dataset/cia_aberta-doc-itr) | Um ZIP por ano, atualização semanal | Demonstrações trimestrais, acumuladas e do trimestre |

Endereços dos arquivos: `https://dados.cvm.gov.br/dados/CIA_ABERTA/CAD/DADOS/cad_cia_aberta.csv` e `https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/{DFP|ITR}/DADOS/{dfp|itr}_cia_aberta_{ano}.zip`. Os dicionários de dados ficam nas pastas `META` correspondentes.

## Formato observado

- CSV separado por `;`, codificação Latin-1.
- Valores com ponto decimal e 10 casas (`5589809.0000000000`). Lidos como decimal exato.
- `MOEDA` e `ESCALA_MOEDA` em cada linha. Nas linhas da amostra, `REAL` e `MIL`.
- Código CVM sem zeros à esquerda no cadastro (`18821`) e com zeros nos demonstrativos (`018821`).
- O cadastro tem uma linha por mercado de negociação: 2.681 linhas para 2.570 códigos CVM. O catálogo consolida por código.
- **A mesma conta pode aparecer repetida num documento.** Nos lotes de 2024, milhares de linhas repetem chave (companhia, referência, versão, conta, ordem e período), quase sempre com o mesmo valor. Em 52 casos o valor difere: 40 no BPP do ITR, 9 na DVA e 3 na DFC da DFP. O banco guarda todas as linhas distintas; a escolha entre elas é feita pelo motor de cálculo (`docs/metodologia.md`).
- Situação cadastral observada: `ATIVO`, `CANCELADA` e `SUSPENSO(A) - DECISÃO ADM`.
- Cada ZIP de DFP ou ITR tem 19 CSVs: o índice de documentos e, para BPA, BPP, DRE, DRA, DMPL, DVA, DFC pelo método direto e DFC pelo método indireto, um arquivo consolidado (`_con`) e um individual (`_ind`), além de composição do capital e parecer. A coluna do grupo se chama `GRUPO_DFP` também no ITR.

Cabeçalhos:

```text
Índice:      CNPJ_CIA;DT_REFER;VERSAO;DENOM_CIA;CD_CVM;CATEG_DOC;ID_DOC;DT_RECEB;LINK_DOC
Saldos:      CNPJ_CIA;DT_REFER;VERSAO;DENOM_CIA;CD_CVM;GRUPO_DFP;MOEDA;ESCALA_MOEDA;ORDEM_EXERC;DT_FIM_EXERC;CD_CONTA;DS_CONTA;VL_CONTA;ST_CONTA_FIXA
Fluxos:      CNPJ_CIA;DT_REFER;VERSAO;DENOM_CIA;CD_CVM;GRUPO_DFP;MOEDA;ESCALA_MOEDA;ORDEM_EXERC;DT_INI_EXERC;DT_FIM_EXERC;CD_CONTA;DS_CONTA;VL_CONTA;ST_CONTA_FIXA
Cadastro:    CNPJ_CIA;DENOM_SOCIAL;DENOM_COMERC;DT_REG;DT_CONST;DT_CANCEL;MOTIVO_CANCEL;SIT;DT_INI_SIT;CD_CVM;SETOR_ATIV;TP_MERC;CATEG_REG;DT_INI_CATEG;SIT_EMISSOR;DT_INI_SIT_EMISSOR;CONTROLE_ACIONARIO;... (47 colunas)
```

"Saldos" vale para BPA e BPP; "Fluxos", para DRE, DFC e DVA.

## Primeira companhia: Motiva (CVM 18821)

Motiva Infraestrutura de Mobilidade S.A., CNPJ 02.846.056/0001-97, situação `ATIVO` desde 19/12/2000. Escolhida por ter demonstrações consolidadas trimestrais e anuais contínuas e uma reapresentação em 2024, útil para testar versões e bases.

Documentos usados, todos na versão 1 (não há outra versão nos lotes baixados):

| Documento | Referência | Entrega | ID na CVM |
|---|---|---|---:|
| ITR 1T24 | 31/03/2024 | 06/05/2024 | 136390 |
| ITR 2T24 | 30/06/2024 | 29/07/2024 | 139988 |
| ITR 3T24 | 30/09/2024 | 31/10/2024 | 142469 |
| DFP 2024 | 31/12/2024 | 06/02/2025 | 144617 |
| DFP 2025 | 31/12/2025 | 09/02/2026 | 154655 |

Valores consolidados em R$ mil. O 4º trimestre é a DFP original menos o ITR de nove meses original.

| 2024 | Receita (DRE 3.01) | FCO (DFC 6.01) | Ativo total (BPA 1) |
|---|---:|---:|---:|
| 1º trimestre | 4.694.203 | 1.376.964 | 56.410.283 |
| 2º trimestre | 5.287.030 | 1.830.549 | 55.405.606 |
| 3º trimestre | 5.589.809 | 2.043.778 | 59.077.105 |
| 4º trimestre | 6.212.749 | 1.921.254 | 59.097.099 |
| Ano (DFP 2024, original) | 21.783.791 | 7.172.545 | 59.097.099 |
| Ano (comparativo da DFP 2025) | 18.115.933 | 7.172.545 | 59.097.099 |

- **Reapresentação:** no comparativo, R$ 191.172 mil passaram a "Resultado Líquido de Operações Descontinuadas" (DRE 3.10, antes zero). O lucro consolidado (3.11) ficou em R$ 1.311.615 mil nas duas publicações.
- **D&A:** DFC `6.01.01.04` (depreciação, amortização e impairment, 1.575.774) + `6.01.01.19` (amortização do direito da concessão, 140.653) = 1.716.427, igual à DVA `7.04.01`. No comparativo, 1.238.837 + 98.164 = 1.337.001, também igual à DVA. A DVA não registra perda por impairment nesse exercício. A conta `6.01.01.05` (baixas de ativos, 60.692) não é D&A.

Esses números são conferidos automaticamente, a partir do banco, pelo teste `tests/test_live_cvm.py` (`CREDITRADAR_LIVE=1`).
