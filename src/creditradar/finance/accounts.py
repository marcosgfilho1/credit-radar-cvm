"""Mapeamento de contas da CVM para chaves normalizadas.

Contas fixas (`ST_CONTA_FIXA = S`) têm o mesmo código e significado em todos os documentos e podem ser desacumuladas
conta a conta. Linhas analíticas mudam de código e de conteúdo entre ITR e DFP (ex.: na Motiva, `6.03.05` é só
principal no ITR e principal + juros na DFP); por isso capex, juros pagos e arrendamentos são classificados pela
descrição em cada documento antes de desacumular. Ver `docs/metodologia.md`.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal

# chave -> (demonstração, conta). "DFC" aceita o método indireto ou o direto.
FLOW_ACCOUNTS: dict[str, tuple[str, str]] = {
    "receita": ("DRE", "3.01"),
    "custos": ("DRE", "3.02"),
    "lucro_bruto": ("DRE", "3.03"),
    "despesas_operacionais": ("DRE", "3.04"),
    "equivalencia": ("DRE", "3.04.06"),
    "ebit": ("DRE", "3.05"),
    "resultado_financeiro": ("DRE", "3.06"),
    "lair": ("DRE", "3.07"),
    "ir_csll": ("DRE", "3.08"),
    "lucro_continuadas": ("DRE", "3.09"),
    "resultado_descontinuadas": ("DRE", "3.10"),
    "lucro_liquido": ("DRE", "3.11"),  # consolidado: inclui os minoritários
    "lucro_controladores": ("DRE", "3.11.01"),  # atribuído aos sócios da controladora (só no consolidado)
    "fco": ("DFC", "6.01"),
    "fci": ("DFC", "6.02"),
    "ffin": ("DFC", "6.03"),
    "variacao_cambial_caixa": ("DFC", "6.04"),
    "variacao_caixa": ("DFC", "6.05"),
    "da_dva": ("DVA", "7.04.01"),
    "juros_dva": ("DVA", "7.08.03.01"),
}

BALANCE_ACCOUNTS: dict[str, tuple[str, str]] = {
    "ativo_total": ("BPA", "1"),
    "ativo_circulante": ("BPA", "1.01"),
    "caixa": ("BPA", "1.01.01"),
    "aplicacoes_cp": ("BPA", "1.01.02"),
    "passivo_total": ("BPP", "2"),
    "passivo_circulante": ("BPP", "2.01"),
    "emprestimos_cp": ("BPP", "2.01.04"),
    "passivo_nao_circulante": ("BPP", "2.02"),
    "emprestimos_lp": ("BPP", "2.02.01"),
    "patrimonio_liquido": ("BPP", "2.03"),
}

# Identidades contábeis conferidas em cada documento (valor reportado x soma das partes reportadas).
IDENTITIES: dict[str, tuple[str, tuple[str, ...]]] = {
    "dre_lucro_bruto": ("lucro_bruto", ("receita", "custos")),
    "dre_ebit": ("ebit", ("lucro_bruto", "despesas_operacionais")),
    "dre_lair": ("lair", ("ebit", "resultado_financeiro")),
    "dre_continuadas": ("lucro_continuadas", ("lair", "ir_csll")),
    "dre_lucro": ("lucro_liquido", ("lucro_continuadas", "resultado_descontinuadas")),
    "dfc_variacao_caixa": ("variacao_caixa", ("fco", "fci", "ffin", "variacao_cambial_caixa")),
}


def plain(text: str | None) -> str:
    """Minúsculas sem acento, para casar descrições da CVM."""
    text = unicodedata.normalize("NFD", text or "")
    return "".join(c for c in text if unicodedata.category(c) != "Mn").lower()


@dataclass(frozen=True)
class Line:
    code: str
    description: str
    value: Decimal | None


_CAPEX_ACTION = re.compile(r"aquisic|adic(ao|oes)|compra|investimento|construc|aumento|acrescimo|formac"
                           r"|aplicac(?:ao|oes) (?:em|no|na)")
# Ativo biológico não circulante entra no capex (metodologia §5.10): matrizes e rebanho (proteína animal),
# florestas plantadas e cana. O biológico circulante (animais para abate, cana em pé) é estoque e fica fora.
BIOLOGICAL = re.compile(r"biologic")
_CAPEX_ASSET = re.compile(r"imobiliz|intangive|ativos? de contrato|biologic")
_CAPEX_EXCLUDE = re.compile(r"venda|alienac|receb|baixa|resgate|dividend|arrendamento|direito de uso|adiantament"
                            r"|outras variac")
# singular, plural e hífen: "circulantes" é estoque; "não-circulante" e "não circulantes" são capex (#026, P1.3)
_CURRENT = re.compile(r"\b(?:circulantes?|correntes?)\b")
_NONCURRENT = re.compile(r"\bnao[\s-]*(?:circulantes?|correntes?)\b")
_BARE_ASSET = re.compile(r"(?:ativo )?(?:imobilizado|intangivel)")
_INTEREST_AMORT = re.compile(r"^amortizac(?:ao|oes) (?:de|dos) juros\b")
_LEASE_AMORT = re.compile(r"^(?:amortizac(?:ao|oes) (?:de |do |dos )?(?:principal de |passivos? de )?"
                         r"arrendamentos?(?: mercantil| mercantis)?"
                         r"|passivos? de arrendamentos?\s*[-–:]\s*amortizac(?:ao|oes))$")
_INTEREST = re.compile(r"juros")
_PAID = re.compile(r"\b(?:pagamentos?|pag[oa]s?)\b")
# Dentro da reconciliação do lucro, a descrição precisa identificar o próprio desembolso.
_CASH_PAYMENT = re.compile(r"^\W*(?:pagamentos?\s+(?:de|d[oa]s?)\s+"
                           r"|(?:juros|arrendamentos?|prestacoes?)\s+(?:efetivamente\s+)?pag[oa]s?\b)")
_UNPAID = re.compile(r"\bnao\s+pag")
_INTEREST_EXCLUDE = re.compile(r"receb|capital proprio|jcp|dividend")
_PRINCIPAL = re.compile(r"principal|amortizac")
_LEASE = re.compile(r"arrendamento|direito de uso|ifrs ?16|cpc ?06")
_DA = re.compile(r"deprecia|amortiza|exaust")
_DA_EXCLUDE = re.compile(r"juros|custos? de capta|agio|debentur|emprestimo|arrendamento|variacao monet")


def _leaves(lines: list[Line]) -> list[Line]:
    """Remove a conta-pai quando uma subconta também foi selecionada: cada desembolso conta uma vez."""
    codes = {ln.code for ln in lines}
    return [ln for ln in lines if not any(c != ln.code and c.startswith(ln.code + ".") for c in codes)]


@dataclass
class Classified:
    lines: list[Line]
    mixed: bool = False  # principal e juros na mesma linha
    note: str = ""


def classify_flows(lines: list[Line]) -> dict[str, Classified]:
    """Classifica as linhas de uma DFC (um documento, um período). Chaves ausentes = não identificadas."""
    out: dict[str, Classified] = {}

    def put(key: str, line: Line, mixed: bool = False):
        item = out.setdefault(key, Classified([]))
        item.lines.append(line)
        item.mixed = item.mixed or mixed

    for ln in lines:
        d, code = plain(ln.description), ln.code
        section = "op" if code.startswith("6.01.") else "fin" if code.startswith("6.03.") else "inv" if code.startswith(
            "6.02.") else None
        if section is None:
            continue
        if (section == "inv" and _BARE_ASSET.fullmatch(d.strip()) and (ln.value is None or ln.value < 0)
                and not any(child.code.startswith(code + ".") for child in lines)):
            put("capex", ln)
            continue
        if (section == "inv" and _CAPEX_ACTION.search(d) and _CAPEX_ASSET.search(d) and not _CAPEX_EXCLUDE.search(d)
                and not (BIOLOGICAL.search(d) and _CURRENT.search(_NONCURRENT.sub(" ", d)))):
            put("capex", ln)
            continue
        if section == "fin" and (amort := _INTEREST_AMORT.match(d)):
            if not _INTEREST_EXCLUDE.search(d) and not _UNPAID.search(d):
                category = "juros_arrendamento_fin" if _LEASE.search(d) else "juros_pagos_fin"
                put(category, ln, mixed=bool(_PRINCIPAL.search(d[amort.end():])))
            continue
        if section == "fin" and _LEASE_AMORT.match(d) and not _UNPAID.search(d):
            put("arrendamentos_pagos_fin", ln, mixed=bool(_INTEREST.search(d)))
            continue
        payment = (section in ("op", "fin") and _PAID.search(d) and not _UNPAID.search(d)
                   and (not code.startswith("6.01.01.") or _CASH_PAYMENT.search(d)))
        if payment and _LEASE.search(d):
            if _INTEREST.search(d) and not _PRINCIPAL.search(d):
                put(f"juros_arrendamento_{section}", ln)  # juros de arrendamento em linha própria
            else:
                put(f"arrendamentos_pagos_{section}", ln, mixed=bool(_INTEREST.search(d) and _PRINCIPAL.search(d)))
            continue
        if payment and _INTEREST.search(d) and not _INTEREST_EXCLUDE.search(d):
            put(f"juros_pagos_{section}", ln, mixed=bool(_PRINCIPAL.search(d)))
            continue
        if code.startswith("6.01.01.") and _DA.search(d) and not _DA_EXCLUDE.search(d):
            put("da_dfc", ln)
    for item in out.values():
        item.lines = _leaves(item.lines)
    return out


def principal_only(line: Line) -> bool:
    description = plain(line.description)
    liability_amort = description.startswith("passivo de arrendamento") and _LEASE_AMORT.fullmatch(description)
    return not _INTEREST.search(description) and ("principal" in description or bool(liability_amort))


def material_other_flows(lines: list[Line], section: str) -> tuple[Decimal, Decimal] | None:
    """Soma em módulo as folhas de rubricas 'outros', inclusive o detalhe publicado sob um subtotal."""
    children = [line for line in lines if line.code.startswith(section + ".")]
    other_codes = {line.code for line in children if re.search(r"\boutr[oa]s?\b", plain(line.description))}
    if not other_codes:
        return None
    leaves = _leaves(children)
    if not leaves or any(line.value is None for line in leaves):
        return None
    total = sum(abs(line.value) for line in leaves)
    other = sum(abs(line.value) for line in leaves
                if any(line.code == code or line.code.startswith(code + ".") for code in other_codes))
    if other > 1 and other > total * Decimal("0.10"):
        return other, total
    return None


def lease_liabilities(lines: list[Line]) -> tuple[list[Line], list[Line]]:
    """Passivos de arrendamento no BPP: (dentro de empréstimos 2.01.04/2.02.01, fora deles). D2."""
    matched = _leaves([ln for ln in lines if (ln.code.startswith("2.01.") or ln.code.startswith("2.02."))
                       and _LEASE.search(plain(ln.description))])
    inside = [ln for ln in matched if ln.code.startswith(("2.01.04", "2.02.01"))]
    outside = [ln for ln in matched if not ln.code.startswith(("2.01.04", "2.02.01"))]
    return inside, outside
