"""Ajustes manuais do analista (Fase 3). A companhia usa a série SINTÉTICA de `tests/test_finance.py`.

Aceite da especificação: uma revisão de dívida altera DL/EBITDA, preserva o dado da CVM, registra autor, data e
motivo; a reversão restaura o valor sem apagar o histórico.
"""

import csv
import json
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from creditradar import catalog
from creditradar.cli import app
from creditradar.db import UserError, _alembic_config, make_engine
from creditradar.finance.rebuild import rebuild
from creditradar.finance.report import export_rows
from creditradar.models import (
    Document,
    IngestionRun,
    Metric,
    Override,
    OverrideReversal,
    PublishedDocument,
    QualityIssue,
    RawFact,
    RawFactSource,
    SourceFile,
)
from creditradar.pipeline.ingest import ensure_catalog
from creditradar.services.overrides import create_override, history, parse_br_decimal, revert_override
from tests.conftest import ALFA
from tests.test_finance import model
from tests.test_revisao_fase2 import _restated_2024

END = date(2024, 12, 31)


@pytest.fixture
def alfa_db(db, fake_cvm):
    """Banco com a ALFA na watchlist e a série sintética do motor gravada como dados brutos."""
    return _seed_alfa(db, fake_cvm, model().rows)


def _seed_alfa(db, fake_cvm, rows):
    ensure_catalog(db, client=fake_cvm.client(db))
    engine = make_engine(db.db_path)
    with Session(engine) as s, s.begin():
        catalog.add_to_watchlist(s, ALFA["code"])
        sf = SourceFile(dataset="DFP", year=2024, url="sintetico", file_name="sintetico.zip", sha256="0" * 64,
                        size_bytes=0, downloaded_at=catalog.now(), parse_status="processed", lineage="complete")
        run = IngestionRun(started_at=catalog.now(), status="succeeded", command_args_json="{}", files_checked=0,
                           files_changed=0, files_skipped=0, documents_inserted=0, raw_rows_inserted=0)
        s.add_all([sf, run])
        s.flush()
        docs = {}
        for i, r in enumerate(rows):
            if r.doc_id not in docs:
                d = Document(cvm_code=ALFA["code"], kind=r.kind, reference_date=r.reference_date, version=r.version,
                             in_cvm_index=True, first_source_file_id=sf.id, first_ingestion_run_id=run.id,
                             created_at=catalog.now())
                s.add(d)
                s.flush()
                docs[r.doc_id] = d.id
                s.add(PublishedDocument(document_id=d.id, source_file_id=sf.id))
            fact = RawFact(document_id=docs[r.doc_id], statement=r.statement, scope=r.scope, currency="REAL",
                          scale="MIL", exercise_order="ÚLTIMO", period_start=r.period_start, period_end=r.period_end,
                          account_code=r.account_code, account_description=r.account_description, raw_value=r.value,
                          value_brl_thousand=r.value, source_row_key=f"k{i}", source_file_id=sf.id,
                          ingestion_run_id=run.id)
            s.add(fact)
            s.flush()
            s.add(RawFactSource(raw_fact_id=fact.id, source_file_id=sf.id))
        rebuild(s)
    return db


def metric(settings, key, period_type="LTM", end=END):
    with Session(make_engine(settings.db_path)) as s:
        return s.scalars(select(Metric).where(Metric.metric_key == key, Metric.period_type == period_type,
                                              Metric.period_end == end)).one()


def test_parser_brasileiro_estrito():
    assert parse_br_decimal("1.234") == 1234 and parse_br_decimal("1.234,5") == Decimal("1234.5")
    assert parse_br_decimal("(12,3)") == Decimal("-12.3") and parse_br_decimal("-0,5") == Decimal("-0.5")
    assert parse_br_decimal("1234567") == 1234567
    for bad in ("100 mil", "1,5 bi", "12abc", "12,3,4", "1.23,4", "", "R$ 10", "--1", "(-1)", "1.234.56"):
        with pytest.raises(UserError):
            parse_br_decimal(bad)


def test_ajuste_de_divida_altera_alavancagem_preserva_cvm_e_reverte(alfa_db):
    assert metric(alfa_db, "divida_liquida_ebitda").value == 2  # 320 / 160
    engine = make_engine(alfa_db.db_path)
    with Session(engine) as s:
        raw_before = sorted((r.id, str(r.raw_value)) for r in s.scalars(select(RawFact)))
    with Session(engine) as s, s.begin():
        o = create_override(s, cvm_code=ALFA["code"], period_type="BP", period_end=END, key="emprestimos_lp",
                            new_value=Decimal(460), reason="Nota 15 do ITR: debêntures emitidas após a data-base",
                            author="Analista Teste", source_reference="DFP 2024, nota 15")
        oid = o.id
    lev = metric(alfa_db, "divida_liquida_ebitda")
    assert lev.value == 3 and lev.adjusted  # (100 + 460 − 20 − 60) / 160
    assert metric(alfa_db, "divida_liquida_ebitda", end=date(2024, 9, 30)).adjusted is False  # outro período intacto
    with Session(engine) as s:
        assert sorted((r.id, str(r.raw_value)) for r in s.scalars(select(RawFact))) == raw_before
    [event] = [h for h in history(Session(engine)) if h["id"] == oid]
    assert event["author"] == "Analista Teste" and "Nota 15" in event["reason"] and event["created_at"]
    assert Decimal(event["original_value"]) == 300 and event["active"]
    with Session(engine) as s, s.begin():
        revert_override(s, oid, reason="Valor confirmado na nota: o original da CVM está correto", author="Revisor")
    lev = metric(alfa_db, "divida_liquida_ebitda")
    assert lev.value == 2 and not lev.adjusted
    with Session(engine) as s:
        assert s.scalar(select(func.count()).select_from(Override)) == 1  # o ajuste continua no histórico
        assert s.scalar(select(func.count()).select_from(OverrideReversal)) == 1


def test_novo_ajuste_substitui_o_anterior_e_mantem_o_original(alfa_db):
    engine = make_engine(alfa_db.db_path)
    with Session(engine) as s, s.begin():
        first = create_override(s, cvm_code=ALFA["code"], period_type="BP", period_end=END, key="emprestimos_lp",
                                new_value=Decimal(400), reason="Primeira leitura da nota explicativa", author="A")
        second = create_override(s, cvm_code=ALFA["code"], period_type="BP", period_end=END, key="emprestimos_lp",
                                 new_value=Decimal(460), reason="Leitura corrigida da nota explicativa", author="B")
        ids = (first.id, second.id)
    events = {h["id"]: h for h in history(Session(engine))}
    assert not events[ids[0]]["active"] and f"#{ids[1]}" in events[ids[0]]["revert_reason"]
    assert events[ids[1]]["active"] and Decimal(events[ids[1]]["original_value"]) == 300  # o da CVM, não o do ajuste A
    assert metric(alfa_db, "divida_liquida_ebitda").value == 3


def test_ajuste_de_fluxo_entra_no_ltm(alfa_db):
    engine = make_engine(alfa_db.db_path)
    with Session(engine) as s, s.begin():
        create_override(s, cvm_code=ALFA["code"], period_type="Q", period_end=END, key="da_dva",
                        new_value=Decimal(-50), reason="D&A do 4T corrigida conforme release de resultados", author="A")
    assert metric(alfa_db, "ebitda", "Q").value == 80 and metric(alfa_db, "ebitda").value == 200  # 30 + 50; LTM 40+40+40+80


def test_ajuste_invalido_e_recusado(alfa_db):
    engine = make_engine(alfa_db.db_path)
    cases = [
        dict(key="emprestimos_lp", reason="curto", author="A"),
        dict(key="emprestimos_lp", reason="Motivo suficientemente longo", author=" "),
        dict(key="inexistente", reason="Motivo suficientemente longo", author="A"),
        dict(key="emprestimos_lp", reason="Motivo suficientemente longo", author="A", period_end=date(2020, 12, 31)),
    ]
    for case in cases:
        args = {**dict(cvm_code=ALFA["code"], period_type="BP", period_end=END, new_value=Decimal(1)), **case}
        with Session(engine) as s, s.begin(), pytest.raises(UserError):
            create_override(s, **args)


def test_cli_ajuste_lista_reverte_e_exporta(alfa_db, tmp_path):
    runner = CliRunner()
    env = {"CREDITRADAR_DB": str(alfa_db.db_path), "CREDITRADAR_ANALYST": "Analista CLI"}

    def run(*args):
        return runner.invoke(app, list(args), env=env)

    bad = run("override", "add", "--cvm-code", ALFA["code"], "--key", "emprestimos_lp", "--period", "BP",
              "--end", "2024-12-31", "--value", "100 mil", "--reason", "Motivo suficientemente longo")
    assert bad.exit_code == 1 and "1.234,5" in bad.output
    ok = run("override", "add", "--cvm-code", ALFA["code"], "--key", "emprestimos_lp", "--period", "BP",
             "--end", "2024-12-31", "--value", "0,46", "--reason", "Nota 15: debêntures após a data-base")
    assert ok.exit_code == 0 and "Ajuste #1" in ok.output
    assert "Analista CLI" in run("override", "list").output
    path = tmp_path / "out.csv"
    assert run("export", "--cvm-code", ALFA["code"], "--period", "LTM", "--decimal", ".", "--output", str(path)).exit_code == 0
    with open(path, encoding="utf-8-sig") as fh:
        rows = {(r["period_end"], r["metric_key"]): r for r in csv.DictReader(fh)}
    lev = rows[("2024-12-31", "divida_liquida_ebitda")]
    assert Decimal(lev["value"]) == 3 and lev["adjusted"] == "1"
    assert run("override", "revert", "--id", "1", "--reason", "Valor original confirmado na nota").exit_code == 0
    assert "revertido" in run("override", "list").output


def test_ajustes_concorrentes_deixam_um_so_ativo(alfa_db, monkeypatch):
    """#026, P1.1: duas sessões que leem 'nenhum ajuste ativo' ao mesmo tempo não podem gravar dois ativos."""
    import threading
    import time

    from creditradar.services import overrides as ovr

    original = ovr._active

    def slow_active(session, cvm_code):  # alarga a janela entre a leitura e a escrita
        found = original(session, cvm_code)
        time.sleep(0.4)
        return found

    monkeypatch.setattr(ovr, "_active", slow_active)
    barrier, errors = threading.Barrier(2), []

    def worker(value):
        try:
            barrier.wait()
            with Session(make_engine(alfa_db.db_path)) as s, s.begin():
                create_override(s, cvm_code=ALFA["code"], period_type="BP", period_end=END, key="emprestimos_lp",
                                new_value=Decimal(value), reason="Ajuste concorrente de teste", author=f"A{value}")
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(v,)) for v in (400, 460)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert not errors, errors
    events = history(Session(make_engine(alfa_db.db_path)))
    assert len(events) == 2 and sum(e["active"] for e in events) == 1
    replaced = next(e for e in events if not e["active"])
    assert "Substituído pelo ajuste" in replaced["revert_reason"]
    assert all(Decimal(e["original_value"]) == 300 for e in events)  # os dois guardam o valor da CVM


def test_exportacao_recusa_o_proprio_banco(alfa_db, tmp_path):
    """#026, P1.2: --output igual ao banco, mesmo por outro caminho, é recusado e o banco continua utilizável."""
    runner = CliRunner()
    env = {"CREDITRADAR_DB": str(alfa_db.db_path)}
    db = Path(alfa_db.db_path)
    for target in (str(db), str(db.parent / "." / db.name)):
        result = runner.invoke(app, ["export", "--cvm-code", ALFA["code"], "--output", target], env=env)
        assert result.exit_code == 1 and "próprio banco" in result.output
    other = tmp_path / "outro.db"
    other.write_bytes(db.read_bytes())
    result = runner.invoke(app, ["export", "--cvm-code", ALFA["code"], "--output", str(other)], env=env)
    assert result.exit_code == 1 and "banco SQLite" in result.output
    assert metric(alfa_db, "divida_liquida_ebitda").value == 2  # o banco não foi truncado


def test_ajuste_que_invalida_multiplo_continua_marcado(alfa_db):
    """#026, P2.2: EBIT ajustado leva o EBITDA a ≤ 0; a DL/EBITDA fica indisponível e marcada como ajustada."""
    with Session(make_engine(alfa_db.db_path)) as s, s.begin():
        create_override(s, cvm_code=ALFA["code"], period_type="Q", period_end=END, key="ebit", new_value=Decimal(-10000),
                        reason="Teste de ajuste que zera o EBITDA", author="A")
    assert metric(alfa_db, "ebitda").value < 0 and metric(alfa_db, "ebitda").adjusted
    lev = metric(alfa_db, "divida_liquida_ebitda")
    assert lev.value is None and lev.status == "not_meaningful" and lev.adjusted
    rows = {(r["period_type"], r["period_end"], r["metric_key"]): r for r in export_rows(Session(make_engine(alfa_db.db_path)),
                                                                                         ALFA["code"])}
    assert rows[("LTM", "2024-12-31", "divida_liquida_ebitda")]["adjusted"] == 1
    assert rows[("LTM", "2024-12-31", "divida_liquida_ebitda")]["scope"] == "con"


def _duplicate_actives(engine):
    """Dois ajustes ativos para a mesma chave, como os gravados pela corrida da #026 antes da trava."""
    from sqlalchemy import text

    with engine.begin() as conn:
        for value in ("400", "460"):
            conn.execute(text("INSERT INTO overrides (cvm_code, period_type, period_end, key, original_value, "
                              "original_status, new_value, reason, author, created_at) VALUES (:c, 'BP', '2024-12-31', "
                              "'emprestimos_lp', '300', 'reported', :v, 'Ajuste concorrente antigo', 'A', :created)"),
                         dict(c=ALFA["code"], v=value, created=catalog.now().isoformat(sep=" ")))


def test_atualizacao_resolve_ajustes_duplicados_de_bases_antigas(alfa_db):
    """#028, P1.1: a migração 0009 deixa um ativo por chave; reverter o último volta ao valor da CVM."""
    from alembic import command

    from creditradar.db import _alembic_config, init_db

    engine = make_engine(alfa_db.db_path)
    cfg = _alembic_config(engine)
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "0008_escopo_metricas")
    _duplicate_actives(engine)
    init_db(alfa_db.db_path)  # aplica a 0009
    events = {h["id"]: h for h in history(Session(engine))}
    assert [i for i, h in events.items() if h["active"]] == [2]
    assert "duplicidade" in events[1]["revert_reason"]
    with Session(engine) as s, s.begin():
        rebuild(s)
    assert metric(alfa_db, "divida_liquida_ebitda").value == 3  # o ajuste #2 (460)
    with Session(engine) as s, s.begin():
        third = create_override(s, cvm_code=ALFA["code"], period_type="BP", period_end=END, key="emprestimos_lp",
                                new_value=Decimal(500), reason="Terceira leitura da nota explicativa", author="B")
        assert Decimal(third.original_value) == 300
        third_id = third.id
    with Session(engine) as s, s.begin():
        revert_override(s, third_id, reason="Valor original confirmado na nota explicativa", author="B")
    assert metric(alfa_db, "divida_liquida_ebitda").value == 2  # valor da CVM, não um ajuste antigo
    assert not any(h["active"] for h in history(Session(engine)))
    assert len(history(Session(engine))) == 3  # a trilha dos três registros continua


def test_reversao_nao_reativa_duplicado_ja_gravado(alfa_db):
    """#028, P1.1: mesmo sem a migração, reverter o ajuste mais recente não devolve o valor de um duplicado."""
    engine = make_engine(alfa_db.db_path)
    _duplicate_actives(engine)
    with Session(engine) as s, s.begin():
        rebuild(s)
        revert_override(s, 2, reason="Valor original confirmado na nota explicativa", author="B")
    assert metric(alfa_db, "divida_liquida_ebitda").value == 2
    assert not any(h["active"] for h in history(Session(engine)))


def test_ajuste_grava_a_base_e_migracao_preenche_os_antigos(alfa_db):
    """#034, P1: a base de origem fica no ajuste; a migração 0010 a preenche nos ajustes já gravados."""
    from alembic import command
    from sqlalchemy import text

    from creditradar.db import _alembic_config, init_db

    engine = make_engine(alfa_db.db_path)
    with Session(engine) as s, s.begin():
        o = create_override(s, cvm_code=ALFA["code"], period_type="BP", period_end=END, key="emprestimos_lp",
                            new_value=Decimal(460), reason="Nota 15: debêntures após a data-base", author="A")
        assert o.scope == "con"
    cfg = _alembic_config(engine)
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "0009_ajustes_duplicados")
    init_db(alfa_db.db_path)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT scope FROM overrides")).scalar() == "con"


def _republication(db, fake_cvm, *, missing=False, original=300):
    series = _restated_2024(False)
    series.rows = [replace(r, value=Decimal(original)) if r.scope == "ind" and r.reference_date == END
                   and r.account_code == "2.02.01" else r for r in series.rows]
    v2 = [replace(r, doc_id=100, version=2, scope="con", value=Decimal(600) if r.account_code == "2.02.01" else r.value)
          for r in series.rows if r.kind == "DFP" and r.reference_date == END and not (missing and r.account_code == "2.02.01")]
    _seed_alfa(db, fake_cvm, series.rows + v2)
    engine = make_engine(db.db_path)
    with Session(engine) as session, session.begin():
        doc = session.scalars(select(Document).where(Document.version == 2)).one()
        publication = session.get(PublishedDocument, doc.id)
        ids = (doc.id, publication.source_file_id)
        session.delete(publication)
        session.flush()
        rebuild(session)
    return engine, ids


def _run_cli(db, *args):
    result = CliRunner().invoke(app, list(args), env={"CREDITRADAR_DB": str(db.db_path), "CREDITRADAR_ANALYST": "Analista"})
    assert result.exit_code == 0, (result.output, result.exception)
    return result.output


def _adjust_debt(db, value):
    _run_cli(db, "override", "add", "--cvm-code", ALFA["code"], "--key", "emprestimos_lp", "--period", "BP",
             "--end", str(END), "--value", value, "--reason", "Leitura da nota do período")


def _publish(engine, ids):
    with Session(engine) as session, session.begin():
        session.add(PublishedDocument(document_id=ids[0], source_file_id=ids[1]))


def _export_metric(db, path, period, key):
    _run_cli(db, "export", "--cvm-code", ALFA["code"], "--period", period, "--decimal", ".", "--output", str(path))
    with path.open(encoding="utf-8-sig") as f:
        return next(r for r in csv.DictReader(f) if r["period_end"] == str(END) and r["metric_key"] == key)


@pytest.mark.parametrize("missing", [True, False], ids=["sem-conta", "com-conta"])
def test_troca_de_base_na_cli_e_no_csv(db, fake_cvm, tmp_path, missing):
    engine, ids = _republication(db, fake_cvm, missing=missing)
    _adjust_debt(db, "0,300")
    _publish(engine, ids)
    _run_cli(db, "rebuild", "--cvm-code", ALFA["code"])
    path = tmp_path / "alfa.csv"
    quarter = _export_metric(db, path, "Q", "divida_liquida")
    assert quarter["scope"] == "con" and quarter["adjusted"] == "0"
    if missing:
        assert quarter["status"] == "missing" and not quarter["value"]
    else:
        assert Decimal(quarter["value"]) == 620
    annual = _export_metric(db, path, "Y", "divida_liquida_ebitda")
    assert Decimal(annual["value"]) == Decimal("3.875") and annual["adjusted"] == "0"
    with Session(engine) as session:
        assert session.scalar(select(QualityIssue.id).where(QualityIssue.rule_code == "ajuste_outro_escopo"))
    _adjust_debt(db, "0,590")
    new, old = json.loads(_run_cli(db, "override", "list", "--json"))
    assert new["scope"] == "con" and new["active"] and Decimal(new["new_value"]) == 590
    if missing:
        assert new["original_value"] is None and new["original_status"] == "missing"
    else:
        assert Decimal(new["original_value"]) == 600 and new["original_status"] == "reported"
    assert old["scope"] == "ind" and Decimal(old["original_value"]) == 300 and not old["active"]
    assert f"#{new['id']}" in old["revert_reason"]
    assert Decimal(_export_metric(db, path, "Q", "divida_liquida")["value"]) == 610
    _run_cli(db, "override", "revert", "--id", str(new["id"]), "--reason", "Confirmação pela nota do período")
    assert _export_metric(db, path, "Q", "divida_liquida")["value"] == quarter["value"]


@pytest.mark.parametrize("before", ["0009_ajustes_duplicados", "0010_base_dos_ajustes"])
@pytest.mark.parametrize("known", [True, False], ids=["origem-individual", "historico-inconclusivo"])
def test_migracao_reconcilia_a_origem_e_recalcula_o_csv(db, fake_cvm, tmp_path, before, known):
    engine, ids = _republication(db, fake_cvm)
    _adjust_debt(db, "0,300")
    _publish(engine, ids)
    _run_cli(db, "rebuild", "--cvm-code", ALFA["code"])
    with engine.begin() as conn:
        if known:
            # O documento consolidado só entrou depois da intervenção individual.
            conn.execute(text("UPDATE documents SET created_at=:stamp WHERE id=:id"),
                         dict(stamp=catalog.now().isoformat(sep=" "), id=ids[0]))
        cfg = _alembic_config(engine)
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "0009_ajustes_duplicados")
        if before.startswith("0010"):
            command.upgrade(cfg, before)
            assert conn.execute(text("SELECT scope FROM overrides")).scalar() == "con"
        # Materialização incorreta herdada da versão antiga deve desaparecer já em init-db.
        conn.execute(text("UPDATE metrics SET value=2, adjusted=1 WHERE metric_key='divida_liquida_ebitda'"))
    _run_cli(db, "init-db")
    [event] = json.loads(_run_cli(db, "override", "list", "--json"))
    assert event["scope"] == ("ind" if known else None) and event["active"]
    annual = _export_metric(db, tmp_path / "migrado.csv", "Y", "divida_liquida_ebitda")
    assert Decimal(annual["value"]) == Decimal("3.875") and annual["adjusted"] == "0"
    with Session(engine) as session:
        rule = "ajuste_outro_escopo" if known else "ajuste_base_desconhecida"
        assert session.scalar(select(func.count()).select_from(QualityIssue).where(QualityIssue.rule_code == rule)) == 1
    _adjust_debt(db, "0,590")
    new, old = json.loads(_run_cli(db, "override", "list", "--json"))
    assert new["scope"] == "con" and Decimal(new["original_value"]) == 600 and not old["active"]


@pytest.mark.parametrize("estimate_con", [False, True])
def test_csv_de_lucro_reflete_so_a_demonstracao_selecionada(db, fake_cvm, tmp_path, estimate_con):
    c = model()
    end = str(END)
    for scope in ("ind", "con"):
        estimated = estimate_con == (scope == "con")
        for code, value in [("3.11", 400), ("3.11.01", 0 if estimated else 320), ("3.11.02", 0 if estimated else 80)]:
            c.add("DFP", end, "DRE", code, value, "2024-01-01", end, scope=scope)
    _seed_alfa(db, fake_cvm, c.rows)
    annual = _export_metric(db, tmp_path / "lucro.csv", "Y", "lucro_controladores")
    assert annual["scope"] == "con"
    assert (Decimal(annual["value"]), annual["status"]) == ((400, "estimated") if estimate_con else (320, "reported"))
    with Session(make_engine(db.db_path)) as session:
        notes = session.scalars(select(QualityIssue).where(QualityIssue.rule_code == "lucro_sem_atribuicao")).all()
        assert len(notes) == int(estimate_con)


@pytest.mark.parametrize("start", ["0010_base_dos_ajustes", "0011_origem_historica_ajustes"])
@pytest.mark.parametrize("same_amount", [False, True], ids=["original-distingue-bases", "mesmo-original"])
def test_ajuste_criado_sobre_v2_consolidada_sobrevive_a_migracao(db, fake_cvm, tmp_path, start, same_amount):
    engine, ids = _republication(db, fake_cvm, original=600 if same_amount else 300)
    _publish(engine, ids)
    _run_cli(db, "rebuild", "--cvm-code", ALFA["code"])
    _adjust_debt(db, "0,590")
    with engine.begin() as conn:
        cfg = _alembic_config(engine)
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "0010_base_dos_ajustes")
        assert conn.execute(text("SELECT scope FROM overrides")).scalar() == "con"
        if start.startswith("0011"):
            command.upgrade(cfg, start)
            assert conn.execute(text("SELECT scope FROM overrides")).scalar() is None
    _run_cli(db, "init-db")
    _run_cli(db, "init-db")
    [event] = json.loads(_run_cli(db, "override", "list", "--json"))
    assert event["active"] and event["scope"] == (None if same_amount else "con")
    assert (Decimal(event["original_value"]), Decimal(event["new_value"])) == (600, 590)
    for period in ("Q", "Y"):
        debt = _export_metric(db, tmp_path / "saldo.csv", period, "divida_liquida")
        assert (Decimal(debt["value"]), debt["adjusted"]) == ((620, "0") if same_amount else (610, "1"))
    with Session(engine) as session:
        notes = session.scalars(select(QualityIssue).where(QualityIssue.rule_code == "ajuste_base_desconhecida")).all()
        assert len(notes) == int(same_amount)


@pytest.mark.parametrize("unproven", ["lote-incompleto", "fora-do-indice", "recebida-depois"])
def test_0012_exige_proveniencia_e_confirmacao_da_versao(db, fake_cvm, unproven):
    engine, ids = _republication(db, fake_cvm)
    _publish(engine, ids)
    _run_cli(db, "rebuild", "--cvm-code", ALFA["code"])
    _adjust_debt(db, "0,590")
    with engine.begin() as conn:
        cfg = _alembic_config(engine)
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "0010_base_dos_ajustes")
        if unproven == "lote-incompleto":
            conn.execute(text("UPDATE source_files SET lineage='unverified' WHERE id=:id"), dict(id=ids[1]))
        elif unproven == "fora-do-indice":
            conn.execute(text("UPDATE documents SET in_cvm_index=0 WHERE id=:id"), dict(id=ids[0]))
        else:
            conn.execute(text("UPDATE documents SET received_at=date('now', '+1 day') WHERE id=:id"), dict(id=ids[0]))
    _run_cli(db, "init-db")
    [event] = json.loads(_run_cli(db, "override", "list", "--json"))
    assert event["active"] and event["scope"] is None
