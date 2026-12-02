"""Fase 2: fatos normalizados, indicadores e verificações de qualidade (tabelas derivadas, recalculáveis).

Revision ID: 0005_motor_financeiro
Revises: 0004_lineage_pendente
Create Date: 2026-11-30
"""

import sqlalchemy as sa
from alembic import op

revision = "0005_motor_financeiro"
down_revision = "0004_lineage_pendente"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "normalized_facts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("cvm_code", sa.String(10), sa.ForeignKey("companies.cvm_code"), nullable=False),
        sa.Column("period_type", sa.String(5), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=True),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("key", sa.String(60), nullable=False),
        sa.Column("value", sa.String(40), nullable=True),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("basis", sa.String(20), nullable=False),
        sa.Column("lineage_json", sa.Text(), nullable=False),
        sa.Column("calculation_version", sa.String(10), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("cvm_code", "period_type", "period_end", "key", "calculation_version"),
    )
    op.create_table(
        "metrics",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("cvm_code", sa.String(10), sa.ForeignKey("companies.cvm_code"), nullable=False),
        sa.Column("period_type", sa.String(5), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("metric_key", sa.String(60), nullable=False),
        sa.Column("value", sa.String(40), nullable=True),
        sa.Column("unit", sa.String(20), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("basis", sa.String(20), nullable=False),
        sa.Column("formula_version", sa.String(10), nullable=False),
        sa.Column("dependencies_json", sa.Text(), nullable=False),
        sa.Column("calculated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("cvm_code", "period_type", "period_end", "metric_key", "formula_version"),
    )
    op.create_index("ix_metrics_company_period", "metrics", ["cvm_code", "period_type", "period_end"])
    op.create_table(
        "quality_issues",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("cvm_code", sa.String(10), sa.ForeignKey("companies.cvm_code"), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=True),
        sa.Column("rule_code", sa.String(60), nullable=False),
        sa.Column("severity", sa.String(10), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("details_json", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_quality_issues_company", "quality_issues", ["cvm_code", "period_end"])


def downgrade():
    op.drop_index("ix_quality_issues_company", table_name="quality_issues")
    op.drop_table("quality_issues")
    op.drop_index("ix_metrics_company_period", table_name="metrics")
    op.drop_table("metrics")
    op.drop_table("normalized_facts")
