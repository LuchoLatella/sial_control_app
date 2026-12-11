import re
import unicodedata
import pandas as pd
import openpyxl
from io import BytesIO

COLUMNAS_MODELO_LIMPIO = [
    "Id RH", "Rol", "CR", "CUIL", "Nombre", "ID Sinónimo",
    "Concepto de nÓmina", "Valor", "Nombre prioridad",
    "Mes de Imputación", "Mes de Pago", "ID Doc. respaldatoria",
    "ID Usuario aplicación", "Nombre Usuario aplicación",
    "Ultima actualización", "Código de Cargo", "Horas del Rol",
    "ID Rol aplicación", "ID Unidad Org.", "Unidad Org.",
    "ID Motivo cambio", "Comentario"
]


def _normalizar_usuario(texto: str) -> str:
    """Normaliza mayúsculas, espacios múltiples y reemplaza Ñ/? para evitar problemas de encoding."""
    t = " ".join(str(texto or "").upper().strip().split())
    t = t.replace("Ñ", "?").replace("Ã‘", "?")
    t = "".join(c for c in unicodedata.normalize("NFD", t) if unicodedata.category(c) != "Mn")
    return t


def limpiar_csv_sial(file_bytes: bytes, usuarios_excluidos: list[str] | None = None) -> tuple[pd.DataFrame, int]:
    """
    Limpia el CSV crudo del SIAL:
      - Salta la fila 1 ("INCIDENCIAS DEL ROL")
      - Une en 'Comentario' cualquier ';' extra dentro del texto
      - Descarta líneas de pie ("Inicio: ...") y filas sin CUIL válido
      - Excluye las filas cargadas por usuarios ajenos al entorno de trabajo
      - Permuta D <-> E (CUIL antes de Nombre) y elimina las 6 columnas innecesarias
    Devuelve: (df_limpio, cantidad_filas_excluidas)
    """
    raw_lines = file_bytes.decode("latin1", errors="replace").splitlines()
    if not raw_lines:
        raise ValueError("El archivo CSV está vacío.")

    start_idx = 1 if "INCIDENCIAS DEL ROL" in raw_lines[0] else 0
    sep = ";" if ";" in raw_lines[start_idx] else ","

    headers = [h.strip() for h in raw_lines[start_idx].split(sep)]
    expected_cols = len(headers)

    cleaned_rows = []
    for line in raw_lines[start_idx + 1:]:
        line_stripped = line.strip()
        if not line_stripped or line_stripped.startswith("Inicio:"):
            continue
        parts = line.split(sep)
        if len(parts) < expected_cols:
            continue
        if len(parts) > expected_cols:
            head = parts[:expected_cols - 1]
            tail = ";".join(parts[expected_cols - 1:]).rstrip(";")
            parts = head + [tail]
        cleaned_rows.append(parts)

    df = pd.DataFrame(cleaned_rows, columns=headers)

    df["Id RH"] = df["Id RH"].fillna("").str.lstrip("'").str.strip()
    df["CUIL"] = df["CUIL"].fillna("").str.strip()
    df = df[df["CUIL"].str.match(r"^\d{2}-\d{8}-\d$", na=False)].copy()

    # Filtrar usuarios de aplicación ajenos al entorno de trabajo
    excluidos_norm = {_normalizar_usuario(u) for u in (usuarios_excluidos or [])}
    filas_excluidas = 0
    if excluidos_norm and "Nombre Usuario aplicación" in df.columns:
        mask_excluir = df["Nombre Usuario aplicación"].apply(_normalizar_usuario).isin(excluidos_norm)
        filas_excluidas = int(mask_excluir.sum())
        df = df[~mask_excluir].copy()

    df["Rol"] = pd.to_numeric(df["Rol"], errors="coerce").fillna(1).astype(int)
    df["CR"] = pd.to_numeric(df["CR"], errors="coerce").fillna(0).astype(int)
    df["ID Sinónimo"] = pd.to_numeric(df["ID Sinónimo"], errors="coerce").fillna(0).astype("int64")
    df["Horas del Rol"] = pd.to_numeric(df["Horas del Rol"], errors="coerce").fillna(0).astype(int)
    df["ID Unidad Org."] = pd.to_numeric(df["ID Unidad Org."], errors="coerce").fillna(0).astype("int64")

    val_str = df["Valor"].fillna("0").str.strip()
    if val_str.str.contains(",").any():
        val_str = val_str.str.replace(".", "", regex=False).str.replace(",", ".", regex=False)
    df["Valor"] = pd.to_numeric(val_str, errors="coerce").fillna(0.0)

    for col_fecha in ["Mes de Imputación", "Mes de Pago"]:
        df[col_fecha] = pd.to_datetime(df[col_fecha], errors="coerce").dt.strftime("%Y-%m-%d")

    df["Ultima actualización"] = pd.to_datetime(df["Ultima actualización"], errors="coerce").dt.strftime("%Y-%m-%d %H:%M:%S")

    if "Comentario" not in df.columns:
        df["Comentario"] = ""
    else:
        df["Comentario"] = df["Comentario"].fillna("").str.strip()

    for col in COLUMNAS_MODELO_LIMPIO:
        if col not in df.columns:
            df[col] = None

    return df[COLUMNAS_MODELO_LIMPIO], filas_excluidas


def parsear_respaldatoria_excel(file_bytes: bytes, expediente_manual: str | None = None) -> dict:
    """
    Detecta automáticamente si el Excel corresponde a:
      - SALUD_3COL (Apellido y Nombre, CUIL, Valor)
      - ADMIN_5COL / Anexo 1 GDE (Cabecera institucional + CUIL, ID HR, Rol, Nombre, Cantidad)
    """
    wb = openpyxl.load_workbook(BytesIO(file_bytes), data_only=True)
    sheet_name = "respaldatoria" if "respaldatoria" in wb.sheetnames else wb.sheetnames[0]
    ws = wb[sheet_name]

    celda_a6 = str(ws["A6"].value or "").strip()
    registros = []

    if "Doc. Respaldatoria" in celda_a6 or "SUPLEMENTO POR TAREA NOCTURNA" in str(ws["D2"].value or ""):
        expediente = (expediente_manual or str(ws["E6"].value or "")).strip() or "SIN_EXPEDIENTE"
        cod_rep = str(ws["E4"].value or "").strip()
        nom_rep = str(ws["E5"].value or "").strip()

        for r in range(8, ws.max_row + 1):
            cuil = str(ws.cell(r, 5).value or "").strip()
            if not re.match(r"^\d{2}-\d{8}-\d$", cuil):
                continue
            registros.append({
                "cuil": cuil,
                "id_rh_exp": str(ws.cell(r, 6).value or "").strip(),
                "rol_exp": int(float(ws.cell(r, 7).value or 1)),
                "apellido_nombre": " ".join(str(ws.cell(r, 8).value or "").split()),
                "valor_autorizado": float(ws.cell(r, 9).value or 0),
            })
        return {
            "tipo_formato": "ADMIN_5COL",
            "numero_expediente": expediente,
            "codigo_reparticion": cod_rep,
            "nombre_reparticion": nom_rep,
            "registros": registros,
        }

    col1_header = str(ws["A1"].value or "").upper()
    if "CUIT" in col1_header or "CUIL" in col1_header:
        for r in range(2, ws.max_row + 1):
            cuil = str(ws.cell(r, 1).value or "").strip()
            if not re.match(r"^\d{2}-\d{8}-\d$", cuil):
                continue
            registros.append({
                "cuil": cuil,
                "id_rh_exp": str(ws.cell(r, 2).value or "").strip(),
                "rol_exp": int(float(ws.cell(r, 3).value or 1)),
                "apellido_nombre": " ".join(str(ws.cell(r, 4).value or "").split()),
                "valor_autorizado": float(ws.cell(r, 5).value or 0),
            })
        return {
            "tipo_formato": "ADMIN_5COL",
            "numero_expediente": (expediente_manual or "SIN_EXPEDIENTE").strip(),
            "codigo_reparticion": None,
            "nombre_reparticion": None,
            "registros": registros,
        }

    for r in range(1, ws.max_row + 1):
        cuil = str(ws.cell(r, 2).value or "").strip()
        if not re.match(r"^\d{2}-\d{8}-\d$", cuil):
            continue
        registros.append({
            "cuil": cuil,
            "id_rh_exp": None,
            "rol_exp": None,
            "apellido_nombre": " ".join(str(ws.cell(r, 1).value or "").split()),
            "valor_autorizado": float(ws.cell(r, 3).value or 0),
        })
    return {
        "tipo_formato": "SALUD_3COL",
        "numero_expediente": (expediente_manual or "SALUD_SIN_EXPEDIENTE").strip(),
        "codigo_reparticion": None,
        "nombre_reparticion": None,
        "registros": registros,
    }