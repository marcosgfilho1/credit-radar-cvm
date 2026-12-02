"""Reconcilia a origem dos ajustes anteriores com os lotes conhecidos na data da criação."""

from alembic import op

revision = "0011_origem_historica_ajustes"
down_revision = "0010_base_dos_ajustes"
branch_labels = None
depends_on = None


def upgrade():
    # A 0010 atribuiu a base vigente inclusive a ajustes antigos. Ela não deixou marca que
    # permita distingui-los dos ajustes criados depois. Reexaminar ambos sem usar metrics.
    # Cada hash e versão é um possível retrato. A presença de consolidado tem a mesma
    # precedência usada no motor. A publicação atual não prova qual retrato estava vigente.
    op.execute("""
        WITH snapshots AS (
            SELECT o.id, d.id AS document_id, sf.id AS file_id,
                   CASE WHEN sf.lineage IS NOT 'complete' THEN 'unknown'
                        WHEN MAX(r.scope = 'con') THEN 'con' ELSE 'ind' END AS scope
            FROM overrides o
            JOIN documents d ON d.cvm_code = o.cvm_code AND d.reference_date = o.period_end
                            AND d.created_at <= o.created_at
            JOIN raw_facts r ON r.document_id = d.id
            JOIN raw_fact_sources link ON link.raw_fact_id = r.id
            JOIN source_files sf ON sf.id = link.source_file_id AND sf.downloaded_at <= o.created_at
            GROUP BY o.id, d.id, sf.id
        ), proven AS (
            SELECT id, MIN(scope) AS scope FROM snapshots GROUP BY id
            HAVING MIN(scope) = MAX(scope) AND MIN(scope) IN ('con', 'ind')
        )
        UPDATE overrides SET scope = (
            SELECT p.scope FROM proven p WHERE p.id = overrides.id
            AND NOT EXISTS (
                SELECT 1 FROM source_files sf
                WHERE sf.dataset IN ('DFP', 'ITR') AND sf.year = CAST(substr(overrides.period_end, 1, 4) AS INTEGER)
                  AND sf.downloaded_at <= overrides.created_at AND sf.lineage = 'unverified'
            )
        )
    """)
    # init-db recalcula os resultados materializados com o motor instalado, após as migrações.
    op.get_context().config.attributes["rebuild_materialized"] = True


def downgrade():
    # O esquema é idêntico. Conservar a base comprovada ou pendente ao voltar para a 0010.
    pass
