"""Entregas del alumno y debates del curso."""

from datetime import datetime, timezone

from .blackboard_client import _strip_html, fmt_date, parse_date
from .curso import (
    V1, V2, _columnas, _es_entrega, _nombre, buscar_elemento, sesion_curso, subir_temporal, texto_html, validar_id,
)


async def entregar_tarea(client, internal_id, tarea, ruta_archivo="", texto="", comentario=""):
    sesion, curso = await sesion_curso(client, internal_id)
    if curso.get("rol") == "profesor":
        raise PermissionError("En este curso eres profesor. Solo puedes entregar tareas como alumno.")
    if not ruta_archivo.strip() and not texto.strip():
        raise ValueError("Indica un archivo o un texto para entregar la tarea.")
    columnas = await _columnas(client, curso)
    columna = buscar_elemento((c for c in columnas if _es_entrega(c)), tarea, "esa tarea",
                              campos=("name", "displayName"))
    ruta = f"{V2}/{internal_id}/gradebook/columns/{validar_id(columna['id'])}/attempts"
    # Una subida temporal fallida no debe dejar un intento abierto.
    adjunto = None
    if ruta_archivo.strip():
        subida, nombre, _ = await subir_temporal(client, sesion, ruta_archivo)
        adjunto = {"name": nombre, "uploadId": subida}
    datos = {"status": "InProgress" if adjunto else "NeedsGrading"}
    if texto.strip():
        datos["studentSubmission"] = texto
    if comentario.strip():
        datos["studentComments"] = comentario
    intento = await client._write("POST", ruta, session=sesion, json=datos)
    identificador = intento["id"]
    try:
        validar_id(identificador)
        if adjunto:
            if intento.get("status", "InProgress") != "InProgress":
                raise ValueError("El intento no está abierto. No se pudo adjuntar el archivo.")
            archivos = f"{V1}/{internal_id}/gradebook/attempts/{identificador}/files"
            await client._write("POST", archivos, session=sesion, json=adjunto)
            intento = await client._write("PATCH", f"{ruta}/{identificador}", session=sesion,
                                          json={"status": "NeedsGrading"})
        if intento.get("status") != "NeedsGrading" or intento["id"] != identificador:
            raise ValueError("Blackboard no confirmó el estado de entrega (NeedsGrading).")
    except Exception as exc:
        # Incluso si caduca la sesión, impedir que @_safe repita el POST del intento.
        aviso = " La API de adjuntos solo está documentada para Blackboard Original." if adjunto else ""
        raise ValueError(f"No se pudo confirmar la entrega de «{_nombre(columna)}». "
                         f"El intento {identificador} puede haber quedado como borrador en Blackboard. "
                         f"Revísalo antes de repetir la entrega. {exc}{aviso}") from exc
    fecha = (intento.get("attemptReceipt") or {}).get("submissionDate") or intento.get("attemptDate")
    hora = fmt_date(fecha) or fmt_date(datetime.now(timezone.utc).isoformat())
    return (f"Tarea «{_nombre(columna)}» entregada el {hora} (hora local). "
            f"Archivo: {adjunto['name'] if adjunto else 'sin archivo'}. ID del intento: {identificador}.\n"
            "Una entrega no se puede retirar.")


async def _foros(client, internal_id):
    try:
        return await client._results(f"{V1}/{internal_id}/discussions?limit=100", "los foros del curso", strict=True)
    except PermissionError as exc:
        raise PermissionError(f"{exc} La API de foros requiere un curso Ultra.") from exc


async def ver_foros(client, internal_id):
    await client._course(internal_id, strict=True)
    foros = await _foros(client, internal_id)
    if not foros:
        return "_No hay foros de debate visibles en este curso._"
    lineas = ["## Foros de debate", ""]
    for foro in foros:
        descripcion = _strip_html((foro.get("topic") or {}).get("body"))
        if len(descripcion) > 250:
            descripcion = descripcion[:249] + "…"
        lineas.append(f"- **{foro['title']}** (ID {foro['id']})" + (f" · {descripcion}" if descripcion else ""))
    return "\n".join(lineas)


async def _debate(client, internal_id, foro):
    foros = await _foros(client, internal_id)
    elegido = buscar_elemento(foros, foro, "ese foro")
    ruta = f"{V1}/{internal_id}/discussions/{validar_id(elegido['id'])}/messages"
    return elegido, ruta


def _fecha_mensaje(mensaje):
    return mensaje.get("postDate") or mensaje.get("createdDate")


async def leer_foro(client, internal_id, foro):
    await client._course(internal_id, strict=True)
    elegido, ruta = await _debate(client, internal_id, foro)
    # /messages incluye el parentId de las respuestas. Pedimos uno más para detectar el recorte.
    mensajes = await client._results(f"{ruta}?status=Published&sort=createdDate(desc)&limit=100",
                                     "los mensajes del foro", strict=True, max_results=101)
    mensajes.sort(key=lambda m: fecha.timestamp() if (fecha := parse_date(_fecha_mensaje(m))) else 0)
    lineas = [f"## {elegido['title']}"]
    if not mensajes:
        lineas.append("_No hay mensajes publicados._")
    if len(mensajes) > 100:
        lineas.append("_Hay más mensajes. Solo se muestran los 100 más recientes, incluidas las respuestas._")
    tema = (elegido.get("topic") or {}).get("id")
    for mensaje in mensajes[-100:]:
        autor = " ".join(filter(None, (mensaje.get("givenName"), mensaje.get("familyName"))))
        datos = [f"ID {mensaje['id']}", autor or mensaje.get("userId"), fmt_date(_fecha_mensaje(mensaje))]
        padre = mensaje.get("parentId")
        if padre and padre != tema:
            datos.append(f"respuesta a {padre}")
        lineas.append(" · ".join(filter(None, datos)) + "\n" + _strip_html(mensaje.get("body")))
    return "\n\n".join(lineas)


async def responder_foro(client, internal_id, foro, texto, responder_a=""):
    if not texto.strip():
        raise ValueError("Indica el texto del mensaje.")
    sesion, _ = await sesion_curso(client, internal_id)
    elegido, ruta = await _debate(client, internal_id, foro)
    if responder_a:
        ruta += f"/{validar_id(responder_a)}/replies"
    mensaje = await client._write("POST", ruta, session=sesion,
                                  json={"body": texto_html(texto), "status": "Published"})
    if mensaje.get("status", "Published") != "Published":
        raise ValueError(f"Blackboard no confirmó la publicación del mensaje {mensaje['id']}. Revisa el foro.")
    return f"Mensaje publicado en «{elegido['title']}» (ID {mensaje['id']})."
