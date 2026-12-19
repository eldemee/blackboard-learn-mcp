#!/usr/bin/env python3
"""Cliente de Blackboard Learn que usa la sesión del navegador guardada en session.json."""

import asyncio
import hashlib
import html
import json
import logging
import mimetypes
import re
import time
from datetime import datetime, timedelta, timezone
from http.cookiejar import Cookie, CookieJar, DefaultCookiePolicy
from pathlib import Path
from urllib.parse import parse_qs, unquote, urljoin, urlsplit

import httpx

from . import config

log = logging.getLogger("blackboard")

# Páginas como máximo al seguir la paginación de la API (100 elementos cada una)
MAX_PAGES = 50
# Peticiones a la vez al recorrer el contenido de un curso
PARALELO = 6
ROLES_PROFESOR = {"Instructor", "TeachingAssistant", "CourseBuilder", "Grader"}
# Señales de que en vez de lo pedido ha llegado la página para iniciar sesión
_LOGIN_MARKERS = ("/webapps/login", "auth-saml", "/webapps/bb-auth-provider", "institution-page", "new_loc=")
_ITEM = r"v1/courses/[\w-]+/(?:announcements|contents)/[\w-]+"
_ATTEMPTS = r"v2/courses/[\w-]+/gradebook/columns/[\w-]+/attempts"
_WRITE_PATH = {
    "POST": re.compile(
        r"/learn/api/public/(?:v1/uploads|v1/courses/[\w-]+/(?:"
        r"announcements|contents(?:/createAssignment|/[\w-]+/children)?|"
        r"gradebook/attempts/[\w-]+/files|discussions/[\w-]+/messages(?:/[\w-]+/replies)?"
        rf")|{_ATTEMPTS})"
    ),
    "PATCH": re.compile(rf"/learn/api/public/(?:{_ITEM}|{_ATTEMPTS}/[\w-]+)"),
    "DELETE": re.compile(rf"/learn/api/public/{_ITEM}"),
}


class SessionExpired(Exception):
    """La sesión guardada ya no vale: hay que volver a iniciar sesión."""

    def __init__(self):
        super().__init__("La sesión de Blackboard ha caducado o todavía no has iniciado sesión.")


class BlackboardUnavailable(Exception):
    """Blackboard no responde bien (caído, en mantenimiento...): no es cosa de la sesión."""


class BlackboardNotFound(BlackboardUnavailable):
    """Blackboard no encontró el recurso solicitado."""


def temporary_error(code):
    if code >= 500 or code == 429:
        return f"Blackboard no responde ahora (código {code}). Prueba más tarde."
    return ""


def _check_read(resp, recurso):
    code = resp.status_code
    if code == 401 or _is_login_url(resp.url):
        raise SessionExpired()
    if code == 403:
        raise PermissionError(f"Blackboard no te deja ver {recurso} (403). Comprueba tus permisos.")
    if code == 404:
        raise BlackboardNotFound(f"Blackboard no encontró {recurso} (404).")
    if error := temporary_error(code):
        raise BlackboardUnavailable(f"No se pudo consultar {recurso}. {error}")
    if code != 200:
        raise BlackboardUnavailable(f"No se pudo consultar {recurso} (código {code}).")


def load_cookies(base_url):
    """Cookies de session.json, solo si son de este Blackboard."""
    path = config.session_file()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return {}
    if data.get("url") and data["url"] != base_url:
        return {}  # la sesión es de otra dirección: hay que entrar otra vez
    return data.get("cookies", {})


def _cookie_jar(host, cookies):
    """Cookies que solo viajan por https a este host exacto (y a sus redirecciones internas)."""
    host = urlsplit(f"https://{host}").hostname  # El dominio de la cookie no incluye el puerto.
    jar = CookieJar(policy=DefaultCookiePolicy(strict_ns_domain=DefaultCookiePolicy.DomainStrict))
    for name, value in cookies.items():
        jar.set_cookie(Cookie(0, name, value, None, False, host, False, False, "/", True,
                              True, None, True, None, None, {}))
    return httpx.Cookies(jar)


def _is_login_url(url):
    return any(m in str(url) for m in _LOGIN_MARKERS)


def _iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def parse_date(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def fmt_date(value):
    """Fecha ISO de Blackboard (UTC) a hora local, p. ej. 'lun 19/10/2026 23:59'."""
    dt = parse_date(value)
    if not dt:
        return ""
    local = dt.astimezone()
    dias = ("lun", "mar", "mié", "jue", "vie", "sáb", "dom")
    return f"{dias[local.weekday()]} {local:%d/%m/%Y %H:%M}"


def short_course_name(name):
    """'202627-Química Orgánica (Grupos 1, 2)-Grado en Química' -> 'Química Orgánica'."""
    short = re.sub(r"^\d{6}-", "", name or "")
    short = re.sub(r"\s*\(Grupos?\b[^)]*\)", "", short)
    short = re.sub(r"-(Grado|Doble Grado|Máster|Master|Programa)\b.*$", "", short)
    return short.strip() or name


def _curso_academico(prefijo):
    """'202627' es un curso académico (2026-27); '202520' (código de periodo) no."""
    return int(prefijo[4:]) == (int(prefijo[:4]) + 1) % 100


def _current_courses(courses):
    """Cursos del año académico actual.

    Si los códigos empiezan por el curso académico (por ejemplo, '202627-...'), se queda con el
    más reciente; si no, con los creados en los últimos diez meses.
    """
    years = [m.group(1) for c in courses if (m := re.match(r"(\d{6})-", c["id"]))]
    if years and all(_curso_academico(y) for y in years):
        latest = max(years)
        return [c for c in courses if c["id"].startswith(latest + "-")]
    cutoff = datetime.now(timezone.utc) - timedelta(days=300)
    recent = [c for c in courses if (d := parse_date(c["_creado"])) and d >= cutoff]
    return recent or courses


def _column_grade(by_column, column_id):
    """None indica una consulta fallida y {} una columna sin nota."""
    return by_column.get(column_id, {}) if by_column is not None else None


def _grade_value(g):
    dg = g.get("displayGrade") or {}
    for value in (dg.get("text"), dg.get("score"), g.get("text"), g.get("score")):
        if value not in (None, ""):
            return value if isinstance(value, str) else f"{value:g}"
    return ""


def _grade_status(g, attemptable=True):
    """Estado legible de una nota de un alumno (registro de gradebook/users/{id})."""
    if g is None:  # No se pudo consultar el libro de notas.
        return "estado desconocido"
    if not g:
        return "sin entregar" if attemptable else "sin nota"
    if g.get("exempt"):
        return "exenta"
    status = g.get("status", "")
    value = _grade_value(g)
    if status == "Graded" or (value and status != "NeedsGrading"):
        return f"corregida: {value}" if value else "corregida"
    if status == "NeedsGrading":
        return "entregada, sin corregir"
    return "sin entregar" if attemptable else "sin nota"


class BlackboardClient:
    def __init__(self):
        self.base_url = config.blackboard_url()
        self.host = urlsplit(self.base_url).netloc.lower()
        self.cookies = {}
        self.avisos = []
        self._session_mtime = None
        self._client = None
        self._user_id = None
        self._courses = None
        self._courses_time = 0.0
        self._sem = asyncio.Semaphore(PARALELO)
        self._reload_cookies_if_changed()

    def _reload_cookies_if_changed(self):
        """Relee session.json si login.py lo ha cambiado: no hace falta reiniciar el servidor."""
        path = config.session_file()
        mtime = path.stat().st_mtime if path.exists() else None
        if mtime != self._session_mtime:
            self._session_mtime = mtime
            self.cookies = load_cookies(self.base_url) if mtime else {}
            self._user_id = None
            self._courses = None
            if self._client is not None:
                self._client.cookies = _cookie_jar(self.host, self.cookies)

    def _same_host(self, url):
        """True solo para https://<tu Blackboard>/...: la sesión no sale de ahí."""
        parts = urlsplit(url)
        return parts.scheme == "https" and parts.netloc.lower() == self.host

    def _absolute(self, url):
        """Enlaces relativos de Blackboard ('/bbcswebdav/...') a dirección completa."""
        url = (url or "").strip().replace("@X@EmbeddedFile.requestUrlStub@X@", "/")
        return urljoin(self.base_url + "/", url) if url and "://" not in url else url

    def _ensure_session(self):
        self._reload_cookies_if_changed()
        if not self.cookies:
            raise SessionExpired()

    async def _get_client(self):
        if self._client is None:
            self._client = httpx.AsyncClient(
                follow_redirects=True, timeout=30,
                cookies=_cookie_jar(self.host, self.cookies),
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                                  "Chrome/124.0.0.0 Safari/537.36",
                    "Accept": "application/json",
                },
            )
        return self._client

    async def close(self):
        if self._client:
            await self._client.aclose()
            self._client = None

    def _avisar(self, texto):
        if texto not in self.avisos:
            self.avisos.append(texto)

    async def _get_json(self, path, recurso):
        """GET a la API. Un fallo de lectura nunca equivale a una respuesta vacía."""
        self._ensure_session()
        client = await self._get_client()
        async with self._sem:
            resp = await client.get(f"{self.base_url}{path}")
        _check_read(resp, recurso)
        try:
            data = resp.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise BlackboardUnavailable(f"Blackboard no devolvió datos válidos al consultar {recurso}.")
        return data

    async def _write(self, method, path, *, session, json=None, files=None):
        """Escribe con la sesión comprobada y devuelve el objeto que confirma la operación."""
        url = self.base_url + path
        allowed = _WRITE_PATH.get(method)
        if not allowed or not allowed.fullmatch(path) or not self._same_host(url):
            raise ValueError("Solo se permiten operaciones autorizadas en tu Blackboard por HTTPS.")
        async with self._sem:
            self._ensure_session()
            if self.cookies is not session:
                raise PermissionError("La sesión ha cambiado. Comprueba tu cuenta y el curso antes de publicar.")
            client = await self._get_client()
            request = client.build_request(method, url, json=json, files=files)
            # Usar el BbRouter que realmente va a salir, incluso si Blackboard lo ha renovado.
            router = re.search(r'(?:^|;\s*)BbRouter=([^;]+)', request.headers.get("cookie", ""))
            value = unquote(router[1]).strip('"') if router else ""
            token = re.search(r'(?:^|[,\s;|&])xsrf:([^,\s;|&"]+)', value)
            if not token or not token[1].isascii() or not token[1].isprintable():
                raise PermissionError("Falta el token XSRF de Blackboard. Por favor, cierra sesión y vuelve a entrar.")
            request.headers["X-Blackboard-XSRF"] = token[1]
            # Una redirección 307/308 podría reenviar el archivo y la cabecera a otro host.
            resp = await client.send(request, follow_redirects=False)
        if resp.status_code == 401 or (resp.is_redirect and _is_login_url(resp.headers.get("location", ""))):
            raise SessionExpired()
        if "/gradebook/" in path and resp.status_code in (400, 403, 409, 422):
            raise PermissionError(f"Blackboard rechazó la entrega (código {resp.status_code}). "
                                  "Comprueba si te quedan intentos, si el plazo sigue abierto "
                                  "y si la tarea admite este tipo de entrega.")
        if resp.status_code == 403:
            if "/discussions/" in path or path.endswith("/uploads"):
                raise PermissionError("Blackboard no te deja hacerlo. Comprueba tus permisos en el curso.")
            raise PermissionError("Blackboard no te deja hacerlo en este curso: comprueba que eres profesor "
                                  "y que tu universidad lo permite")
        if error := temporary_error(resp.status_code):
            raise BlackboardUnavailable(error)
        if not resp.is_success:
            raise BlackboardUnavailable(f"Blackboard rechazó la operación (código {resp.status_code}).")
        if method == "DELETE" and not resp.content:
            return None
        try:
            data = resp.json()
        except ValueError:
            # Un HTML genérico no basta para reintentar un POST que pudo haberse completado.
            page = resp.text.lower()
            if _is_login_url(page) or ("<" in page and any(
                marker in page for marker in ("login", "password", "sign in", "iniciar sesión")
            )):
                raise SessionExpired() from None
            data = None
        key = "contentId" if method == "POST" and path.endswith("/contents/createAssignment") else "id"
        if not isinstance(data, dict) or not data.get(key):
            if method == "POST" and path.endswith("/attempts"):
                raise BlackboardUnavailable("Blackboard no devolvió el ID del intento. Puede haber quedado "
                                            "como borrador o haberse entregado. Revísalo antes de repetir la entrega.")
            raise BlackboardUnavailable(f"Blackboard no devolvió el ID (código {resp.status_code}). "
                                        "Revisa el curso antes de repetir la operación.")
        return data

    async def _results(self, path, recurso, *, all_pages=True, strict=False, max_results=None):
        """Sigue la paginación. En modo estricto no da por bueno un recuento incompleto."""
        results = []
        original = path
        offset = 0
        for _ in range(MAX_PAGES if all_pages else 1):
            data = await self._get_json(path, recurso)
            if not isinstance(data.get("results"), list):
                raise BlackboardUnavailable(f"Blackboard no devolvió la lista al consultar {recurso}.")
            results.extend(data["results"])
            if max_results and len(results) >= max_results:
                return results[:max_results]
            next_page = (data.get("paging") or {}).get("nextPage")
            if not next_page:
                break
            next_url = self._absolute(next_page)
            parts = urlsplit(next_url)
            if strict:
                # Mantener los campos y filtros pedidos, incluso si nextPage los omite.
                siguiente = parse_qs(parts.query).get("offset", [""])[0]
                if (not self._same_host(next_url) or parts.path != urlsplit(original).path
                        or not siguiente.isdecimal() or int(siguiente) <= offset):
                    raise BlackboardUnavailable("No se pudo obtener la página siguiente de Blackboard.")
                offset = int(siguiente)
                path = original + ("&" if "?" in original else "?") + f"offset={offset}"
                continue
            if not self._same_host(next_url):
                break
            path = parts.path + (f"?{parts.query}" if parts.query else "")
        else:
            if strict and all_pages:
                raise BlackboardUnavailable("La consulta supera el límite de páginas. No se muestran datos parciales.")
        return results

    def _links(self, raw_html):
        return [{**l, "url": self._absolute(l["url"])} for l in _extract_content_links(raw_html)]

    async def user_id(self):
        if not self._user_id:
            me = await self._get_json("/learn/api/v1/users/me", "tu perfil")
            if not me or not me.get("id"):
                raise BlackboardUnavailable("Blackboard no responde ahora mismo. Prueba otra vez en un rato.")
            self._user_id = me["id"]
        return self._user_id

    async def get_user_info(self):
        data = await self._get_json("/learn/api/v1/users/me", "tu perfil")
        full_name = data.get("name", "")
        if not full_name:
            full_name = f"{data.get('givenName', '')} {data.get('familyName', '')}".strip()
        return {
            "nombre": full_name,
            "usuario": data.get("userName", ""),
            "email": data.get("emailAddress", ""),
            "id": data.get("id", ""),
        }

    async def _load_courses(self, refresh):
        self._reload_cookies_if_changed()  # No reutilizar los roles de otra sesión.
        if refresh or self._courses is None or time.time() - self._courses_time > 600:
            self._courses = None
            memberships = await self._results("/learn/api/v1/users/me/memberships?expand=course&limit=200",
                                              "tus matriculaciones", strict=True)
            courses = []
            for m in memberships:
                c = m.get("course") or {}
                if not c or m.get("userHasHidden"):
                    continue
                courses.append({
                    "id": c.get("courseId", ""),
                    "internal_id": c.get("id") or m.get("courseId", ""),
                    "asignatura": short_course_name(c.get("name", "")),
                    "rol": "profesor" if m.get("courseRoleId") in ROLES_PROFESOR else "alumno",
                    "nombre": c.get("name", ""),
                    "_creado": c.get("createdDate") or m.get("enrollmentDate") or "",
                    "_organizacion": bool(c.get("isOrganization")),
                    "_vista": c.get("ultraStatus"),
                })
            self._courses, self._courses_time = courses, time.time()

        return self._courses

    async def get_courses(self, todos=False, *, refresh=False):
        """Cursos matriculados: los del año actual, o todos con todos=True."""
        courses = await self._load_courses(refresh)
        if not todos:
            courses = _current_courses([c for c in courses if not c["_organizacion"]])
        return [{k: v for k, v in c.items() if not k.startswith("_")} for c in courses]

    async def _course(self, internal_id, strict=False, *, refresh=False):
        for c in await self._load_courses(refresh):
            if c["internal_id"] == internal_id:
                return c
        if strict:
            raise ValueError(f"No encuentro el curso «{internal_id}» entre tus cursos. "
                             "Usa listar_cursos para ver el internal_id de cada uno.")
        return {"internal_id": internal_id, "asignatura": internal_id, "nombre": internal_id, "id": ""}

    async def get_course_instructors(self, internal_id):
        try:
            users = await self._results(
                f"/learn/api/public/v1/courses/{internal_id}/users?role=Instructor&expand=user&limit=100",
                "los profesores del curso",
            )
        except BlackboardNotFound:
            raise ValueError(f"No encuentro el curso «{internal_id}». Comprueba su internal_id con listar_cursos.") from None
        instructors = []
        for u in users:
            if u.get("courseRoleId") not in ("Instructor", "TeachingAssistant"):
                continue
            user = u.get("user") or {}
            name = user.get("name") or {}
            instructors.append({
                "nombre": f"{name.get('given', '')} {name.get('family', '')}".strip(),
                "email": (user.get("contact") or {}).get("email", ""),
                "rol": u.get("courseRoleId"),
            })
        return instructors

    async def get_announcements(self, internal_id=None, limit=10):
        """Anuncios de un curso, o de todos los del año actual, del más nuevo al más viejo."""
        if limit < 1:
            raise ValueError("Indica un valor de al menos 1 para el parámetro limite.")
        courses = [await self._course(internal_id, strict=True)] if internal_id else await self.get_courses()

        async def _one(course):
            items = await self._results(
                f"/learn/api/v1/courses/{course['internal_id']}/announcements?limit=50",
                f"los anuncios de {course['asignatura']}",
                all_pages=limit > 50, max_results=max(50, limit),
            )
            out = []
            for a in items:
                if a.get("isDraft"):
                    continue
                body = a.get("body") or {}
                raw = body.get("rawText", "") if isinstance(body, dict) else body
                out.append({
                    "id": a.get("id") if course.get("rol") == "profesor" else None,
                    "asignatura": course["asignatura"],
                    "titulo": a.get("title", ""),
                    "fecha": a.get("createdDate", ""),
                    "leido": (a.get("readStatus") or {}).get("isRead"),
                    "texto": _strip_html(raw),
                    "adjuntos": [{"nombre": l["name"], "url": l["url"]} for l in self._links(raw)],
                })
            return out

        groups = await asyncio.gather(*(_one(c) for c in courses))
        results = [a for group in groups for a in group]
        results.sort(key=lambda x: x["fecha"] or "", reverse=True)
        return results[:limit]

    async def get_tasks(self, dias_atras=14, dias_adelante=60):
        """Entregas y eventos del calendario, con el estado de cada entrega."""
        if dias_atras < 0 or dias_adelante < 0:
            raise ValueError("Indica valores de cero o más para dias_atras y dias_adelante.")
        now = datetime.now(timezone.utc)
        start, end = now - timedelta(days=dias_atras), now + timedelta(days=dias_adelante)
        items, seen = [], set()
        while start < end:  # la API no deja pedir más de 16 semanas de golpe
            stop = min(start + timedelta(days=100), end)
            for item in await self._results(
                f"/learn/api/public/v1/calendars/items?since={_iso(start)}&until={_iso(stop)}&limit=200",
                "el calendario de tareas",
            ):
                if item.get("id") not in seen:
                    seen.add(item.get("id"))
                    items.append(item)
            start = stop

        courses = {cid: await self._course(cid) for cid in {i.get("calendarId", "") for i in items}}
        student_ids = {i["calendarId"] for i in items if i.get("type") == "GradebookColumn"
                       and i.get("calendarId") and courses[i["calendarId"]].get("rol") != "profesor"}
        grades = {}
        if student_ids:
            uid = await self.user_id()
            groups = await asyncio.gather(*(self._own_grades(cid, uid) for cid in student_ids))
            grades = dict(zip(student_ids, groups))

        tasks = []
        for item in items:
            props = item.get("dynamicCalendarItemProps") or {}
            cid = item.get("calendarId", "")
            course = courses[cid]
            if course["asignatura"] == course["internal_id"]:
                course = {**course, "asignatura": short_course_name(item.get("calendarName", "").split(": ", 1)[-1])}
            is_column = item.get("type") == "GradebookColumn"
            estado = "evento"
            if is_column:
                if course.get("rol") == "profesor":
                    estado = "(eres profesor)"
                else:
                    g = _column_grade(grades.get(cid), item.get("id"))
                    estado = _grade_status(g, props.get("attemptable", True))
            tasks.append({
                "asignatura": course["asignatura"],
                "titulo": item.get("title", ""),
                "fecha": item.get("end") or item.get("start"),
                "tipo": props.get("eventType") or item.get("type", ""),
                "entrega": is_column,
                "estado": estado,
                "internal_id": course["internal_id"],
            })
        tasks.sort(key=lambda t: t["fecha"] or "")
        return tasks

    async def _own_grades(self, internal_id, uid):
        """Diccionario por columna, vacío si no hay notas y None si no se pudieron consultar."""
        try:
            rows = await self._results(f"/learn/api/public/v2/courses/{internal_id}/gradebook/users/{uid}?limit=200",
                                       f"tus notas del curso {internal_id}", strict=True)
        except (PermissionError, BlackboardUnavailable) as exc:
            self._avisar(f"{exc} La información puede estar incompleta.")
            return None
        return {g.get("columnId"): g for g in rows}

    async def get_grades(self, internal_id):
        """Tus notas de un curso: cada elemento calificable con tu nota y su estado."""
        uid = await self.user_id()
        columns, by_column = await asyncio.gather(
            self._results(f"/learn/api/public/v2/courses/{internal_id}/gradebook/columns?limit=200",
                          "las columnas del libro de calificaciones"),
            self._own_grades(internal_id, uid),
        )
        results = []
        for col in columns:
            g = _column_grade(by_column, col.get("id"))
            grading = col.get("grading") or {}
            attemptable = grading.get("type") == "Attempts" and grading.get("attemptsAllowed") != 0
            results.append({
                "elemento": col.get("name", ""),
                "nota": _grade_value(g or {}),
                "sobre": (col.get("score") or {}).get("possible"),
                "estado": _grade_status(g, attemptable),
                "fecha_limite": fmt_date((col.get("grading") or {}).get("due")),
                "comentario": _strip_html((g or {}).get("feedback") or ""),
            })
        return results

    async def get_course_content_tree(self, internal_id):
        """Todo el contenido visible del curso, en orden, con los enlaces de cada elemento.

        Las carpetas se piden varias a la vez (como mucho PARALELO peticiones), para que los
        cursos grandes no tarden demasiado.
        """
        seen = set()

        async def _fetch_children(parent_id="", titulo=""):
            if not parent_id:
                return await self._results(f"/learn/api/v1/courses/{internal_id}/contents?limit=100&expand=children",
                                           "el contenido del curso")
            path = f"/learn/api/v1/courses/{internal_id}/contents/{parent_id}/children?limit=100"
            try:
                return await self._results(path, f"el contenido de «{titulo}»")
            except BlackboardNotFound:
                return []  # El elemento no tiene contenido dentro
            except BlackboardUnavailable as e:
                if "(código 400)" in str(e):
                    return []  # Blackboard no admite «children» en este tipo de elemento
                self._avisar(f"{e} El resto del curso sí se ha leído.")
                return []
            except PermissionError as e:
                self._avisar(f"{e} El resto del curso sí se ha leído.")
                return []

        def _record(item, trail):
            title = item.get("title", "") or "Sin título"
            handler = item.get("contentHandler", "")
            if isinstance(handler, dict):
                handler = handler.get("id", "")
            raw = _rich_text(item.get("body"))
            attachments = self._links(raw)
            attachments.extend(_extract_item_links(item, self.base_url))
            record = {
                "id": item.get("id", ""),
                "title": title,
                "path": trail + [title],
                "content_handler": handler,
                "has_children": bool(item.get("hasChildren")) or handler in (
                    "resource/x-bb-folder",
                    "resource/x-bb-lesson",
                    "resource/x-bb-document",
                ),
                "attachments": attachments,
            }
            if handler in ("resource/x-bb-asmt-test-link", "resource/x-bb-assignment"):
                detail = (item.get("contentDetail") or {}).get(handler) or {}
                test = detail.get("test") or {}
                assessment = test.get("assessment") or detail.get("assessment") or {}
                # Ultra entrega las instrucciones en el árbol, sin consultar intentos.
                parts = []
                for field in (assessment.get("instructions"), detail.get("instructions"),
                              raw, assessment.get("description"), item.get("description")):
                    markup = _rich_text(field)
                    text = _strip_html(markup)
                    if text and text not in parts:
                        parts.append(text)
                    for link in self._links(markup):
                        if link not in attachments:
                            attachments.append(link)
                record["enunciado"] = "\n\n".join(parts)
            return record

        async def _walk(parent_id="", trail=None):
            records = []
            for item in await _fetch_children(parent_id, (trail or [""])[-1]):
                if item.get("id", "") in seen:
                    continue
                seen.add(item.get("id", ""))
                records.append(_record(item, trail or []))

            async def _nada():
                return []

            children = await asyncio.gather(*(
                _walk(r["id"], r["path"]) if r["has_children"] else _nada() for r in records
            ))
            out = []
            for r, kids in zip(records, children):
                out.append(r)
                out.extend(kids)
            return out

        return await _walk()

    async def get_course_downloadables(self, internal_id):
        """Archivos descargables de un curso: apuntes, diapositivas, datos, código y ZIP.

        Los vídeos y las grabaciones de clase se dejan fuera a propósito: muchas universidades
        prohíben descargarlas.
        """
        downloadables = []
        for item in await self.get_course_content_tree(internal_id):
            for attachment in item.get("attachments", []):
                entry = dict(attachment)
                entry["content_id"] = item.get("id", "")
                entry["content_title"] = item.get("title", "")
                entry["content_path"] = item.get("path", [])
                if _looks_like_video(entry) or not _looks_like_material(entry):
                    continue
                if not _looks_like_meeting_link(entry):
                    downloadables.append(entry)
        return downloadables

    async def download_course_materials(self, internal_id, dest_folder):
        """Descarga los apuntes, diapositivas, datos, código y ZIP de un curso (sin vídeos)."""
        entries = await self.get_course_downloadables(internal_id)
        return await self._download_entries(entries, dest_folder)

    async def _download_entries(self, entries, dest_folder):
        """Descarga cada archivo en la carpeta del curso donde está.

        Dos archivos con el mismo nombre no se pisan: el segundo se guarda como 'nombre (2)'.
        Si se repite la descarga, lo que ya está en disco y no ha cambiado no se vuelve a bajar.
        """
        dest = Path(dest_folder).expanduser()
        dest.mkdir(parents=True, exist_ok=True)
        files, skipped_links, errors = [], [], []
        taken = set()

        for entry in entries:
            url = entry.get("url", "")
            if not self._same_host(url):
                skipped_links.append(entry)
                continue
            # La ruta del elemento sin su propio título: las carpetas donde está
            folders = [
                _safe_filename(p, 60) for p in entry.get("content_path", [])[:-1]
                if p and p != "ultraDocumentBody"
            ]
            target_dir = dest.joinpath(*folders)
            while folders and len(str(target_dir)) > 180:  # rutas largas: Windows no pasa de 260
                folders = folders[:-1]
                target_dir = dest.joinpath(*folders)
            try:
                save_path, reused = await self.download_file_as(
                    url, target_dir, entry.get("name") or "material", taken=taken
                )
                files.append({**entry, "saved_path": str(save_path), "kind": _material_kind(entry),
                              "ya_estaba": reused})
            except SessionExpired:
                raise
            except Exception as e:
                errors.append({**entry, "error": str(e) or "No se pudo descargar el archivo."})

        index_path = dest / "download_index.md"
        _write_download_index(index_path, files, skipped_links, errors)
        return {"downloaded": files, "skipped_links": skipped_links, "errors": errors, "index": str(index_path)}

    async def download_file_as(self, url, dest_folder, fallback_name="archivo", *, taken=None, reuse=True):
        """Descarga un archivo de tu Blackboard. Devuelve (ruta, True si ya estaba y no ha cambiado).

        - Solo descarga de tu Blackboard: así la sesión no sale de ahí y nadie puede colar
          descargas de otras webs.
        - taken: rutas ya usadas en esta tanda de descargas; un nombre repetido pasa a 'nombre (2)'.
        - reuse=False: nunca reutiliza ni pisa un archivo que ya exista (descarga suelta).
        """
        url = self._absolute(url)
        if not self._same_host(url):
            raise ValueError(f"Solo leo y descargo archivos de tu Blackboard ({self.base_url}). "
                             "Este enlace es de otra web: ábrelo en el navegador.")
        self._ensure_session()
        client = await self._get_client()
        dest = Path(dest_folder)
        dest.mkdir(parents=True, exist_ok=True)

        previous, headers = None, {}
        if reuse:
            key = hashlib.sha256(f"{dest.resolve()}\n{url}".encode()).hexdigest()
            metadata = config.cache_dir() / "validadores" / f"{key}.json"
            previous, headers = _conditional_download(metadata, dest, taken)

        async with client.stream("GET", url, headers=headers) as response:
            if response.status_code == 304 and previous is not None and previous.is_file():
                if taken is not None:
                    taken.add(previous)
                return previous, True
            _check_read(response, "el archivo")
            ctype = response.headers.get("content-type", "").lower()
            file_name = _filename_from_response(response.headers, str(response.url), fallback_name)
            suffix = Path(file_name).suffix.lower()
            if ctype.startswith(("video/", "audio/")) or suffix in VIDEO_EXTENSIONS + AUDIO_EXTENSIONS:
                raise ValueError("Es un vídeo o un audio. Este conector no descarga vídeos ni grabaciones de "
                                 "clase: muchas universidades prohíben descargarlas. Míralo en Blackboard.")
            if suffix in EXECUTABLE_EXTENSIONS:
                raise ValueError(f"Por seguridad no descargo programas ni scripts ({suffix}). "
                                 "Si lo necesitas, descárgalo desde Blackboard.")
            save_path = dest / file_name
            if not reuse:
                save_path = _unique_path(save_path)
            elif taken is not None:
                n = 2
                while save_path in taken:
                    save_path = dest / f"{Path(file_name).stem} ({n}){Path(file_name).suffix}"
                    n += 1
                taken.add(save_path)
            partial = save_path.with_name(save_path.name + ".part")
            try:
                with open(partial, "wb") as f:
                    async for chunk in response.aiter_bytes(chunk_size=1024 * 1024):
                        f.write(chunk)
                partial.replace(save_path)
                if reuse:
                    _save_validators(metadata, save_path, response.headers)
            finally:
                partial.unlink(missing_ok=True)

        return save_path, False

    async def read_file(self, url, pagina_inicio=1, max_paginas=40):
        """Descarga un archivo a la caché (una carpeta por URL) y saca su texto."""
        url = self._absolute(url)
        folder = config.cache_dir() / hashlib.sha1(url.encode()).hexdigest()[:12]
        path, _ = await self.download_file_as(url, folder, "archivo")
        return path, extract_text(path, pagina_inicio, max_paginas)

    async def download_file(self, url, dest_folder=""):
        dest = Path(dest_folder).expanduser() if dest_folder else Path.home() / "Downloads"
        path, _ = await self.download_file_as(url, dest, "archivo", reuse=False)
        return str(path)

VIDEO_EXTENSIONS = (".mp4", ".m4v", ".mov", ".webm", ".mkv", ".avi", ".wmv")
AUDIO_EXTENSIONS = (".mp3", ".m4a", ".wav", ".aac", ".ogg", ".flac", ".wma")
EXECUTABLE_EXTENSIONS = (
    ".exe", ".bat", ".cmd", ".com", ".ps1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".lnk",
    ".msi", ".msp", ".scr", ".hta", ".jar", ".pif", ".cpl", ".reg", ".app", ".command", ".sh",
    ".dmg", ".pkg",
)
DOCUMENT_EXTENSIONS = (
    ".pdf", ".ppt", ".pptx", ".doc", ".docx", ".xls", ".xlsx", ".csv", ".txt",
    ".do", ".dta", ".r", ".rmd", ".py", ".zip", ".7z", ".rar",
)
DOCUMENT_MIME_PREFIXES = (
    "application/pdf", "application/vnd", "text/", "application/zip", "application/x-zip",
)
VIDEO_KEYWORDS = ("video", "vídeo", "grabaci", "recording", "lecture capture", "panopto", "kaltura", "collab")


def _rich_text(field):
    if isinstance(field, dict):
        field = field.get("rawText") or field.get("displayText")
    return field if isinstance(field, str) else ""


def _extract_content_links(raw_html):
    if not raw_html:
        return []

    links = []
    for match in re.finditer(r'<a\b[^>]*href=["\']([^"\']+)["\'][^>]*>', raw_html, flags=re.I):
        tag = match.group(0)
        url = html.unescape(match.group(1))
        meta = {}
        meta_match = re.search(r'data-bbfile=["\']([^"\']+)["\']', tag, flags=re.I)
        if meta_match:
            try:
                meta = json.loads(html.unescape(meta_match.group(1)))
            except Exception:
                meta = {}

        text = re.sub(r"<[^>]+>", "", tag).strip()
        name = meta.get("displayName") or meta.get("linkName") or text or _name_from_url(url)
        links.append({
            "name": name,
            "mime_type": meta.get("mimeType", ""),
            "url": url,
            "is_attachment": bool(meta),
        })

    return links


def _extract_item_links(item, base_url):
    links = []
    detail = item.get("contentDetail") or {}
    title = item.get("title") or "material"

    file_detail = detail.get("resource/x-bb-file") or {}
    file_info = file_detail.get("file") or {}
    permanent_url = file_info.get("permanentUrl") or file_info.get("viewerUrl")
    if permanent_url:
        url = permanent_url if permanent_url.startswith("http") else f"{base_url}{permanent_url}"
        links.append({
            "name": file_info.get("fileName") or title,
            "mime_type": file_info.get("mimeType", ""),
            "url": url,
            "is_attachment": True,
        })

    external = detail.get("resource/x-bb-externallink") or {}
    if external.get("url"):
        links.append({
            "name": title,
            "mime_type": "",
            "url": external["url"],
            "is_attachment": False,
        })

    lti = detail.get("resource/x-bb-blti-link") or {}
    if lti.get("url"):
        links.append({
            "name": title,
            "mime_type": "",
            "url": lti["url"],
            "is_attachment": False,
        })

    return links


def _looks_like_video(entry):
    """Vídeos y grabaciones de clase. Un documento (PDF, diapositivas...) nunca lo es."""
    name = (entry.get("name") or "").lower()
    url = (entry.get("url") or "").lower()
    mime_type = (entry.get("mime_type") or "").lower()
    if mime_type.startswith(("video/", "audio/")) or name.endswith(VIDEO_EXTENSIONS + AUDIO_EXTENSIONS):
        return True
    documento = tuple(e for e in DOCUMENT_EXTENSIONS if e not in (".zip", ".7z", ".rar"))
    if name.endswith(documento):
        return False
    return any(keyword in f"{name} {url}" for keyword in VIDEO_KEYWORDS)


def _looks_like_material(entry):
    name = (entry.get("name") or "").lower()
    mime_type = (entry.get("mime_type") or "").lower()
    return (
        _looks_like_video(entry)
        or name.endswith(DOCUMENT_EXTENSIONS)
        or any(mime_type.startswith(prefix) for prefix in DOCUMENT_MIME_PREFIXES)
    )


def _looks_like_meeting_link(entry):
    url = (entry.get("url") or "").lower()
    return "zoom.us/j/" in url and not entry.get("is_attachment")


def _material_kind(entry):
    name = (entry.get("name") or "").lower()
    mime_type = (entry.get("mime_type") or "").lower()
    if _looks_like_video(entry):
        return "video"
    if name.endswith((".pdf",)) or mime_type == "application/pdf":
        return "pdf"
    if name.endswith((".ppt", ".pptx")):
        return "slides"
    if name.endswith((".do", ".dta", ".csv", ".xlsx", ".xls", ".r", ".rmd", ".py")):
        return "data-code"
    if name.endswith((".zip", ".7z", ".rar")):
        return "archive"
    return "material"


def _name_from_url(url):
    name = unquote(url.split("/")[-1].split("?")[0])
    return name or "enlace"


def _safe_filename(value, max_len=120):
    """Nombre válido en Windows y Mac, recortado sin perder la extensión."""
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value).strip().strip(".")
    value = re.sub(r"\s+", " ", value)
    suffix = Path(value).suffix if 1 < len(Path(value).suffix) <= 10 else ""
    stem = value[: len(value) - len(suffix)] if suffix else value
    stem = stem[: max_len - len(suffix)].strip()
    return (stem or "Sin título") + suffix


def _filename_from_response(headers, url, fallback_name):
    """Nombre del archivo: el que manda Blackboard, el del enlace o el de la dirección final.

    Si ninguno trae extensión, la deduce del tipo de archivo, para poder leerlo después.
    """
    cd = headers.get("content-disposition", "")
    encoded = re.search(r"filename\*=UTF-8''([^;]+)", cd, flags=re.I)
    plain = re.search(r'filename="?([^";]+)"?', cd, flags=re.I)
    candidates = []
    if encoded:
        candidates.append(unquote(encoded.group(1)))
    elif plain:
        candidates.append(plain.group(1))
    candidates += [fallback_name or "", _name_from_url(url)]
    file_name = next((c for c in candidates if Path(c).suffix), "") or (fallback_name or "archivo")
    if not Path(file_name).suffix:
        ext = mimetypes.guess_extension(headers.get("content-type", "").split(";")[0].strip())
        file_name += ext or ""
    return _safe_filename(file_name)


def _conditional_download(metadata, dest, taken):
    """Solo revalidar si sigue en disco la copia que recibió esos validadores."""
    try:
        data = json.loads(metadata.read_text(encoding="utf-8"))
        name = data["name"]
        if not name or Path(name).name != name or name == "..":
            return None, {}
        path = dest / name
        info = path.stat()
        if (taken and path in taken) or [info.st_size, info.st_mtime_ns] != data["stat"]:
            return None, {}
        headers = {}
        if data.get("etag"):
            headers["If-None-Match"] = data["etag"]
        if data.get("modified"):
            headers["If-Modified-Since"] = data["modified"]
        if headers:
            return path, headers
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None, {}


def _save_validators(metadata, path, headers):
    etag, modified = headers.get("etag"), headers.get("last-modified")
    try:
        if not etag and not modified:
            metadata.unlink(missing_ok=True)
            return
        info = path.stat()
        data = {"name": path.name, "stat": [info.st_size, info.st_mtime_ns], "etag": etag, "modified": modified}
        metadata.parent.mkdir(parents=True, exist_ok=True)
        metadata.write_text(json.dumps(data), encoding="utf-8")
    except OSError:
        log.warning("No se pudieron guardar los validadores de la descarga.")


def _unique_path(path):
    if not path.exists():
        return path
    stem = path.stem
    suffix = path.suffix
    parent = path.parent
    counter = 2
    while True:
        candidate = parent / f"{stem} ({counter}){suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def _write_download_index(index_path, files, skipped_links, errors=None):
    errors = errors or []
    tipos = {"slides": "diapositivas", "data-code": "datos y código", "archive": "archivo comprimido",
             "pdf": "PDF", "video": "vídeo"}
    lines = ["# Descargas de Blackboard", ""]
    if files:
        lines.append("## Archivos descargados")
        for item in files:
            lines.append(f"- `{item['saved_path']}`" + (" (ya estaba)" if item.get("ya_estaba") else ""))
            source = next((p for p in item.get("content_path", []) if p != "ultraDocumentBody"), item.get("content_title", ""))
            kind = item.get("kind") or _material_kind(item)
            lines.append(f"  Tipo: {tipos.get(kind, 'material')} | Origen: {source} | Nombre original: {item.get('name', '')}")
    else:
        lines.append("No se ha descargado ningún archivo.")

    if skipped_links:
        lines.extend(["", "## Enlaces sin descarga automática"])
        for item in skipped_links:
            lines.append(f"- {item.get('name', '')}: {item.get('url', '')}")

    if errors:
        lines.extend(["", "## Errores de descarga"])
        for item in errors:
            lines.append(f"- {item.get('name', '')}: {item.get('error', '')}")

    index_path.write_text("\n".join(lines) + "\n", encoding="utf-8")



def _strip_html(text):
    if not text:
        return ""
    text = re.sub(r"<br\s*/?>|</p>|</li>|</div>", "\n", text, flags=re.I)
    text = html.unescape(re.sub(r"<[^>]+>", "", text))
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


TEXT_EXTENSIONS = (".txt", ".csv", ".md", ".do", ".r", ".rmd", ".py", ".m", ".json", ".tex")


def _shape_text(shape):
    """Texto de una forma de PowerPoint, incluidas tablas y grupos."""
    parts = []
    if getattr(shape, "shapes", None) is not None:  # grupo
        for sub in shape.shapes:
            parts.extend(_shape_text(sub))
    if getattr(shape, "has_text_frame", False) and shape.text_frame.text.strip():
        parts.append(shape.text_frame.text.strip())
    if getattr(shape, "has_table", False):
        for row in shape.table.rows:
            parts.append(" | ".join(cell.text.strip() for cell in row.cells))
    return parts


def extract_text(path, pagina_inicio=1, max_paginas=40):
    """Texto de un PDF, PowerPoint, Word o archivo de texto, por páginas o diapositivas.

    Devuelve {"unidad", "total", "paginas": [(n, texto), ...]} o None si el formato no se puede leer.
    """
    path = Path(path)
    ext = path.suffix.lower()
    first = max(1, int(pagina_inicio)) - 1

    if ext == ".pdf":
        import pymupdf

        with pymupdf.open(path) as doc:
            total = doc.page_count
            pages = [(i + 1, doc[i].get_text().strip()) for i in range(first, min(total, first + max_paginas))]
        return {"unidad": "Página", "total": total, "paginas": pages}

    if ext == ".pptx":
        from pptx import Presentation

        slides = list(Presentation(path).slides)
        pages = []
        for i in range(first, min(len(slides), first + max_paginas)):
            slide = slides[i]
            parts = [t for shape in slide.shapes for t in _shape_text(shape)]
            if slide.has_notes_slide:
                notes = slide.notes_slide.notes_text_frame.text.strip()
                if notes:
                    parts.append(f"[Notas del orador] {notes}")
            pages.append((i + 1, "\n".join(parts)))
        return {"unidad": "Diapositiva", "total": len(slides), "paginas": pages}

    if first and (ext == ".docx" or ext in TEXT_EXTENSIONS):
        return {"unidad": "Documento" if ext == ".docx" else "Archivo", "total": 1, "paginas": []}

    if ext == ".docx":
        import docx

        document = docx.Document(path)
        parts = [p.text for p in document.paragraphs if p.text.strip()]
        for table in document.tables:
            for row in table.rows:
                parts.append(" | ".join(cell.text.strip() for cell in row.cells))
        return {"unidad": "Documento", "total": 1, "paginas": [(1, "\n".join(parts))]}

    if ext in TEXT_EXTENSIONS:
        return {"unidad": "Archivo", "total": 1, "paginas": [(1, path.read_text(encoding="utf-8", errors="replace"))]}

    return None
