# SIAL Control & Cruce de Expedientes (Docker)

## Despliegue rápido

1. Descomprimir esta carpeta y abrir una terminal dentro de `sial_control_app/`.
2. Ejecutar:
   ```bash
   docker compose up -d --build
   ```
3. Abrir en el navegador: **http://localhost:3000**
   - **Usuario inicial:** `admin`
   - **Contraseña inicial:** `admin2026`

## Funcionalidades incluidas
- **Ingesta masiva SIAL (.csv):** Limpia automáticamente las 6 columnas innecesarias, permuta `CUIL` y `Nombre` (D ↔ E), elimina el apóstrofe de `Id RH` y carga las 45.000 filas del corte del día 26 en ~1 segundo usando `COPY` en PostgreSQL.
- **Formulario Online:** Permite asignar `Salida`, `Planta` o `Báscula`, cambiar estado (`Pendiente`, `Verificado`, `Observado`) y editar comentarios directamente en la base de datos.
- **Cruce automático Salud (3 col.) y Administrativos (5 col. / Anexo 1):** Detecta automáticamente el formato del Excel subido, extrae el número de expediente y realiza el cruce bidireccional contra el SIAL.
- **Exportación a Excel:** Genera tanto el archivo limpio (`modelo limpio`) como el libro de auditoría con las dos solapas (`carga` y `respaldatoria`) y fórmulas `VLOOKUP` listas para adjuntar.
