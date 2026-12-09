import hashlib
import os
import re
import glob
import html
import logging
import unicodedata
import base64
from datetime import datetime
import streamlit as st
from excel_cleaner import procesar_excel_limpio
from core.configuracion import DOCS_DIR, ASSETS_DIR, ORIGINALS_DIR, INBOX_DIR, DOCS_CACHE_DIR
from core.tags import asignar_tags_documento
from core.auditoria import guardar_nueva_version, inicializar_version_inicial_si_no_existe
from core.validacion import validar_ruta_segura

logger = logging.getLogger("infra_copilot.procesador")

_DATA_URI_RE = re.compile(r"data:image/[^;,\s]+;base64,[A-Za-z0-9+/=\s]+")

# Cache de tags extraídos del frontmatter YAML de documentos Markdown.
# Clave: nombre del documento, valor: lista de tags normalizados (minúsculas, sin duplicados).
DOC_TAGS: dict[str, list[str]] = {}


def extraer_tags_frontmatter(md_content: str) -> list[str]:
    """Extrae tags del frontmatter YAML al inicio de un documento Markdown.

    Formato esperado:
        ---
        tags: [arquitectura, base-de-datos, sql-server]
        ...

    Devuelve una lista de tags normalizados (sin duplicados, minúsculas).
    """
    if not md_content or not md_content.startswith("---\n"):
        return []
    try:
        fin = md_content.index("\n---\n", 4)
        bloque = md_content[4:fin]
    except ValueError:
        return []
    tags: list[str] = []
    for linea in bloque.splitlines():
        m = re.match(r"\s*tags\s*:\s*\[(.*)\]\s*$", linea, re.IGNORECASE)
        if m:
            for tag in m.group(1).split(","):
                t = tag.strip().strip("\"'").strip().lower()
                if t and t not in tags:
                    tags.append(t)
            break
    return tags


def indexar_tags_documento(doc_name: str, md_content: str) -> None:
    """Extrae y guarda los tags frontmatter de un documento en el caché global."""
    DOC_TAGS[doc_name] = extraer_tags_frontmatter(md_content)


def obtener_tags_frontmatter(doc_name: str) -> list[str]:
    """Devuelve los tags frontmatter de un documento (vacía si no tiene)."""
    return list(DOC_TAGS.get(doc_name, []))


def reconstruir_frontmatter_con_tags(md_content: str, tags_nuevos: list[str]) -> str:
    """Reconstruye el frontmatter YAML de un documento Markdown con los tags dados.

    Si el documento ya tiene frontmatter, reemplaza la línea de tags (o la
    elimina si tags_nuevos está vacío). Si no tiene frontmatter y hay tags,
    crea uno nuevo. Devuelve el contenido con el frontmatter actualizado.
    """
    tags_str = ", ".join(tags_nuevos) if tags_nuevos else ""

    if md_content.startswith("---\n"):
        try:
            fin = md_content.index("\n---\n", 4)
            bloque = md_content[4:fin]
            resto = md_content[fin + 5:]
            nueva_lineas = []
            encontrado = False
            for linea in bloque.splitlines():
                if re.match(r"\s*tags\s*:", linea, re.IGNORECASE):
                    encontrado = True
                    if tags_str:
                        nueva_lineas.append(f"tags: [{tags_str}]")
                    # Si tags_nuevos está vacío, se omite la línea (se elimina)
                else:
                    nueva_lineas.append(linea)
            if tags_str and not encontrado:
                nueva_lineas.append(f"tags: [{tags_str}]")
            nuevo_bloque = "\n".join(nueva_lineas)
            return f"---\n{nuevo_bloque}\n---\n{resto}"
        except ValueError:
            pass

    # Sin frontmatter válido: crear uno nuevo solo si hay tags
    if tags_str:
        return f"---\ntags: [{tags_str}]\n---\n{md_content}"
    return md_content


def enmascarar_data_uris(texto: str) -> tuple[str, list[str]]:
    """Sustituye los data URIs base64 por marcadores para no resaltar dentro del
    binario: rompería el src de la imagen y contaría coincidencias ficticias."""
    uris = []

    def _mascara(m):
        uris.append(m.group(0))
        return "\x00%s\x00" % chr(0xE000 + len(uris) - 1)

    return _DATA_URI_RE.sub(_mascara, texto), uris


def restaurar_data_uris(texto: str, uris: list[str]) -> str:
    """Devuelve a su sitio los data URIs sustituidos por enmascarar_data_uris."""
    for i, uri in enumerate(uris):
        texto = texto.replace("\x00%s\x00" % chr(0xE000 + i), uri)
    return texto


IMAGE_EXTENSIONS = ('.png', '.jpg', '.jpeg', '.svg', '.webp')
# Sin '.xls': openpyxl no soporta el formato antiguo; aceptarlo generaba documentos rotos.
OFFICE_EXTENSIONS = ('.docx', '.pdf', '.pptx', '.xlsx')
TEXT_EXTENSIONS = ('.md', '.txt', '.csv', '.json', '.sql', '.py')
SUPPORTED_EXTENSIONS = OFFICE_EXTENSIONS + TEXT_EXTENSIONS + IMAGE_EXTENSIONS

ACRONIMOS_TECNICOS = {
    'cmdb': 'CMDB', 'jwt': 'JWT', 'ip': 'IP', 'san': 'SAN', 'wso2': 'WSO2',
    'hpe': 'HPE', 'ssl': 'SSL', 'tls': 'TLS', 'api': 'API', 'vm': 'VM',
    'drp': 'DRP', 'dns': 'DNS', 'ssh': 'SSH', 'http': 'HTTP', 'https': 'HTTPS',
    'cpu': 'CPU', 'ram': 'RAM', 'so': 'SO', 'cicd': 'CI/CD', 'vlan': 'VLAN',
    'dmz': 'DMZ', 'apm': 'APM', 'nsx': 'NSX', 'sql': 'SQL', 'csv': 'CSV',
    'pdf': 'PDF', 'av': 'AV', 'ha': 'HA', 'dc': 'DC', 'dr': 'DR', 'ad': 'AD',
    'lan': 'LAN', 'wan': 'WAN', 'vpn': 'VPN', 'l1': 'L1', 'l2': 'L2',
    'l3': 'L3', 'l4': 'L4', 'p1': 'P1', 'p2': 'P2', 'p3': 'P3',
    'balancer001': 'BALANCER001', 'purestorage': 'PureStorage',
    'vmware': 'VMware', 'vcloud': 'vCloud', 'redis': 'Redis',
    'nagios': 'Nagios', 'newrelic': 'NewRelic', 'postgresql': 'PostgreSQL',
    'mysql': 'MySQL', 'devops': 'DevOps'
}
CONECTORES_TITULO = {'de', 'del', 'la', 'las', 'el', 'los', 'y', 'en', 'para', 'por', 'con', 'a'}


def calcular_sha256(data: bytes) -> str:
    """Calcula el hash criptográfico SHA-256 de un bloque de bytes o archivo."""
    return hashlib.sha256(data).hexdigest()


def leer_texto_resiliente(filepath: str) -> str:
    """Lee un archivo de texto probando secuencialmente codificaciones comunes."""
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            with open(filepath, "r", encoding=enc) as f:
                return f.read()
        except (UnicodeDecodeError, UnicodeError):
            continue
        except Exception:
            break
    with open(filepath, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


def normalizar_nombre_archivo(nombre: str) -> str:
    """Normaliza un nombre de archivo a snake_case seguro para el sistema de archivos."""
    base, ext = os.path.splitext(nombre)
    base = re.sub(r'\.(docx|pdf|pptx|xlsx|xls|txt|md|csv|png|jpg|jpeg|svg|webp)$', '', base, flags=re.IGNORECASE)
    base = re.sub(r'^v\d+[-_]', '', base, flags=re.IGNORECASE)
    base = unicodedata.normalize('NFKD', base).encode('ascii', 'ignore').decode('utf-8')
    base = re.sub(r'(?i)\bv\s*(\d+)[\.\s_-]+(\d+)\b', r'v\1_\2', base)
    base = re.sub(r'[^a-zA-Z0-9_-]', '_', base)
    base = re.sub(r'_+', '_', base).strip('_').lower()
    return f"{base or 'archivo_sin_nombre'}{ext.lower()}"


def normalizar_titulo_display(nombre_o_doc: str) -> str:
    """Convierte nombres técnicos de archivo en títulos corporativos limpios preservando acrónimos."""
    raw = str(nombre_o_doc).replace('DIAGRAMA__', '').replace('DOC__', '')
    base, _ = os.path.splitext(raw)
    base = re.sub(r'\.(docx|pdf|pptx|xlsx|xls|txt|md|csv|png|jpg|jpeg|svg|webp)$', '', base, flags=re.IGNORECASE)
    base = re.sub(r'^v\d+[-_]', '', base, flags=re.IGNORECASE)
    base = re.sub(r'^\d+(\.\d+)+[-_]?[a-zA-Z0-9]+[-_]', '', base)
    base = re.sub(r'(?i)\bv[_ ]*(\d+)[_ ]+(\d+)\b', r'v\1.\2', base)
    base = re.sub(r'(?i)\bv[_ ]*(\d+)\b', r'v\1', base)
    texto = re.sub(r'\s+', ' ', base.replace('_', ' ').replace('-', ' ')).strip()
    if not texto:
        return str(nombre_o_doc)

    palabras = []
    for i, p in enumerate(texto.split()):
        p_low = p.lower()
        if p_low in ACRONIMOS_TECNICOS:
            palabras.append(ACRONIMOS_TECNICOS[p_low])
        elif p_low in CONECTORES_TITULO and i > 0:
            palabras.append(p_low)
        elif re.match(r'^v\d+(\.\d+)*$', p_low) or (p.isupper() and len(p) <= 4):
            palabras.append(p)
        else:
            palabras.append(p.capitalize())
    return ' '.join(palabras)


def sanitizar_nombre_descarga(doc_name: str, version: int, ext_salida: str) -> str:
    """Genera un nombre de archivo limpio para descargas sin dobles extensiones."""
    base = os.path.splitext(normalizar_nombre_archivo(doc_name))[0]
    base = re.sub(r'_v\d+$', '', base)
    ext = ext_salida if ext_salida.startswith('.') else f".{ext_salida}"
    return f"{base}_v{version}{ext}"


def generar_ficha_diagrama(image_filename: str, orig_rel_path: str = "", sha256_hash: str = "", caption: str = "", resumen: str = "", elementos: str = "", texto_ocr: str = "", categoria: str = "Topología y Arquitectura") -> str:
    """Genera una ficha técnica Markdown estructurada asociada a un diagrama o imagen gráfica."""
    nombre_limpio = os.path.splitext(os.path.basename(image_filename))[0].replace("_", " ").replace("-", " ").title()
    fecha_hoy = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    clean_orig = orig_rel_path.replace("\\", "/") if orig_rel_path else f"assets/{image_filename}"
    caption_txt = caption.strip() or f"Esquema visual de {nombre_limpio}"
    resumen_txt = resumen.strip() or f"Esquema visual correspondiente a {nombre_limpio}. Contiene especificaciones de topología, conectividad o procedimiento operativo."
    elementos_txt = elementos.strip() or "- Servidores y Nodos de Cómputo\n- Direccionamiento IP y Enlaces de Red\n- Interfaces de Integración"
    ocr_txt = texto_ocr.strip() or f"[Indexación de Diagrama]: {nombre_limpio} (Ubicación: assets/{image_filename})"

    return f"""# [FICHA TÉCNICA DE DIAGRAMA] {nombre_limpio}

## 1. Metadatos del Activo Gráfico
* **Archivo Binario:** `assets/{image_filename}`
* **Pie de Imagen (Caption):** {caption_txt}
* **Ruta de Origen:** `{clean_orig}`
* **Firma SHA-256:** `{sha256_hash or 'N/A'}`
* **Fecha de Ingesta:** `{fecha_hoy}`
* **Categoría:** `{categoria}`

---

## 2. Esquema del Diagrama
![{caption_txt}](assets/{image_filename})

---

## 3. Resumen y Contexto Técnico
{resumen_txt}

---

## 4. Elementos Técnicos Identificados (Indexables)
{elementos_txt}

---

## 5. Texto Extraído y Términos Clave
```text
{ocr_txt}
```
"""


def obtener_ruta_original(doc_name: str, md_content: str = "") -> str | None:
    """Localiza la ruta del archivo binario original asociado a un documento Markdown."""
    # 1. Chequeo directo en DOCS_DIR y ORIGINALS_DIR.
    # Una ficha Markdown nunca es el archivo original: es la representacion del
    # binario del que se genero. Devolverla hacia que el visor tratara la propia
    # ficha como imagen de diagrama y fallara al abrirla (UnidentifiedImageError).
    if not doc_name.lower().endswith(".md"):
        for base_dir in (DOCS_DIR, ORIGINALS_DIR):
            p = os.path.join(base_dir, doc_name)
            if os.path.exists(p) and os.path.isfile(p):
                return p

    base = os.path.splitext(doc_name)[0]
    base_clean = re.sub(r'\.(png|jpg|jpeg|svg|webp|docx|pdf|xlsx|xls|pptx)$', '', re.sub(r'^(DIAGRAMA__|DOC__)', '', base, flags=re.IGNORECASE), flags=re.IGNORECASE)

    # 2. Búsqueda por extensión candidata en assets, originals y docs
    rutas_busqueda = [
        (ASSETS_DIR, IMAGE_EXTENSIONS),
        (ORIGINALS_DIR, SUPPORTED_EXTENSIONS),
        (DOCS_DIR, OFFICE_EXTENSIONS + IMAGE_EXTENSIONS),
    ]
    for dir_path, exts in rutas_busqueda:
        for b_name in (base, base_clean):
            for ext in exts:
                cand = os.path.join(dir_path, f"{b_name}{ext}")
                if os.path.exists(cand):
                    return cand

    # 3. Extracción de metadatos desde el Markdown (siempre confinado a data/)
    if md_content:
        for pattern in (r'\*\*Archivo Binario:\*\*\s*`([^`]+)`', r'!\[.*?\]\((assets/[^\)]+)\)'):
            m = re.search(pattern, md_content)
            if m:
                rel = m.group(1).replace("/", os.sep)
                cand = validar_ruta_segura(
                    os.path.join(DOCS_DIR, rel),
                    (DOCS_DIR, ASSETS_DIR, ORIGINALS_DIR, INBOX_DIR),
                )
                if cand:
                    return cand

        m_orig = re.search(r'\*\*(?:Ubicación Origen|Ruta de Origen):\*\*\s*`([^`]+)`', md_content)
        if m_orig:
            orig_s = m_orig.group(1)
            for base_dir in (INBOX_DIR, ORIGINALS_DIR, ""):
                cand = validar_ruta_segura(
                    os.path.join(base_dir, orig_s),
                    (DOCS_DIR, ASSETS_DIR, ORIGINALS_DIR, INBOX_DIR),
                )
                if cand:
                    return cand

    # 4. Sin binario asociado, la ficha Markdown se muestra a si misma: el panel
    #    "Archivo Original" sigue ofreciendo el documento y su descarga.
    p = os.path.join(DOCS_DIR, doc_name)
    if os.path.exists(p) and os.path.isfile(p):
        return p

    return None


# cache_resource comparte el mismo objeto entre sesiones: los documentos
# (strings inmutables) dejan de duplicarse por usuario; cada sesión conserva
# solo el índice del doc_store.
_md_converter = None


def _obtener_markitdown():
    """Instancia única: construir MarkItDown() por archivo cuesta ~85 ms."""
    global _md_converter
    if _md_converter is None:
        from markitdown import MarkItDown
        _md_converter = MarkItDown()
    return _md_converter


@st.cache_resource(show_spinner=False, max_entries=512)
def _cargar_documento_individual_cached(filepath: str, mtime: float) -> str:
    ext = os.path.splitext(filepath)[1].lower()
    fname = os.path.basename(filepath)

    # Sin ".xls": openpyxl no soporta el formato antiguo (BadZipFile); el error
    # se convertía en "contenido" del documento y se indexaba en búsqueda/RAG.
    if ext == ".xlsx":
        return procesar_excel_limpio(filepath)
    if ext in IMAGE_EXTENSIONS:
        target = os.path.join(ASSETS_DIR, fname)
        if not os.path.exists(target) and filepath != target:
            import shutil
            shutil.copy2(filepath, target)
        with open(filepath, "rb") as f:
            fhash = calcular_sha256(f.read())
        # Ruta relativa, no absoluta: la ficha indexada y persistida no debe
        # exponer la estructura del filesystem del servidor.
        return generar_ficha_diagrama(image_filename=fname, orig_rel_path=f"assets/{fname}", sha256_hash=fhash)
    if ext in (".md", ".txt", ".csv", ".json", ".sql", ".py"):
        return leer_texto_resiliente(filepath)

    try:
        return _obtener_markitdown().convert(filepath, keep_data_uris=False).text_content or ""
    except Exception:
        if ext in TEXT_EXTENSIONS:
            return leer_texto_resiliente(filepath)
        # Sin el extra [pdf] el conversor falla y el fallback decodificaba el
        # binario como texto: metía mojibake en doc_store (búsqueda y RAG).
        return f"> **[Texto no extraíble]** No se pudo convertir `{fname}`. Usa la vista del documento original o descarga el archivo."


def resolver_ruta_imagen_a_base64(src_path: str, ruta_original: str | None = None) -> str:
    """Resuelve rutas de imagen locales a Data URI base64 seguro limitando a 400 KB."""
    if not src_path or (src_path.startswith("data:image/") and not src_path.endswith("...")):
        return src_path or ""

    clean = src_path.strip().replace("/", os.sep).replace("\\", os.sep)
    fname = os.path.basename(clean)
    candidatos = [src_path, os.path.join(DOCS_DIR, clean), os.path.join(ASSETS_DIR, fname), os.path.join(ORIGINALS_DIR, fname), os.path.join(DOCS_DIR, fname)]
    if ruta_original and os.path.exists(ruta_original):
        candidatos.extend([os.path.join(os.path.dirname(ruta_original), fname), os.path.join(os.path.dirname(ruta_original), clean)])

    # Raíces permitidas: sin esto, un md con ![x](../../.env) incrustaba
    # credenciales en el DOM (fuga de .env / users.json).
    raices = [os.path.realpath(r) + os.sep for r in (DOCS_DIR, ASSETS_DIR, ORIGINALS_DIR)]
    for cand in candidatos:
        if not os.path.isfile(cand) or os.path.getsize(cand) > 400 * 1024:
            continue
        real = os.path.realpath(cand)
        if not any(real.startswith(r) for r in raices):
            continue
        ext = os.path.splitext(real)[1].lower()
        if ext not in IMAGE_EXTENSIONS:
            continue
        mime = 'jpeg' if ext in ('.jpg', '.jpeg') else 'svg+xml' if ext == '.svg' else ext.lstrip('.')
        try:
            with open(real, "rb") as f:
                return f"data:image/{mime};base64,{base64.b64encode(f.read()).decode('utf-8')}"
        except Exception:
            pass
    return ""


def preparar_markdown_con_imagenes(md_content: str, ruta_original: str | None = None) -> str:
    """Prepara el contenido Markdown para la pestaña de Vista Formateada protegiendo el DOM."""
    if not md_content:
        return ""
    # El contenido viene de archivos subidos: se escapa el HTML crudo y se deja
    # solo markdown (encabezados, tablas, imágenes). El chrome de la app se
    # agrega después, ya confiable.
    md_content = html.escape(md_content)
    res = re.sub(r'!\[([^\]]*)\]\((?:data:image/[^;]+;base64\.\.\.)\)', r'<span style="margin: 4px 0; display: inline-block; font-size: 0.78rem; color: var(--text-muted);">Gráfico / Diagrama en Documento Original</span>', md_content)

    if not re.search(r'!\[.*?\]\(.*?\)|<img\s+[^>]*src=', res):
        m_bin = re.search(r'\*\*Archivo Binario:\*\*\s*`([^`]+)`', res)
        img_ref = m_bin.group(1) if m_bin else (ruta_original if (ruta_original and any(ruta_original.lower().endswith(e) for e in IMAGE_EXTENSIONS)) else None)
        if img_ref:
            b64 = resolver_ruta_imagen_a_base64(img_ref, ruta_original=ruta_original)
            if b64:
                m_cap = re.search(r'\*\*Pie de Imagen \(Caption\):\*\*\s*(.+)', res)
                caption = m_cap.group(1).strip() if m_cap else 'Esquema visual de arquitectura'
                card = f'\n<div style="text-align:center;margin:16px 0 22px;padding:14px;background:rgba(128,128,128,0.04);border:1px solid rgba(128,128,128,0.18);border-radius:8px;"><img src="{b64}" alt="{caption}" style="max-width:100%;max-height:600px;border-radius:6px;box-shadow:0 4px 14px rgba(0,0,0,0.12);" /><div style="font-size:0.8rem;font-weight:500;opacity:0.75;margin-top:8px;">{caption}</div></div>\n'
                partes = res.split('\n---\n', 1)
                res = f"{partes[0]}\n---\n{card}\n{partes[1]}" if len(partes) == 2 else f"{card}\n{res}"

    def _sub_img(m):
        alt, src = m.group(1), m.group(2)
        if src.startswith("data:image/") and not src.endswith("..."):
            return m.group(0)
        b64 = resolver_ruta_imagen_a_base64(src, ruta_original=ruta_original)
        return f"![{alt}]({b64})" if b64 else m.group(0)

    res = re.sub(r'!\[([^\]]*)\]\(([^)]+)\)', _sub_img, res)
    return res


def leer_entrada_zip_segura(zf, info, limite: int) -> bytes | None:
    """Lee una entrada ZIP con tope de tamaño descomprimido.

    Devuelve None si la entrada excede el límite, sin descomprimirla completa:
    el tope se aplica a los bytes leídos, no al tamaño declarado en el paquete.
    """
    with zf.open(info) as fh:
        datos = fh.read(limite + 1)
    return None if len(datos) > limite else datos


def cargar_documento_individual(filepath: str) -> str:
    """Convierte un archivo al Markdown estructurado con cache por mtime.

    Doble cache: memoria (cache_resource, entre sesiones del proceso) y disco
    (data/docs_cache/, entre reinicios: deploy o run-on-save). La clave es
    (ruta, mtime), asi una reedicion invalida sola la entrada; solo texto,
    nunca pickle. Ceiling: un error transitorio de parseo (archivo bloqueado)
    queda cacheado hasta la proxima edicion del archivo.
    """
    mtime = os.path.getmtime(filepath) if os.path.exists(filepath) else 0.0
    if os.path.splitext(filepath)[1].lower() in IMAGE_EXTENSIONS:
        # Sin cache disco: esta rama copia el grafico a assets/ y el salto
        # dejaria assets/ vacio; ademas es rapida (sha256 de un archivo corto).
        return _cargar_documento_individual_cached(filepath, mtime)

    ruta_cache = _ruta_cache_disco(filepath)
    try:
        with open(ruta_cache, "r", encoding="utf-8", newline="") as f:
            cabecera, sep, contenido = f.read().partition("\n")
        if sep and float(cabecera) == mtime:
            return contenido
    except (OSError, ValueError):
        pass

    contenido = _cargar_documento_individual_cached(filepath, mtime)
    try:
        os.makedirs(DOCS_CACHE_DIR, exist_ok=True)
        tmp = ruta_cache + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            f.write(f"{mtime!r}\n{contenido}")
        os.replace(tmp, ruta_cache)
    except OSError:
        pass  # sin disco seguimos con la cache de memoria
    return contenido


def _ruta_cache_disco(filepath: str) -> str:
    """Una entrada por ruta absoluta: reescribir reemplaza a la anterior (autolimpieza)."""
    nombre = hashlib.sha1(os.path.abspath(filepath).encode("utf-8")).hexdigest()
    return os.path.join(DOCS_CACHE_DIR, nombre)


def limpiar_cache_documentos():
    """Limpia la caché de documentos (memoria y disco) para asegurar la recarga fresca."""
    _cargar_documento_individual_cached.clear()
    for old in glob.glob(os.path.join(DOCS_CACHE_DIR, "*")):
        try:
            os.remove(old)
        except OSError:
            pass


def cargar_documentos_locales(doc_store: dict, force: bool = False) -> dict:
    """Carga y sincroniza todos los documentos de data/docs/ en el almacén de memoria."""
    if os.path.exists(DOCS_DIR):
        if force:
            limpiar_cache_documentos()
            doc_store.clear()

        for doc_file in glob.glob(os.path.join(DOCS_DIR, "*.*")):
            fname = os.path.basename(doc_file)
            # Solo tipos soportados: un ~$lockfile_office.bak o un .db suelto
            # entraba a doc_store como documento con placeholder "[Texto no extraíble]".
            if os.path.splitext(fname)[1].lower() not in SUPPORTED_EXTENSIONS:
                continue
            if fname not in doc_store:
                try:
                    doc_store[fname] = cargar_documento_individual(doc_file)
                except Exception as e:
                    logger.warning("[PROCESADOR] No se pudo cargar '%s': %s", fname, e)
            # Indexar tags frontmatter del documento Markdown cargado.
            indexar_tags_documento(fname, doc_store.get(fname, ""))

        if os.path.exists(ASSETS_DIR):
            for asset_file in glob.glob(os.path.join(ASSETS_DIR, "*.*")):
                if os.path.splitext(asset_file)[1].lower() in IMAGE_EXTENSIONS:
                    # Misma clave que genera la ingesta (extensión incluida): con el
                    # stem se duplicaba el mismo diagrama en búsqueda, RAG y tags.
                    ficha_name = f"DIAGRAMA__{os.path.basename(asset_file)}.md"
                    if ficha_name not in doc_store:
                        try:
                            doc_store[ficha_name] = cargar_documento_individual(asset_file)
                        except Exception as e:
                            logger.warning("[PROCESADOR] No se pudo cargar el activo '%s': %s", asset_file, e)
                    indexar_tags_documento(ficha_name, doc_store.get(ficha_name, ""))
    return doc_store
 

def procesar_e_ingestar_binario(
    clean_name: str,
    buf: bytes,
    doc_store: dict,
    autor: str = "Técnico / Panel Lateral",
    origen_detalle: str = "Carga en panel lateral",
    tags: list[str] | None = None
) -> tuple[str, str]:
    """Procesa e ingesta un archivo binario, versionándolo, asignando tags y actualizando doc_store."""
    ext = os.path.splitext(clean_name)[1].lower()
    nuevo_hash = calcular_sha256(buf)

    # 1. Preservar siempre en data/originals/
    os.makedirs(ORIGINALS_DIR, exist_ok=True)
    with open(os.path.join(ORIGINALS_DIR, clean_name), "wb") as f_orig:
        f_orig.write(buf)

    # 2. Imágenes y Diagramas
    if ext in IMAGE_EXTENSIONS:
        os.makedirs(ASSETS_DIR, exist_ok=True)
        os.makedirs(DOCS_DIR, exist_ok=True)
        with open(os.path.join(ASSETS_DIR, clean_name), "wb") as f_asset:
            f_asset.write(buf)

        doc_md_name = f"DIAGRAMA__{clean_name}.md"
        md_save_path = os.path.join(DOCS_DIR, doc_md_name)
        ficha_content = generar_ficha_diagrama(
            image_filename=clean_name,
            orig_rel_path=f"assets/{clean_name}",
            sha256_hash=nuevo_hash,
            categoria=origen_detalle
        )
        if tags:
            asignar_tags_documento(clean_name, tags)
            asignar_tags_documento(doc_md_name, tags)

        if os.path.exists(md_save_path):
            with open(md_save_path, "r", encoding="utf-8", errors="ignore") as f_ex:
                ex_content = f_ex.read()
            # Comparar el sha de la imagen, no la ficha completa: la ficha incluye
            # la fecha de ingesta, así que nunca sería idéntica entre cargas.
            m_sha = re.search(r"Firma SHA-256:\*\* `([0-9a-f]{64})`", ex_content)
            if m_sha and m_sha.group(1) == nuevo_hash:
                return "sin_cambios", f"Diagrama '{clean_name}' sin cambios."
            with open(md_save_path, "w", encoding="utf-8") as f_out:
                f_out.write(ficha_content)
            doc_store[doc_md_name] = ficha_content
            nueva_v = guardar_nueva_version(
                doc_name=doc_md_name,
                nuevo_contenido=ficha_content,
                autor=autor,
                comentario=f"Actualización de activo gráfico '{clean_name}'",
                doc_store=doc_store
            )
            return "actualizado", f"Diagrama '{clean_name}' actualizado (v{nueva_v})."
        else:
            with open(md_save_path, "w", encoding="utf-8") as f_out:
                f_out.write(ficha_content)
            doc_store[doc_md_name] = ficha_content
            inicializar_version_inicial_si_no_existe(
                doc_name=doc_md_name,
                contenido_actual=ficha_content,
                autor=autor,
                comentario=f"Carga inicial de activo gráfico '{clean_name}'"
            )
            return "nuevo", f"Diagrama '{clean_name}' agregado (v1)."

    # 3. Documentos Ofimáticos, Excel, PDF y Texto
    else:
        if tags:    
            asignar_tags_documento(clean_name, tags)

        os.makedirs(DOCS_DIR, exist_ok=True)
        save_path = os.path.join(DOCS_DIR, clean_name)
        if os.path.exists(save_path):
            with open(save_path, "rb") as f:
                existente_bytes = f.read()
            if nuevo_hash == calcular_sha256(existente_bytes):
                return "sin_cambios", f"Archivo '{clean_name}' sin cambios."
            with open(save_path, "wb") as f:
                f.write(buf)
            content = cargar_documento_individual(save_path)
            doc_store[clean_name] = content
            nueva_v = guardar_nueva_version(
                doc_name=clean_name,
                nuevo_contenido=content,
                autor=autor,
                comentario=f"Actualización de archivo '{clean_name}' ({origen_detalle})",
                doc_store=doc_store
            )
            return "actualizado", f"Archivo '{clean_name}' actualizado (v{nueva_v})."
        else:
            with open(save_path, "wb") as f:
                f.write(buf)
            content = cargar_documento_individual(save_path)
            doc_store[clean_name] = content
            inicializar_version_inicial_si_no_existe(
                doc_name=clean_name,
                contenido_actual=content,
                autor=autor,
                comentario=f"Carga inicial de archivo ({origen_detalle})"
            )
            return "nuevo", f"Documento '{clean_name}' agregado (v1)."

