from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from creditradar import catalog
from creditradar.db import UserError, make_engine
from creditradar.models import Company, Document, IngestionRun, RawFact, SourceFile
from creditradar.pipeline.ingest import ensure_catalog, parse_years, sync, sync_lock
from tests.conftest import ALFA, OUTRA, financial_zip


def count(settings, model):
    with Session(make_engine(settings.db_path)) as s:
        return s.scalar(select(func.count()).select_from(model))


def watch(settings, fake, *codes):
    ensure_catalog(settings, client=fake.client(settings))
    with Session(make_engine(settings.db_path)) as s, s.begin():
        for code in codes:
            catalog.add_to_watchlist(s, code)


def test_primeira_sincronizacao_grava_so_a_watchlist(db, fake_cvm):
    watch(db, fake_cvm, ALFA["code"])
    report = sync(db, [2024], client=fake_cvm.client(db))
    assert report.status == "succeeded"
    assert {f.resource: f.outcome for f in report.files} == {
        "CAD": "sem mudanças", "ITR 2024": "processado", "DFP 2024": "processado"}
    with Session(make_engine(db.db_path)) as s:
        docs = s.scalars(select(Document)).all()
        assert {d.cvm_code for d in docs} == {ALFA["code"]}
        assert sorted((d.kind, str(d.reference_date)) for d in docs) == [
            ("DFP", "2024-12-31"), ("ITR", "2024-03-31"), ("ITR", "2024-06-30")]
        revenue = s.scalars(select(RawFact).join(Document).where(
            Document.kind == "DFP", RawFact.account_code == "3.01", RawFact.exercise_order == "ÚLTIMO")).one()
        assert revenue.raw_value == Decimal("1000.0000000000") and revenue.value_brl_thousand == Decimal("1000")
        assert s.get(Company, ALFA["code"]).cnpj == "00123456000191"
        assert s.scalars(select(IngestionRun)).one().status == "succeeded"


def test_segunda_sincronizacao_nao_duplica(db, fake_cvm):
    watch(db, fake_cvm, ALFA["code"])
    sync(db, [2024], client=fake_cvm.client(db))
    docs, facts = count(db, Document), count(db, RawFact)
    second = sync(db, [2024], client=fake_cvm.client(db))
    assert second.status == "succeeded" and second.documents == 0 and second.raw_rows == 0
    assert all(f.outcome == "sem mudanças" for f in second.files)
    assert (count(db, Document), count(db, RawFact)) == (docs, facts)
    # a segunda execução usou requisição condicional e recebeu 304
    conditional = [h for name, h in fake_cvm.requests if name == "itr_cia_aberta_2024.zip"]
    assert "if-none-match" in conditional[-1]
    forced = sync(db, [2024], client=fake_cvm.client(db), full_refresh=True)
    assert forced.raw_rows == 0 and (count(db, Document), count(db, RawFact)) == (docs, facts)


def test_watchlist_ampliada_reprocessa_arquivo_igual(db, fake_cvm):
    watch(db, fake_cvm, ALFA["code"])
    sync(db, [2024], client=fake_cvm.client(db))
    with Session(make_engine(db.db_path)) as s, s.begin():
        catalog.add_to_watchlist(s, OUTRA["code"])
    report = sync(db, [2024], client=fake_cvm.client(db))
    assert {f.resource: f.outcome for f in report.files}["ITR 2024"] == "processado"
    with Session(make_engine(db.db_path)) as s:
        assert set(s.scalars(select(Document.cvm_code).distinct())) == {ALFA["code"], OUTRA["code"]}


def test_nova_versao_preserva_a_anterior(db, fake_cvm, files):
    watch(db, fake_cvm, ALFA["code"])
    sync(db, [2024], client=fake_cvm.client(db))
    files["dfp_cia_aberta_2024.zip"] = financial_zip("DFP", 2024, version=2, revenue=1100)
    report = sync(db, [2024], client=fake_cvm.client(db))
    assert {f.resource: f.outcome for f in report.files}["DFP 2024"] == "processado"
    with Session(make_engine(db.db_path)) as s:
        versions = s.execute(select(Document.version).where(Document.kind == "DFP").order_by(Document.version)).all()
        assert [v for (v,) in versions] == [1, 2]
        values = sorted(s.scalars(select(RawFact.value_brl_thousand).join(Document).where(
            Document.kind == "DFP", RawFact.account_code == "3.01", RawFact.exercise_order == "ÚLTIMO")))
        assert values == [Decimal("1000"), Decimal("1100")]
        assert s.scalar(select(func.count()).select_from(SourceFile).where(SourceFile.dataset == "DFP")) == 2


def test_falha_http_nao_corrompe_o_banco(db, fake_cvm):
    watch(db, fake_cvm, ALFA["code"])
    sync(db, [2024], client=fake_cvm.client(db))
    before = (count(db, Document), count(db, RawFact))
    fake_cvm.fail["dfp_cia_aberta_2024.zip"] = 503
    report = sync(db, [2024], client=fake_cvm.client(db))
    assert report.status == "partial"
    assert {f.resource: f.outcome for f in report.files}["DFP 2024"] == "erro"
    assert (count(db, Document), count(db, RawFact)) == before
    with Session(make_engine(db.db_path)) as s:
        last = s.scalars(select(IngestionRun).order_by(IngestionRun.id.desc())).first()
        assert last.status == "partial" and "503" in last.error_summary


def test_conteudo_invalido_nao_substitui_o_cache(db, fake_cvm, files):
    watch(db, fake_cvm, ALFA["code"])
    sync(db, [2024], client=fake_cvm.client(db))
    good = (db.cache_dir / "itr_cia_aberta_2024.zip").read_bytes()
    files["itr_cia_aberta_2024.zip"] = b"<html>manutencao</html>"
    report = sync(db, [2024], client=fake_cvm.client(db))
    assert {f.resource: f.outcome for f in report.files}["ITR 2024"] == "erro"
    assert (db.cache_dir / "itr_cia_aberta_2024.zip").read_bytes() == good


def test_arquivo_ainda_nao_publicado_e_aviso(db, fake_cvm):
    # Em janeiro de 2025, nem o ITR nem a DFP de 2025 existem: aviso, não erro.
    watch(db, fake_cvm, ALFA["code"])
    report = sync(db, [2024, 2025], client=fake_cvm.client(db), today=date(2025, 1, 15))
    assert report.status == "succeeded"
    outcomes = {f.resource: f.outcome for f in report.files}
    assert outcomes["DFP 2025"] == outcomes["ITR 2025"] == "não publicado"
    assert any("DFP 2025" in w for w in report.warnings)


def test_dry_run_nao_altera_nada(db, fake_cvm):
    watch(db, fake_cvm, ALFA["code"])
    runs = count(db, IngestionRun)
    report = sync(db, [2024], client=fake_cvm.client(db), dry_run=True)
    assert report.status == "dry-run" and all(f.outcome == "planejado" for f in report.files)
    assert count(db, IngestionRun) == runs and count(db, Document) == 0
    assert not any(name.endswith(".zip") for name, _ in fake_cvm.requests)


def test_offline_usa_cache_e_falha_sem_ele(db, cached, fake_cvm):
    watch(db, fake_cvm, ALFA["code"])
    requests = len(fake_cvm.requests)
    report = sync(cached, [2024], offline=True, client=fake_cvm.client(cached))
    assert report.status == "succeeded" and len(fake_cvm.requests) == requests
    report = sync(cached, [2024, 2025], offline=True, client=fake_cvm.client(cached))
    assert report.status == "partial"
    assert "não está em" in {f.resource: f.detail for f in report.files}["ITR 2025"]


def test_trava_impede_sincronizacoes_simultaneas(db, fake_cvm):
    watch(db, fake_cvm, ALFA["code"])
    with sync_lock(db.db_path):
        with pytest.raises(UserError, match="Outra sincronização"):
            sync(db, [2024], client=fake_cvm.client(db))
    assert not Path(str(db.db_path) + ".lock").exists()


def test_watchlist_vazia_e_banco_ausente(settings, db):
    with pytest.raises(UserError, match="watchlist está vazia"):
        sync(db, [2024])
    other = settings.with_overrides(db_path=settings.db_path.with_name("nao_existe.db"))
    with pytest.raises(UserError, match="init-db"):
        sync(other, [2024])


def test_watchlist_respeita_situacao_cadastral(db, fake_cvm):
    ensure_catalog(db, client=fake_cvm.client(db))
    with Session(make_engine(db.db_path)) as s, s.begin():
        with pytest.raises(UserError, match="cancelada"):
            catalog.add_to_watchlist(s, "99002")
        with pytest.raises(UserError, match="situação não informada"):
            catalog.add_to_watchlist(s, "99004")
        _, created, warnings = catalog.add_to_watchlist(s, "99002", allow_inactive=True)
        assert created and "CANCELADA" in warnings[0]
        _, _, warnings = catalog.add_to_watchlist(s, "99003")
        assert "não se aplicam" in warnings[0]  # instituição financeira


def test_busca_poe_codigo_exato_em_primeiro(db, fake_cvm, files):
    # Uma empresa cujo CNPJ contém "99001" e cujo nome é mais curto não pode passar à frente.
    from tests.conftest import cadastro_bytes
    files["cad_cia_aberta.csv"] = cadastro_bytes([dict(
        CNPJ_CIA="99.001.000/0001-00", DENOM_SOCIAL="CURTA S.A.", SIT="ATIVO", DT_INI_SIT="2010-01-01",
        CD_CVM="12345", DT_REG="2010-01-01")])
    ensure_catalog(db, client=fake_cvm.client(db))
    with Session(make_engine(db.db_path)) as s:
        assert [c.cvm_code for c in catalog.search(s, "99001")][0] == ALFA["code"]
        assert [c.cvm_code for c in catalog.search(s, "alfa")] == [ALFA["code"]]


def test_anos():
    assert parse_years("2024:2025") == [2024, 2025] and parse_years("2024") == [2024]
    for bad in ("2025:2024", "abc", "2009", "2999"):
        with pytest.raises(UserError):
            parse_years(bad)
