"""Consultas y publicaciones para profesores. Los datos de alumnos se agregan en memoria."""

import asyncio
import math
import re
from collections import defaultdict
from datetime import datetime, timezone
from statistics import mean, median

from .blackboard_client import (
    BlackboardClient, BlackboardNotFound, BlackboardUnavailable, _strip_html, fmt_date, parse_date,
)
from .curso import (
    V1, V2, _columnas, _es_entrega, _nombre, buscar_elemento, sesion_curso, subir_temporal, texto_html, validar_id,
)

PRIVACIDAD = "menos de 5 notas: no se muestra para proteger la privacidad"


def _exigir_profesor(curso):
    if curso.get("rol") != "profesor":
        raise PermissionError("En este curso eres alumno. Usa listar_cursos para ver dónde eres profesor.")


async def _curso(client: BlackboardClient, internal_id):
    curso = await client._course(internal_id, strict=True)
    _exigir_profesor(curso)
    return curso


async def _sesion_profesor(client, internal_id):
    sesion, curso = await sesion_curso(client, internal_id)
    _exigir_profesor(curso)
    return sesion, curso


def _fecha_futura(valor, campo):
    if not valor:
        return None
    valor = valor.strip()
    try:
        if "/" in valor:
            fecha = datetime.strptime(valor, "%d/%m/%Y %H:%M")
        else:
            if not re.search(r"[Tt ]\d{2}:\d{2}", valor):
                raise ValueError
            fecha = datetime.fromisoformat(valor.replace("Z", "+00:00"))
        # Sin zona explícita, astimezone aplica la hora local de la fecha elegida.
        utc = fecha.astimezone(timezone.utc)
        if fecha.tzinfo is None and utc.astimezone().replace(tzinfo=None) != fecha:
            raise ValueError  # Hora inexistente durante el cambio de horario.
    except (ValueError, OverflowError, OSError):
        raise ValueError(f"Indica una fecha y hora válidas en {campo}, por ejemplo 20/12/2026 9:00 o ISO.") from None
    if utc <= datetime.now(timezone.utc):
        raise ValueError(f"La fecha y hora de {campo} deben ser futuras.")
    return utc.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _publicacion(client, internal_id, tipo, titulo, creado, inicio, fin=None):
    sufijo = "a" if tipo == "Tarea" else "o"
    estado = f"programad{sufijo} para el {fmt_date(inicio)}" if inicio else f"ya publicad{sufijo} y visible"
    if fin:
        estado += f" hasta el {fmt_date(fin)}"
    enlace = f"{client.base_url}/ultra/courses/{internal_id}/outline"
    return f"{tipo} «{titulo}» cread{sufijo} (ID {creado}), {estado}.\n{enlace}"


def _disponibilidad_anuncio(inicio, fin=None):
    duracion = {"type": "Restricted" if inicio or fin else "Permanent"}
    if inicio:
        duracion["start"] = inicio
    if fin:
        duracion["end"] = fin
    return {"duration": duracion}


def _disponibilidad_contenido(inicio):
    disponibilidad = {"available": "Yes"}
    if inicio:
        disponibilidad["adaptiveRelease"] = {"start": inicio}
    return disponibilidad


async def crear_anuncio(client: BlackboardClient, internal_id, titulo, texto, publicar_el="", hasta=""):
    sesion, _ = await _sesion_profesor(client, internal_id)
    if not titulo.strip() or not texto.strip():
        raise ValueError("Indica el título y el texto del anuncio.")
    inicio = _fecha_futura(publicar_el, "publicar_el")
    fin = _fecha_futura(hasta, "hasta")
    if inicio and fin and fin <= inicio:
        raise ValueError("La fecha de hasta debe ser posterior a publicar_el.")
    datos = {"title": titulo.strip(), "body": texto_html(texto), "draft": False,
             "availability": _disponibilidad_anuncio(inicio, fin)}
    creado = await client._write("POST", f"{V1}/{internal_id}/announcements", session=sesion, json=datos)
    return _publicacion(client, internal_id, "Anuncio", datos["title"], creado["id"], inicio, fin)


async def _destino(client, internal_id, carpeta):
    base = f"{V1}/{internal_id}/contents"
    if not carpeta:
        return None
    elementos = await client._results(
        f"{base}?recursive=true&fields=id,title,contentHandler&limit=100", "las carpetas del curso", strict=True,
    )
    carpetas = []
    for item in elementos:
        handler = item.get("contentHandler")
        if isinstance(handler, dict):
            handler = handler.get("id")
        if handler == "resource/x-bb-folder":
            carpetas.append(item)
    elegida = buscar_elemento(carpetas, carpeta, "esa carpeta", distinguir_mayusculas=True)
    return validar_id(elegida["id"])


async def subir_archivo(client: BlackboardClient, internal_id, ruta_archivo, titulo="", carpeta="", visible_desde=""):
    sesion, _ = await _sesion_profesor(client, internal_id)
    inicio = _fecha_futura(visible_desde, "visible_desde")
    padre = await _destino(client, internal_id, carpeta)
    destino = f"{V1}/{internal_id}/contents" + (f"/{padre}/children" if padre else "")
    subida, nombre, mime = await subir_temporal(client, sesion, ruta_archivo)
    fichero = {"uploadId": subida, "fileName": nombre, "mimeType": mime, "duplicateFileHandling": "Rename"}
    datos = {"title": titulo.strip() or nombre, "availability": _disponibilidad_contenido(inicio),
             "contentHandler": {"id": "resource/x-bb-file", "file": fichero}}
    creado = await client._write("POST", destino, session=sesion, json=datos)
    return _publicacion(client, internal_id, "Archivo", datos["title"], creado["id"], inicio)


async def _validar_intentos(client, curso, intentos):
    if type(intentos) is not int or intentos < 1:
        raise ValueError("Indica un número entero de intentos a partir de 1.")
    if intentos <= 10:
        return
    vista = curso.get("_vista")
    if not vista:
        detalle = await client._get_json(f"/learn/api/public/v3/courses/{curso['internal_id']}?fields=ultraStatus",
                                         "la vista del curso")
        vista = detalle.get("ultraStatus")
    if vista in ("Ultra", "UltraPreview"):
        raise ValueError("En Ultra se admiten como máximo 10 intentos por tarea.")
    if vista != "Classic":
        raise ValueError("No se pudo comprobar si el curso permite más de 10 intentos. No se ha creado la tarea.")
    if intentos > 2**31 - 1:  # attemptsAllowed es int32 en createAssignment.
        raise ValueError("El número de intentos supera el máximo de la API de Blackboard (2147483647).")


async def crear_tarea(client, internal_id, titulo, instrucciones="", fecha_entrega="", puntos=10,
                      intentos=1, carpeta="", visible_desde="", archivo=""):
    sesion, curso = await _sesion_profesor(client, internal_id)
    if not titulo.strip():
        raise ValueError("Indica el título de la tarea.")
    if not math.isfinite(puntos) or puntos < 0:
        raise ValueError("Indica un número de puntos mayor o igual que cero.")
    await _validar_intentos(client, curso, intentos)
    inicio = _fecha_futura(visible_desde, "visible_desde")
    entrega = _fecha_futura(fecha_entrega, "fecha_entrega")
    datos = {"title": titulo.strip(), "availability": _disponibilidad_contenido(inicio),
             "grading": {"attemptsAllowed": intentos}, "score": {"possible": puntos}}
    if entrega:
        datos["grading"]["due"] = entrega
    if instrucciones.strip():
        datos["instructions"] = texto_html(instrucciones)
    if padre := await _destino(client, internal_id, carpeta):
        datos["parentId"] = padre
    if archivo:
        subida, _, _ = await subir_temporal(client, sesion, archivo)
        datos["fileUploadIds"] = [subida]
    creado = await client._write("POST", f"{V1}/{internal_id}/contents/createAssignment",
                                 session=sesion, json=datos)
    resultado = _publicacion(client, internal_id, "Tarea", datos["title"], creado["contentId"], inicio)
    return f"{resultado}\nFecha de entrega: {fmt_date(entrega) or 'sin fecha límite'}."


def _ruta_elemento(internal_id, tipo, id):
    coleccion = {"anuncio": "announcements", "contenido": "contents"}.get(tipo)
    if not coleccion:
        raise ValueError("En tipo indica «anuncio» o «contenido» (archivo, carpeta o tarea).")
    return f"{V1}/{internal_id}/{coleccion}/{validar_id(id)}"


async def editar(client, internal_id, tipo, id, titulo="", texto="", visible_desde="", fecha_entrega=""):
    sesion, _ = await _sesion_profesor(client, internal_id)
    ruta = _ruta_elemento(internal_id, tipo, id)
    if fecha_entrega:
        raise ValueError("La API de contenidos no permite cambiar la fecha de entrega. "
                         "Cámbiala en Blackboard. No se ha modificado ningún campo.")
    datos = {}
    if titulo.strip():
        datos["title"] = titulo.strip()
    if texto.strip():
        datos["body"] = texto_html(texto)
    if inicio := _fecha_futura(visible_desde, "visible_desde"):
        datos["availability"] = (_disponibilidad_anuncio(inicio) if tipo == "anuncio"
                                 else {"adaptiveRelease": {"start": inicio}})
    if not datos:
        raise ValueError("Indica qué quieres cambiar: título, texto o visible_desde.")
    await client._write("PATCH", ruta, session=sesion, json=datos)
    return f"{tipo.capitalize()} actualizado (ID {id})."


async def borrar(client, internal_id, tipo, id):
    sesion, _ = await _sesion_profesor(client, internal_id)
    ruta = _ruta_elemento(internal_id, tipo, id)
    try:
        elemento = await client._get_json(ruta, f"el {tipo}")
    except BlackboardNotFound as exc:
        raise ValueError(f"{exc} No se ha borrado nada.") from exc
    if not elemento or not elemento.get("title") or elemento.get("id", id) != id:
        raise BlackboardUnavailable(f"No se pudo identificar el {tipo}. No se ha borrado nada.")
    await client._write("DELETE", ruta, session=sesion)
    return f"{tipo.capitalize()} «{elemento['title']}» borrado (ID {id})."


async def _pendientes(client, curso, col):
    # La respuesta completa incluiría el texto de las entregas. Solo pedimos el estado.
    try:
        intentos = await client._results(
            f"{V2}/{curso['internal_id']}/gradebook/columns/{col['id']}/attempts"
            "?attemptStatuses=NeedsGrading&fields=status&limit=100", "los intentos pendientes", strict=True,
        )
    except (PermissionError, BlackboardUnavailable) as exc:
        return str(exc)
    return sum(i.get("status") == "NeedsGrading" for i in intentos)


async def pendientes_de_corregir(client: BlackboardClient, internal_id=""):
    if internal_id:
        cursos = [await _curso(client, internal_id)]
    else:
        cursos = [c for c in await client.get_courses(todos=True) if c.get("rol") == "profesor"]
        if not cursos:
            return "_No hay cursos donde seas profesor. Comprueba tu rol con listar_cursos._"

    async def por_curso(curso):
        try:
            columnas = [col for col in await _columnas(client, curso) if _es_entrega(col)]
        except (PermissionError, BlackboardUnavailable) as exc:
            return [(None, curso["asignatura"], "Libro de calificaciones", str(exc))]
        cantidades = await asyncio.gather(*(_pendientes(client, curso, col) for col in columnas))
        return [(col["grading"].get("due"), curso["asignatura"], _nombre(col), n)
                for col, n in zip(columnas, cantidades)]

    grupos = await asyncio.gather(*(por_curso(c) for c in cursos))
    filas = [fila for grupo in grupos for fila in grupo]
    filas.sort(key=lambda f: fecha.timestamp() if (fecha := parse_date(f[0])) else math.inf)
    lineas = ["## Intentos pendientes de corregir", ""]
    for fecha, curso, titulo, cantidad in filas:
        if isinstance(cantidad, str):
            lineas.append(f"- **{curso}** · {titulo}: {cantidad}")
        else:
            lineas.append(f"- {fmt_date(fecha) or 'Sin fecha límite'} · **{curso}** · {titulo}: {cantidad}")
    cantidades = [n for _, _, _, n in filas if isinstance(n, int)]
    if len(cantidades) == len(filas):
        lineas.append(f"\n**Total: {sum(cantidades)}**")
    elif cantidades:
        lineas.append(f"\n**Subtotal de las actividades consultadas: {sum(cantidades)}**")
    return "\n".join(lineas)


async def resumen_notas(client: BlackboardClient, internal_id):
    curso = await _curso(client, internal_id)
    columnas = await _columnas(client, curso)

    async def por_columna(col):
        inicio = f"- **{_nombre(col)}**: "
        try:
            registros = await client._results(
                f"{V2}/{internal_id}/gradebook/columns/{col['id']}/users"
                "?fields=displayGrade,score,status,exempt,corrupt&limit=100", "las notas de la actividad", strict=True,
            )
        except (PermissionError, BlackboardUnavailable) as exc:
            return inicio + str(exc)
        notas = []
        pendientes = 0
        for registro in registros:
            if registro.get("exempt") or registro.get("corrupt"):
                continue
            if registro.get("status") == "NeedsGrading":
                pendientes += 1
                continue
            nota = (registro.get("displayGrade") or {}).get("score")
            if nota is None:
                nota = registro.get("score")
            if type(nota) in (float, int) and math.isfinite(nota):
                notas.append(nota)
        if len(notas) < 5:
            return inicio + PRIVACIDAD
        return (f"{inicio}{len(notas)} notas · media {mean(notas):.2f} · mediana {median(notas):.2f} · "
                f"mínima {min(notas):g} · máxima {max(notas):g} · notas marcadas como pendientes: {pendientes}")

    lineas = await asyncio.gather(*(por_columna(col) for col in columnas))
    # GradeV2.status es un indicador antiguo. Para la carga de corrección se usa AttemptV2.status.
    if not lineas:
        return "_No hay columnas en el libro de calificaciones._"
    aviso = ("_El estado de las notas en Blackboard puede ser impreciso. Para contar los intentos "
             "por corregir usa profesor_pendientes_de_corregir._")
    return f"## Notas de {curso['asignatura']}\n\n{aviso}\n\n" + "\n".join(lineas)


async def revisar_curso(client: BlackboardClient, internal_id):
    curso = await _curso(client, internal_id)
    base = f"{V1}/{internal_id}"
    columnas, contenidos = await asyncio.gather(
        _columnas(client, curso),
        client._results(f"{base}/contents?recursive=true&fields=title,availability&limit=100",
                        "el contenido del curso", strict=True),
    )
    ahora = datetime.now(timezone.utc)
    sin_fecha, sin_puntos, pasadas, ocultos = [], [], [], []
    por_dia = defaultdict(list)
    entregas = []
    for col in columnas:
        grading = col.get("grading") or {}
        if grading.get("type") == "Calculated":
            continue
        nombre = _nombre(col)
        if ((col.get("score") or {}).get("possible") or 0) <= 0:
            sin_puntos.append(nombre)
        fecha = parse_date(grading.get("due"))
        if not fecha:
            sin_fecha.append(nombre)
        elif fecha.astimezone() < ahora:
            pasadas.append(f"{nombre} · {fmt_date(grading['due'])}")
        if _es_entrega(col):
            entregas.append(col)
            if fecha:
                por_dia[fecha.astimezone().date()].append(nombre)
    coincidencias = [f"{dia:%d/%m/%Y} · {', '.join(nombres)}"
                     for dia, nombres in sorted(por_dia.items()) if len(nombres) >= 2]

    for item in contenidos:
        disponibilidad = item.get("availability") or {}
        visible = disponibilidad.get("available")
        fechas = disponibilidad.get("adaptiveRelease") or {}
        inicio, fin = parse_date(fechas.get("start")), parse_date(fechas.get("end"))
        titulo = item.get("title") or "Sin título"
        if visible == "PartiallyVisible":
            ocultos.append(f"{titulo} (solo se ve el título)")
        elif visible == "No" or (inicio and inicio.astimezone() > ahora) or (fin and fin.astimezone() <= ahora):
            ocultos.append(titulo)

    async def tiene_rubrica(col):
        try:
            asociaciones = await client._results(
                f"{base}/gradebook/columns/{col['id']}/rubrics/associations?fields=id&limit=100",
                "las rúbricas asociadas", strict=True,
            )
            return bool(asociaciones)
        except (PermissionError, BlackboardUnavailable) as exc:
            client._avisar(str(exc))
            return None  # Sin permiso o API antigua no equivale a «sin rúbrica».

    estado = await asyncio.gather(*(tiene_rubrica(col) for col in entregas))
    sin_rubrica = [_nombre(col) for col, tiene in zip(entregas, estado) if tiene is False]
    sin_comprobar = [_nombre(col) for col, tiene in zip(entregas, estado) if tiene is None]
    lineas = [f"## Revisión de {curso['asignatura']}"]
    for titulo, problemas in (
        ("Sin fecha límite", sin_fecha), ("Sin puntos", sin_puntos), ("Fechas límite ya pasadas", pasadas),
        ("Contenido oculto a los alumnos", ocultos), ("Varias entregas el mismo día", coincidencias),
        ("Entregas sin rúbrica asociada", sin_rubrica),
        ("No se pudo comprobar la rúbrica", sin_comprobar),
    ):
        if problemas:
            lineas.append(f"\n### {titulo}")
            lineas.extend(f"- {problema}" for problema in problemas)
    if len(lineas) == 1:
        lineas.append("\n_No se han detectado problemas._")
    return "\n".join(lineas)


def _puntos(celda):
    if celda.get("points"):
        return f"{celda['points']['value']:g} puntos"
    if rango := celda.get("pointsRange"):
        return f"{rango['start']:g}–{rango['end']:g} puntos"
    if celda.get("percentage"):
        return f"{celda['percentage']['value']:g} %"
    if rango := celda.get("percentageRange"):
        return f"{rango['min']:g}–{rango['max']:g} %"
    return ""


def _texto_rubrica(detalle):
    filas = sorted(detalle.get("rows") or [], key=lambda f: f.get("position", 0))
    niveles = sorted(detalle.get("columns") or [], key=lambda n: n.get("position", 0))
    celdas = detalle.get("cells") or []
    por_id = {(c["rowId"], c["columnId"]): c for c in celdas if "rowId" in c and "columnId" in c}
    por_posicion = {(c["rowPosition"], c["columnPosition"]): c for c in celdas
                    if "rowPosition" in c and "columnPosition" in c}
    lineas = [f"## {detalle['title']}"]
    if detalle.get("description"):
        lineas.append(_strip_html(detalle["description"]))
    if not filas or not niveles:
        lineas.append("_Blackboard no ha devuelto los criterios o los niveles de esta rúbrica._")
    for fila in filas:
        titulo = _strip_html(fila.get("header")) or "Criterio sin título"
        if fila.get("rowPoints") is not None:
            titulo += f" · {fila['rowPoints']:g} puntos"
        if fila.get("percentage") is not None:
            titulo += f" · {fila['percentage']:g} %"
        lineas.append(f"\n### {titulo}")
        for nivel in niveles:
            celda = por_id.get((fila.get("id"), nivel.get("id"))) or por_posicion.get(
                (fila.get("position"), nivel.get("position")), {})
            nombre = _strip_html(nivel.get("header")) or "Nivel sin título"
            partes = [nombre, _puntos(celda), _strip_html(celda.get("description"))]
            lineas.append("- " + " · ".join(p for p in partes if p))
    return "\n".join(lineas)


async def rubricas(client: BlackboardClient, internal_id, rubrica=""):
    curso = await _curso(client, internal_id)
    base = f"{V1}/{internal_id}/rubrics"
    lista = await client._results(f"{base}?fields=id,title&limit=100", "las rúbricas del curso", strict=True)
    if not lista:
        return "_No hay rúbricas en este curso._"
    if not rubrica:
        return "\n".join([f"## Rúbricas de {curso['asignatura']}", ""] +
                         [f"- {r['title']} ({r['id']})" for r in lista])
    elegidas = [r for r in lista if r["id"] == rubrica]
    if not elegidas:
        elegidas = [r for r in lista if r["title"].casefold() == rubrica.casefold()]
    if len(elegidas) != 1:
        raise ValueError("No encuentro una única rúbrica. Usa profesor_rubricas sin filtro y elige su ID.")
    detalle = await client._get_json(f"{base}/{elegidas[0]['id']}?expand=rows,columns,cells", "la rúbrica")
    if not detalle:
        raise BlackboardUnavailable("No se pudo leer la rúbrica. Comprueba tus permisos en el curso.")
    return _texto_rubrica(detalle)
