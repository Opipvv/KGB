"""
Módulo desacoplado de renderizado para el Panel Lateral (Sidebar).
Gestiona la navegación central por módulos de la aplicación, información de sesión,
ingesta documental con categorización obligatoria y bóveda de credenciales.
"""
import os
import io
import html
import zipfile
import streamlit as st

from core.procesador import (
    SUPPORTED_EXTENSIONS,
    normalizar_nombre_archivo,
    limpiar_cache_documentos,
    cargar_documentos_locales,
    procesar_e_ingestar_binario,
    leer_entrada_zip_segura,
)
from core.configuracion import MAX_SUBIDA_BYTES, MAX_ENTRADA_BYTES, MAX_LOTE_BYTES
from core.tags import (
    obtener_categorias_disponibles,
    asignar_tags_documento,
)
from core.motor import limpiar_cache_consultas
from core.auth import cerrar_sesion, tiene_permiso
from core.vault import (
    listar_secretos_disponibles,
    guardar_secreto,
    eliminar_secreto,
    ErrorBoveda,
)
from core.notificaciones import renderizar_notificaciones_sidebar

# Extensiones que acepta la ingesta directa (antes el `type=` del widget). El
# widget ya no lo declara: esa validación corre ANTES del script dentro de
# Streamlit y un archivo con otra extensión reventaba el run con
# StreamlitAPIException sin capturar. El mismo filtro vive ahora en el loop.
EXT_SUBIDAS = (".pdf", ".docx", ".xlsx", ".csv", ".txt", ".md", ".pptx", ".png", ".jpg", ".jpeg", ".svg", ".webp", ".zip")


def renderizar_sidebar(user_act: dict, doc_store: dict) -> str:
    """Renderiza el panel lateral: navegación principal por módulos, usuario, ingesta y bóveda."""
    with st.sidebar:
        # Sidebar colapsable: si está colapsado, ocultar todo el contenido y retornar temprano.
        if st.session_state.get("sidebar_colapsado", False):
            st.markdown("""
            <style>
            [data-testid="stSidebar"] { display: none !important; }
            .stApp, [data-testid="stAppViewContainer"] { margin-left: 0 !important; }
            </style>
            """, unsafe_allow_html=True)
            return st.session_state.get("nav_seccion_activa", "Consultas y Búsqueda")

        # 1. Selector de Modo Claro / Modo Oscuro
        def _cb_cambiar_tema_sidebar():
            nuevo = st.session_state.get("segmented_theme_sidebar")
            if nuevo in ("Claro", "Oscuro"):
                st.session_state["tema_visual"] = nuevo
                st.session_state["seg_theme_login"] = nuevo
            else:
                st.session_state["segmented_theme_sidebar"] = st.session_state.get("tema_visual", "Claro")

        tema_act_sb = st.session_state.get("tema_visual", "Claro")
        if "segmented_theme_sidebar" not in st.session_state or st.session_state["segmented_theme_sidebar"] not in ("Claro", "Oscuro"):
            st.session_state["segmented_theme_sidebar"] = tema_act_sb

        col_th_lbl, col_th_ctl = st.columns([1.1, 2.2], vertical_alignment="center")
        with col_th_lbl:
            st.markdown('<span style="font-size:0.75rem; color:var(--text-secondary); font-weight:500;">Tema:</span>', unsafe_allow_html=True)
        with col_th_ctl:
            st.segmented_control(
                "Tema:",
                options=["Claro", "Oscuro"],
                key="segmented_theme_sidebar",
                on_change=_cb_cambiar_tema_sidebar,
                label_visibility="collapsed"
            )

        st.markdown("<div style='height:6px;'></div>", unsafe_allow_html=True)

        # 2. Información de Sesión y Logout
        with st.container(border=True):
            col_u_info, col_u_out = st.columns([2.2, 1.1], vertical_alignment="center")
            with col_u_info:
                rol = user_act.get("rol", "")
                rol_clase = {"Administrador": "badge-rol-admin", "Operador": "badge-rol-operador", "Auditor": "badge-rol-auditor"}.get(rol, "badge-rol-auditor")
                rol_etiqueta = {"Administrador": "ADMIN", "Operador": "OPER", "Auditor": "AUD"}.get(rol, rol[:3].upper())
                st.markdown(
                    f'<span style="display:inline-flex; align-items:center; gap:8px; line-height:1;">'
                    f'<span style="display:inline-flex; align-items:center; justify-content:center; width:22px; height:22px; color:var(--text-secondary); flex-shrink:0;">'
                    f'<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M19 21v-2a4 4 0 0 0-4-4H9a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/></svg>'
                    f'</span>'
                    f'<span style="font-family:var(--font-mono); font-size:0.82rem; font-weight:600; color:var(--text-primary);">{user_act.get("username", "usuario")}</span>'
                    f'<span class="{rol_clase}" style="padding:1px 6px;margin-left:6px;">[{rol_etiqueta}]</span>'
                    f'</span>',
                    unsafe_allow_html=True
                )
            with col_u_out:
                if st.button("Salir", width="stretch", key="btn_logout_sidebar", help="Cerrar sesión"):
                    cerrar_sesion()

        st.markdown("<div style='height:8px;'></div>", unsafe_allow_html=True)

        # 3. Navegación Principal (Módulos de Trabajo)
        st.markdown('<div style="font-size:0.7rem; font-weight:600; opacity:0.65; margin-bottom:6px;">Menú</div>', unsafe_allow_html=True)

        # Opciones estables: la etiqueta es el valor guardado, para que
        # Streamlit no resetee la radio si la etiqueta deja de existir.
        opciones_nav = [
            "Consultas y Búsqueda",
            "Arquitectura",
            "Historial de Mantenimientos",
            "Documentación Técnica",
            "Plantillas y Runbooks",
            "Modo Lectura",
        ]
        # Administración: solo para quien gestiona usuarios o audita accesos.
        if tiene_permiso("puede_gestionar_usuarios") or tiene_permiso("puede_ver_auditoria"):
            opciones_nav.append("Administración")

        if st.session_state.pop("_ir_consola", False):
            st.session_state["nav_seccion_activa"] = opciones_nav[0]

        # Si la sección guardada ya no existe para este rol, volver al inicio.
        if st.session_state.get("nav_seccion_activa") not in opciones_nav:
            st.session_state["nav_seccion_activa"] = opciones_nav[0]

        seccion_sel = st.radio(
            "Navegación Principal",
            options=opciones_nav,
            key="nav_seccion_activa",
            label_visibility="collapsed"
        )

        st.markdown('<div style="font-size:0.7rem; font-weight:600; opacity:0.65; margin:14px 0 6px 0;">Herramientas</div>', unsafe_allow_html=True)

        # 4. Ingesta de Archivos
        st.session_state.setdefault("uploader_key_ver", 0)
        with st.expander("Subir Archivos", expanded=False):
            if not tiene_permiso("puede_ingestar_archivos"):
                st.caption("Tu rol no permite subir archivos.")
                uploaded_files = None
            else:
                uploaded_files = st.file_uploader(
                    "Arrastra archivos o un paquete .zip:",
                    accept_multiple_files=True,
                    label_visibility="collapsed",
                    key=f"uploader_files_{st.session_state.uploader_key_ver}"
                )
            if uploaded_files:
                st.markdown(f"""
                <div style="background:var(--bg-surface);border:1px solid var(--border-medium);border-radius:6px;padding:8px 10px;margin:8px 0 6px 0;font-size:0.8rem;">
                    <div style="margin-top:4px;color:var(--text-secondary);">Archivos a subir: <b>{len(uploaded_files)} archivo(s)</b>.</div>
                </div>
                """, unsafe_allow_html=True)

                cats_disp = obtener_categorias_disponibles()
                cat_seleccionadas = []

                if not cats_disp:
                    st.caption("Aún no hay categorías. Escribe una para clasificar el/los documento(s):")
                    nueva_cat_input = st.text_input("Nueva Categoría (*):", key=f"sb_nueva_cat_ini_{st.session_state.uploader_key_ver}")
                    if nueva_cat_input.strip():
                        cat_seleccionadas = [nueva_cat_input.strip()]
                else:
                    modo_cat = st.radio("Clasificación:", ["Usar Existente", "Crear Nueva"], horizontal=True, key=f"sb_radio_modo_cat_{st.session_state.uploader_key_ver}")
                    if modo_cat == "Usar Existente":
                        cat_seleccionadas = st.multiselect("Categoría(s) Existente(s) (*):", options=cats_disp, key=f"sb_ms_cat_exist_{st.session_state.uploader_key_ver}")
                    else:
                        nueva_cat_input = st.text_input("Nombre de Nueva Categoría (*):", key=f"sb_nueva_cat_input_{st.session_state.uploader_key_ver}")
                        if nueva_cat_input.strip():
                            cat_seleccionadas = [nueva_cat_input.strip()]

                col_conf_up, col_canc_up = st.columns([2.4, 1.1])
                with col_conf_up:
                    btn_confirmar_subida = st.button("Subir y Clasificar", type="primary", width="stretch", key="btn_confirmar_ingesta_tags")
                with col_canc_up:
                    if st.button("Cancelar", width="stretch", key="btn_cancelar_ingesta"):
                        st.session_state["uploader_key_ver"] += 1
                        st.rerun()

                if btn_confirmar_subida:
                    if not tiene_permiso("puede_ingestar_archivos"):
                        st.error("Tu rol no permite subir archivos.")
                    # Un lote sólo de ZIP no exige categoría elegida: cada paquete
                    # aporta la suya, derivada del nombre de la carpeta comprimida.
                    elif not cat_seleccionadas and any(
                            os.path.splitext(normalizar_nombre_archivo(uf.name))[1].lower() != ".zip"
                            for uf in uploaded_files):
                        st.warning("Elige una categoría existente o escribe una nueva para continuar.")
                    else:
                        autor_act = f"{user_act.get('username', 'Técnico')} ({user_act.get('rol', 'Operador')})"
                        proc_cnt, new_cnt, upd_cnt = 0, 0, 0
                        cats_lote = list(cat_seleccionadas)
                        for uf in uploaded_files:
                            c_name = normalizar_nombre_archivo(uf.name)
                            ext_u = os.path.splitext(c_name)[1].lower()
                            if ext_u not in EXT_SUBIDAS:
                                st.warning(f"Se omitió '{c_name}': extensión no soportada.")
                                continue
                            if uf.size and uf.size > MAX_SUBIDA_BYTES:
                                st.warning(f"Se omitió '{c_name}': excede {MAX_SUBIDA_BYTES // (1024 * 1024)} MB.")
                                continue
                            buf = uf.getbuffer().tobytes()

                            if ext_u == ".zip":
                                # El nombre original del paquete (antes del snake_case)
                                # se usa como categoría de sus entradas: _limpiar_tags
                                # lo estandariza y lo registra si aún no existe.
                                cat_zip = os.path.splitext(os.path.basename(uf.name))[0].strip()
                                tags_zip = cat_seleccionadas + ([cat_zip] if cat_zip else [])
                                if cat_zip and cat_zip not in cats_lote:
                                    cats_lote.append(cat_zip)
                                try:
                                    with zipfile.ZipFile(io.BytesIO(buf)) as z:
                                        zip_cnt = 0
                                        bytes_lote = 0
                                        zip_detenido = False
                                        for zi in [i for i in z.infolist() if not i.is_dir()]:
                                            in_fn = os.path.basename(zi.filename)
                                            if not in_fn or in_fn.startswith(".") or "__MACOSX" in zi.filename:
                                                continue
                                            in_cl = normalizar_nombre_archivo(in_fn)
                                            if os.path.splitext(in_cl)[1].lower() not in SUPPORTED_EXTENSIONS:
                                                continue
                                            # Sin pre-chequeo de file_size declarado: es un dato del
                                            # paquete y puede mentir. leer_entrada_zip_segura limita
                                            # los bytes reales descomprimidos; el tope del lote suma
                                            # esos bytes, no los declarados.
                                            datos = leer_entrada_zip_segura(z, zi, MAX_ENTRADA_BYTES)
                                            if datos is None:
                                                st.warning(f"Se omitió '{in_fn}': excede {MAX_ENTRADA_BYTES // (1024 * 1024)} MB descomprimidos.")
                                                continue
                                            bytes_lote += len(datos)
                                            if bytes_lote > MAX_LOTE_BYTES:
                                                st.error(f"El paquete '{c_name}' supera {MAX_LOTE_BYTES // (1024 * 1024)} MB descomprimidos. Carga detenida.")
                                                zip_detenido = True
                                                break
                                            st_res, _ = procesar_e_ingestar_binario(
                                                in_cl, datos, doc_store,
                                                autor=autor_act, origen_detalle=f"Lote ZIP: {c_name}",
                                                tags=tags_zip
                                            )
                                            zip_cnt += 1
                                            proc_cnt += 1
                                            if st_res == "nuevo":
                                                new_cnt += 1
                                            elif st_res == "actualizado":
                                                upd_cnt += 1
                                        # Sin la bandera, tras "Carga detenida" se
                                        # mostraba también el toast verde de éxito.
                                        if not zip_detenido:
                                            st.toast(f"ZIP '{c_name}': {zip_cnt} archivos cargados.")
                                except Exception as e_z:
                                    st.error(f"No se pudo procesar el ZIP '{c_name}': {str(e_z)}")
                            else:
                                try:
                                    st_res, msg = procesar_e_ingestar_binario(
                                        c_name, buf, doc_store,
                                        autor=autor_act, origen_detalle="Carga en panel lateral",
                                        tags=cat_seleccionadas
                                    )
                                except Exception as e_dir:
                                    # Sin try, un fallo (p.ej. PG caído en la auditoría)
                                    # abortaba el lote entero y dejaba el uploader colgado.
                                    st.error(f"No se pudo procesar '{c_name}': {e_dir}")
                                    continue
                                proc_cnt += 1
                                if st_res == "nuevo":
                                    new_cnt += 1
                                    st.toast(f"{msg}")
                                elif st_res == "actualizado":
                                    upd_cnt += 1
                                    st.toast(f"{msg}")
                                elif st_res == "sin_cambios":
                                    asignar_tags_documento(c_name, cat_seleccionadas)
                                    st.toast(f"Categorías actualizadas: {c_name}")

                        limpiar_cache_consultas()
                        st.session_state["uploader_key_ver"] += 1
                        st.toast(f"{proc_cnt} archivo(s) clasificados en: {', '.join(cats_lote)}")
                        st.rerun()
        # 5. Herramientas del Sistema y Bóveda
        with st.expander("Herramientas y Bóveda", expanded=False):
            if st.button("Recargar Documentos", help="Recarga todos los documentos de data/docs/", width="stretch", key="btn_sidebar_reindexar"):
                limpiar_cache_documentos()
                cargar_documentos_locales(doc_store, force=True)
                limpiar_cache_consultas()
                st.toast("Documentos recargados.")
                st.rerun()

            if tiene_permiso("puede_ver_vault"):
                st.markdown("<div style='height:8px;'></div>", unsafe_allow_html=True)
                st.markdown("<b style='font-size:0.78rem;'>Credenciales (Bóveda):</b>", unsafe_allow_html=True)
                error_boveda = None
                try:
                    sec_list = listar_secretos_disponibles()
                except ErrorBoveda as eb:
                    error_boveda = str(eb)
                    sec_list = []

                if error_boveda:
                    st.error(f"Error en bóveda: {error_boveda}")
                    st.caption("Verifique que `VAULT_MASTER_KEY` en el archivo `.env` coincida con la clave original.")
                else:
                    cfg_cnt = sum(1 for s in sec_list if s["estado"] == "[CONFIGURADO]")
                    st.markdown(f"<div style='font-size:0.72rem;margin-bottom:8px;'>Estado: <b>{cfg_cnt} configurada(s)</b>.</div>", unsafe_allow_html=True)
                    for s in sec_list:
                        badge_s = '<span class="badge-ok" style="padding:1px 4px;">[Configurado]</span>' if s["estado"] == "[CONFIGURADO]" else '<span class="badge-tag" style="padding:1px 4px;">[No configurado]</span>'
                        prev_s = f"({html.escape(str(s['vista_previa']))})" if s['vista_previa'] != '-' else ""
                        st.markdown(f"<div style='font-size:0.72rem;padding:3px 0;display:flex;justify-content:space-between;align-items:center;'><span style='font-family:monospace;font-weight:600;'>{html.escape(str(s['clave']))}</span>{badge_s}</div><div style='font-size:0.75rem;margin-bottom:4px;'>Origen: {s['origen']} {prev_s}</div>", unsafe_allow_html=True)

                    st.markdown("<b style='font-size:0.75rem;'>Guardar Clave:</b>", unsafe_allow_html=True)
                    sel_k = st.selectbox("Seleccionar Llave:", [s["clave"] for s in sec_list] + ["OTRA_CLAVE_PERSONALIZADA"], key="sb_vault_sel_key", label_visibility="collapsed")
                    k_final = st.text_input("Nombre de la Clave:", value="", key="sb_vault_custom_key") if sel_k == "OTRA_CLAVE_PERSONALIZADA" else sel_k
                    if "vault_input_version" not in st.session_state:
                        st.session_state.vault_input_version = 0

                    v_val = st.text_input("Valor:", type="password", key=f"sb_vault_val_{st.session_state.vault_input_version}")
                    col_vs, col_vd = st.columns([2, 1])
                    with col_vs:
                        if st.button("Guardar Llave", width="stretch", type="primary", key="sb_btn_guardar_key"):
                            if not tiene_permiso("puede_editar_vault"):
                                st.error("Tu rol no permite administrar credenciales.")
                            elif not k_final.strip() or not v_val.strip():
                                st.error("Escribe un nombre y un valor.")
                            else:
                                try:
                                    if guardar_secreto(k_final.strip().upper(), v_val.strip()):
                                        st.toast(f"Clave '{k_final.strip().upper()}' guardada.")
                                        st.session_state.vault_input_version += 1
                                        st.rerun()
                                    else:
                                        st.error("No se pudo guardar la clave.")
                                except ErrorBoveda as eb:
                                    st.error(f"Error al guardar: {eb}")
                    with col_vd:
                        if st.button("Eliminar", width="stretch", key="sb_btn_eliminar_key", help="Elimina la clave de la bóveda"):
                            if not tiene_permiso("puede_editar_vault"):
                                st.error("Tu rol no permite administrar credenciales.")
                            elif k_final and k_final != "OTRA_CLAVE_PERSONALIZADA":
                                try:
                                    if eliminar_secreto(k_final.strip().upper()):
                                        st.toast(f"Clave '{k_final.strip().upper()}' eliminada.")
                                        st.rerun()
                                    else:
                                        st.error("No se pudo eliminar la clave.")
                                except ErrorBoveda as eb:
                                    st.error(f"Error al eliminar: {eb}")

        st.markdown("<div style='height:8px;'></div>", unsafe_allow_html=True)
        if st.button("≡ Colapsar menú", key="btn_colapsar_sidebar", width="stretch", help="Ocultar menú lateral para ganar espacio"):
            st.session_state["sidebar_colapsado"] = True
            st.rerun()

        renderizar_notificaciones_sidebar()

        return seccion_sel
