"""Operaciones de curso compartidas por alumnos y profesores."""

import html
import mimetypes
import re
import stat
from pathlib import Path

from .blackboard_client import EXECUTABLE_EXTENSIONS

V1 = "/learn/api/public/v1/courses"
V2 = "/learn/api/public/v2/courses"


def validar_id(valor):
    if not isinstance(valor, str) or not re.fullmatch(r"[\w-]+", valor):
        raise ValueError("Indica un ID válido de Blackboard.")
    return valor


async def sesion_curso(client, internal_id):
    """Comprobar el curso sin caché y vincular las escrituras a esa misma sesión."""
    validar_id(internal_id)
    client._ensure_session()
    sesion = client.cookies
    curso = await client._course(internal_id, strict=True, refresh=True)
    return sesion, curso


def texto_html(texto):
    cuerpo = re.sub(r"\r\n?|\n", "<br>", html.escape(texto))
    return f"<p>{cuerpo}</p>"


def buscar_elemento(elementos, valor, tipo, *, campos=("title",), distinguir_mayusculas=False):
    """Prioriza el ID exacto y no elige entre títulos repetidos."""
    def coincide(nombre):
        return nombre == valor or (nombre and not distinguir_mayusculas and nombre.casefold() == valor.casefold())

    coincidencias = []
    for item in elementos:
        if not item.get("id"):
            continue
        if item["id"] == valor:
            return item
        if any(coincide(item.get(campo)) for campo in campos):
            coincidencias.append(item)
    if not valor or not coincidencias:
        raise ValueError(f"No encuentro {tipo} en el curso. Indica su título exacto o su ID.")
    if len(coincidencias) > 1:
        raise ValueError("Hay varias coincidencias con ese título. Indica el ID: "
                         + ", ".join(item["id"] for item in coincidencias))
    return coincidencias[0]


def _archivo_local(ruta_archivo):
    ruta = Path(ruta_archivo).expanduser()
    if ruta.drive.startswith("\\\\"):
        raise ValueError("Elige un archivo local de tu carpeta de usuario.")
    ruta = ruta.resolve()
    try:
        relativa = ruta.relative_to(Path.home().resolve())
    except ValueError:
        raise ValueError("Solo subo archivos dentro de tu carpeta de usuario.") from None
    if any(p.startswith(".") or p.lower() in ("appdata", "library") for p in relativa.parts):
        raise ValueError("No subo archivos ocultos ni de carpetas ocultas, AppData o Library.")
    scripts = (".py", ".pyw", ".bash", ".zsh", ".fish", ".pl", ".rb", ".php", ".mjs", ".cjs")
    if ":" in ruta.name or ruta.suffix.lower() in EXECUTABLE_EXTENSIONS + scripts:
        raise ValueError("No subo ejecutables ni scripts.")
    try:
        info = ruta.stat()
    except OSError:
        raise ValueError("El archivo no existe o no se puede leer.") from None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Elige un archivo normal.")
    if info.st_size > 100 * 1024 * 1024:
        raise ValueError("El archivo supera el límite de 100 MB.")
    return ruta


async def subir_temporal(client, sesion, ruta_archivo):
    ruta = _archivo_local(ruta_archivo)
    mime = mimetypes.guess_type(ruta.name)[0] or "application/octet-stream"
    with ruta.open("rb") as archivo:
        if archivo.read(4).startswith((b"#!", b"MZ", b"\x7fELF")):
            raise ValueError("No subo ejecutables ni scripts.")
        archivo.seek(0)
        subida = await client._write("POST", "/learn/api/public/v1/uploads", session=sesion,
                                     files={"file": (ruta.name, archivo, mime)})
    return subida["id"], ruta.name, mime


async def _columnas(client, curso):
    return await client._results(
        f"{V2}/{curso['internal_id']}/gradebook/columns?fields=id,name,displayName,grading,score&limit=100",
        "las columnas del libro de calificaciones", strict=True,
    )


def _nombre(col):
    return col.get("name") or col.get("displayName") or "Sin título"


def _es_entrega(col):
    return (col.get("grading") or {}).get("type") == "Attempts"
