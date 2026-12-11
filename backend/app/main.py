import os
import re
import csv
import hashlib
import secrets
from io import StringIO, BytesIO
from datetime import datetime, timedelta, timezone
from typing import Optional

import jwt
import pandas as pd
import openpyxl
import psycopg2
from psycopg2.extras import RealDictCursor, execute_values
from fastapi import FastAPI, UploadFile, File, Form, Depends, HTTPException, Header, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app.parsers import limpiar_csv_sial, parsear_respaldatoria_excel, COLUMNAS_MODELO_LIMPIO

DATABASE_URL = os.getenv("DATABASE_URL")
if not DATABASE_URL:
    pg_user = os.getenv("POSTGRES_USER", "sial_admin")
    pg_pass = os.getenv("POSTGRES_PASSWORD", "SialControl2026!")
    pg_db = os.getenv("POSTGRES_DB", "sial_control")
    DATABASE_URL = f"postgresql://{pg_user}:{pg_pass}@db:5432/{pg_db}"

JWT_SECRET = os.getenv("JWT_SECRET", "ClaveSecretaSial2026CambiarEnProd")
ACCESS_TOKEN_EXPIRE_HOURS = int(os.getenv("ACCESS_TOKEN_EXPIRE_HOURS", "12"))

app = FastAPI(title="SIAL Control & Cruce de Expedientes API", version="1.4.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def get_conn():
    return psycopg2.connect(DATABASE_URL)


def hash_password(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(8)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 260000).hex()
    return f"pbkdf2:sha256:260000${salt}${dk}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt, _ = stored.split("$")
        return hash_password(password, salt) == stored
    except Exception:
        return False


def validar_complejidad_password(pwd: str):
    if (
        len(pwd) < 10
        or not re.search(r"[A-Z]", pwd)
        or not re.search(r"[a-z]", pwd)
        or not re.search(r"\d", pwd)
    ):
        raise HTTPException(
            status_code=400,
            detail="La contraseña debe tener al menos 10 caracteres, una mayúscula, una minúscula y un número."
        )


def get_current_user(authorization: Optional[str] = Header(None)):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Token requerido")
    token = authorization.split(" ", 1)[1]
    try:
        return jwt.decode(token, JWT_SECRET, algorithms=["HS256"])
    except jwt.PyJWTError:
        raise HTTPException(status_code=401, detail="Token inválido o expirado")


class LoginRequest(BaseModel):
    usuario_login: str
    password: str


class UsuarioCreate(BaseModel):
    nombre_completo: str
    usuario_login: str
    password: str
    rol: str


class PasswordChange(BaseModel):
    password_actual: str
    password_nueva: str


class ExcluidoCreate(BaseModel):
    nombre_usuario_aplicacion: str
    motivo: Optional[str] = "Ajeno al entorno de trabajo"


class IncidenciaUpdate(BaseModel):
    formulario_control: Optional[str] = None
    estado_revision: Optional[str] = None
    comentario: Optional[str] = None


class IncidenciaMasivaUpdate(BaseModel):
    periodo: str
    tipo_corte: Optional[str] = None
    expediente: str
    formulario_control: Optional[str] = None
    estado_revision: Optional[str] = None
    comentario: Optional[str] = None


@app.post("/api/auth/login")
def login(data: LoginRequest):
    with get_conn() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT * FROM usuarios WHERE usuario_login = %s AND activo = TRUE", (data.usuario_login,))
        user = cur.fetchone()
        if not user or not verify_password(data.password, user["password_hash"]):
            raise HTTPException(status_code=401, detail="Usuario o contraseña incorrectos")
        payload = {
            "id_usuario": user["id_usuario"],
            "usuario_login": user["usuario_login"],
            "nombre_completo": user["nombre_completo"],
            "rol": user["rol"],
            "exp": datetime.now(timezone.utc) + timedelta(hours=ACCESS_TOKEN_EXPIRE_HOURS),
        }
        token = jwt.encode(payload, JWT_SECRET, algorithm="HS256")
        return {"access_token": token, "user": payload}


@app.get("/api/usuarios")
def listar_usuarios(user=Depends(get_current_user)):
    with get_conn() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT id_usuario, nombre_completo, usuario_login, rol, activo, creado_en FROM usuarios ORDER BY id_usuario")
        return cur.fetchall()


@app.post("/api/usuarios")
def crear_usuario(nuevo: UsuarioCreate, user=Depends(get_current_user)):
    if user["rol"] != "Administrador":
        raise HTTPException(status_code=403, detail="Solo el Administrador puede crear usuarios")
    validar_complejidad_password(nuevo.password)
    with get_conn() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        try:
            cur.execute(
                "INSERT INTO usuarios (nombre_completo, usuario_login, password_hash, rol) VALUES (%s, %s, %s, %s) RETURNING id_usuario, nombre_completo, usuario_login, rol",
                (nuevo.nombre_completo.strip(), nuevo.usuario_login.strip(), hash_password(nuevo.password), nuevo.rol),
            )
            conn.commit()
            return cur.fetchone()
        except psycopg2.IntegrityError:
            conn.rollback()
            raise HTTPException(status_code=409, detail="Ese usuario de acceso ya existe.")


@app.post("/api/usuarios/cambiar-password")
def cambiar_password(body: PasswordChange, user=Depends(get_current_user)):
    validar_complejidad_password(body.password_nueva)
    with get_conn() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT password_hash FROM usuarios WHERE id_usuario = %s", (user["id_usuario"],))
        row = cur.fetchone()
        if not row or not verify_password(body.password_actual, row["password_hash"]):
            raise HTTPException(status_code=400, detail="La contraseña actual es incorrecta.")
        cur.execute(
            "UPDATE usuarios SET password_hash = %s WHERE id_usuario = %s",
            (hash_password(body.password_nueva), user["id_usuario"])
        )
        conn.commit()
    return {"ok": True, "mensaje": "Contraseña actualizada correctamente."}


@app.get("/api/config/excluidos")
def listar_excluidos(user=Depends(get_current_user)):
    with get_conn() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT * FROM usuarios_excluidos_sial WHERE activo = TRUE ORDER BY nombre_usuario_aplicacion")
        return cur.fetchall()


@app.post("/api/config/excluidos")
def agregar_excluido(item: ExcluidoCreate, user=Depends(get_current_user)):
    with get_conn() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """INSERT INTO usuarios_excluidos_sial (nombre_usuario_aplicacion, motivo)
               VALUES (%s, %s)
               ON CONFLICT (nombre_usuario_aplicacion) DO UPDATE SET activo = TRUE
               RETURNING *""",
            (item.nombre_usuario_aplicacion.strip().upper(), item.motivo),
        )
        conn.commit()
        return cur.fetchone()


@app.delete("/api/config/excluidos/{id_exclusion}")
def eliminar_excluido(id_exclusion: int, user=Depends(get_current_user)):
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM usuarios_excluidos_sial WHERE id_exclusion = %s", (id_exclusion,))
        conn.commit()
        return {"ok": True}


@app.post("/api/sial/upload")
async def subir_csv_sial(
    periodo: str = Form(...),
    tipo_corte: str = Form(...),
    reemplazar_existente: bool = Form(False),
    archivo: UploadFile = File(...),
    user=Depends(get_current_user)
):
    contenido = await archivo.read()

    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT nombre_usuario_aplicacion FROM usuarios_excluidos_sial WHERE activo = TRUE")
        excluidos = [r[0] for r in cur.fetchall()]

    try:
        df, filas_excluidas = limpiar_csv_sial(contenido, excluidos)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Error al procesar el CSV del SIAL: {e}")

    revisiones_previas = {}

    with get_conn() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        if reemplazar_existente:
            cur.execute("""
                SELECT s.id_rh, s.rol, s.cuil, s.id_sinonimo, s.concepto_nomina,
                       TO_CHAR(s.mes_imputacion, 'YYYY-MM-DD') AS mes_imp,
                       COALESCE(s.id_doc_respaldatoria, '') AS doc_resp,
                       s.formulario_control, s.estado_revision, s.comentario,
                       s.id_usuario_revision, s.fecha_revision
                FROM incidencias_sial s
                JOIN lotes_liquidacion l ON s.id_lote = l.id_lote
                WHERE l.periodo = %s AND l.tipo_corte = %s
                  AND (s.formulario_control IS NOT NULL
                       OR s.estado_revision <> 'Pendiente'
                       OR s.id_usuario_revision IS NOT NULL)
            """, (periodo, tipo_corte))
            for prev in cur.fetchall():
                clave = (
                    prev["id_rh"],
                    int(prev["rol"]),
                    prev["cuil"],
                    int(prev["id_sinonimo"]),
                    prev["concepto_nomina"],
                    prev["mes_imp"],
                    prev["doc_resp"],
                )
                revisiones_previas[clave] = prev

            cur.execute("DELETE FROM lotes_liquidacion WHERE periodo = %s AND tipo_corte = %s", (periodo, tipo_corte))

        try:
            cur.execute(
                """INSERT INTO lotes_liquidacion (periodo, tipo_corte, nombre_archivo, total_filas, id_usuario_carga)
                   VALUES (%s, %s, %s, %s, %s) RETURNING id_lote""",
                (periodo, tipo_corte, archivo.filename, len(df), user["id_usuario"])
            )
        except psycopg2.IntegrityError:
            conn.rollback()
            raise HTTPException(status_code=409, detail=f"Ya existe una carga para {periodo} ({tipo_corte}). Marcá 'Actualizar si ya existe carga' para conservar tus revisiones.")

        id_lote = cur.fetchone()["id_lote"]
        revisiones_restauradas = 0

        buf = StringIO()
        writer = csv.writer(buf, delimiter="\t", quoting=csv.QUOTE_MINIMAL)
        for row in df.itertuples(index=False):
            clave = (
                str(row[0]),
                int(row[1]),
                str(row[3]),
                int(row[5]),
                str(row[6]),
                str(row[9]),
                str(row[11] or ""),
            )
            prev = revisiones_previas.get(clave)
            if prev:
                revisiones_restauradas += 1
                form_ctrl = prev["formulario_control"] or "\\N"
                est_rev = prev["estado_revision"] or "Pendiente"
                coment = prev["comentario"] if prev["comentario"] is not None else (row[21] or "")
                usr_rev = prev["id_usuario_revision"] or "\\N"
                fec_rev = prev["fecha_revision"].strftime("%Y-%m-%d %H:%M:%S") if prev["fecha_revision"] else "\\N"
            else:
                form_ctrl = "\\N"
                est_rev = "Pendiente"
                coment = row[21] or ""
                usr_rev = "\\N"
                fec_rev = "\\N"

            writer.writerow([
                id_lote,
                row[0], row[1], row[2], row[3], row[4], row[5],
                row[6], row[7], row[8] or "\\N", row[9], row[10],
                row[11] or "\\N", row[12] or "\\N", row[13] or "\\N",
                row[14] or "\\N", row[15] or "\\N", row[16],
                row[17] or "\\N", row[18], row[19] or "\\N",
                row[20] or "\\N", coment,
                form_ctrl, est_rev, usr_rev, fec_rev
            ])
        buf.seek(0)
        cur.copy_from(
            buf,
            "incidencias_sial",
            sep="\t",
            null="\\N",
            columns=(
                "id_lote", "id_rh", "rol", "cr", "cuil", "nombre", "id_sinonimo",
                "concepto_nomina", "valor", "nombre_prioridad", "mes_imputacion",
                "mes_pago", "id_doc_respaldatoria", "id_usuario_aplicacion",
                "nombre_usuario_aplicacion", "ultima_actualizacion", "codigo_cargo",
                "horas_del_rol", "id_rol_aplicacion", "id_unidad_org", "unidad_org",
                "id_motivo_cambio", "comentario",
                "formulario_control", "estado_revision", "id_usuario_revision", "fecha_revision"
            )
        )
        conn.commit()
    return {
        "mensaje": "Archivo SIAL limpiado e importado correctamente",
        "id_lote": id_lote,
        "filas_importadas": len(df),
        "filas_excluidas": filas_excluidas,
        "revisiones_restauradas": revisiones_restauradas
    }


@app.get("/api/sial/lotes")
def listar_lotes(user=Depends(get_current_user)):
    with get_conn() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("""
            SELECT l.*, u.nombre_completo AS usuario_carga,
                   COUNT(s.id_registro) FILTER (WHERE s.estado_revision = 'Verificado') AS verificados,
                   COUNT(s.id_registro) FILTER (WHERE s.estado_revision = 'Observado') AS observados
            FROM lotes_liquidacion l
            JOIN usuarios u ON l.id_usuario_carga = u.id_usuario
            LEFT JOIN incidencias_sial s ON s.id_lote = l.id_lote
            GROUP BY l.id_lote, u.nombre_completo
            ORDER BY l.periodo DESC, l.tipo_corte DESC
        """)
        return cur.fetchall()


@app.delete("/api/sial/lotes/{id_lote}")
def eliminar_lote(id_lote: int, user=Depends(get_current_user)):
    if user["rol"] not in ("Administrador", "Supervisor"):
        raise HTTPException(status_code=403, detail="Solo Administrador o Supervisor pueden eliminar lotes")
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM lotes_liquidacion WHERE id_lote = %s", (id_lote,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Lote no encontrado")
        conn.commit()
        return {"ok": True}


@app.get("/api/sial/incidencias")
def listar_incidencias(
    periodo: Optional[str] = None,
    tipo_corte: Optional[str] = None,
    cuil: Optional[str] = None,
    expediente: Optional[str] = None,
    concepto: Optional[str] = None,
    formulario_control: Optional[str] = None,
    estado_revision: Optional[str] = None,
    limit: int = Query(100, le=1000),
    offset: int = 0,
    user=Depends(get_current_user)
):
    filtros = ["1=1"]
    params = []
    if periodo:
        filtros.append("l.periodo = %s")
        params.append(periodo)
    if tipo_corte:
        filtros.append("l.tipo_corte = %s")
        params.append(tipo_corte)
    if cuil:
        filtros.append("s.cuil ILIKE %s")
        params.append(f"%{cuil}%")
    if expediente:
        filtros.append("s.id_doc_respaldatoria ILIKE %s")
        params.append(f"%{expediente}%")
    if concepto:
        filtros.append("s.concepto_nomina ILIKE %s")
        params.append(f"%{concepto}%")
    if formulario_control:
        filtros.append("s.formulario_control = %s")
        params.append(formulario_control)
    if estado_revision:
        filtros.append("s.estado_revision = %s")
        params.append(estado_revision)

    where_sql = " AND ".join(filtros)
    with get_conn() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(f"SELECT COUNT(*) AS total FROM incidencias_sial s JOIN lotes_liquidacion l ON s.id_lote = l.id_lote WHERE {where_sql}", params)
        total = cur.fetchone()["total"]

        cur.execute(f"""
            SELECT s.*, l.periodo, l.tipo_corte
            FROM incidencias_sial s
            JOIN lotes_liquidacion l ON s.id_lote = l.id_lote
            WHERE {where_sql}
            ORDER BY s.id_registro ASC
            LIMIT %s OFFSET %s
        """, params + [limit, offset])
        return {"total": total, "items": cur.fetchall()}


@app.patch("/api/sial/incidencias/masivo")
def actualizar_incidencias_masivo(body: IncidenciaMasivaUpdate, user=Depends(get_current_user)):
    exp_limpio = body.expediente.strip()
    if len(exp_limpio) < 4:
        raise HTTPException(status_code=400, detail="Ingresá al menos 4 caracteres del número de expediente o doc. respaldatoria.")

    num_central = exp_limpio.split("-")[2] if "-" in exp_limpio and len(exp_limpio.split("-")) > 2 else exp_limpio

    filtros = [
        "l.periodo = %s",
        "(s.id_doc_respaldatoria ILIKE %s OR REPLACE(COALESCE(s.id_doc_respaldatoria, ''), '/', '-') ILIKE %s)"
    ]
    params = [
        body.formulario_control or None,
        body.estado_revision or None,
        body.comentario if body.comentario not in (None, "") else None,
        user["id_usuario"],
        body.periodo,
        f"%{exp_limpio}%",
        f"%{num_central}%"
    ]

    if body.tipo_corte:
        filtros.append("l.tipo_corte = %s")
        params.append(body.tipo_corte)

    where_sql = " AND ".join(filtros)
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(f"""
            UPDATE incidencias_sial AS s
            SET formulario_control = COALESCE(%s, s.formulario_control),
                estado_revision = COALESCE(%s, s.estado_revision),
                comentario = COALESCE(%s, s.comentario),
                id_usuario_revision = %s,
                fecha_revision = CURRENT_TIMESTAMP
            FROM lotes_liquidacion AS l
            WHERE s.id_lote = l.id_lote AND {where_sql}
        """, params)
        actualizados = cur.rowcount
        conn.commit()

    return {"actualizados": actualizados, "expediente": exp_limpio}


@app.patch("/api/sial/incidencias/{id_registro}")
def actualizar_incidencia(id_registro: int, body: IncidenciaUpdate, user=Depends(get_current_user)):
    with get_conn() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("""
            UPDATE incidencias_sial
            SET formulario_control = COALESCE(%s, formulario_control),
                estado_revision = COALESCE(%s, estado_revision),
                comentario = COALESCE(%s, comentario),
                id_usuario_revision = %s,
                fecha_revision = CURRENT_TIMESTAMP
            WHERE id_registro = %s
            RETURNING *
        """, (body.formulario_control, body.estado_revision, body.comentario, user["id_usuario"], id_registro))
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Registro no encontrado")
        conn.commit()
        return row


@app.get("/api/expedientes")
def listar_expedientes(user=Depends(get_current_user)):
    with get_conn() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("""
            SELECT e.periodo, e.tipo_formato, e.numero_expediente,
                   MAX(e.nombre_reparticion) AS nombre_reparticion,
                   COUNT(*) AS cantidad_agentes,
                   SUM(e.valor_autorizado) AS total_valor,
                   u.nombre_completo AS usuario_carga,
                   MAX(e.fecha_carga) AS fecha_carga
            FROM expedientes_respaldo e
            JOIN usuarios u ON e.id_usuario_carga = u.id_usuario
            GROUP BY e.periodo, e.tipo_formato, e.numero_expediente, u.nombre_completo
            ORDER BY e.periodo DESC, MAX(e.fecha_carga) DESC
        """)
        return cur.fetchall()


@app.delete("/api/expedientes")
def eliminar_expediente(periodo: str, numero_expediente: str, user=Depends(get_current_user)):
    if user["rol"] not in ("Administrador", "Supervisor"):
        raise HTTPException(status_code=403, detail="Solo Administrador o Supervisor pueden eliminar expedientes")
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            "DELETE FROM expedientes_respaldo WHERE periodo = %s AND numero_expediente = %s",
            (periodo, numero_expediente)
        )
        conn.commit()
        return {"ok": True}


@app.post("/api/expedientes/upload")
async def subir_expediente_respaldatoria(
    periodo: str = Form(...),
    numero_expediente: Optional[str] = Form(None),
    archivo: UploadFile = File(...),
    user=Depends(get_current_user)
):
    contenido = await archivo.read()
    try:
        parsed = parsear_respaldatoria_excel(contenido, numero_expediente)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Error al leer el Excel del expediente: {e}")

    if not parsed["registros"]:
        raise HTTPException(status_code=400, detail="No se encontraron filas con CUIL válido en el archivo")

    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            "DELETE FROM expedientes_respaldo WHERE periodo = %s AND numero_expediente = %s",
            (periodo, parsed["numero_expediente"])
        )
        rows = [
            (
                periodo,
                parsed["tipo_formato"],
                parsed["numero_expediente"],
                parsed["codigo_reparticion"],
                parsed["nombre_reparticion"],
                r["cuil"],
                r["id_rh_exp"],
                r["rol_exp"],
                r["apellido_nombre"],
                "CAR_U_TAREA_NOC",
                r["valor_autorizado"],
                user["id_usuario"]
            )
            for r in parsed["registros"]
        ]
        execute_values(
            cur,
            """INSERT INTO expedientes_respaldo (
                periodo, tipo_formato, numero_expediente, codigo_reparticion, nombre_reparticion,
                cuil, id_rh_exp, rol_exp, apellido_nombre, concepto_nomina, valor_autorizado, id_usuario_carga
            ) VALUES %s""",
            rows
        )
        conn.commit()

    return {
        "mensaje": "Expediente cargado correctamente",
        "formato_detectado": parsed["tipo_formato"],
        "numero_expediente": parsed["numero_expediente"],
        "reparticion": parsed["nombre_reparticion"],
        "agentes_cargados": len(rows)
    }


@app.get("/api/cruces")
def consultar_cruces(
    periodo: str,
    expediente: Optional[str] = None,
    estado_cruce: Optional[str] = None,
    user=Depends(get_current_user)
):
    filtros = ["periodo = %s"]
    params = [periodo]
    if expediente:
        filtros.append("(expediente_sial ILIKE %s OR expediente_respaldo ILIKE %s)")
        params.extend([f"%{expediente}%", f"%{expediente}%"])
    if estado_cruce:
        filtros.append("estado_cruce = %s")
        params.append(estado_cruce)

    where_sql = " AND ".join(filtros)
    with get_conn() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(f"SELECT * FROM vw_cruce_bidireccional WHERE {where_sql} ORDER BY estado_cruce, cuil", params)
        rows = cur.fetchall()
        resumen = {}
        for r in rows:
            est = r["estado_cruce"]
            resumen[est] = resumen.get(est, 0) + 1
        return {"resumen": resumen, "total": len(rows), "items": rows}


@app.get("/api/exportar/modelo-limpio")
def exportar_modelo_limpio(periodo: str, tipo_corte: str, user=Depends(get_current_user)):
    with get_conn() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("""
            SELECT s.id_rh AS "Id RH", s.rol AS "Rol", s.cr AS "CR", s.cuil AS "CUIL",
                   s.nombre AS "Nombre", s.id_sinonimo AS "ID Sinónimo",
                   s.concepto_nomina AS "Concepto de nÓmina", s.valor AS "Valor",
                   s.nombre_prioridad AS "Nombre prioridad", s.mes_imputacion AS "Mes de Imputación",
                   s.mes_pago AS "Mes de Pago", s.id_doc_respaldatoria AS "ID Doc. respaldatoria",
                   s.id_usuario_aplicacion AS "ID Usuario aplicación",
                   s.nombre_usuario_aplicacion AS "Nombre Usuario aplicación",
                   s.ultima_actualizacion AS "Ultima actualización",
                   s.codigo_cargo AS "Código de Cargo", s.horas_del_rol AS "Horas del Rol",
                   s.id_rol_aplicacion AS "ID Rol aplicación", s.id_unidad_org AS "ID Unidad Org.",
                   s.unidad_org AS "Unidad Org.", s.id_motivo_cambio AS "ID Motivo cambio",
                   s.comentario AS "Comentario", s.formulario_control AS "Punto Control",
                   s.estado_revision AS "Estado Revisión"
            FROM incidencias_sial s
            JOIN lotes_liquidacion l ON s.id_lote = l.id_lote
            WHERE l.periodo = %s AND l.tipo_corte = %s
            ORDER BY s.id_registro
        """, (periodo, tipo_corte))
        rows = cur.fetchall()

    df = pd.DataFrame(rows)
    out = BytesIO()
    with pd.ExcelWriter(out, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name="Hoja1")
    out.seek(0)
    filename = f"SIAL_Limpio_{periodo}_{tipo_corte}.xlsx"
    return StreamingResponse(
        out,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}"}
    )


@app.get("/api/exportar/cruce-excel")
def exportar_cruce_excel(periodo: str, expediente: str, user=Depends(get_current_user)):
    with get_conn() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        num_central = expediente.split("-")[2] if "-" in expediente and len(expediente.split("-")) > 2 else expediente
        cur.execute("""
            SELECT s.cuil, s.nombre, s.id_sinonimo, s.concepto_nomina, s.valor
            FROM incidencias_sial s
            JOIN lotes_liquidacion l ON s.id_lote = l.id_lote
            WHERE l.periodo = %s AND (
                s.id_doc_respaldatoria ILIKE %s OR REPLACE(s.id_doc_respaldatoria, '/', '-') ILIKE %s
            )
            ORDER BY s.cuil
        """, (periodo, f"%{expediente}%", f"%{num_central}%"))
        carga_rows = cur.fetchall()

        cur.execute("""
            SELECT cuil, id_rh_exp, rol_exp, apellido_nombre, valor_autorizado, tipo_formato
            FROM expedientes_respaldo
            WHERE periodo = %s AND numero_expediente ILIKE %s
            ORDER BY apellido_nombre
        """, (periodo, f"%{num_central}%"))
        resp_rows = cur.fetchall()

    wb = openpyxl.Workbook()
    ws_carga = wb.active
    ws_carga.title = "carga"
    ws_carga.append(["CUIL", "Nombre", "ID Sinónimo", "Concepto de nÓmina", "Valor", "resp", "dif"])

    es_salud = resp_rows and resp_rows[0]["tipo_formato"] == "SALUD_3COL"
    rango_vlookup = "respaldatoria!$B:$C,2,0" if es_salud else "respaldatoria!$A:$E,5,0"

    for idx, r in enumerate(carga_rows, start=2):
        ws_carga.append([
            r["cuil"], r["nombre"], r["id_sinonimo"], r["concepto_nomina"], float(r["valor"]),
            f"=VLOOKUP(A{idx},{rango_vlookup})",
            f"=E{idx}-F{idx}"
        ])

    ws_resp = wb.create_sheet("respaldatoria")
    if es_salud:
        ws_resp.append(["Apellido y Nombre", "CUIL", "Valor", "carga", "dif"])
        for idx, r in enumerate(resp_rows, start=2):
            ws_resp.append([
                r["apellido_nombre"], r["cuil"], float(r["valor_autorizado"]),
                f"=VLOOKUP(B{idx},carga!$A:$E,5,0)",
                f"=C{idx}-D{idx}"
            ])
    else:
        ws_resp.append(["CUIT N°", "ID HR", "Rol", "Apellido y Nombre", "CANTIDAD T.NOCT.", "carga", "dif"])
        for idx, r in enumerate(resp_rows, start=2):
            ws_resp.append([
                r["cuil"], r["id_rh_exp"], r["rol_exp"], r["apellido_nombre"], float(r["valor_autorizado"]),
                f"=VLOOKUP(A{idx},carga!$A:$E,5,0)",
                f"=E{idx}-F{idx}"
            ])

    out = BytesIO()
    wb.save(out)
    out.seek(0)
    return StreamingResponse(
        out,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename=Cruce_{expediente}_{periodo}.xlsx"}
    )