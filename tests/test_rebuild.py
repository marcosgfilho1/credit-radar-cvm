"""Persistência e CLI do motor financeiro, com as fixtures sintéticas de ingestão."""

import json

from sqlalchemy import select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from creditradar import catalog
from creditradar.cli import app
from creditradar.db import make_engine
from creditradar.finance.rebuild import rebuild
from creditradar.models import Metric, NormalizedFact, RawFact
from creditradar.pipeline.ingest import ensure_catalog, sync
from tests.conftest import ALFA


def _snapshot(settings):
    with Session(make_engine(settings.db_path)) as s:
        return sorted((m.period_type, str(m.period_end), m.metric_key, str(m.value), m.status)
                      for m in s.scalars(select(Metric)))


def test_rebuild_e_idempotente_e_nao_toca_dados_brutos(db, fake_cvm):
    ensure_catalog(db, client=fake_cvm.client(db))
    with Session(make_engine(db.db_path)) as s, s.begin():
        catalog.add_to_watchlist(s, ALFA["code"])
    sync(db, [2024], client=fake_cvm.client(db))
    engine = make_engine(db.db_path)
    with Session(engine) as s:
        raw_before = sorted((r.id, str(r.raw_value)) for r in s.scalars(select(RawFact)))
    with Session(engine) as s, s.begin():
        stats = rebuild(s)
    first = _snapshot(db)
    with Session(engine) as s, s.begin():
        rebuild(s)
    assert _snapshot(db) == first and stats[0].metrics > 0
    with Session(engine) as s:
        assert sorted((r.id, str(r.raw_value)) for r in s.scalars(select(RawFact))) == raw_before
        receita = s.scalars(select(NormalizedFact).where(NormalizedFact.key == "receita",
                                                         NormalizedFact.period_type == "Q")).all()
    ordered = sorted(receita, key=lambda n: n.period_end)
    assert [n.value for n in ordered[:2]] == [1000, 1000]  # 1T e 2T (2000 − 1000)
    assert ordered[2].value is None and ordered[2].status == "missing"  # sem ITR de setembro, o 4T não é derivado


def test_cli_recalcula_no_sync_e_mostra_indicadores(cached):
    runner = CliRunner()
    env = {"CREDITRADAR_DB": str(cached.db_path), "CREDITRADAR_CACHE_DIR": str(cached.cache_dir)}

    def run(*args):
        return runner.invoke(app, list(args), env=env)

    assert run("init-db").exit_code == 0
    assert run("companies", "add", "--cvm-code", ALFA["code"], "--offline").exit_code == 0
    out = run("sync", "--years", "2024", "--offline")
    assert out.exit_code == 0 and "Indicadores recalculados" in out.output
    table = run("metrics", "--cvm-code", ALFA["code"], "--period", "Q")
    assert table.exit_code == 0 and "Receita líquida" in table.output and "1,0" in table.output
    assert "n/d[" in table.output  # sem D&A na fixture: EBITDA indisponível, com o motivo numerado
    data = json.loads(run("metrics", "--cvm-code", ALFA["code"], "--period", "Q", "--json").output)
    ebitda = next(r for r in data["rows"] if r["key"] == "ebitda")
    assert all(c["status"] == "missing" for c in ebitda["cells"])
    assert run("validate").exit_code == 0
    assert "períodos" in run("rebuild").output
    assert run("metrics", "--cvm-code", ALFA["code"], "--period", "X").exit_code == 1
