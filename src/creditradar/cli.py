"""Interface de linha de comando: `creditradar --help`."""

from __future__ import annotations

import functools
import json
import os
import subprocess
import sys
import threading
import webbrowser
from datetime import date
from pathlib import Path

import typer
from sqlalchemy.orm import Session

from creditradar import __version__, catalog
from creditradar.catalog import STATUS_LABEL, describe_status, status_events
from creditradar.config import Settings
from creditradar.csv_export import DEFAULT_DECIMAL, DELIMITERS, csv_bytes
from creditradar.db import UserError, init_db, open_db
from creditradar.finance.rebuild import rebuild
from creditradar.finance.report import EXPORT_COLUMNS, export_rows, format_value, metrics_table, quality_rows
from creditradar.pipeline.ingest import ensure_catalog, parse_years, sync
from creditradar.services import overrides as ovr
from creditradar.status import collect

app = typer.Typer(no_args_is_help=True, add_completion=False, pretty_exceptions_enable=False,
                  help="Credit Radar: catálogo e ingestão de DFP/ITR da CVM.")
companies_app = typer.Typer(no_args_is_help=True, help="Catálogo da CVM e watchlist.")
app.add_typer(companies_app, name="companies")
override_app = typer.Typer(no_args_is_help=True, help="Ajustes manuais do analista, com motivo e trilha de auditoria.")
app.add_typer(override_app, name="override")

EXIT = {"succeeded": 0, "dry-run": 0, "partial": 2, "failed": 1}


def friendly(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except UserError as exc:
            typer.secho(f"Erro: {exc}", fg=typer.colors.RED, err=True)
            raise typer.Exit(1) from exc
    return wrapper


def _settings(ctx: typer.Context) -> Settings:
    return ctx.obj


def _dump(data) -> None:
    typer.echo(json.dumps(data, ensure_ascii=False, indent=2, default=str))


@app.callback()
def main(
    ctx: typer.Context,
    db: Path = typer.Option(None, "--db", help="Arquivo SQLite. Padrão: CREDITRADAR_DB ou data/creditradar.db."),
    cache_dir: Path = typer.Option(None, "--cache-dir",
                                   help="Cache dos arquivos da CVM. Padrão: CREDITRADAR_CACHE_DIR ou .cache/cvm."),
    version: bool = typer.Option(False, "--version", help="Mostra a versão e sai."),
):
    if version:
        typer.echo(__version__)
        raise typer.Exit()
    ctx.obj = Settings.from_env(db, cache_dir)


@app.command("init-db")
@friendly
def init_db_cmd(ctx: typer.Context):
    """Cria o banco SQLite ou aplica migrações pendentes. Pode ser repetido."""
    settings = _settings(ctx)
    _, before, after = init_db(settings.db_path)
    if before == after:
        typer.echo(f"Banco já atualizado em {settings.db_path} (revisão {after}).")
    else:
        typer.echo(f"Banco pronto em {settings.db_path} (revisão {after}).")


@companies_app.command("list")
@friendly
def companies_list(
    ctx: typer.Context,
    search: str = typer.Option(None, "--search", "-s", help="Código CVM, CNPJ ou parte do nome."),
    watchlist_only: bool = typer.Option(False, "--watchlist", help="Só as companhias da watchlist."),
    limit: int = typer.Option(20, "--limit", min=1, max=500),
    as_json: bool = typer.Option(False, "--json"),
):
    """Lista companhias do catálogo da CVM."""
    engine = open_db(_settings(ctx).db_path)
    with Session(engine) as s:
        if not catalog.catalog_size(s):
            raise UserError("Catálogo vazio. Rode: creditradar companies add --cvm-code <código> ou creditradar sync")
        rows = catalog.search(s, search, watchlist_only=watchlist_only, limit=limit)
        data = [dict(cvm_code=c.cvm_code, name=c.corporate_name, cnpj=c.cnpj_raw, status=c.registration_status,
                     status_raw=c.registration_status_raw, status_since=c.status_since, cancelled_at=c.cancelled_at,
                     status_text=describe_status(c), sector=c.sector, financial_entity=c.financial_entity,
                     status_history=[dict(status_raw=e.registration_status_raw, status_since=e.status_since,
                                          observed_at=e.observed_at) for e in status_events(s, c.cvm_code)])
                for c in rows]
    if as_json:
        _dump(data)
        return
    if not data:
        typer.echo("Nenhuma companhia encontrada.")
        return
    for c in data:
        flag = "" if c["status"] == "active" else f"  [{STATUS_LABEL[c['status']]}: {c['status_text']}]"
        fin = "  [financeira]" if c["financial_entity"] else ""
        typer.echo(f"{c['cvm_code']:>6}  {c['cnpj']}  {c['name']}{flag}{fin}")


@companies_app.command("add")
@friendly
def companies_add(
    ctx: typer.Context,
    cvm_code: str = typer.Option(..., "--cvm-code", help="Código CVM, com ou sem zeros à esquerda."),
    allow_inactive: bool = typer.Option(False, "--allow-inactive", help="Inclui companhia cancelada ou suspensa."),
    label: str = typer.Option(None, "--label"),
    offline: bool = typer.Option(False, "--offline", help="Carrega o cadastro só do cache local."),
):
    """Inclui uma companhia na watchlist. Num banco novo, baixa antes o cadastro da CVM."""
    settings = _settings(ctx)
    msg = ensure_catalog(settings, offline=offline)
    if msg != "catálogo já carregado":
        typer.echo(msg.capitalize() + ".")
    with Session(open_db(settings.db_path)) as s, s.begin():
        company, created, warnings = catalog.add_to_watchlist(s, cvm_code, allow_inactive=allow_inactive, label=label)
        name, code, cnpj = company.corporate_name, company.cvm_code, company.cnpj_raw
    typer.echo(f"{'Incluída' if created else 'Já estava'} na watchlist: {name} (CVM {code}, CNPJ {cnpj}).")
    for w in warnings:
        typer.secho(f"Aviso: {w}", fg=typer.colors.YELLOW)


@companies_app.command("remove")
@friendly
def companies_remove(ctx: typer.Context, cvm_code: str = typer.Option(..., "--cvm-code")):
    """Desativa uma companhia na watchlist. Os dados já importados ficam no banco."""
    with Session(open_db(_settings(ctx).db_path)) as s, s.begin():
        company = catalog.remove_from_watchlist(s, cvm_code)
        name = company.corporate_name
    typer.echo(f"Removida da watchlist: {name}. Os dados importados foram mantidos.")


@app.command("sync")
@friendly
def sync_cmd(
    ctx: typer.Context,
    use_watchlist: bool = typer.Option(True, "--watchlist/--no-watchlist", help="Sincroniza a watchlist (padrão)."),
    years: str = typer.Option(None, "--years", help="Ano ou intervalo, por exemplo 2024:2025. Padrão: ano anterior e atual."),
    offline: bool = typer.Option(False, "--offline", help="Não acessa a rede; usa só o cache."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Mostra o que seria feito, sem baixar nem gravar."),
    full_refresh: bool = typer.Option(False, "--full-refresh", help="Reprocessa arquivos já processados."),
    as_json: bool = typer.Option(False, "--json"),
):
    """Baixa cadastro, ITR e DFP da CVM e grava os fatos brutos das companhias da watchlist."""
    if not use_watchlist:
        raise UserError("Nesta versão o sync trabalha sobre a watchlist. Use --watchlist.")
    settings = _settings(ctx)
    this_year = date.today().year
    year_list = parse_years(years or f"{this_year - 1}:{this_year}")
    report = sync(settings, year_list, offline=offline, dry_run=dry_run, full_refresh=full_refresh)
    rebuilt = []
    if report.status in ("succeeded", "partial"):  # indicadores sempre coerentes com os dados brutos
        with Session(open_db(settings.db_path)) as s, s.begin():
            rebuilt = rebuild(s)
    if as_json:
        data = report.to_dict()
        data["rebuild"] = [dict(cvm_code=r.cvm_code, metrics=r.metrics, issues=r.issues) for r in rebuilt]
        _dump(data)
        raise typer.Exit(EXIT[report.status])
    typer.echo(f"Sincronização {report.run_id or '(simulação)'} | anos {year_list[0]}-{year_list[-1]} | "
               f"companhias {', '.join(report.companies)} | banco {report.db_path}")
    for f in report.files:
        extra = f" | +{f.documents} documentos, +{f.raw_rows} linhas" if f.outcome == "processado" and f.raw_rows else ""
        typer.echo(f"  {f.resource:<9} {f.outcome:<14} {f.detail}{extra}")
    for w in report.warnings:
        typer.secho(f"  Aviso: {w}", fg=typer.colors.YELLOW)
    if report.status == "dry-run":
        typer.echo("Simulação: nada foi baixado nem gravado.")
    elif not report.documents and not report.raw_rows and report.status == "succeeded":
        reprocessed = sum(f.outcome == "processado" for f in report.files)
        typer.echo(f"{reprocessed} arquivos reprocessados, nenhuma linha nova. Concluído em {report.seconds}s." if reprocessed
                   else f"Sem mudanças. Concluído em {report.seconds}s.")
    else:
        typer.echo(f"Status {report.status}: +{report.documents} documentos, +{report.raw_rows} linhas "
                   f"em {report.seconds}s.")
    for r in rebuilt:
        typer.echo(f"Indicadores recalculados: CVM {r.cvm_code}, {r.periods} períodos, {r.issues} alertas de qualidade.")
    raise typer.Exit(EXIT[report.status])


@app.command("rebuild")
@friendly
def rebuild_cmd(ctx: typer.Context, cvm_code: str = typer.Option(None, "--cvm-code", help="Padrão: toda a watchlist.")):
    """Recalcula fatos normalizados, indicadores e qualidade a partir dos dados brutos, sem baixar nada."""
    with Session(open_db(_settings(ctx).db_path)) as s, s.begin():
        stats = rebuild(s, cvm_code)
    if not stats:
        typer.echo("Watchlist vazia: nada a recalcular.")
    for r in stats:
        typer.echo(f"CVM {r.cvm_code} {r.name}: {r.periods} períodos, {r.metrics} indicadores, {r.issues} alertas.")


@app.command("metrics")
@friendly
def metrics_cmd(
    ctx: typer.Context,
    cvm_code: str = typer.Option(..., "--cvm-code"),
    period: str = typer.Option("LTM", "--period", help="Q (trimestre), LTM (12 meses) ou Y (exercício)."),
    last: int = typer.Option(4, "--last", min=1, max=40, help="Quantidade de períodos mais recentes."),
    as_json: bool = typer.Option(False, "--json"),
):
    """Indicadores de crédito da companhia, com o motivo de cada valor indisponível."""
    period = period.upper()
    if period not in ("Q", "LTM", "Y"):
        raise UserError("Use --period Q, LTM ou Y.")
    with Session(open_db(_settings(ctx).db_path)) as s:
        table = metrics_table(s, cvm_code, period, last)
    if as_json:
        _dump(table)
        return
    typer.echo(f"{table['name']} (CVM {table['cvm_code']}) | {table['title']} | valores em R$ milhões")
    typer.echo(f"Situação cadastral: {table['status_text']}")
    for event in table["status_history"]:
        typer.echo(f"  {event['status_raw'] or 'não informada'} | vigência: {event['status_since'] or 'n/d'}"
                   f" | observada em {event['observed_at']}")
    width = max(len(r["label"]) for r in table["rows"]) + 2
    typer.echo(" " * width + "".join(f"{p['label']:>14}" for p in table["periods"]))
    for r in table["rows"]:
        typer.echo(f"{r['label']:<{width}}" + "".join(f"{c['text']:>14}" for c in r["cells"]))
    typer.echo("Legenda: n/d = dado ausente; amb. = dado ambíguo na fonte; n.s. = não significativo (denominador ≤ 0).")
    for note in table["notes"]:
        typer.echo(f"  {note}")


@app.command("validate")
@friendly
def validate_cmd(ctx: typer.Context, cvm_code: str = typer.Option(None, "--cvm-code"),
                 as_json: bool = typer.Option(False, "--json")):
    """Verificações de qualidade que não passaram (alertas; os dados nunca são corrigidos automaticamente)."""
    with Session(open_db(_settings(ctx).db_path)) as s:
        rows = quality_rows(s, cvm_code)
    if as_json:
        _dump(rows)
        return
    if not rows:
        typer.echo("Nenhum alerta de qualidade.")
    for r in rows:
        when = r["period_end"] or "-"
        typer.echo(f"CVM {r['cvm_code']} | {when} | {r['severity']:<7} | {r['rule_code']}: {r['message']}")


@app.command("status")
@friendly
def status_cmd(ctx: typer.Context, as_json: bool = typer.Option(False, "--json")):
    """Mostra catálogo, watchlist, documentos importados e últimas sincronizações."""
    data = collect(_settings(ctx))
    if as_json:
        _dump(data)
        return
    cat = data["catalog"]
    typer.echo(f"Banco: {data['db_path']} (revisão {data['schema_revision']})")
    typer.echo(f"Catálogo CVM: {cat['companies']} companhias {cat['by_status']} | cadastro de {cat['snapshot_at']}")
    typer.echo(f"Totais: {data['totals']['documents']} documentos, {data['totals']['raw_facts']} linhas brutas")
    if data["unverified_lots"]:
        typer.echo(f"Proveniência: lotes com verificação pendente: {data['unverified_lots']}.")
        for lot in data["pending_lineage"]:
            codes = ", ".join(lot["pending_cvm_codes"]) or "cobertura histórica desconhecida"
            typer.echo(f"  {lot['file_name']} ({lot['sha256'][:12]}) | CVM a verificar: {codes}")
    typer.echo("Watchlist:" if data["watchlist"] else "Watchlist vazia.")
    for c in data["watchlist"]:
        sync_note = "" if c["synced"] else " | fora da sincronização (D6: use --allow-inactive)"
        typer.echo(f"  CVM {c['cvm_code']} {c['name']} | situação: {c['status_text']}{sync_note}")
        if not c["documents"]:
            typer.echo("    nenhum documento importado ainda")
        for d in c["documents"]:
            pending = f" | {d['unconfirmed_in_cvm_index']} sem confirmação no índice" if d["unconfirmed_in_cvm_index"] else ""
            typer.echo(f"    {d['kind']}: {d['documents']} documentos de {d['first']} a {d['last']} | "
                       f"versão máxima {d['max_version']} | {d['raw_facts']} linhas{pending}")
    if data["last_runs"]:
        typer.echo("Últimas sincronizações:")
        for r in data["last_runs"]:
            err = f" | {r['error_summary']}" if r["error_summary"] else ""
            typer.echo(f"  #{r['id']} {r['started_at']} {r['status']} | {r['files_changed']} processados, "
                       f"{r['files_skipped']} sem mudança | +{r['documents_inserted']} docs, "
                       f"+{r['raw_rows_inserted']} linhas{err}")



def _author(author: str | None) -> str:
    return (author or os.environ.get("CREDITRADAR_ANALYST") or "").strip()


@override_app.command("add")
@friendly
def override_add(
    ctx: typer.Context,
    cvm_code: str = typer.Option(..., "--cvm-code"),
    key: str = typer.Option(..., "--key", help="Chave normalizada, ex.: emprestimos_lp, capex, da_dva."),
    period: str = typer.Option(..., "--period", help="Q (fluxo do trimestre) ou BP (saldo no fim do período)."),
    end: str = typer.Option(..., "--end", help="Fim do período, AAAA-MM-DD."),
    value: str = typer.Option(..., "--value", help="Novo valor em R$ milhões, formato 1.234,5."),
    reason: str = typer.Option(..., "--reason", help="Fonte e motivo (obrigatório)."),
    author: str = typer.Option(None, "--author", help="Padrão: CREDITRADAR_ANALYST."),
    source: str = typer.Option(None, "--source", help="Referência, ex.: nota 15 do ITR 3T25."),
):
    """Registra um ajuste e recalcula os indicadores. O dado da CVM é preservado."""
    try:
        end_date = date.fromisoformat(end)
    except ValueError as exc:
        raise UserError(f"Data inválida: {end!r}. Use AAAA-MM-DD.") from exc
    new_value = ovr.parse_br_decimal(value) * 1000
    with Session(open_db(_settings(ctx).db_path)) as s, s.begin():
        o = ovr.create_override(s, cvm_code=cvm_code, period_type=period.upper(), period_end=end_date, key=key,
                                new_value=new_value, reason=reason, author=_author(author), source_reference=source)
        oid, orig = o.id, o.original_value
    shown = "sem valor" if orig is None else f"R$ {format_value(orig, 'R$ mil', 'reported')} mi"
    new_text = format_value(new_value, "R$ mil", "override")
    typer.echo(f"Ajuste #{oid} registrado: {key} em {end} passa de {shown} (CVM) para R$ {new_text} mi. "
               "Indicadores recalculados.")


@override_app.command("list")
@friendly
def override_list(ctx: typer.Context, cvm_code: str = typer.Option(None, "--cvm-code"),
                  as_json: bool = typer.Option(False, "--json")):
    """Histórico completo de ajustes e reversões."""
    with Session(open_db(_settings(ctx).db_path)) as s:
        rows = ovr.history(s, cvm_code)
    if as_json:
        _dump(rows)
        return
    if not rows:
        typer.echo("Nenhum ajuste registrado.")
    for r in rows:
        state = "ativo" if r["active"] else f"revertido em {r['reverted_at']} por {r['reverted_by']}: {r['revert_reason']}"
        base = {"con": "consolidada", "ind": "individual"}.get(r["scope"], "pendente de reconciliação")
        typer.echo(f"#{r['id']} CVM {r['cvm_code']} {r['period_type']} {r['period_end']} {r['label']}: "
                   f"{r['original_value'] or r['original_status']} -> {r['new_value']} (R$ mil) | {r['author']} em "
                   f"{r['created_at']} | {r['reason']} | base {base} | {state}")


@override_app.command("revert")
@friendly
def override_revert(ctx: typer.Context, override_id: int = typer.Option(..., "--id"),
                    reason: str = typer.Option(..., "--reason"), author: str = typer.Option(None, "--author")):
    """Reverte um ajuste com um novo evento; o ajuste original continua no histórico."""
    with Session(open_db(_settings(ctx).db_path)) as s, s.begin():
        ovr.revert_override(s, override_id, reason=reason, author=_author(author))
    typer.echo(f"Ajuste #{override_id} revertido. Indicadores recalculados com o valor da CVM.")


def _refuse_database_target(path: Path, db_path: Path) -> None:
    """Recusa exportar sobre o próprio banco (mesmo por outro caminho) ou sobre qualquer arquivo SQLite (#026, P1.2)."""
    target, db = Path(path).resolve(), Path(db_path).resolve()
    same = target == db or (target.exists() and db.exists() and os.path.samefile(target, db))
    if same:
        raise UserError(f"O destino {path} é o próprio banco. Escolha outro arquivo para o CSV.")
    if target.is_file():
        with open(target, "rb") as fh:
            if fh.read(16) == b"SQLite format 3\x00":
                raise UserError(f"O destino {path} é um banco SQLite. Escolha outro arquivo para o CSV.")


@app.command("export")
@friendly
def export_cmd(
    ctx: typer.Context,
    cvm_code: str = typer.Option(..., "--cvm-code"),
    fmt: str = typer.Option("csv", "--format", help="Por enquanto, apenas csv."),
    decimal_mark: str = typer.Option(DEFAULT_DECIMAL, "--decimal", help="Separador decimal do CSV: ',' ou '.'."),
    period: str = typer.Option(None, "--period", help="Q, LTM ou Y. Padrão: todos."),
    output: Path = typer.Option(None, "--output", help="Padrão: exports/creditradar_<código>.csv"),
):
    """Exporta os indicadores em CSV (UTF-8, valores monetários em R$ mil)."""
    if fmt.lower() != "csv":
        raise UserError("Formato não suportado. Use --format csv.")
    if decimal_mark not in DELIMITERS:
        raise UserError("Use --decimal ',' ou --decimal '.'.")
    with Session(open_db(_settings(ctx).db_path)) as s:
        rows = export_rows(s, cvm_code, period.upper() if period else None)
    if not rows:
        raise UserError("Sem indicadores para exportar. Rode creditradar sync ou rebuild.")
    suffix = "_" + period.upper() if period else ""
    path = output or Path("exports") / f"creditradar_{rows[0]['cvm_code']}{suffix}.csv"
    _refuse_database_target(path, _settings(ctx).db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(csv_bytes(EXPORT_COLUMNS, rows, decimal_mark))
    typer.echo(f"{len(rows)} linhas exportadas para {path}.")


@app.command("serve")
@friendly
def serve_cmd(ctx: typer.Context, port: int = typer.Option(8501, "--port"),
              no_browser: bool = typer.Option(False, "--no-browser", help="Não abre o navegador.")):
    """Abre o painel no navegador (Streamlit). Encerre com Ctrl+C."""
    settings = _settings(ctx)
    open_db(settings.db_path)  # falha cedo, com mensagem clara, se o banco não existir
    app_path = Path(__file__).resolve().parent / "ui" / "app.py"
    env = {**os.environ, "CREDITRADAR_DB": str(Path(settings.db_path).resolve())}
    url = f"http://localhost:{port}"
    typer.echo(f"Painel em {url} (banco {settings.db_path}). Ctrl+C para encerrar.")
    # headless evita a pergunta de e-mail do primeiro uso do Streamlit; o navegador é aberto aqui.
    # O tema fica em ui/.streamlit/config.toml, lido a partir da pasta do app.
    proc = subprocess.Popen([sys.executable, "-m", "streamlit", "run", str(app_path), "--server.port", str(port),
                             "--server.headless", "true", "--server.address", "localhost", "--browser.gatherUsageStats", "false"],
                            env=env, cwd=app_path.parent)
    if not no_browser:
        threading.Timer(3, webbrowser.open, args=(url,)).start()
    try:
        code = proc.wait()
    except KeyboardInterrupt:
        proc.terminate()
        code = proc.wait()
    raise typer.Exit(code)
