# Painel: plano visual

Público: analista de crédito lendo ITR/DFP da CVM. Referência: livro-razão contábil, não painel SaaS.

## Cores

| Papel | Hex | Uso |
|---|---|---|
| Papel | `#F4F6F1` | fundo |
| Tinta | `#17212E` | texto principal |
| Grafite | `#4A5563` | texto secundário |
| Pauta | `#C8D2C5` | fios e bordas |
| Verde-razão | `#1D5C47` | ação, foco visível |
| Lápis | `#8A4A12` | só para "ajustado pelo analista" |

Séries dos gráficos (até 3 empresas), validadas com o validador de paleta sobre `#F4F6F1`, `--pairs all`:
`#1d8a5c, #3a64c8, #c2621b`. Passa em faixa de luminosidade, croma, separação normal (21,8) e contraste.
Para daltonismo, o ΔE fica em 7,7: passa com aviso e exige codificação secundária, ou seja, rótulo direto no fim de cada linha e legenda.

## Tipo e forma

- Libre Franklin com algarismos tabulares, em uma só família. No Streamlit, configurar com `font = "Libre Franklin:<url Google Fonts>, sans-serif"`. Sem internet, cai para sans-serif.
- Raios de borda: 0 e 4px.
- Texto em frases normais, sem eyebrow em caixa alta, sem "·" e sem "→".

## Layout

- **Empresa:** a peça de destaque é uma faixa de razão com 5 números-chave LTM em corpo grande, separados por fios verticais. Cada número traz origem (documento, versão e data) e a marca de lápis quando há ajuste. Abaixo vêm:
  - Receita e EBITDA LTM, em um gráfico de linhas;
  - DL/EBITDA, em gráfico separado (nunca eixo duplo);
  - a tabela DRE/BP/DFC;
  - os avisos de qualidade.
- **Comparativo:** tabela única das até 3 empresas, mais DL/EBITDA no tempo.
- **Revisões:** formulário com o valor original da CVM, o valor atual e o novo valor em R$ mi (formato 1.234,5). Também traz o motivo e o autor, o antes/depois dos indicadores afetados e a trilha com o botão "Reverter".
- **Dados e qualidade:** execuções, documentos, avisos e lotes com linhagem pendente.

## Implementação prevista

- Tema em `src/creditradar/ui/.streamlit/config.toml`; `creditradar serve` roda com `cwd` nessa pasta.
- Páginas em arquivos separados com `st.navigation`.
- Cache de leitura com chave no mtime do banco; `st.cache_data.clear()` após ajuste ou reversão.
- Testes `AppTest` offline sobre o banco sintético de `tests/test_overrides.py`.
