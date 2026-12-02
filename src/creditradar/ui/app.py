"""Ponto de entrada do painel: `creditradar serve` (ou `streamlit run src/creditradar/ui/app.py`)."""

import streamlit as st

from creditradar.ui import common

st.set_page_config(page_title="Credit Radar", layout="wide", initial_sidebar_state="expanded")
common.inject_css()
common.require_db()

companies = common.load("companies")
with st.sidebar:
    st.markdown("**Credit Radar**  \nDados públicos da CVM")
    if companies:
        codes = [c["cvm_code"] for c in companies]
        labels = {c["cvm_code"]: c["label"] for c in companies}
        if st.session_state.get("empresa") not in codes:
            with_metrics = [c["cvm_code"] for c in companies if c["metrics"]]
            st.session_state["empresa"] = (with_metrics or codes)[0]
        st.selectbox("Companhia", codes, key="empresa", format_func=labels.get,
                     help="Digite parte do nome, do CNPJ ou do código CVM.")
    else:
        st.info("A watchlist está vazia. Para começar com a Motiva, execute na pasta do projeto:")
        st.code("creditradar companies add --cvm-code 18821\ncreditradar sync", language="powershell")

pages = [
    st.Page("pagina_empresa.py", title="Empresa", default=True),
    st.Page("pagina_comparativo.py", title="Comparativo"),
    st.Page("pagina_cenarios.py", title="Cenários"),
    st.Page("pagina_revisoes.py", title="Revisões"),
    st.Page("pagina_dados.py", title="Dados e qualidade"),
]
st.navigation(pages).run()
