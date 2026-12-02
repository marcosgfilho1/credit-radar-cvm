# Credit Radar

Radar de crédito corporativo construído sobre os **dados abertos da CVM** (cadastro de companhias, DFP e ITR).

O projeto baixa os arquivos oficiais, mantém um catálogo das companhias abertas, grava as demonstrações com versão, origem e valor exato de cada linha e calcula indicadores de crédito por trimestre, 12 meses e exercício, com o motivo de cada valor indisponível. Um painel local mostra a empresa, compara até três companhias, simula a sensibilidade da alavancagem e registra ajustes manuais do analista com motivo, autor e reversão.

Tudo roda a partir de um clone limpo: os dados vêm direto de `dados.cvm.gov.br`, sem nenhum arquivo pré-carregado.

## Requisitos

- Python 3.11 a 3.15 e Git.
- Windows, macOS ou Linux. Não precisa de Docker nem de banco de dados externo.
- Internet para baixar os arquivos da CVM: cerca de 90 MB no uso rápido abaixo (2024 e 2025) e cerca de 170 MB na carteira da demonstração (2023 a 2026). O banco local da carteira ocupa cerca de 120 MB.

## Instalação

No PowerShell:

```powershell
git clone https://github.com/marcosgfilho1/credit-radar-cvm.git
```

```powershell
cd credit-radar-cvm
```

```powershell
python -m venv .venv
```

```powershell
.\.venv\Scripts\Activate.ps1
```

```powershell
python -m pip install -e ".[dev]"
```

Se o PowerShell bloquear a ativação, rode `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass` na mesma janela e tente de novo. No Windows, ao instalar o Python pelo python.org, marque a opção que adiciona o `python.exe` ao PATH. No macOS e no Linux, use `python3 -m venv .venv` para criar o ambiente e `source .venv/bin/activate` para ativá-lo.

## Uso rápido

```powershell
creditradar init-db
```

```powershell
creditradar companies add --cvm-code 18821
```

```powershell
creditradar sync --years 2024:2025
```

```powershell
creditradar status
```

```powershell
creditradar metrics --cvm-code 18821
```

```powershell
creditradar serve
```

O primeiro comando cria o banco em `data/creditradar.db`. O segundo baixa o cadastro da CVM e inclui a Motiva (CVM 18821) na lista de acompanhamento. O terceiro baixa cadastro, ITR e DFP dos anos pedidos e grava as linhas dessa companhia, o que leva menos de um minuto na primeira vez, conforme a conexão. Rodar o `sync` de novo só consulta a CVM e informa "sem mudanças" se nada mudou. O último comando abre o painel em `http://localhost:8501`; encerre com Ctrl+C.

## Carteira da demonstração

Para carregar as 15 companhias da demonstração, execute na pasta do projeto depois da instalação. O primeiro acesso baixa os dados públicos de 2023 a 2026, cerca de 170 MB, e leva por volta de dois minutos.

```powershell
creditradar init-db
$carteira = 18821, 25003, 17892, 16292, 25496, 4170, 9512, 23264, 5410, 13986, 17450, 14443, 19739, 3980, 5258
foreach ($codigo in $carteira) {
    creditradar companies add --cvm-code $codigo
    if ($LASTEXITCODE -ne 0) { throw "Falha ao incluir CVM $codigo. Confira a situação cadastral." }
}
creditradar sync --years 2023:2026
if ($LASTEXITCODE -ne 0) { throw "Confira os avisos da sincronização antes da demonstração." }
creditradar serve
```

Em Linux ou macOS, para carregar a mesma carteira depois de instalar o pacote, execute na pasta do clone:

```sh
(
  set -e
  creditradar init-db
  for codigo in 18821 25003 17892 16292 25496 4170 9512 23264 5410 13986 17450 14443 19739 3980 5258; do
    creditradar companies add --cvm-code "$codigo"
  done
  creditradar sync --years 2023:2026
  creditradar serve
)
```

## Cenários

A página **Cenários** abre a companhia da barra lateral. Para um exemplo, selecione a Rumo (CVM 17450), o fechamento de 30/09/2026 e uma queda de 15% no EBITDA. A captação entra em dívida bruta e caixa, o consumo reduz o caixa, e a queda percentual incide sobre o EBITDA LTM. A base inclui eventuais revisões já aplicadas e identifica seu escopo e documentos. O quadro, o gráfico e o CSV usam os mesmos resultados. “Descartar cenário” zera as premissas da simulação aberta.

Em **Cenários**, apagar a captação ou o consumo de caixa equivale a simular zero naquela premissa. Em **Revisões**, o analista informa o novo valor total de uma rubrica, identifica o autor e explica o motivo. A revisão e sua eventual reversão ficam no banco SQLite desse clone. **Dados e qualidade** identifica o banco pelo nome do arquivo e mostra a última sincronização.

A simulação é uma sensibilidade estática. A captação é considerada sem custos e sem alteração nos juros ou no EBITDA. O caixa inclui aplicações de curto prazo. Cronograma de amortização, capex e projeções trimestrais integradas ficam para uma etapa posterior.

## Exportação CSV

Em **Empresa** e **Cenários**, escolha o separador decimal junto ao botão de download. A escolha acompanha a sessão ao trocar de aba. Na linha de comando, `creditradar export` oferece os mesmos formatos.

| Decimal | Separador das colunas | Opção da CLI |
|---|---|---|
| Vírgula, como em `2,3` (padrão) | Ponto e vírgula | `--decimal ","` |
| Ponto, como em `2.3` | Vírgula | `--decimal "."` |

Se a planilha pedir um delimitador ao importar, use o separador de colunas da tabela. Os arquivos usam UTF-8 com BOM, mantêm valores ausentes em branco e protegem textos com delimitadores, aspas ou quebras de linha. Nos indicadores, `adjusted` identifica cada métrica ajustada com 1 ou 0. No cenário, `base_ajustada` informa com `sim` ou `não` se a base da simulação inclui algum ajuste.

## Comandos

| Comando | O que faz |
|---|---|
| `creditradar init-db` | Cria o banco ou aplica migrações pendentes. Pode ser repetido |
| `creditradar companies list [--search TEXTO] [--watchlist]` | Busca no catálogo por código CVM, CNPJ ou nome. O código exato aparece sempre em primeiro |
| `creditradar companies add --cvm-code CÓDIGO` | Inclui na watchlist. Companhia cancelada, suspensa ou sem situação exige `--allow-inactive` |
| `creditradar companies remove --cvm-code CÓDIGO` | Tira da watchlist, mantendo os dados já importados |
| `creditradar sync [--years 2024:2025]` | Sincroniza a watchlist. Padrão: ano anterior e atual |
| `creditradar sync --dry-run` | Mostra o que seria feito, sem baixar nem gravar |
| `creditradar sync --offline` | Reprocessa só a partir do cache local, sem rede |
| `creditradar sync --full-refresh` | Reprocessa arquivos já processados |
| `creditradar status` | Catálogo, watchlist, documentos importados e últimas execuções |
| `creditradar metrics --cvm-code CÓDIGO [--period Q\|LTM\|Y] [--last N]` | Indicadores por trimestre, 12 meses (padrão) ou exercício, com o motivo de cada valor indisponível |
| `creditradar validate [--cvm-code CÓDIGO]` | Alertas de qualidade: identidades contábeis, reapresentações, D&A, bases misturadas |
| `creditradar rebuild [--cvm-code CÓDIGO]` | Recalcula os indicadores a partir dos dados brutos, sem baixar nada. O `sync` já faz isso ao final |
| `creditradar override add --cvm-code C --key CHAVE --period Q\|BP --end AAAA-MM-DD --value 1.234,5 --reason TEXTO` | Ajuste do analista, em R$ milhões. Exige motivo e autor (`--author` ou `CREDITRADAR_ANALYST`) e recalcula os indicadores |
| `creditradar override list [--cvm-code C]` | Histórico completo de ajustes e reversões |
| `creditradar override revert --id N --reason TEXTO` | Reverte um ajuste com um novo evento; o histórico continua |
| `creditradar export --cvm-code C [--period Q\|LTM\|Y] [--decimal ","] [--output arquivo.csv]` | Indicadores em CSV (valores monetários em R$ mil). Padrão: `exports/creditradar_<código>.csv` |
| `creditradar serve [--port 8501] [--no-browser]` | Abre o painel no navegador padrão |

`sync`, `status`, `metrics`, `validate` e `companies list` aceitam `--json`. O `sync` termina com código 0 quando tudo deu certo, 2 quando parte dos arquivos falhou e 1 quando nada foi processado. Também funciona `python -m creditradar` no lugar de `creditradar`.

## Configuração

| Variável | Padrão | Uso |
|---|---|---|
| `CREDITRADAR_DB` | `data/creditradar.db` | Arquivo SQLite. Também por `--db` |
| `CREDITRADAR_CACHE_DIR` | `.cache/cvm` | Arquivos baixados da CVM. Também por `--cache-dir` |
| `CREDITRADAR_HTTP_TIMEOUT` | `120` | Tempo limite por download, em segundos |
| `CREDITRADAR_HTTP_RETRIES` | `3` | Novas tentativas em falha de rede ou erro 5xx |
| `CREDITRADAR_ANALYST` | vazio | Nome gravado como autor dos ajustes. Identificação local, não autenticação |

Os caminhos padrão são relativos à pasta em que o comando roda. Banco, cache e arquivos baixados ficam fora do Git.

## Como a sincronização funciona

1. Baixa o cadastro e os ZIPs anuais de ITR e DFP. Quando o arquivo já está no cache, pergunta à CVM se mudou (ETag e Last-Modified) e só baixa de novo se mudou.
2. Identifica cada conteúdo pelo SHA-256. O motor usa as linhas do lote vigente da companhia e a entrega confirmada no índice. Se a CVM voltar a um hash anterior, o sistema reaplica esse lote.
3. Lê os CSVs dentro do ZIP em streaming e grava só as companhias da watchlist.
4. Processa cada arquivo numa transação própria. Uma falha de rede ou de leitura desfaz apenas aquele arquivo e deixa o banco como estava.
5. Registra a execução em `ingestion_runs`, com contagens, avisos e erros. Uma trava impede duas sincronizações no mesmo banco.

Arquivo que a CVM ainda não publicou, como a DFP do ano corrente, gera aviso, não erro.

## Indicadores de crédito

Depois do `sync`, `creditradar metrics --cvm-code 18821 --last 5` mostra os últimos 12 meses da Motiva (valores em R$ milhões). Trecho da saída:

```text
                                          4T24          1T25          2T25          3T25          4T25
Receita líquida                       21.783,8      21.685,5      21.060,7      21.818,0       amb.[1]
EBITDA                                 7.145,3       7.531,4       7.918,4       9.564,9       amb.[1]
FCL reportado                            841,6      -2.088,1      -2.256,1      -1.717,1      -3.885,2
FCL ajustado                           amb.[2]       amb.[3]       amb.[3]       amb.[3]       amb.[3]
Dívida líquida                        27.169,9      31.050,1      32.286,7      32.553,2      29.301,9
Dívida líquida / EBITDA                   3,8x          4,1x          4,1x          3,4x       amb.[1]
  [1] operações reclassificadas como descontinuadas neste documento; o acumulado anterior está em outra base ...
  [2] FCL ajustado: juros_pagos_fin: principal e juros na mesma linha
  [3] FCL ajustado: arrendamentos_pagos_fin: principal e juros na mesma linha
```

Um valor indisponível nunca vira zero: aparece como `n/d` (dado ausente), `amb.` (ambíguo na fonte) ou `n.s.` (não significativo, como alavancagem com EBITDA negativo), sempre com o motivo. No exemplo, a DFP de 2025 passa a separar operações descontinuadas que os ITRs do ano não separam, então o 4º trimestre de 2025 não pode ser derivado; e a DFP de 2024 publica juros e principal na mesma linha, o que impede o FCL ajustado nos períodos que a incluem. Em 2024 e 2025, as prestações de arrendamento também misturam principal e juros. Pela regra D1, o FCL ajustado fica ambíguo e o FCL reportado segue disponível.

Os indicadores incluem receita, EBITDA (com D&A da DVA), EBITDA sem equivalência patrimonial, margens, lucro líquido consolidado e dos controladores, FCO, capex, FCL reportado e ajustado, juros pagos, dívida bruta e líquida com e sem arrendamentos, dívida líquida / EBITDA, EBITDA / juros pagos, FCO / dívida e liquidez corrente. As regras estão em `docs/metodologia.md`.

## Painel

`creditradar serve` abre cinco páginas, com a companhia escolhida na barra lateral:

- **Empresa:** os números-chave dos últimos 12 meses com o documento de origem, a evolução de receita, EBITDA e dívida líquida / EBITDA, a tabela de indicadores com o motivo de cada valor indisponível, as demonstrações normalizadas, os avisos de qualidade e o download em CSV.
- **Comparativo:** até três companhias nas mesmas datas de fechamento, com aviso quando o exercício não segue o ano civil.
- **Cenários:** sensibilidade da dívida líquida / EBITDA dos últimos 12 meses a uma queda do EBITDA, a uma captação e a um consumo de caixa. Mostra base, cenário e variação em quadro, gráfico e CSV. As premissas ficam só na sessão do navegador e nada é gravado no banco.
- **Revisões:** troca um valor do cálculo por um ajuste com motivo, mostra os indicadores antes e depois, guarda a trilha de auditoria e reverte o ajuste como novo evento. O dado da CVM nunca é alterado.
- **Dados e qualidade:** sincronizações, arquivos da CVM com hash, documentos usados em cada cálculo e verificações financeiras.

O painel lê o mesmo banco da CLI e se atualiza depois de um `sync`, `rebuild` ou ajuste. A fonte Libre Franklin vem do Google Fonts; sem internet, o navegador usa uma fonte sem serifa do sistema.

## Regras de dados

- **Nada é sobrescrito.** Cada versão de documento entregue à CVM é guardada. As linhas de `raw_facts` nunca são alteradas ou apagadas.
- **Valor exato.** O valor da CVM é guardado como decimal exato (`raw_value`) e convertido para R$ mil (`value_brl_thousand`) conforme a escala informada. Moeda diferente de real ou escala desconhecida ficam nulas, nunca zero.
- **Identificadores como texto.** CNPJ com 14 dígitos, preservando zeros à esquerda. Código CVM normalizado sem zeros, mantendo o valor bruto (o cadastro usa `18821` e os demonstrativos, `018821`).
- **Período como publicado.** Cada linha guarda ordem do exercício (`ÚLTIMO` ou `PENÚLTIMO`), datas de início e fim, demonstração (BPA, BPP, DRE, DFC, DVA) e escopo (consolidado ou individual).
- **Situação cadastral completa.** O catálogo guarda a situação bruta da CVM, a situação normalizada, a data de início e o histórico das mudanças observadas.
- **Ajustes separados dos dados.** Um ajuste do analista vive na tabela `overrides`, com o valor calculado da CVM, o novo valor, motivo, autor e data. Indicadores que dependem de ajuste ficam marcados (`adjusted`), no painel e no CSV, que também informa o escopo de cada período (`scope`: consolidado, individual ou misto).
- **Instituições financeiras.** Companhias dos setores de bancos, seguradoras, securitização, intermediação financeira e arrendamento mercantil são marcadas, porque o plano de contas delas tem outro significado.

## Testes

```powershell
python -m pytest
```

Os testes padrão rodam sem internet, com dados **sintéticos** gerados em `tests/conftest.py`, e cobrem idempotência, novas versões, falhas HTTP, conteúdo inválido, modo offline, trava, situação cadastral, motor financeiro, ajustes, a CLI e o painel (com `streamlit.testing`, sem navegador).

Os testes de aceite com dados reais baixam os arquivos da CVM. Um deles instala o pacote numa pasta vazia, carrega as 15 companhias da demonstração e abre as cinco páginas do painel. Os demais conferem os números da Motiva em 2024: receita, fluxo de caixa operacional e ativo por trimestre, 4º trimestre derivado, comparativo reapresentado e D&A conferida com a DVA.

```powershell
$env:CREDITRADAR_LIVE = "1"; python -m pytest -m live
```

O CI do GitHub Actions roda Ruff e os testes offline no Windows, no macOS e no Linux, com Python 3.11 a 3.15. Os testes com dados reais são disparados manualmente na aba Actions, nos três sistemas, com Python 3.11 e 3.15.

## Estrutura

```text
src/creditradar/
  cli.py            comandos
  config.py         configuração por ambiente
  db.py             SQLite e migrações
  models.py         tabelas
  catalog.py        catálogo e watchlist
  status.py         resumo do banco
  sources/cvm.py    download e leitura dos arquivos da CVM
  pipeline/ingest.py  sincronização
  finance/          motor financeiro: contas, trimestres, LTM, indicadores, qualidade
  services/         ajustes manuais do analista
  ui/               painel Streamlit (tema em ui/.streamlit/config.toml)
  migrations/       migrações Alembic
tests/              testes offline e teste opt-in com dados reais
docs/               metodologia, formato dos arquivos da CVM e plano visual do painel
scripts/            conferência independente dos números contra os ZIPs da CVM
```

## Documentação

- `docs/metodologia.md`: regras de dados, decisões metodológicas e como cada indicador é calculado.
- `docs/fontes_cvm.md`: formato dos arquivos da CVM e particularidades observadas nos dados reais.
- `docs/design_painel.md`: cores, tipografia e critérios visuais do painel.
- `scripts/conferir_cvm.py`: lê os CSVs direto dos ZIPs da CVM, sem usar o pacote, e compara sete números por companhia com o banco. Uso: `python -I scripts/conferir_cvm.py .cache/cvm data/creditradar.db 17450 4170`.

## Fonte dos dados

Portal de Dados Abertos da CVM: [cadastro](https://dados.cvm.gov.br/dataset/cia_aberta-cad), [DFP](https://dados.cvm.gov.br/dataset/cia_aberta-doc-dfp) e [ITR](https://dados.cvm.gov.br/dataset/cia_aberta-doc-itr). Os números são os publicados pelas companhias. Este projeto não emite rating nem recomendação de investimento.
