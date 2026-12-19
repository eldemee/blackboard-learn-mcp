"""Herramientas de profesor con una cuenta mixta y respuestas simuladas, sin red."""

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
os.environ.setdefault("BLACKBOARD_DATA_DIR", tempfile.mkdtemp(prefix="blackboard-pruebas-"))

import httpx

from blackboard_mcp import config, server
from blackboard_mcp.blackboard_client import BlackboardClient

CURSOS = "/learn/api/v1/users/me/memberships"
V1 = "/learn/api/public/v1/courses/docente"
COLUMNAS = "/learn/api/public/v2/courses/docente/gradebook/columns"
CALENDARIO = "/learn/api/public/v1/calendars/items"
PRIVADOS = {"userId": "_alumno_123", "name": "Alba Ejemplo", "userName": "alba123",
            "email": "alba@campus.example", "feedback": "comentario privado",
            "studentSubmission": "mi respuesta privada", "id": "_intento_456"}


def matricula(cid, rol):
    return {"courseRoleId": rol, "course": {"id": cid, "courseId": cid, "name": cid.title()}}


def actividad(nombre, fecha=None, puntos=10):
    return {"id": nombre, "name": nombre, "grading": {"type": "Attempts", "due": fecha},
            "score": {"possible": puntos}}


class Profesor(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.peticiones = []
        self.activas = self.maximo = 0
        self.api = {CURSOS: [matricula("docente", "Instructor"), matricula("estudio", "Student")]}

        async def responder(req):
            self.peticiones.append(req)
            self.activas += 1
            self.maximo = max(self.maximo, self.activas)
            await asyncio.sleep(0)
            self.activas -= 1
            ruta = req.url.path
            if "offset" in req.url.params:
                ruta += "?offset=" + req.url.params["offset"]
            datos = self.api[ruta]
            if isinstance(datos, int):
                return httpx.Response(datos, json=PRIVADOS)
            return httpx.Response(200, json={"results": datos} if isinstance(datos, list) else datos)

        with patch.object(config, "blackboard_url", return_value="https://campus.example"), \
                patch.object(BlackboardClient, "_reload_cookies_if_changed"):
            self.c = BlackboardClient()
        self.c._reload_cookies_if_changed = lambda: None
        self.c.cookies = {"sesion": "simulada"}
        self.c._client = httpx.AsyncClient(transport=httpx.MockTransport(responder))
        self.addAsyncCleanup(self.c.close)
        cliente = patch.object(server, "_client", self.c)
        cliente.start()
        self.addCleanup(cliente.stop)

    def tearDown(self):
        self.assertTrue(all(req.method == "GET" for req in self.peticiones))
        self.assertLessEqual(self.maximo, 6)

    def sin_datos_privados(self, texto):
        for dato in PRIVADOS.values():
            self.assertNotIn(dato, texto)

    async def test_roles_en_listar_cursos(self):
        profesores = ["Instructor", "TeachingAssistant", "CourseBuilder", "Grader"]
        alumnos = ["Student", "Observer", "Otro", None]
        self.api[CURSOS] = [matricula(str(i), rol) for i, rol in enumerate(profesores + alumnos)]
        cursos = json.loads(await server.listar_cursos())
        self.assertEqual([c["rol"] for c in cursos], ["profesor"] * 4 + ["alumno"] * 4)
        self.assertEqual(self.peticiones[0].url.params["expand"], "course")

    async def test_solo_profesores(self):
        for herramienta in (server.profesor_pendientes_de_corregir, server.profesor_revisar_curso,
                            server.profesor_resumen_notas, server.profesor_rubricas):
            with self.subTest(herramienta=herramienta.__name__):
                texto = await herramienta(" estudio ")
                self.assertIn("eres alumno", texto)
        self.assertEqual([r.url.path for r in self.peticiones], [CURSOS])

    async def test_tareas_resumen_y_notas_sin_falsas_vencidas(self):
        self.api[CALENDARIO] = [{"id": "p1", "calendarId": "docente", "type": "GradebookColumn",
                                 "title": "Ensayo", "end": "2020-03-01T10:00:00Z"}]
        self.api["/learn/api/v1/users/me"] = {"name": "Docente", "id": "yo"}
        for cid in ("docente", "estudio"):
            self.api[f"/learn/api/v1/courses/{cid}/announcements"] = []
        for texto in (await server.ver_tareas(), await server.resumen()):
            self.assertIn("Ensayo", texto)
            self.assertIn("(eres profesor)", texto)
            self.assertNotIn("sin entregar", texto)
        texto = await server.ver_notas("docente")
        self.assertIn("eres profesor", texto)
        self.assertIn("profesor_resumen_notas", texto)
        self.assertFalse(any("gradebook" in r.url.path for r in self.peticiones))

    async def test_cuenta_mixta_conserva_las_tareas_y_notas_propias(self):
        self.api[CALENDARIO] = [{"id": cid, "calendarId": cid, "type": "GradebookColumn",
                                 "title": titulo, "end": "2020-03-01T10:00:00Z"}
                                for cid, titulo in (("docente", "Ensayo"), ("estudio", "Informe"))]
        self.api["/learn/api/v1/users/me"] = {"id": "yo"}
        base = "/learn/api/public/v2/courses/estudio/gradebook"
        self.api[base + "/users/yo"] = [{"columnId": "test", "score": 8}]
        self.api[base + "/columns"] = [actividad("test")]
        texto = await server.ver_tareas()
        vencidas, pasadas = texto.split("### ✅ Ya pasadas")
        self.assertIn("Vencidas sin entregar", vencidas)
        self.assertIn("Informe", vencidas)
        self.assertNotIn("Ensayo", vencidas)
        self.assertIn("(eres profesor)", pasadas)
        notas = await server.ver_notas()
        self.assertIn("8 / 10", notas)
        self.assertIn("profesor_resumen_notas", notas)

    async def test_fallo_notas_propias_no_inventa_entregas_pendientes(self):
        self.api[CALENDARIO] = [{"id": "p1", "calendarId": "estudio", "type": "GradebookColumn",
                                 "title": "Ensayo", "end": "2020-03-01T10:00:00Z"}]
        self.api["/learn/api/v1/users/me"] = {"id": "yo"}
        for cid in ("docente", "estudio"):
            self.api[f"/learn/api/v1/courses/{cid}/announcements"] = []
        base = "/learn/api/public/v2/courses/estudio/gradebook"
        self.api[base + "/columns"] = [actividad("p1")]
        for codigo, motivo in ((403, "Blackboard no te deja ver"), (500, "Prueba más tarde")):
            self.api[base + "/users/yo"] = codigo
            for texto in (await server.ver_tareas(), await server.resumen(), await server.ver_notas("estudio")):
                self.assertIn("estado desconocido", texto)
                self.assertIn(motivo, texto)
                self.assertIn("tus notas", texto)
                self.assertNotIn("sin entregar", texto)
                self.sin_datos_privados(texto)
        self.api[base + "/users/yo"] = []
        self.assertIn("Vencidas sin entregar", await server.ver_tareas())

    async def test_matriculaciones_incompletas_no_se_guardan(self):
        cursos = self.api[CURSOS]
        self.api[CURSOS] = {"results": cursos[:1], "paging": {"nextPage": CURSOS + "?offset=1"}}
        self.api[CURSOS + "?offset=1"] = 403
        self.assertIn("Blackboard no te deja ver tus matriculaciones", await server.listar_cursos())
        self.api[CURSOS] = cursos
        self.assertEqual(len(json.loads(await server.listar_cursos())), 2)
        self.assertEqual(len(self.peticiones), 3)

    async def test_lectura_denegada_identifica_el_recurso(self):
        self.api[CALENDARIO] = self.api["/learn/api/v1/users/me"] = self.api[V1 + "/users"] = 403
        self.api["/learn/api/v1/courses/estudio/contents"] = 403
        self.api["/learn/api/v1/courses/estudio/announcements"] = 403
        for herramienta, args, recurso in (
            (server.ver_tareas, (), "calendario"), (server.mi_perfil, (), "perfil"),
            (server.ver_profesores, ("docente",), "profesores"), (server.ver_anuncios, ("estudio",), "anuncios"),
            (server.ver_contenido_curso, ("estudio",), "contenido"), (server.ver_enunciados, ("estudio",), "contenido"),
            (server.listar_descargables_curso, ("estudio",), "contenido"),
            (server.descargar_materiales_curso, ("estudio",), "contenido"),
        ):
            with self.subTest(herramienta=herramienta.__name__):
                texto = await herramienta(*args)
                self.assertIn("Blackboard no te deja ver", texto)
                self.assertIn(recurso, texto)
                self.assertNotIn("Errores: 0", texto)
                self.sin_datos_privados(texto)
        self.api[V1 + "/users"] = 404
        texto = await server.ver_profesores("docente")
        self.assertIn("No encuentro el curso", texto)
        self.assertIn("listar_cursos", texto)

    async def test_fallo_temporal_en_consultas_estrictas_y_parciales(self):
        self.api[V1 + "/discussions"] = self.api[V1 + "/rubrics"] = 500
        self.api[COLUMNAS] = [actividad("Test")]
        self.api[COLUMNAS + "/Test/attempts"] = self.api[COLUMNAS + "/Test/users"] = 500
        self.api[V1 + "/contents"] = 500
        for herramienta in (server.ver_foros, server.profesor_rubricas, server.profesor_revisar_curso,
                            server.profesor_pendientes_de_corregir, server.profesor_resumen_notas):
            texto = await herramienta("docente")
            self.assertIn("500", texto)
            self.assertIn("Prueba más tarde", texto)
            self.assertNotIn("permisos", texto)
            self.assertNotIn("Ultra", texto)
            self.sin_datos_privados(texto)

    async def test_parametros_invalidos_sin_consultas(self):
        for texto in (await server.ver_tareas(-1, 0), await server.ver_tareas(0, -1),
                      await server.ver_anuncios("docente", 0), await server.ver_anuncios(limite=-1)):
            self.assertIn("Indica", texto)
        self.assertEqual(self.peticiones, [])

    async def test_pendientes_orden_filtros_y_paginacion(self):
        self.api[CURSOS].append(matricula("otro", "Grader"))
        self.api[COLUMNAS] = [actividad("Final"), actividad("Inicio", "2026-03-10T12:00:00Z"),
                              {"name": "Manual", "grading": {"type": "Manual"}}]
        otras = COLUMNAS.replace("docente", "otro")
        self.api[otras] = [actividad("Mitad", "2026-04-10T12:00:00Z")]
        intento = {**PRIVADOS, "status": "NeedsGrading"}
        ruta = COLUMNAS + "/Inicio/attempts"
        self.api[ruta] = {"results": [intento], "paging": {"nextPage": ruta + "?offset=1"}}
        self.api[ruta + "?offset=1"] = [intento, {"status": "Completed"}]
        self.api[COLUMNAS + "/Final/attempts"] = []
        self.api[otras + "/Mitad/attempts"] = [intento]
        texto = await server.profesor_pendientes_de_corregir()
        self.sin_datos_privados(texto)
        self.assertLess(texto.index("Inicio: 2"), texto.index("Mitad: 1"))
        self.assertLess(texto.index("Mitad: 1"), texto.index("Final: 0"))
        self.assertIn("Total: 3", texto)
        self.assertNotIn("Manual", texto)
        for req in self.peticiones:
            if req.url.path.endswith("/attempts"):
                self.assertEqual(req.url.params["fields"], "status")
                self.assertEqual(req.url.params["attemptStatuses"], "NeedsGrading")
        self.assertIn("Total: 2", await server.profesor_pendientes_de_corregir("docente"))

    async def test_paralelismo_limitado(self):
        self.api[COLUMNAS] = [actividad(str(i)) for i in range(12)]
        for i in range(12):
            self.api[f"{COLUMNAS}/{i}/attempts"] = []
        self.assertIn("Total: 0", await server.profesor_pendientes_de_corregir())
        self.assertGreater(self.maximo, 1)

    async def test_notas_umbral_por_columna_y_privacidad(self):
        self.api[COLUMNAS] = [actividad("Grande"), actividad("Pequena")]
        self.api[COLUMNAS + "/Grande/users"] = [
            {**PRIVADOS, "displayGrade": {"score": n}, "score": 99} for n in (0, 3, 5, 6)
        ] + [{**PRIVADOS, "score": 7}, {**PRIVADOS, "status": "NeedsGrading"}]
        self.api[COLUMNAS + "/Pequena/users"] = [
            {**PRIVADOS, "score": n} for n in (81, 82, 83, 84)
        ] + [{"score": 85, "exempt": True}, {"score": 86, "corrupt": True}, {"score": None},
             {"score": 87, "status": "NeedsGrading"}]
        texto = await server.profesor_resumen_notas("docente")
        self.sin_datos_privados(texto)
        for dato in ("5 notas", "media 4.20", "mediana 5.00", "mínima 0", "máxima 7", "pendientes: 1"):
            self.assertIn(dato, texto)
        self.assertEqual(texto.split("Pequena**: ")[1],
                         "menos de 5 notas: no se muestra para proteger la privacidad")
        for req in self.peticiones:
            if req.url.path.endswith("/users"):
                self.assertEqual(set(req.url.params["fields"].split(",")),
                                 {"displayGrade", "score", "status", "exempt", "corrupt"})

    async def test_error_no_parece_un_cero_ni_filtra_datos(self):
        self.api[COLUMNAS] = [actividad("Test")]
        self.api[COLUMNAS + "/Test/attempts"] = 403
        texto = await server.profesor_pendientes_de_corregir()
        self.assertIn("permisos", texto)
        self.assertNotIn("Total", texto)
        self.sin_datos_privados(texto)

    async def test_sin_permiso_en_una_columna_no_se_pierde_el_resto(self):
        self.api[COLUMNAS] = [actividad("Test"), actividad("Examen")]
        self.api[COLUMNAS + "/Test/attempts"] = [{"status": "NeedsGrading"}]
        self.api[COLUMNAS + "/Examen/attempts"] = 403
        self.api[COLUMNAS + "/Test/users"] = [{"score": n} for n in range(6)]
        self.api[COLUMNAS + "/Examen/users"] = 403
        pendientes = await server.profesor_pendientes_de_corregir("docente")
        self.assertIn("Subtotal de las actividades consultadas: 1", pendientes)
        self.assertNotIn("Total:", pendientes)
        notas = await server.profesor_resumen_notas("docente")
        self.assertIn("6 notas", notas)
        self.assertIn("mediana 2.50", notas)
        for texto in (pendientes, notas):
            self.assertIn("permisos", texto)
            self.sin_datos_privados(texto)

    async def test_paginacion_no_abre_una_entrega(self):
        self.api[COLUMNAS] = [actividad("Test")]
        ruta = COLUMNAS + "/Test/attempts"
        self.api[ruta] = {"results": [{"status": "NeedsGrading"}],
                          "paging": {"nextPage": ruta + "/privada?offset=1"}}
        texto = await server.profesor_pendientes_de_corregir()
        self.assertEqual(self.peticiones[-1].url.path, ruta)
        self.assertNotIn("Total:", texto)

    async def test_revision(self):
        self.api[COLUMNAS] = [actividad("Ensayo", puntos=0), actividad("A", "2020-01-03T11:00:00Z"),
                              actividad("B", "2020-01-03T11:15:00Z"), {"name": "Suma", "grading": {"type": "Calculated"}}]
        self.api[V1 + "/contents"] = [
            {"title": "Carpeta", "availability": {"available": "No"}},
            {"title": "Texto", "availability": {"available": "PartiallyVisible"}},
            {"title": "Abierto", "availability": {"available": "Yes"}},
        ]
        for nombre, respuesta in (("Ensayo", []), ("A", [{"id": "r"}]), ("B", 403)):
            self.api[f"{V1}/gradebook/columns/{nombre}/rubrics/associations"] = respuesta
        texto = await server.profesor_revisar_curso("docente")
        for problema in ("Sin fecha límite\n- Ensayo", "Sin puntos\n- Ensayo", "ya pasadas\n- A",
                         "Contenido oculto a los alumnos\n- Carpeta", "Texto (solo se ve el título)",
                         "mismo día", "A, B", "sin rúbrica asociada\n- Ensayo", "comprobar la rúbrica\n- B",
                         "Blackboard no te deja ver las rúbricas asociadas"):
            self.assertIn(problema, texto)
        self.assertNotIn("Abierto", texto)
        self.assertNotIn("Suma", texto)
        self.sin_datos_privados(texto)

    async def test_rubricas_lista_y_detalle(self):
        self.api[V1 + "/rubrics"] = [{"title": "Informe", "id": "r1"}]
        self.api[V1 + "/rubrics/r1"] = {
            "title": "Informe", "rows": [{"id": "f", "header": "Claridad", "rowPoints": 4}],
            "columns": [{"id": "b", "header": "Bien", "position": 2}, {"id": "a", "header": "Mal", "position": 1}],
            "cells": [{"rowId": "f", "columnId": "a", "points": {"value": 0}},
                      {"rowId": "f", "columnId": "b", "points": {"value": 4}, "description": "<p>Texto claro</p>"}],
        }
        self.assertIn("Informe (r1)", await server.profesor_rubricas("docente"))
        for filtro in ("informe", "r1"):
            texto = await server.profesor_rubricas("docente", filtro)
            self.assertIn("Claridad", texto)
            self.assertLess(texto.index("Mal · 0 puntos"), texto.index("Bien · 4 puntos · Texto claro"))
            self.assertEqual(self.peticiones[-1].url.params["expand"], "rows,columns,cells")

    async def test_herramientas_en_mcp_y_manifest(self):
        manifest = json.loads((Path(__file__).resolve().parents[1] / "manifest.json").read_text(encoding="utf-8"))
        mcp = {t.name: t.description for t in await server.mcp.list_tools() if t.name.startswith("profesor_")}
        tools = {t["name"]: t["description"] for t in manifest["tools"] if t["name"].startswith("profesor_")}
        self.assertEqual(len(mcp), 9)
        self.assertEqual(set(mcp), set(tools))
        for descripcion in [*mcp.values(), *tools.values()]:
            self.assertTrue(descripcion.startswith("Solo para profesores:"))


if __name__ == "__main__":
    unittest.main()
