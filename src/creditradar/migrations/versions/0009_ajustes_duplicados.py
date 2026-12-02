"""Resolve ajustes duplicados gravados antes da trava de escrita (#028, P1.1).

Bases criadas antes da #027 podem ter dois ajustes ativos para a mesma companhia, período e conta. Fica ativo o mais
recente; os anteriores recebem um evento de substituição. Nada é apagado: a trilha dos dois registros continua.
"""

from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision = "0009_ajustes_duplicados"
down_revision = "0008_escopo_metricas"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    active = bind.execute(sa.text(
        "SELECT o.id, o.cvm_code, o.period_type, o.period_end, o.key FROM overrides o "
        "WHERE NOT EXISTS (SELECT 1 FROM override_reversals r WHERE r.override_id = o.id) ORDER BY o.id")).all()
    groups: dict[tuple, list[int]] = {}
    for oid, *key in active:
        groups.setdefault(tuple(key), []).append(oid)
    stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S.%f")  # formato do SQLAlchemy para DateTime no SQLite
    for ids in groups.values():
        latest = ids[-1]
        for oid in ids[:-1]:
            bind.execute(sa.text("INSERT INTO override_reversals (override_id, reason, author, created_at) "
                                 "VALUES (:oid, :reason, :author, :created_at)"),
                         dict(oid=oid, reason=f"Substituído pelo ajuste #{latest} (duplicidade resolvida na migração 0009)",
                              author="creditradar", created_at=stamp))


def downgrade():
    pass  # correção de dados: os eventos de substituição fazem parte da trilha e não são desfeitos
