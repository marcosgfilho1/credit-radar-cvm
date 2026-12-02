"""Fase 1: catálogo, watchlist, arquivos de origem, execuções, documentos e fatos brutos.

Revision ID: 0001_initial
Revises:
Create Date: 2026-11-28
"""

import sqlalchemy as sa
from alembic import op

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "source_files",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("dataset", sa.String(10), nullable=False),
        sa.Column("year", sa.Integer(), nullable=True),
        sa.Column("url", sa.String(300), nullable=False),
        sa.Column("file_name", sa.String(120), nullable=False),
        sa.Column("etag", sa.String(120), nullable=True),
        sa.Column("last_modified", sa.String(64), nullable=True),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("downloaded_at", sa.DateTime(), nullable=False),
        sa.Column("parse_status", sa.String(20), nullable=False),
        sa.Column("processed_at", sa.DateTime(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.UniqueConstraint("url", "sha256"),
    )
    op.create_table(
        "ingestion_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("ended_at", sa.DateTime(), nullable=True),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("command_args_json", sa.Text(), nullable=False),
        sa.Column("files_checked", sa.Integer(), nullable=False),
        sa.Column("files_changed", sa.Integer(), nullable=False),
        sa.Column("files_skipped", sa.Integer(), nullable=False),
        sa.Column("documents_inserted", sa.Integer(), nullable=False),
        sa.Column("raw_rows_inserted", sa.Integer(), nullable=False),
        sa.Column("warnings_json", sa.Text(), nullable=True),
        sa.Column("error_summary", sa.Text(), nullable=True),
    )
    op.create_table(
        "companies",
        sa.Column("cvm_code", sa.String(10), primary_key=True),
        sa.Column("cvm_code_raw", sa.String(10), nullable=False),
        sa.Column("cnpj", sa.String(14), nullable=False),
        sa.Column("cnpj_raw", sa.String(20), nullable=False),
        sa.Column("corporate_name", sa.String(255), nullable=False),
        sa.Column("trade_name", sa.String(255), nullable=True),
        sa.Column("sector", sa.String(255), nullable=True),
        sa.Column("financial_entity", sa.Boolean(), nullable=False),
        sa.Column("registration_status", sa.String(20), nullable=False),
        sa.Column("registration_status_raw", sa.String(80), nullable=True),
        sa.Column("status_since", sa.Date(), nullable=True),
        sa.Column("registered_at", sa.Date(), nullable=True),
        sa.Column("cancelled_at", sa.Date(), nullable=True),
        sa.Column("markets", sa.String(120), nullable=True),
        sa.Column("catalog_snapshot_at", sa.DateTime(), nullable=False),
        sa.Column("source_file_id", sa.Integer(), sa.ForeignKey("source_files.id"), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_companies_cnpj", "companies", ["cnpj"])
    op.create_table(
        "company_status_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("cvm_code", sa.String(10), sa.ForeignKey("companies.cvm_code"), nullable=False),
        sa.Column("registration_status", sa.String(20), nullable=False),
        sa.Column("registration_status_raw", sa.String(80), nullable=True),
        sa.Column("status_since", sa.Date(), nullable=True),
        sa.Column("observed_at", sa.DateTime(), nullable=False),
        sa.Column("source_file_id", sa.Integer(), sa.ForeignKey("source_files.id"), nullable=True),
        sa.UniqueConstraint("cvm_code", "registration_status_raw", "status_since"),
    )
    op.create_index("ix_company_status_events_cvm_code", "company_status_events", ["cvm_code"])
    op.create_table(
        "watchlist",
        sa.Column("cvm_code", sa.String(10), sa.ForeignKey("companies.cvm_code"), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("label", sa.String(120), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("added_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "source_file_coverage",
        sa.Column("source_file_id", sa.Integer(), sa.ForeignKey("source_files.id"), primary_key=True),
        sa.Column("cvm_code", sa.String(10), sa.ForeignKey("companies.cvm_code"), primary_key=True),
    )
    op.create_table(
        "documents",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("cvm_code", sa.String(10), sa.ForeignKey("companies.cvm_code"), nullable=False),
        sa.Column("kind", sa.String(3), nullable=False),
        sa.Column("reference_date", sa.Date(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("received_at", sa.Date(), nullable=True),
        sa.Column("cvm_document_id", sa.String(20), nullable=True),
        sa.Column("category", sa.String(20), nullable=True),
        sa.Column("link", sa.String(400), nullable=True),
        sa.Column("in_cvm_index", sa.Boolean(), nullable=False),
        sa.Column("first_source_file_id", sa.Integer(), sa.ForeignKey("source_files.id"), nullable=False),
        sa.Column("first_ingestion_run_id", sa.Integer(), sa.ForeignKey("ingestion_runs.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("cvm_code", "kind", "reference_date", "version"),
    )
    op.create_index("ix_documents_company_date", "documents", ["cvm_code", "reference_date"])
    op.create_table(
        "raw_facts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("document_id", sa.Integer(), sa.ForeignKey("documents.id"), nullable=False),
        sa.Column("statement", sa.String(10), nullable=False),
        sa.Column("scope", sa.String(3), nullable=False),
        sa.Column("group_label", sa.String(120), nullable=True),
        sa.Column("currency", sa.String(20), nullable=True),
        sa.Column("scale", sa.String(20), nullable=True),
        sa.Column("exercise_order", sa.String(20), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=True),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("account_code", sa.String(40), nullable=False),
        sa.Column("account_description", sa.Text(), nullable=True),
        sa.Column("fixed_account", sa.Boolean(), nullable=True),
        sa.Column("raw_value", sa.String(40), nullable=False),
        sa.Column("value_brl_thousand", sa.String(40), nullable=True),
        sa.Column("source_row_key", sa.String(40), nullable=False),
        sa.Column("source_file_id", sa.Integer(), sa.ForeignKey("source_files.id"), nullable=False),
        sa.Column("ingestion_run_id", sa.Integer(), sa.ForeignKey("ingestion_runs.id"), nullable=False),
        sa.UniqueConstraint("document_id", "statement", "scope", "source_row_key"),
    )
    op.create_index("ix_raw_facts_document_account", "raw_facts", ["document_id", "account_code"])


def downgrade():
    for table in ("raw_facts", "documents", "source_file_coverage", "watchlist", "company_status_events",
                  "companies", "ingestion_runs", "source_files"):
        op.drop_table(table)
