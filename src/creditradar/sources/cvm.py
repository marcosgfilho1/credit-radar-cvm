"""Fonte CVM Dados Abertos: endereços, download com cache e leitura dos arquivos.

Formato observado nos arquivos reais (`docs/fontes_cvm.md`): CSV com `;`, Latin-1, valor com ponto decimal e
10 casas, código CVM com zeros à esquerda nos demonstrativos e sem eles no cadastro.
"""

from __future__ import annotations

import csv
import hashlib
import io
import os
import re
import time
import zipfile
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

import httpx

from creditradar.config import Settings

ENCODING = "latin-1"
STATEMENTS = ("BPA", "BPP", "DRE", "DFC_MI", "DFC_MD", "DVA")
SCOPES = ("con", "ind")
FLOW_STATEMENTS = {"DRE", "DFC_MI", "DFC_MD", "DVA"}  # fluxos exigem DT_INI_EXERC; saldos (BPA/BPP) não

DOC_INDEX_COLUMNS = {"CNPJ_CIA", "DT_REFER", "VERSAO", "DENOM_CIA", "CD_CVM", "CATEG_DOC", "ID_DOC", "DT_RECEB"}
FACT_COLUMNS = {
    "CNPJ_CIA", "DT_REFER", "VERSAO", "CD_CVM", "GRUPO_DFP", "MOEDA", "ESCALA_MOEDA", "ORDEM_EXERC",
    "DT_FIM_EXERC", "CD_CONTA", "DS_CONTA", "VL_CONTA",
}
CAD_COLUMNS = {"CNPJ_CIA", "DENOM_SOCIAL", "DENOM_COMERC", "SIT", "DT_INI_SIT", "CD_CVM", "SETOR_ATIV", "TP_MERC",
               "DT_REG", "DT_CANCEL"}

# Correspondência exata (D6): rótulo novo ou vazio vira "unknown", nunca "active".
STATUS_MAP = {"ATIVO": "active", "CANCELADA": "cancelled", "SUSPENSO(A) - DECISÃO ADM": "suspended"}
# Setores em que o plano de contas tem outro significado. Ver docs/metodologia.md §4.
FINANCIAL_SECTOR = re.compile(r"Bancos|Seguradoras|Securitiza|Intermedia\w+ Financeira|Arrendamento Mercantil")


class SourceFormatError(Exception):
    """O arquivo da CVM não tem a estrutura esperada."""


class DownloadError(Exception):
    """Falha de rede ou HTTP ao obter um arquivo."""


class NotPublished(Exception):
    """A CVM ainda não publicou o arquivo (HTTP 404), por exemplo a DFP do ano corrente."""


@dataclass(frozen=True)
class Resource:
    dataset: str  # CAD | ITR | DFP
    year: int | None = None

    @property
    def file_name(self) -> str:
        if self.dataset == "CAD":
            return "cad_cia_aberta.csv"
        return f"{self.dataset.lower()}_cia_aberta_{self.year}.zip"

    def url(self, base_url: str) -> str:
        if self.dataset == "CAD":
            return f"{base_url}/CAD/DADOS/{self.file_name}"
        return f"{base_url}/DOC/{self.dataset}/DADOS/{self.file_name}"

    def __str__(self) -> str:
        return self.dataset if self.year is None else f"{self.dataset} {self.year}"


@dataclass
class Fetched:
    resource: Resource
    url: str
    path: Path
    sha256: str
    size_bytes: int
    etag: str | None  # só preenchido quando os bytes foram confirmados pelo servidor
    last_modified: str | None
    from_cache: bool
    staged: bool = False  # True: baixado para a área provisória, ainda não promovido ao cache


@dataclass(frozen=True)
class Previous:
    """Validadores HTTP do conteúdo que está no cache e já foi processado com sucesso."""

    sha256: str
    etag: str | None
    last_modified: str | None


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _check_content(resource: Resource, path: Path) -> None:
    if resource.dataset == "CAD":
        with open(path, "rb") as fh:
            if not fh.read(64).startswith(b"CNPJ_CIA"):
                raise DownloadError(f"{resource}: o conteúdo recebido não é o CSV do cadastro")
    elif not zipfile.is_zipfile(path):
        raise DownloadError(f"{resource}: o conteúdo recebido não é um ZIP válido")


class CvmClient:
    """Baixa arquivos da CVM. Usa ETag/Last-Modified quando possível, mas não depende deles.

    Um download novo vai para `<cache>/incoming/` e só substitui a cópia do cache depois de processado com
    sucesso (`promote`). Assim um arquivo com defeito nunca apaga a última cópia boa.
    """

    def __init__(self, settings: Settings, client: httpx.Client | None = None):
        self.settings = settings
        self.client = client or httpx.Client(
            timeout=settings.timeout, follow_redirects=True, headers={"User-Agent": settings.user_agent}
        )

    def close(self) -> None:
        self.client.close()

    def cached_path(self, resource: Resource) -> Path:
        return self.settings.cache_dir / resource.file_name

    def staging_path(self, resource: Resource) -> Path:
        return self.settings.cache_dir / "incoming" / resource.file_name

    def cached_sha(self, resource: Resource) -> str | None:
        path = self.cached_path(resource)
        return sha256_file(path) if path.exists() else None

    def promote(self, fetched: Fetched) -> None:
        if fetched.staged and fetched.path.exists():
            target = self.cached_path(fetched.resource)
            os.replace(fetched.path, target)
            fetched.path, fetched.staged = target, False

    def discard(self, fetched: Fetched) -> None:
        if fetched.staged:
            fetched.path.unlink(missing_ok=True)

    def fetch(self, resource: Resource, *, offline: bool, previous: Previous | None = None) -> Fetched:
        path = self.cached_path(resource)
        url = resource.url(self.settings.cvm_base_url)
        if offline:
            if not path.exists():
                raise DownloadError(f"{resource}: modo offline, mas {resource.file_name} não está em {path.parent}")
            _check_content(resource, path)
            # Bytes locais não têm validadores HTTP confirmados: nunca herdar ETag de outro conteúdo.
            return Fetched(resource, url, path, sha256_file(path), path.stat().st_size, None, None, True)

        headers = {}
        if previous and path.exists() and sha256_file(path) == previous.sha256:
            if previous.etag:
                headers["If-None-Match"] = previous.etag
            if previous.last_modified:
                headers["If-Modified-Since"] = previous.last_modified

        staging = self.staging_path(resource)
        staging.parent.mkdir(parents=True, exist_ok=True)
        part = staging.with_name(staging.name + ".part")
        last_error = None
        for attempt in range(self.settings.retries + 1):
            if attempt:
                time.sleep(self.settings.backoff * 2 ** (attempt - 1))
            try:
                with self.client.stream("GET", url, headers=headers) as response:
                    if response.status_code == 304 and previous is not None:
                        return Fetched(resource, url, path, previous.sha256, path.stat().st_size,
                                       previous.etag, previous.last_modified, True)
                    if response.status_code == 404:
                        raise NotPublished(f"{resource}: a CVM respondeu 404 para {resource.file_name}")
                    if response.status_code >= 500:
                        last_error = f"HTTP {response.status_code}"
                        continue
                    if response.status_code >= 300:
                        raise DownloadError(f"{resource}: HTTP {response.status_code} em {url}")
                    digest, size = hashlib.sha256(), 0
                    with open(part, "wb") as out:
                        for chunk in response.iter_bytes():
                            out.write(chunk)
                            digest.update(chunk)
                            size += len(chunk)
                    etag, modified = response.headers.get("etag"), response.headers.get("last-modified")
                _check_content(resource, part)
                os.replace(part, staging)
                return Fetched(resource, url, staging, digest.hexdigest(), size, etag, modified, False, staged=True)
            except httpx.TransportError as exc:
                last_error = f"{type(exc).__name__}: {exc}"
            finally:
                if part.exists():
                    part.unlink()
        raise DownloadError(f"{resource}: falha após {self.settings.retries + 1} tentativas ({last_error})")


# ------------------------------------------------------------------ normalização de campos

def normalize_cvm_code(raw: str) -> str:
    digits = raw.strip()
    if not digits.isdigit():
        raise SourceFormatError(f"código CVM inválido: {raw!r}")
    return digits.lstrip("0") or "0"


def normalize_cnpj(raw: str) -> str:
    digits = re.sub(r"\D", "", raw)
    if len(digits) != 14:
        raise SourceFormatError(f"CNPJ inválido: {raw!r}")
    return digits


def parse_date(raw: str | None) -> date | None:
    raw = (raw or "").strip()
    return date.fromisoformat(raw) if raw else None


def parse_decimal(raw: str) -> Decimal:
    try:
        value = Decimal(raw.strip())
    except InvalidOperation as exc:
        raise SourceFormatError(f"valor numérico inválido: {raw!r}") from exc
    if not value.is_finite():
        raise SourceFormatError(f"valor numérico inválido: {raw!r}")
    return value


def to_brl_thousand(value: Decimal, currency: str, scale: str) -> Decimal | None:
    """Converte para R$ mil. Moeda diferente de real ou escala desconhecida ficam NULL, nunca zero."""
    if currency.strip().upper() != "REAL":
        return None
    scale = scale.strip().upper()
    if scale == "MIL":
        return value
    if scale == "UNIDADE":
        sign, digits, exponent = value.as_tuple()
        return Decimal((sign, digits, exponent - 3))  # desloca o expoente: exato, sem precisão de contexto
    return None


def normalize_status(raw: str | None) -> str:
    return STATUS_MAP.get((raw or "").strip(), "unknown")


def is_financial_sector(sector: str | None) -> bool:
    return bool(sector and FINANCIAL_SECTOR.search(sector))


# ------------------------------------------------------------------ cadastro

@dataclass
class CompanyRecord:
    cvm_code: str
    cvm_code_raw: str
    cnpj: str
    cnpj_raw: str
    corporate_name: str
    trade_name: str | None
    sector: str | None
    financial_entity: bool
    registration_status: str
    registration_status_raw: str | None
    status_since: date | None
    registered_at: date | None
    cancelled_at: date | None
    markets: str | None


@dataclass
class CadastroResult:
    companies: list[CompanyRecord]
    rows: int
    duplicate_codes: int
    conflicts: list[str] = field(default_factory=list)


def _check_header(name: str, header: Iterable[str], required: set[str]) -> None:
    missing = required - set(header)
    if missing:
        raise SourceFormatError(f"{name}: colunas ausentes {sorted(missing)}")


def read_cadastro(path: Path) -> CadastroResult:
    """Lê o cadastro e consolida as linhas repetidas por mercado (bolsa/balcão) em uma por código CVM."""
    groups: dict[str, list[dict[str, str]]] = {}
    rows = 0
    with open(path, encoding=ENCODING, newline="") as fh:
        reader = csv.DictReader(fh, delimiter=";")
        _check_header(path.name, reader.fieldnames or [], CAD_COLUMNS)
        for row in reader:
            rows += 1
            groups.setdefault(normalize_cvm_code(row["CD_CVM"]), []).append(row)
    companies, conflicts = [], []
    for code, items in groups.items():
        cnpjs = {normalize_cnpj(r["CNPJ_CIA"]) for r in items}
        if len(cnpjs) > 1:
            conflicts.append(f"CVM {code}: CNPJs diferentes no cadastro {sorted(cnpjs)}")
        chosen = max(items, key=lambda r: (r["DT_INI_SIT"] or "", r["DT_REG"] or ""))
        markets = sorted({r["TP_MERC"].strip() for r in items if r["TP_MERC"].strip()})
        sit = chosen["SIT"].strip() or None
        sector = chosen["SETOR_ATIV"].strip() or None
        companies.append(CompanyRecord(
            cvm_code=code, cvm_code_raw=chosen["CD_CVM"].strip(), cnpj=normalize_cnpj(chosen["CNPJ_CIA"]),
            cnpj_raw=chosen["CNPJ_CIA"].strip(), corporate_name=chosen["DENOM_SOCIAL"].strip(),
            trade_name=chosen["DENOM_COMERC"].strip() or None, sector=sector,
            financial_entity=is_financial_sector(sector), registration_status=normalize_status(sit),
            registration_status_raw=sit, status_since=parse_date(chosen["DT_INI_SIT"]),
            registered_at=parse_date(chosen["DT_REG"]), cancelled_at=parse_date(chosen["DT_CANCEL"]),
            markets=", ".join(markets) or None,
        ))
    return CadastroResult(companies, rows, sum(1 for v in groups.values() if len(v) > 1), conflicts)


# ------------------------------------------------------------------ DFP e ITR

@dataclass(frozen=True)
class DocumentRow:
    cvm_code: str
    cvm_code_raw: str
    cnpj: str
    reference_date: date
    version: int
    received_at: date | None
    cvm_document_id: str | None
    category: str | None
    link: str | None


@dataclass(frozen=True)
class FactRow:
    cvm_code: str
    cvm_code_raw: str
    cnpj: str
    reference_date: date
    version: int
    statement: str
    scope: str
    group_label: str | None
    currency: str
    scale: str
    exercise_order: str
    period_start: date | None
    period_end: date
    account_code: str
    account_description: str | None
    fixed_account: bool | None
    raw_value: Decimal
    value_brl_thousand: Decimal | None
    source_row_key: str


def _rows(archive: zipfile.ZipFile, name: str, required: set[str]) -> Iterator[dict[str, str]]:
    with archive.open(name) as raw, io.TextIOWrapper(raw, encoding=ENCODING, newline="") as stream:
        reader = csv.reader(stream, delimiter=";")
        header = next(reader, None)
        if header is None:
            return
        _check_header(name, header, required)
        for values in reader:
            if values:
                yield dict(zip(header, values, strict=False))


def _row_key(row: dict[str, str]) -> str:
    return hashlib.sha1("\x1f".join(f"{k}={v}" for k, v in row.items()).encode("utf-8")).hexdigest()


class FinancialArchive:
    """Um ZIP anual de DFP ou ITR. Lê em streaming e devolve só as empresas pedidas."""

    def __init__(self, path: Path, kind: str, year: int):
        self.path, self.kind, self.year = path, kind.upper(), year
        self.prefix = f"{kind.lower()}_cia_aberta"

    def member(self, statement: str | None = None, scope: str | None = None) -> str:
        middle = f"_{statement}_{scope}" if statement else ""
        return f"{self.prefix}{middle}_{self.year}.csv"

    def documents(self, codes: set[str]) -> Iterator[DocumentRow]:
        with zipfile.ZipFile(self.path) as archive:
            name = self.member()
            if name not in archive.namelist():
                raise SourceFormatError(f"{self.path.name}: índice de documentos {name} ausente")
            for row in _rows(archive, name, DOC_INDEX_COLUMNS):
                code = normalize_cvm_code(row["CD_CVM"])
                if code in codes:
                    yield DocumentRow(
                        cvm_code=code, cvm_code_raw=row["CD_CVM"].strip(), cnpj=normalize_cnpj(row["CNPJ_CIA"]),
                        reference_date=parse_date(row["DT_REFER"]), version=int(row["VERSAO"]),
                        received_at=parse_date(row["DT_RECEB"]), cvm_document_id=row["ID_DOC"].strip() or None,
                        category=row["CATEG_DOC"].strip() or None, link=(row.get("LINK_DOC") or "").strip() or None,
                    )

    def facts(self, codes: set[str]) -> Iterator[FactRow]:
        with zipfile.ZipFile(self.path) as archive:
            names = set(archive.namelist())
            for statement in STATEMENTS:
                for scope in SCOPES:
                    name = self.member(statement, scope)
                    if name not in names:
                        continue
                    is_flow = statement in FLOW_STATEMENTS
                    required = FACT_COLUMNS | {"DT_INI_EXERC"} if is_flow else FACT_COLUMNS
                    for row in _rows(archive, name, required):
                        code = normalize_cvm_code(row["CD_CVM"])
                        if code not in codes:
                            continue
                        if is_flow and not row["DT_INI_EXERC"].strip():
                            raise SourceFormatError(f"{name}: linha de fluxo sem DT_INI_EXERC (CVM {code}, {row['CD_CONTA']})")
                        value = parse_decimal(row["VL_CONTA"])
                        fixed = (row.get("ST_CONTA_FIXA") or "").strip().upper()
                        yield FactRow(
                            cvm_code=code, cvm_code_raw=row["CD_CVM"].strip(), cnpj=normalize_cnpj(row["CNPJ_CIA"]),
                            reference_date=parse_date(row["DT_REFER"]), version=int(row["VERSAO"]),
                            statement=statement, scope=scope, group_label=row["GRUPO_DFP"].strip() or None,
                            currency=row["MOEDA"].strip(), scale=row["ESCALA_MOEDA"].strip(),
                            exercise_order=row["ORDEM_EXERC"].strip(),
                            period_start=parse_date(row.get("DT_INI_EXERC")), period_end=parse_date(row["DT_FIM_EXERC"]),
                            account_code=row["CD_CONTA"].strip(), account_description=row["DS_CONTA"].strip() or None,
                            fixed_account={"S": True, "N": False}.get(fixed), raw_value=value,
                            value_brl_thousand=to_brl_thousand(value, row["MOEDA"], row["ESCALA_MOEDA"]),
                            source_row_key=_row_key(row),
                        )
