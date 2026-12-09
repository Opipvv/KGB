"""Pantalla de Administración: usuarios, matriz de roles x permisos y bitácora de accesos.

Visible solo para quien tenga el permiso de gestión de usuarios o el de auditoría;
cada pestaña se protege por separado.
"""
import html
import io

import pandas as pd
import streamlit as st

from core.accesos import ACCIONES, dataframe_accesos, origen_de_archivo
from core.auth import actualizar_usuario, crear_usuario, listar_usuarios, tiene_permiso
from core.roles import PERMISOS, guardar_roles, obtener_roles, roles_en_uso, validar_cambio


def df_a_xlsx(df: pd.DataFrame, hoja: str) -> bytes:
    """DataFrame a bytes xlsx (openpyxl, mismo patrón que la exportación de auditoría)."""
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        df.to_excel(writer, sheet_name=hoja[:31], index=False)
    return buf.getvalue()


def _tabla_usuarios(usuarios: list, columnas: list) -> str:
    """Tabla HTML con tags de rol, estado y origen; el dataframe no admite badges."""
    filas = []
    for u in usuarios:
        rol_cls = {"Administrador": "badge-rol-admin", "Operador": "badge-rol-operador",
                   "Auditor": "badge-rol-auditor"}.get(u.get("rol"), "badge-tag")
        estado = ('<span class="badge-ok">[Activo]</span>' if u.get("activo")
                  else '<span class="badge-warn">[Inactivo]</span>')
        celdas = [
            html.escape(str(u.get("username", ""))),
            html.escape(str(u.get("nombre", ""))),
            f'<span class="{rol_cls}">{html.escape(str(u.get("rol", "")))}</span>',
            estado,
            html.escape(str(u.get("ultimo_login") or "-")),
            f'<span class="badge-tag">{html.escape(str(u.get("origen") or "-"))}</span>',
        ]
        filas.append("<tr>" + "".join(f"<td>{c}</td>" for c in celdas) + "</tr>")
    encab = "".join(f"<th>{html.escape(c)}</th>" for c in columnas)
    return (f'<table class="tabla-tags"><thead><tr>{encab}</tr></thead>'
            f"<tbody>{''.join(filas)}</tbody></table>")


def _pestana_usuarios(usuarios: list, roles: list):
    columnas = ["username", "nombre", "rol", "activo", "ultimo_login", "origen"]
    df_us = pd.DataFrame(usuarios, columns=columnas)
    st.markdown(_tabla_usuarios(usuarios, columnas), unsafe_allow_html=True)
    st.download_button(
        "Descargar usuarios (xlsx)", data=df_a_xlsx(df_us, "Usuarios"),
        file_name="usuarios.xlsx", mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        key="dl_usuarios_xlsx",
    )

    with st.form("form_alta_usuario", clear_on_submit=True):
        st.markdown("**Nuevo usuario**")
        c1, c2 = st.columns(2)
        nuevo_user = c1.text_input("Usuario", key="adm_nuevo_usuario",
                                   help="De 3 a 40 caracteres: letras, números, punto, guion bajo o guion.")
        nuevo_nombre = c2.text_input("Nombre completo", key="adm_nuevo_nombre")
        c3, c4 = st.columns(2)
        nuevo_rol = c3.selectbox("Rol", roles, key="adm_nuevo_rol")
        nuevo_pwd = c4.text_input("Contraseña", type="password", key="adm_nuevo_pwd")
        if st.form_submit_button("Crear usuario", type="primary", width="stretch"):
            error = crear_usuario(nuevo_user, nuevo_nombre, nuevo_rol, nuevo_pwd)
            if error:
                st.error(error)
            else:
                st.success(f"Usuario '{nuevo_user.strip().lower()}' creado con rol {nuevo_rol}.")
                st.rerun()

    if not usuarios:
        return

    st.markdown("**Editar usuario**")
    a_editar = st.selectbox("Usuario", [u["username"] for u in usuarios], key="adm_sel_usuario")
    datos = next((u for u in usuarios if u["username"] == a_editar), None)
    if datos and st.session_state.get("_adm_sel_edicion") != a_editar:
        # Precarga una sola vez por selección: cambiar de usuario vuelve a llenar el formulario.
        st.session_state["_adm_sel_edicion"] = a_editar
        st.session_state["adm_edit_nombre"] = datos["nombre"]
        st.session_state["adm_edit_rol"] = datos["rol"]
        st.session_state["adm_edit_activo"] = datos["activo"]
        st.session_state["adm_edit_pwd"] = ""

    with st.form("form_editar_usuario"):
        e1, e2 = st.columns(2)
        edit_nombre = e1.text_input("Nombre completo", key="adm_edit_nombre")
        edit_rol = e2.selectbox("Rol", roles, key="adm_edit_rol")
        e3, e4 = st.columns([2, 1])
        edit_activo = e3.checkbox("Cuenta activa", key="adm_edit_activo")
        edit_pwd = e4.text_input("Nueva contraseña (opcional)", type="password", key="adm_edit_pwd")
        if st.form_submit_button("Guardar cambios", width="stretch"):
            error = actualizar_usuario(a_editar, edit_nombre, edit_rol, edit_activo, edit_pwd)
            if error:
                st.error(error)
            else:
                st.success(f"Usuario '{a_editar}' actualizado.")
                st.rerun()


def _pestana_roles(usuarios: list):
    roles = obtener_roles()
    en_uso = roles_en_uso({u["username"]: {"rol": u["rol"]} for u in usuarios})

    filas = []
    for nombre, datos in roles.items():
        fila = {"Rol": nombre, "Descripción": datos.get("descripcion", "")}
        for clave, etiqueta in PERMISOS:
            fila[etiqueta] = bool(datos.get(clave, False))
        fila["Usuarios"] = en_uso.get(nombre, 0)
        filas.append(fila)
    df_roles = pd.DataFrame(filas)

    st.caption("Marca los permisos de cada rol; añade o elimina filas para crear o borrar roles.")
    editado = st.data_editor(
        df_roles, num_rows="dynamic", disabled=["Usuarios"], hide_index=True,
        width="stretch", key="adm_matriz_roles",
    )

    c1, c2 = st.columns([1, 1])
    with c1:
        if st.button("Guardar matriz de roles", type="primary", width="stretch", key="btn_guardar_roles"):
            nuevos = {}
            for _, fila in editado.iterrows():
                nombre = str(fila.get("Rol", "") or "").strip()
                if not nombre or nombre.lower() == "nan":
                    continue
                datos = {"descripcion": str(fila.get("Descripción", "") or "").strip()}
                for clave, etiqueta in PERMISOS:
                    datos[clave] = bool(fila.get(etiqueta, False))
                nuevos[nombre] = datos
            error = validar_cambio(nuevos, en_uso)
            if error:
                st.error(error)
            else:
                try:
                    guardar_roles(nuevos)
                    st.success("Matriz de roles guardada.")
                    st.rerun()
                except Exception as exc:
                    st.error(f"No se pudo guardar la matriz: {exc}")
    with c2:
        st.download_button(
            "Descargar roles (xlsx)", data=df_a_xlsx(df_roles, "Roles"),
            file_name="roles_permisos.xlsx", mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            width="stretch", key="dl_roles_xlsx",
        )


def _pestana_accesos():
    f1, f2, f3 = st.columns([1.4, 1.4, 1])
    filtro_usuario = f1.text_input("Usuario", key="adm_acc_usuario")
    filtro_accion = f2.selectbox("Acción", ["Todas"] + list(ACCIONES), key="adm_acc_accion")
    limite = int(f3.number_input("Máximo", min_value=100, max_value=10000, value=1000, step=100,
                                 key="adm_acc_limite"))

    df_acc = dataframe_accesos(
        limite=limite,
        usuario=filtro_usuario,
        accion="" if filtro_accion == "Todas" else filtro_accion,
    )
    st.caption(f"Fuente: {origen_de_archivo()} · {len(df_acc)} evento(s) · más reciente primero")
    if df_acc.empty:
        st.info("Sin eventos de acceso registrados todavía.")
    else:
        st.dataframe(df_acc, width="stretch", hide_index=True)
    st.download_button(
        "Descargar accesos (xlsx)", data=df_a_xlsx(df_acc, "Accesos"),
        file_name="accesos.xlsx", mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        disabled=df_acc.empty, key="dl_accesos_xlsx",
    )


def renderizar_administracion():
    """Enruta las tres pestañas según permisos del usuario actual."""
    puede_gestionar = tiene_permiso("puede_gestionar_usuarios")
    puede_ver_accesos = puede_gestionar or tiene_permiso("puede_ver_auditoria")

    if not puede_ver_accesos:
        st.warning("Tu rol no permite acceder a la administración de la consola.")
        return

    st.subheader("Administración")
    st.caption("Usuarios, roles y permisos, y bitácora de accesos de la consola.")

    pestanas = (["Usuarios", "Roles y permisos"] if puede_gestionar else []) + ["Accesos"]
    tabs = st.tabs(pestanas)

    usuarios = listar_usuarios() if puede_gestionar else []
    roles = list(obtener_roles().keys())

    indice = 0
    if puede_gestionar:
        with tabs[0]:
            _pestana_usuarios(usuarios, roles)
        with tabs[1]:
            _pestana_roles(usuarios)
        indice = 2
    with tabs[indice]:
        _pestana_accesos()
