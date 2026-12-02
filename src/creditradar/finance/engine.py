"""Motor financeiro puro: recebe as linhas brutas de uma companhia e devolve fatos normalizados, indicadores e
verificações de qualidade. Não acessa o banco, para ser testável com números conhecidos.

Regras (ver `docs/metodologia.md`):
- Versão vigente de cada entrega (maior versão do índice). Consolidado quando existir; senão individual, rotulado.
- Trimestre: 1T = acumulado do ITR; 2T e 3T = diferença de acumulados; 4T = DFP original − 9M do ITR (D5).
- Anual: comparativo reapresentado da DFP seguinte quando existe; senão a DFP original, com a base indicada (D5).
- Ausência nunca vira zero. Denominador ≤ 0 gera `not_meaningful` (D4). FCL ajustado só com elegibilidade (D1).
"""

from __future__ import annotations

import dataclasses
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from creditradar.finance.accounts import (
    BALANCE_ACCOUNTS,
    BIOLOGICAL,
    FLOW_ACCOUNTS,
    IDENTITIES,
    Line,
    classify_flows,
    lease_liabilities,
    material_other_flows,
    plain,
    principal_only,
)

FORMULA_VERSION = "2.6"
TOLERANCE = Decimal("1")  # R$ mil, para identidades e controles
RATIO = Decimal("0.000001")
CLASSIFIED = ("capex", "juros_pagos_op", "juros_pagos_fin", "arrendamentos_pagos_op", "arrendamentos_pagos_fin",
              "juros_arrendamento_op", "juros_arrendamento_fin", "da_dfc")


# ------------------------------------------------------------------ valores com status

@dataclass(frozen=True)
class V:
    value: Decimal | None
    status: str  # reported | derived | override | missing | ambiguous | not_meaningful
    reason: str = ""
    docs: tuple[int, ...] = ()
    adjusted: bool = False  # depende de algum ajuste manual do analista

    absent_line: bool = False  # nenhum lançamento identificado neste bloco da DFC

    lease_principal_only: bool = False

    estimated: bool = False  # depende de lucro sem divisão publicada entre controladores e minoritários

    @property
    def ok(self) -> bool:
        return self.value is not None and self.status in ("reported", "derived", "override", "estimated")


def missing(reason: str) -> V:
    return V(None, "missing", reason)


def _bad(*vs: V) -> V | None:
    for status in ("ambiguous", "missing", "not_meaningful"):
        for v in vs:
            if v.status == status:
                return V(None, status, v.reason, _docs(*vs), adjusted=_adj(*vs),
                         absent_line=all(x.absent_line for x in vs))
    return None


def _docs(*vs: V) -> tuple[int, ...]:
    return tuple(sorted({d for v in vs for d in v.docs}))


def _adj(*vs: V) -> bool:
    return any(v.adjusted for v in vs)


def add(*vs: V) -> V:
    return _bad(*vs) or V(sum((v.value for v in vs), Decimal(0)), "derived", docs=_docs(*vs), adjusted=_adj(*vs),
                          estimated=any(v.estimated for v in vs))


def sub(a: V, b: V) -> V:
    return _bad(a, b) or V(a.value - b.value, "derived", docs=_docs(a, b), adjusted=_adj(a, b),
                          lease_principal_only=a.lease_principal_only and b.lease_principal_only,
                          estimated=a.estimated or b.estimated)


def neg(a: V) -> V:
    return _bad(a) or V(-a.value, a.status, a.reason, a.docs, a.adjusted)


def ratio(num: V, den: V, label: str) -> V:
    bad = _bad(num, den)
    if bad:
        return bad
    if den.value <= 0:
        # um ajuste que torna o múltiplo indisponível continua marcado (#026, P2.2)
        return V(None, "not_meaningful", f"{label} ≤ 0 ({den.value})", _docs(num, den), adjusted=_adj(num, den))
    return V((num.value / den.value).quantize(RATIO), "derived", docs=_docs(num, den), adjusted=_adj(num, den))


# ------------------------------------------------------------------ entrada

@dataclass(frozen=True)
class Row:
    doc_id: int
    kind: str  # ITR | DFP
    reference_date: date
    version: int
    statement: str
    scope: str
    period_start: date | None
    period_end: date
    account_code: str
    account_description: str
    value: Decimal | None  # R$ mil


@dataclass
class Result:
    normalized: list[dict] = field(default_factory=list)
    metrics: list[dict] = field(default_factory=list)
    issues: list[dict] = field(default_factory=list)


def month_end(start: date, months: int) -> date:
    y, m = start.year, start.month - 1 + months
    return date(y + m // 12, m % 12 + 1, 1) - timedelta(days=1)


# ------------------------------------------------------------------ documentos

class Documents:
    """Índice das linhas por documento vigente."""

    def __init__(self, rows: list[Row], res: Result):
        latest: dict[tuple[str, date], tuple[int, int]] = {}
        for r in rows:
            key = (r.kind, r.reference_date)
            if key not in latest or r.version > latest[key][0]:
                latest[key] = (r.version, r.doc_id)
        self.doc_by_ref = {key: doc for key, (_, doc) in latest.items()}
        self.version = {doc: v for (v, doc) in latest.values()}
        selected = set(self.doc_by_ref.values())
        scopes: dict[int, set[str]] = defaultdict(set)
        for r in rows:
            if r.doc_id in selected:
                scopes[r.doc_id].add(r.scope)
        self.scope = {doc: ("con" if "con" in s else "ind") for doc, s in scopes.items()}
        self.values: dict[int, dict[tuple, list[Decimal | None]]] = defaultdict(lambda: defaultdict(list))
        self.lines: dict[tuple[int, str, date | None, date], list[Line]] = defaultdict(list)
        selected_rows = [r for r in rows if self.scope.get(r.doc_id) == r.scope]
        selected_rows, self.estimated = _fill_unattributed_profit(selected_rows, res)
        for r in selected_rows:
            stmt = "DFC" if r.statement.startswith("DFC") else r.statement
            self.values[r.doc_id][(stmt, r.account_code, r.period_start, r.period_end)].append(r.value)
            self.lines[(r.doc_id, stmt, r.period_start, r.period_end)].append(
                Line(r.account_code, r.account_description or "", r.value))
        self._classified: dict[tuple, dict] = {}

    def doc(self, kind: str, ref: date) -> int | None:
        return self.doc_by_ref.get((kind, ref))

    def fixed(self, doc: int | None, stmt: str, code: str, start: date | None, end: date) -> V:
        if doc is None:
            return missing(f"documento de {end:%d/%m/%Y} ausente")
        vals = self.values[doc].get((stmt, code, start, end))
        if not vals:
            return V(None, "missing", f"conta {code} ausente no documento", (doc,))
        known = {v for v in vals if v is not None}
        if not known:
            return V(None, "missing", f"conta {code} sem valor em reais", (doc,))
        if len(known) > 1:
            return V(None, "ambiguous", f"conta {code} repetida com valores diferentes", (doc,))
        return V(known.pop(), "reported", docs=(doc,), estimated=(doc, stmt, code, start, end) in self.estimated)

    def classified(self, doc: int | None, key: str, start: date | None, end: date) -> V:
        if doc is None:
            return missing(f"documento de {end:%d/%m/%Y} ausente")
        ck = (doc, start, end)
        if ck not in self._classified:
            self._classified[ck] = classify_flows(self.lines.get((doc, "DFC", start, end), []))
        item = self._classified[ck].get(key)
        if item is None:
            return V(None, "missing", f"{key} não identificado na DFC", (doc,), absent_line=True)
        if item.mixed:
            return V(None, "ambiguous", f"{key}: principal e juros na mesma linha", (doc,))
        principal = key.startswith("arrendamentos_pagos_") and all(principal_only(line) for line in item.lines)
        return _sum_lines(item.lines, doc, lease_principal_only=principal)

    def balance_lines(self, doc: int | None, end: date) -> list[Line]:
        return self.lines.get((doc, "BPP", None, end), []) if doc is not None else []


# ------------------------------------------------------------------ séries

def _flow(docs: Documents, doc: int | None, key: str, start: date, end: date) -> V:
    if key in FLOW_ACCOUNTS:
        stmt, code = FLOW_ACCOUNTS[key]
        return docs.fixed(doc, stmt, code, start, end)
    return docs.classified(doc, key, start, end)


def _sum_lines(lines: list[Line], doc: int, *, lease_principal_only: bool = False) -> V:
    for line in lines:
        if line.value is None:
            return V(None, "missing", f"conta {line.code} sem valor em reais", (doc,))
    return V(sum((line.value for line in lines), Decimal(0)), "derived", docs=(doc,), lease_principal_only=lease_principal_only)


def _balance(docs: Documents, doc: int | None, end: date) -> dict[str, V]:
    out = {key: docs.fixed(doc, stmt, code, None, end) for key, (stmt, code) in BALANCE_ACCOUNTS.items()}
    lines = docs.balance_lines(doc, end)
    if doc is not None and lines:
        inside, outside = lease_liabilities(lines)
        out["arrendamento_em_emprestimos"] = _sum_lines(inside, doc)
        out["arrendamento_fora_emprestimos"] = _sum_lines(outside, doc)
        out["arrendamento_identificado"] = V(Decimal(1 if (inside or outside) else 0), "derived", docs=(doc,))
    else:
        for key in ("arrendamento_em_emprestimos", "arrendamento_fora_emprestimos", "arrendamento_identificado"):
            out[key] = missing("balanço ausente")
    return out


FLOW_KEYS = tuple(FLOW_ACCOUNTS) + CLASSIFIED
# Linhas de operações continuadas: mudam de base quando operações passam a descontinuadas no meio do exercício.
CONTINUING = tuple(k for k, (stmt, _) in FLOW_ACCOUNTS.items()
                   if stmt == "DRE" and k not in ("lucro_liquido", "lucro_controladores", "resultado_descontinuadas"))


def fiscal_years(docs: Documents, rows: list[Row]) -> list[date]:
    """Início do exercício de cada documento vigente: a data inicial mais antiga da receita do próprio período
    (o ITR também traz o trimestre isolado, com início mais recente)."""
    per_doc: dict[int, set[date]] = defaultdict(set)
    for r in rows:
        if (r.statement == "DRE" and r.account_code == "3.01" and r.period_start and r.period_end == r.reference_date
                and docs.scope.get(r.doc_id) == r.scope):
            per_doc[r.doc_id].add(r.period_start)
    return sorted({min(s) for s in per_doc.values()})


def _apply_overrides(values: dict[str, V], period_type: str, end: date, overrides: dict,
                     docs: Documents, target_doc: int | None, original_doc: int | None, res: Result) -> None:
    """O saldo ou fluxo só recebe ajustes feitos na base do documento usado nesta visão."""
    for key, orig in values.items():
        hit = overrides.get((period_type, end, key))
        if hit is None:
            continue
        new_value, override_id, reason, *stored_scope = hit
        # A API em memória também aceita ajustes feitos diretamente sobre o documento original (tuplas de 3 itens).
        base = stored_scope[0] if stored_scope else docs.scope.get(original_doc)
        target = docs.scope.get(target_doc)
        if base is None:
            _override_issue(res, end, "ajuste_base_desconhecida", "warning",
                   f"Ajuste #{override_id} ({key}) pendente de reconciliação. Confira a fonte e registre um novo ajuste "
                   "na base do período para aplicá-lo.", override=override_id)
            continue
        if target != base or any(docs.scope.get(d) != base for d in orig.docs):
            names = {"con": "consolidada", "ind": "individual", None: "indisponível"}
            _override_issue(res, end, "ajuste_outro_escopo", "info",
                   f"Ajuste #{override_id} ({key}) da base {names[base]} não aplicado ao período {end:%d/%m/%Y} "
                   f"com base {names[target]}", override=override_id)
            continue
        shown = f"{_n(orig.value)}" if orig.value is not None else orig.status
        values[key] = V(new_value, "override", f"ajuste #{override_id} do analista (calculado da CVM: {shown}): {reason}",
                        orig.docs or (target_doc,), adjusted=True, lease_principal_only=orig.lease_principal_only)


def _override_issue(res: Result, end: date, rule: str, severity: str, message: str, *, override: int) -> None:
    # O balanço de encerramento pode alimentar simultaneamente as visões trimestral e anual.
    if not any(i["rule_code"] == rule and i["details"]["override"] == override for i in res.issues):
        _issue(res, end, rule, severity, message, override=override)


def _fill_unattributed_profit(rows: list[Row], res: Result) -> tuple[list[Row], frozenset[tuple]]:
    """Lucro sem atribuição: 3.11 publicado com 3.11.01 e 3.11.02 zerados (ex.: Sabesp em 2025, Jalles em vários ITR).

    O zero não significa lucro nulo dos controladores, e sim que a companhia não preencheu a divisão. Nesses documentos
    o lucro dos controladores usa o lucro do período, com status `estimated` e motivo (decisão do usuário, #035).
    Devolve as linhas e as chaves (documento, DRE, 3.11.01, início, fim) estimadas: só o período sem divisão,
    não o documento inteiro (um ITR com divisão pode trazer o comparativo do ano anterior sem ela).
    """
    groups: dict[tuple, dict[str, Row]] = defaultdict(dict)
    for r in rows:
        if r.statement == "DRE" and r.account_code in ("3.11", "3.11.01", "3.11.02"):
            groups[(r.doc_id, r.scope, r.period_start, r.period_end)][r.account_code] = r
    replace_rows: dict[int, Row] = {}
    keys: set[tuple] = set()
    noted: set[tuple] = set()
    for g in groups.values():
        total, ctrl, minority = g.get("3.11"), g.get("3.11.01"), g.get("3.11.02")
        if (total is None or ctrl is None or total.value in (None, 0) or ctrl.value != 0
                or (minority is not None and minority.value not in (None, 0))):
            continue
        replace_rows[id(ctrl)] = dataclasses.replace(ctrl, value=total.value)
        keys.add((ctrl.doc_id, "DRE", "3.11.01", ctrl.period_start, ctrl.period_end))
        key = (total.doc_id, total.reference_date, total.kind)
        if key not in noted:
            noted.add(key)
            _issue(res, total.reference_date, "lucro_sem_atribuicao", "info",
                   f"{total.kind} {total.reference_date:%d/%m/%Y}: a companhia não preencheu a divisão do lucro entre "
                   "controladores e minoritários; o lucro dos controladores usa o lucro do período", document=total.doc_id)
    return ([replace_rows.get(id(r), r) for r in rows] if replace_rows else rows), frozenset(keys)


def build(rows: list[Row], *, financial: bool = False, overrides: dict | None = None) -> Result:
    """Ajustes por (Q ou BP, data, chave), com valor em R$ mil, id, motivo e base de origem."""
    overrides = overrides or {}
    res = Result()
    if financial:
        res.issues.append(dict(period_end=None, rule_code="instituicao_financeira", severity="info",
                               message="Instituição financeira: indicadores de crédito não financeiro não se aplicam"))
        return res
    if not rows:
        return res
    docs = Documents(rows, res)
    quarters: dict[date, dict[str, V]] = {}
    quarter_start: dict[date, date] = {}
    quarter_doc: dict[date, int] = {}
    fiscal_end: dict[date, date] = {}
    scope: dict[date, str] = {}
    annual: dict[date, tuple[date, dict[str, V], str]] = {}
    balances: dict[date, dict[str, V]] = {}

    for fy_start in fiscal_years(docs, rows):
        ends = [month_end(fy_start, m) for m in (3, 6, 9, 12)]
        doc_for = {e: docs.doc("DFP" if i == 3 else "ITR", e) for i, e in enumerate(ends)}
        ytd = {e: {k: _flow(docs, doc_for[e], k, fy_start, e) for k in FLOW_KEYS} for e in ends}
        for i, e in enumerate(ends):
            if doc_for[e] is None:
                continue
            prev = ends[i - 1] if i else None
            q = {}
            for k in FLOW_KEYS:
                cur = ytd[e][k]
                if prev is None:
                    q[k] = cur
                elif doc_for[prev] is None:
                    q[k] = missing(f"trimestre anterior ({prev:%d/%m/%Y}) ausente para desacumular")
                elif docs.scope.get(doc_for[e]) != docs.scope.get(doc_for[prev]):
                    q[k] = V(None, "ambiguous", "escopos diferentes (consolidado x individual) entre documentos")
                elif cur.absent_line != ytd[prev][k].absent_line and (cur.ok or ytd[prev][k].ok):
                    q[k] = missing(f"{k}: rubrica presente em apenas um dos acumulados para desacumular")
                else:
                    q[k] = sub(cur, ytd[prev][k])
            if prev is not None and doc_for[prev] is not None:
                _reclassification(res, q, ytd[prev]["resultado_descontinuadas"], ytd[e]["resultado_descontinuadas"], e)
            quarters[e], quarter_start[e] = q, (prev + timedelta(days=1)) if prev else fy_start
            quarter_doc[e] = doc_for[e]
            fiscal_end[e] = ends[-1]
            scope[e] = docs.scope[doc_for[e]]
            balances[e] = _balance(docs, doc_for[e], e)
            _quarter_checks(res, docs, doc_for[e], fy_start, e, prev, q)
        # anual (D5): comparativo reapresentado da DFP seguinte, senão original
        fy_end = ends[3]
        original = {k: ytd[fy_end][k] for k in FLOW_KEYS}
        nxt = docs.doc("DFP", month_end(fy_start, 24))
        restated = {k: _flow(docs, nxt, k, fy_start, fy_end) for k in FLOW_KEYS} if nxt else None
        if restated and restated["receita"].ok:
            annual[fy_end] = (fy_start, restated, "reapresentado")
            disc = restated["resultado_descontinuadas"]
            if disc.ok and disc.value != 0 and not (original["resultado_descontinuadas"].ok
                                                    and original["resultado_descontinuadas"].value == disc.value):
                res.issues.append(dict(
                    period_end=fy_end, rule_code="base_mista_descontinuadas", severity="warning",
                    message=f"{fy_end.year}: o comparativo reapresentado classifica operações como descontinuadas "
                            f"({_n(disc.value)} R$ mil); receita e EBITDA anuais as excluem, mas o balanço não é "
                            "reapresentado. A alavancagem anual desse exercício não é comparável à trimestral (D5)"))
            for k in ("receita", "ebit", "lucro_liquido", "fco"):
                o, r = original[k], restated[k]
                if o.ok and r.ok and abs(o.value - r.value) > TOLERANCE:
                    res.issues.append(dict(
                        period_end=fy_end, rule_code="reapresentacao", severity="info",
                        message=f"{k} de {fy_end.year} reapresentado: {_n(o.value)} → {_n(r.value)} (R$ mil)",
                        details=dict(key=k, original=str(o.value), reapresentado=str(r.value))))
        elif original["receita"].ok:
            annual[fy_end] = (fy_start, original, "original")
        for doc_id in {d for d in doc_for.values() if d is not None}:
            _identity_checks(res, docs, doc_id, fy_start)
        last = max((e for e in ends if doc_for[e] is not None), default=None)
        if last is not None:
            _biological_capex_note(res, docs, doc_for[last], fy_start, last)

    for e in quarters:
        _apply_overrides(quarters[e], "Q", e, overrides, docs, quarter_doc[e], quarter_doc[e], res)
        _apply_overrides(balances[e], "BP", e, overrides, docs, quarter_doc[e], quarter_doc[e], res)
        quarters[e]["juros_pagos"] = _interest(quarters[e])
        quarters[e]["fcl_ajustado"] = _fcl_ajustado(quarters[e], balances[e])

    # LTM e indicadores
    ends_sorted = sorted(quarters)
    for e in ends_sorted:
        q, bp = quarters[e], balances[e]
        window = _ltm_window(e, quarters)
        ltm_scope = "misto" if window and len({scope[w] for w in window}) > 1 else scope[e]
        if not window:
            ltm = dict.fromkeys(q, missing("menos de 4 trimestres consecutivos"))
        elif ltm_scope == "misto":
            window_docs = tuple(sorted({quarter_doc[w] for w in window}  # os quatro fechamentos (#034, P2)
                                       | {d for w in window for v in quarters[w].values() for d in v.docs}))
            ltm = dict.fromkeys(q, V(None, "ambiguous", "escopos diferentes na janela LTM", window_docs))
            _issue(res, e, "escopo_ltm", "warning", "A janela LTM combina escopos consolidado e individual")
        else:
            ltm = {k: add(*(quarters[w][k] for w in window)) for k in q}
        _emit_normalized(res, "Q", quarter_start[e], e, {k: q[k] for k in FLOW_KEYS}, "original", docs.scope, scope[e])
        _emit_normalized(res, "BP", None, e, bp, "original", docs.scope, scope[e])
        _emit_metrics(res, "Q", e, q, bp, None, fiscal_end[e], scope=scope[e], scopes=docs.scope)
        _emit_metrics(res, "LTM", e, ltm, bp, ltm, fiscal_end[e], scope=ltm_scope, scopes=docs.scope)
        _da_alerts(res, e, q)
    for fy_end, (fy_start, values, basis) in sorted(annual.items()):
        nxt_doc = docs.doc("DFP", month_end(fy_end + timedelta(days=1), 12))
        own_doc = docs.doc("DFP", fy_end)
        bp_doc = own_doc
        bp = _balance(docs, bp_doc, fy_end)
        y_scope = docs.scope.get(nxt_doc if basis == "reapresentado" else own_doc)
        if basis == "reapresentado":
            restated_bp = _balance(docs, nxt_doc, fy_end)
            if restated_bp["ativo_total"].ok:
                bp_doc = nxt_doc
                bp = restated_bp
        # o comparativo reapresentado só recebe o ajuste quando está na mesma base em que ele foi feito (#030, #034)
        _apply_overrides(bp, "BP", fy_end, overrides, docs, bp_doc, own_doc, res)
        _emit_normalized(res, "Y", fy_start, fy_end, values, basis, docs.scope, y_scope)
        values["juros_pagos"] = _interest(values)
        values["fcl_ajustado"] = _fcl_ajustado(values, bp)
        _emit_metrics(res, "Y", fy_end, values, bp, values, fy_end, basis=basis, scope=y_scope, scopes=docs.scope)
    return res


def _ltm_window(end: date, quarters: dict[date, dict[str, V]]) -> list[date]:
    window, cur = [], end
    for _ in range(4):
        if cur not in quarters:
            return []
        window.append(cur)
        cur = month_end(cur.replace(day=1), -2)  # fim do trimestre anterior
    return window


# ------------------------------------------------------------------ indicadores

def _dl(bp: dict[str, V], with_leases: bool) -> tuple[V, V]:
    gross = add(bp["emprestimos_cp"], bp["emprestimos_lp"])
    if gross.ok and bp["arrendamento_em_emprestimos"].ok:
        without = sub(gross, bp["arrendamento_em_emprestimos"])
    else:
        without = _bad(gross, bp["arrendamento_em_emprestimos"]) or gross
    if not with_leases:
        debt = without
    elif bp["arrendamento_identificado"].ok and bp["arrendamento_identificado"].value == 0:
        debt = V(None, "missing", "arrendamento não identificado no balanço (D2)")
    else:
        debt = add(without, bp["arrendamento_em_emprestimos"], bp["arrendamento_fora_emprestimos"])
    cash = add(bp["caixa"], bp["aplicacoes_cp"])
    return debt, sub(debt, cash)


def _interest(f: dict[str, V]) -> V:
    components = [v for v in (f["juros_pagos_op"], f["juros_pagos_fin"]) if not v.absent_line]
    return add(*components) if components else missing("juros pagos não identificados na DFC")


def _fcl_ajustado(f: dict[str, V], bp: dict[str, V]) -> V:
    """D1: FCO + juros pagos no financiamento + arrendamentos pagos no financiamento + capex, só se elegível."""
    keys = ("fco", "capex", "juros_pagos_op", "juros_pagos_fin", "arrendamentos_pagos_op", "arrendamentos_pagos_fin",
            "juros_arrendamento_op", "juros_arrendamento_fin")
    adjusted = _adj(*(f[k] for k in keys), *(bp[k] for k in ("emprestimos_cp", "emprestimos_lp", "arrendamento_em_emprestimos",
                                                               "arrendamento_fora_emprestimos") if k in bp))

    def unavailable(status: str, reason: str) -> V:
        return V(None, status, reason, adjusted=adjusted)

    base = _bad(f["fco"], f["capex"])
    if base:
        return unavailable(base.status, f"FCL ajustado: {base.reason}")
    interest_op, interest_fin = f["juros_pagos_op"], f["juros_pagos_fin"]
    for v in (interest_op, interest_fin, f["arrendamentos_pagos_op"], f["arrendamentos_pagos_fin"],
              f["juros_arrendamento_op"], f["juros_arrendamento_fin"]):
        if not v.ok and not v.absent_line:
            return unavailable(v.status, f"FCL ajustado: {v.reason}")
    if f["juros_arrendamento_fin"].ok or f["juros_arrendamento_op"].ok:
        if any(v.ok and not v.lease_principal_only for v in (f["arrendamentos_pagos_fin"], f["arrendamentos_pagos_op"])):
            return unavailable("ambiguous", "FCL ajustado: juros de arrendamento e prestação em linhas separadas (risco "
                                            "de dupla contagem)")
    gross = add(bp["emprestimos_cp"], bp["emprestimos_lp"])
    if not interest_op.ok and not interest_fin.ok:
        if not (gross.ok and gross.value == 0):
            return unavailable("missing", "FCL ajustado: juros pagos não identificados na DFC")
    leases_known = bp["arrendamento_identificado"].ok and bp["arrendamento_identificado"].value == 1
    lease_balance = add(bp["arrendamento_em_emprestimos"], bp["arrendamento_fora_emprestimos"]) if leases_known else None
    lease_paid = f["arrendamentos_pagos_fin"].ok or f["arrendamentos_pagos_op"].ok
    if lease_balance is not None and lease_balance.ok and lease_balance.value > 0 and not lease_paid:
        return unavailable("missing", "FCL ajustado: há saldo de arrendamento, mas o pagamento não foi identificado")
    zero = V(Decimal(0), "derived")
    i_fin = interest_fin if interest_fin.ok else zero
    l_fin = f["arrendamentos_pagos_fin"] if f["arrendamentos_pagos_fin"].ok else zero
    lease_interest_fin = f["juros_arrendamento_fin"] if f["juros_arrendamento_fin"].ok else zero
    if i_fin.value > 0 or l_fin.value > 0 or lease_interest_fin.value > 0:
        return unavailable("ambiguous", "FCL ajustado: pagamento com sinal positivo")
    return add(f["fco"], i_fin, l_fin, lease_interest_fin, f["capex"])


def _emit_metrics(res: Result, period_type: str, end: date, f: dict[str, V], bp: dict[str, V],
                  ltm: dict[str, V] | None, fiscal_end: date, basis: str = "original",
                  scope: str | None = None, scopes: dict[int, str] | None = None) -> None:
    """Escopo de cada indicador: o dos documentos que o sustentam (`scopes`: documento -> con | ind). Sem documento
    (valor indisponível na janela), vale o escopo do período (`scope`). Um indicador que combina documentos
    consolidados e individuais fica ambíguo e marcado como `misto` (#028, P1.2)."""
    scopes = scopes or {}
    m: dict[str, tuple[V, str]] = {}
    da = neg(f["da_dva"])  # na DVA a retenção por D&A é negativa
    if f["da_dva"].status == "missing" and f["da_dfc"].ok:
        da = V(f["da_dfc"].value, "derived", "D&A da DFC (DVA ausente)", f["da_dfc"].docs)
    ebitda = add(f["ebit"], da)
    ebitda_sem_eq = sub(ebitda, f["equivalencia"])
    m["receita"] = (f["receita"], "R$ mil")
    m["lucro_bruto"] = (f["lucro_bruto"], "R$ mil")
    m["ebit"] = (f["ebit"], "R$ mil")
    m["d_a"] = (da, "R$ mil")
    m["ebitda"] = (ebitda, "R$ mil")
    m["ebitda_sem_equivalencia"] = (ebitda_sem_eq, "R$ mil")
    m["margem_ebitda"] = (ratio(ebitda, f["receita"], "receita"), "fração")
    m["resultado_financeiro"] = (f["resultado_financeiro"], "R$ mil")
    m["lucro_liquido"] = (f["lucro_liquido"], "R$ mil")
    # Lucro dos controladores (3.11.01), o que o mercado costuma divulgar. Na demonstração individual não há
    # minoritários: o lucro do período já é o da controladora.
    controllers = f["lucro_controladores"]
    if controllers.status == "missing" and scope == "ind" and f["lucro_liquido"].ok:
        controllers = V(f["lucro_liquido"].value, "derived", "demonstração individual: o lucro do período é o da controladora",
                        f["lucro_liquido"].docs, adjusted=f["lucro_liquido"].adjusted)
    m["lucro_controladores"] = (_estimated(controllers), "R$ mil")
    m["margem_liquida"] = (ratio(f["lucro_liquido"], f["receita"], "receita"), "fração")
    m["fco"] = (f["fco"], "R$ mil")
    m["capex"] = (f["capex"], "R$ mil")
    m["fcl_reportado"] = (add(f["fco"], f["capex"]), "R$ mil")
    m["fcl_ajustado"] = (f["fcl_ajustado"], "R$ mil")
    interest = f["juros_pagos"]
    m["juros_pagos"] = (interest, "R$ mil")
    for key in ("caixa", "aplicacoes_cp", "ativo_circulante", "passivo_circulante", "patrimonio_liquido", "ativo_total"):
        m[key] = (bp[key], "R$ mil")
    debt, net = _dl(bp, with_leases=False)
    debt_l, net_l = _dl(bp, with_leases=True)
    m["divida_bruta"] = (debt, "R$ mil")
    m["divida_bruta_com_arrendamento"] = (debt_l, "R$ mil")
    m["divida_liquida"] = (net, "R$ mil")
    m["divida_liquida_com_arrendamento"] = (net_l, "R$ mil")
    m["liquidez_corrente"] = (ratio(bp["ativo_circulante"], bp["passivo_circulante"], "passivo circulante"), "x")
    m["divida_bruta_pl"] = (ratio(debt, bp["patrimonio_liquido"], "patrimônio líquido"), "x")
    if ltm is not None:  # indicadores de 12 meses: LTM no trimestral, o próprio exercício no anual
        m["divida_liquida_ebitda"] = (ratio(net, ebitda, "EBITDA"), "x")
        m["divida_liquida_ebitda_com_arrendamento"] = (ratio(net_l, ebitda, "EBITDA"), "x")
        m["cobertura_juros"] = (ratio(ebitda, neg(interest), "juros pagos") if interest.ok else interest, "x")
        m["fco_divida_bruta"] = (ratio(f["fco"], debt, "dívida bruta"), "fração")
    for key, (v, unit) in m.items():
        kinds = {scopes[d] for d in v.docs if d in scopes}
        if len(kinds) > 1:
            metric_scope = "misto"
            if v.value is not None:
                v = V(None, "ambiguous", "combina demonstrações consolidadas e individuais", v.docs, adjusted=v.adjusted)
        else:
            metric_scope = next(iter(kinds)) if kinds else scope
        res.metrics.append(dict(period_type=period_type, period_end=end, fiscal_year_end=fiscal_end,
                                metric_key=key, value=v.value, unit=unit, status=v.status, reason=v.reason or None,
                                basis=basis, adjusted=v.adjusted, scope=metric_scope,
                                dependencies=list(v.docs), formula_version=FORMULA_VERSION))


ESTIMATED_PROFIT = ("estimado: a companhia não publicou a divisão do lucro entre controladores e minoritários; "
                    "usado o lucro do período")


def _estimated(v: V) -> V:
    """Lucro dos controladores que depende de documento sem a divisão publicada: valor mantido, marcado como estimado."""
    if v.status in ("reported", "derived") and v.estimated:
        return V(v.value, "estimated", ESTIMATED_PROFIT, v.docs, adjusted=v.adjusted)
    return v


def _emit_normalized(res: Result, period_type: str, start: date | None, end: date, values: dict[str, V],
                     basis: str, scopes: dict[int, str], period_scope: str | None) -> None:
    for key, v in values.items():
        if key == "lucro_controladores":
            v = _estimated(v)
        kinds = {scopes[d] for d in v.docs if d in scopes}
        res.normalized.append(dict(period_type=period_type, period_start=start, period_end=end, key=key,
                                   value=v.value, status=v.status, reason=v.reason or None, basis=basis,
                                   adjusted=v.adjusted, documents=list(v.docs),
                                   scope=next(iter(kinds)) if len(kinds) == 1 else ("misto" if kinds else period_scope)))


# ------------------------------------------------------------------ qualidade

def _n(value: Decimal) -> str:
    """Inteiro em R$ mil no formato brasileiro: 1.234.567."""
    return f"{value:,.0f}".replace(",", ".")


def _issue(res: Result, end, rule, severity, message, **details):
    res.issues.append(dict(period_end=end, rule_code=rule, severity=severity, message=message, details=details or None))


def _biological_capex_note(res: Result, docs: Documents, doc: int, fy_start: date, end: date) -> None:
    """Observação: o capex inclui ativo biológico não circulante (proteína animal, florestas, cana)."""
    item = classify_flows(docs.lines.get((doc, "DFC", fy_start, end), [])).get("capex")
    bio = [ln for ln in item.lines if BIOLOGICAL.search(plain(ln.description)) and ln.value is not None] if item else []
    if bio:
        total = sum((ln.value for ln in bio), Decimal(0))
        _issue(res, end, "capex_ativo_biologico", "info",
               f"O capex inclui investimento em ativo biológico (proteína animal, florestas plantadas ou cana): "
               f"{_n(total)} R$ mil no acumulado até {end:%d/%m/%Y}",
               document=doc, contas=[ln.code for ln in bio], valor=str(total))


def _identity_checks(res: Result, docs: Documents, doc: int, fy_start: date) -> None:
    ref = next(r for (k, r), d in docs.doc_by_ref.items() if d == doc)
    lines = docs.lines.get((doc, "DFC", fy_start, ref), [])
    for section, name in (("6.01", "operacionais"), ("6.02", "investimentos"), ("6.03", "financiamentos")):
        residual = material_other_flows(lines, section)
        if residual:
            other, total = residual
            _issue(res, ref, f"outros_{name}", "warning",
                   f"Rubricas 'outros' de {section} somam {_n(other)} em módulo sobre {_n(total)} R$ mil no acumulado",
                   document=doc, outros=str(other), movimentacao=str(total))
    for rule, (total, parts) in IDENTITIES.items():
        vals = [_flow(docs, doc, k, fy_start, ref) for k in (total, *parts)]
        if not all(v.ok for v in vals):
            continue
        diff = vals[0].value - sum(v.value for v in vals[1:])
        if abs(diff) > TOLERANCE:
            _issue(res, ref, rule, "warning", f"{total} reportado difere da soma das partes em {_n(diff)} (R$ mil)",
                   document=doc, diferenca=str(diff))
    at, pt = (docs.fixed(doc, s, c, None, ref) for s, c in (BALANCE_ACCOUNTS["ativo_total"], BALANCE_ACCOUNTS["passivo_total"]))
    if at.ok and pt.ok and abs(at.value - pt.value) > TOLERANCE:
        _issue(res, ref, "bp_fecha", "warning", f"ativo total difere do passivo total em {_n(at.value - pt.value)} (R$ mil)",
               document=doc)
    dva, dfc = _flow(docs, doc, "da_dva", fy_start, ref), _flow(docs, doc, "da_dfc", fy_start, ref)
    if dva.ok and dfc.ok:
        diff = -dva.value - dfc.value
        if abs(diff) > max(TOLERANCE, abs(dva.value) * Decimal("0.05")):
            _issue(res, ref, "da_dva_dfc", "warning",
                   f"D&A da DVA ({_n(-dva.value)}) difere da D&A identificada na DFC ({_n(dfc.value)})", document=doc)


def _quarter_checks(res: Result, docs: Documents, doc: int, fy_start: date, end: date, prev: date | None,
                    q: dict[str, V]) -> None:
    """Controle independente: trimestre isolado publicado no ITR x diferença de acumulados."""
    if prev is None or not q["receita"].ok:
        return
    direct = docs.fixed(doc, "DRE", "3.01", prev + timedelta(days=1), end)
    if direct.ok and abs(direct.value - q["receita"].value) > TOLERANCE:
        _issue(res, end, "trimestre_direto", "warning",
               f"receita do trimestre publicada ({_n(direct.value)}) difere da desacumulada ({_n(q['receita'].value)})",
               document=doc)


def _reclassification(res: Result, q: dict[str, V], disc_prev: V, disc_cur: V, end: date) -> None:
    """Operações passaram a descontinuadas neste documento: o acumulado anterior está em outra base."""
    if not disc_cur.ok or disc_cur.value == 0 or (disc_prev.ok and disc_prev.value != 0):
        return
    reason = ("operações reclassificadas como descontinuadas neste documento; o acumulado anterior está em outra base "
              "e a diferença não é um trimestre real")
    for k in CONTINUING:
        q[k] = V(None, "ambiguous", reason)
    _issue(res, end, "descontinuadas_no_trimestre", "warning",
           f"Resultado de operações descontinuadas aparece só neste documento ({_n(disc_cur.value)} R$ mil): receita, "
           "EBIT e EBITDA do trimestre ficam indisponíveis; o lucro líquido total segue válido")


def _da_alerts(res: Result, end: date, q: dict[str, V]) -> None:
    da = q["da_dva"]
    if da.ok and da.value > 0:  # na DVA a retenção é negativa; positiva no trimestre = D&A negativa
        _issue(res, end, "da_negativa", "warning", f"D&A trimestral negativa ({_n(-da.value)} R$ mil)")
