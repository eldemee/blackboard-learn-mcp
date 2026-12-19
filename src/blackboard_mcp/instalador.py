"""Añade o quita Blackboard en las aplicaciones que ya tiene el usuario."""

import asyncio
import getopt
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

try:
    import tomllib
except ImportError:  # Python 3.10
    tomllib = None

from . import config, server


class Problema(Exception):
    """Un aviso que se puede mostrar directamente al usuario."""


class OtroConector(Problema):
    def __init__(self):
        super().__init__("ya tienes otro conector llamado blackboard; no lo he tocado")


def _nuestro(texto):
    # Solo el nombre de este programa: otros proyectos se llaman blackboard-mcp y no hay que tocarlos
    return isinstance(texto, str) and ("blackboard-learn-mcp" in texto.lower() or "blackboard_learn_mcp" in texto.lower())


def _copia(ruta):
    return ruta.with_name(ruta.name + ".antes-blackboard-mcp.bak")


def _escribir(ruta, contenido):
    if ruta.exists():
        copia = _copia(ruta)
        if not copia.exists():
            shutil.copy2(ruta, copia)
    archivo = tempfile.NamedTemporaryFile(dir=ruta.parent, delete=False)
    temporal = Path(archivo.name)
    try:
        with archivo:
            archivo.write(contenido.encode("utf-8"))
        temporal.replace(ruta)
    finally:
        temporal.unlink(missing_ok=True)


# Consumir primero las cadenas completas protege las direcciones con // y las comillas escapadas.
_CADENA_O_COMENTARIO = re.compile(r'"(?:\\.|[^"\\])*"|//[^\r\n]*|/\*.*?\*/', re.DOTALL)


def _leer_json(ruta, accion):
    try:
        texto = ruta.read_text(encoding="utf-8-sig")
        try:
            return json.loads(texto)
        except json.JSONDecodeError:
            limpio = _CADENA_O_COMENTARIO.sub(lambda m: " " if m[0].startswith("/") else m[0], texto)
            return json.loads(limpio)
    except ValueError:
        raise Problema(f"no puedo leer la configuración. Tendrás que {accion} a mano") from None


def _json(ruta, comando, clave="mcpServers", **extras):
    accion = "añadirlo" if comando else "quitarlo"
    datos = _leer_json(ruta, accion) if ruta.exists() else {}
    if not isinstance(datos, dict) or not isinstance(datos.get(clave, {}), dict):
        raise Problema("no reconozco la configuración. Tendrás que hacer el cambio a mano")
    servidores = datos.setdefault(clave, {})
    existe = "blackboard" in servidores
    if existe:
        entrada = servidores["blackboard"]
        if not isinstance(entrada, dict):
            raise OtroConector()
        args = entrada.get("args", [])
        if not isinstance(args, list):
            args = [args]
        if not _nuestro(entrada.get("command")) and not any(map(_nuestro, args)):
            raise OtroConector()
    if comando is None:
        if not existe:
            return False
        del servidores["blackboard"]
    else:
        servidores["blackboard"] = {"command": comando, "args": [], **extras}
    _escribir(ruta, json.dumps(datos, indent=2, ensure_ascii=False) + "\n")
    return existe


_INICIO = "# >>> blackboard-mcp (añadido por el instalador; no edites entre estas marcas)"
_FIN = "# <<< blackboard-mcp"
_BLOQUE = re.compile(r"^# >>> blackboard-mcp[^\n]*\n.*?^# <<< blackboard-mcp[ \t]*(?:\r?\n|\Z)", re.M | re.S)
_TABLA = re.compile(r"""^\s*\[\s*["']?mcp_servers["']?\s*\.\s*["']?blackboard["']?\s*\]""", re.M)


def _tiene_tabla(texto):
    if tomllib is None:
        return bool(_TABLA.search(texto))
    try:
        servidores = tomllib.loads(texto).get("mcp_servers", {})
    except ValueError:
        raise Problema("no puedo leer la configuración. Tendrás que hacer el cambio a mano") from None
    if not isinstance(servidores, dict):
        raise Problema("no reconozco la configuración. Tendrás que hacer el cambio a mano")
    return "blackboard" in servidores


def _codex(ruta, comando):
    # Sin traducción de saltos de línea, incluso si se mezclan CRLF y LF.
    texto = ruta.read_bytes().decode("utf-8") if ruta.exists() else ""
    bloque = _BLOQUE.search(texto)
    marcas = re.findall(r"^# (?:>>>|<<<) blackboard-mcp\b", texto, re.M)
    if marcas and (len(marcas) != 2 or not bloque or not _TABLA.search(bloque[0])):
        raise Problema("las marcas del instalador están incompletas. Revisa la configuración a mano")
    antes, despues = (texto[:bloque.start()], texto[bloque.end():]) if bloque else (texto, "")
    if _tiene_tabla(antes + despues):
        raise OtroConector()
    if bloque and not _tiene_tabla(texto):
        raise Problema("no reconozco las marcas del instalador. Revisa la configuración a mano")

    if comando is None:
        if not bloque:
            return False
        # Si el archivo terminaba sin salto de línea, quitar también el separador añadido.
        copia = _copia(ruta)
        if not despues and antes.endswith("\n") and copia.exists() and copia.read_bytes() == antes[:-1].encode("utf-8"):
            antes = antes[:-1]
        nuevo = antes + despues
    else:
        if antes and not antes.endswith("\n"):
            antes += "\n"
        valor = json.dumps(comando, ensure_ascii=False)
        nuevo = antes + f"{_INICIO}\n[mcp_servers.blackboard]\ncommand = {valor}\n{_FIN}\n" + despues
        if not _tiene_tabla(nuevo):
            raise Problema("no he podido añadir Blackboard a la configuración")
        ruta.parent.mkdir(parents=True, exist_ok=True)
    _escribir(ruta, nuevo)
    return bool(bloque)


def _claude(ejecutable, comando):
    def ejecutar(*args):
        return subprocess.run([ejecutable, "mcp", *args], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=60)

    consulta = ejecutar("get", "blackboard")
    existe = consulta.returncode == 0
    if existe:
        if not (_nuestro(consulta.stdout) or _nuestro(consulta.stderr)):
            raise OtroConector()
        if ejecutar("remove", "--scope", "user", "blackboard").returncode:
            raise Problema("no he podido quitar el conector anterior")
    if comando is not None:
        try:
            alta = ejecutar("add", "--scope", "user", "blackboard", "--", comando)
        except (OSError, subprocess.SubprocessError):
            alta = None
        if alta is None or alta.returncode:
            if existe:
                raise ActualizacionIncompleta()
            raise Problema("no he podido añadir el conector")
    return existe


class ActualizacionIncompleta(Exception):
    """Claude Code quitó el conector anterior pero no pudo añadir el nuevo."""


def _config_claude_desktop(base):
    """Claude Desktop de la Microsoft Store guarda su configuración en AppData\\Local, no en Roaming."""
    normal = base / "Claude/claude_desktop_config.json"
    if sys.platform != "win32" or normal.parent.is_dir():
        return normal
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
    for patron in ("Claude-Data/claude_*", "Packages/Claude_*/LocalCache/Roaming/Claude"):
        for carpeta in sorted(local.glob(patron)):
            if (carpeta / "claude_desktop_config.json").is_file():
                return carpeta / "claude_desktop_config.json"
    return normal


def _aplicaciones(comando):
    """Cada IA: (si está en este ordenador, función que la cambia y devuelve si ya estaba)."""
    home = Path.home()
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or home / "AppData/Roaming")
    elif sys.platform == "darwin":
        base = home / "Library/Application Support"
    else:
        base = home / ".config"

    def archivo(ruta, **opciones):
        return ruta.parent.is_dir(), lambda: _json(ruta, comando, **opciones)

    claude = shutil.which("claude")
    codex = Path(os.environ.get("CODEX_HOME") or home / ".codex").expanduser()

    return {
        "Claude Desktop": archivo(_config_claude_desktop(base)),
        "Claude Code": (bool(claude), lambda: _claude(claude, comando)),
        "Codex": (codex.is_dir() or bool(shutil.which("codex")), lambda: _codex(codex / "config.toml", comando)),
        "Gemini CLI": archivo(home / ".gemini/settings.json"),
        "Cursor": archivo(home / ".cursor/mcp.json"),
        "Windsurf": archivo(home / ".codeium/windsurf/mcp_config.json"),
        "LM Studio": archivo(home / ".lmstudio/mcp.json"),
        "VS Code (Copilot)": archivo(base / "Code/User/mcp.json", clave="servers", type="stdio"),
        "GitHub Copilot CLI": archivo(home / ".copilot/mcp-config.json", type="stdio", tools=["*"]),
    }


def _elegir(presentes):
    """Pregunta en qué IAs instalarlo. Intro = en todas."""
    print("He encontrado estas IAs en tu ordenador:")
    for n, nombre in enumerate(presentes, 1):
        print(f"  {n}. {nombre}")
    while True:
        respuesta = _preguntar("¿En cuáles lo instalo? Pulsa Intro para instalarlo en todas, o escribe los números "
                               "separados por comas (por ejemplo, 1,3):")
        if not respuesta:
            return presentes
        try:
            numeros = {int(x) for x in respuesta.replace(" ", ",").split(",") if x}
        except ValueError:
            numeros = set()
        if numeros and all(1 <= n <= len(presentes) for n in numeros):
            return [nombre for n, nombre in enumerate(presentes, 1) if n in numeros]
        print(f"No lo entiendo. Escribe números del 1 al {len(presentes)}, o pulsa Intro para todas.")


def _cambiar_apps(comando, interactivo=False):
    apps = _aplicaciones(comando)
    presentes = [nombre for nombre, (esta, _) in apps.items() if esta]
    ausentes = [nombre for nombre in apps if nombre not in presentes]
    elegidas = _elegir(presentes) if comando is not None and interactivo and len(presentes) > 1 else presentes
    resumen = []
    fallo = False
    for nombre in presentes:
        if nombre not in elegidas:
            resumen.append(f"No lo he añadido a {nombre} (no la has elegido)")
            continue
        try:
            existia = apps[nombre][1]()
        except ActualizacionIncompleta:
            fallo = True
            resumen.append(f"Quitado de {nombre}, pero no he podido volver a añadirlo. Inténtalo de nuevo.")
            continue
        except OtroConector as e:
            fallo |= comando is not None
            motivo = str(e)
        except Problema as e:
            fallo = True
            motivo = str(e)
        except Exception:
            fallo = True
            motivo = "no he podido cambiar la configuración. Cierra la app y vuelve a intentarlo"
        else:
            if comando is None:
                resumen.append(f"Quitado de {nombre}" if existia else f"No estaba en {nombre}")
            elif existia:
                resumen.append(f"Ya estaba en {nombre} (actualizado)")
            else:
                resumen.append(f"Añadido a {nombre}")
            continue
        resumen.append(f"No lo he tocado en {nombre}: {motivo}")
    encontradas = bool(presentes)
    if ausentes:
        resumen.append("No he encontrado estas apps: " + ", ".join(ausentes))
    if comando is not None and "Claude Desktop" in ausentes:
        resumen.append("Si usas Claude Desktop, instala la extensión blackboard.mcpb (se explica en la guía).")
    return resumen, encontradas, fallo


def _preguntar(pregunta):
    try:
        return input(pregunta + " ").strip()
    except EOFError:
        return None


def _configurar(direccion, interactivo):
    if direccion is None and (not interactivo or config.direccion_guardada()):
        return True
    while True:
        if direccion is None:
            direccion = _preguntar("Dirección de tu Blackboard (la que ves en el navegador al entrar en tu campus "
                                   "virtual, p. ej. ev.us.es). Déjala vacía para decírsela luego a la IA:")
        if not direccion:
            return True
        try:
            url = config.normalize_url(direccion)
            motivo = asyncio.run(server._comprobar_direccion(url))
            if not motivo:
                config.guardar_direccion(url)
                return True
            print(motivo)
        except config.ConfigError as e:
            print(e)
        if not interactivo:
            return False
        direccion = None


def _sesion():
    respuesta = _preguntar("¿Iniciar sesión en Blackboard ahora? Se abrirá una ventana del navegador [S/n]:")
    if respuesta is not None and respuesta.lower() in ("", "s", "si", "sí"):
        proceso = subprocess.run([sys.executable, "-m", "blackboard_mcp.login"], env=server._entorno_login())
        if proceso.returncode:
            print("No se ha podido iniciar sesión. Puedes intentarlo luego desde la IA.")
            return False
    return True


def _opciones(args, opciones):
    logging.getLogger("httpx").setLevel(logging.WARNING)  # sin líneas técnicas en pantalla
    for salida in (sys.stdout, sys.stderr):
        try:
            salida.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    try:
        valores, resto = getopt.getopt(args, "", ["sin-preguntas", *opciones])
        # getopt también acepta abreviaturas. Para borrar datos exigimos la opción completa.
        if not resto and ("--borrar-datos" not in dict(valores) or "--borrar-datos" in args):
            return dict(valores)
    except getopt.GetoptError:
        pass
    print("No entiendo esas opciones. Comprueba cómo has escrito la orden.")
    return None


def instalar(args):
    opciones = _opciones(args, ["comando=", "direccion="])
    if opciones is None:
        return 1
    comando = opciones.get("--comando") or shutil.which("blackboard-learn-mcp") or sys.argv[0]
    interactivo = "--sin-preguntas" not in opciones and sys.stdin.isatty()
    resumen, encontradas, fallo = _cambiar_apps(str(Path(comando).expanduser().absolute()), interactivo)
    if not encontradas:
        print(*resumen, sep="\n")
        print("Instala primero una IA (Claude, Codex, Gemini CLI, VS Code...) "
              "y vuelve a ejecutar el instalador.")
        return 1
    try:
        if not _configurar(opciones.get("--direccion"), interactivo):
            fallo = True
        elif interactivo and config.direccion_guardada() and not _sesion():
            fallo = True
    except OSError:
        print("No he podido guardar la dirección o iniciar sesión. Inténtalo más tarde desde la IA.")
        fallo = True
    print(*resumen, sep="\n")
    print("Cierra y vuelve a abrir esas apps y pregunta: «¿Qué tareas tengo en Blackboard?»")
    return int(fallo)


def desinstalar(args):
    opciones = _opciones(args, ["borrar-datos"])
    if opciones is None:
        return 1
    resumen, _, fallo = _cambiar_apps(None)
    print(*resumen, sep="\n")
    borrar = "--borrar-datos" in opciones
    if not borrar and "--sin-preguntas" not in opciones and sys.stdin.isatty():
        respuesta = _preguntar("¿Borrar también la sesión de Blackboard y los datos guardados? [s/N]:")
        borrar = (respuesta or "").lower() in ("s", "si", "sí")
    if borrar:
        try:
            datos = config.data_dir()
            destino = datos.resolve()
            if any(ruta == destino or destino in ruta.parents for ruta in (Path.home().resolve(), Path.cwd())):
                raise OSError
            shutil.rmtree(datos)
            print("He borrado la sesión y los datos guardados.")
        except OSError:
            print("No he podido borrar los datos de Blackboard. Revisa la carpeta antes de intentarlo de nuevo.")
            fallo = True
    print("Para quitar el programa del todo: uv tool uninstall blackboard-learn-mcp")
    return int(fallo)
