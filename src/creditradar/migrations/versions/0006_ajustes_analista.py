"""Fase 3: ajustes manuais auditáveis (append-only) e marcação de indicadores ajustados.

Revision ID: 0006_ajustes_analista
Revises: 0005_motor_financeiro
Create Date: 2026-11-30
"""

import sqlalchemy as sa
from alembic import op

revision = "0006_ajustes_analista"
down_revision = "0005_motor_financeiro"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("metrics", sa.Column("adjusted", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("normalized_facts", sa.Column("adjusted", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_table(
        "overrides",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("cvm_code", sa.String(10), sa.ForeignKey("companies.cvm_code"), nullable=False),
        sa.Column("period_type", sa.String(5), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("key", sa.String(60), nullable=False),
        sa.Column("original_value", sa.String(40), nullable=True),
        sa.Column("original_status", sa.String(20), nullable=False),
        sa.Column("new_value", sa.String(40), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("source_reference", sa.Text(), nullable=True),
        sa.Column("author", sa.String(120), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_overrides_company_key", "overrides", ["cvm_code", "period_type", "period_end", "key"])
    op.create_table(
        "override_reversals",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("override_id", sa.Integer(), sa.ForeignKey("overrides.id"), nullable=False, unique=True),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("author", sa.String(120), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )


def downgrade():
    op.drop_table("override_reversals")
    op.drop_index("ix_overrides_company_key", table_name="overrides")
    op.drop_table("overrides")
    with op.batch_alter_table("normalized_facts") as batch:
        batch.drop_column("adjusted")
    with op.batch_alter_table("metrics") as batch:
        batch.drop_column("adjusted")
