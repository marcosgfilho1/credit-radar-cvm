"""Correções da revisão da Fase 1: exceção D6 na watchlist, código bruto do documento, proveniência por lote e
histórico cadastral por mudança.

Bancos criados na revisão 0001 mantêm todos os dados. Cada linha existente é ligada ao arquivo de origem que o
banco já registrava. O código bruto de documentos antigos fica nulo até o arquivo ser reprocessado.

Revision ID: 0002_revisao_fase1
Revises: 0001_initial
Create Date: 2026-11-30
"""

import sqlalchemy as sa
from alembic import op

revision = "0002_revisao_fase1"
down_revision = "0001_initial"
branch_labels = None
depends_on = None

EVENT_COLUMNS = "id, cvm_code, registration_status, registration_status_raw, status_since, observed_at, source_file_id"


def _events_table(name, unique):
    args = [
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("cvm_code", sa.String(10), sa.ForeignKey("companies.cvm_code"), nullable=False),
        sa.Column("registration_status", sa.String(20), nullable=False),
        sa.Column("registration_status_raw", sa.String(80), nullable=True),
        sa.Column("status_since", sa.Date(), nullable=True),
        sa.Column("observed_at", sa.DateTime(), nullable=False),
        sa.Column("source_file_id", sa.Integer(), sa.ForeignKey("source_files.id"), nullable=True),
    ]
    if unique:
        args.append(sa.UniqueConstraint("cvm_code", "registration_status_raw", "status_since"))
    op.create_table(name, *args)


def _rebuild_events(unique):
    _events_table("company_status_events_tmp", unique)
    op.execute(f"INSERT INTO company_status_events_tmp ({EVENT_COLUMNS}) SELECT {EVENT_COLUMNS} FROM company_status_events")
    op.drop_index("ix_company_status_events_cvm_code", table_name="company_status_events")
    op.drop_table("company_status_events")
    op.rename_table("company_status_events_tmp", "company_status_events")
    op.create_index("ix_company_status_events_cvm_code", "company_status_events", ["cvm_code"])


def upgrade():
    op.add_column("watchlist", sa.Column("allow_inactive", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("documents", sa.Column("cvm_code_raw", sa.String(10), nullable=True))
    op.create_table(
        "raw_fact_sources",
        sa.Column("raw_fact_id", sa.Integer(), sa.ForeignKey("raw_facts.id"), primary_key=True),
        sa.Column("source_file_id", sa.Integer(), sa.ForeignKey("source_files.id"), primary_key=True),
    )
    op.create_index("ix_raw_fact_sources_source_file", "raw_fact_sources", ["source_file_id"])
    op.execute("INSERT INTO raw_fact_sources (raw_fact_id, source_file_id) SELECT id, source_file_id FROM raw_facts")
    # O histórico passa a registrar cada mudança, inclusive a volta a uma situação já vista: sai a unicidade.
    _rebuild_events(unique=False)


def downgrade():
    _rebuild_events(unique=True)
    op.drop_index("ix_raw_fact_sources_source_file", table_name="raw_fact_sources")
    op.drop_table("raw_fact_sources")
    with op.batch_alter_table("documents") as batch:
        batch.drop_column("cvm_code_raw")
    with op.batch_alter_table("watchlist") as batch:
        batch.drop_column("allow_inactive")
