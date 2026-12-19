"""Dónde está tu Blackboard y dónde se guardan la sesión y la caché."""

import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit


class ConfigError(Exception):
    """Falta la dirección de Blackboard o no es válida."""


_COMILLAS = "\"'«»“”‘’„‚` "
_HOST = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)+$")


def normalize_url(value: str) -> str:
    """Acepta la dirección escrita de cualquier forma y devuelve solo el origen.

    'ev.us.es', ' https://EV.us.es/ultra/stream ', '«ev.us.es»' o 'ev.us.es:443/' -> 'https://ev.us.es'
    """
    raw = (value or "").strip().strip(_COMILLAS + ",;").strip()
    if not raw:
        raise ConfigError(
            "Falta la dirección de tu Blackboard. En Claude: Configuración (Ctrl + ,) → Desktop app → Extensions → "
            "Blackboard, y pega la dirección de tu campus virtual (por ejemplo, ev.us.es)."
        )
    if "://" not in raw:
        raw = "https://" + raw
    try:
        parts = urlsplit(raw)
        host = (parts.hostname or "").strip(".").encode("idna").decode("ascii").lower()
        port = parts.port
    except (ValueError, UnicodeError):
        host, port = "", None
    if not _HOST.match(host):
        raise ConfigError(
            f"«{value}» no parece una dirección web. Pega la dirección de tu campus virtual "
            "tal como aparece en el navegador (por ejemplo, ev.us.es)."
        )
    return f"https://{host}" + (f":{port}" if port and port not in (80, 443) else "")


def blackboard_url() -> str:
    """La dirección de Blackboard: la de la configuración de la IA o, si no hay, la guardada.

    La guardada (~/.blackboard-mcp/config.json) la escriben el instalador y la herramienta
    configurar_blackboard, y la comparten todas las IAs del ordenador.
    """
    valor = os.environ.get("BLACKBOARD_URL", "").strip()
    if not valor:
        valor = direccion_guardada()
    if not valor:
        raise ConfigError(
            "Todavía no sé cuál es tu Blackboard. Pregúntale al usuario la dirección de su campus virtual "
            "(la que ve en el navegador al entrar, por ejemplo ev.us.es) y guárdala con la herramienta "
            "configurar_blackboard."
        )
    return normalize_url(valor)


def direccion_de_la_app() -> str:
    """La dirección puesta en la configuración de la IA (variable BLACKBOARD_URL), si la hay."""
    return os.environ.get("BLACKBOARD_URL", "").strip()


def _config_file() -> Path:
    return data_dir() / "config.json"


def direccion_guardada() -> str:
    try:
        return str(json.loads(_config_file().read_text(encoding="utf-8")).get("url", "")).strip()
    except (OSError, ValueError, AttributeError):
        return ""


def guardar_direccion(url: str) -> str:
    """Guarda la dirección (ya comprobada) para todas las IAs del ordenador. Devuelve la normalizada."""
    url = normalize_url(url)
    destino = _config_file()
    tmp = destino.with_name(destino.name + ".tmp")
    tmp.write_text(json.dumps({"url": url}, ensure_ascii=False), encoding="utf-8")
    tmp.replace(destino)
    return url


def data_dir() -> Path:
    """Carpeta con la sesión, la caché y el perfil del navegador: ~/.blackboard-mcp.

    Se puede cambiar con BLACKBOARD_DATA_DIR. Para cerrar la sesión, basta con borrarla.
    """
    custom = os.environ.get("BLACKBOARD_DATA_DIR", "").strip()
    path = Path(custom).expanduser() if custom else Path.home() / ".blackboard-mcp"
    path.mkdir(parents=True, exist_ok=True, mode=0o700)  # solo tu usuario puede leer la sesión
    return path


def session_file() -> Path:
    return data_dir() / "session.json"


def cache_dir() -> Path:
    return data_dir() / "cache"


def browser_profile_dir() -> Path:
    return data_dir() / "perfil-navegador"


def login_log() -> Path:
    return data_dir() / "login.log"


def carpeta_destino(valor: str, sugerida: str = "") -> Path:
    """Carpeta donde guardar descargas, siempre dentro de tu carpeta de usuario.

    Vacía -> Descargas/<sugerida>. Relativa -> dentro de Descargas. No deja escribir en carpetas
    ocultas ni del sistema (AppData, Library, .config...).
    """
    home = Path.home().resolve()
    descargas = home / "Downloads"
    texto = (valor or "").strip().strip(_COMILLAS)
    if not texto:
        path = descargas / sugerida if sugerida else descargas
    else:
        p = Path(texto).expanduser()
        path = p if p.is_absolute() else descargas / p
    path = path.resolve()
    try:
        rel = path.relative_to(home)
    except ValueError:
        raise ValueError(f"Solo guardo archivos dentro de tu carpeta de usuario ({home}), por ejemplo en "
                         "Descargas o Documentos.") from None
    if any(part.startswith(".") or part.lower() in ("appdata", "library") for part in rel.parts):
        raise ValueError("No guardo archivos en carpetas ocultas ni del sistema. Elige Descargas o Documentos.")
    if sys.platform == "win32" and "start menu" in str(path).lower():
        raise ValueError("No guardo archivos en el menú Inicio. Elige Descargas o Documentos.")
    return path
