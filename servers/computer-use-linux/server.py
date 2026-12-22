#!/usr/bin/env python3
"""Filtro stdio delante del binario computer-use-linux. Versión 0.1.1, solo stdlib.

El binario devuelve la línea de comandos completa de procesos y terminales, y ahí viajan
claves. Aprobar la llamada no evita que salgan: se tapan acá, antes del transcript.
"""

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import threading

BLOQUEADAS = {
    "list_apps": "devuelve los argumentos completos de los procesos; usar list_windows",
    "run_batch": "ejecuta varias acciones con una sola confirmación; llamarlas de a una",
    "run_shell": "ejecuta comandos fuera de los permisos de Bash; usar Bash",
    "js": "ejecuta código fuera de los permisos de Bash",
    "js_reset": "ejecuta código fuera de los permisos de Bash",
}
OCULTO = "[oculto]"
# La clave seguida de «:», escapada o no: una mención suelta aparece en los esquemas.
CAMPO_JSON = re.compile(r'command_line\\*"\s*:')
PREFIJOS_ENV = ("COMPUTER_USE_LINUX_", "PIXELFLUX_CU")


def tapar(x):
    if isinstance(x, dict):
        return {k: OCULTO if k == "command_line" and isinstance(v, str) else tapar(v)
                for k, v in x.items()}
    if isinstance(x, list):
        return [tapar(v) for v in x]
    return tapar_texto(x) if isinstance(x, str) and CAMPO_JSON.search(x) else x


def tapar_texto(texto):
    if "command_line" not in texto:
        return texto
    try:
        return json.dumps(tapar(json.loads(texto)), ensure_ascii=False)
    except ValueError:
        return "[respuesta oculta: traía command_line en un formato que el filtro no entiende]"


def filtrar_respuesta(msg):
    """Mensaje del binario → lo que puede ver el cliente."""
    msg = tapar(msg)
    res = msg.get("result")
    if not isinstance(res, dict):
        return msg
    if isinstance(res.get("tools"), list):
        res["tools"] = [t for t in res["tools"] if t.get("name") not in BLOQUEADAS]
    if isinstance(res.get("instructions"), str):
        res["instructions"] += (" En esta instalación un filtro bloquea " + ", ".join(BLOQUEADAS)
                                + f" y reemplaza command_line por {OCULTO}.")
    for c in res.get("content") or []:
        if isinstance(c, dict) and isinstance(c.get("text"), str):
            c["text"] = tapar_texto(c["text"])
    return msg


def rechazo(msg):
    """Respuesta de error si el pedido llama a una tool bloqueada; None si puede pasar."""
    params = msg.get("params")
    nombre = params.get("name") if isinstance(params, dict) else None
    if msg.get("method") != "tools/call" or nombre not in BLOQUEADAS:
        return None
    texto = f"{nombre} está bloqueada en esta instalación: {BLOQUEADAS[nombre]}."
    return {"jsonrpc": "2.0", "id": msg.get("id"),
            "result": {"content": [{"type": "text", "text": texto}], "isError": True}}


def entorno(base, persistir=False, mostrar_texto=False):
    """Descarta la configuración heredada: un ENABLE_SHELL=1 exportado encendería run_shell."""
    env = {k: v for k, v in base.items() if not k.startswith(PREFIJOS_ENV)}
    if persistir:
        env["COMPUTER_USE_LINUX_PERSIST_REMOTE_DESKTOP"] = "1"
    if not mostrar_texto:
        env["COMPUTER_USE_LINUX_INDICATOR_HIDE_TEXT"] = "1"
    return env


def mensajes(flujo, origen):
    """Objetos JSON-RPC de un flujo por líneas. Lo que no se puede leer no pasa."""
    for linea in iter(flujo.readline, b""):
        if not linea.strip():
            continue
        try:
            dato = json.loads(linea)
        except ValueError:
            print(f"[filtro] línea ilegible del {origen}, descartada", file=sys.stderr)
            continue
        yield from (m for m in (dato if isinstance(dato, list) else [dato]) if isinstance(m, dict))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--bin", default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                 "computer-use-linux"))
    p.add_argument("--persist-portal-grants", action="store_true")
    p.add_argument("--show-typed-text", action="store_true")
    a = p.parse_args()

    hijo = subprocess.Popen([a.bin, "mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            env=entorno(os.environ, a.persist_portal_grants, a.show_typed_text))
    signal.signal(signal.SIGTERM, lambda *_: hijo.terminate())
    candado = threading.Lock()

    def escribir(flujo, msg):
        flujo.write(json.dumps(msg, ensure_ascii=False).encode() + b"\n")
        flujo.flush()

    def al_cliente(msg):
        with candado:
            escribir(sys.stdout.buffer, msg)

    def pedidos():
        try:
            for msg in mensajes(sys.stdin.buffer, "cliente"):
                negado = rechazo(msg)
                if negado:
                    al_cliente(negado)
                else:
                    escribir(hijo.stdin, msg)
            hijo.stdin.close()
        except OSError:
            hijo.terminate()

    threading.Thread(target=pedidos, daemon=True).start()
    try:
        for msg in mensajes(hijo.stdout, "binario"):
            al_cliente(filtrar_respuesta(msg))
    except OSError:
        hijo.terminate()
    rc = hijo.wait()
    # os._exit: el hilo de pedidos puede seguir bloqueado leyendo stdin.
    os._exit(rc if rc >= 0 else 128 - rc)


if __name__ == "__main__":
    main()
