"""Endpoint de estado de dependencias y webhook de alertas.

Expone `/estado` en un puerto propio (ALERT_PORT, 8502 por defecto) con 200 si
todo responde y 503 si algo falla, para que Azure Monitor o Nagios disparen la
alarma de caída. Además, en cada cambio caído<->ok envía un aviso a
ALERT_WEBHOOK_URL (formato {"text": ...}, compatible con Slack y Teams).

`ALERT_PORT=0` (o vacío) desactiva el servicio.
"""
import json
import logging
import os
import shutil
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, List, Optional, Set

from core.configuracion import APP_DIR, VAULT_KEY_PATH

logger = logging.getLogger("infra_copilot.estado")

PUERTO_DEFECTO = 8502
_INTERVALO_S = 30
_MIN_INTERVALO_AVISO_S = 300  # antispam: como máximo un aviso por componente cada 5 min

_INICIADO = False
_bloqueo = threading.Lock()
_ultimo_estado: Dict = {"ok": True, "componentes": {}, "fallo": [], "timestamp": ""}
_fallos_anteriores: Optional[Set[str]] = None
_ultimos_avisos: Dict[str, float] = {}


def sondear() -> Dict:
    """Revisa las dependencias y devuelve el estado consolidado."""
    componentes: Dict[str, str] = {}
    detalle: Dict[str, str] = {}

    # PostgreSQL
    try:
        from core.db import es_postgres_disponible
        hay_pg = es_postgres_disponible()
        componentes["postgres"] = "ok" if hay_pg else "caido"
        if not hay_pg:
            detalle["postgres"] = "Sin PostgreSQL o sin responder"
    except Exception as exc:
        componentes["postgres"] = "caido"
        detalle["postgres"] = str(exc)

    # Bóveda: clave local o clave maestra por entorno
    try:
        tiene_clave = os.path.exists(VAULT_KEY_PATH) or bool(os.environ.get("VAULT_MASTER_KEY", "").strip())
        componentes["boveda"] = "ok" if tiene_clave else "caido"
        if not tiene_clave:
            detalle["boveda"] = "Sin VAULT_MASTER_KEY ni .vault.key"
    except Exception as exc:
        componentes["boveda"] = "caido"
        detalle["boveda"] = str(exc)

    # Motor de IA (clave en la bóveda o en el entorno)
    try:
        clave_gemini = os.environ.get("GEMINI_API_KEY", "").strip()
        if not clave_gemini:
            from core.vault import obtener_secreto
            clave_gemini = obtener_secreto("GEMINI_API_KEY", "").strip()
        componentes["gemini"] = "ok" if clave_gemini else "caido"
        if not clave_gemini:
            detalle["gemini"] = "Sin GEMINI_API_KEY"
    except Exception as exc:
        componentes["gemini"] = "caido"
        detalle["gemini"] = str(exc)

    # Configuración obligatoria en producción (.env completo)
    try:
        from core.preflight import problemas_de_entorno
        faltan = problemas_de_entorno()
        componentes["configuracion"] = "ok" if not faltan else "caido"
        if faltan:
            detalle["configuracion"] = ", ".join(str(f) for f in faltan)
    except Exception as exc:
        componentes["configuracion"] = "ok"  # un preflight roto no debe marcar caída
        detalle["configuracion"] = str(exc)

    # Disco con espacio suficiente
    try:
        uso = shutil.disk_usage(APP_DIR)
        libre = uso.free / uso.total if uso.total else 0.0
        componentes["disco"] = "ok" if libre > 0.10 else "caido"
        if libre <= 0.10:
            detalle["disco"] = f"Solo {libre:.0%} libre"
    except Exception as exc:
        componentes["disco"] = "caido"
        detalle["disco"] = str(exc)

    # La propia app está respondiendo: este proceso contesta el endpoint.
    componentes["app"] = "ok"

    fallos = sorted(n for n, estado in componentes.items() if estado != "ok")
    return {
        "ok": not fallos,
        "componentes": componentes,
        "fallo": fallos,
        "detalle": {k: v for k, v in detalle.items() if v},
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def _puerto() -> int:
    valor = os.environ.get("ALERT_PORT", str(PUERTO_DEFECTO)).strip().lower()
    if valor in ("0", "off", "no", "false"):
        return 0
    try:
        return int(valor)
    except ValueError:
        logger.warning(f"ALERT_PORT invalido '{valor}', se usa {PUERTO_DEFECTO}.")
        return PUERTO_DEFECTO


def _url_webhook() -> str:
    return os.environ.get("ALERT_WEBHOOK_URL", "").strip()


def _enviar_webhook(mensaje: str) -> bool:
    url = _url_webhook()
    if not url:
        return False
    cuerpo = json.dumps({"text": mensaje, "msgtype": "text"}).encode("utf-8")
    peticion = urllib.request.Request(
        url, data=cuerpo, headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(peticion, timeout=10) as respuesta:
            return 200 <= respuesta.status < 300
    except (urllib.error.URLError, OSError, ValueError) as exc:
        logger.error(f"[ESTADO] No se pudo enviar el aviso al webhook: {exc}")
        return False


def _debe_avisar(componente: str) -> bool:
    """Rate limit por componente: no spamear mientras el fallo persiste."""
    ahora = time.time()
    with _bloqueo:
        ultimo = _ultimos_avisos.get(componente, 0.0)
        if ahora - ultimo < _MIN_INTERVALO_AVISO_S:
            return False
        _ultimos_avisos[componente] = ahora
        return True


def evaluar_alertas(estado: Dict) -> List[str]:
    """Devuelve los avisos que corresponde enviar para esta observación.

    Alerta en la transición sano->caído (y ante un componente nuevo caído) y en
    la recuperación caído->sano. El primer arranque solo avisa de lo que ya
    está roto, sin reenviar el histórico.
    """
    global _fallos_anteriores
    fallos = set(estado.get("fallo", []))
    anteriores = _fallos_anteriores
    _fallos_anteriores = fallos

    avisos: List[str] = []
    if anteriores is None:
        if fallos:
            # Se arranca la ventana de rate limit aunque el aviso sea único.
            for componente in fallos:
                _debe_avisar("fallo:" + componente)
            avisos.append(f"KGB: fallo al iniciar. Dependencias caidas: {', '.join(sorted(fallos))}.")
        return avisos

    nuevos = fallos - anteriores
    recuperados = anteriores - fallos
    if nuevos and _debe_avisar("fallo:" + ",".join(sorted(nuevos))):
        avisos.append(f"KGB: dependencia caida: {', '.join(sorted(nuevos))}.")
    if recuperados and _debe_avisar("ok:" + ",".join(sorted(recuperados))):
        avisos.append(f"KGB: dependencia recuperada: {', '.join(sorted(recuperados))}.")
    return avisos


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 (nombre exigido por http.server)
        ruta = self.path.split("?")[0]
        if ruta in ("/estado", "/health", "/"):
            with _bloqueo:
                cuerpo = dict(_ultimo_estado)
            ok = bool(cuerpo.get("ok", False))
            self.send_response(200 if ok else 503)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(json.dumps(cuerpo, ensure_ascii=False).encode("utf-8"))
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, *args):  # sin ruido en los logs por cada sonda
        pass


def _publicar(estado: Dict) -> None:
    global _ultimo_estado
    with _bloqueo:
        _ultimo_estado = estado


def _bucle_sonda() -> None:
    while True:
        try:
            estado = sondear()
            _publicar(estado)
            for aviso in evaluar_alertas(estado):
                if _url_webhook():
                    _enviar_webhook(aviso)
        except Exception as exc:  # la sonda nunca debe morir
            logger.error(f"[ESTADO] Error en la sonda: {exc}")
        time.sleep(_INTERVALO_S)


def _servir(puerto: int) -> None:
    try:
        servidor = ThreadingHTTPServer(("0.0.0.0", puerto), _Handler)
    except OSError as exc:
        logger.error(f"[ESTADO] No se pudo abrir el puerto {puerto}: {exc}")
        return
    logger.info(f"[ESTADO] Endpoint de estado en http://0.0.0.0:{puerto}/estado")
    try:
        servidor.serve_forever(poll_interval=1.0)
    except Exception as exc:
        logger.error(f"[ESTADO] Servidor de estado detenido: {exc}")


def iniciar_servicio_estado() -> None:
    """Arranca endpoint y sonda una sola vez por proceso (idempotente en reruns)."""
    global _INICIADO
    if _INICIADO:
        return
    _INICIADO = True

    puerto = _puerto()
    if puerto <= 0:
        return

    _publicar(sondear())
    threading.Thread(target=_servir, args=(puerto,), daemon=True).start()
    threading.Thread(target=_bucle_sonda, daemon=True).start()
