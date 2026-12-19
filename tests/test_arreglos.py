"""Pruebas de los arreglos: la sesión no sale de Blackboard, las descargas no se pierden, etc."""

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
# Las pruebas usan su propia carpeta de datos, nunca la del usuario
os.environ.setdefault("BLACKBOARD_DATA_DIR", tempfile.mkdtemp(prefix="blackboard-pruebas-"))

import httpx

from blackboard_mcp import blackboard_client as bc
from blackboard_mcp import config, server
from blackboard_mcp.blackboard_client import BlackboardClient, BlackboardUnavailable, SessionExpired, load_cookies

BASE = "https://campus.example"


def cliente(responder, cookies=None):
    c = BlackboardClient.__new__(BlackboardClient)
    c.base_url = BASE
    c.host = "campus.example"
    c.cookies = {"BbRouter": "SECRETO"} if cookies is None else cookies
    c.avisos = []
    c._session_mtime = None
    c._user_id = None
    c._courses = None
    c._sem = asyncio.Semaphore(bc.PARALELO)
    c._reload_cookies_if_changed = lambda: None
    c._client = httpx.AsyncClient(transport=httpx.MockTransport(responder), follow_redirects=True,
                                  cookies=bc._cookie_jar(c.host, c.cookies))
    return c


def pdf(nombre, contenido, **extra):
    headers = {"content-type": "application/pdf"}
    if nombre:
        headers["content-disposition"] = f'attachment; filename="{nombre}"'
    headers.update(extra)
    return httpx.Response(200, content=contenido, headers=headers)


class Direccion(unittest.TestCase):
    def test_acepta_cualquier_forma(self):
        for escrito in ("ev.us.es", " https://EV.us.es/ultra/stream ", "ev.us.es/", '"ev.us.es"', "http://ev.us.es",
                        "«ev.us.es»", "“ev.us.es”", "ev.us.es,", "ev.us.es:443"):
            self.assertEqual(config.normalize_url(escrito), "https://ev.us.es", escrito)

    def test_rechaza_lo_que_no_es_una_direccion(self):
        for escrito in ("", "   ", "universidad", "mi campus", "ev_us.es", "ev.us.es extra"):
            with self.assertRaises(config.ConfigError, msg=escrito):
                config.normalize_url(escrito)


class Destino(unittest.TestCase):
    def test_vacia_va_a_descargas(self):
        self.assertEqual(config.carpeta_destino("", "Química"), (Path.home() / "Downloads" / "Química").resolve())

    def test_relativa_va_dentro_de_descargas(self):
        self.assertEqual(config.carpeta_destino("Apuntes/Tema 1"),
                         (Path.home() / "Downloads" / "Apuntes" / "Tema 1").resolve())

    def test_no_sale_de_la_carpeta_del_usuario(self):
        fuera = "C:\\Windows" if sys.platform == "win32" else "/etc"
        for mala in (fuera, "../../..", str(Path.home() / "AppData" / "Roaming"), str(Path.home() / ".ssh")):
            with self.assertRaises(ValueError, msg=mala):
                config.carpeta_destino(mala)


class Sesion(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.vistas = []

        def responder(req):
            self.vistas.append((str(req.url), req.headers.get("cookie")))
            if req.url.path == "/bbcswebdav/xid-redir":
                return httpx.Response(302, headers={"location": f"{BASE}/bbcswebdav/pid-9"})
            return pdf("x.pdf", b"PDF")
        self.c = cliente(responder)
        self.tmp = tempfile.TemporaryDirectory()

    async def asyncTearDown(self):
        await self.c.close()
        self.tmp.cleanup()

    async def test_no_lee_otras_webs(self):
        with self.assertRaises(ValueError):
            await self.c.download_file_as("https://otro-sitio.example/x.pdf", self.tmp.name)
        self.assertEqual(self.vistas, [])

    async def test_no_manda_la_sesion_sin_cifrar(self):
        with self.assertRaises(ValueError):
            await self.c.download_file_as("http://campus.example/bbcswebdav/xid-1", self.tmp.name)
        self.assertEqual(self.vistas, [])

    async def test_la_sesion_si_viaja_a_tu_blackboard(self):
        await self.c.download_file_as(f"{BASE}/bbcswebdav/xid-1", self.tmp.name)
        self.assertEqual(self.vistas[-1], (f"{BASE}/bbcswebdav/xid-1", "BbRouter=SECRETO"))

    async def test_redireccion_interna_conserva_la_sesion(self):
        await self.c.download_file_as(f"{BASE}/bbcswebdav/xid-redir", self.tmp.name)
        self.assertEqual(self.vistas[-1], (f"{BASE}/bbcswebdav/pid-9", "BbRouter=SECRETO"))

    async def test_enlace_relativo(self):
        await self.c.download_file_as("/bbcswebdav/xid-2", self.tmp.name)
        self.assertEqual(self.vistas[-1], (f"{BASE}/bbcswebdav/xid-2", "BbRouter=SECRETO"))

    async def test_sin_sesion_pide_iniciarla(self):
        self.c.cookies = {}
        with self.assertRaises(SessionExpired):
            await self.c.download_file_as(f"{BASE}/bbcswebdav/xid-1", self.tmp.name)

    def test_sesion_de_otra_direccion_no_vale(self):
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, {"BLACKBOARD_DATA_DIR": d}):
            Path(d, "session.json").write_text(json.dumps({"url": "https://otra.example", "cookies": {"a": "1"}}))
            self.assertEqual(load_cookies(BASE), {})
            Path(d, "session.json").write_text(json.dumps({"url": BASE, "cookies": {"a": "1"}}))
            self.assertEqual(load_cookies(BASE), {"a": "1"})


class SoloCaducaSiCaduca(unittest.IsolatedAsyncioTestCase):
    """La ventana para entrar solo se abre cuando de verdad falta la sesión."""

    async def test_adjunto_html_no_es_la_pagina_de_login(self):
        c = cliente(lambda req: httpx.Response(200, content=b"<html>practica</html>", headers={
            "content-type": "text/html", "content-disposition": 'attachment; filename="practica.html"'}))
        with tempfile.TemporaryDirectory() as d:
            ruta, _ = await c.download_file_as(f"{BASE}/bbcswebdav/xid-1", d)
            self.assertEqual(Path(ruta).name, "practica.html")
        await c.close()

    async def test_la_pagina_de_login_si_es_sesion_caducada(self):
        def responder(req):
            if "webapps/login" in req.url.path:
                return httpx.Response(200, content=b"<html>login</html>", headers={"content-type": "text/html"})
            return httpx.Response(302, headers={"location": f"{BASE}/webapps/login/?action=relogin"})
        c = cliente(responder)
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(SessionExpired):
                await c.download_file_as(f"{BASE}/webapps/blackboard/execute/content/file?x=1", d)
            self.assertEqual(list(Path(d).iterdir()), [])
        await c.close()

    async def test_blackboard_caido_no_abre_la_ventana(self):
        c = cliente(lambda req: httpx.Response(503, content=b"mantenimiento"))
        with self.assertRaises(BlackboardUnavailable):
            await c.user_id()
        await c.close()

    async def test_un_error_500_no_parece_una_lista_vacia(self):
        c = cliente(lambda req: httpx.Response(500))
        with self.assertRaisesRegex(BlackboardUnavailable, "500.*Prueba más tarde"):
            await c._results("/learn/api/x", "los datos")
        await c.close()


class Descargas(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        def responder(req):
            etag = f'"{req.url.path}"'
            if req.headers.get("If-None-Match") == etag:
                return httpx.Response(304)
            return pdf("enunciado.pdf", req.url.path.encode(), etag=etag)

        self.c = cliente(responder)
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        cache = patch.object(config, "cache_dir", return_value=self.d / "cache")
        cache.start()
        self.addCleanup(cache.stop)

    async def asyncTearDown(self):
        await self.c.close()
        self.tmp.cleanup()

    def entrada(self, ruta, n):
        return {"name": "enunciado.pdf", "url": f"{BASE}/bbcswebdav/p{n}", "content_path": ruta}

    async def test_mismo_nombre_no_se_pierde(self):
        entradas = [
            self.entrada(["Prácticas", "P1", "Enunciado"], 1),
            self.entrada(["Prácticas", "P2", "Enunciado"], 2),
            self.entrada(["Prácticas", "P2", "Otro documento"], 3),
            {"name": "web", "url": "https://youtube.example/v", "content_path": ["Vídeo"]},
        ]
        r = await self.c._download_entries(entradas, self.d)
        en_disco = sorted(f"{p.relative_to(self.d).as_posix()}={p.read_text()}" for p in self.d.rglob("*.pdf"))
        self.assertEqual(en_disco, [
            "Prácticas/P1/enunciado.pdf=/bbcswebdav/p1",
            "Prácticas/P2/enunciado (2).pdf=/bbcswebdav/p3",
            "Prácticas/P2/enunciado.pdf=/bbcswebdav/p2",
        ])
        self.assertEqual(len(r["downloaded"]), 3)
        self.assertEqual(len(r["skipped_links"]), 1)

        # Repetir la descarga no duplica nada
        r2 = await self.c._download_entries(entradas, self.d)
        self.assertEqual(len(list(self.d.rglob("*.pdf"))), 3)
        self.assertEqual([f["ya_estaba"] for f in r2["downloaded"]], [True] * 3)
        self.assertEqual([f["saved_path"] for f in r2["downloaded"]], [f["saved_path"] for f in r["downloaded"]])
        self.assertEqual(list(self.d.rglob("*.part")), [])

    async def test_lectura_condicional_y_cambio_del_mismo_tamano(self):
        fecha = "Fri, 18 Dec 2026 10:00:00 GMT"
        peticiones = []
        respuestas = iter([
            httpx.Response(200, content=b"uno", headers={"Last-Modified": fecha}),
            httpx.Response(304),
            httpx.Response(200, content=b"dos", headers={"ETag": '"2"', "Last-Modified": fecha}),
            httpx.Response(200, content=b"tres"),
            httpx.Response(200, content=b"otro"),
        ])

        def responder(req):
            peticiones.append(req.headers)
            return next(respuestas)

        c = cliente(responder)
        self.addAsyncCleanup(c.close)
        for texto in ("uno", "uno", "dos", "tres", "otro"):
            _, datos = await c.read_file("/guia.txt")
            self.assertEqual(datos["paginas"], [(1, texto)])
        self.assertEqual(peticiones[1]["If-Modified-Since"], fecha)
        self.assertEqual(peticiones[2]["If-Modified-Since"], fecha)
        self.assertEqual(peticiones[3]["If-None-Match"], '"2"')
        self.assertEqual(peticiones[3]["If-Modified-Since"], fecha)
        self.assertNotIn("If-Modified-Since", peticiones[4])
        self.assertNotIn("If-None-Match", peticiones[4])

    async def test_copia_modificada_o_borrada_se_descarga_de_nuevo(self):
        url = "/apuntes"
        ruta, _ = await self.c.download_file_as(url, self.d)
        ruta.write_bytes(b"copia modificada")
        for _ in range(2):
            self.assertEqual(await self.c.download_file_as(url, self.d), (ruta, False))
            self.assertEqual(ruta.read_text(), url)
            ruta.unlink()

    async def test_pagina_fuera_de_archivo_de_una_unidad(self):
        c = cliente(lambda req: httpx.Response(200, content=b"Primera pagina"))
        self.addAsyncCleanup(c.close)
        with patch.object(server, "_client", c):
            for ext in (".txt", ".csv", ".docx"):
                texto = await server.leer_archivo("/guia" + ext, pagina_inicio=2)
                self.assertIn("No hay", texto)
                self.assertIn("página 2 queda fuera de rango", texto)
                self.assertNotIn("Primera pagina", texto)
            self.assertIn("a partir de 1", await server.leer_archivo("/guia.txt", pagina_inicio=0))

    async def test_indice_en_espanol(self):
        indice = self.d / "download_index.md"
        bc._write_download_index(indice, [{"saved_path": "tema.pptx", "name": "tema.pptx"}],
                                 [{"name": "web"}], [{"name": "otro", "error": "fallo"}])
        texto = indice.read_text(encoding="utf-8")
        for parte in ("Descargas de Blackboard", "Archivos descargados", "Tipo: diapositivas", "Origen:",
                      "Nombre original:", "Enlaces sin descarga automática", "Errores de descarga"):
            self.assertIn(parte, texto)
        bc._write_download_index(indice, [], [])
        self.assertIn("No se ha descargado ningún archivo", indice.read_text(encoding="utf-8"))

    async def test_version_nueva_se_vuelve_a_bajar(self):
        (self.d / "enunciado.pdf").write_text("viejo")
        ruta, ya_estaba = await self.c.download_file_as(f"{BASE}/bbcswebdav/nuevo-largo", self.d)
        self.assertFalse(ya_estaba)
        self.assertEqual(Path(ruta).read_text(), "/bbcswebdav/nuevo-largo")

    async def test_descarga_suelta_no_devuelve_otro_archivo(self):
        primero = await self.c.download_file(f"{BASE}/bbcswebdav/a", str(self.d))
        segundo = await self.c.download_file(f"{BASE}/bbcswebdav/b", str(self.d))
        self.assertNotEqual(primero, segundo)
        self.assertEqual(Path(segundo).read_text(), "/bbcswebdav/b")


class Nombres(unittest.TestCase):
    def test_sin_nombre_usa_el_del_enlace(self):
        nombre = bc._filename_from_response({"content-type": "application/pdf"}, f"{BASE}/bbcswebdav/apuntes.pdf", "archivo")
        self.assertEqual(nombre, "apuntes.pdf")

    def test_sin_extension_la_deduce(self):
        nombre = bc._filename_from_response({"content-type": "application/pdf"}, f"{BASE}/bbcswebdav/xid-1", "archivo")
        self.assertEqual(nombre, "archivo.pdf")

    def test_recorta_sin_perder_la_extension(self):
        nombre = bc._safe_filename("a" * 200 + ".pdf")
        self.assertTrue(nombre.endswith(".pdf"))
        self.assertLessEqual(len(nombre), 120)


class SinVideosNiProgramas(unittest.IsolatedAsyncioTestCase):
    async def test_no_descarga_videos_ni_audios(self):
        for tipo, nombre in (("video/mp4", "x"), ("application/octet-stream", "clase 3.mp4"), ("audio/mpeg", "x")):
            c = cliente(lambda req: httpx.Response(200, content=b"x", headers={
                "content-type": tipo, "content-disposition": f'attachment; filename="{nombre}"'}))
            with tempfile.TemporaryDirectory() as d:
                with self.assertRaises(ValueError, msg=nombre):
                    await c.download_file(f"{BASE}/bbcswebdav/clase", d)
                self.assertEqual(list(Path(d).iterdir()), [])
            await c.close()

    async def test_no_descarga_programas(self):
        c = cliente(lambda req: httpx.Response(200, content=b"@echo off", headers={
            "content-type": "application/octet-stream", "content-disposition": 'attachment; filename="x.bat"'}))
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ValueError):
                await c.download_file(f"{BASE}/bbcswebdav/x", d)
        await c.close()

    async def test_la_lista_no_incluye_videos_pero_si_documentos(self):
        c = cliente(lambda req: None)
        c.get_course_content_tree = AsyncMock(return_value=[
            {"id": "1", "title": "Apuntes y vídeo", "path": ["Apuntes y vídeo"], "attachments": [
                {"name": "tema1.pdf", "url": f"{BASE}/bbcswebdav/1", "mime_type": "application/pdf"},
                {"name": "clase.mp4", "url": f"{BASE}/bbcswebdav/2", "mime_type": "video/mp4"},
                {"name": "Grabación sesión 3.zip", "url": f"{BASE}/bbcswebdav/3", "mime_type": ""},
                {"name": "Historia de los videojuegos.pdf", "url": f"{BASE}/bbcswebdav/4", "mime_type": ""},
                {"name": "Zoom-in del tema 2.pptx", "url": f"{BASE}/bbcswebdav/5", "mime_type": ""},
            ]},
        ])
        nombres = [e["name"] for e in await c.get_course_downloadables("_1_1")]
        self.assertEqual(nombres, ["tema1.pdf", "Historia de los videojuegos.pdf", "Zoom-in del tema 2.pptx"])
        await c.close()


class Cursos(unittest.TestCase):
    def curso(self, codigo, creado):
        return {"id": codigo, "_creado": creado}

    def test_curso_academico(self):
        cursos = [self.curso("202526-Historia", "2025-09-01T00:00:00Z"), self.curso("202627-Química", "2026-09-01T00:00:00Z")]
        self.assertEqual([c["id"] for c in bc._current_courses(cursos)], ["202627-Química"])

    def test_periodos_tipo_banner_no_se_confunden(self):
        reciente = "2026-09-01T00:00:00Z"
        cursos = [self.curso("202610-ECON-101", reciente), self.curso("202620-ECON-102", reciente)]
        with patch.object(bc, "datetime", wraps=bc.datetime) as dt:
            dt.now.return_value = bc.datetime(2026, 12, 19, tzinfo=bc.timezone.utc)
            self.assertEqual(len(bc._current_courses(cursos)), 2)


class Paginas(unittest.IsolatedAsyncioTestCase):
    async def test_sigue_las_paginas(self):
        c = BlackboardClient.__new__(BlackboardClient)
        c.base_url, c.host = BASE, "campus.example"
        c._get_json = AsyncMock(side_effect=[
            {"results": [1, 2], "paging": {"nextPage": "/learn/api/x?offset=2"}},
            {"results": [3]},
        ])
        self.assertEqual(await c._results("/learn/api/x", "los datos"), [1, 2, 3])
        c._get_json.assert_awaited_with("/learn/api/x?offset=2", "los datos")


class Tareas(unittest.TestCase):
    def test_entrega_vencida_sin_estado_sale_como_vencida(self):
        self.assertEqual(bc._grade_status({"status": "InProgress"}, True), "sin entregar")
        tareas = [{"asignatura": "Química", "titulo": "Práctica", "fecha": "2020-01-01T00:00:00Z", "tipo": "",
                   "entrega": True, "estado": "sin entregar", "internal_id": "_1_1"}]
        self.assertIn("Vencidas sin entregar", server._fmt_tasks(tareas))


class InicioDeSesion(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        server._login, server._login_ok = None, 0.0

    async def test_sesion_caducada_abre_la_ventana(self):
        falso = AsyncMock()
        falso.get_tasks.side_effect = SessionExpired()
        with patch.object(server, "get_client", return_value=falso), \
                patch.object(server, "abrir_login", AsyncMock(return_value=("ventana abierta", False))) as abrir:
            self.assertEqual(await server.ver_tareas(), "ventana abierta")
        abrir.assert_awaited_once()

    async def test_si_entra_solo_repite_la_consulta(self):
        falso = AsyncMock()
        falso.get_tasks.side_effect = [SessionExpired(), []]
        with patch.object(server, "get_client", return_value=falso), \
                patch.object(server, "abrir_login", AsyncMock(return_value=("", True))):
            self.assertIn("No hay entregas", await server.ver_tareas())

    async def test_dos_consultas_a_la_vez_abren_una_sola_ventana(self):
        proceso = MagicMock()
        proceso.poll.return_value = None
        with tempfile.TemporaryDirectory() as d, \
                patch.dict(os.environ, {"BLACKBOARD_DATA_DIR": d, "BLACKBOARD_URL": "campus.example"}), \
                patch.object(server, "_comprobar_direccion", AsyncMock(return_value="")), \
                patch.object(server.subprocess, "Popen", return_value=proceso) as popen, \
                patch.object(server, "_ESPERA_RAPIDA", 0):
            await asyncio.gather(server.abrir_login(), server.abrir_login())
        self.assertEqual(popen.call_count, 1)

    async def test_no_abre_ventanas_en_bucle(self):
        server._login_ok = __import__("time").time()
        with patch.dict(os.environ, {"BLACKBOARD_URL": "campus.example"}):
            mensaje, lista = await server.abrir_login()
        self.assertFalse(lista)
        self.assertIn("no acepta la sesión", mensaje)

    async def test_direccion_que_no_es_blackboard_no_abre_ventana(self):
        def responder(req):
            return httpx.Response(200, content=b"<html>dominio aparcado</html>", headers={"content-type": "text/html"})
        real = httpx.AsyncClient
        with patch.object(server.httpx, "AsyncClient",
                          lambda **kw: real(transport=httpx.MockTransport(responder), **kw)):
            problema = await server._comprobar_direccion("https://campus.example")
        self.assertIn("no parece un Blackboard", problema)

    async def test_error_de_version_no_guarda_ni_abre_ventana(self):
        real = httpx.AsyncClient
        transporte = httpx.MockTransport(lambda req: httpx.Response(codigo))
        with patch.object(server.httpx, "AsyncClient", lambda **kw: real(transport=transporte, **kw)), \
                patch.object(config, "blackboard_url", return_value=BASE), \
                patch.object(config, "guardar_direccion") as guardar, patch.object(server.subprocess, "Popen") as abrir:
            for codigo, motivo in ((403, "Blackboard no te deja ver la versión"), (500, "Blackboard no responde ahora")):
                for texto in (await server.configurar_blackboard(BASE), await server.iniciar_sesion()):
                    self.assertIn(motivo, texto)
                    if codigo == 500:
                        self.assertIn("Prueba más tarde", texto)
                        self.assertNotIn("no parece", texto)
            guardar.assert_not_called()
            abrir.assert_not_called()

    async def test_falta_la_direccion(self):
        with patch.dict(os.environ, {"BLACKBOARD_URL": ""}), patch.object(server, "_client", None):
            out = await server.ver_tareas()
        self.assertIn("Falta la dirección", out)


if __name__ == "__main__":
    unittest.main()


class ArbolDelCurso(unittest.IsolatedAsyncioTestCase):
    """Un elemento que no admite «children» (400) no puede dejar el curso entero sin contenido."""

    async def _arbol(self, codigo_hijo):
        def responder(request):
            ruta = request.url.path
            if ruta.endswith("/contents"):
                return httpx.Response(200, json={"results": [
                    {"id": "_1_1", "title": "Tema 1", "contentHandler": {"id": "resource/x-bb-folder"}},
                    {"id": "_2_1", "title": "Guía", "contentHandler": {"id": "resource/x-bb-document"}},
                ]})
            if ruta.endswith("/_1_1/children"):
                return httpx.Response(200, json={"results": [
                    {"id": "_3_1", "title": "Apuntes", "contentHandler": {"id": "resource/x-bb-file"}},
                ]})
            if ruta.endswith("/_2_1/children"):
                return httpx.Response(codigo_hijo, json={})
            return httpx.Response(404, json={})

        c = cliente(responder)
        try:
            arbol = await c.get_course_content_tree("_9_1")
        finally:
            await c._client.aclose()
        return [r["title"] for r in arbol], c.avisos

    async def test_un_400_en_un_elemento_no_tumba_el_curso(self):
        titulos, avisos = await self._arbol(400)
        self.assertEqual(titulos, ["Tema 1", "Apuntes", "Guía"])
        self.assertEqual(avisos, [])

    async def test_un_403_en_una_carpeta_avisa_y_sigue(self):
        titulos, avisos = await self._arbol(403)
        self.assertEqual(titulos, ["Tema 1", "Apuntes", "Guía"])
        self.assertTrue(any("Guía" in a and "resto del curso" in a for a in avisos), avisos)


class NavegadorDeInicioDeSesion(unittest.TestCase):
    def test_edge_sin_aviso_de_no_sandbox(self):
        from blackboard_mcp.login import _OPCIONES
        self.assertIs(_OPCIONES.get("chromium_sandbox"), True)
