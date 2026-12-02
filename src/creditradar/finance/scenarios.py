"""Sensibilidade estática da alavancagem LTM. Valores de entrada em R$ mil."""

from decimal import Decimal

from creditradar.db import UserError
from creditradar.finance.engine import V, ratio

REQUIRED = ("divida_bruta", "caixa", "aplicacoes_cp", "divida_liquida", "ebitda", "divida_liquida_ebitda")


def simulate(metrics: dict, drop: int, funding: Decimal, spending: Decimal) -> list[dict]:
    if not 0 <= drop <= 100 or min(funding, spending) < 0:
        raise UserError("Use uma queda de 0 a 100% e valores positivos ou zero para os movimentos de caixa.")
    for key in REQUIRED:
        metric = metrics.get(key)
        if metric is None or metric["value"] is None:
            reason = (metric or {}).get("reason") or "valor ausente"
            raise UserError(f"Base indisponível para simular ({key}): {reason}.")
    scopes = {metrics[key]["scope"] for key in REQUIRED}
    if scopes not in ({"con"}, {"ind"}):
        raise UserError("O período combina bases contábeis incompatíveis.")

    debt = metrics["divida_bruta"]["value"]
    cash = metrics["caixa"]["value"] + metrics["aplicacoes_cp"]["value"]
    net = metrics["divida_liquida"]["value"]
    earnings = metrics["ebitda"]["value"]
    next_cash = cash + funding - spending
    if next_cash < 0:
        raise UserError("O consumo supera o caixa, as aplicações de curto prazo e a captação informada.")
    next_earnings = earnings * (100 - drop) / 100
    next_net = net + spending  # a captação aumenta dívida e caixa no mesmo valor
    leverage = ratio(V(next_net, "derived"), V(next_earnings, "derived"), "EBITDA")
    rows = []
    for label, base, scenario in (
        ("Dívida bruta sem arrendamento", debt, debt + funding),
        ("Caixa e aplicações de curto prazo", cash, next_cash),
        ("Dívida líquida sem arrendamento", net, next_net),
        ("EBITDA dos últimos 12 meses", earnings, next_earnings),
    ):
        rows.append(dict(indicador=label, unidade="R$ mi", base=base / 1000, cenario=scenario / 1000,
                         variacao=(scenario - base) / 1000, motivo=""))
    base_ratio = metrics["divida_liquida_ebitda"]["value"]
    rows.append(dict(indicador="Dívida líquida / EBITDA", unidade="×", base=base_ratio, cenario=leverage.value,
                     variacao=leverage.value - base_ratio if leverage.ok else None,
                     motivo="" if leverage.ok else "EBITDA do cenário igual ou inferior a zero"))
    return rows
