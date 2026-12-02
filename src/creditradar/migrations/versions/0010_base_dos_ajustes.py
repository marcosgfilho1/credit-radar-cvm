"""Base (consolidado ou individual) em que cada ajuste foi feito e escopo dos fatos normalizados (#034, P1).

Um ajuste não pode atravessar automaticamente para outra base quando a CVM passa a publicar o documento da data em
outro escopo. Para os ajustes já gravados, a base vem do escopo vigente do período no momento da atualização.
"""

import sqlalchemy as sa
from alembic import op

revision = "0010_base_dos_ajustes"
down_revision = "0009_ajustes_duplicados"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("overrides", sa.Column("scope", sa.String(5)))
    op.add_column("normalized_facts", sa.Column("scope", sa.String(5)))
    # saldo (BP): escopo do balanço da data; fluxo (Q): escopo do trimestre
    op.execute("""
        UPDATE overrides SET scope = (
            SELECT m.scope FROM metrics m
            WHERE m.cvm_code = overrides.cvm_code AND m.period_type = 'Q' AND m.period_end = overrides.period_end
              AND m.metric_key = CASE WHEN overrides.period_type = 'BP' THEN 'liquidez_corrente' ELSE 'receita' END
              AND m.scope IN ('con', 'ind'))
    """)


def downgrade():
    with op.batch_alter_table("normalized_facts") as batch:
        batch.drop_column("scope")
    with op.batch_alter_table("overrides") as batch:
        batch.drop_column("scope")
