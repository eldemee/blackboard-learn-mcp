"""Creación y gestión de tareas, entregas y debates con Blackboard simulado."""

import json
import sys
import tempfile
import unittest
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from blackboard_mcp import config, server
from blackboard_mcp.blackboard_client import BlackboardClient, _cookie_jar, fmt_date

BASE = "https://campus.example"
CURSOS = "/learn/api/v1/users/me/memberships"
SUBIDAS = "/learn/api/public/v1/uploads"
V1 = "/learn/api/public/v1/courses"
CONTENIDOS = V1 + "/docente/contents"
CREAR = CONTENIDOS + "/createAssignment"
ANUNCIO = V1 + "/docente/announcements/a1"
COLUMNAS = "/learn/api/public/v2/courses/alumno/gradebook/columns"
INTENTOS = COLUMNAS + "/c1/attempts"
ARCHIVOS = V1 + "/alumno/gradebook/attempts/i1/files"
FOROS = V1 + "/alumno/discussions"
MENSAJES = FOROS + "/f1/messages"
FUTURA = datetime(datetime.now().year + 1, 5, 6, 9)
UTC = FUTURA.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
FECHA = "2026-03-05T12:15:00Z"


class EscrituraBasica(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        pila = ExitStack()
        self.addCleanup(pila.close)
        home = Path(pila.enter_context(tempfile.TemporaryDirectory()))
        self.pdf = home / "Trabajo.pdf"
        self.pdf.write_bytes(b"mi trabajo")
        pila.enter_context(patch.object(Path, "home", return_value=home))
        pila.enter_context(patch.object(config, "blackboard_url", return_value=BASE))
        pila.enter_context(patch.object(BlackboardClient, "_reload_cookies_if_changed"))
        self.c = BlackboardClient()
        self.c.cookies = {"BbRouter": "id:abc,xsrf:prueba"}
        self.c._client = httpx.AsyncClient(transport=httpx.MockTransport(self.responder), follow_redirects=True,
                                           cookies=_cookie_jar(self.c.host, self.c.cookies))
        self.addAsyncCleanup(self.c.close)
        pila.enter_context(patch.object(server, "_client", self.c))
        self.login = pila.enter_context(patch.object(server, "abrir_login", return_value=("", True)))
        self.peticiones = []
        self.api = {
            ("GET", CURSOS): [{"courseRoleId": rol, "course": {"id": cid, "name": cid, "courseId": cid}}
                              for cid, rol in (("docente", "Instructor"), ("alumno", "Student"))],
            ("GET", CONTENIDOS): [{"id": "p1", "title": "Temas", "contentHandler": "resource/x-bb-folder"}],
            ("POST", SUBIDAS): {"id": "temporal"},
            ("POST", CREAR): {"contentId": "t1", "gradeColumnId": "c1", "assessmentId": "otra"},
            ("GET", COLUMNAS): [{"id": "c1", "name": "Ensayo", "grading": {"type": "Attempts"}},
                                {"id": "manual", "name": "Ensayo", "grading": {"type": "Manual"}}],
            ("POST", INTENTOS): {"id": "i1", "status": "InProgress"},
            ("POST", ARCHIVOS): {"id": "adjunto"},
            ("PATCH", INTENTOS + "/i1"): {"id": "i1", "status": "NeedsGrading",
                                          "attemptReceipt": {"submissionDate": FECHA}},
            ("GET", FOROS): [{"id": "f1", "title": "Dudas", "topic": {"id": "tema", "body": "<p>Pregunta</p>"}}],
        }

    def responder(self, req):
        self.peticiones.append(req)
        ruta = req.url.path
        if "offset" in req.url.params:
            ruta += "?offset=" + req.url.params["offset"]
        respuesta = self.api[req.method, ruta]
        if isinstance(respuesta, httpx.Response):
            return respuesta
        if isinstance(respuesta, list):
            respuesta = {"results": respuesta}
        return httpx.Response(201 if req.method == "POST" else 200, json=respuesta)

    def tearDown(self):
        for req in self.peticiones:
            self.assertEqual(req.url.host, "campus.example")
            self.assertEqual(req.url.scheme, "https")
            if req.method != "GET":
                self.assertEqual(req.headers["X-Blackboard-XSRF"], "prueba")
        self.login.assert_not_called()

    def operaciones(self):
        return [(r.method, r.url.path) for r in self.peticiones if r.url.path != CURSOS]

    async def test_crear_tarea(self):
        resultado = await server.profesor_crear_tarea("docente", "Ensayo", "A < B", UTC, 12.5, 2)
        for parte in ("Ensayo", "ID t1", fmt_date(UTC), "visible", BASE + "/ultra/courses/docente/outline"):
            self.assertIn(parte, resultado)
        self.assertEqual(self.operaciones(), [("POST", CREAR)])
        self.assertEqual(json.loads(self.peticiones[-1].content), {
            "title": "Ensayo", "instructions": "<p>A &lt; B</p>", "score": {"possible": 12.5},
            "grading": {"due": UTC, "attemptsAllowed": 2}, "availability": {"available": "Yes"},
        })

    async def test_intentos_se_validan_antes_del_adjunto(self):
        curso = self.api["GET", CURSOS][0]["course"]
        for vista, intentos, motivo in (("Classic", 0, "a partir de 1"), ("Ultra", 11, "10 intentos"),
                                        ("UltraPreview", 11, "10 intentos")):
            curso["ultraStatus"] = vista
            texto = await server.profesor_crear_tarea("docente", "A", intentos=intentos, archivo=str(self.pdf))
            self.assertIn(motivo, texto)
            self.assertEqual(self.operaciones(), [])
        for vista, intentos in (("Ultra", 10), ("Classic", 11)):
            curso["ultraStatus"] = vista
            self.assertIn("ID t1", await server.profesor_crear_tarea("docente", "A", intentos=intentos))
            self.assertEqual(json.loads(self.peticiones[-1].content)["grading"]["attemptsAllowed"], intentos)

    async def test_consulta_la_vista_si_falta_en_la_matricula(self):
        ruta = "/learn/api/public/v3/courses/docente"
        self.api["GET", ruta] = {"ultraStatus": "Ultra"}
        texto = await server.profesor_crear_tarea("docente", "A", intentos=11, archivo=str(self.pdf))
        self.assertIn("10 intentos", texto)
        self.assertEqual(self.operaciones(), [("GET", ruta)])
        self.assertEqual(self.peticiones[-1].url.params["fields"], "ultraStatus")

    async def test_tarea_programada_con_archivo_y_carpeta(self):
        resultado = await server.profesor_crear_tarea("docente", "Ensayo", carpeta="Temas",
                                                      visible_desde=f"{FUTURA:%d/%m/%Y %H:%M}", archivo=str(self.pdf))
        self.assertIn("programada", resultado)
        self.assertIn(fmt_date(UTC), resultado)
        self.assertEqual(self.operaciones(), [("GET", CONTENIDOS), ("POST", SUBIDAS), ("POST", CREAR)])
        datos = json.loads(self.peticiones[-1].content)
        self.assertEqual(datos["availability"], {"available": "Yes", "adaptiveRelease": {"start": UTC}})
        self.assertEqual(datos["parentId"], "p1")
        self.assertEqual(datos["fileUploadIds"], ["temporal"])
        self.assertEqual(datos["grading"], {"attemptsAllowed": 1})
        self.assertEqual(datos["score"], {"possible": 10})

    async def test_sin_permisos_o_fecha_pasada(self):
        resultado = await server.profesor_crear_tarea("docente", "A", fecha_entrega=FECHA, archivo=str(self.pdf))
        self.assertIn("futuras", resultado)
        self.assertIn("eres alumno", await server.profesor_crear_tarea("alumno", "A", archivo=str(self.pdf)))
        self.assertIn("eres alumno", await server.profesor_editar("alumno", "anuncio", "a1", titulo="A"))
        self.assertIn("eres alumno", await server.profesor_borrar("alumno", "contenido", "t1"))
        self.assertEqual(self.operaciones(), [])

    async def test_editar_solo_campos_dados(self):
        for tipo, ruta, campos, esperado in (
            ("anuncio", ANUNCIO, {"titulo": "Nuevo"}, {"title": "Nuevo"}),
            ("anuncio", ANUNCIO, {"visible_desde": UTC},
             {"availability": {"duration": {"type": "Restricted", "start": UTC}}}),
            ("contenido", CONTENIDOS + "/a1", {"texto": "A & B\nC"}, {"body": "<p>A &amp; B<br>C</p>"}),
            ("contenido", CONTENIDOS + "/a1", {"visible_desde": UTC},
             {"availability": {"adaptiveRelease": {"start": UTC}}}),
        ):
            self.api["PATCH", ruta] = {"id": "a1"}
            self.assertIn("actualizado", await server.profesor_editar("docente", tipo, "a1", **campos))
            self.assertEqual(self.operaciones()[-1], ("PATCH", ruta))
            self.assertEqual(json.loads(self.peticiones[-1].content), esperado)

    async def test_fecha_entrega_no_editable_y_sin_cambios_parciales(self):
        resultado = await server.profesor_editar("docente", "contenido", "t1", titulo="A", fecha_entrega=UTC)
        self.assertIn("no permite cambiar la fecha de entrega", resultado)
        self.assertIn("qué quieres cambiar", await server.profesor_editar("docente", "anuncio", "a1"))
        self.assertIn("ID válido", await server.profesor_borrar("docente", "contenido", "../otro"))
        self.assertEqual(self.operaciones(), [])

    async def test_borrar_consulta_el_titulo_y_admite_204(self):
        for tipo, ruta in (("anuncio", ANUNCIO), ("contenido", CONTENIDOS + "/a1")):
            self.api["GET", ruta] = {"id": "a1", "title": "Clase del lunes"}
            self.api["DELETE", ruta] = httpx.Response(204)
            resultado = await server.profesor_borrar("docente", tipo, "a1")
            self.assertIn("Clase del lunes", resultado)
            self.assertIn("borrado", resultado)
            self.assertEqual(self.operaciones()[-2:], [("GET", ruta), ("DELETE", ruta)])

    async def test_no_borra_si_falla_la_lectura(self):
        self.api["GET", ANUNCIO] = httpx.Response(404)
        self.assertIn("No se ha borrado", await server.profesor_borrar("docente", "anuncio", "a1"))
        self.assertEqual(self.operaciones(), [("GET", ANUNCIO)])

    async def test_ids_en_los_listados_del_profesor(self):
        for cid in ("docente", "alumno"):
            for coleccion in ("announcements", "contents"):
                self.api["GET", f"/learn/api/v1/courses/{cid}/{coleccion}"] = [{"id": "x123", "title": "A"}]
            for consultar in (server.ver_anuncios, server.ver_contenido_curso):
                self.assertEqual("ID x123" in await consultar(cid), cid == "docente")

    async def test_entrega_con_archivo(self):
        resultado = await server.entregar_tarea("alumno", "ENSAYO", str(self.pdf), "Respuesta", "Nota al profesor")
        for parte in ("Ensayo", self.pdf.name, fmt_date(FECHA), "i1", "no se puede retirar"):
            self.assertIn(parte, resultado)
        self.assertEqual(self.operaciones(), [("GET", COLUMNAS), ("POST", SUBIDAS), ("POST", INTENTOS),
                                              ("POST", ARCHIVOS), ("PATCH", INTENTOS + "/i1")])
        subida, crear, adjuntar, entregar = self.peticiones[-4:]
        self.assertIn(self.pdf.read_bytes(), subida.content)
        self.assertEqual(json.loads(crear.content), {"status": "InProgress", "studentSubmission": "Respuesta",
                                                     "studentComments": "Nota al profesor"})
        self.assertEqual(json.loads(adjuntar.content), {"name": self.pdf.name, "uploadId": "temporal"})
        self.assertEqual(json.loads(entregar.content), {"status": "NeedsGrading"})

    async def test_entrega_por_id_solo_texto(self):
        self.api["POST", INTENTOS] = {"id": "i1", "status": "NeedsGrading", "attemptDate": FECHA}
        resultado = await server.entregar_tarea("alumno", "c1", texto="Mi trabajo")
        self.assertIn(fmt_date(FECHA), resultado)
        self.assertEqual(self.operaciones(), [("GET", COLUMNAS), ("POST", INTENTOS)])
        self.assertEqual(json.loads(self.peticiones[-1].content),
                         {"status": "NeedsGrading", "studentSubmission": "Mi trabajo"})

    async def test_nombre_visible_de_original_y_respuesta_sin_id(self):
        self.api["GET", COLUMNAS][0]["displayName"] = "Práctica final"
        self.api["POST", INTENTOS] = {"status": "NeedsGrading"}
        resultado = await server.entregar_tarea("alumno", "PRÁCTICA FINAL", texto="Mi trabajo")
        self.assertIn("no devolvió el ID del intento", resultado)
        self.assertIn("borrador", resultado)
        self.assertEqual(self.operaciones(), [("GET", COLUMNAS), ("POST", INTENTOS)])

    async def test_entrega_rechazada_antes_de_escribir(self):
        self.assertIn("eres profesor", await server.entregar_tarea("docente", "c1", str(self.pdf)))
        self.assertIn("archivo o un texto", await server.entregar_tarea("alumno", "c1", comentario="Solo"))
        self.assertIn("No encuentro", await server.entregar_tarea("alumno", "manual", texto="A"))
        self.assertIn("No encuentro", await server.entregar_tarea("alumno", "Ens", texto="A"))
        self.pdf.write_bytes(b"MZ...")
        self.assertIn("ejecutables", await server.entregar_tarea("alumno", "c1", str(self.pdf)))
        self.api["GET", COLUMNAS].append({"id": "c2", "name": "ENSAYO", "grading": {"type": "Attempts"}})
        resultado = await server.entregar_tarea("alumno", "Ensayo", str(self.pdf))
        self.assertIn("ID", resultado)
        self.assertIn("c1, c2", resultado)
        self.assertTrue(all(r.method == "GET" for r in self.peticiones))

    async def test_blackboard_rechaza_el_intento(self):
        for codigo in (409, 400):
            self.api["POST", INTENTOS] = httpx.Response(codigo)
            resultado = await server.entregar_tarea("alumno", "c1", texto="Respuesta")
            for parte in (str(codigo), "intentos", "plazo"):
                self.assertIn(parte, resultado)

    async def test_fallo_tras_crear_no_reintenta(self):
        self.api["POST", ARCHIVOS] = httpx.Response(401)
        resultado = await server.entregar_tarea("alumno", "c1", str(self.pdf))
        self.assertIn("borrador", resultado)
        self.assertIn("i1", resultado)
        self.assertEqual(self.operaciones().count(("POST", INTENTOS)), 1)
        self.assertEqual(self.operaciones()[-1], ("POST", ARCHIVOS))

    async def test_un_borrador_no_es_una_entrega(self):
        self.api["PATCH", INTENTOS + "/i1"] = {"id": "i1", "status": "InProgress"}
        resultado = await server.entregar_tarea("alumno", "c1", str(self.pdf))
        self.assertIn("borrador", resultado)
        self.assertNotIn("no se puede retirar", resultado)

    async def test_ver_y_leer_foro(self):
        self.api["GET", MENSAJES] = [
            {"id": "m2", "parentId": "m1", "postDate": FECHA, "body": "<p>Sí &amp; más</p>"},
            {"id": "m1", "parentId": "tema", "createdDate": "2026-02-01T10:00:00Z", "body": "<p>¿Hoy?</p>",
             "givenName": "Ana", "familyName": "Ruiz"},
        ]
        lista = await server.ver_foros("alumno")
        for parte in ("Dudas", "f1", "Pregunta"):
            self.assertIn(parte, lista)
        resultado = await server.leer_foro("alumno", "DUDAS")
        self.assertLess(resultado.index("¿Hoy?"), resultado.index("Sí & más"))
        for parte in ("Ana Ruiz", "ID m1", "ID m2", "respuesta a m1", fmt_date(FECHA)):
            self.assertIn(parte, resultado)
        self.assertNotIn("<p>", resultado + lista)

    async def test_limite_foro_con_paginacion(self):
        self.api["GET", MENSAJES] = {
            "results": [{"id": f"m{i}", "createdDate": FECHA, "body": "Reciente"} for i in range(100)],
            "paging": {"nextPage": MENSAJES + "?offset=100"}}
        self.api["GET", MENSAJES + "?offset=100"] = [{"id": "viejo", "createdDate": "2020-01-01T10:00:00Z"}]
        resultado = await server.leer_foro("alumno", "f1")
        self.assertIn("100 más recientes", resultado)
        self.assertEqual(resultado.count("Reciente"), 100)
        self.assertNotIn("viejo", resultado)
        self.assertEqual(self.peticiones[-1].url.params["sort"], "createdDate(desc)")

    async def test_responder_foro_ambos_roles(self):
        for cid, padre in (("alumno", ""), ("docente", "m1")):
            self.api["GET", FOROS.replace("alumno", cid)] = self.api["GET", FOROS]
            ruta = MENSAJES.replace("alumno", cid) + ("/m1/replies" if padre else "")
            self.api["POST", ruta] = {"id": "nuevo", "status": "Published"}
            resultado = await server.responder_foro(cid, "f1", "<a>\n&", padre)
            self.assertIn("ID nuevo", resultado)
            self.assertEqual(self.operaciones()[-1], ("POST", ruta))
            self.assertEqual(json.loads(self.peticiones[-1].content),
                             {"body": "<p>&lt;a&gt;<br>&amp;</p>", "status": "Published"})

    async def test_foro_ambiguo_o_respuesta_invalida(self):
        self.api["GET", FOROS].append({"id": "otro", "title": "DUDAS"})
        self.assertIn("f1, otro", await server.responder_foro("alumno", "Dudas", "Pregunta"))
        self.assertIn("ID válido", await server.responder_foro("alumno", "f1", "Pregunta", "../otro"))
        self.assertIn("texto", await server.responder_foro("alumno", "f1", "   "))
        self.assertTrue(all(r.method == "GET" for r in self.peticiones))

    async def test_no_reenvia_patch_ni_delete(self):
        self.api["GET", ANUNCIO] = {"id": "a1", "title": "Clase del lunes"}
        for metodo in ("PATCH", "DELETE"):
            self.api[metodo, ANUNCIO] = httpx.Response(308, headers={"location": "https://otro.example/ruta"})
        self.assertIn("308", await server.profesor_editar("docente", "anuncio", "a1", titulo="Martes"))
        self.assertIn("308", await server.profesor_borrar("docente", "anuncio", "a1"))
        self.assertEqual(self.operaciones(), [("PATCH", ANUNCIO), ("GET", ANUNCIO), ("DELETE", ANUNCIO)])

    async def test_metodos_y_rutas_cerrados(self):
        for metodo, ruta in (("DELETE", SUBIDAS), ("DELETE", INTENTOS + "/i1"), ("POST", ANUNCIO),
                             ("PATCH", MENSAJES), ("PATCH", COLUMNAS + "/c1"), ("PUT", ANUNCIO),
                             ("DELETE", ANUNCIO + "?otro=1"), ("PATCH", BASE + ANUNCIO)):
            with self.subTest(metodo=metodo, ruta=ruta), self.assertRaises(ValueError):
                await self.c._write(metodo, ruta, session=self.c.cookies)
        self.assertFalse(self.peticiones)

    async def test_registro_y_descripciones(self):
        manifest = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
        tools = {t["name"]: t["description"] for t in manifest["tools"]}
        mcp = {t.name: t.description for t in await server.mcp.list_tools()}
        self.assertEqual(set(tools), set(mcp))
        for nombre in ("profesor_crear_tarea", "profesor_editar", "profesor_borrar", "entregar_tarea",
                       "responder_foro", "profesor_crear_anuncio", "profesor_subir_archivo"):
            for registro in (tools, mcp):
                self.assertIn("Úsalo solo cuando el usuario lo pida expresamente", registro[nombre])


if __name__ == "__main__":
    unittest.main()
