"""Preserva as companhias que faltam verificar em cada lote DFP/ITR."""

import sqlalchemy as sa
from alembic import op

revision = "0004_lineage_pendente"
down_revision = "0003_proveniencia_lotes"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "source_file_pending_companies",
        sa.Column("source_file_id", sa.Integer(), sa.ForeignKey("source_files.id"), primary_key=True),
        sa.Column("cvm_code", sa.String(10), sa.ForeignKey("companies.cvm_code"), primary_key=True),
    )
    # A 0003 apagou a cobertura legada. Um lote republicado pode ter reutilizado
    # TODOS os fatos de uma companhia, sem nenhum vínculo que a identifique nele.
    # Na ausência de manifesto por run/hash, consideramos também as watchlists
    # das execuções daquele ano entre o download e o último processamento.
    op.execute("""
        WITH runs AS (
            SELECT id, started_at, ended_at, files_changed, command_args_json,
                   LEAD(started_at) OVER (ORDER BY id) AS next_start
            FROM ingestion_runs
        ), lot_runs(file_id, run_id) AS (
            SELECT source_file_id, ingestion_run_id FROM raw_facts
            UNION
            SELECT first_source_file_id, first_ingestion_run_id FROM documents
            UNION
            SELECT s.id, r.id
            FROM source_files s JOIN runs r
              ON r.started_at <= COALESCE(s.processed_at, s.downloaded_at)
             AND COALESCE(r.ended_at, r.next_start, s.downloaded_at) >= s.downloaded_at
            WHERE s.dataset IN ('ITR', 'DFP') AND (r.files_changed > 0 OR r.ended_at IS NULL)
              AND s.year IN (SELECT value FROM json_each(r.command_args_json, '$.years'))
        ), historical(file_id, cvm_code) AS (
            SELECT l.source_file_id, d.cvm_code FROM raw_fact_sources l
            JOIN raw_facts f ON f.id = l.raw_fact_id JOIN documents d ON d.id = f.document_id
            UNION
            SELECT first_source_file_id, cvm_code FROM documents
            UNION
            SELECT lr.file_id, w.value FROM lot_runs lr
            JOIN ingestion_runs r ON r.id = lr.run_id
            JOIN json_each(r.command_args_json, '$.watchlist') w
        )
        INSERT INTO source_file_pending_companies (source_file_id, cvm_code)
        SELECT h.file_id, h.cvm_code FROM historical h
        JOIN companies c ON c.cvm_code = h.cvm_code
        JOIN source_files s ON s.id = h.file_id
        WHERE s.dataset IN ('ITR', 'DFP') AND s.parse_status = 'processed'
          AND NOT EXISTS (
              SELECT 1 FROM source_file_coverage v
              WHERE v.source_file_id = h.file_id AND v.cvm_code = h.cvm_code
          )
    """)
    # Inclui lotes que a versão 0003 já havia marcado como completos cedo demais.
    op.execute("""
        UPDATE source_files SET lineage = 'unverified'
        WHERE id IN (SELECT source_file_id FROM source_file_pending_companies)
    """)


def downgrade():
    op.drop_table("source_file_pending_companies")
