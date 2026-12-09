"""Bitácora propia de accesos: login, logout, bloqueo y gestión de usuarios.

Separada de registro_auditoria, que queda solo para documentos. Se escribe en
PostgreSQL y, como respaldo, en un JSONL local append-only: un fallo de PG no
pierde el evento ni rompe el login.
"""
import json
import logging
import os
import threading
from datetime import datetime, timezone
from typing import List, Optional

import pandas as pd

from core.configuracion import DATA_DIR
from core.db import es_postgres_disponible, ejecutar_consulta_df, ejecutar_escritura

logger = logging.getLogger("infra_copilot.accesos")

ACCESOS_JSONL = os.path.join(DATA_DIR, "accesos.jsonl")
_LOCK = threading.Lock()
_ACCESO_MAX_LOCAL_BYTES = 20 * 1024 * 1024  # al superarlo rota a .1 (una generación)

ACCIONES = ("LOGIN_EXITOSO", "LOGIN_FALLIDO", "LOGIN_BLOQUEADO", "LOGOUT",
            "USUARIO_ALTA", "USUARIO_CAMBIO", "ROL_CAMBIO")


def _ahora_str() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def registrar_acceso(usuario: str, rol: str, accion: str, origen: str = "", motivo: str = "") -> None:
    """Registra un evento de acceso. Nunca lanza: el login no depende de la bitácora."""
    evento = {
        "timestamp": _ahora_str(),
        "usuario": (usuario or "desconocido").strip()[:50],
        "rol": (rol or "").strip()[:50] or "-",
        "accion": accion,
        "origen": (origen or "-").strip()[:100],
        "motivo": (motivo or "").strip() or "-",
    }

    # 1. Respaldo local append-only: sobrevive a la caída de PostgreSQL.
    try:
        os.makedirs(os.path.dirname(ACCESOS_JSONL), exist_ok=True)
        with _LOCK:
            if os.path.exists(ACCESOS_JSONL) and os.path.getsize(ACCESOS_JSONL) >= _ACCESO_MAX_LOCAL_BYTES:
                os.replace(ACCESOS_JSONL, ACCESOS_JSONL + ".1")
            with open(ACCESOS_JSONL, "a", encoding="utf-8") as f:
                f.write(json.dumps(evento, ensure_ascii=False) + "\n")
    except Exception as e:
        logger.error(f"[ACCESOS] No se pudo escribir el respaldo local: {e}")

    # 2. Registro transaccional en PostgreSQL si está disponible.
    if es_postgres_disponible():
        ejecutar_escritura(
            "INSERT INTO accesos (timestamp, usuario, rol, accion, origen, motivo) "
            "VALUES (CAST(:ts AS TIMESTAMPTZ), :u, :r, :a, :o, :m)",
            {"ts": evento["timestamp"], "u": evento["usuario"], "r": evento["rol"],
             "a": evento["accion"], "o": evento["origen"], "m": evento["motivo"]},
        )


def _leer_locales() -> List[dict]:
    """Lee el respaldo local (NDJSON) en orden cronológico inverso."""
    if not os.path.exists(ACCESOS_JSONL):
        return []
    eventos = []
    try:
        with open(ACCESOS_JSONL, "r", encoding="utf-8") as f:
            for linea in f:
                s = linea.strip()
                if not s:
                    continue
                try:
                    eventos.append(json.loads(s))
                except Exception:
                    continue  # una línea corrupta no rompe la lectura del resto
    except Exception:
        return []
    return list(reversed(eventos))


def leer_accesos(limite: int = 1000, usuario: str = "", accion: str = "") -> List[dict]:
    """Devuelve los accesos más recientes primero, desde PG o el respaldo local."""
    eventos: List[dict] = []

    if es_postgres_disponible():
        try:
            df = ejecutar_consulta_df(
                "SELECT timestamp, usuario, rol, accion, origen, motivo FROM accesos "
                "ORDER BY timestamp DESC LIMIT " + str(int(limite))
            )
            if not df.empty:
                df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True, errors="coerce")
                eventos = [
                    {
                        "timestamp": row["timestamp"].isoformat(timespec="seconds") if pd.notna(row["timestamp"]) else "",
                        "usuario": str(row["usuario"]),
                        "rol": str(row["rol"] or "-"),
                        "accion": str(row["accion"]),
                        "origen": str(row["origen"] or "-"),
                        "motivo": str(row["motivo"] or "-"),
                    }
                    for _, row in df.iterrows()
                ]
        except Exception as e:
            logger.error(f"[ACCESOS] Error leyendo PostgreSQL: {e}")

    if not eventos:
        eventos = _leer_locales()

    if usuario:
        u = usuario.strip().lower()
        eventos = [e for e in eventos if u in str(e.get("usuario", "")).lower()]
    if accion:
        eventos = [e for e in eventos if e.get("accion") == accion]
    return eventos[:int(limite)]


def dataframe_accesos(**filtros) -> pd.DataFrame:
    """Accesos como DataFrame para la pantalla y la exportación a xlsx."""
    cols = ["timestamp", "usuario", "rol", "accion", "origen", "motivo"]
    eventos = leer_accesos(**filtros)
    return pd.DataFrame(eventos, columns=cols)


def origen_de_archivo() -> str:
    """Fuente actual de la bitácora, para indicarla en la pantalla."""
    return "PostgreSQL" if es_postgres_disponible() else "Archivo local"
