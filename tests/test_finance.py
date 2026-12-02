"""Motor financeiro com números SINTÉTICOS conhecidos (`docs/metodologia.md`).

Companhia-modelo de 2024 (R$ mil, acumulado no ano): receita 100/220/360/500; EBIT 30/60/90/120; D&A na DVA
−10/−20/−30/−40; FCO 50/100/150/200; capex −20/−40/−60/−80; juros pagos no financiamento −5/−10/−15/−20;
arrendamento pago −1/−2/−3/−4. Balanço igual em todas as datas: empréstimos 100 (CP) + 300 (LP), dos quais 20 de
arrendamento; mais 30 de arrendamento fora de empréstimos; caixa 50, aplicações 10.
"""

from datetime import date
from decimal import Decimal

import pytest

from creditradar.finance.engine import Row, build

D = date.fromisoformat
ENDS = ["2024-03-31", "2024-06-30", "2024-09-30", "2024-12-31"]
YTD = dict(receita=[100, 220, 360, 500], ebit=[30, 60, 90, 120], da=[-10, -20, -30, -40], fco=[50, 100, 150, 200],
           capex=[-20, -40, -60, -80], juros=[-5, -10, -15, -20], arrend=[-1, -2, -3, -4])
BP = {"1": 1000, "1.01": 200, "1.01.01": 50, "1.01.02": 10, "2": 1000, "2.01": 150, "2.01.04": 100,
      "2.01.04.03": 20, "2.02": 350, "2.02.01": 300, "2.02.02.02.08": 30, "2.03": 500}
BP_DESC = {"2.01.04.03": "Financiamento por Arrendamento", "2.02.02.02.08": "Passivo de Arrendamento"}


class Company:
    def __init__(self):
        self.rows: list[Row] = []
        self.doc_ids: dict[tuple, int] = {}

    def doc(self, kind, ref, version=1):
        return self.doc_ids.setdefault((kind, ref, version), len(self.doc_ids) + 1)

    def add(self, kind, ref, stmt, code, value, start=None, end=None, *, version=1, scope="con", desc=None):
        self.rows.append(Row(self.doc(kind, ref, version), kind, D(ref), version, stmt, scope,
                             D(start) if start else None, D(end or ref), code, desc or code,
                             None if value is None else Decimal(value)))

    def remove(self, code=None, desc=None):
        self.rows = [r for r in self.rows if not ((code and r.account_code == code) or (desc and r.account_description == desc))]


def model(*, skip=(), dfc_lines=None, bp=None, fy="2024-01-01", **override) -> Company:
    c = Company()
    ytd = {**YTD, **override}
    for i, end in enumerate(ENDS):
        if end in skip:
            continue
        kind = "DFP" if i == 3 else "ITR"
        flows = {("DRE", "3.01"): ytd["receita"][i], ("DRE", "3.05"): ytd["ebit"][i], ("DVA", "7.04.01"): ytd["da"][i],
                 ("DFC_MI", "6.01"): ytd["fco"][i]}
        for (stmt, code), v in flows.items():
            if v is not None:
                c.add(kind, end, stmt, code, v, fy, end)
        lines = dfc_lines(i) if dfc_lines else [
            ("6.02.01", "Aquisição de ativo imobilizado", ytd["capex"][i]),
            ("6.03.02", "Pagamento de juros de empréstimos", ytd["juros"][i]),
            ("6.03.03", "Pagamento de arrendamentos", ytd["arrend"][i]),
        ]
        for code, desc, v in lines:
            c.add(kind, end, "DFC_MI", code, v, fy, end, desc=desc)
        for code, v in (bp or BP).items():
            c.add(kind, end, "BPA" if code.startswith("1") else "BPP", code, v, None, end, desc=BP_DESC.get(code))
    return c


def metrics(c: Company, **kw):
    res = build(c.rows, **kw)
    return {(m["period_type"], str(m["period_end"]), m["metric_key"]): m for m in res.metrics}, res


def val(ms, pt, end, key):
    m = ms[(pt, end, key)]
    return m["value"], m["status"], m["reason"]


def test_trimestres_desacumulados_e_4t_derivado():
    ms, _ = metrics(model())
    assert [val(ms, "Q", e, "receita")[0] for e in ENDS] == [100, 120, 140, 140]  # 4T = 500 − 360
    assert [val(ms, "Q", e, "ebitda")[0] for e in ENDS] == [40, 40, 40, 40]  # EBIT + D&A da DVA
    assert val(ms, "Q", ENDS[3], "capex")[0] == -20 and val(ms, "Q", ENDS[3], "fcl_reportado")[0] == 30


def test_ltm_exige_quatro_trimestres_consecutivos():
    ms, _ = metrics(model())
    assert val(ms, "LTM", ENDS[3], "ebitda")[:2] == (160, "derived")
    assert val(ms, "LTM", ENDS[2], "ebitda")[1] == "missing"  # só 3 trimestres disponíveis
    ms, _ = metrics(model(skip=("2024-06-30",)))
    assert val(ms, "Q", ENDS[2], "receita")[1] == "missing"  # sem o 6M, o 3T não pode ser desacumulado
    assert val(ms, "LTM", ENDS[3], "ebitda")[1] == "missing"


def test_da_ausente_nunca_vira_ebitda_igual_ao_ebit():
    c = model()
    c.remove(code="7.04.01")
    ms, _ = metrics(c)
    value, status, reason = val(ms, "Q", ENDS[0], "ebitda")
    assert value is None and status == "missing" and "7.04.01" in reason
    assert val(ms, "LTM", ENDS[3], "divida_liquida_ebitda")[1] == "missing"


def test_zero_reportado_e_preservado():
    ms, _ = metrics(model(da=[0, 0, 0, 0]))
    assert val(ms, "Q", ENDS[0], "d_a")[:2] == (0, "reported") and val(ms, "Q", ENDS[0], "ebitda")[0] == 30


def test_versao_retificada_substitui_a_original():
    c = model()
    c.add("ITR", ENDS[0], "DRE", "3.01", 110, "2024-01-01", ENDS[0], version=2)
    for r in [r for r in c.rows if r.reference_date == D(ENDS[0]) and r.version == 1 and r.account_code != "3.01"]:
        c.rows.append(r.__class__(**{**r.__dict__, "version": 2, "doc_id": c.doc("ITR", ENDS[0], 2)}))
    ms, _ = metrics(c)
    assert val(ms, "Q", ENDS[0], "receita")[0] == 110 and val(ms, "Q", ENDS[1], "receita")[0] == 110  # 220 − 110


def test_d1_fcl_ajustado_e_elegibilidade():
    ms, _ = metrics(model())
    assert val(ms, "Q", ENDS[3], "fcl_ajustado")[0] == 24  # 50 − 5 − 1 − 20
    assert val(ms, "LTM", ENDS[3], "fcl_ajustado")[0] == 96 and val(ms, "LTM", ENDS[3], "fcl_reportado")[0] == 120
    mixed = model(dfc_lines=lambda i: [("6.02.01", "Aquisição de ativo imobilizado", YTD["capex"][i]),
                                       ("6.03.02", "Pagamento de principal e juros", YTD["juros"][i]),
                                       ("6.03.03", "Pagamento de arrendamentos", YTD["arrend"][i])])
    ms, _ = metrics(mixed)
    value, status, reason = val(ms, "Q", ENDS[0], "fcl_ajustado")
    assert value is None and status == "ambiguous" and "principal e juros" in reason
    assert val(ms, "Q", ENDS[0], "fcl_reportado")[0] == 30  # o reportado segue disponível, separado
    no_interest = model(dfc_lines=lambda i: [("6.02.01", "Aquisição de ativo imobilizado", YTD["capex"][i]),
                                             ("6.03.03", "Pagamento de arrendamentos", YTD["arrend"][i])])
    ms, _ = metrics(no_interest)
    assert val(ms, "Q", ENDS[0], "fcl_ajustado")[1] == "missing"  # há dívida e os juros não foram identificados
    double = model(dfc_lines=lambda i: [("6.02.01", "Aquisição de ativo imobilizado", YTD["capex"][i]),
                                        ("6.03.02", "Pagamento de juros de empréstimos", YTD["juros"][i]),
                                        ("6.03.03", "Pagamento de arrendamentos", YTD["arrend"][i]),
                                        ("6.03.04", "Juros de arrendamento pagos", -1)])
    ms, _ = metrics(double)
    assert "dupla contagem" in val(ms, "Q", ENDS[0], "fcl_ajustado")[2]


def test_4t_com_linha_que_muda_de_significado_entre_itr_e_dfp():
    """Como na Motiva: no ITR os juros vêm em linha própria; na DFP, junto com o principal."""
    def lines(i):
        base = [("6.02.01", "Aquisição de ativo imobilizado", YTD["capex"][i])]
        if i < 3:
            return base + [("6.03.05", "Pagamentos de principal", -50 * (i + 1)),
                           ("6.03.06", "Pagamentos de juros", YTD["juros"][i])]
        return base + [("6.03.05", "Pagamentos de principal e juros", -220), ("6.03.06", "Pagamentos de juros", 0)]
    ms, _ = metrics(model(dfc_lines=lines))
    assert val(ms, "Q", ENDS[2], "juros_pagos")[0] == -5
    value, status, _ = val(ms, "Q", ENDS[3], "juros_pagos")
    assert value is None and status == "ambiguous"  # nunca +15 por diferença de contas com significados distintos


def test_d2_divida_com_e_sem_arrendamento():
    ms, _ = metrics(model())
    assert val(ms, "Q", ENDS[0], "divida_bruta")[0] == 380  # 100 + 300 − 20 de arrendamento dentro de empréstimos
    assert val(ms, "Q", ENDS[0], "divida_liquida")[0] == 320  # 380 − 50 − 10
    assert val(ms, "Q", ENDS[0], "divida_liquida_com_arrendamento")[0] == 370  # 320 + 20 + 30, sem dupla contagem
    assert val(ms, "LTM", ENDS[3], "divida_liquida_ebitda")[0] == Decimal("2")  # 320 / 160
    no_lease = {k: v for k, v in BP.items() if k not in BP_DESC}
    ms, _ = metrics(model(bp=no_lease))
    assert val(ms, "Q", ENDS[0], "divida_liquida")[0] == 340
    assert val(ms, "Q", ENDS[0], "divida_liquida_com_arrendamento")[1] == "missing"


def test_d3_ebitda_sem_equivalencia():
    c = model()
    for i, end in enumerate(ENDS):
        c.add("DFP" if i == 3 else "ITR", end, "DRE", "3.04.06", 5 * (i + 1), "2024-01-01", end)
    ms, _ = metrics(c)
    assert val(ms, "Q", ENDS[0], "ebitda_sem_equivalencia")[0] == 35
    ms, _ = metrics(model())
    assert val(ms, "Q", ENDS[0], "ebitda_sem_equivalencia")[1] == "missing"  # sem a linha isolada, não inventa


def test_d4_denominador_negativo_nao_gera_multiplo():
    ms, _ = metrics(model(ebit=[-30, -60, -90, -120]))
    value, status, reason = val(ms, "LTM", ENDS[3], "divida_liquida_ebitda")
    assert value is None and status == "not_meaningful" and "EBITDA" in reason
    ms, _ = metrics(model(), )
    assert val(ms, "LTM", ENDS[3], "cobertura_juros")[0] == 8  # 160 / 20


def test_d5_anual_usa_comparativo_reapresentado_e_sinaliza():
    c = model()
    nxt = "2025-12-31"
    for code, v in (("3.01", 450), ("3.05", 100), ("3.10", 12)):
        c.add("DFP", nxt, "DRE", code, v, "2024-01-01", "2024-12-31")
    c.add("DFP", nxt, "DRE", "3.01", 600, "2025-01-01", nxt)
    ms, res = metrics(c)
    assert val(ms, "Y", "2024-12-31", "receita")[0] == 450 and ms[("Y", "2024-12-31", "receita")]["basis"] == "reapresentado"
    assert val(ms, "Q", ENDS[3], "receita")[0] == 140  # o trimestral continua na base original
    rules = {i["rule_code"] for i in res.issues}
    assert {"reapresentacao", "base_mista_descontinuadas"} <= rules


def test_consolidado_preferido_e_individual_quando_nao_ha():
    c = model()
    for r in list(c.rows):
        if r.account_code == "3.01":
            c.rows.append(r.__class__(**{**r.__dict__, "scope": "ind", "value": r.value * 10}))
    ms, _ = metrics(c)
    assert val(ms, "Q", ENDS[0], "receita")[0] == 100
    only_ind = model()
    only_ind.rows = [r.__class__(**{**r.__dict__, "scope": "ind"}) for r in only_ind.rows]
    ms, _ = metrics(only_ind)
    assert val(ms, "Q", ENDS[0], "receita")[0] == 100
    mixed = model()
    mixed.rows = [r.__class__(**{**r.__dict__, "scope": "ind"}) if r.reference_date == D(ENDS[0]) else r
                  for r in mixed.rows]
    ms, _ = metrics(mixed)
    assert val(ms, "Q", ENDS[1], "receita")[1] == "ambiguous"  # não desacumula consolidado menos individual


def test_qualidade_balanco_identidades_e_conta_repetida():
    bp = {**BP, "2": 990}
    c = model(bp=bp)
    c.add("ITR", ENDS[0], "DRE", "3.03", 999, "2024-01-01", ENDS[0])
    c.add("ITR", ENDS[0], "DRE", "3.02", -1, "2024-01-01", ENDS[0])
    c.add("ITR", ENDS[1], "DVA", "7.04.01", -25, "2024-01-01", ENDS[1])  # repetida com outro valor
    ms, res = metrics(c)
    rules = {(i["rule_code"], str(i["period_end"])) for i in res.issues}
    assert ("bp_fecha", ENDS[0]) in rules and ("dre_lucro_bruto", ENDS[0]) in rules
    assert val(ms, "Q", ENDS[1], "d_a")[1] == "ambiguous"


def test_da_negativa_no_trimestre_gera_alerta():
    _, res = metrics(model(da=[-10, -20, -15, -40]))
    assert any(i["rule_code"] == "da_negativa" and str(i["period_end"]) == ENDS[2] for i in res.issues)


def test_instituicao_financeira_nao_recebe_indicadores():
    ms, res = metrics(model(), financial=True)
    assert ms == {} and res.issues[0]["rule_code"] == "instituicao_financeira"


@pytest.mark.parametrize("fy", ["2024-01-01"])
def test_resultado_deterministico(fy):
    a = build(model(fy=fy).rows)
    b = build(list(reversed(model(fy=fy).rows)))
    key = lambda m: (m["period_type"], m["period_end"], m["metric_key"])  # noqa: E731
    assert sorted((key(m), m["value"], m["status"]) for m in a.metrics) == sorted(
        (key(m), m["value"], m["status"]) for m in b.metrics)


def test_descontinuadas_reclassificadas_no_4t_nao_geram_trimestre_falso():
    """Como na Motiva em 2025: a DFP passa a separar operações descontinuadas; os ITRs do ano não."""
    c = model()
    for i, end in enumerate(ENDS):
        c.add("DFP" if i == 3 else "ITR", end, "DRE", "3.10", 12 if i == 3 else 0, "2024-01-01", end)
    ms, res = metrics(c)
    value, status, reason = val(ms, "Q", ENDS[3], "receita")
    assert value is None and status == "ambiguous" and "descontinuadas" in reason
    assert val(ms, "Q", ENDS[3], "ebitda")[1] == "ambiguous" and val(ms, "LTM", ENDS[3], "ebitda")[1] == "ambiguous"
    assert val(ms, "Q", ENDS[2], "receita")[0] == 140  # os trimestres anteriores não mudam
    assert val(ms, "Y", ENDS[3], "receita")[0] == 500  # o exercício, numa só base, segue disponível
    assert any(i["rule_code"] == "descontinuadas_no_trimestre" for i in res.issues)
