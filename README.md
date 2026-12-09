# Consola de Infraestructura y Operaciones

Plataforma corporativa de asistencia técnica: CMDB en memoria (DuckDB), asistente Gemini RAG, gestión documental con versionado inmutable, autenticación RBAC y bóveda AES-256.

---

## Capacidades

- **RBAC:** roles `Administrador`, `Operador` y `Auditor` más roles creados por el administrador, matriz de permisos editable desde la consola, contraseñas PBKDF2-HMAC-SHA256.
- **Gestión de usuarios:** alta, edición, activación y reseteo de contraseñas por el Administrador, con la matriz rol × permiso exportable a xlsx.
- **Bitácora de accesos:** login, logout, bloqueos y altas en tabla propia (separada de la auditoría de documentos), con filtros y exportación a xlsx.
- **Búsqueda dual:** Textual en RAM via DuckDB (<2 ms) + Asistente técnico Gemini 2.5 Flash con contexto RAG.
- **Gestión documental:** Ingesta de archivos y paquetes ZIP, versionado (`v1`, `v2`...), diff visual y rollback auditado.
- **Bóveda de credenciales:** Cifrado Fernet/AES-256, jerarquía env → secrets → vault, acceso solo para Administrador.
- **PostgreSQL + fallback local:** Auditoría y usuarios en PG en producción; conmuta a archivos `data/` si no hay DB.
- **Alertas:** endpoint `/estado` en el puerto 8502 (200/503 según PostgreSQL, bóveda, Gemini, configuración y disco) y aviso por webhook en las transiciones.

---

## Estructura

```text
C:\Prototipo\
├── app.py                   # Entrada principal (Streamlit)
├── excel_cleaner.py         # Normalizador de libros Excel
├── requirements.txt
├── core/
│   ├── auth.py              # RBAC, sesiones y gestión de usuarios
│   ├── roles.py             # Matriz rol × permisos editable
│   ├── accesos.py           # Bitácora propia de accesos
│   ├── estado.py            # Endpoint /estado y webhook de alertas
│   ├── auditoria.py         # Versionado, diff y bitácora
│   ├── motor.py             # DuckDB, Gemini RAG y cachés
│   ├── vault.py             # Bóveda AES-256
│   ├── db.py                # PostgreSQL y fallback
│   └── ...                  # ui_*, procesador, tags, plantillas
├── migrations/              # Scripts SQL (aplicados al arrancar)
├── servicio/                # Servicio Windows 24/7 con NSSM
├── tools/lanzador/          # .exe de escritorio (PyInstaller)
├── tests/                   # Verificaciones de auditoría, auth y servicio
└── data/                    # CMDB, docs, historial, bóveda
```

---

## Instalación local

```cmd
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
streamlit run app.py
```

Acceso: `http://localhost:8501`

### Servicio 24/7 en Windows (NSSM)

```powershell
# Consola elevada (Administrador)
powershell -ExecutionPolicy Bypass -File servicio\instalar_servicio.ps1
servicio\estado.ps1      # estado del servicio, de la consola y de /estado
servicio\desinstalar_servicio.ps1
```

- El servicio `KGB` arranca con `servicio\arrancar.ps1` (resuelve el venv, inyecta `.env` y lanza Streamlit en primer plano) y se reinicia solo si el proceso cae.
- Logs con rotación en `data/logs/servicio/`. Si `NSSM` no está en `servicio/`, el instalador lo descarga de nssm.cc.
- PostgreSQL no se levanta aquí: apunte `DB_HOST`/`DATABASE_URL` a una base externa.
- Lanzador de escritorio: `tools\lanzador\build_exe.ps1` genera `dist\KGB.exe` y lo instala como app en `%LOCALAPPDATA%\KGB\` con acceso directo en el Escritorio (doble clic: arranca la consola, espera el health y abre el navegador; `--detener` la apaga). La copia vive fuera del repo porque la seguridad corporativa bloquea binarios sin firmar ejecutados desde `C:\Prototipo`; la raíz viaja en `kgb_ruta.txt` (o la variable `KGB_RAIZ`).

---

## Despliegue con Docker

```bash
# Copiar y completar: POSTGRES_PASSWORD, ADMIN/OPERADOR/AUDITOR_PASSWORD, VAULT_MASTER_KEY
cp .env.example .env

docker compose up --build -d
docker compose ps
docker compose logs -f copilot_app
```

- Consola: `http://localhost:8501`
- Alertas: `http://localhost:8502/estado` (200 si todo responde, 503 si algo falla) y aviso por `ALERT_WEBHOOK_URL`
- PostgreSQL: `localhost:5432` — DB: `infra_copilot`, Usuario: `infra_admin`
- Migraciones aplicadas automáticamente al arrancar desde `migrations/*.sql`

> La consola sirve HTTP plano: no la exponga directo a internet. Termine TLS en un proxy inverso (Nginx, Caddy, Traefik) delante del puerto 8501.

**Respaldo:**
```bash
docker compose exec -T postgres_db pg_dump -U infra_admin infra_copilot > respaldo_$(date +%F).sql
tar czf respaldo_data_$(date +%F).tar.gz data/
```
> Sin `VAULT_MASTER_KEY` el archivo `data/.vault.enc` es irrecuperable. Nunca la guarde junto al respaldo.

---

## Despliegue en Azure (Container Apps + ACR)

`azure-pipelines.yml` encadena tres etapas: **Checks** (los 12 scripts de `tests/`),
**Imagen** (`az acr build` hacia `kgb/consola:<BuildId>`) y **Despliegue**
(`az containerapp create` en la primera corrida, `az containerapp update` en las siguientes).

1. Crear el grupo de variables `kgb-produccion` (Pipelines > Library) con
   `AZURE_SERVICE_CONNECTION`, `ACR_NAME`, `ACR_USER`, `ACR_PASSWORD`,
   `RESOURCE_GROUP`, `CONTAINERAPP_NAME`, `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`,
   `POSTGRES_PASSWORD`, `VAULT_MASTER_KEY`, `ADMIN_PASSWORD`, `OPERADOR_PASSWORD`,
   `AUDITOR_PASSWORD`, `GEMINI_API_KEY`, `ALERT_WEBHOOK_URL` y `DESPLEGAR_AZURE=true`.
2. Base de datos externa: Azure Database for PostgreSQL Flexible Server y
   `DATABASE_URL=postgresql://usuario:clave@host:5432/base?sslmode=require`
   (el conector ya la respeta; `DB_HOST`/`DB_PASSWORD` también sirven).
3. En Container Apps el 8501 va por ingress y el 8502 queda interno: en la nube
   la alarma sale por `ALERT_WEBHOOK_URL` y por las métricas de reinicio;
   el endpoint `/estado` es el monitor de la caja on-prem (servicio NSSM).

---

## Credenciales

| Variable | Rol | Acceso |
|:---|:---|:---|
| `ADMIN_PASSWORD` | Administrador | Total (vault, ingesta, edición, rollback) |
| `OPERADOR_PASSWORD` | Operador | Consultas, búsqueda, visor, ingesta |
| `AUDITOR_PASSWORD` | Auditor | Solo lectura |

Con `PRODUCCION=1` estas variables son obligatorias. Sin ellas la app no arranca.
En desarrollo local sin `PRODUCCION`, si no se definen se crean las cuentas de fábrica `admin2026`, `operador2026` y `auditor2026` en el primer arranque.

---

## Tecnologías

| Componente | Tecnología |
|:---|:---|
| Interfaz | Streamlit |
| Motor SQL en RAM | DuckDB + Pandas |
| Asistente IA | Google GenAI SDK (`gemini-2.5-flash`) |
| Autenticación | PBKDF2-HMAC-SHA256 (`hashlib`) |
| Bóveda | Fernet / AES-256 (`cryptography`) |
| Conversión documental | MarkItDown + OpenPyXL |
| Auditoría | SHA-256 + difflib |
| Diagramas | Mermaid.js |

---

## Licencia

GNU Affero General Public License v3.0 — ver [LICENSE](LICENSE).
