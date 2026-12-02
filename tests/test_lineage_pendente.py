"""Regressões de proveniência do parecer #018, com lotes inteiramente sintéticos."""

import io
import json
import sqlite3
import zipfile

from alembic import command
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from creditradar import catalog
from creditradar.cli import app
from creditradar.db import _alembic_config, init_db, make_engine
from creditradar.pipeline.ingest import ensure_catalog, sync
from creditradar.status import collect
from tests.conftest import ALFA, OUTRA, cadastro_bytes, financial_zip

DFP = "dfp_cia_aberta_2024.zip"
CAD = "cad_cia_aberta.csv"


def migrate_to(settings, revision):
    engine = make_engine(settings.db_path)
    cfg = _alembic_config(engine)
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, revision)
    engine.dispose()


def legacy_database(db, fake, codes, second_zip):
    """Produz dois lotes, preservando apenas as tabelas/colunas disponíveis na 0001."""
    ensure_catalog(db, client=fake.client(db))
    with Session(make_engine(db.db_path)) as session, session.begin():
        for code in codes:
            catalog.add_to_watchlist(session, code)
    assert sync(db, [2024], client=fake.client(db)).status == "succeeded"
    fake.files[DFP] = second_zip
    assert sync(db, [2024], client=fake.client(db)).status == "succeeded"

    old = db.with_overrides(db_path=db.db_path.with_name("legado.db"))
    migrate_to(old, "0001_initial")
    with sqlite3.connect(old.db_path) as conn:
        conn.execute("ATTACH DATABASE ? AS origin", (str(db.db_path),))
        for table in ("source_files", "ingestion_runs", "companies", "watchlist", "company_status_events",
                      "source_file_coverage", "documents", "raw_facts"):
            columns = ", ".join(row[1] for row in conn.execute(f"PRAGMA main.table_info({table})"))
            conn.execute(f"INSERT INTO main.{table} ({columns}) SELECT {columns} FROM origin.{table}")
    return old


def dfp_states(settings):
    with sqlite3.connect(settings.db_path) as conn:
        return conn.execute("""
            SELECT s.lineage, count(l.raw_fact_id) FROM source_files s
            LEFT JOIN raw_fact_sources l ON l.source_file_id = s.id
            WHERE s.dataset = 'DFP' GROUP BY s.id ORDER BY s.id
        """).fetchall()


def rebuild(settings, fake):
    report = sync(settings, [2024], client=fake.client(settings))
    assert (report.status, report.documents, report.raw_rows) == ("succeeded", 0, 0)


def test_cnpj_divergente_mantem_lote_pendente_ate_cinco_vinculos(db, fake_cvm):
    code = ALFA["code"]
    old = legacy_database(db, fake_cvm, [code], financial_zip("DFP", 2024, revenue=1437))
    migrate_to(old, "0003_proveniencia_lotes")
    # Estado já observado na 0003: rótulo completo, um vínculo e nenhuma companhia coberta.
    with sqlite3.connect(old.db_path) as conn:
        conn.execute("UPDATE source_files SET lineage='complete' WHERE id=(SELECT max(id) FROM source_files WHERE dataset='DFP')")
    init_db(old.db_path)
    assert dfp_states(old) == [("unverified", 5), ("unverified", 1)]

    fake_cvm.files[CAD] = cadastro_bytes(alfa={"CNPJ_CIA": "00.123.456/0001-92"})
    rebuild(old, fake_cvm)
    assert dfp_states(old)[1] == ("unverified", 1)
    env = {"CREDITRADAR_DB": str(old.db_path)}
    runner = CliRunner()
    status = json.loads(runner.invoke(app, ["status", "--json"], env=env).output)
    pending = [lot for lot in status["pending_lineage"] if lot["file_name"] == DFP]
    assert len(pending) == 2 and all(lot["pending_cvm_codes"] == [code] for lot in pending)
    assert pending[0]["sha256"] != pending[1]["sha256"]
    out = runner.invoke(app, ["status"], env=env)
    assert out.exit_code == 0 and f"{DFP} ({pending[1]['sha256'][:12]}) | CVM a verificar: {code}" in out.output

    fake_cvm.files[CAD] = cadastro_bytes()
    rebuild(old, fake_cvm)
    assert dfp_states(old) == [("unverified", 5), ("complete", 5)]
    assert collect(old)["unverified_lots"] == 1


def test_watchlist_reduzida_so_conclui_com_oito_vinculos(db, fake_cvm):
    old = legacy_database(db, fake_cvm, [ALFA["code"], OUTRA["code"]], financial_zip("DFP", 2024, revenue=1437))
    init_db(old.db_path)
    with Session(make_engine(old.db_path)) as session, session.begin():
        catalog.remove_from_watchlist(session, ALFA["code"])
    for _ in range(2):
        rebuild(old, fake_cvm)
        assert dfp_states(old) == [("unverified", 8), ("unverified", 4)]
        latest = [lot for lot in collect(old)["pending_lineage"] if lot["file_name"] == DFP][-1]
        assert latest["pending_cvm_codes"] == [ALFA["code"]]
    with Session(make_engine(old.db_path)) as session, session.begin():
        catalog.add_to_watchlist(session, ALFA["code"])
    rebuild(old, fake_cvm)
    assert dfp_states(old) == [("unverified", 8), ("complete", 8)]
    assert collect(old)["unverified_lots"] == 1


def test_lote_republicado_sem_fatos_novos_recupera_watchlist_do_run(db, fake_cvm):
    # Só muda o contêiner ZIP. A 0001 gravou o hash e o run, mas nenhum fato/documento novo.
    repacked = io.BytesIO(fake_cvm.files[DFP])
    with zipfile.ZipFile(repacked, "a") as archive:
        archive.comment = b"segunda publicacao"
    old = legacy_database(db, fake_cvm, [ALFA["code"], OUTRA["code"]], repacked.getvalue())
    init_db(old.db_path)
    pending = [lot for lot in collect(old)["pending_lineage"] if lot["file_name"] == DFP]
    assert dfp_states(old)[1] == ("unverified", 0)
    assert pending[1]["pending_cvm_codes"] == [ALFA["code"], OUTRA["code"]]
    rebuild(old, fake_cvm)
    assert dfp_states(old)[1] == ("complete", 8)
