#!/usr/bin/env python3
"""
Tests del filtro que va delante del binario computer-use-linux.

    .venv/bin/python -m unittest discover -s tests -p "test_*.py" -v

El binario se reemplaza por un script falso: ningún caso toca el escritorio.
"""

import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER = os.path.join(REPO, "servers", "computer-use-linux", "server.py")
CLAVE = "clave-inventada-123"
CODIGO = "4/0AxInventado-codigoFalso"
MARCA = r"\[oculto:\w+#\d+\]"

spec = importlib.util.spec_from_file_location("filtro_cul", SERVER)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

NAUTILUS, TERMINAL, EDITOR, CLAVES, CHROME = 1, 2, 3, 4, 5
VENTANAS = [
    {"window_id": NAUTILUS, "app_id": "org.gnome.Nautilus.desktop", "wm_class": "org.gnome.Nautilus", "pid": 10, "title": "Carpeta personal"},
    {"window_id": TERMINAL, "app_id": "org.gnome.Ptyxis.desktop", "wm_class": "org.gnome.Ptyxis", "pid": 20, "title": "~",
     "terminal": {"active_process": {"command_line": f"psql {CLAVE}", "cwd": "/x"}}},
    {"window_id": EDITOR, "app_id": "code_code.desktop", "wm_class": "code_code", "pid": 30, "title": "x - Visual Studio Code"},
    {"window_id": CLAVES, "app_id": "org.keepassxc.KeePassXC.desktop", "wm_class": "keepassxc", "pid": 40, "title": "KeePassXC"},
    {"window_id": CHROME, "app_id": "google-chrome.desktop", "wm_class": "google-chrome", "pid": 50,
     "title": f"localhost:7005/?state=EstadoInventado&iss=https://accounts.google.com&code={CODIGO} - Google Chrome"},
]

# Lista ventanas y tools, y devuelve su entorno y lo que recibe.
FALSO = f"""
import json, os, sys
VENTANAS = {VENTANAS!r}
TOOLS = [{{"name": n, "description": "password: fijo del binario", "inputSchema": {{"type": "object"}}}}
         for n in ("list_windows", "click", "type_text", "setup_accessibility", "list_apps", "run_shell")]
print("esto no es JSON {CLAVE}", flush=True)
for linea in sys.stdin:
    m = json.loads(linea)
    nombre = (m.get("params") or {{}}).get("name")
    if m.get("method") == "tools/list":
        r = {{"tools": TOOLS}}
    else:
        v = {{"windows": VENTANAS}} if nombre == "list_windows" else {{
            "env": sorted(k for k in os.environ if k.startswith("COMPUTER_USE")), "eco": m}}
        r = {{"structuredContent": v, "content": [{{"type": "text", "text": json.dumps(v)}}]}}
    print(json.dumps({{"jsonrpc": "2.0", "id": m["id"], "result": r}}), flush=True)
sys.exit(7)
"""


def llamada(id_, nombre, **args):
    return {"jsonrpc": "2.0", "id": id_, "method": "tools/call",
            "params": {"name": nombre, "arguments": args}}


def con_ventanas(**kw):
    """Un Estado que ya vio la lista de ventanas."""
    e = mod.Estado(**kw)
    e.anotar(0, "list_windows", {})
    e.aprender({"id": 0, "result": {"structuredContent": {"windows": VENTANAS}}})
    return e


class TestSecretos(unittest.TestCase):
    def test_tapa_command_line_a_cualquier_profundidad(self):
        d = {"a": [{"terminal": {"command_line": CLAVE, "cwd": "/x"}}]}
        terminal = mod.tapar(d)["a"][0]["terminal"]
        self.assertRegex(terminal["command_line"], r"^\[oculto:command_line#\d+\]$")
        self.assertEqual(terminal["cwd"], "/x")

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
        adentro = json.loads(mod.tapar({"detail": una})["detail"])[0]
        self.assertEqual(adentro["title"], "Terminal")
        self.assertRegex(adentro["command_line"], MARCA)

    def test_no_toca_menciones_sueltas(self):
        esquema = {"required": ["command_line"], "description": "command_line del proceso activo"}
        self.assertEqual(mod.tapar(esquema), esquema)

    def test_un_titulo_con_un_codigo_oauth_sale_tapado(self):
        """Visto en el escritorio real: la URL del callback, con su `code`, era el título de una ventana."""
        v = {"windows": VENTANAS}
        res = mod.filtrar_respuesta({"id": 1, "result": {"structuredContent": v, "content": [{"type": "text", "text": json.dumps(v)}]}})
        crudo = json.dumps(res)
        for secreto in (CODIGO, "EstadoInventado", CLAVE):
            self.assertNotIn(secreto, crudo)
        titulo = json.loads(res["result"]["content"][0]["text"])["windows"][-1]["title"]
        self.assertRegex(titulo, r"^localhost:7005/\?state=\[oculto:state#\d+\]&iss=https://accounts\.google\.com"
                                 r"&code=\[oculto:code#\d+\] - Google Chrome$")

    def test_el_json_sigue_valido_aunque_una_clave_parezca_credencial(self):
        """Aplicado al JSON crudo, el patrón se comería el valor de `"is_password": false`."""
        arbol = {"nodes": [{"is_password": False, "password_field": True, "name": "Clave", "text": "token=abcdef123456"}]}
        res = mod.filtrar_respuesta({"id": 1, "result": {"content": [{"type": "text", "text": json.dumps(arbol)}]}})
        nodo = json.loads(res["result"]["content"][0]["text"])["nodes"][0]
        self.assertEqual((nodo["is_password"], nodo["password_field"]), (False, True))
        self.assertRegex(nodo["text"], r"^token=\[oculto:token#\d+\]$")

    def test_en_un_json_la_clave_delata_al_valor(self):
        """Una página que muestra `{"password": "x"}` llega como texto JSON: nombre y valor van separados."""
        pagina = json.dumps({"password": "hunter2-inventada", "client_secret": "GOCSPX-inventado", "api_key": "k-1234",
                             "has_token": "true", "pin": "ab", "user": "ana"})
        limpio = json.loads(mod.tapar({"text": pagina})["text"])
        for clave in ("password", "client_secret", "api_key"):
            self.assertRegex(limpio[clave], MARCA, clave)
        self.assertEqual((limpio["has_token"], limpio["pin"], limpio["user"]), ("true", "ab", "ana"))

    def test_un_valor_que_empieza_como_un_literal_tambien_se_tapa(self):
        self.assertRegex(mod.tapar_secretos("password: none-of-your-business"), r"^password: " + MARCA + "$")
        for texto in ('{"is_password": false}', "has_token: true", "secret=null, x", "token: undefined)"):
            self.assertEqual(mod.tapar_secretos(texto), texto)

    def test_los_identificadores_que_el_agente_devuelve_no_se_tocan(self):
        """Un object_ref o un snapshot_id tapados dejarían al agente sin poder nombrar el elemento."""
        raro = "x9Kd82LmQp47Zt1Wc6Rb3Yn5Vf0Hs8Jg2Ua"
        nodo = {"object_ref": raro, "snapshot_id": raro, "element_identifier": raro, "name": raro}
        limpio = mod.tapar(nodo)
        self.assertEqual({k: limpio[k] for k in ("object_ref", "snapshot_id", "element_identifier")},
                         {k: raro for k in ("object_ref", "snapshot_id", "element_identifier")})
        self.assertRegex(limpio["name"], MARCA)

    def test_esquemas_e_imagenes_no_se_tocan(self):
        tools = [{"name": "click", "description": "password: fijo del binario"}]
        self.assertEqual(mod.filtrar_respuesta({"id": 1, "result": {"tools": list(tools)}})["result"]["tools"][0], tools[0])
        imagen = {"type": "image", "data": "token=abcdef123456", "mimeType": "image/png"}
        self.assertEqual(mod.tapar({"content": [imagen]}), {"content": [imagen]})

    def test_texto_normal_queda_igual(self):
        for texto in ("Carpeta personal", "Surgicx UI - Google Chrome", "http://localhost:3230/suri2/optimizada"):
            self.assertEqual(mod.tapar_texto(texto), texto)


class TestListado(unittest.TestCase):
    def test_saca_las_bloqueadas_suma_profile_y_marca_las_que_preguntan(self):
        tools = [{"name": n} for n in ("click", "setup_accessibility", *mod.BLOQUEADAS)]
        res = mod.filtrar_respuesta({"id": 1, "result": {"tools": tools}})["result"]["tools"]
        self.assertEqual([t["name"] for t in res], ["click", "setup_accessibility", "profile", "reveal"])
        marcadas = {t["name"] for t in res if (t.get("_meta") or {}).get("anthropic/requiresUserInteraction")}
        self.assertEqual(marcadas, {"setup_accessibility", "profile", "reveal"})

    def test_rechaza_las_bloqueadas(self):
        e = mod.Estado()
        self.assertIsNone(mod.atender({"id": 1, "method": "tools/list"}, e))
        for nombre in mod.BLOQUEADAS:
            with self.subTest(tool=nombre):
                self.assertTrue(mod.atender(llamada(1, nombre), e)["result"]["isError"])

    def test_un_argumento_con_otra_forma_no_tumba_el_filtro(self):
        """Sin esto la excepción mataba el hilo de pedidos y el MCP quedaba colgado sin responder."""
        e = con_ventanas()
        for args in ({"window_id": [NAUTILUS]}, {"app_id": 123}, {"window_id": {"x": 1}}):
            with self.subTest(args=args):
                self.assertTrue(mod.atender(llamada(1, "click", **args), e)["result"]["isError"])
        self.assertTrue(mod.atender(llamada(2, "profile", set="apps", apps=5, reason="un apps que no es lista"), e)["result"]["isError"])

    def test_entorno_descarta_lo_heredado(self):
        base = {"PATH": "/bin", "COMPUTER_USE_LINUX_ENABLE_SHELL": "1", "PIXELFLUX_CU": "9"}
        self.assertEqual(mod.entorno(base), {"PATH": "/bin", "COMPUTER_USE_LINUX_INDICATOR_HIDE_TEXT": "1"})
        self.assertEqual(mod.entorno(base, persistir=True, mostrar_texto=True),
                         {"PATH": "/bin", "COMPUTER_USE_LINUX_PERSIST_REMOTE_DESKTOP": "1"})


class TestPerfiles(unittest.TestCase):
    """«lectura» no pregunta y no actúa; `profile` habilita apps una vez por sesión."""

    def test_leer_una_ventana_comun_no_pide_nada(self):
        e = con_ventanas()
        for tool, args in (("doctor", {}), ("list_windows", {}), ("focused_window", {}),
                           ("get_app_state", {"window_id": NAUTILUS}), ("get_app_state", {"window_id": CHROME})):
            self.assertIsNone(e.juzgar(tool, args), (tool, args))

    def test_el_contenido_de_una_terminal_o_del_editor_pide_el_escritorio(self):
        """Ahí es donde más fácil hay una clave a la vista: un `cat .env`, un archivo abierto."""
        e = con_ventanas()
        for ventana in (TERMINAL, EDITOR):
            for tool in ("get_app_state", "get_tree_page", "screenshot"):
                with self.subTest(ventana=ventana, tool=tool):
                    self.assertIn('set="escritorio"', e.juzgar(tool, {"window_id": ventana}))
        e.perfil({"set": "escritorio", "reason": "revisar lo que imprimió el build"})
        self.assertIsNone(e.juzgar("get_app_state", {"window_id": TERMINAL}))
        self.assertIn("no se opera", e.juzgar("type_text", {"window_id": TERMINAL, "text": "x"}))

    def test_leer_sin_decir_que_ventana_no_pasa(self):
        """El árbol de «la ventana enfocada» podría ser el de la terminal o el de una app de claves."""
        e = con_ventanas()
        self.assertIn("window_id", e.juzgar("get_app_state", {}))
        self.assertIn("window_id", e.juzgar("get_tree_page", {}))
        e.anotar(3, "get_app_state", {"window_id": NAUTILUS})
        e.aprender({"id": 3, "result": {"content": []}})
        self.assertIsNone(e.juzgar("get_tree_page", {"offset": 50}), "pagina el árbol que ya se leyó")

    def test_actuar_pide_el_perfil_nombrando_la_app(self):
        e = con_ventanas()
        for tool in ("click", "type_text", "press_key", "set_value", "perform_action", "scroll", "drag",
                     "activate_window", "move_window", "resize_window", "screenshot", "tool_del_futuro"):
            with self.subTest(tool=tool):
                self.assertRegex(e.juzgar(tool, {"window_id": NAUTILUS}), r'`profile` con set="apps", apps=\["org\.gnome\.nautilus"\]')

    def test_una_aprobacion_habilita_esa_app_y_solo_esa(self):
        e = con_ventanas()
        texto, error = e.perfil({"set": "apps", "apps": ["Nautilus"], "reason": "ordenar la carpeta de descargas"})
        self.assertFalse(error)
        self.assertIn("nautilus", texto)
        for args in ({"window_id": NAUTILUS}, {"pid": 10}, {"app_id": "org.gnome.Nautilus"}, {"wm_class": "org.gnome.Nautilus"}):
            self.assertIsNone(e.juzgar("click", args), args)
        self.assertIn("google-chrome", e.juzgar("click", {"window_id": CHROME}))
        e.perfil({"set": "apps", "apps": ["chrome"], "reason": "y también el navegador"})
        self.assertIsNone(e.juzgar("click", {"window_id": CHROME}))
        self.assertIsNone(e.juzgar("click", {"window_id": NAUTILUS}), "las apps se acumulan")
        e.perfil({"set": "lectura", "reason": "ya terminé con las ventanas"})
        self.assertIsNotNone(e.juzgar("click", {"window_id": NAUTILUS}))

    def test_terminales_y_el_editor_no_se_operan_con_ningun_perfil(self):
        e = con_ventanas(escritorio=True)
        for args in ({"window_id": TERMINAL}, {"window_id": EDITOR}, {"app_id": "org.gnome.Ptyxis"}, {"pid": 20}):
            for tool in ("type_text", "press_key", "click"):
                with self.subTest(args=args, tool=tool):
                    self.assertIn("no se opera", e.juzgar(tool, args))

    def test_los_campos_de_terminal_y_browser_tab_no_se_aceptan(self):
        """El binario los combina con otros destinos a su manera: junto a un window_id leían KeePassXC."""
        e = con_ventanas(escritorio=True)
        for extra in ({"tty": "/dev/pts/3"}, {"terminal_command": "bash"}, {"terminal_cwd": "/home"}, {"terminal_pid": 9},
                      {"browser_tab": "melquiades@"}):
            for tool, base in (("type_text", {"text": "x"}), ("press_key", {"key": "Enter"}), ("get_app_state", {}),
                               ("screenshot", {}), ("get_app_state", {"window_id": CLAVES}), ("click", {"window_id": NAUTILUS})):
                with self.subTest(extra=extra, tool=tool, base=base):
                    self.assertIn("no se aceptan", e.juzgar(tool, {**base, **extra}))
        self.assertIsNone(e.juzgar("screenshot", {"window_id": TERMINAL}), "mirar sí, con el escritorio aprobado")
        texto, error = e.perfil({"set": "apps", "apps": ["ptyxis", "code"], "reason": "probar a habilitarlas"})
        self.assertTrue(error)

    def test_una_app_de_claves_ni_se_lee(self):
        e = con_ventanas(escritorio=True, bloqueadas=["*mibanco*"])
        for tool in ("get_app_state", "get_tree_page", "screenshot", "click"):
            self.assertIn("app de claves", e.juzgar(tool, {"window_id": CLAVES}), tool)
        self.assertIn("app de claves", e.juzgar("get_app_state", {"app_id": "com.MiBanco.App"}))

    def test_sin_ventana_de_destino_no_se_actua(self):
        """Por coordenadas sueltas, por título o con el foco actual no se sabe qué app recibe la acción."""
        e = con_ventanas(escritorio=True)
        for args in ({"x": 10, "y": 20}, {"window_title": "Carpeta"}, {"title": "Carpeta"}, {"key": "Enter"}, {"window_id": 999},
                     {"pid": 999}, {"browser_tab": "gmail"}, {"element_index": 4}):
            with self.subTest(args=args):
                self.assertRegex(e.juzgar("click", args), "window_id|list_windows")

    def test_un_elemento_o_un_snapshot_no_alcanzan_sin_la_ventana(self):
        """Sin ventana de destino el teclado va a la que tenga el foco: la terminal, el editor del agente."""
        e = con_ventanas()
        e.perfil({"set": "apps", "apps": ["nautilus"], "reason": "ordenar la carpeta de descargas"})
        e.anotar(7, "get_app_state", {"window_id": NAUTILUS})
        e.aprender({"id": 7, "result": {"content": []}})
        for tool, args in (("press_key", {"key": "Enter", "snapshot_id": "s1"}), ("type_text", {"text": "id\n", "snapshot_id": "s1"}),
                           ("perform_action", {"element_index": 4, "snapshot_id": "s1"}), ("click", {"element_index": 4}),
                           ("click", {"x": 5, "y": 5, "delivery": "background", "snapshot_id": "s1"})):
            with self.subTest(tool=tool, args=args):
                self.assertIn("window_id", e.juzgar(tool, args))
        self.assertIsNone(e.juzgar("perform_action", {"window_id": NAUTILUS, "element_index": 4, "snapshot_id": "s1"}))
        self.assertIsNone(e.juzgar("press_key", {"window_id": NAUTILUS, "key": "Enter"}))

    def test_los_atajos_del_escritorio_no_se_mandan(self):
        """Alt+F2 abre «Ejecutar un comando» de GNOME: con una calculadora aprobada alcanzaba para un shell."""
        e = con_ventanas(escritorio=True)
        for key in ("alt+f2", "Alt+F2", "ALT + F2", "super", "Super+L", "meta+up", "cmd+space", "ctrl+alt+t", "Control+Alt+Delete",
                    "alt+tab", "alt+shift+tab", "alt+f4", "alt+escape", "alt+space", "win+d"):
            with self.subTest(key=key):
                self.assertIn("atajo que toma el escritorio", e.juzgar("press_key", {"window_id": NAUTILUS, "key": key}))
        for key in ("Enter", "ctrl+l", "ctrl+shift+t", "alt+left", "alt+d", "f2", "shift+tab", "escape", "ctrl+a"):
            with self.subTest(key=key):
                self.assertIsNone(e.juzgar("press_key", {"window_id": NAUTILUS, "key": key}))

    def test_la_ruta_del_arbol_volcado_no_se_entrega(self):
        """El binario escribe en un archivo los árboles grandes, con el texto sin tapar."""
        res = mod.filtrar_respuesta({"id": 1, "result": {"structuredContent": {
            "accessibility_tree_spill": "/home/u/.cache/cul/tree-1.json", "ok": True, "otro": {"tree_spill_path": "/tmp/x"}}}})
        crudo = json.dumps(res)
        self.assertNotIn("/home/u/.cache", crudo)
        self.assertNotIn("/tmp/x", crudo)
        self.assertIn("get_tree_page", crudo)

    def test_mover_y_redimensionar_no_son_un_punto(self):
        e = con_ventanas()
        e.perfil({"set": "apps", "apps": ["nautilus"], "reason": "ordenar la carpeta de descargas"})
        self.assertIsNone(e.juzgar("move_window", {"window_id": NAUTILUS, "x": 10, "y": 10}))
        self.assertIsNone(e.juzgar("resize_window", {"window_id": NAUTILUS, "width": 800, "height": 600}))

    def test_la_captura_de_pantalla_entera_pide_el_escritorio(self):
        e = con_ventanas()
        e.ventanas.pop(CHROME)
        e.perfil({"set": "apps", "apps": ["nautilus"], "reason": "ordenar la carpeta de descargas"})
        self.assertIsNone(e.juzgar("screenshot", {"window_id": NAUTILUS}))
        for args in ({}, {"window_id": NAUTILUS, "full_screen": True}, {"monitor": 0}):
            self.assertIn('set="escritorio"', e.juzgar("screenshot", args), args)
        e.perfil({"set": "escritorio", "reason": "revisar la disposición de todo el escritorio"})
        self.assertIn("app de claves", e.juzgar("screenshot", {}), "KeePassXC está a la vista")
        e.ventanas[CLAVES]["oculta"] = True
        self.assertIsNone(e.juzgar("screenshot", {}))

    def test_no_se_captura_una_ventana_con_una_credencial_en_el_titulo(self):
        """Una captura no se puede tapar. Visto en el escritorio real: el callback de OAuth, con su `code`."""
        e = con_ventanas(escritorio=True)
        self.assertIn("credencial en el título", e.juzgar("screenshot", {"window_id": CHROME}))
        self.assertIn("credencial en el título", e.juzgar("screenshot", {}), "tampoco la pantalla entera, si está a la vista")
        self.assertIsNone(e.juzgar("get_app_state", {"window_id": CHROME}), "el árbol sale tapado: se puede leer")
        self.assertIsNone(e.juzgar("click", {"window_id": CHROME}))
        e.ventanas[CHROME]["oculta"] = e.ventanas[CLAVES]["oculta"] = True
        self.assertIsNone(e.juzgar("screenshot", {}), "minimizada no sale en la captura")

    def test_la_captura_de_despues_pasa_por_las_reglas_de_screenshot(self):
        """`screenshot_after` y la imagen de `get_app_state` son capturas: sin esto salteaban el perfil."""
        e = con_ventanas()
        e.ventanas[CLAVES]["oculta"] = True
        e.perfil({"set": "apps", "apps": ["nautilus", "chrome"], "reason": "ordenar la carpeta de descargas"})
        self.assertIsNone(e.juzgar("click", {"window_id": NAUTILUS, "screenshot_after": "window"}))
        self.assertIsNone(e.juzgar("click", {"window_id": NAUTILUS, "screenshot_after": False}))
        for despues in (True, "screen"):
            self.assertIn('set="escritorio"', e.juzgar("click", {"window_id": NAUTILUS, "screenshot_after": despues}))
        self.assertIn("credencial en el título", e.juzgar("click", {"window_id": CHROME, "screenshot_after": "window"}))
        for ventana, con_imagen in ((NAUTILUS, True), (CHROME, False)):
            args = {"window_id": ventana}
            mod.acotar("get_app_state", args, e)
            self.assertEqual(args.get("include_screenshot") is not False, con_imagen, ventana)
        e.perfil({"set": "lectura", "reason": "ya terminé con las ventanas"})
        args = {"window_id": NAUTILUS}
        mod.acotar("get_app_state", args, e)
        self.assertIs(args["include_screenshot"], False, "capturar una ventana pide haberla aprobado")

    def test_una_app_se_reconoce_por_el_ultimo_tramo_de_su_id(self):
        """El binario acepta «KeePassXC» por org.keepassxc.KeePassXC: el filtro tiene que ver la misma ventana."""
        e = con_ventanas(escritorio=True, bloqueadas=["com.banco.app"])
        e.ventanas[9] = {"app_id": "com.banco.app", "wm_class": "", "pid": 90, "terminal": False}
        e.ventanas[8] = {"app_id": "com.mitchellh.ghostty", "wm_class": "", "pid": 80, "terminal": True}
        self.assertIn("app de claves", e.juzgar("get_app_state", {"app_id": "App"}))
        self.assertIn("no se opera", e.juzgar("type_text", {"app_id": "Ghostty", "text": "x"}))
        self.assertIsNone(e.juzgar("click", {"app_id": "Nautilus"}))
        self.assertIn("list_windows", e.juzgar("click", {"app_id": "kgx"}), "una app que no está en la lista no se juzga a ciegas")
        e.ventanas[7] = {"app_id": "org.otra.app", "wm_class": "", "pid": 70, "terminal": False}
        self.assertIn("más de una app", e.juzgar("click", {"app_id": "app"}))

    def test_el_destino_se_elige_en_el_orden_del_binario(self):
        """Con app_id y wm_class juntos el binario usa app_id: juzgar por el otro dejaba escribir en la terminal."""
        e = con_ventanas()
        e.perfil({"set": "apps", "apps": ["nautilus"], "reason": "ordenar la carpeta de descargas"})
        self.assertIn("no se opera", e.juzgar("type_text", {"app_id": "org.gnome.Ptyxis", "wm_class": "org.gnome.Nautilus", "text": "x"}))
        args = {"window_id": NAUTILUS, "app_id": "org.gnome.Ptyxis", "title": "KeePassXC", "window_title": "x",
                "app_name_or_bundle_identifier": "KeePassXC", "pid": None, "text": "hola"}
        mod.acotar("type_text", args, e)
        self.assertEqual(args, {"window_id": NAUTILUS, "text": "hola"}, "al binario le llega solo el destino juzgado")

    def test_un_elemento_de_otra_app_no_pasa_con_la_ventana_aprobada(self):
        e = con_ventanas(escritorio=True)
        for id_, ventana, bus in ((7, EDITOR, ":1.30"), (8, NAUTILUS, ":1.10")):
            e.anotar(id_, "get_app_state", {"window_id": ventana})
            e.aprender({"id": id_, "result": {"structuredContent": {"accessibility_tree": [{"object_ref": bus + "/a11y/root"}]}}})
        self.assertIsNone(e.juzgar("perform_action", {"window_id": NAUTILUS, "element_identifier": ":1.10/a11y/3"}))
        self.assertIsNone(e.juzgar("click", {"window_id": NAUTILUS, "element_index": 3, "name": "Aceptar"}))
        self.assertIn("window_id", e.juzgar("perform_action", {"element_identifier": ":1.30/a11y/boton"}))
        self.assertIn("apunta a", e.juzgar("perform_action", {"window_id": NAUTILUS, "element_identifier": ":1.30/a11y/boton"}))
        self.assertIn("object_ref", e.juzgar("perform_action", {"window_id": NAUTILUS, "element_identifier": ":1.99/a11y/x"}))
        for args in ({"element_index": 3}, {"name": "Permitir"}, {"snapshot_id": "s1", "role": "button"}, {"text": "Permitir"}):
            self.assertIn("apunta a", e.juzgar("click", {"window_id": CHROME, **args}), args)
        self.assertIsNone(e.juzgar("type_text", {"window_id": CHROME, "text": "Permitir"}), "en type_text, `text` es lo que se escribe")

    def test_un_punto_solo_pasa_atado_a_la_ventana_aprobada(self):
        """En píxeles del escritorio caería donde sea: la terminal de al lado, el «Permitir» del editor."""
        e = con_ventanas()
        e.ventanas[NAUTILUS].update(ancho=800, alto=600)
        e.perfil({"set": "apps", "apps": ["nautilus"], "reason": "ordenar la carpeta de descargas"})
        w = {"window_id": NAUTILUS}
        self.assertIn("relative=true", e.juzgar("click", {**w, "x": 100, "y": 100}))
        self.assertIn("relative=true", e.juzgar("scroll", {**w, "x": 100, "y": 100, "direction": "down"}))
        self.assertIsNone(e.juzgar("click", {**w, "x": 100, "y": 100, "relative": True}))
        self.assertIsNone(e.juzgar("scroll", {**w, "direction": "down"}), "sin punto: en el centro de la ventana")
        self.assertIsNone(e.juzgar("click", {**w, "element_index": 3}) if e.snapshot else None)
        for x, y in ((801, 10), (10, 601), (-1, 10), ("10", 10)):
            self.assertIn("fuera de", e.juzgar("click", {**w, "x": x, "y": y, "relative": True}), (x, y))
        self.assertIsNone(e.juzgar("click", {**w, "x": 5000, "y": 5000, "delivery": "background"}), "ahí confina el binario")
        arrastre = {**w, "start_x": 1, "start_y": 1, "end_x": 9, "end_y": 9}
        self.assertIn('delivery="background"', e.juzgar("drag", arrastre))
        self.assertIsNone(e.juzgar("drag", {**arrastre, "delivery": "background"}))
        e.perfil({"set": "escritorio", "reason": "revisar la disposición de todo el escritorio"})
        self.assertIn("relative=true", e.juzgar("click", {**w, "x": 100, "y": 100}), "tampoco con el escritorio aprobado")
        self.assertIn('delivery="background"', e.juzgar("drag", arrastre))

    def test_las_apps_automaticas_de_la_config_no_piden_nada(self):
        e = con_ventanas(auto=["Nautilus"])
        self.assertIsNone(e.juzgar("click", {"window_id": NAUTILUS}))
        self.assertIsNotNone(e.juzgar("click", {"window_id": CHROME}))

    def test_profile_valida_lo_que_pide(self):
        e = mod.Estado()
        for args in ({"set": "apps", "apps": ["nautilus"], "reason": "x"}, {"set": "apps", "reason": "sin nombrar ninguna app"},
                     {"set": "apps", "apps": ["*"], "reason": "todas las aplicaciones"}, {"set": "root", "reason": "un perfil que no existe"},
                     {"set": "apps", "apps": ["keepassxc"], "reason": "abrir el gestor de claves"}):
            with self.subTest(args=args):
                self.assertTrue(e.perfil(args)[1])
        self.assertEqual((e.apps, e.escritorio), ((), False))

    def test_una_respuesta_con_error_no_cambia_lo_aprendido(self):
        e = con_ventanas()
        e.anotar(5, "list_windows", {})
        e.aprender({"id": 5, "result": {"isError": True, "content": [{"type": "text", "text": "falló"}]}})
        self.assertEqual(len(e.ventanas), len(VENTANAS))
        e.aprender({"method": "notifications/progress"})


@unittest.skipIf(os.name == "nt", "el binario falso es un script sh; el MCP es solo de Linux")
class TestProceso(unittest.TestCase):
    def correr(self, pedidos, *flags, casa=None):
        """Conversa como un cliente: manda un pedido y espera sus respuestas antes del siguiente."""
        with tempfile.TemporaryDirectory() as d:
            falso = os.path.join(d, "computer-use-linux")
            with open(falso + ".py", "w", encoding="utf-8") as f:
                f.write(FALSO)
            with open(falso, "w", encoding="utf-8") as f:
                f.write(f'#!/bin/sh\nexec "{sys.executable}" "$0.py"\n')
            os.chmod(falso, 0o755)
            p = subprocess.Popen([sys.executable, SERVER, "--bin", falso, *flags], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 env={**os.environ, "COMPUTER_USE_LINUX_ENABLE_SHELL": "1", **({"HOME": casa} if casa else {})})
            crudo = b""
            for pedido in pedidos:
                p.stdin.write(json.dumps(pedido).encode() + b"\n")
                p.stdin.flush()
                for _ in pedido if isinstance(pedido, list) else [pedido]:
                    crudo += p.stdout.readline()
            resto, err = p.communicate(timeout=60)
        self.assertEqual(p.returncode, 7, err)
        for secreto in (CLAVE, CODIGO):
            self.assertNotIn(secreto.encode(), crudo + resto + err)
        return {m["id"]: m["result"] for m in map(json.loads, crudo.splitlines())}

    def test_de_punta_a_punta(self):
        motivo = "ordenar la carpeta de descargas"
        res = self.correr([
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            llamada(2, "list_windows"),
            llamada(3, "click", window_id=NAUTILUS, texto="ñandú"),
            llamada(4, "profile", set="apps", apps=["nautilus"], reason=motivo),
            llamada(5, "click", window_id=NAUTILUS, texto="ñandú"),
            llamada(6, "type_text", window_id=TERMINAL, text="rm -rf x"),
            llamada(7, "click", window_id=CHROME),
            llamada(8, "click", x=10, y=20),
            llamada(9, "list_apps"),
            [llamada(10, "run_batch"), llamada(11, "click", window_id=EDITOR)],
        ])
        self.assertEqual(set(res), set(range(1, 12)))
        self.assertEqual([t["name"] for t in res[1]["tools"]],
                         ["list_windows", "click", "type_text", "setup_accessibility", "profile", "reveal"])
        self.assertEqual(res[1]["tools"][1]["description"], "password: fijo del binario")
        self.assertEqual({i for i, r in res.items() if r.get("isError")}, {3, 6, 7, 8, 9, 10, 11})
        self.assertIn("Perfil activo", res[4]["content"][0]["text"])
        visto = res[5]["structuredContent"]
        self.assertEqual(visto["eco"]["params"]["arguments"], {"window_id": NAUTILUS, "texto": "ñandú"})
        self.assertEqual(visto["env"], ["COMPUTER_USE_LINUX_INDICATOR_HIDE_TEXT"])
        self.assertEqual(json.loads(res[5]["content"][0]["text"]), visto)

    def test_con_el_escritorio_por_defecto_solo_quedan_los_bloqueos_duros(self):
        res = self.correr([llamada(1, "list_windows"), llamada(2, "click", window_id=CHROME), llamada(3, "screenshot"),
                           llamada(4, "type_text", window_id=TERMINAL, text="x"), llamada(5, "get_app_state", window_id=CLAVES),
                           llamada(6, "get_app_state", window_id=TERMINAL)],
                          "--default-profile", "escritorio")
        self.assertEqual({i for i, r in res.items() if r.get("isError")}, {3, 4, 5})

    def test_reveal_deja_el_valor_en_un_archivo_y_no_en_la_salida(self):
        """El código del callback solo vuelve por `reveal`; por defecto, a un archivo que el transcript no ve."""
        with tempfile.TemporaryDirectory() as casa:
            res = self.correr([llamada(1, "list_windows"), llamada(2, "reveal", ref="code#99999", reason="una que no existe"),
                               llamada(3, "reveal", ref="code#2", reason="x")], casa=casa)
            titulo = json.loads(res[1]["content"][0]["text"])["windows"][-1]["title"]
            ref = re.search(r"code=\[oculto:(code#\d+)\]", titulo).group(1)
            self.assertTrue(res[2]["isError"] and res[3]["isError"])
            res = self.correr([llamada(1, "list_windows"), llamada(2, "reveal", ref=ref, reason="canjear el código del callback")], casa=casa)
            self.assertFalse(res[2].get("isError"), res[2])
            carpeta = os.path.join(casa, ".local", "state", "computer-use-linux", "revelados")
            ruta = re.search(re.escape(os.path.join(carpeta, ref.replace("#", "-"))) + r"\.\d+", res[2]["content"][0]["text"]).group(0)
            with open(ruta, encoding="utf-8") as f:
                self.assertEqual(f.read(), CODIGO)
            self.assertEqual(os.stat(ruta).st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
