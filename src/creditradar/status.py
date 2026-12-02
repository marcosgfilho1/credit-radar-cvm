"""Resumo do estado do banco para `creditradar status`."""

from __future__ import annotations

from collections import defaultdict

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from creditradar.catalog import describe_status, eligible_watchlist
from creditradar.config import Settings
from creditradar.db import current_revision, open_db
from creditradar.models import Company, Document, IngestionRun, RawFact, SourceFile, SourceFilePendingCompany, WatchlistEntry


def collect(settings: Settings) -> dict:
    engine = open_db(settings.db_path)
    with Session(engine) as s:
        by_status = dict(s.execute(select(Company.registration_status, func.count()).group_by(
            Company.registration_status)).all())
        snapshot = s.scalar(select(func.max(Company.catalog_snapshot_at)))
        companies = []
        eligible = {c.cvm_code for c in eligible_watchlist(s)[0]}
        listed = s.execute(select(Company, WatchlistEntry.allow_inactive).join(
            WatchlistEntry, WatchlistEntry.cvm_code == Company.cvm_code).where(WatchlistEntry.enabled.is_(True))
            .order_by(Company.cvm_code)).all()
        for c, allow in listed:
            docs = []
            for kind, n, first, last, max_v, unconfirmed in s.execute(
                select(Document.kind, func.count(), func.min(Document.reference_date), func.max(Document.reference_date),
                       func.max(Document.version), func.sum(case((Document.in_cvm_index.is_(False), 1), else_=0)))
                .where(Document.cvm_code == c.cvm_code).group_by(Document.kind)
            ):
                facts = s.scalar(select(func.count()).select_from(RawFact).join(Document).where(
                    Document.cvm_code == c.cvm_code, Document.kind == kind))
                docs.append(dict(kind=kind, documents=n, first=str(first), last=str(last), max_version=max_v,
                                 raw_facts=facts, unconfirmed_in_cvm_index=unconfirmed or 0))
            companies.append(dict(
                cvm_code=c.cvm_code, name=c.corporate_name, cnpj=c.cnpj_raw, status=c.registration_status,
                status_raw=c.registration_status_raw, status_since=str(c.status_since) if c.status_since else None,
                status_text=describe_status(c), allow_inactive=allow, synced=c.cvm_code in eligible,
                financial_entity=c.financial_entity, sector=c.sector, documents=docs,
            ))
        runs = [dict(id=r.id, started_at=r.started_at.isoformat(timespec="seconds"), status=r.status,
                     files_changed=r.files_changed, files_skipped=r.files_skipped,
                     documents_inserted=r.documents_inserted, raw_rows_inserted=r.raw_rows_inserted,
                     error_summary=r.error_summary)
                for r in s.scalars(select(IngestionRun).order_by(IngestionRun.id.desc()).limit(5))]
        pending_codes = defaultdict(list)
        pending = select(SourceFilePendingCompany.source_file_id, SourceFilePendingCompany.cvm_code).order_by(
            SourceFilePendingCompany.source_file_id, SourceFilePendingCompany.cvm_code)
        for file_id, code in s.execute(pending):
            pending_codes[file_id].append(code)
        pending_lots = []
        latest = {}
        for f in s.scalars(select(SourceFile).order_by(SourceFile.id)):
            latest[f.url] = f
            if f.lineage == "unverified":
                pending_lots.append(dict(source_file_id=f.id, file_name=f.file_name, sha256=f.sha256,
                                         pending_cvm_codes=pending_codes[f.id]))
        files = [dict(dataset=f.dataset, year=f.year, sha256=f.sha256[:12], size_bytes=f.size_bytes,
                      parse_status=f.parse_status, downloaded_at=f.downloaded_at.isoformat(timespec="seconds"),
                      etag=f.etag, error=f.error, lineage=f.lineage) for f in latest.values()]
        return dict(
            db_path=str(settings.db_path), schema_revision=current_revision(engine),
            catalog=dict(companies=sum(by_status.values()), by_status=by_status,
                         snapshot_at=snapshot.isoformat(timespec="seconds") if snapshot else None),
            watchlist=companies, totals=dict(
                documents=s.scalar(select(func.count()).select_from(Document)),
                raw_facts=s.scalar(select(func.count()).select_from(RawFact))),
            last_runs=runs, source_files=files, unverified_lots=len(pending_lots), pending_lineage=pending_lots,
        )
