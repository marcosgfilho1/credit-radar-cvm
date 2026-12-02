"""Página Revisões: ajustar um valor com motivo, ver o efeito nos indicadores e reverter como novo evento."""

import html
import os
from datetime import date
from decimal import Decimal

import streamlit as st

from creditradar.db import UserError
from creditradar.finance.report import LABELS
from creditradar.services import overrides as ovr
from creditradar.ui import common, data

TYPES = {"Fluxo do trimestre": "Q", "Saldo de balanço": "BP"}
METRIC_LABELS = dict(LABELS)
PERIOD_NAMES = {"Q": "trimestre", "LTM": "12 meses", "Y": "exercício"}

code = common.selected_company()
if not code:
    st.stop()
info = common.load("company", code)
st.title("Revisões")
company_name = info["name"].rstrip(".")
st.markdown(f'<p class="cr-sub">{html.escape(company_name)}. O ajuste substitui um valor no cálculo; o dado da CVM '
            "continua guardado e o ajuste pode ser revertido.</p>", unsafe_allow_html=True)

facts = common.load("facts", code)
metrics = common.load("metrics", code)
if not facts:
    st.info("Ainda não há valores calculados para esta companhia. Rode `creditradar sync` primeiro.")
    st.stop()
q_labels = {m["period_end"]: m["label"] for m in metrics if m["period_type"] == "Q" and m["key"] == "receita"}

# ------------------------------------------------------------------ resultado do último ajuste
done = st.session_state.pop("revisao_resultado", None)
if done:
    st.success(done["message"])
    if done["changes"]:
        rows = [dict(label=c["label"], cells=[dict(text=c["before"], status=c["before_status"]),
                                              dict(text=c["after"], status=c["after_status"], adjusted=c["adjusted"])])
                for c in done["changes"]]
        st.markdown(common.table(["Indicador", "Antes", "Depois"], [(None, rows)],
                                 caption="Indicadores recalculados nesta data"), unsafe_allow_html=True)
    else:
        st.caption("Nenhum indicador mudou nesta data.")


def _changes(before: dict, after: dict) -> list[dict]:
    out = []
    for (ptype, key), new in sorted(after.items()):
        old = before.get((ptype, key))
        if key not in METRIC_LABELS or old is None:
            continue
        if (old["value"], old["status"]) == (new["value"], new["status"]):
            continue
        out.append(dict(label=f"{METRIC_LABELS[key]} ({PERIOD_NAMES[ptype]})",
                        before=common.fmt(old["value"], old["unit"], old["status"]), before_status=old["status"],
                        after=common.fmt(new["value"], new["unit"], new["status"]), after_status=new["status"],
                        adjusted=new["adjusted"]))
    return out


# ------------------------------------------------------------------ novo ajuste
st.subheader("Novo ajuste")
c1, c2, c3 = st.columns([2, 2, 3])
kind = c1.radio("Tipo de valor", list(TYPES), key="revisao_tipo")
ptype = TYPES[kind]
ends = sorted({f["period_end"] for f in facts if f["period_type"] == ptype}, reverse=True)
end = c2.selectbox("Período", ends, key="revisao_periodo",
                   format_func=lambda e: f"{q_labels.get(e, '')} ({common.br_date(e)})".strip())
present = {f["key"]: f for f in facts if f["period_type"] == ptype and f["period_end"] == end}
keys = [k for k in ovr.KEY_LABELS if k in ovr.ADJUSTABLE[ptype] and k in present]
key = c3.selectbox("Conta", keys, format_func=ovr.KEY_LABELS.get, key="revisao_conta")
fact = present[key]

with common.session() as s:
    active = ovr.active_overrides(s, code).get((ptype, end, key))
    history = ovr.history(s, code)
original = next((h for h in history if h["id"] == active[1]), None) if active and fact["status"] == "override" else None
cvm_text = (common.fmt(original["original_value"] and Decimal(original["original_value"]), "R$ mil",
                       original["original_status"]) if original else common.fmt(fact["value"], "R$ mil", fact["status"]))
current_text = common.fmt(fact["value"], "R$ mil", fact["status"])
in_use = "sem ajuste"
if active:
    in_use = f"ajuste #{active[1]} aplicado" if original else f"ajuste #{active[1]} não aplicado nesta base"
items = [("Valor calculado da CVM", cvm_text, "" if original else (fact["reason"] or "")),
         ("Valor em uso no cálculo", current_text, in_use)]
st.markdown('<section class="cr-razao" style="grid-template-columns: repeat(2, minmax(0, 280px))" '
            'aria-label="Valor atual">' + "".join(
    f'<div class="cr-item"><div class="cr-rotulo">{html.escape(t)}, R$ mi</div><p class="cr-valor">{html.escape(v)}'
    f'</p><p class="cr-origem">{html.escape(n)}</p></div>' for t, v, n in items) + "</section>",
    unsafe_allow_html=True)

with st.form("novo_ajuste", clear_on_submit=False):
    f1, f2 = st.columns([1, 2])
    value_text = f1.text_input("Novo valor em R$ milhões", placeholder="1.234,5",
                               help="Formato brasileiro, sem unidades: 1.234,5 ou -12,3.")
    author = f1.text_input("Autor", value=os.environ.get("CREDITRADAR_ANALYST", ""),
                           help="Padrão: variável CREDITRADAR_ANALYST. Não é autenticação.")
    reason = f2.text_area("Motivo", placeholder="Ex.: nota 15 do ITR mostra debêntures emitidas após a data-base.",
                          help="Obrigatório, ao menos 10 caracteres.")
    source = f2.text_input("Referência (opcional)", placeholder="Ex.: ITR 3T25, nota 15")
    submitted = st.form_submit_button("Registrar ajuste", type="primary")
if submitted:
    try:
        new_value = ovr.parse_br_decimal(value_text) * 1000
        with common.session() as s, s.begin():
            before = data.snapshot(s, code, end)
            o = ovr.create_override(s, cvm_code=code, period_type=ptype, period_end=end, key=key, new_value=new_value,
                                    reason=reason, author=author, source_reference=source)
            oid = o.id
            after = data.snapshot(s, code, end)
    except UserError as exc:
        st.error(str(exc))
    else:
        common.clear_cache()
        st.session_state["revisao_resultado"] = dict(
            message=f"Ajuste #{oid} registrado: {ovr.KEY_LABELS[key]} passa a {common.fmt(new_value, 'R$ mil', 'override')} "
                    "R$ mi. Indicadores recalculados.", changes=_changes(before, after))
        st.rerun()

# ------------------------------------------------------------------ trilha de auditoria
st.subheader("Trilha de auditoria")
if not history:
    st.write("Nenhum ajuste registrado para esta companhia.")
else:
    rows = []
    for h in history:
        orig = common.fmt(h["original_value"] and Decimal(h["original_value"]), "R$ mil", h["original_status"])
        state = "ativo" if h["active"] else f"revertido em {common.br_date(h['reverted_at'])} por {h['reverted_by']}: " \
                                            f"{h['revert_reason']}"
        rows.append({"Ajuste": f"#{h['id']}", "Período": common.br_date(h["period_end"]), "Conta": h["label"],
                     "Base": {"con": "Consolidada", "ind": "Individual"}.get(h["scope"], "Pendente"),
                     "CVM (R$ mi)": orig, "Ajuste (R$ mi)": common.fmt(Decimal(h["new_value"]), "R$ mil", "override"),
                     "Autor": h["author"], "Em": common.br_date(h["created_at"]), "Motivo": h["reason"],
                     "Referência": h["source_reference"] or "", "Situação": state})
    st.dataframe(rows, hide_index=True)

    actives = [h for h in history if h["active"]]
    if actives:
        st.markdown("**Reverter um ajuste**")
        with st.form("reverter"):
            r1, r2 = st.columns([1, 2])
            target = r1.selectbox("Ajuste", [h["id"] for h in actives], format_func=lambda i: next(
                f"#{h['id']} {h['label']} em {common.br_date(h['period_end'])}" for h in actives if h["id"] == i))
            rev_author = r1.text_input("Autor da reversão", value=os.environ.get("CREDITRADAR_ANALYST", ""))
            rev_reason = r2.text_area("Motivo da reversão", placeholder="Ex.: valor original confirmado na nota.")
            reverted = st.form_submit_button("Reverter ajuste")
        if reverted:
            try:
                target_end = date.fromisoformat(next(h["period_end"] for h in actives if h["id"] == target))
                with common.session() as s, s.begin():
                    before = data.snapshot(s, code, target_end)
                    ovr.revert_override(s, target, reason=rev_reason, author=rev_author)
                    after = data.snapshot(s, code, target_end)
            except UserError as exc:
                st.error(str(exc))
            else:
                common.clear_cache()
                st.session_state["revisao_resultado"] = dict(
                    message=f"Ajuste #{target} revertido. O cálculo voltou a usar o valor da CVM.",
                    changes=_changes(before, after))
                st.rerun()
