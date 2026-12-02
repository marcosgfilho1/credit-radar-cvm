"""Aceite da Fase 1 com dados REAIS da CVM (opt-in). Baixa da CVM; não depende de nenhum arquivo local.

    $env:CREDITRADAR_LIVE = "1"; python -m pytest -m live

Opcional: CREDITRADAR_CACHE_DIR reaproveita downloads entre execuções. Valores em R$ mil, conciliados na Fase 0
(`docs/fontes_cvm.md`) para a Motiva (CVM 18821), exercício de 2024.
"""

import os
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from creditradar import catalog
from creditradar.config import Settings
from creditradar.db import init_db
from creditradar.models import Document, RawFact
from creditradar.pipeline.ingest import ensure_catalog, sync

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(os.environ.get("CREDITRADAR_LIVE") != "1", reason="defina CREDITRADAR_LIVE=1"),
]

D = date.fromisoformat


@pytest.fixture(scope="module")
def motiva(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("live")
    cache = Path(os.environ.get("CREDITRADAR_CACHE_DIR") or tmp / "cache")
    settings = Settings.from_env(db_path=tmp / "live.db", cache_dir=cache)
    engine, _, _ = init_db(settings.db_path)
    ensure_catalog(settings)
    with Session(engine) as s, s.begin():
        company, _, _ = catalog.add_to_watchlist(s, "18821")
        assert company.cnpj == "02846056000197" and company.registration_status == "active"
    report = sync(settings, [2024, 2025])
    assert report.status == "succeeded", report.to_dict()
    again = sync(settings, [2024, 2025])
    assert again.status == "succeeded" and again.raw_rows == 0 and again.documents == 0
    return engine


def value(engine, kind, ref, statement, account, end, start=None, order="ÚLTIMO"):
    with Session(engine) as s:
        rows = s.scalars(select(RawFact.value_brl_thousand).join(Document).where(
            Document.cvm_code == "18821", Document.kind == kind, Document.reference_date == D(ref), Document.version == 1,
            RawFact.statement == statement, RawFact.scope == "con", RawFact.account_code == account,
            RawFact.exercise_order == order, RawFact.period_end == D(end),
            RawFact.period_start == (D(start) if start else None) if start else RawFact.period_start.is_(None),
        )).all()
    assert len(rows) == 1, (kind, ref, statement, account, end, start, order, rows)
    return rows[0]


def test_documentos_e_versoes(motiva):
    with Session(motiva) as s:
        docs = {(d.kind, str(d.reference_date), d.version): d for d in s.scalars(
            select(Document).where(Document.cvm_code == "18821"))}
    expected = {("ITR", "2024-03-31"): ("136390", "2024-05-06"), ("ITR", "2024-06-30"): ("139988", "2024-07-29"),
                ("ITR", "2024-09-30"): ("142469", "2024-10-31"), ("DFP", "2024-12-31"): ("144617", "2025-02-06"),
                ("DFP", "2025-12-31"): ("154655", "2026-02-09")}
    for (kind, ref), (doc_id, received) in expected.items():
        doc = docs[(kind, ref, 1)]  # a entrega v1 esperada precisa existir; outras versões podem coexistir
        assert (doc.cvm_document_id, doc.received_at) == (doc_id, D(received))
        assert doc.in_cvm_index and doc.cvm_code_raw == "018821"


def test_trimestres_de_2024(motiva):
    ytd = {"2024-03-31": (4694203, 1376964), "2024-06-30": (9981233, 3207513), "2024-09-30": (15571042, 5251291)}
    for end, (revenue, fco) in ytd.items():
        assert value(motiva, "ITR", end, "DRE", "3.01", end, "2024-01-01") == revenue
        assert value(motiva, "ITR", end, "DFC_MI", "6.01", end, "2024-01-01") == fco
    assert value(motiva, "ITR", "2024-06-30", "DRE", "3.01", "2024-06-30", "2024-04-01") == 5287030
    assert value(motiva, "ITR", "2024-09-30", "DRE", "3.01", "2024-09-30", "2024-07-01") == 5589809
    for end, assets in {"2024-03-31": 56410283, "2024-06-30": 55405606, "2024-09-30": 59077105}.items():
        assert value(motiva, "ITR", end, "BPA", "1", end) == assets


def test_anual_original_e_quarto_trimestre(motiva):
    annual = value(motiva, "DFP", "2024-12-31", "DRE", "3.01", "2024-12-31", "2024-01-01")
    nine = value(motiva, "ITR", "2024-09-30", "DRE", "3.01", "2024-09-30", "2024-01-01")
    assert annual == 21783791 and annual - nine == 6212749
    fco = value(motiva, "DFP", "2024-12-31", "DFC_MI", "6.01", "2024-12-31", "2024-01-01")
    assert fco - value(motiva, "ITR", "2024-09-30", "DFC_MI", "6.01", "2024-09-30", "2024-01-01") == 1921254
    assert value(motiva, "DFP", "2024-12-31", "BPA", "1", "2024-12-31") == 59097099


def test_comparativo_reapresentado_na_dfp_2025(motiva):
    args = ("DFP", "2025-12-31")
    assert value(motiva, *args, "DRE", "3.01", "2024-12-31", "2024-01-01", "PENÚLTIMO") == 18115933
    assert value(motiva, *args, "DRE", "3.10", "2024-12-31", "2024-01-01", "PENÚLTIMO") == 191172
    assert value(motiva, *args, "DRE", "3.11", "2024-12-31", "2024-01-01", "PENÚLTIMO") == 1311615
    assert value(motiva, *args, "DFC_MI", "6.01", "2024-12-31", "2024-01-01", "PENÚLTIMO") == 7172545
    assert value(motiva, *args, "BPA", "1", "2024-12-31", order="PENÚLTIMO") == 59097099


def test_da_confere_com_a_dva(motiva):
    for ref, order, expected in (("2024-12-31", "ÚLTIMO", 1716427), ("2025-12-31", "PENÚLTIMO", 1337001)):
        dfc = sum(value(motiva, "DFP", ref, "DFC_MI", acc, "2024-12-31", "2024-01-01", order)
                  for acc in ("6.01.01.04", "6.01.01.19"))
        dva = value(motiva, "DFP", ref, "DVA", "7.04.01", "2024-12-31", "2024-01-01", order)
        assert dfc == expected and dva == -Decimal(expected)


# ------------------------------------------------------------------ Fase 2: motor financeiro sobre os dados reais

def _metric(engine, period_type, end, key):
    from creditradar.models import Metric

    with Session(engine) as s:
        return s.scalars(select(Metric).where(Metric.cvm_code == "18821", Metric.period_type == period_type,
                                              Metric.period_end == D(end), Metric.metric_key == key)).one()


def test_fase2_indicadores_da_motiva(motiva):
    from creditradar.finance.rebuild import rebuild
    from creditradar.models import QualityIssue

    with Session(motiva) as s, s.begin():
        rebuild(s)
    quarters = {"2024-03-31": 4694203, "2024-06-30": 5287030, "2024-09-30": 5589809, "2024-12-31": 6212749}
    for end, receita in quarters.items():
        assert _metric(motiva, "Q", end, "receita").value == receita
    # D&A de cada trimestre conferida nos quatro acumulados oficiais de 2024.
    assert [_metric(motiva, "Q", e, "d_a").value for e in quarters] == [398977, 414505, 440114, 462831]
    for kind in ("Q", "LTM", "Y"):
        adjusted = _metric(motiva, kind, "2025-12-31", "fcl_ajustado")
        assert adjusted.value is None and adjusted.status == "ambiguous" and "principal e juros" in adjusted.reason
    assert _metric(motiva, "Y", "2025-12-31", "fcl_reportado").value == -3885242
    ltm = _metric(motiva, "LTM", "2024-12-31", "ebitda")
    assert ltm.value == 5428889 + 1716427 and ltm.status == "derived"  # EBIT + D&A, base original
    lev = _metric(motiva, "LTM", "2024-12-31", "divida_liquida_ebitda")
    assert lev.status == "derived" and abs(lev.value - Decimal("3.8025")) < Decimal("0.001")
    juros = _metric(motiva, "Q", "2024-12-31", "juros_pagos")
    assert juros.status == "ambiguous" and "principal e juros" in juros.reason  # DFP 2024 junta os dois (D1)
    assert _metric(motiva, "Q", "2024-12-31", "fcl_ajustado").status == "ambiguous"
    assert _metric(motiva, "Q", "2024-12-31", "fcl_reportado").value == 1921254 - 2051830
    anual = _metric(motiva, "Y", "2024-12-31", "receita")
    assert anual.value == 18115933 and anual.basis == "reapresentado"  # D5
    with Session(motiva) as s:
        rules = {i.rule_code for i in s.scalars(select(QualityIssue).where(QualityIssue.cvm_code == "18821"))}
    assert {"reapresentacao", "base_mista_descontinuadas"} <= rules


def test_fase2_4t25_com_descontinuadas_fica_ambiguo(motiva):
    """A DFP 2025 da Motiva separa R$ 357.289 mil de descontinuadas que os ITRs de 2025 não separam."""
    from creditradar.finance.rebuild import rebuild

    with Session(motiva) as s, s.begin():
        rebuild(s)
    q4 = _metric(motiva, "Q", "2025-12-31", "receita")
    assert q4.value is None and q4.status == "ambiguous" and "descontinuadas" in q4.reason
    assert _metric(motiva, "Q", "2025-09-30", "receita").value == 15605273 - 9258152
    assert _metric(motiva, "Y", "2025-12-31", "receita").value == 18850645
