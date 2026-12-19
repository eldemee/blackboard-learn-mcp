"""Consultas de solo lectura para profesores. Los datos de alumnos se agregan en memoria."""

import asyncio
import math
from collections import defaultdict
from datetime import datetime, timezone
from statistics import mean, median

from .blackboard_client import BlackboardClient, BlackboardUnavailable, _strip_html, fmt_date, parse_date

V1 = "/learn/api/public/v1/courses"
V2 = "/learn/api/public/v2/courses"
PRIVACIDAD = "menos de 5 notas: no se muestra para proteger la privacidad"
SIN_ACCESO = "no se pudo consultar. Comprueba tus permisos en el curso."


async def _curso(client: BlackboardClient, internal_id):
    curso = await client._course(internal_id, strict=True)
    if curso.get("rol") != "profesor":
        raise PermissionError("En este curso eres alumno. Usa listar_cursos para ver dónde eres profesor.")
    return curso


async def _columnas(client, curso):
    return await client._results(
        f"{V2}/{curso['internal_id']}/gradebook/columns?fields=id,name,displayName,grading,score&limit=100",
        strict=True,
    )


def _nombre(col):
    return col.get("name") or col.get("displayName") or "Sin título"


def _es_entrega(col):
    return (col.get("grading") or {}).get("type") == "Attempts"


async def _pendientes(client, curso, col):
    # La respuesta completa incluiría el texto de las entregas. Solo pedimos el estado.
    try:
        intentos = await client._results(
            f"{V2}/{curso['internal_id']}/gradebook/columns/{col['id']}/attempts"
            "?attemptStatuses=NeedsGrading&fields=status&limit=100", strict=True,
        )
    except BlackboardUnavailable:
        return None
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
        except BlackboardUnavailable:
            return [(None, curso["asignatura"], "Libro de calificaciones", None)]
        cantidades = await asyncio.gather(*(_pendientes(client, curso, col) for col in columnas))
        return [(col["grading"].get("due"), curso["asignatura"], _nombre(col), n)
                for col, n in zip(columnas, cantidades)]

    grupos = await asyncio.gather(*(por_curso(c) for c in cursos))
    filas = [fila for grupo in grupos for fila in grupo]
    filas.sort(key=lambda f: fecha.timestamp() if (fecha := parse_date(f[0])) else math.inf)
    lineas = ["## Intentos pendientes de corregir", ""]
    for fecha, curso, titulo, cantidad in filas:
        if cantidad is None:
            lineas.append(f"- **{curso}** · {titulo}: {SIN_ACCESO}")
        else:
            lineas.append(f"- {fmt_date(fecha) or 'Sin fecha límite'} · **{curso}** · {titulo}: {cantidad}")
    cantidades = [n for _, _, _, n in filas if n is not None]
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
                "?fields=displayGrade,score,status,exempt,corrupt&limit=100", strict=True,
            )
        except BlackboardUnavailable:
            return inicio + SIN_ACCESO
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
        client._results(f"{base}/contents?recursive=true&fields=title,availability&limit=100", strict=True),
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
                f"{base}/gradebook/columns/{col['id']}/rubrics/associations?fields=id&limit=100", strict=True,
            )
            return bool(asociaciones)
        except BlackboardUnavailable:
            return None  # Sin permiso o API antigua no equivale a «sin rúbrica».

    estado = await asyncio.gather(*(tiene_rubrica(col) for col in entregas))
    sin_rubrica = [_nombre(col) for col, tiene in zip(entregas, estado) if tiene is False]
    sin_comprobar = [_nombre(col) for col, tiene in zip(entregas, estado) if tiene is None]
    lineas = [f"## Revisión de {curso['asignatura']}"]
    for titulo, problemas in (
        ("Sin fecha límite", sin_fecha), ("Sin puntos", sin_puntos), ("Fechas límite ya pasadas", pasadas),
        ("Contenido oculto a los alumnos", ocultos), ("Varias entregas el mismo día", coincidencias),
        ("Entregas sin rúbrica asociada", sin_rubrica),
        ("No se pudo comprobar la rúbrica. Revisa tus permisos", sin_comprobar),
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
    lista = await client._results(f"{base}?fields=id,title&limit=100", strict=True)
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
    detalle = await client._get_json(f"{base}/{elegidas[0]['id']}?expand=rows,columns,cells")
    if not detalle:
        raise BlackboardUnavailable("No se pudo leer la rúbrica. Comprueba tus permisos en el curso.")
    return _texto_rubrica(detalle)
