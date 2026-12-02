"""Consultas de leitura dos indicadores e da qualidade, para a CLI (e depois para o painel)."""

from __future__ import annotations

import json
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from creditradar.catalog import describe_status, status_events
from creditradar.db import UserError
from creditradar.models import Company, Metric, QualityIssue

LABELS = [
    ("receita", "Receita líquida"),
    ("ebitda", "EBITDA"),
    ("margem_ebitda", "Margem EBITDA"),
    ("lucro_liquido", "Lucro líquido total"),
    ("lucro_controladores", "Lucro dos controladores"),
    ("fco", "FCO"),
    ("capex", "Capex"),
    ("fcl_reportado", "FCL reportado"),
    ("fcl_ajustado", "FCL ajustado"),
    ("juros_pagos", "Juros pagos"),
    ("divida_bruta", "Dívida bruta"),
    ("divida_liquida", "Dívida líquida"),
    ("divida_liquida_com_arrendamento", "Dívida líquida c/ arrendamento"),
    ("divida_liquida_ebitda", "Dívida líquida / EBITDA"),
    ("divida_liquida_ebitda_com_arrendamento", "DL c/ arrendamento / EBITDA"),
    ("cobertura_juros", "EBITDA / juros pagos"),
    ("liquidez_corrente", "Liquidez corrente"),
]
TITLES = {"Q": "trimestres", "LTM": "últimos 12 meses (LTM)", "Y": "exercícios"}
STATUS_TEXT = {"missing": "n/d", "ambiguous": "amb.", "not_meaningful": "n.s."}
BIOLOGICAL_NOTE = ("Obs.: o capex inclui investimento em ativo biológico não circulante, como matrizes e rebanho na "
                   "proteína animal, florestas plantadas e cana (metodologia §5.10).")


def _br(value: Decimal, decimals: int = 1) -> str:
    text = f"{value:,.{decimals}f}"
    return text.replace(",", "_").replace(".", ",").replace("_", ".")


def format_value(value: Decimal | None, unit: str, status: str) -> str:
    if value is None:
        return STATUS_TEXT.get(status, "n/d")
    if unit == "R$ mil":
        return _br(value / 1000)
    if unit == "fração":
        return _br(value * 100) + "%"
    return _br(value) + "x"


def period_label(period_type: str, end, fiscal_end) -> str:
    """Rótulo no exercício da companhia: 3T25, 1T26 (abril a março) ou o ano."""
    if period_type == "Y":
        return str(end.year)
    if fiscal_end is None:
        return end.isoformat()
    months_left = (fiscal_end.year - end.year) * 12 + fiscal_end.month - end.month
    return f"{4 - months_left // 3}T{fiscal_end.year % 100:02d}"


def period_ends(rows) -> list:
    """Datas com ao menos um indicador com valor. O seletor do painel e as tabelas usam o mesmo conjunto (#026, P2.1)."""
    with_value = sorted({m.period_end for m in rows if m.value is not None})
    return with_value or sorted({m.period_end for m in rows})


def metrics_table(session: Session, cvm_code: str, period_type: str, last: int) -> dict:
    company = session.get(Company, cvm_code.lstrip("0") or "0")
    if company is None:
        raise UserError(f"Código CVM {cvm_code} não encontrado no catálogo.")
    rows = list(session.scalars(select(Metric).where(Metric.cvm_code == company.cvm_code,
                                                     Metric.period_type == period_type)))
    if not rows:
        raise UserError(f"Sem indicadores para CVM {company.cvm_code}. Sincronize os anos desejados com "
                        "creditradar sync --years <anos> ou rode creditradar rebuild.")
    ends = period_ends(rows)[-last:]
    by = {(m.metric_key, m.period_end): m for m in rows}
    periods = [dict(end=str(e), label=period_label(period_type, e, by[("receita", e)].fiscal_year_end)) for e in ends]
    notes, table = {}, []
    for key, label in LABELS:
        cells = []
        for e in ends:
            m = by.get((key, e))
            if m is None:
                cells.append(dict(value=None, status="missing", text="-"))
                continue
            text = format_value(m.value, m.unit, m.status)
            if m.reason and m.status != "derived":
                marker = notes.setdefault(m.reason, f"[{len(notes) + 1}]")
                text = f"{text}{marker}"
            cells.append(dict(value=None if m.value is None else str(m.value), unit=m.unit, status=m.status,
                              reason=m.reason, basis=m.basis, adjusted=m.adjusted, scope=m.scope, text=text))
        table.append(dict(key=key, label=label, cells=cells))
    biological = session.scalar(select(QualityIssue.id).where(QualityIssue.cvm_code == company.cvm_code,
                                                            QualityIssue.rule_code == "capex_ativo_biologico").limit(1))
    if biological:
        marker = notes.setdefault(BIOLOGICAL_NOTE, f"[{len(notes) + 1}]")
        for row in table:
            if row["key"] == "capex":
                row["label"] = f"{row['label']} {marker}"
    if period_type == "Y":
        bases = {by[("receita", e)].basis for e in ends if ("receita", e) in by}
        if "reapresentado" in bases:
            notes.setdefault("Exercícios com base 'reapresentado' usam o comparativo da DFP seguinte (D5).", "*")
    history = [dict(status=e.registration_status, status_raw=e.registration_status_raw,
                    status_since=e.status_since, observed_at=e.observed_at) for e in status_events(session, company.cvm_code)]
    return dict(cvm_code=company.cvm_code, name=company.corporate_name, period_type=period_type,
                status=company.registration_status, status_raw=company.registration_status_raw,
                status_since=company.status_since, status_text=describe_status(company), status_history=history,
                title=TITLES[period_type], periods=periods, rows=table,
                notes=[f"{marker} {reason}" for reason, marker in notes.items()])


def quality_rows(session: Session, cvm_code: str | None = None) -> list[dict]:
    q = select(QualityIssue).order_by(QualityIssue.cvm_code, QualityIssue.period_end, QualityIssue.rule_code)
    if cvm_code:
        q = q.where(QualityIssue.cvm_code == (cvm_code.lstrip("0") or "0"))
    return [dict(cvm_code=i.cvm_code, period_end=str(i.period_end) if i.period_end else None, rule_code=i.rule_code,
                 severity=i.severity, message=i.message, details=json.loads(i.details_json) if i.details_json else None)
            for i in session.scalars(q)]


EXPORT_COLUMNS = ["cvm_code", "empresa", "period_type", "period_end", "metric_key", "value", "unit", "status", "reason",
                  "basis", "scope", "adjusted", "formula_version"]


def export_rows(session: Session, cvm_code: str, period_type: str | None = None) -> list[dict]:
    """Indicadores como linhas planas: valores em R$ mil, frações e múltiplos sem formatação."""
    company = session.get(Company, cvm_code.lstrip("0") or "0")
    if company is None:
        raise UserError(f"Código CVM {cvm_code} não encontrado no catálogo.")
    q = select(Metric).where(Metric.cvm_code == company.cvm_code).order_by(
        Metric.period_type, Metric.period_end, Metric.metric_key)
    if period_type:
        q = q.where(Metric.period_type == period_type)
    return [dict(cvm_code=m.cvm_code, empresa=company.corporate_name, period_type=m.period_type,
                 period_end=str(m.period_end), metric_key=m.metric_key, value=m.value,
                 unit=m.unit, status=m.status, reason=m.reason or "", basis=m.basis, scope=m.scope or "",
                 adjusted=int(m.adjusted),
                 formula_version=m.formula_version) for m in session.scalars(q)]

