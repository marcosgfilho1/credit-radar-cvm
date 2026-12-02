"""Consultas do painel. Funções puras sobre uma sessão: o Streamlit fica em `common.py`."""

from __future__ import annotations

import json
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from creditradar.catalog import describe_status, status_events
from creditradar.finance.report import period_label
from creditradar.models import (
    Company,
    Document,
    Metric,
    NormalizedFact,
    PublishedDocument,
    SourceFile,
    WatchlistEntry,
)

STATUS_PT = {"active": "ativa", "cancelled": "cancelada", "suspended": "suspensa", "unknown": "não informada"}


def _cnpj(digits: str) -> str:
    d = (digits or "").zfill(14)
    return f"{d[:2]}.{d[2:5]}.{d[5:8]}/{d[8:12]}-{d[12:]}"


def companies(session: Session) -> list[dict]:
    """Companhias da watchlist, com o número de indicadores calculados."""
    counts = dict(session.execute(select(Metric.cvm_code, func.count()).group_by(Metric.cvm_code)).all())
    rows = session.scalars(select(Company).join(WatchlistEntry, WatchlistEntry.cvm_code == Company.cvm_code)
                           .where(WatchlistEntry.enabled.is_(True)).order_by(Company.corporate_name))
    return [dict(cvm_code=c.cvm_code, name=c.corporate_name, cnpj=_cnpj(c.cnpj), metrics=counts.get(c.cvm_code, 0),
                 label=f"{c.corporate_name} (CVM {c.cvm_code}, CNPJ {_cnpj(c.cnpj)})") for c in rows]


def company(session: Session, cvm_code: str) -> dict | None:
    c = session.get(Company, cvm_code)
    if c is None:
        return None
    history = [dict(status=STATUS_PT.get(e.registration_status, e.registration_status),
                    status_raw=e.registration_status_raw, since=e.status_since, observed_at=e.observed_at.date())
               for e in status_events(session, c.cvm_code)]
    return dict(cvm_code=c.cvm_code, name=c.corporate_name, trade_name=c.trade_name, cnpj=_cnpj(c.cnpj),
                sector=c.sector, financial=c.financial_entity, status=c.registration_status,
                status_text=describe_status(c), history=history)


def doc_labels(session: Session, cvm_code: str) -> dict[int, dict]:
    """{id do documento: tipo, data-base, versão e recebimento} para mostrar a origem de cada número."""
    out = {}
    for d in session.scalars(select(Document).where(Document.cvm_code == cvm_code)):
        out[d.id] = dict(kind=d.kind, reference_date=d.reference_date, version=d.version, received_at=d.received_at,
                         text=f"{d.kind} {d.reference_date:%d/%m/%Y} v{d.version}")
    return out


def metric_rows(session: Session, cvm_code: str) -> list[dict]:
    rows = []
    for m in session.scalars(select(Metric).where(Metric.cvm_code == cvm_code)):
        rows.append(dict(period_type=m.period_type, period_end=m.period_end, key=m.metric_key, value=m.value,
                         unit=m.unit, status=m.status, reason=m.reason, basis=m.basis, adjusted=m.adjusted,
                         scope=m.scope,
                         label=period_label(m.period_type, m.period_end, m.fiscal_year_end),
                         docs=json.loads(m.dependencies_json or "[]")))
    return rows


def fact_rows(session: Session, cvm_code: str) -> list[dict]:
    return [dict(period_type=n.period_type, period_end=n.period_end, key=n.key, value=n.value, status=n.status,
                 reason=n.reason, adjusted=n.adjusted, basis=n.basis, docs=json.loads(n.lineage_json or "[]"))
            for n in session.scalars(select(NormalizedFact).where(NormalizedFact.cvm_code == cvm_code))]


def snapshot(session: Session, cvm_code: str, end: date) -> dict[tuple[str, str], dict]:
    """Indicadores de uma data, para comparar antes e depois de um ajuste."""
    q = select(Metric).where(Metric.cvm_code == cvm_code, Metric.period_end == end)
    return {(m.period_type, m.metric_key): dict(value=m.value, unit=m.unit, status=m.status, adjusted=m.adjusted)
            for m in session.scalars(q)}


def published_documents(session: Session, cvm_code: str) -> list[dict]:
    """Documentos que sustentam os cálculos e o lote (hash) de onde vêm as linhas."""
    q = (select(Document, SourceFile).join(PublishedDocument, PublishedDocument.document_id == Document.id)
         .join(SourceFile, SourceFile.id == PublishedDocument.source_file_id).where(Document.cvm_code == cvm_code)
         .order_by(Document.reference_date.desc(), Document.kind))
    return [dict(kind=d.kind, reference_date=d.reference_date, version=d.version, received_at=d.received_at,
                 file_name=sf.file_name, sha256=sf.sha256[:12], downloaded_at=sf.downloaded_at)
            for d, sf in session.execute(q)]
