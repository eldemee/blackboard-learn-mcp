"""Publicaciones con sesión, cursos y archivos de prueba, sin red."""

import json
import os
import sys
import tempfile
import unittest
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from blackboard_mcp import config, profesor, server
from blackboard_mcp.blackboard_client import BlackboardClient, SessionExpired, _cookie_jar

BASE = "https://campus.example"
CURSOS = "/learn/api/v1/users/me/memberships"
SUBIDAS = "/learn/api/public/v1/uploads"
ANUNCIOS = "/learn/api/public/v1/courses/docente/announcements"
CONTENIDOS = "/learn/api/public/v1/courses/docente/contents"
ENLACE = BASE + "/ultra/courses/docente/outline"
FUTURA = datetime(datetime.now().year + 1, 7, 20, 9)
UTC = FUTURA.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


class Escritura(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        pila = ExitStack()
        self.addCleanup(pila.close)
        tmp = Path(pila.enter_context(tempfile.TemporaryDirectory()))
        self.home = tmp / "usuario"
        self.home.mkdir()
        self.pdf = self.home / "Tema 1.pdf"
        self.pdf.write_bytes(b"apuntes de prueba")
        pila.enter_context(patch.object(Path, "home", return_value=self.home))
        pila.enter_context(patch.dict(os.environ, {"BLACKBOARD_DATA_DIR": str(tmp), "BLACKBOARD_URL": BASE}))
        cookies = {"BbRouter": "id:abc,xsrf:token-123,expires:999"}
        config.session_file().write_text(json.dumps({"url": BASE, "cookies": cookies}), encoding="utf-8")
        self.c = BlackboardClient()
        self.c._client = httpx.AsyncClient(transport=httpx.MockTransport(self.responder), follow_redirects=True,
                                           cookies=_cookie_jar(self.c.host, self.c.cookies))
        self.addAsyncCleanup(self.c.close)
        pila.enter_context(patch.object(server, "_client", self.c))
        pila.enter_context(patch.object(server, "abrir_login", return_value=("Sesión caducada", False)))
        self.rol = "Instructor"
        self.posts = []
        self.error = None
        self.elementos = [
            {"id": "f1", "title": "Temas", "contentHandler": {"id": "resource/x-bb-folder"}},
            {"id": "doc", "title": "Temas", "contentHandler": {"id": "resource/x-bb-file"}},
        ]

    def responder(self, req):
        if req.method == "GET":
            if req.url.path == CURSOS:
                return httpx.Response(200, json={"results": [
                    {"courseRoleId": self.rol, "course": {"id": "docente"}},
                    {"courseRoleId": "Student", "course": {"id": "alumno"}},
                ]})
            self.assertEqual(req.url.path, CONTENIDOS)
            self.assertEqual(req.url.params["recursive"], "true")
            return httpx.Response(200, json={"results": self.elementos})
        self.posts.append(req)
        self.assertEqual(req.method, "POST")
        self.assertEqual(str(req.url), BASE + req.url.path)
        if self.error is not None:
            return self.error
        if req.url.path == SUBIDAS:
            return httpx.Response(201, json={"id": "temporal"},
                                  headers={"Set-Cookie": "BbRouter=xsrf:renovado; Path=/; Secure"})
        return httpx.Response(201, json={"id": "creado-123"})

    async def test_anuncio_publicado(self):
        resultado = await server.profesor_crear_anuncio(" docente ", "Aviso", "<hola> & tú\r\nSegunda línea")
        self.assertIn("Aviso", resultado)
        self.assertIn("creado-123", resultado)
        self.assertIn("ya publicado", resultado)
        self.assertIn(ENLACE, resultado)
        req, = self.posts
        self.assertEqual(req.url.path, ANUNCIOS)
        self.assertIn("BbRouter=", req.headers["cookie"])
        self.assertEqual(req.headers["X-Blackboard-XSRF"], "token-123")
        datos = json.loads(req.content)
        self.assertIs(datos["draft"], False)
        self.assertEqual(datos["title"], "Aviso")
        self.assertEqual(datos["body"], "<p>&lt;hola&gt; &amp; tú<br>Segunda línea</p>")
        self.assertEqual(datos["availability"]["duration"], {"type": "Permanent"})

    async def test_anuncio_inmediato_con_fin(self):
        resultado = await server.profesor_crear_anuncio("docente", "Aviso", "Texto", hasta=UTC)
        self.assertIn("ya publicado y visible hasta", resultado)
        datos = json.loads(self.posts[0].content)
        self.assertEqual(datos["availability"]["duration"], {"type": "Restricted", "end": UTC})
        self.assertIs(datos["draft"], False)

    async def test_anuncio_programado_hora_local_e_iso(self):
        fin = f"{FUTURA.year}-07-22T13:00:00+02:00"
        for inicio in (f"20/07/{FUTURA.year} 9:00", f"{FUTURA:%Y-%m-%d %H:%M}", UTC):
            with self.subTest(inicio=inicio):
                resultado = await server.profesor_crear_anuncio("docente", "Aviso", "Texto", inicio, fin)
                self.assertIn("programado", resultado)
                self.assertIn(f"{FUTURA:%d/%m/%Y %H:%M}", resultado)
                datos = json.loads(self.posts[-1].content)
                self.assertIs(datos["draft"], False)
                self.assertEqual(datos["availability"]["duration"], {
                    "type": "Restricted", "start": UTC, "end": f"{FUTURA.year}-07-22T11:00:00.000Z",
                })

    async def test_fechas_invalidas_sin_escrituras(self):
        for fecha in ("2020-01-01 09:00", "incorrecta", f"{FUTURA:%Y-%m-%d}"):
            self.assertIn("fecha", await server.profesor_crear_anuncio("docente", "Aviso", "Texto", fecha))
            self.assertIn("fecha", await server.profesor_subir_archivo("docente", str(self.pdf), visible_desde=fecha))
        self.assertIn("posterior", await server.profesor_crear_anuncio("docente", "Aviso", "Texto", UTC, UTC))
        self.assertEqual(self.posts, [])

    async def test_alumno_no_publica_ni_sube(self):
        self.assertIn("eres alumno", await server.profesor_crear_anuncio("alumno", "Aviso", "Texto"))
        self.assertIn("eres alumno", await server.profesor_subir_archivo("alumno", str(self.pdf)))
        self.rol = "Student"  # El rol de profesor guardado en caché ya no sirve.
        self.assertIn("eres alumno", await server.profesor_subir_archivo("docente", str(self.pdf)))
        self.assertEqual(self.posts, [])

    async def test_archivos_rechazados_antes_de_subir(self):
        for nombre, motivo in (("../fuera.pdf", "carpeta de usuario"), (".ssh/claves", "ocult"),
                               ("AppData/datos.txt", "AppData"), ("library/datos.txt", "Library"),
                               ("ejemplo.EXE", "ejecutables"), ("script.ps1", "scripts"), ("script.py", "scripts"),
                               ("sin_extension", "scripts"), ("grande.pdf", "100 MB")):
            with self.subTest(nombre=nombre):
                ruta = self.home / nombre
                ruta.parent.mkdir(parents=True, exist_ok=True)
                with ruta.open("wb") as archivo:
                    if nombre == "sin_extension":
                        archivo.write(b"#!/bin/sh\n")
                    if nombre == "grande.pdf":
                        archivo.truncate(100 * 1024 * 1024 + 1)
                self.assertIn(motivo, await server.profesor_subir_archivo("docente", str(ruta)))
        self.assertIn("normal", await server.profesor_subir_archivo("docente", str(self.home)))
        self.assertIn("no existe", await server.profesor_subir_archivo("docente", str(self.home / "ausente.pdf")))
        self.assertEqual(self.posts, [])

    async def test_archivo_visible_en_raiz_y_renovacion_xsrf(self):
        resultado = await server.profesor_subir_archivo("docente", str(self.pdf))
        for parte in ("creado-123", "visible", self.pdf.name, ENLACE):
            self.assertIn(parte, resultado)
        subida, contenido = self.posts
        self.assertEqual(subida.url.path, SUBIDAS)
        self.assertEqual(subida.headers["X-Blackboard-XSRF"], "token-123")
        self.assertTrue(subida.headers["content-type"].startswith("multipart/form-data"))
        self.assertIn(b'name="file"; filename="Tema 1.pdf"', subida.content)
        self.assertIn(self.pdf.read_bytes(), subida.content)
        self.assertEqual(contenido.url.path, CONTENIDOS)
        self.assertEqual(contenido.headers["X-Blackboard-XSRF"], "renovado")
        datos = json.loads(contenido.content)
        self.assertEqual(datos["title"], self.pdf.name)
        self.assertEqual(datos["availability"], {"available": "Yes"})
        self.assertEqual(datos["contentHandler"], {
            "id": "resource/x-bb-file", "file": {"uploadId": "temporal", "fileName": self.pdf.name,
                                                "mimeType": "application/pdf", "duplicateFileHandling": "Rename"},
        })

    async def test_archivo_programado_en_carpeta_por_titulo_o_id(self):
        for carpeta in ("Temas", "f1"):
            resultado = await server.profesor_subir_archivo("docente", str(self.pdf), "Apuntes", carpeta, UTC)
            self.assertIn("programado", resultado)
            self.assertIn(f"{FUTURA:%d/%m/%Y %H:%M}", resultado)
            self.assertEqual(self.posts[-1].url.path, CONTENIDOS + "/f1/children")
            datos = json.loads(self.posts[-1].content)
            self.assertEqual(datos["title"], "Apuntes")
            self.assertEqual(datos["availability"], {"available": "Yes", "adaptiveRelease": {"start": UTC}})

    async def test_carpeta_ambigua_inexistente_o_no_carpeta(self):
        self.elementos.append({"id": "f2", "title": "Temas", "contentHandler": "resource/x-bb-folder"})
        for carpeta in ("Temas", "Tema", "doc"):
            resultado = await server.profesor_subir_archivo("docente", str(self.pdf), carpeta=carpeta)
            self.assertIn("ID", resultado)
            if carpeta == "Temas":
                self.assertIn("f1, f2", resultado)
        self.assertEqual(self.posts, [])

    async def test_sin_token(self):
        self.c._client.cookies.clear()
        self.c._client.cookies.set("BbRouter", "id:abc")
        resultado = await server.profesor_crear_anuncio("docente", "Aviso", "Texto")
        self.assertIn("cierra sesión y vuelve a entrar", resultado)
        self.assertEqual(self.posts, [])

    async def test_errores_de_publicacion(self):
        self.error = httpx.Response(403)
        self.assertIn("Blackboard no te deja hacerlo en este curso: comprueba que eres profesor y que tu universidad "
                      "lo permite", await server.profesor_crear_anuncio("docente", "Aviso", "Texto"))
        self.error = httpx.Response(422)
        self.assertIn("422", await server.profesor_subir_archivo("docente", str(self.pdf)))
        self.assertEqual([r.url.path for r in self.posts], [ANUNCIOS, SUBIDAS])

    async def test_sesion_caducada(self):
        for respuesta in (httpx.Response(401), httpx.Response(302, headers={"location": "/webapps/login/"}),
                          httpx.Response(200, html="<html>Login</html>")):
            self.error = respuesta
            with self.assertRaises(SessionExpired):
                await profesor.crear_anuncio(self.c, "docente", "Aviso", "Texto")

    async def test_no_reenvia_post_ni_token(self):
        self.error = httpx.Response(307, headers={"location": "https://otro.example/copiar"})
        self.assertIn("307", await server.profesor_subir_archivo("docente", str(self.pdf)))
        self.assertEqual([r.url.path for r in self.posts], [SUBIDAS])

    async def test_post_limitado_a_creacion_en_el_mismo_origen_https(self):
        for ruta in ("https://otro.example" + SUBIDAS, "//otro.example" + SUBIDAS,
                     CONTENIDOS + "/existente", CONTENIDOS + "/../gradebook/columns",
                     "/learn/api/public/v1/courses/docente/gradebook/columns"):
            with self.subTest(ruta=ruta), self.assertRaises(ValueError):
                await self.c._write("POST", ruta, session=self.c.cookies, json={})
        for base in ("http://campus.example", "https://sub.campus.example", "https://campus.example:8443"):
            with patch.object(self.c, "base_url", base), self.assertRaises(ValueError):
                await self.c._write("POST", ANUNCIOS, session=self.c.cookies, json={})
        self.assertEqual(self.posts, [])

    async def test_cambio_de_sesion_entre_rol_y_post(self):
        async def cambiar_cuenta(*args):
            self.c.cookies = {"BbRouter": "xsrf:otra"}
            return CONTENIDOS + "/f1/children"

        with patch.object(profesor, "_destino", side_effect=cambiar_cuenta):
            resultado = await server.profesor_subir_archivo("docente", str(self.pdf), carpeta="Temas")
        self.assertIn("sesión ha cambiado", resultado)
        self.assertEqual(self.posts, [])


if __name__ == "__main__":
    unittest.main()
