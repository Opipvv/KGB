"""Auto-verificación del endpoint de estado y las alertas de dependencias (F6).

Ejecutar:  python tests/check_estado.py
"""
import json
import os
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import core.estado as est


def check_sondear_sano():
    """Con todas las dependencias el estado sale ok y con todos los componentes."""
    with tempfile.TemporaryDirectory() as td:
        clave = os.path.join(td, ".vault.key")
        with open(clave, "w", encoding="utf-8") as f:
            f.write("k")
        with mock.patch.object(est, "VAULT_KEY_PATH", clave), \
             mock.patch("core.db.es_postgres_disponible", lambda: True), \
             mock.patch.dict(os.environ, {"GEMINI_API_KEY": "clave-demo"}):
            estado = est.sondear()

    assert set(estado) >= {"ok", "componentes", "fallo", "detalle", "timestamp"}, sorted(estado)
    assert estado["ok"] is True, f"debería estar sano: {estado}"
    assert estado["fallo"] == []
    assert set(estado["componentes"]) >= {"postgres", "boveda", "gemini", "configuracion", "disco", "app"}, \
        sorted(estado["componentes"])
    assert all(v == "ok" for v in estado["componentes"].values()), estado["componentes"]


def check_sondear_con_fallos():
    """Sin PG, sin clave de bóveda y sin Gemini el estado sale caído y detalla qué."""
    with tempfile.TemporaryDirectory() as td:
        sin_clave = os.path.join(td, "no_existe.key")
        with mock.patch.object(est, "VAULT_KEY_PATH", sin_clave), \
             mock.patch("core.db.es_postgres_disponible", lambda: False), \
             mock.patch("core.vault.obtener_secreto", lambda *a, **k: ""), \
             mock.patch.dict(os.environ, {"GEMINI_API_KEY": "", "VAULT_MASTER_KEY": ""}):
            estado = est.sondear()

    assert estado["ok"] is False, "con PG caído no puede salir ok"
    assert "postgres" in estado["fallo"]
    assert "boveda" in estado["fallo"] and "gemini" in estado["fallo"], estado["fallo"]
    assert estado["componentes"]["postgres"] == "caido"
    assert estado["componentes"]["app"] == "ok", "el propio proceso está respondiendo"
    assert estado["detalle"], "debe explicar el detalle del fallo"


def check_puerto():
    """ALERT_PORT=0 desactiva; valores inválidos caen al 8502."""
    with mock.patch.dict(os.environ, {"ALERT_PORT": "0"}):
        assert est._puerto() == 0
    with mock.patch.dict(os.environ, {"ALERT_PORT": " "}):
        assert est._puerto() == est.PUERTO_DEFECTO
    with mock.patch.dict(os.environ, {"ALERT_PORT": "9999"}):
        assert est._puerto() == 9999
    with mock.patch.dict(os.environ, {"ALERT_PORT": "no-numero"}):
        assert est._puerto() == est.PUERTO_DEFECTO


def check_endpoint_http():
    """GET /estado devuelve 200 si todo va bien, 503 si hay fallo y 404 en el resto."""
    from http.server import ThreadingHTTPServer
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), est._Handler)
    hilo = threading.Thread(target=httpd.serve_forever, daemon=True)
    hilo.start()
    puerto = httpd.server_address[1]
    base = f"http://127.0.0.1:{puerto}"

    try:
        est._publicar({"ok": True, "componentes": {"app": "ok"}, "fallo": [], "timestamp": "t"})
        with urllib.request.urlopen(base + "/estado", timeout=5) as respuesta:
            assert respuesta.status == 200
            cuerpo = json.loads(respuesta.read().decode("utf-8"))
        assert cuerpo["ok"] is True and cuerpo["componentes"]["app"] == "ok"

        est._publicar({"ok": False, "componentes": {"postgres": "caido"}, "fallo": ["postgres"], "timestamp": "t"})
        try:
            urllib.request.urlopen(base + "/estado", timeout=5)
            raise AssertionError("un estado caído debe responder 503")
        except urllib.error.HTTPError as exc:
            assert exc.code == 503, f"esperado 503, llegó {exc.code}"

        try:
            urllib.request.urlopen(base + "/otra", timeout=5)
            raise AssertionError("ruta desconocida debe dar 404")
        except urllib.error.HTTPError as exc:
            assert exc.code == 404
    finally:
        httpd.shutdown()
        httpd.server_close()


def check_alertas():
    """Aviso en la transición, silencio mientras persiste el fallo y aviso de recuperación."""
    def _reset():
        est._fallos_anteriores = None
        est._ultimos_avisos.clear()

    _reset()
    assert est.evaluar_alertas({"fallo": []}) == [], "un arranque sano no debe avisar"

    _reset()
    assert len(est.evaluar_alertas({"fallo": ["postgres"]})) == 1, "un fallo inicial debe avisar"
    assert est.evaluar_alertas({"fallo": ["postgres"]}) == [], "el mismo fallo no debe repetirse"

    _reset()
    est.evaluar_alertas({"fallo": ["postgres"]})
    assert len(est.evaluar_alertas({"fallo": ["postgres", "disco"]})) == 1, \
        "un componente nuevo debe avisar aunque el resto siga caído"
    assert est.evaluar_alertas({"fallo": ["postgres", "disco"]}) == [], "sin ruido adicional"

    _reset()
    est.evaluar_alertas({"fallo": ["postgres"]})
    recuperado = est.evaluar_alertas({"fallo": []})
    assert len(recuperado) == 1 and "recuperada" in recuperado[0], recuperado
    assert est.evaluar_alertas({"fallo": []}) == [], "la recuperación no debe repetirse"

    # Rate limit: caer, recuperarse y volver a caer dentro de la ventana no repite el aviso.
    _reset()
    est.evaluar_alertas({"fallo": ["postgres"]})
    est.evaluar_alertas({"fallo": []})
    assert est.evaluar_alertas({"fallo": ["postgres"]}) == [], "el reintento dentro de la ventana no debe avisar"
    _reset()


def main():
    check_sondear_sano()
    check_sondear_con_fallos()
    check_puerto()
    check_endpoint_http()
    check_alertas()
    print("[OK] check_estado")


if __name__ == "__main__":
    main()
