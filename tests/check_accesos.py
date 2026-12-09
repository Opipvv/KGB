"""Auto-verificación de la bitácora propia de accesos (login, logout, altas).

Ejecutar:  python tests/check_accesos.py
"""
import inspect
import json
import os
import sys
import tempfile
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import core.accesos as acc
import core.auth as auth


def _con_archivo_temporal(ruta: str):
    return mock.patch.object(acc, "ACCESOS_JSONL", ruta)


def check_append_local():
    """Cada evento es una línea JSON independiente con los seis campos."""
    with tempfile.TemporaryDirectory() as td:
        ruta = os.path.join(td, "accesos.jsonl")
        with mock.patch.object(acc, "es_postgres_disponible", lambda: False), \
             _con_archivo_temporal(ruta):
            acc.registrar_acceso("ana", "Operador", "LOGIN_EXITOSO", "10.0.0.5", "Inicio exitoso")
            acc.registrar_acceso("luis", "Auditor", "LOGOUT", "", "Cierre voluntario")

        with open(ruta, encoding="utf-8") as f:
            lineas = [l for l in f.read().splitlines() if l.strip()]
        assert len(lineas) == 2, f"esperado 2 lineas, hay {len(lineas)}"
        primero = json.loads(lineas[0])
        assert set(primero) == {"timestamp", "usuario", "rol", "accion", "origen", "motivo"}, \
            f"campos inesperados: {sorted(primero)}"
        assert primero["usuario"] == "ana" and primero["accion"] == "LOGIN_EXITOSO"
        # El más reciente primero al leer.
        with mock.patch.object(acc, "es_postgres_disponible", lambda: False), \
             _con_archivo_temporal(ruta):
            eventos = acc.leer_accesos()
        assert [e["usuario"] for e in eventos] == ["luis", "ana"], "el orden debe ser inverso"


def check_linea_corrupta_y_filtro():
    """Una línea corrupta no rompe la lectura y los filtros acotan el resultado."""
    with tempfile.TemporaryDirectory() as td:
        ruta = os.path.join(td, "accesos.jsonl")
        with open(ruta, "w", encoding="utf-8") as f:
            f.write(json.dumps({"usuario": "ok", "accion": "LOGIN_EXITOSO", "rol": "-", "origen": "-", "motivo": "-", "timestamp": "2026-01-01T00:00:00+00:00"}) + "\n{no-json\n")
        with mock.patch.object(acc, "es_postgres_disponible", lambda: False), \
             _con_archivo_temporal(ruta):
            assert len(acc.leer_accesos()) == 1, "la línea corrupta debe ignorarse"
            assert acc.leer_accesos(usuario="NOEXISTS") == []
            assert len(acc.leer_accesos(accion="LOGIN_EXITOSO")) == 1
            assert len(acc.leer_accesos(accion="LOGOUT")) == 0


def check_rotacion():
    """Al superar el tope local el archivo rota a .1 y el evento nuevo no se pierde."""
    with tempfile.TemporaryDirectory() as td:
        ruta = os.path.join(td, "accesos.jsonl")
        with mock.patch.object(acc, "es_postgres_disponible", lambda: False), \
             _con_archivo_temporal(ruta), \
             mock.patch.object(acc, "_ACCESO_MAX_LOCAL_BYTES", 10):
            with open(ruta, "w", encoding="utf-8") as f:
                f.write(json.dumps({"usuario": "previo"}) + "\n")
            acc.registrar_acceso("nuevo", "Operador", "LOGIN_FALLIDO")
            assert os.path.exists(ruta + ".1"), "debe rotar el archivo previo"
            assert json.loads(open(ruta + ".1", encoding="utf-8").read().strip())["usuario"] == "previo"
            assert [e["usuario"] for e in acc._leer_locales()] == ["nuevo"]


def check_postgresql():
    """Con PG disponible el evento se inserta parametrizado en la tabla accesos."""
    capturado = {}

    def _falso_insert(sql, params=None):
        capturado["sql"] = sql
        capturado["params"] = params
        return True

    with mock.patch.object(acc, "es_postgres_disponible", lambda: True), \
         mock.patch.object(acc, "ejecutar_escritura", _falso_insert), \
         _con_archivo_temporal(os.path.join(tempfile.gettempdir(), "accesos_nunca.jsonl")):
        acc.registrar_acceso("ana", "Administrador", "USUARIO_ALTA", "1.1.1.1", "Alta de 'juan'")

    assert "INSERT INTO accesos" in capturado["sql"]
    assert ":u" in capturado["sql"], "los valores deben ir parametrizados"
    assert ";" not in capturado["sql"], "sin sentencias SQL encadenadas"
    assert capturado["params"]["u"] == "ana" and capturado["params"]["a"] == "USUARIO_ALTA"


def check_auth_usa_bitacora_propia():
    """El login/logout deja de alimentar registro_auditoria (documentos)."""
    fuente = inspect.getsource(auth)
    assert "registrar_acceso(" in fuente, "auth debe registrar en la bitácora de accesos"
    assert 'doc_name="autenticacion"' not in fuente, \
        "los accesos ya no deben mezclarse con la auditoría de documentos"
    for accion in ("LOGIN_EXITOSO", "LOGIN_FALLIDO", "LOGIN_BLOQUEADO", "LOGOUT"):
        assert accion in fuente, f"falta el evento {accion}"
    # La gestión de usuarios también queda registrada.
    assert "USUARIO_ALTA" in fuente and "USUARIO_CAMBIO" in fuente


def main():
    check_append_local()
    check_linea_corrupta_y_filtro()
    check_rotacion()
    check_postgresql()
    check_auth_usa_bitacora_propia()
    print("[OK] check_accesos")


if __name__ == "__main__":
    main()
