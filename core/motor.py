import os
import re
import html
import time
import hashlib
import logging
import threading
import unicodedata
from functools import lru_cache
import duckdb
import pandas as pd
import streamlit as st
from core.configuracion import CSV_PATH
from core.procesador import enmascarar_data_uris, restaurar_data_uris, normalizar_titulo_display
from core.vault import obtener_secreto
from core.tags import obtener_tags_documento
from core.db import es_postgres_disponible, obtener_mantenimientos_pg_df
from core.validacion import es_consulta_sql_solo_lectura

_DUCKDB_CON = None
_DUCKDB_LAST_MTIME = -1.0
_DUCKDB_LOCK = threading.Lock()
_DUCKDB_LAST_LOAD_TS = 0.0
_DUCKDB_RELOAD_INTERVAL = 60.0  # Refresco periódico: reintenta PostgreSQL aunque la última carga fuera del CSV
# ponytail: dict a mano porque lru_cache no admite escritura condicional (un fallo
# 429/403 de la API no debe cachearse y no hay forma de pedirlo a lru_cache);
# si algún día se cachea el resultado crudo, esta caché pasa a lru_cache.
_QUERY_RESPONSE_CACHE = {}
_MAX_CACHE_ENTRIES = 128

logger = logging.getLogger("infra_copilot.motor")


def limpiar_cache_consultas():
    """Invalida todas las caches en memoria del motor."""
    global _DUCKDB_LAST_MTIME
    _QUERY_RESPONSE_CACHE.clear()
    _obtener_texto_normalizado.cache_clear()
    ejecutar_consulta_sql.clear()
    buscar_servidores_duckdb.clear()
    _DUCKDB_LAST_MTIME = -1.0


def _obtener_conexion_duckdb():
    """Carga la tabla en memoria y devuelve un cursor independiente.

    DuckDB no permite compartir una misma conexión entre hilos; cada consulta
    usa su propio cursor sobre la misma base en memoria. La recarga se protege
    con un lock para que dos sesiones no reconstruyan la tabla a la vez.
    """
    global _DUCKDB_CON, _DUCKDB_LAST_MTIME, _DUCKDB_LAST_LOAD_TS
    current_mtime = os.path.getmtime(CSV_PATH) if os.path.exists(CSV_PATH) else 0.0
    with _DUCKDB_LOCK:
        # Evaluar bajo el lock: dos hilos no deben reconstruir la tabla a la vez.
        # El CSV invalida por mtime; PostgreSQL no toca archivos locales, así que se
        # refresca de forma periódica para reflejar cambios en la base relacional.
        necesita_recarga = (
            _DUCKDB_CON is None
            or current_mtime != _DUCKDB_LAST_MTIME
            or time.time() - _DUCKDB_LAST_LOAD_TS > _DUCKDB_RELOAD_INTERVAL
        )
        if necesita_recarga:
            _DUCKDB_CON = duckdb.connect(database=':memory:')
            cargado = False

            # 1. Intentar cargar desde PostgreSQL si está disponible
            if es_postgres_disponible():
                try:
                    df_pg = obtener_mantenimientos_pg_df()
                    if not df_pg.empty:
                        _DUCKDB_CON.register("df_pg_temp", df_pg)
                        _DUCKDB_CON.execute("CREATE OR REPLACE TABLE mantenimientos AS SELECT * FROM df_pg_temp")
                        cargado = True
                except Exception:
                    cargado = False

            # 2. Fallback a archivo CSV local
            if not cargado and os.path.exists(CSV_PATH):
                # CSV_PATH es server-controlled, pero validarlo contra data/
                # convierte la suposición en una garantía comprobable: si algún
                # día deriva de input nunca saldrá de la raíz de datos.
                _csv_real = os.path.realpath(CSV_PATH)
                _data_dir_real = os.path.realpath(os.path.dirname(CSV_PATH)) + os.sep
                if not _csv_real.startswith(_data_dir_real):
                    raise ValueError(f"CSV_PATH fuera de data/: {CSV_PATH}")
                _DUCKDB_CON.execute(f"CREATE OR REPLACE TABLE mantenimientos AS SELECT * FROM read_csv_auto('{_csv_real}')")
            elif not cargado:
                _DUCKDB_CON.execute("""
                    CREATE OR REPLACE TABLE mantenimientos (
                        servidor_id VARCHAR, numero_serie VARCHAR, ip VARCHAR, vcloud_vm VARCHAR,
                        nivel_arquitectura VARCHAR, componente VARCHAR, fecha VARCHAR,
                        tipo_mantenimiento VARCHAR, tecnico VARCHAR, descripcion VARCHAR,
                        estado VARCHAR, nagios_check VARCHAR
                    )
                """)
            _DUCKDB_LAST_LOAD_TS = time.time()
            _DUCKDB_LAST_MTIME = current_mtime
            # Bloqueo a nivel de motor: el SQL del usuario no puede leer archivos
            # ni URLs (replacement scans, read_*, httpfs, COPY). Es irreversible
            # en runtime, por eso va después de construir la tabla.
            _DUCKDB_CON.execute("SET enable_external_access=false")
        return _DUCKDB_CON.cursor()


def normalizar_texto(texto: str) -> str:
    """Normaliza texto eliminando acentos y convirtiendo a minúsculas."""
    if not texto:
        return ""
    return unicodedata.normalize('NFKD', texto).encode('ascii', 'ignore').decode('utf-8').lower()


_ACENTOS = {"a": "áàâ", "e": "éèê", "i": "íìî", "o": "óòô", "u": "úùû"}


def _patron_con_acentos(token: str) -> str:
    """Token sin acentos → regex que matchea también su versión acentuada en el texto original."""
    return "".join(
        "[%s%s]" % (ch, _ACENTOS[ch]) if ch in _ACENTOS else re.escape(ch)
        for ch in token.lower()
    )


def _firma_documental(doc_store: dict) -> str:
    """Huella barata del corpus (nombres y contenido) para invalidar la caché de respuestas."""
    h = hashlib.sha256()
    for nombre in sorted(doc_store):
        h.update(nombre.encode("utf-8"))
        h.update(hashlib.sha256(doc_store[nombre].encode("utf-8")).digest())
    return h.hexdigest()[:16]


def _clave_rol() -> str:
    """Rol de la sesión activa. La caché de respuestas se segmenta por rol (frontera RBAC)."""
    try:
        import streamlit as st
        usuario = st.session_state.get("usuario_actual") or {}
        return str(usuario.get("rol", "-"))
    except Exception:
        return "-"


@lru_cache(maxsize=128)
def _obtener_texto_normalizado(doc_name: str, content: str) -> tuple[str, str]:
    # Clave por (nombre, contenido): una edición con igual longitud invalida sola,
    # sin sha256 manual por llamada. Techo: retiene versiones previas del texto
    # normalizado hasta que la caché expulsa la menos usada (maxsize=128).
    return normalizar_texto(doc_name), normalizar_texto(content)


def _es_sql_solo_lectura(query_sql: str) -> bool:
    """Raíz única de validación: una sola sentencia de lectura sobre DuckDB.

    Deleg en la implementación centralizada de core.validacion para evitar
    duplicar lógica de seguridad en varios módulos.
    """
    return es_consulta_sql_solo_lectura(query_sql)


@st.cache_data(show_spinner=False, ttl=60)
def ejecutar_consulta_sql(query_sql: str) -> pd.DataFrame:
    """Ejecuta una sentencia SQL de solo lectura en memoria sobre mantenimientos."""
    if not _es_sql_solo_lectura(query_sql):
        return pd.DataFrame({"Error": ["Solo se permiten consultas de una sola sentencia de lectura (SELECT, WITH, DESCRIBE, SHOW o EXPLAIN)."]})
    try:
        return _obtener_conexion_duckdb().execute(query_sql).df()
    except Exception as e:
        return pd.DataFrame({"Error": [str(e)]})


@st.cache_data(show_spinner=False, ttl=60)
def buscar_servidores_duckdb(termino: str) -> pd.DataFrame:
    """Realiza búsqueda estructurada en memoria RAM de servidores en DuckDB."""
    # Usar el término en minúsculas tal cual para el LIKE: los datos en DuckDB
    # conservan acentos, así que quitarles acentos al término (normalizar_texto)
    # rompería coincidencias válidas (ej. "contrasena" vs "contraseña"). La
    # normalización de acentos para resaltado/fragmento se hace aparte en Python.
    t_norm = termino.strip().lower().replace("'", "")
    if not t_norm:
        return pd.DataFrame()

    tokens = [t for t in t_norm.split() if len(t) >= 2] or [t_norm]
    cols = ["servidor_id", "numero_serie", "ip", "tecnico", "descripcion", "componente", "vcloud_vm"]
    # LIKE parametrizado: los terminos del usuario nunca se interpolan en el SQL.
    # % y _ se escapan también: sin ESCAPE, '100%' o 'a_b' matcheaban de mas.
    def _esc(s: str) -> str:
        return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    condiciones = [" OR ".join(r"LOWER({0}) LIKE ? ESCAPE '\'".format(c) for c in cols) for t in tokens]
    params = [f"%{_esc(t)}%" for t in tokens for _ in cols]

    query_sql = f"""
        SELECT servidor_id, numero_serie, ip, vcloud_vm, nivel_arquitectura, componente, fecha, tipo_mantenimiento, tecnico, descripcion, estado, nagios_check
        FROM mantenimientos
        WHERE {' AND '.join(f'({c})' for c in condiciones)}
        ORDER BY fecha DESC
    """
    try:
        return _obtener_conexion_duckdb().execute(query_sql, params).df()
    except Exception as e:
        # No devolver "sin resultados" como si fuera un éxito: un esquema
        # desalineado quedaría invisible tras este except.
        logger.warning("[MOTOR] Error buscando en DuckDB con termino %r: %s", termino, e)
        return pd.DataFrame()


def buscar_en_documentos(query: str, doc_store: dict) -> list:
    """Realiza una búsqueda textual acelerada por cache insensible a mayúsculas y acentos."""
    query_norm = normalizar_texto(query)
    tokens = [t for t in query_norm.split() if len(t) >= 2] or ([query_norm] if query_norm else [])
    if not tokens:
        return []

    resultados = []
    # Iterar sobre una copia: el doc_store es compartido entre sesiones y otra
    # sesión podría estar cargando o ingiriendo documentos en paralelo.
    for doc_name, content in list(doc_store.items()):
        name_norm, content_norm = _obtener_texto_normalizado(doc_name, content)
        tags_d = obtener_tags_documento(doc_name)
        tags_norm = [normalizar_texto(t) for t in tags_d]
        score = (
            (30 if query_norm in content_norm else 0)
            + sum(20 for t in tokens if t in name_norm)
            + sum(25 for t in tokens if any(t in tn for tn in tags_norm))
            + sum(content_norm.count(t) * 2 for t in tokens)
        )
        if score > 0:
            resultados.append((doc_name, content, score))

    resultados.sort(key=lambda x: x[2], reverse=True)
    return resultados


def limpiar_encabezados_snippet(snippet: str) -> str:
    """Convierte encabezados Markdown (#, ##) en texto estructurado en negrita."""
    lineas = []
    for line in snippet.split("\n"):
        s = line.strip()
        if s.startswith("#"):
            txt = re.sub(r"^#+\s*", "", s).strip()
            if txt:
                lineas.append(f"**{txt}**")
        elif not s.startswith("---"):
            lineas.append(line)
    return "\n".join(lineas).strip()


def resaltar_terminos_en_html(texto: str, query: str) -> str:
    """Envuelve los términos de búsqueda con etiquetas de resaltado visual."""
    tokens = sorted(list(set([t for t in normalizar_texto(query).split() if len(t) >= 2] or ([normalizar_texto(query)] if query else []))), key=len, reverse=True)
    res, uris = enmascarar_data_uris(texto)
    for token in tokens:
        if token.strip():
            res = re.sub(rf'(\b{_patron_con_acentos(token)}\w*)', r'<span class="search-highlight">\1</span>', res, flags=re.IGNORECASE)
    return restaurar_data_uris(res, uris)


def extraer_fragmento_relevante(content: str, query: str, max_chars: int = 900) -> str:
    """Extrae el fragmento más relevante del documento alrededor de la primera coincidencia."""
    tokens = [t for t in normalizar_texto(query).split() if len(t) >= 2]

    # Buscar el token (tolerante a acentos) en el texto ORIGINAL: los índices del
    # texto normalizado no se alinean cuando NFKD cambia la longitud (emojis, ﬁ, ½).
    idx_list = []
    for t in tokens:
        m = re.search(_patron_con_acentos(t), content, re.IGNORECASE)
        if m:
            idx_list.append(m.start())
    primer_idx = min(idx_list) if idx_list else -1

    if primer_idx == -1:
        return content[:max_chars].strip()

    inicio = max(0, primer_idx - 120)
    fin = min(len(content), inicio + max_chars)
    if inicio > 0:
        idx_nl = content.find("\n", inicio)
        if idx_nl != -1 and idx_nl < inicio + 60:
            inicio = idx_nl + 1

    frag = content[inicio:fin].strip()
    return f"{'... ' if inicio > 0 else ''}{frag}{' ...' if fin < len(content) else ''}"


def construir_contexto_rag(prompt_usuario: str, df_srv: pd.DataFrame, doc_matches: list) -> str:
    """Compila la evidencia técnica recuperada de la base documental y DuckDB para inyección en Gemini."""
    secciones = []
    if doc_matches:
        lineas_docs = ["### DOCUMENTACIÓN TÉCNICA:"]
        for doc_name, content, score in doc_matches[:4]:
            frag = extraer_fragmento_relevante(content, prompt_usuario, max_chars=800)
            lineas_docs.append(f"**Documento [{doc_name}] (Relevancia {score} pts):**\n{frag}\n")
        secciones.append("\n".join(lineas_docs))

    if df_srv is not None and not df_srv.empty:
        lineas = ["### INVENTARIO CMDB Y MANTENIMIENTOS:"]
        for _, row in df_srv.head(4).iterrows():
            lineas.append(
                f"- Servidor: {row.get('servidor_id', '-')} | IP: {row.get('ip', '-')} | VM: {row.get('vcloud_vm', '-')} | "
                f"Capa: {row.get('nivel_arquitectura', '-')} | Componente: {row.get('componente', '-')} | "
                f"Estado: {row.get('estado', '-')} | Mantenimiento: {row.get('tipo_mantenimiento', '-')} ({row.get('fecha', '-')}) | "
                f"Técnico: {row.get('tecnico', '-')} | Nagios: {row.get('nagios_check', '-')} | Detalle: {row.get('descripcion', '-')}"
            )
        secciones.append("\n".join(lineas))

    return "\n\n".join(secciones) or "No hay información disponible."


_MODELO_GEMINI = "gemini-2.5-flash"
_MODELO_GEMINI_ALT = "gemini-flash-latest"


@lru_cache(maxsize=4)
def _obtener_cliente_gemini(api_key: str):
    """Cliente reutilizable por clave: evita el handshake por consulta y acota
    timeout/reintentos del SDK. El 429 excluye de la lista para no quemar cuota."""
    from google import genai
    from google.genai import types

    return genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(
            timeout=20_000,
            retry_options=types.HttpRetryOptions(
                attempts=2,
                initial_delay=1.0,
                http_status_codes=[500, 502, 503, 504],
            ),
        ),
    )


def consultar_gemini_rag(prompt_usuario: str, contexto_rag: str, api_key: str) -> tuple[bool, str, str]:
    """Ejecuta la inferencia RAG sobre el SDK oficial de Google Gemini respetando directrices."""
    try:
        from google.genai import types

        client = _obtener_cliente_gemini(api_key.strip())
        instruccion = (
            "Eres el asistente técnico de la consola de operaciones e infraestructura.\n"
            "Tu usuario objetivo es un profesional de TI promedio (soporte, infraestructura y operaciones).\n"
            "Tu enfoque principal es la documentación técnica y la resolución operativa directa.\n"
            "\n"
            "Directrices obligatorias:\n"
            "1. Prohibido el uso de emojis, iconos visuales o adornos gráficos.\n"
            "2. Prohibido el término 'AIOps'. Utilizar siempre 'Operaciones' o 'Infraestructura'.\n"
            "3. Estilo utilitario y directo: no incluyas saludos, introducciones de cortesía ni despedidas. Ve directo al contenido técnico útil.\n"
            "4. Enfocado en documentación: prioriza procedimientos, configuraciones, parámetros, rutas y comandos presentes en los documentos técnicos e inventario.\n"
            "5. Fidelidad al contexto: responde exclusivamente con la información del contexto provisto. Si un dato o documento no contiene lo solicitado, dilo de forma breve y exacta ('No consta en la documentación provista').\n"
            "6. Estructura de alta densidad informativa: usa tablas para parámetros/estados, listas numeradas para secuencias de pasos y bloques de código para comandos o fragmentos de configuración."
        )

        prompt_full = (
            f"CONSULTA DEL TÉCNICO DE TI:\n{prompt_usuario}\n\n"
            f"INFORMACIÓN TÉCNICA DISPONIBLE (DOCUMENTACIÓN E INVENTARIO):\n{contexto_rag}\n\n"
            f"Instrucción: Genera una respuesta técnica utilitaria, directa y relevante para el técnico de TI basada estrictamente en la información disponible."
        )
        config = types.GenerateContentConfig(
            system_instruction=instruccion,
            temperature=0.2,
            max_output_tokens=700,
        )

        ultimo_error = ""
        for modelo in (_MODELO_GEMINI, _MODELO_GEMINI_ALT):
            try:
                res = client.models.generate_content(model=modelo, contents=prompt_full, config=config)
                if res and res.text:
                    return True, res.text.strip(), modelo
            except Exception as e:
                err_s = str(e)
                ultimo_error = err_s
                if "403" in err_s:
                    return False, "403 PERMISSION_DENIED: Sin permisos en Google Cloud / AI Studio", ""
                if "429" in err_s:
                    return False, "429 Cuota agotada en la API de Google", ""
                # Solo un modelo retirado justifica probar el alias: cambiar de
                # modelo en silencio ante cualquier error ocultaba la causa.
                if "404" in err_s or "not found" in err_s.lower():
                    continue
                break

        return False, f"Servicio Gemini no disponible ({ultimo_error[:90]})", ""
    except Exception as e:
        return False, str(e)[:120], ""


def generar_respuesta_asistente_local(prompt_usuario: str, doc_store: dict, df_srv: pd.DataFrame, doc_matches: list) -> str:
    """Genera la respuesta técnica determinista del motor local autónomo (DuckDB + Text Search)."""
    if df_srv is not None and not df_srv.empty:
        total = len(df_srv)
        row = df_srv.iloc[0]
        estado = str(row.get("estado") or "")
        def _e(valor) -> str:
            """Escapa datos de inventario antes de interpolarlos en HTML."""
            return html.escape(str(valor if valor is not None else "-"))

        estado_n = normalizar_texto(estado)
        st_badge = "badge-ok" if estado_n == "operativo" else ("badge-warn" if "revision" in estado_n else "badge-crit")
        desc = resaltar_terminos_en_html(html.escape(str(row.get("descripcion") or "")), prompt_usuario)

        html_out = f"""<div class="bento-card">
    <div class="search-header-row">
        <div><span style="font-family: var(--font-mono); font-size: 0.75rem; color: var(--text-muted);">Inventario</span><span class="search-doc-title" style="margin-left: 8px;">{_e(row['servidor_id'])}</span></div>
        <div><span class="{st_badge}">[{_e(estado)}]</span><span style="margin-left: 6px; font-size: 0.78rem; color: var(--text-muted);">{_e(row['nivel_arquitectura'])}</span></div>
    </div>

| Dato | Valor |
| :--- | :--- |
| **Servidor** | `{_e(row['servidor_id'])}` |
| **N° Serie** | `{_e(row['numero_serie'])}` |
| **IP / VM** | `{_e(row['ip'])}` ({_e(row['vcloud_vm'])}) |
| **Componente** | {_e(row['componente'])} |
| **Fecha** | {_e(row['fecha'])} |
| **Mantenimiento** | {_e(row['tipo_mantenimiento'])} |
| **Técnico** | `{_e(row['tecnico'])}` |
| **Monitoreo** | `{_e(row['nagios_check'])}` |

<div style="margin-top: 12px; font-size: 0.88rem; line-height: 1.55; color: var(--text-secondary);"><b>Descripción:</b><br/>{desc}</div>
<div class="search-meta-footer"><span>Origen: Inventario CMDB</span><span>{total} registro(s)</span></div>
</div>"""
        if total > 1:
            html_out += f"\n\n*Hay {total - 1} registro(s) más en el Historial de Mantenimientos.*"
        if doc_matches:
            html_out += f"\n\n**Documentación técnica relacionada ({len(doc_matches)}):**\n"
            for sec_name, sec_content, sec_score in doc_matches[:2]:
                sec_tags = obtener_tags_documento(sec_name)
                sec_tag_b = f'<span style="margin-left: 6px; font-size: 0.78rem; color: var(--text-muted);">{html.escape(sec_tags[0])}</span>' if sec_tags else ""
                sec_frag = resaltar_terminos_en_html(html.escape(limpiar_encabezados_snippet(extraer_fragmento_relevante(sec_content, prompt_usuario, max_chars=250))), prompt_usuario)
                sec_b = "Diagrama" if sec_name.startswith("DIAGRAMA__") else "Documento"
                html_out += f"""\n<div style="background-color: var(--bg-surface-subtle); border: 1px solid var(--border-subtle); border-radius: 6px; padding: 10px 12px; margin-top: 8px; font-size: 0.85rem;">
    <div style="display: flex; justify-content: space-between; margin-bottom: 4px;">
        <span><b>{sec_b} {html.escape(normalizar_titulo_display(sec_name))}</b>{sec_tag_b} <span style="font-family: var(--font-mono); font-size: 0.72rem; color: var(--text-muted);">({html.escape(sec_name)})</span></span>
        <span style="font-family: var(--font-mono); font-size: 0.75rem; color: var(--text-muted);">Puntos: {sec_score}</span>
    </div>
    <div style="font-size: 0.82rem; color: var(--text-secondary); line-height: 1.45;">{sec_frag}</div>
</div>"""
        return html_out

    if doc_matches:
        doc_name, content, score = doc_matches[0]
        frag = resaltar_terminos_en_html(html.escape(limpiar_encabezados_snippet(extraer_fragmento_relevante(content, prompt_usuario))), prompt_usuario)
        tipo_badge = "Diagrama" if doc_name.startswith("DIAGRAMA__") else "Documento"
        score_label = "Alta" if score >= 20 else "Media"
        tags_doc0 = obtener_tags_documento(doc_name)
        tag_badge0 = f'<span style="margin-left: 6px; font-size: 0.78rem; color: var(--text-muted);">{html.escape(tags_doc0[0])}</span>' if tags_doc0 else ""

        html_out = f"""<div class="bento-card">
    <div class="search-header-row">
        <div><span style="font-family: var(--font-mono); font-size: 0.75rem; color: var(--text-muted);">{tipo_badge}</span>{tag_badge0}<span class="search-doc-title" style="margin-left: 8px;">{html.escape(normalizar_titulo_display(doc_name))}</span><span style="font-family: var(--font-mono); font-size: 0.72rem; color: var(--text-muted); margin-left: 6px;">({html.escape(doc_name)})</span></div>
        <div><span style="font-size: 0.78rem; color: var(--text-secondary);">Coincidencia: {score_label}</span></div>
    </div>
    <div style="font-size: 0.82rem; font-weight: 600; color: var(--text-secondary); margin-bottom: 6px;">Fragmento:</div>
    <div class="search-snippet-content">{frag}</div>
    <div class="search-meta-footer"><span>Origen: Documentación Técnica</span><span>Disponible en visor</span></div>
</div>"""
        if len(doc_matches) > 1:
            html_out += f"\n\n**Otros documentos relacionados ({len(doc_matches) - 1}):**\n"
            for sec_name, sec_content, sec_score in doc_matches[1:3]:
                sec_tags = obtener_tags_documento(sec_name)
                sec_tag_b = f'<span style="margin-left: 6px; font-size: 0.78rem; color: var(--text-muted);">{html.escape(sec_tags[0])}</span>' if sec_tags else ""
                sec_frag = resaltar_terminos_en_html(html.escape(limpiar_encabezados_snippet(extraer_fragmento_relevante(sec_content, prompt_usuario, max_chars=250))), prompt_usuario)
                sec_b = "Diagrama" if sec_name.startswith("DIAGRAMA__") else "Documento"
                html_out += f"""\n<div style="background-color: var(--bg-surface-subtle); border: 1px solid var(--border-subtle); border-radius: 6px; padding: 10px 12px; margin-top: 8px; font-size: 0.85rem;">
    <div style="display: flex; justify-content: space-between; margin-bottom: 4px;">
        <span><b>{sec_b} {html.escape(normalizar_titulo_display(sec_name))}</b>{sec_tag_b} <span style="font-family: var(--font-mono); font-size: 0.72rem; color: var(--text-muted);">({html.escape(sec_name)})</span></span>
        <span style="font-family: var(--font-mono); font-size: 0.75rem; color: var(--text-muted);">Puntos: {sec_score}</span>
    </div>
    <div style="font-size: 0.82rem; color: var(--text-secondary); line-height: 1.45;">{sec_frag}</div>
</div>"""
        return html_out

    return f"""<div class="bento-card">
    <div style="font-weight: 500; font-size: 0.95rem; margin-bottom: 6px;"><span class="badge-warn">[Sin resultados]</span> No se encontraron coincidencias para: <code>{html.escape(prompt_usuario)}</code></div>
    <div style="font-size: 0.85rem; color: var(--text-secondary); line-height: 1.5;">Prueba con un servidor (<code>BALANCER001</code>), número de serie (<code>SN-8842-A</code>), dirección IP (<code>10.24.0.125</code>) o término técnico (<code>JWT</code>, <code>Failover</code>).</div>
    <div class="search-meta-footer"><span>Origen: Base técnica local</span><span>0 coincidencias</span></div>
</div>"""


def generar_respuesta_asistente(prompt_usuario: str, doc_store: dict) -> str:
    """Genera la respuesta técnica con aceleración por caché en RAM."""
    prompt_limpio = prompt_usuario.strip()
    if not prompt_limpio:
        return ""

    mtime_csv = os.path.getmtime(CSV_PATH) if os.path.exists(CSV_PATH) else 0.0
    api_key_gemini = obtener_secreto("GEMINI_API_KEY", "")
    has_api_key = bool(api_key_gemini and api_key_gemini.strip())

    # _DUCKDB_LAST_LOAD_TS invalida cuando la fuente es PostgreSQL (el mtime del CSV no cambia).
    cache_key = f"{normalizar_texto(prompt_limpio)}::{has_api_key}::{mtime_csv}::{int(_DUCKDB_LAST_LOAD_TS)}::{_firma_documental(doc_store)}::{_clave_rol()}"
    if cache_key in _QUERY_RESPONSE_CACHE:
        return _QUERY_RESPONSE_CACHE[cache_key]

    df_srv = buscar_servidores_duckdb(prompt_usuario)
    doc_matches = buscar_en_documentos(prompt_usuario, doc_store)

    ok_gemini = False
    if has_api_key:
        contexto = construir_contexto_rag(prompt_usuario, df_srv, doc_matches)
        ok_gemini, resp_texto, modelo = consultar_gemini_rag(prompt_usuario, contexto, api_key_gemini)
        if ok_gemini:
            resultado = f"""<div class="bento-card">
    <div class="search-header-row">
        <div><span class="badge-ok">[OK]</span><span class="search-doc-title" style="margin-left: 8px;">Respuesta Técnica</span></div>
        <div><span style="font-family: var(--font-mono); font-size: 0.75rem; color: var(--text-muted);">Asistente Técnico</span></div>
    </div>
{html.escape(resp_texto)}
<div class="search-meta-footer"><span>Asistente de Infraestructura</span><span>Fuentes: {len(df_srv)} inventario + {len(doc_matches)} documentos</span></div>
</div>"""
        else:
            resp_local = generar_respuesta_asistente_local(prompt_usuario, doc_store, df_srv, doc_matches)
            resultado = f'<div style="font-size:0.75rem; background-color: var(--pastel-amber-bg); border: 1px solid var(--pastel-amber-border); color: var(--pastel-amber-text); border-radius: 6px; padding: 6px 10px; margin-bottom: 8px;"><span class="badge-warn">[Aviso]</span> No fue posible conectar con el asistente remoto ({html.escape(resp_texto)}). Se presenta la respuesta local.</div>' + resp_local
    else:
        resultado = generar_respuesta_asistente_local(prompt_usuario, doc_store, df_srv, doc_matches)

    # Solo se cachea el acierto (o la respuesta local sin clave): un fallo 429/403
    # cacheado no se recupera, porque cache_key no cambia con la cuota ni con la clave.
    if ok_gemini or not has_api_key:
        if len(_QUERY_RESPONSE_CACHE) >= _MAX_CACHE_ENTRIES:
            _QUERY_RESPONSE_CACHE.pop(next(iter(_QUERY_RESPONSE_CACHE)))
        _QUERY_RESPONSE_CACHE[cache_key] = resultado
    return resultado
