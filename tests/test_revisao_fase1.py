"""Casos de borda da ingestão (Fase 1), um teste por cenário.

Todos usam as fixtures sintéticas: SQLite novo, CVM falsa, ALFA (99001) na watchlist e DFP/ITR de 2024.
"""

import json
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from creditradar import catalog
from creditradar.cli import app
from creditradar.db import make_engine
from creditradar.models import (
    Company,
    CompanyStatusEvent,
    Document,
    RawFact,
    RawFactSource,
    SourceFile,
    SourceFileCoverage,
)
from creditradar.pipeline.ingest import ensure_catalog, sync
from creditradar.sources.cvm import FinancialArchive, SourceFormatError, to_brl_thousand
from tests.conftest import ALFA, cadastro_bytes, financial_zip

DFP = "dfp_cia_aberta_2024.zip"
CAD = "cad_cia_aberta.csv"


@pytest.fixture
def env(db, fake_cvm):
    ensure_catalog(db, client=fake_cvm.client(db))
    with Session(make_engine(db.db_path)) as s, s.begin():
        catalog.add_to_watchlist(s, ALFA["code"])

    def run(**kw):
        return sync(db, [2024], client=fake_cvm.client(db), **kw)

    return db, fake_cvm, run


def q(settings, stmt):
    with Session(make_engine(settings.db_path)) as s:
        return s.execute(stmt).all()


def count(settings, model, *where):
    with Session(make_engine(settings.db_path)) as s:
        return s.scalar(select(func.count()).select_from(model).where(*where))


def outcome(report, resource):
    return {f.resource: f.outcome for f in report.files}[resource]


# ------------------------------------------------------------------ P1

def test_p1_estrutura_invalida_preserva_o_ultimo_lote_bom_no_cache(env):
    db, fake, run = env
    assert run().status == "succeeded"
    good = (db.cache_dir / DFP).read_bytes()
    before = (count(db, Document), count(db, RawFact))
    fake.files[DFP] = financial_zip("DFP", 2024, version=2, dre_rename=("VL_CONTA", "VALOR"))
    report = run()
    assert report.status == "partial" and outcome(report, "DFP 2024") == "erro"
    assert (db.cache_dir / DFP).read_bytes() == good  # o cache não foi substituído pelo lote inválido
    assert (count(db, Document), count(db, RawFact)) == before
    offline = sync(db, [2024], offline=True, full_refresh=True, client=fake.client(db))
    assert offline.status == "succeeded" and outcome(offline, "DFP 2024") == "processado"


def test_p1_conteudo_local_nao_herda_etag_de_outro_conteudo(env):
    db, fake, run = env
    run()
    server_v1 = fake.files[DFP]
    (db.cache_dir / DFP).write_bytes(financial_zip("DFP", 2024, version=2))
    assert sync(db, [2024], offline=True, client=fake.client(db)).status == "succeeded"
    with Session(make_engine(db.db_path)) as s:
        local = s.scalars(select(SourceFile).where(SourceFile.dataset == "DFP").order_by(SourceFile.id.desc())).first()
        assert local.etag is None and local.last_modified is None
    fake.requests.clear()
    run()
    dfp_requests = [h for name, h in fake.requests if name == DFP]
    assert dfp_requests and "if-none-match" not in dfp_requests[0]  # não pergunta com o ETag de outro conteúdo
    assert (db.cache_dir / DFP).read_bytes() == server_v1  # a diferença foi detectada e o cache realinhado


def test_p1_indice_corrigido_confirma_o_documento(env):
    db, fake, run = env
    fake.files[DFP] = financial_zip("DFP", 2024, index=False)
    report = run()
    assert any("sem entrada no índice" in w for w in report.warnings)
    doc_filter = (Document.kind == "DFP",)
    [(doc,)] = q(db, select(Document).where(*doc_filter))
    assert not doc.in_cvm_index and doc.cvm_document_id is None
    from creditradar.status import collect
    dfp = next(d for d in collect(db)["watchlist"][0]["documents"] if d["kind"] == "DFP")
    assert dfp["unconfirmed_in_cvm_index"] == 1
    facts = count(db, RawFact)
    fake.files[DFP] = financial_zip("DFP", 2024)
    report = run()
    [(doc,)] = q(db, select(Document).where(*doc_filter))
    assert doc.in_cvm_index and doc.cvm_document_id == "1199001" and doc.received_at == date(2025, 2, 10)
    assert count(db, RawFact) == facts  # sem duplicar fatos
    assert any("confirmado no índice" in w for w in report.warnings)


def test_p1_cnpj_divergente_nao_conta_como_coberto(env):
    db, fake, run = env
    fake.files[CAD] = cadastro_bytes(alfa={"CNPJ_CIA": "00.123.456/0001-92"})
    report = run()
    assert any("CNPJ diferente" in w for w in report.warnings) and count(db, Document) == 0
    assert count(db, SourceFileCoverage) == 0
    fake.files[CAD] = cadastro_bytes(alfa={"DENOM_COMERC": "ALFA CORRIGIDA"})
    report = run()  # sincronização normal, sem --full-refresh
    assert outcome(report, "ITR 2024") == outcome(report, "DFP 2024") == "processado"
    assert count(db, Document) == 3


def test_p1_retorno_a_cadastro_ja_visto_e_reaplicado(env):
    db, fake, run = env
    cad_a = fake.files[CAD]
    fake.files[CAD] = cadastro_bytes(alfa={"SIT": "CANCELADA", "DT_INI_SIT": "2024-06-01"})
    run()
    fake.files[CAD] = cad_a
    report = run()
    assert outcome(report, "CAD") == "processado"
    with Session(make_engine(db.db_path)) as s:
        assert s.get(Company, ALFA["code"]).registration_status == "active"
        history = [e.registration_status_raw for e in s.scalars(
            select(CompanyStatusEvent).where(CompanyStatusEvent.cvm_code == ALFA["code"]).order_by(CompanyStatusEvent.id))]
    assert history == ["ATIVO", "CANCELADA", "ATIVO"]


def test_p1_cancelamento_depois_da_inclusao_respeita_d6(env):
    db, fake, run = env
    run()
    fake.files[CAD] = cadastro_bytes(alfa={"SIT": "CANCELADA", "DT_INI_SIT": "2024-06-01"})
    fake.files[DFP] = financial_zip("DFP", 2024, version=2, revenue=1100)
    report = run()
    assert any("fora desta sincronização" in w for w in report.warnings)
    assert outcome(report, "DFP 2024") == "ignorado" and report.status == "succeeded"
    assert count(db, Document, Document.version == 2) == 0
    with Session(make_engine(db.db_path)) as s, s.begin():
        catalog.add_to_watchlist(s, ALFA["code"], allow_inactive=True)
    run()
    assert count(db, Document, Document.version == 2) == 1  # versões antigas preservadas; v2 com a exceção explícita


def test_p1_fluxo_sem_data_inicial_e_rejeitado(env, tmp_path):
    db, fake, run = env
    path = tmp_path / DFP
    path.write_bytes(financial_zip("DFP", 2024, dre_rename=("DT_INI_EXERC", "DT_INICIO")))
    with pytest.raises(SourceFormatError, match="DT_INI_EXERC"):
        list(FinancialArchive(path, "DFP", 2024).facts({ALFA["code"]}))
    fake.files[DFP] = path.read_bytes()
    report = run()
    assert outcome(report, "DFP 2024") == "erro" and report.status == "partial"
    assert count(db, Document, Document.kind == "DFP") == 0


def test_p1_indisponibilidade_geral_e_falha(env):
    db, fake, run = env
    run()
    fake.fail.update(dict.fromkeys(list(fake.files), 404))
    report = run(today=date(2026, 11, 30))
    assert report.status == "failed"
    assert {f.outcome for f in report.files} == {"erro"}
    runner = CliRunner()
    result = runner.invoke(app, ["sync", "--years", "2024"], env={
        "CREDITRADAR_DB": str(db.db_path), "CREDITRADAR_CACHE_DIR": str(db.cache_dir),
        "CREDITRADAR_CVM_BASE_URL": "http://127.0.0.1:9", "CREDITRADAR_HTTP_RETRIES": "0"})
    assert result.exit_code == 1  # CLI devolve código de falha, não 0


def test_p1_republicacao_na_mesma_versao_preserva_cada_lote(env):
    db, fake, run = env
    run()
    fake.files[DFP] = financial_zip("DFP", 2024, revenue=1100)  # mesma versão 1, um valor diferente
    report = run()
    assert any("republicado com conteúdo diferente na mesma versão" in w for w in report.warnings)
    files = [i for (i,) in q(db, select(SourceFile.id).where(SourceFile.dataset == "DFP").order_by(SourceFile.id))]
    assert len(files) == 2
    alfa_dfp = (RawFact.id == RawFactSource.raw_fact_id, Document.id == RawFact.document_id,
                Document.cvm_code == ALFA["code"])
    per_lot = [count(db, RawFactSource, RawFactSource.source_file_id == f, *alfa_dfp) for f in files]
    assert per_lot == [5, 5]  # cada lote reconstruível com seus cinco fatos
    values = {v for (v,) in q(db, select(RawFact.value_brl_thousand).join(Document).where(
        Document.kind == "DFP", RawFact.account_code == "3.01", RawFact.exercise_order == "ÚLTIMO"))}
    assert values == {Decimal("1000"), Decimal("1100")}


# ------------------------------------------------------------------ P2

def test_p2_watchlist_restrita_ignora_removidas(env):
    db, _, _ = env
    with Session(make_engine(db.db_path)) as s, s.begin():
        catalog.remove_from_watchlist(s, ALFA["code"])
    with Session(make_engine(db.db_path)) as s:
        assert catalog.search(s, watchlist_only=True) == []
        assert catalog.search(s, ALFA["code"], watchlist_only=True) == []


def test_p2_consulta_mostra_data_e_historico_da_situacao(env):
    db, _, _ = env
    runner = CliRunner()
    out = runner.invoke(app, ["companies", "list", "--search", "99002", "--json"],
                        env={"CREDITRADAR_DB": str(db.db_path)}).output
    beta = json.loads(out)[0]
    assert beta["status_since"] == "2020-05-01" and beta["cancelled_at"] == "2020-05-01"
    assert beta["status_history"][0]["status_raw"] == "CANCELADA"
    text = runner.invoke(app, ["companies", "list", "--search", "99002"], env={"CREDITRADAR_DB": str(db.db_path)})
    assert "CANCELADA desde 01/05/2020" in text.output


def test_p2_codigo_bruto_do_demonstrativo_e_guardado(env):
    db, _, run = env
    run()
    assert {c for (c,) in q(db, select(Document.cvm_code_raw))} == {"099001"}


def test_p2_conversao_de_unidade_e_exata():
    value = Decimal("1234567890123456789.1234567891")
    assert to_brl_thousand(value, "REAL", "UNIDADE") == Decimal("1234567890123456.7891234567891")


# ------------------------------------------------------------------ contraprova #014

def test_r1_falha_na_troca_do_cache_preserva_contagens(env, monkeypatch):
    from creditradar.models import IngestionRun
    from creditradar.sources.cvm import CvmClient

    db, fake, run = env
    run()
    v1 = (db.cache_dir / DFP).read_bytes()
    facts = count(db, RawFact)
    fake.files[DFP] = financial_zip("DFP", 2024, version=2, revenue=1100)
    original = CvmClient.promote

    def locked(self, fetched):  # simula o Windows impedindo a troca de um arquivo aberto
        if fetched.resource.file_name == DFP:
            raise PermissionError(5, "Acesso negado")
        return original(self, fetched)

    monkeypatch.setattr(CvmClient, "promote", locked)
    report = run()
    added = count(db, RawFact) - facts
    assert report.status == "succeeded" and outcome(report, "DFP 2024") == "processado" and added == 5
    assert report.raw_rows == added and report.documents == 1
    assert any("cache não foi atualizado" in w for w in report.warnings)
    [(last,)] = q(db, select(IngestionRun).order_by(IngestionRun.id.desc()).limit(1))
    assert (last.raw_rows_inserted, last.documents_inserted) == (5, 1)
    assert (db.cache_dir / DFP).read_bytes() == v1
    monkeypatch.setattr(CvmClient, "promote", original)
    again = run()  # repetição recuperável: nada novo no banco, cache realinhado
    assert again.status == "succeeded" and again.raw_rows == 0
    assert (db.cache_dir / DFP).read_bytes() == fake.files[DFP]


def test_r1_lote_ignorado_nao_entra_no_cache(env):
    db, fake, run = env
    run()
    v1 = (db.cache_dir / DFP).read_bytes()
    fake.files[CAD] = cadastro_bytes(alfa={"SIT": "CANCELADA", "DT_INI_SIT": "2024-06-01"})
    fake.files[DFP] = financial_zip("DFP", 2024, version=2, dre_rename=("VL_CONTA", "VALOR"))
    report = run()
    assert outcome(report, "DFP 2024") == "ignorado"
    assert (db.cache_dir / DFP).read_bytes() == v1  # o lote não validado não substitui o último bom
    with Session(make_engine(db.db_path)) as s, s.begin():
        catalog.add_to_watchlist(s, ALFA["code"], allow_inactive=True)
    offline = sync(db, [2024], offline=True, full_refresh=True, client=fake.client(db))
    assert outcome(offline, "DFP 2024") == "processado"


def test_r1_historico_registra_quando_o_cadastro_foi_reaplicado(env):
    db, fake, run = env
    cad_a = fake.files[CAD]
    fake.files[CAD] = cadastro_bytes(alfa={"SIT": "CANCELADA", "DT_INI_SIT": "2024-06-01"})
    run()
    fake.files[CAD] = cad_a
    run()
    events = [e for (e,) in q(db, select(CompanyStatusEvent).where(
        CompanyStatusEvent.cvm_code == ALFA["code"]).order_by(CompanyStatusEvent.id))]
    assert [e.registration_status_raw for e in events] == ["ATIVO", "CANCELADA", "ATIVO"]
    assert events[0].observed_at < events[1].observed_at < events[2].observed_at
    assert events[2].status_since == date(2001, 1, 1)  # vigência oficial separada do instante da observação


def test_r1_reinclusao_respeita_a_opcao_do_momento(env):
    from creditradar.models import WatchlistEntry

    db, fake, run = env
    with Session(make_engine(db.db_path)) as s, s.begin():
        catalog.add_to_watchlist(s, ALFA["code"], allow_inactive=True)
        catalog.remove_from_watchlist(s, ALFA["code"])
        catalog.add_to_watchlist(s, ALFA["code"])  # nova inclusão, sem a exceção
    [(entry,)] = q(db, select(WatchlistEntry).where(WatchlistEntry.cvm_code == ALFA["code"]))
    assert entry.enabled and not entry.allow_inactive
    run()
    fake.files[CAD] = cadastro_bytes(alfa={"SIT": "CANCELADA", "DT_INI_SIT": "2024-06-01"})
    fake.files[DFP] = financial_zip("DFP", 2024, version=2, revenue=1100)
    report = run()
    assert outcome(report, "DFP 2024") == "ignorado" and count(db, Document, Document.version == 2) == 0


def test_r1_404_de_arquivo_ja_processado_e_erro(env):
    db, fake, run = env
    run()
    fake.fail[DFP] = 404
    report = run(today=date(2025, 11, 30))  # pela data, a DFP 2024 poderia "ainda não existir"
    assert outcome(report, "DFP 2024") == "erro" and report.status == "partial"
    assert "já foi publicado" in {f.resource: f.detail for f in report.files}["DFP 2024"]


def test_r1_republicacao_com_linha_retirada_gera_aviso(env):
    db, fake, run = env
    run()
    fake.files[DFP] = financial_zip("DFP", 2024, drop_account="3.99")
    report = run()
    assert any("1 retiradas" in w for w in report.warnings)
    files = [i for (i,) in q(db, select(SourceFile.id).where(SourceFile.dataset == "DFP").order_by(SourceFile.id))]
    alfa = (RawFact.id == RawFactSource.raw_fact_id, Document.id == RawFact.document_id, Document.cvm_code == ALFA["code"])
    assert [count(db, RawFactSource, RawFactSource.source_file_id == f, *alfa) for f in files] == [5, 4]


# ------------------------------------------------------------------ contraprova #016

def test_r2_dois_anos_nao_geram_aviso_falso_de_republicacao(db, fake_cvm, files):
    """Os lotes de 2025 não trazem entregas de 2024: não há o que comparar com os documentos de 2024."""
    files["itr_cia_aberta_2025.zip"] = financial_zip("ITR", 2025)
    files["dfp_cia_aberta_2025.zip"] = financial_zip("DFP", 2025)
    ensure_catalog(db, client=fake_cvm.client(db))
    with Session(make_engine(db.db_path)) as s, s.begin():
        catalog.add_to_watchlist(s, ALFA["code"])
    report = sync(db, [2024, 2025], client=fake_cvm.client(db))
    assert report.status == "succeeded" and report.documents == 6
    assert not [w for w in report.warnings if "republicado" in w]


def test_r2_banco_migrado_reconstroi_lote_republicado_no_sync_normal(env):
    """Estado de um banco vindo da revisão 0001 com republicação: cada fato só ligado ao primeiro arquivo
    e lotes marcados como não verificados pela migração 0003."""
    from sqlalchemy import text

    from creditradar.status import collect

    db, fake, run = env
    run()
    fake.files[DFP] = financial_zip("DFP", 2024, revenue=1234)  # mesma v1, receita alterada
    run()
    sf1, sf2 = [i for (i,) in q(db, select(SourceFile.id).where(SourceFile.dataset == "DFP").order_by(SourceFile.id))]
    engine = make_engine(db.db_path)
    with engine.begin() as conn:  # o que a 0002 + 0003 deixam num banco antigo
        conn.execute(text("DELETE FROM raw_fact_sources WHERE raw_fact_id IN "
                          "(SELECT id FROM raw_facts WHERE source_file_id <> :sf) AND source_file_id = :sf"), {"sf": sf2})
        conn.execute(text("UPDATE source_files SET lineage = 'unverified' WHERE dataset IN ('DFP', 'ITR')"))
        conn.execute(text("DELETE FROM source_file_coverage"))
    alfa = (RawFact.id == RawFactSource.raw_fact_id, Document.id == RawFact.document_id, Document.cvm_code == ALFA["code"])
    assert count(db, RawFactSource, RawFactSource.source_file_id == sf2, *alfa) == 1
    assert collect(db)["unverified_lots"] == 3
    facts = count(db, RawFact)
    report = run()  # sincronização normal, sem --full-refresh
    assert report.status == "succeeded" and report.raw_rows == 0 and count(db, RawFact) == facts
    assert count(db, RawFactSource, RawFactSource.source_file_id == sf2, *alfa) == 5
    lineage = dict(q(db, select(SourceFile.id, SourceFile.lineage).where(SourceFile.dataset == "DFP")))
    assert lineage == {sf1: "unverified", sf2: "complete"}  # o lote antigo, sem arquivo disponível, segue distinguível
    assert collect(db)["unverified_lots"] == 1
