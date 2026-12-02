"""Registra o lote confirmado que sustenta cada entrega usada pelo motor."""

import sqlalchemy as sa
from alembic import op

revision = "0007_lote_vigente"
down_revision = "0006_ajustes_analista"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("source_file_coverage", sa.Column("current", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("metrics", sa.Column("fiscal_year_end", sa.Date()))
    op.create_table(
        "published_documents",
        sa.Column("document_id", sa.Integer(), sa.ForeignKey("documents.id"), primary_key=True),
        sa.Column("source_file_id", sa.Integer(), sa.ForeignKey("source_files.id"), nullable=False),
    )
    # O legado não guardava a presença no índice por hash. Só um único lote processado é inequívoco.
    op.execute("""
        INSERT INTO published_documents (document_id, source_file_id)
        SELECT d.id, s.id FROM documents d
        JOIN source_files s ON s.id = d.first_source_file_id
        JOIN source_file_coverage c ON c.source_file_id = s.id AND c.cvm_code = d.cvm_code
        WHERE d.in_cvm_index AND s.parse_status = 'processed'
          AND NOT EXISTS (SELECT 1 FROM source_files b WHERE b.dataset = s.dataset AND b.year = s.year
                          AND b.parse_status = 'processed' AND b.id != s.id)
          AND NOT EXISTS (SELECT 1 FROM documents v WHERE v.cvm_code = d.cvm_code AND v.kind = d.kind
                          AND v.reference_date = d.reference_date AND v.in_cvm_index AND v.version > d.version)
    """)
    # Até o primeiro sync da 0007, métricas do motor anterior precisam de rebuild.
    for table in ("metrics", "normalized_facts", "quality_issues"):
        op.execute(sa.text(f"DELETE FROM {table}"))


def downgrade():
    with op.batch_alter_table("metrics") as batch:
        batch.drop_column("fiscal_year_end")
    op.drop_table("published_documents")
    with op.batch_alter_table("source_file_coverage") as batch:
        batch.drop_column("current")
