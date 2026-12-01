import io
from datetime import date
import pandas as pd
import streamlit as st
from config import aplicar_estilo_higimed, buscar_imagem_corporativa
from parser_erp import carregar_extrato_erp
from database import carregar_dados, aplicar_upsert_dataframe, excluir_nfs_lote
from flow_rules import enriquecer_fluxo_frota, formatar_brl
from ui_operacao import renderizar_aba_operacao
from ui_graficos import renderizar_aba_graficos

st.set_page_config(
    page_title="FUPHigimed | Frota Própria & Técnica",
    page_icon="🚚",
    layout="wide",
    initial_sidebar_state="collapsed",
)
aplicar_estilo_higimed()

logo_path = buscar_imagem_corporativa(["logomaster.webp"], ["logo"])
caminhao_path = buscar_imagem_corporativa(
    ["caminhãomaster.jpg", "caminhaomaster.jpg"], ["caminhao", "caminhão", "truck"]
)

with st.container():
    st.markdown('<div class="banner-institucional">', unsafe_allow_html=True)
    col_logo, col_titulo, col_caminhao = st.columns([1.3, 3.2, 1.5], vertical_alignment="center")

    with col_logo:
        if logo_path:
            st.image(logo_path, use_container_width=True)
        else:
            st.markdown("### MASTER HIGIMED")

    with col_titulo:
        st.markdown(
            """
            <div style="padding-left: 10px;">
                <p class="titulo-sistema">FUPHigimed — Controle de Frota Própria &amp; Técnica</p>
                <p class="subtitulo-sistema">Distribuindo Saúde e Bem Estar · Saídas, Retorno de NF em Mão &amp; Órgãos Públicos</p>
                <span class="badge-transportadoras">Carro Próprio · Carro Técnica · Jundiaí / TJ / TRE</span>
            </div>
            """,
            unsafe_allow_html=True,
        )

    with col_caminhao:
        if caminhao_path:
            st.image(caminhao_path, use_container_width=True)
    st.markdown("</div>", unsafe_allow_html=True)

try:
    df_raw = carregar_dados(apenas_mes_atual=False)
except Exception as exc:
    st.error(f"Falha ao conectar com o Supabase: {exc}")
    st.stop()

df = enriquecer_fluxo_frota(df_raw) if not df_raw.empty else pd.DataFrame()

if not df.empty:
    aba_operacao, aba_graficos = st.tabs(["📋 Operação & Retorno de NFs", "📊 Indicadores da Frota"])

    with aba_operacao:
        renderizar_aba_operacao(df)

    with aba_graficos:
        renderizar_aba_graficos(df)
else:
    st.info("Base Supabase aguardando importação inicial de Carro Próprio e Carro Técnica.")

st.write("")
with st.expander("🔒 Área Restrita — Sincronização ERP, Exportação & Limpeza Mensal (Supabase)", expanded=df_raw.empty):
    senha_configurada = st.secrets.get("ADMIN_PASSWORD", "")
    col_auth1, col_auth2 = st.columns([1.2, 2.5])
    with col_auth1:
        senha_digitada = st.text_input("Chave de Acesso Admin", type="password", key="admin_pwd_input")
    with col_auth2:
        if senha_configurada and senha_digitada == senha_configurada:
            st.markdown("##### 📥 1. Sincronização de Romaneios (ERP → Supabase)")
            arq_memoria = st.file_uploader(
                "Processar extrato em memória (acumula no Supabase sem apagar histórico)",
                type=["xls", "xlsx", "csv", "txt"],
                key="upload_seguro_admin",
            )
            if arq_memoria is not None and st.button(
                "Sincronizar com Supabase", type="primary", use_container_width=True
            ):
                with st.spinner("Sincronizando registros com o Supabase..."):
                    df_novo = carregar_extrato_erp(arq_memoria)
                    novos, att = aplicar_upsert_dataframe(df_novo)
                    soma_lida = formatar_brl(df_novo["valor_nf"].sum())
                st.success(
                    f"Supabase atualizado! {len(df_novo)} NFs ({novos} novas | {att} atualizadas) · "
                    f"Total lido: {soma_lida}"
                )
                st.rerun()

            if not df.empty:
                st.divider()
                st.markdown("##### 🗄️ 2. Arquivamento & Limpeza Mensal do Banco")
                st.caption(
                    "Exporte os registros antigos para arquivo local antes de removê-los do Supabase "
                    "para manter o banco leve."
                )

                mes_atual = date.today().strftime("%Y-%m")
                competencias_disp = sorted(
                    [c for c in df["competencia"].unique() if c != "Sem Data"], reverse=True
                )
                opcoes_arq = ["Todos os Meses Anteriores ao Atual", "Base Completa (Todos os Registros)"] + competencias_disp
                if "Sem Data" in df["competencia"].values:
                    opcoes_arq.append("Sem Data")

                a_c1, a_c2 = st.columns([1.4, 1.6])
                with a_c1:
                    periodo_arq = st.selectbox(
                        "Recorte para Exportar / Arquivar",
                        options=opcoes_arq,
                        index=0,
                        key="admin_periodo_arquivamento",
                    )
                with a_c2:
                    st.write("")
                    proteger_pendentes = st.checkbox(
                        "Manter no banco NFs ainda pendentes (Em Rota / Não Retornou)",
                        value=True,
                        key="admin_proteger_pendentes",
                    )

                if periodo_arq == "Todos os Meses Anteriores ao Atual":
                    df_recorte = df[(df["competencia"] != "Sem Data") & (df["competencia"] < mes_atual)].copy()
                    slug_arquivo = f"anteriores_{mes_atual}"
                elif periodo_arq == "Base Completa (Todos os Registros)":
                    df_recorte = df.copy()
                    slug_arquivo = "base_completa"
                else:
                    df_recorte = df[df["competencia"] == periodo_arq].copy()
                    slug_arquivo = periodo_arq

                if proteger_pendentes:
                    df_alvo_exclusao = df_recorte[df_recorte["nf_na_mao"]].copy()
                else:
                    df_alvo_exclusao = df_recorte.copy()

                st.info(
                    f"**Recorte selecionado:** `{len(df_recorte)}` NF(s) ({formatar_brl(df_recorte['valor_nf'].sum())}) · "
                    f"**Elegíveis para limpeza:** `{len(df_alvo_exclusao)}` NF(s)."
                )

                if not df_recorte.empty:
                    nfs_recorte = set(df_recorte["nf"].astype(str))
                    df_raw_recorte = df_raw[df_raw["nf"].astype(str).isin(nfs_recorte)].copy()

                    buf_xlsx = io.BytesIO()
                    with pd.ExcelWriter(buf_xlsx, engine="openpyxl") as writer:
                        df_recorte.to_excel(writer, index=False, sheet_name="Relatorio_Consolidado")
                        df_raw_recorte.to_excel(writer, index=False, sheet_name="Dados_Brutos_Supabase")

                    csv_bytes = df_raw_recorte.to_csv(index=False, sep=";", encoding="utf-8-sig").encode("utf-8-sig")

                    d_col1, d_col2 = st.columns(2)
                    with d_col1:
                        st.download_button(
                            label=f"📥 1º Passo: Exportar Excel ({len(df_recorte)} NFs)",
                            data=buf_xlsx.getvalue(),
                            file_name=f"Arquivo_FUPHigimed_{slug_arquivo}_{date.today().strftime('%Y%m%d')}.xlsx",
                            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                            use_container_width=True,
                        )
                    with d_col2:
                        st.download_button(
                            label=f"📄 Exportar CSV Bruto ({len(df_recorte)} NFs)",
                            data=csv_bytes,
                            file_name=f"Arquivo_FUPHigimed_{slug_arquivo}_{date.today().strftime('%Y%m%d')}.csv",
                            mime="text/csv",
                            use_container_width=True,
                        )

                    if not df_alvo_exclusao.empty:
                        st.write("")
                        confirma_exclusao = st.checkbox(
                            f"Confirmo que já baixei o arquivo de backup e desejo apagar permanentemente "
                            f"{len(df_alvo_exclusao)} NF(s) do Supabase.",
                            value=False,
                            key="admin_confirma_delete",
                        )
                        if st.button(
                            f"🗑️ 2º Passo: Apagar {len(df_alvo_exclusao)} NF(s) do Supabase",
                            disabled=not confirma_exclusao,
                            use_container_width=True,
                        ):
                            with st.spinner("Removendo registros arquivados do Supabase..."):
                                qtd_apagada = excluir_nfs_lote(df_alvo_exclusao["nf"].tolist())
                            st.success(f"{qtd_apagada} NF(s) removidas do Supabase com sucesso!")
                            st.rerun()
        elif senha_digitada:
            st.error("Chave de acesso inválida.")
        else:
            st.caption("Persistência 100% em nuvem via Supabase (PostgreSQL). Nenhum dado é gravado localmente.")