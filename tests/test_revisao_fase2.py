"""Regressões da revisão #022 com documentos e companhias sintéticos."""

import json
from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest
from alembic import command
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from creditradar import catalog
from creditradar.cli import app
from creditradar.db import _alembic_config, init_db, make_engine
from creditradar.finance.engine import month_end
from creditradar.finance.rebuild import rebuild
from creditradar.finance.report import period_label
from creditradar.models import Metric, QualityIssue, RawFact
from creditradar.pipeline.ingest import ensure_catalog, sync
from tests.conftest import ALFA, cadastro_bytes, financial_zip
from tests.test_finance import ENDS, metrics, model, val


def test_republicacoes_indice_e_retorno_a_hash_anterior(db, fake_cvm):
    ensure_catalog(db, client=fake_cvm.client(db))
    engine = make_engine(db.db_path)
    with Session(engine) as s, s.begin():
        catalog.add_to_watchlist(s, ALFA["code"])
    first = financial_zip("DFP", 2024, capex=-100)
    corrected = financial_zip("DFP", 2024, capex=-110)
    unconfirmed = financial_zip("DFP", 2024, version=2, revenue=9000, index=False)
    confirmed = financial_zip("DFP", 2024, version=2, revenue=9000, capex=-222)
    for lot, expected_capex, expected_revenue in [
        (first, -100, 1000), (corrected, -110, 1000), (financial_zip("DFP", 2024), None, 1000),
        (first, -100, 1000), (unconfirmed, -100, 1000), (confirmed, -222, 9000), (corrected, -110, 1000),
    ]:
        fake_cvm.files["dfp_cia_aberta_2024.zip"] = lot
        assert sync(db, [2024], client=fake_cvm.client(db)).status == "succeeded"
        with Session(engine) as s, s.begin():
            rebuild(s)
            annual = {m.metric_key: m for m in s.scalars(select(Metric).where(
                Metric.period_type == "Y", Metric.period_end == date(2024, 12, 31)))}
            assert annual["capex"].value == expected_capex
            assert annual["receita"].value == expected_revenue
    with Session(engine) as s:
        assert s.scalar(select(func.count()).select_from(RawFact).where(RawFact.account_code == "6.02.01")) == 3


def test_migracao_de_base_com_republicacao_pede_sync_e_preserva_as_linhas(db, fake_cvm):
    ensure_catalog(db, client=fake_cvm.client(db))
    engine = make_engine(db.db_path)
    with Session(engine) as s, s.begin():
        catalog.add_to_watchlist(s, ALFA["code"])
    for capex in (-100, -110):
        fake_cvm.files["dfp_cia_aberta_2024.zip"] = financial_zip("DFP", 2024, capex=capex)
        assert sync(db, [2024], client=fake_cvm.client(db)).status == "succeeded"
    with Session(engine) as s:
        count_before = s.scalar(select(func.count()).select_from(RawFact))
    cfg = _alembic_config(engine)
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "0006_ajustes_analista")
    init_db(db.db_path)
    query = select(Metric.value).where(Metric.period_type == "Y", Metric.metric_key == "capex")
    with Session(engine) as s, s.begin():
        rebuild(s)
        assert s.scalar(query) is None
        warning = s.scalars(select(QualityIssue).where(QualityIssue.rule_code == "lote_vigente_pendente")).one()
        assert "DFP 2024" in warning.message
    assert sync(db, [2024], client=fake_cvm.client(db)).status == "succeeded"
    with Session(engine) as s, s.begin():
        rebuild(s)
        assert s.scalar(query) == -110
        assert s.scalar(select(func.count()).select_from(RawFact)) == count_before
        assert not s.scalars(select(QualityIssue).where(QualityIssue.rule_code == "lote_vigente_pendente")).all()


def test_juros_a_pagar_e_juros_pagos():
    c = model(dfc_lines=lambda i: [
        ("6.01.01.11", "Juros e variações monetárias sobre dívida a pagar", 6708684),
        ("6.01.02.07", "Juros pagos sobre dívida e risco sacado a pagar", -6421189)])
    assert val(metrics(c)[0], "Y", ENDS[-1], "juros_pagos")[0] == -6421189


@pytest.mark.parametrize("lines,total", [
    ([("6.02.01", "Aquisição de imobilizado", -580397), ("6.02.02", "Alienação de imobilizado", 5739),
      ("6.02.03", "Aumento do ativo intangível", -32018)], -612415),
    ([("6.02.02", "Aplicações em ativo imobilizado", -2260957),
      ("6.02.03", "Aplicações em ativo intangível", -242413)], -2503370),
])
def test_capex_imobilizado_e_intangivel(lines, total):
    assert val(metrics(model(dfc_lines=lambda i: lines))[0], "Y", ENDS[-1], "capex")[0] == total


def test_prestacao_mista_bloqueia_so_fcl_ajustado():
    c = model()
    c.rows = [replace(r, account_description="Arrendamento - pagamentos de principal e juros")
              if r.account_code == "6.03.03" else r for r in c.rows]
    ms, _ = metrics(c)
    for kind in ("Q", "LTM", "Y"):
        assert val(ms, kind, ENDS[-1], "fcl_ajustado")[:2] == (None, "ambiguous")
        assert val(ms, kind, ENDS[-1], "fcl_reportado")[0] is not None


def test_ltm_exige_escopo_comum_e_se_recupera():
    c = model()
    next_year = [replace(r, doc_id=r.doc_id + 4, reference_date=r.reference_date.replace(year=2025),
                         period_start=r.period_start.replace(year=2025) if r.period_start else None,
                         period_end=r.period_end.replace(year=2025)) for r in c.rows]
    c.rows = [replace(r, scope="ind") for r in c.rows] + next_year
    ms, res = metrics(c)
    for end in ("2025-03-31", "2025-06-30", "2025-09-30"):
        for key in ("fcl_ajustado", "receita", "divida_liquida_ebitda"):
            assert val(ms, "LTM", end, key)[:2] == (None, "ambiguous")
        assert val(ms, "LTM", end, "divida_liquida")[0] == 320
    assert val(ms, "LTM", "2025-12-31", "receita")[0] == 500
    assert sum(i["rule_code"] == "escopo_ltm" for i in res.issues) == 3


def test_descontinuadas_com_conta_anterior_ausente():
    c = model()
    c.add("DFP", ENDS[-1], "DRE", "3.10", 35, "2024-01-01")
    ms, _ = metrics(c)
    assert val(ms, "Q", ENDS[-1], "receita")[:2] == (None, "ambiguous")
    assert val(ms, "LTM", ENDS[-1], "ebitda")[:2] == (None, "ambiguous")
    assert val(ms, "Y", ENDS[-1], "receita")[0] == 500


def test_capex_sem_conversao_bloqueia_dependentes():
    c = model()
    c.add("ITR", ENDS[0], "DFC_MI", "6.02.09", None, "2024-01-01", desc="Aquisição de intangível")
    ms, _ = metrics(c)
    for key in ("capex", "fcl_reportado", "fcl_ajustado"):
        value, status, reason = val(ms, "Q", ENDS[0], key)
        assert value is None and status == "missing" and "6.02.09" in reason


def test_juros_em_um_so_acumulado_bloqueiam_total():
    c = model()
    c.rows = [replace(r, account_code="6.01.03.01") if r.account_code == "6.03.02" else r for r in c.rows]
    for i, end in enumerate(ENDS[1:], start=1):
        c.add("DFP" if i == 3 else "ITR", end, "DFC_MI", "6.03.20", -7 * i, "2024-01-01", desc="Juros pagos")
    ms, _ = metrics(c)
    for key in ("juros_pagos", "fcl_ajustado"):
        assert val(ms, "Q", ENDS[1], key)[:2] == (None, "missing")
        assert val(ms, "LTM", ENDS[-1], key)[:2] == (None, "missing")
    assert val(ms, "Q", ENDS[1], "fcl_reportado")[0] == 30
    assert val(ms, "Q", ENDS[2], "juros_pagos")[0] == -12


def test_exercicio_abril_a_marco():
    c = model()
    start = date(2024, 4, 1)
    c.rows = [replace(r, reference_date=month_end(r.reference_date.replace(day=1), 4),
                      period_end=month_end(r.period_end.replace(day=1), 4),
                      period_start=start if r.period_start else None) for r in c.rows]
    ms, res = metrics(c)
    end = date(2025, 3, 31)
    assert all(n["period_start"] == start for n in res.normalized if n["period_type"] == "Y")
    assert ms["Y", str(end), "receita"]["value"] == 500
    for ix, label in ((1, "1T25"), (4, "4T25")):
        ref = month_end(start, 3 * ix)
        assert period_label("Q", ref, ms["Q", str(ref), "receita"]["fiscal_year_end"]) == label


def test_da_com_sinal_invertido_na_dfc_gera_alerta():
    c = model()
    c.add("ITR", ENDS[0], "DFC_MI", "6.01.01.12", -10, "2024-01-01", desc="Depreciação de imobilizado")
    assert "da_dva_dfc" in {i["rule_code"] for i in metrics(c)[1].issues}


@pytest.mark.parametrize("other,expected", [(-1, False), (-10, False), (-11, True), (-1000, True)])
def test_outros_com_materialidade_documentada(other, expected):
    c = model(capex=[-90] * 4)
    c.add("ITR", ENDS[0], "DFC_MI", "6.02.99", other, "2024-01-01", desc="Outros investimentos")
    issues = [i for i in metrics(c)[1].issues if i["rule_code"] == "outros_investimentos"]
    assert bool(issues) is expected
    if expected:
        assert Decimal(issues[0]["details"]["outros"]) == abs(other)


def test_consulta_explicita_de_cancelada_exibe_historico(db, fake_cvm):
    ensure_catalog(db, client=fake_cvm.client(db))
    with Session(make_engine(db.db_path)) as s, s.begin():
        catalog.add_to_watchlist(s, ALFA["code"], allow_inactive=True)
    fake_cvm.files["cad_cia_aberta.csv"] = cadastro_bytes(alfa={"SIT": "CANCELADA", "DT_INI_SIT": "2026-09-30"})
    assert sync(db, [2024], client=fake_cvm.client(db)).status == "succeeded"
    with Session(make_engine(db.db_path)) as s, s.begin():
        rebuild(s)
    cmd = ["--db", str(db.db_path), "metrics", "--cvm-code", ALFA["code"], "--period", "Y"]
    runner = CliRunner()
    out = runner.invoke(app, cmd + ["--json"])
    assert out.exit_code == 0, out.output
    data = json.loads(out.output)
    assert (data["status"], data["status_since"]) == ("cancelled", "2026-09-30")
    assert [e["status"] for e in data["status_history"]] == ["active", "cancelled"]
    out = runner.invoke(app, cmd)
    assert out.exit_code == 0 and "CANCELADA desde 30/09/2026" in out.output and "ATIVO" in out.output


@pytest.mark.parametrize("lines,total", [
    # BRF e Marfrig: matrizes e rebanho (proteína animal); Suzano: florestas; Raízen: cana
    ([("6.02.02", "Aplicações em ativo imobilizado", -2260957), ("6.02.03", "Aplicações em ativo intangível", -242413),
      ("6.02.07", "Aplicações em ativo biológico não corrente", -1666647)], -4170017),
    ([("6.02.01", "Adições de ativos biológicos", -7913483),
      ("6.02.02", "Recebimentos por venda de ativo imobilizado e biológico", 122729)], -7913483),
    ([("6.02.01", "Formação de ativo biológico", -14278), ("6.02.02", "Investimento ativo biológico", -68),
      ("6.02.03", "Adiantamentos nas operações de ativo biológico", 5243905),
      ("6.02.04", "Aquisição de ativo biológico corrente", -999)], -14346),
])
def test_capex_inclui_ativo_biologico_nao_circulante(lines, total):
    ms, res = metrics(model(dfc_lines=lambda i: lines))
    assert val(ms, "Y", ENDS[-1], "capex")[0] == total
    [note] = [i for i in res.issues if i["rule_code"] == "capex_ativo_biologico"]
    assert "proteína animal" in note["message"]


def test_capex_sem_ativo_biologico_nao_gera_observacao():
    _, res = metrics(model())
    assert "capex_ativo_biologico" not in {i["rule_code"] for i in res.issues}


@pytest.mark.parametrize("description,included", [
    ("Aquisição de ativo biológico circulante", False),
    ("Aquisição de ativos biológicos circulantes", False),
    ("Aplicações em ativo biológico corrente", False),
    ("Aplicações em ativo biológico não corrente", True),
    ("Aquisição de ativo biológico não-circulante", True),
    ("Aquisição de ativos biológicos não circulantes", True),
    ("Adições de ativos biológicos", True),
])
def test_ativo_biologico_singular_plural_e_hifen(description, included):
    """#026, P1.3: o critério circulante x não circulante vale para qualquer grafia."""
    lines = [("6.02.01", "Aquisição de imobilizado", -100), ("6.02.02", description, -70)]
    assert val(metrics(model(dfc_lines=lambda i: lines))[0], "Y", ENDS[-1], "capex")[0] == (-170 if included else -100)


def test_escopo_de_cada_periodo_fica_no_indicador():
    """#026, P1.4: o mesmo cálculo em consolidado e em individual precisa ser distinguível."""
    c = model()
    ms_con, _ = metrics(c)
    c.rows = [replace(r, scope="ind") for r in c.rows]
    ms_ind, _ = metrics(c)
    assert {m["scope"] for m in ms_con.values()} == {"con"}
    assert {m["scope"] for m in ms_ind.values()} == {"ind"}
    assert ms_con[("Y", ENDS[-1], "receita")]["value"] == ms_ind[("Y", ENDS[-1], "receita")]["value"]


def test_datas_com_algum_indicador_entram_no_seletor_e_na_tabela():
    """#026, P2.1: receita indisponível não esconde a data se outro indicador tem valor."""
    from types import SimpleNamespace as N

    from creditradar.finance.report import period_ends

    rows = [N(period_end="2025-09-30", value=1), N(period_end="2025-12-31", value=None),
            N(period_end="2025-12-31", value=5), N(period_end="2025-06-30", value=None)]
    assert period_ends(rows) == ["2025-09-30", "2025-12-31"]
    assert period_ends([N(period_end="2025-06-30", value=None)]) == ["2025-06-30"]


def test_escopo_por_indicador_na_janela_e_no_exercicio_reapresentado():
    """#028, P1.2: saldo da data guarda o escopo do balanço; múltiplo que cruza bases fica bloqueado."""
    from datetime import date as D

    from creditradar.finance.engine import Row

    # janela LTM que atravessa a troca individual -> consolidado (mesmo cenário da #023)
    c = model()
    next_year = [replace(r, doc_id=r.doc_id + 4, reference_date=r.reference_date.replace(year=2025),
                         period_start=r.period_start.replace(year=2025) if r.period_start else None,
                         period_end=r.period_end.replace(year=2025)) for r in c.rows]
    c.rows = [replace(r, scope="ind") for r in c.rows] + next_year
    ms, _ = metrics(c)
    assert ms[("LTM", "2025-03-31", "receita")]["scope"] == "misto"
    assert ms[("LTM", "2025-03-31", "liquidez_corrente")]["scope"] == "con"  # saldo do balanço consolidado da data
    assert ms[("LTM", "2025-03-31", "liquidez_corrente")]["value"] is not None

    # exercício 2024 individual, reapresentado por uma DFP consolidada sem balanço comparativo
    c = model()
    c.rows = [replace(r, scope="ind") for r in c.rows]
    period = dict(period_start=D(2024, 1, 1), period_end=D(2024, 12, 31))
    c.rows += [Row(99, "DFP", D(2025, 12, 31), 1, stmt, "con", account_code=code, account_description=desc, value=v, **period)
               for stmt, code, desc, v in (("DRE", "3.01", "Receita", 510), ("DRE", "3.05", "EBIT", 120),
                                           ("DVA", "7.04.01", "Depreciação", -40))]
    ms, _ = metrics(c)
    y = "2024-12-31"
    assert ms[("Y", y, "receita")]["value"] == 510 and ms[("Y", y, "receita")]["scope"] == "con"
    assert ms[("Y", y, "divida_liquida")]["value"] == 320 and ms[("Y", y, "divida_liquida")]["scope"] == "ind"
    lev = ms[("Y", y, "divida_liquida_ebitda")]
    assert (lev["value"], lev["status"], lev["scope"]) == (None, "ambiguous", "misto")


def test_ajuste_que_repete_principal_de_arrendamento_preserva_fcl():
    """#028, P1.3: o ajuste conserva a identificação de principal segregado; o FCL ajustado continua numérico e marcado."""
    from datetime import date as D

    from tests.test_finance import YTD

    def lines(i):  # capex e juros do modelo, com o arrendamento segregado em principal e juros (como na Rumo)
        return [("6.02.01", "Aquisição de ativo imobilizado", YTD["capex"][i]),
                ("6.03.02", "Pagamento de juros de empréstimos", YTD["juros"][i]),
                ("6.03.04", "Amortização de principal de arrendamento mercantil", -10 * (i + 1)),
                ("6.03.05", "Pagamento de juros de arrendamento mercantil", -5 * (i + 1))]
    base, _ = metrics(model(dfc_lines=lines))
    q = ("Q", "2024-06-30", "fcl_ajustado")
    assert base[q]["value"] is not None and not base[q]["adjusted"]
    same = {("Q", D(2024, 6, 30), "arrendamentos_pagos_fin"): (Decimal(-10), 1, "repete o principal da DFC")}
    ms, _ = metrics(model(dfc_lines=lines), overrides=same)
    assert ms[q]["value"] == base[q]["value"] and ms[q]["adjusted"]
    assert ms[("LTM", "2024-12-31", "fcl_ajustado")]["adjusted"]
    # um ajuste que de fato invalida o FCL (sinal positivo) deixa a indisponibilidade marcada
    wrong = {("Q", D(2024, 6, 30), "arrendamentos_pagos_fin"): (Decimal(10), 1, "sinal invertido")}
    ms, _ = metrics(model(dfc_lines=lines), overrides=wrong)
    assert ms[q]["value"] is None and ms[q]["adjusted"]


def _restated_2024(consolidated_2024: bool):
    """Série de 2024 (individual ou consolidada) mais uma DFP 2025 consolidada com DRE e balanço comparativos de 2024."""
    from datetime import date as D

    from creditradar.finance.engine import Row
    from tests.test_finance import BP, BP_DESC

    c = model()
    if not consolidated_2024:
        c.rows = [replace(r, scope="ind") for r in c.rows]
    flows = dict(period_start=D(2024, 1, 1), period_end=D(2024, 12, 31))
    c.rows += [Row(99, "DFP", D(2025, 12, 31), 1, stmt, "con", account_code=code, account_description=desc, value=Decimal(v),
               **flows)
               for stmt, code, desc, v in (("DRE", "3.01", "Receita", 510), ("DRE", "3.05", "EBIT", 120),
                                           ("DVA", "7.04.01", "Depreciação", -40))]
    balance = {**BP, "2.02.01": 600}
    c.rows += [Row(99, "DFP", D(2025, 12, 31), 1, "BPA" if code.startswith("1") else "BPP", "con", None, D(2024, 12, 31),
                   code, BP_DESC.get(code, code), Decimal(v)) for code, v in balance.items()]
    return c


def test_ajuste_do_balanco_individual_nao_vai_ao_comparativo_consolidado():
    """#030, P1: o ajuste feito na base individual não substitui o saldo do comparativo consolidado reapresentado."""
    from datetime import date as D

    adj = {("BP", D(2024, 12, 31), "emprestimos_lp"): (Decimal(300), 1, "repete o saldo individual")}
    ms, res = metrics(_restated_2024(consolidated_2024=False), overrides=adj)
    y, q = ms[("Y", "2024-12-31", "divida_liquida")], ms[("Q", "2024-12-31", "divida_liquida")]
    assert (y["value"], y["adjusted"], y["scope"]) == (620, False, "con")  # 100 + 600 − 20 − 60, sem o ajuste
    assert (q["value"], q["adjusted"], q["scope"]) == (320, True, "ind")  # o trimestre usa o próprio balanço ajustado
    assert "ajuste_outro_escopo" in {i["rule_code"] for i in res.issues}
    # na mesma base (consolidado nos dois), o ajuste continua valendo para a visão anual
    ms, _ = metrics(_restated_2024(consolidated_2024=True), overrides=adj)
    y = ms[("Y", "2024-12-31", "divida_liquida")]
    assert (y["value"], y["adjusted"], y["scope"]) == (320, True, "con")


def test_saldo_indisponivel_guarda_o_escopo_do_balanco():
    """#030, P2: liquidez invalidada pelo próprio denominador fica com o escopo do balanço, não 'misto'."""
    from datetime import date as D

    c = model()
    next_year = [replace(r, doc_id=r.doc_id + 4, reference_date=r.reference_date.replace(year=2025),
                         period_start=r.period_start.replace(year=2025) if r.period_start else None,
                         period_end=r.period_end.replace(year=2025)) for r in c.rows]
    c.rows = [replace(r, scope="ind") for r in c.rows] + next_year
    zero = {("BP", D(2025, 3, 31), "passivo_circulante"): (Decimal(0), 1, "teste de denominador zero")}
    ms, _ = metrics(c, overrides=zero)
    liq = ms[("LTM", "2025-03-31", "liquidez_corrente")]
    assert (liq["value"], liq["status"], liq["adjusted"], liq["scope"]) == (None, "not_meaningful", True, "con")
    assert ms[("LTM", "2025-03-31", "receita")]["scope"] == "misto"
    assert ms[("LTM", "2025-03-31", "divida_liquida_ebitda")]["scope"] == "misto"


def test_lucro_consolidado_e_dos_controladores():
    """Decisão do usuário (01/12/2026): mostrar o lucro consolidado (3.11) e o dos controladores (3.11.01)."""
    c = model()
    for i, end in enumerate(ENDS):
        kind = "DFP" if i == 3 else "ITR"
        c.add(kind, end, "DRE", "3.11", 25 * (i + 1), "2024-01-01", end)  # acumulado: 25 por trimestre
        c.add(kind, end, "DRE", "3.11.01", 20 * (i + 1), "2024-01-01", end)  # 5 por trimestre são de minoritários
    ms, _ = metrics(c)
    assert ms[("Q", ENDS[1], "lucro_liquido")]["value"] == 25 and ms[("Q", ENDS[1], "lucro_controladores")]["value"] == 20
    assert ms[("LTM", ENDS[-1], "lucro_controladores")]["value"] == 80
    # demonstração só individual: não há minoritários, o lucro do período já é o da controladora
    c.rows = [replace(r, scope="ind") for r in c.rows if r.account_code != "3.11.01"]
    ms, _ = metrics(c)
    ind = ms[("Y", ENDS[-1], "lucro_controladores")]
    assert ind["value"] == 100 and "individual" in ind["reason"] and ind["scope"] == "ind"


def test_lucro_sem_atribuicao_usa_o_lucro_do_periodo():
    """Sabesp e Jalles publicam 3.11 com 3.11.01 e 3.11.02 zerados em alguns documentos: o zero não é lucro nulo."""
    c = model()
    for i, end in enumerate(ENDS):
        kind = "DFP" if i == 3 else "ITR"
        c.add(kind, end, "DRE", "3.11", 25 * (i + 1), "2024-01-01", end)
        attributed = i >= 1  # o 1T não traz a divisão; do 2T em diante, 20 por trimestre aos controladores
        c.add(kind, end, "DRE", "3.11.01", 25 + 20 * i if attributed else 0, "2024-01-01", end)
        c.add(kind, end, "DRE", "3.11.02", 5 * i if attributed else 0, "2024-01-01", end)
    ms, res = metrics(c)
    assert ms[("Q", ENDS[0], "lucro_controladores")]["value"] == 25  # sem divisão: o lucro do período
    assert ms[("Q", ENDS[1], "lucro_controladores")]["value"] == 20  # 45 acumulado − 25 do 1T
    notes = [i for i in res.issues if i["rule_code"] == "lucro_sem_atribuicao"]
    assert len(notes) == 1 and "não preencheu" in notes[0]["message"]


def test_lucro_sem_divisao_fica_estimado_e_sinalizado():
    """Decisão do usuário (#035): usar o lucro do período, com status `estimated` e motivo visível."""
    c = model()
    for i, end in enumerate(ENDS):
        kind = "DFP" if i == 3 else "ITR"
        c.add(kind, end, "DRE", "3.11", 25 * (i + 1), "2024-01-01", end)
        c.add(kind, end, "DRE", "3.11.01", 0 if i == 0 else 25 + 20 * i, "2024-01-01", end)
        c.add(kind, end, "DRE", "3.11.02", 0 if i == 0 else 5 * i, "2024-01-01", end)
    ms, res = metrics(c)
    q1 = ms[("Q", ENDS[0], "lucro_controladores")]
    assert (q1["value"], q1["status"]) == (25, "estimated") and "estimado" in q1["reason"]
    assert ms[("LTM", ENDS[-1], "lucro_controladores")]["status"] == "estimated"  # a janela inclui o 1T
    assert ms[("Q", ENDS[2], "lucro_controladores")]["status"] == "derived"  # 9M − 6M, ambos com divisão
    facts = {(n["period_type"], str(n["period_end"]), n["key"]): n for n in res.normalized}
    assert facts[("Q", ENDS[0], "lucro_controladores")]["status"] == "estimated"


def test_ajuste_fica_na_base_em_que_foi_feito():
    """#034, P1: a DFP da data passa a ser consolidada; o ajuste feito na base individual não atravessa."""
    from datetime import date as D

    adj = {("BP", D(2024, 12, 31), "emprestimos_lp"): (Decimal(300), 1, "repete o saldo individual", "ind")}
    c = model()
    c.rows = [replace(r, scope="ind") for r in c.rows]
    ms, _ = metrics(c, overrides=adj)
    assert ms[("Q", "2024-12-31", "divida_liquida")]["adjusted"]  # mesma base: vale
    c.rows = [replace(r, scope="con", value=Decimal(600)) if r.kind == "DFP" and r.account_code == "2.02.01"
              else replace(r, scope="con") if r.kind == "DFP" else r for r in c.rows]
    ms, res = metrics(c, overrides=adj)
    q = ms[("Q", "2024-12-31", "divida_liquida")]
    assert (q["value"], q["adjusted"], q["scope"]) == (620, False, "con")
    [note] = [i for i in res.issues if i["rule_code"] == "ajuste_outro_escopo" and str(i["period_end"]) == "2024-12-31"
              and "base individual" in i["message"]][:1]
    assert "#1" in note["message"]


def test_janela_com_tres_individuais_e_um_consolidado_e_mista():
    """#034, P2: a janela registra os documentos dos quatro fechamentos."""
    c = model()
    c.rows = [replace(r, scope="ind") if r.kind == "ITR" else r for r in c.rows]
    ms, _ = metrics(c)
    rec = ms[("LTM", ENDS[-1], "receita")]
    assert (rec["value"], rec["scope"]) == (None, "misto")
    assert ms[("LTM", ENDS[-1], "liquidez_corrente")]["scope"] == "con"  # saldo da própria data


def test_comparativo_sem_divisao_nao_marca_o_periodo_atual():
    """A marca é por período: um ITR com divisão pode trazer o comparativo do ano anterior sem ela (Sabesp 3T26)."""
    c = model()
    for i, end in enumerate(ENDS):
        kind = "DFP" if i == 3 else "ITR"
        c.add(kind, end, "DRE", "3.11", 25 * (i + 1), "2024-01-01", end)
        c.add(kind, end, "DRE", "3.11.01", 20 * (i + 1), "2024-01-01", end)
        c.add(kind, end, "DRE", "3.11.02", 5 * (i + 1), "2024-01-01", end)
        prior = (f"2023-{end[5:]}", "2023-01-01")  # comparativo do ano anterior, sem divisão
        c.add(kind, end, "DRE", "3.11", 10, prior[1], prior[0])
        c.add(kind, end, "DRE", "3.11.01", 0, prior[1], prior[0])
        c.add(kind, end, "DRE", "3.11.02", 0, prior[1], prior[0])
    ms, _ = metrics(c)
    assert ms[("Q", ENDS[2], "lucro_controladores")]["status"] == "derived"
    assert ms[("Q", ENDS[2], "lucro_controladores")]["value"] == 20
