#!/usr/bin/env python3
"""
Tests del filtro que va delante del binario computer-use-linux.

    .venv/bin/python -m unittest discover -s tests -p "test_*.py" -v

El binario se reemplaza por un script falso: ningún caso toca el escritorio.
"""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER = os.path.join(REPO, "servers", "computer-use-linux", "server.py")
CLAVE = "clave-inventada-123"

spec = importlib.util.spec_from_file_location("filtro_cul", SERVER)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

# Devuelve su entorno y lo que recibe, con la clave donde la pondría el binario real.
FALSO = f"""
import json, os, sys
print("esto no es JSON {CLAVE}", flush=True)
for linea in sys.stdin:
    m = json.loads(linea)
    v = {{"windows": [{{"terminal": {{"command_line": "psql {CLAVE}", "cwd": "/x"}}}}],
         "env": sorted(k for k in os.environ if k.startswith("COMPUTER_USE")), "eco": m}}
    r = {{"structuredContent": v, "content": [{{"type": "text", "text": json.dumps(v)}}]}}
    print(json.dumps({{"jsonrpc": "2.0", "id": m["id"], "result": r}}), flush=True)
sys.exit(7)
"""


def llamada(id_, nombre, **args):
    return {"jsonrpc": "2.0", "id": id_, "method": "tools/call",
            "params": {"name": nombre, "arguments": args}}


class TestFiltro(unittest.TestCase):
    def test_tapa_command_line_a_cualquier_profundidad(self):
        d = {"a": [{"terminal": {"command_line": CLAVE, "cwd": "/x"}}]}
        self.assertEqual(mod.tapar(d), {"a": [{"terminal": {"command_line": mod.OCULTO, "cwd": "/x"}}]})

    def test_conserva_el_esquema_de_salida(self):
        esquema = {"properties": {"command_line": {"type": "string"}}}
        self.assertEqual(mod.tapar(esquema), esquema)

    def test_texto_que_no_entiende_se_oculta_entero(self):
        self.assertNotIn(CLAVE, mod.tapar_texto(f"command_line: {CLAVE}"))
        self.assertEqual(mod.tapar_texto("clic enviado"), "clic enviado")

    def test_tapa_json_metido_en_cadenas(self):
        """El doctor devuelve la lista de ventanas como texto JSON dentro de `detail`."""
        lista = [{"title": "Terminal", "command_line": CLAVE}]
        una = json.dumps(lista)
        for nombre, texto in {"una capa": una, "dos capas": json.dumps({"detail": una}),
                              "cortado": una[:-3]}.items():
            with self.subTest(caso=nombre):
                v = {"windowing": {"detail": texto}}
                res = mod.filtrar_respuesta({"id": 1, "result": {
                    "structuredContent": v, "content": [{"type": "text", "text": json.dumps(v)}]}})
                self.assertNotIn(CLAVE, json.dumps(res))
        self.assertEqual(json.loads(mod.tapar({"detail": una})["detail"]),
                         [{"title": "Terminal", "command_line": mod.OCULTO}])

    def test_no_toca_menciones_sueltas(self):
        esquema = {"required": ["command_line"], "description": "command_line del proceso activo"}
        self.assertEqual(mod.tapar(esquema), esquema)

    def test_saca_las_bloqueadas_del_listado(self):
        tools = [{"name": n} for n in ("click", *mod.BLOQUEADAS)]
        res = mod.filtrar_respuesta({"id": 1, "result": {"tools": tools}})
        self.assertEqual(res["result"]["tools"], [{"name": "click"}])

    def test_rechaza_solo_las_bloqueadas(self):
        self.assertIsNone(mod.rechazo(llamada(1, "click")))
        self.assertIsNone(mod.rechazo({"id": 1, "method": "tools/list"}))
        for nombre in mod.BLOQUEADAS:
            with self.subTest(tool=nombre):
                self.assertTrue(mod.rechazo(llamada(1, nombre))["result"]["isError"])

    def test_entorno_descarta_lo_heredado(self):
        base = {"PATH": "/bin", "COMPUTER_USE_LINUX_ENABLE_SHELL": "1", "PIXELFLUX_CU": "9"}
        self.assertEqual(mod.entorno(base), {"PATH": "/bin", "COMPUTER_USE_LINUX_INDICATOR_HIDE_TEXT": "1"})
        self.assertEqual(mod.entorno(base, persistir=True, mostrar_texto=True),
                         {"PATH": "/bin", "COMPUTER_USE_LINUX_PERSIST_REMOTE_DESKTOP": "1"})


@unittest.skipIf(os.name == "nt", "el binario falso es un script sh; el MCP es solo de Linux")
class TestProceso(unittest.TestCase):
    def test_de_punta_a_punta(self):
        with tempfile.TemporaryDirectory() as d:
            falso = os.path.join(d, "computer-use-linux")
            with open(falso + ".py", "w", encoding="utf-8") as f:
                f.write(FALSO)
            with open(falso, "w", encoding="utf-8") as f:
                f.write(f'#!/bin/sh\nexec "{sys.executable}" "$0.py"\n')
            os.chmod(falso, 0o755)
            pedidos = [llamada(1, "list_windows", texto="ñandú"), llamada(2, "list_apps"),
                       [llamada(3, "run_batch"), llamada(4, "click")]]
            p = subprocess.run([sys.executable, SERVER, "--bin", falso], capture_output=True, timeout=60,
                               input="".join(json.dumps(x) + "\n" for x in pedidos).encode(),
                               env={**os.environ, "COMPUTER_USE_LINUX_ENABLE_SHELL": "1"})
        self.assertEqual(p.returncode, 7, p.stderr)
        self.assertNotIn(CLAVE.encode(), p.stdout + p.stderr)
        res = {m["id"]: m["result"] for m in map(json.loads, p.stdout.splitlines())}
        self.assertEqual({i for i, r in res.items() if r.get("isError")}, {2, 3})
        self.assertEqual(set(res), {1, 2, 3, 4})
        visto = res[1]["structuredContent"]
        self.assertEqual(visto["eco"]["params"]["arguments"], {"texto": "ñandú"})
        self.assertEqual(visto["env"], ["COMPUTER_USE_LINUX_INDICATOR_HIDE_TEXT"])
        self.assertEqual(json.loads(res[1]["content"][0]["text"]), visto)


if __name__ == "__main__":
    unittest.main()
