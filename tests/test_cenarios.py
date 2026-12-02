import csv
import hashlib
import json
from decimal import Decimal
from io import StringIO

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from creditradar.db import UserError
from creditradar.finance.scenarios import simulate
from creditradar.ui import common
from tests.test_overrides import alfa_db  # noqa: F401 (fixture)
from tests.test_painel import APP


def test_sensibilidade_preserva_dados_indisponiveis_e_limita_consumo():
    base = {k: dict(value=Decimal(v), scope="con") for k, v in {
        "divida_bruta": 130, "caixa": 20, "aplicacoes_cp": 10,
        "divida_liquida": 100, "ebitda": 50, "divida_liquida_ebitda": 2,
    }.items()}
    rows = simulate(base, 0, Decimal(100), Decimal(0))
    assert rows[0]["cenario"] == Decimal("0.230") and rows[1]["cenario"] == Decimal("0.130")
    assert rows[-1]["cenario"] == 2
    assert simulate(base, 0, Decimal(0), Decimal(20))[-1]["cenario"] == Decimal("2.4")
    assert simulate(base, 100, Decimal(0), Decimal(0))[-1]["cenario"] is None
    with pytest.raises(UserError, match="consumo"):
        simulate(base, 0, Decimal(0), Decimal(31))
    base["ebitda"]["scope"] = "ind"
    with pytest.raises(UserError, match="incompatíveis"):
        simulate(base, 0, Decimal(0), Decimal(0))
    base["ebitda"].update(value=None, reason="reclassificação no trimestre")
    with pytest.raises(UserError, match="reclassificação"):
        simulate(base, 15, Decimal(0), Decimal(0))


def test_cenario_isolado_por_sessao_com_tabela_grafico_csv_e_descarte(alfa_db, monkeypatch):  # noqa: F811
    monkeypatch.setenv("CREDITRADAR_DB", str(alfa_db.db_path))
    original_hash = hashlib.sha256(alfa_db.db_path.read_bytes()).digest()
    exported = []
    download = st.download_button

    def capture(label, data, *args, **kwargs):
        if label == "Baixar cenário em CSV":
            exported.append(list(csv.DictReader(StringIO(data.decode("utf-8-sig")), delimiter=";")))
        return download(label, data, *args, **kwargs)

    monkeypatch.setattr(st, "download_button", capture)

    def open_page():
        page = AppTest.from_file(str(APP), default_timeout=60).run().switch_page("pagina_cenarios.py").run()
        assert not page.exception and exported
        return page

    first = open_page()
    second = open_page()
    assert not any("Caixa líquido" in item.value for item in first.info)
    for field in first.text_input:
        field.set_value("")
    first.run()
    assert not first.error and not first.exception and first.get("plotly_chart")
    assert exported[-1][-1]["captacao_mi"] == exported[-1][-1]["consumo_mi"] == "0"
    first.text_input[0].set_value("abc").run()
    assert first.error and not first.get("plotly_chart")
    first.text_input[0].set_value("  ").run()
    assert not first.error
    first.slider[0].set_value(50).run()
    assert not first.exception
    row = exported[-1][-1]
    assert Decimal(row["cenario"].replace(",", ".")) == 4 and row["queda_ebitda_pct"] == "50"
    assert any("4,00" in m.value and "<table" in m.value for m in first.markdown)
    plot = json.loads(first.get("plotly_chart")[0].proto.spec)
    assert plot["data"][0]["y"] == [2, 4]
    second.run()
    assert second.slider[0].value == 0 and exported[-1][-1]["queda_ebitda_pct"] == "0"
    first.slider[0].set_value(100).run()
    assert first.info and "EBITDA" in first.info[0].value and not first.get("plotly_chart")
    assert exported[-1][-1]["cenario"] == "" and exported[-1][-1]["motivo"]
    first.button[0].click().run()
    assert first.slider[0].value == 0 and exported[-1][-1]["base"] == exported[-1][-1]["cenario"]
    assert hashlib.sha256(alfa_db.db_path.read_bytes()).digest() == original_hash


def test_aviso_caixa_liquido_ao_reduzir_o_ebitda(alfa_db, monkeypatch):  # noqa: F811
    monkeypatch.setenv("CREDITRADAR_DB", str(alfa_db.db_path))
    load = common.load
    values = {k: Decimal(v) for k, v in {
        "divida_bruta": "35", "caixa": "90", "aplicacoes_cp": "10", "divida_liquida": "-65",
        "ebitda": "100", "divida_liquida_ebitda": "-0.65",
    }.items()}

    def with_net_cash(kind, *args):
        result = load(kind, *args)
        if kind == "metrics":
            return [{**r, "value": values[r["key"]]} if r["period_type"] == "LTM" and r["key"] in values else r
                    for r in result]
        return result

    monkeypatch.setattr(common, "load", with_net_cash)
    page = AppTest.from_file(str(APP), default_timeout=60).run().switch_page("pagina_cenarios.py").run()
    page.slider[0].set_value(50).run()
    assert not page.exception and any("Caixa líquido" in item.value for item in page.info)
    plot = json.loads(page.get("plotly_chart")[0].proto.spec)
    assert plot["data"][0]["y"] == [-0.65, -1.30]
    page.slider[0].set_value(100).run()
    assert not page.exception and not page.get("plotly_chart")
    assert any("indisponível" in item.value for item in page.info)
    assert not any("Caixa líquido" in item.value for item in page.info)


def test_download_preserva_decimais_e_colunas_nos_dois_formatos(alfa_db, monkeypatch):  # noqa: F811
    monkeypatch.setenv("CREDITRADAR_DB", str(alfa_db.db_path))
    captured = []
    source = 'Nota "A"; itens 1, 2\nAnexo'
    load = common.load

    def with_reference(kind, *args):
        result = load(kind, *args)
        if kind == "docs":
            return {key: {**document, "text": source} for key, document in result.items()}
        return result

    def capture(label, data, *args, **kwargs):
        captured.append(data)

    monkeypatch.setattr(common, "load", with_reference)
    monkeypatch.setattr(st, "download_button", capture)
    page = AppTest.from_file(str(APP), default_timeout=60).run().switch_page("pagina_cenarios.py").run()
    page.text_input[0].set_value("2,3")
    page.text_input[1].set_value("0,04")
    page.run()
    assert page.radio(key="cenario_decimal_csv").value == ","
    by_format = []
    for mark, delimiter in ((",", ";"), (".", ",")):
        page.radio(key="cenario_decimal_csv").set_value(mark).run()
        assert not page.exception and not page.error
        parsed = list(csv.reader(StringIO(captured[-1].decode("utf-8-sig")), delimiter=delimiter, strict=True))
        header, *rows = parsed
        assert len(rows) == 5 and all(len(row) == len(header) for row in rows)
        records = [dict(zip(header, row, strict=True)) for row in rows]
        for r in records:
            assert source in r["documentos"] and r["base_ajustada"] == "não"
            assert r["captacao_mi"] == f"2{mark}3" and r["consumo_mi"] == f"0{mark}04"
            for field in ("base", "cenario", "variacao"):
                assert ("." if mark == "," else ",") not in r[field]
                r[field] = Decimal(r[field].replace(mark, "."))
        by_format.append(records)
    for br, intl in zip(*by_format, strict=True):
        assert all(br[key] == intl[key] for key in ("base", "cenario", "variacao", "documentos", "indicador"))
