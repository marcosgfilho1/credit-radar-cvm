"""Fixtures com dados SINTÉTICOS no formato dos arquivos da CVM. Nenhum valor aqui é dado real.

Os cabeçalhos seguem os arquivos oficiais observados (`docs/fontes_cvm.md`).
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import httpx
import pytest

from creditradar.config import Settings
from creditradar.db import init_db
from creditradar.sources.cvm import CvmClient

CAD_HEADER = (
    "CNPJ_CIA;DENOM_SOCIAL;DENOM_COMERC;DT_REG;DT_CONST;DT_CANCEL;MOTIVO_CANCEL;SIT;DT_INI_SIT;CD_CVM;SETOR_ATIV;"
    "TP_MERC;CATEG_REG;DT_INI_CATEG;SIT_EMISSOR;DT_INI_SIT_EMISSOR;CONTROLE_ACIONARIO;TP_ENDER;LOGRADOURO;COMPL;"
    "BAIRRO;MUN;UF;PAIS;CEP;DDD_TEL;TEL;DDD_FAX;FAX;EMAIL;TP_RESP;RESP;DT_INI_RESP;LOGRADOURO_RESP;COMPL_RESP;"
    "BAIRRO_RESP;MUN_RESP;UF_RESP;PAIS_RESP;CEP_RESP;DDD_TEL_RESP;TEL_RESP;DDD_FAX_RESP;FAX_RESP;EMAIL_RESP;"
    "CNPJ_AUDITOR;AUDITOR"
).split(";")
DOC_HEADER = "CNPJ_CIA;DT_REFER;VERSAO;DENOM_CIA;CD_CVM;CATEG_DOC;ID_DOC;DT_RECEB;LINK_DOC".split(";")
BP_HEADER = ("CNPJ_CIA;DT_REFER;VERSAO;DENOM_CIA;CD_CVM;GRUPO_DFP;MOEDA;ESCALA_MOEDA;ORDEM_EXERC;DT_FIM_EXERC;"
             "CD_CONTA;DS_CONTA;VL_CONTA;ST_CONTA_FIXA").split(";")
FLOW_HEADER = ("CNPJ_CIA;DT_REFER;VERSAO;DENOM_CIA;CD_CVM;GRUPO_DFP;MOEDA;ESCALA_MOEDA;ORDEM_EXERC;DT_INI_EXERC;"
               "DT_FIM_EXERC;CD_CONTA;DS_CONTA;VL_CONTA;ST_CONTA_FIXA").split(";")

# Empresas sintéticas. A primeira tem CNPJ com zeros à esquerda para testar a preservação.
ALFA = dict(cnpj="00.123.456/0001-91", code="99001", name="ALFA SINTETICA ENERGIA S.A.")
BETA = dict(cnpj="11.222.333/0001-44", code="99002", name="BETA SINTETICA CANCELADA S.A.")
GAMA = dict(cnpj="22.333.444/0001-55", code="99003", name="GAMA SINTETICA BANCO S.A.")
DELTA = dict(cnpj="33.444.555/0001-66", code="99004", name="DELTA SINTETICA SEM SITUACAO S.A.")
OUTRA = dict(cnpj="44.555.666/0001-77", code="99999", name="OUTRA SINTETICA FORA DA WATCHLIST S.A.")


def _csv(header: list[str], rows: list[dict]) -> bytes:
    lines = [";".join(header)] + [";".join(str(r.get(h, "")) for h in header) for r in rows]
    return ("\n".join(lines) + "\n").encode("latin-1")


def cadastro_bytes(extra_rows: list[dict] | None = None, alfa: dict | None = None) -> bytes:
    """Cadastro sintético. `alfa` sobrescreve campos das duas linhas da ALFA (ex.: SIT, CNPJ_CIA)."""
    base = [
        dict(CNPJ_CIA=ALFA["cnpj"], DENOM_SOCIAL=ALFA["name"], DENOM_COMERC="ALFA", DT_REG="2001-01-01", SIT="ATIVO",
             DT_INI_SIT="2001-01-01", CD_CVM=ALFA["code"], SETOR_ATIV="Energia Elétrica", TP_MERC="BOLSA"),
        dict(CNPJ_CIA=ALFA["cnpj"], DENOM_SOCIAL=ALFA["name"], DENOM_COMERC="ALFA", DT_REG="2001-01-01", SIT="ATIVO",
             DT_INI_SIT="2001-01-01", CD_CVM=ALFA["code"], SETOR_ATIV="Energia Elétrica", TP_MERC="BALCÃO ORGANIZADO"),
        dict(CNPJ_CIA=BETA["cnpj"], DENOM_SOCIAL=BETA["name"], DT_REG="2002-01-01", DT_CANCEL="2020-05-01",
             SIT="CANCELADA", DT_INI_SIT="2020-05-01", CD_CVM=BETA["code"], SETOR_ATIV="Comércio"),
        dict(CNPJ_CIA=GAMA["cnpj"], DENOM_SOCIAL=GAMA["name"], DT_REG="2003-01-01", SIT="ATIVO",
             DT_INI_SIT="2003-01-01", CD_CVM=GAMA["code"], SETOR_ATIV="Bancos", TP_MERC="BOLSA"),
        dict(CNPJ_CIA=DELTA["cnpj"], DENOM_SOCIAL=DELTA["name"], DT_REG="2004-01-01", SIT="", DT_INI_SIT="",
             CD_CVM=DELTA["code"], SETOR_ATIV=""),
        dict(CNPJ_CIA=OUTRA["cnpj"], DENOM_SOCIAL=OUTRA["name"], DT_REG="2005-01-01", SIT="ATIVO",
             DT_INI_SIT="2005-01-01", CD_CVM=OUTRA["code"], SETOR_ATIV="Indústria"),
    ]
    for row in base[:2]:
        row.update(alfa or {})
    return _csv(CAD_HEADER, base + (extra_rows or []))


def _fact(company, ref, version, order, start, end, account, desc, value, scale="MIL", currency="REAL"):
    return dict(CNPJ_CIA=company["cnpj"], DT_REFER=ref, VERSAO=version, DENOM_CIA=company["name"],
                CD_CVM="0" + company["code"], GRUPO_DFP="DF Consolidado - Demonstração", MOEDA=currency,
                ESCALA_MOEDA=scale, ORDEM_EXERC=order, DT_INI_EXERC=start, DT_FIM_EXERC=end, CD_CONTA=account,
                DS_CONTA=desc, VL_CONTA=f"{value}.0000000000", ST_CONTA_FIXA="S")


def financial_zip(kind: str, year: int, *, version: int = 1, revenue: int = 1000, index: bool = True,
                  capex: int | None = None, dre_rename: tuple[str, str] | None = None, drop_account: str | None = None) -> bytes:
    """ZIP mínimo com índice, DRE, BPA e DFC consolidados, mais uma empresa fora da watchlist.

    `index=False` deixa o índice só com o cabeçalho; `dre_rename=(antiga, nova)` renomeia uma coluna da DRE.
    """
    prefix = f"{kind.lower()}_cia_aberta"
    refs = [f"{year}-12-31"] if kind == "DFP" else [f"{year}-03-31", f"{year}-06-30"]
    docs, dre, bpa, dfc = [], [], [], []
    for n, ref in enumerate(refs, start=1):
        for company in (ALFA, OUTRA):
            docs.append(dict(CNPJ_CIA=company["cnpj"], DT_REFER=ref, VERSAO=version, DENOM_CIA=company["name"],
                             CD_CVM="0" + company["code"], CATEG_DOC=kind, ID_DOC=f"{n}{version}{company['code']}",
                             DT_RECEB=f"{year + (kind == 'DFP')}-02-10", LINK_DOC="https://exemplo.invalido/doc"))
            dre.append(_fact(company, ref, version, "ÚLTIMO", f"{year}-01-01", ref, "3.01",
                             "Receita de Venda de Bens e/ou Serviços", revenue * n))
            dfc.append(_fact(company, ref, version, "ÚLTIMO", f"{year}-01-01", ref, "6.01",
                             "Caixa Líquido Atividades Operacionais", 300 * n))
            bpa.append({k: v for k, v in _fact(company, ref, version, "ÚLTIMO", "", ref, "1", "Ativo Total",
                                                5000 + n).items() if k != "DT_INI_EXERC"})
        if capex is not None:
            dfc.append(_fact(ALFA, ref, version, "ÚLTIMO", f"{year}-01-01", ref, "6.02.01", "Aquisição de imobilizado", capex))
        if kind == "DFP":
            dre.append(_fact(ALFA, ref, version, "PENÚLTIMO", f"{year - 1}-01-01", f"{year - 1}-12-31", "3.01",
                             "Receita de Venda de Bens e/ou Serviços", 900))
            dre.append(_fact(ALFA, ref, version, "ÚLTIMO", f"{year}-01-01", ref, "3.99",
                             "Linha sintética em unidades", 2500, scale="UNIDADE"))
    if drop_account:  # retira a conta da ALFA, simulando uma republicação com uma linha a menos
        dre = [r for r in dre if not (r["CD_CONTA"] == drop_account and r["CD_CVM"] == "0" + ALFA["code"])]
    dre_header = [dre_rename[1] if h == (dre_rename or ('',))[0] else h for h in FLOW_HEADER]
    members = {
        f"{prefix}_{year}.csv": _csv(DOC_HEADER, docs if index else []),
        f"{prefix}_DRE_con_{year}.csv": _csv(dre_header, [{dre_header[FLOW_HEADER.index(k)]: v for k, v in r.items()}
                                                       for r in dre]),
        f"{prefix}_DFC_MI_con_{year}.csv": _csv(FLOW_HEADER, dfc),
        f"{prefix}_BPA_con_{year}.csv": _csv(BP_HEADER, bpa),
        f"{prefix}_BPA_ind_{year}.csv": _csv(BP_HEADER, []),
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return buffer.getvalue()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(db_path=tmp_path / "db" / "creditradar.db", cache_dir=tmp_path / "cache",
                    cvm_base_url="https://cvm.teste/dados/CIA_ABERTA", retries=1, backoff=0)


@pytest.fixture
def db(settings: Settings) -> Settings:
    init_db(settings.db_path)
    return settings


@pytest.fixture
def files() -> dict[str, bytes]:
    """Conteúdo servido pelo servidor falso, por nome de arquivo."""
    return {
        "cad_cia_aberta.csv": cadastro_bytes(),
        "itr_cia_aberta_2024.zip": financial_zip("ITR", 2024),
        "dfp_cia_aberta_2024.zip": financial_zip("DFP", 2024),
    }


class FakeCvm:
    """Servidor HTTP falso: serve `files`, responde 304 por ETag e permite simular falhas."""

    def __init__(self, files: dict[str, bytes]):
        self.files = files
        self.fail: dict[str, int] = {}
        self.requests: list[tuple[str, dict]] = []

    def etag(self, name: str) -> str:
        return f'"{hash(self.files[name]) & 0xFFFFFFFF:x}"'

    def handler(self, request: httpx.Request) -> httpx.Response:
        name = request.url.path.rsplit("/", 1)[-1]
        self.requests.append((name, dict(request.headers)))
        if name in self.fail:
            return httpx.Response(self.fail[name])
        if name not in self.files:
            return httpx.Response(404)
        etag = self.etag(name)
        if request.headers.get("if-none-match") == etag:
            return httpx.Response(304, headers={"etag": etag})
        return httpx.Response(200, content=self.files[name], headers={"etag": etag})

    def client(self, settings: Settings) -> CvmClient:
        return CvmClient(settings, httpx.Client(transport=httpx.MockTransport(self.handler)))


@pytest.fixture
def fake_cvm(files) -> FakeCvm:
    return FakeCvm(files)


@pytest.fixture
def cached(settings: Settings, files) -> Settings:
    """Cache local preenchido, para o modo offline."""
    settings.cache_dir.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        (settings.cache_dir / name).write_bytes(data)
    return settings
