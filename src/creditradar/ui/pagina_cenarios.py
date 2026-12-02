"""Premissas temporárias de crédito por empresa, período e sessão."""

from decimal import Decimal

import streamlit as st

from creditradar.csv_export import csv_bytes
from creditradar.db import UserError
from creditradar.finance.scenarios import REQUIRED, simulate
from creditradar.services.overrides import parse_br_decimal
from creditradar.ui import common

st.title("Cenários")
code = common.selected_company()
if not code:
    st.info("Inclua uma empresa na carteira para simular.")
    st.stop()
company = common.load("company", code)
by_end = {}
for metric in common.load("metrics", code):
    if metric["period_type"] == "LTM" and metric["key"] in REQUIRED:
        by_end.setdefault(metric["period_end"], {})[metric["key"]] = metric
if not by_end:
    st.info("Esta empresa ainda não tem indicadores LTM calculados.")
    st.stop()
st.subheader(company["name"])
end = st.selectbox("Fechamento dos últimos 12 meses", sorted(by_end, reverse=True), format_func=common.br_date,
                   key=f"cenario_data_{code}")
metrics = by_end[end]
prefix = f"cenario_{code}_{end}_"
try:
    simulate(metrics, 0, Decimal(0), Decimal(0))
except UserError as exc:
    st.info(str(exc))
    st.stop()
docs = sorted({d for key in REQUIRED for d in metrics[key]["docs"]})
labels = common.load("docs", code)
source = ", ".join(labels[d]["text"] for d in docs if d in labels)
scope = common.SCOPE_TEXT[metrics["ebitda"]["scope"]]
adjusted = any(metrics[key]["adjusted"] for key in REQUIRED)
st.caption(f"Base {scope} · {'inclui ajustes registrados' if adjusted else 'calculada dos dados da CVM'} · {source}")
st.write("A captação entra integralmente em caixa. O consumo reduz o caixa disponível. "
         "O choque de EBITDA é independente desses movimentos. As premissas ficam nesta sessão.")


def reset():
    for suffix, value in (("queda", 0), ("captacao", "0"), ("consumo", "0")):
        st.session_state[prefix + suffix] = value


left, right = st.columns(2)
st.session_state.setdefault(prefix + "captacao", "0")
st.session_state.setdefault(prefix + "consumo", "0")
funding = left.text_input("Captação (R$ milhões)", key=prefix + "captacao", max_chars=18)
spending = right.text_input("Consumo de caixa (R$ milhões)", key=prefix + "consumo", max_chars=18)
drop = st.slider("Queda do EBITDA (%)", 0, 100, key=prefix + "queda")
st.button("Descartar cenário", on_click=reset)
try:
    funding_mi = parse_br_decimal(funding.strip() or "0")
    spending_mi = parse_br_decimal(spending.strip() or "0")
    rows = simulate(metrics, drop, funding_mi * 1000, spending_mi * 1000)
except UserError as exc:
    st.error(str(exc))
    st.stop()


def display(value):
    return "n/s" if value is None else f"{value:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


cells = [dict(label=f"{r['indicador']} ({r['unidade']})",
              cells=[dict(text=display(r[field]), title=r["motivo"]) for field in ("base", "cenario", "variacao")])
         for r in rows]
st.markdown(common.table(["Indicador", "Base", "Cenário", "Variação"], [(None, cells)]), unsafe_allow_html=True)
multiple = rows[-1]
if multiple["motivo"]:
    st.info(f"Alavancagem do cenário indisponível: {multiple['motivo']}.")
else:
    values = [multiple["base"], multiple["cenario"]]
    if min(values) < 0:
        st.info("**Caixa líquido.** O múltiplo negativo indica que o caixa e as aplicações de curto prazo "
                "superam a dívida considerada. Com a dívida líquida constante, uma queda do EBITDA ainda positivo "
                "torna o múltiplo mais negativo, mesmo sem melhora na posição de caixa.")
    fig = common.figure(270)
    fig.add_bar(x=["Base", "Cenário"], y=[float(v) for v in values], marker_color=common.SERIES[:2],
                text=[f"{display(v)}×" for v in values], textposition="auto")
    fig.update_layout(showlegend=False, yaxis_title="Dívida líquida / EBITDA (×)", yaxis_tickformat=".2f")
    common.chart(fig)

decimal_mark = common.csv_decimal_selector("cenario_decimal_csv")
context = dict(cvm=code, data=end.isoformat(), escopo=scope, base_ajustada="sim" if adjusted else "não", documentos=source,
               queda_ebitda_pct=drop, captacao_mi=funding_mi, consumo_mi=spending_mi)
content = csv_bytes([*context, *rows[0]], ({**context, **row} for row in rows), decimal_mark)
st.download_button("Baixar cenário em CSV", content, f"cenario_{code}_{end}.csv", "text/csv")
