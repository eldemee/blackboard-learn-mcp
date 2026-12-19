#!/usr/bin/env python3
"""Abre una ventana del navegador para que inicies sesión en tu Blackboard.

La abre el propio conector cuando hace falta; no hay que ejecutarlo a mano.
Cuando Blackboard te reconoce, guarda la sesión y la ventana se cierra sola.
Tu usuario y tu contraseña los escribes tú en la web de tu universidad: este programa
no los ve ni los guarda.

Códigos de salida: 0 dentro, 2 ventana cerrada o tiempo agotado, 1 otro error.
"""

import asyncio
import json
import os
import subprocess
import sys
from urllib.parse import urlsplit

from playwright.async_api import async_playwright

from . import config

MINUTOS = 10


def _cookie_matches(cookie_domain, host):
    domain = (cookie_domain or "").lstrip(".").lower()
    return bool(domain) and (host == domain or host.endswith("." + domain))


_OPCIONES = {
    "headless": False,
    "no_viewport": True,
    # Sin el aviso de "navegador automatizado", que algunas páginas de inicio de sesión rechazan
    "ignore_default_args": ["--enable-automation"],
    "args": ["--disable-blink-features=AutomationControlled"],
    # Sin esto Playwright añade --no-sandbox y Edge enseña una barra de «riesgo de seguridad»
    "chromium_sandbox": True,
}


async def _abrir_navegador(p, profile_dir):
    """Edge o Chrome del sistema; si no hay ninguno, el Chromium de Playwright (lo descarga)."""
    errores = []
    for channel in ("msedge", "chrome"):
        try:
            context = await p.chromium.launch_persistent_context(str(profile_dir), channel=channel, **_OPCIONES)
            print(f"Navegador: {channel}", flush=True)
            return context
        except Exception as e:
            errores.append(f"{channel}: {str(e).splitlines()[0][:150]}")
    try:
        return await p.chromium.launch_persistent_context(str(profile_dir), **_OPCIONES)
    except Exception as e:
        if "Executable doesn't exist" not in str(e):
            raise RuntimeError("No se pudo abrir el navegador. " + " | ".join(errores + [str(e).splitlines()[0][:150]]))
    print("No hay Edge ni Chrome: descargando Chromium (una sola vez, unos 150 MB)...", flush=True)
    subprocess.run([sys.executable, "-m", "playwright", "install", "chromium"], check=False)
    return await p.chromium.launch_persistent_context(str(profile_dir), **_OPCIONES)


async def _dentro(context, base_url):
    try:
        resp = await context.request.get(f"{base_url}/learn/api/v1/users/me")
        return resp.ok
    except Exception:
        return False


def _guardar_sesion(cookies, base_url):
    path = config.session_file()
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)  # solo tu usuario puede leerla
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"url": base_url, "cookies": cookies}, f)
    tmp.replace(path)
    return path


async def main():
    base_url = config.blackboard_url()
    host = urlsplit(base_url).hostname
    print(f"Blackboard: {base_url}", flush=True)

    async with async_playwright() as p:
        context = await _abrir_navegador(p, config.browser_profile_dir())
        cerrada = asyncio.Event()
        context.on("close", lambda *_: cerrada.set())

        if "--nueva" in sys.argv:
            await context.clear_cookies()  # cambiar de cuenta: olvidar la sesión anterior
        page = context.pages[0] if context.pages else await context.new_page()
        await page.goto(base_url + "/", wait_until="domcontentloaded", timeout=60000)
        await page.bring_to_front()
        print("Esperando a que inicies sesión en la ventana...", flush=True)

        for _ in range(MINUTOS * 30):
            if cerrada.is_set() or not context.pages:
                print("Has cerrado la ventana sin terminar de iniciar sesión.", flush=True)
                return 2
            if await _dentro(context, base_url):
                break
            await asyncio.sleep(2)
        else:
            print(f"Han pasado {MINUTOS} minutos sin iniciar sesión.", flush=True)
            await context.close()
            return 2

        raw = await context.cookies()
        cookies = {c["name"]: c["value"] for c in raw if _cookie_matches(c.get("domain"), host)}
        await context.close()

    if not cookies:
        print("Blackboard te reconoció, pero no se pudo guardar la sesión.", flush=True)
        return 1
    _guardar_sesion(cookies, base_url)
    print("Sesión guardada. Ya puedes volver a tu IA.", flush=True)
    return 0


if __name__ == "__main__":
    # Que las tildes y las flechas no rompan los mensajes en consolas que no son UTF-8
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    try:
        sys.exit(asyncio.run(main()))
    except config.ConfigError as e:
        print(e, flush=True)
        sys.exit(1)
    except Exception as e:
        print(f"Error: {type(e).__name__}: {e}", flush=True)
        sys.exit(1)
