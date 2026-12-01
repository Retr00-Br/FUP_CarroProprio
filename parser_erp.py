import csv
import io
import os
import re
import pandas as pd
from config import MODALIDADES_MAP


def normalizar_modalidade(nome) -> str | None:
    if not isinstance(nome, str) or not nome.strip():
        return None
    upper = nome.upper().strip()
    for chave, padrao in MODALIDADES_MAP.items():
        if chave in upper:
            return padrao
    return None


def corrigir_texto(val) -> str:
    if pd.isna(val) or val is None:
        return ""
    texto = str(val).strip()
    if "Ã" in texto:
        try:
            texto = texto.encode("latin1", errors="ignore").decode("utf-8", errors="ignore")
        except Exception:
            pass
    return texto


def _converter_celula_valor(val) -> float:
    if pd.isna(val) or val is None:
        return 0.0
    if isinstance(val, (int, float)):
        return float(val)

    texto = str(val).replace("R$", "").replace("\xa0", "").strip()
    if not texto or texto.lower() in ("nan", "none", "<na>"):
        return 0.0

    if "," in texto:
        texto = texto.replace(".", "").replace(",", ".")
    else:
        partes = texto.split(".")
        if len(partes) > 2 or (len(partes) == 2 and len(partes[1]) == 3):
            texto = "".join(partes)

    try:
        return float(texto)
    except ValueError:
        return 0.0


def parse_valor_br(serie: pd.Series) -> pd.Series:
    return serie.apply(_converter_celula_valor).astype(float)


def _encontrar_coluna_valor(df: pd.DataFrame) -> str | None:
    for col in df.columns:
        limpo = re.sub(r"\s+", " ", str(col)).strip().upper()
        if limpo in ("R$ NF", "R$NF", "VALOR NF", "VLR NF", "VLR. NF", "VALOR"):
            return col
    for col in df.columns:
        limpo = str(col).upper()
        if "R$" in limpo or "VALOR" in limpo or "VLR" in limpo:
            return col
    if len(df.columns) >= 5:
        return df.columns[4]
    return None


def _ler_tabela_bruta(raw_bytes: bytes) -> pd.DataFrame:
    # 1. Tenta leitura como texto/CSV detectando delimitador (;, \t, ,)
    for enc in ("utf-8-sig", "latin1", "cp1252"):
        try:
            amostra = raw_bytes[:4096].decode(enc)
            primeira_linha = amostra.splitlines()[0] if amostra.splitlines() else ""
            if any(sep in primeira_linha for sep in (";", "\t", ",")):
                try:
                    dialeto = csv.Sniffer().sniff(amostra, delimiters=";\t,")
                    separadores = [dialeto.delimiter, ";", "\t", ","]
                except csv.Error:
                    separadores = [";", "\t", ","]

                vistos = set()
                for sep in separadores:
                    if sep in vistos:
                        continue
                    vistos.add(sep)
                    temp = pd.read_csv(
                        io.BytesIO(raw_bytes),
                        sep=sep,
                        encoding=enc,
                        dtype=str,
                        on_bad_lines="skip",
                    )
                    if len(temp.columns) >= 4:
                        return temp
        except Exception:
            continue

    # 2. Fallback para planilhas Excel binárias (.xls / .xlsx)
    return pd.read_excel(io.BytesIO(raw_bytes), dtype=str)


def carregar_extrato_erp(fonte) -> pd.DataFrame:
    """Lê extratos CSV (;, TAB, ,) ou Excel de Carro Próprio e Carro Técnica para o Supabase."""
    if hasattr(fonte, "getvalue"):
        raw_bytes = fonte.getvalue()
    elif isinstance(fonte, (str, os.PathLike)):
        with open(fonte, "rb") as f:
            raw_bytes = f.read()
    else:
        raw_bytes = fonte.read()

    df = _ler_tabela_bruta(raw_bytes)
    df.columns = [re.sub(r"\s+", " ", str(c)).strip() for c in df.columns]

    col_cliente = next((c for c in df.columns if "CLIENTE" in c.upper()), df.columns[0])
    col_nf = next((c for c in df.columns if c.upper() == "NF" or "NOTA" in c.upper()), df.columns[1])
    col_transp = next((c for c in df.columns if "TRANSP" in c.upper()), df.columns[2])
    col_romaneio = next((c for c in df.columns if "ROMANEIO" in c.upper()), None)
    col_valor = _encontrar_coluna_valor(df)

    df[col_cliente] = df[col_cliente].apply(corrigir_texto)
    df[col_transp] = df[col_transp].apply(corrigir_texto)

    df["Modalidade"] = df[col_transp].apply(normalizar_modalidade)
    df = df[df["Modalidade"].notna()].copy()

    if df.empty:
        return pd.DataFrame(columns=["nf", "cliente", "transportadora", "dt_romaneio", "valor_nf"])

    df["NF_LIMPA"] = (
        df[col_nf]
        .fillna("")
        .astype(str)
        .str.replace(r"\.0$", "", regex=True)
        .str.strip()
    )
    df = df[~df["NF_LIMPA"].isin(["", "nan", "None", "<NA>"])].copy()

    df["valor_nf"] = parse_valor_br(df[col_valor]) if col_valor else 0.0

    if col_romaneio:
        dt_rom_raw = pd.to_datetime(
            df[col_romaneio].fillna("").astype(str).str.strip(),
            format="%d/%m/%Y",
            errors="coerce",
        )
        if dt_rom_raw.isna().all():
            dt_rom_raw = pd.to_datetime(df[col_romaneio], dayfirst=True, errors="coerce")
        df["dt_rom_dt"] = dt_rom_raw.where(dt_rom_raw.dt.year >= 2020, pd.NaT)
    else:
        df["dt_rom_dt"] = pd.NaT

    df_agrupado = (
        df.groupby("NF_LIMPA", as_index=False)
        .agg({
            col_cliente: "first",
            "Modalidade": "first",
            "dt_rom_dt": "first",
            "valor_nf": "sum",
        })
    )

    dt_romaneio_iso = [
        d.strftime("%Y-%m-%d") if pd.notna(d) else None
        for d in df_agrupado["dt_rom_dt"]
    ]

    return pd.DataFrame({
        "nf": df_agrupado["NF_LIMPA"].astype(str),
        "cliente": df_agrupado[col_cliente].fillna("").astype(str),
        "transportadora": df_agrupado["Modalidade"].astype(str),
        "dt_romaneio": dt_romaneio_iso,
        "valor_nf": df_agrupado["valor_nf"].round(2).astype(float),
    }).reset_index(drop=True)