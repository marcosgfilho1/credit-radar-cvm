"""Modelo de dados da Fase 1: catálogo, watchlist, arquivos de origem, execuções, documentos e fatos brutos.

`raw_facts` é imutável: nada é atualizado nem apagado. Ausência de valor é NULL, nunca zero.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class DecimalText(TypeDecorator):
    """Decimal exato gravado como texto. O SQLite não tem tipo decimal e converteria para float."""

    impl = String
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if not isinstance(value, Decimal):
            raise TypeError(f"esperado Decimal, recebido {type(value).__name__}")
        return format(value, "f")

    def process_result_value(self, value, dialect):
        return None if value is None else Decimal(value)


class Base(DeclarativeBase):
    pass


class Company(Base):
    """Catálogo vindo do cadastro oficial da CVM (uma linha por código CVM)."""

    __tablename__ = "companies"

    cvm_code: Mapped[str] = mapped_column(String(10), primary_key=True)  # sem zeros à esquerda
    cvm_code_raw: Mapped[str] = mapped_column(String(10))
    cnpj: Mapped[str] = mapped_column(String(14), index=True)  # 14 dígitos, como texto
    cnpj_raw: Mapped[str] = mapped_column(String(20))
    corporate_name: Mapped[str] = mapped_column(String(255))
    trade_name: Mapped[str | None] = mapped_column(String(255))
    sector: Mapped[str | None] = mapped_column(String(255))
    financial_entity: Mapped[bool] = mapped_column(Boolean)
    registration_status: Mapped[str] = mapped_column(String(20))  # active | cancelled | suspended | unknown
    registration_status_raw: Mapped[str | None] = mapped_column(String(80))
    status_since: Mapped[date | None] = mapped_column(Date)
    registered_at: Mapped[date | None] = mapped_column(Date)
    cancelled_at: Mapped[date | None] = mapped_column(Date)
    markets: Mapped[str | None] = mapped_column(String(120))
    catalog_snapshot_at: Mapped[datetime] = mapped_column(DateTime)
    source_file_id: Mapped[int | None] = mapped_column(ForeignKey("source_files.id"))
    updated_at: Mapped[datetime] = mapped_column(DateTime)


class CompanyStatusEvent(Base):
    """Histórico das situações cadastrais observadas (D6): uma linha a cada mudança aplicada. Só acrescenta."""

    __tablename__ = "company_status_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    cvm_code: Mapped[str] = mapped_column(ForeignKey("companies.cvm_code"), index=True)
    registration_status: Mapped[str] = mapped_column(String(20))
    registration_status_raw: Mapped[str | None] = mapped_column(String(80))
    status_since: Mapped[date | None] = mapped_column(Date)
    observed_at: Mapped[datetime] = mapped_column(DateTime)
    source_file_id: Mapped[int | None] = mapped_column(ForeignKey("source_files.id"))


class WatchlistEntry(Base):
    __tablename__ = "watchlist"

    cvm_code: Mapped[str] = mapped_column(ForeignKey("companies.cvm_code"), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    allow_inactive: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())  # exceção explícita de D6
    label: Mapped[str | None] = mapped_column(String(120))
    notes: Mapped[str | None] = mapped_column(Text)
    added_at: Mapped[datetime] = mapped_column(DateTime)


class SourceFile(Base):
    """Cada conteúdo distinto (SHA-256) baixado de uma URL da CVM."""

    __tablename__ = "source_files"
    __table_args__ = (UniqueConstraint("url", "sha256"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    dataset: Mapped[str] = mapped_column(String(10))  # CAD | ITR | DFP
    year: Mapped[int | None] = mapped_column(Integer)
    url: Mapped[str] = mapped_column(String(300))
    file_name: Mapped[str] = mapped_column(String(120))
    etag: Mapped[str | None] = mapped_column(String(120))
    last_modified: Mapped[str | None] = mapped_column(String(64))
    sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(Integer)
    downloaded_at: Mapped[datetime] = mapped_column(DateTime)
    parse_status: Mapped[str] = mapped_column(String(20), default="pending")  # pending | processed | failed
    processed_at: Mapped[datetime | None] = mapped_column(DateTime)
    error: Mapped[str | None] = mapped_column(Text)
    # DFP/ITR: "complete" após verificar a cobertura do lote; "unverified" enquanto houver
    # proveniência a reconstruir. Nulo no cadastro e em arquivos não processados.
    lineage: Mapped[str | None] = mapped_column(String(20))


class SourceFileCoverage(Base):
    """Empresas já extraídas de um arquivo. Um arquivo igual é reprocessado se a watchlist crescer."""

    __tablename__ = "source_file_coverage"

    source_file_id: Mapped[int] = mapped_column(ForeignKey("source_files.id"), primary_key=True)
    cvm_code: Mapped[str] = mapped_column(ForeignKey("companies.cvm_code"), primary_key=True)
    current: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false())


class PublishedDocument(Base):
    """Documento escolhido no índice oficial e lote que fornece suas linhas vigentes."""

    __tablename__ = "published_documents"
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id"), primary_key=True)
    source_file_id: Mapped[int] = mapped_column(ForeignKey("source_files.id"))


class SourceFilePendingCompany(Base):
    """Companhias cuja participação neste lote ainda precisa ser verificada no arquivo."""

    __tablename__ = "source_file_pending_companies"

    source_file_id: Mapped[int] = mapped_column(ForeignKey("source_files.id"), primary_key=True)
    cvm_code: Mapped[str] = mapped_column(ForeignKey("companies.cvm_code"), primary_key=True)


class IngestionRun(Base):
    __tablename__ = "ingestion_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime)
    status: Mapped[str] = mapped_column(String(20))  # running | succeeded | partial | failed
    command_args_json: Mapped[str] = mapped_column(Text)
    files_checked: Mapped[int] = mapped_column(Integer, default=0)
    files_changed: Mapped[int] = mapped_column(Integer, default=0)
    files_skipped: Mapped[int] = mapped_column(Integer, default=0)
    documents_inserted: Mapped[int] = mapped_column(Integer, default=0)
    raw_rows_inserted: Mapped[int] = mapped_column(Integer, default=0)
    warnings_json: Mapped[str | None] = mapped_column(Text)
    error_summary: Mapped[str | None] = mapped_column(Text)


class Document(Base):
    """Uma entrega à CVM (DFP ou ITR) em uma versão. Versões anteriores nunca são apagadas."""

    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("cvm_code", "kind", "reference_date", "version"),
        Index("ix_documents_company_date", "cvm_code", "reference_date"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    cvm_code: Mapped[str] = mapped_column(ForeignKey("companies.cvm_code"))
    cvm_code_raw: Mapped[str | None] = mapped_column(String(10))  # como no demonstrativo, ex. 018821
    kind: Mapped[str] = mapped_column(String(3))  # DFP | ITR
    reference_date: Mapped[date] = mapped_column(Date)
    version: Mapped[int] = mapped_column(Integer)
    received_at: Mapped[date | None] = mapped_column(Date)
    cvm_document_id: Mapped[str | None] = mapped_column(String(20))
    category: Mapped[str | None] = mapped_column(String(20))
    link: Mapped[str | None] = mapped_column(String(400))
    in_cvm_index: Mapped[bool] = mapped_column(Boolean)  # False: linhas vistas sem entrada no índice oficial
    first_source_file_id: Mapped[int] = mapped_column(ForeignKey("source_files.id"))
    first_ingestion_run_id: Mapped[int] = mapped_column(ForeignKey("ingestion_runs.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime)


class RawFact(Base):
    """Linha de demonstração como publicada pela CVM, com o valor exato e o valor convertido para R$ mil."""

    __tablename__ = "raw_facts"
    __table_args__ = (
        UniqueConstraint("document_id", "statement", "scope", "source_row_key"),
        Index("ix_raw_facts_document_account", "document_id", "account_code"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id"))
    statement: Mapped[str] = mapped_column(String(10))  # BPA | BPP | DRE | DFC_MI | DFC_MD | DVA
    scope: Mapped[str] = mapped_column(String(3))  # con | ind
    group_label: Mapped[str | None] = mapped_column(String(120))
    currency: Mapped[str | None] = mapped_column(String(20))
    scale: Mapped[str | None] = mapped_column(String(20))
    exercise_order: Mapped[str] = mapped_column(String(20))  # ÚLTIMO | PENÚLTIMO, como publicado
    period_start: Mapped[date | None] = mapped_column(Date)  # nulo em saldos de balanço
    period_end: Mapped[date] = mapped_column(Date)
    account_code: Mapped[str] = mapped_column(String(40))
    account_description: Mapped[str | None] = mapped_column(Text)
    fixed_account: Mapped[bool | None] = mapped_column(Boolean)
    raw_value: Mapped[Decimal] = mapped_column(DecimalText(40))
    value_brl_thousand: Mapped[Decimal | None] = mapped_column(DecimalText(40))
    source_row_key: Mapped[str] = mapped_column(String(40))
    source_file_id: Mapped[int] = mapped_column(ForeignKey("source_files.id"))  # primeiro arquivo que trouxe a linha
    ingestion_run_id: Mapped[int] = mapped_column(ForeignKey("ingestion_runs.id"))


class RawFactSource(Base):
    """Todos os arquivos que contêm cada linha. Reconstrói o conteúdo exato de qualquer lote."""

    __tablename__ = "raw_fact_sources"
    __table_args__ = (Index("ix_raw_fact_sources_source_file", "source_file_id"),)

    raw_fact_id: Mapped[int] = mapped_column(ForeignKey("raw_facts.id"), primary_key=True)
    source_file_id: Mapped[int] = mapped_column(ForeignKey("source_files.id"), primary_key=True)


class NormalizedFact(Base):
    """Valor normalizado por companhia, período e chave, com status e documentos de origem. Derivado: recalculável."""

    __tablename__ = "normalized_facts"
    __table_args__ = (UniqueConstraint("cvm_code", "period_type", "period_end", "key", "calculation_version"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    cvm_code: Mapped[str] = mapped_column(ForeignKey("companies.cvm_code"))
    period_type: Mapped[str] = mapped_column(String(5))  # Q | Y | BP
    period_start: Mapped[date | None] = mapped_column(Date)
    period_end: Mapped[date] = mapped_column(Date)
    key: Mapped[str] = mapped_column(String(60))
    value: Mapped[Decimal | None] = mapped_column(DecimalText(40))
    status: Mapped[str] = mapped_column(String(20))  # reported | derived | missing | ambiguous
    reason: Mapped[str | None] = mapped_column(Text)
    basis: Mapped[str] = mapped_column(String(20))  # original | reapresentado
    adjusted: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    scope: Mapped[str | None] = mapped_column(String(5))  # con | ind | misto, pelos documentos de origem
    lineage_json: Mapped[str] = mapped_column(Text)  # documentos de origem
    calculation_version: Mapped[str] = mapped_column(String(10))
    created_at: Mapped[datetime] = mapped_column(DateTime)


class Metric(Base):
    """Indicador por companhia e período (Q trimestre, LTM 12 meses, Y exercício)."""

    __tablename__ = "metrics"
    __table_args__ = (UniqueConstraint("cvm_code", "period_type", "period_end", "metric_key", "formula_version"),
                      Index("ix_metrics_company_period", "cvm_code", "period_type", "period_end"))

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    cvm_code: Mapped[str] = mapped_column(ForeignKey("companies.cvm_code"))
    period_type: Mapped[str] = mapped_column(String(5))
    fiscal_year_end: Mapped[date | None] = mapped_column(Date)
    period_end: Mapped[date] = mapped_column(Date)
    metric_key: Mapped[str] = mapped_column(String(60))
    value: Mapped[Decimal | None] = mapped_column(DecimalText(40))
    unit: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20))  # reported | derived | missing | ambiguous | not_meaningful
    reason: Mapped[str | None] = mapped_column(Text)
    basis: Mapped[str] = mapped_column(String(20))
    adjusted: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())  # usa ajuste do analista
    scope: Mapped[str | None] = mapped_column(String(5))  # con | ind | misto; nulo até o próximo rebuild
    formula_version: Mapped[str] = mapped_column(String(10))
    dependencies_json: Mapped[str] = mapped_column(Text)
    calculated_at: Mapped[datetime] = mapped_column(DateTime)


class QualityIssue(Base):
    """Verificação de qualidade que não passou (alerta, nunca correção automática)."""

    __tablename__ = "quality_issues"
    __table_args__ = (Index("ix_quality_issues_company", "cvm_code", "period_end"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    cvm_code: Mapped[str] = mapped_column(ForeignKey("companies.cvm_code"))
    period_end: Mapped[date | None] = mapped_column(Date)
    rule_code: Mapped[str] = mapped_column(String(60))
    severity: Mapped[str] = mapped_column(String(10))  # info | warning | error
    message: Mapped[str] = mapped_column(Text)
    details_json: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime)


class Override(Base):
    """Ajuste manual do analista sobre um valor normalizado. Nunca é alterado nem apagado."""

    __tablename__ = "overrides"
    __table_args__ = (Index("ix_overrides_company_key", "cvm_code", "period_type", "period_end", "key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    cvm_code: Mapped[str] = mapped_column(ForeignKey("companies.cvm_code"))
    period_type: Mapped[str] = mapped_column(String(5))  # Q (fluxo do trimestre) | BP (saldo no fim do período)
    period_end: Mapped[date] = mapped_column(Date)
    key: Mapped[str] = mapped_column(String(60))
    original_value: Mapped[Decimal | None] = mapped_column(DecimalText(40))  # calculado da CVM, R$ mil
    original_status: Mapped[str] = mapped_column(String(20))
    new_value: Mapped[Decimal] = mapped_column(DecimalText(40))  # R$ mil
    reason: Mapped[str] = mapped_column(Text)
    source_reference: Mapped[str | None] = mapped_column(Text)
    author: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime)
    scope: Mapped[str | None] = mapped_column(String(5))  # base em que o ajuste foi feito: con | ind


class OverrideReversal(Base):
    """Reversão de um ajuste, registrada como evento próprio (o ajuste original permanece)."""

    __tablename__ = "override_reversals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    override_id: Mapped[int] = mapped_column(ForeignKey("overrides.id"), unique=True)
    reason: Mapped[str] = mapped_column(Text)
    author: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime)
