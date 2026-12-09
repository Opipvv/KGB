"""
Consola Principal de Infraestructura y Operaciones.
Orquestador central con navegación lateral desacoplada para maximizar el espacio del panel principal.
"""
import os
import logging
import pandas as pd
import streamlit as st

logger = logging.getLogger("infra_copilot.app")

# Streamlit ya recarga los módulos locales al detectar cambios; un reload
# manual en cada rerun destruiría los contadores de bloqueo de login,
# la conexión DuckDB y todos los lru_cache de core.*.

from core.estilos import cargar_estilos_css
from core.configuracion import CSV_PATH, ES_PRODUCCION
from core.preflight import problemas_de_entorno
from core.auth import (
    es_usuario_autenticado,
    obtener_usuario_actual,
    renderizar_pantalla_login,
)
from core.procesador import (
    cargar_documentos_locales,
    obtener_ruta_original,
)
from core.auditoria import inicializar_version_inicial_si_no_existe
from core.visor import renderizar_zen_studio
from core.manual import renderizar_manual_usuario
from core.ui_sidebar import renderizar_sidebar
from core.ui_consultas import renderizar_modulo_consultas
from core.ui_mantenimientos import renderizar_modulo_mantenimientos
from core.ui_documentos import renderizar_pestana_documentacion
from core.ui_plantillas import renderizar_pestana_plantillas
from core.ui_arquitectura import renderizar_seccion_arquitectura, procesar_parametros_arquitectura
from core.ui_administracion import renderizar_administracion
from core.estado import iniciar_servicio_estado


@st.cache_data(show_spinner=False, ttl=60)
def obtener_dataframe_mantenimientos(mtime: float) -> pd.DataFrame:
    """Carga en caché los mantenimientos de la CMDB desde PostgreSQL o CSV local.

    El mtime del CSV invalida al instante en modo local; el ttl refresca los
    datos servidos por PostgreSQL, que no modifican ningún archivo local.
    """
    from core.db import es_postgres_disponible, obtener_mantenimientos_pg_df
    if es_postgres_disponible():
        try:
            df_pg = obtener_mantenimientos_pg_df()
            if not df_pg.empty:
                return df_pg
        except Exception:
            pass

    if os.path.exists(CSV_PATH):
        try:
            return pd.read_csv(CSV_PATH)
        except Exception:
            return pd.DataFrame()
    return pd.DataFrame()


# -------------------------------------------------------------
# 1. CONFIGURACIÓN Y ESTILOS
# -------------------------------------------------------------
@st.cache_resource(show_spinner=False)
def _aplicar_migraciones_core() -> list:
    """Aplica las migraciones de esquema una sola vez por proceso (solo con PG activo)."""
    from core.db import obtener_engine
    from core.migraciones import aplicar_migraciones
    from core.configuracion import ES_PRODUCCION

    engine = obtener_engine()
    if engine is None:
        return []
    try:
        return aplicar_migraciones(engine)
    except Exception as e:
        logger.error(f"[MIGRACIONES] Error al aplicar migraciones: {e}")
        if ES_PRODUCCION:
            raise
        return []


def _aplicar_migraciones_una_vez() -> list:
    """No cachear el resultado con PG caído: Docker levanta la app y la BD a la vez
    y el primer sondeo (timeout 3s) puede perderse; se reintenta en el próximo rerun."""
    from core.db import es_postgres_disponible
    if not es_postgres_disponible():
        return []
    return _aplicar_migraciones_core()


def _verificar_entorno() -> None:
    """En produccion corta el arranque si falta configuracion o PostgreSQL.

    Sin este corte la consola muestra el login y falla recien al autenticar
    (auditoria) o al abrir la boveda, sin decir que el despliegue esta incompleto.
    """
    if "entorno_faltan" not in st.session_state:
        st.session_state.entorno_faltan = problemas_de_entorno()
    faltan = st.session_state.entorno_faltan
    if not faltan:
        return
    st.error("La consola no inicia: la configuración de producción está incompleta.")
    st.markdown("\n".join(f"- {motivo}" for motivo in faltan))
    st.caption("Revise .env.example y los logs del contenedor.")
    st.stop()


st.set_page_config(page_title="Consola de Infraestructura y Operaciones", layout="wide", initial_sidebar_state="expanded")
if ES_PRODUCCION:
    # En produccion el usuario ve un mensaje generico; la traza queda en el log.
    try:
        st.set_option("client.showErrorDetails", "none")
    except Exception:
        pass
tema_actual_app = st.session_state.get("tema_visual", "Claro")
# Health check para balanceadores de carga y Docker (sin autenticacion).
if str(st.query_params.get("health") or "").strip() == "check":
    st.markdown("OK")
    st.stop()
st.markdown(cargar_estilos_css(tema_actual_app), unsafe_allow_html=True)
st.markdown('<div class="accent-top-bar"></div>', unsafe_allow_html=True)

# Atajos de teclado globales: g+d documentos, g+c consultas, g+a arquitectura,
# g+p plantillas, g+m modo lectura. Escriben en ?nav= y app.py las procesa.
st.html("""
<script>
(function() {
    var mapa = {
        'd': 'Documentación Técnica',
        'c': 'Consultas y Búsqueda',
        'a': 'Arquitectura',
        'p': 'Plantillas y Runbooks',
        'm': 'Modo Lectura'
    };
    var secuencia = [];
    document.addEventListener('keydown', function(e) {
        if (e.target.tagName && /INPUT|TEXTAREA|SELECT/.test(e.target.tagName)) return;
        secuencia.push(e.key.toLowerCase());
        if (secuencia.length > 2) secuencia.shift();
        if (secuencia.join('') === 'gd') {
            e.preventDefault();
            var url = new URL(window.location);
            url.searchParams.set('nav', 'Documentación Técnica');
            window.history.replaceState(null, '', url.pathname + '?' + url.searchParams.toString());
        } else if (secuencia.join('') === 'gc') {
            e.preventDefault();
            var url = new URL(window.location);
            url.searchParams.set('nav', 'Consultas y Búsqueda');
            window.history.replaceState(null, '', url.pathname + '?' + url.searchParams.toString());
        } else if (secuencia.join('') === 'ga') {
            e.preventDefault();
            var url = new URL(window.location);
            url.searchParams.set('nav', 'Arquitectura');
            window.history.replaceState(null, '', url.pathname + '?' + url.searchParams.toString());
        } else if (secuencia.join('') === 'gp') {
            e.preventDefault();
            var url = new URL(window.location);
            url.searchParams.set('nav', 'Plantillas y Runbooks');
            window.history.replaceState(null, '', url.pathname + '?' + url.searchParams.toString());
        } else if (secuencia.join('') === 'gm') {
            e.preventDefault();
            var url = new URL(window.location);
            url.searchParams.set('nav', 'Modo Lectura');
            window.history.replaceState(null, '', url.pathname + '?' + url.searchParams.toString());
        }
    });
})();
</script>
""", unsafe_allow_javascript=True)
_verificar_entorno()
_aplicar_migraciones_una_vez()
iniciar_servicio_estado()

# 1.1 Vista Directa del Manual en Nueva Pestaña del Navegador (?view=manual)
if st.query_params.get("view") == "manual" or st.query_params.get("manual") == "1":
    if st.session_state.pop("_ir_consola", False):
        try:
            st.query_params.clear()
        except Exception:
            pass
        st.session_state["nav_seccion_activa"] = "Consultas y Búsqueda"
        st.rerun()
    st.markdown('<style>[data-testid="stSidebar"], [data-testid="stSidebarCollapsedControl"] { display: none; }</style>', unsafe_allow_html=True)
    renderizar_manual_usuario()
    st.stop()

# -------------------------------------------------------------
# 2. CONTROL DE AUTENTICACIÓN RBAC
# -------------------------------------------------------------
if not es_usuario_autenticado():
    renderizar_pantalla_login()
    st.stop()

# -------------------------------------------------------------
# 3. INICIALIZACIÓN DE ESTADO Y ALMACÉN DOCUMENTAL
# -------------------------------------------------------------
st.session_state.setdefault("historial_busquedas", [])

if "doc_store" not in st.session_state:
    st.session_state.doc_store = {}
    cargar_documentos_locales(st.session_state.doc_store)

# Clic en el diagrama de arquitectura: el iframe solo puede hablar por la URL.
procesar_parametros_arquitectura(st.session_state.doc_store)

# 3.1 Modo Zen Studio (Lector Inmersivo de Documentos)
# 3.1.1 Atajos de teclado del Zen Studio (parámetros de URL enviados por JS del visor).
_zen_nav = str(st.query_params.get("zen_nav") or "").strip()
if _zen_nav and st.session_state.get("zen_studio_activo"):
    docs = sorted(st.session_state.doc_store.keys())
    doc_actual = st.session_state.get("zen_doc_sel", "")
    idx_actual = docs.index(doc_actual) if doc_actual in docs else 0
    if _zen_nav == "next" and docs:
        st.session_state["zen_doc_sel"] = docs[(idx_actual + 1) % len(docs)]
    elif _zen_nav == "prev" and docs:
        st.session_state["zen_doc_sel"] = docs[(idx_actual - 1) % len(docs)]
    elif _zen_nav == "exit":
        st.session_state["zen_studio_activo"] = False
        st.session_state["nav_seccion_activa"] = "Consultas y Búsqueda"
    elif _zen_nav in ("font_bigger", "font_smaller", "font_reset"):
        _tamanos = ["Compacto (13px)", "Normal (15px)", "Grande (17px)"]
        actual = st.session_state.get("zen_font_size_selector", "Normal (15px)")
        idx = _tamanos.index(actual) if actual in _tamanos else 1
        if _zen_nav == "font_bigger":
            st.session_state["zen_font_size_selector"] = _tamanos[min(idx + 1, len(_tamanos) - 1)]
        elif _zen_nav == "font_smaller":
            st.session_state["zen_font_size_selector"] = _tamanos[max(idx - 1, 0)]
        else:
            st.session_state["zen_font_size_selector"] = "Normal (15px)"
    try:
        st.query_params.clear()
    except Exception:
        pass
    st.rerun()

if st.session_state.get("zen_studio_activo") and st.session_state.get("zen_doc_sel"):
    doc_z = st.session_state["zen_doc_sel"]
    if doc_z in st.session_state.doc_store:
        cont_z = st.session_state.doc_store[doc_z]
        hist_z = inicializar_version_inicial_si_no_existe(doc_z, cont_z)
        u_ver_z = len(hist_z)
        u_edit_z = hist_z[-1]["autor"] if hist_z else "Técnico"
        u_time_z = hist_z[-1]["timestamp"] if hist_z else "N/A"
        ruta_orig_z = obtener_ruta_original(doc_z, cont_z)
        renderizar_zen_studio(doc_z, cont_z, ruta_orig_z, u_ver_z, u_edit_z, u_time_z, st.session_state.doc_store)
        st.stop()
    else:
        st.session_state["zen_studio_activo"] = False

# Atajos de teclado globales: leer ?nav= y cambiar la sección activa.
_nav_global = str(st.query_params.get("nav") or "").strip()
if _nav_global:
    try:
        st.query_params.clear()
    except Exception:
        pass
    st.session_state["nav_seccion_activa"] = _nav_global
    st.rerun()

# -------------------------------------------------------------
# 4. PANEL LATERAL (SIDEBAR) - NAVEGACIÓN Y CONTROL
# -------------------------------------------------------------
user_act = obtener_usuario_actual()
mtime_csv = os.path.getmtime(CSV_PATH) if os.path.exists(CSV_PATH) else 0.0
df_mantenimientos_cache = obtener_dataframe_mantenimientos(mtime_csv)

# Botón de toggle de sidebar: se muestra solo cuando está colapsado, para expandirlo.
if st.session_state.get("sidebar_colapsado", False):
    if st.button("≡ Expandir menú", key="btn_expandir_sidebar", width="stretch", help="Mostrar menú lateral"):
        st.session_state["sidebar_colapsado"] = False
        st.rerun()

seccion_activa = renderizar_sidebar(user_act, st.session_state.doc_store)

# -------------------------------------------------------------
# 5. ENRUTAMIENTO DEL PANEL PRINCIPAL (ESPACIO 100% ENFOCADO)
# -------------------------------------------------------------
if "Consultas" in seccion_activa:
    renderizar_modulo_consultas(st.session_state.doc_store)

elif "Mantenimientos" in seccion_activa or "CMDB" in seccion_activa:
    renderizar_modulo_mantenimientos(df_mantenimientos_cache)

elif "Arquitectura" in seccion_activa:
    renderizar_seccion_arquitectura()

elif "Documentación" in seccion_activa:
    renderizar_pestana_documentacion(st.session_state.doc_store)

elif "Plantillas" in seccion_activa or "Runbook" in seccion_activa:
    renderizar_pestana_plantillas(st.session_state.doc_store)

elif "Administraci" in seccion_activa:
    renderizar_administracion()

elif "Zen" in seccion_activa or "Lectura" in seccion_activa:
    doc_zen_def = st.session_state.get("zen_doc_sel") or (sorted(st.session_state.doc_store.keys())[0] if st.session_state.doc_store else None)
    if doc_zen_def and doc_zen_def in st.session_state.doc_store:
        st.session_state["zen_studio_activo"] = True
        st.session_state["zen_doc_sel"] = doc_zen_def
        st.rerun()
    else:
        st.warning("No hay documentos para previsualizar en Modo Lectura.")
