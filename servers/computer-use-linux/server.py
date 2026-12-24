#!/usr/bin/env python3
"""Filtro stdio delante del binario computer-use-linux. Versión 0.1.2, solo stdlib.

Hace tres cosas que el binario no hace: tapa lo que parece una credencial (la línea de
comandos de los procesos, y títulos y textos con tokens), decide por perfil de uso qué
apps se pueden operar sin preguntar, y bloquea las tools que saltean ese control.
"""

import argparse
import fnmatch
import json
import os
import re
import signal
import subprocess
import sys
import threading

BLOQUEADAS = {
    "list_apps": "devuelve los argumentos completos de los procesos; usar list_windows",
    "run_batch": "ejecuta varias acciones juntas, sin pasar una por una por el perfil; llamarlas de a una",
    "run_shell": "ejecuta comandos fuera de los permisos de Bash; usar Bash",
    "js": "ejecuta código fuera de los permisos de Bash",
    "js_reset": "ejecuta código fuera de los permisos de Bash",
}
REVELADOS = os.path.join(os.path.expanduser("~"), ".local", "state", "computer-use-linux", "revelados")
# Identificadores que el agente tiene que poder devolver tal cual: no se les busca forma de credencial.
# El binario vuelca a un archivo los árboles grandes, con el texto crudo: la ruta no se entrega.
VOLCADO = "[el árbol no entró en la respuesta: pedilo por partes con get_tree_page, que sí pasa por el tapado]"
SIN_TAPAR = {"object_ref", "snapshot_id", "element_identifier", "app_id", "wm_class", "backend", "tty"}
PREFIJOS_ENV = ("COMPUTER_USE_LINUX_", "PIXELFLUX_CU")

# Perfiles: «lectura» no pregunta y no actúa; `profile` suma apps o abre el escritorio con
# UNA aprobación del usuario, que dura lo que el proceso (la sesión).
LECTURA = {"doctor", "list_windows", "focused_window", "get_app_state", "get_tree_page"}
AJUSTES = {"reset_portal_session", "setup_accessibility", "setup_window_targeting"}
PREGUNTA = {"anthropic/requiresUserInteraction": True}
# Ni se leen ni se tocan, con cualquier perfil.
SECRETAS = ("*keepass*", "*bitwarden*", "*1password*", "*onepassword*", "*seahorse*", "*lastpass*", "*enpass*",
            "*dashlane*", "*nordpass*", "*proton*pass*", "*authenticator*", "*gnome-keyring*", "*gcr-prompter*",
            "*polkit*", "org.gnome.world.secrets", "*.secrets")
# Se pueden mirar, nunca operar: escribir en una terminal saltea los permisos de Bash, y en
# el editor donde corre el agente se aprobarían sus propios avisos.
NO_OPERAR = ("*ptyxis*", "*terminal*", "*konsole*", "*kitty*", "*alacritty*", "*wezterm*", "*xterm*", "*tilix*",
             "*console*", "*terminator*", "*ghostty*", "*guake*", "*yakuake*", "*warp*", "*rxvt*", "foot", "footclient",
             "code", "code_code*", "code-*", "*visualstudio.code*", "*codium*", "cursor*", "*.cursor", "windsurf*",
             "*zed*", "*claude*")
# Acordes que no llegan a la ventana juzgada: los toma GNOME Shell (Alt+F2 abre «Ejecutar un comando»).
MODIFICADORES = {"ctrl": "ctrl", "control": "ctrl", "alt": "alt", "option": "alt", "shift": "shift",
                 "meta": "super", "super": "super", "cmd": "super", "command": "super", "win": "super"}
CON_ALT = {"f1", "f2", "f4", "f7", "f8", "f10", "tab", "escape", "esc", "space", "`"}
CAMPOS_TERMINAL = ("tty", "terminal_pid", "terminal_command", "terminal_cwd")
# Orden en que el binario elige la ventana. Lo que no se juzga no se le pasa.
OBJETIVOS = ("window_id", "pid", "app_id", "wm_class")
SOBRAN = OBJETIVOS + ("title", "window_title", "app_name_or_bundle_identifier")
ELEMENTO = ("element_index", "element_identifier", "snapshot_id")
SELECTORES = ("name", "role", "states")
COORDENADAS = ("x", "y", "start_x", "start_y", "end_x", "end_y")
TOOL_PERFIL = {
    "name": "profile",
    "description": (
        "Cambia el perfil de uso; es la ÚNICA confirmación que ve el usuario, una vez por sesión. Se empieza en "
        "«lectura» (ver ventanas y leer el árbol de una, sin actuar). set=\"apps\" con `apps` habilita operar esas aplicaciones sin "
        "volver a preguntar; set=\"escritorio\" habilita cualquiera; set=\"lectura\" lo quita todo. Terminales, el editor "
        "donde corre el agente y las apps de claves no se operan con ningún perfil; mirar el contenido de una terminal o "
        "del editor pide «escritorio». Pedí lo mínimo que alcance."),
    "inputSchema": {"type": "object", "required": ["set", "reason"], "properties": {
        "set": {"type": "string", "enum": ["lectura", "apps", "escritorio"], "description": "Perfil a activar."},
        "apps": {"type": "array", "items": {"type": "string"},
                 "description": "Con set=apps: app_id o wm_class de list_windows, o una parte (p. ej. nautilus)."},
        "reason": {"type": "string", "description": "Para qué, en una frase que el usuario lee al aprobar."}}},
    "_meta": PREGUNTA,
}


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
NOMBRE_SECRETO = re.compile(r"(?i:passw(?:or)?d|pwd|secret|token|credential|hmac|api[_-]?key|access[_-]?key|private[_-]?key"
                            r"|session[_-]?id)|(?:[_.-]key|Key|KEY)$")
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


TOOL_REVEAL = {
    "name": "reveal",
    "description": (
        "Devuelve el valor de algo que salió tapado como [oculto:tipo#n]. SOLO cuando el usuario pidió ese valor: "
        "pregunta siempre, con cualquier perfil. to=file (default) lo deja en un archivo 0600 para usarlo por script "
        "sin que aparezca en la conversación; to=chat lo muestra."),
    "inputSchema": {"type": "object", "required": ["ref", "reason"], "properties": {
        "ref": {"type": "string", "description": "La referencia tal como salió, p. ej. code#2."},
        "reason": {"type": "string", "description": "Para qué, en una frase que el usuario lee al aprobar."},
        "to": {"type": "string", "enum": ["file", "chat"], "description": "file (default) o chat."}}},
    "_meta": {"anthropic/requiresUserInteraction": True},
}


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


def tapar(x):
    """Tapa command_line y lo que parece credencial, a cualquier profundidad."""
    if isinstance(x, dict):
        if x.get("type") == "image":
            return x
        return {k: VOLCADO if "spill" in k and v else v if k in SIN_TAPAR
                else BOVEDA.tapar(k, v) if delata(k, v) else tapar(v) for k, v in x.items()}
    if isinstance(x, list):
        return [tapar(v) for v in x]
    return tapar_texto(x) if isinstance(x, str) else x


def delata(clave, valor):
    """En un JSON el nombre y el valor llegan separados: `{"password": "x"}` no pasa por los patrones de texto."""
    if not isinstance(valor, str):
        return False
    literal = valor.lower() in ("true", "false", "null", "none", "undefined")
    return clave == "command_line" or bool(len(valor) >= 4 and not literal and NOMBRE_SECRETO.search(clave))


def tapar_texto(texto):
    """Una cadena con JSON adentro se recorre por valores: un patrón aplicado al JSON crudo
    podría comerse un `"is_password": false` y dejarlo inválido."""
    if texto[:1] in "{[":
        try:
            dato = json.loads(texto)
        except ValueError:
            dato = None
        if isinstance(dato, (dict, list)):
            limpio = tapar(dato)
            return texto if limpio == dato else json.dumps(limpio, ensure_ascii=False)
    if "command_line" in texto and re.search(r'command_line\\*"?\s*:', texto):
        return "[respuesta oculta: traía command_line en un formato que el filtro no entiende]"
    return tapar_secretos(texto)


def nombres(app):
    return [n for n in (re.sub(r"\.desktop$", "", (app.get("app_id") or "").lower()), (app.get("wm_class") or "").lower()) if n]


def es(app, globs):
    return any(fnmatch.fnmatchcase(n, g) for n in nombres(app) for g in globs)


def alias(app):
    """Las formas en que el binario acepta nombrar una app: el id entero o su último tramo."""
    return {x for n in nombres(app) for x in (n, n.rsplit(".", 1)[-1])}


def nombre_de(app):
    return (nombres(app) or ["una ventana sin nombre"])[0]


def presentes(args):
    return {k: v for k, v in args.items() if v not in (None, "", [])}


def buses_de(x, vistos):
    """Los nombres de bus de los object_ref de un árbol: «:1.88/org/…» es del proceso :1.88."""
    if isinstance(x, dict):
        ref = x.get("object_ref")
        if isinstance(ref, str):
            vistos.add(ref.split("/", 1)[0])
        for v in x.values():
            buses_de(v, vistos)
    elif isinstance(x, list):
        for v in x:
            buses_de(v, vistos)


def aprobada(app, patrones):
    """Los nombres que da el usuario valen por parte: «nautilus» alcanza para org.gnome.Nautilus."""
    return any(fnmatch.fnmatchcase(n, p) if "*" in p else p in n for n in nombres(app) for p in patrones)


class Estado:
    def __init__(self, auto=(), bloqueadas=(), escritorio=False):
        self.candado = threading.Lock()
        self.ventanas = {}    # window_id → {app_id, wm_class, pid, terminal}
        self.pendientes = {}  # id JSON-RPC → (tool, app de destino | None)
        self.snapshot = None  # app del último árbol leído: de ahí salen los element_index
        self.buses = {}       # bus de AT-SPI → app: de quién es un object_ref
        self.auto = tuple(x.lower() for x in auto)
        self.secretas = SECRETAS + tuple(x.lower() for x in bloqueadas)
        self.apps, self.escritorio = (), escritorio

    def destino(self, tool, args):
        """La app sobre la que actúa la llamada, o un texto que explica por qué no se sabe."""
        a = presentes(args)
        if "window_id" in a:
            return self.ventanas.get(a["window_id"]) or (
                f"no conozco la ventana {a['window_id']}: llamá a list_windows y usá un window_id de ahí.")
        if "pid" in a:
            return next((v for v in self.ventanas.values() if v.get("pid") == a["pid"]),
                        f"ninguna ventana conocida es del proceso {a['pid']}: llamá a list_windows.")
        campo = next((k for k in ("app_id", "wm_class") if k in a), None)
        if campo:
            pedido = re.sub(r"\.desktop$", "", str(a[campo]).lower())
            suyas = [v for v in self.ventanas.values() if pedido in alias(v)]
            if len({tuple(nombres(v)) for v in suyas}) > 1:
                return f"«{a[campo]}» nombra más de una app: usá el window_id de list_windows."
            if not suyas:
                return {"app_id": pedido, "wm_class": "", "terminal": False, "desconocida": True}
            return {**suyas[0], "terminal": any(v.get("terminal") for v in suyas),
                    "secreto": any(v.get("secreto") for v in suyas)}
        if tool == "get_tree_page" and self.snapshot:
            return self.snapshot  # pagina el árbol que ya se leyó, de una ventana ya juzgada
        # Un element_index o un snapshot_id no alcanzan: sin ventana, el teclado va a la que tenga el foco.
        return ("la llamada no dice sobre qué ventana actúa. Pasá `window_id` (de list_windows), también cuando "
                "nombra un elemento: por título, por coordenadas sueltas o con el foco actual no se sabe qué app la recibe.")

    def duena(self, tool, a):
        """La app dueña del elemento que nombra la llamada; un texto si no se sabe, None si no nombra ninguno."""
        if "element_identifier" in a:
            # Un object_ref nombra el objeto mismo, de cualquier árbol leído: no es del último por fuerza.
            return self.buses.get(str(a["element_identifier"]).split("/", 1)[0]) or (
                "no conozco ese object_ref: leé antes el árbol de su ventana (get_app_state con window_id).")
        if tool == "get_tree_page" or any(k in a for k in ELEMENTO):
            return self.snapshot
        return None

    def juzgar(self, tool, args):
        """None si la llamada puede pasar; si no, el texto del rechazo."""
        if tool in AJUSTES or tool in ("doctor", "list_windows", "focused_window"):
            return None
        a = presentes(args)
        if any(k in a for k in CAMPOS_TERMINAL + ("browser_tab",)):
            # El binario los combina con otros destinos a su manera: no hay forma de juzgar lo mismo que él.
            return ("los campos de terminal (tty, terminal_*) y `browser_tab` no se aceptan: nombrá la ventana con "
                    "`window_id`, de list_windows.")
        d = self.destino(tool, a)
        app = d if isinstance(d, dict) else None
        if app and es(app, self.secretas):
            return f"{nombre_de(app)} es una app de claves: no se lee ni se opera, con ningún perfil."
        if app and app.get("desconocida"):
            return f"no hay ninguna ventana de «{nombre_de(app)}» en la última lista: llamá a list_windows y usá su window_id."
        # El binario busca el elemento en el árbol, no en la ventana de destino: tienen que ser la misma app.
        selectores = SELECTORES + (() if tool == "type_text" else ("text",))
        suya = self.duena(tool, a) or (self.snapshot if any(k in a for k in selectores) else None)
        if isinstance(suya, str):
            return suya
        if app and suya and nombres(suya) != nombres(app):
            return (f"el elemento sale del árbol de {nombre_de(suya)} y la llamada apunta a {nombre_de(app)}: leé el "
                    "árbol de esa ventana (get_app_state con su window_id) antes de actuar sobre un elemento.")
        if tool == "screenshot":
            # Una captura no se puede tapar: si el título de la ventana traía una credencial, no se saca.
            if not app or args.get("full_screen") or args.get("monitor") is not None:
                if not self.escritorio:
                    return pedir("escritorio", "capturar la pantalla entera")
                if any((v.get("secreto") or es(v, self.secretas)) and not v.get("oculta") for v in self.ventanas.values()):
                    return ("hay a la vista una app de claves, o una ventana con una credencial en el título, y la captura "
                            "la mostraría. Pedile al usuario que la cierre, o capturá solo la ventana que hace falta.")
                return None
            if app.get("secreto"):
                return ("esa ventana lleva una credencial en el título y la captura la mostraría. Su árbol sí se puede "
                        "leer (sale tapado); si el usuario pidió el valor, `reveal`.")
        if not app:
            return d
        nombre = nombre_de(app)
        vedada = app.get("terminal") or es(app, NO_OPERAR)
        if tool in LECTURA or tool == "screenshot":
            if vedada and not self.escritorio:
                return pedir("escritorio", f"mirar el contenido de {nombre} (una terminal o el editor pueden tener claves a la vista)")
            if tool in LECTURA:
                return None
        elif vedada:
            return (f"{nombre} es una terminal o el editor del agente: no se opera con ningún perfil. Los comandos van "
                    "por Bash, que tiene sus propios permisos.")
        if not (self.escritorio or aprobada(app, self.auto + self.apps)):
            return pedir("apps", f"operar {nombre}", nombre)
        if tool == "press_key" and atajo_global(a.get("key")):
            return (f"{a.get('key')} es un atajo que toma el escritorio, no {nombre}: abre el lanzador de comandos, "
                    "cambia de ventana o de sesión. No se manda.")
        if tool not in ("screenshot", "move_window", "resize_window") and any(k in a for k in COORDENADAS):
            fuera = self.punto(tool, a, app)
            if fuera:
                return fuera
        despues = args.get("screenshot_after")
        if tool != "screenshot" and despues not in (None, False, ""):
            # La captura de después es una captura: pasa por las mismas reglas que `screenshot`.
            negativa = self.juzgar("screenshot", {**args, "screenshot_after": None, "full_screen": despues != "window"})
            return negativa and "screenshot_after: " + negativa
        return None

    def punto(self, tool, a, app):
        """Un punto en píxeles del escritorio puede caer en otra ventana que la juzgada: una
        terminal, el editor. Pasa solo si queda atado a la ventana de destino."""
        if a.get("delivery") == "background":
            return None  # el binario exige el punto sobre esa ventana, sin otra encima
        nombre = nombre_de(app)
        if tool == "drag":
            return ("`drag` con la entrega normal ignora la ventana de destino y arrastra donde caiga. Pasá "
                    f"delivery=\"background\", que lo confina a {nombre}, o actuá por elemento.")
        if a.get("relative") is not True:
            return (f"un punto en coordenadas del escritorio puede caer fuera de {nombre}. Pasá relative=true (el punto "
                    "medido desde la esquina de la captura de esa ventana), o actuá por elemento con `element_index`.")
        x, y, ancho, alto = a.get("x"), a.get("y"), app.get("ancho"), app.get("alto")
        if not (ancho and alto and isinstance(x, (int, float)) and isinstance(y, (int, float))
                and 0 <= x <= ancho and 0 <= y <= alto):
            return f"el punto {x},{y} queda fuera de {nombre} ({ancho}x{alto}): no se manda."
        return None

    def perfil(self, args):
        """Aplica `profile` → (texto, es_error). Solo llega acá lo que el usuario ya aprobó."""
        modo, motivo = args.get("set"), str(args.get("reason") or "").strip()
        if len(motivo) < 8:
            return "`reason` tiene que decirle al usuario para qué hace falta el perfil.", True
        if modo == "lectura":
            self.apps, self.escritorio = (), False
        elif modo == "escritorio":
            self.escritorio = True
        elif modo == "apps":
            pedidas = [str(x).strip().lower() for x in args.get("apps") or [] if str(x).strip()]
            malas = [p for p in pedidas if len(p.replace("*", "")) < 3]
            vedadas = [p for p in pedidas if es({"app_id": p.strip("*")}, self.secretas + NO_OPERAR)]
            if not pedidas or malas:
                return "con set=apps pasá `apps` con nombres de al menos 3 letras; para todo, set=escritorio.", True
            if vedadas:
                return f"{', '.join(vedadas)}: terminales, editores y apps de claves no se habilitan.", True
            self.apps = tuple(dict.fromkeys(self.apps + tuple(pedidas)))
        else:
            return "`set` es lectura, apps o escritorio.", True
        return self.resumen(), False

    def resumen(self):
        if self.escritorio:
            alcance = "escritorio: se opera cualquier app"
        else:
            alcance = "apps: " + (", ".join(self.auto + self.apps) or "ninguna (solo lectura)")
        return (f"Perfil activo — {alcance}. Vale hasta que termine la sesión o se cambie. Terminales, el editor del "
                "agente y las apps de claves siguen sin operarse.")

    def anotar(self, id_, tool, args):
        """Recuerda qué se pidió, para leer la respuesta: la lista de ventanas y de quién es el árbol."""
        if tool in ("list_windows", "get_app_state", "get_tree_page") or args.get("include_tree"):
            d = self.destino(tool, args)
            self.pendientes[id_] = (tool, d if isinstance(d, dict) else None)

    def aprender(self, msg):
        tool, app = self.pendientes.pop(msg.get("id"), (None, None))
        res = msg.get("result")
        if not tool or not isinstance(res, dict) or res.get("isError"):
            return
        if tool != "list_windows":
            if tool != "get_tree_page":
                self.snapshot = app
            vistos = set()
            buses_de(res.get("structuredContent"), vistos)
            if app:
                self.buses.update(dict.fromkeys(vistos, app))
            return
        dato = res.get("structuredContent")
        if not isinstance(dato, dict):
            try:
                dato = json.loads(res["content"][0]["text"])
            except (KeyError, IndexError, TypeError, ValueError):
                return
        self.ventanas = {v["window_id"]: {"app_id": v.get("app_id") or "", "wm_class": v.get("wm_class") or "",
                                          "pid": v.get("pid"), "terminal": "terminal" in v, "oculta": bool(v.get("hidden")),
                                          "ancho": (v.get("bounds") or {}).get("width"), "alto": (v.get("bounds") or {}).get("height"),
                                          "secreto": tapar_secretos(str(v.get("title") or "")) != str(v.get("title") or "")}
                         for v in dato.get("windows") or [] if isinstance(v, dict) and "window_id" in v}


def atajo_global(key):
    """True si el acorde no es para la ventana: lleva Super, Ctrl+Alt, o es uno de los de Alt de GNOME."""
    partes = [x for x in re.split(r"\+", re.sub(r"[\s-]", "", str(key or "").lower())) if x]
    mods = {MODIFICADORES[x] for x in partes if x in MODIFICADORES}
    teclas = [x for x in partes if x not in MODIFICADORES]
    return "super" in mods or {"ctrl", "alt"} <= mods or ("alt" in mods and any(t in CON_ALT for t in teclas))


def pedir(modo, que, app=None):
    extra = f', apps=["{app}"]' if app else ""
    return (f"{que} pide subir de perfil. Llamá a `profile` con set=\"{modo}\"{extra} y el motivo: el usuario lo "
            "aprueba una vez y vale para el resto de la sesión.")


def filtrar_respuesta(msg):
    """Mensaje del binario → lo que puede ver el cliente."""
    res = msg.get("result")
    fijo = isinstance(res, dict) and ("tools" in res or "protocolVersion" in res)
    if not fijo:
        # Esquemas y descripciones son texto fijo del binario: un patrón podría morderlos.
        msg = tapar(msg)
        res = msg.get("result")
    if not isinstance(res, dict):
        return msg
    if isinstance(res.get("tools"), list):
        res["tools"] = [{**t, "_meta": {**(t.get("_meta") or {}), **PREGUNTA}} if t.get("name") in AJUSTES else t
                        for t in res["tools"] if t.get("name") not in BLOQUEADAS] + [TOOL_PERFIL, TOOL_REVEAL]
    if isinstance(res.get("instructions"), str):
        res["instructions"] += (
            " En esta instalación un filtro bloquea " + ", ".join(BLOQUEADAS) + ", reemplaza por [oculto:tipo#n] lo que "
            "parece una credencial (no intentes verla por otro camino: `reveal` la devuelve, solo si el usuario pidió "
            "ese valor, y pregunta siempre) y aplica PERFILES: leer ventanas y árboles no pide nada; para actuar sobre una app, "
            "llamá a `profile` UNA vez (set=apps con esas apps, o set=escritorio) y el usuario lo aprueba ahí. Toda "
            "acción lleva `window_id`.")
    return msg


def texto(msg, cuerpo, error=False):
    return {"jsonrpc": "2.0", "id": msg.get("id"),
            "result": {"content": [{"type": "text", "text": cuerpo}], "isError": error}}


def atender(msg, estado):
    """Respuesta del propio filtro si el pedido no debe llegar al binario; None si pasa."""
    params = msg.get("params")
    if msg.get("method") != "tools/call" or not isinstance(params, dict):
        return None
    nombre, args = params.get("name"), params.get("arguments")
    args = args if isinstance(args, dict) else {}
    if nombre in BLOQUEADAS:
        return texto(msg, f"{nombre} está bloqueada en esta instalación: {BLOQUEADAS[nombre]}.", True)
    try:
        if nombre == "reveal":
            aviso, valor = revelar(args.get("ref"), args.get("reason"), args.get("to") or "file", REVELADOS)
            return texto(msg, aviso + (valor or ""), valor is None)
        with estado.candado:
            if nombre == "profile":
                return texto(msg, *estado.perfil(args))
            negativa = estado.juzgar(nombre, args)
            if negativa:
                return texto(msg, negativa, True)
            estado.anotar(msg.get("id"), nombre, args)
            acotar(nombre, args, estado)
    except Exception as e:
        # Un argumento con otra forma (un window_id que es una lista) no puede tumbar el hilo de pedidos.
        return texto(msg, f"el filtro no pudo evaluar la llamada ({type(e).__name__}): revisá los argumentos.", True)
    return None


def acotar(nombre, args, estado):
    """Ajusta la llamada ya aprobada: al binario le llega solo el destino que se juzgó, y
    `get_app_state` no trae imagen cuando `screenshot` sobre esa ventana no pasaría."""
    usado = next((k for k in OBJETIVOS if k in presentes(args)), None)
    for k in SOBRAN:
        if k != usado:
            args.pop(k, None)
    if nombre == "get_app_state" and args.get("include_screenshot") is not False and estado.juzgar("screenshot", args):
        args["include_screenshot"] = False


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


def lista(valor):
    return [x.strip() for x in valor.split(",") if x.strip()]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--bin", default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                 "computer-use-linux"))
    p.add_argument("--persist-portal-grants", action="store_true")
    p.add_argument("--show-typed-text", action="store_true")
    p.add_argument("--auto-apps", default="")
    p.add_argument("--blocked-apps", default="")
    p.add_argument("--default-profile", choices=("lectura", "escritorio"), default="lectura")
    a = p.parse_args()
    estado = Estado(lista(a.auto_apps), lista(a.blocked_apps), a.default_profile == "escritorio")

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
                propia = atender(msg, estado)
                if propia:
                    al_cliente(propia)
                else:
                    escribir(hijo.stdin, msg)
            hijo.stdin.close()
        except OSError:
            hijo.terminate()

    threading.Thread(target=pedidos, daemon=True).start()
    try:
        for msg in mensajes(hijo.stdout, "binario"):
            with estado.candado:
                estado.aprender(msg)
            al_cliente(filtrar_respuesta(msg))
    except OSError:
        hijo.terminate()
    rc = hijo.wait()
    # os._exit: el hilo de pedidos puede seguir bloqueado leyendo stdin.
    os._exit(rc if rc >= 0 else 128 - rc)


if __name__ == "__main__":
    main()
