"""Conexão com o SQLite e migrações Alembic embutidas no pacote."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, create_engine, event

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


class UserError(Exception):
    """Erro de uso que a CLI mostra sem traceback."""


def make_engine(db_path: Path) -> Engine:
    # timeout: uma escrita concorrente (ajuste, sync) espera a outra terminar em vez de falhar na hora
    engine = create_engine(f"sqlite:///{Path(db_path).as_posix()}", connect_args={"timeout": 60})

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    return engine


def _alembic_config(engine: Engine) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    # "%" é sintaxe do configparser; caminhos com caracteres especiais viram %XX na URL.
    cfg.set_main_option("sqlalchemy.url", engine.url.render_as_string(hide_password=False).replace("%", "%%"))
    return cfg


def head_revision(engine: Engine) -> str:
    return ScriptDirectory.from_config(_alembic_config(engine)).get_current_head()


def current_revision(engine: Engine) -> str | None:
    with engine.connect() as conn:
        return MigrationContext.configure(conn).get_current_revision()


def init_db(db_path: Path) -> tuple[Engine, str | None, str]:
    """Cria o banco ou aplica migrações pendentes. Idempotente. Devolve (engine, revisão anterior, revisão atual)."""
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    engine = make_engine(db_path)
    before = current_revision(engine)
    cfg = _alembic_config(engine)
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")
        rebuild_all = cfg.attributes.get("rebuild_materialized")
        if rebuild_all or cfg.attributes.get("rebuild_override_companies"):
            from sqlalchemy import select
            from sqlalchemy.orm import Session

            from creditradar.finance.rebuild import rebuild_company
            from creditradar.models import Company, Metric, NormalizedFact, Override

            codes = select(Override.cvm_code)
            if rebuild_all:
                codes = codes.union(select(Metric.cvm_code), select(NormalizedFact.cvm_code))
            with Session(bind=conn) as session, session.begin():
                for company in session.scalars(select(Company).where(Company.cvm_code.in_(codes))).all():
                    rebuild_company(session, company)
    return engine, before, current_revision(engine)


def open_db(db_path: Path) -> Engine:
    """Abre um banco já inicializado e na última migração."""
    if not Path(db_path).exists():
        raise UserError(f"Banco não encontrado em {db_path}. Rode primeiro: creditradar init-db")
    engine = make_engine(db_path)
    if current_revision(engine) != head_revision(engine):
        raise UserError(f"Banco em {db_path} está desatualizado. Rode: creditradar init-db")
    return engine
