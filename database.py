import os
from datetime import date, datetime, timezone
import pandas as pd
import streamlit as st
from supabase import Client, create_client
from config import MODALIDADES_OFICIAIS, detectar_jundiai_orgao_publico

TABELA_FUP = "entregas_fup"

COLUNAS_TABELA = [
    "nf",
    "cliente",
    "transportadora",
    "valor_nf",
    "dt_saida",
    "dt_entrega_real",
    "dt_retorno_mao",
    "dt_romaneio",
    "romaneio_preenchido",
    "nf_baixada_sistema",
    "nao_retornou",
    "motivo_nao_retorno",
    "nota_jundiai_orgao",
    "observacao",
    "atualizado_em",
]


@st.cache_resource
def get_supabase() -> Client:
    raw_url = st.secrets.get("SUPABASE_URL") or os.getenv("SUPABASE_URL", "")
    key = (st.secrets.get("SUPABASE_KEY") or os.getenv("SUPABASE_KEY", "")).strip()

    url = raw_url.strip().rstrip("/")
    if "/rest/v1" in url:
        url = url.split("/rest/v1")[0].rstrip("/")

    if not url or not key:
        raise RuntimeError(
            "Credenciais do Supabase ausentes. Configure SUPABASE_URL e SUPABASE_KEY em .streamlit/secrets.toml."
        )
    return create_client(url, key)


def _agora_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _limpar_data(val) -> str | None:
    if val is None or pd.isna(val):
        return None
    if isinstance(val, (date, datetime, pd.Timestamp)):
        return val.strftime("%Y-%m-%d")
    texto = str(val).strip()
    if not texto or texto.lower() in ("none", "nan", "nat", "<na>"):
        return None
    dt = pd.to_datetime(texto, errors="coerce")
    return dt.strftime("%Y-%m-%d") if pd.notna(dt) else None


def _buscar_todas_linhas(select_cols: str = "*", filtrar_modalidades: bool = True) -> list[dict]:
    sb = get_supabase()
    registros: list[dict] = []
    tamanho_pagina = 1000
    inicio = 0

    while True:
        query = sb.table(TABELA_FUP).select(select_cols)
        if filtrar_modalidades:
            query = query.in_("transportadora", MODALIDADES_OFICIAIS)
        resp = query.range(inicio, inicio + tamanho_pagina - 1).execute()
        lote = resp.data or []
        registros.extend(lote)
        if len(lote) < tamanho_pagina:
            break
        inicio += tamanho_pagina

    return registros


def aplicar_upsert_dataframe(df_erp: pd.DataFrame) -> tuple[int, int]:
    """Insere novas NFs e atualiza dados vindos do ERP no Supabase sem apagar o histórico operacional."""
    if df_erp.empty:
        return 0, 0

    sb = get_supabase()
    agora = _agora_iso()

    existentes_raw = _buscar_todas_linhas(
        select_cols="nf,dt_saida,dt_romaneio,valor_nf,romaneio_preenchido,nota_jundiai_orgao",
        filtrar_modalidades=False,
    )
    map_existentes = {str(r["nf"]): r for r in existentes_raw}

    novos_qtd = 0
    atualizados_qtd = 0
    payload_upsert: list[dict] = []

    for _, row in df_erp.iterrows():
        nf = str(row["nf"]).strip()
        cliente = str(row["cliente"] or "").strip()
        transportadora = str(row["transportadora"]).strip()
        dt_rom_erp = _limpar_data(row["dt_romaneio"])
        romaneio_ok = dt_rom_erp is not None
        dt_saida_erp = dt_rom_erp
        valor_nf = float(row["valor_nf"]) if pd.notna(row["valor_nf"]) else 0.0
        is_orgao_auto = detectar_jundiai_orgao_publico(cliente)

        if nf not in map_existentes:
            novos_qtd += 1
            payload_upsert.append({
                "nf": nf,
                "cliente": cliente,
                "transportadora": transportadora,
                "valor_nf": round(valor_nf, 2),
                "dt_saida": dt_saida_erp,
                "dt_entrega_real": None,
                "dt_retorno_mao": None,
                "dt_romaneio": dt_rom_erp,
                "romaneio_preenchido": romaneio_ok,
                "nf_baixada_sistema": False,
                "nao_retornou": False,
                "motivo_nao_retorno": "",
                "nota_jundiai_orgao": is_orgao_auto,
                "observacao": "",
                "atualizado_em": agora,
            })
        else:
            atualizados_qtd += 1
            antigo = map_existentes[nf]
            dt_saida_final = _limpar_data(antigo.get("dt_saida")) or dt_saida_erp
            dt_rom_final = dt_rom_erp or _limpar_data(antigo.get("dt_romaneio"))
            valor_antigo = float(antigo.get("valor_nf") or 0.0)
            valor_final = round(valor_nf, 2) if valor_nf > 0 else round(valor_antigo, 2)

            payload_upsert.append({
                "nf": nf,
                "cliente": cliente,
                "transportadora": transportadora,
                "valor_nf": valor_final,
                "dt_saida": dt_saida_final,
                "dt_romaneio": dt_rom_final,
                "romaneio_preenchido": bool(romaneio_ok or antigo.get("romaneio_preenchido")),
                "nota_jundiai_orgao": bool(is_orgao_auto or antigo.get("nota_jundiai_orgao")),
                "atualizado_em": agora,
            })

    tamanho_lote = 500
    for i in range(0, len(payload_upsert), tamanho_lote):
        bloco = payload_upsert[i : i + tamanho_lote]
        sb.table(TABELA_FUP).upsert(bloco, on_conflict="nf").execute()

    return novos_qtd, atualizados_qtd


def carregar_dados(apenas_mes_atual: bool = False) -> pd.DataFrame:
    registros = _buscar_todas_linhas(select_cols="*", filtrar_modalidades=True)

    if not registros:
        return pd.DataFrame(columns=COLUNAS_TABELA)

    df = pd.DataFrame(registros)
    for col in COLUNAS_TABELA:
        if col not in df.columns:
            df[col] = None

    df["nf"] = df["nf"].astype(str)
    df["valor_nf"] = pd.to_numeric(df["valor_nf"], errors="coerce").fillna(0.0)

    for col_bool in ["romaneio_preenchido", "nf_baixada_sistema", "nao_retornou", "nota_jundiai_orgao"]:
        df[col_bool] = df[col_bool].fillna(False).astype(bool)

    for col_txt in ["cliente", "transportadora", "motivo_nao_retorno", "observacao"]:
        df[col_txt] = df[col_txt].fillna("").astype(str)

    if apenas_mes_atual:
        prefixo_mes = date.today().strftime("%Y-%m")
        rom_str = df["dt_romaneio"].fillna("").astype(str)
        saida_str = df["dt_saida"].fillna("").astype(str)
        mask_mes = (
            rom_str.str.startswith(prefixo_mes)
            | saida_str.str.startswith(prefixo_mes)
            | ((rom_str == "") & (df["valor_nf"] > 0))
        )
        df = df[mask_mes].copy()

    return df.reset_index(drop=True)


def atualizar_registro_individual(
    nf: str,
    dt_saida: str | None,
    dt_entrega_real: str | None,
    dt_retorno_mao: str | None,
    nf_baixada_sistema: bool,
    nao_retornou: bool,
    motivo_nao_retorno: str,
    nota_jundiai_orgao: bool,
    observacao: str,
):
    sb = get_supabase()
    agora = _agora_iso()
    dt_ret_limpa = _limpar_data(dt_retorno_mao)
    baixada = bool(nf_baixada_sistema)

    if dt_ret_limpa or baixada:
        nao_retornou_final = False
        motivo_final = ""
    else:
        nao_retornou_final = bool(nao_retornou)
        motivo_final = (motivo_nao_retorno or "").strip() if nao_retornou_final else ""

    dados = {
        "dt_saida": _limpar_data(dt_saida),
        "dt_entrega_real": _limpar_data(dt_entrega_real),
        "dt_retorno_mao": dt_ret_limpa,
        "nf_baixada_sistema": baixada,
        "nao_retornou": nao_retornou_final,
        "motivo_nao_retorno": motivo_final,
        "nota_jundiai_orgao": bool(nota_jundiai_orgao),
        "observacao": (observacao or "").strip(),
        "atualizado_em": agora,
    }

    sb.table(TABELA_FUP).update(dados).eq("nf", str(nf)).execute()


def registrar_retorno_mao_lote(nfs: list[str], data_retorno: str, baixar_erp: bool = False) -> int:
    if not nfs:
        return 0

    sb = get_supabase()
    agora = _agora_iso()
    nfs_limpas = [str(n).strip() for n in nfs if str(n).strip()]
    data_ret_iso = _limpar_data(data_retorno)

    resp = (
        sb.table(TABELA_FUP)
        .select("nf,dt_entrega_real")
        .in_("nf", nfs_limpas)
        .execute()
    )
    existentes = resp.data or []
    if not existentes:
        return 0

    com_entrega = [r["nf"] for r in existentes if r.get("dt_entrega_real")]
    sem_entrega = [r["nf"] for r in existentes if not r.get("dt_entrega_real")]

    base_update = {
        "dt_retorno_mao": data_ret_iso,
        "nao_retornou": False,
        "motivo_nao_retorno": "",
        "atualizado_em": agora,
    }
    if baixar_erp:
        base_update["nf_baixada_sistema"] = True

    if com_entrega:
        sb.table(TABELA_FUP).update(base_update).in_("nf", com_entrega).execute()
    if sem_entrega:
        dados_sem_entrega = {**base_update, "dt_entrega_real": data_ret_iso}
        sb.table(TABELA_FUP).update(dados_sem_entrega).in_("nf", sem_entrega).execute()

    return len(existentes)


def registrar_nao_retornou_lote(nfs: list[str], motivo: str = "") -> int:
    if not nfs:
        return 0

    sb = get_supabase()
    agora = _agora_iso()
    nfs_limpas = [str(n).strip() for n in nfs if str(n).strip()]
    motivo_limpo = (motivo or "").strip()

    resp = (
        sb.table(TABELA_FUP)
        .select("nf")
        .in_("nf", nfs_limpas)
        .is_("dt_retorno_mao", "null")
        .eq("nf_baixada_sistema", False)
        .execute()
    )
    elegiveis = [r["nf"] for r in (resp.data or [])]
    if not elegiveis:
        return 0

    dados: dict = {
        "nao_retornou": True,
        "atualizado_em": agora,
    }
    if motivo_limpo:
        dados["motivo_nao_retorno"] = motivo_limpo

    sb.table(TABELA_FUP).update(dados).in_("nf", elegiveis).execute()
    return len(elegiveis)


def marcar_jundiai_orgao_lote(nfs: list[str], marcar: bool = True) -> int:
    if not nfs:
        return 0

    sb = get_supabase()
    agora = _agora_iso()
    nfs_limpas = [str(n).strip() for n in nfs if str(n).strip()]

    resp = (
        sb.table(TABELA_FUP)
        .update({
            "nota_jundiai_orgao": bool(marcar),
            "atualizado_em": agora,
        })
        .in_("nf", nfs_limpas)
        .execute()
    )
    return len(resp.data or [])


def salvar_edicoes_lote(df_editado: pd.DataFrame):
    if df_editado.empty:
        return

    sb = get_supabase()
    agora = _agora_iso()

    for _, row in df_editado.iterrows():
        nf = str(row["nf"]).strip()
        dt_ret = _limpar_data(row.get("dt_retorno_mao"))
        baixada = bool(row.get("nf_baixada_sistema", False))
        nao_ret = False if (dt_ret or baixada) else bool(row.get("nao_retornou", False))
        motivo = "" if not nao_ret else str(row.get("motivo_nao_retorno") or "").strip()
        is_orgao = bool(row.get("nota_jundiai_orgao", False))

        dados: dict = {
            "dt_saida": _limpar_data(row.get("dt_saida")),
            "dt_retorno_mao": dt_ret,
            "nf_baixada_sistema": baixada,
            "nao_retornou": nao_ret,
            "motivo_nao_retorno": motivo,
            "nota_jundiai_orgao": is_orgao,
            "observacao": str(row.get("observacao") or "").strip(),
            "atualizado_em": agora,
        }

        if "dt_entrega_real" in df_editado.columns:
            dados["dt_entrega_real"] = _limpar_data(row.get("dt_entrega_real"))

        sb.table(TABELA_FUP).update(dados).eq("nf", nf).execute()

def excluir_nfs_lote(nfs: list[str]) -> int:
    """Remove definitivamente do Supabase uma lista de NFs já arquivadas/exportadas."""
    if not nfs:
        return 0

    sb = get_supabase()
    nfs_limpas = [str(n).strip() for n in nfs if str(n).strip()]
    removidos = 0
    tamanho_lote = 500

    for i in range(0, len(nfs_limpas), tamanho_lote):
        bloco = nfs_limpas[i : i + tamanho_lote]
        resp = sb.table(TABELA_FUP).delete().in_("nf", bloco).execute()
        removidos += len(resp.data or [])

    return removidos