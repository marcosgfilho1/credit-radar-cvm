"""Página Empresa: números-chave com origem, evolução, indicadores, demonstrações e avisos."""

import html

import streamlit as st

from creditradar.csv_export import csv_bytes
from creditradar.finance.report import EXPORT_COLUMNS, export_rows, metrics_table, quality_rows
from creditradar.services.overrides import KEY_LABELS
from creditradar.ui import common

PERIODS = {"Trimestres": "Q", "Últimos 12 meses": "LTM", "Exercícios": "Y"}
STRIP = [("Receita líquida", "receita"), ("EBITDA", "ebitda"), ("Dívida líquida / EBITDA", "divida_liquida_ebitda"),
         ("FCL reportado", "fcl_reportado"), ("Liquidez corrente", "liquidez_corrente")]
GROUPS = [("Resultado", ["receita", "ebitda", "margem_ebitda", "lucro_liquido", "lucro_controladores"]),
          ("Caixa", ["fco", "capex", "fcl_reportado", "fcl_ajustado", "juros_pagos"]),
          ("Endividamento", ["divida_bruta", "divida_liquida", "divida_liquida_com_arrendamento", "divida_liquida_ebitda",
                             "divida_liquida_ebitda_com_arrendamento", "cobertura_juros"]),
          ("Liquidez", ["liquidez_corrente"])]
STATEMENTS = {
    "Resultado": ("flow", ["receita", "custos", "lucro_bruto", "despesas_operacionais", "equivalencia", "ebit",
                           "resultado_financeiro", "lair", "ir_csll", "lucro_continuadas", "resultado_descontinuadas",
                           "lucro_liquido", "lucro_controladores", "da_dva"]),
    "Fluxo de caixa": ("flow", ["fco", "capex", "fci", "juros_pagos_op", "juros_pagos_fin", "arrendamentos_pagos_op",
                                "arrendamentos_pagos_fin", "ffin", "variacao_caixa"]),
    "Balanço": ("BP", ["ativo_total", "ativo_circulante", "caixa", "aplicacoes_cp", "passivo_circulante",
                       "emprestimos_cp", "passivo_nao_circulante", "emprestimos_lp", "arrendamento_em_emprestimos",
                       "arrendamento_fora_emprestimos", "patrimonio_liquido"]),
}
def _scope_title(scope: str | None) -> str:
    return f"escopo {common.SCOPE_TEXT[scope]}" if scope in common.SCOPE_TEXT else ""


LEGEND = ("Valores em R$ milhões. n/d: dado ausente; amb.: ambíguo na fonte; n.s.: não significativo. "
          "Sublinhado pontilhado: o número usa um ajuste do analista. Passe o mouse sobre a célula para ver o motivo.")

code = common.selected_company()
if not code:
    st.stop()
info = common.load("company", code)
metrics = common.load("metrics", code)
doc_labels = common.load("docs", code)

st.title(info["name"])
facts_line = [f"CVM {code}", f"CNPJ {info['cnpj']}"] + ([info["sector"]] if info["sector"] else [])
st.markdown(f'<p class="cr-sub">{html.escape(", ".join(facts_line))}. Situação cadastral: '
            f"{html.escape(info['status_text'])}.</p>", unsafe_allow_html=True)
if info["status"] != "active":
    events = "; ".join(f"{e['status_raw'] or e['status']} desde {common.br_date(e['since'])}" for e in info["history"])
    st.markdown(f'<div class="cr-alerta">Registro {html.escape(info["status_text"])}. Os dados abaixo são históricos. '
                f"Histórico observado: {html.escape(events)}.</div>", unsafe_allow_html=True)
if info["financial"]:
    st.info("Instituição financeira: os indicadores de crédito não financeiro não se aplicam a esta companhia.")
    st.stop()
if not metrics:
    st.info("Ainda não há indicadores para esta companhia. Rode `creditradar sync --years 2024:2025` e volte aqui.")
    st.stop()

by = {(m["period_type"], m["period_end"], m["key"]): m for m in metrics}
ltm_ends = sorted({m["period_end"] for m in metrics if m["period_type"] == "LTM"})
usable = [e for e in ltm_ends if by[("LTM", e, "receita")]["value"] is not None]
anchor = (usable or ltm_ends)[-1]
anchor_label = by[("LTM", anchor, "receita")]["label"]

# ------------------------------------------------------------------ faixa de razão
items = []
for title, key in STRIP:
    m = by.get(("LTM", anchor, key))
    if m is None:
        continue
    if m["value"] is None:
        value = f'<p class="cr-valor cr-indisp">{common.STATUS_LONG.get(m["status"], "dado ausente")}</p>'
        source = m["reason"] or ""
    else:
        text = common.fmt(m["value"], m["unit"], m["status"])
        value = f'<p class="cr-valor">{html.escape(text)}</p>'
        source = common.origin(m["docs"], doc_labels)
    mark = '<span class="cr-marca">Ajustado pelo analista</span>' if m["adjusted"] else ""
    title = f"{title}, R$ mi" if m["unit"] == "R$ mil" else title
    items.append(f'<div class="cr-item"><div class="cr-rotulo">{html.escape(title)}</div>{value}'
                 f'<p class="cr-origem">{html.escape(source)}</p>{mark}</div>')
anchor_scope = by[("LTM", anchor, "receita")].get("scope")
scope_text = common.SCOPE_TEXT.get(anchor_scope, "escopo não informado: rode creditradar rebuild")
st.markdown(f"**Últimos 12 meses até o {anchor_label}**, demonstrações em escopo {scope_text}")
# trimestres cujo documento só traz demonstrações individuais (escopo da receita do trimestre, #028 P1.2)
quarters = sorted((m["period_end"], m["label"], m.get("scope")) for m in metrics
                  if m["period_type"] == "Q" and m["key"] == "receita")
individual = [label for _end, label, s in quarters if s == "ind"]
if individual and len(individual) == len(quarters):
    st.caption("A companhia publica apenas demonstrações individuais.")
elif individual:
    st.markdown(f'<div class="cr-alerta">Demonstrações só individuais em {html.escape(", ".join(individual))}: a '
                "companhia não publicou consolidadas nesses trimestres. Indicadores que juntam esses períodos com os "
                "consolidados ficam indisponíveis.</div>", unsafe_allow_html=True)
st.markdown(f'<section class="cr-razao" aria-label="Números-chave">{"".join(items)}</section>', unsafe_allow_html=True)
later = [e for e in ltm_ends if e > anchor]
if later:
    m = by[("LTM", later[-1], "receita")]
    st.caption(f"O {m['label']} fica fora da faixa: {m['reason'] or common.STATUS_LONG.get(m['status'], '')}.")

# ------------------------------------------------------------------ controles
left, mid, right = st.columns([3, 2, 2], vertical_alignment="bottom")
choice = left.segmented_control("Período", list(PERIODS), default="Trimestres", key="empresa_periodo") or "Trimestres"
period_type = PERIODS[choice]
# o seletor só oferece os períodos que existem no banco
available = sorted({m["period_end"] for m in metrics if m["period_type"] == period_type and m["value"] is not None})
options = list(range(1, min(12, len(available)) + 1)) or [1]
qty_key = f"empresa_qtd_{period_type}"
if st.session_state.get(qty_key) not in options:
    st.session_state.pop(qty_key, None)
last = mid.select_slider("Quantos períodos", options=options, value=min(8, options[-1]), key=qty_key,
                         disabled=len(options) == 1)
with common.session() as s:
    table = metrics_table(s, code, period_type, last)
    issues = quality_rows(s, code)
    export = export_rows(s, code)
with right:
    decimal_mark = common.csv_decimal_selector("empresa_decimal_csv")
    st.download_button("Baixar indicadores em CSV", csv_bytes(EXPORT_COLUMNS, export, decimal_mark),
                       file_name=f"creditradar_{code}.csv", mime="text/csv")

if available:
    first_label = by[(period_type, available[0], "receita")]["label"]
    last_label = by[(period_type, available[-1], "receita")]["label"]
    what = {"Q": "trimestres", "LTM": "períodos de 12 meses", "Y": "exercícios"}[period_type]
    hint = ("" if len(available) >= 12 else " Para ver mais histórico, sincronize mais anos, por exemplo "
            "`creditradar sync --years 2023:2026`.")
    extra = " O LTM começa no 4º trimestre carregado." if period_type != "Y" else ""
    st.caption(f"O banco tem {len(available)} {what} com dados ({first_label} a {last_label}).{extra}{hint}")

# ------------------------------------------------------------------ gráficos (sempre LTM; um eixo por gráfico)
chart_ends = usable[-last:] or ltm_ends[-last:]  # só datas com LTM disponível
x = [by[("LTM", e, "receita")]["label"] for e in chart_ends]
c1, c2 = st.columns(2)
with c1:
    st.markdown("**Receita e EBITDA, últimos 12 meses** (R$ milhões)")
    fig = common.figure()
    for i, (name, key) in enumerate([("Receita", "receita"), ("EBITDA", "ebitda")]):
        ms = [by.get(("LTM", e, key)) for e in chart_ends]
        y = [float(m["value"]) / 1000 if m and m["value"] is not None else None for m in ms]
        text = [common.fmt(m["value"], m["unit"], m["status"]) if m else "n/d" for m in ms]
        common.line(fig, x, y, text, name, common.SERIES[i])
    common.chart(fig)
with c2:
    st.markdown("**Dívida líquida / EBITDA, últimos 12 meses** (vezes)")
    fig = common.figure()
    fig.update_layout(showlegend=False, yaxis_tickformat=",.1f")
    ms = [by.get(("LTM", e, "divida_liquida_ebitda")) for e in chart_ends]
    y = [float(m["value"]) if m and m["value"] is not None else None for m in ms]
    text = [common.fmt(m["value"], m["unit"], m["status"]) if m else "n/d" for m in ms]
    common.line(fig, x, y, text, "DL/EBITDA", common.SERIES[0])
    common.chart(fig)
gaps = [lbl for lbl, v in zip(x, y, strict=True) if v is None]
if gaps:
    st.caption(f"Sem DL/EBITDA em {', '.join(gaps)}: veja o motivo na tabela abaixo.")

# ------------------------------------------------------------------ indicadores
st.subheader("Indicadores")
rows = {r["key"]: r for r in table["rows"]}
groups = []
for group, keys in GROUPS:
    lines = []
    for key in keys:
        r = rows.get(key)
        if r is None or all(c["text"] == "-" for c in r["cells"]):  # ex.: alavancagem não existe no trimestre
            continue
        lines.append(dict(label=r["label"], cells=[dict(
            text=c["text"], status=c["status"], adjusted=c.get("adjusted"),
            title="; ".join(x for x in (c.get("reason"), _scope_title(c.get("scope"))) if x)) for c in r["cells"]]))
    groups.append((group, lines))
header = ["Indicador"] + [p["label"] for p in table["periods"]]
st.markdown(common.table(header, groups, caption=f"{info['name']}, {table['title']}"), unsafe_allow_html=True)
common.notes([LEGEND] + table["notes"])

# ------------------------------------------------------------------ demonstrações
st.subheader("Demonstrações normalizadas")
facts = common.load("facts", code)
flow_type = "Y" if period_type == "Y" else "Q"
labels = {e: by[(flow_type, e, "receita")]["label"] for (pt, e, k) in by if pt == flow_type and k == "receita"}
for tab, (name, (kind, keys)) in zip(st.tabs(list(STATEMENTS)), STATEMENTS.items(), strict=True):
    with tab:
        ptype = flow_type if kind == "flow" else "BP"
        fx = {(f["period_end"], f["key"]): f for f in facts if f["period_type"] == ptype}
        ends = sorted({e for e, _ in fx} & set(labels) if ptype == "BP" else {e for e, _ in fx})[-last:]
        lines = []
        for key in keys:
            cells = []
            for e in ends:
                f = fx.get((e, key))
                if f is None:
                    cells.append(dict(text="-", status="missing"))
                    continue
                cells.append(dict(text=common.fmt(f["value"], "R$ mil", f["status"]), status=f["status"],
                                  adjusted=f["adjusted"], title=f["reason"] or ""))
            if any(c["text"] != "-" for c in cells):
                lines.append(dict(label=KEY_LABELS.get(key, key), cells=cells))
        header = ["Conta"] + [labels.get(e, common.br_date(e)) for e in ends]
        what = "saldos no fim de cada período" if ptype == "BP" else ("exercícios" if ptype == "Y" else "trimestres")
        st.markdown(common.table(header, [(None, lines)], caption=f"{name}, {what}, R$ milhões"), unsafe_allow_html=True)

# ------------------------------------------------------------------ qualidade
st.subheader(f"Avisos de qualidade ({len(issues)})")
if not issues:
    st.write("Nenhum aviso para esta companhia.")
for i in issues:
    when = common.br_date(i["period_end"]) if i["period_end"] else "sem data"
    level = "Atenção" if i["severity"] in ("warning", "error") else "Informação"
    st.markdown(f"- **{level}**, {when}: {html.escape(i['message'])}")
