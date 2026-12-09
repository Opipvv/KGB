"""Lanzador de escritorio de KGB (empaquetado como .exe con PyInstaller).

Arranca la consola (servicio Windows si esta instalado, si no el wrapper local),
espera a que responda y abre el navegador. No lleva logica de negocio: solo
orquesta los scripts de servicio/ y comprueba el health de Streamlit.
"""
import argparse
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser

NOMBRE_SERVICIO = "KGB"
URL_BASE = "http://127.0.0.1:8501"
HEALTH = URL_BASE + "/_stcore/health"
_LOG = os.path.join(os.environ.get("TEMP", "."), "kgb_lanzador.log")


def _log(mensaje: str) -> None:
    """Consola si la hay; si el .exe va sin ventana, queda el mensaje en el log."""
    print(mensaje)
    if getattr(sys, "frozen", False):
        try:
            with open(_LOG, "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {mensaje}\n")
        except OSError:
            pass


def raiz_del_repo() -> str:
    """Raiz del repo: KGB_RAIZ, kgb_ruta.txt junto al exe, o subiendo desde el directorio."""
    junto = os.path.dirname(os.path.abspath(
        sys.executable if getattr(sys, "frozen", False) else __file__))
    # La app instalada en %LOCALAPPDATA%\KGB queda fuera del repo: alli la raiz
    # la dice el archivo que escribe build_exe.ps1.
    candidatas = [os.environ.get("KGB_RAIZ", "").strip(), ""]
    archivo_ruta = os.path.join(junto, "kgb_ruta.txt")
    if os.path.exists(archivo_ruta):
        try:
            with open(archivo_ruta, encoding="utf-8") as f:
                candidatas[1] = f.read().strip()
        except OSError:
            pass
    for raiz in candidatas:
        if raiz and os.path.exists(os.path.join(raiz, "app.py")):
            return raiz
    for inicio in (junto, os.getcwd()):
        actual = inicio
        for _ in range(6):
            if os.path.exists(os.path.join(actual, "app.py")) and os.path.isdir(os.path.join(actual, "servicio")):
                return actual
            padre = os.path.dirname(actual)
            if padre == actual:
                break
            actual = padre
    return ""


def _avisar(mensaje: str) -> None:
    """Aviso visible en el .exe sin consola; en terminal basta el print."""
    _log(mensaje)
    if getattr(sys, "frozen", False) and os.name == "nt":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, mensaje, "KGB", 0x10)
        except Exception:
            pass


def _powershell(script: str, elevado: bool = False, raiz: str = "") -> int:
    ps = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                      r"System32\WindowsPowerShell\v1.0\powershell.exe")
    if elevado:
        # -Verb RunAs pide elevacion (UAC) y -Wait espera a que termine el script.
        argumentos = " ".join(f"'{a}'" for a in
                              ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script])
        comando = f"Start-Process -FilePath '{ps}' -ArgumentList {argumentos} -Verb RunAs -Wait"
        if raiz:
            comando += f" -WorkingDirectory '{raiz}'"
        return subprocess.call([ps, "-NoProfile", "-Command", comando])
    return subprocess.call([ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script])


def servicio_instalado() -> bool:
    return subprocess.call(["sc", "query", NOMBRE_SERVICIO],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) == 0


def esperar_salud(timeout_s: float = 45.0) -> bool:
    limite = time.time() + timeout_s
    while time.time() < limite:
        try:
            with urllib.request.urlopen(HEALTH, timeout=3) as respuesta:
                if respuesta.status == 200:
                    return True
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(1.0)
    return False


def arrancar(raiz: str) -> None:
    if servicio_instalado():
        _log("Arrancando el servicio KGB ...")
        _powershell(f"Start-Service -Name '{NOMBRE_SERVICIO}' -ErrorAction SilentlyContinue; Start-Sleep -Seconds 2")
        return
    _log("Sin servicio instalado: arranque local con servicio\\arrancar.ps1 ...")
    script = os.path.join(raiz, "servicio", "arrancar.ps1")
    subprocess.Popen(
        [os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                      r"System32\WindowsPowerShell\v1.0\powershell.exe"),
         "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-File", script],
        cwd=raiz,
        creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Lanzador de KGB - Consola de Infraestructura y Operaciones")
    parser.add_argument("--instalar-servicio", action="store_true", help="Instala el servicio 24/7 con NSSM (pide elevacion)")
    parser.add_argument("--detener", action="store_true", help="Detiene el servicio o el arranque local")
    parser.add_argument("--sin-navegador", action="store_true", help="No abre el navegador al terminar")
    args = parser.parse_args()

    raiz = raiz_del_repo()
    if not raiz:
        _avisar("No se encontro la consola KGB: ponga KGB.exe junto a la carpeta del "
                "proyecto (la que contiene app.py) o defina la variable KGB_RAIZ.")
        return 1

    if args.instalar_servicio:
        codigo = _powershell(os.path.join(raiz, "servicio", "instalar_servicio.ps1"),
                             elevado=True, raiz=raiz)
        if codigo != 0:
            _avisar("No se pudo instalar el servicio (revise la consola de elevacion).")
            return codigo

    if args.detener:
        if servicio_instalado():
            _powershell(f"Stop-Service -Name '{NOMBRE_SERVICIO}' -Force -ErrorAction SilentlyContinue")
            _log("Servicio KGB detenido.")
        else:
            # Arbol local: arrancar.ps1 corre en primer plano con streamlit de
            # hijo; taskkill /T se lleva el arbol completo.
            _powershell("$p = Get-CimInstance Win32_Process -Filter \"Name='powershell.exe'\" | "
                        "Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -match 'arrancar\\.ps1' } | "
                        "Select-Object -First 1; if ($p) { taskkill /PID $p.ProcessId /T /F | Out-Null }")
            _log("Sin servicio instalado: se detuvo el arranque local si estaba en marcha.")
        return 0

    arrancar(raiz)
    if esperar_salud():
        _log(f"Consola disponible en {URL_BASE}")
        if not args.sin_navegador:
            webbrowser.open(URL_BASE)
        return 0
    _avisar(f"La consola no respondio en {URL_BASE}. Revise data\\logs\\servicio\\error.log")
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except BaseException:
        # Sin consola el traceback no se ve: queda en el log (sin print, que es
        # lo primero que falla si la salida estorba).
        import traceback
        try:
            with open(_LOG, "a", encoding="utf-8") as f:
                f.write(traceback.format_exc())
        except Exception:
            pass
        raise
