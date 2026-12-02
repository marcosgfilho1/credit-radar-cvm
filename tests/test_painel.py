"""Painel Streamlit, sem navegador e sem rede (`streamlit.testing`), sobre a série sintética de `test_overrides`."""

import csv
from datetime import date
from io import StringIO
from pathlib import Path

import pytest
import streamlit as st
from sqlalchemy import select
from sqlalchemy.orm import Session
from streamlit.testing.v1 import AppTest

from creditradar.db import make_engine
from creditradar.models import Metric, Override
from tests.conftest import ALFA
from tests.test_overrides import (
    _adjust_debt,
    _publish,
    _republication,
    _run_cli,
    alfa_db,  # noqa: F401  (fixture)
)

APP = Path(__file__).resolve().parents[1] / "src" / "creditradar" / "ui" / "app.py"


@pytest.fixture
def painel(alfa_db, monkeypatch):  # noqa: F811
    monkeypatch.setenv("CREDITRADAR_DB", str(alfa_db.db_path))
    monkeypatch.setenv("CREDITRADAR_ANALYST", "Analista Painel")
    at = AppTest.from_file(str(APP), default_timeout=60)
    at.run()
    assert not at.exception, at.exception
    return at


def text(at: AppTest) -> str:
    return " ".join(m.value for m in at.markdown) + " " + " ".join(t.value for t in at.title)


def test_empresa_mostra_numeros_com_origem_e_tabelas(painel):
    page = text(painel)
    assert ALFA["name"] in page
    assert "Últimos 12 meses até o 4T24" in page and "Dívida líquida / EBITDA" in page
    assert "DFP 31/12/2024 v1" in page  # origem do número
    assert "Avisos de qualidade" in " ".join(h.value for h in painel.subheader)
    assert any(b.label == "Baixar indicadores em CSV" for b in painel.get("download_button"))


def test_empresa_e_cli_exportam_o_mesmo_csv_e_cenarios_herda_a_preferencia(painel, alfa_db, monkeypatch, tmp_path):  # noqa: F811
    downloads = {}
    monkeypatch.setattr(st, "download_button", lambda label, data, *a, **kw: downloads.update({label: data}))
    painel.run()
    path = tmp_path / "indicadores.csv"
    for mark, delimiter, options in ((",", ";", []), (".", ",", ["--decimal", "."])):
        if options:
            painel.radio(key="empresa_decimal_csv").set_value(mark).run()
        assert not painel.exception and painel.radio(key="empresa_decimal_csv").value == mark
        _run_cli(alfa_db, "export", "--cvm-code", ALFA["code"], "--output", str(path), *options)
        content = downloads["Baixar indicadores em CSV"]
        assert content == path.read_bytes()
        rows = list(csv.DictReader(StringIO(content.decode("utf-8-sig")), delimiter=delimiter, strict=True))
        assert rows and all(None not in row and None not in row.values() for row in rows)
        assert any(mark in row["value"] for row in rows)
        assert any(not row["value"] for row in rows)
        assert all(("." if mark == "," else ",") not in row["value"] for row in rows)
    painel.switch_page("pagina_cenarios.py").run()
    assert painel.radio(key="cenario_decimal_csv").value == "."
    painel.radio(key="cenario_decimal_csv").set_value(",").run()
    painel.switch_page("pagina_empresa.py").run()
    assert painel.radio(key="empresa_decimal_csv").value == ","


@pytest.mark.parametrize("page,title", [("pagina_comparativo.py", "Comparativo"), ("pagina_revisoes.py", "Revisões"),
                                        ("pagina_dados.py", "Dados e qualidade")])
def test_paginas_abrem_sem_erro(painel, page, title):
    painel.switch_page(page).run()
    assert not painel.exception, painel.exception
    assert painel.title[0].value == title


def test_dados_mostra_o_arquivo_sem_expor_a_pasta_local(painel, alfa_db):  # noqa: F811
    page = text(painel.switch_page("pagina_dados.py").run())
    assert f"Banco local: {alfa_db.db_path.name}" in page
    assert str(alfa_db.db_path.parent) not in page


def test_ajuste_pelo_painel_recalcula_e_reverte(painel, alfa_db):  # noqa: F811
    at = painel.switch_page("pagina_revisoes.py").run()
    at.radio(key="revisao_tipo").set_value("Saldo de balanço").run()
    at.selectbox(key="revisao_periodo").set_value(date(2024, 12, 31)).run()
    at.selectbox(key="revisao_conta").set_value("emprestimos_lp").run()
    inputs = {t.label: t for t in at.text_input}
    inputs["Novo valor em R$ milhões"].input("100 mil")
    at.text_area[0].input("Nota 15: debêntures emitidas após a data-base")
    at.button[0].click().run()
    assert any("1.234,5" in e.value for e in at.error)  # valor com unidade é recusado

    inputs = {t.label: t for t in at.text_input}
    inputs["Novo valor em R$ milhões"].input("0,46")
    at.button[0].click().run()
    assert not at.exception, at.exception
    assert at.success and "Ajuste #1 registrado" in at.success[0].value
    assert "Dívida líquida / EBITDA (12 meses)" in text(at)  # antes e depois
    engine = make_engine(alfa_db.db_path)
    with Session(engine) as s:
        lev = s.scalars(select(Metric).where(Metric.metric_key == "divida_liquida_ebitda", Metric.period_type == "LTM",
                                             Metric.period_end == date(2024, 12, 31))).one()
        assert lev.value == 3 and lev.adjusted
        assert s.scalars(select(Override)).one().author == "Analista Painel"

    at.run()
    rev = [t for t in at.text_area if t.label == "Motivo da reversão"][0]
    rev.input("Valor original confirmado na nota explicativa")
    [b for b in at.button if b.label == "Reverter ajuste"][0].click().run()
    assert not at.exception, at.exception
    assert "revertido" in at.success[0].value
    with Session(engine) as s:
        lev = s.scalars(select(Metric).where(Metric.metric_key == "divida_liquida_ebitda", Metric.period_type == "LTM",
                                             Metric.period_end == date(2024, 12, 31))).one()
        assert lev.value == 2 and not lev.adjusted


def test_banco_ausente_orienta_o_usuario(tmp_path, monkeypatch):
    monkeypatch.setenv("CREDITRADAR_DB", str(tmp_path / "nao_existe.db"))
    at = AppTest.from_file(str(APP), default_timeout=60).run()
    assert at.error and "creditradar init-db" in at.error[0].value
    assert at.code[0].value == "creditradar init-db"
    assert "companies add" not in at.error[0].value


def test_observacao_de_ativo_biologico_aparece_no_capex(alfa_db):  # noqa: F811
    from creditradar import catalog
    from creditradar.finance.report import metrics_table
    from creditradar.models import QualityIssue

    with Session(make_engine(alfa_db.db_path)) as s, s.begin():
        s.add(QualityIssue(cvm_code=ALFA["code"], period_end=date(2024, 12, 31), rule_code="capex_ativo_biologico",
                           severity="info", message="O capex inclui investimento em ativo biológico", created_at=catalog.now()))
    with Session(make_engine(alfa_db.db_path)) as s:
        table = metrics_table(s, ALFA["code"], "LTM", 4)
    capex = next(r for r in table["rows"] if r["key"] == "capex")
    marker = capex["label"].split()[-1]
    assert marker.startswith("[") and any(n.startswith(marker) and "proteína animal" in n for n in table["notes"])


def _row(html_text: str, label: str) -> list[str]:
    """Textos das células da linha `label` numa tabela do painel."""
    import re

    match = re.search(rf'<th scope="row">{re.escape(label)}</th>(.*?)</tr>', html_text)
    assert match, label
    return re.findall(r"<span>([^<]*)</span>", match.group(1))


def _header(html_text: str) -> list[str]:
    import re

    return re.findall(r'<th scope="col">([^<]*)</th>', html_text)


def test_empresa_mostra_valores_e_datas_corretos(painel, alfa_db):  # noqa: F811
    """#026: confere números e datas, não só a presença de rótulos."""
    with Session(make_engine(alfa_db.db_path)) as s:
        receita = s.scalars(select(Metric).where(Metric.metric_key == "receita", Metric.period_type == "Q",
                                                 Metric.period_end == date(2024, 12, 31))).one().value
    page = text(painel)
    assert "escopo consolidado" in page
    assert "O banco tem 4 trimestres com dados (1T24 a 4T24)" in " ".join(c.value for c in painel.caption)
    table = next(m.value for m in painel.markdown if "Receita líquida</th>" in m.value)  # a primeira é a de indicadores
    assert _header(table)[1:] == ["1T24", "2T24", "3T24", "4T24"]
    assert _row(table, "Receita líquida")[-1] == f"{receita / 1000:.1f}".replace(".", ",")


def test_comparativo_alinha_datas_e_valores(painel):
    at = painel.switch_page("pagina_comparativo.py").run()
    assert not at.exception, at.exception
    table = next(m.value for m in at.markdown if "Indicador e companhia" in m.value)
    assert _header(table)[-1] == "dez/24"
    leverage = table.split("Dívida líquida / EBITDA")[1]
    assert _row(leverage, ALFA["name"])[-1] == "2,0x"


def test_revisoes_mostra_o_valor_consolidado_quando_o_ajuste_individual_esta_bloqueado(db, fake_cvm, monkeypatch):
    engine, ids = _republication(db, fake_cvm)
    _adjust_debt(db, "0,300")
    _publish(engine, ids)
    _run_cli(db, "rebuild", "--cvm-code", ALFA["code"])
    monkeypatch.setenv("CREDITRADAR_DB", str(db.db_path))
    at = AppTest.from_file(str(APP), default_timeout=60).run()
    at.switch_page("pagina_revisoes.py").run()
    at.radio(key="revisao_tipo").set_value("Saldo de balanço").run()
    at.selectbox(key="revisao_periodo").set_value(date(2024, 12, 31)).run()
    at.selectbox(key="revisao_conta").set_value("emprestimos_lp").run()
    assert not at.exception, at.exception
    cards = next(m.value for m in at.markdown if "Valor calculado da CVM" in m.value)
    assert cards.count(">0,6<") == 2
    assert "ajuste #1 não aplicado nesta base" in cards
