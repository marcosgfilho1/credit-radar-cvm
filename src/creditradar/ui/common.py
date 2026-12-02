"""Peças compartilhadas do painel: banco, cache de leitura, formatação, tabelas e gráficos."""

from __future__ import annotations

import html
import os
from datetime import date
from decimal import Decimal
from pathlib import Path

import plotly.graph_objects as go
import streamlit as st
from sqlalchemy.orm import Session

from creditradar.config import Settings
from creditradar.csv_export import DEFAULT_DECIMAL, DELIMITERS
from creditradar.db import UserError, open_db
from creditradar.finance.report import format_value
from creditradar.ui import data


def csv_decimal_selector(widget_key: str) -> str:
    # A preferência da sessão sobrevive à remoção do widget quando o usuário troca de página.
    st.session_state.setdefault(widget_key, st.session_state.get("csv_decimal", DEFAULT_DECIMAL))
    mark = st.radio("Separador decimal do CSV", list(DELIMITERS), key=widget_key, horizontal=True,
                    format_func={",": "Vírgula (2,3)", ".": "Ponto (2.3)"}.get)
    st.session_state["csv_decimal"] = mark
    st.caption(f"Separador de colunas no CSV: {'ponto e vírgula (;)' if DELIMITERS[mark] == ';' else 'vírgula (,)'}")
    return mark

# Tokens de docs/design_painel.md
PAPEL, TINTA, GRAFITE, PAUTA, VERDE, LAPIS = "#F4F6F1", "#17212E", "#4A5563", "#C8D2C5", "#1D5C47", "#8A4A12"
GRADE = "#DCE3D8"
SERIES = ["#1d8a5c", "#3a64c8", "#c2621b"]  # validadas para até 3 séries; ver docs/design_painel.md
FONT = "Libre Franklin, Helvetica Neue, Arial, sans-serif"
SCOPE_TEXT = {"con": "consolidado", "ind": "individual", "misto": "consolidado e individual misturados"}
STATUS_LONG = {"missing": "dado ausente", "ambiguous": "ambíguo na fonte", "not_meaningful": "não significativo"}

CSS = f"""
<style>
:root {{ --cr-tinta: {TINTA}; --cr-grafite: {GRAFITE}; --cr-pauta: {PAUTA}; --cr-verde: {VERDE}; --cr-lapis: {LAPIS}; }}
.stApp, .stApp p, .stApp li, .stApp td, .stApp th {{ font-variant-numeric: tabular-nums lining-nums; }}
.stApp :focus-visible {{ outline: 2px solid var(--cr-verde) !important; outline-offset: 2px; }}
.block-container {{ max-width: 1180px; padding-top: 2.2rem; }}
h1 {{ letter-spacing: -0.01em; }}
.stApp .cr-sub {{ color: var(--cr-grafite); margin: -0.4rem 0 1.4rem; font-size: 0.95rem; line-height: 1.5; }}
.stApp .cr-alerta {{ border-left: 4px solid var(--cr-lapis); padding: 0.5rem 0.9rem; margin: 0 0 1.2rem; background: #FBF4EC; }}
.stApp .cr-razao {{ display: grid; grid-template-columns: repeat(5, minmax(0, 1fr));
  border-top: 2px solid var(--cr-tinta); border-bottom: 1px solid var(--cr-pauta); margin: 0.4rem 0 2rem; }}
.stApp .cr-item {{ padding: 0.9rem 1.1rem 1rem; border-left: 1px solid var(--cr-pauta); }}
.stApp .cr-item:first-child {{ border-left: 0; padding-left: 0; }}
@media (max-width: 900px) {{ .stApp .cr-razao {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
  .stApp .cr-item {{ border-left: 0; padding-left: 0; border-bottom: 1px solid var(--cr-pauta); }} }}
.stApp .cr-rotulo {{ font-size: 0.9rem; font-weight: 500; color: var(--cr-grafite); margin: 0 0 0.35rem; }}
.stApp .cr-valor {{ font-size: 1.85rem; font-weight: 600; line-height: 1.1; margin: 0; color: var(--cr-tinta);
  white-space: nowrap; }}
.stApp .cr-valor small {{ font-size: 0.85rem; font-weight: 500; color: var(--cr-grafite); margin-left: 0.25rem; }}
.stApp .cr-valor.cr-indisp {{ font-size: 1.25rem; font-weight: 500; color: var(--cr-grafite); }}
.stApp .cr-origem {{ font-size: 0.8rem; color: var(--cr-grafite); margin: 0.45rem 0 0; line-height: 1.4; }}
.stApp .cr-marca {{ display: inline-block; font-size: 0.78rem; color: var(--cr-lapis); border-bottom: 2px dotted var(--cr-lapis);
  margin-top: 0.35rem; }}
.stApp .cr-tabela {{ width: 100%; border-collapse: collapse; font-size: 0.9rem; margin: 0.2rem 0 0.6rem; }}
.stApp .cr-tabela caption {{ text-align: left; color: var(--cr-grafite); font-size: 0.85rem; padding-bottom: 0.4rem; }}
.stApp .cr-tabela th, .stApp .cr-tabela td {{ padding: 0.38rem 0.6rem; border-bottom: 1px solid var(--cr-pauta); }}
.stApp .cr-tabela thead th {{ border-bottom: 2px solid var(--cr-tinta); font-weight: 600; text-align: right;
  white-space: nowrap; }}
.stApp .cr-tabela thead th:first-child, .stApp .cr-tabela tbody th {{ text-align: left; font-weight: 500; }}
.stApp .cr-tabela td {{ text-align: right; white-space: nowrap; }}
.stApp .cr-tabela tr.cr-grupo th {{ padding-top: 0.9rem; font-weight: 600; border-bottom: 1px solid var(--cr-tinta); }}
.stApp .cr-tabela td.cr-nd {{ color: var(--cr-grafite); }}
.stApp .cr-tabela td.cr-aj {{ color: var(--cr-lapis); }}
.stApp .cr-tabela td.cr-aj span {{ border-bottom: 2px dotted var(--cr-lapis); }}
.stApp .cr-notas {{ font-size: 0.82rem; color: var(--cr-grafite); line-height: 1.5; margin: 0 0 1.6rem; }}
.stApp .cr-notas p {{ margin: 0.15rem 0; }}
.stApp .cr-scroll {{ overflow-x: auto; }}
</style>
"""


def inject_css() -> None:
    st.markdown(CSS, unsafe_allow_html=True)


# ------------------------------------------------------------------ banco e cache


def db_path() -> Path:
    return Settings.from_env().db_path


def _token() -> int:
    """Muda a cada escrita no banco (sync, rebuild ou ajuste feito pela CLI): invalida o cache de leitura."""
    try:
        return os.stat(db_path()).st_mtime_ns
    except FileNotFoundError:
        return 0


def session() -> Session:
    return Session(open_db(db_path()))


def require_db() -> None:
    try:
        open_db(db_path())
    except UserError as exc:
        st.error(str(exc))
        st.caption("Execute na pasta do projeto com o ambiente Python ativo. Depois, atualize esta página.")
        st.code("creditradar init-db", language="powershell")
        st.stop()


@st.cache_data(show_spinner=False)
def _load(kind: str, cvm_code: str | None, db: str, token: int):
    with session() as s:
        if kind == "companies":
            return data.companies(s)
        if kind == "company":
            return data.company(s, cvm_code)
        if kind == "metrics":
            return data.metric_rows(s, cvm_code)
        if kind == "facts":
            return data.fact_rows(s, cvm_code)
        if kind == "docs":
            return data.doc_labels(s, cvm_code)
        raise ValueError(kind)


def load(kind: str, cvm_code: str | None = None):
    return _load(kind, cvm_code, str(db_path()), _token())


def clear_cache() -> None:
    st.cache_data.clear()


# ------------------------------------------------------------------ formatação


def fmt(value: Decimal | None, unit: str, status: str) -> str:
    return format_value(value, unit, status)


def br_date(d) -> str:
    if d is None or d == "":
        return ""
    if isinstance(d, str):
        d = date.fromisoformat(d[:10])
    return f"{d:%d/%m/%Y}"


def origin(docs: list[int], labels: dict[int, dict]) -> str:
    """Documento mais recente de que o número depende, ex.: ITR 30/09/2025 v1."""
    known = [labels[d] for d in docs if d in labels]
    if not known:
        return "sem documento de origem"
    last = max(known, key=lambda d: (d["reference_date"], d["kind"] == "DFP", d["version"]))
    extra = f" e mais {len(known) - 1}" if len(known) > 1 else ""
    return f"{last['text']}{extra}"


def selected_company() -> str | None:
    return st.session_state.get("empresa")


# ------------------------------------------------------------------ tabelas


def table(header: list[str], groups: list[tuple[str | None, list[dict]]], caption: str | None = None) -> str:
    """Tabela HTML acessível. Cada linha: {label, cells: [{text, status, adjusted, title}]}."""
    out = ['<div class="cr-scroll"><table class="cr-tabela">']
    if caption:
        out.append(f"<caption>{html.escape(caption)}</caption>")
    out.append("<thead><tr>" + "".join(f'<th scope="col">{html.escape(h)}</th>' for h in header) + "</tr></thead><tbody>")
    for group, rows in groups:
        if group:
            out.append(f'<tr class="cr-grupo"><th scope="rowgroup" colspan="{len(header)}">{html.escape(group)}</th></tr>')
        for row in rows:
            out.append(f'<tr><th scope="row">{html.escape(row["label"])}</th>')
            for c in row["cells"]:
                cls = "cr-aj" if c.get("adjusted") else "cr-nd" if c.get("status") in STATUS_LONG else ""
                title = f' title="{html.escape(c["title"])}"' if c.get("title") else ""
                out.append(f'<td class="{cls}"{title}><span>{html.escape(c["text"])}</span></td>')
            out.append("</tr>")
    out.append("</tbody></table></div>")
    return "".join(out)


def notes(lines: list[str]) -> None:
    if lines:
        st.markdown('<div class="cr-notas">' + "".join(f"<p>{html.escape(n)}</p>" for n in lines) + "</div>",
                    unsafe_allow_html=True)


# ------------------------------------------------------------------ gráficos


def figure(height: int = 300) -> go.Figure:
    fig = go.Figure()
    fig.update_layout(
        height=height, margin=dict(l=64, r=96, t=36, b=36), separators=",.", hovermode="x unified",
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        font=dict(family=FONT, color=TINTA, size=13), showlegend=True,
        legend=dict(orientation="h", x=0, y=1.12, xanchor="left", font=dict(color=GRAFITE)),
        hoverlabel=dict(bgcolor="#FFFFFF", bordercolor=PAUTA, font=dict(family=FONT, color=TINTA)),
        xaxis=dict(showgrid=False, linecolor=PAUTA, tickfont=dict(color=GRAFITE), type="category", tickangle=0),
        yaxis=dict(gridcolor=GRADE, zerolinecolor=PAUTA, tickfont=dict(color=GRAFITE), rangemode="tozero", tickformat=",.0f"),
    )
    return fig


def line(fig: go.Figure, x: list[str], y: list, text: list[str], name: str, color: str) -> None:
    """Linha de 2px, marcadores de 8px e rótulo direto no último ponto com valor."""
    fig.add_trace(go.Scatter(x=x, y=y, name=name, mode="lines+markers", line=dict(color=color, width=2),
                             marker=dict(size=8, color=color, line=dict(color=PAPEL, width=2)),
                             customdata=text, hovertemplate="%{customdata}<extra>" + html.escape(name) + "</extra>",
                             connectgaps=False))
    last = max((i for i, v in enumerate(y) if v is not None), default=None)
    if last is not None:
        fig.add_annotation(x=x[last], y=y[last], text=html.escape(name), showarrow=False, xanchor="left", xshift=10,
                           font=dict(color=TINTA, size=12))


def chart(fig: go.Figure) -> None:
    st.plotly_chart(fig, theme=None, config=dict(displaylogo=False, modeBarButtonsToRemove=["select2d", "lasso2d"]))
