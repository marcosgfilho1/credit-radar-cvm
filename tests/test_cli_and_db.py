import json

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from typer.testing import CliRunner

from creditradar.cli import app
from creditradar.db import head_revision, init_db, make_engine
from creditradar.models import Base
from tests.conftest import ALFA


def test_migracao_igual_ao_modelo(settings):
    engine, before, after = init_db(settings.db_path)
    assert before is None and after == head_revision(engine)
    with engine.connect() as conn:
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
    _, before, after = init_db(settings.db_path)  # idempotente
    assert before == after == head_revision(engine)


def test_caminho_com_espacos_e_acentos(tmp_path):
    engine, _, after = init_db(tmp_path / "Área de Trabalho" / "banco 100%.db")
    assert after == head_revision(engine) and engine.url.database.endswith("banco 100%.db")
    make_engine(tmp_path / "Área de Trabalho" / "banco 100%.db").dispose()


def test_fluxo_da_cli_offline(cached):
    runner = CliRunner()
    env = {"CREDITRADAR_DB": str(cached.db_path), "CREDITRADAR_CACHE_DIR": str(cached.cache_dir)}

    def run(*args):
        return runner.invoke(app, list(args), env=env)

    assert "init-db" in run("status").output  # banco ausente: orienta o usuário, sem traceback
    assert run("init-db").exit_code == 0
    assert "Catálogo vazio" in run("companies", "list").output
    result = run("companies", "add", "--cvm-code", "099001", "--offline")
    assert result.exit_code == 0 and "Incluída na watchlist" in result.output
    refused = run("companies", "add", "--cvm-code", "99002", "--offline")
    assert refused.exit_code == 1 and "--allow-inactive" in refused.output
    assert ALFA["name"] in run("companies", "list", "--watchlist").output
    dry = run("sync", "--years", "2024", "--offline", "--dry-run")
    assert dry.exit_code == 0 and "nada foi baixado" in dry.output
    first = run("sync", "--watchlist", "--years", "2024", "--offline")
    assert first.exit_code == 0, first.output
    again = run("sync", "--years", "2024", "--offline", "--json")
    data = json.loads(again.output)
    assert again.exit_code == 0 and data["raw_rows"] == 0 and data["status"] == "succeeded"
    status = json.loads(run("status", "--json").output)
    company = status["watchlist"][0]
    assert company["cvm_code"] == ALFA["code"] and {d["kind"] for d in company["documents"]} == {"DFP", "ITR"}
    assert [d["unconfirmed_in_cvm_index"] for d in company["documents"]] == [0, 0]  # 1 DFP e 2 ITR, todos no índice
    assert "sem confirmação" not in run("status").output
    assert status["last_runs"][0]["status"] == "succeeded"
    partial = run("sync", "--years", "2024:2025", "--offline")
    assert partial.exit_code == 2  # falta 2025 no cache: parcial, código de saída diferente de zero


def test_atualiza_banco_populado_na_revisao_0001(cached, fake_cvm):
    """Banco criado pela versão anterior (revisão 0001) continua legível e sincronizável após init-db."""
    from alembic import command
    from sqlalchemy import text

    from creditradar import db as dbmod
    from creditradar.pipeline.ingest import sync
    from creditradar.status import collect

    cached.db_path.parent.mkdir(parents=True, exist_ok=True)
    engine = make_engine(cached.db_path)
    cfg = dbmod._alembic_config(engine)
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "0001_initial")
        ts = "2026-11-28 10:00:00"
        conn.execute(text(
            "INSERT INTO source_files VALUES (1,'DFP',2024,'u','dfp_cia_aberta_2024.zip',NULL,NULL,'abc',1,:t,"
            "'processed',:t,NULL)"), {"t": ts})
        conn.execute(text("INSERT INTO ingestion_runs VALUES (1,:t,:t,'succeeded','{}',1,1,0,1,2,NULL,NULL)"), {"t": ts})
        conn.execute(text(
            "INSERT INTO companies VALUES ('99001','99001','00123456000191','00.123.456/0001-91','ALFA',NULL,NULL,0,"
            "'active','ATIVO','2001-01-01',NULL,NULL,NULL,:t,1,:t)"), {"t": ts})
        conn.execute(text("INSERT INTO company_status_events VALUES (1,'99001','active','ATIVO','2001-01-01',:t,1)"),
                     {"t": ts})
        conn.execute(text("INSERT INTO watchlist VALUES ('99001',1,NULL,NULL,:t)"), {"t": ts})
        conn.execute(text(
            "INSERT INTO documents VALUES (1,'99001','DFP','2024-12-31',1,'2025-02-10','1199001','DFP',NULL,1,1,1,:t)"),
            {"t": ts})
        for i, account in ((1, "3.01"), (2, "6.01")):
            conn.execute(text(
                "INSERT INTO raw_facts VALUES (:i,1,'DRE','con',NULL,'REAL','MIL','ÚLTIMO','2024-01-01','2024-12-31',"
                ":a,NULL,1,'7','7',:k,1,1)"), {"i": i, "a": account, "k": f"k{i}"})
    engine.dispose()

    migrated, before, after = init_db(cached.db_path)
    assert (before, after) == ("0001_initial", head_revision(migrated))
    engine = make_engine(cached.db_path)
    with engine.connect() as conn:
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
        assert conn.execute(text("SELECT count(*) FROM raw_facts")).scalar() == 2
        assert conn.execute(text("SELECT raw_fact_id, source_file_id FROM raw_fact_sources ORDER BY 1")).all() == [
            (1, 1), (2, 1)]
        assert conn.execute(text("SELECT allow_inactive FROM watchlist")).scalar() == 0
        assert conn.execute(text("SELECT count(*) FROM company_status_events")).scalar() == 1
        # lote migrado: marcado como não verificado e com a cobertura reaberta para reconstrução no próximo sync
        assert conn.execute(text("SELECT lineage FROM source_files WHERE id = 1")).scalar() == "unverified"
        assert conn.execute(text("SELECT count(*) FROM source_file_coverage")).scalar() == 0
    status = collect(cached)
    assert status["watchlist"][0]["cvm_code"] == ALFA["code"] and status["totals"]["raw_facts"] == 2
    report = sync(cached, [2024], offline=True, client=fake_cvm.client(cached))
    assert report.status == "succeeded"
    runner = CliRunner()
    out = runner.invoke(app, ["status"], env={"CREDITRADAR_DB": str(cached.db_path)})
    assert out.exit_code == 0 and "ALFA" in out.output
