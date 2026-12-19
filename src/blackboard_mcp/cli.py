"""Órdenes del programa `blackboard-learn-mcp`.

    blackboard-learn-mcp        servidor MCP (lo arrancan las IAs; no hace falta usarlo a mano)
    blackboard-learn-mcp instalar     añade el conector a las IAs de este ordenador
    blackboard-learn-mcp desinstalar  lo quita de esas IAs
    blackboard-learn-mcp entrar       abre la ventana para iniciar sesión en Blackboard
"""

import sys

from . import __version__


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    orden = args[0].lower() if args else ""
    if orden in ("", "servidor", "serve"):
        from .server import main as servidor
        servidor()
    elif orden in ("instalar", "install"):
        from .instalador import instalar
        sys.exit(instalar(args[1:]))
    elif orden in ("desinstalar", "uninstall"):
        from .instalador import desinstalar
        sys.exit(desinstalar(args[1:]))
    elif orden in ("entrar", "login"):
        import asyncio
        from .login import main as entrar
        sys.exit(asyncio.run(entrar()))
    elif orden in ("--version", "-v", "version"):
        print(f"blackboard-learn-mcp {__version__}")
    else:
        print(__doc__)
        sys.exit(2)
