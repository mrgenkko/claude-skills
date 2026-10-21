#!/usr/bin/env python3
"""MCP server para Codex CLI: conversar con los modelos de ChatGPT y delegar en su agente.

Envuelve `codex exec` con la sesión de ChatGPT que el usuario ya tiene iniciada
(no pide OPENAI_API_KEY). Cada conversación es un *thread* de Codex: `ask` lo
abre, `reply` lo continúa con `codex exec resume` y `fork` lo bifurca. Codex
guarda el historial en su registro de sesión; este server solo recuerda, por
thread, con qué modelo, sandbox y directorio se abrió, porque `resume` no acepta
`-C` y corre en el cwd del proceso (verificado en codex-cli 0.162).

Dos modos, según `cwd`:

  - sin cwd   chat: corre en un directorio vacío propio, así que Codex no ve
              ningún proyecto. Es el modelo pelado, con la memoria del thread.
  - con cwd   agente: lee archivos y corre comandos en ese directorio.

Sandbox gateado (patrón --allow-flush de redis): `read-only` siempre; el agente
solo escribe en el cwd (`workspace-write`) si la instancia se registra con
--allow-write. `danger-full-access` no tiene opt-in.

Los conectores de la cuenta de ChatGPT (focusyn, entre otros) llegan por
`codex_apps` aunque se ignore el config.toml, y van encendidos por defecto. El
sandbox NO los limita: con sus tools Codex puede escribir y borrar en el vault
incluso en `read-only`. `apps: false` en la llamada (o --no-apps en la instancia)
los saca todos con `--disable apps`; no hay filtro por tool
(`apps.<x>.enabled_tools` no filtra en codex-cli 0.162).

El catálogo de modelos depende del plan de ChatGPT (`codex debug models`): la
tool `models` lo lee en vivo, no hay una lista fija acá.
"""

import argparse
import asyncio
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows: sin flock, el índice queda sin lock entre procesos
    fcntl = None

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp import types

VERSION = "0.1.0"

parser = argparse.ArgumentParser()
parser.add_argument("--name", default="codex", help="Label de la instancia")
parser.add_argument("--codex-bin", default=None, help="Binario de Codex (default: autodetectar)")
parser.add_argument("--model", default="gpt-6-luna", help="Modelo por defecto")
parser.add_argument("--effort", default="low", help="Razonamiento por defecto: low…ultra")
parser.add_argument("--state-dir", default="~/.local/state/codex-mcp",
                    help="Índice de threads y directorio vacío del modo chat")
parser.add_argument("--timeout", type=int, default=600, help="Segundos por turno (default)")
# Por defecto el agente no escribe. Registrar con --allow-write habilita workspace-write.
parser.add_argument("--allow-write", action="store_true")
# Los conectores de la cuenta van encendidos; --no-apps cambia el default de la instancia.
parser.add_argument("--no-apps", action="store_true")
args, _ = parser.parse_known_args()

SERVER_LABEL = args.name
MODELO_DEFAULT = args.model
ESFUERZO_DEFAULT = args.effort
ALLOW_WRITE = args.allow_write
APPS_DEFAULT = not args.no_apps
STATE_DIR = Path(os.path.expanduser(args.state_dir))
INDICE = STATE_DIR / "threads.json"
CHAT_DIR = STATE_DIR / "chat"

TIMEOUT_DEFAULT = args.timeout
TIMEOUT_MAX = 3600
SANDBOXES = ("read-only", "workspace-write")

# Dónde instalan Codex las extensiones de VSCode y sus forks: el binario no
# siempre está en el PATH y la ruta cambia con cada versión de la extensión.
RAICES_EXTENSIONES = (
    ".vscode/extensions",
    ".vscode-server/extensions",
    ".vscode-insiders/extensions",
    ".cursor/extensions",
)

app = Server(f"codex-{SERVER_LABEL}")


def _version_de(carpeta: Path) -> tuple:
    """`openai.chatgpt-26.1007.21434-linux-x64` → (26, 1007, 21434)."""
    m = re.search(r"-(\d+(?:\.\d+)*)", carpeta.name)
    return tuple(int(p) for p in m.group(1).split(".")) if m else ()


def resolver_codex(explicito=None, env=None, home=None, which=shutil.which):
    """--codex-bin › $CODEX_BIN › `codex` en el PATH › el de la extensión más nueva."""
    env = os.environ if env is None else env
    home = Path.home() if home is None else home
    for candidato in (explicito, env.get("CODEX_BIN")):
        if candidato:
            return Path(os.path.expanduser(candidato))
    en_path = which("codex")
    if en_path:
        return Path(en_path)
    encontrados = []
    for raiz in RAICES_EXTENSIONES:
        for ext in (home / raiz).glob("openai.chatgpt-*"):
            encontrados += [p for p in ext.glob("bin/*/codex") if p.is_file()]
    encontrados.sort(key=lambda p: _version_de(p.parents[2]), reverse=True)
    return encontrados[0] if encontrados else None


CODEX = resolver_codex(args.codex_bin)
CODEX_HOME = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
_ENV = {**os.environ, "NO_COLOR": "1"}

# Un turno a la vez por thread: dos `resume` simultáneos escribirían el mismo registro.
_LOCKS: dict[str, asyncio.Lock] = {}


def _clamp_timeout(value) -> int:
    try:
        value = int(value)
    except (TypeError, ValueError):
        return TIMEOUT_DEFAULT
    return max(10, min(value, TIMEOUT_MAX))


# ---------------------------------------------------------------- índice

def leer_indice() -> dict:
    try:
        return json.loads(INDICE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def guardar_indice(indice: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="threads-", suffix=".tmp", dir=STATE_DIR)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(indice, f, ensure_ascii=False, indent=1)
    os.replace(tmp, INDICE)


@contextmanager
def indice_bloqueado():
    """El índice lo comparten todas las instancias (una por proyecto): el
    leer-modificar-escribir va bajo flock, no alcanza con el lock de asyncio."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with open(STATE_DIR / "threads.lock", "w") as lock:
        if fcntl:
            fcntl.flock(lock, fcntl.LOCK_EX)
        indice = leer_indice()
        yield indice
        guardar_indice(indice)


def _ahora() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def registrar_turno(thread_id: str, meta: dict, prompt: str, nuevo: bool) -> None:
    with indice_bloqueado() as indice:
        previo = indice.get(thread_id, {})
        if nuevo or not previo:
            previo = {"title": " ".join(prompt.split())[:90], "created": _ahora(), "turns": 0, **meta}
        previo.update({k: v for k, v in meta.items() if k != "parent" or nuevo})
        previo["turns"] = previo.get("turns", 0) + 1
        previo["updated"] = _ahora()
        indice[thread_id] = previo


def meta_de_registro(thread_id: str) -> dict:
    """Threads que no abrió este server (p. ej. la extensión de VSCode): el cwd sale
    del `session_meta` del registro de sesión."""
    registro = next((CODEX_HOME / "sessions").glob(f"*/*/*/rollout-*-{thread_id}.jsonl"), None)
    if not registro:
        return {}
    try:
        with registro.open(encoding="utf-8") as f:
            primera = json.loads(f.readline())
    except (OSError, ValueError):
        return {}
    payload = primera.get("payload") or {}
    return {"cwd": payload.get("cwd")} if payload.get("cwd") else {}


# ---------------------------------------------------------------- comando

def armar_comando(sub: list, modelo: str, esfuerzo: str, sandbox: str, busqueda: bool,
                  cwd=None, esquema=None, imagenes=(), conectores=True) -> list:
    """`codex exec [sub] --json …`. El prompt viaja por stdin (`-`) y las imágenes
    van AL FINAL: `-i <FILE>...` es variádico y se comería cualquier posicional."""
    cmd = [str(CODEX), "exec", *sub, "--json",
           # Sin el config.toml del usuario: no arranca sus MCPs ni su memoria en
           # cada turno, y el modelo y el esfuerzo quedan explícitos. auth.json se lee igual.
           "--ignore-user-config", "--skip-git-repo-check",
           "-m", modelo,
           "-c", f"model_reasoning_effort={esfuerzo}",
           # Sin approval_policy: exec lo fuerza a `never` (el turn_context del registro
           # lo confirma aunque se pase otro), así que una escalada se niega sola.
           "-c", f'sandbox_mode="{sandbox}"',
           "-c", f'web_search="{"live" if busqueda else "disabled"}"']
    if not conectores:
        # Saca todo `codex_apps` (focusyn y demás conectores): queda el modelo base.
        cmd += ["--disable", "apps"]
    if cwd:
        cmd += ["-C", str(cwd)]
    if esquema:
        cmd += ["--output-schema", str(esquema)]
    cmd.append("-")
    for img in imagenes:
        cmd += ["-i", str(img)]
    return cmd


def parsear_eventos(texto: str) -> dict:
    """De la salida JSONL de `codex exec --json`: thread, respuesta, acciones y uso."""
    estado = {"thread_id": None, "mensajes": [], "acciones": [], "errores": [],
              "avisos": [], "uso": None, "completo": False}
    for linea in texto.splitlines():
        try:
            ev = json.loads(linea)
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        tipo = ev.get("type")
        if tipo == "thread.started":
            estado["thread_id"] = ev.get("thread_id")
        elif tipo == "item.completed":
            item = ev.get("item") or {}
            kind = item.get("type")
            if kind == "agent_message":
                estado["mensajes"].append(item.get("text", ""))
            elif kind == "command_execution":
                estado["acciones"].append(f"$ {item.get('command', '')} → exit {item.get('exit_code')}")
            elif kind == "file_change":
                for c in item.get("changes") or []:
                    estado["acciones"].append(f"{c.get('kind', 'edit')} {c.get('path', '')}")
            elif kind == "web_search":
                estado["acciones"].append(f"web: {item.get('query', '')}")
            elif kind == "mcp_tool_call":
                estado["acciones"].append(f"mcp: {item.get('server', '')}.{item.get('tool', '')}")
            elif kind == "error":
                # Llega antes del turno y no lo corta (p. ej. "Model metadata not found").
                estado["avisos"].append(item.get("message", ""))
        elif tipo == "turn.completed":
            estado["completo"] = True
            estado["uso"] = ev.get("usage")
        elif tipo in ("error", "turn.failed"):
            err = ev.get("error")
            estado["errores"].append(err.get("message", "") if isinstance(err, dict) else ev.get("message", ""))
    # Codex manda el mismo motivo como `error` y otra vez en `turn.failed`.
    estado["errores"] = list(dict.fromkeys(_limpiar_error(e) for e in estado["errores"] if e))
    return estado


def _limpiar_error(mensaje: str) -> str:
    """El error de la API llega como JSON serializado dentro del mensaje."""
    try:
        d = json.loads(mensaje)
        return (d.get("error") or {}).get("message") or mensaje
    except (ValueError, AttributeError):
        return mensaje


def _pista(errores: list) -> str:
    texto = " ".join(errores).lower()
    if "not supported" in texto and "model" in texto:
        return "El modelo no está habilitado en el plan actual: llamá a `models` para ver los disponibles."
    if "usage limit" in texto or "rate limit" in texto:
        return "Se agotó la cuota del plan de ChatGPT: esperá o cambiá a un modelo más liviano."
    if "login" in texto or "unauthorized" in texto or "401" in texto:
        return "La sesión de Codex venció: el usuario tiene que correr `codex login` (interactivo)."
    return ""


def formatear(estado: dict, modelo: str, esfuerzo: str, sandbox: str, segundos: float,
              esquema: bool) -> str:
    respuesta = estado["mensajes"][-1] if estado["mensajes"] else ""
    if esquema and respuesta:
        try:
            respuesta = json.dumps(json.loads(respuesta), ensure_ascii=False, indent=2)
        except ValueError:
            pass
    partes = []
    if estado["errores"] or not estado["completo"]:
        partes.append("[error] " + ("; ".join(estado["errores"]) or "el turno no terminó"))
        pista = _pista(estado["errores"])
        if pista:
            partes.append(pista)
    if respuesta:
        partes.append(respuesta)
    pie = [f"thread_id: {estado['thread_id'] or '—'} · {modelo}/{esfuerzo} · {sandbox} · {segundos:.1f} s"]
    uso = estado["uso"]
    if uso and any(uso.values()):
        pie.append(f"tokens: in {uso.get('input_tokens', 0)} (cache {uso.get('cached_input_tokens', 0)})"
                   f" · out {uso.get('output_tokens', 0)} (razonamiento {uso.get('reasoning_output_tokens', 0)})")
    if estado["acciones"]:
        pie.append("acciones:\n  " + "\n  ".join(a[:300] for a in estado["acciones"]))
    if estado.get("verificacion"):
        pie.append(estado["verificacion"])
    if len(estado["mensajes"]) > 1:
        pie.append("mensajes intermedios:\n  " + "\n  ".join(m[:300] for m in estado["mensajes"][:-1]))
    return "\n\n".join(partes) + "\n\n---\n" + "\n".join(pie)


def preambulo(cwd: Path, sandbox: str) -> str:
    """Contexto del entorno para el agente. Sin esto gpt-6-luna lee «sandbox read-only»
    como «no puedo leer» y contesta sin abrir un solo archivo."""
    permiso = ("Podés editar archivos dentro de ese directorio." if sandbox == "workspace-write"
               else "El sandbox es de solo lectura: impide ESCRIBIR, no leer.")
    return (f"[Entorno] Directorio de trabajo: {cwd}. Tenés tu shell para leer archivos y correr "
            f"comandos ahí. {permiso} Verificá con tus herramientas antes de afirmar algo sobre los "
            "archivos, y no digas que cambiaste algo que no cambiaste.\n\n")


def estado_git(cwd: Path):
    """{entrada de `git status --porcelain -z`: (tamaño, mtime) del archivo}, o None si
    no es un repo. El stat hace falta: un archivo que ya estaba modificado y se vuelve
    a editar deja la misma entrada de status. `-z` da las rutas sin escapar (con
    core.quotePath, «diseño.md» saldría como "dise\\303\\261o.md" y no se podría abrir)."""
    try:
        p = subprocess.run(["git", "-C", str(cwd), "status", "--porcelain", "-z", "--untracked-files=all"],
                           capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
        raiz = subprocess.run(["git", "-C", str(cwd), "rev-parse", "--show-toplevel"],
                              capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if p.returncode != 0 or raiz.returncode != 0:
        return None
    estado, partes = {}, p.stdout.split("\0")
    i = 0
    while i < len(partes):
        entrada = partes[i]
        i += 1
        if not entrada:
            continue
        if entrada[0] in "RC":
            i += 1  # en un rename/copy la entrada siguiente es la ruta de origen
        try:
            st = (Path(raiz.stdout.strip()) / entrada[3:]).stat()
            estado[entrada] = (st.st_size, st.st_mtime_ns)
        except OSError:
            estado[entrada] = None
    return estado


def cambios_git(antes, despues) -> str:
    if antes is None or despues is None:
        return "cambios: el cwd no es un repo git, verificalos a mano"
    nuevos = sorted(l for l, h in despues.items() if antes.get(l, "∅") != h)
    nuevos += sorted(f"{l} → ahora igual al último commit" for l in antes if l not in despues)
    if not nuevos:
        return "cambios (git status): ningún archivo cambió"
    return "cambios (git status):\n  " + "\n  ".join(nuevos)


async def correr(cmd: list, prompt: str, cwd: Path, timeout: int):
    """→ (stdout, stderr, rc, segundos). Asíncrono: varios threads pueden correr a la vez
    sin bloquear el canal JSON-RPC."""
    t0 = time.monotonic()
    # Sesión propia: al vencer se mata el grupo entero. Matar solo a codex deja vivos
    # los comandos del agente (un dev server, un build) con los pipes abiertos.
    proc = await asyncio.create_subprocess_exec(
        *cmd, cwd=str(cwd), env=_ENV, start_new_session=hasattr(os, "killpg"),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(prompt.encode("utf-8")), timeout)
    except asyncio.TimeoutError:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (AttributeError, ProcessLookupError):
            proc.kill()
        try:
            out, err = await asyncio.wait_for(proc.communicate(), 10)
        except asyncio.TimeoutError:
            out, err = b"", b""
        err += f"\n[timeout] el turno superó {timeout} s".encode()
    return (out.decode("utf-8", "replace"), err.decode("utf-8", "replace"),
            proc.returncode, time.monotonic() - t0)


# ---------------------------------------------------------------- tools

def _resolver_cwd(valor):
    if not valor:
        CHAT_DIR.mkdir(parents=True, exist_ok=True)
        return CHAT_DIR, "chat"
    ruta = Path(os.path.expanduser(valor)).resolve()
    if not ruta.is_dir():
        raise ValueError(f"cwd no existe o no es un directorio: {ruta}")
    return ruta, "agente"


def _validar_sandbox(sandbox: str) -> str:
    if sandbox not in SANDBOXES:
        raise ValueError(f"sandbox inválido: {sandbox!r} (válidos: {', '.join(SANDBOXES)})")
    if sandbox == "workspace-write" and not ALLOW_WRITE:
        raise ValueError(f"Bloqueado: workspace-write está deshabilitado en {SERVER_LABEL}. "
                         "Re-registrá la instancia con allow_write:true en secrets.json (--allow-write).")
    return sandbox


def _validar_imagenes(rutas) -> list:
    imagenes = [Path(os.path.expanduser(r)).resolve() for r in rutas or []]
    faltantes = [str(p) for p in imagenes if not p.is_file()]
    if faltantes:
        raise ValueError(f"no existe la imagen: {', '.join(faltantes)}")
    return imagenes


SIN_CODEX = ("[error] no encontré Codex. Instalá la extensión ChatGPT de VSCode o "
             "`npm i -g @openai/codex`, o registrá la instancia con codex_bin.")


def _hay_codex() -> bool:
    return CODEX is not None and CODEX.exists()


async def turno(sub: list, a: dict, previo: dict, nuevo: bool, padre=None) -> str:
    if not _hay_codex():
        return SIN_CODEX
    prompt = a.get("prompt") or ""
    if not prompt.strip():
        raise ValueError("prompt vacío")
    modelo = a.get("model") or previo.get("model") or MODELO_DEFAULT
    esfuerzo = a.get("effort") or previo.get("effort") or ESFUERZO_DEFAULT
    sandbox = _validar_sandbox(a.get("sandbox") or previo.get("sandbox") or "read-only")
    busqueda = bool(a.get("search", previo.get("search", False)))
    conectores = bool(a.get("apps", previo.get("apps", APPS_DEFAULT)))
    imagenes = _validar_imagenes(a.get("images"))
    if nuevo and not padre:
        cwd, modo = _resolver_cwd(a.get("cwd"))
    else:
        cwd, modo = _resolver_cwd(previo.get("cwd") if previo.get("mode") != "chat" else None)

    with tempfile.TemporaryDirectory(prefix="codex-mcp-") as tmp:
        esquema = None
        if a.get("schema"):
            esquema = Path(tmp) / "schema.json"
            esquema.write_text(json.dumps(a["schema"]), encoding="utf-8")
        cmd = armar_comando(sub, modelo, esfuerzo, sandbox, busqueda,
                            cwd=cwd if sub == [] else None, esquema=esquema, imagenes=imagenes,
                            conectores=conectores)
        mensaje = prompt
        if modo == "agente" and (nuevo or sandbox != previo.get("sandbox")):
            mensaje = preambulo(cwd, sandbox) + prompt
        # El modelo puede decir «corregí» sin haber tocado nada: lo que cambió lo dice git.
        antes = await asyncio.to_thread(estado_git, cwd) if sandbox == "workspace-write" else None
        out, err, rc, segundos = await correr(cmd, mensaje, cwd, _clamp_timeout(a.get("timeout")))

    estado = parsear_eventos(out)
    if sandbox == "workspace-write":
        estado["verificacion"] = cambios_git(antes, await asyncio.to_thread(estado_git, cwd))
    if "[timeout]" in err:
        estado["errores"].append(err.strip().splitlines()[-1])
    elif not estado["thread_id"] and rc != 0:
        cola = [l for l in err.splitlines() if l.strip() and "Reading prompt from stdin" not in l]
        estado["errores"].append(" | ".join(cola[-3:]) or f"codex salió con {rc}")
    # Un turno fallido (modelo fuera del plan, cuota) no cuenta ni abre thread.
    if estado["thread_id"] and estado["completo"]:
        meta = {"model": modelo, "effort": esfuerzo, "sandbox": sandbox, "search": busqueda,
                "apps": conectores,
                "mode": modo, "cwd": str(cwd) if modo == "agente" else None}
        if padre:
            meta["parent"] = padre
        registrar_turno(estado["thread_id"], meta, prompt, nuevo)
    return formatear(estado, modelo, esfuerzo, sandbox, segundos, bool(esquema))


def _previo(thread_id: str) -> dict:
    previo = leer_indice().get(thread_id)
    if previo:
        return previo
    meta = meta_de_registro(thread_id)
    if not meta:
        raise ValueError(f"no conozco el thread {thread_id}: llamá a `threads` para ver los abiertos")
    # Fuera del índice (otro cliente, o un ask que venció): sin sandbox conocido el
    # preámbulo se reinyectaría en cada reply.
    chat = Path(meta["cwd"]).resolve() == CHAT_DIR.resolve()
    return {**meta, "mode": "chat" if chat else "agente", "sandbox": "read-only"}


def catalogo() -> list:
    proc = subprocess.run([str(CODEX), "debug", "models"], capture_output=True, text=True,
                          timeout=60, stdin=subprocess.DEVNULL, env=_ENV)
    return json.loads(proc.stdout).get("models", [])


def tool_models(a: dict) -> str:
    if not _hay_codex():
        return SIN_CODEX
    completo = catalogo()
    modelos = completo if a.get("all") else [m for m in completo if m.get("visibility") == "list"]
    lineas = [f"Modelos habilitados en el plan actual (default {MODELO_DEFAULT}/{ESFUERZO_DEFAULT}):"]
    for m in sorted(modelos, key=lambda m: m.get("priority", 99)):
        esfuerzos = "/".join(l["effort"] for l in m.get("supported_reasoning_levels", []))
        marca = " ← default" if m["slug"] == MODELO_DEFAULT else ""
        oculto = " [oculto]" if m.get("visibility") != "list" else ""
        lineas.append(f"- {m['slug']}{marca}{oculto}: {m.get('description', '')} "
                      f"· esfuerzo {esfuerzos} (default {m.get('default_reasoning_level')}) "
                      f"· contexto {m.get('context_window')}")
    if MODELO_DEFAULT not in {m["slug"] for m in completo}:
        lineas.append(f"⚠ el default {MODELO_DEFAULT} no está en el catálogo: pasá `model` explícito.")
    return "\n".join(lineas)


def tool_threads(a: dict) -> str:
    indice = leer_indice()
    if not indice:
        return "No hay threads abiertos desde este MCP."
    orden = sorted(indice.items(), key=lambda kv: kv[1].get("updated", ""), reverse=True)
    lineas = []
    for tid, t in orden[: int(a.get("limit", 20))]:
        donde = t.get("cwd") or "chat"
        padre = f" · fork de {t['parent']}" if t.get("parent") else ""
        lineas.append(f"- {tid} · {t.get('updated', '')} · {t.get('turns', 0)} turnos · "
                      f"{t.get('model')}/{t.get('effort')} · {donde}{padre}\n    {t.get('title', '')}")
    return "\n".join(lineas)


def tool_forget(a: dict) -> str:
    if not _hay_codex():
        return SIN_CODEX
    tid = a["thread_id"]
    motivo = ""
    for intento in range(2):
        if intento:
            time.sleep(3)  # recién terminado un turno, Codex puede tener el thread tomado
        try:
            proc = subprocess.run([str(CODEX), "delete", "--force", tid], capture_output=True, text=True,
                                  timeout=60, stdin=subprocess.DEVNULL, env=_ENV)
        except (OSError, subprocess.TimeoutExpired) as e:
            motivo = str(e)
            continue
        if proc.returncode == 0:
            motivo = ""
            break
        motivo = (proc.stderr or proc.stdout).strip()
    with indice_bloqueado() as indice:
        estaba = indice.pop(tid, None)
    borrado = f"Codex no lo borró: {motivo}" if motivo else "registro de Codex borrado"
    return f"{tid}: {'quitado del índice' if estaba else 'no estaba en el índice'} · {borrado}"


def tool_status(_a: dict) -> str:
    if not _hay_codex():
        return "Codex: NO encontrado (extensión ChatGPT de VSCode, `npm i -g @openai/codex` o codex_bin)."

    def sale(*cmd):
        p = subprocess.run([str(CODEX), *cmd], capture_output=True, text=True, timeout=30,
                           stdin=subprocess.DEVNULL, env=_ENV)
        return (p.stdout or p.stderr).strip()

    return "\n".join([
        f"instancia: {SERVER_LABEL} (codex-mcp {VERSION})",
        f"binario: {CODEX}",
        f"versión: {sale('--version')}",
        f"sesión: {sale('login', 'status')}",
        f"default: {MODELO_DEFAULT}/{ESFUERZO_DEFAULT} · timeout {TIMEOUT_DEFAULT} s",
        f"escritura del agente: {'habilitada (allow_write)' if ALLOW_WRITE else 'BLOQUEADA (solo read-only)'}",
        f"conectores de la cuenta (apps): {'encendidos' if APPS_DEFAULT else 'apagados'} por defecto",
        f"estado: {STATE_DIR} · {len(leer_indice())} threads",
    ])


@app.list_tools()
async def list_tools() -> list[types.Tool]:
    escritura = "habilitado" if ALLOW_WRITE else "BLOQUEADO (requiere allow_write)"
    comunes = {
        "model": {"type": "string",
                  "description": f"Slug del modelo (default {MODELO_DEFAULT}). Los habilitados en el plan: tool `models`."},
        "effort": {"type": "string",
                   "description": f"Razonamiento: low, medium, high, xhigh, max, ultra (según el modelo; default {ESFUERZO_DEFAULT})."},
        "images": {"type": "array", "items": {"type": "string"},
                   "description": "Rutas de imágenes a adjuntar al mensaje."},
        "search": {"type": "boolean", "description": "Búsqueda web en vivo (default false)."},
        "apps": {"type": "boolean",
                 "description": ("Conectores de la cuenta de ChatGPT, focusyn incluido "
                                 f"(default {str(APPS_DEFAULT).lower()}). false = Codex base, sin ninguno. "
                                 "El thread lo hereda.")},
        "timeout": {"type": "integer",
                    "description": f"Segundos para el turno (default {TIMEOUT_DEFAULT}, máx {TIMEOUT_MAX})."},
    }
    return [
        types.Tool(
            name="ask",
            description=(
                "Abre una conversación nueva con un modelo de ChatGPT vía Codex y devuelve la respuesta "
                "con su thread_id (para seguirla con `reply`). Codex NO ve esta conversación ni el proyecto: "
                "el prompt tiene que traer todo el contexto. Sin `cwd` es chat puro en un directorio vacío; "
                "con `cwd` es el agente de Codex, que lee archivos y corre comandos ahí. "
                f"Escritura en el cwd (sandbox workspace-write): {escritura}. "
                "En los dos modos Codex tiene los conectores de la cuenta de ChatGPT (p. ej. focusyn, "
                "con lectura Y escritura del vault): el sandbox no los limita, así que pedile "
                "explícitamente que no escriba si no querés que lo haga."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "prompt": {"type": "string", "description": "El mensaje completo, con todo el contexto que necesite."},
                    "cwd": {"type": "string", "description": "Directorio de trabajo del agente (omitir = chat puro)."},
                    "sandbox": {"type": "string", "enum": list(SANDBOXES),
                                "description": "read-only (default) o workspace-write (requiere allow_write)."},
                    "schema": {"type": "object",
                               "description": "JSON Schema de la respuesta final: Codex devuelve JSON que lo cumple."},
                    **comunes,
                },
                "required": ["prompt"],
            },
        ),
        types.Tool(
            name="reply",
            description=("Continúa un thread: Codex recuerda toda la conversación. Hereda modelo, esfuerzo, "
                         "sandbox y cwd del thread salvo que se pasen; cambiar `model` sirve para que otro "
                         "modelo siga la misma charla."),
            inputSchema={
                "type": "object",
                "properties": {
                    "thread_id": {"type": "string"},
                    "prompt": {"type": "string"},
                    "sandbox": {"type": "string", "enum": list(SANDBOXES)},
                    "schema": {"type": "object"},
                    **comunes,
                },
                "required": ["thread_id", "prompt"],
            },
        ),
        types.Tool(
            name="fork",
            description="Bifurca un thread en uno nuevo (mismo historial) y le manda un mensaje; el original no cambia.",
            inputSchema={
                "type": "object",
                "properties": {"thread_id": {"type": "string"}, "prompt": {"type": "string"}, **comunes},
                "required": ["thread_id", "prompt"],
            },
        ),
        types.Tool(
            name="review",
            description=("Code review del agente de Codex sobre un repo git: cambios sin commitear, contra una "
                         "rama base o de un commit. Solo lectura."),
            inputSchema={
                "type": "object",
                "properties": {
                    "cwd": {"type": "string", "description": "Raíz del repo."},
                    "base": {"type": "string", "description": "Rama base (ej: master)."},
                    "commit": {"type": "string", "description": "SHA a revisar."},
                    "prompt": {"type": "string", "description": "Instrucciones extra para el review (opcional)."},
                    "model": comunes["model"], "effort": comunes["effort"], "timeout": comunes["timeout"],
                    "apps": comunes["apps"],
                },
                "required": ["cwd"],
            },
        ),
        types.Tool(
            name="models",
            description=("Modelos habilitados AHORA en el plan de ChatGPT del usuario, con sus niveles de "
                         "esfuerzo y contexto. Cambia con el plan: consultalo antes de elegir modelo."),
            inputSchema={"type": "object", "properties": {
                "all": {"type": "boolean", "description": "Incluir los ocultos (default false)."}}},
        ),
        types.Tool(
            name="threads",
            description="Lista las conversaciones abiertas desde este MCP, la más reciente primero.",
            inputSchema={"type": "object", "properties": {"limit": {"type": "integer", "default": 20}}},
        ),
        types.Tool(
            name="forget",
            description="Borra un thread: del índice y su registro de sesión en Codex. No se puede deshacer.",
            inputSchema={"type": "object", "properties": {"thread_id": {"type": "string"}},
                         "required": ["thread_id"]},
        ),
        types.Tool(
            name="status",
            description="Binario, versión y sesión de Codex, defaults y gates de la instancia.",
            inputSchema={"type": "object", "properties": {}},
        ),
    ]


async def _con_lock(thread_id: str, coro):
    lock = _LOCKS.setdefault(thread_id, asyncio.Lock())
    async with lock:
        return await coro


def objetivo_review(a: dict):
    """→ (flags, frase). La CLI no acepta --uncommitted/--base/--commit junto con un
    [PROMPT] (verificado en 0.162): con instrucciones extra, el objetivo va en el texto."""
    if a.get("commit"):
        return ["--commit", a["commit"]], f"Revisá el commit {a['commit']}."
    if a.get("base"):
        return ["--base", a["base"]], f"Revisá los cambios de la rama actual contra {a['base']}."
    return ["--uncommitted"], "Revisá los cambios sin commitear: staged, unstaged y untracked."


async def tool_review(a: dict) -> str:
    if not _hay_codex():
        return SIN_CODEX
    cwd, _ = _resolver_cwd(a.get("cwd"))
    flags, frase = objetivo_review(a)
    instrucciones = (a.get("prompt") or "").strip()
    modelo = a.get("model") or MODELO_DEFAULT
    esfuerzo = a.get("effort") or ESFUERZO_DEFAULT
    cmd = armar_comando(["review"] + ([] if instrucciones else flags), modelo, esfuerzo,
                        "read-only", False, conectores=bool(a.get("apps", APPS_DEFAULT)))
    prompt = f"{frase}\n\n{instrucciones}" if instrucciones else ""
    if not prompt:
        cmd.remove("-")
    out, err, rc, segundos = await correr(cmd, prompt, cwd, _clamp_timeout(a.get("timeout")))
    estado = parsear_eventos(out)
    if not estado["completo"] and not estado["errores"]:
        cola = [l for l in err.splitlines() if l.strip()]
        estado["errores"].append(" | ".join(cola[-3:]) or f"codex salió con {rc}")
    return formatear(estado, modelo, esfuerzo, "read-only", segundos, False)


@app.call_tool()
async def call_tool(name: str, arguments: dict) -> list[types.TextContent]:
    a = arguments or {}
    try:
        if name == "ask":
            output = await turno([], a, {}, nuevo=True)
        elif name == "reply":
            tid = a["thread_id"]
            output = await _con_lock(tid, turno(["resume", tid], a, _previo(tid), nuevo=False))
        elif name == "fork":
            # Con el lock del padre: no copiar un registro que un reply está escribiendo.
            tid = a["thread_id"]
            output = await _con_lock(tid, turno(["fork", tid], a, _previo(tid), nuevo=True, padre=tid))
        elif name == "review":
            output = await tool_review(a)
        elif name in ("models", "threads", "forget", "status"):
            # Síncronas (subprocess, flock, sleep): fuera del event loop.
            sincronas = {"models": tool_models, "threads": tool_threads,
                         "forget": tool_forget, "status": tool_status}
            output = await asyncio.to_thread(sincronas[name], a)
        else:
            output = f"Tool desconocido: {name}"
    except (ValueError, KeyError, OSError, subprocess.SubprocessError) as e:
        output = f"[error] {e}"
    return [types.TextContent(type="text", text=output)]


async def main():
    async with stdio_server() as (read_stream, write_stream):
        await app.run(read_stream, write_stream, app.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
