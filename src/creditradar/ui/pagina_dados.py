"""Página Dados e qualidade: sincronizações, arquivos da CVM, documentos usados e avisos."""

from html import escape
from pathlib import Path

import streamlit as st

from creditradar.config import Settings
from creditradar.finance.report import quality_rows
from creditradar.status import collect
from creditradar.ui import common, data

RUN_STATUS = {"succeeded": "concluída", "partial": "parcial", "failed": "falhou", "running": "em andamento"}
PARSE_STATUS = {"processed": "processado", "failed": "falhou", "pending": "pendente"}
LINEAGE = {"complete": "completa", "unverified": "pendente", None: ""}

st.title("Dados e qualidade")
info = collect(Settings.from_env())
catalog = info["catalog"]
def n(v: int) -> str:
    return f"{v:,}".replace(",", ".")


st.markdown(f'<p class="cr-sub">Banco local: {escape(Path(info["db_path"]).name)}, esquema {info["schema_revision"]}. '
            f'Cadastro da CVM com '
            f'{n(catalog["companies"])} companhias, lido em {common.br_date(catalog["snapshot_at"])}. '
            f'{n(info["totals"]["documents"])} documentos e {n(info["totals"]["raw_facts"])} linhas brutas guardadas.</p>',
            unsafe_allow_html=True)

st.subheader("Últimas sincronizações")
runs = info["last_runs"]
if not runs:
    st.write("Nenhuma sincronização registrada. Rode `creditradar sync --years 2024:2025`.")
else:
    st.dataframe([{"Execução": r["id"], "Início (UTC)": r["started_at"].replace("T", " "),
                   "Situação": RUN_STATUS.get(r["status"], r["status"]), "Arquivos alterados": r["files_changed"],
                   "Arquivos sem mudança": r["files_skipped"], "Documentos novos": r["documents_inserted"],
                   "Linhas novas": r["raw_rows_inserted"], "Erros": r["error_summary"] or ""} for r in runs],
                 hide_index=True)

st.subheader("Arquivos da CVM")
st.dataframe([{"Conjunto": f["dataset"], "Ano": f["year"] or "", "Baixado em (UTC)": f["downloaded_at"].replace("T", " "),
               "SHA-256": f["sha256"], "Tamanho (KB)": round(f["size_bytes"] / 1024), "ETag": f["etag"] or "",
               "Leitura": PARSE_STATUS.get(f["parse_status"], f["parse_status"]),
               "Linhagem": LINEAGE.get(f["lineage"], f["lineage"]), "Erro": f["error"] or ""}
              for f in info["source_files"]], hide_index=True)
if info["pending_lineage"]:
    st.warning("Lotes com linhagem pendente: " + "; ".join(
        f"{p['file_name']} ({p['sha256'][:12]}), companhias {', '.join(p['pending_cvm_codes']) or 'a confirmar'}"
        for p in info["pending_lineage"]) + ". Rode `creditradar sync` com os anos desses arquivos.")

st.subheader("Watchlist")
st.dataframe([{"CVM": c["cvm_code"], "Companhia": c["name"], "Situação": c["status_text"],
               "Sincronizada": "sim" if c["synced"] else "não (D6)",
               "Documentos": ", ".join(f"{d['kind']} {d['documents']} ({d['first']} a {d['last']})"
                                       for d in c["documents"]) or "nenhum"} for c in info["watchlist"]],
             hide_index=True)

code = common.selected_company()
if code:
    company = common.load("company", code)
    st.subheader("Documentos usados no cálculo")
    st.caption(f"{company['name']}: a versão vigente de cada entrega, confirmada no índice da CVM, e o lote de onde "
               "vêm as linhas.")
    with common.session() as s:
        docs = data.published_documents(s, code)
    if docs:
        st.dataframe([{"Tipo": d["kind"], "Data-base": common.br_date(d["reference_date"]), "Versão": d["version"],
                       "Recebido pela CVM": common.br_date(d["received_at"]), "Arquivo": d["file_name"],
                       "SHA-256": d["sha256"]} for d in docs], hide_index=True)
    else:
        st.write("Nenhum documento vigente para esta companhia.")

st.subheader("Verificações financeiras")
with common.session() as s:
    issues = quality_rows(s)
names = {c["cvm_code"]: c["name"] for c in info["watchlist"]}
if not issues:
    st.write("Nenhum aviso.")
else:
    level = {"warning": "atenção", "error": "erro", "info": "informação"}
    st.dataframe([{"Companhia": names.get(i["cvm_code"], i["cvm_code"]), "Data": common.br_date(i["period_end"]),
                   "Nível": level.get(i["severity"], i["severity"]), "Regra": i["rule_code"], "Mensagem": i["message"]}
                  for i in issues], hide_index=True)
