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
        casos = ["token=abcdef123456", 'Authorization: Basic dXNlcjpwYXNz', "Bearer abc.def-ghi_123456",
                 "postgres://ana:s3creta@db.local/x", '"api_key": "sk-live-9988776655"',
                 "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.c2lnbmF0dXJl", "session_id=0123456789abcdef",
                 "token='abcdef123456'", "{'api_key': 'sk-live-9988776655'}", "'Cookie': 'sid=0123456789abcdef'"]
        for texto in casos:
            with self.subTest(texto=texto):
                salida = mod.tapar_secretos(f"antes {texto} después")
                self.assertIn(mod.OCULTO, salida)
                for trozo in ("abcdef123456", "dXNlcjpwYXNz", "abc.def-ghi", "s3creta", "9988776655", "c2lnbmF0dXJl", "0123456789abcdef"):
                    self.assertNotIn(trozo, salida)

    def test_no_toca_texto_normal(self):
        for texto in ("Toque en @360,450.", "http://localhost:3230/suri2/optimizada", "fps: 60.3, p95: 16.7",
                      "El token de acceso venció"):
            self.assertEqual(mod.tapar_secretos(texto), texto)

    def test_la_salida_de_toda_tool_pasa_por_el_filtro(self):
        with mock.patch.dict(mod.TOOLS, {"x": (lambda: "password=hunter2secret", "", {}, [])}):
            self.assertEqual(mod.ejecutar("x", {})[0], f"password={mod.OCULTO}")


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
        for mala in ("file:///sdcard/x", "javascript://x", "intent://x"):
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
                 mock.patch.object(mod, "_MIAS", mias):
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
