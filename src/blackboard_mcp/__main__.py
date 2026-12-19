"""Punto de entrada: `python -m blackboard_mcp` o `python src/blackboard_mcp/__main__.py`."""

import sys
from pathlib import Path

if not __package__:
    # Ejecutado como archivo (extensión de Claude Desktop): el paquete está en la carpeta de arriba
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from blackboard_mcp.cli import main

main()
