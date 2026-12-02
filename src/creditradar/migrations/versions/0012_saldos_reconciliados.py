"""Recupera a base de saldos reportados cujo valor original distingue as versões históricas."""

from decimal import Decimal

import sqlalchemy as sa
from alembic import op

revision = "0012_saldos_reconciliados"
down_revision = "0011_origem_historica_ajustes"
branch_labels = None
depends_on = None

# Contas fixas de BP aceitas nas versões anteriores. Congeladas para a migração.
ACCOUNTS = {
    "ativo_total": "1", "ativo_circulante": "1.01", "caixa": "1.01.01", "aplicacoes_cp": "1.01.02",
    "passivo_total": "2", "passivo_circulante": "2.01", "emprestimos_cp": "2.01.04",
    "passivo_nao_circulante": "2.02", "emprestimos_lp": "2.02.01", "patrimonio_liquido": "2.03",
}

# Uma linha por documento, hash e base. A base do documento depende de todas as contas,
# mesmo se faltar a rubrica ajustada. Valores monetários permanecem texto decimal exato.
SNAPSHOTS = sa.text("""
    SELECT d.id, d.kind, d.version, d.in_cvm_index, d.received_at, sf.id AS file_id, sf.lineage, r.scope,
           GROUP_CONCAT(DISTINCT CASE WHEN r.statement = :statement AND r.account_code = :account
                AND r.period_start IS NULL AND r.period_end = :end THEN r.value_brl_thousand END) AS amounts
    FROM documents d
    JOIN raw_facts r ON r.document_id = d.id
    JOIN raw_fact_sources link ON link.raw_fact_id = r.id
    JOIN source_files sf ON sf.id = link.source_file_id
    WHERE d.cvm_code = :company AND d.reference_date = :end AND d.created_at <= :created
      AND sf.downloaded_at <= :created
    GROUP BY d.id, sf.id, r.scope
""")


def _proven_scope(rows, original, created):
    snapshots = {}
    for row in rows:
        if row.lineage != "complete" or row.scope not in ("con", "ind"):
            return None
        key = (row.id, row.file_id)
        if key not in snapshots or row.scope == "con":
            snapshots[key] = row
    confirmed = [r for r in snapshots.values() if r.in_cvm_index and (not r.received_at or r.received_at <= created[:10])]
    if not confirmed or len({r.kind for r in snapshots.values()}) != 1:
        return None
    latest = max(r.version for r in confirmed)
    latest_scopes = {r.scope for r in confirmed if r.version == latest}
    if len(latest_scopes) != 1:
        return None
    scope = latest_scopes.pop()
    for r in snapshots.values():
        values = {Decimal(v) for v in r.amounts.split(",")} if r.amounts else set()
        if r.version == latest and values != {original}:
            return None
        if r.scope != scope and original in values:
            return None
    return scope


def upgrade():
    conn = op.get_bind()
    # Uma substituição antiga podia herdar o valor original de outra base (#036).
    # Nessa cadeia, o valor por si só não é uma prova independente de origem.
    pending = conn.execute(sa.text("""
        SELECT o.id, o.cvm_code, o.period_end, o.key, o.original_value, o.created_at FROM overrides o
        WHERE o.scope IS NULL AND o.period_type = 'BP' AND o.original_status = 'reported'
          AND o.original_value IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM overrides older LEFT JOIN override_reversals rev ON rev.override_id = older.id
                          WHERE older.id < o.id AND older.cvm_code = o.cvm_code
                          AND older.period_end = o.period_end AND older.period_type = o.period_type AND older.key = o.key
                          AND (rev.created_at IS NULL OR rev.created_at >= o.created_at))
          AND NOT EXISTS (SELECT 1 FROM source_files f WHERE f.dataset IN ('DFP', 'ITR')
                          AND f.year = CAST(substr(o.period_end, 1, 4) AS INTEGER)
                          AND f.downloaded_at <= o.created_at AND f.lineage = 'unverified')
    """)).all()
    for event in pending:
        account = ACCOUNTS.get(event.key)
        if account is None:
            continue
        rows = conn.execute(SNAPSHOTS, dict(company=event.cvm_code, end=event.period_end, created=event.created_at,
                                            account=account, statement="BPA" if account.startswith("1") else "BPP"))
        scope = _proven_scope(rows, Decimal(event.original_value), event.created_at)
        if scope:
            conn.execute(sa.text("UPDATE overrides SET scope = :scope WHERE id = :id"), dict(scope=scope, id=event.id))
    op.get_context().config.attributes["rebuild_override_companies"] = True


def downgrade():
    # Sem mudança de esquema. Conservar a origem reconciliada na volta à 0011.
    pass
