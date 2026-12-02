"""Proveniência por lote verificável: `source_files.lineage`.

Bancos que vieram da revisão 0001 só têm, para cada fato, o vínculo com o primeiro arquivo que o trouxe (preenchido
pela 0002). Um lote republicado depois pode estar incompleto em `raw_fact_sources`. Esta migração marca todos os lotes
DFP/ITR já processados como `unverified` e reabre a cobertura deles: a próxima sincronização normal reprocessa o arquivo
disponível, reconstrói os vínculos sem inserir fatos e marca o lote como `complete`. Lotes cujo arquivo não está mais
disponível continuam `unverified`, distinguíveis de lotes completos.

Revision ID: 0003_proveniencia_lotes
Revises: 0002_revisao_fase1
Create Date: 2026-11-30
"""

import sqlalchemy as sa
from alembic import op

revision = "0003_proveniencia_lotes"
down_revision = "0002_revisao_fase1"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("source_files", sa.Column("lineage", sa.String(20), nullable=True))
    op.execute("UPDATE source_files SET lineage = 'unverified' "
               "WHERE dataset IN ('DFP', 'ITR') AND parse_status = 'processed'")
    op.execute("DELETE FROM source_file_coverage WHERE source_file_id IN "
               "(SELECT id FROM source_files WHERE lineage = 'unverified')")


def downgrade():
    with op.batch_alter_table("source_files") as batch:
        batch.drop_column("lineage")
