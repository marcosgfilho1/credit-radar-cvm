from decimal import Decimal

import pytest

from creditradar.sources.cvm import (
    FinancialArchive,
    SourceFormatError,
    is_financial_sector,
    normalize_cnpj,
    normalize_cvm_code,
    normalize_status,
    parse_decimal,
    read_cadastro,
    to_brl_thousand,
)
from tests.conftest import ALFA, cadastro_bytes, financial_zip


def test_codigos_e_cnpj_preservam_identidade():
    assert normalize_cvm_code("018821") == normalize_cvm_code("18821") == "18821"
    assert normalize_cnpj("00.123.456/0001-91") == "00123456000191"  # zeros à esquerda preservados
    with pytest.raises(SourceFormatError):
        normalize_cnpj("123")
    with pytest.raises(SourceFormatError):
        normalize_cvm_code("18A21")


def test_valor_decimal_exato_e_escala():
    value = parse_decimal("5589809.0000000000")
    assert value == Decimal("5589809") and isinstance(value, Decimal)
    assert to_brl_thousand(Decimal("2500"), "REAL", "UNIDADE") == Decimal("2.5")
    assert to_brl_thousand(Decimal("7"), "REAL", "MIL") == Decimal("7")
    assert to_brl_thousand(Decimal("7"), "DOLAR", "MIL") is None  # moeda estrangeira não vira número em reais
    assert to_brl_thousand(Decimal("7"), "REAL", "MILHAO") is None
    with pytest.raises(SourceFormatError):
        parse_decimal("1.234,5")


def test_situacao_cadastral_por_correspondencia_exata():
    assert normalize_status("ATIVO") == "active"
    assert normalize_status("CANCELADA") == "cancelled"
    assert normalize_status("SUSPENSO(A) - DECISÃO ADM") == "suspended"
    assert normalize_status("ATIVO PARCIAL") == "unknown"  # prefixo não basta (D6)
    assert normalize_status("") == normalize_status(None) == "unknown"


def test_setor_financeiro():
    assert is_financial_sector("Bancos") and is_financial_sector("Emp. Adm. Part. - Seguradoras e Corretoras")
    assert is_financial_sector("Securitização de Recebíveis")
    assert not is_financial_sector("Energia Elétrica") and not is_financial_sector(None)


def test_cadastro_consolida_mercados_e_le_latin1(tmp_path):
    path = tmp_path / "cad_cia_aberta.csv"
    path.write_bytes(cadastro_bytes())
    result = read_cadastro(path)
    alfa = next(c for c in result.companies if c.cvm_code == ALFA["code"])
    assert result.rows == 6 and len(result.companies) == 5 and result.duplicate_codes == 1
    assert alfa.markets == "BALCÃO ORGANIZADO, BOLSA"
    assert alfa.sector == "Energia Elétrica" and alfa.cnpj == "00123456000191"
    delta = next(c for c in result.companies if c.cvm_code == "99004")
    assert delta.registration_status == "unknown" and delta.registration_status_raw is None


def test_cabecalho_incompleto_e_rejeitado(tmp_path):
    path = tmp_path / "cad_cia_aberta.csv"
    path.write_bytes(b"CNPJ_CIA;DENOM_SOCIAL\n00.123.456/0001-91;X\n")
    with pytest.raises(SourceFormatError, match="colunas ausentes"):
        read_cadastro(path)


def test_arquivo_financeiro_filtra_watchlist(tmp_path):
    path = tmp_path / "dfp_cia_aberta_2024.zip"
    path.write_bytes(financial_zip("DFP", 2024))
    archive = FinancialArchive(path, "DFP", 2024)
    docs = list(archive.documents({ALFA["code"]}))
    facts = list(archive.facts({ALFA["code"]}))
    assert [d.cvm_code for d in docs] == [ALFA["code"]] and docs[0].version == 1
    assert {f.cvm_code for f in facts} == {ALFA["code"]}
    orders = {f.exercise_order for f in facts}
    assert orders == {"ÚLTIMO", "PENÚLTIMO"}  # acento lido corretamente em Latin-1
    unidade = next(f for f in facts if f.account_code == "3.99")
    assert unidade.raw_value == Decimal("2500") and unidade.value_brl_thousand == Decimal("2.5")
    bpa = next(f for f in facts if f.statement == "BPA")
    assert bpa.period_start is None and bpa.scope == "con"
