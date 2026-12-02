"""Página Comparativo: até três companhias lado a lado, nas mesmas datas de calendário."""

import streamlit as st

from creditradar.ui import common

INDICATORS = [("receita", "Receita líquida"), ("ebitda", "EBITDA"), ("margem_ebitda", "Margem EBITDA"),
              ("divida_liquida_ebitda", "Dívida líquida / EBITDA"), ("liquidez_corrente", "Liquidez corrente"),
              ("fcl_reportado", "FCL reportado")]
MONTHS = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]


def month_label(d) -> str:
    return f"{MONTHS[d.month - 1]}/{d.year % 100:02d}"


def calendar_label(d) -> str:
    return f"{(d.month - 1) // 3 + 1}T{d.year % 100:02d}"


def short(name: str) -> str:
    return name if len(name) <= 34 else name[:33].rstrip() + "…"


st.title("Comparativo")
st.markdown('<p class="cr-sub">Até três companhias, nas mesmas datas de fechamento. Valores em R$ milhões.</p>',
            unsafe_allow_html=True)
companies = [c for c in common.load("companies") if c["metrics"]]
if not companies:
    st.info("Nenhuma companhia com indicadores. Rode `creditradar sync` primeiro.")
    st.stop()
names = {c["cvm_code"]: c["name"] for c in companies}
first = common.selected_company()
chosen = st.multiselect("Companhias", list(names), default=[first] if first in names else [], max_selections=3,
                        format_func=names.get, key="comparativo_empresas",
                        placeholder="Escolha até três companhias")
if not chosen:
    st.info("Escolha ao menos uma companhia.")
    st.stop()

# a cor acompanha a companhia, não a posição na lista
slots: dict = st.session_state.setdefault("comparativo_cores", {})
for code in list(slots):
    if code not in chosen:
        del slots[code]
for code in chosen:
    if code not in slots:
        slots[code] = min({0, 1, 2} - set(slots.values()))

left, right = st.columns([3, 2], vertical_alignment="bottom")
mode = left.segmented_control("Período", ["Últimos 12 meses", "Trimestres"], default="Últimos 12 meses",
                              key="comparativo_periodo") or "Últimos 12 meses"
period_type = "LTM" if mode == "Últimos 12 meses" else "Q"
last = right.select_slider("Quantos períodos", options=list(range(4, 9)), value=6, key="comparativo_qtd")

series = {code: {(m["period_end"], m["key"]): m for m in common.load("metrics", code) if m["period_type"] == period_type}
          for code in chosen}
shown = {k for k, _ in INDICATORS}
ends = sorted({e for rows in series.values() for (e, k), m in rows.items()  # datas com algum indicador exibível
               if k in shown and m["value"] is not None})[-last:]
notes = []
for code in chosen:
    shifted = {m["label"] for (e, k), m in series[code].items() if e in ends and k == "receita"
               and m["label"] != calendar_label(e)}
    if shifted:
        notes.append(f"{short(names[code])}: exercício fora do ano civil. Passe o mouse sobre a célula para ver o "
                     "trimestre no calendário da companhia.")
    if any(m.get("scope") == "ind" for (e, _k), m in series[code].items() if e in ends):
        notes.append(f"{short(names[code])}: usa demonstrações individuais em parte dos períodos (não publicou "
                     "consolidadas).")
    if any(m["basis"] == "reapresentado" for m in series[code].values()):
        notes.append(f"{short(names[code])}: há valores com base reapresentada.")

# escopos diferentes na mesma data: comparação marcada (#026, P1.4)
mixed_dates = [e for e in ends if len({series[c][(e, "receita")].get("scope") for c in chosen
                                       if (e, "receita") in series[c]} - {None}) > 1]
if mixed_dates:
    notes.insert(0, "Atenção: escopos diferentes (consolidado x individual) em " + ", ".join(
        month_label(e) for e in mixed_dates) + ". A comparação nessas datas não é direta.")
groups = []
for key, label in INDICATORS:
    rows = []
    for code in chosen:
        cells = []
        for e in ends:
            m = series[code].get((e, key))
            if m is None:
                cells.append(dict(text="-", status="missing", title="sem documento nesta data"))
                continue
            title = [f"{m['label']} da companhia"] + ([m["reason"]] if m["reason"] else [])
            if m.get("scope") in common.SCOPE_TEXT:
                title.append(f"escopo {common.SCOPE_TEXT[m['scope']]}")
            cells.append(dict(text=common.fmt(m["value"], m["unit"], m["status"]), status=m["status"],
                              adjusted=m["adjusted"], title="; ".join(title)))
        rows.append(dict(label=short(names[code]), cells=cells))
    groups.append((label, rows))
header = ["Indicador e companhia"] + [month_label(e) for e in ends]
st.markdown(common.table(header, groups, caption=f"Comparativo, {mode.lower()}"), unsafe_allow_html=True)
common.notes(["n/d: dado ausente; amb.: ambíguo na fonte; n.s.: não significativo. Sublinhado pontilhado: usa ajuste "
              "do analista. Colunas por data de fechamento."] + notes)

st.markdown("**Dívida líquida / EBITDA, últimos 12 meses** (vezes)")
fig = common.figure(320)
fig.update_layout(yaxis_tickformat=",.1f")
x = [month_label(e) for e in ends]
for code in chosen:
    ltm = {m["period_end"]: m for m in common.load("metrics", code)
           if m["period_type"] == "LTM" and m["key"] == "divida_liquida_ebitda"}
    ms = [ltm.get(e) for e in ends]
    y = [float(m["value"]) if m and m["value"] is not None else None for m in ms]
    text = [common.fmt(m["value"], m["unit"], m["status"]) if m else "n/d" for m in ms]
    common.line(fig, x, y, text, short(names[code]), common.SERIES[slots[code]])
common.chart(fig)
st.caption("Pontos ausentes indicam dado indisponível; o motivo aparece na tabela.")
