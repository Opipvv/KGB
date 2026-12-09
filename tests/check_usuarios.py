"""Auto-verificación de usuarios y matriz de roles editables (F1).

Ejecutar:  python tests/check_usuarios.py
"""
import json
import os
import sys
import tempfile
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import core.accesos as acc
import core.auth as auth
import core.roles as roles


def _entorno_local(td: str):
    """Parches: sin PostgreSQL, almacenes y bitácora en el directorio temporal."""
    return (
        mock.patch.object(roles, "ROLES_PATH", os.path.join(td, "roles.json")),
        mock.patch.object(roles, "es_postgres_disponible", lambda: False),
        mock.patch.object(auth, "AUTH_USERS_PATH", os.path.join(td, "users.json")),
        mock.patch.object(auth, "_INTENTOS_FILE_PATH", os.path.join(td, "intentos.json")),
        mock.patch.object(auth, "es_postgres_disponible", lambda: False),
        mock.patch.object(auth, "ES_PRODUCCION", False),
        mock.patch.object(acc, "ACCESOS_JSONL", os.path.join(td, "accesos.jsonl")),
        mock.patch.object(acc, "es_postgres_disponible", lambda: False),
    )


def _aplicar(parches):
    for p in parches:
        p.start()
    auth._cargar_usuarios_por_mtime.clear()
    return parches


def _soltar(parches):
    for p in reversed(parches):
        p.stop()
    auth._cargar_usuarios_por_mtime.clear()


def check_matriz_seed():
    """Los tres roles de fábrica tienen los ocho permisos explícitos (nada de .get implícito)."""
    with tempfile.TemporaryDirectory() as td:
        parches = _aplicar(_entorno_local(td))
        try:
            matriz = roles.obtener_roles()
            assert set(roles.ROLES_BASE) <= set(matriz), "faltan roles de fábrica"
            for nombre in roles.ROLES_BASE:
                for clave, _ in roles.PERMISOS:
                    assert clave in matriz[nombre], f"{nombre} sin {clave}"
            assert matriz["Administrador"]["puede_gestionar_usuarios"], "el admin debe gestionar usuarios"
            assert not matriz["Operador"]["puede_ver_vault"], "el operador no ve la bóveda"
            assert matriz["Auditor"]["puede_ver_auditoria"], "el auditor ve la auditoría"
            assert roles.permiso_de_rol("Operador", "puede_ingestar_archivos") is True
            assert roles.permiso_de_rol("Operador", "puede_ver_vault") is False
            assert roles.permiso_de_rol("RolInventado", "puede_editar_docs") is False, \
                "un rol desconocido no debe heredar permisos"
        finally:
            _soltar(parches)


def check_guardar_y_releer():
    """Guardar la matriz persiste los cambios y mantiene los roles de fábrica."""
    with tempfile.TemporaryDirectory() as td:
        parches = _aplicar(_entorno_local(td))
        try:
            matriz = roles.obtener_roles()
            matriz["Jefe de Planta"] = dict(matriz["Operador"])
            matriz["Jefe de Planta"]["descripcion"] = "Coordinación de planta"
            matriz["Jefe de Planta"]["puede_ver_auditoria"] = True
            matriz["Operador"]["puede_rollback"] = True
            roles.guardar_roles(matriz)

            otra = roles.obtener_roles()
            assert "Jefe de Planta" in otra, "el rol nuevo debe persistir"
            assert otra["Jefe de Planta"]["puede_ver_auditoria"] is True
            assert otra["Operador"]["puede_rollback"] is True, "la edición debe persistir"
            assert set(roles.ROLES_BASE) <= set(otra), "los roles de fábrica no pueden perderse"
            assert os.path.exists(os.path.join(td, "roles.json")), "sin PG debe escribirse el respaldo local"

            # Borrado de un rol personalizado
            del otra["Jefe de Planta"]
            roles.guardar_roles(otra)
            assert "Jefe de Planta" not in roles.obtener_roles()
        finally:
            _soltar(parches)


def check_validaciones():
    """La matriz propuesta no puede dejar la consola sin administradores ni sin roles base."""
    en_uso = {"Administrador": 2, "Operador": 5}
    base = {n: dict(d) for n, d in roles.ROLES_DEFECTO.items()}

    assert roles.validar_cambio(base, en_uso) == "", "la matriz válida no debe dar error"
    assert roles.validar_cambio({}, en_uso), "una matriz vacía debe fallar"
    sin_admin = {k: dict(v) for k, v in base.items()}
    del sin_admin["Administrador"]
    assert "Administrador" in roles.validar_cambio(sin_admin, en_uso)
    sin_operador = {k: dict(v) for k, v in base.items() if k != "Operador"}
    assert "Operador" in roles.validar_cambio(sin_operador, {"Operador": 3}), \
        "no se debe borrar un rol con usuarios"
    sin_permiso = {k: dict(v) for k, v in base.items()}
    sin_permiso["Administrador"]["puede_gestionar_usuarios"] = False
    assert "Gestionar usuarios" in roles.validar_cambio(sin_permiso, en_uso), \
        "el admin no puede quitarse la gestión de usuarios"
    assert roles.validar_cambio({"  ": dict(base["Auditor"])}, en_uso), "un rol sin nombre debe fallar"


def check_alta_de_usuario():
    """El administrador crea un usuario local y ese usuario puede iniciar sesión."""
    with tempfile.TemporaryDirectory() as td:
        parches = _aplicar(_entorno_local(td))
        try:
            assert auth.crear_usuario("juan.perez", "Juan Pérez", "Operador", "clave12345") == ""
            assert auth.crear_usuario("juan.perez", "Otro", "Operador", "clave12345"), \
                "un usuario repetido debe dar error"
            assert auth.crear_usuario("xx", "Nombre", "Operador", "clave12345"), "usuario corto debe fallar"
            assert auth.crear_usuario("otro", "Otro", "Operador", "123"), "contraseña corta debe fallar"
            assert auth.crear_usuario("otro", "Otro", "RolQueNoExiste", "clave12345"), \
                "rol inexistente debe fallar"

            catalogo = {u["username"]: u for u in auth.listar_usuarios()}
            assert "juan.perez" in catalogo, "el alta debe aparecer en el listado"
            assert catalogo["juan.perez"]["rol"] == "Operador"
            assert catalogo["juan.perez"]["activo"] is True
            assert catalogo["juan.perez"]["origen"] == "Archivo local"

            info = auth.verificar_credenciales("juan.perez", "clave12345")
            assert info is not None and info["rol"] == "Operador", "el usuario nuevo debe autenticar"
            assert auth.verificar_credenciales("juan.perez", "clave_mala") is None

            # El evento de alta queda en la bitácora de accesos.
            with open(os.path.join(td, "accesos.jsonl"), encoding="utf-8") as f:
                eventos = [json.loads(l) for l in f if l.strip()]
            assert any(e["accion"] == "USUARIO_ALTA" for e in eventos), "falta el evento de alta"
        finally:
            _soltar(parches)
            auth._INTENTOS_FALLIDOS.clear()


def check_edicion_y_bloqueos():
    """Editar rol/actividad funciona y el último administrador no se puede destruir."""
    with tempfile.TemporaryDirectory() as td:
        parches = _aplicar(_entorno_local(td))
        try:
            assert auth.crear_usuario("admin2", "Admin Alterno", "Administrador", "clave12345") == ""
            assert auth.crear_usuario("op2", "Operador Dos", "Operador", "clave12345") == ""

            assert auth.actualizar_usuario("op2", "Operador Dos", "Auditor", True) == ""
            assert {u["username"]: u for u in auth.listar_usuarios()}["op2"]["rol"] == "Auditor"

            assert auth.actualizar_usuario("op2", "Op", "Auditor", False) == "", \
                "desactivar una cuenta debe funcionar"
            assert auth.verificar_credenciales("op2", "clave12345") is None, \
                "un usuario desactivado no debe entrar"

            # Sin sesión de administrador no hay "yo": el cálculo de admins activos
            # sigue viendo a admin2 y admin de fábrica... con un solo admin activo
            # el cambio debe quedar bloqueado.
            with mock.patch.object(auth, "_catalogo_usuarios",
                                   lambda: {"admin": {"nombre": "A", "rol": "Administrador",
                                                      "hash": "x", "activo": True}}):
                assert auth.actualizar_usuario("admin", "A", "Operador", True), \
                    "no debe poder degradarse al único administrador"
                assert auth.actualizar_usuario("admin", "A", "Administrador", False), \
                    "no debe poder desactivarse al único administrador"
        finally:
            _soltar(parches)
            auth._INTENTOS_FALLIDOS.clear()


def main():
    check_matriz_seed()
    check_guardar_y_releer()
    check_validaciones()
    check_alta_de_usuario()
    check_edicion_y_bloqueos()
    print("[OK] check_usuarios")


if __name__ == "__main__":
    main()
