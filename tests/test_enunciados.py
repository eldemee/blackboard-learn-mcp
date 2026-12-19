import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
# Las pruebas usan su propia carpeta de datos, nunca la del usuario
os.environ.setdefault("BLACKBOARD_DATA_DIR", tempfile.mkdtemp(prefix="blackboard-pruebas-"))

from blackboard_mcp import server
from blackboard_mcp.blackboard_client import BlackboardClient


class Enunciados(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = BlackboardClient.__new__(BlackboardClient)
        self.client.base_url = "https://campus.example"
        self.client._course = AsyncMock(return_value={"asignatura": "Química"})
        self.client._results = AsyncMock()
        self.handler = "resource/x-bb-asmt-test-link"

    async def test_porfolio_sin_abrir_intentos(self):
        markup = '<p>Oferta &amp; demanda</p><p>Explica el cambio.</p>'
        assessment = {"instructions": {"rawText": markup, "fileLocation": "privado"},
                      "description": {"rawText": markup}}
        self.client._results.return_value = [
            {"id": "1", "title": "Actividad 5", "contentHandler": self.handler,
             "contentDetail": {self.handler: {"test": {"assessment": assessment}}}},
            {"id": "2", "title": "Actividad 4", "contentHandler": self.handler},
        ]
        with patch.object(server, "get_client", return_value=self.client):
            output = await server.ver_enunciados("_1_1", "actividad 5")
        self.client._results.assert_awaited_once_with(
            "/learn/api/v1/courses/_1_1/contents?limit=100&expand=children", "el contenido del curso")
        self.assertEqual(output.count("Oferta & demanda"), 1)
        self.assertIn("Explica el cambio.", output)
        self.assertNotIn("privado", output)
        self.assertNotIn("Actividad 4", output)

    async def test_actividad_sin_texto_y_documento(self):
        self.client._results.return_value = [
            {"id": "1", "title": "Test", "contentHandler": self.handler},
            {"id": "2", "title": "Doc", "contentHandler": "resource/x-bb-file",
             "body": {"rawText": "Otro texto"}},
        ]
        tree = await self.client.get_course_content_tree("_1_1")
        self.assertEqual(tree[0]["enunciado"], "")
        self.assertNotIn("enunciado", tree[1])
        self.assertIn("Sin texto", server._fmt_content("Química", tree))

    async def test_instrucciones_en_carpeta_con_adjunto(self):
        self.client._results.side_effect = [
            [{"id": "1", "title": "Grupo", "contentHandler": "resource/x-bb-folder"}],
            [{"id": "2", "title": "Trabajo", "contentHandler": {"id": "resource/x-bb-assignment"},
              "body": {"displayText": '<p>Lee el <a href="https://campus.example/a.pdf">caso</a></p>'},
              "description": "Responde en grupo."}],
        ]
        tree = await self.client.get_course_content_tree("_1_1")
        self.assertEqual(tree[1]["enunciado"], "Lee el caso\n\nResponde en grupo.")
        self.assertEqual(len(tree[1]["attachments"]), 1)
        self.assertEqual(tree[1]["path"], ["Grupo", "Trabajo"])
