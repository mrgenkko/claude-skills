#!/usr/bin/env python3
"""
Tests del MCP computer-use-android sin celular ni `mcp`: stdlib puro.

    .venv/bin/python -m unittest tests.test_computer_use_android -v

`adb` se reemplaza por un emulador en memoria (ajustes, puentes, transportes) y DevTools por
un servidor WebSocket local. Lo que pide el aparato real está en guides/mcp-computer-use-android.md.
"""

import base64
import hashlib
import importlib.util
import json
import os
import re
import shutil
import socket
import struct
import tempfile
import threading
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER = os.path.join(REPO, "servers", "computer-use-android", "server.py")

spec = importlib.util.spec_from_file_location("cua", SERVER)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

USB, WIFI = "R9TEST", "192.168.1.50:5555"
MARCA = r"\[oculto:\w+#\d+\]"
UI = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?><hierarchy rotation="0">
<node class="android.widget.FrameLayout" package="com.demo" bounds="[0,0][720,1600]" text="" content-desc="">
 <node class="android.widget.TextView" text="Iniciar sesión" resource-id="com.demo:id/titulo" bounds="[40,100][680,180]" enabled="true"/>
 <node class="android.widget.EditText" text="ana" resource-id="com.demo:id/usuario" clickable="true" focused="true" enabled="true" bounds="[40,200][680,300]"/>
 <node class="android.widget.EditText" text="hunter2" password="true" resource-id="com.demo:id/clave" clickable="true" enabled="true" bounds="[40,320][680,420]"/>
 <node class="android.view.ViewGroup" text="" clickable="true" enabled="true" bounds="[40,440][680,560]">
  <node class="android.widget.TextView" text="Recordarme" bounds="[60,460][400,540]" enabled="true"/>
  <node class="android.widget.TextView" text="30 días" bounds="[420,460][660,540]" enabled="true"/>
 </node>
 <node class="android.widget.CheckBox" text="Acepto" checkable="true" checked="false" clickable="true" enabled="true" bounds="[40,580][680,660]"/>
 <node class="android.widget.Button" text="Entrar" clickable="true" enabled="false" bounds="[40,700][340,800]"/>
 <node class="android.widget.Button" text="Entrar con Google" clickable="true" enabled="true" bounds="[380,700][680,800]"/>
 <node class="android.widget.Button" text="Invisible" clickable="true" enabled="true" bounds="[0,0][0,0]"/>
</node></hierarchy>"""


class AdbFalso:
    """Lo mínimo de adb y del celular para seguir ajustes, puentes y transportes."""

    def __init__(self):
        self.vivos = {USB: "device"}
        self.ajustes = {"global/stay_on_while_plugged_in": "2", "system/screen_off_timeout": "30000"}
        self.fw, self.rv = {}, {}
        self.tcp, self.frente, self.bloqueado, self.despierto = "0", "com.android.chrome", False, True
        self.app, self.aislada, self.sin_put, self.ocupados = None, False, False, set()
        self.log, self.libre = [], 40000

    def __call__(self, *a, serial=None, timeout=20, binario=False, ok=True):
        self.log.append((serial, *a))
        if a[0] == "devices":
            return "List of devices attached\n" + "\n".join(
                f"{s}  {e} product:a03 model:SM_A035M transport_id:1" for s, e in self.vivos.items())
        if a[0] == "shell":
            return self.shell(a[1])
        if a[0] == "forward":
            if a[1] == "--list":  # sin -s: adb lista los de todos los transportes
                return "\n".join(f"{s} {k} {v}" for s, t in self.fw.items() for k, v in t.items())
            return self.puente(self.fw.setdefault(serial, {}), a[1:], serial)
        if a[0] == "reverse":
            if a[1] in self.ocupados:
                raise mod.Falla("adb reverse: cannot bind listener: Address already in use")
            return self.puente(self.rv, a[1:], "UsbFfs")
        if a[0] == "tcpip":
            self.tcp = a[1]
            self.reiniciar()
        elif a[0] == "usb":
            self.tcp = "0"
            self.vivos.pop(WIFI, None)
            self.reiniciar()
        elif a[0] == "connect":
            if self.tcp == "0" or self.aislada:
                return f"failed to connect to {a[1]}"
            self.vivos[a[1]] = "device"
            return f"connected to {a[1]}"
        elif a[0] == "get-state":
            return self.vivos.get(serial, "")
        return ""

    def reiniciar(self):
        """adbd reiniciado: se pierden todos los puentes."""
        self.fw, self.rv = {}, {}

    def puente(self, tabla, a, nombre):
        if a[0] == "--list":
            return "\n".join(f"{nombre} {k} {v}" for k, v in tabla.items())
        if a[0] == "--remove":
            tabla.pop(a[1], None)
            return ""
        local = a[0]
        if local == "tcp:0":
            self.libre += 1
            local = f"tcp:{self.libre}"
        tabla[local] = a[1]
        return local[4:]

    def shell(self, s):
        if s.startswith("getprop ro.serialno"):
            return USB
        if s.startswith("getprop service.adb.tcp.port"):
            return self.tcp
        if s.startswith("settings get"):
            _, _, ns, k = s.split()
            return self.ajustes.get(f"{ns}/{k}", "null")
        if s.startswith("settings put"):
            if self.sin_put:
                raise mod.Falla("adb shell settings: error: closed")
            _, _, ns, k, v = s.split()
            self.ajustes[f"{ns}/{k}"] = v.strip("'")
        elif s.startswith("settings delete"):
            _, _, ns, k = s.split()
            self.ajustes.pop(f"{ns}/{k}", None)
        elif s.startswith("dumpsys window"):
            return (f"  init=720x1600 300dpi cur=720x1600 app=720x1465\n  mCurrentFocus=Window{{8cd u0 {self.frente}/x.Main}}\n"
                    f"  mFocusedApp=ActivityRecord{{75b u0 {self.app or self.frente}/x.Main}} t691}}\n"
                    f"    isKeyguardShowing={'true' if self.bloqueado else 'false'}\n"
                    f"  mWakefulness={'Awake' if self.despierto else 'Asleep'}")
        elif s.startswith("ip -f inet addr show wlan0"):
            return "    inet 192.168.1.50/24 brd 192.168.1.255 scope global wlan0"
        elif "uiautomator dump" in s:
            return UI
        return ""

    def mandados(self, prefijo):
        return [x[2] for x in self.log if x[1] == "shell" and x[2].startswith(prefijo)]


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        # Los perfiles se prueban en TestPerfiles: el resto corre con el más alto.
        inicial = mock.patch.object(mod.Cfg, "perfil_inicial", 2)
        inicial.start()
        self.addCleanup(inicial.stop)
        mod.configurar(["--state-dir", self.dir])
        mod._HW.clear()
        mod._MIAS.clear()
        self.adb = AdbFalso()
        for parche in (mock.patch.object(mod, "adb", self.adb), mock.patch.object(mod.time, "sleep"),
                       mock.patch.object(mod, "escucha_local", lambda p: True)):
            parche.start()
            self.addCleanup(parche.stop)

    def tool(self, nombre, **args):
        return mod.ejecutar(nombre, args)[0]


class TestSecretos(unittest.TestCase):
    def test_tapa_lo_que_parece_credencial(self):
        casos = ["http://localhost:7005/?state=EstadoInventado1234&iss=https://accounts.google.com&code=4/0AxInventado-codigoFalso9",
                 "token=abcdef123456", 'Authorization: Basic dXNlcjpwYXNz', "Bearer abc.def-ghi_123456",
                 "postgres://ana:s3creta@db.local/x", '"api_key": "sk-live-9988776655"',
                 "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.c2lnbmF0dXJl", "session_id=0123456789abcdef",
                 "token='abcdef123456'", "{'api_key': 'sk-live-9988776655'}", "'Cookie': 'sid=0123456789abcdef'"]
        for texto in casos:
            with self.subTest(texto=texto):
                salida = mod.tapar_secretos(f"antes {texto} después")
                self.assertRegex(salida, MARCA)
                for trozo in ("EstadoIn", "0AxInven", "abcdef123456", "dXNlcjpwYXNz", "abc.def-ghi", "s3creta", "9988776655", "c2lnbmF0dXJl", "0123456789abcdef"):
                    self.assertNotIn(trozo, salida)

    def test_no_toca_texto_normal(self):
        for texto in ("Toque en @360,450.", "http://localhost:3230/suri2/optimizada", "fps: 60.3, p95: 16.7",
                      "El token de acceso venció"):
            self.assertEqual(mod.tapar_secretos(texto), texto)

    def test_la_salida_de_toda_tool_pasa_por_el_filtro(self):
        with mock.patch.dict(mod.TOOLS, {"x": (lambda: "password=hunter2secret", "", {}, [])}):
            self.assertRegex(mod.ejecutar("x", {})[0], r"^password=\[oculto:password#\d+\]$")

    def test_credenciales_sin_nombre_que_las_delate(self):
        casos = {"ghp_abcdefghijklmnopqrstuvwxyz0123456789": "token", "STRIPE_KEY=sk_live_51Habcdefghijklmnop": "token",
                 "HMAC_KEY=0123456789abcdef0123456789abcdef": "hmac_key", "x9Kd82LmQp47Zt1Wc6Rb3Yn5Vf0Hs8Jg2Ua": "token",
                 "-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXk\n-----END OPENSSH PRIVATE KEY-----": "clave_privada",
                 r'{\"access_token\":\"ya29.a0AfB_byC1234567890abcdefghij\"}': "token"}
        for texto, tipo in casos.items():
            with self.subTest(texto=texto[:30]):
                self.assertRegex(mod.tapar_secretos(texto), rf"\[oculto:{tipo}#\d+\]")

    def test_ids_rutas_y_literales_no_se_tocan(self):
        """Tapar de más rompe el trabajo: el id de una pestaña tiene que seguir sirviendo."""
        for texto in ("[5A440781DCB93D23B8A05A1F596E6AD3] 'Prueba' — http://localhost:3230/suri2/optimizada",
                      '"is_password": false, "key": "Enter", "token": null', "press_key Ctrl+Shift+T",
                      "sha256 cd7586b0acde48cc195f57d975927bf00e91790758a38591284710966e6741cc",
                      "/tmp/claude-1000/-home-melquiades-Mrgenkko-Skills/470abf8d-ac0f-4e81-9def-ac734a769b1e/tasks",
                      "getElementsByTagNameAndClassNameFast2", "Chrome/159.0.0.0 Mobile Safari/537.36"):
            self.assertEqual(mod.tapar_secretos(texto), texto)

    def test_un_valor_que_empieza_como_un_literal_tambien_se_tapa(self):
        self.assertRegex(mod.tapar_secretos("password: none-of-your-business"), r"^password: " + MARCA + "$")
        for texto in ('{"has_token":true}', "secret=null, x", "token: undefined)"):
            self.assertEqual(mod.tapar_secretos(texto), texto)

    def test_tapar_dos_veces_no_cambia_nada_y_un_valor_repetido_comparte_referencia(self):
        una = mod.tapar_secretos("token=abcdef123456 y de nuevo token=abcdef123456")
        self.assertEqual(mod.tapar_secretos(una), una)
        self.assertEqual(len(set(re.findall(MARCA, una))), 1)


class TestReveal(Base):
    """Una credencial tapada solo vuelve por `reveal`, que pregunta siempre."""

    def setUp(self):
        super().setUp()
        mod.configurar(["--state-dir", self.dir, "--default-profile", "desarrollo"])
        tapado = mod.tapar_secretos("http://localhost:7005/?code=4/0AxInventado-codigoFalso")
        self.ref = re.search(r"oculto:(code#\d+)", tapado).group(1)

    def test_pregunta_siempre_y_no_depende_del_perfil(self):
        self.assertIn("reveal", mod.SIEMPRE_PREGUNTAN)
        self.assertNotIn("reveal", mod.NIVEL_TOOL, "con cualquier perfil: el control es la pregunta")
        self.assertEqual(mod.TOOLS["reveal"][3], ["ref", "reason"])

    def test_por_defecto_va_a_un_archivo_y_no_al_transcript(self):
        salida = self.tool("reveal", ref=f"[oculto:{self.ref}]", reason="canjear el código del callback")
        self.assertNotIn("0AxInven", salida)
        ruta = os.path.join(self.dir, "revelados", f"{self.ref.replace('#', '-')}.{os.getpid()}")
        self.assertIn(ruta, salida)
        with open(ruta, encoding="utf-8") as f:
            self.assertEqual(f.read(), "4/0AxInventado-codigoFalso")
        if os.name != "nt":
            self.assertEqual(os.stat(ruta).st_mode & 0o777, 0o600)
            self.assertEqual(os.stat(os.path.dirname(ruta)).st_mode & 0o777, 0o700)

    def test_al_chat_solo_si_se_pide_y_sale_sin_tapar(self):
        salida = self.tool("reveal", ref=self.ref, reason="el usuario pidió ver el código", to="chat")
        self.assertEqual(salida, f"{self.ref}: 4/0AxInventado-codigoFalso")

    def test_referencia_inexistente_o_sin_motivo(self):
        for args in ({"ref": "code#99999", "reason": "probar una que no existe"}, {"ref": self.ref, "reason": "x"},
                     {"ref": "4/0AxInventado-codigoFalso", "reason": "pasar el valor en vez de la referencia"},
                     {"ref": self.ref, "reason": "un destino que no existe", "to": "correo"}):
            with self.subTest(args=args), self.assertRaises(mod.Falla):
                self.tool("reveal", **args)

    def test_leer_cookies_tapa_el_resultado_entero(self):
        class Falso:
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def evaluar(self, expr, *a):
                return "http://localhost/" if expr == "location.href" else [] if expr == mod.JS_ALMACENADO else "sid=abc; tema=oscuro"
        with mock.patch.object(mod, "abrir_cdp", lambda *a, **k: (Falso(), {"id": "A"})):
            salida = self.tool("web_eval", expression="document.cookie")
            self.assertNotIn("sid=abc", salida)
            self.assertRegex(salida, r"\[oculto:cookies#\d+\]")
            self.assertEqual(self.tool("web_eval", expression="document.title"), "[A] sid=abc; tema=oscuro")

    def test_no_se_captura_la_pantalla_con_una_credencial_en_la_direccion(self):
        mod.configurar(["--state-dir", self.dir, "--default-profile", "telefono"])
        tab = {"id": "A", "url": "http://localhost:7005/?code=4/0AxInventado-codigoFalso"}
        with mock.patch.object(mod, "puerto_devtools", lambda *a: (1, "x")), mock.patch.object(mod, "paquete_navegador", lambda p: "com.android.chrome"), \
             mock.patch.object(mod, "paginas", lambda p: [tab]), mock.patch.object(mod, "visible", lambda p, t: True):
            with self.assertRaisesRegex(mod.Falla, "credencial en la dirección"):
                self.tool("screenshot")
            tab["url"] = "http://localhost:7005/panel"
            with self.assertRaisesRegex(mod.Falla, "no devolvió una imagen"):
                self.tool("screenshot")


class TestArbol(unittest.TestCase):
    def test_interactivos_con_etiqueta_centro_y_banderas(self):
        lineas = [mod.linea_ui(e) for e in mod.leer_ui(UI)]
        self.assertIn('EditText "ana" #usuario @360,250 [clic, edit, foco]', lineas)
        self.assertIn('ViewGroup "Recordarme · 30 días" @360,500 [clic]', lineas)
        self.assertIn('CheckBox "Acepto" @360,620 [clic, sin marcar]', lineas)
        self.assertIn('Button "Entrar" @190,750 [clic, deshabilitado]', lineas)
        self.assertFalse(any("Iniciar sesión" in x or "Invisible" in x for x in lineas))

    def test_la_contraseña_no_sale(self):
        for todo in (False, True):
            volcado = "\n".join(mod.linea_ui(e) for e in mod.leer_ui(UI, todo=todo))
            self.assertNotIn("hunter2", volcado)
            self.assertIn(f'EditText "{mod.OCULTO}" #clave', volcado)

    def test_todo_suma_el_texto_estatico(self):
        textos = [e["texto"] for e in mod.leer_ui(UI, todo=True)]
        self.assertIn("Iniciar sesión", textos)
        self.assertIn("30 días", textos)

    def test_buscar_exacto_antes_que_contiene(self):
        els = mod.leer_ui(UI, todo=True)
        self.assertEqual(mod.buscar_ui(els, text="entrar")["x"], 190)
        self.assertEqual(mod.buscar_ui(els, text="google")["x"], 530)
        self.assertEqual(mod.buscar_ui(els, id="usuario")["texto"], "ana")

    def test_varias_coincidencias_piden_nth(self):
        els = mod.leer_ui(UI, todo=True)
        with self.assertRaisesRegex(mod.Falla, "varias coincidencias"):
            mod.buscar_ui(els, text="entra")
        self.assertEqual(mod.buscar_ui(els, text="entra", nth=2)["texto"], "Entrar con Google")
        with self.assertRaisesRegex(mod.Falla, "no hay ningún elemento"):
            mod.buscar_ui(els, text="no está")

    def test_xml_roto_falla_con_mensaje(self):
        with self.assertRaisesRegex(mod.Falla, "mal formado"):
            mod.leer_ui("<hierarchy><node")


class TestValidaciones(unittest.TestCase):
    def test_puertos(self):
        self.assertEqual(mod.par_puertos(3000), ("tcp:3000", "tcp:3000"))
        self.assertEqual(mod.par_puertos("8080:3000"), ("tcp:8080", "tcp:3000"))
        for malo in ("abc", 0, 70000, "80:x"):
            with self.assertRaises(mod.Falla):
                mod.par_puertos(malo)

    def test_adb_por_wifi_solo_en_la_red_local(self):
        for buena in ("192.168.1.50:5555", "10.42.0.134:5555", "172.20.0.9:40111"):
            mod.exigir_privada(buena)
        for mala in ("8.8.8.8:5555", "127.0.0.1:5555", "celular.local:5555"):
            with self.assertRaises(mod.Falla):
                mod.exigir_privada(mala)

    def test_urls(self):
        self.assertEqual(mod.normalizar_url("localhost:3000/x"), "http://localhost:3000/x")
        self.assertEqual(mod.normalizar_url("192.168.1.9:5173"), "http://192.168.1.9:5173")
        self.assertEqual(mod.normalizar_url("lait.com.co"), "https://lait.com.co")
        self.assertEqual(mod.normalizar_url("localhost:3000/cb?next=http://a"), "http://localhost:3000/cb?next=http://a")
        self.assertEqual(mod.normalizar_url(r"localhost:3000/b?re=\d+"), r"http://localhost:3000/b?re=\d+")
        self.assertIn("\\n", mod.normalizar_url(r'data:text/html,<script>console.log("a\nb")</script>'))
        for mala in ("file:///sdcard/x", "javascript://x", "intent://x", "http://afuera.example\\@localhost/"):
            with self.assertRaises(mod.Falla):
                mod.normalizar_url(mala)

    def test_transporte_por_el_serial(self):
        self.assertEqual([mod.via(s) for s in (USB, WIFI, "emulator-5554", "adb-R9._adb-tls-connect._tcp")],
                         ["usb", "wifi", "emulador", "wifi"])

    def test_sin_adb_el_error_dice_que_instalar(self):
        with mock.patch.object(mod.CFG, "adb", "/no/existe/adb"):
            with self.assertRaisesRegex(mod.Falla, "no encuentro `adb`"):
                mod.adb("devices")


class TestElegir(Base):
    def test_un_solo_celular_no_pide_nada(self):
        self.assertEqual(mod.elegir(), USB)

    def test_con_los_dos_transportes_gana_el_preferido(self):
        self.adb.vivos[WIFI] = "device"
        self.assertEqual(mod.elegir(), USB)
        mod.guardar({USB: {"prefer": "wifi"}})
        self.assertEqual(mod.elegir(), WIFI)
        self.assertEqual(mod.elegir(USB), USB, "un serial explícito manda sobre la preferencia")

    def test_el_serial_de_mcps_json_no_anula_la_preferencia(self):
        """El serial de fábrica es también el del transporte USB."""
        mod.configurar(["--state-dir", self.dir, "--serial", USB])
        self.adb.vivos[WIFI] = "device"
        mod.guardar({USB: {"prefer": "wifi"}})
        self.assertEqual(mod.elegir(), WIFI)
        self.assertEqual(mod.elegir(USB), USB)

    def test_sin_autorizar_explica_el_dialogo(self):
        self.adb.vivos = {USB: "unauthorized"}
        with self.assertRaisesRegex(mod.Falla, "Permitir depuración"):
            mod.elegir()

    def test_sin_nada_prueba_la_direccion_recordada(self):
        self.adb.vivos, self.adb.tcp = {}, "5555"
        mod.guardar({USB: {"wifi": WIFI}})
        self.assertEqual(mod.elegir(), WIFI)

    def test_device_que_no_coincide_lista_los_conectados(self):
        with self.assertRaisesRegex(mod.Falla, USB):
            mod.elegir("pixel")
        self.assertEqual(mod.elegir("a035"), USB)


class TestSesion(Base):
    def test_prepare_deja_la_pantalla_encendida_y_release_la_devuelve(self):
        salida = self.tool("prepare", show_touches=True)
        self.assertIn("stay_on_while_plugged_in: 2 → 7", salida)
        self.assertEqual(self.adb.ajustes["global/stay_on_while_plugged_in"], "7")
        self.assertEqual(self.adb.ajustes["system/show_touches"], "1")
        self.assertEqual(self.adb.ajustes["system/screen_off_timeout"], "30000", "por USB no se toca")
        self.assertTrue(self.adb.mandados("input keyevent KEYCODE_WAKEUP"))
        self.tool("release")
        self.assertEqual(self.adb.ajustes, {"global/stay_on_while_plugged_in": "2", "system/screen_off_timeout": "30000"})

    def test_grant_es_una_tool_aparte_y_valida_antes_de_conceder(self):
        self.assertIn("no se revocan", self.tool("grant", permissions=["camera", "notifications"]).lower())
        self.assertEqual(self.adb.mandados("pm grant"), [
            "pm grant com.android.chrome android.permission.CAMERA",
            "pm grant com.android.chrome android.permission.POST_NOTIFICATIONS"])
        for malos in (["camera", "bluetooth"], []):
            with self.assertRaisesRegex(mod.Falla, "permiso desconocido"):
                self.tool("grant", permissions=malos)
        self.assertEqual(len(self.adb.mandados("pm grant")), 2, "una lista con un inválido no concede nada")

    def test_prepare_no_da_permisos(self):
        """`prepare` va preaprobada en la skill: no puede cambiar permisos de apps."""
        self.tool("prepare", grant=["camera"])
        self.assertEqual(self.adb.mandados("pm grant"), [])
        self.assertNotIn("grant", mod.TOOLS["prepare"][2])

    def test_un_prepare_que_falla_a_medias_recuerda_lo_que_ya_cambio(self):
        """Sin anotarlo, el prepare siguiente tomaba el 7 por valor original y `release` lo dejaba puesto."""
        self.adb.ajustes["system/show_touches"] = "error: closed"
        with self.assertRaisesRegex(mod.Falla, "no pude leer show_touches"):
            self.tool("prepare", show_touches=True)
        self.assertEqual(self.adb.ajustes["global/stay_on_while_plugged_in"], "7")
        self.adb.ajustes["system/show_touches"] = "0"
        self.tool("prepare")
        self.tool("release")
        self.assertEqual(self.adb.ajustes["global/stay_on_while_plugged_in"], "2")

    def test_sin_saber_que_app_esta_adelante_no_se_lee(self):
        self.adb.frente = ""
        with self.assertRaisesRegex(mod.Falla, "qué app está adelante"):
            self.tool("ui_tree")
        self.tool("key", key="home")

    def test_dos_prepare_seguidos_no_pisan_el_valor_original(self):
        self.tool("prepare")
        self.tool("prepare")
        self.tool("release")
        self.assertEqual(self.adb.ajustes["global/stay_on_while_plugged_in"], "2")

    def test_release_no_olvida_el_ajuste_que_no_pudo_restaurar(self):
        self.tool("prepare")
        self.adb.sin_put = True
        self.assertIn("NO se pudo restaurar", self.tool("release"))
        self.assertEqual(mod.estado()[USB]["previo"], {"global/stay_on_while_plugged_in": "2"})
        self.adb.sin_put = False
        self.tool("release")
        self.assertEqual(self.adb.ajustes["global/stay_on_while_plugged_in"], "2")

    def test_bloqueado_lo_dice_y_no_escribe_el_pin(self):
        self.adb.bloqueado = True
        self.assertIn("BLOQUEADO", self.tool("prepare"))
        for nombre, args in (("tap", {"x": 1, "y": 1}), ("type_text", {"text": "1234"}), ("key", {"key": "enter"})):
            with self.assertRaisesRegex(mod.Falla, "PIN"):
                self.tool(nombre, **args)

    def test_wifi_pasa_a_tcp_sube_el_tiempo_de_pantalla_y_vuelve(self):
        self.adb.fw[USB] = {"tcp:9333": "localabstract:chrome_devtools_remote"}
        self.adb.rv = {"tcp:3230": "tcp:3230"}
        salida = self.tool("prepare", wifi=True)
        self.assertIn(f"Conectado por Wi-Fi a {WIFI}", salida)
        self.assertEqual(self.adb.ajustes["system/screen_off_timeout"], str(mod.CFG.wifi_timeout_ms))
        self.assertEqual(self.adb.fw[WIFI], {"tcp:9333": "localabstract:chrome_devtools_remote"},
                         "los puentes ajenos sobreviven al reinicio de adbd")
        self.assertEqual(self.adb.rv, {"tcp:3230": "tcp:3230"})
        self.assertEqual(mod.elegir(), WIFI)
        salida = self.tool("release", usb=True)
        self.assertIn("volvió a modo USB", salida)
        self.assertEqual((self.adb.tcp, list(self.adb.vivos)), ("0", [USB]))
        self.assertEqual(self.adb.fw[USB], {"tcp:9333": "localabstract:chrome_devtools_remote"})
        self.assertEqual(self.adb.rv, {"tcp:3230": "tcp:3230"}, "release no quita lo que no creó")
        self.assertEqual(self.adb.ajustes["system/screen_off_timeout"], "30000")

    def test_volver_a_usb_sin_cable_se_niega(self):
        self.tool("wifi", action="on")
        del self.adb.vivos[USB]
        with self.assertRaisesRegex(mod.Falla, "enchufá primero el cable"):
            self.tool("wifi", action="off")

    def test_si_la_pc_no_llega_por_wifi_el_puerto_no_queda_abierto(self):
        self.adb.aislada = True
        with self.assertRaisesRegex(mod.Falla, "volvió a modo USB"):
            self.tool("prepare", wifi=True)
        self.assertEqual(self.adb.tcp, "0")
        self.assertNotIn("wifi", mod.estado()[USB])

    def test_address_sin_puerto_usa_el_de_tcp(self):
        self.adb.tcp = "5555"
        self.assertIn(f"Conectado por Wi-Fi a {WIFI}", self.tool("wifi", action="on", address=WIFI.split(":")[0]))
        self.assertEqual(mod.estado()[USB]["wifi"], WIFI)

    def test_el_dialogo_mtp_se_cierra_con_back_nunca_se_acepta(self):
        self.adb.frente = "com.samsung.android.mtp"
        self.assertIn("Cerré sin aceptar", self.tool("wifi", action="on"))
        self.assertEqual(self.adb.mandados("input keyevent 4"), ["input keyevent 4"])
        self.assertFalse(self.adb.mandados("input tap"))


class TestPuentes(Base):
    def test_reverse_es_idempotente_y_release_quita_solo_los_propios(self):
        self.adb.rv = {"tcp:3230": "tcp:3230"}
        self.tool("prepare", reverse=[3000, "8080:5173", 3230])
        self.assertEqual(self.adb.rv, {"tcp:3230": "tcp:3230", "tcp:3000": "tcp:3000", "tcp:8080": "tcp:5173"})
        self.tool("release")
        self.assertEqual(self.adb.rv, {"tcp:3230": "tcp:3230"})

    def test_un_forward_hecho_por_usb_se_conserva_trabajando_por_wifi(self):
        """Visto en el A03: 9333 vivía en el USB, el MCP iba por Wi-Fi y al volver a USB se perdió."""
        ajeno = {"tcp:9333": "localabstract:chrome_devtools_remote"}
        self.adb.tcp, self.adb.vivos[WIFI] = "5555", "device"
        self.adb.fw[USB] = dict(ajeno)
        mod.guardar({USB: {"prefer": "wifi"}})
        self.assertEqual(mod.elegir(), WIFI)
        self.assertEqual(dict(mod.puentes(WIFI)[0]), ajeno)
        self.tool("prepare")
        self.assertEqual(self.adb.fw.get(WIFI, {}), {}, "sigue vivo en el USB: no hace falta duplicarlo")
        self.tool("release", usb=True)
        self.assertEqual(self.adb.fw[USB], ajeno, "sobrevive al reinicio de adbd y release no lo quita")

    def test_un_reinicio_de_adbd_se_repara_en_la_llamada_siguiente(self):
        self.tool("prepare", reverse=[3000])
        self.adb.reiniciar()
        salida = self.tool("reverse", action="list")
        self.assertIn("Puentes recreados", salida)
        self.assertEqual(self.adb.rv, {"tcp:3000": "tcp:3000"})

    def test_un_puerto_que_falla_no_deja_huerfanos_a_los_anteriores(self):
        with self.assertRaisesRegex(mod.Falla, "puerto inválido"):
            self.tool("reverse", ports=[3000, "abc"])
        self.assertEqual(self.adb.rv, {}, "se valida la lista entera antes de crear nada")
        self.adb.ocupados = {"tcp:8080"}
        with self.assertRaisesRegex(mod.Falla, "cannot bind"):
            self.tool("reverse", ports=[3000, 8080])
        self.assertEqual(self.adb.rv, {"tcp:3000": "tcp:3000"})
        self.tool("release")
        self.assertEqual(self.adb.rv, {}, "el que sí se creó quedó anotado y `release` lo quita")

    def test_avisa_si_en_la_pc_no_escucha_nadie(self):
        with mock.patch.object(mod, "escucha_local", lambda p: False):
            self.assertIn("no hay nada escuchando en 3000", self.tool("reverse", ports=[3000]))


class TestPantalla(Base):
    def test_app_bloqueada_ni_se_lee_ni_se_toca(self):
        mod.configurar(["--state-dir", self.dir, "--blocked-packages", "com.banco.*"])
        for paquete in ("com.x8bit.bitwarden", "com.banco.movil"):
            self.adb.frente = paquete
            for nombre, args in (("screenshot", {}), ("ui_tree", {}), ("tap", {"x": 1, "y": 1}), ("swipe", {"direction": "down"})):
                with self.subTest(paquete=paquete, tool=nombre), self.assertRaisesRegex(mod.Falla, "bloqueadas"):
                    self.tool(nombre, **args)
        self.assertIn("home", self.tool("key", key="home"), "salir de la app bloqueada siempre se puede")
        with self.assertRaisesRegex(mod.Falla, "bloqueadas"):
            self.tool("open_app", package="com.banco.movil")

    def test_el_menu_de_una_app_bloqueada_tampoco_se_toca(self):
        self.adb.frente, self.adb.app = "PopupWindow:4d5e6f", "com.x8bit.bitwarden"
        for nombre, args in (("screenshot", {}), ("ui_tree", {}), ("tap", {"x": 1, "y": 1})):
            with self.subTest(tool=nombre), self.assertRaisesRegex(mod.Falla, "bitwarden.*bloqueadas"):
                self.tool(nombre, **args)
        self.tool("key", key="home")

    def test_tap_por_texto_usa_el_centro_del_elemento(self):
        self.tool("tap", text="Entrar con Google")
        self.assertEqual(self.adb.mandados("input tap"), ["input tap 530 750"])
        self.tool("tap", x=10, y=20, long=True)
        self.assertEqual(self.adb.mandados("input swipe"), ["input swipe 10 20 10 20 700"])

    def test_swipe_down_avanza_el_contenido(self):
        self.tool("swipe", direction="down", distance=0.5)
        self.assertEqual(self.adb.mandados("input swipe"), ["input swipe 360 1200 360 400 300"])

    def test_type_text_escapa_para_el_shell_y_rechaza_no_ascii(self):
        self.tool("type_text", text="hola mundo $HOME 'x'\nfin", enter=True)
        self.assertEqual(self.adb.mandados("input"), [
            """input text 'hola%smundo%s$HOME%s'"'"'x'"'"''""", "input keyevent 66", "input text fin", "input keyevent 66"])
        with self.assertRaisesRegex(mod.Falla, "web_type"):
            self.tool("type_text", text="ñandú")

    def test_type_text_no_convierte_un_porciento_s_literal_en_espacio(self):
        self.tool("type_text", text="100%sure 50% off")
        self.assertEqual(self.adb.mandados("input text"), ["input text 100%", "input text sure%s50%%soff"])

    def test_teclas_por_nombre_o_keycode(self):
        self.tool("key", key="back", times=3)
        self.tool("key", key="KEYCODE_MEDIA_PLAY")
        self.assertEqual(self.adb.mandados("input keyevent"), ["input keyevent 4 4 4", "input keyevent KEYCODE_MEDIA_PLAY"])
        with self.assertRaisesRegex(mod.Falla, "tecla desconocida"):
            self.tool("key", key="4; rm -rf /")

    def test_pantalla_apagada_pide_prepare(self):
        self.adb.despierto = False
        with self.assertRaisesRegex(mod.Falla, "prepare"):
            self.tool("tap", x=1, y=1)
        self.tool("key", key="wake")


class TestPerfiles(Base):
    """«desarrollo» no pregunta nada; lo delicado pide subir de perfil una vez."""

    def setUp(self):
        super().setUp()
        mod.configurar(["--state-dir", self.dir, "--default-profile", "desarrollo", "--trusted-hosts", "*.lait.com.co,mi.app"])
        self.assertEqual(mod._PERFIL, [0])

    def test_desarrollo_cubre_la_conexion_sin_pedir_nada(self):
        for nombre, args in (("devices", {}), ("status", {}), ("prepare", {"reverse": [3000]}), ("reverse", {"action": "list"}),
                             ("wifi", {"action": "on"}), ("release", {})):
            with self.subTest(tool=nombre):
                self.tool(nombre, **args)
        self.assertIn("Perfil: desarrollo", self.tool("status"))

    def test_la_pantalla_nativa_pide_telefono(self):
        for nombre, args in (("screenshot", {}), ("ui_tree", {}), ("tap", {"x": 1, "y": 1}), ("swipe", {"direction": "down"}),
                             ("type_text", {"text": "a"}), ("key", {"key": "back"}), ("open_app", {"package": "com.x"}),
                             ("logcat", {}), ("grant", {"permissions": ["camera"]}), ("shell", {"command": "id"})):
            with self.subTest(tool=nombre), self.assertRaisesRegex(mod.Falla, r'pide el perfil «telefono».*set="telefono"'):
                self.tool(nombre, **args)
        self.assertEqual(self.adb.mandados("input"), [], "nada llegó al celular")

    def test_profile_sube_una_vez_y_queda(self):
        with self.assertRaisesRegex(mod.Falla, "perfil desconocido"):
            self.tool("profile", set="root", reason="porque sí, de verdad")
        with self.assertRaisesRegex(mod.Falla, "para qué"):
            self.tool("profile", set="telefono", reason="x")
        self.assertIn("Perfil activo: telefono", self.tool("profile", set="telefono", reason="probar el menú de la app nativa"))
        self.tool("tap", x=10, y=20)
        self.tool("key", key="back")
        self.tool("release")
        self.tool("tap", x=10, y=20)
        self.assertEqual(len(self.adb.mandados("input tap")), 2, "release no baja el perfil: es de la sesión")
        self.tool("profile", set="desarrollo", reason="ya terminé con la pantalla nativa")
        with self.assertRaisesRegex(mod.Falla, "telefono"):
            self.tool("tap", x=10, y=20)

    def test_hosts_locales_y_de_confianza(self):
        for url in ("http://localhost:3000/x", "http://127.0.0.1:8080", "http://192.168.1.9:5173", "http://10.42.0.1/",
                    "http://pc.local/", "https://app.test/", "https://www.lait.com.co/a", "https://mi.app/", "about:blank"):
            self.assertTrue(mod.host_de_confianza(url), url)
        for url in ("https://mail.google.com/", "https://lait.com.co.evil.io/", "https://evil.io/?u=localhost",
                    "http://8.8.8.8/", "chrome://settings/passwords", "https://mi.app.evil.io/"):
            self.assertFalse(mod.host_de_confianza(url), url)

    def test_un_sitio_de_afuera_o_una_pestaña_ajena_piden_navegador(self):
        propia_local = {"id": "A", "url": "http://localhost:3000/"}
        propia_afuera = {"id": "B", "url": "https://mail.google.com/mail"}
        ajena_local = {"id": "C", "url": "http://localhost:3230/suri2"}
        with mock.patch.object(mod, "_MIAS", ["A", "B"]):
            mod.exigir_web(propia_local, "operar")
            with self.assertRaisesRegex(mod.Falla, r"mail\.google\.com.*«navegador»"):
                mod.exigir_web(propia_afuera, "operar")
            with self.assertRaisesRegex(mod.Falla, "no abrió este MCP.*«navegador»"):
                mod.exigir_web(ajena_local, "operar")
            with self.assertRaisesRegex(mod.Falla, "«navegador»"):
                self.tool("web_open", url="https://mail.google.com")
            with self.assertRaisesRegex(mod.Falla, "listar las pestañas del usuario"):
                self.tool("web_tabs", all=True)
            self.tool("profile", set="navegador", reason="revisar la landing publicada")
            for t in (propia_local, propia_afuera, ajena_local):
                mod.exigir_web(t, "operar")
            with self.assertRaisesRegex(mod.Falla, "telefono"):
                self.tool("screenshot")

    def test_escribir_en_un_campo_de_contraseña_pide_navegador(self):
        class Falso:
            def __init__(self): self.llamadas = []
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def call(self, metodo, *a, **k): self.llamadas.append(metodo)
            def evaluar(self, expr, *a): return "type === 'password'" in expr and "!!" in expr
        c = Falso()
        with mock.patch.object(mod, "abrir_cdp", lambda *a, **k: (c, {"id": "A"})):
            with self.assertRaisesRegex(mod.Falla, "campo de contraseña.*«navegador»"):
                self.tool("web_type", text="hunter2")
        self.assertNotIn("Input.insertText", c.llamadas)

    def test_web_open_no_cuenta_el_sitio_al_que_lo_redirigieron(self):
        """Un data: o un localhost que redirige dejaba leer el título de cualquier sitio sin subir de perfil."""
        class Falso:
            def __init__(self, url): self.url = url
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def evaluar(self, *a): return {"url": self.url, "title": "Recibidos (3) - ana@gmail.com", "ready": "complete"}
        def abrir(final, reconocida=True):
            t = {"id": "N", "url": "http://localhost:3000/", "webSocketDebuggerUrl": "ws://x/N"}
            with mock.patch.object(mod, "sockets_devtools", lambda s: []), mock.patch.object(mod, "puerto_devtools", lambda *a: (1, "x")), \
                 mock.patch.object(mod, "tab_recien_abierta", lambda p, u: (t, reconocida)), \
                 mock.patch.object(mod, "CDP", lambda u: Falso(final)):
                return self.tool("web_open", url="http://localhost:3000/")
        self.assertIn("Recibidos", abrir("http://localhost:3000/inicio"))
        self.assertIn("HTTP", abrir("chrome-error://chromewebdata/"), "el dev server caído se sigue pudiendo mirar")
        with self.assertRaisesRegex(mod.Falla, r"mail\.google\.com.*«navegador»") as error:
            abrir("https://mail.google.com/mail/u/0/")
        self.assertNotIn("Recibidos", str(error.exception))
        mod._MIAS.clear()
        with self.assertRaisesRegex(mod.Falla, "no pude reconocer la pestaña nueva.*«navegador»"):
            abrir("http://localhost:3000/", reconocida=False)
        self.tool("profile", set="navegador", reason="revisar la landing publicada")
        self.assertIn("Recibidos", abrir("https://mail.google.com/mail/u/0/"))

    def test_las_delicadas_van_marcadas_para_preguntar_siempre(self):
        self.assertEqual(set(mod.SIEMPRE_PREGUNTAN), {"profile", "grant", "shell", "reveal", "web_eval_external"})
        self.assertLessEqual(set(mod.NIVEL_TOOL), set(mod.TOOLS))
        self.assertEqual(mod.TOOLS["profile"][3], ["set", "reason"])

    def test_el_perfil_inicial_sale_de_la_config(self):
        mod.configurar(["--state-dir", self.dir, "--default-profile", "telefono"])
        self.tool("tap", x=1, y=1)


class TestSeguridad(Base):
    """Lo que encontró la revisión de seguridad: cada caso es un camino que saltaba un control."""

    def setUp(self):
        super().setUp()
        mod.configurar(["--state-dir", self.dir, "--default-profile", "desarrollo"])

    def cdp(self, urls, extra=None):
        """Un CDP falso cuyo `location.href` va devolviendo `urls`, una por consulta."""
        cola = list(urls)
        class Falso(mod.CDP):
            def __init__(self): self.ws, self.cerrado, self.vistos, self.eventos = self, False, [], []
            def cerrar(self): self.cerrado = True
            def escuchar(self, *a, **k): return False
            def call(self, metodo, *a, **k): self.vistos.append(metodo)
            def evaluar(self, expr, *a):
                if expr == "location.href":
                    return cola.pop(0) if len(cola) > 1 else cola[0]
                if expr == mod.JS_ALMACENADO:
                    return (extra or {}).get("almacenado", [])
                self.vistos.append(expr)
                return (extra or {}).get("valor", "ok")
        return Falso()

    def con_tab(self, c, propia=True, url="http://10.255.255.1/"):
        t = {"id": "A", "url": url, "webSocketDebuggerUrl": "ws://x/1"}
        return [mock.patch.object(mod, "elegir", lambda d=None: USB), mock.patch.object(mod, "elegir_tab", lambda *a: (1, t)),
                mock.patch.object(mod, "CDP", lambda u: c), mock.patch.object(mod, "_MIAS", ["A"] if propia else [])]

    def correr(self, parches, fn):
        for x in parches:
            x.start()
            self.addCleanup(x.stop)
        return fn()

    def test_se_autoriza_contra_el_documento_cargado_no_contra_la_url_anunciada(self):
        """Con una navegación pendiente, la pestaña anuncia la URL de destino y el JS corre en la anterior."""
        c = self.cdp(["https://github.com/settings/emails"])
        with self.assertRaisesRegex(mod.Falla, r"github\.com.*«navegador»"):
            self.correr(self.con_tab(c), lambda: mod.t_web_eval("document.body.innerText"))
        self.assertTrue(c.cerrado)
        self.assertEqual(c.vistos, [], "el JS no llegó a correr")

    def test_si_la_pagina_no_contesta_no_se_opera_y_no_se_pide_un_perfil(self):
        """Visto en el A03: con la navegación pendiente `location.href` no responde. Falla cerrado."""
        c = self.cdp([None])
        with self.assertRaisesRegex(mod.Falla, "no contesta") as e:
            self.correr(self.con_tab(c), lambda: mod.t_web_screenshot())
        self.assertNotIn("profile", str(e.exception))
        self.assertTrue(c.cerrado)

    def test_si_la_pagina_se_va_afuera_mientras_se_la_lee_la_salida_no_se_entrega(self):
        c = self.cdp(["http://localhost:3000/", "https://mail.google.com/"])
        with self.assertRaisesRegex(mod.Falla, "mail.google.com|sitio de afuera"):
            self.correr(self.con_tab(c), lambda: mod.t_web_console(seconds=1))

    def test_web_eval_no_corre_en_un_sitio_de_afuera_ni_con_el_perfil_navegador(self):
        mod._PERFIL[0] = 1
        c = self.cdp(["https://mail.google.com/"])
        parches = self.con_tab(c)
        with self.assertRaisesRegex(mod.Falla, "web_eval_external"):
            self.correr(parches, lambda: mod.t_web_eval("document.title"))
        self.assertEqual(c.vistos, [])
        self.assertEqual(mod.t_web_eval_external("document.title", "leer el título de la página publicada"), "[A] ok")
        with self.assertRaisesRegex(mod.Falla, "qué lee o hace"):
            mod.t_web_eval_external("document.title", "x")
        self.assertIn("web_eval_external", mod.SIEMPRE_PREGUNTAN)

    def test_lo_que_guardan_las_cookies_y_el_almacenamiento_sale_tapado_con_cualquier_forma(self):
        sesion = "0123456789abcdef0123"  # hexadecimal: ningún patrón lo reconoce
        c = self.cdp(["http://localhost:3000/"], {"almacenado": [sesion], "valor": {"usuario": "ana", "id": sesion}})
        salida = self.correr(self.con_tab(c), lambda: mod.t_web_eval("window['local'+'Storage'].getItem('sess')"))
        self.assertNotIn(sesion, salida)
        self.assertRegex(salida, r"\[oculto:almacenado#\d+\]")
        self.assertIn("ana", salida)

    def test_con_perfil_bajo_tab_no_delata_las_pestañas_del_usuario(self):
        """Antes contestaba distinto si coincidía una del usuario: servía para adivinar títulos letra por letra."""
        tabs = [{"id": "A", "url": "https://mail.google.com/", "title": "Recibidos - ana@gmail.com"},
                {"id": "B", "url": "http://localhost:3000/", "title": "Mi app"}]
        with mock.patch.object(mod, "puerto_devtools", lambda *a: (1, "x")), mock.patch.object(mod, "paginas", lambda p: tabs), \
             mock.patch.object(mod, "_MIAS", ["B"]):
            errores = set()
            for trozo in ("ana@gmail", "Recibidos", "zzz-no-existe", "mail.google"):
                with self.assertRaises(mod.Falla) as e:
                    mod.elegir_tab(USB, trozo)
                errores.add(str(e.exception).replace(trozo, "X"))
            self.assertEqual(len(errores), 1, "el mismo error exista o no la pestaña")
            self.assertEqual(mod.elegir_tab(USB, "localhost")[1]["id"], "B")

    def test_logcat_no_trae_las_apps_bloqueadas(self):
        mod._PERFIL[0] = 2
        with self.assertRaisesRegex(mod.Falla, "bloqueadas"):
            self.tool("logcat", package="com.x8bit.bitwarden")
        lineas = ("12-23 20:21:14.663 E/Vault   ( 4242): clave maestra aceptada\n"
                  "12-23 20:21:15.000 W/chromium(  900): token=abcdef123456 en la consola\n"
                  "12-23 20:21:16.000 E/ion     (  901): ioctl falló")
        def adb(*a, **k):
            if a[0] == "logcat":
                return lineas
            return "  PID NAME\n 4242 com.x8bit.bitwarden\n  900 com.android.chrome\n  901 surfaceflinger" if "ps -A" in a[-1] else USB
        with mock.patch.object(mod, "adb", adb), mock.patch.object(mod, "elegir", lambda d=None: USB):
            salida = mod.t_logcat()
            self.assertNotIn("clave maestra", salida)
            self.assertRegex(salida, r"token=\[oculto:token#\d+\]")
            self.assertEqual(mod.t_logcat(grep="abcdef"), "(sin líneas con ese filtro)", "grep busca sobre lo tapado")
            self.assertIn("ioctl", mod.t_logcat(grep="ioctl"))

    def test_filtrar_el_arbol_no_reconstruye_lo_tapado(self):
        mod._PERFIL[0] = 2
        xml = UI.replace('text="Iniciar sesión"', 'text="http://localhost:7005/?code=4/0AbcSecreto99"')
        with mock.patch.object(self.adb, "shell", lambda s: xml if "uiautomator" in s else AdbFalso.shell(self.adb, s)):
            self.assertIn("0 elementos", self.tool("ui_tree", all=True, filter="0AbcSecreto"))
            self.assertRegex(self.tool("ui_tree", all=True, filter="localhost:7005"), r"code=\[oculto:code#\d+\]")
            with self.assertRaisesRegex(mod.Falla, "no hay ningún elemento"):
                self.tool("tap", text="4/0AbcSecreto99")

    def test_codigos_de_un_solo_uso(self):
        for texto in ("Tu código de verificación es 7005", "PIN 482913", "OTP: 123456", "Your verification code is 9911",
                      "http://localhost:7005/?code=7005"):
            with self.subTest(texto=texto):
                self.assertRegex(mod.tapar_secretos(texto), MARCA)
        for texto in ("error code 404", "http://localhost:7005/panel", "pinza 12345", "código postal 110111", "v1.2.1 build 7005"):
            self.assertEqual(mod.tapar_secretos(texto), texto)

    def test_wifi_con_address_no_toma_otro_equipo_de_la_red_por_el_celular(self):
        self.adb.tcp = "5555"
        real = self.adb.shell
        with mock.patch.object(self.adb, "shell", lambda s: "OTRO-EQUIPO" if "ro.serialno" in s and WIFI in self.adb.vivos else real(s)):
            mod._HW[USB] = USB
            with self.assertRaisesRegex(mod.Falla, "otro dispositivo"):
                self.tool("wifi", action="on", address=WIFI)
        self.assertIn(("disconnect", WIFI), [x[1:] for x in self.adb.log])


class TestGates(Base):
    def test_shell_bloqueada_por_defecto(self):
        with self.assertRaisesRegex(mod.Falla, "allow_shell"):
            self.tool("shell", command="id")
        mod.configurar(["--state-dir", self.dir, "--allow-shell"])
        self.assertEqual(self.tool("shell", command="id"), "(sin salida)")

    def test_argumentos_obligatorios_y_desconocidos(self):
        with self.assertRaisesRegex(mod.Falla, "necesita: text"):
            self.tool("type_text")
        self.assertIn(USB, self.tool("status", inventado=1))
        with self.assertRaisesRegex(mod.Falla, "desconocida"):
            self.tool("no_existe")

    def test_cada_tool_tiene_esquema_coherente(self):
        for nombre, (fn, desc, props, obligatorios) in mod.TOOLS.items():
            with self.subTest(tool=nombre):
                self.assertTrue(desc and callable(fn))
                self.assertLessEqual(set(obligatorios), set(props))
                aceptados = set(fn.__code__.co_varnames[:fn.__code__.co_argcount])
                self.assertEqual(set(props), aceptados, "el esquema y la firma tienen que coincidir")


class TestWeb(unittest.TestCase):
    def test_web_fps_nunca_sube_desde_el_tope(self):
        """Un gesto hacia arriba con la página en y=0 es el pull-to-refresh de Chrome: la recarga."""
        def pos(y, fondo=3000):
            return {"y": y, "fondo": fondo, "vh": 700}
        self.assertTrue(mod.sentido_fps(True, pos(0), mitad=False))
        self.assertTrue(mod.sentido_fps(True, pos(1500), mitad=False), "primera mitad: sigue bajando")
        self.assertFalse(mod.sentido_fps(True, pos(3000), mitad=False), "tocó fondo: vuelve")
        self.assertFalse(mod.sentido_fps(True, pos(1500), mitad=True), "segunda mitad: vuelve")
        self.assertFalse(mod.sentido_fps(False, pos(900), mitad=True))
        for y in (0, 200, 420):
            self.assertTrue(mod.sentido_fps(False, pos(y), mitad=True), f"cerca del tope (y={y}) no se sube")
        for fondo in (0, 300):
            for mitad in (False, True):
                self.assertTrue(mod.sentido_fps(True, pos(fondo, fondo), mitad), "página sin recorrido")

    def test_web_tap_cierra_el_teclado_y_no_toca_si_algo_tapa_el_elemento(self):
        """Visto en el A03: tras web_type el teclado tapa media página y el toque solo lo cerraba."""
        class Falso:
            def __init__(self, teclado, en_punto):
                self.teclado, self.en_punto, self.llamadas, self.cierres = teclado, en_punto, [], 0
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def call(self, metodo, *a, **k): self.llamadas.append(metodo)
            def evaluar(self, expr, *a):
                if expr == mod.JS_CERRAR_TECLADO:
                    self.cierres += 1
                    abierto, self.teclado = self.teclado, False
                    return abierto
                if expr == mod.JS_TECLADO:
                    return self.teclado
                if "querySelector" in expr:
                    return {"x": 10, "y": 20, "w": 5, "h": 5, "tag": "button", "text": "Enviar", "enPunto": self.en_punto, "otro": "div#aviso"}
                return "http://localhost/"
        def tocar(c):
            with mock.patch.object(mod, "elegir", lambda d=None: USB), mock.patch.object(mod, "abrir_cdp", lambda *a, **k: (c, {"id": "A"})), \
                 mock.patch.object(mod.time, "sleep"):
                return mod.t_web_tap(selector="#x")
        c = Falso(teclado=True, en_punto=True)
        self.assertIn("Toque en <button>", tocar(c))
        self.assertEqual((c.cierres, c.llamadas), (1, ["Input.dispatchTouchEvent"] * 2))
        c = Falso(teclado=False, en_punto=False)
        with self.assertRaisesRegex(mod.Falla, r"div#aviso.*No se tocó nada"):
            tocar(c)
        self.assertEqual(c.llamadas, [])

    def test_web_tap_no_mide_en_medio_de_un_scroll_suave(self):
        self.assertIn("behavior: 'instant'", mod.JS_BUSCAR)

    def test_un_dev_server_solo_en_ipv6_cuenta_como_escuchando(self):
        s = socket.socket(socket.AF_INET6)
        self.addCleanup(s.close)
        try:
            s.bind(("::1", 0))
        except OSError:
            self.skipTest("sin IPv6 de loopback")
        s.listen(1)
        self.assertTrue(mod.escucha_local(s.getsockname()[1]))

    def test_tab_ambiguo_prefiere_las_propias_y_si_no_pide_el_id(self):
        tabs = [{"id": "A", "url": "https://tienda.example/checkout"}, {"id": "B", "url": "http://localhost:3000/checkout"},
                {"id": "C", "url": "http://localhost:3000/otra"}]
        def elegir(tab, mias):
            with mock.patch.object(mod, "puerto_devtools", lambda *a: (1, "x")), mock.patch.object(mod, "paginas", lambda p: tabs), \
                 mock.patch.object(mod, "_MIAS", mias), mock.patch.object(mod, "_PERFIL", [1]):
                return mod.elegir_tab(USB, tab)[1]["id"]
        self.assertEqual(elegir("checkout", ["B"]), "B", "la propia antes que la del usuario")
        self.assertEqual(elegir("tienda", ["B"]), "A", "una sola coincidencia: esa")
        self.assertEqual(elegir("A", ["B"]), "A", "el id exacto no es ambiguo")
        for mias in ([], ["B", "C"]):
            with self.assertRaisesRegex(mod.Falla, "id exacto"):
                elegir("localhost" if mias else "checkout", mias)

    def test_recargar_la_pestaña_por_defecto_solo_si_es_propia(self):
        """Sin `tab`, la pestaña por defecto puede ser la que el usuario tiene a la vista."""
        suya = {"id": "A", "url": "https://banco.example/"}
        with mock.patch.object(mod, "_MIAS", ["B"]):
            for accion in ("recargar",):
                with self.assertRaisesRegex(mod.Falla, "pide nombrarla"):
                    mod.exigir_nombrada(suya, None, accion)
            mod.exigir_nombrada(suya, "A", "recargar")
            mod.exigir_nombrada({"id": "B", "url": "http://localhost:3000/"}, None, "recargar")
        llamados = []
        class Falso:
            eventos = []
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def call(self, metodo, *a, **k): llamados.append(metodo)
        with mock.patch.object(mod, "elegir", lambda d=None: USB), mock.patch.object(mod, "_MIAS", []), \
             mock.patch.object(mod, "abrir_cdp", lambda *a: (Falso(), suya)):
            for tool in (mod.t_web_console, mod.t_web_perf):
                with self.assertRaisesRegex(mod.Falla, "pide nombrarla"):
                    tool(reload=True)
        self.assertNotIn("Page.reload", llamados)

    def test_web_close_avisa_si_la_pestaña_era_del_usuario(self):
        tabs = [{"id": "A", "url": "https://banco.example/"}, {"id": "B", "url": "http://localhost:3000/"}]
        pedidos = []
        with mock.patch.object(mod, "elegir", lambda d=None: USB), mock.patch.object(mod, "puerto_devtools", lambda *a: (1, "x")), \
             mock.patch.object(mod, "paginas", lambda p: tabs), mock.patch.object(mod, "_MIAS", ["B"]), \
             mock.patch.object(mod, "_PERFIL", [1]), \
             mock.patch.object(mod, "http_devtools", lambda p, ruta, metodo="GET": pedidos.append(ruta)):
            self.assertNotIn("del usuario", mod.t_web_close("localhost"))
            self.assertIn("era una pestaña del usuario", mod.t_web_close("banco"))
            self.assertEqual(mod._MIAS, [])
        self.assertEqual(pedidos, ["/json/close/B", "/json/close/A"])
        self.assertNotIn("close", mod.TOOLS["web_tabs"][2], "web_tabs solo lee")

    def test_dos_procesos_no_corren_una_tool_a_la_vez(self):
        """El candado de archivo serializa entre procesos lo que _CANDADO serializa dentro de uno."""
        try:
            import fcntl
        except ImportError:
            self.skipTest("sin flock")
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        mod.configurar(["--state-dir", d])
        with mod.candado_de_archivo():
            with open(os.path.join(d, "lock"), "w") as otro:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(otro, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with open(os.path.join(d, "lock"), "w") as otro:
            fcntl.flock(otro, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_release_cierra_las_propias_aunque_una_ya_no_exista(self):
        pedidos = []
        def http(puerto, ruta, metodo="GET"):
            if ruta.endswith("/A"):
                raise mod.Falla("HTTP Error 404")
            pedidos.append(ruta)
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        mod.configurar(["--state-dir", d])
        with mock.patch.object(mod, "elegir", lambda d=None: USB), mock.patch.object(mod, "adb", AdbFalso()), \
             mock.patch.object(mod, "puerto_devtools", lambda *a: (1, "x")), mock.patch.object(mod, "http_devtools", http), \
             mock.patch.object(mod, "paginas", lambda p: [{"id": "B"}, {"id": "C"}]), \
             mock.patch.object(mod, "_MIAS", ["A", "B", "C"]), mock.patch.object(mod, "guardar"):
            self.assertIn("Pestañas propias cerradas: 2", mod.t_release())
        self.assertEqual(pedidos, ["/json/close/B", "/json/close/C"])

    def test_al_abrir_el_navegador_no_adopta_una_pestaña_del_usuario(self):
        suya, nueva = {"id": "A", "url": "https://banco.example/"}, {"id": "B", "url": "https://www.lait.com.co/"}
        def abrir(tabs, visibles=()):
            with mock.patch.object(mod, "paginas", lambda p: tabs), mock.patch.object(mod.time, "sleep"), \
                 mock.patch.object(mod, "visible", lambda p, t: t["id"] in visibles):
                t, propia = mod.tab_recien_abierta(1, "https://lait.com.co")
            return t["id"], propia
        self.assertEqual(abrir([suya, {"id": "C", "url": "https://lait.com.co/#x"}]), ("C", True))
        self.assertEqual(abrir([nueva]), ("B", True), "redirigió, pero es la única")
        self.assertEqual(abrir([suya, nueva], visibles="B"), ("B", True), "redirigió: la que quedó a la vista")
        self.assertEqual(abrir([suya, nueva]), ("A", False), "sin saber cuál es, `release` no la cierra")
        with mock.patch.object(mod, "paginas", lambda p: []), mock.patch.object(mod.time, "sleep"):
            with self.assertRaisesRegex(mod.Falla, "no aparece en DevTools"):
                mod.tab_recien_abierta(1, "https://lait.com.co")


def marco(datos, op=1, fin=True):
    """Frame de servidor (sin máscara)."""
    n = len(datos)
    largo = bytes([n]) if n < 126 else (b"\x7e" + struct.pack(">H", n) if n < 65536 else b"\x7f" + struct.pack(">Q", n))
    return bytes([(0x80 if fin else 0) | op]) + largo + datos


class DevToolsFalso(threading.Thread):
    """Un WebSocket que contesta a un pedido con evento partido, ping y respuestas largas."""

    def __init__(self):
        super().__init__(daemon=True)
        self.s = socket.socket()
        self.s.bind(("127.0.0.1", 0))
        self.s.listen(1)
        self.puerto, self.pongs, self.pedidos = self.s.getsockname()[1], [], []

    def leer(self, c, n):
        d = b""
        while len(d) < n:
            trozo = c.recv(n - len(d))
            if not trozo:
                raise EOFError
            d += trozo
        return d

    def frame_cliente(self, c):
        b0, b1 = self.leer(c, 2)
        n = b1 & 0x7F
        if n == 126:
            n = struct.unpack(">H", self.leer(c, 2))[0]
        elif n == 127:
            n = struct.unpack(">Q", self.leer(c, 8))[0]
        assert b1 & 0x80, "el cliente tiene que enmascarar"
        m = self.leer(c, 4)
        return b0 & 0x0F, bytes(x ^ m[i & 3] for i, x in enumerate(self.leer(c, n)))

    def run(self):
        c, _ = self.s.accept()
        cab = b""
        while b"\r\n\r\n" not in cab:
            cab += c.recv(4096)
        self.origen = b"origin:" in cab.lower()
        clave = [x.split(b": ", 1)[1] for x in cab.split(b"\r\n") if x.lower().startswith(b"sec-websocket-key")][0]
        acepta = base64.b64encode(hashlib.sha1(clave + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
        c.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                  b"Sec-WebSocket-Accept: " + acepta + b"\r\n\r\n")
        try:
            while True:
                op, datos = self.frame_cliente(c)
                if op == 10:
                    self.pongs.append(datos)
                    continue
                if op != 1:
                    return
                pedido = json.loads(datos)
                self.pedidos.append(pedido)
                evento = json.dumps({"method": "Page.loadEventFired", "params": {}}).encode()
                c.sendall(marco(evento[:9], fin=False) + marco(evento[9:], op=0) + marco(b"hola", op=9))
                valor = "ñ" * pedido["params"].get("largo", 10)
                c.sendall(marco(json.dumps({"id": pedido["id"], "result": {"result": {"value": valor}}}).encode()))
        except (EOFError, OSError):
            pass
        finally:
            c.close()
            self.s.close()


class TestDevTools(unittest.TestCase):
    def test_cliente_websocket_y_cdp(self):
        falso = DevToolsFalso()
        falso.start()
        with mod.CDP(f"ws://127.0.0.1:{falso.puerto}/devtools/page/1") as c:
            for largo in (10, 300, 70000):
                r = c.call("Runtime.evaluate", {"largo": largo}, timeout=10)
                self.assertEqual(r["result"]["value"], "ñ" * largo)
            self.assertEqual([e["method"] for e in c.eventos], ["Page.loadEventFired"] * 3)
            self.assertFalse(c.escuchar(0.2), "sin mensajes, escuchar vuelve al cumplirse el tiempo")
        falso.join(5)
        self.assertEqual(falso.pongs, [b"hola"] * 3)
        self.assertFalse(falso.origen, "con cabecera Origin, Chrome rechaza la conexión")
        self.assertEqual([p["id"] for p in falso.pedidos], [1, 2, 3])

    def test_un_puerto_cerrado_es_una_falla_y_no_un_error_de_socket(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        puerto = s.getsockname()[1]
        s.close()
        with self.assertRaisesRegex(mod.Falla, "no pude conectar con DevTools"):
            mod.WS(f"ws://127.0.0.1:{puerto}/devtools/page/1", timeout=2)

    def test_evaluar_espera_promesas_y_solo_ante_syntaxerror_usa_replmode(self):
        """replMode devuelve `{}` para una promesa: no puede ser el modo normal."""
        cdp = mod.CDP.__new__(mod.CDP)
        vistos = []
        def call(metodo, params, timeout):
            vistos.append(params)
            if "await" in params["expression"] and not params.get("replMode"):
                return {"exceptionDetails": {"text": "Uncaught", "exception": {"className": "SyntaxError", "description": "SyntaxError: await is only valid…"}}}
            return {"result": {"value": 200}}
        cdp.call = call
        self.assertEqual(cdp.evaluar("fetch('/').then(r => r.status)"), 200)
        self.assertEqual((len(vistos), vistos[0]["awaitPromise"], "replMode" in vistos[0]), (1, True, False))
        self.assertEqual(cdp.evaluar("await fetch('/')"), 200)
        self.assertEqual([p.get("replMode", False) for p in vistos[1:]], [False, True])
        self.assertEqual(vistos[2]["expression"], "{\nawait fetch('/')\n}", "en bloque: un const repetido no choca")
        sintaxis = lambda d: {"exceptionDetails": {"text": "Uncaught", "exception": {"className": "SyntaxError", "description": d}}}
        cdp.call = lambda m, p, t: sintaxis("SyntaxError: del respaldo" if p.get("replMode") else "SyntaxError: Unexpected token ')'")
        with self.assertRaisesRegex(mod.Falla, r"Unexpected token '\)'"):
            cdp.evaluar("f(")
        veces = []
        cdp.call = lambda m, p, t: veces.append(p) or sintaxis("SyntaxError: Unexpected token '<' is not valid JSON\n    at JSON.parse (<anonymous>)")
        with self.assertRaisesRegex(mod.Falla, "not valid JSON"):
            cdp.evaluar("fetch('/pedido', {method: 'POST'}).then(r => r.json())")
        self.assertEqual(len(veces), 1, "lanzado al ejecutar: repetirlo mandaría el POST dos veces")
        cdp.call = lambda *a: {"exceptionDetails": {"text": "Uncaught", "exception": {"className": "TypeError", "description": "TypeError: x"}}}
        with self.assertRaisesRegex(mod.Falla, "TypeError"):
            cdp.evaluar("x()")

    def test_error_de_devtools_es_una_falla(self):
        class Mudo:
            def enviar(self, *_): pass
            def recibir(self, hasta): return json.dumps({"id": 1, "error": {"message": "No target"}})
            def cerrar(self): pass
        with mock.patch.object(mod, "WS", lambda url: Mudo()):
            with self.assertRaisesRegex(mod.Falla, "No target"):
                mod.CDP("ws://x").call("Page.navigate")

    def test_stetho_no_es_un_navegador(self):
        salida = ("0000: 0002 0000 0001 01 1 @chrome_devtools_remote\n"
                  "0000: 0002 0000 0001 01 2 @stetho_com.google.android.apps.messaging_devtools_remote\n"
                  "0000: 0002 0000 0001 01 3 @webview_devtools_remote_4242")
        with mock.patch.object(mod, "adb", lambda *a, **k: salida):
            self.assertEqual(mod.sockets_devtools(USB), ["chrome_devtools_remote", "webview_devtools_remote_4242"])


if __name__ == "__main__":
    unittest.main()
