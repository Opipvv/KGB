"""Auto-verificación de los scripts de servicio 24/7 (NSSM) y del lanzador (.exe).

Los scripts son de Windows, así que aquí se verifica su contrato por contenido:
orden de arranque, supervisión, rotación de logs y arranque en primer plano.

Ejecutar:  python tests/check_servicio.py
"""
import os
import py_compile
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

RAIZ = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SERVICIO = os.path.join(RAIZ, "servicio")


def _leer(ruta: str) -> str:
    with open(ruta, encoding="utf-8") as f:
        return f.read()


def check_arrancar_es_primer_plano():
    """El wrapper resuelve el venv, inyecta .env y lanza Streamlit en primer plano."""
    texto = _leer(os.path.join(SERVICIO, "arrancar.ps1"))
    assert ".venv\\Scripts\\python.exe" in texto, "debe resolver el venv del repo"
    assert "-m streamlit run app.py" in texto, "debe lanzar Streamlit"
    assert "--server.headless=true" in texto, "sin consola interactiva"
    assert ".env" in texto and "Set-Item -Path" in texto, "debe inyectar .env (NSSM no lo lee)"
    assert "up -d" not in texto, "un `docker compose up -d` terminaría y NSSM lo vería como caída"
    assert "Start-Process" not in texto, "no debe desacoplarse: NSSM supervisa este proceso"


def check_instalar_configura_supervision():
    """Instalador: reinicio, anti-loop, rotación de logs y arranque automático."""
    texto = _leer(os.path.join(SERVICIO, "instalar_servicio.ps1"))
    for esperado in ("AppExit Default Restart", "AppRestartDelay", "AppThrottle",
                     "AppStdout", "AppStderr", "AppRotateFiles", "AppRotateOnline",
                     "SERVICE_AUTO_START", "arrancar.ps1", "nssm.cc"):
        assert esperado in texto, f"falta '{esperado}' en el instalador"
    assert "IsInRole" in texto, "debe exigir consola elevada"
    assert "AppDirectory" in texto, "el directorio de trabajo debe ser la raíz del repo"


def check_retiro_y_estado():
    """Desinstalador retira el servicio; estado comprueba consola y endpoint."""
    retiro = _leer(os.path.join(SERVICIO, "desinstalar_servicio.ps1"))
    assert "remove $Nombre confirm" in retiro, "debe retirar el servicio con NSSM"
    assert "Stop-Service" in retiro

    estado = _leer(os.path.join(SERVICIO, "estado.ps1"))
    assert "/_stcore/health" in estado, "debe comprobar la consola"
    assert "/estado" in estado, "debe comprobar el endpoint de alertas"


def check_lanzador():
    """El lanzador compila, encuentra el repo y usa el wrapper/servicio ya existentes."""
    ruta = os.path.join(RAIZ, "tools", "lanzador", "lanzador.py")
    py_compile.compile(ruta, doraise=True)
    texto = _leer(ruta)
    for esperado in ("--instalar-servicio", "webbrowser.open", "_stcore/health",
                     "servicio", "app.py", "KGB_RAIZ", "kgb_ruta.txt"):
        assert esperado in texto, f"falta '{esperado}' en el lanzador"
    assert "crear_usuario" not in texto, "el lanzador no debe llevar lógica de negocio"
    build = _leer(os.path.join(RAIZ, "tools", "lanzador", "build_exe.ps1"))
    assert "PyInstaller" in build and "--onefile" in build
    for esperado in ("LOCALAPPDATA", "kgb_ruta.txt", "CreateShortcut"):
        assert esperado in build, f"falta '{esperado}' en build_exe.ps1"
    assert os.path.exists(os.path.join(RAIZ, "requirements-dev.txt"))


def check_sin_emojis():
    """Regla del repo: ni código, ni UI, ni documentación con emojis."""
    rangos = ((0x1F000, 0x1FAFF), (0x2600, 0x27BF), (0x2B00, 0x2BFF), (0xFE00, 0xFE0F))
    archivos = [
        os.path.join(SERVICIO, n) for n in ("arrancar.ps1", "instalar_servicio.ps1",
                                            "desinstalar_servicio.ps1", "estado.ps1")
    ] + [
        os.path.join(RAIZ, "tools", "lanzador", "lanzador.py"),
        os.path.join(RAIZ, "tools", "lanzador", "build_exe.ps1"),
    ] + [
        os.path.join(RAIZ, "core", n) for n in ("accesos.py", "roles.py", "estado.py",
                                                "ui_administracion.py")
    ]
    for ruta in archivos:
        for caracter in _leer(ruta):
            if any(inicio <= ord(caracter) <= fin for inicio, fin in rangos):
                raise AssertionError(f"emoji {caracter!r} en {os.path.relpath(ruta, RAIZ)}")


def main():
    check_arrancar_es_primer_plano()
    check_instalar_configura_supervision()
    check_retiro_y_estado()
    check_lanzador()
    check_sin_emojis()
    print("[OK] check_servicio")


if __name__ == "__main__":
    main()
