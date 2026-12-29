"""Explicit local setup. The web server cannot start login or trigger this check."""
import argparse
import fcntl
from getpass import getpass
import json
import os
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading

from codex_local import Blocked, MODEL, EFFORT, account_binding, catalog, connect, environment, run
from ledger import Conflict, Ledger
from snapshots import ROOT


def check(root):
    with connect(root, False) as rpc:
        info = rpc.call("account/read", refreshToken=False)
        available, count = catalog(rpc)
    print("Perfil aislado · MCP 0 ·", "con sesión" if info.get("account") else "sin sesión")
    print(MODEL, EFFORT, "disponible" if available else f"sin confirmar en {count} modelos")
    return info, available


def confirm(message):
    if input(message + " Escribe SI para continuar. ").strip() != "SI":
        raise Blocked("Cancelado. No se continuará.")


def login(root):
    binary, work, env = environment(root)
    confirm("Codex abrirá el navegador para iniciar sesión en este perfil independiente del Mac.")
    print("Completa el acceso oficial con tu cuenta autorizada. No pegues aquí contraseñas ni códigos.", flush=True)
    # CLI login has its own diagnostic file in addition to stdout/stderr.
    with TemporaryDirectory(dir=root) as diagnostics:
        result = subprocess.run([binary, "login", "-c", 'cli_auth_credentials_store="file"',
                                 "-c", "log_dir=" + json.dumps(diagnostics)],
                                cwd=work, env=env, timeout=300, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if result.returncode != 0:
        raise Blocked("El inicio de sesión no se completó. Vuelve a abrir Conectar Codex.command.")


def setup(root, store):
    info, available = check(root)
    if not info.get("account"):
        login(root)
        info, available = check(root)
    binding = account_binding(info)
    if not available:
        raise Blocked("Se requiere el modelo y esfuerzo exactos. No se inició una prueba.")
    previous = store.board()["check"]
    if previous and (previous["chat"] or previous["state"] in ("running", "starting", "unknown")):
        if binding != store.verified_binding():
            raise Blocked("Hay una prueba previa sin validar para esta cuenta. No se creará otro chat.")
        print("Prueba ya verificada. No se enviaron mensajes.")
    else:
        account = info["account"]
        if getpass("Correo autorizado de ChatGPT (oculto, sin contraseña) ").strip().casefold() != account["email"].strip().casefold():
            raise Blocked("La cuenta no coincide.")
        if binding["workspace"]:
            if getpass("Nombre exacto del espacio autorizado (oculto) ").strip() != account["workspaceName"].strip():
                raise Blocked("El espacio de trabajo no coincide.")
        else:
            print("Cuenta sin espacio identificado. Cada caso requerirá autorización en el panel de trabajo.")
        confirm("Enviar una prueba sintética a OpenAI con Astra 6.3 max usará tu cuota de Codex.")
        job = store.reserve_probe(binding)
        run(store, job, threading.Event())
    result = store.board()["check"]
    print("Prueba", result["state"], "· chat", result["chat"] or "sin ID", "· turno", result["turn"] or "sin ID")
    if store.verified_binding() != binding:
        raise Blocked(result["note"] or "No se ha verificado el turno.")
    print(MODEL, EFFORT, "· LECTURA_OK · ID y turno confirmados por Codex.")
    if not binding["workspace"]:
        print("Abre Abrir.command. Comprueba el destino y autoriza solo los datos permitidos para esa cuenta.")


def main():
    args = argparse.ArgumentParser(description="Verificar el perfil aislado del panel")
    mode = args.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--connect", action="store_true")
    options = args.parse_args()
    os.umask(0o077)
    if options.connect and not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise Blocked("Abre Conectar Codex.command en una Terminal interactiva.")
    root = ROOT / "personal"
    if ROOT.is_symlink() or root.is_symlink():
        raise Blocked("El perfil no puede ser un enlace.")
    ROOT.mkdir(mode=0o700, exist_ok=True)
    root.mkdir(mode=0o700, exist_ok=True)
    with (root / "setup.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Blocked("La conexión ya está en curso.") from None
        if options.connect:
            setup(root, Ledger(root))
        else:
            info, available = check(root)
            if not info.get("account") or not available:
                raise Blocked("Falta verificar el acceso con Conectar Codex.command.")
            account_binding(info)


if __name__ == "__main__":
    try:
        main()
    except (Blocked, Conflict) as exc:
        sys.exit(str(exc))
    except (KeyboardInterrupt, EOFError):
        sys.exit("Proceso interrumpido. No habrá un reintento automático.")
    except Exception:
        sys.exit("No se pudo verificar Codex en el perfil aislado.")
