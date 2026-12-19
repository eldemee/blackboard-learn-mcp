"""Pruebas del instalador sin aplicaciones, perfiles ni conexiones reales."""

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
# Las pruebas usan su propia carpeta de datos, nunca la del usuario
os.environ.setdefault("BLACKBOARD_DATA_DIR", tempfile.mkdtemp(prefix="blackboard-pruebas-"))

from blackboard_mcp import config, instalador, server


class Instalador(unittest.TestCase):
    def setUp(self):
        pila = ExitStack()
        self.addCleanup(pila.close)
        self.home = Path(pila.enter_context(tempfile.TemporaryDirectory()))
        self.appdata = self.home / "Roaming"
        self.codex = self.home / "mi codex" / "config.toml"
        self.datos = self.home / "datos"
        self.cursor = self.home / ".cursor/mcp.json"
        self.gemini = self.home / ".gemini/settings.json"
        self.comando = str(self.home / "mis programas/blackboard-learn-mcp.exe")
        self.programas = {"blackboard-learn-mcp": self.comando}
        pila.enter_context(patch.dict(os.environ, {
            "HOME": str(self.home), "USERPROFILE": str(self.home), "APPDATA": str(self.appdata),
            "LOCALAPPDATA": str(self.home / "Local"),
            "CODEX_HOME": str(self.codex.parent), "BLACKBOARD_DATA_DIR": str(self.datos),
            "BLACKBOARD_URL": "",
        }))
        pila.enter_context(patch.object(Path, "home", return_value=self.home))
        pila.enter_context(patch.object(shutil, "which", side_effect=self.programas.get))
        self.ejecutar = pila.enter_context(patch.object(subprocess, "run"))
        self.ejecutar.return_value = subprocess.CompletedProcess([], 0, "", "")
        self.comprobar = pila.enter_context(patch.object(server, "_comprobar_direccion", AsyncMock(return_value="")))
        self.entrada = pila.enter_context(patch("builtins.input", side_effect=AssertionError("Pregunta inesperada")))
        pila.enter_context(patch.object(sys, "stdin", io.StringIO()))
        self.terminal = pila.enter_context(patch.object(sys.stdin, "isatty", return_value=False))
        pila.enter_context(patch.object(sys, "stderr", io.StringIO()))
        self.salida = pila.enter_context(redirect_stdout(io.StringIO()))

    def escribir(self, ruta, texto):
        ruta.parent.mkdir(parents=True, exist_ok=True)
        ruta.write_bytes(texto.encode("utf-8"))

    def leer(self, ruta):
        return json.loads(ruta.read_text(encoding="utf-8"))

    def test_json_nuevo_y_existente_con_copia_unica(self):
        self.cursor.parent.mkdir()
        original = '{"tema":"día","mcpServers":{"otro":{"command":"otro"}}}\r\n'
        self.escribir(self.gemini, original)
        self.assertEqual(instalador.instalar([]), 0)
        entrada = {"command": self.comando, "args": []}
        self.assertEqual(self.leer(self.cursor), {"mcpServers": {"blackboard": entrada}})
        esperado = json.loads(original)
        esperado["mcpServers"]["blackboard"] = entrada
        self.assertEqual(self.leer(self.gemini), esperado)
        self.assertIn("día", self.gemini.read_text(encoding="utf-8"))
        self.assertFalse(self.cursor.with_name("mcp.json.antes-blackboard-mcp.bak").exists())
        nuevo = str(self.home / "otro/blackboard-learn-mcp")
        self.assertEqual(instalador.instalar(["--comando", nuevo]), 0)
        self.assertIn("Ya estaba en Gemini CLI (actualizado)", self.salida.getvalue())
        self.assertEqual(self.leer(self.gemini)["mcpServers"]["blackboard"]["command"], nuevo)
        copia = self.gemini.with_name("settings.json.antes-blackboard-mcp.bak")
        self.assertEqual(copia.read_bytes(), original.encode("utf-8"))

    def test_comando_absoluto_sin_programa_en_path(self):
        self.cursor.parent.mkdir()
        self.programas.clear()
        with patch.object(sys, "argv", ["bin/blackboard-learn-mcp"]):
            self.assertEqual(instalador.instalar([]), 0)
        self.assertEqual(self.leer(self.cursor)["mcpServers"]["blackboard"]["command"],
                         str(Path("bin/blackboard-learn-mcp").absolute()))

    def test_ajeno_se_conserva_y_continua_con_las_demas(self):
        original = '{"mcpServers":{"blackboard":{"command":"otro","env":{"nombre":"blackboard-learn-mcp"}}}}'
        self.escribir(self.gemini, original)
        self.cursor.parent.mkdir()
        self.assertEqual(instalador.instalar([]), 1)
        self.assertIn("ya tienes otro conector llamado blackboard; no lo he tocado", self.salida.getvalue())
        self.assertEqual(self.gemini.read_bytes(), original.encode())
        self.assertEqual(list(self.gemini.parent.iterdir()), [self.gemini])
        self.assertTrue(self.cursor.exists())

    def test_comentarios_y_cadenas(self):
        enlace = 'https://campus.example/ab/*cd*/"//'
        self.escribir(self.cursor, '{// prueba\n"url":' + json.dumps(enlace) + ',/* una\nnota */"datos":2}')
        self.assertEqual(instalador.instalar([]), 0)
        self.assertEqual(self.leer(self.cursor)["url"], enlace)
        self.assertEqual(self.leer(self.cursor)["datos"], 2)

    def test_json_roto_no_se_toca(self):
        for texto in ('{"a":', "[]", '{"mcpServers":null}', '{"a":1/* nota */2}'):
            with self.subTest(texto=texto):
                self.escribir(self.gemini, texto)
                self.assertEqual(instalador.instalar([]), 1)
                self.assertIn("a mano", self.salida.getvalue())
                self.assertEqual(self.gemini.read_bytes(), texto.encode())
                self.assertEqual(list(self.gemini.parent.iterdir()), [self.gemini])

    def test_si_falla_el_reemplazo_conserva_el_original_y_limpia_el_temporal(self):
        self.escribir(self.cursor, '{"a": 1}')
        with patch.object(Path, "replace", side_effect=PermissionError):
            self.assertEqual(instalador.instalar([]), 1)
        self.assertEqual(self.cursor.read_bytes(), b'{"a": 1}')
        self.assertEqual({p.name for p in self.cursor.parent.iterdir()},
                         {"mcp.json", "mcp.json.antes-blackboard-mcp.bak"})

    def test_desinstalar_solo_quita_lo_nuestro(self):
        original = '{"mcpServers":{"blackboard":{"command":"otro"}}}'
        self.escribir(self.gemini, original)
        self.escribir(self.cursor, '{"mcpServers":{"otro":{},"blackboard":{"command":"python",'
                                   '"args":["blackboard-learn-mcp"]}},"tema":1}')
        self.escribir(self.datos / "session.json", "{}")
        self.assertEqual(instalador.desinstalar([]), 0)
        self.assertEqual(self.leer(self.cursor), {"mcpServers": {"otro": {}}, "tema": 1})
        self.assertEqual(self.gemini.read_bytes(), original.encode())
        self.assertTrue(self.datos.exists())
        self.assertEqual(instalador.desinstalar(["--borrar-datos"]), 0)
        self.assertFalse(self.datos.exists())
        self.assertTrue(self.salida.getvalue().strip().endswith("uv tool uninstall blackboard-learn-mcp"))

    def test_claude_desktop_y_vs_code(self):
        for sistema, base in (("win32", self.appdata), ("darwin", self.home / "Library/Application Support"),
                              ("linux", self.home / ".config")):
            with self.subTest(sistema=sistema), patch.object(sys, "platform", sistema):
                claude = base / "Claude/claude_desktop_config.json"
                claude.parent.mkdir(parents=True)
                code = base / "Code/User/mcp.json"
                self.escribir(code, '{"inputs":[{"id":"texto"}]}')
                self.assertEqual(instalador.instalar([]), 0)
                entrada = {"command": self.comando, "args": []}
                self.assertEqual(self.leer(claude), {"mcpServers": {"blackboard": entrada}})
                self.assertEqual(self.leer(code), {"inputs": [{"id": "texto"}],
                                                   "servers": {"blackboard": {**entrada, "type": "stdio"}}})

    def test_claude_desktop_de_la_microsoft_store(self):
        tienda = self.home / "Local/Claude-Data/claude_pzs8sxrjxfjjc/claude_desktop_config.json"
        self.escribir(tienda, '{"preferences":{"tema":"oscuro"}}')
        with patch.object(sys, "platform", "win32"):
            self.assertEqual(instalador.instalar([]), 0)
        self.assertEqual(self.leer(tienda), {"preferences": {"tema": "oscuro"},
                                             "mcpServers": {"blackboard": {"command": self.comando, "args": []}}})
        self.assertFalse((self.appdata / "Claude").exists())
        self.assertNotIn("Claude Desktop", self.salida.getvalue().split("No he encontrado")[-1])

    def test_copilot_windsurf_y_lm_studio(self):
        for carpeta in (".copilot", ".codeium/windsurf", ".lmstudio"):
            (self.home / carpeta).mkdir(parents=True)
        self.assertEqual(instalador.instalar([]), 0)
        entrada = {"command": self.comando, "args": []}
        for nombre in (".lmstudio/mcp.json", ".codeium/windsurf/mcp_config.json"):
            self.assertEqual(self.leer(self.home / nombre), {"mcpServers": {"blackboard": entrada}})
        copilot = self.leer(self.home / ".copilot/mcp-config.json")
        self.assertEqual(copilot["mcpServers"]["blackboard"], {**entrada, "type": "stdio", "tools": ["*"]})

    def test_codex_sustituye_y_quita_sin_alterar_lo_demas(self):
        principio = '# canción\r\n[mcp_servers.otro]\ncommand = "otro"\r\n'.encode()
        final = b'[perfil]\r\nvalor = 1'
        self.codex.parent.mkdir()
        self.codex.write_bytes(principio)
        self.assertEqual(instalador.instalar([]), 0)
        primera = self.codex.read_bytes()
        self.assertTrue(primera.startswith(principio + b"# >>> blackboard-mcp"))
        self.assertIn(json.dumps(self.comando, ensure_ascii=False).encode(), primera)
        self.assertEqual(instalador.instalar([]), 0)
        self.assertEqual(self.codex.read_bytes(), primera)
        self.codex.write_bytes(primera + final)
        nuevo = str(self.home / "otra carpeta/blackboard-learn-mcp")
        self.assertEqual(instalador.instalar(["--comando", nuevo]), 0)
        actual = self.codex.read_bytes()
        self.assertEqual(actual.count(b"[mcp_servers.blackboard]"), 1)
        self.assertIn(json.dumps(nuevo, ensure_ascii=False).encode(), actual)
        self.assertNotIn(json.dumps(self.comando, ensure_ascii=False).encode(), actual)
        self.assertEqual(instalador.desinstalar([]), 0)
        self.assertEqual(self.codex.read_bytes(), principio + final)

    def test_codex_sin_salto_final_y_sin_tomllib(self):
        self.escribir(self.codex, 'nombre = "prueba"')
        with patch.object(instalador, "tomllib", None):
            self.assertEqual(instalador.instalar([]), 0)
            self.assertEqual(instalador.desinstalar([]), 0)
        self.assertEqual(self.codex.read_bytes(), b'nombre = "prueba"')

    def test_codex_con_seccion_posterior_necesita_el_separador(self):
        self.escribir(self.codex, 'nombre = "prueba"')
        self.assertEqual(instalador.instalar([]), 0)
        self.codex.write_bytes(self.codex.read_bytes() + b'[perfil]\r\nvalor = 1')
        self.assertEqual(instalador.desinstalar([]), 0)
        self.assertEqual(self.codex.read_bytes(), b'nombre = "prueba"\n[perfil]\r\nvalor = 1')

    def test_codex_ajeno_incluso_si_parece_nuestro(self):
        original = '[mcp_servers."blackboard"]\ncommand = "blackboard-learn-mcp"\n'
        self.escribir(self.codex, original)
        for lector in (instalador.tomllib, None):
            with patch.object(instalador, "tomllib", lector):
                self.assertEqual(instalador.instalar([]), 1)
                self.assertEqual(instalador.desinstalar([]), 0)
                self.assertEqual(self.codex.read_bytes(), original.encode())

    def test_codex_se_detecta_por_programa(self):
        del os.environ["CODEX_HOME"]
        self.programas["codex"] = "codex"
        self.assertEqual(instalador.instalar([]), 0)
        self.assertTrue((self.home / ".codex/config.toml").is_file())

    def test_claude_code_alta_actualizacion_y_baja(self):
        claude = self.programas["claude"] = str(self.home / "mis programas/claude.cmd")
        consulta = [claude, "mcp", "get", "blackboard"]
        alta = [claude, "mcp", "add", "--scope", "user", "blackboard", "--", self.comando]
        baja = [claude, "mcp", "remove", "--scope", "user", "blackboard"]
        falta = subprocess.CompletedProcess([], 1, "", "No such server")
        existe = subprocess.CompletedProcess([], 0, "Args: blackboard-learn-mcp", "")
        ok = subprocess.CompletedProcess([], 0, "", "")
        self.ejecutar.side_effect = [falta, ok, existe, ok, ok, existe, ok]
        self.assertEqual(instalador.instalar([]), 0)
        self.assertEqual(instalador.instalar([]), 0)
        self.assertEqual(instalador.desinstalar([]), 0)
        llamadas = self.ejecutar.call_args_list
        self.assertEqual([llamada.args[0] for llamada in llamadas],
                         [consulta, alta, consulta, baja, alta, consulta, baja])
        self.assertFalse(any(llamada.kwargs.get("shell") for llamada in llamadas))

    def test_claude_code_ajeno(self):
        self.programas["claude"] = "claude.exe"
        self.ejecutar.return_value = subprocess.CompletedProcess([], 0, "Command: otro", "")
        self.assertEqual(instalador.instalar([]), 1)
        self.assertEqual(instalador.desinstalar([]), 0)
        self.assertEqual(self.ejecutar.call_count, 2)
        for llamada in self.ejecutar.call_args_list:
            self.assertEqual(llamada.args[0], ["claude.exe", "mcp", "get", "blackboard"])

    def test_claude_code_informa_si_falla_el_alta_tras_la_baja(self):
        self.programas["claude"] = "claude.exe"
        self.cursor.parent.mkdir()
        self.ejecutar.side_effect = [
            subprocess.CompletedProcess([], 0, "Command: blackboard-learn-mcp", ""),
            subprocess.CompletedProcess([], 0, "", ""),
            subprocess.CompletedProcess([], 1, "", "error"),
        ]
        self.assertEqual(instalador.instalar([]), 1)
        self.assertIn("Quitado de Claude Code", self.salida.getvalue())
        self.assertTrue(self.cursor.exists())

    def test_sin_ias_no_crea_nada(self):
        self.terminal.return_value = True
        self.assertEqual(instalador.instalar([]), 1)
        self.assertIn("Instala primero una IA", self.salida.getvalue())
        self.assertIn("vuelve a ejecutar el instalador", self.salida.getvalue())
        self.assertEqual(list(self.home.iterdir()), [])
        self.ejecutar.assert_not_called()

    def test_direccion_reintentos_e_inicio_de_sesion(self):
        self.cursor.parent.mkdir()
        self.terminal.return_value = True
        self.entrada.side_effect = ["incorrecta", "otra.example", "Campus.example/ultra", ""]
        self.comprobar.side_effect = ["No es Blackboard", ""]
        with patch.object(server, "_entorno_login", return_value={"PRUEBA": "1"}):
            self.assertEqual(instalador.instalar([]), 0)
        self.assertIn("No es Blackboard", self.salida.getvalue())
        self.comprobar.assert_awaited_with("https://campus.example")
        self.assertEqual(config.direccion_guardada(), "https://campus.example")
        self.ejecutar.assert_called_once_with([sys.executable, "-m", "blackboard_mcp.login"], env={"PRUEBA": "1"})

    def test_pregunta_en_que_ias_instalarlo(self):
        self.cursor.parent.mkdir()
        self.gemini.parent.mkdir()
        self.terminal.return_value = True
        self.entrada.side_effect = ["7", "2", ""]  # un número que no vale, luego la segunda IA, sin dirección
        self.assertEqual(instalador.instalar([]), 0)
        self.assertFalse(self.gemini.exists())
        self.assertTrue(self.cursor.exists())
        self.assertIn("No lo he añadido a Gemini CLI (no la has elegido)", self.salida.getvalue())
        self.assertIn("No lo entiendo", self.salida.getvalue())

    def test_intro_instala_en_todas(self):
        self.cursor.parent.mkdir()
        self.gemini.parent.mkdir()
        self.terminal.return_value = True
        self.entrada.side_effect = ["", ""]
        self.assertEqual(instalador.instalar([]), 0)
        self.assertTrue(self.gemini.exists() and self.cursor.exists())

    def test_sin_preguntas_comprueba_la_direccion_y_no_abre_sesion(self):
        self.cursor.parent.mkdir()
        self.terminal.return_value = True
        args = ["--sin-preguntas", "--direccion", "campus.example"]
        self.comprobar.side_effect = ["No es Blackboard", ""]
        self.assertEqual(instalador.instalar(args), 1)
        self.assertEqual(config.direccion_guardada(), "")
        self.assertEqual(instalador.instalar(args), 0)
        self.assertEqual(config.direccion_guardada(), "https://campus.example")
        self.assertEqual(instalador.desinstalar(["--sin-preguntas"]), 0)
        self.entrada.assert_not_called()
        self.ejecutar.assert_not_called()

    def test_con_direccion_guardada_solo_pregunta_por_la_sesion(self):
        self.cursor.parent.mkdir()
        self.terminal.return_value = True
        config.guardar_direccion("campus.example")
        self.entrada.side_effect = ["n"]
        self.assertEqual(instalador.instalar([]), 0)
        self.assertIn("¿Iniciar sesión", self.entrada.call_args.args[0])
        self.comprobar.assert_not_awaited()
        self.ejecutar.assert_not_called()

    def test_desinstalar_conserva_por_defecto_y_borra_al_confirmar(self):
        self.terminal.return_value = True
        config.guardar_direccion("campus.example")
        self.entrada.side_effect = ["", "sí"]
        self.assertEqual(instalador.desinstalar([]), 0)
        self.assertTrue(self.datos.exists())
        self.assertEqual(instalador.desinstalar([]), 0)
        self.assertFalse(self.datos.exists())


class OtroProyectoConElMismoNombre(unittest.TestCase):
    """Hay otros conectores llamados blackboard-mcp: el instalador no debe tomarlos por suyos."""

    def test_no_toca_otro_blackboard_mcp(self):
        with tempfile.TemporaryDirectory() as d:
            ruta = Path(d) / "mcp.json"
            original = '{"mcpServers": {"blackboard": {"command": "uv", "args": ["run", "--directory", "C:/x/blackboard-mcp", "server.py"]}}}'
            ruta.write_text(original, encoding="utf-8")
            with self.assertRaises(instalador.OtroConector):
                instalador._json(ruta, "C:/bin/blackboard-learn-mcp.exe")
            self.assertEqual(ruta.read_text(encoding="utf-8"), original)


if __name__ == "__main__":
    unittest.main()
