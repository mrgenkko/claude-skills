#!/usr/bin/env python3
"""MCP computer-use-android: el celular real por ADB. Versión 0.1.1.

Envuelve `adb` con stdlib + mcp (Pillow, si está, achica las capturas). Tres partes:
conexión (USB o Wi-Fi, pantalla despierta, puentes de puertos), pantalla (árbol de
uiautomator, toques, teclas) y web (el Chrome del celular por DevTools).
"""

import argparse
import base64
import contextlib
import fnmatch
import io
import ipaddress
import json
import os
import re
import shlex
import socket
import struct
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

VERSION = "0.1.1"
OCULTO = "[oculto]"
TMP_UI = "/data/local/tmp/cua-ui.xml"
SOCKET_CHROME = "chrome_devtools_remote"
MAX_TEXTO = 20000

# Gestores de claves, autenticadores y billeteras: ni se leen ni se tocan. Los bancos
# de cada uno se suman con `blocked_packages` en mcps.json.
BLOQUEADOS_BASE = (
    "com.x8bit.bitwarden", "com.bitwarden.*", "com.lastpass.*", "com.agilebits.onepassword",
    "com.onepassword.*", "com.dashlane", "com.nordpass.*", "proton.android.pass",
    "org.keepassdroid", "com.kunzisoft.keepass.*", "keepass2android.*",
    "com.azure.authenticator", "com.google.android.apps.authenticator2", "com.authy.authy",
    "com.samsung.android.samsungpass*", "com.samsung.android.authfw",
    "com.samsung.android.spay*", "com.google.android.apps.walletnfcrel",
)
DIALOGOS_USB = ("com.samsung.android.mtp",)
TECLAS = {
    "back": 4, "home": 3, "recents": 187, "enter": 66, "tab": 61, "delete": 67, "escape": 111,
    "up": 19, "down": 20, "left": 21, "right": 22, "menu": 82, "search": 84, "wake": 224,
    "sleep": 223, "volume_up": 24, "volume_down": 25, "paste": 279, "page_up": 92, "page_down": 93,
}
PERMISOS = {
    "camera": "android.permission.CAMERA", "microphone": "android.permission.RECORD_AUDIO",
    "location": "android.permission.ACCESS_FINE_LOCATION",
    "notifications": "android.permission.POST_NOTIFICATIONS",
}


# Perfiles de uso, acumulativos. El primero no pide nada; subir es una sola aprobación del
# usuario (la tool `profile`) y dura lo que el proceso, o sea la sesión.
PERFILES = ("desarrollo", "navegador", "telefono")
QUE_CUBRE = {
    "desarrollo": "conexión, y páginas locales o de confianza en las pestañas que abre el MCP",
    "navegador": "además cualquier sitio, las pestañas del usuario y los campos de contraseña",
    "telefono": "además la pantalla nativa: capturas, árbol, toques, teclas, apps y logcat",
}
NIVEL_TOOL = dict.fromkeys(("screenshot", "ui_tree", "tap", "swipe", "type_text", "key", "open_app", "logcat",
                            "grant", "shell"), 2)
# Estas piden al usuario en cada llamada, con cualquier perfil y en cualquier modo de permisos.
SIEMPRE_PREGUNTAN = ("profile", "grant", "shell", "reveal", "web_eval_external")
HOSTS_LOCALES = ("localhost", "*.localhost", "*.local", "*.test", "*.lan", "*.internal", "*.home.arpa")


class Falla(Exception):
    """Error con un mensaje que el agente puede resolver."""


class SinRuta(Falla):
    """La PC no llega al celular por la red."""


class Cfg:
    name = "computer-use-android"
    adb = "adb"
    serial = ""
    prefer = "usb"
    allow_shell = False
    bloqueados = BLOQUEADOS_BASE
    state_dir = os.path.join(os.path.expanduser("~"), ".local", "state", "computer-use-android")
    tcp_port = 5555
    wifi_timeout_ms = 1800000
    max_side = 1600
    browser = "com.android.chrome"
    perfil_inicial = 0
    hosts = ()


CFG = Cfg()
_HW = {}
_MIAS = []  # pestañas abiertas por este proceso, la última al final
_AVISOS = []  # notas que se anteponen al resultado de la tool en curso
_PERFIL = [0]  # índice en PERFILES del perfil activo


def configurar(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--name", default=Cfg.name)
    p.add_argument("--adb-bin", default="")
    p.add_argument("--serial", default="")
    p.add_argument("--prefer", choices=("usb", "wifi"), default="usb")
    p.add_argument("--allow-shell", action="store_true")
    p.add_argument("--blocked-packages", default="")
    p.add_argument("--state-dir", default="")
    p.add_argument("--tcp-port", type=int, default=Cfg.tcp_port)
    p.add_argument("--wifi-screen-timeout-ms", type=int, default=Cfg.wifi_timeout_ms)
    p.add_argument("--max-image-side", type=int, default=Cfg.max_side)
    p.add_argument("--browser", default=Cfg.browser)
    p.add_argument("--default-profile", choices=PERFILES, default=PERFILES[Cfg.perfil_inicial])
    p.add_argument("--trusted-hosts", default="")
    a, _ = p.parse_known_args(argv)
    CFG.name, CFG.serial, CFG.prefer, CFG.allow_shell = a.name, a.serial, a.prefer, a.allow_shell
    CFG.adb = os.path.expanduser(a.adb_bin) if a.adb_bin else "adb"
    extra = tuple(x.strip() for x in a.blocked_packages.split(",") if x.strip())
    CFG.bloqueados = BLOQUEADOS_BASE + extra
    if a.state_dir:
        CFG.state_dir = os.path.expanduser(a.state_dir)
    CFG.tcp_port, CFG.wifi_timeout_ms = a.tcp_port, a.wifi_screen_timeout_ms
    CFG.max_side, CFG.browser = a.max_image_side, a.browser
    CFG.hosts = tuple(x.strip().lower() for x in a.trusted_hosts.split(",") if x.strip())
    CFG.perfil_inicial = _PERFIL[0] = PERFILES.index(a.default_profile)


def exigir(nivel, que):
    if _PERFIL[0] < nivel:
        pide, activo = PERFILES[nivel], PERFILES[_PERFIL[0]]
        raise Falla(f"{que} pide el perfil «{pide}» y el activo es «{activo}». Llamá a `profile` con set=\"{pide}\" "
                    "y el motivo: el usuario lo aprueba una vez y vale para el resto de la sesión.")


def host_de_confianza(url):
    """Local, de red privada o listado en trusted_hosts: lo que cubre el perfil «desarrollo»."""
    u = urllib.parse.urlsplit(url)
    if u.scheme in ("about", "data", "chrome-error"):
        return True
    if u.scheme not in ("http", "https"):
        return False
    h = (u.hostname or "").lower()
    try:
        ip = ipaddress.ip_address(h)
        return ip.is_private or ip.is_loopback
    except ValueError:
        return any(fnmatch.fnmatchcase(h, pat) for pat in HOSTS_LOCALES + CFG.hosts)


def exigir_web(t, que):
    """Una pestaña ajena o un sitio de afuera pueden tener la sesión del usuario abierta."""
    if t["id"] not in _MIAS:
        exigir(1, f"{que} una pestaña que no abrió este MCP")
    if not host_de_confianza(t.get("url", "")):
        host = urllib.parse.urlsplit(t.get("url", "")).hostname or t.get("url", "")[:40]
        exigir(1, f"{que} un sitio que no es local ni de confianza ({host})")


class Boveda:
    """Lo que se tapó en esta sesión, para que `reveal` pueda devolverlo. Solo en memoria."""

    def __init__(self, tope=400):
        self.por_ref, self.por_valor, self.n, self.tope = {}, {}, 0, tope

    def tapar(self, tipo, valor):
        if valor.startswith("[oculto"):
            return valor
        tipo = re.sub(r"[^a-z0-9]+", "_", tipo.lower()).strip("_")[-24:] or "secreto"
        ref = self.por_valor.get((tipo, valor))
        if ref is None:
            self.n += 1
            ref = f"{tipo}#{self.n}"
            self.por_ref[ref], self.por_valor[(tipo, valor)] = valor, ref
            while len(self.por_ref) > self.tope:
                viejo = next(iter(self.por_ref))
                self.por_valor = {k: v for k, v in self.por_valor.items() if v != viejo}
                del self.por_ref[viejo]
        return f"[oculto:{ref}]"

    def valor(self, ref):
        m = re.search(r"[a-z0-9_]+#\d+", str(ref))
        return self.por_ref.get(m.group(0)) if m else None


BOVEDA = Boveda()
_SEP = r"\\*[\"']?\s*[=:]\s*\\*[\"']?"
# Un literal suelto no es una clave; «none-of-yours» sí puede serlo.
_NO_LITERAL = r"(?!(?:true|false|null|none|undefined)(?![^\s\"'\\&,;<>)}\]]))"
# (patrón, tipo). `pre` se conserva y `valor` se tapa; sin tipo, lo da el grupo `nombre`.
SECRETOS = [
    (re.compile(r"(?P<valor>-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z))", re.S), "clave_privada"),
    (re.compile(r"(?i)\b(?P<pre>(?P<nombre>(?:proxy-)?authorization|cookie|set-cookie)" + _SEP + r")(?P<valor>[^\r\n]+)"), None),
    (re.compile(r"(?i)\b(?P<pre>bearer\s+)(?P<valor>[\w.~+/=-]{8,})"), "bearer"),
    (re.compile(r"(?P<pre>\w+://)(?P<valor>[^\s/:@]+:[^\s/@]+)(?=@)"), "url_credenciales"),
    (re.compile(r"(?P<valor>\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]*)"), "jwt"),
    (re.compile(r"(?P<valor>\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_\w{30,}|sk-[A-Za-z0-9_-]{20,}|[sr]k_(?:live|test)_\w{16,}"
                r"|xox[baprs]-[\w-]{10,}|AKIA[0-9A-Z]{16}|ya29\.[\w-]{20,}|AIza[\w-]{35}|a[ks]-[A-Za-z0-9]{20,}))"), "token"),
    (re.compile(r"(?i)(?P<pre>[?&#](?P<nombre>code|state|access_token|id_token|refresh_token|client_secret|assertion|signature"
                r"|sig|key|auth|session|sid|otp|token|password)=)(?P<valor>[^&#\s\"'<>]{4,})"), None),
    (re.compile(r"(?i)\b(?P<pre>(?P<nombre>[\w.-]*(?:passw(?:or)?d|pwd|secret|token|credential|hmac|api[_-]?key|access[_-]?key"
                r"|private[_-]?key|session[_-]?id)[\w.-]*)" + _SEP + r")" + _NO_LITERAL + r"(?P<valor>[^\s\"'\\&,;<>]{4,})"), None),
    (re.compile(r"\b(?P<pre>(?P<nombre>[\w.-]*(?:[_.-]key|Key|KEY))" + _SEP + r")" + _NO_LITERAL
                + r"(?P<valor>[^\s\"'\\&,;<>]{12,})"), None),
    # Códigos de un solo uso: cortos y de solo dígitos, los delata la frase que los anuncia.
    (re.compile(r"(?i)(?P<pre>\b(?:c[oó]digo de (?:verificaci[oó]n|seguridad|acceso|confirmaci[oó]n|autenticaci[oó]n)"
                r"|verification code|security code|one[- ]time (?:code|password)|otp|passcode|pin)\b[^\n\d]{0,30}?)"
                r"(?P<valor>\d{4,8})\b"), "codigo"),
    # Sin nombre que lo delate: una tira larga con minúsculas, mayúsculas y dígitos mezclados.
    (re.compile(r"(?<![A-Za-z0-9])(?P<valor>[A-Za-z0-9]{32,})(?![A-Za-z0-9])"), "token?"),
]


def tapar_secretos(texto):
    """Reemplaza lo que parece una credencial por [oculto:tipo#n]; `reveal` lo devuelve."""
    def cambio(tipo):
        def f(m):
            valor, d = m.group("valor"), m.groupdict()
            if tipo == "token?" and not all(sum(map(clase, valor)) >= 4 for clase in (str.islower, str.isupper, str.isdigit)):
                return m.group(0)
            return (d.get("pre") or "") + BOVEDA.tapar(tipo or d["nombre"], valor)
        return f
    for patron, tipo in SECRETOS:
        texto = patron.sub(cambio(tipo), texto)
    return texto


def revelar(ref, reason, to, carpeta):
    """El valor de una referencia → (texto, crudo). Solo llega acá lo que el usuario aprobó."""
    valor = BOVEDA.valor(ref)
    if valor is None:
        return f"no hay nada tapado como «{ref}» en esta sesión: la referencia sale del texto, [oculto:tipo#n].", None
    if len(str(reason or "").strip()) < 8:
        return "`reason` tiene que decirle al usuario para qué hace falta ver el valor.", None
    nombre = re.search(r"[a-z0-9_]+#\d+", str(ref)).group(0)
    if to == "chat":
        return f"{nombre}: ", valor
    os.makedirs(carpeta, mode=0o700, exist_ok=True)
    # Con el pid: las referencias se numeran por proceso, y dos sesiones pisarían el mismo archivo.
    ruta = os.path.join(carpeta, f"{nombre.replace('#', '-')}.{os.getpid()}")
    with os.fdopen(os.open(ruta, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
        f.write(valor)
    return (f"{nombre} ({len(valor)} caracteres) quedó en {ruta}, con permisos 0600. Usalo desde un script que lo lea del "
            "archivo, sin imprimirlo, y borrá el archivo al terminar."), ""


def recortar(texto, tope=MAX_TEXTO):
    return texto if len(texto) <= tope else texto[:tope] + f"\n… [recortado: {len(texto)} caracteres]"


# ---------------------------------------------------------------- adb

def adb(*args, serial=None, timeout=20, binario=False, ok=True):
    cmd = [CFG.adb, *(["-s", serial] if serial else []), *args]
    try:
        # stdin=DEVNULL: nunca heredar el canal JSON-RPC del protocolo stdio.
        p = subprocess.run(cmd, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise Falla(f"adb {args[0]} tardó más de {timeout}s y fue cancelado.")
    except FileNotFoundError:
        raise Falla("no encuentro `adb`. Instalá android-tools-adb o fijá `adb_bin` en mcps.json.")
    out, err = p.stdout, p.stderr.decode("utf-8", "replace").strip()
    if binario:
        if p.returncode and ok:
            raise Falla(f"adb {args[0]}: {err or 'falló'}")
        return out
    out = out.decode("utf-8", "replace").strip()
    if p.returncode and ok:
        raise Falla(f"adb {' '.join(args[:2])}: {err or out or 'falló'}")
    return out if out or ok else err


def sh(serial, script, **kw):
    return adb("shell", script, serial=serial, **kw)


def via(serial):
    if serial.startswith("emulator-"):
        return "emulador"
    return "wifi" if ":" in serial or "._adb-tls-connect" in serial else "usb"


def dispositivos():
    ds = []
    for linea in adb("devices", "-l").splitlines()[1:]:
        p = linea.split()
        if len(p) < 2 or p[0].startswith("*"):
            continue
        d = dict(x.split(":", 1) for x in p[2:] if ":" in x)
        ds.append({**d, "serial": p[0], "estado": p[1], "via": via(p[0])})
    return ds


def hw(serial):
    """Serial de fábrica: el mismo por USB y por Wi-Fi."""
    if serial not in _HW:
        _HW[serial] = sh(serial, "getprop ro.serialno") or serial
    return _HW[serial]


# ---------------------------------------------------------------- estado en disco

def ruta_estado():
    return os.path.join(CFG.state_dir, "state.json")


def estado():
    try:
        with open(ruta_estado(), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def guardar(st):
    os.makedirs(CFG.state_dir, exist_ok=True)
    tmp = ruta_estado() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, indent=1, ensure_ascii=False)
    os.replace(tmp, ruta_estado())


def ficha(st, h):
    f = st.setdefault(h, {})
    for k, v in (("previo", {}), ("forwards", []), ("reverses", []), ("puentes", {})):
        f.setdefault(k, v)
    for k in ("fw", "rv"):
        f["puentes"].setdefault(k, {})
    return f


# ---------------------------------------------------------------- elegir el celular

def reconectar():
    """Sin nada conectado, prueba las direcciones Wi-Fi recordadas."""
    for f in estado().values():
        if isinstance(f, dict) and f.get("wifi"):
            try:
                adb("connect", f["wifi"], timeout=8, ok=False)
            except Falla:
                pass
    return [d for d in dispositivos() if d["estado"] == "device"]


def sin_dispositivo(ds):
    if any(d["estado"] == "unauthorized" for d in ds):
        return ("el celular está conectado pero no autorizó esta PC: desbloquealo y aceptá "
                "«¿Permitir depuración por USB?» (marcá «Permitir siempre»).")
    if any(d["estado"] == "offline" for d in ds):
        return "el celular figura offline: desenchufá y volvé a enchufar el cable, o reconectá el Wi-Fi."
    return ("no hay ningún celular por ADB. Enchufalo por USB con la depuración USB activa "
            "(Ajustes → Opciones de desarrollador); por Wi-Fi solo se reconecta solo si quedó "
            "en modo TCP de una sesión anterior y está en la misma red.")


def elegir(device=None):
    ds = dispositivos()
    vivos = [d for d in ds if d["estado"] == "device"] or reconectar()
    if not vivos:
        raise Falla(sin_dispositivo(ds))
    for d in vivos:
        d["hw"] = hw(d["serial"])
    quiero = device or CFG.serial
    if quiero:
        q = quiero.lower()
        cand = [d for d in vivos if quiero in (d["serial"], d["hw"]) or q in d.get("model", "").lower()]
        if not cand:
            raise Falla(f"no hay un celular conectado que coincida con «{quiero}». Conectados: "
                        + ", ".join(f"{d['serial']} ({d.get('model', '?')})" for d in vivos))
    else:
        cand = vivos
    if len({d["hw"] for d in cand}) > 1:
        raise Falla("hay más de un celular conectado; pasá `device`: "
                    + ", ".join(sorted({f"{d['hw']} ({d.get('model', '?')})" for d in cand})))
    pref = estado().get(cand[0]["hw"], {}).get("prefer") or CFG.prefer
    # Solo el `device` de la llamada fija el transporte: el serial de mcps.json es el de fábrica,
    # que coincide con el del USB, y fijarlo ahí anularía la preferencia por Wi-Fi.
    cand.sort(key=lambda d: (d["serial"] != device, d["via"] != pref))
    _AVISOS.extend(asegurar_puentes(cand[0]["serial"]))
    return cand[0]["serial"]


def esperar(serial, timeout=25):
    hasta = time.monotonic() + timeout
    time.sleep(1.0)
    while time.monotonic() < hasta:
        if any(d["serial"] == serial and d["estado"] == "device" for d in dispositivos()):
            return
        time.sleep(0.5)
    raise Falla(f"{serial} no volvió a aparecer por ADB en {timeout}s.")


# ---------------------------------------------------------------- pantalla y guardias

def pantalla(serial):
    out = sh(serial, "dumpsys window | grep -E 'mCurrentFocus=|mFocusedApp=|isKeyguardShowing=|mShowingLockscreen="
                     "|cur=[0-9]+x[0-9]+'; dumpsys power | grep -E 'mWakefulness='", ok=False)
    foco = re.search(r"mCurrentFocus=Window\{\S+ \S+ ([^\s/}]+)", out)
    app = re.search(r"mFocusedApp=.*?ActivityRecord\{\S+ \S+ ([^\s/}]+)", out)
    tam = re.search(r"cur=(\d+)x(\d+)", out)
    candado = re.search(r"(?:isKeyguardShowing|mShowingLockscreen)=(true|false)", out)
    paquete = foco.group(1) if foco else ""
    return {
        "paquete": paquete,
        # Un menú o un desplegable enfoca una ventana «PopupWindow:…»: la app que lo abrió figura acá.
        "app": app.group(1) if app else "",
        # Sin el dato del keyguard (otras capas de Android), el foco en la pantalla de bloqueo lo delata.
        "bloqueado": candado.group(1) == "true" if candado else paquete in ("Keyguard", "Bouncer"),
        "despierto": "mWakefulness=Awake" in out,
        "ancho": int(tam.group(1)) if tam else 0,
        "alto": int(tam.group(2)) if tam else 0,
    }


def esta_bloqueado(paquete):
    return any(fnmatch.fnmatchcase(paquete, pat) for pat in CFG.bloqueados)


def guardia(serial, actuar=False):
    """Estado de la pantalla; corta si la app de adelante no se puede leer ni tocar."""
    p = pantalla(serial)
    tapada = next((x for x in (p["paquete"], p["app"]) if esta_bloqueado(x)), None)
    if tapada:
        raise Falla(f"la app en primer plano ({tapada}) está en la lista de bloqueadas: no se lee "
                    "ni se toca. Salí con `key` home o pedile al usuario que la cierre.")
    if actuar and not p["despierto"]:
        raise Falla("la pantalla está apagada: llamá a `prepare`.")
    if p["despierto"] and not p["paquete"] and not p["app"]:
        # Sin saber qué hay adelante no se puede descartar una app bloqueada.
        raise Falla("no pude saber qué app está adelante (¿una transición?): reintentá en un momento.")
    if actuar and p["bloqueado"]:
        raise Falla("el celular está bloqueado. El PIN o patrón lo pone el usuario, no el agente.")
    return p


# ---------------------------------------------------------------- puentes de puertos

def puentes(serial):
    """(forwards, reverses) vivos del celular, como pares (origen, destino). Los forwards se
    anotan por transporte: cuentan los de todos los del mismo celular, o uno hecho por USB
    no se ve trabajando por Wi-Fi y se pierde al cambiar."""
    h = hw(serial)
    mios = {d["serial"] for d in dispositivos() if d["estado"] == "device" and hw(d["serial"]) == h} | {serial}
    fw = [tuple(p[1:]) for p in (x.split() for x in adb("forward", "--list", ok=False).splitlines())
          if len(p) == 3 and p[0] in mios]
    rv = [tuple(p[1:]) for p in (x.split() for x in adb("reverse", "--list", serial=serial, ok=False).splitlines())
          if len(p) == 3 and p[1].startswith("tcp:")]
    return fw, rv


def adoptar(serial):
    """Anota los puentes vivos, propios o ajenos, para mantenerlos hasta `release`."""
    st = estado()
    f = ficha(st, hw(serial))
    fw, rv = puentes(serial)
    f["puentes"]["fw"].update(dict(fw))
    f["puentes"]["rv"].update(dict(rv))
    guardar(st)


def asegurar_puentes(serial):
    """Recrea en `serial` los puentes anotados que falten: adbd los pierde cada vez que se
    reinicia (cambio de transporte, USB re-enumerado, Wi-Fi caído)."""
    quiero = estado().get(hw(serial), {}).get("puentes") or {}
    if not quiero.get("fw") and not quiero.get("rv"):
        return []
    fw, rv = (dict(x) for x in puentes(serial))
    rehechos = []
    for local, remoto in quiero.get("fw", {}).items():
        if fw.get(local) != remoto:
            adb("forward", local, remoto, serial=serial, ok=False)
            rehechos.append(f"{local}→{remoto}")
    for celu, pc in quiero.get("rv", {}).items():
        if rv.get(celu) != pc:
            adb("reverse", celu, pc, serial=serial, ok=False)
            rehechos.append(f"celular {celu}→PC {pc}")
    return [f"Puentes recreados en {serial}: " + ", ".join(rehechos)] if rehechos else []


def escucha_local(puerto):
    # adb prueba 127.0.0.1 y después ::1, que es donde escuchan Vite y Node 17+ con `localhost`.
    for host in ("127.0.0.1", "::1"):
        try:
            with socket.create_connection((host, puerto), 0.5):
                return True
        except OSError:
            pass
    return False


def par_puertos(p):
    """3000 o "8080:3000" (celular:PC) → ("tcp:8080", "tcp:3000")."""
    a, _, b = str(p).partition(":")
    try:
        celu, pc = int(a), int(b or a)
    except ValueError:
        raise Falla(f"puerto inválido: {p!r}. Va un número, o \"celular:pc\".")
    if not (0 < celu < 65536 and 0 < pc < 65536):
        raise Falla(f"puerto fuera de rango: {p!r}.")
    return f"tcp:{celu}", f"tcp:{pc}"


def agregar_reverses(serial, puertos):
    st = estado()
    f = ficha(st, hw(serial))
    vivos = dict(puentes(serial)[1])
    lineas = []
    try:
        for celu, pc in [par_puertos(p) for p in puertos]:
            if vivos.get(celu) == pc:
                nota = "ya estaba"
            else:
                adb("reverse", celu, pc, serial=serial)
                if celu not in f["reverses"]:
                    f["reverses"].append(celu)
                f["puentes"]["rv"][celu] = pc
                nota = "creado"
            puerto_pc = int(pc[4:])
            if not escucha_local(puerto_pc):
                nota += f" — OJO: en la PC no hay nada escuchando en {puerto_pc}"
            lineas.append(f"  celular http://localhost:{celu[4:]} → PC :{puerto_pc} ({nota})")
    finally:
        guardar(st)  # también si uno falla: los ya creados quedan anotados para `release`
    return lineas


# ---------------------------------------------------------------- Wi-Fi

def ip_wifi(serial):
    out = sh(serial, "ip -f inet addr show wlan0", ok=False)
    m = re.search(r"inet (\d+\.\d+\.\d+\.\d+)/", out)
    if not m:
        raise Falla("el celular no tiene IP en wlan0: conectalo al Wi-Fi de la red local.")
    return m.group(1)


def exigir_privada(direccion):
    host = direccion.rsplit(":", 1)[0]
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        raise Falla(f"«{direccion}» no es ip:puerto.")
    if not ip.is_private or ip.is_loopback:
        raise Falla(f"{host} no es una dirección de red local: ADB por Wi-Fi solo dentro de la LAN.")


def conectar(destino):
    out = ""
    for _ in range(6):
        out = adb("connect", destino, timeout=10, ok=False)
        if "connected to" in out and adb("get-state", serial=destino, ok=False) == "device":
            return
        if "authenticate" in out or "unauthorized" in out:
            raise Falla("el celular pide autorizar esta PC: aceptá el diálogo de depuración y reintentá.")
        time.sleep(1.0)
    raise SinRuta(f"no pude conectar a {destino} ({out or 'sin respuesta'}). ¿La PC y el celular están en la "
                "misma red? Las redes de invitados y algunos routers aíslan los equipos entre sí.")


def cerrar_dialogo_usb(serial):
    """Al reiniciar adbd con el cable puesto, Samsung pregunta si la PC puede leer los
    archivos (MTP). Se cierra con BACK, que no concede nada; «Permitir» no se toca."""
    time.sleep(0.8)
    if pantalla(serial)["paquete"] in DIALOGOS_USB:
        sh(serial, "input keyevent 4", ok=False)
        return ["Cerré sin aceptar el diálogo «¿Permitir acceso a datos del teléfono?» que abre el USB."]
    return []


def wifi_on(serial, address=None):
    h = hw(serial)
    if via(serial) == "wifi" and not address:
        destino, notas = serial, ["Ya estaba conectado por Wi-Fi."]
    else:
        adoptar(serial)
        notas, abierto = [], False
        if address:
            exigir_privada(address)
            destino = address
        else:
            ip = ip_wifi(serial)
            exigir_privada(ip)
            puerto = sh(serial, "getprop service.adb.tcp.port", ok=False)
            if not puerto.isdigit() or int(puerto) <= 0:
                adb("tcpip", str(CFG.tcp_port), serial=serial)
                esperar(serial)
                puerto, abierto = str(CFG.tcp_port), True
                notas.append(f"adbd pasó a modo TCP (puerto {puerto}); dura hasta reiniciar el celular.")
            destino = f"{ip}:{puerto}"
        try:
            conectar(destino)
            otro = sh(destino, "getprop ro.serialno", ok=False)
            if address and otro != h:
                # ADB conecta con cualquier equipo de la red que confíe en esta PC: no se lo toma por el celular.
                adb("disconnect", destino, ok=False)
                raise Falla(f"{destino} es otro dispositivo, no {h}: lo desconecté.")
        except SinRuta as e:
            if not abierto:
                raise
            # La PC no llega al celular por esta red: el puerto recién abierto no queda escuchando en ella.
            adb("usb", serial=serial, ok=False)
            try:
                esperar(serial)
                cerrar_dialogo_usb(serial)
            except Falla:
                pass
            raise Falla(f"{e} adbd volvió a modo USB: el puerto {puerto} no quedó abierto.")
        _HW[destino] = h
        notas.append(f"Conectado por Wi-Fi a {destino}. Ya se puede desenchufar el cable.")
        notas += cerrar_dialogo_usb(destino)
    st = estado()
    f = ficha(st, h)
    f["wifi"], f["prefer"] = destino, "wifi"
    guardar(st)
    return destino, notas + asegurar_puentes(destino)


def wifi_off(serial):
    h = hw(serial)
    mios = [d for d in dispositivos() if d["estado"] == "device" and hw(d["serial"]) == h]
    w = next((d["serial"] for d in mios if d["via"] == "wifi"), None)
    u = next((d["serial"] for d in mios if d["via"] == "usb"), None)
    st = estado()
    f = ficha(st, h)
    f.pop("prefer", None)
    if not w:
        guardar(st)
        return u or serial, ["No estaba conectado por Wi-Fi."]
    if not u:
        raise Falla("para volver a USB enchufá primero el cable: si no, el celular queda sin ADB.")
    guardar(st)
    adoptar(w)
    adb("usb", serial=w, ok=False)
    adb("disconnect", w, ok=False)
    esperar(u)
    st = estado()
    ficha(st, h).pop("wifi", None)
    guardar(st)
    return u, ([f"adbd volvió a modo USB: el puerto TCP quedó cerrado ({w} desconectado)."]
               + cerrar_dialogo_usb(u) + asegurar_puentes(u))


# ---------------------------------------------------------------- ajustes que se restauran

def poner_ajuste(serial, f, ns, clave, valor):
    actual = sh(serial, f"settings get {ns} {clave}", ok=False)
    if not re.fullmatch(r"-?\d+|null", actual):
        # Un error de adb anotado como valor previo es lo que `release` escribiría después.
        raise Falla(f"no pude leer {clave} del celular ({actual[:80] or 'sin respuesta'}): reintentá.")
    f["previo"].setdefault(f"{ns}/{clave}", actual)
    if actual != valor:
        sh(serial, f"settings put {ns} {clave} {valor}")
        return f"{clave}: {actual} → {valor}"
    return None


def restaurar_ajustes(serial, f):
    hechos, pendientes = [], {}
    for ruta, valor in list(f["previo"].items()):
        ns, clave = ruta.split("/", 1)
        if not re.fullmatch(r"[a-z]+", ns) or not re.fullmatch(r"\w+", clave):
            continue
        orden = (f"settings delete {ns} {clave}" if valor in ("null", "")
                 else f"settings put {ns} {clave} {shlex.quote(valor)}")
        try:
            sh(serial, orden)
            hechos.append(f"{clave} → {valor or 'null'}")
        except Falla:
            pendientes[ruta] = valor
            hechos.append(f"{clave}: NO se pudo restaurar, sigue anotado para el próximo `release`")
    f["previo"] = pendientes
    return hechos


# ---------------------------------------------------------------- árbol de la pantalla

LIMITES = re.compile(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]")


def volcar_ui(serial):
    for intento in range(2):
        xml = sh(serial, f"rm -f {TMP_UI}; uiautomator dump {TMP_UI} >/dev/null 2>&1; "
                         f"cat {TMP_UI} 2>/dev/null; rm -f {TMP_UI}", timeout=30, ok=False)
        if "<hierarchy" in xml:
            return xml[xml.index("<?xml") if "<?xml" in xml else xml.index("<hierarchy"):]
        time.sleep(0.6)
    raise Falla("uiautomator no pudo leer la pantalla (animación continua, video o ventana protegida). "
                "Probá `screenshot`, o `web_eval` si es una página.")


def leer_ui(xml, todo=False):
    """XML de uiautomator → elementos con etiqueta, centro y banderas."""
    try:
        raiz = ET.fromstring(xml)
    except ET.ParseError as e:
        raise Falla(f"el árbol de la pantalla vino mal formado: {e}")
    elementos = []

    def etiqueta(n):
        if n.get("password") == "true":
            return OCULTO if n.get("text") else (n.get("content-desc") or "").strip()
        return (n.get("text") or n.get("content-desc") or "").strip()

    def visitar(n):
        m = LIMITES.fullmatch(n.get("bounds") or "")
        si = lambda a: n.get(a) == "true"
        editable = (n.get("class") or "").endswith("EditText")
        activo = si("clickable") or si("long-clickable") or si("checkable") or si("scrollable") or editable
        propio = etiqueta(n)
        visible = m and int(m.group(3)) > int(m.group(1)) and int(m.group(4)) > int(m.group(2))
        if n.tag == "node" and visible and (activo or (propio and todo)):
            x1, y1, x2, y2 = map(int, m.groups())
            nombre = propio
            if not nombre and activo and not si("scrollable"):
                hijos = [t for d in n.iter("node") if d is not n and (t := etiqueta(d))]
                nombre = " · ".join(dict.fromkeys(hijos[:3]))
            banderas = [b for b, v in (
                ("clic", si("clickable")), ("largo", si("long-clickable")), ("scroll", si("scrollable")),
                ("edit", editable), ("marcado", si("checked")), ("sin marcar", si("checkable") and not si("checked")),
                ("foco", si("focused")), ("elegido", si("selected")), ("deshabilitado", not si("enabled"))) if v]
            elementos.append({
                "clase": (n.get("class") or "").rsplit(".", 1)[-1], "texto": nombre,
                "id": (n.get("resource-id") or "").rsplit("/", 1)[-1],
                "x": (x1 + x2) // 2, "y": (y1 + y2) // 2, "activo": activo, "banderas": banderas,
                "paquete": n.get("package") or ""})
        for hijo in n:
            visitar(hijo)

    visitar(raiz)
    return elementos


def linea_ui(e):
    partes = [e["clase"]]
    if e["texto"]:
        partes.append('"' + e["texto"][:120].replace("\n", " ") + '"')
    if e["id"]:
        partes.append("#" + e["id"])
    partes.append(f"@{e['x']},{e['y']}")
    if e["banderas"]:
        partes.append("[" + ", ".join(e["banderas"]) + "]")
    return " ".join(partes)


def buscar_ui(elementos, text=None, id=None, nth=None):
    def coincide(e, exacto):
        if id and e["id"] != id:
            return False
        if text is None:
            return True
        a, b = e["texto"].lower(), text.lower()
        return a == b if exacto else b in a
    for exacto in (True, False):
        hallados = [e for e in elementos if coincide(e, exacto)]
        if hallados:
            break
    if not hallados:
        raise Falla(f"no hay ningún elemento con {'texto «' + text + '»' if text else ''}"
                    f"{' id #' + id if id else ''} en pantalla. Mirá `ui_tree`.")
    activos = [e for e in hallados if e["activo"]]
    hallados = activos or hallados
    if nth:
        if not 1 <= nth <= len(hallados):
            raise Falla(f"`nth`={nth} pero hay {len(hallados)} coincidencias.")
        return hallados[nth - 1]
    if len(hallados) > 1:
        raise Falla("hay varias coincidencias; elegí con `nth` (1 = primera) o por coordenadas:\n"
                    + "\n".join(f"  {i}. {linea_ui(e)}" for i, e in enumerate(hallados[:8], 1)))
    return hallados[0]


# ---------------------------------------------------------------- imágenes

def achicar(datos, max_side, formato="jpeg"):
    """(bytes, mime, ancho, alto, escala). Sin Pillow devuelve el PNG tal cual."""
    w, h = struct.unpack(">II", datos[16:24]) if datos[:4] == b"\x89PNG" else (0, 0)
    try:
        from PIL import Image
    except ImportError:
        return datos, "image/png", w, h, 1.0
    im = Image.open(io.BytesIO(datos))
    w, h = im.size
    k = min(1.0, max_side / max(w, h))
    if k < 1:
        im = im.resize((round(w * k), round(h * k)), Image.LANCZOS)
    salida = io.BytesIO()
    if formato == "png":
        im.save(salida, "PNG", optimize=True)
    else:
        im.convert("RGB").save(salida, "JPEG", quality=82)
    return salida.getvalue(), "image/png" if formato == "png" else "image/jpeg", im.width, im.height, k


# ---------------------------------------------------------------- DevTools (CDP)

class WS:
    """Cliente WebSocket mínimo (RFC 6455) para hablar con DevTools; solo texto."""

    def __init__(self, url, timeout=10):
        u = urllib.parse.urlsplit(url)
        try:
            self.s = socket.create_connection((u.hostname, u.port), timeout)
        except OSError as e:
            raise Falla(f"no pude conectar con DevTools ({e}).")
        clave = base64.b64encode(os.urandom(16)).decode()
        # Sin cabecera Origin: Chrome rechaza los orígenes que no estén en --remote-allow-origins.
        saludo = (f"GET {u.path or '/'} HTTP/1.1\r\nHost: {u.netloc}\r\nUpgrade: websocket\r\n"
                  f"Connection: Upgrade\r\nSec-WebSocket-Key: {clave}\r\n"
                  "Sec-WebSocket-Version: 13\r\n\r\n").encode()
        self.buf = bytearray()
        self.enviar_crudo(saludo)
        while b"\r\n\r\n" not in self.buf:
            try:
                self._mas()
            except socket.timeout:
                raise Falla("DevTools no contestó el saludo del WebSocket.")
        cabecera, _, resto = bytes(self.buf).partition(b"\r\n\r\n")
        if b" 101" not in cabecera.split(b"\r\n", 1)[0]:
            raise Falla("DevTools rechazó la conexión: " + cabecera.split(b"\r\n", 1)[0].decode("latin-1"))
        self.buf = bytearray(resto)

    def enviar_crudo(self, datos):
        try:
            self.s.sendall(datos)
        except OSError as e:
            raise Falla(f"DevTools cortó la conexión ({e}).")

    def _mas(self):
        try:
            d = self.s.recv(262144)
        except socket.timeout:
            raise
        except OSError as e:
            raise Falla(f"DevTools cortó la conexión ({e}).")
        if not d:
            raise Falla("DevTools cerró la conexión (¿se cerró la pestaña?).")
        self.buf.extend(d)

    def enviar(self, datos, op=1):
        d = datos.encode() if isinstance(datos, str) else datos
        n, mascara = len(d), os.urandom(4)
        if n < 126:
            largo = bytes([0x80 | n])
        elif n < 65536:
            largo = bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            largo = bytes([0x80 | 127]) + struct.pack(">Q", n)
        cuerpo = bytes(b ^ mascara[i & 3] for i, b in enumerate(d))
        self.enviar_crudo(bytes([0x80 | op]) + largo + mascara + cuerpo)

    def recibir(self, hasta):
        """Próximo mensaje de texto, o None cuando se cumple `hasta` (time.monotonic)."""
        partes = []
        while True:
            marco = self._sacar()
            if marco is None:
                resta = hasta - time.monotonic()
                if resta <= 0:
                    return None
                self.s.settimeout(resta)
                try:
                    self._mas()
                except socket.timeout:
                    return None
                continue
            fin, op, datos = marco
            if op == 8:
                raise Falla("DevTools cerró la conexión.")
            if op == 9:
                self.enviar(datos, op=10)
            elif op in (0, 1, 2):
                partes.append(datos)
                if fin:
                    return b"".join(partes).decode("utf-8", "replace")

    def _sacar(self):
        b = self.buf
        if len(b) < 2:
            return None
        cab, n, i = b[0], b[1] & 0x7F, 2
        if n == 126:
            if len(b) < 4:
                return None
            n, i = struct.unpack(">H", b[2:4])[0], 4
        elif n == 127:
            if len(b) < 10:
                return None
            n, i = struct.unpack(">Q", b[2:10])[0], 10
        if len(b) < i + n:
            return None
        datos = bytes(b[i:i + n])
        del b[:i + n]
        return bool(cab & 0x80), cab & 0x0F, datos

    def cerrar(self):
        try:
            self.s.close()
        except OSError:
            pass


class CDP:
    def __init__(self, url):
        self.ws, self.n, self.eventos = WS(url), 0, []

    def __enter__(self):
        return self

    def __exit__(self, tipo, *_):
        try:
            if tipo is None:
                self.vigilar()  # la página pudo irse a otro sitio mientras se la leía: esa salida no se entrega
        finally:
            self.ws.cerrar()

    def vigilar(self, tab=None, que=None):
        """Autoriza contra el documento que está cargado, no contra la URL que anuncia la pestaña:
        con una navegación pendiente, /json/list ya muestra la de destino y el JS corre en la anterior."""
        if tab:
            self.tab, self.que = tab, que
        if _PERFIL[0] >= 1 or not getattr(self, "tab", None):
            return
        try:
            real = self.evaluar("location.href", 5)
        except Falla:
            real = None
        if not isinstance(real, str):
            # Con una navegación en curso la página no contesta: no se sabe qué documento es, no se opera.
            raise Falla("la pestaña no contesta, probablemente porque está navegando: no se puede saber en qué sitio "
                        "está. Esperá a que cargue y reintentá, o abrí otra con `web_open`.")
        exigir_web({"id": self.tab["id"], "url": real}, self.que)

    def call(self, metodo, params=None, timeout=15):
        self.n += 1
        self.ws.enviar(json.dumps({"id": self.n, "method": metodo, "params": params or {}}))
        hasta = time.monotonic() + timeout
        while True:
            texto = self.ws.recibir(hasta)
            if texto is None:
                raise Falla(f"{metodo} no respondió en {timeout}s. Si la pestaña está en segundo plano o la "
                            "pantalla apagada, Chrome no dibuja: `prepare` y `web_open` con ese `tab`.")
            m = json.loads(texto)
            if m.get("id") == self.n:
                if "error" in m:
                    raise Falla(f"{metodo}: {m['error'].get('message')}")
                return m.get("result", {})
            if "method" in m:
                self.eventos.append(m)

    def escuchar(self, segundos, hasta_evento=None):
        hasta = time.monotonic() + segundos
        while (texto := self.ws.recibir(hasta)) is not None:
            m = json.loads(texto)
            if "method" in m:
                self.eventos.append(m)
                if m["method"] == hasta_evento:
                    return True
        return False

    def evaluar(self, expr, timeout=15):
        params = {"expression": expr, "returnByValue": True, "awaitPromise": True, "userGesture": True}
        r = self.call("Runtime.evaluate", params, timeout)
        def es_sintaxis(x):
            # Solo el error de compilación, que no trae pila: un SyntaxError lanzado al ejecutar
            # (JSON.parse, r.json()) ya corrió, y repetir la expresión duplicaría sus efectos.
            ex = (x.get("exceptionDetails") or {}).get("exception") or {}
            return ex.get("className") == "SyntaxError" and "\n    at " not in (ex.get("description") or "")
        if es_sintaxis(r):
            # Respaldo para `await` suelto y para un `const` ya declarado por una llamada anterior:
            # replMode da lo primero y el bloque lo segundo. No es el modo normal porque replMode
            # NO espera una promesa devuelta (sale `{}`).
            otro = self.call("Runtime.evaluate", {**params, "replMode": True, "expression": "{\n" + expr + "\n}"}, timeout)
            r = r if es_sintaxis(otro) else otro
        if "exceptionDetails" in r:
            ex = r["exceptionDetails"]
            raise Falla("JS: " + ((ex.get("exception") or {}).get("description") or ex.get("text", "error")))
        res = r.get("result", {})
        return res["value"] if "value" in res else res.get("description")


_SIN_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def http_devtools(puerto, ruta, metodo="GET"):
    req = urllib.request.Request(f"http://127.0.0.1:{puerto}{ruta}", method=metodo)
    try:
        with _SIN_PROXY.open(req, timeout=8) as r:
            cuerpo = r.read().decode("utf-8", "replace")
    except (OSError, urllib.error.URLError) as e:
        raise Falla(f"DevTools no respondió ({e}). ¿Está abierto el navegador en el celular?")
    try:
        return json.loads(cuerpo)
    except ValueError:
        return cuerpo


def sockets_devtools(serial):
    out = sh(serial, "cat /proc/net/unix 2>/dev/null | grep -a devtools_remote", ok=False)
    nombres = {x.rsplit("@", 1)[-1].strip() for x in out.splitlines() if "@" in x}
    # stetho es el inspector interno de otras apps (Mensajes, p. ej.): no es una página web.
    return sorted(n for n in nombres if n and not n.startswith("stetho_"))


def puerto_devtools(serial, browser=None):
    """(puerto local, socket). Reusa un forward existente; si no, crea uno y lo anota."""
    socks = sockets_devtools(serial)
    if browser:
        socks = [s for s in socks if browser.lower() in s.lower()]
    elif SOCKET_CHROME in socks:
        socks = [SOCKET_CHROME]
    else:
        # Un navegador antes que el WebView de una app cualquiera.
        socks.sort(key=lambda x: x.startswith("webview_"))
    if not socks:
        raise Falla("no hay ningún navegador con DevTools abierto en el celular"
                    + (f" que coincida con «{browser}»" if browser else "") + ". Abrí Chrome (`web_open`).")
    destino = f"localabstract:{socks[0]}"
    for local, remoto in puentes(serial)[0]:
        if remoto == destino:
            return int(local[4:]), socks[0]
    puerto = int(adb("forward", "tcp:0", destino, serial=serial))
    st = estado()
    f = ficha(st, hw(serial))
    f["forwards"].append(f"tcp:{puerto}")
    f["puentes"]["fw"][f"tcp:{puerto}"] = destino
    guardar(st)
    return puerto, socks[0]


def paquete_navegador(puerto):
    v = http_devtools(puerto, "/json/version")
    return v.get("Android-Package", CFG.browser) if isinstance(v, dict) else CFG.browser


def paginas(puerto):
    return [t for t in http_devtools(puerto, "/json/list") if t.get("type") == "page"]


def url_ws(puerto, tab):
    u = tab.get("webSocketDebuggerUrl")
    if not u:
        raise Falla("la pestaña ya tiene otro depurador conectado que no comparte la sesión.")
    return re.sub(r"^ws://[^/]+", f"ws://127.0.0.1:{puerto}", u)


def visible(puerto, tab):
    try:
        with CDP(url_ws(puerto, tab)) as c:
            # Corto: una pestaña que Chrome restauró sin cargar no contesta nunca.
            return c.evaluar("document.visibilityState", timeout=1.5) == "visible"
    except Falla:
        return False


def elegir_tab(serial, tab=None, browser=None):
    """(puerto, pestaña). Sin `tab`: la última abierta por este MCP, o la visible."""
    puerto, _ = puerto_devtools(serial, browser)
    tabs = paginas(puerto)
    if not tabs:
        raise Falla("el navegador no tiene pestañas abiertas. Usá `web_open`.")
    if tab:
        t = str(tab).lower()
        if _PERFIL[0] < 1:
            # El mismo error exista o no una del usuario: si no, sirve para adivinar sus títulos y direcciones.
            tabs = [x for x in tabs if x["id"] in _MIAS]
        cand = [x for x in tabs if x["id"] == str(tab)] or \
               [x for x in tabs if t in x.get("url", "").lower() or t in x.get("title", "").lower()]
        if not cand:
            raise Falla(f"ninguna pestaña {'abierta por este MCP ' if _PERFIL[0] < 1 else ''}coincide con «{tab}». Mirá "
                        "`web_tabs`" + ("; las del usuario piden el perfil «navegador»." if _PERFIL[0] < 1 else "."))
        cand = [x for x in cand if x["id"] in _MIAS] or cand
        if len(cand) > 1:
            # Elegir la primera podría evaluar, navegar o cerrar una pestaña personal del usuario.
            raise Falla(f"{len(cand)} pestañas coinciden con «{tab}»: pasá el id exacto (`web_tabs`).")
        return puerto, cand[0]
    por_id = {x["id"]: x for x in tabs}
    for mia in reversed(_MIAS):
        if mia in por_id:
            return puerto, por_id[mia]
    return puerto, next((x for x in tabs[:4] if visible(puerto, x)), tabs[0])


def abrir_cdp(serial, tab=None, browser=None, que="operar"):
    puerto, t = elegir_tab(serial, tab, browser)
    exigir_web(t, que)
    c = CDP(url_ws(puerto, t))
    try:
        c.vigilar(t, que)
    except Falla:
        c.ws.cerrar()
        raise
    return c, t


def nueva_tab(serial, puerto, url):
    """Abre una pestaña y la devuelve. /json/new da 500 en Android: va Target.createTarget."""
    antes = {x["id"] for x in paginas(puerto)}
    try:
        ws = http_devtools(puerto, "/json/version")["webSocketDebuggerUrl"]
        with CDP(re.sub(r"^ws://[^/]+", f"ws://127.0.0.1:{puerto}", ws)) as c:
            creada = c.call("Target.createTarget", {"url": url})["targetId"]
    except (Falla, KeyError, TypeError):
        creada = None
        sh(serial, f"am start -a android.intent.action.VIEW -d {shlex.quote(url)} -p {shlex.quote(CFG.browser)}")
    for _ in range(25):
        for x in paginas(puerto):
            if x["id"] == creada or (creada is None and x["id"] not in antes):
                return x
        time.sleep(0.3)
    raise Falla("el navegador no abrió la pestaña. Mirá `web_tabs`.")


def linea_tab(t):
    return f"[{t['id']}] {t.get('title', '')[:70]!r} — {t.get('url', '')[:160]}"


# ---------------------------------------------------------------- tools: conexión

def t_devices():
    ds = dispositivos()
    lineas = ["Dispositivos por ADB:"] if ds else ["No hay dispositivos por ADB."]
    for d in ds:
        extra = f" · {hw(d['serial'])}" if d["estado"] == "device" and d["via"] != "usb" else ""
        lineas.append(f"  {d['serial']} · {d['estado']} · {d['via']} · {d.get('model', '?')}{extra}")
    if ds and not any(d["estado"] == "device" for d in ds):
        lineas.append(sin_dispositivo(ds))
    recordadas = [f"{h} → {f['wifi']}" for h, f in estado().items() if isinstance(f, dict) and f.get("wifi")]
    if recordadas:
        lineas.append("Direcciones Wi-Fi recordadas: " + ", ".join(recordadas))
    mdns = adb("mdns", "services", ok=False, timeout=8)
    servicios = [x for x in mdns.splitlines()[1:] if x.strip()]
    if servicios:
        lineas.append("Depuración inalámbrica anunciada en la red (mDNS):\n  " + "\n  ".join(servicios))
    return "\n".join(lineas)


def t_status(device=None):
    serial = elegir(device)
    datos = sh(serial, "getprop ro.product.manufacturer; getprop ro.product.model; "
                       "getprop ro.build.version.release; getprop service.adb.tcp.port; "
                       "settings get global stay_on_while_plugged_in; settings get system screen_off_timeout; "
                       "dumpsys battery | grep -E 'level|powered: true'", ok=False).splitlines()
    datos += [""] * 6
    p = pantalla(serial)
    bateria = " ".join(x.strip() for x in datos[6:] if x.strip())
    try:
        ip = ip_wifi(serial)
    except Falla:
        ip = "sin Wi-Fi"
    fw, rv = puentes(serial)
    f = estado().get(hw(serial), {})
    return "\n".join([
        f"{datos[0]} {datos[1]} · Android {datos[2]} · {serial} ({via(serial)})",
        f"Pantalla: {p['ancho']}x{p['alto']} · {'encendida' if p['despierto'] else 'APAGADA'} · "
        f"{'BLOQUEADA' if p['bloqueado'] else 'desbloqueada'} · adelante: {p['paquete'] or '?'}",
        f"Energía: {bateria or '?'} · stay_on_while_plugged_in={datos[4]} · screen_off_timeout={datos[5]} ms",
        f"Red: Wi-Fi {ip} · ADB por TCP: {datos[3] if datos[3].isdigit() and int(datos[3]) > 0 else 'apagado'}",
        "Forwards (PC→celular): " + (", ".join(f"{a}→{b}" for a, b in fw) or "ninguno"),
        "Reverses (celular→PC): " + (", ".join(f"{a}→{b}" for a, b in rv) or "ninguno"),
        "DevTools: " + (", ".join(sockets_devtools(serial)) or "ningún navegador abierto"),
        "Ajustes a restaurar con `release`: " + (", ".join(f"{k}={v}" for k, v in f.get("previo", {}).items()) or "ninguno"),
        f"Perfil: {PERFILES[_PERFIL[0]]} ({QUE_CUBRE[PERFILES[_PERFIL[0]]]})",
    ])


def t_prepare(device=None, wifi=False, reverse=None, show_touches=None):
    serial = elegir(device)
    notas = []
    if wifi:
        serial, notas = wifi_on(serial)
    adoptar(serial)
    st = estado()
    f = ficha(st, hw(serial))
    cambios = []
    try:
        cambios.append(poner_ajuste(serial, f, "global", "stay_on_while_plugged_in", "7"))
        if via(serial) == "wifi":
            # Sin cable, stay_on no aplica: lo único que evita el apagado es el tiempo de espera.
            cambios.append(poner_ajuste(serial, f, "system", "screen_off_timeout", str(CFG.wifi_timeout_ms)))
        if show_touches is not None:
            cambios.append(poner_ajuste(serial, f, "system", "show_touches", "1" if show_touches else "0"))
    finally:
        guardar(st)  # también si uno falla: el valor previo de los ya cambiados queda para `release`
    sh(serial, "input keyevent KEYCODE_WAKEUP", ok=False)
    if pantalla(serial)["bloqueado"]:
        sh(serial, "wm dismiss-keyguard", ok=False)
        time.sleep(0.8)
        if pantalla(serial)["bloqueado"]:
            notas.append("El celular sigue BLOQUEADO: desbloquealo vos (el PIN no lo escribe el agente).")
    cambios = [c for c in cambios if c]
    notas.append("Pantalla siempre encendida: " + ("; ".join(cambios) if cambios else "ya estaba configurada") + ".")
    if reverse:
        notas += ["Reverses:"] + agregar_reverses(serial, reverse)
    return "\n".join(notas + ["", t_status(serial)])


def t_profile(set, reason):
    if set not in PERFILES:
        raise Falla(f"perfil desconocido «{set}». Opciones: {', '.join(PERFILES)}.")
    if len(str(reason).strip()) < 8:
        raise Falla("`reason` tiene que decirle al usuario para qué hace falta el perfil.")
    _PERFIL[0] = PERFILES.index(set)
    lineas = [f"Perfil activo: {set}. Vale hasta que termine la sesión o se cambie."]
    lineas += [f"  {'✔' if i <= _PERFIL[0] else '·'} {n}: {QUE_CUBRE[n]}" for i, n in enumerate(PERFILES)]
    return "\n".join(lineas + ["`grant` y `shell` siguen pidiendo confirmación en cada llamada."])


class Crudo(str):
    """Texto que no pasa por el tapado: lo que `reveal` devuelve con to=chat."""


def t_reveal(ref, reason, to="file"):
    if to not in ("file", "chat"):
        raise Falla("`to` es file (queda en un archivo 0600, para usarlo por script) o chat (se muestra acá).")
    texto, valor = revelar(ref, reason, to, os.path.join(CFG.state_dir, "revelados"))
    if valor is None:
        raise Falla(texto)
    return Crudo(texto + valor)


def t_grant(permissions, device=None):
    desconocidos = [x for x in permissions if x not in PERMISOS]
    if desconocidos or not permissions:
        raise Falla(f"permiso desconocido «{(desconocidos or [''])[0]}». Opciones: {', '.join(PERMISOS)}.")
    serial = elegir(device)
    notas = []
    for nombre in permissions:
        r = sh(serial, f"pm grant {shlex.quote(CFG.browser)} {PERMISOS[nombre]}", ok=False)
        notas.append(f"Permiso {nombre} para {CFG.browser}: {r or 'concedido'}")
    return "\n".join(notas + ["No se revocan en `release`: `pm revoke` mata el proceso del navegador."])


def t_wifi(action="on", address=None, device=None):
    if address and ":" not in address:
        address = f"{address}:{CFG.tcp_port}"  # `adb connect` asume ese puerto, pero el serial lo lleva
    try:
        serial = elegir(device)
    except Falla:
        if action != "on" or not address:
            raise
        exigir_privada(address)
        conectar(address)
        serial = address
    if action == "on":
        serial, notas = wifi_on(serial, address)
        st = estado()
        f = ficha(st, hw(serial))
        cambio = poner_ajuste(serial, f, "system", "screen_off_timeout", str(CFG.wifi_timeout_ms))
        guardar(st)
        if cambio:
            notas.append(f"Sin cable la pantalla se apaga por tiempo: {cambio} ms.")
    elif action == "off":
        serial, notas = wifi_off(serial)
    else:
        raise Falla("`action` es on u off.")
    return "\n".join(notas + ["", t_status(serial)])


def t_reverse(ports=None, action="add", device=None):
    serial = elegir(device)
    lineas = []
    if action == "add" and ports:
        lineas = agregar_reverses(serial, ports)
    elif action == "remove" and ports:
        st = estado()
        f = ficha(st, hw(serial))
        for p in ports:
            celu, _ = par_puertos(p)
            adb("reverse", "--remove", celu, serial=serial, ok=False)
            if celu in f["reverses"]:
                f["reverses"].remove(celu)
            f["puentes"]["rv"].pop(celu, None)
            lineas.append(f"  quitado {celu}")
        guardar(st)
    elif action != "list":
        raise Falla("`action` es add, remove o list; add y remove piden `ports`.")
    vivos = puentes(serial)[1]
    return "\n".join(lineas + ["Reverses vivos (celular→PC): " + (", ".join(f"{a}→{b}" for a, b in vivos) or "ninguno")])


def t_release(device=None, usb=False):
    serial = elegir(device)
    notas = []
    if usb:
        serial, notas = wifi_off(serial)
    cerradas = 0
    if _MIAS:
        try:
            puerto, _ = puerto_devtools(serial)
            vivas = {x["id"] for x in paginas(puerto)}
            for mia in _MIAS:
                if mia in vivas:  # cerrar una que ya no existe da 404
                    http_devtools(puerto, f"/json/close/{mia}")
                    cerradas += 1
        except Falla:
            pass
        _MIAS.clear()
    st = estado()
    f = ficha(st, hw(serial))
    for local in f["forwards"]:
        adb("forward", "--remove", local, serial=serial, ok=False)
    for celu in f["reverses"]:
        adb("reverse", "--remove", celu, serial=serial, ok=False)
    quitados = f["forwards"] + [f"reverse {x}" for x in f["reverses"]]
    f["forwards"], f["reverses"], f["puentes"] = [], [], {"fw": {}, "rv": {}}
    hechos = restaurar_ajustes(serial, f)
    guardar(st)
    notas.append("Ajustes restaurados: " + (", ".join(hechos) or "no había nada que restaurar") + ".")
    notas.append("Puentes propios quitados: " + (", ".join(quitados) or "ninguno") + ".")
    if cerradas:
        notas.append(f"Pestañas propias cerradas: {cerradas}.")
    if via(serial) == "wifi":
        notas.append("Sigue conectado por Wi-Fi (modo TCP abierto). Para cerrarlo: `release` con usb=true, "
                     "con el cable enchufado.")
    return "\n".join(notas)


# ---------------------------------------------------------------- tools: pantalla

def credencial_en_la_barra(serial, paquete):
    """Una captura no se puede tapar: si la pestaña visible lleva una credencial en la URL, no se saca."""
    try:
        puerto, _ = puerto_devtools(serial)
        if paquete != paquete_navegador(puerto):
            return
        tab = next((x for x in paginas(puerto)[:4] if visible(puerto, x)), None)
    except Falla:
        return
    if tab and tapar_secretos(tab.get("url", "")) != tab.get("url", ""):
        raise Falla("la pestaña que está a la vista lleva una credencial en la dirección y la captura la mostraría. "
                    "`web_screenshot` trae solo la página; si el usuario pidió ese valor, `reveal`.")


def t_screenshot(device=None, max_side=None, format="jpeg"):
    serial = elegir(device)
    p = guardia(serial)
    credencial_en_la_barra(serial, p["paquete"])
    png = adb("exec-out", "screencap", "-p", serial=serial, binario=True, timeout=25)
    if png[:4] != b"\x89PNG":
        raise Falla("screencap no devolvió una imagen (¿pantalla apagada o ventana protegida?).")
    datos, mime, w, h, k = achicar(png, max_side or CFG.max_side, format)
    texto = f"Pantalla {p['ancho']}x{p['alto']} · adelante: {p['paquete']} · imagen {w}x{h}"
    if k < 1:
        texto += f" (escala {k:.3f}: coordenada real = coordenada de la imagen / {k:.3f})"
    if not p["despierto"]:
        texto += " · OJO: la pantalla está apagada"
    return texto, datos, mime


def tapar_ui(elementos):
    """Se filtra y se busca sobre lo mismo que se muestra: con el texto crudo, `filter` o
    `tap(text=…)` sirven para reconstruir letra por letra lo que salió tapado."""
    for e in elementos:
        e["texto"] = tapar_secretos(e["texto"])
    return elementos


def t_ui_tree(device=None, all=False, filter=None, limit=120):
    serial = elegir(device)
    p = guardia(serial)
    elementos = tapar_ui(leer_ui(volcar_ui(serial), todo=all))
    if filter:
        q = filter.lower()
        elementos = [e for e in elementos if q in e["texto"].lower() or q in e["id"].lower()]
    cabecera = (f"{p['paquete']} · {p['ancho']}x{p['alto']} · {len(elementos)} elementos"
                + ("" if all else " interactivos (all=true suma el texto estático)"))
    lineas = [linea_ui(e) for e in elementos[:limit]]
    if len(elementos) > limit:
        lineas.append(f"… {len(elementos) - limit} más: subí `limit` o usá `filter`.")
    return "\n".join([cabecera] + lineas)


def t_tap(x=None, y=None, text=None, id=None, nth=None, long=False, device=None):
    serial = elegir(device)
    guardia(serial, actuar=True)
    if text is not None or id:
        e = buscar_ui(tapar_ui(leer_ui(volcar_ui(serial), todo=True)), text, id, nth)
        x, y, donde = e["x"], e["y"], linea_ui(e)
    elif x is None or y is None:
        raise Falla("pasá `x` e `y`, o `text`/`id` de un elemento.")
    else:
        donde = f"@{int(x)},{int(y)}"
    x, y = int(x), int(y)
    sh(serial, f"input swipe {x} {y} {x} {y} 700" if long else f"input tap {x} {y}")
    return f"{'Toque largo' if long else 'Toque'} en {donde}. Enviado; verificá con `ui_tree` o `screenshot`."


def t_swipe(direction=None, x1=None, y1=None, x2=None, y2=None, distance=0.5, duration_ms=300, device=None):
    serial = elegir(device)
    p = guardia(serial, actuar=True)
    if direction:
        w, h = p["ancho"] or 720, p["alto"] or 1600
        d = max(0.05, min(float(distance), 0.9)) / 2
        cx, cy = w // 2, h // 2
        trazos = {"down": (cx, cy + h * d, cx, cy - h * d), "up": (cx, cy - h * d, cx, cy + h * d),
                  "right": (cx + w * d, cy, cx - w * d, cy), "left": (cx - w * d, cy, cx + w * d, cy)}
        if direction not in trazos:
            raise Falla("`direction` es down, up, left o right (hacia dónde avanza el contenido).")
        x1, y1, x2, y2 = trazos[direction]
    elif None in (x1, y1, x2, y2):
        raise Falla("pasá `direction`, o las cuatro coordenadas x1, y1, x2, y2.")
    ms = max(50, min(int(duration_ms), 5000))
    sh(serial, f"input swipe {int(x1)} {int(y1)} {int(x2)} {int(y2)} {ms}")
    return f"Deslizado de {int(x1)},{int(y1)} a {int(x2)},{int(y2)} en {ms} ms."


def t_type_text(text, enter=False, device=None):
    serial = elegir(device)
    guardia(serial, actuar=True)
    if not text.isascii():
        raise Falla("`input text` de Android solo escribe ASCII: tildes, ñ, ¿ y emojis no pasan. En una "
                    "página usá `web_type`; en una app nativa, pegá el texto desde el portapapeles del celular.")
    for i, linea in enumerate(text.split("\n")):
        if i:
            sh(serial, "input keyevent 66")
        # `input text` lee «%s» como espacio: un «%s» literal va partido en dos órdenes.
        for trozo in re.split(r"(?<=%)(?=s)", linea) if linea else []:
            sh(serial, "input text " + shlex.quote(trozo.replace(" ", "%s")))
    if enter:
        sh(serial, "input keyevent 66")
    return f"Escrito ({len(text)} caracteres){' + Enter' if enter else ''}. Verificá con `ui_tree`."


def t_key(key, times=1, device=None):
    serial = elegir(device)
    k = str(key).strip()
    codigo = TECLAS.get(k.lower())
    if codigo is None:
        if not re.fullmatch(r"KEYCODE_[A-Z0-9_]+|\d{1,3}", k):
            raise Falla(f"tecla desconocida «{key}». Nombres: {', '.join(TECLAS)}; o KEYCODE_* de Android.")
        codigo = k
    # Salir de una app bloqueada o despertar la pantalla tiene que poder hacerse siempre.
    if codigo not in (TECLAS["home"], TECLAS["wake"]):
        guardia(serial, actuar=True)
    n = max(1, min(int(times), 20))
    sh(serial, "input keyevent " + " ".join([str(codigo)] * n))
    return f"Tecla {key} ×{n} enviada."


def t_open_app(package, device=None):
    serial = elegir(device)
    if not re.fullmatch(r"[A-Za-z0-9_.]+", package):
        raise Falla("`package` es el nombre de paquete, p. ej. com.android.chrome.")
    if esta_bloqueado(package):
        raise Falla(f"{package} está en la lista de apps bloqueadas.")
    out = sh(serial, f"monkey -p {package} -c android.intent.category.LAUNCHER 1 2>&1", ok=False)
    if "No activities found" in out or "monkey aborted" in out:
        parecidos = [x[8:] for x in sh(serial, "pm list packages", ok=False).splitlines()
                     if package.split(".")[-1].lower() in x.lower()][:8]
        raise Falla(f"{package} no está instalado o no tiene pantalla de inicio."
                    + (f" Parecidos: {', '.join(parecidos)}" if parecidos else ""))
    time.sleep(0.8)
    return f"Abierta {package}. Adelante: {pantalla(serial)['paquete']}."


def pids_bloqueados(serial):
    """Procesos de las apps bloqueadas que están corriendo: sus líneas no salen en logcat."""
    out = sh(serial, "ps -A -o PID,NAME", ok=False)
    return {p[0] for p in (x.split() for x in out.splitlines()) if len(p) == 2 and esta_bloqueado(p[1].split(":")[0])}


def t_logcat(device=None, package=None, level="W", lines=200, grep=None):
    serial = elegir(device)
    nivel = str(level).upper()[:1]
    if nivel not in "VDIWEF":
        raise Falla("`level` es V, D, I, W, E o F.")
    n = max(1, min(int(lines), 2000))
    args = ["logcat", "-d", "-v", "time", "-t", str(n)]
    if package:
        if not re.fullmatch(r"[A-Za-z0-9_.:]+", package):
            raise Falla("`package` inválido.")
        if esta_bloqueado(package.split(":")[0]):
            raise Falla(f"{package} está en la lista de apps bloqueadas: su log tampoco se lee.")
        pid = sh(serial, f"pidof {package}", ok=False).split()
        if not pid:
            raise Falla(f"{package} no está corriendo.")
        args.append(f"--pid={pid[0]}")
    out = adb(*args, f"*:{nivel}", serial=serial, timeout=30, ok=False)
    vedados = pids_bloqueados(serial)
    filas = [tapar_secretos(x) for x in out.splitlines()
             if not ((m := re.search(r"\(\s*(\d+)\)", x)) and m.group(1) in vedados)]
    filas = [x for x in filas if not grep or grep.lower() in x.lower()]
    return "\n".join(filas[-400:]) or "(sin líneas con ese filtro)"


def t_shell(command, timeout=30, device=None):
    if not CFG.allow_shell:
        raise Falla("`shell` está bloqueada en esta instalación. Se habilita con allow_shell:true en "
                    "mcps.json; para un comando suelto, Bash con `adb shell` y sus permisos.")
    serial = elegir(device)
    out = sh(serial, command, timeout=max(1, min(int(timeout), 300)), ok=False)
    return out or "(sin salida)"


# ---------------------------------------------------------------- tools: web

def t_web_close(tab, device=None, browser=None):
    puerto, t = elegir_tab(elegir(device), tab, browser)
    propia = t["id"] in _MIAS
    if not propia:
        exigir(1, "cerrar una pestaña que no abrió este MCP")
    http_devtools(puerto, f"/json/close/{t['id']}")
    if propia:
        _MIAS.remove(t["id"])
    return f"Cerrada{'' if propia else ' (era una pestaña del usuario)'}: {linea_tab(t)}"


def exigir_nombrada(t, tab, accion):
    """Sin `tab`, la pestaña por defecto puede ser la que el usuario tiene a la vista."""
    if not tab and t["id"] not in _MIAS:
        raise Falla(f"{accion} una pestaña que no abrió este MCP pide nombrarla: pasá `tab` con el id de "
                    f"{linea_tab(t)}, o abrí la tuya con `web_open`.")


def t_web_tabs(device=None, browser=None, all=False):
    if all:
        exigir(1, "listar las pestañas del usuario")
    serial = elegir(device)
    puerto, sock = puerto_devtools(serial, browser)
    tabs = paginas(puerto)
    version = http_devtools(puerto, "/json/version")
    lineas = [f"{version.get('Browser', '?')} · {version.get('Android-Package', sock)} · "
              f"http://127.0.0.1:{puerto} · {len(tabs)} pestañas"]
    if all:
        return "\n".join(lineas + [linea_tab(t) + (" · mía" if t["id"] in _MIAS else "") for t in tabs])
    # Las pestañas personales del usuario no se listan sin que lo pida.
    mostradas = [t for t in tabs if t["id"] in _MIAS]
    al_frente = next((t for t in tabs[:4] if visible(puerto, t)), None)
    lineas += [linea_tab(t) + " · abierta por este MCP" for t in mostradas]
    if al_frente and al_frente["id"] not in _MIAS and _PERFIL[0] >= 1:
        lineas.append(linea_tab(al_frente) + " · visible ahora")
        mostradas.append(al_frente)
    resto = len(tabs) - len(mostradas)
    if resto:
        lineas.append(f"… y {resto} pestañas más del usuario (all=true las lista).")
    return "\n".join(lineas)


def normalizar_url(url):
    if not re.match(r"[A-Za-z][\w+.-]*://", url) and not url.startswith(("about:", "data:")):
        local = re.match(r"(localhost|127\.0\.0\.1|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)", url)
        url = ("http://" if local else "https://") + url
    if "\\" in urllib.parse.urlsplit(url).netloc:
        # Chrome lee «\» como «/» y Python no: http://afuera\@localhost pasaría por local.
        raise Falla("el host de la URL no puede llevar barras invertidas.")
    if urllib.parse.urlsplit(url).scheme not in ("http", "https", "about", "data", "chrome"):
        raise Falla("solo se abren URLs http(s), about:, data: o chrome://.")
    return url


def tab_recien_abierta(puerto, url):
    """(pestaña, propia) tras abrir el navegador con un intent. Chrome puede traer además
    pestañas restauradas del usuario: solo es propia la que se reconoce como la nueva."""
    base, tabs = url.split("#")[0], []
    for _ in range(8):
        tabs = paginas(puerto)
        t = next((x for x in tabs if x.get("url", "").startswith(base)), None)
        if t:
            return t, True
        time.sleep(0.4)
    if not tabs:
        raise Falla("abrí el navegador, pero la pestaña no aparece en DevTools. Mirá `web_tabs`.")
    # Redirigió antes de que la viéramos: la del intent es la única, o la que quedó a la vista.
    t = tabs[0] if len(tabs) == 1 else next((x for x in tabs if visible(puerto, x)), None)
    return (t, True) if t else (tabs[0], False)


def t_web_open(url, tab=None, device=None, browser=None, wait=True):
    serial = elegir(device)
    url = normalizar_url(url)
    if not host_de_confianza(url):
        exigir(1, f"abrir un sitio que no es local ni de confianza ({urllib.parse.urlsplit(url).hostname or url[:40]})")
    notas, propia = [], True
    u = urllib.parse.urlsplit(url)
    if u.hostname in ("localhost", "127.0.0.1") and u.port:
        if f"tcp:{u.port}" not in dict(puentes(serial)[1]):
            notas += agregar_reverses(serial, [u.port])
    antes = set(sockets_devtools(serial))
    if not browser and not any(not x.startswith("webview_") for x in antes):
        sh(serial, f"am start -a android.intent.action.VIEW -d {shlex.quote(url)} -p {shlex.quote(CFG.browser)}")
        for _ in range(20):
            if set(sockets_devtools(serial)) - antes:
                break
            time.sleep(0.5)
        time.sleep(1.0)
        puerto, _ = puerto_devtools(serial, browser)
        t, propia = tab_recien_abierta(puerto, url)
        if not propia:
            notas.append("OJO: no pude distinguir la pestaña nueva de las del usuario; `release` no la va a cerrar.")
    else:
        puerto, _ = puerto_devtools(serial, browser)
        if tab:
            _, t = elegir_tab(serial, tab, browser)
            if t["id"] not in _MIAS:
                exigir(1, "navegar una pestaña que no abrió este MCP")
            with CDP(url_ws(puerto, t)) as c:
                c.call("Page.navigate", {"url": url})
        else:
            t = nueva_tab(serial, puerto, url)
        http_devtools(puerto, f"/json/activate/{t['id']}")
        paquete = paquete_navegador(puerto)
        if pantalla(serial)["paquete"] != paquete:
            sh(serial, f"monkey -p {shlex.quote(paquete)} -c android.intent.category.LAUNCHER 1 >/dev/null 2>&1", ok=False)
    if not propia:
        exigir_web(t, "abrí el navegador, pero no pude reconocer la pestaña nueva; leer")
    if not tab and propia and t["id"] not in _MIAS:
        _MIAS.append(t["id"])
    info = {}
    if wait:
        with CDP(url_ws(puerto, t)) as c:
            hasta = time.monotonic() + 20
            while time.monotonic() < hasta:
                try:
                    info = c.evaluar("({url: location.href, title: document.title, ready: document.readyState, "
                                     "status: (performance.getEntriesByType('navigation')[0]||{}).responseStatus})", 5)
                except Falla:
                    info = {}
                if info and info.get("ready") == "complete" and (url.startswith("about:") or info.get("url") != "about:blank"):
                    break
                time.sleep(0.4)
    final = info.get("url") or url
    if not final.startswith("chrome-error:") and not host_de_confianza(final):
        # Redirigió afuera: el título y la dirección ya son de un sitio donde puede estar la sesión del usuario.
        exigir(1, f"la pestaña [{t['id']}] terminó en un sitio que no es local ni de confianza "
                  f"({urllib.parse.urlsplit(final).hostname or final[:40]}); leerla")
    notas.append(f"Pestaña [{t['id']}] → {info.get('url', url)}")
    if info:
        notas.append(f"título: {info.get('title', '')!r} · readyState: {info.get('ready')} · HTTP {info.get('status', '?')}")
        if info.get("ready") != "complete":
            notas.append("OJO: no terminó de cargar en 20 s.")
    return "\n".join(notas)


JS_ALMACENADO = """(() => { const out = [], n = /token|secret|passw|auth|session|jwt|credential|key|sid|otp/i;
for (const c of document.cookie.split(';')) { const v = c.slice(c.indexOf('=') + 1).trim(); if (v.length >= 6) out.push(v); }
for (const s of [localStorage, sessionStorage]) for (let i = 0; i < s.length; i++) { const k = s.key(i), v = s.getItem(k) || '';
  if (n.test(k) && v.length >= 6 && v.length <= 4096) out.push(v); }
return out; })()"""


def tapar_almacenado(c, texto):
    """Tapa los valores de las cookies y del almacenamiento con nombre de credencial, estén como
    estén en el texto: un id de sesión en hexadecimal no tiene forma que lo delate."""
    try:
        valores = c.evaluar(JS_ALMACENADO, 5) or []
    except Falla:
        return texto
    for v in sorted({x for x in valores if isinstance(x, str)}, key=len, reverse=True):
        for forma in {v, json.dumps(v, ensure_ascii=False)[1:-1]}:
            texto = texto.replace(forma, BOVEDA.tapar("almacenado", v))
    return texto


def evaluar_y_tapar(expression, tab, device, browser, timeout, afuera):
    # JavaScript arbitrario lee lo que quiera de la página y lo devuelve con la forma que quiera: ningún
    # patrón lo frena. Fuera de los sitios propios, donde hay sesiones del usuario, va la tool que pregunta.
    c, t = abrir_cdp(elegir(device), tab, browser)
    aqui = lambda: host_de_confianza(str(c.evaluar("location.href", 5) or ""))
    with c:
        if not afuera and not aqui():
            raise Falla("`web_eval` corre solo en sitios locales o de confianza. En un sitio de afuera, JavaScript puede "
                        "leer la sesión del usuario: usá `web_eval_external`, que le pregunta cada vez, o las tools `web_*`.")
        valor = c.evaluar(expression, max(1, min(int(timeout), 120)))
        texto = valor if isinstance(valor, str) else json.dumps(valor, ensure_ascii=False, indent=1)
        if re.search(r"cookie", expression, re.I) and valor not in (None, "", [], {}):
            # Una cookie de sesión no tiene forma de credencial: se tapa el resultado entero.
            texto = BOVEDA.tapar("cookies", texto) + " — la expresión lee cookies; `reveal` si el usuario las pidió."
        else:
            texto = tapar_almacenado(c, texto)
        if not afuera and not aqui():
            raise Falla("la página se fue a un sitio de afuera durante la evaluación: el resultado no se entrega.")
    return f"[{t['id']}] {texto}"


def t_web_eval(expression, tab=None, device=None, browser=None, timeout=15):
    return evaluar_y_tapar(expression, tab, device, browser, timeout, afuera=False)


def t_web_eval_external(expression, reason, tab=None, device=None, browser=None, timeout=15):
    if len(str(reason).strip()) < 8:
        raise Falla("`reason` tiene que decirle al usuario qué lee o hace el JavaScript.")
    return evaluar_y_tapar(expression, tab, device, browser, timeout, afuera=True)


JS_BUSCAR = """(() => { const sel = %s, txt = %s; let e = null;
if (sel) e = document.querySelector(sel);
else { const q = txt.toLowerCase(); const c = [...document.querySelectorAll(
  'a,button,[role=button],[role=link],[role=tab],input,select,textarea,label,summary,[onclick]')];
  const t = x => (x.innerText || x.value || x.getAttribute('aria-label') || '').trim().toLowerCase();
  e = c.find(x => t(x) === q) || c.find(x => t(x).includes(q)); }
if (!e) return null;
e.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'});
const r = e.getBoundingClientRect();
if (%s) { e.focus(); if (%s) { if (e.select) e.select(); else document.execCommand('selectAll'); } }
const x = r.x + r.width / 2, y = r.y + r.height / 2, p = document.elementFromPoint(x, y);
return {x, y, w: r.width, h: r.height, tag: e.tagName.toLowerCase(),
        text: (e.innerText || e.value || e.getAttribute('aria-label') || '').trim().slice(0, 80),
        enPunto: !!p && (p === e || e.contains(p) || p.contains(e)),
        otro: p ? p.tagName.toLowerCase() + (p.id ? '#' + p.id : '') : 'nada: queda fuera de la vista'}; })()"""
# El teclado del celular tapa media página: un toque ahí solo lo cierra y no llega al elemento.
JS_TECLADO = "visualViewport.height < innerHeight - 80"
JS_CERRAR_TECLADO = ("(() => { const a = document.activeElement; if (" + JS_TECLADO + " && a && a !== document.body) "
                     "{ a.blur(); return true; } return false; })()")


def buscar_web(c, selector, text, enfocar=False, limpiar=False):
    if not selector and not text:
        raise Falla("pasá `selector` (CSS) o `text` (texto visible).")
    e = c.evaluar(JS_BUSCAR % (json.dumps(selector), json.dumps(text or ""),
                               json.dumps(enfocar), json.dumps(limpiar)))
    if not e:
        raise Falla(f"no encontré {'el selector ' + selector if selector else 'un elemento con el texto «' + text + '»'}.")
    if not e["w"] or not e["h"]:
        raise Falla(f"<{e['tag']}> existe pero no tiene tamaño (oculto).")
    return e


def t_web_tap(selector=None, text=None, tab=None, device=None, browser=None):
    c, t = abrir_cdp(elegir(device), tab, browser)
    with c:
        if c.evaluar(JS_CERRAR_TECLADO, 5):
            for _ in range(10):
                time.sleep(0.2)
                if not c.evaluar(JS_TECLADO, 5):
                    break
        e = buscar_web(c, selector, text)
        if not e["enPunto"]:
            raise Falla(f"<{e['tag']}> {e['text']!r} está, pero en su centro hay otra cosa ({e['otro']}): algo lo tapa "
                        "(un aviso, un menú fijo, el teclado). No se tocó nada. Cerralo, o mirá con `web_screenshot`.")
        time.sleep(0.25)
        punto = [{"x": round(e["x"]), "y": round(e["y"])}]
        c.call("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": punto})
        c.call("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
        time.sleep(0.4)
        url = c.evaluar("location.href", 5)
    return f"[{t['id']}] Toque en <{e['tag']}> {e['text']!r} @css {punto[0]['x']},{punto[0]['y']}. Ahora en {url}"


def t_web_type(text, selector=None, clear=False, enter=False, tab=None, device=None, browser=None):
    c, t = abrir_cdp(elegir(device), tab, browser)
    with c:
        donde = "el campo con foco"
        if selector:
            e = buscar_web(c, selector, None, enfocar=True, limpiar=clear)
            donde = f"<{e['tag']}> {selector}"
        elif clear:
            c.evaluar("(() => { const e = document.activeElement; if (e && e.select) e.select(); "
                      "else document.execCommand('selectAll'); })()")
        if c.evaluar("!!document.activeElement && document.activeElement.type === 'password'", 5):
            exigir(1, "escribir en un campo de contraseña")
        c.call("Input.insertText", {"text": text})
        if enter:
            tecla = {"key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13}
            c.call("Input.dispatchKeyEvent", {"type": "keyDown", "text": "\r", **tecla})
            c.call("Input.dispatchKeyEvent", {"type": "keyUp", **tecla})
        valor = c.evaluar("(() => { const e = document.activeElement; if (!e) return null; "
                          "return e.type === 'password' ? null : (e.value ?? e.innerText ?? ''); })()", 5)
    visto = OCULTO if valor is None else repr(valor[:200])
    return f"[{t['id']}] Escrito en {donde}{' + Enter' if enter else ''}. Valor actual: {visto}"


def formato_arg(a):
    if "value" in a:
        v = a["value"]
        return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    return a.get("description") or a.get("type", "?")


def t_web_console(tab=None, seconds=5, reload=False, device=None, browser=None):
    c, t = abrir_cdp(elegir(device), tab, browser)
    with c:
        for dominio in ("Runtime", "Log", "Network", "Page"):
            c.call(dominio + ".enable")
        if reload:
            exigir_nombrada(t, tab, "recargar")
            # Runtime.enable repite lo que la página ya había dicho: eso es de la carga anterior.
            c.escuchar(0.3)
            c.eventos.clear()
            c.call("Page.reload", {"ignoreCache": False})
        c.escuchar(max(1, min(float(seconds), 60)))
        eventos = c.eventos
    urls, lineas = {}, []
    for ev in eventos:
        m, p = ev["method"], ev.get("params", {})
        if m == "Network.requestWillBeSent":
            urls[p["requestId"]] = p["request"]["url"]
        elif m == "Runtime.consoleAPICalled":
            lineas.append(f"[{p['type']}] " + " ".join(formato_arg(a) for a in p.get("args", [])))
        elif m == "Runtime.exceptionThrown":
            d = p["exceptionDetails"]
            lineas.append(f"[EXCEPCIÓN] {(d.get('exception') or {}).get('description') or d.get('text')} "
                          f"({d.get('url', '')}:{d.get('lineNumber', '')})")
        elif m == "Log.entryAdded":
            e = p["entry"]
            lineas.append(f"[{e.get('source')}/{e.get('level')}] {e.get('text')} {e.get('url', '')}".rstrip())
        elif m == "Network.loadingFailed" and not p.get("canceled"):
            lineas.append(f"[RED FALLÓ] {p.get('errorText')} {urls.get(p['requestId'], '')}")
        elif m == "Network.responseReceived" and p["response"].get("status", 0) >= 400:
            lineas.append(f"[HTTP {p['response']['status']}] {p['response'].get('url', '')}")
    cabecera = f"[{t['id']}] {t.get('url', '')[:120]} · {len(lineas)} mensajes en {seconds}s" + (" tras recargar" if reload else "")
    return "\n".join([cabecera] + (lineas[-300:] or ["(consola limpia: sin mensajes, excepciones ni fallas de red)"]))


def t_web_screenshot(tab=None, full_page=False, device=None, browser=None):
    c, t = abrir_cdp(elegir(device), tab, browser)
    with c:
        params = {"format": "jpeg", "quality": 82}
        m = c.evaluar("({w: innerWidth, h: innerHeight, dpr: devicePixelRatio, oculta: document.hidden, "
                      "alto: document.documentElement.scrollHeight})", 5)
        if m["oculta"]:
            # Una pestaña oculta no dibuja y captureScreenshot se queda esperando el frame.
            raise Falla("la pestaña no está a la vista (celular bloqueado, pantalla apagada u otra pestaña o app "
                        "adelante): no hay nada que capturar. `prepare`, y `web_open` con ese `tab`.")
        if full_page:
            alto = min(m["alto"], 8000)
            params.update(captureBeyondViewport=True,
                          clip={"x": 0, "y": 0, "width": m["w"], "height": alto, "scale": 1 / m["dpr"]})
        datos = base64.b64decode(c.call("Page.captureScreenshot", params, timeout=20)["data"])
    texto = (f"[{t['id']}] {t.get('url', '')[:120]} · viewport {m['w']}x{m['h']} css · dpr {m['dpr']}"
             + (f" · página completa ({min(m['alto'], 8000)} de {m['alto']} px css)" if full_page else ""))
    return texto, datos, "image/jpeg"


JS_PERF = """(async () => {
const obs = tipo => new Promise(r => { const out = []; try {
  const o = new PerformanceObserver(l => out.push(...l.getEntries()));
  o.observe({type: tipo, buffered: true}); setTimeout(() => { o.disconnect(); r(out); }, 300);
} catch (e) { r(out); } });
const [lcp, cls, lt] = await Promise.all([obs('largest-contentful-paint'), obs('layout-shift'), obs('longtask')]);
const nav = performance.getEntriesByType('navigation')[0] || {};
const pintura = Object.fromEntries(performance.getEntriesByType('paint').map(p => [p.name, Math.round(p.startTime)]));
const res = performance.getEntriesByType('resource');
const kb = n => Math.round((n || 0) / 1024);
const u = lcp[lcp.length - 1];
return {
 url: location.href, http: nav.responseStatus,
 ttfb_ms: Math.round(nav.responseStart || 0), dom_content_loaded_ms: Math.round(nav.domContentLoadedEventEnd || 0),
 load_ms: Math.round(nav.loadEventEnd || 0), fcp_ms: pintura['first-contentful-paint'],
 lcp_ms: u ? Math.round(u.startTime) : null,
 lcp_elemento: u && u.element ? u.element.tagName.toLowerCase() + (u.element.id ? '#' + u.element.id : '') : null,
 lcp_recurso: u && u.url ? u.url.slice(0, 140) : null,
 layout_shift_suma: +cls.filter(e => !e.hadRecentInput).reduce((s, e) => s + e.value, 0).toFixed(4),
 tareas_largas: lt.length, bloqueo_total_ms: Math.round(lt.reduce((s, e) => s + Math.max(0, e.duration - 50), 0)),
 tarea_mas_larga_ms: Math.round(Math.max(0, ...lt.map(e => e.duration))),
 documento_kb: kb(nav.transferSize), recursos: res.length, recursos_kb: kb(res.reduce((s, r) => s + (r.transferSize || 0), 0)),
 recursos_mas_pesados: [...res].sort((a, b) => (b.transferSize || 0) - (a.transferSize || 0)).slice(0, 5)
   .map(r => ({url: r.name.slice(0, 120), kb: kb(r.transferSize), ms: Math.round(r.duration)})),
 nodos_dom: document.getElementsByTagName('*').length,
 heap_js_mb: performance.memory ? +(performance.memory.usedJSHeapSize / 1048576).toFixed(1) : null,
 viewport: {w: innerWidth, h: innerHeight, dpr: devicePixelRatio},
 red: navigator.connection ? {tipo: navigator.connection.effectiveType, mbps: navigator.connection.downlink,
   rtt_ms: navigator.connection.rtt, ahorro_datos: navigator.connection.saveData} : null,
 nucleos: navigator.hardwareConcurrency, ram_gb: navigator.deviceMemory, ua: navigator.userAgent };
})()"""


def t_web_perf(tab=None, reload=False, device=None, browser=None):
    c, t = abrir_cdp(elegir(device), tab, browser)
    with c:
        if reload:
            exigir_nombrada(t, tab, "recargar")
            c.call("Page.enable")
            c.call("Page.reload", {"ignoreCache": True})
            if not c.escuchar(40, "Page.loadEventFired"):
                raise Falla("la página no disparó `load` en 40 s.")
            time.sleep(2.0)
        datos = c.evaluar(JS_PERF, 20)
    nota = ("Medido en el celular real" + (", recargando sin caché" if reload else ", sobre la carga que ya estaba")
            + ". layout_shift_suma es la suma simple, no el CLS por ventanas de sesión.")
    return f"[{t['id']}] {nota}\n" + json.dumps(datos, ensure_ascii=False, indent=1)


JS_FPS_INICIO = """(() => { const s = window.__cuaFps = {t: [], on: true, y: scrollY, max: 0};
const f = ts => { if (!s.on) return; s.t.push(ts); s.max = Math.max(s.max, Math.abs(scrollY - s.y));
  requestAnimationFrame(f); }; requestAnimationFrame(f); return true; })()"""
JS_FPS_FIN = """(() => { const s = window.__cuaFps; if (!s) return null; s.on = false; delete window.__cuaFps;
const t = s.t, d = []; for (let i = 1; i < t.length; i++) d.push(t[i] - t[i - 1]);
const o = [...d].sort((a, b) => a - b), q = p => o.length ? o[Math.min(o.length - 1, Math.floor(p * o.length))] : 0;
const dur = t.length > 1 ? t[t.length - 1] - t[0] : 0, med = q(0.5), r = x => +x.toFixed(1);
scrollTo(0, s.y);
return {frames: t.length, segundos: +(dur / 1000).toFixed(2), fps: dur ? r((t.length - 1) * 1000 / dur) : 0,
 frame_ms: {p50: r(med), p95: r(q(0.95)), p99: r(q(0.99)), max: r(o.length ? o[o.length - 1] : 0)},
 frames_lentos: d.filter(x => x > med * 1.5).length, frames_sobre_50ms: d.filter(x => x > 50).length,
 scroll_recorrido_px: Math.round(s.max)}; })()"""


JS_FPS_POS = "({y: scrollY, fondo: document.documentElement.scrollHeight - innerHeight, vh: innerHeight})"


def sentido_fps(baja, pos, mitad):
    """Próximo gesto: True = el contenido avanza hacia abajo. Hacia arriba solo lejos del tope:
    un gesto que empieza con la página en y=0 dispara el pull-to-refresh de Chrome y la recarga."""
    puede_subir = pos["y"] > pos["vh"] * 0.6
    if baja:
        return not (puede_subir and (mitad or pos["y"] >= pos["fondo"] - 2))
    return not puede_subir


def t_web_fps(tab=None, seconds=5, scroll=True, device=None, browser=None):
    serial = elegir(device)
    p = guardia(serial, actuar=bool(scroll))
    seg = max(1.0, min(float(seconds), 30.0))
    puerto, t = elegir_tab(serial, tab, browser)
    exigir_web(t, "medir")
    if scroll and p["paquete"] != paquete_navegador(puerto):
        raise Falla(f"adelante está {p['paquete'] or 'otra app'}, no el navegador: los deslizamientos caerían "
                    "ahí. Traé la pestaña al frente con `web_open` y su `tab`.")
    with CDP(url_ws(puerto, t)) as c:
        c.vigilar(t, "medir")
        if scroll and c.evaluar("document.visibilityState", 5) != "visible":
            raise Falla("esa pestaña no es la que está a la vista: los deslizamientos caerían en otra. "
                        "Traela al frente con `web_open` y su `tab`.")
        c.evaluar(JS_FPS_INICIO, 5)
        inicio, gestos, baja = time.monotonic(), 0, True
        w, h = p["ancho"] or 720, p["alto"] or 1600
        while time.monotonic() - inicio < seg:
            if not scroll:
                time.sleep(0.2)
                continue
            # Primera mitad hacia abajo, después vuelve: dedo real, con su inercia.
            baja = sentido_fps(baja, c.evaluar(JS_FPS_POS, 5), time.monotonic() - inicio >= seg / 2)
            y1, y2 = (int(h * 0.7), int(h * 0.3)) if baja else (int(h * 0.3), int(h * 0.7))
            sh(serial, f"input swipe {w // 2} {y1} {w // 2} {y2} 250", ok=False)
            gestos += 1
        if gestos:
            time.sleep(1.2)  # que termine la inercia: si no, el scroll restaurado se vuelve a mover
        datos = c.evaluar(JS_FPS_FIN, 10)
    if not datos:
        raise Falla("la página se recargó o navegó durante la medición y el contador se perdió. Repetí `web_fps`.")
    if datos["frames"] < 2:
        raise Falla("la página no produjo frames: la pestaña no está visible. `web_open` con ese `tab`.")
    return (f"[{t['id']}] requestAnimationFrame del hilo principal durante {seg:.0f}s"
            + (f" con {gestos} deslizamientos reales" if scroll else " sin tocar") + ".\n"
            + json.dumps(datos, ensure_ascii=False, indent=1))


# ---------------------------------------------------------------- esquemas

def S(tipo, desc, **extra):
    return {"type": tipo, "description": desc, **extra}


DEVICE = {"device": S("string", "Serial, modelo o ip:puerto. Solo hace falta con más de un celular conectado.")}
TAB = {"tab": S("string", "Id de `web_tabs`, o parte de la URL o del título. Sin él: la última pestaña "
                          "abierta con `web_open`, o la visible."),
       "browser": S("string", "Parte del nombre del socket de DevTools (chrome, webview…). Por defecto Chrome."),
       **DEVICE}
PUERTOS = S("array", 'Puertos, p. ej. [3000] o ["8080:3000"] (celular:PC).', items={"type": ["integer", "string"]})

TOOLS = {
    "devices": (t_devices, "Lista los celulares que ADB ve (USB, Wi-Fi, mDNS), su estado y las direcciones Wi-Fi "
                "recordadas. No cambia nada.", {}, []),
    "status": (t_status, "Estado del celular: modelo, pantalla (encendida, bloqueada, app de adelante), batería, "
               "Wi-Fi, puentes de puertos y navegadores con DevTools.", {**DEVICE}, []),
    "prepare": (t_prepare, "PRIMER paso de toda sesión. Deja la pantalla siempre encendida (guarda los valores "
                "previos para `release`), la despierta y devuelve el estado. Opcional: pasar a Wi-Fi y crear "
                "reverses para el dev server de la PC.", {
                    "wifi": S("boolean", "true = conectar por Wi-Fi (adb tcpip + connect) para poder desenchufar el cable."),
                    "reverse": PUERTOS,
                    "show_touches": S("boolean", "Mostrar un punto donde toca el agente."),
                    **DEVICE}, []),
    "profile": (t_profile, "Cambia el perfil de uso; es la ÚNICA confirmación que ve el usuario, una vez por sesión. "
                "desarrollo (inicial, sin preguntar): " + QUE_CUBRE["desarrollo"] + ". navegador: " + QUE_CUBRE["navegador"]
                + ". telefono: " + QUE_CUBRE["telefono"] + ". Pedí el más bajo que alcance, apenas sepas que hace falta.", {
                    "set": S("string", "Perfil a activar.", enum=list(PERFILES)),
                    "reason": S("string", "Para qué, en una frase que el usuario lee al aprobar.")}, ["set", "reason"]),
    "reveal": (t_reveal, "Devuelve el valor de algo que salió tapado como [oculto:tipo#n]. SOLO cuando el usuario pidió ese "
               "valor: pregunta siempre, con cualquier perfil. to=file (default) lo deja en un archivo 0600 para usarlo por "
               "script sin que aparezca en la conversación; to=chat lo muestra.", {
                   "ref": S("string", "La referencia tal como salió, p. ej. code#2."),
                   "reason": S("string", "Para qué, en una frase que el usuario lee al aprobar."),
                   "to": S("string", "file (default) o chat.", enum=["file", "chat"])}, ["ref", "reason"]),
    "grant": (t_grant, "Da al navegador del celular permisos de Android (cámara, micrófono, ubicación, "
              "notificaciones) sin el diálogo del sistema. Solo si el usuario lo pidió; no se revocan solos.", {
                  "permissions": S("array", "Permisos a conceder.", items={"type": "string", "enum": list(PERMISOS)}),
                  **DEVICE}, ["permissions"]),
    "wifi": (t_wifi, "on: pasa adbd a modo TCP y conecta por Wi-Fi (recrea los puentes en el transporte nuevo). "
             "off: vuelve a USB y cierra el puerto TCP; pide el cable enchufado.", {
                 "action": S("string", "on u off.", enum=["on", "off"]),
                 "address": S("string", "ip:puerto explícito (depuración inalámbrica ya emparejada). Solo red local."),
                 **DEVICE}, []),
    "reverse": (t_reverse, "adb reverse: el celular llega al dev server de la PC como http://localhost:PUERTO "
                "(contexto seguro: cámara, service workers). add | remove | list.", {
                    "ports": PUERTOS, "action": S("string", "add, remove o list.", enum=["add", "remove", "list"]),
                    **DEVICE}, []),
    "release": (t_release, "ÚLTIMO paso: restaura los ajustes que cambió `prepare`, quita los puentes y cierra las "
                "pestañas que creó este MCP. No toca los puentes ajenos.", {
                    "usb": S("boolean", "true = además volver adbd a USB y cerrar el puerto TCP (cable enchufado)."),
                    **DEVICE}, []),
    "screenshot": (t_screenshot, "Captura de la pantalla entera del celular (incluye barra de estado y "
                   "notificaciones). Para una página web preferí `web_screenshot`.", {
                       "max_side": S("integer", "Lado mayor máximo de la imagen en px."),
                       "format": S("string", "jpeg (default) o png.", enum=["jpeg", "png"]), **DEVICE}, []),
    "ui_tree": (t_ui_tree, "Elementos de la pantalla según accesibilidad (uiautomator): clase, texto, #id, "
                "centro @x,y en px reales y banderas. Los campos de contraseña salen tapados.", {
                    "all": S("boolean", "true = también el texto estático."),
                    "filter": S("string", "Solo elementos cuyo texto o id contenga esto."),
                    "limit": S("integer", "Máximo de elementos (default 120)."), **DEVICE}, []),
    "tap": (t_tap, "Toca la pantalla: por elemento (`text` o `id`, lo busca en el árbol) o por coordenadas reales.", {
        "x": S("integer", "px reales."), "y": S("integer", "px reales."),
        "text": S("string", "Texto o descripción del elemento (exacto; si no, contiene)."),
        "id": S("string", "resource-id sin el paquete."),
        "nth": S("integer", "Cuál de varias coincidencias (1 = primera)."),
        "long": S("boolean", "Toque largo."), **DEVICE}, []),
    "swipe": (t_swipe, "Desliza: `direction` (hacia dónde avanza el contenido: down = ver más abajo) o coordenadas.", {
        "direction": S("string", "down, up, left o right.", enum=["down", "up", "left", "right"]),
        "x1": S("integer", ""), "y1": S("integer", ""), "x2": S("integer", ""), "y2": S("integer", ""),
        "distance": S("number", "Fracción de pantalla (default 0.5)."),
        "duration_ms": S("integer", "Duración del gesto (default 300)."), **DEVICE}, []),
    "type_text": (t_type_text, "Escribe en el campo con foco con el teclado de Android. Solo ASCII: para tildes "
                  "y ñ en una página va `web_type`.", {
                      "text": S("string", "Texto ASCII; los saltos de línea se mandan como Enter."),
                      "enter": S("boolean", "Enter al final."), **DEVICE}, ["text"]),
    "key": (t_key, "Tecla de Android: " + ", ".join(TECLAS) + ", o un KEYCODE_*.", {
        "key": S("string", "Nombre de la tecla."), "times": S("integer", "Repeticiones (máx 20)."), **DEVICE}, ["key"]),
    "open_app": (t_open_app, "Trae una app al frente por nombre de paquete.", {
        "package": S("string", "P. ej. com.android.chrome."), **DEVICE}, ["package"]),
    "logcat": (t_logcat, "Últimas líneas de logcat (nunca en seguimiento). Con `package` filtra por su proceso.", {
        "package": S("string", "Paquete de la app."), "level": S("string", "V, D, I, W (default), E o F."),
        "lines": S("integer", "Cuántas líneas pedir (default 200)."),
        "grep": S("string", "Solo líneas que contengan esto."), **DEVICE}, []),
    "shell": (t_shell, "Comando arbitrario por `adb shell`. Bloqueada salvo allow_shell:true en mcps.json.", {
        "command": S("string", "Comando."), "timeout": S("integer", "Segundos (default 30, máx 300)."),
        **DEVICE}, ["command"]),
    "web_tabs": (t_web_tabs, "Pestañas del navegador del celular por DevTools. Por defecto solo las que abrió este "
                 "MCP y la visible; `all` lista también las personales del usuario. Solo lee.", {
                     "all": S("boolean", "Listar todas."), "browser": TAB["browser"], **DEVICE}, []),
    "web_close": (t_web_close, "Cierra una pestaña. Si varias coinciden, pide el id exacto.", {
        "tab": S("string", "Id de `web_tabs`, o parte de la URL o del título."),
        "browser": TAB["browser"], **DEVICE}, ["tab"]),
    "web_open": (t_web_open, "Abre una URL en el Chrome del celular (pestaña nueva, o navega `tab`) y espera la "
                 "carga. Con http://localhost:PUERTO crea el reverse hacia la PC si falta.", {
                     "url": S("string", "URL http(s)."), "wait": S("boolean", "Esperar la carga (default true)."),
                     **TAB}, ["url"]),
    "web_eval": (t_web_eval, "Evalúa JavaScript en la pestaña y devuelve el valor (espera promesas). Solo en sitios "
                 "locales o de confianza; en los demás va `web_eval_external`.", {
        "expression": S("string", "Expresión JS."), "timeout": S("integer", "Segundos (default 15)."), **TAB},
        ["expression"]),
    "web_eval_external": (t_web_eval_external, "Lo mismo que `web_eval` en un sitio que no es local ni de confianza "
                          "(pide el perfil navegador). Pregunta al usuario en cada llamada: ahí JavaScript puede leer "
                          "su sesión. Preferí `web_tap`, `web_type`, `web_console` y `web_screenshot`.", {
        "expression": S("string", "Expresión JS."),
        "reason": S("string", "Qué lee o hace, en una frase que el usuario lee al aprobar."),
        "timeout": S("integer", "Segundos (default 15)."), **TAB}, ["expression", "reason"]),
    "web_tap": (t_web_tap, "Toca un elemento de la página por selector CSS o por texto visible (evento táctil de "
                "DevTools, sin adivinar coordenadas).", {
                    "selector": S("string", "Selector CSS."), "text": S("string", "Texto visible del control."),
                    **TAB}, []),
    "web_type": (t_web_type, "Escribe texto Unicode (tildes, ñ, emojis) en un campo de la página.", {
        "text": S("string", "Texto."), "selector": S("string", "Campo a enfocar; sin él, el que tenga el foco."),
        "clear": S("boolean", "Reemplazar el contenido."), "enter": S("boolean", "Enter al final."), **TAB}, ["text"]),
    "web_console": (t_web_console, "Consola de la página: mensajes, excepciones, fallas de red y respuestas "
                    "HTTP ≥ 400 durante `seconds`. Con `reload` recarga antes y captura la carga entera.", {
                        "seconds": S("number", "Cuánto escuchar (default 5, máx 60)."),
                        "reload": S("boolean", "Recargar antes de escuchar. En una pestaña ajena pide `tab` explícito."), **TAB}, []),
    "web_screenshot": (t_web_screenshot, "Captura solo de la página (sin barra de estado ni notificaciones).", {
        "full_page": S("boolean", "Página completa a resolución CSS (hasta 8000 px de alto)."), **TAB}, []),
    "web_perf": (t_web_perf, "Métricas de carga en el hardware real: TTFB, FCP, LCP y su elemento, layout shift, "
                 "tareas largas, peso de recursos, DOM, heap, red y UA.", {
                     "reload": S("boolean", "Recargar sin caché antes de medir. En una pestaña ajena pide `tab` explícito."), **TAB}, []),
    "web_fps": (t_web_fps, "FPS y tiempos de frame (requestAnimationFrame) mientras desliza la página con el dedo "
                "real de ADB. Deja el scroll donde estaba.", {
                    "seconds": S("number", "Duración (default 5, máx 30)."),
                    "scroll": S("boolean", "Deslizar durante la medición (default true)."), **TAB}, []),
}

INSTRUCCIONES = (
    "Controla el celular Android real del usuario por ADB. Empezá SIEMPRE por `prepare` (pantalla despierta, "
    "estado) y terminá con `release` (restaura los ajustes). Páginas web: `web_open` y las tools `web_*`, que "
    "hablan con el Chrome del celular por DevTools; para un dev server local, `reverse` o una URL "
    "http://localhost:PUERTO. Pantalla nativa: `ui_tree` antes que `screenshot`, y `tap` por texto antes que "
    "por coordenadas (siempre px reales). El PIN lo pone el usuario. Las apps de claves están bloqueadas. "
    "PERFILES: se empieza en «desarrollo» (páginas locales o de confianza en pestañas propias), que no pregunta "
    "nada. Otros sitios, pestañas del usuario y contraseñas piden «navegador»; la pantalla nativa, «telefono». "
    "Cuando una tool lo pida, llamá a `profile` UNA vez con el perfil más bajo que alcance: el usuario lo aprueba "
    "ahí y no se le vuelve a preguntar. CREDENCIALES: lo que parece una salen como [oculto:tipo#n]. No intentes verlas "
    "por otro camino; `reveal` las devuelve, solo si el usuario pidió ese valor, y pregunta siempre.")

_CANDADO = threading.Lock()


@contextlib.contextmanager
def candado_de_archivo():
    """Una tool a la vez por directorio de estado, también entre procesos: dos sesiones
    sobre el mismo celular se pisarían state.json (leer, correr adb, guardar)."""
    try:
        import fcntl
    except ImportError:  # Windows: sin flock, queda solo el candado del proceso
        yield
        return
    os.makedirs(CFG.state_dir, exist_ok=True)
    with open(os.path.join(CFG.state_dir, "lock"), "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def ejecutar(nombre, argumentos):
    """Corre una tool → (texto, imagen | None, mime | None). Lanza Falla."""
    if nombre not in TOOLS:
        raise Falla(f"tool desconocida: {nombre}")
    _, _, conocidos, obligatorios = TOOLS[nombre]
    args = {k: v for k, v in (argumentos or {}).items() if k in conocidos and v is not None}
    faltan = [k for k in obligatorios if k not in args]
    if faltan:
        raise Falla(f"{nombre} necesita: {', '.join(faltan)}.")
    exigir(NIVEL_TOOL.get(nombre, 0), f"`{nombre}`")
    with _CANDADO, candado_de_archivo():
        _AVISOS.clear()
        r = TOOLS[nombre][0](**args)
        avisos = list(dict.fromkeys(_AVISOS))
    texto, datos, mime = r if isinstance(r, tuple) else (r, None, None)
    if isinstance(texto, Crudo):
        return texto, datos, mime
    texto = "\n".join(avisos + [texto])
    return recortar(tapar_secretos(texto)), datos, mime


def main(argv=None):
    configurar(argv)
    import asyncio
    from mcp import types
    from mcp.server import Server
    from mcp.server.stdio import stdio_server

    app = Server(CFG.name, version=VERSION, instructions=INSTRUCCIONES)

    @app.list_tools()
    async def _listar():
        # Marcadas así, Claude Code pide al usuario en cada llamada, en cualquier modo de permisos.
        pregunta = {"_meta": {"anthropic/requiresUserInteraction": True}}
        return [types.Tool(name=n, description=d, inputSchema={"type": "object", "properties": props, "required": req},
                           **(pregunta if n in SIEMPRE_PREGUNTAN else {}))
                for n, (_, d, props, req) in TOOLS.items()]

    @app.call_tool()
    async def _llamar(nombre, argumentos):
        try:
            texto, datos, mime = await asyncio.to_thread(ejecutar, nombre, argumentos)
        except Falla as e:
            raise RuntimeError(tapar_secretos(str(e))) from None
        contenido = [types.TextContent(type="text", text=texto)]
        if datos:
            contenido.append(types.ImageContent(type="image", data=base64.b64encode(datos).decode(), mimeType=mime))
        return contenido

    async def correr():
        async with stdio_server() as (lectura, escritura):
            await app.run(lectura, escritura, app.create_initialization_options())

    asyncio.run(correr())


if __name__ == "__main__":
    main()
