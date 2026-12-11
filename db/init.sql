-- ============================================================================
-- 1. USUARIOS Y ROLES DEL SISTEMA
-- ============================================================================
CREATE TABLE usuarios (
    id_usuario SERIAL PRIMARY KEY,
    nombre_completo VARCHAR(120) NOT NULL,
    usuario_login VARCHAR(50) NOT NULL UNIQUE,
    password_hash VARCHAR(255) NOT NULL,
    rol VARCHAR(20) NOT NULL CHECK (rol IN ('Operador', 'Supervisor', 'Administrador')),
    activo BOOLEAN NOT NULL DEFAULT TRUE,
    creado_en TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Usuario administrador por defecto (clave: admin2026 -> hash SHA256 con salt en backend o inicialización)
INSERT INTO usuarios (nombre_completo, usuario_login, password_hash, rol)
VALUES ('Administrador General', 'admin', 'pbkdf2:sha256:260000$sial2026$4b8c3f9a7c2d1e0f5a6b8c9d0e1f2a3b4c5d6e7f8a9b0c1d2e3f4a5b6c7d8e9f', 'Administrador');

-- ============================================================================
-- 2. LOTES DE LIQUIDACIÓN SIAL (CORTES DÍA 08, DÍA 15 Y DÍA 26)
-- ============================================================================
CREATE TABLE lotes_liquidacion (
    id_lote SERIAL PRIMARY KEY,
    periodo VARCHAR(7) NOT NULL,
    tipo_corte VARCHAR(10) NOT NULL CHECK (tipo_corte IN ('DIA_08', 'DIA_15', 'DIA_26')),
    nombre_archivo VARCHAR(255) NOT NULL,
    total_filas INT NOT NULL DEFAULT 0,
    id_usuario_carga INT NOT NULL REFERENCES usuarios(id_usuario),
    fecha_carga TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_periodo_corte UNIQUE (periodo, tipo_corte)
);

-- ============================================================================
-- 3. INCIDENCIAS LIMPIAS SIAL (22 COLUMNAS DEL MODELO LIMPIO + CONTROL ONLINE)
-- ============================================================================
CREATE TABLE incidencias_sial (
    id_registro BIGSERIAL PRIMARY KEY,
    id_lote INT NOT NULL REFERENCES lotes_liquidacion(id_lote) ON DELETE CASCADE,
    
    id_rh VARCHAR(20) NOT NULL,
    rol INT NOT NULL,
    cr INT NOT NULL,
    cuil VARCHAR(15) NOT NULL,
    nombre VARCHAR(150) NOT NULL,
    id_sinonimo BIGINT NOT NULL,
    concepto_nomina VARCHAR(80) NOT NULL,
    valor NUMERIC(18, 4) NOT NULL,
    nombre_prioridad VARCHAR(50),
    mes_imputacion DATE NOT NULL,
    mes_pago DATE NOT NULL,
    id_doc_respaldatoria VARCHAR(100),
    id_usuario_aplicacion VARCHAR(30),
    nombre_usuario_aplicacion VARCHAR(150),
    ultima_actualizacion TIMESTAMP,
    codigo_cargo VARCHAR(30),
    horas_del_rol INT,
    id_rol_aplicacion VARCHAR(50),
    id_unidad_org BIGINT,
    unidad_org VARCHAR(200),
    id_motivo_cambio VARCHAR(30),
    comentario TEXT,

    formulario_control VARCHAR(20) CHECK (formulario_control IN ('Salida', 'Planta', 'Báscula')),
    estado_revision VARCHAR(20) NOT NULL DEFAULT 'Pendiente'
        CHECK (estado_revision IN ('Pendiente', 'Verificado', 'Observado')),
    id_usuario_revision INT REFERENCES usuarios(id_usuario),
    fecha_revision TIMESTAMP
);

CREATE INDEX idx_sial_lote ON incidencias_sial(id_lote);
CREATE INDEX idx_sial_cuil ON incidencias_sial(cuil);
CREATE INDEX idx_sial_id_rh ON incidencias_sial(id_rh);
CREATE INDEX idx_sial_concepto ON incidencias_sial(concepto_nomina);
CREATE INDEX idx_sial_doc_resp ON incidencias_sial(id_doc_respaldatoria);
CREATE INDEX idx_sial_cruce_compuesto ON incidencias_sial(id_lote, cuil, concepto_nomina);

-- ============================================================================
-- 4. RESPALDO DE EXPEDIENTES ELECTRÓNICOS (SALUD 3 COL Y ADMIN 5 COL)
-- ============================================================================
CREATE TABLE expedientes_respaldo (
    id_respaldo BIGSERIAL PRIMARY KEY,
    periodo VARCHAR(7) NOT NULL,
    tipo_formato VARCHAR(15) NOT NULL CHECK (tipo_formato IN ('SALUD_3COL', 'ADMIN_5COL')),
    numero_expediente VARCHAR(100) NOT NULL,
    codigo_reparticion VARCHAR(30),
    nombre_reparticion VARCHAR(200),
    
    cuil VARCHAR(15) NOT NULL,
    id_rh_exp VARCHAR(20),
    rol_exp INT,
    apellido_nombre VARCHAR(150) NOT NULL,
    concepto_nomina VARCHAR(80) DEFAULT 'CAR_U_TAREA_NOC',
    valor_autorizado NUMERIC(18, 4) NOT NULL,
    
    id_usuario_carga INT NOT NULL REFERENCES usuarios(id_usuario),
    fecha_carga TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX idx_resp_exp_num ON expedientes_respaldo(numero_expediente);
CREATE INDEX idx_resp_periodo_cuil ON expedientes_respaldo(periodo, cuil);

-- ============================================================================
-- 5. VISTA DE CRUCE BIDIRECCIONAL COMPLETO
-- ============================================================================
CREATE OR REPLACE VIEW vw_cruce_bidireccional AS
SELECT 
    COALESCE(l.periodo, e.periodo) AS periodo,
    l.tipo_corte,
    COALESCE(s.id_doc_respaldatoria, e.numero_expediente) AS expediente_sial,
    e.numero_expediente AS expediente_respaldo,
    COALESCE(s.cuil, e.cuil) AS cuil,
    COALESCE(s.nombre, e.apellido_nombre) AS nombre,
    COALESCE(s.id_rh, e.id_rh_exp) AS id_rh,
    COALESCE(s.rol, e.rol_exp) AS rol,
    COALESCE(s.concepto_nomina, e.concepto_nomina) AS concepto_nomina,
    s.valor AS valor_sial,
    e.valor_autorizado AS valor_expediente,
    (COALESCE(s.valor, 0) - COALESCE(e.valor_autorizado, 0)) AS diferencia,
    e.tipo_formato AS formato_respaldatoria,
    s.formulario_control,
    s.estado_revision,
    s.comentario,
    CASE 
        WHEN s.id_registro IS NULL THEN 'EN EXPEDIENTE / FALTA EN SIAL'
        WHEN e.id_respaldo IS NULL THEN 'EN SIAL / FALTA EN EXPEDIENTE'
        WHEN s.valor = e.valor_autorizado THEN 'COINCIDE EXACTO'
        ELSE 'DIFERENCIA DE VALOR'
    END AS estado_cruce
FROM incidencias_sial s
JOIN lotes_liquidacion l ON s.id_lote = l.id_lote
FULL OUTER JOIN expedientes_respaldo e 
    ON l.periodo = e.periodo 
    AND s.cuil = e.cuil
    AND (
        s.id_doc_respaldatoria = e.numero_expediente
        OR REPLACE(COALESCE(s.id_doc_respaldatoria, ''), '/', '-') LIKE '%' || SPLIT_PART(e.numero_expediente, '-', 3) || '%'
    );

-- ============================================================================
-- 6. LISTA NEGRA DE USUARIOS DE APLICACIÓN (AJENOS AL ENTORNO DE TRABAJO)
-- ============================================================================
CREATE TABLE usuarios_excluidos_sial (
    id_exclusion SERIAL PRIMARY KEY,
    nombre_usuario_aplicacion VARCHAR(150) NOT NULL UNIQUE,
    motivo VARCHAR(150) DEFAULT 'Ajeno al entorno de trabajo',
    activo BOOLEAN NOT NULL DEFAULT TRUE,
    creado_en TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

INSERT INTO usuarios_excluidos_sial (nombre_usuario_aplicacion) VALUES
('ALBORNOZ, CAROLINA ELIZABETH'),
('ALONSO, ALEJANDRA BEATRIZ'),
('BENITES REBAZA, YENY YULISA'),
('BIANCHI, IVANA CINTIA'),
('BRUNO SEBASTIAN BERESI'),
('BURRONE, FERNANDA'),
('CAMPOS, ALEJANDRA EVA'),
('CASTAGNOLA, SANTIAGO MARTIN'),
('CIVIELLO, MARIELA'),
('DIAZ, NOELIA'),
('DURICA, MARCELA ANDREA'),
('ELIZALDE, LAURA'),
('EMMANUELLI KAHALE, GISELA ASTRID'),
('FERNANDEZ LEON, MARIANGELES'),
('FERNANDEZ, DIANA'),
('GALVAN, CINTIA NATALIA'),
('GARCIA, NATALIA LORENA'),
('GIAMBRUNI, LEANDRO GERMAN'),
('JAIMEZ, SILVANA VICTORIA'),
('LAIME, DEBORAH'),
('LAINO, LAURA SILVINA'),
('LEALI, LAURA LORENA'),
('LOSADA, CANDELA'),
('LUQUE, VIRGINIA EMA'),
('MARIA LAURA MARANO'),
('MATHIAS, RAQUEL ARACELI'),
('MEDINA, ROMINA ISABEL'),
('MIGUEL, EDUARDO ADRIAN'),
('MOYANO, ANDREA ELIZABETH'),
('MUÑOZ, GASTON EZEQUIEL'),
('MU?OZ, GASTON EZEQUIEL'),
('NANCY SANCHEZ'),
('NOGUEIRA, MARIANA'),
('NOLI GUILLE, FELIPE CARLOS'),
('PAIZ, WANDA'),
('PAJON, MARIA VANESSA DE L'),
('PEREZ CORBALAN, GISELLA'),
('PILUSO, MARIA BELEN'),
('PINTOS, PATRICIA SOLEDAD'),
('RISS, ROLANDO MARTIN'),
('ROBERTO CALCAGNO'),
('RODRIGUEZ, SOLEDAD MARIA'),
('ROMERO, ALICIA AIDA'),
('SAFFORES, CYNTHIA ALEJANDRA'),
('SAINATO YUR, NURIA JIMENA'),
('SALVIDE, EVA CLARA'),
('SEBASTIAN FIORELLI'),
('SONIA APARICIO'),
('SOTTILE, ANDREA YANINA'),
('SPOSITO, NICOLAS RODRIGO'),
('TURANO, ALEJANDRO GABRIEL'),
('VECCHIARELLI, MARIA ANTONELLA'),
('VICTORIA GARCIA'),
('VIVONA, DAMIAN ORLANDO'),
('WASYLYSZYN, MARIA XIOMARA'),
('YAMONE, FLAVIA ROMINA')
ON CONFLICT (nombre_usuario_aplicacion) DO NOTHING;