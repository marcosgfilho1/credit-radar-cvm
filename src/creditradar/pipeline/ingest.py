"""Sincronização com a CVM: cadastro, DFP e ITR para as companhias da watchlist.

Cada arquivo é processado numa transação própria. Uma falha desfaz só aquele arquivo, mantém o banco como estava
e preserva no cache a última cópia boa. Reexecutar sem mudança não grava nada.
"""

from __future__ import annotations

import json
import os
import zipfile
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from creditradar.catalog import applied_catalog_source, catalog_size, eligible_watchlist, load_catalog, now, watchlist
from creditradar.config import Settings
from creditradar.db import UserError, init_db, open_db
from creditradar.models import (
    Company,
    Document,
    IngestionRun,
    PublishedDocument,
    RawFact,
    RawFactSource,
    SourceFile,
    SourceFileCoverage,
    SourceFilePendingCompany,
)
from creditradar.sources.cvm import (
    CvmClient,
    DocumentRow,
    DownloadError,
    Fetched,
    FinancialArchive,
    NotPublished,
    Previous,
    Resource,
    SourceFormatError,
    read_cadastro,
)

BATCH = 2000
CONFIRMED = ("processado", "sem mudanças")


@dataclass
class FileReport:
    resource: str
    outcome: str  # processado | sem mudanças | não publicado | ignorado | erro | planejado
    detail: str = ""
    documents: int = 0
    raw_rows: int = 0


@dataclass
class SyncReport:
    run_id: int | None
    status: str
    db_path: str
    years: list[int]
    companies: list[str]
    files: list[FileReport] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    started_at: str = ""
    seconds: float = 0.0

    @property
    def documents(self) -> int:
        return sum(f.documents for f in self.files)

    @property
    def raw_rows(self) -> int:
        return sum(f.raw_rows for f in self.files)

    def to_dict(self) -> dict:
        data = asdict(self)
        data.update(documents=self.documents, raw_rows=self.raw_rows)
        return data


# ------------------------------------------------------------------ trava

@contextmanager
def sync_lock(db_path: Path) -> Iterator[None]:
    """Impede duas sincronizações sobre o mesmo banco SQLite."""
    lock = Path(str(db_path) + ".lock")
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as exc:
        raise UserError(
            f"Outra sincronização está usando {db_path} (trava {lock.name}). "
            "Se nenhuma estiver rodando, apague esse arquivo e tente de novo."
        ) from exc
    try:
        os.write(fd, f"pid={os.getpid()} desde={now().isoformat()}".encode())
        os.close(fd)
        yield
    finally:
        lock.unlink(missing_ok=True)


# ------------------------------------------------------------------ arquivos de origem

def resources_for(years: list[int]) -> list[Resource]:
    return [Resource("CAD")] + [Resource(kind, y) for y in years for kind in ("ITR", "DFP")]


def plausibly_unpublished(res: Resource, today: date) -> bool:
    """404 só é aceitável para entregas que podem ainda não existir: ITR do ano corrente e DFP do ano anterior
    em diante. Cadastro e lotes históricos ausentes indicam problema na fonte."""
    if res.dataset == "ITR":
        return res.year >= today.year
    if res.dataset == "DFP":
        return res.year >= today.year - 1
    return False


def _previous(session: Session, url: str, cached_sha: str | None) -> Previous | None:
    """Validadores do conteúdo do cache, apenas se ele foi processado com sucesso e veio do servidor."""
    if not cached_sha:
        return None
    sf = session.scalars(select(SourceFile).where(
        SourceFile.url == url, SourceFile.sha256 == cached_sha, SourceFile.parse_status == "processed")).first()
    return Previous(sf.sha256, sf.etag, sf.last_modified) if sf else None


def _source_file(session: Session, fetched: Fetched) -> SourceFile:
    sf = session.scalars(select(SourceFile).where(
        SourceFile.url == fetched.url, SourceFile.sha256 == fetched.sha256)).first()
    if sf is not None:
        if fetched.etag:  # só validadores confirmados pelo servidor para estes bytes
            sf.etag, sf.last_modified = fetched.etag, fetched.last_modified
        return sf
    sf = SourceFile(
        dataset=fetched.resource.dataset, year=fetched.resource.year, url=fetched.url,
        file_name=fetched.resource.file_name, etag=fetched.etag, last_modified=fetched.last_modified,
        sha256=fetched.sha256, size_bytes=fetched.size_bytes, downloaded_at=now(), parse_status="pending",
    )
    session.add(sf)
    session.flush()
    return sf


def _mark_failed(engine, fetched: Fetched, exc: Exception) -> None:
    with Session(engine) as session, session.begin():
        sf = _source_file(session, fetched)
        if sf.parse_status != "processed":
            sf.parse_status = "failed"
        sf.error = str(exc)[:1000]


def ensure_catalog(settings: Settings, *, offline: bool = False, client: CvmClient | None = None) -> str:
    """Carrega o cadastro se o banco ainda não tem companhias. Usado por `companies add` num banco novo."""
    engine = open_db(settings.db_path)
    with Session(engine) as session:
        if catalog_size(session):
            return "catálogo já carregado"
    own = client is None
    client = client or CvmClient(settings)
    fetched = None
    try:
        fetched = client.fetch(Resource("CAD"), offline=offline)
        result = read_cadastro(fetched.path)
        with Session(engine) as session, session.begin():
            sf = _source_file(session, fetched)
            stats = load_catalog(session, result, sf)
            sf.parse_status, sf.processed_at, sf.error = "processed", now(), None
        client.promote(fetched)
    except (DownloadError, NotPublished, SourceFormatError) as exc:
        if fetched is not None:
            client.discard(fetched)
        raise UserError(f"Não foi possível carregar o cadastro da CVM: {exc}") from exc
    finally:
        if own:
            client.close()
    return f"cadastro carregado: {stats.inserted} companhias"


# ------------------------------------------------------------------ documentos e fatos

def _count(session: Session, model) -> int:
    return session.scalar(select(func.count()).select_from(model)) or 0


def _ingest_financial(session: Session, fetched: Fetched, sf: SourceFile, run_id: int,
                      companies: dict[str, Company], warnings: list[str]) -> tuple[int, int, set[str]]:
    """Grava documentos e fatos das companhias pedidas. Devolve (documentos novos, linhas novas, códigos cobertos)."""
    archive = FinancialArchive(fetched.path, fetched.resource.dataset, fetched.resource.year)
    label = str(fetched.resource)
    codes = set(companies)
    docs_before, facts_before = _count(session, Document), _count(session, RawFact)
    docs: dict[tuple, Document] = {
        (d.cvm_code, d.reference_date, d.version): d
        for d in session.scalars(select(Document).where(Document.kind == archive.kind, Document.cvm_code.in_(codes)))
    }
    pre_existing = {d.id for d in docs.values()}
    linked_before = set(session.scalars(select(RawFact.document_id).join(RawFactSource).where(
        RawFactSource.source_file_id == sf.id, RawFact.document_id.in_(pre_existing)).distinct())) if pre_existing else set()

    touched: set[int] = set()  # documentos presentes neste arquivo (o lote anual só traz entregas do seu ano)

    def get_doc(code: str, ref, version: int, raw_code: str, row: DocumentRow | None = None) -> int:
        doc = docs.get((code, ref, version))
        if doc is None:
            doc = Document(
                cvm_code=code, cvm_code_raw=raw_code, kind=archive.kind, reference_date=ref, version=version,
                received_at=row.received_at if row else None, cvm_document_id=row.cvm_document_id if row else None,
                category=row.category if row else None, link=row.link if row else None,
                in_cvm_index=row is not None, first_source_file_id=sf.id, first_ingestion_run_id=run_id,
                created_at=now(),
            )
            session.add(doc)
            session.flush()
            docs[(code, ref, version)] = doc
            if row is None:
                warnings.append(f"{label}: CVM {code} tem linhas de {ref} v{version} sem entrada no índice da CVM; "
                                "documento marcado como não confirmado")
        elif row is not None and not doc.in_cvm_index:
            doc.received_at, doc.cvm_document_id = row.received_at, row.cvm_document_id
            doc.category, doc.link, doc.in_cvm_index = row.category, row.link, True
            warnings.append(f"{label}: CVM {code} {ref} v{version} confirmado no índice da CVM "
                            f"(ID {row.cvm_document_id}, entrega {row.received_at})")
        elif row is not None and (doc.cvm_document_id, doc.received_at) != (row.cvm_document_id, row.received_at):
            warnings.append(f"{label}: CVM {code} {ref} v{version} com ID ou data de entrega diferente no índice "
                            f"({doc.cvm_document_id}/{doc.received_at} x {row.cvm_document_id}/{row.received_at}); "
                            "mantido o registro original")
        if doc.cvm_code_raw is None:
            doc.cvm_code_raw = raw_code
        touched.add(doc.id)
        return doc.id

    indexed: dict[tuple, Document] = {}
    mismatched: set[str] = set()
    for row in archive.documents(codes):
        if row.cnpj != companies[row.cvm_code].cnpj:
            mismatched.add(row.cvm_code)
            continue
        get_doc(row.cvm_code, row.reference_date, row.version, row.cvm_code_raw, row)
        key = (row.cvm_code, row.reference_date)
        if key not in indexed or row.version > indexed[key].version:
            indexed[key] = docs[(*key, row.version)]

    keys: dict[int, set[tuple]] = defaultdict(set)
    batch: list[dict] = []
    for fact in archive.facts(codes):
        if fact.cnpj != companies[fact.cvm_code].cnpj:
            mismatched.add(fact.cvm_code)
            continue
        doc_id = get_doc(fact.cvm_code, fact.reference_date, fact.version, fact.cvm_code_raw)
        keys[doc_id].add((fact.statement, fact.scope, fact.source_row_key))
        batch.append(dict(
            document_id=doc_id, statement=fact.statement, scope=fact.scope, group_label=fact.group_label,
            currency=fact.currency, scale=fact.scale, exercise_order=fact.exercise_order,
            period_start=fact.period_start, period_end=fact.period_end, account_code=fact.account_code,
            account_description=fact.account_description, fixed_account=fact.fixed_account,
            raw_value=fact.raw_value, value_brl_thousand=fact.value_brl_thousand,
            source_row_key=fact.source_row_key, source_file_id=sf.id, ingestion_run_id=run_id,
        ))
        if len(batch) >= BATCH:
            session.execute(sqlite_insert(RawFact).on_conflict_do_nothing(), batch)
            batch.clear()
    if batch:
        session.execute(sqlite_insert(RawFact).on_conflict_do_nothing(), batch)

    # Liga cada linha a este arquivo, inclusive as que já existiam: o lote fica reconstruível.
    links = []
    for doc_id, wanted in keys.items():
        for fact_id, statement, scope, row_key in session.execute(select(
                RawFact.id, RawFact.statement, RawFact.scope, RawFact.source_row_key).where(RawFact.document_id == doc_id)):
            if (statement, scope, row_key) in wanted:
                links.append(dict(raw_fact_id=fact_id, source_file_id=sf.id))
    for i in range(0, len(links), BATCH):
        session.execute(sqlite_insert(RawFactSource).on_conflict_do_nothing(), links[i:i + BATCH])

    # Documento já conhecido cujo conteúdo neste arquivo difere do lote anterior: republicação na mesma versão.
    for doc in docs.values():
        if doc.id not in touched or doc.id not in pre_existing or doc.id in linked_before:
            continue
        this = set(session.scalars(select(RawFactSource.raw_fact_id).join(RawFact).where(
            RawFact.document_id == doc.id, RawFactSource.source_file_id == sf.id)))
        previous_sf = session.scalar(select(func.max(RawFactSource.source_file_id)).join(RawFact).where(
            RawFact.document_id == doc.id, RawFactSource.source_file_id != sf.id))
        if previous_sf is None:
            continue
        before = set(session.scalars(select(RawFactSource.raw_fact_id).join(RawFact).where(
            RawFact.document_id == doc.id, RawFactSource.source_file_id == previous_sf)))
        if this != before:
            warnings.append(
                f"{label}: CVM {doc.cvm_code} {doc.kind} {doc.reference_date} v{doc.version} foi republicado com "
                f"conteúdo diferente na mesma versão ({len(this - before)} linhas novas, {len(before - this)} retiradas). "
                "Cada lote fica reconstruível em raw_fact_sources"
            )

    for code in sorted(mismatched):
        warnings.append(f"{label}: CVM {code} com CNPJ diferente do cadastro; linhas ignoradas e reprocessadas "
                        "quando o cadastro estiver coerente")
    covered = codes - mismatched
    # Uma data só presente no CSV não substitui a última entrega confirmada no índice.
    rows_only = {(d.cvm_code, d.reference_date) for d in docs.values() if d.id in touched} - indexed.keys()
    replace_ids = [d.id for d in docs.values() if d.cvm_code in covered and d.reference_date.year == archive.year
                   and (d.cvm_code, d.reference_date) not in rows_only]
    if replace_ids:
        session.execute(delete(PublishedDocument).where(PublishedDocument.document_id.in_(replace_ids)))
    session.add_all(PublishedDocument(document_id=d.id, source_file_id=sf.id)
                    for d in indexed.values() if d.cvm_code in covered)
    return _count(session, Document) - docs_before, _count(session, RawFact) - facts_before, covered


def _record_coverage(session: Session, sf: SourceFile, requested: set[str], covered: set[str]) -> None:
    """Atualiza cobertura e pendência no mesmo commit dos vínculos do lote."""
    missing = requested - covered
    if missing:
        session.execute(delete(SourceFileCoverage).where(
            SourceFileCoverage.source_file_id == sf.id, SourceFileCoverage.cvm_code.in_(missing)))
        session.execute(sqlite_insert(SourceFilePendingCompany).on_conflict_do_nothing(),
                        [dict(source_file_id=sf.id, cvm_code=code) for code in missing])
    if covered:
        siblings = select(SourceFile.id).where(SourceFile.dataset == sf.dataset, SourceFile.year == sf.year)
        session.execute(update(SourceFileCoverage).where(SourceFileCoverage.cvm_code.in_(covered),
                        SourceFileCoverage.source_file_id.in_(siblings)).values(current=False))
        insert = sqlite_insert(SourceFileCoverage)
        session.execute(insert.on_conflict_do_update(
            index_elements=["source_file_id", "cvm_code"], set_={"current": True}),
            [dict(source_file_id=sf.id, cvm_code=code, current=True) for code in covered])
        session.execute(delete(SourceFilePendingCompany).where(
            SourceFilePendingCompany.source_file_id == sf.id, SourceFilePendingCompany.cvm_code.in_(covered)))
    pending = select(SourceFilePendingCompany.source_file_id).where(SourceFilePendingCompany.source_file_id == sf.id)
    sf.lineage = "unverified" if session.scalar(select(pending.exists())) else "complete"


# ------------------------------------------------------------------ orquestração

def _plan(session: Session, client: CvmClient, resources: list[Resource]) -> list[FileReport]:
    out = []
    for res in resources:
        sha = client.cached_sha(res)
        prev = _previous(session, res.url(client.settings.cvm_base_url), sha)
        detail = ("no cache" if sha else "baixaria da CVM") + ("; já processado antes" if prev else "")
        out.append(FileReport(str(res), "planejado", detail))
    return out


def sync(settings: Settings, years: list[int], *, offline: bool = False, dry_run: bool = False,
         full_refresh: bool = False, client: CvmClient | None = None, today: date | None = None) -> SyncReport:
    started = now()
    today = today or date.today()
    engine = open_db(settings.db_path)
    with Session(engine) as session:
        listed = [c.cvm_code for c in watchlist(session)]
    if not listed:
        raise UserError("A watchlist está vazia. Inclua uma companhia: creditradar companies add --cvm-code <código>")
    report = SyncReport(None, "running", str(settings.db_path), years, listed, started_at=started.isoformat())
    resources = resources_for(years)
    own = client is None
    client = client or CvmClient(settings)
    try:
        if dry_run:
            with Session(engine) as session:
                report.files = _plan(session, client, resources)
            report.status = "dry-run"
            return report
        with sync_lock(settings.db_path):
            with Session(engine) as session, session.begin():
                run = IngestionRun(started_at=started, status="running", files_checked=0, files_changed=0,
                                   files_skipped=0, documents_inserted=0, raw_rows_inserted=0,
                                   command_args_json=json.dumps({"years": years, "offline": offline,
                                                                 "full_refresh": full_refresh, "watchlist": listed}))
                session.add(run)
                session.flush()
                report.run_id = run.id
            crash = None
            try:
                # O cadastro vem primeiro: a elegibilidade (D6) usa a situação mais recente, no mesmo run.
                report.files.append(_sync_one(engine, client, resources[0], report.run_id, {}, offline,
                                              full_refresh, report.warnings, today))
                with Session(engine) as session:
                    eligible, skipped = eligible_watchlist(session)
                    companies = {c.cvm_code: c for c in eligible}
                    for c in eligible:
                        session.expunge(c)
                report.warnings.extend(skipped)
                for res in resources[1:]:
                    report.files.append(_sync_one(engine, client, res, report.run_id, companies, offline,
                                                  full_refresh, report.warnings, today))
            except Exception as exc:  # falha inesperada: registra a execução como falha e repassa o erro
                crash = exc
                report.files.append(FileReport("execução", "erro", f"{type(exc).__name__}: {exc}"))
            errors = sum(f.outcome == "erro" for f in report.files)
            confirmed = any(f.outcome in CONFIRMED for f in report.files)
            if crash is not None or not confirmed:
                report.status = "failed"
            else:
                report.status = "partial" if errors else "succeeded"
            with Session(engine) as session, session.begin():
                run = session.get(IngestionRun, report.run_id)
                run.ended_at, run.status = now(), report.status
                run.files_checked = len(report.files)
                run.files_changed = sum(f.outcome == "processado" for f in report.files)
                run.files_skipped = sum(f.outcome == "sem mudanças" for f in report.files)
                run.documents_inserted, run.raw_rows_inserted = report.documents, report.raw_rows
                run.warnings_json = json.dumps(report.warnings, ensure_ascii=False) if report.warnings else None
                run.error_summary = "; ".join(f.detail for f in report.files if f.outcome == "erro") or None
            if crash is not None:
                raise crash
    finally:
        if own:
            client.close()
        report.seconds = round((now() - started).total_seconds(), 1)
    return report


def _sync_one(engine, client: CvmClient, res: Resource, run_id: int, companies: dict[str, Company],
              offline: bool, full_refresh: bool, warnings: list[str], today: date) -> FileReport:
    with Session(engine) as session:
        previous = None if offline else _previous(session, res.url(client.settings.cvm_base_url),
                                                  client.cached_sha(res))
    try:
        fetched = client.fetch(res, offline=offline, previous=previous)
    except NotPublished as exc:
        with Session(engine) as session:
            seen = session.scalars(select(SourceFile.id).where(
                SourceFile.url == res.url(client.settings.cvm_base_url), SourceFile.parse_status == "processed")).first()
        if seen is not None:
            return FileReport(str(res), "erro", f"{exc}, mas esse arquivo já foi publicado e processado antes. "
                                                "Verifique o portal da CVM")
        if plausibly_unpublished(res, today):
            warnings.append(f"{res}: a CVM ainda não publicou {res.file_name}")
            return FileReport(str(res), "não publicado", f"a CVM ainda não publicou {res.file_name}")
        return FileReport(str(res), "erro", f"{exc}; esse arquivo deveria existir. Verifique o portal da CVM")
    except DownloadError as exc:
        return FileReport(str(res), "erro", str(exc))
    source = "cache" if fetched.from_cache else "CVM"
    try:
        with Session(engine) as session, session.begin():
            sf = _source_file(session, fetched)
            if res.dataset == "CAD":
                if (sf.parse_status == "processed" and applied_catalog_source(session) == sf.id
                        and not full_refresh):
                    result = FileReport(str(res), "sem mudanças", f"conteúdo igual ao já aplicado ({source})")
                else:
                    cadastro = read_cadastro(fetched.path)
                    stats = load_catalog(session, cadastro, sf)
                    warnings.extend(cadastro.conflicts)
                    sf.parse_status, sf.processed_at, sf.error = "processed", now(), None
                    result = FileReport(str(res), "processado",
                                        f"{len(cadastro.companies)} companhias ({stats.inserted} novas), "
                                        f"{stats.status_events} mudanças de situação ({source})")
            elif not companies:
                result = FileReport(str(res), "ignorado", "nenhuma companhia elegível na watchlist")
            else:
                covered = set(session.scalars(select(SourceFileCoverage.cvm_code).where(
                    SourceFileCoverage.source_file_id == sf.id, SourceFileCoverage.current.is_(True))))
                if sf.parse_status == "processed" and set(companies) <= covered and not full_refresh:
                    result = FileReport(str(res), "sem mudanças", f"conteúdo igual ao já processado ({source})")
                else:
                    fresh = {c.cvm_code: c for c in session.scalars(
                        select(Company).where(Company.cvm_code.in_(companies)))}
                    if sf.lineage == "unverified":
                        warnings.append(f"{res}: reprocessando o lote para verificar os vínculos em raw_fact_sources")
                    docs, rows, verified = _ingest_financial(session, fetched, sf, run_id, fresh, warnings)
                    _record_coverage(session, sf, set(companies), verified)
                    sf.parse_status, sf.processed_at, sf.error = "processed", now(), None
                    result = FileReport(str(res), "processado", source, docs, rows)
    except (SourceFormatError, OSError, ValueError, zipfile.BadZipFile, SQLAlchemyError) as exc:
        client.discard(fetched)
        _mark_failed(engine, fetched, exc)
        kept = "; a última cópia boa continua no cache" if fetched.staged or not fetched.from_cache else ""
        return FileReport(str(res), "erro", f"leitura falhou: {exc}{kept}")
    # O banco já foi confirmado. Só um conteúdo validado entra no cache; falha na troca é aviso, não erro.
    if result.outcome not in CONFIRMED:
        client.discard(fetched)
        return result
    try:
        client.promote(fetched)
    except OSError as exc:
        warnings.append(f"{res}: dados gravados, mas o cache não foi atualizado ({exc}). A próxima sincronização "
                        "baixa e promove o arquivo de novo")
        client.discard(fetched)
        result.detail += "; cache não atualizado"
    return result


def parse_years(text: str) -> list[int]:
    try:
        if ":" in text:
            a, b = (int(x) for x in text.split(":", 1))
        else:
            a = b = int(text)
    except ValueError as exc:
        raise UserError(f"Anos inválidos: {text!r}. Use, por exemplo, 2024:2025 ou 2025.") from exc
    if a > b or a < 2010 or b > now().year:
        raise UserError(f"Intervalo de anos inválido: {text}. A CVM publica DFP desde 2010 e ITR desde 2011.")
    return list(range(a, b + 1))


__all__ = ["SyncReport", "ensure_catalog", "init_db", "parse_years", "sync"]
