"""Ajustes manuais do analista: criação, substituição e reversão, sempre como eventos novos.

Regras (`docs/metodologia.md` §1.2): o dado da CVM nunca muda; o ajuste exige motivo e autor; só um ajuste fica
ativo por companhia, período e chave; a reversão é um evento próprio e o histórico inteiro continua consultável.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, InvalidOperation

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from creditradar.catalog import now
from creditradar.db import UserError
from creditradar.finance.accounts import BALANCE_ACCOUNTS
from creditradar.finance.engine import FLOW_KEYS
from creditradar.models import Company, NormalizedFact, Override, OverrideReversal

KEY_LABELS = {
    "receita": "Receita líquida", "custos": "Custos", "lucro_bruto": "Lucro bruto",
    "despesas_operacionais": "Despesas operacionais", "equivalencia": "Equivalência patrimonial", "ebit": "EBIT",
    "resultado_financeiro": "Resultado financeiro", "lair": "Lucro antes dos tributos", "ir_csll": "IR e CSLL",
    "lucro_continuadas": "Lucro das operações continuadas", "resultado_descontinuadas": "Resultado de descontinuadas",
    "lucro_liquido": "Lucro líquido total", "lucro_controladores": "Lucro atribuído aos controladores",
    "fco": "FCO", "fci": "Caixa de investimentos", "ffin": "Caixa de financiamentos",
    "variacao_cambial_caixa": "Variação cambial do caixa", "variacao_caixa": "Variação de caixa",
    "da_dva": "D&A na DVA (negativa)", "juros_dva": "Juros na DVA", "capex": "Capex",
    "juros_pagos_op": "Juros pagos no operacional", "juros_pagos_fin": "Juros pagos no financiamento",
    "arrendamentos_pagos_op": "Arrendamentos pagos no operacional",
    "arrendamentos_pagos_fin": "Arrendamentos pagos no financiamento",
    "juros_arrendamento_op": "Juros de arrendamento no operacional",
    "juros_arrendamento_fin": "Juros de arrendamento no financiamento", "da_dfc": "D&A na DFC",
    "ativo_total": "Ativo total", "ativo_circulante": "Ativo circulante", "caixa": "Caixa e equivalentes",
    "aplicacoes_cp": "Aplicações financeiras de curto prazo", "passivo_total": "Passivo total",
    "passivo_circulante": "Passivo circulante", "emprestimos_cp": "Empréstimos de curto prazo",
    "passivo_nao_circulante": "Passivo não circulante", "emprestimos_lp": "Empréstimos de longo prazo",
    "patrimonio_liquido": "Patrimônio líquido", "arrendamento_em_emprestimos": "Arrendamento dentro de empréstimos",
    "arrendamento_fora_emprestimos": "Arrendamento fora de empréstimos",
}
ADJUSTABLE = {
    "Q": set(FLOW_KEYS),
    "BP": set(BALANCE_ACCOUNTS) | {"arrendamento_em_emprestimos", "arrendamento_fora_emprestimos"},
}
_BR_NUMBER = re.compile(r"^-?(\d{1,3}(\.\d{3})+|\d+)(,\d+)?$")


def parse_br_decimal(text: str) -> Decimal:
    """Número em formato brasileiro, estrito: `1.234,5`, `1234,5`, `-12,3` ou `(12,3)`. Recusa unidades e lixo."""
    raw = (text or "").strip()
    negative = raw.startswith("(") and raw.endswith(")")
    body = raw[1:-1].strip() if negative else raw
    if not _BR_NUMBER.match(body):
        raise UserError(f"Valor inválido: {text!r}. Use o formato 1.234,5 (sem unidades; o valor é em R$ milhões).")
    try:
        value = Decimal(body.replace(".", "").replace(",", "."))
    except InvalidOperation as exc:
        raise UserError(f"Valor inválido: {text!r}.") from exc
    if negative:
        if value < 0:
            raise UserError(f"Valor inválido: {text!r} tem sinal duplo.")
        value = -value
    return value


def _active(session: Session, cvm_code: str) -> list[Override]:
    reverted = select(OverrideReversal.override_id)
    return list(session.scalars(select(Override).where(Override.cvm_code == cvm_code, Override.id.not_in(reverted))
                                .order_by(Override.id)))


def active_overrides(session: Session, cvm_code: str) -> dict:
    """{(tipo, fim, chave): (valor, id, motivo, base)} com o ajuste mais recente de cada chave."""
    out = {}
    for o in _active(session, cvm_code):
        out[(o.period_type, o.period_end, o.key)] = (o.new_value, o.id, o.reason, o.scope)
    return out


def _write_lock(session: Session) -> None:
    """Toma a trava de escrita do SQLite antes de ler os ajustes ativos (#026, P1.1).

    Sem ela, duas sessões leem "nenhum ajuste ativo" ao mesmo tempo e gravam dois ajustes ativos para a mesma chave.
    Um UPDATE sem linhas abre a transação de escrita: a segunda sessão espera a primeira terminar e então enxerga o
    ajuste já gravado.
    """
    session.execute(text("UPDATE overrides SET id = id WHERE 0"))


def _same_key(session: Session, cvm_code: str, period_type: str, period_end: date, key: str) -> list[Override]:
    return [o for o in _active(session, cvm_code) if (o.period_type, o.period_end, o.key) == (period_type, period_end, key)]


def _rebuild(session: Session, company: Company) -> None:
    from creditradar.finance.rebuild import rebuild_company  # evita import circular

    session.flush()
    rebuild_company(session, company)


def create_override(session: Session, *, cvm_code: str, period_type: str, period_end: date, key: str,
                    new_value: Decimal, reason: str, author: str, source_reference: str | None = None) -> Override:
    _write_lock(session)
    company = session.get(Company, (cvm_code or "").lstrip("0") or "0")
    if company is None:
        raise UserError(f"Código CVM {cvm_code} não encontrado no catálogo.")
    if period_type not in ADJUSTABLE or key not in ADJUSTABLE[period_type]:
        raise UserError(f"A chave {key!r} não pode ser ajustada em {period_type!r}. Use um fluxo do trimestre (Q) ou "
                        "um saldo de balanço (BP).")
    reason, author = (reason or "").strip(), (author or "").strip()
    if len(reason) < 10:
        raise UserError("O motivo é obrigatório: descreva a fonte e a razão do ajuste (ao menos 10 caracteres).")
    if not author:
        raise UserError("Informe o autor do ajuste.")
    fact = session.scalars(select(NormalizedFact).where(
        NormalizedFact.cvm_code == company.cvm_code, NormalizedFact.period_type == period_type,
        NormalizedFact.period_end == period_end, NormalizedFact.key == key)).first()
    if fact is None:
        raise UserError(f"Não há {period_type} de {period_end:%d/%m/%Y} calculado para CVM {company.cvm_code}. "
                        "Rode creditradar sync ou rebuild antes de ajustar.")
    # Todos os ativos da chave, não só o último: bases antigas podem ter duplicados (#028, P1.1).
    previous = _same_key(session, company.cvm_code, period_type, period_end, key)
    if previous and fact.status == "override":
        original_value, original_status = previous[-1].original_value, previous[-1].original_status
    else:
        original_value, original_status = fact.value, fact.status
    if fact.scope not in ("con", "ind"):
        raise UserError("A base desta conta está indefinida. Confira a demonstração e recalcule o período antes de ajustar.")
    override = Override(cvm_code=company.cvm_code, period_type=period_type, period_end=period_end, key=key,
                        original_value=original_value, original_status=original_status, new_value=new_value,
                        reason=reason, source_reference=(source_reference or "").strip() or None, author=author,
                        created_at=now(), scope=fact.scope)
    session.add(override)
    session.flush()
    for old in previous:
        session.add(OverrideReversal(override_id=old.id, reason=f"Substituído pelo ajuste #{override.id}",
                                     author=author, created_at=now()))
    _rebuild(session, company)
    return override


def revert_override(session: Session, override_id: int, *, reason: str, author: str) -> Override:
    _write_lock(session)
    override = session.get(Override, override_id)
    if override is None:
        raise UserError(f"Ajuste #{override_id} não encontrado.")
    if session.scalar(select(OverrideReversal.id).where(OverrideReversal.override_id == override_id)):
        raise UserError(f"O ajuste #{override_id} já foi revertido.")
    reason, author = (reason or "").strip(), (author or "").strip()
    if len(reason) < 10 or not author:
        raise UserError("A reversão exige motivo (ao menos 10 caracteres) e autor.")
    session.add(OverrideReversal(override_id=override_id, reason=reason, author=author, created_at=now()))
    # Um duplicado antigo da mesma chave não pode voltar a valer: a reversão restitui o valor da CVM (#028, P1.1).
    for old in _same_key(session, override.cvm_code, override.period_type, override.period_end, override.key):
        if old.id != override_id:
            session.add(OverrideReversal(override_id=old.id, reason=f"Revertido junto com o ajuste #{override_id} "
                                         "(duplicidade da mesma conta)", author=author, created_at=now()))
    _rebuild(session, session.get(Company, override.cvm_code))
    return override


def history(session: Session, cvm_code: str | None = None) -> list[dict]:
    q = select(Override, OverrideReversal).join(OverrideReversal, OverrideReversal.override_id == Override.id,
                                                isouter=True).order_by(Override.id.desc())
    if cvm_code:
        q = q.where(Override.cvm_code == (cvm_code.lstrip("0") or "0"))
    out = []
    for o, r in session.execute(q):
        out.append(dict(
            id=o.id, cvm_code=o.cvm_code, period_type=o.period_type, period_end=str(o.period_end), key=o.key,
            label=KEY_LABELS.get(o.key, o.key), original_value=None if o.original_value is None else str(o.original_value),
            original_status=o.original_status, scope=o.scope, new_value=str(o.new_value), reason=o.reason,
            source_reference=o.source_reference, author=o.author, created_at=o.created_at.isoformat(timespec="seconds"),
            active=r is None, reverted_at=r.created_at.isoformat(timespec="seconds") if r else None,
            reverted_by=r.author if r else None, revert_reason=r.reason if r else None))
    return out
