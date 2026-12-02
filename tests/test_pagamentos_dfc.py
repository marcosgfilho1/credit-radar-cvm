"""Descrições públicas da DFP 2025 no bloco de reconciliação do lucro."""

from decimal import Decimal

import pytest

from creditradar.finance.accounts import Line, classify_flows


@pytest.mark.parametrize("code,description,value,expected", [
    ("6.01.01.19", "Encerramento antecipado e alterações em pagamentos de contratos de arrendamento", -3407000, None),
    ("6.01.01.03", "Juros Provisionados e não Pagos", 33148174, None),
    ("6.01.01.08", "Juros sobre pagamentos em atraso", 551, None),
    ("6.01.01.09", "Juros Pagos", -477128, "juros_pagos_op"),
], ids=["petrobras", "pettenati", "sbf", "celesc"])
def test_pagamento_no_bloco_de_ajustes(code, description, value, expected):
    line = Line(code, description, Decimal(value))
    result = classify_flows([line])
    assert set(result) == ({expected} if expected else set())
    if expected:
        assert result[expected].lines == [line]


@pytest.mark.parametrize("code,description,value,key", [
    ("6.03.04", "Amortizações de juros - financiamentos", -10311000, "juros_pagos_fin"),
    ("6.03.08", "Amortizações de arrendamentos", -52437000, "arrendamentos_pagos_fin"),
    ("6.03.04", "Amortização de principal de arrendamento mercantil", -592842, "arrendamentos_pagos_fin"),
    ("6.03.03", "Passivo de arrendamento - amortizações", -301272, "arrendamentos_pagos_fin"),
], ids=["petrobras-juros", "petrobras-arrendamento", "rumo", "localiza"])
def test_amortizacoes_financiamento(code, description, value, key):
    line = Line(code, description, Decimal(value))
    result = classify_flows([line])
    assert result[key].lines == [line] and not result[key].mixed


def test_weg_apenas_folhas_negativas_com_nome_de_ativo():
    lines = [Line("6.02.02", "Imobilizado", Decimal(-2563450)), Line("6.02.03", "Intangível", Decimal(-127871)),
             Line("6.02.04", "Recebimento na venda de Ativo Imobilizado e Intangível", Decimal(49783)),
             Line("6.02.05", "Imobilizado", Decimal(20)), Line("6.02.06", "Intangível", Decimal(-100)),
             Line("6.02.06.01", "Outros investimentos", Decimal(-100))]
    assert classify_flows(lines)["capex"].lines == lines[:2]


@pytest.mark.parametrize("principal", ["Amortização de principal de arrendamento mercantil",
                                       "Passivo de arrendamento - amortizações"])
def test_principal_e_juros_segregados_so_deduzem_pagamentos_financeiros(principal):
    from tests.test_finance import ENDS, metrics, model, val

    # Como na Rumo, juros de arrendamento no financiamento; na Localiza, no operacional.
    interest_code = "6.03.05" if "principal" in principal else "6.01.03.03"
    def lines(i):
        return [(code, desc, amount * (i + 1)) for code, desc, amount in [
            ("6.02.02", "Imobilizado", -20), ("6.03.03", "Amortizações de juros - financiamentos", -5),
            ("6.03.04", principal, -2), (interest_code, "Pagamento de juros de arrendamento", -1)]]
    ms, _ = metrics(model(dfc_lines=lines))
    expected = 22 if interest_code.startswith("6.03") else 23
    assert val(ms, "Q", ENDS[1], "fcl_ajustado")[0] == expected
    assert val(ms, "Y", ENDS[-1], "fcl_ajustado")[0] == 4 * expected
