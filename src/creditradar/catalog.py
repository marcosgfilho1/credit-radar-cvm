"""Catálogo de companhias (cadastro CVM) e watchlist."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from creditradar.db import UserError
from creditradar.models import Company, CompanyStatusEvent, SourceFile, WatchlistEntry
from creditradar.sources.cvm import CadastroResult

STATUS_LABEL = {"active": "ativa", "cancelled": "cancelada", "suspended": "suspensa",
                "unknown": "situação não informada"}


def now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


@dataclass
class CatalogStats:
    inserted: int = 0
    updated: int = 0
    status_events: int = 0


def load_catalog(session: Session, result: CadastroResult, source_file: SourceFile) -> CatalogStats:
    """Aplica um cadastro. Cada mudança de situação vira um evento; o histórico nunca é apagado (D6)."""
    stats = CatalogStats()
    existing = {c.cvm_code: c for c in session.scalars(select(Company))}
    snapshot = source_file.downloaded_at
    for rec in result.companies:
        values = dict(
            cvm_code_raw=rec.cvm_code_raw, cnpj=rec.cnpj, cnpj_raw=rec.cnpj_raw,
            corporate_name=rec.corporate_name, trade_name=rec.trade_name, sector=rec.sector,
            financial_entity=rec.financial_entity, registration_status=rec.registration_status,
            registration_status_raw=rec.registration_status_raw, status_since=rec.status_since,
            registered_at=rec.registered_at, cancelled_at=rec.cancelled_at, markets=rec.markets,
            catalog_snapshot_at=snapshot, source_file_id=source_file.id, updated_at=now(),
        )
        company = existing.get(rec.cvm_code)
        changed = company is None or (company.registration_status_raw, company.status_since) != (
            rec.registration_status_raw, rec.status_since)
        if company is None:
            session.add(Company(cvm_code=rec.cvm_code, **values))
            stats.inserted += 1
        else:
            for key, value in values.items():
                setattr(company, key, value)
            stats.updated += 1
        if changed:
            session.add(CompanyStatusEvent(  # observed_at: quando o cadastro foi aplicado; status_since: vigência oficial
                cvm_code=rec.cvm_code, registration_status=rec.registration_status,
                registration_status_raw=rec.registration_status_raw, status_since=rec.status_since,
                observed_at=now(), source_file_id=source_file.id,
            ))
            stats.status_events += 1
    session.flush()
    return stats


def applied_catalog_source(session: Session) -> int | None:
    """Arquivo de cadastro aplicado por último (pode ser um já visto antes, se a CVM voltou a ele)."""
    return session.scalars(select(Company.source_file_id).order_by(Company.updated_at.desc()).limit(1)).first()


def catalog_size(session: Session) -> int:
    return session.scalar(select(func.count()).select_from(Company)) or 0


def _code(text: str) -> str:
    digits = re.sub(r"\D", "", text)
    return digits.lstrip("0") or ("0" if digits else "")


def search(session: Session, text: str | None = None, *, watchlist_only: bool = False,
           limit: int = 20) -> list[Company]:
    """Código CVM exato primeiro, depois CNPJ e nome (o código exato nunca perde para outro resultado)."""
    query = select(Company)
    if watchlist_only:
        query = query.join(WatchlistEntry, WatchlistEntry.cvm_code == Company.cvm_code).where(
            WatchlistEntry.enabled.is_(True))
    if not text:
        return list(session.scalars(query.order_by(Company.corporate_name).limit(limit)))
    text = text.strip()
    digits = re.sub(r"\D", "", text)
    exact = session.get(Company, _code(text)) if digits else None
    if exact is not None and watchlist_only:
        entry = session.get(WatchlistEntry, exact.cvm_code)
        exact = exact if entry is not None and entry.enabled else None
    conditions = [Company.corporate_name.ilike(f"%{text}%"), Company.trade_name.ilike(f"%{text}%")]
    if len(digits) >= 4:
        conditions.append(Company.cnpj.contains(digits))
    found = session.scalars(query.where(or_(*conditions)).order_by(Company.corporate_name).limit(limit))
    others = [c for c in found if exact is None or c.cvm_code != exact.cvm_code]
    return ([exact] if exact else []) + others[: limit - (1 if exact else 0)]


def status_events(session: Session, cvm_code: str) -> list[CompanyStatusEvent]:
    return list(session.scalars(select(CompanyStatusEvent).where(CompanyStatusEvent.cvm_code == cvm_code)
                                .order_by(CompanyStatusEvent.id)))


def describe_status(company: Company) -> str:
    situacao = company.registration_status_raw or "não informada"
    desde = f" desde {company.status_since:%d/%m/%Y}" if company.status_since else ""
    return f"{situacao}{desde}"


def add_to_watchlist(session: Session, cvm_code: str, *, allow_inactive: bool = False, label: str | None = None,
                     notes: str | None = None) -> tuple[Company, bool, list[str]]:
    """Inclui na watchlist. Companhias não ativas exigem confirmação explícita (D6)."""
    code = _code(cvm_code)
    company = session.get(Company, code) if code else None
    if company is None:
        raise UserError(f"Código CVM {cvm_code} não encontrado no cadastro da CVM.")
    warnings = []
    if company.registration_status != "active":
        if not allow_inactive:
            raise UserError(
                f"{company.corporate_name} (CVM {company.cvm_code}) está {STATUS_LABEL[company.registration_status]}"
                f" no cadastro (SIT: {describe_status(company)}). Use --allow-inactive para incluir mesmo assim."
            )
        warnings.append(f"Incluída apesar da situação cadastral: {describe_status(company)}.")
    if company.financial_entity:
        warnings.append(f"Setor '{company.sector}': os indicadores de crédito não financeiro não se aplicam.")
    entry = session.get(WatchlistEntry, company.cvm_code)
    if entry is not None:
        created = not entry.enabled
        # Reinclusão após remoção vale pela opção de agora; numa entrada ativa, a exceção só pode ser acrescentada.
        entry.allow_inactive = allow_inactive if created else (entry.allow_inactive or allow_inactive)
        entry.enabled = True
        return company, created, warnings
    session.add(WatchlistEntry(cvm_code=company.cvm_code, enabled=True, allow_inactive=allow_inactive, label=label,
                               notes=notes, added_at=now()))
    return company, True, warnings


def remove_from_watchlist(session: Session, cvm_code: str) -> Company:
    code = _code(cvm_code)
    entry = session.get(WatchlistEntry, code) if code else None
    if entry is None or not entry.enabled:
        raise UserError(f"CVM {cvm_code} não está na watchlist.")
    entry.enabled = False
    return session.get(Company, code)


def watchlist(session: Session) -> list[Company]:
    return list(session.scalars(
        select(Company).join(WatchlistEntry, WatchlistEntry.cvm_code == Company.cvm_code)
        .where(WatchlistEntry.enabled.is_(True)).order_by(Company.cvm_code)
    ))


def eligible_watchlist(session: Session) -> tuple[list[Company], list[str]]:
    """Aplica D6 com o cadastro vigente: inativas só seguem com a exceção explícita."""
    eligible, skipped = [], []
    rows = session.execute(
        select(Company, WatchlistEntry.allow_inactive).join(WatchlistEntry, WatchlistEntry.cvm_code == Company.cvm_code)
        .where(WatchlistEntry.enabled.is_(True)).order_by(Company.cvm_code)
    ).all()
    for company, allow in rows:
        if company.registration_status == "active" or allow:
            eligible.append(company)
        else:
            skipped.append(
                f"CVM {company.cvm_code} ({company.corporate_name}) está {STATUS_LABEL[company.registration_status]} "
                f"no cadastro (SIT: {describe_status(company)}) e ficou fora desta sincronização. Para continuar "
                f"acompanhando: creditradar companies add --cvm-code {company.cvm_code} --allow-inactive"
            )
    return eligible, skipped
