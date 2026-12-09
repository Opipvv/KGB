-- 03. Bitácora de accesos, roles personalizados y usuarios sin rol de fábrica
-- Nunca editar una migración ya aplicada: agregar una nueva.

-- 1. Bitácora propia de accesos (login, logout, bloqueo, gestión de usuarios).
--    Separada de registro_auditoria, que queda solo para documentos.
CREATE TABLE IF NOT EXISTS accesos (
    id BIGSERIAL PRIMARY KEY,
    timestamp TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    usuario VARCHAR(50) NOT NULL,
    rol VARCHAR(50),
    accion VARCHAR(40) NOT NULL,
    origen VARCHAR(100),
    motivo TEXT
);
CREATE INDEX IF NOT EXISTS idx_accesos_usuario ON accesos(usuario);
CREATE INDEX IF NOT EXISTS idx_accesos_timestamp ON accesos(timestamp DESC);

-- 2. Matriz rol x permisos editable desde la consola (seed en core/roles.py).
CREATE TABLE IF NOT EXISTS roles_permisos (
    nombre VARCHAR(50) PRIMARY KEY,
    permisos JSONB NOT NULL,
    creado_en TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

-- 3. El rol del usuario deja de estar limitado a los tres de fábrica:
--    el administrador puede crear roles y asignarlos.
ALTER TABLE usuarios DROP CONSTRAINT IF EXISTS usuarios_rol_check;
