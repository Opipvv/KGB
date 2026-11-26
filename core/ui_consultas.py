"""
Módulo desacoplado de renderizado para Consultas y Búsqueda.
Provee búsqueda textual ultrarrápida en memoria RAM (< 2 ms) sobre DuckDB y documentos técnicos,
además del Asistente Técnico con inyección contextual RAG (Gemini).
"""
import time
import html
import pandas as pd
import streamlit as st

from core.motor import (
    buscar_servidores_duckdb,
    buscar_en_documentos,
    extraer_fragmento_relevante,
    resaltar_terminos_en_html,
    generar_respuesta_asistente,
)


def renderizar_modulo_consultas(doc_store: dict):
    """Renderiza el módulo de búsqueda y asistente de IA."""
    subtab_duckdb, subtab_asistente = st.tabs([
        "Buscar Documentos",
        "Asistente Técnico"
    ])

    # 1. Búsqueda Textual en CMDB y Documentos
    with subtab_duckdb:
        with st.form(key="form_duckdb_search", clear_on_submit=False):
            col_din, col_dbtn = st.columns([5, 1])
            with col_din:
                query_duckdb_in = st.text_input(
                    "Término:",
                    value=st.session_state.get("duckdb_active_term", ""),
                    label_visibility="collapsed",
                    key="duckdb_search_input",
                    placeholder="Buscar servidor, IP, componente o término en documentos..."
                )
            with col_dbtn:
                sub_duckdb = st.form_submit_button("Buscar", type="primary", width="stretch")

            # Vaciar la caja y pulsar Buscar limpia la búsqueda: antes un envío
            # vacío re-adoptaba el término anterior y nunca se podía limpiar.
            active_duck_term = query_duckdb_in.strip() if sub_duckdb else st.session_state.get("duckdb_active_term", "")
            st.session_state["duckdb_active_term"] = active_duck_term

        if not active_duck_term:
            st.markdown("""
            <div class="empty-state-container empty-state-accent">
                <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" style="margin-bottom:8px;"><circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/></svg>
                <div class="empty-state-console-icon">&gt;_ Buscador CMDB y Documentos</div>
                <div class="empty-state-title">Búsqueda Técnica Unificada</div>
                <div class="empty-state-subtitle">Búsqueda directa en memoria RAM sobre inventario de servidores y documentación técnica.</div>
                <div style="font-size:0.78rem;color:var(--text-muted);margin-top:8px;">Ejemplos: BALANCER001, 10.24.0.125, JWT, Failover, SN-8842-A, DRP</div>
            </div>""", unsafe_allow_html=True)
        else:
            t0_d = time.perf_counter()
            df_srv_found = buscar_servidores_duckdb(active_duck_term)
            doc_matches_found = buscar_en_documentos(active_duck_term, doc_store)
            t_ms = (time.perf_counter() - t0_d) * 1000

            st.markdown(f"""
            <div class="bento-card" style="padding:10px 14px;margin-bottom:14px;display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;">
                <div><b>Término:</b> <code>{html.escape(active_duck_term)}</code></div>
                <div><b>Servidores:</b> <span class="badge-ok">{len(df_srv_found)}</span></div>
                <div><b>Documentos:</b> <span class="badge-info">{len(doc_matches_found)}</span></div>
                <div><b>Tiempo:</b> <span class="badge-tag">{t_ms:.2f} ms</span></div>
            </div>""", unsafe_allow_html=True)

            st.markdown(f"##### Servidores Encontrados ({len(df_srv_found)})")
            if not df_srv_found.empty:
                cols_s = [c for c in ["servidor_id", "ip", "numero_serie", "vcloud_vm", "nivel_arquitectura", "componente", "estado", "nagios_check"] if c in df_srv_found.columns]
                st.dataframe(
                    df_srv_found[cols_s].rename(columns={
                        "servidor_id": "Servidor",
                        "ip": "IP",
                        "numero_serie": "N° Serie",
                        "vcloud_vm": "VM vCloud",
                        "nivel_arquitectura": "Capa",
                        "componente": "Componente",
                        "estado": "Estado",
                        "nagios_check": "Nagios / Chequeo"
                    }),
                    width="stretch",
                    hide_index=True
                )
            else:
                st.info(f"No hay servidores que coincidan con '{active_duck_term}'. Pruebe con otro término (ej: BALANCER001, 10.24.0.125, JWT).")

            st.markdown(f"##### Documentos Encontrados ({len(doc_matches_found)})")
            if doc_matches_found:
                for doc_n, cont, sc in doc_matches_found[:5]:
                    snip = resaltar_terminos_en_html(html.escape(extraer_fragmento_relevante(cont, active_duck_term, max_chars=350)), active_duck_term)
                    st.markdown(f"""
                    <div class="search-result-card" style="margin-bottom:10px;padding:12px 14px;">
                        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;"><div><b>Documento:</b> <code>{html.escape(doc_n)}</code></div><span class="badge-info">{sc} pts</span></div>
                        <div style="font-size:0.83rem;line-height:1.55;color:var(--text-secondary);background:var(--bg-surface-subtle);padding:10px 12px;border-radius:6px;border:1px solid var(--border-subtle);">{snip}</div>
                    </div>""", unsafe_allow_html=True)
            else:
                st.info(f"No se encontraron documentos para '{active_duck_term}'. Pruebe con términos más generales o revise la ortografía.")

            st.markdown("---")
            col_bt, col_bb = st.columns([3.5, 1.5], vertical_alignment="center")
            with col_bt:
                st.caption("¿Quieres que el asistente analice este término?")
            resp_bridge = None
            with col_bb:
                if st.button("Analizar con Asistente", width="stretch", type="primary", key="btn_bridge_to_asistente"):
                    with st.spinner("Analizando..."):
                        resp_bridge = generar_respuesta_asistente(active_duck_term, doc_store)
                        st.session_state.historial_busquedas.insert(0, {
                            "query": active_duck_term,
                            "response": resp_bridge,
                            "timestamp": pd.Timestamp.now().strftime("%H:%M:%S")
                        })
                    st.toast("Respuesta guardada en el historial (pestaña Asistente).")
            # Sin rerun: el rerun descartaba la respuesta antes de mostrarla.
            if resp_bridge:
                st.markdown(resp_bridge, unsafe_allow_html=True)

    # 2. Asistente Técnico Especializado RAG
    with subtab_asistente:
        with st.form(key="top_asistente_form", clear_on_submit=True):
            col_cin, col_cbtn = st.columns([5, 1])
            with col_cin:
                query_asistente_in = st.text_input(
                    "Consulta:",
                    label_visibility="collapsed",
                    placeholder="Escribe tu consulta técnica (procedimientos, documentación, inventario)..."
                )
            with col_cbtn:
                sub_asistente = st.form_submit_button("Consultar Asistente", type="primary", width="stretch")

        query_c_exec = query_asistente_in.strip() if sub_asistente and query_asistente_in.strip() else None
        if query_c_exec:
            with st.spinner("Analizando..."):
                resp = generar_respuesta_asistente(query_c_exec, doc_store)
                st.session_state.historial_busquedas.insert(0, {
                    "query": query_c_exec,
                    "response": resp,
                    "timestamp": pd.Timestamp.now().strftime("%H:%M:%S")
                })
            st.rerun()

        st.markdown("---")
        if not st.session_state.historial_busquedas:
            st.markdown("""
            <div class="empty-state-container empty-state-accent">
                <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" style="margin-bottom:8px;"><path d="M12 18h.01M16 18h.01M12 22h.01M12 16h.01M9 14c-1.5-1-2.5-2.5-2.5-4.5c0-2.2 1.4-4.2 3.5-5 0 0 0-1 0-1l1.5-1l1.5 1c0 0 0 1 0 1c2.1 0.8 3.5 2.8 3.5 5c0 2-1 3.5-2.5 4.5zM21 12a9 9 0 1 1-18 0a9 9 0 0 1 18 0z"/></svg>
                <div class="empty-state-console-icon">&gt;_ Asistente Técnico</div>
                <div class="empty-state-title">Asistente Técnico de Infraestructura</div>
                <div class="empty-state-subtitle">Consultas operativas directas basadas en documentación técnica e inventario CMDB.</div>
                <div style="font-size:0.78rem;color:var(--text-muted);margin-top:8px;">Ejemplos: Procedimiento de failover en balanceadores, IP y estado de BALANCER001, Pasos de restauración DRP, Configuración de tokens JWT</div>
            </div>""", unsafe_allow_html=True)
        else:
            col_rt, col_rb = st.columns([4, 1])
            with col_rt:
                st.markdown(f"<div style='font-size:0.95rem;font-weight:600;'>Historial ({len(st.session_state.historial_busquedas)}):</div>", unsafe_allow_html=True)
            with col_rb:
                if st.button("Limpiar Chat", width="stretch", key="btn_clear_search_history"):
                    st.session_state.historial_busquedas = []
                    st.toast("Historial borrado.")
                    st.rerun()

            for idx, it in enumerate(st.session_state.historial_busquedas):
                badge_o = '<span class="badge-ok">[Reciente]</span>' if idx == 0 else f'<span class="badge-tag">[{it["timestamp"]}]</span>'
                st.markdown(f'<div style="margin-top:12px;margin-bottom:4px;font-size:0.9rem;">{badge_o} <span style="font-weight:600;margin-left:6px;">Consulta:</span> <code>{html.escape(it["query"])}</code></div>', unsafe_allow_html=True)
                st.markdown(it["response"], unsafe_allow_html=True)
