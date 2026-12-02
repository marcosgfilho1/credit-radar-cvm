"""Conferência independente: lê os CSV da CVM direto dos ZIPs, sem o pacote creditradar, e compara com o banco.

Uso: python -I scripts/conferir_cvm.py .cache/cvm data/creditradar.db 4170 9512 ...
O cache precisa ter dfp_cia_aberta_2025.zip e itr_cia_aberta_2025.zip (baixados pelo creditradar sync).
"""
import csv
import io
import sqlite3
import sys
import zipfile
from collections import defaultdict
from decimal import Decimal

sys.stdout.reconfigure(encoding="utf-8")
cache, dbpath, codes = sys.argv[1], sys.argv[2], sys.argv[3:]
codes_set = set(codes)
STMTS = ("DRE", "BPA", "BPP", "DFC_MI", "DFC_MD", "DVA")


def load(zip_name):
    """{code: {ref: {(stmt, conta): (valor R$ mil, descrição, início, fim)}}} só ÚLTIMO, consolidado, maior versão."""
    z = zipfile.ZipFile(f"{cache}/{zip_name}")
    rows = defaultdict(lambda: defaultdict(dict))
    best = {}
    for n in z.namelist():
        stmt = next((s for s in STMTS if f"_{s}_con_" in n), None)
        if stmt is None:
            continue
        for r in csv.DictReader(io.TextIOWrapper(z.open(n), encoding="latin-1"), delimiter=";"):
            code = r["CD_CVM"].lstrip("0")
            if code not in codes_set or r["ORDEM_EXERC"] != "ÚLTIMO":
                continue
            ref, v = r["DT_REFER"], int(r["VERSAO"])
            key = (code, ref)
            if best.get(key, -1) < v:
                best[key] = v
                rows[code][ref] = {}
            if v < best[key]:
                continue
            val = Decimal(r["VL_CONTA"])
            if r["ESCALA_MOEDA"].upper().startswith("UNID"):
                val = val / 1000
            rows[code][ref][(stmt, r["CD_CONTA"], r.get("DT_INI_EXERC", ""))] = (val, r["DS_CONTA"], r.get("DT_INI_EXERC", ""),
                                                                              r["DT_FIM_EXERC"])
    return rows


def get(d, stmt, conta, start=None):
    for (s, c, ini), (v, *_rest) in d.items():
        if s == stmt and c == conta and (start is None or ini == start or not ini):
            return v
    return None


def ytd_start(d):
    starts = sorted({ini for (s, c, ini) in d if s == "DRE" and ini})
    return starts[0] if starts else None


def leaves(d, prefix):
    items = sorted((c, v, desc) for (s, c, _ini), (v, desc, *_r) in d.items()
                   if s.startswith("DFC") and c.startswith(prefix + "."))
    codes_ = [c for c, *_ in items]
    return [(c, v, desc) for c, v, desc in items if not any(o.startswith(c + ".") for o in codes_) and v != 0]


dfp = load("dfp_cia_aberta_2025.zip")
itr = load("itr_cia_aberta_2025.zip")
db = sqlite3.connect(dbpath)


def eng(code, pt, end, key):
    r = db.execute("select value, status, reason from metrics where cvm_code=? and period_type=? and period_end=? "
                   "and metric_key=?", (code, pt, end, key)).fetchone()
    return r


def nf(code, pt, end, key):
    r = db.execute("select value, status from normalized_facts where cvm_code=? and period_type=? and period_end=? and key=?",
                   (code, pt, end, key)).fetchone()
    return r


def fmt(v):
    return "—" if v is None else f"{Decimal(v):,.0f}".replace(",", ".")


def cmp(label, mine, theirs, tol=Decimal(1)):
    tv = None if theirs is None or theirs[0] is None else Decimal(theirs[0])
    st = theirs[1] if theirs else "ausente"
    ok = (mine is None and tv is None) or (mine is not None and tv is not None and abs(mine - tv) <= tol)
    flag = "ok " if ok else "DIF"
    print(f"   {flag} {label:28} fonte={fmt(mine):>16}  motor={fmt(tv):>16} [{st}]")
    return ok


for code in codes:
    name = db.execute("select corporate_name from companies where cvm_code=?", (code,)).fetchone()[0]
    refs = sorted(dfp.get(code, {}))
    if not refs:
        print(f"\n## {code} {name}: sem DFP 2025")
        continue
    ref = refs[-1]
    d = dfp[code][ref]
    start = ytd_start(d)
    print(f"\n## {code} {name} — DFP {ref} (exercício desde {start})")
    receita, ebit = get(d, "DRE", "3.01", start), get(d, "DRE", "3.05", start)
    da = get(d, "DVA", "7.04.01", start)
    ebitda = ebit - da if ebit is not None and da is not None else None
    debt = sum(x for x in (get(d, "BPP", "2.01.04"), get(d, "BPP", "2.02.01")) if x is not None)
    cash = sum(x for x in (get(d, "BPA", "1.01.01"), get(d, "BPA", "1.01.02")) if x is not None)
    fco = get(d, "DFC_MI", "6.01", start) or get(d, "DFC_MD", "6.01", start)
    ac, pc = get(d, "BPA", "1.01"), get(d, "BPP", "2.01")
    y = ref
    res = [cmp("receita", receita, eng(code, "Y", y, "receita")),
           cmp("EBITDA (EBIT + D&A DVA)", ebitda, eng(code, "Y", y, "ebitda")),
           cmp("FCO", fco, eng(code, "Y", y, "fco"))]
    inside = nf(code, "BP", y, "arrendamento_em_emprestimos")
    inside_v = Decimal(inside[0]) if inside and inside[0] is not None else Decimal(0)
    res.append(cmp("dívida bruta s/ arrend.", debt - inside_v, eng(code, "Y", y, "divida_bruta")))
    res.append(cmp("dívida líquida s/ arrend.", debt - inside_v - cash, eng(code, "Y", y, "divida_liquida")))
    print(f"       (empréstimos 2.01.04+2.02.01 = {fmt(debt)}; arrendamento dentro = {fmt(inside_v)}; caixa+aplic = {fmt(cash)})")
    if ac and pc:
        lc = eng(code, "Y", y, "liquidez_corrente")
        res.append(cmp("liquidez corrente ×1000", ac / pc * 1000,
                       (Decimal(lc[0]) * 1000, "derived") if lc and lc[0] else None, tol=Decimal("0.5")))
    # trimestre independente: 3T25 = 9M − 6M do ITR
    irefs = sorted(itr.get(code, {}))
    if len(irefs) >= 3:
        d9, d6 = itr[code][irefs[2]], itr[code][irefs[1]]
        r9, r6 = get(d9, "DRE", "3.01", ytd_start(d9)), get(d6, "DRE", "3.01", ytd_start(d6))
        if r9 is not None and r6 is not None:
            res.append(cmp(f"receita trimestre {irefs[2]}", r9 - r6, eng(code, "Q", irefs[2], "receita")))
    lev = eng(code, "Y", y, "divida_liquida_ebitda")
    print(f"       DL/EBITDA motor = {lev[0] and round(Decimal(lev[0]), 2)} [{lev[1]}]")
    print("   capex no motor:", fmt(eng(code, "Y", y, "capex")[0]), f"[{eng(code, 'Y', y, 'capex')[1]}]",
          (eng(code, "Y", y, "capex")[2] or "")[:80])
    print("   linhas-folha de 6.02 (investimentos):")
    for c, v, desc in leaves(d, "6.02"):
        print(f"      {c:12} {fmt(v):>14}  {desc[:80]}")
    jp = eng(code, "Y", y, "juros_pagos")
    print("   juros pagos no motor:", fmt(jp[0]), f"[{jp[1]}]", (jp[2] or "")[:80])
    for (s, c, _ini), (v, desc, *_r) in sorted(d.items()):
        dl = desc.lower()
        if s.startswith("DFC") and (c.startswith("6.01") or c.startswith("6.03")) and v != 0 and (
                "juro" in dl or "arrend" in dl or "lease" in dl):
            print(f"      {c:12} {fmt(v):>14}  {desc[:80]}")
    fa = eng(code, "Y", y, "fcl_ajustado")
    print("   FCL reportado:", fmt(eng(code, "Y", y, "fcl_reportado")[0]), "| FCL ajustado:", fmt(fa[0]), f"[{fa[1]}]",
          (fa[2] or "")[:90])
    print(f"   => conferência numérica: {sum(res)}/{len(res)} ok")
