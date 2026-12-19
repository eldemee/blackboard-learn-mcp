import asyncio
import functools
import json
import logging
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from mcp.server.fastmcp import FastMCP

from . import config, participacion, profesor
from .blackboard_client import (
    BlackboardClient, BlackboardUnavailable, SessionExpired, fmt_date, parse_date, temporary_error,
)

mcp = FastMCP("Blackboard")
log = logging.getLogger("blackboard")
_client: BlackboardClient | None = None
_login: subprocess.Popen | None = None
_login_lock = asyncio.Lock()
_login_ok = 0.0  # cuándo terminó bien el último inicio de sesión

MAX_CHARS = 80_000
_AVISO_DESCARGAS = ("\n\n_Los materiales son de sus autores: son para tu uso personal y no se pueden "
                    "compartir sin su permiso._")
_DONDE_CONFIGURAR = "Configuración (Ctrl + ,) → Desktop app → Extensions → Blackboard"
# Segundos que se espera a que la ventana entre sola (si el navegador ya recordaba la sesión)
_ESPERA_RAPIDA = 20


def get_client() -> BlackboardClient:
    global _client
    if _client is None:
        _client = BlackboardClient()
    return _client


def _json(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2)


def _ultima_linea_log() -> str:
    try:
        lines = config.login_log().read_text(encoding="utf-8", errors="replace").strip().splitlines()
    except OSError:
        return ""
    return lines[-1] if lines else ""


async def _comprobar_direccion(base_url: str) -> str:
    """Texto de error si la dirección no es la de un Blackboard Learn; vacío si lo es."""
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=True) as c:
            resp = await c.get(f"{base_url}/learn/api/public/v1/system/version")
    except Exception:
        return (f"No se puede conectar con {base_url}. Comprueba tu conexión a internet y la dirección "
                f"de tu Blackboard en Claude: {_DONDE_CONFIGURAR}.")
    if error := temporary_error(resp.status_code):
        return error
    final = f"{resp.url.scheme}://{resp.url.netloc.decode()}"
    if urlsplit(final).netloc.lower() != urlsplit(base_url).netloc.lower():
        return (f"La dirección {base_url} lleva a {final}. Pon {final} como dirección de tu Blackboard "
                f"en Claude: {_DONDE_CONFIGURAR}.")
    if resp.status_code == 403:
        return (f"Blackboard no te deja ver la versión (403). Abre {base_url} en el navegador. "
                "Si no parece un Blackboard Learn, comprueba la dirección. Si es tu campus, "
                "consulta con el soporte de tu universidad.")
    try:
        es_blackboard = resp.status_code == 200 and "learn" in resp.json()
    except ValueError:
        es_blackboard = False
    if not es_blackboard:
        return (f"{base_url} no parece un Blackboard Learn, así que no he abierto ninguna ventana para entrar. "
                "Entra en tu campus virtual con el navegador y copia la dirección que aparece arriba; ponla en "
                f"{_DONDE_CONFIGURAR}. Si tu universidad usa Moodle, Canvas u otra plataforma, este conector no sirve.")
    return ""


async def abrir_login(cambiar_cuenta: bool = False) -> tuple[str, bool]:
    """Abre la ventana para iniciar sesión, si no está ya abierta.

    Devuelve (mensaje para Claude, True si la sesión ya está lista y se puede reintentar).
    """
    global _login, _login_ok
    async with _login_lock:  # dos herramientas a la vez no abren dos ventanas
        if _login is not None and _login.poll() is None:
            return ("**Falta iniciar sesión.** La ventana para entrar en Blackboard ya está abierta "
                    "(puede estar detrás de Claude o en la barra de tareas). Dile al usuario que inicie sesión "
                    "en ella y que te avise; no vuelvas a llamar a la herramienta hasta entonces."), False
        if not cambiar_cuenta and time.time() - _login_ok < 120:
            return ("**Blackboard no acepta la sesión** aunque se acaba de iniciar. Puede que Blackboard esté "
                    "fallando ahora mismo: prueba otra vez en unos minutos. Si sigue igual, usa la herramienta "
                    "cerrar_sesion y vuelve a entrar."), False
        base_url = config.blackboard_url()
        problema = await _comprobar_direccion(base_url)
        if problema:
            return f"**No se puede iniciar sesión.** {problema}", False
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        args = [sys.executable, "-m", "blackboard_mcp.login"] + (["--nueva"] if cambiar_cuenta else [])
        with open(config.login_log(), "w", encoding="utf-8") as out:
            _login = subprocess.Popen(
                args, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, creationflags=flags,
                env=_entorno_login(),
            )
        proceso = _login

    # Si el navegador ya recordaba la sesión, la ventana entra y se cierra sola en unos segundos
    for _ in range(_ESPERA_RAPIDA * 2):
        await asyncio.sleep(0.5)
        codigo = proceso.poll()
        if codigo == 0:
            _login_ok = time.time()
            return "", True
        if codigo is not None:
            return (f"**No se pudo iniciar sesión.** {_ultima_linea_log() or 'El navegador se cerró.'} "
                    "Si quieres, vuelve a intentarlo."), False
        if "descargando Chromium" in _ultima_linea_log():
            return ("**Falta iniciar sesión.** Como no hay Edge ni Chrome, se está descargando un navegador "
                    "(unos 150 MB, solo esta vez); después se abrirá una ventana para entrar en Blackboard. "
                    "Dile al usuario que espere, inicie sesión en ella y te avise."), False
    return (f"**Falta iniciar sesión.** Se ha abierto una ventana del navegador con {base_url} "
            "(puede estar detrás de Claude o en la barra de tareas). Dile al usuario que inicie sesión con su "
            "cuenta de la universidad; la ventana se cierra sola al terminar. Cuando el usuario te avise, vuelve "
            "a intentarlo. No vuelvas a llamar a la herramienta hasta entonces."), False


def _entorno_login() -> dict:
    """Entorno para la ventana de inicio de sesión: encuentra el paquete aunque no esté instalado."""
    src = str(Path(__file__).resolve().parents[1])
    ruta = os.pathsep.join(p for p in (src, os.environ.get("PYTHONPATH", "")) if p)
    return {**os.environ, "PYTHONPATH": ruta, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}


def _error_claro(e: Exception) -> str:
    if isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout)):
        return "**No se puede conectar con Blackboard.** Comprueba tu conexión a internet y vuelve a intentarlo."
    if isinstance(e, httpx.TimeoutException):
        return "**Blackboard tarda demasiado en responder.** Prueba otra vez en un rato."
    if isinstance(e, (ValueError, PermissionError, BlackboardUnavailable)):
        return f"**No se ha podido hacer.** {e}"
    return f"**Error inesperado:** {type(e).__name__}: {e}"


def _safe(fn):
    """Convierte los errores en un texto claro para Claude en vez de romper la herramienta.

    Si falta la sesión, abre la ventana para entrar; si entra sola en unos segundos, repite la
    consulta sin que el usuario tenga que hacer nada.
    """
    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        if _client is not None:
            _client.avisos.clear()
        for intento in range(2):
            try:
                result = await fn(*args, **kwargs)
                if _client is not None and _client.avisos:
                    result += "\n\n" + "\n".join(f"⚠️ {a}" for a in _client.avisos)
                return result
            except SessionExpired:
                mensaje, lista = await abrir_login()
                if not lista or intento:
                    return mensaje or "**Falta iniciar sesión.** Vuelve a intentarlo."
            except config.ConfigError as e:
                return f"**Falta la dirección de Blackboard.** {e}"
            except Exception as e:
                if isinstance(e, (ValueError, PermissionError, BlackboardUnavailable, httpx.HTTPError)):
                    log.info("%s: %s", fn.__name__, e)  # error previsto: se explica al usuario
                else:
                    log.exception("Error en %s", fn.__name__)
                return _error_claro(e)
    return wrapper


def _fmt_tasks(tasks: list) -> str:
    now = datetime.now(timezone.utc)
    vencidas, proximas, hechas = [], [], []
    for t in tasks:
        when = parse_date(t["fecha"])
        past = when is not None and when < now
        if not past:
            proximas.append(t)
        elif t["entrega"] and t["estado"] == "sin entregar":
            vencidas.append(t)
        elif t["entrega"]:
            hechas.append(t)  # entregadas, corregidas, exentas o sin entrega en Blackboard

    def line(t):
        estado = "" if t["estado"] == "evento" else f" — _{t['estado']}_"
        tipo = f" ({t['tipo']})" if t["tipo"] and not t["entrega"] else ""
        return f"- **{t['asignatura']}**: {t['titulo']}{tipo}  \n  {fmt_date(t['fecha'])}{estado}"

    parts = []
    if vencidas:
        parts += ["### ⚠️ Vencidas sin entregar"] + [line(t) for t in vencidas] + [""]
    if proximas:
        parts += ["### 📅 Próximas"] + [line(t) for t in proximas] + [""]
    if hechas:
        parts += ["### ✅ Ya pasadas"] + [line(t) for t in hechas] + [""]
    if not parts:
        return "_No hay entregas ni eventos en el calendario de esas fechas._"
    return "## Tareas y entregas\n\n" + "\n".join(parts)


def _fmt_announcements(items: list) -> str:
    if not items:
        return "_No hay anuncios._"
    lines = ["## Anuncios\n"]
    for a in items:
        nuevo = " 🆕" if a.get("leido") is False else ""
        identificador = f" (ID {a['id']})" if a.get("id") else ""
        lines.append(f"### {a['titulo']}{nuevo}{identificador}")
        lines.append(f"**{a['asignatura']}** · {fmt_date(a['fecha'])}\n")
        if a["texto"]:
            lines.append(a["texto"])
        for adj in a.get("adjuntos", []):
            lines.append(f"- 📎 {adj['nombre']} — {adj['url']}")
        lines.append("")
    return "\n".join(lines)


def _fmt_grades(asignatura: str, grades: list) -> str:
    lines = [f"### {asignatura}"]
    for g in grades:
        sobre = f" / {g['sobre']:g}" if isinstance(g["sobre"], (int, float)) and g["nota"] else ""
        nota = f"**{g['nota']}{sobre}**" if g["nota"] else ""
        detalle = ", ".join(x for x in (nota, g["estado"] if not g["nota"] else "", g["fecha_limite"] and f"límite {g['fecha_limite']}") if x)
        lines.append(f"- {g['elemento']}: {detalle}")
        if g["comentario"]:
            lines.append(f"  > {g['comentario'][:500]}")
    return "\n".join(lines)


_CONTENT_TYPES = {
    "resource/x-bb-folder": "📁",
    "resource/x-bb-lesson": "📁",
    "resource/x-bb-file": "📄",
    "resource/x-bb-document": "📝",
    "resource/x-bb-asmt-test-link": "✏️",
    "resource/x-bb-assignment": "✏️",
    "resource/x-bb-externallink": "🔗",
    "resource/x-bb-blti-link": "🔗",
}


def _fmt_content(asignatura: str, tree: list, mostrar_ids=False) -> str:
    if not tree:
        return f"_{asignatura}: el curso no tiene contenido visible._"
    lines = [f"## Contenido de {asignatura}\n"]
    for item in tree:
        indent = "  " * (len(item["path"]) - 1)
        if item["title"] != "ultraDocumentBody":
            icon = _CONTENT_TYPES.get(item["content_handler"], "•")
            identificador = f" (ID {item['id']})" if mostrar_ids and item.get("id") else ""
            lines.append(f"{indent}- {icon} {item['title']}{identificador}")
        if "enunciado" in item:
            if item["enunciado"]:
                lines.extend(f"{indent}  > {line}" for line in item["enunciado"].splitlines())
            else:
                lines.append(f"{indent}  _Sin texto de enunciado en el listado del curso._")
            indent += "  "
        for a in item["attachments"]:
            lines.append(f"{indent}- 📎 {a['name']} — {a['url']}")
    return "\n".join(lines)


# ------------------------------------------------------------------
# Lo principal: tareas, anuncios, notas y materiales
# ------------------------------------------------------------------

@mcp.tool()
@_safe
async def ver_tareas(dias_atras: int = 14, dias_adelante: int = 60) -> str:
    """Tus entregas y fechas del calendario de Blackboard, con el estado de cada entrega
    (sin entregar, entregada sin corregir, corregida con nota). Separa vencidas sin entregar,
    próximas y ya pasadas. Si eres profesor, solo muestra la fecha y tu rol en ese curso.
    Úsalo para '¿qué tareas tengo?', '¿qué tengo que entregar?',
    '¿se me ha pasado algo?', '¿qué deadlines tengo?'.
    """
    tasks = await get_client().get_tasks(dias_atras=dias_atras, dias_adelante=dias_adelante)
    return _fmt_tasks(tasks)


@mcp.tool()
@_safe
async def entregar_tarea(internal_id: str, tarea: str, ruta_archivo: str = "", texto: str = "",
                         comentario: str = "") -> str:
    """Solo para alumnos. Entrega la tarea ahora. Úsalo solo cuando el usuario lo pida expresamente.
    La entrega no se puede retirar. Usa el internal_id de listar_cursos y el título exacto de la tarea
    o el ID de su columna. Indica texto, archivo local o ambos. El comentario es opcional.
    El archivo debe estar en tu carpeta de usuario (máximo 100 MB). La API solo documenta
    los adjuntos de entregas en Blackboard Original.
    """
    return await participacion.entregar_tarea(get_client(), internal_id.strip(), tarea.strip(),
                                              ruta_archivo, texto, comentario)


@mcp.tool()
@_safe
async def ver_foros(internal_id: str) -> str:
    """Lista los foros de debate de un curso Ultra con título, descripción e ID. Usa el internal_id de listar_cursos."""
    return await participacion.ver_foros(get_client(), internal_id.strip())


@mcp.tool()
@_safe
async def leer_foro(internal_id: str, foro: str) -> str:
    """Lee los 100 mensajes y respuestas más recientes de un foro Ultra. Indica su título o ID de ver_foros."""
    return await participacion.leer_foro(get_client(), internal_id.strip(), foro.strip())


@mcp.tool()
@_safe
async def responder_foro(internal_id: str, foro: str, texto: str, responder_a: str = "") -> str:
    """Publica en un foro Ultra. Úsalo solo cuando el usuario lo pida expresamente.
    Indica el título o ID de ver_foros. Para responder a un mensaje, usa su ID de leer_foro
    en responder_a. Si lo dejas vacío se publica un mensaje nuevo.
    """
    return await participacion.responder_foro(get_client(), internal_id.strip(), foro.strip(), texto, responder_a.strip())


@mcp.tool()
@_safe
async def ver_anuncios(internal_id: str = "", limite: int = 10) -> str:
    """Anuncios de los profesores, del más nuevo al más viejo (🆕 = sin leer).
    En los cursos donde eres profesor incluye el ID de cada anuncio.
    - internal_id: un curso concreto (p. ej. _113274_1). Vacío = todos los cursos de este año.
    - limite: cuántos anuncios devolver.
    """
    client = get_client()
    items = await client.get_announcements(internal_id=internal_id.strip() or None, limit=limite)
    return _fmt_announcements(items)


@mcp.tool()
@_safe
async def ver_notas(internal_id: str = "") -> str:
    """Tus notas: cada elemento calificable con tu nota, su estado y los comentarios del profesor.
    - internal_id: un curso concreto (p. ej. _113274_1). Vacío = todos los cursos de este año.
    """
    client = get_client()
    courses = [await client._course(internal_id.strip(), strict=True)] if internal_id.strip() else await client.get_courses()
    parts = []
    for c in courses:
        if c.get("rol") == "profesor":
            parts.append(f"### {c['asignatura']}\nAquí eres profesor. Usa profesor_resumen_notas "
                         "para consultar las estadísticas del curso.")
            continue
        grades = await client.get_grades(c["internal_id"])
        if grades:
            parts.append(_fmt_grades(c["asignatura"], grades))
    if not parts:
        return "_Todavía no hay elementos calificables en tus cursos._"
    return "## Notas\n\n" + "\n\n".join(parts)


@mcp.tool()
@_safe
async def ver_contenido_curso(internal_id: str) -> str:
    """Todo el contenido de un curso: carpetas, documentos, actividades con enunciados y adjuntos
    (apuntes, diapositivas, PDFs) con su URL. Para leer un archivo, pasa su URL a leer_archivo.
    Usa listar_cursos para obtener el internal_id (p. ej. _113274_1). Si eres profesor incluye los ID.
    """
    client = get_client()
    course = await client._course(internal_id.strip(), strict=True)
    tree = await client.get_course_content_tree(internal_id.strip())
    return _fmt_content(course["asignatura"], tree, mostrar_ids=course.get("rol") == "profesor")


@mcp.tool()
@_safe
async def ver_enunciados(internal_id: str, titulo: str = "") -> str:
    """Instrucciones publicadas de las tareas y evaluaciones del curso, sin iniciar intentos.
    Usa listar_cursos para obtener internal_id. titulo filtra por parte del nombre
    (por ejemplo, "Actividad 5"). Vacío devuelve todas las actividades.
    No consulta preguntas internas ni envía respuestas.
    """
    client = get_client()
    course_id = internal_id.strip()
    course = await client._course(course_id, strict=True)
    tree = await client.get_course_content_tree(course_id)
    needle = titulo.strip().casefold()
    tasks = [item for item in tree if "enunciado" in item and needle in item["title"].casefold()]
    if not tasks:
        return "_No hay actividades visibles que coincidan con el filtro._"
    return _fmt_content(course["asignatura"], tasks)


@mcp.tool()
@_safe
async def leer_archivo(url: str, pagina_inicio: int = 1, max_paginas: int = 40) -> str:
    """Lee un archivo del curso (PDF, PowerPoint .pptx, Word .docx o texto) y devuelve su texto
    por páginas o diapositivas, incluidas las notas del orador. Úsalo para leer apuntes y slides.
    - url: la URL del archivo (📎 en ver_contenido_curso o ver_anuncios). Solo archivos de tu Blackboard:
      los enlaces a otras webs no se leen (ábrelos en el navegador).
    Lee PDF, .pptx, .docx y texto; los .ppt y .doc antiguos no.
    - pagina_inicio / max_paginas: para documentos largos, pide el resto en tandas.
    El archivo queda guardado en disco; la ruta va en la respuesta por si hace falta verlo entero
    (imágenes, fórmulas).
    """
    if pagina_inicio < 1 or max_paginas < 1:
        raise ValueError("Indica pagina_inicio y max_paginas a partir de 1.")
    path, data = await get_client().read_file(url, pagina_inicio, max_paginas)
    head = [f"# {path.name}", f"Guardado en: `{path}`"]
    if data is None:
        return "\n".join(head + ["", f"No sé sacar el texto de archivos {path.suffix or 'sin extensión'}; ábrelo desde la ruta."])
    pages = data["paginas"]
    if pages and data["total"] > 1:
        last = pages[-1][0]
        head.append(f"{data['unidad']}s {pages[0][0]}–{last} de {data['total']}"
                    + (f" (para seguir: pagina_inicio={last + 1})" if last < data["total"] else ""))
    elif not pages and data["unidad"] in ("Archivo", "Documento"):
        head.append(f"No hay {data['unidad'].lower()}s adicionales. La página {pagina_inicio} queda fuera de rango. "
                    "Este formato se lee completo en una sola página.")
    elif not pages:
        head.append(f"No hay {data['unidad'].lower()}s desde la {pagina_inicio}; el archivo tiene {data['total']}.")
    if pages and not any(text for _, text in pages):
        head.append("⚠️ No tiene texto seleccionable (probablemente escaneado o solo imágenes); ábrelo desde la ruta.")
    body = "\n\n".join(f"## {data['unidad']} {n}\n{text}" if data["total"] > 1 else text for n, text in pages)
    out = "\n".join(head) + "\n\n" + body
    if len(out) > MAX_CHARS:
        out = out[:MAX_CHARS] + "\n\n[… recortado: pide menos páginas con max_paginas]"
    return out


@mcp.tool()
@_safe
async def resumen() -> str:
    """Resumen de cómo vas: tareas pendientes y próximas, y los últimos anuncios.
    Úsalo para '¿cómo voy en la uni?', 'dame un resumen', '¿qué tengo esta semana?'.
    """
    client = get_client()
    perfil = await client.get_user_info()
    tasks = await client.get_tasks(dias_atras=14, dias_adelante=30)
    anuncios = await client.get_announcements(limit=5)
    return "\n\n".join([f"# Resumen de {perfil.get('nombre') or 'Estudiante'}", _fmt_tasks(tasks), _fmt_announcements(anuncios)])


# ------------------------------------------------------------------
# Profesores
# ------------------------------------------------------------------

@mcp.tool()
@_safe
async def profesor_pendientes_de_corregir(internal_id: str = "") -> str:
    """Solo para profesores: cuenta los intentos pendientes de corregir por actividad y en total.
    Usa el internal_id de listar_cursos o déjalo vacío para ver todos los cursos donde eres profesor.
    """
    return await profesor.pendientes_de_corregir(get_client(), internal_id.strip())


@mcp.tool()
@_safe
async def profesor_revisar_curso(internal_id: str) -> str:
    """Solo para profesores: revisa fechas, puntos, contenido oculto y rúbricas antes de abrir el curso.
    Usa el internal_id de listar_cursos.
    """
    return await profesor.revisar_curso(get_client(), internal_id.strip())


@mcp.tool()
@_safe
async def profesor_resumen_notas(internal_id: str) -> str:
    """Solo para profesores: estadísticas por columna a partir de 5 notas, sin datos individuales.
    Usa el internal_id de listar_cursos.
    """
    return await profesor.resumen_notas(get_client(), internal_id.strip())


@mcp.tool()
@_safe
async def profesor_rubricas(internal_id: str, rubrica: str = "") -> str:
    """Solo para profesores: lista las rúbricas del curso o muestra sus criterios, niveles y puntos.
    Usa el internal_id de listar_cursos. En rubrica puedes indicar el título o el ID de una rúbrica.
    """
    return await profesor.rubricas(get_client(), internal_id.strip(), rubrica.strip())


@mcp.tool()
@_safe
async def profesor_crear_anuncio(internal_id: str, titulo: str, texto: str,
                                 publicar_el: str = "", hasta: str = "") -> str:
    """Solo para profesores: publica un anuncio en el curso indicado por el internal_id de listar_cursos.
    Úsalo solo cuando el usuario lo pida expresamente. El texto admite saltos de línea.
    Sin publicar_el se publica ya. Para programarlo, indica fecha y hora locales (2026-12-20 09:00,
    20/12/2026 9:00 o ISO). Usa hasta para limitar su visibilidad a una fecha y hora posteriores.
    """
    return await profesor.crear_anuncio(get_client(), internal_id.strip(), titulo, texto, publicar_el, hasta)


@mcp.tool()
@_safe
async def profesor_subir_archivo(internal_id: str, ruta_archivo: str, titulo: str = "",
                                 carpeta: str = "", visible_desde: str = "") -> str:
    """Solo para profesores: sube un archivo al curso. Úsalo solo cuando el usuario lo pida expresamente.
    Usa el internal_id de listar_cursos y una ruta dentro de la carpeta de usuario (máximo 100 MB).
    Por defecto usa el nombre del archivo como título y la raíz del curso. Para elegir una carpeta,
    indica su título exacto o ID. Se publica ya salvo que indiques una fecha y hora futuras en
    visible_desde (hora local o ISO).
    """
    return await profesor.subir_archivo(get_client(), internal_id.strip(), ruta_archivo, titulo, carpeta, visible_desde)


@mcp.tool()
@_safe
async def profesor_crear_tarea(internal_id: str, titulo: str, instrucciones: str = "", fecha_entrega: str = "",
                               puntos: float = 10, intentos: int = 1, carpeta: str = "",
                               visible_desde: str = "", archivo: str = "") -> str:
    """Solo para profesores: crea una tarea. Úsalo solo cuando el usuario lo pida expresamente.
    Usa el internal_id de listar_cursos. Se publica ya salvo que indiques visible_desde.
    Las dos fechas admiten fecha y hora locales o ISO y deben ser futuras. En Ultra hay un máximo
    de 10 intentos. Puedes indicar una carpeta por título exacto o ID y adjuntar un archivo local
    de tu carpeta de usuario (máximo 100 MB).
    """
    return await profesor.crear_tarea(get_client(), internal_id.strip(), titulo, instrucciones, fecha_entrega,
                                      puntos, intentos, carpeta, visible_desde, archivo)


@mcp.tool()
@_safe
async def profesor_editar(internal_id: str, tipo: str, id: str, titulo: str = "", texto: str = "",
                          visible_desde: str = "", fecha_entrega: str = "") -> str:
    """Solo para profesores: cambia los campos indicados. Úsalo solo cuando el usuario lo pida expresamente.
    tipo es «anuncio» (ID de ver_anuncios) o «contenido» (archivo, carpeta o tarea de ver_contenido_curso).
    visible_desde admite fecha y hora futuras, locales o ISO. La API de contenidos no permite
    cambiar fecha_entrega.
    """
    return await profesor.editar(get_client(), internal_id.strip(), tipo.strip(), id.strip(), titulo, texto,
                                 visible_desde, fecha_entrega)


@mcp.tool()
@_safe
async def profesor_borrar(internal_id: str, tipo: str, id: str) -> str:
    """Solo para profesores: borra un elemento del curso. No se puede deshacer.
    Úsalo solo cuando el usuario lo pida expresamente. tipo es «anuncio» (ID de ver_anuncios)
    o «contenido» (archivo, carpeta o tarea con el ID de ver_contenido_curso).
    """
    return await profesor.borrar(get_client(), internal_id.strip(), tipo.strip(), id.strip())


# ------------------------------------------------------------------
# Cursos, perfil y descargas
# ------------------------------------------------------------------

@mcp.tool()
@_safe
async def listar_cursos(todos: bool = False) -> str:
    """Tus cursos con tu rol (alumno o profesor) y su internal_id (el que piden las demás herramientas).
    - todos: False = solo los del año académico actual; True = también los de años anteriores.
    """
    return _json(await get_client().get_courses(todos=todos))


@mcp.tool()
@_safe
async def ver_profesores(internal_id: str) -> str:
    """Profesores de un curso con su email. Usa listar_cursos para el internal_id (p. ej. _58996_1)."""
    return _json(await get_client().get_course_instructors(internal_id.strip()))


@mcp.tool()
@_safe
async def mi_perfil() -> str:
    """Muestra tu información de usuario (nombre, email, usuario)."""
    return _json(await get_client().get_user_info())


@mcp.tool()
@_safe
async def descargar_archivo(url: str, carpeta_destino: str = "") -> str:
    """Descarga un archivo de tu Blackboard (apuntes, diapositivas...) a tu carpeta de Descargas.
    - url: la del archivo (📎 en ver_contenido_curso o ver_anuncios). Solo de tu Blackboard.
    - carpeta_destino: opcional. Vacía = Descargas. Una ruta relativa se guarda dentro de Descargas.
      Solo se permiten carpetas dentro de la carpeta del usuario.
    No descarga vídeos ni grabaciones de clase.
    """
    destino = config.carpeta_destino(carpeta_destino)
    ruta = await get_client().download_file(url, str(destino))
    return f"Archivo guardado en: {ruta}{_AVISO_DESCARGAS}"


@mcp.tool()
@_safe
async def listar_descargables_curso(internal_id: str) -> str:
    """Lista los archivos descargables de un curso (apuntes, diapositivas, datos, código, ZIP),
    con la carpeta donde están. No incluye vídeos ni grabaciones de clase.
    - internal_id: el de listar_cursos, por ejemplo _123156_1.
    """
    await get_client()._course(internal_id.strip(), strict=True)
    return _json(await get_client().get_course_downloadables(internal_id.strip()))


@mcp.tool()
@_safe
async def descargar_materiales_curso(internal_id: str, carpeta_destino: str = "") -> str:
    """Descarga los apuntes, diapositivas, datos, código y ZIP de un curso, con sus carpetas.
    No descarga vídeos ni grabaciones de clase. Usa listar_cursos para obtener internal_id.
    - carpeta_destino: opcional. Vacía = Descargas/<nombre de la asignatura>. Una ruta relativa se
      guarda dentro de Descargas. Solo se permiten carpetas dentro de la carpeta del usuario.
    """
    client = get_client()
    course = await client._course(internal_id.strip(), strict=True)
    destino = config.carpeta_destino(carpeta_destino, _nombre_carpeta(course["asignatura"]))
    result = await client.download_course_materials(internal_id.strip(), str(destino))
    resumen = (f"Descargados {len(result['downloaded'])} archivos en {destino} "
               f"({sum(1 for f in result['downloaded'] if f['ya_estaba'])} ya estaban). "
               f"Enlaces a otras webs sin descargar: {len(result['skipped_links'])}. "
               f"Errores: {len(result['errors'])}. Índice: {result['index']}")
    return resumen + "\n\n" + _json(result) + _AVISO_DESCARGAS


def _nombre_carpeta(asignatura: str) -> str:
    import re
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", asignatura).strip(" .")[:60] or "Blackboard"


@mcp.tool()
async def configurar_blackboard(direccion: str) -> str:
    """Guarda la dirección del Blackboard del usuario (su campus virtual, p. ej. ev.us.es).
    Úsala solo cuando el usuario te diga su dirección o te pida cambiar de universidad.
    - direccion: la que el usuario ve en el navegador al entrar en su campus virtual.
    """
    global _client
    try:
        url = config.normalize_url(direccion)
    except config.ConfigError as e:
        return f"**No se ha guardado.** {e}"
    problema = await _comprobar_direccion(url)
    if problema:
        return f"**No se ha guardado.** {problema}"
    app = config.direccion_de_la_app()
    if app:
        try:
            actual = config.normalize_url(app)
        except config.ConfigError:
            actual = app
        if actual != url:
            return (f"**No se ha cambiado.** En esta app la dirección está fijada en la configuración del conector "
                    f"({actual}). Cámbiala ahí; en Claude Desktop: {_DONDE_CONFIGURAR}.")
    config.guardar_direccion(url)
    if _client is not None:
        await _client.close()
        _client = None
    return (f"Listo: tu Blackboard es {url}. Ya puedes preguntar por tus tareas, anuncios o notas; "
            "la primera vez se abrirá una ventana para iniciar sesión.")


@mcp.tool()
@_safe
async def iniciar_sesion(cambiar_cuenta: bool = False) -> str:
    """Abre una ventana del navegador para iniciar sesión en Blackboard. Normalmente no hace falta:
    las demás herramientas la abren solas cuando la sesión ha caducado.
    - cambiar_cuenta: True para entrar con otra cuenta (olvida la sesión anterior del navegador).
    """
    mensaje, lista = await abrir_login(cambiar_cuenta=cambiar_cuenta)
    return "Sesión iniciada: ya puedes consultar Blackboard." if lista else mensaje


@mcp.tool()
async def cerrar_sesion() -> str:
    """Cierra la sesión de Blackboard en este ordenador: borra la sesión guardada, el navegador
    que la recuerda y la copia de los archivos leídos. La próxima consulta pedirá entrar de nuevo.
    """
    global _client, _login, _login_ok
    if _login is not None and _login.poll() is None:
        _login.kill()
    _login, _login_ok = None, 0.0
    if _client is not None:
        await _client.close()
        _client = None
    borrado = []
    session = config.session_file()
    if session.exists():
        session.unlink()
        borrado.append("la sesión")
    for nombre, carpeta in (("el navegador que la recordaba", config.browser_profile_dir()),
                            ("la copia de los archivos leídos", config.cache_dir())):
        if carpeta.exists():
            shutil.rmtree(carpeta, ignore_errors=True)
            borrado.append(nombre)
    return ("Sesión cerrada. He borrado " + ", ".join(borrado) + "." if borrado
            else "No había ninguna sesión guardada en este ordenador.")


def main():
    mcp.run()


if __name__ == "__main__":
    main()
