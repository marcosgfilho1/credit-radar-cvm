"""Aceite opt-in do pacote instalado, em pasta vazia e com os dados públicos do roteiro do README."""

import csv
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

import creditradar

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(os.environ.get("CREDITRADAR_LIVE") != "1", reason="defina CREDITRADAR_LIVE=1"),
]


def test_instalacao_carteira_e_cinco_paginas(tmp_path, monkeypatch):
    work = tmp_path / "Avaliação do radar"
    work.mkdir()
    monkeypatch.chdir(work)
    for key in ("CREDITRADAR_DB", "CREDITRADAR_CACHE_DIR", "CREDITRADAR_CVM_BASE_URL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("PYTHONUTF8", "1")

    def cli(*args):
        result = subprocess.run([sys.executable, "-X", "utf8", "-I", "-m", "creditradar", *args],
                                capture_output=True, encoding="utf-8", timeout=900)
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout

    cli("init-db")
    assert (work / "data/creditradar.db").is_file()
    codes = "18821 25003 17892 16292 25496 4170 9512 23264 5410 13986 17450 14443 19739 3980 5258".split()
    for code in codes:
        cli("companies", "add", "--cvm-code", code)
    first = json.loads(cli("sync", "--years", "2023:2026", "--json"))
    assert first["status"] == "succeeded" and first["raw_rows"] > 0
    repeat = json.loads(cli("sync", "--years", "2023:2026", "--json"))
    assert repeat["status"] == "succeeded" and repeat["raw_rows"] == 0
    status = json.loads(cli("status", "--json"))
    assert {c["cvm_code"] for c in status["watchlist"]} == set(codes)
    cli("metrics", "--cvm-code", "17450")
    cli("export", "--cvm-code", "17450", "--period", "LTM", "--output", "rumo.csv")
    with Path("rumo.csv").open(encoding="utf-8-sig", newline="") as fh:
        assert any(r["metric_key"] == "divida_liquida_ebitda" and r["value"] for r in csv.DictReader(fh, delimiter=";"))

    app = Path(creditradar.__file__).parent / "ui" / "app.py"
    page = AppTest.from_file(str(app), default_timeout=120).run()
    assert not page.exception and not page.error
    assert len(page.selectbox(key="empresa").options) == len(codes)
    page.selectbox(key="empresa").set_value("17450").run()
    for name in ("comparativo", "revisoes", "dados", "cenarios"):
        page.switch_page(f"pagina_{name}.py").run()
        assert not page.exception and not page.error, (name, page.exception, page.error)
    page.text_input[0].set_value("").run()
    page.slider[0].set_value(15).run()
    assert not page.exception and not page.error and page.get("plotly_chart")
