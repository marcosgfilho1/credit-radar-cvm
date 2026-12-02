"""Escopo (consolidado ou individual) que sustenta cada indicador, para o painel sinalizar comparações (#026, P1.4)."""

import sqlalchemy as sa
from alembic import op

revision = "0008_escopo_metricas"
down_revision = "0007_lote_vigente"
branch_labels = None
depends_on = None


def upgrade():
    # Nulo até o próximo `creditradar rebuild` ou `sync`, que gravam o escopo de cada período.
    op.add_column("metrics", sa.Column("scope", sa.String(5)))


def downgrade():
    with op.batch_alter_table("metrics") as batch:
        batch.drop_column("scope")
