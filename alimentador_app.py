import pandas as pd
import streamlit as st
from config import aplicar_estilo_higimed, buscar_imagem_corporativa
from database import aplicar_upsert_dataframe
from flow_rules import formatar_brl
from parser_erp import carregar_extrato_erp

st.set_page_config(
    page_title="Alimentador CSV | FUPHigimed",
    page_icon="📤",
    layout="wide",
    initial_sidebar_state="collapsed",
)
aplicar_estilo_higimed()

logo_path = buscar_imagem_corporativa(["logomaster.webp"], ["logo"])

with st.container():
    st.markdown('<div class="banner-institucional">', unsafe_allow_html=True)
    col_logo, col_titulo = st.columns([1.2, 4.8], vertical_alignment="center")
    with col_logo:
        if logo_path:
            st.image(logo_path, use_container_width=True)
        else:
            st.markdown("### MASTER HIGIMED")
    with col_titulo:
        st.markdown(
            """
            <div style="padding-left: 10px;">
                <p class="titulo-sistema">Alimentador de Romaneios (CSV → Supabase)</p>
                <p class="subtitulo-sistema">Extração direta em memória de Carro Próprio &amp; Carro Técnica para o banco em nuvem</p>
                <span class="badge-transportadoras">Ingestão Direta · Sem Armazenamento Local</span>
            </div>
            """,
            unsafe_allow_html=True,
        )
    st.markdown("</div>", unsafe_allow_html=True)

senha_configurada = st.secrets.get("ADMIN_PASSWORD", "")
if senha_configurada:
    senha_digitada = st.text_input("Chave de Acesso Admin", type="password", key="feed_admin_pwd")
    if not senha_digitada:
        st.info("Informe a chave de acesso para liberar o envio de arquivos CSV ao Supabase.")
        st.stop()
    if senha_digitada != senha_configurada:
        st.error("Chave de acesso inválida.")
        st.stop()

with st.container(border=True):
    st.markdown("##### 📂 Selecionar Arquivos CSV do ERP")
    arquivos_csv = st.file_uploader(
        "Arraste ou selecione um ou mais arquivos CSV (separados por ;, TAB ou ,)",
        type=["csv", "txt", "xls", "xlsx"],
        accept_multiple_files=True,
        key="uploader_csv_supabase",
    )

if not arquivos_csv:
    st.caption("Aguardando seleção de arquivo(s) CSV para leitura e envio ao Supabase.")
    st.stop()

lista_dfs: list[pd.DataFrame] = []
erros_leitura: list[str] = []

for arq in arquivos_csv:
    try:
        df_parcial = carregar_extrato_erp(arq)
        if not df_parcial.empty:
            df_parcial["arquivo_origem"] = arq.name
            lista_dfs.append(df_parcial)
        else:
            erros_leitura.append(f"`{arq.name}`: nenhuma linha de Carro Próprio ou Carro Técnica encontrada.")
    except Exception as exc:
        erros_leitura.append(f"`{arq.name}`: erro ao ler arquivo ({exc}).")

for aviso in erros_leitura:
    st.warning(aviso)

if not lista_dfs:
    st.error("Nenhum registro válido de Carro Próprio ou Carro Técnica foi extraído dos arquivos enviados.")
    st.stop()

df_bruto_lido = pd.concat(lista_dfs, ignore_index=True)

# Consolida caso a mesma NF apareça em mais de um CSV enviado no mesmo lote
df_consolidado = (
    df_bruto_lido.groupby("nf", as_index=False)
    .agg({
        "cliente": "first",
        "transportadora": "first",
        "dt_romaneio": "first",
        "valor_nf": "sum",
    })
)
df_consolidado["valor_nf"] = df_consolidado["valor_nf"].round(2)

qtd_total = len(df_consolidado)
qtd_proprio = int((df_consolidado["transportadora"] == "Carro Próprio").sum())
qtd_tecnica = int((df_consolidado["transportadora"] == "Carro Técnica").sum())
valor_total = float(df_consolidado["valor_nf"].sum())

c1, c2, c3, c4 = st.columns(4)
c1.metric("NFs Únicas Extraídas", qtd_total)
c2.metric("Carro Próprio", qtd_proprio)
c3.metric("Carro Técnica", qtd_tecnica)
c4.metric("Valor Total (R$ NF)", formatar_brl(valor_total))

st.write("")
with st.expander("👁️ Prévia dos Dados Extraídos antes de Gravar", expanded=True):
    st.dataframe(
        df_consolidado.rename(
            columns={
                "nf": "NF",
                "cliente": "Cliente",
                "transportadora": "Modalidade",
                "dt_romaneio": "Dt. Romaneio",
                "valor_nf": "Valor NF (R$)",
            }
        ),
        use_container_width=True,
        height=320,
        hide_index=True,
    )

st.write("")
if st.button("🚀 Gravar Registros Direto no Supabase", type="primary", use_container_width=True):
    with st.spinner("Enviando registros para o Supabase..."):
        try:
            novos, atualizados = aplicar_upsert_dataframe(df_consolidado)
            st.success(
                f"Carga concluída no Supabase! **{qtd_total} NFs processadas** "
                f"({novos} novas inseridas | {atualizados} existentes atualizadas) · "
                f"Total: {formatar_brl(valor_total)}"
            )
            st.toast("Dados gravados no Supabase com sucesso!", icon="✅")
        except Exception as exc:
            st.error(f"Erro ao gravar no Supabase: {exc}")