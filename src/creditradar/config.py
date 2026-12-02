"""Configuração por variáveis de ambiente ou opções da CLI. Caminhos padrão são relativos ao diretório atual."""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from pathlib import Path

from creditradar import __version__

DEFAULT_DB = Path("data") / "creditradar.db"
DEFAULT_CACHE = Path(".cache") / "cvm"
DEFAULT_CVM_BASE_URL = "https://dados.cvm.gov.br/dados/CIA_ABERTA"


@dataclass(frozen=True)
class Settings:
    db_path: Path
    cache_dir: Path
    cvm_base_url: str = DEFAULT_CVM_BASE_URL
    timeout: float = 120.0
    retries: int = 3
    backoff: float = 2.0
    user_agent: str = f"creditradar/{__version__}"

    @classmethod
    def from_env(cls, db_path: Path | None = None, cache_dir: Path | None = None) -> Settings:
        env = os.environ
        return cls(
            db_path=Path(db_path or env.get("CREDITRADAR_DB") or DEFAULT_DB),
            cache_dir=Path(cache_dir or env.get("CREDITRADAR_CACHE_DIR") or DEFAULT_CACHE),
            cvm_base_url=env.get("CREDITRADAR_CVM_BASE_URL", DEFAULT_CVM_BASE_URL).rstrip("/"),
            timeout=float(env.get("CREDITRADAR_HTTP_TIMEOUT", "120")),
            retries=int(env.get("CREDITRADAR_HTTP_RETRIES", "3")),
            backoff=float(env.get("CREDITRADAR_HTTP_BACKOFF", "2")),
        )

    def with_overrides(self, **changes) -> Settings:
        return replace(self, **changes)
