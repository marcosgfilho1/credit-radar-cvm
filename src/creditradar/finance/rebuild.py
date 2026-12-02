"""Recalcula fatos normalizados, indicadores e qualidade a partir de `raw_facts`. Determinístico e idempotente:
as tabelas derivadas de cada companhia são substituídas; os dados brutos nunca são alterados."""

from __future__ import annotations

import json
from dataclasses import dataclass

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from creditradar.catalog import now, watchlist
from creditradar.db import UserError
from creditradar.finance.engine import FORMULA_VERSION, Row, build
from creditradar.models import (
    Company,
    Document,
    Metric,
    NormalizedFact,
    PublishedDocument,
    QualityIssue,
    RawFact,
    RawFactSource,
    SourceFile,
    SourceFileCoverage,
)


@dataclass
class RebuildStats:
    cvm_code: str
    name: str
    metrics: int
    issues: int
    periods: int


def _rows(session: Session, cvm_code: str) -> list[Row]:
    q = select(Document.id, Document.kind, Document.reference_date, Document.version, RawFact.statement, RawFact.scope,
               RawFact.period_start, RawFact.period_end, RawFact.account_code, RawFact.account_description,
               RawFact.value_brl_thousand).select_from(PublishedDocument).join(Document).join(
        RawFact, RawFact.document_id == Document.id).join(RawFactSource, RawFactSource.raw_fact_id == RawFact.id).where(
        Document.cvm_code == cvm_code, Document.in_cvm_index.is_(True),
        RawFactSource.source_file_id == PublishedDocument.source_file_id)
    return [Row(*r) for r in session.execute(q)]


def rebuild_company(session: Session, company: Company) -> RebuildStats:
    from creditradar.services.overrides import active_overrides

    result = build(_rows(session, company.cvm_code), financial=company.financial_entity,
                   overrides=active_overrides(session, company.cvm_code))
    # Antes da 0007 dois hashes cobertos não identificavam qual foi reaplicado por último.
    legacy = select(SourceFile.dataset, SourceFile.year).join(SourceFileCoverage).where(
        SourceFileCoverage.cvm_code == company.cvm_code).group_by(SourceFile.dataset, SourceFile.year).having(
        func.count(SourceFile.id) > 1, func.max(SourceFileCoverage.current) == 0)
    for dataset, year in session.execute(legacy):
        result.issues.append(dict(period_end=None, rule_code="lote_vigente_pendente", severity="warning",
                                  message=f"{dataset} {year}: confirme o lote no índice com creditradar sync --years {year}"))
    for model in (NormalizedFact, Metric, QualityIssue):
        session.execute(delete(model).where(model.cvm_code == company.cvm_code))
    stamp = now()
    session.add_all(NormalizedFact(
        cvm_code=company.cvm_code, period_type=n["period_type"], period_start=n["period_start"],
        period_end=n["period_end"], key=n["key"], value=n["value"], status=n["status"], reason=n["reason"],
        basis=n["basis"], adjusted=n["adjusted"], scope=n["scope"], lineage_json=json.dumps(n["documents"]),
        calculation_version=FORMULA_VERSION,
        created_at=stamp) for n in result.normalized)
    session.add_all(Metric(
        cvm_code=company.cvm_code, period_type=m["period_type"], period_end=m["period_end"], metric_key=m["metric_key"],
        fiscal_year_end=m["fiscal_year_end"], value=m["value"], unit=m["unit"], status=m["status"], reason=m["reason"],
        basis=m["basis"], adjusted=m["adjusted"], scope=m["scope"],
        formula_version=m["formula_version"], dependencies_json=json.dumps(m["dependencies"]), calculated_at=stamp)
        for m in result.metrics)
    session.add_all(QualityIssue(
        cvm_code=company.cvm_code, period_end=i["period_end"], rule_code=i["rule_code"], severity=i["severity"],
        message=i["message"], details_json=json.dumps(i.get("details"), ensure_ascii=False) if i.get("details") else None,
        created_at=stamp) for i in result.issues)
    periods = len({(m["period_type"], m["period_end"]) for m in result.metrics})
    return RebuildStats(company.cvm_code, company.corporate_name, len(result.metrics), len(result.issues), periods)


def rebuild(session: Session, cvm_code: str | None = None) -> list[RebuildStats]:
    if cvm_code:
        company = session.get(Company, cvm_code.lstrip("0") or "0")
        if company is None:
            raise UserError(f"Código CVM {cvm_code} não encontrado no catálogo.")
        companies = [company]
    else:
        companies = watchlist(session)
    return [rebuild_company(session, c) for c in companies]
