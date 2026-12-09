"""
Módulo desacoplado de renderizado para la Pestaña de Gestión Documental y Diagramas.
Encapsula el visor interactivo (Side-by-Side, auditoría, diff y rollback), el editor activo (Excel/Markdown)
y la consola de clasificación taxonómica masiva en lote.
"""
import os
import shutil
import time
import datetime
import html
import pandas as pd
import streamlit as st

from core.visor import renderizar_lado_a_lado
from core.procesador import (
    IMAGE_EXTENSIONS,
    normalizar_titulo_display,
    sanitizar_nombre_descarga,
    obtener_ruta_original,
    limpiar_cache_documentos,
    obtener_tags_frontmatter,
    reconstruir_frontmatter_con_tags,
    indexar_tags_documento,
)
from core.tags import (
    obtener_categorias_disponibles,
    obtener_tags_documento,
    asignar_tags_documento,
    obtener_documentos_sin_categoria,
    sugerir_categoria_documento,
    asignar_tags_en_lote,
)
from core.auditoria import (
    inicializar_version_inicial_si_no_existe,
    guardar_nueva_version,
    guardar_nueva_version_excel,
    obtener_contenido_version,
    obtener_bytes_snapshot,
    cargar_hoja_excel_dataframe,
    obtener_nombres_hojas_excel,
    generar_diff_texto,
    obtener_todos_los_eventos_auditoria,
    obtener_fecha_carga_documento,
)
from core.motor import limpiar_cache_consultas
from core.auth import tiene_permiso
from core.configuracion import DOCS_DIR, HISTORY_DIR
from excel_cleaner import procesar_excel_limpio


def _renderizar_boton_descarga(doc_name: str, version: int, contenido_md: str = "", snapshot_excel: str | None = None, key: str = "", desde_historial: bool = False):
    """Helper unificado para renderizado de botones de descarga de archivos Markdown y Excel.

    `desde_historial` impide el fallback al archivo actual: una versión antigua
    sin snapshot de Excel entregaría los bytes de HOY etiquetados como vN.
    """
    es_x = doc_name.lower().endswith(('.xlsx', '.xls'))
    if es_x:
        b_xl = None
        if snapshot_excel:
            b_xl = obtener_bytes_snapshot(doc_name, snapshot_excel)
        elif not desde_historial:
            p = os.path.join(DOCS_DIR, doc_name)
            b_xl = open(p, "rb").read() if os.path.exists(p) else None
        if b_xl:
            st.download_button(
                label=f"Descargar Versión v{version} (.xlsx)",
                data=b_xl,
                file_name=sanitizar_nombre_descarga(doc_name, version, ".xlsx"),
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                width="stretch",
                key=key
            )
        elif desde_historial:
            st.caption("Esta versión no conserva el archivo Excel.")
    else:
        st.download_button(
            label=f"Descargar Versión v{version} (.md)",
            data=contenido_md.encode("utf-8"),
            file_name=sanitizar_nombre_descarga(doc_name, version, ".md"),
            mime="text/markdown",
            width="stretch",
            key=key
        )


def _invalidar_widgets_doc(doc_name: str) -> None:
    """Descarta widgets de edición de un documento para que no conserven selección
    ni texto previo tras un rollback o una clasificación en lote."""
    for clave in (f"textarea_edit_{doc_name}", f"ms_tags_edit_{doc_name}",
                  f"ms_tags_edit_xl_{doc_name}"):
        st.session_state.pop(clave, None)


def renderizar_pestana_documentacion(doc_store: dict):
    """Renderiza la pestaña completa de Documentación Técnica estructurada en 3 subpestañas."""
    st.subheader("Documentos y Diagramas")
    st.caption("Ve el documento y su archivo original, edita y revisa el historial de cambios.")

    if not doc_store:
        st.warning("No hay documentos todavía.")
        st.info("Suba archivos desde el panel lateral (Subir Archivos) o cree un documento desde Plantillas y Runbooks.")
        return

    todos_docs = sorted(list(doc_store.keys()))
    docs_pendientes = obtener_documentos_sin_categoria(todos_docs)
    cats_disp_t3 = obtener_categorias_disponibles()

    lbl_lote = f"Clasificación en Lote ({len(docs_pendientes)} pendientes)" if docs_pendientes else "Clasificación en Lote"
    pestaña_activa = st.radio(
        "Sección:",
        ["Ver Documentos", "Editar Documento", lbl_lote],
        key="pestana_documentos_activa",
        horizontal=True,
        label_visibility="collapsed",
    )

    # -------------------------------------------------------------
    # SUBPESTAÑA 1: VISOR Y EXPLORADOR DOCUMENTAL
    # -------------------------------------------------------------
    if pestaña_activa == "Ver Documentos":
        mapa_fechas = {d: obtener_fecha_carga_documento(d) for d in doc_store.keys()}
        fechas_v = [f for f in mapa_fechas.values() if f]
        min_doc_d = min(fechas_v) if fechas_v else datetime.date.today()

        opts_cat_t3 = ["Todas", "[Sin Categoría]"]
        opts_cat_t3.extend(cats_disp_t3)

        # Valor estable: el recuento dentro del label cambiaba la opción guardada
        # y Streamlit volvía a "Todas" sin avisar al clasificar un documento.
        def _fmt_cat_op(c):
            return f"[Sin Categoría] ({len(docs_pendientes)} pendientes)" if c == "[Sin Categoría]" else c

        # Fila de filtros unificada: categoría, tipo y rango de fechas en una sola fila
        col_f1, col_f2, col_f3, col_t4_s = st.columns([1.5, 1.5, 1.0, 3.0], gap="small", vertical_alignment="bottom")
        with col_f1:
            filtro_cat_t3 = st.selectbox("Categoría:", opts_cat_t3, key="tab4_cat_selector", format_func=_fmt_cat_op)
        with col_f2:
            filtro_t4 = st.selectbox("Tipo:", ["Todos", "Diagramas", "Excel", "Documentos", "Markdown"], key="tab4_type_selector")
        with col_f3:
            rango_fecha_doc = st.date_input(
                "Rango de Fechas:",
                value=(),
                min_value=min_doc_d,
                max_value=datetime.date.today(),
                key="tab4_date_range_selector",
            )

        # Filtro que llega del diagrama de arquitectura (clic en un servicio).
        rel_arq = st.session_state.get("arq_docs_relacionados")
        docs_rel = (rel_arq or {}).get("docs") or []
        etiqueta_rel = rel_arq.get("etiqueta") if rel_arq else ""

        # Documentación relacionada del diagrama: solo se ve un aviso compacto,
        # sin banner, para no añadir capas visuales en la fila de filtros.
        if rel_arq is not None:
            if docs_rel:
                nombres_rel = ", ".join(normalizar_titulo_display(d) for d in docs_rel)
                st.caption(f"Documentación relacionada con «{etiqueta_rel}» · {len(docs_rel)} documento(s): {nombres_rel}")
            else:
                st.warning(f"Sin documentos relacionados con «{etiqueta_rel}».")

        # Construir la lista de documentos visibles antes del selector
        docs_disp = []
        for d in sorted(doc_store.keys()):
            if rel_arq is not None and d not in docs_rel:
                continue
            ext_d = os.path.splitext(d)[1].lower()
            is_diag = d.startswith("DIAGRAMA__") or ext_d in IMAGE_EXTENSIONS
            if filtro_t4 == "Diagramas" and not is_diag:
                continue
            if filtro_t4 == "Excel" and ext_d not in ('.xlsx', '.xls'):
                continue
            if filtro_t4 == "Documentos" and ext_d not in ('.docx', '.pdf', '.pptx', '.doc'):
                continue
            if filtro_t4 == "Markdown" and (is_diag or ext_d not in ('.md', '.txt', '.csv')):
                continue
            if filtro_cat_t3.startswith("[Sin Categoría]"):
                if obtener_tags_documento(d):
                    continue
            elif filtro_cat_t3 != "Todas":
                tags_d_t3 = obtener_tags_documento(d)
                if filtro_cat_t3 not in tags_d_t3:
                    continue
            f_d = mapa_fechas.get(d)
            # st.date_input devuelve (d,) mientras el usuario elige el segundo extremo.
            if isinstance(rango_fecha_doc, (tuple, list)) and len(rango_fecha_doc) == 1:
                rango_fecha_doc = (rango_fecha_doc[0], rango_fecha_doc[0])
            if f_d and isinstance(rango_fecha_doc, (tuple, list)) and len(rango_fecha_doc) == 2 and not (rango_fecha_doc[0] <= f_d <= rango_fecha_doc[1]):
                continue
            docs_disp.append(d)

        # Selector de documento (fuera del bloque que lo usa)
        with col_t4_s:
            doc_sel = st.selectbox(
                f"Documento Seleccionado ({len(docs_disp)} disponibles):",
                docs_disp,
                format_func=normalizar_titulo_display,
                key="tab4_doc_selector"
            ) if docs_disp else None

            if rel_arq is not None:
                if st.button("Quitar filtro", key="arq_quitar_relacionados"):
                    st.session_state.pop("arq_docs_relacionados", None)
                    st.rerun()

        if doc_sel:
            doc_cont = doc_store.get(doc_sel, "")
            historial = inicializar_version_inicial_si_no_existe(doc_sel, doc_cont)
            u_ver = len(historial)
            u_edit = historial[-1]["autor"] if historial else "Desconocido"
            u_time = historial[-1]["timestamp"] if historial else "N/A"
            ruta_orig = obtener_ruta_original(doc_sel, doc_cont)
            tags_doc = obtener_tags_documento(doc_sel)
            tags_badges = " ".join(f'<span style="font-size:0.75rem;color:var(--text-muted);">{html.escape(str(t))}</span>' for t in tags_doc) if tags_doc else '<span class="badge-warn">[Sin Categoría]</span>'
            ext_badge = os.path.splitext(doc_sel)[1].upper().replace(".", "") or "MD"
            version_clase = "doc-version-borde-texto" if u_ver == 1 else "doc-version-borde"
            sin_cat_clase = "doc-sin-categoria" if not tags_doc else ""

            st.markdown(f"""
            <div class="{version_clase} {sin_cat_clase}" style="display:flex;justify-content:space-between;align-items:center;padding:4px 0 6px 0;margin:2px 0 6px 0;font-size:0.78rem;border-bottom:1px solid var(--border-subtle);gap:6px;">
                <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                    <span style="font-family:var(--font-mono);font-size:0.75rem;color:var(--text-muted);">{ext_badge}</span>
                    <span style="font-size:0.75rem;color:var(--text-secondary);">v{u_ver}</span>
                    {tags_badges}
                    <span style="color:var(--text-secondary);font-size:0.75rem;">Editor: <b style="color:var(--text-primary);font-size:0.75rem;">{html.escape(str(u_edit))}</b></span>
                    <span style="color:var(--text-muted);font-family:var(--font-mono);font-size:0.75rem;">· {u_time}</span>
                </div>
                <div style="font-size:0.7rem;color:var(--text-muted);font-family:var(--font-mono);">{doc_sel}</div>
            </div>
            """, unsafe_allow_html=True)

            renderizar_lado_a_lado(doc_sel, doc_cont, ruta_orig, u_ver, u_edit, u_time, key_suffix="tab3_view")
            st.markdown("---")
            col_dla, col_dli = st.columns([1.5, 2.5])
            with col_dla:
                _renderizar_boton_descarga(doc_sel, u_ver, doc_cont, key=f"dl_act_{doc_sel}")
            with col_dli:
                st.caption(f"Descarga la versión activa actual (**v{u_ver}**).")

                # Bloque de Auditoría (solo si el rol lo permite)
                if tiene_permiso("puede_ver_auditoria"):
                    with st.expander("Registro de Actividad", expanded=False):
                        evs = obtener_todos_los_eventos_auditoria()
                        if evs:
                            df_aud = pd.DataFrame(evs)
                            df_aud_disp = df_aud[df_aud["documento"] == doc_sel] if st.checkbox("Filtrar solo este documento", value=True, key=f"chk_aud_{doc_sel}") else df_aud
                            total_eventos = len(df_aud_disp)
                            tam_pagina = st.selectbox("Eventos por página:", [10, 20, 50, 100], index=1, key=f"aud_tam_pagina_{doc_sel}")
                            total_paginas = max(1, (total_eventos + tam_pagina - 1) // tam_pagina)
                            pagina = st.number_input("Página:", min_value=1, max_value=total_paginas, value=1, step=1, key=f"aud_pagina_{doc_sel}")
                            inicio = (pagina - 1) * tam_pagina
                            fin = min(inicio + tam_pagina, total_eventos)
                            df_pagina = df_aud_disp.iloc[inicio:fin]
                            st.caption(f"Mostrando {inicio + 1 if total_eventos else 0}-{fin} de {total_eventos} eventos")
                            st.dataframe(df_pagina.rename(columns={"timestamp": "Timestamp", "documento": "Documento", "accion": "Acción", "version_anterior": "Versión Ant.", "version_nueva": "Versión Nueva", "editor_responsable": "Editor", "motivo_justificacion": "Motivo"}), width="stretch", hide_index=True)

                # Bloque de Rollback / Comparación / Historial (contenido del visor del documento)
                if len(historial) >= 2:
                    with st.expander("Comparar dos versiones (Diff)", expanded=False):
                        c_d1, c_d2 = st.columns(2)
                        n_vers = [f"v{i['version']} - {i['timestamp']} ({i['autor']})" for i in historial]
                        map_v = {n_vers[idx]: historial[idx] for idx in range(len(historial))}
                        with c_d1:
                            v_base = st.selectbox("Versión Base:", n_vers, index=0, key=f"diff_base_{doc_sel}")
                        with c_d2:
                            v_comp = st.selectbox("Versión Comparada:", n_vers, index=len(n_vers)-1, key=f"diff_comp_{doc_sel}")
                        st.code(generar_diff_texto(obtener_contenido_version(doc_sel, map_v[v_base]["archivo_snapshot"]), obtener_contenido_version(doc_sel, map_v[v_comp]["archivo_snapshot"]), v_base, v_comp), language="diff")

                if tiene_permiso("puede_rollback"):
                    with st.expander("Historial de Cambios", expanded=False):
                        df_h = pd.DataFrame(historial)
                        cols_h = [c for c in ["version", "timestamp", "autor", "comentario", "caracteres", "sha256"] if c in df_h.columns]
                        df_h = df_h[cols_h].rename(columns={"version": "Versión", "timestamp": "Fecha y Hora", "autor": "Editor", "comentario": "Motivo", "caracteres": "Caracteres", "sha256": "Firma"})
                        st.dataframe(df_h, width="stretch", hide_index=True)

                        st.markdown("---")
                        opts_ver = {f"v{i['version']} - {i['timestamp']} ({i['autor']}): {i['comentario']}": i for i in reversed(historial)}
                        v_sel_lbl = st.selectbox("Elige una versión para ver o descargar:", list(opts_ver.keys()), key=f"select_hist_ver_{doc_sel}")
                        it_sel = opts_ver[v_sel_lbl]
                        c_snap = obtener_contenido_version(doc_sel, it_sel["archivo_snapshot"])
                        ex_snap = it_sel.get("archivo_excel_snapshot")

                        col_hv1, col_hv2 = st.columns(2)
                        with col_hv1:
                            _renderizar_boton_descarga(doc_sel, it_sel["version"], c_snap, ex_snap, key=f"btn_dl_h_{doc_sel}_{it_sel['version']}", desde_historial=True)
                        with col_hv2:
                            st.caption(f"Guardado el **{it_sel['timestamp']}** por **{it_sel['autor']}**.")

                        if it_sel["version"] != u_ver and tiene_permiso("puede_rollback"):
                            st.markdown("---")
                            st.markdown(f"##### Volver a la Versión v{it_sel['version']}")
                            col_ra, col_rm = st.columns([1, 2])
                            with col_ra:
                                aut_rb = st.text_input("Tu nombre (*)", key=f"author_rb_{doc_sel}_{it_sel['version']}")
                            with col_rm:
                                mot_rb = st.text_input("Motivo (*)", key=f"motive_rb_{doc_sel}_{it_sel['version']}")
                            if st.button(f"Volver a la Versión v{it_sel['version']}", type="primary", key=f"btn_rb_{doc_sel}_{it_sel['version']}"):
                                if not tiene_permiso("puede_rollback"):
                                    st.error("Tu rol no permite ejecutar rollbacks.")
                                elif not aut_rb.strip() or not mot_rb.strip():
                                    st.error("Escribe tu nombre y el motivo.")
                                elif doc_sel.lower().endswith(('.docx', '.doc', '.pdf', '.pptx')):
                                    st.error("Rollback no disponible en binarios: el contenido de texto se regenera al recargar. Restaura desde el archivo original.")
                                else:
                                    es_libro = doc_sel.lower().endswith(('.xlsx', '.xls'))
                                    snap_xl_path = os.path.join(HISTORY_DIR, doc_sel, ex_snap) if ex_snap else ""
                                    if es_libro and not (snap_xl_path and os.path.exists(snap_xl_path)):
                                        st.error("Esta versión no conserva el snapshot del libro Excel: no se puede restaurar sin desincronizar el archivo. Elige otra versión.")
                                    else:
                                        if es_libro:
                                            shutil.copy2(snap_xl_path, os.path.join(DOCS_DIR, doc_sel))
                                            nuevo_m = procesar_excel_limpio(os.path.join(DOCS_DIR, doc_sel))
                                        else:
                                            nuevo_m = c_snap
                                        nv = guardar_nueva_version(doc_sel, nuevo_m, aut_rb.strip(), f"[Rollback a v{it_sel['version']}] {mot_rb.strip()}", doc_store)
                                        _invalidar_widgets_doc(doc_sel)
                                        st.toast(f"Restaurado a v{it_sel['version']} (v{nv})")
                                        st.rerun()

    # -------------------------------------------------------------
    # SUBPESTAÑA 2: EDITAR DOCUMENTO ACTIVO
    # -------------------------------------------------------------
    elif pestaña_activa == "Editar Documento":
        doc_act_edit = st.session_state.get("tab4_doc_selector")
        # Con lazy loading docs_disp no existe en esta rama; se valida contra todos_docs.
        if doc_act_edit not in todos_docs:
            doc_act_edit = todos_docs[0] if todos_docs else None
        if not tiene_permiso("puede_editar_docs"):
            st.info("Tu rol no permite editar documentos.")
        elif not doc_act_edit:
            st.info("Selecciona un documento en 'Ver Documentos' para editarlo.")
        else:
            doc_cont_e = doc_store.get(doc_act_edit, "")
            historial_e = inicializar_version_inicial_si_no_existe(doc_act_edit, doc_cont_e)
            u_ver_e = len(historial_e)

            st.markdown(f"""
            <div class="bento-card" style="padding:10px 14px;margin-bottom:12px;display:flex;justify-content:space-between;align-items:center;">
                <div><b>Documento Activo:</b> <span style="color:var(--text-primary);font-weight:600;">{normalizar_titulo_display(doc_act_edit)}</span> <span style="font-family:var(--font-mono);color:var(--text-muted);font-size:0.8rem;">({doc_act_edit})</span></div>
                <div><span style="font-size:0.75rem;color:var(--text-secondary);">Versión Activa: v{u_ver_e}</span></div>
            </div>
            """, unsafe_allow_html=True)

            es_x = doc_act_edit.lower().endswith(('.xlsx', '.xls')) and os.path.exists(os.path.join(DOCS_DIR, doc_act_edit))
            es_binario = doc_act_edit.lower().endswith(('.docx', '.doc', '.pdf', '.pptx'))
            if es_x:
                p_xl = os.path.join(DOCS_DIR, doc_act_edit)
                mt_xl = os.path.getmtime(p_xl) if os.path.exists(p_xl) else 0.0
                sheets_e = obtener_nombres_hojas_excel(p_xl, mt_xl)
                col_es1, col_es2 = st.columns([1.5, 2.5])
                with col_es1:
                    hoja_e = st.selectbox("Seleccionar Hoja:", sheets_e or ["Hoja1"], key=f"edit_sheet_sel_{doc_act_edit}")
                with col_es2:
                    col_ae1, col_ae2 = st.columns(2)
                    with col_ae1:
                        aut_e = st.text_input("Editor (*)", key=f"author_input_grid_{doc_act_edit}")
                    with col_ae2:
                        mot_e = st.text_input("Motivo (*)", key=f"motive_input_grid_{doc_act_edit}")

                tags_actuales_xl = obtener_tags_documento(doc_act_edit)
                cats_disp_xl = obtener_categorias_disponibles()
                col_tx1, col_tx2 = st.columns(2)
                with col_tx1:
                    tags_xl_sel = st.multiselect("Categorías Asignadas:", options=sorted(list(set(cats_disp_xl + tags_actuales_xl))), default=tags_actuales_xl, key=f"ms_tags_edit_xl_{doc_act_edit}")
                with col_tx2:
                    nueva_cat_xl = st.text_input("Agregar Nueva Categoría:", key=f"input_new_cat_edit_xl_{doc_act_edit}")

                df_e = cargar_hoja_excel_dataframe(p_xl, hoja_e, mt_xl)
                # 'cargar_hoja_excel_dataframe' devuelve {Mensaje} si falló la lectura
                # (archivo bloqueado, hoja obsoleta): guardarlo pisaría la hoja real.
                # La columna "Mensaje" sola no basta: una hoja real de una columna
                # llamada Mensaje no se podía guardar nunca.
                hoja_ilegible = (
                    list(df_e.columns) == ["Mensaje"]
                    and len(df_e) == 1
                    and str(df_e.iloc[0, 0]).startswith("No se pudo cargar la hoja")
                )
                df_mod = st.data_editor(df_e, width="stretch", num_rows="dynamic", height=450, key=f"grid_editor_{doc_act_edit}_{hoja_e}")
                if st.button(f"Guardar Versión v{u_ver_e + 1}", type="primary", key=f"btn_save_grid_{doc_act_edit}"):
                    if hoja_ilegible:
                        st.error("No se pudo leer la hoja correctamente; no se guardará nada.")
                    elif not tiene_permiso("puede_editar_docs"):
                        st.error("Tu rol no permite editar documentos.")
                    elif not aut_e or not aut_e.strip() or not mot_e or not mot_e.strip():
                        st.error("Escribe tu nombre y el motivo.")
                    else:
                        try:
                            nv = guardar_nueva_version_excel(doc_act_edit, hoja_e, df_mod, aut_e.strip(), mot_e.strip(), doc_store)
                        except Exception as e_xl:
                            st.error(f"No se pudo guardar la hoja: {e_xl}")
                        else:
                            tags_finales_xl = list(tags_xl_sel)
                            if nueva_cat_xl.strip():
                                tags_finales_xl.append(nueva_cat_xl.strip())
                            asignar_tags_documento(doc_act_edit, tags_finales_xl)
                            limpiar_cache_consultas()
                            st.toast(f"Versión v{nv} guardada.")
                            st.rerun()
            elif es_binario:
                # Editar texto de un binario escribiría un gemelo .md que duplica el
                # documento y revierte el cambio al recargar el .docx/.pdf original.
                st.info(f"**{doc_act_edit}** es un archivo binario: la edición de texto directo no está disponible. "
                        "Descarga el original, edítalo y vuelve a subirlo.")
            else:
                col_e1, col_e2 = st.columns([1, 2])
                with col_e1:
                    aut_e = st.text_input("Editor (*)", key=f"author_input_{doc_act_edit}")
                with col_e2:
                    mot_e = st.text_input("Motivo (*)", key=f"motive_input_{doc_act_edit}")

                tags_actuales_doc = obtener_tags_documento(doc_act_edit)
                cats_disp_e = obtener_categorias_disponibles()
                col_te1, col_te2 = st.columns(2)
                with col_te1:
                    tags_e_sel = st.multiselect("Categorías Asignadas:", options=sorted(list(set(cats_disp_e + tags_actuales_doc))), default=tags_actuales_doc, key=f"ms_tags_edit_{doc_act_edit}")
                with col_te2:
                    nueva_cat_e = st.text_input("Agregar Nueva Categoría:", key=f"input_new_cat_edit_{doc_act_edit}")

                # Tags frontmatter YAML para mapeo de arquitectura
                tags_ft_actuales = obtener_tags_frontmatter(doc_act_edit)
                tags_ft_str = st.text_input(
                    "Tags de Arquitectura (YAML frontmatter):",
                    value=", ".join(tags_ft_actuales),
                    key=f"input_tags_ft_edit_{doc_act_edit}",
                    help="Etiquetas separadas por comas, p. ej.: canales, sql-server, arquitectura. Se usan para relacionar este documento en el diagrama de arquitectura.",
                )
                tags_ft_nuevos = [t.strip().lower() for t in tags_ft_str.split(",") if t.strip()]

                val_txt = doc_cont_e[:100_000] if len(doc_cont_e) > 100_000 else doc_cont_e
                txt_edit = st.text_area("Contenido (Markdown)", value=val_txt, height=450, key=f"textarea_edit_{doc_act_edit}")
                if len(doc_cont_e) > 100_000:
                    st.warning(f"Documento de {len(doc_cont_e):,} caracteres: el visor truncó la vista a 100.000 y la edición está bloqueada para no perder contenido.".replace(",", "."))
                if st.button(f"Guardar Versión v{u_ver_e + 1}", type="primary", key=f"btn_save_{doc_act_edit}"):
                    if not tiene_permiso("puede_editar_docs"):
                        st.error("Tu rol no permite editar documentos.")
                    elif len(doc_cont_e) > 100_000:
                        st.error("Documento mayor a 100.000 caracteres: edición bloqueada para no truncar el contenido.")
                    elif not aut_e or not aut_e.strip() or not mot_e or not mot_e.strip():
                        st.error("Escribe tu nombre y el motivo.")
                    else:
                        # Reconstruir frontmatter YAML con los tags de arquitectura editados
                        txt_edit_con_tags = reconstruir_frontmatter_con_tags(txt_edit, tags_ft_nuevos)
                        nv = guardar_nueva_version(doc_act_edit, txt_edit_con_tags, aut_e.strip(), mot_e.strip(), doc_store)
                        tags_finales = list(tags_e_sel)
                        if nueva_cat_e.strip():
                            tags_finales.append(nueva_cat_e.strip())
                        asignar_tags_documento(doc_act_edit, tags_finales)
                        indexar_tags_documento(doc_act_edit, txt_edit_con_tags)
                        limpiar_cache_consultas()
                        if nv == u_ver_e:
                            st.toast(f"Categorías actualizadas para {doc_act_edit}")
                            time.sleep(0.5)
                            st.rerun()
                        else:
                            st.toast(f"Versión v{nv} guardada.")
                            st.rerun()

    # -------------------------------------------------------------
    # SUBPESTAÑA 3: CLASIFICACIÓN EN LOTE
    # -------------------------------------------------------------
    else:
        st.markdown("#### Clasificar Documentos")
        st.caption("Asigna categorías a varios documentos a la vez o usa las sugerencias.")

        if docs_pendientes:
            st.warning(f"Hay {len(docs_pendientes)} documentos sin categoría.")
        else:
            st.success(f"Todos los documentos ({len(todos_docs)}) ya tienen categoría.")

        col_bl_f, col_bl_s = st.columns([2.2, 1.8], vertical_alignment="bottom")
        with col_bl_f:
            # Valores estables: los recuentos van en format_func, no en la opción;
            # al cambiar el recuento Streamlit perdía la selección y el editor.
            filtro_lote = st.radio(
                "Alcance de clasificación:",
                options=["pendientes", "todos"],
                index=0 if docs_pendientes else 1,
                horizontal=True,
                key="radio_batch_scope",
                format_func=lambda v: f"Solo pendientes ({len(docs_pendientes)})" if v == "pendientes" else f"Todos los documentos ({len(todos_docs)})"
            )
        with col_bl_s:
            col_bs1, col_bs2 = st.columns(2)
            with col_bs1:
                if st.button("[Marcar Todos]", width="stretch", key="btn_batch_sel_all"):
                    st.session_state["batch_select_default"] = True
                    st.session_state["batch_tagger_ver"] = st.session_state.get("batch_tagger_ver", 0) + 1
                    st.rerun()
            with col_bs2:
                if st.button("[Deseleccionar Todos]", width="stretch", key="btn_batch_desel_all"):
                    st.session_state["batch_select_default"] = False
                    st.session_state["batch_tagger_ver"] = st.session_state.get("batch_tagger_ver", 0) + 1
                    st.rerun()

        docs_a_gestionar = docs_pendientes if filtro_lote == "pendientes" else todos_docs

        if docs_a_gestionar:
            default_sel = st.session_state.get("batch_select_default", False)
            filas_lote = []
            for d in docs_a_gestionar:
                tags_actuales = obtener_tags_documento(d)
                sug = sugerir_categoria_documento(d, doc_store.get(d, "")[:1500])
                filas_lote.append({
                    "Seleccionar": bool(default_sel),
                    "Documento": normalizar_titulo_display(d),
                    "Sugerencia": sug,
                    "Categoría Actual": ", ".join(tags_actuales) if tags_actuales else "[Sin Categoría]",
                    "Archivo": d
                })
            df_lote_base = pd.DataFrame(filas_lote)

            tagger_ver = st.session_state.get("batch_tagger_ver", 0)
            df_lote_edit = st.data_editor(
                df_lote_base,
                column_config={
                    "Seleccionar": st.column_config.CheckboxColumn("Seleccionar", default=False),
                    "Documento": st.column_config.TextColumn("Documento", disabled=True),
                    "Sugerencia": st.column_config.TextColumn("Sugerencia", disabled=True),
                    "Categoría Actual": st.column_config.TextColumn("Categoría Actual", disabled=True),
                    "Archivo": st.column_config.TextColumn("Archivo", disabled=True),
                },
                hide_index=True,
                height=320,
                width="stretch",
                key=f"editor_batch_tagger_{tagger_ver}_{filtro_lote}"
            )

            col_ba1, col_ba2, col_ba3 = st.columns([2.0, 1.5, 1.5], vertical_alignment="bottom")
            with col_ba1:
                opts_dest = ["[Usar Sugerencia] Usar la categoría sugerida de cada archivo"]
                if cats_disp_t3:
                    opts_dest.extend(cats_disp_t3)
                opts_dest.append("[NUEVA] Crear una nueva categoría...")
                cat_dest_sel = st.selectbox("Categoría para los seleccionados:", opts_dest, key="batch_cat_dest_sel")

            with col_ba2:
                nueva_cat_batch = ""
                if cat_dest_sel.startswith("[NUEVA]"):
                    nueva_cat_batch = st.text_input("Nombre de nueva categoría (*):", key="batch_new_cat_input")
                else:
                    st.caption("Los seleccionados recibirán esta categoría.")

            with col_ba3:
                cant_marcados = len(df_lote_edit[df_lote_edit["Seleccionar"] == True]) if "Seleccionar" in df_lote_edit.columns else 0
                btn_label = f"Clasificar Seleccionados ({cant_marcados})" if cant_marcados > 0 else "Clasificar Seleccionados"
                if st.button(btn_label, type="primary", width="stretch", key="btn_apply_batch_tags"):
                    df_sel = df_lote_edit[df_lote_edit["Seleccionar"] == True]
                    if not tiene_permiso("puede_editar_docs"):
                        st.error("Tu rol no permite clasificar documentos.")
                    elif df_sel.empty:
                        st.warning("Marca al menos un documento en la columna 'Seleccionar'.")
                    else:
                        doc_tags_map = {}
                        if cat_dest_sel.startswith("[Usar Sugerencia]"):
                            for _, row in df_sel.iterrows():
                                doc_tags_map[row["Archivo"]] = [row["Sugerencia"]]
                        elif cat_dest_sel.startswith("[NUEVA]"):
                            if not nueva_cat_batch.strip():
                                st.error("Escribe el nombre de la nueva categoría.")
                                st.stop()
                            for _, row in df_sel.iterrows():
                                doc_tags_map[row["Archivo"]] = [nueva_cat_batch.strip()]
                        else:
                            for _, row in df_sel.iterrows():
                                doc_tags_map[row["Archivo"]] = [cat_dest_sel]

                        if doc_tags_map:
                            n_act = asignar_tags_en_lote(doc_tags_map)
                            limpiar_cache_consultas()
                            limpiar_cache_documentos()
                            # Los multiselect del editor conservaban la selección
                            # previa al lote y "Guardar Versión" la pisaba.
                            for d_lote in doc_tags_map:
                                _invalidar_widgets_doc(d_lote)
                            st.session_state["batch_select_default"] = False
                            st.session_state["batch_tagger_ver"] = st.session_state.get("batch_tagger_ver", 0) + 1
                            st.toast(f"{n_act} documentos clasificados.")
                            st.success(f"Listo: {n_act} documentos actualizados.")
                            time.sleep(0.8)
                            st.rerun()
        else:
            st.info("No hay documentos en este rango.")
