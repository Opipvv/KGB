"""Roles y permisos editables por el administrador (matriz rol x permiso).

La matriz vive en PostgreSQL (tabla roles_permisos) con respaldo local en
data/roles.json. Los tres roles de fábrica son la semilla: nunca se borran y,
si la fuente no los tiene, se reponen en cada lectura.
"""
import json
import logging
import os
from typing import Dict, List, Tuple

from core.configuracion import DATA_DIR, escribir_atomico
from core.db import es_postgres_disponible, ejecutar_consulta_df, ejecutar_escritura

logger = logging.getLogger("infra_copilot.roles")

ROLES_PATH = os.path.join(DATA_DIR, "roles.json")

# Claves de permiso consumidas por auth.tiene_permiso() y por las pantallas.
PERMISOS: List[Tuple[str, str]] = [
    ("puede_ver_vault", "Ver bóveda"),
    ("puede_editar_vault", "Editar bóveda"),
    ("puede_ingestar_archivos", "Ingesta de archivos"),
    ("puede_editar_docs", "Editar documentos"),
    ("puede_rollback", "Rollback de versiones"),
    ("puede_ejecutar_sql", "SQL en CMDB"),
    ("puede_ver_auditoria", "Ver auditoría"),
    ("puede_gestionar_usuarios", "Gestionar usuarios y roles"),
]

ROLES_BASE = ("Administrador", "Operador", "Auditor")

ROLES_DEFECTO: Dict[str, dict] = {
    "Administrador": {
        "descripcion": "Acceso total: Consultas al Asistente, Búsqueda DuckDB, Ingesta Batch, Gestión de Bóveda y Auditoría.",
        "puede_ver_vault": True, "puede_editar_vault": True, "puede_ingestar_archivos": True,
        "puede_editar_docs": True, "puede_rollback": True, "puede_ejecutar_sql": True,
        "puede_ver_auditoria": True, "puede_gestionar_usuarios": True,
    },
    "Operador": {
        "descripcion": "Acceso técnico: Consultas al Asistente, Búsqueda DuckDB, Ingesta Batch y edición de documentos.",
        "puede_ver_vault": False, "puede_editar_vault": False, "puede_ingestar_archivos": True,
        "puede_editar_docs": True, "puede_rollback": False, "puede_ejecutar_sql": False,
        "puede_ver_auditoria": False, "puede_gestionar_usuarios": False,
    },
    "Auditor": {
        "descripcion": "Acceso de auditoría: Búsqueda de documentos, visualización de CMDB y verificación de eventos.",
        "puede_ver_vault": False, "puede_editar_vault": False, "puede_ingestar_archivos": False,
        "puede_editar_docs": False, "puede_rollback": False, "puede_ejecutar_sql": False,
        "puede_ver_auditoria": True, "puede_gestionar_usuarios": False,
    },
}


def _normalizar(roles: dict) -> Dict[str, dict]:
    """Completa cada rol con los permisos que falten (False) y descarta basura."""
    salida: Dict[str, dict] = {}
    for nombre, datos in (roles or {}).items():
        if not isinstance(nombre, str) or not nombre.strip() or not isinstance(datos, dict):
            continue
        base = {"descripcion": str(datos.get("descripcion", "")).strip()}
        for clave, _ in PERMISOS:
            base[clave] = bool(datos.get(clave, False))
        salida[nombre.strip()] = base
    return salida


def _semilla() -> Dict[str, dict]:
    return _normalizar(ROLES_DEFECTO)


def _leer_local() -> Dict[str, dict]:
    if not os.path.exists(ROLES_PATH):
        return {}
    try:
        with open(ROLES_PATH, "r", encoding="utf-8") as f:
            datos = json.load(f)
        return _normalizar(datos) if isinstance(datos, dict) else {}
    except Exception:
        logger.warning("roles.json corrupto, se ignoran los roles personalizados.")
        return {}


def obtener_roles() -> Dict[str, dict]:
    """Matriz completa rol -> permisos, con los roles de fábrica siempre presentes."""
    roles = _semilla()

    if es_postgres_disponible():
        try:
            df = ejecutar_consulta_df("SELECT nombre, permisos FROM roles_permisos")
            for _, row in df.iterrows():
                permisos = row["permisos"]
                if isinstance(permisos, str):
                    permisos = json.loads(permisos)
                roles.update(_normalizar({str(row["nombre"]): permisos}))
        except Exception as e:
            logger.error(f"[ROLES] Error leyendo PostgreSQL: {e}")
            roles.update(_leer_local())
    else:
        roles.update(_leer_local())
        # Primera ejecución sin PG: se deja la semilla en disco para editarla.
        if not os.path.exists(ROLES_PATH):
            try:
                escribir_atomico(ROLES_PATH, json.dumps(roles, indent=2, ensure_ascii=False))
            except Exception:
                pass

    return roles


def guardar_roles(roles: dict) -> None:
    """Persiste la matriz completa (alta, edición y borrado de roles)."""
    limpio = _normalizar(roles)
    if not limpio:
        raise ValueError("La matriz de roles no puede quedar vacía.")

    if es_postgres_disponible():
        ok = True
        for nombre, permisos in limpio.items():
            ok = ejecutar_escritura(
                "INSERT INTO roles_permisos (nombre, permisos) VALUES (:n, CAST(:p AS JSONB)) "
                "ON CONFLICT (nombre) DO UPDATE SET permisos = EXCLUDED.permisos",
                {"n": nombre, "p": json.dumps(permisos, ensure_ascii=False)},
            ) and ok
        # Borrados: los roles que ya no están en la matriz (los de fábrica se
        # reponen desde la semilla en obtener_roles, así que su ausencia no pierde nada).
        params = {}
        placeholders = []
        for i, nombre in enumerate(limpio):
            params[f"r{i}"] = nombre
            placeholders.append(f":r{i}")
        ok = ejecutar_escritura(
            "DELETE FROM roles_permisos WHERE nombre NOT IN (" + ", ".join(placeholders) + ")", params
        ) and ok
        if not ok:
            raise RuntimeError("No se pudo guardar la matriz de roles en PostgreSQL.")
    else:
        escribir_atomico(ROLES_PATH, json.dumps(limpio, indent=2, ensure_ascii=False))


def permiso_de_rol(rol: str, permiso_clave: str) -> bool:
    """True si el rol tiene el permiso. Rol desconocido o sin matriz = sin permisos."""
    return bool(obtener_roles().get(rol or "", {}).get(permiso_clave, False))


def roles_en_uso(usuarios: Dict[str, dict]) -> Dict[str, int]:
    """Uso de cada rol entre los usuarios, para impedir borrar un rol asignado."""
    conteo: Dict[str, int] = {}
    for datos in (usuarios or {}).values():
        if isinstance(datos, dict):
            rol = str(datos.get("rol", "")).strip()
            conteo[rol] = conteo.get(rol, 0) + 1
    return conteo


def validar_cambio(roles: dict, en_uso: Dict[str, int]) -> str:
    """Mensaje de error si la matriz propuesta es inválida; cadena vacía si es válida."""
    if not isinstance(roles, dict) or not roles:
        return "La matriz de roles no puede quedar vacía."
    for nombre in roles:
        if not nombre or not nombre.strip():
            return "Hay un rol sin nombre."
        if len(nombre.strip()) > 50:
            return f"El rol '{nombre.strip()[:20]}…' supera los 50 caracteres."
    for base in ROLES_BASE:
        if base not in roles:
            return f"No se puede eliminar el rol de fábrica '{base}'."
    if not roles.get("Administrador", {}).get("puede_gestionar_usuarios"):
        return "El rol Administrador debe conservar el permiso 'Gestionar usuarios y roles'."
    for rol, cuenta in (en_uso or {}).items():
        if cuenta and rol not in roles:
            return f"No se puede eliminar '{rol}': lo usan {cuenta} usuario(s)."
    return ""
