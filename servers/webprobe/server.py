#!/usr/bin/env python3
"""MCP server para diagnóstico de landings vía Playwright.

A diferencia de ssh/redis (conexión nueva por llamada), aquí el browser es caro
y stateful, así que se mantiene un singleton module-level vivo entre llamadas.
El ciclo de vida es invisible para el agente (Capa 1: _ensure_page arranca-o-reutiliza),
con control explícito (Capa 2: open/switch/close tab + close_browser) y una red de
seguridad automática (Capa 3: _reaper_loop cierra tabs/browser idle y purga artefactos).
"""

import argparse
import asyncio
import base64
import glob
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import time

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp import types
from playwright.async_api import async_playwright

try:
    from playwright.async_api import TimeoutError as PWTimeout, Error as PWError
except Exception:  # pragma: no cover
    PWTimeout = PWError = Exception

parser = argparse.ArgumentParser()
parser.add_argument("--name", default=None)
parser.add_argument("--browser", default="chromium", choices=["chromium", "firefox", "webkit", "chrome"])
parser.add_argument("--headless", dest="headless", action="store_true", default=True)
parser.add_argument("--headed", dest="headless", action="store_false")
parser.add_argument("--allow-headed", dest="allow_headed", action="store_true", default=True)
parser.add_argument("--forbid-headed", dest="allow_headed", action="store_false")
# primitivas de interacción (click/fill/type/press/evaluate). Default ON (como allow_headed);
# --forbid-interact deja la instancia en modo solo-medición (estilo allow_flush de redis).
parser.add_argument("--allow-interact", dest="allow_interact", action="store_true", default=True)
parser.add_argument("--forbid-interact", dest="allow_interact", action="store_false")
parser.add_argument("--base-url", default=None)
parser.add_argument("--persistent-profile", default=None)
parser.add_argument("--viewport-w", type=int, default=1440)
parser.add_argument("--viewport-h", type=int, default=900)
parser.add_argument("--dpr", type=float, default=1.0)
# device por defecto de las tabs nuevas (nombre de preset Playwright, ej. "iPhone 15 Pro").
# Default None = desktop (viewport-w/h + dpr). El agente lo pisa por tab con `device` en goto/open_tab.
parser.add_argument("--device", default=None)
# clase de dispositivo por defecto (capacidad: CPU/red/cores/RAM). "desktop" = sin throttling.
parser.add_argument("--device-class", dest="device_class", default="desktop")
# gpu tier por defecto: auto (lo que decida el browser) | hardware (forzar GPU real) | software (SwiftShader)
parser.add_argument("--gpu-tier", dest="gpu_tier", default="auto",
                    choices=["auto", "hardware", "software"])
parser.add_argument("--reduced-motion", default=None, choices=["reduce", "no-preference"])
parser.add_argument("--nav-timeout-ms", type=int, default=15000)
# ciclo de vida / multi-tab
parser.add_argument("--max-tabs", type=int, default=8)
parser.add_argument("--tab-idle-timeout", type=int, default=600)       # seg; 0 = off
parser.add_argument("--browser-idle-timeout", type=int, default=1800)  # seg; 0 = off
parser.add_argument("--reaper-interval", type=int, default=30)
# artefactos
parser.add_argument("--artifact-dir", default=None)
parser.add_argument("--artifact-ttl", type=int, default=3600)          # seg; 0 = off
parser.add_argument("--max-artifacts", type=int, default=50)
args, _ = parser.parse_known_args()

SERVER_LABEL = args.name or "webprobe"
# Bump en cada cambio de comportamiento. El agente lo ve en status() para saber si el
# proceso MCP está stale (un MCP es de vida larga; editar server.py NO recarga el proceso
# vivo — hay que reiniciar Claude Code / recargar la ventana de VSCode).
WEBPROBE_VERSION = "0.5.8"
app = Server(f"webprobe-{SERVER_LABEL}")


# ──────────────────────────────────────────────────────────────────────────
# Estado singleton + helpers de ciclo de vida
# ──────────────────────────────────────────────────────────────────────────
_VALID_ENGINES = ("chromium", "firefox", "webkit", "chrome")
# `chrome` = el Google Chrome del sistema (channel="chrome"). Habla CDP como chromium, así que todo lo
# que es "chromium-only" (throttling, trazas, gpu_info, frame_stats) vale para los dos. La diferencia
# que importa: en headless, Playwright abre chromium como *headless shell*, que no captura cámara ni
# micrófono del equipo; chrome headless sí.
_CHROMIUM_FAMILY = ("chromium", "chrome")
_DEVICE_DESKTOP = "desktop"   # device_key del context sin emulación (viewport-w/h + dpr del CLI)

# ── Clases de dispositivo: emulan la CAPACIDAD, no la forma ────────────────
# `device` (viewport/dpr/UA/touch) responde "¿se ve bien en un celu?".
# `device_class` responde "¿se SIENTE bien en un celu?" — que es otra pregunta y otro eje.
# Un celular de gama baja no es un desktop con la ventana chica: tiene ~4-6x menos CPU
# por core, red con latencia alta, pocos cores y poca RAM. Sin esto, medir FPS con un
# viewport de 360px sobre un desktop da siempre verde y el jank recién aparece en prod.
# cpu = multiplicador de ralentización del renderer (CDP Emulation.setCPUThrottlingRate).
_DEVICE_CLASSES = {
    "desktop":  {"cpu": 1,   "net": "none",    "cores": None, "mem": None,
                 "about": "sin throttling (comportamiento histórico del MCP)"},
    "flagship": {"cpu": 1.5, "net": "wifi",    "cores": 8,    "mem": 8,
                 "about": "iPhone reciente / Android tope de gama"},
    "mid":      {"cpu": 4,   "net": "fast_4g", "cores": 8,    "mem": 4,
                 "about": "Android gama media (el 4x que usa el CPU throttling de DevTools)"},
    "low_end":  {"cpu": 6,   "net": "slow_4g", "cores": 4,    "mem": 2,
                 "about": "Android gama baja / entrada — el escenario donde aparece el stutter"},
}
_DEFAULT_CLASS = "desktop"
if args.device_class not in _DEVICE_CLASSES:
    parser.error(f"--device-class inválida: '{args.device_class}'. Opciones: {', '.join(_DEVICE_CLASSES)}")

# Perfiles de red con los valores canónicos de Chrome DevTools (ThrottlingPresets):
# bytes/seg y latencia en ms. Los factores 0.9/0.8 son el overhead que DevTools ya descuenta.
_NET_PROFILES = {
    "none":    None,
    "wifi":    {"download": 30 * 1024 * 1024 / 8, "upload": 15 * 1024 * 1024 / 8, "latency": 2},
    "fast_4g": {"download": 9 * 1024 * 1024 / 8 * 0.9, "upload": 1.5 * 1024 * 1024 / 8 * 0.9,
                "latency": 60 * 2.75},
    "slow_4g": {"download": 1.6 * 1024 * 1024 / 8 * 0.9, "upload": 750 * 1024 / 8 * 0.9,
                "latency": 150 * 3.75},
    "slow_3g": {"download": 500 * 1024 / 8 * 0.8, "upload": 500 * 1024 / 8 * 0.8,
                "latency": 400 * 5},
    "offline": {"offline": True},
}


class _State:
    pw = None                # un solo Playwright driver, compartido por los 3 engines
    # engines vivos EN PARALELO: engine -> {"browser": Browser, "contexts": {device_key: BrowserContext},
    # "ctx_kwargs": {device_key: dict}, "storage_state": dict|None}.
    # El BROWSER es caro → uno por engine. El CONTEXT es barato y es donde viven user_agent /
    # is_mobile / has_touch / device_scale_factor (NO se pueden cambiar en caliente sobre una page)
    # → uno por device_key, así desktop y mobile del mismo engine conviven vivos en paralelo.
    # Cada tab recuerda su (engine, device). ctx_kwargs guarda con qué se creó cada context para
    # poder recrearlo idéntico tras un relaunch (set_mode/crash) sin re-resolver el device.
    # storage_state es POR engine (las cookies de chromium no son las de firefox) y lo comparten
    # todos sus devices → logueás en desktop y el context mobile nace autenticado.
    # Las entradas persisten aunque se apague el browser (guardan storage_state + ctx_kwargs).
    engines: dict = {}
    tabs: dict = {}          # tab_id -> {"page", "label", "last_used", "engine", "device",
                             #            "klass": device_class, "cdp": CDPSession|None}
    active = None            # tab_id activo (global, cualquier engine)
    last_activity = 0.0      # time.monotonic() del último tool call
    # gpu_tier es flag de LAUNCH (como headless) → cambiarlo relanza el browser.
    gpu_tier_current = args.gpu_tier
    gpu_renderer = None      # string real reportado por el driver (cache; None = sin medir aún)
    bench_index = None       # índice de CPU del host (cache de calibrate())
    headless_current = args.headless
    reduced_motion_current = args.reduced_motion   # None | "reduce" | "no-preference" (override runtime)
    tab_counter = 0
    artifact_counter = 0
    default_engine = args.browser if args.browser in _VALID_ENGINES else "chromium"  # engine de una tab sin `browser` explícito
    default_device = args.device   # device de una tab sin `device` explícito (None = desktop)
    default_class = args.device_class   # device_class de una tab sin `device_class` explícito


_state = _State()
_lock = asyncio.Lock()


def _norm_engine(name) -> str:
    e = name or _state.default_engine
    return e if e in _VALID_ENGINES else _state.default_engine


def _engine_entry(engine: str) -> dict:
    """Devuelve (creando si falta) la entrada del engine. La entrada persiste el storage_state
    y los ctx_kwargs aunque browser/contexts estén apagados."""
    e = _state.engines.get(engine)
    if e is None:
        e = {"browser": None, "contexts": {}, "ctx_kwargs": {}, "storage_state": None}
        _state.engines[engine] = e
    return e


def _active_engine() -> str:
    """Engine de la tab activa, o el default si no hay tab activa."""
    info = _state.tabs.get(_state.active) if _state.active else None
    return info["engine"] if info else _state.default_engine


def _active_device() -> str:
    """device_key de la tab activa, o desktop si no hay tab activa."""
    info = _state.tabs.get(_state.active) if _state.active else None
    return info["device"] if info else _DEVICE_DESKTOP


# ──────────────────────────────────────────────────────────────────────────
# device_class: emulación de CAPACIDAD (CPU/red/cores/RAM) — chromium-only (CDP)
# ──────────────────────────────────────────────────────────────────────────
def _tab_of(page) -> str:
    """tab_id de una page (los tools reciben la page ya resuelta, no el id)."""
    for tid, info in _state.tabs.items():
        if info.get("page") is page:
            return tid
    return _state.active


def _tab_class(tab_id: str) -> str:
    info = _state.tabs.get(tab_id) or {}
    return info.get("klass") or _DEFAULT_CLASS


def _norm_class(name) -> str:
    k = (name or _DEFAULT_CLASS).strip().lower()
    if k not in _DEVICE_CLASSES:
        raise RuntimeError(f"device_class desconocida: '{name}'. Opciones: "
                           f"{', '.join(_DEVICE_CLASSES)}.")
    return k


async def _cdp_of(page):
    """Sesión CDP persistente de la tab (una por tab, reutilizada). None fuera de chromium.
    Persistente a propósito: los overrides de Emulation viven mientras la sesión esté attachada,
    así que abrir/cerrar por llamada los perdería."""
    tid = _tab_of(page)
    info = _state.tabs.get(tid)
    if info is None:
        return None
    cdp = info.get("cdp")
    if cdp is not None:
        return cdp
    if info.get("engine") not in _CHROMIUM_FAMILY:
        return None
    try:
        cdp = await page.context.new_cdp_session(page)
    except Exception:
        return None
    info["cdp"] = cdp
    return cdp


async def _apply_class_to_page(page, klass: str) -> list:
    """Aplica (o levanta) el throttling de una device_class sobre una page. Devuelve avisos.
    Idempotente: 'desktop' resetea todo a 1x / sin throttle de red."""
    prof = _DEVICE_CLASSES[klass]
    notes = []
    cdp = await _cdp_of(page)
    if cdp is None:
        tid = _tab_of(page)
        eng = (_state.tabs.get(tid) or {}).get("engine", "?")
        if klass != _DEFAULT_CLASS:
            notes.append(
                f"device_class='{klass}' NO se aplicó: el throttling de CPU/red va por CDP y "
                f"'{eng}' no lo expone (solo chromium/chrome). El viewport/UA del device sí emulan, "
                f"pero la CAPACIDAD es la de tu desktop — los FPS de esta tab no representan un celu.")
        return notes

    # CPU: ralentiza la ejecución del renderer (JS, style, layout, paint). NO toca la GPU
    # (para eso está gpu_tier): una página que jankea por blur/WebGL puede dar 60fps a 6x.
    try:
        await cdp.send("Emulation.setCPUThrottlingRate", {"rate": float(prof["cpu"])})
    except Exception as e:
        notes.append(f"CPU throttling falló: {e}")

    # Red
    net = _NET_PROFILES.get(prof["net"])
    try:
        if net is None:
            await cdp.send("Network.emulateNetworkConditions",
                           {"offline": False, "latency": 0, "downloadThroughput": -1,
                            "uploadThroughput": -1})
        elif net.get("offline"):
            await cdp.send("Network.emulateNetworkConditions",
                           {"offline": True, "latency": 0, "downloadThroughput": 0,
                            "uploadThroughput": 0})
        else:
            await cdp.send("Network.emulateNetworkConditions", {
                "offline": False, "latency": net["latency"],
                "downloadThroughput": net["download"], "uploadThroughput": net["upload"]})
    except Exception as e:
        notes.append(f"network throttling falló: {e}")

    # hardwareConcurrency: muchas libs (el scheduler de React entre ellas) ramifican por este
    # número. Un desktop reporta 24 y la página elige el camino caro que el celu no aguanta.
    try:
        if prof["cores"]:
            await cdp.send("Emulation.setHardwareConcurrencyOverride",
                           {"hardwareConcurrency": int(prof["cores"])})
        else:
            await cdp.send("Emulation.setHardwareConcurrencyOverride",
                           {"hardwareConcurrency": os.cpu_count() or 8})
    except Exception:
        notes.append("hardwareConcurrency no soportado por este Chrome (ignorado)")

    # deviceMemory no tiene comando CDP → init script. Aplica desde la PRÓXIMA navegación
    # (el documento vivo ya leyó navigator.deviceMemory).
    try:
        mem = prof["mem"]
        js = (f"Object.defineProperty(navigator,'deviceMemory',{{get:()=>{mem},configurable:true}});"
              if mem else "")
        if js:
            await cdp.send("Page.addScriptToEvaluateOnNewDocument", {"source": js})
    except Exception:
        pass
    return notes


async def _set_tab_class(page, klass: str) -> list:
    """Fija la device_class de la tab de `page` y la aplica. Pegajosa: sobrevive navegaciones."""
    klass = _norm_class(klass)
    tid = _tab_of(page)
    if tid in _state.tabs:
        _state.tabs[tid]["klass"] = klass
    return await _apply_class_to_page(page, klass)


async def _reapply_class(page):
    """Re-aplica el throttling tras navegar. Necesario: una navegación cross-origin puede
    cambiar el proceso del renderer (site isolation) y llevarse los overrides puestos."""
    tid = _tab_of(page)
    klass = _tab_class(tid)
    if klass == _DEFAULT_CLASS:
        return
    try:
        await _apply_class_to_page(page, klass)
    except Exception:
        pass


def _class_tag(page) -> str:
    """Etiqueta de contexto para los reportes de medición. Sin esto, un 'smooth' de desktop y
    uno de low_end se leen idénticos y se comparan números que no son comparables."""
    tid = _tab_of(page)
    klass = _tab_class(tid)
    prof = _DEVICE_CLASSES[klass]
    dev = (_state.tabs.get(tid) or {}).get("device", _DEVICE_DESKTOP)
    bits = [f"class={klass}"]
    if prof["cpu"] != 1:
        bits.append(f"cpu={prof['cpu']}x")
    if prof["net"] != "none":
        bits.append(prof["net"])
    if dev != _DEVICE_DESKTOP:
        bits.append(f"device={dev}")
    if _state.gpu_renderer:
        bits.append(f"gpu={_gpu_short(_state.gpu_renderer)}")
    return "[" + " · ".join(bits) + "]"


def _gpu_short(renderer: str) -> str:
    r = (renderer or "").lower()
    if "swiftshader" in r or "llvmpipe" in r or "software" in r:
        return "software"
    for tag in ("nvidia", "amd", "radeon", "intel", "apple", "mali", "adreno"):
        if tag in r:
            return tag
    return "hardware" if "hardware" in r else "hw?"


def _resolve_url(url: str) -> str:
    if url and "://" not in url and args.base_url:
        return args.base_url.rstrip("/") + "/" + url.lstrip("/")
    return url


def _norm_url(u: str) -> str:
    """Normaliza para comparar pedido vs final: sin fragment, sin trailing slash."""
    u = (u or "").split("#", 1)[0]
    return u[:-1] if u.endswith("/") and "://" in u and not u.endswith("://") else u


async def _settle_redirect(page, requested: str, poll_ms: int = 400):
    """Ventana corta para captar un redirect client-side (guard de auth en un SPA) que ocurre
    DESPUÉS del load. Early-exit apenas la URL deja de coincidir con la pedida → solo el caso
    sin-redirect paga poll_ms completos."""
    try:
        await page.wait_for_url(lambda u: _norm_url(u) != _norm_url(requested), timeout=poll_ms)
    except Exception:
        pass


def _redirect_warn(requested: str, final: str) -> str:
    """Aviso si la URL final ≠ la pedida (redirect HTTP o guard client-side del SPA)."""
    if _norm_url(requested) != _norm_url(final):
        return f"\n⚠ redirected_to: pediste {requested} pero quedaste en {final} (¿guard de auth / redirect del SPA?)"
    return ""


def _artifact_dir() -> str:
    d = args.artifact_dir or os.path.expanduser(f"~/.cache/webprobe/{SERVER_LABEL}")
    os.makedirs(d, exist_ok=True)
    return d


def _new_tab_id() -> str:
    _state.tab_counter += 1
    return f"t{_state.tab_counter}"


def _browser_alive(engine: str) -> bool:
    e = _state.engines.get(engine)
    return bool(e is not None and e["browser"] is not None and e["browser"].is_connected())


def _ctx_alive(engine: str, device: str) -> bool:
    e = _state.engines.get(engine)
    return bool(_browser_alive(engine) and e["contexts"].get(device) is not None)


def _engine_alive(engine: str) -> bool:
    """Browser vivo CON al menos un context (un browser sin contexts no sirve para nada)."""
    e = _state.engines.get(engine)
    return bool(_browser_alive(engine) and e["contexts"])


def _any_alive() -> bool:
    return any(_engine_alive(e) for e in _state.engines)


# ──────────────────────────────────────────────────────────────────────────
# Emulación de dispositivo (device_key → ctx_kwargs)
# ──────────────────────────────────────────────────────────────────────────
def _base_ctx_kwargs() -> dict:
    """El context 'desktop': lo que se venía usando siempre (viewport + dpr del CLI)."""
    return {
        "viewport": {"width": args.viewport_w, "height": args.viewport_h},
        "device_scale_factor": args.dpr,
    }


def _match_preset(name: str, catalog: dict):
    """Preset de Playwright por nombre, tolerante a mayúsculas ('iphone 15 pro' → 'iPhone 15 Pro')."""
    if name in catalog:
        return name
    low = name.strip().lower()
    for k in catalog:
        if k.lower() == low:
            return k
    return None


def _preset_suggestions(name: str, catalog: dict, n: int = 6) -> str:
    """Nombres parecidos, para que un typo no obligue a un list_devices completo."""
    toks = [t for t in re.split(r"[\s_-]+", name.strip().lower()) if t]
    hits = [k for k in catalog if any(t in k.lower() for t in toks)]
    return ", ".join(f"'{h}'" for h in hits[:n])


async def _ensure_driver_locked():
    """Arranca el driver de Playwright (no un browser). Necesario para leer pw.devices.
    Llamar bajo _lock."""
    if _state.pw is None:
        _state.pw = await async_playwright().start()


async def _resolve_device_locked(spec, engine: str):
    """spec → (device_key, ctx_kwargs, notes). `spec` puede ser:
      - None                         → el default de la instancia (--device), o desktop
      - "desktop"                    → sin emulación
      - "iPhone 15 Pro"              → preset de Playwright (los mismos del device toolbar de DevTools)
      - {"preset": "Pixel 7", ...}   → preset + overrides puntuales
      - {"viewport": {"w":360,"h":800}, "is_mobile": true, ...}   → device 100% custom
    El device_key indexa el context: mismo key ⇒ mismo context reutilizado. Llamar bajo _lock."""
    await _ensure_driver_locked()
    catalog = _state.pw.devices

    if spec is None:
        spec = _state.default_device
    if spec is None or (isinstance(spec, str) and spec.strip().lower() in ("", _DEVICE_DESKTOP)):
        return _DEVICE_DESKTOP, _base_ctx_kwargs(), []

    if isinstance(spec, str):
        preset_name, ov = spec, {}
    elif isinstance(spec, dict):
        preset_name, ov = spec.get("preset"), spec
    else:
        raise RuntimeError("device: pasá un nombre de preset (string) o un objeto "
                           "{preset, viewport, dpr, user_agent, is_mobile, has_touch}.")

    notes = []
    desc = {}
    label = "custom"
    if preset_name:
        hit = _match_preset(preset_name, catalog)
        if hit is None:
            sug = _preset_suggestions(preset_name, catalog)
            extra = f" ¿Quisiste decir {sug}?" if sug else ""
            raise RuntimeError(f"device desconocido: '{preset_name}'.{extra} "
                               f"Usá list_devices para ver los {len(catalog)} presets.")
        # default_browser_type es metadata del catálogo (qué engine emula mejor a ese device),
        # no un kwarg de new_context → fuera.
        desc = {k: v for k, v in catalog[hit].items() if k != "default_browser_type"}
        label = hit
        want = catalog[hit].get("default_browser_type")
        if want and want != ("chromium" if engine in _CHROMIUM_FAMILY else engine):
            notes.append(f"'{hit}' emula {want}; lo estás corriendo sobre {engine} "
                         f"(el UA dice {want} pero el motor es {engine}) — para fidelidad real usá browser='{want}'")

    ctx = {**_base_ctx_kwargs(), **desc}

    # overrides puntuales sobre el preset (o sobre desktop si no hubo preset)
    if "viewport" in ov and ov["viewport"] is not None:
        v = ov["viewport"]
        if not isinstance(v, dict):
            raise RuntimeError("device.viewport: pasá {\"w\": <px>, \"h\": <px>}")
        w, h = v.get("w", v.get("width")), v.get("h", v.get("height"))
        if w is None or h is None:
            raise RuntimeError("device.viewport: faltan 'w'/'h'")
        ctx["viewport"] = {"width": int(w), "height": int(h)}
    if ov.get("dpr") is not None:
        ctx["device_scale_factor"] = float(ov["dpr"])
    if ov.get("user_agent") is not None:
        ctx["user_agent"] = str(ov["user_agent"])
    if ov.get("is_mobile") is not None:
        ctx["is_mobile"] = bool(ov["is_mobile"])
    if ov.get("has_touch") is not None:
        ctx["has_touch"] = bool(ov["has_touch"])

    if not preset_name and ctx == _base_ctx_kwargs():
        raise RuntimeError("device: el objeto no cambia nada. Pasá 'preset' y/o algún override "
                           "(viewport, dpr, user_agent, is_mobile, has_touch).")

    # firefox no implementa is_mobile (meta viewport + touch events): Playwright lanza al crear el
    # context. Degradar con aviso en vez de romper — el resto (viewport/UA/dpr) sí emula.
    if engine == "firefox" and ctx.get("is_mobile"):
        ctx.pop("is_mobile", None)
        notes.append("firefox no soporta is_mobile (ignorado: sin meta-viewport ni touch events). "
                     "Para mobile de verdad usá browser='webkit' (iOS) o 'chromium' (Android)")

    key = label
    if _canon(ctx) != _canon({**_base_ctx_kwargs(), **desc}):
        key = f"{label}~{_short_hash(ctx)}"   # preset pisado / custom puro → key propio
    elif not preset_name:
        key = f"custom~{_short_hash(ctx)}"
    return key, ctx, notes


def _canon(d: dict) -> str:
    return json.dumps(d, sort_keys=True, separators=(",", ":"), default=str)


def _short_hash(d: dict) -> str:
    return hashlib.sha1(_canon(d).encode()).hexdigest()[:6]


async def _capture_storage_engine_locked(engine: str):
    """Snapshot del storage_state (cookies+localStorage) de un engine, para restaurarlo si sus
    contexts se recrean. Con varios devices vivos hay N contexts: gana el más 'rico'
    (más cookies+origins) — si logueaste en el context mobile y el desktop está vacío, queremos
    el de mobile, y nunca que un context recién nacido pise una sesión buena. Tragar errores:
    si un context ya murió (crash), conservamos el último snapshot bueno. Llamar bajo _lock."""
    e = _state.engines.get(engine)
    if e is None or not e["contexts"]:
        return
    best, best_score = None, -1
    for ctx in list(e["contexts"].values()):
        try:
            st = await ctx.storage_state()
        except Exception:
            continue
        score = len(st.get("cookies", [])) + len(st.get("origins", []))
        if score > best_score:
            best, best_score = st, score
    if best is not None and (best_score > 0 or e["storage_state"] is None):
        e["storage_state"] = best


async def _session_storage_report_locked(engine: str = None) -> list:
    """Qué sessionStorage se pierde al cerrar un motor. storage_state guarda cookies y localStorage,
    no sessionStorage: una sesión que vive ahí (muchos SPA guardan el token así) no vuelve tras un
    relanzamiento. Llamar bajo _lock, ANTES del teardown."""
    lost = []
    for tid, info in list(_state.tabs.items()):
        if engine and info["engine"] != engine:
            continue
        try:
            n = await asyncio.wait_for(info["page"].evaluate(
                "() => { try { return sessionStorage.length } catch (e) { return 0 } }"), 2)
        except Exception:
            continue
        if n:
            lost.append(f"⚠ {tid} perdió su sessionStorage ({n} claves de {info['page'].url}): "
                        f"si la sesión vivía ahí, hay que volver a entrar")
    return lost


async def _teardown_context_locked(engine: str, device: str):
    """Cierra UN context (un device) de un engine y descarta sus tabs. El browser sigue vivo para
    los demás devices. Conserva sus ctx_kwargs → se puede recrear idéntico. Llamar bajo _lock."""
    e = _state.engines.get(engine)
    if e is None:
        return
    # last-chance: si el login vivía en ESTE context, preservarlo antes de cerrarlo.
    await _capture_storage_engine_locked(engine)
    ctx = e["contexts"].pop(device, None)
    if ctx is not None:
        try:
            await ctx.close()
        except Exception:
            pass
    for tid in [t for t, i in _state.tabs.items() if i["engine"] == engine and i["device"] == device]:
        _state.tabs.pop(tid, None)
    if _state.active not in _state.tabs:
        _state.active = next(iter(_state.tabs), None)


async def _teardown_engine_locked(engine: str):
    """Cierra el browser + TODOS los contexts de UN engine tragando errores; conserva su
    storage_state y sus ctx_kwargs, y descarta sus tabs. La entrada del engine persiste
    (solo browser/contexts se vacían)."""
    e = _state.engines.get(engine)
    if e is None:
        return
    # last-chance: preservar la sesión de este engine antes de cerrar (idle/set_mode/close).
    await _capture_storage_engine_locked(engine)
    for ctx in list(e["contexts"].values()):
        try:
            await ctx.close()
        except Exception:
            pass
    e["contexts"] = {}
    try:
        if e["browser"] is not None and not args.persistent_profile:
            await e["browser"].close()
    except Exception:
        pass
    e["browser"] = None
    for tid in [t for t, info in _state.tabs.items() if info["engine"] == engine]:
        _state.tabs.pop(tid, None)
    if _state.active not in _state.tabs:
        _state.active = next(iter(_state.tabs), None)


async def _teardown_quiet_locked():
    """Cierra TODOS los engines + el driver, tragando errores. Conserva el storage_state de cada
    engine (en su entrada) para restaurar la sesión al relanzar. Llamar bajo _lock."""
    for engine in list(_state.engines.keys()):
        await _teardown_engine_locked(engine)
    try:
        if _state.pw is not None:
            await _state.pw.stop()
    except Exception:
        pass
    _state.pw = None
    _state.tabs = {}
    _state.active = None


def _gpu_flags(tier: str) -> list:
    """Flags de launch del backend gráfico. Es un eje INDEPENDIENTE de device_class: el CPU
    throttling de CDP ralentiza el renderer pero NO la GPU, así que una página que jankea por
    blur/backdrop-filter/WebGL puede dar 60fps a 6x de CPU y romperse igual en un celu.

    OJO: headless arranca por defecto SIN GPU real (rasteriza con SwiftShader por CPU). Eso
    significa que las mediciones históricas del MCP ya venían de un backend por software sin
    avisarlo. Pedir 'hardware' NO garantiza obtenerlo (depende de driver/display/permisos) →
    gpu_info reporta el renderer REAL y status lo muestra."""
    if tier == "software":
        # SwiftShader explícito: rasterización por CPU = proxy razonable de una GPU móvil pobre.
        return ["--use-gl=swiftshader", "--use-angle=swiftshader",
                "--disable-gpu-rasterization", "--disable-accelerated-2d-canvas"]
    if tier == "hardware":
        # GPU real en headless vía ANGLE sobre OpenGL. Medido en este equipo: da las 4 features
        # aceleradas (gpu_compositing/rasterization/webgl/webgl2) con WebGL funcionando.
        # NO usar --use-angle=vulkan: reporta las mismas 4 aceleradas pero el contexto WebGL no
        # se crea desde JS, así que cualquier página con canvas/three.js queda sin medir.
        return ["--use-gl=angle", "--use-angle=gl",
                "--ignore-gpu-blocklist", "--enable-gpu-rasterization"]
    return []


def _uses_profile(engine: str) -> bool:
    """persistent_profile (raro; default None) solo tiene sentido para UN engine en disco →
    se aplica al default_engine; los demás engines arrancan efímeros."""
    return bool(args.persistent_profile) and engine == _state.default_engine


async def _launch_browser_locked(engine: str):
    """Lanza el proceso del browser de un engine (sin contexts). Llamar bajo _lock."""
    await _ensure_driver_locked()
    entry = _engine_entry(engine)
    launcher = getattr(_state.pw, "chromium" if engine == "chrome" else engine)
    launch_kwargs = {"headless": _state.headless_current}
    if engine == "chrome":
        launch_kwargs["channel"] = "chrome"
    if engine == "firefox":
        # Firefox no trae OpenH264: lo baja él mismo de Cisco si se le deja actualizar los GMP, que
        # Playwright apaga. Lo dispara una tarea "de mejor esfuerzo" cuando el escritorio lleva 20 s
        # sin teclado ni ratón: con el dueño usando el equipo puede no llegar nunca. Sin el plugin la
        # oferta WebRTC anuncia H.264 pero no codifica un solo cuadro.
        launch_kwargs["firefox_user_prefs"] = {"media.gmp-manager.updateEnabled": True}
    if engine in _CHROMIUM_FAMILY:
        # flags anti-throttling: el render no se ralentiza en background → medición fiel.
        # (Es lo contrario a device_class: acá quitamos ruido del entorno, no simulamos un celu.)
        launch_kwargs["args"] = [
            "--disable-backgrounding-occluded-windows",
            "--disable-renderer-backgrounding",
            "--disable-background-timer-throttling",
        ] + _gpu_flags(_state.gpu_tier_current)
    try:
        if _uses_profile(engine):
            ctx_kwargs = dict(entry["ctx_kwargs"].get(_DEVICE_DESKTOP) or _base_ctx_kwargs())
            if _state.reduced_motion_current:
                ctx_kwargs["reduced_motion"] = _state.reduced_motion_current
            ctx = await launcher.launch_persistent_context(
                args.persistent_profile, **launch_kwargs, **ctx_kwargs
            )
            entry["browser"] = ctx.browser
            entry["contexts"][_DEVICE_DESKTOP] = ctx
            entry["ctx_kwargs"][_DEVICE_DESKTOP] = _base_ctx_kwargs()
            ctx.set_default_navigation_timeout(args.nav_timeout_ms)
            # un persistent_profile suele traer una page inicial: adoptarla como tab.
            for pg in (ctx.pages or []):
                tid = _new_tab_id()
                _state.tabs[tid] = {"page": pg, "label": "", "last_used": time.monotonic(),
                                    "engine": engine, "device": _DEVICE_DESKTOP}
                if _state.active is None:
                    _state.active = tid
        else:
            entry["browser"] = await launcher.launch(**launch_kwargs)
    except Exception as e:
        # caso típico de webkit/firefox recién instalados: faltan libs del SO. Mensaje corto y
        # accionable en vez de la caja ASCII gigante de Playwright.
        msg = str(e)
        if "missing dependencies" in msg or "install-deps" in msg:
            raise RuntimeError(
                f"el navegador '{engine}' está descargado pero le faltan librerías del SO. "
                f"Instalalas una vez (sudo) con: playwright install-deps {engine}"
            ) from None
        raise


async def _ensure_context_locked(engine: str, device: str = _DEVICE_DESKTOP, ctx_extra: dict = None) -> str:
    """Arranca el browser del engine (si falta) y el context de ese device (si falta). Los engines
    conviven (un solo driver pw los lanza a todos) y dentro de cada uno conviven los devices.
    `ctx_extra` = kwargs del device ya resueltos; si es None se toman los guardados de un context
    previo con ese mismo key (caso relaunch). Devuelve el engine normalizado. Llamar bajo _lock."""
    engine = _norm_engine(engine)
    if _ctx_alive(engine, device):
        return engine
    if not _browser_alive(engine):
        # entry previo no-vivo (crash/teardown): limpia sus tabs muertas y captura su sesión antes
        # de relanzar el mismo motor (storage_state preservado en la entrada). No-op en 1er arranque.
        if engine in _state.engines:
            await _teardown_engine_locked(engine)
        await _launch_browser_locked(engine)
        if _ctx_alive(engine, device):   # el persistent_profile ya dejó su context creado
            return engine

    entry = _engine_entry(engine)
    if _uses_profile(engine) and device != _DEVICE_DESKTOP:
        raise RuntimeError(
            f"--persistent-profile no soporta emulación de dispositivo en '{engine}': el profile "
            f"abre un único context fijo y user_agent/is_mobile/has_touch se fijan al crearlo. "
            f"Probá el device en otro browser (ej. browser='webkit'), o registrá la instancia "
            f"sin --persistent-profile."
        )
    if ctx_extra is None:
        ctx_extra = entry["ctx_kwargs"].get(device) or _base_ctx_kwargs()
    ctx_kwargs = dict(ctx_extra)
    if _state.reduced_motion_current:
        ctx_kwargs["reduced_motion"] = _state.reduced_motion_current
    # restaura la sesión (cookies+localStorage) de ESTE engine si había snapshot → evita re-login
    # tras un relaunch por idle/crash/set_mode, y estrena los devices nuevos ya autenticados.
    # (persistent_profile ya persiste en disco.)
    if entry["storage_state"] is not None:
        ctx_kwargs["storage_state"] = entry["storage_state"]

    ctx = await entry["browser"].new_context(**ctx_kwargs)
    ctx.set_default_navigation_timeout(args.nav_timeout_ms)
    entry["contexts"][device] = ctx
    entry["ctx_kwargs"][device] = dict(ctx_extra)
    return engine


# ──────────────────────────────────────────────────────────────────────────
# Medios de una pestaña: cámara y micrófono falsos, reales, ausentes o negados
# ──────────────────────────────────────────────────────────────────────────
# Lo falso va por init script de la PAGE, no por flags del browser: los flags
# (--use-fake-device-for-media-stream) son de todo el proceso y no dejarían convivir una tab con la
# cámara real y otra con la falsa. El script corre antes que la página en cada documento, así que
# sobrevive a las recargas, y le pregunta la config a Python por un binding en cada llamada: cambiarla
# con set_media no exige recargar. Lo real va en un context propio con el permiso concedido, para que
# ninguna otra pestaña llegue a la cámara del dueño sin haberla pedido.
_MEDIA_MODES = ("none", "fake", "real", "denied")
_MEDIA_KINDS = {"camera": "video", "microphone": "audio"}
_MEDIA_PERMS = {"camera": "camera", "microphone": "microphone"}
_MEDIA_BINDING = "__webprobe_media"
_MEDIA_FILE_MAX = 64 * 1024 * 1024
_media_file_cache = {}   # ruta -> (mtime, mime, base64)

_JS_MEDIA_SHIM = r"""
(() => {
  const g = globalThis;
  if (g.__webprobeMedia) return;
  const nav = g.navigator;
  const st = g.__webprobeMedia = {gum_calls: 0, last_constraints: null, frames: 0, errors: [],
                                  live: [], polyfilled: false};
  const call = (...a) => g.__webprobe_media(...a);
  const cfg = async () => (st.cfg = await call('config'));
  let md = nav.mediaDevices;
  if (!md) {
    // un browser real esconde mediaDevices fuera de un contexto seguro: ahí no se inventa.
    if (!g.isSecureContext) return;
    md = new EventTarget();
    Object.defineProperty(nav, 'mediaDevices', {value: md, configurable: true});
    st.polyfilled = true;
  }
  const nativeGum = md.getUserMedia ? md.getUserMedia.bind(md) : null;
  const nativeEnum = md.enumerateDevices ? md.enumerateDevices.bind(md) : async () => [];
  const FAKE = {
    videoinput: {deviceId: 'webprobe-fake-camera', groupId: 'webprobe-fake', label: 'webprobe: cámara falsa'},
    audioinput: {deviceId: 'webprobe-fake-microphone', groupId: 'webprobe-fake', label: 'webprobe: micrófono falso'},
  };
  const fail = (name, msg) => { st.errors.push(name + ': ' + msg); return new g.DOMException(msg, name); };
  const num = (c, k, d) => {
    const v = c && typeof c === 'object' ? c[k] : undefined;
    if (typeof v === 'number') return v;
    if (v && typeof v === 'object') return v.exact ?? v.ideal ?? v.max ?? v.min ?? d;
    return d;
  };
  const info = (kind, dev) => {
    const proto = (kind === 'audiooutput' ? g.MediaDeviceInfo : (g.InputDeviceInfo || g.MediaDeviceInfo)) || Object;
    const o = Object.create(proto.prototype);
    const d = {deviceId: dev.deviceId, groupId: dev.groupId, kind, label: dev.label};
    for (const k in d) Object.defineProperty(o, k, {value: d[k], enumerable: true});
    o.toJSON = () => d;
    o.getCapabilities = () => ({deviceId: dev.deviceId, groupId: dev.groupId});
    return o;
  };
  const b64ToBuf = (b64) => { const s = g.atob(b64); const u = new Uint8Array(s.length);
    for (let i = 0; i < s.length; i++) u[i] = s.charCodeAt(i); return u.buffer; };

  const track = (tr, kind, cleanup) => {
    const dev = FAKE[kind];
    Object.defineProperty(tr, 'label', {value: dev.label, configurable: true});
    const gs = tr.getSettings.bind(tr);
    tr.getSettings = () => ({...gs(), deviceId: dev.deviceId, groupId: dev.groupId});
    const stop = tr.stop.bind(tr);
    tr.stop = () => { stop(); const i = st.live.indexOf(tr); if (i >= 0) st.live.splice(i, 1); cleanup && cleanup(); };
    tr.__webprobeKind = kind;
    st.live.push(tr);
    return tr;
  };

  let canvas = null, c2d = null, timer = null, vid = null, vidUrl = null, vidKey = null;
  const draw = () => {
    const W = canvas.width, H = canvas.height, t = Date.now();
    st.frames++;
    if (vid && vid.readyState >= 2) { c2d.drawImage(vid, 0, 0, W, H); return; }
    const hue = (t / 20) % 360;
    const fill = c2d.createLinearGradient(0, 0, W, H);
    fill.addColorStop(0, `hsl(${hue}, 70%, 45%)`);
    fill.addColorStop(1, `hsl(${(hue + 120) % 360}, 70%, 25%)`);
    c2d.fillStyle = fill; c2d.fillRect(0, 0, W, H);
    c2d.fillStyle = 'rgba(255,255,255,0.85)';
    c2d.fillRect(((t / 4) % (W + 200)) - 100, H - H / 6, W / 12, H / 12);
    c2d.textAlign = 'center';
    c2d.font = `bold ${Math.round(H / 6)}px monospace`;
    c2d.fillText(new Date(t).toISOString().slice(11, 23), W / 2, H / 2);
    c2d.font = `${Math.round(H / 15)}px sans-serif`;
    c2d.fillText(`webprobe · cuadro ${st.frames}`, W / 2, H / 2 + H / 8);
  };
  const ensureCanvas = async (w, h, fps, c) => {
    if (!canvas) { canvas = g.document.createElement('canvas'); c2d = canvas.getContext('2d'); }
    if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
    if (vid && c.video_file !== vidKey) {
      vid.pause(); g.URL.revokeObjectURL(vidUrl); vid = null; vidUrl = null; vidKey = null;
    }
    if (c.video_file && !vid) {
      const f = await call('file', 'camera');
      vidKey = c.video_file;
      vidUrl = g.URL.createObjectURL(new g.Blob([b64ToBuf(f.data)], {type: f.mime}));
      vid = g.document.createElement('video');
      vid.muted = true; vid.loop = true; vid.playsInline = true; vid.src = vidUrl;
      try { await vid.play(); } catch (e) { st.errors.push('video_file: ' + e); }
    }
    draw();
    // un intervalo y no requestAnimationFrame: sigue dibujando con la pestaña de fondo.
    if (!timer) timer = g.setInterval(draw, Math.max(10, 1000 / fps));
  };
  const idleVideo = () => {
    if (st.live.some(t => t.__webprobeKind === 'videoinput')) return;
    if (timer) { g.clearInterval(timer); timer = null; }
  };
  const fakeVideo = async (cons, c) => {
    const w = num(cons, 'width', 1280), h = num(cons, 'height', 720), fps = num(cons, 'frameRate', 30);
    await ensureCanvas(w, h, fps, c);
    return track(canvas.captureStream(fps).getVideoTracks()[0], 'videoinput', idleVideo);
  };

  let actx = null, abuf = null, abufKey = null;
  const fakeAudio = async (c) => {
    if (!actx) actx = new (g.AudioContext || g.webkitAudioContext)();
    if (actx.state !== 'running') { try { await actx.resume(); } catch (e) {} }
    const dst = actx.createMediaStreamDestination();
    let src;
    if (c.audio_file) {
      if (!abuf || abufKey !== c.audio_file) {
        const f = await call('file', 'microphone');
        abuf = await actx.decodeAudioData(b64ToBuf(f.data));
        abufKey = c.audio_file;
      }
      src = actx.createBufferSource(); src.buffer = abuf; src.loop = true; src.connect(dst);
    } else {
      src = actx.createOscillator(); src.frequency.value = 440;
      const gain = actx.createGain(); gain.gain.value = 0.2; src.connect(gain); gain.connect(dst);
    }
    src.start();
    return track(dst.stream.getAudioTracks()[0], 'audioinput', () => { try { src.stop(); } catch (e) {} });
  };

  md.getUserMedia = async (cons) => {
    st.gum_calls++;
    try { st.last_constraints = JSON.parse(JSON.stringify(cons ?? null)); } catch (e) {}
    if (!cons || (!cons.video && !cons.audio)) {
      if (nativeGum) return nativeGum(cons);
      throw new TypeError("getUserMedia: hay que pedir 'audio' o 'video'");
    }
    const c = await cfg();
    const want = [];
    if (cons.video) want.push(['video', 'camera']);
    if (cons.audio) want.push(['audio', 'microphone']);
    // como el browser: un tipo pedido que falla tumba la llamada entera.
    for (const [, key] of want) if (c[key] === 'denied') throw fail('NotAllowedError', 'Permission denied');
    for (const [, key] of want) if (c[key] === 'none') throw fail('NotFoundError', 'Requested device not found');
    const real = {};
    for (const [k, key] of want) if (c[key] === 'real') real[k] = cons[k];
    const tracks = [];
    try {
      if (Object.keys(real).length) {
        if (!nativeGum) throw fail('NotSupportedError', 'este motor no tiene getUserMedia nativo');
        try { tracks.push(...(await nativeGum(real)).getTracks()); }
        catch (e) { st.errors.push('real: ' + e.name + ': ' + e.message); throw e; }
      }
      if (cons.video && c.camera === 'fake') tracks.push(await fakeVideo(cons.video, c));
      if (cons.audio && c.microphone === 'fake') tracks.push(await fakeAudio(c));
    } catch (e) { tracks.forEach(t => t.stop()); throw e; }
    return new g.MediaStream(tracks);
  };

  md.enumerateDevices = async () => {
    const c = await cfg();
    let nat = [];
    try { nat = await nativeEnum(); } catch (e) {}
    const out = [];
    for (const [kind, key] of [['videoinput', 'camera'], ['audioinput', 'microphone']]) {
      const m = c[key];
      if (m === 'real') out.push(...nat.filter(d => d.kind === kind));
      else if (m === 'fake') out.push(info(kind, FAKE[kind]));
      // sin permiso el browser lista el dispositivo, pero sin id ni nombre.
      else if (m === 'denied') out.push(info(kind, {deviceId: '', groupId: '', label: ''}));
    }
    out.push(...nat.filter(d => d.kind === 'audiooutput'));
    return out;
  };

  const perms = nav.permissions;
  if (perms && perms.query) {
    const query = perms.query.bind(perms);
    perms.query = async (desc) => {
      const name = desc && desc.name;
      if (name !== 'camera' && name !== 'microphone') return query(desc);
      const m = (await cfg())[name];
      if (m === 'real') return query(desc);
      const ps = new EventTarget();
      const state = m === 'fake' ? 'granted' : m === 'denied' ? 'denied' : 'prompt';
      Object.defineProperties(ps, {state: {value: state, enumerable: true}, name: {value: name, enumerable: true},
                                   onchange: {value: null, writable: true}});
      return ps;
    };
  }

  // set_media: una pista falsa de un tipo que dejó de ser 'fake' termina, como al retirar el permiso.
  st.apply = (c) => {
    st.cfg = c;
    let ended = 0;
    for (const tr of [...st.live]) {
      const key = tr.__webprobeKind === 'videoinput' ? 'camera' : 'microphone';
      if (c[key] !== 'fake') { tr.stop(); tr.dispatchEvent(new Event('ended')); ended++; }
    }
    return ended;
  };
})();
"""


def _media_mime(path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    return {".mp4": "video/mp4", ".m4v": "video/mp4", ".webm": "video/webm", ".ogv": "video/ogg",
            ".mov": "video/quicktime", ".wav": "audio/wav", ".mp3": "audio/mpeg", ".ogg": "audio/ogg",
            ".oga": "audio/ogg", ".opus": "audio/ogg", ".flac": "audio/flac", ".m4a": "audio/mp4",
            ".aac": "audio/aac"}.get(ext, "application/octet-stream")


def _norm_media(spec):
    """spec → dict canónico {camera, microphone, video_file, audio_file}, o None sin medios.
    Un string es atajo para los dos tipos ('fake' = cámara y micrófono falsos). Lo que no se nombra
    queda en 'none': la página ve que no hay ese dispositivo (NotFoundError)."""
    if spec is None:
        return None
    if isinstance(spec, str):
        spec = {"camera": spec, "microphone": spec}
    if not isinstance(spec, dict):
        raise RuntimeError("media: pasá {camera, microphone, video_file?, audio_file?} o un modo "
                           f"para los dos ({'|'.join(_MEDIA_MODES)}).")
    out = {}
    for key in _MEDIA_KINDS:
        mode = str(spec.get(key) or "none").strip().lower()
        if mode not in _MEDIA_MODES:
            raise RuntimeError(f"media.{key}='{mode}' no existe. Opciones: {', '.join(_MEDIA_MODES)}.")
        out[key] = mode
    for fkey, key in (("video_file", "camera"), ("audio_file", "microphone")):
        path = spec.get(fkey)
        if not path:
            out[fkey] = None
            continue
        path = os.path.abspath(os.path.expanduser(str(path)))
        if not os.path.isfile(path):
            raise RuntimeError(f"media.{fkey}: no existe {path}")
        if os.path.getsize(path) > _MEDIA_FILE_MAX:
            raise RuntimeError(f"media.{fkey}: {path} pesa más de {_MEDIA_FILE_MAX // 2**20} MB; "
                               f"recortalo (viaja entero a la página).")
        if out[key] != "fake":
            raise RuntimeError(f"media.{fkey} solo sirve con {key}='fake' (está en '{out[key]}').")
        out[fkey] = path
    return out


def _media_real_kinds(media) -> list:
    return [k for k in _MEDIA_KINDS if media and media[k] == "real"]


def _media_tag(media) -> str:
    if not media:
        return "nativo"
    bits = [f"cam:{media['camera']}", f"mic:{media['microphone']}"]
    if media.get("video_file"):
        bits.append(f"video={os.path.basename(media['video_file'])}")
    if media.get("audio_file"):
        bits.append(f"audio={os.path.basename(media['audio_file'])}")
    return ",".join(bits)


def _media_check_real(engine: str, media) -> list:
    """Corta antes de abrir la tab si lo real no puede andar, y avisa lo que no la impide."""
    real = _media_real_kinds(media)
    if not real:
        return []
    if engine not in _CHROMIUM_FAMILY:
        raise RuntimeError(
            f"media real ({', '.join(real)}) no se puede en '{engine}': Playwright no le concede el "
            f"permiso por pestaña. Usá browser='chrome'. Lo falso sí anda en {engine}.")
    if engine == "chromium" and _state.headless_current:
        raise RuntimeError(
            "media real no anda en chromium headless: Playwright lo abre como *headless shell*, que "
            "no captura dispositivos (getUserMedia da NotSupportedError). Usá browser='chrome', que "
            "en headless sí captura, o pasá a headed con set_mode(headed=true).")
    notes = []
    if "camera" in real:
        cams = sorted(glob.glob("/dev/video*"))
        if not cams:
            notes.append("media real: el equipo no tiene /dev/video* — la página va a recibir NotFoundError.")
        elif not any(os.access(c, os.R_OK | os.W_OK) for c in cams):
            notes.append(f"media real: {', '.join(cams)} existen pero este usuario no puede abrirlos "
                         f"(grupo 'video' o ACL) — la página va a recibir NotReadableError.")
    return notes


def _media_file_payload(path: str) -> dict:
    mtime = os.path.getmtime(path)
    hit = _media_file_cache.get(path)
    if hit is None or hit[0] != mtime:
        with open(path, "rb") as fh:
            hit = (mtime, _media_mime(path), base64.b64encode(fh.read()).decode())
        _media_file_cache[path] = hit
    return {"mime": hit[1], "data": hit[2]}


def _media_public(media) -> dict:
    """Lo que ve la página: los modos y una llave por archivo (nombre@mtime) para notar si cambió."""
    def key(path):
        return f"{os.path.basename(path)}@{os.path.getmtime(path):.0f}" if path else None
    return {"camera": media["camera"], "microphone": media["microphone"],
            "video_file": key(media.get("video_file")), "audio_file": key(media.get("audio_file"))}


async def _install_media(page, tab_id: str):
    """Binding + init script de medios en una page. El binding busca la tab en cada llamada, así que
    un set_media posterior se ve sin reinstalar nada."""
    def _media_of(source_page):
        for info in _state.tabs.values():
            if info.get("page") is source_page:
                return info.get("media")
        return None

    async def _binding(source, op, arg=None):
        media = _media_of(source.get("page") if isinstance(source, dict) else getattr(source, "page", None))
        if media is None:
            media = (_state.tabs.get(tab_id) or {}).get("media") or _norm_media("none")
        if op == "config":
            return _media_public(media)
        if op == "file":
            path = media.get("video_file" if arg == "camera" else "audio_file")
            if not path:
                raise RuntimeError(f"la tab no tiene archivo para {arg}")
            return _media_file_payload(path)
        raise RuntimeError(f"op desconocida: {op}")

    await page.expose_binding(_MEDIA_BINDING, _binding)
    await page.add_init_script(_JS_MEDIA_SHIM)


async def _new_tab_locked(engine: str = None, device: str = _DEVICE_DESKTOP, label: str = None,
                          klass: str = None, media: dict = None) -> str:
    engine = _norm_engine(engine)
    page = await _state.engines[engine]["contexts"][device].new_page()
    # el context ya nace con reduced_motion del estado runtime; pero si se cambió en
    # caliente (sin relanzar browser), el context conserva el valor viejo → reaplicar por page.
    if _state.reduced_motion_current:
        try:
            await page.emulate_media(reduced_motion=_state.reduced_motion_current)
        except Exception:
            pass
    tid = _new_tab_id()
    _state.tabs[tid] = {"page": page, "label": label or "", "last_used": time.monotonic(),
                        "engine": engine, "device": device,
                        "klass": _norm_class(klass or _state.default_class), "cdp": None,
                        "media": media}
    _state.active = tid
    if media:
        await _install_media(page, tid)
    return tid


async def _safe_close_page(tab_id: str):
    info = _state.tabs.pop(tab_id, None)
    if info is not None:
        cdp = info.get("cdp")
        if cdp is not None:
            try:
                await cdp.detach()
            except Exception:
                pass
        try:
            await info["page"].close()
        except Exception:
            pass
    if _state.active == tab_id:
        _state.active = next(iter(_state.tabs), None)


async def _ensure_page(tab: str = None, browser: str = None, device=None, notes_out: list = None,
                       device_class=None):
    """Capa 1: garantiza una page viva (arranca/reutiliza/reconstruye). Invisible al agente.
    `tab` apunta a una pestaña concreta (su engine y device ya están fijos). `browser`/`device`
    eligen el par (engine, device) cuando se crea/reutiliza una tab sin `tab` explícito: reusa la
    activa si coincide el par, si no la tab más reciente de ese par, si no abre una nueva — así
    chromium-desktop y webkit-iPhone conviven sin pisarse. Sin `browser` ni `device` se usa la tab
    activa tal cual. `notes_out` recibe los avisos de la resolución del device (ej. engine que no
    matchea el preset)."""
    want_class = _norm_class(device_class) if device_class is not None else None
    async with _lock:
        if tab and tab in _state.tabs:
            tab_id = tab
            info = _state.tabs[tab_id]
            await _ensure_context_locked(info["engine"], info["device"])
            if want_class:
                info["klass"] = want_class
        elif (browser or device is not None or want_class is not None
                or ((_state.default_device or _state.default_class != _DEFAULT_CLASS)
                    and not _state.tabs)):
            engine = _norm_engine(browser or _active_engine())
            dev, ctx_extra, notes = await _resolve_device_locked(device, engine)
            if notes_out is not None:
                notes_out.extend(notes)
            await _ensure_context_locked(engine, dev, ctx_extra)
            # la device_class también particiona: una tab low_end y una desktop del mismo device
            # conviven, para poder comparar el MISMO layout con y sin throttling sin perder ninguna.
            klass = want_class or _norm_class(_state.default_class)
            tab_id = None
            if (_state.active in _state.tabs
                    and _state.tabs[_state.active]["engine"] == engine
                    and _state.tabs[_state.active]["device"] == dev
                    and _tab_class(_state.active) == klass):
                tab_id = _state.active
            else:
                same = [(t, i["last_used"]) for t, i in _state.tabs.items()
                        if i["engine"] == engine and i["device"] == dev and _tab_class(t) == klass]
                if same:
                    tab_id = max(same, key=lambda x: x[1])[0]
            if tab_id is None:
                tab_id = await _new_tab_locked(engine, dev, klass=klass)
        else:
            tab_id = _state.active
            if not tab_id or tab_id not in _state.tabs:
                dev, ctx_extra, _ = await _resolve_device_locked(None, _state.default_engine)
                engine = await _ensure_context_locked(_state.default_engine, dev, ctx_extra)
                tab_id = await _new_tab_locked(engine, dev)
        page = _state.tabs[tab_id]["page"]
        _state.active = tab_id
        _state.tabs[tab_id]["last_used"] = time.monotonic()
        _state.last_activity = time.monotonic()
    # liveness real fuera del lock (no bloquea el reaper si la page cuelga)
    try:
        await page.evaluate("1")
    except Exception:
        async with _lock:
            info = _state.tabs.get(tab_id, {})
            engine = info.get("engine", _state.default_engine)
            dev = info.get("device", _DEVICE_DESKTOP)
            klass = info.get("klass")
            media = info.get("media")
            await _safe_close_page(tab_id)
            engine = await _ensure_context_locked(engine, dev)
            tab_id = await _new_tab_locked(engine, dev, klass=klass, media=media)
            page = _state.tabs[tab_id]["page"]
            _state.active = tab_id
            _state.last_activity = time.monotonic()
    # throttling fuera del lock: la sesión CDP es una ida y vuelta al browser y no debe
    # alargar la sección crítica. `class_applied` evita re-enviar los overrides en cada tool.
    info = _state.tabs.get(tab_id) or {}
    if info.get("class_applied") != info.get("klass"):
        try:
            notes = await _apply_class_to_page(page, _tab_class(tab_id))
            info["class_applied"] = info.get("klass")
            if notes_out is not None:
                notes_out.extend(notes)
        except Exception:
            pass
    return page


# motores de selector de Playwright que NO son CSS puro (no los entiende querySelectorAll).
_NON_CSS_PREFIX = re.compile(r"^\s*(text|role|xpath|css|id|data-testid|alt|title|placeholder)\s*=")
_NON_CSS_PSEUDOS = (":has-text(", ":text(", ":text-is(", ":text-matches(",
                    ":visible", ":nth-match(", ":right-of(", ":left-of(", ":near(", ">>")


def _looks_non_css(sel: str) -> bool:
    """¿El selector usa un motor de Playwright (text=/role=/:has-text(...)) que el JS
    inyectado no puede pasar a querySelectorAll? Sirve para fallar con mensaje claro."""
    if not sel:
        return False
    if _NON_CSS_PREFIX.match(sel):
        return True
    return any(p in sel for p in _NON_CSS_PSEUDOS)


async def _handle(page, selector: str, nth: int = 0, timeout: int = 4000):
    """Resuelve un selector a un ElementHandle (nth). Soporta CSS, `text=...`,
    `role=button[name=...]`, `:has-text(...)` — vía Playwright locator, no querySelector."""
    try:
        return await page.locator(selector).nth(nth).element_handle(timeout=timeout)
    except Exception:
        return None


# ──────────────────────────────────────────────────────────────────────────
# Capa 3: reaper (tabs idle, browser idle, artefactos viejos)
# ──────────────────────────────────────────────────────────────────────────
async def _reaper_loop():
    interval = max(5, args.reaper_interval)
    while True:
        await asyncio.sleep(interval)
        try:
            await _reap_once()
        except Exception:
            pass


async def _reap_once():
    now = time.monotonic()
    async with _lock:
        # snapshot fresco (≤reaper-interval viejo) por engine para sobrevivir a un crash que no
        # alcanza a disparar el last-chance capture del teardown. No-op si el engine no vive.
        for engine in list(_state.engines.keys()):
            await _capture_storage_engine_locked(engine)
        if args.tab_idle_timeout > 0 and _state.tabs:
            for tab_id in list(_state.tabs.keys()):
                if tab_id == _state.active:
                    continue  # la activa vive hasta el browser-idle
                if now - _state.tabs[tab_id]["last_used"] > args.tab_idle_timeout:
                    await _safe_close_page(tab_id)
        # un context (device) sin tabs ya no se usa → cerrarlo libera su RAM; y un browser que se
        # queda sin contexts, también. Conservan storage_state + ctx_kwargs para reconstruirse
        # idénticos y sin re-login cuando el agente vuelva a pedir ese navegador/device.
        for engine in list(_state.engines.keys()):
            if not _browser_alive(engine):
                continue
            for dev in list(_state.engines[engine]["contexts"].keys()):
                if not any(i["engine"] == engine and i["device"] == dev for i in _state.tabs.values()):
                    await _teardown_context_locked(engine, dev)
            if not _state.engines[engine]["contexts"]:
                await _teardown_engine_locked(engine)
        if (
            args.browser_idle_timeout > 0
            and _any_alive()
            and (now - _state.last_activity) > args.browser_idle_timeout
        ):
            await _teardown_quiet_locked()
    _reap_artifacts()


def _reap_artifacts():
    d = args.artifact_dir or os.path.expanduser(f"~/.cache/webprobe/{SERVER_LABEL}")
    if not os.path.isdir(d):
        return
    now = time.time()
    try:
        files = [os.path.join(d, f) for f in os.listdir(d)]
        files = [f for f in files if os.path.isfile(f)]
    except Exception:
        return
    if args.artifact_ttl > 0:
        for f in files:
            try:
                if now - os.path.getmtime(f) > args.artifact_ttl:
                    os.remove(f)
            except Exception:
                pass
    try:
        files = [os.path.join(d, f) for f in os.listdir(d)]
        files = [f for f in files if os.path.isfile(f)]
        if len(files) > args.max_artifacts:
            files.sort(key=os.path.getmtime)
            for f in files[: len(files) - args.max_artifacts]:
                try:
                    os.remove(f)
                except Exception:
                    pass
    except Exception:
        pass


# ──────────────────────────────────────────────────────────────────────────
# JS inyectado (mide y reduce server-side; nunca vuelca DOM crudo)
# ──────────────────────────────────────────────────────────────────────────
# Heurística compartida: ¿el nodo lo gestiona Motion/Framer (anima transform inline)?
_JS_IS_MOTION = r"""
  const isMotion = (el) => {
    if (el.getAttribute && el.getAttribute('data-projection-id') !== null) return true;
    if (el.style && el.style.transform) return true;
    const wc = getComputedStyle(el).willChange || '';
    if (wc.indexOf('transform') !== -1) return true;
    try {
      const anims = el.getAnimations ? el.getAnimations() : [];
      for (const a of anims) {
        const kf = (a.effect && a.effect.getKeyframes) ? a.effect.getKeyframes() : [];
        if (kf.some((k) => k.transform !== undefined)) return true;
      }
    } catch (e) {}
    return false;
  };
"""

_JS_CSS_PATH = r"""
  const cssPath = (el) => {
    if (el.id) return '#' + CSS.escape(el.id);
    const cls = (el.className && typeof el.className === 'string')
      ? '.' + el.className.trim().split(/\s+/).slice(0, 2).map(CSS.escape).join('.') : '';
    return el.tagName.toLowerCase() + cls;
  };
"""

_JS_INSPECT_BUTTONS = r"""
(args) => {
  const root = document.querySelector(args.scope) || document.body;
  const sel = 'button, a[role="button"], [role="button"], input[type="submit"], input[type="button"]';
  const allEls = Array.from(root.querySelectorAll(sel));
""" + _JS_CSS_PATH + _JS_IS_MOTION + r"""
  const sigMap = new Map();
  const offenders = [];
  const buttons = [];
  let warns = 0;
  allEls.forEach((el, i) => {
    const r = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    const tp = cs.transitionProperty;
    const props = tp.split(',').map((s) => s.trim());
    const durs = cs.transitionDuration.split(',').map((s) => s.trim());
    const hasDur = durs.some((d) => parseFloat(d) > 0);   // 'all 0s' (default del browser) NO cuenta
    const transitionsAll = props.indexOf('all') !== -1;
    const transitionsTransform = transitionsAll || props.indexOf('transform') !== -1;
    let transition;
    if (!hasDur) transition = 'none';
    else if (transitionsAll) transition = `all ${cs.transitionDuration} ${cs.transitionTimingFunction}`;
    else transition = `${tp} ${cs.transitionDuration}`;
    const motion = isMotion(el);
    const o = {
      i,
      txt: (el.innerText || el.value || '').trim().slice(0, 40),
      sel: cssPath(el),
      vis: r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none',
      box: [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)],
      disabled: el.disabled === true || el.getAttribute('aria-disabled') === 'true',
      cursor: cs.cursor,
      transition,
      willChange: cs.willChange,
    };
    if (motion) o.motion = true;
    if (motion && transitionsTransform && hasDur) {
      o.warn = 'motion+transition:transform (Motion anima transform; el CSS no debe transicionarlo)';
      o.severity = 'high';
    } else if (transitionsAll && hasDur) {
      o.warn = 'transition:all';
      o.severity = 'high';
    }
    if (o.warn) { warns++; if (offenders.length < (args.offenders_limit || 20)) offenders.push(o); }  // cap: las firmas ya dan el conteo total
    if (args.include_all) buttons.push(o);
    // firma = agrupa botones idénticos para no devolver clones
    const sig = transition + '|' + o.willChange + '|' + (motion ? 'm' : '') + '|' + o.cursor + '|' + (o.disabled ? 'd' : '');
    if (!sigMap.has(sig)) sigMap.set(sig, { count: 0, transition, willChange: o.willChange, motion, cursor: o.cursor, disabled: o.disabled, sample: o.sel });
    sigMap.get(sig).count++;
  });
  const signatures = Array.from(sigMap.values()).sort((a, b) => b.count - a.count);
  const out = { total: allEls.length, warns, signatures, offenders, offenders_truncated: warns > offenders.length };
  if (args.include_all) out.buttons = buttons.slice(0, args.limit || 200);
  return out;
}
"""

_JS_QUERY = r"""
(args) => {
  let all;
  try { all = Array.from(document.querySelectorAll(args.selector)); }
  catch (e) { return null; }
  const els = all.slice(0, args.limit);
  const cssPath = (el) => {
    if (el.id) return '#' + CSS.escape(el.id);
    const cls = (el.className && typeof el.className === 'string')
      ? '.' + el.className.trim().split(/\s+/).slice(0, 2).map(CSS.escape).join('.') : '';
    return el.tagName.toLowerCase() + cls;
  };
  const items = els.map((el) => {
    const r = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    const out = {};
    for (const f of args.fields) {
      if (f === 'tag') out.tag = el.tagName.toLowerCase();
      else if (f === 'txt') out.txt = (el.innerText || el.value || '').trim().slice(0, 60);
      else if (f === 'vis') out.vis = r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none';
      else if (f === 'box') out.box = [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)];
      else if (f === 'classes') out.classes = (typeof el.className === 'string' ? el.className : '').trim().slice(0, 240);
      else if (f === 'sel') out.sel = cssPath(el);
      else if (f === 'href') out.href = el.getAttribute('href');
    }
    return out;
  });
  return { total: all.length, returned: items.length, truncated: all.length > items.length, items };
}
"""

_JS_OUTER_HTML = r"""
(el, args) => {
  const s = el.outerHTML;
  return s.length > args.max_len ? s.slice(0, args.max_len) + ' …[+' + (s.length - args.max_len) + ' chars]' : s;
}
"""

# Reporte del elemento que una acción REALMENTE tocó: box + tag de apertura + (si en su
# centro gana el hit-test otro nodo) quién lo tapa. Cierra la clase de "falso ok" — la acción
# reporta ok pero el valor/click cayó en otro elemento (input homónimo, botón detrás de un modal).
_JS_TOUCH_REPORT = r"""
(el) => {
  const r = el.getBoundingClientRect();
  const box = [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)];
  const gt = el.outerHTML.indexOf('>');
  let tag = gt !== -1 ? el.outerHTML.slice(0, gt + 1) : '<' + el.tagName.toLowerCase() + '>';
  if (tag.length > 180) tag = tag.slice(0, 180) + '…>';
  const out = { box: box, tag: tag };
  const cx = r.x + r.width / 2, cy = r.y + r.height / 2;
  if (r.width > 0 && r.height > 0) {
    const top = document.elementFromPoint(cx, cy);
    if (top && top !== el && !el.contains(top) && !top.contains(el)) {
      const desc = (n) => {
        if (!n || !n.tagName) return '?';
        if (n.id) return '#' + CSS.escape(n.id);
        const s = n.tagName.toLowerCase();
        const cls = (n.className && typeof n.className === 'string')
          ? n.className.trim().split(/\s+/).filter(Boolean).slice(0, 2).map(CSS.escape).join('.') : '';
        if (cls) return s + '.' + cls;
        for (const a of ['data-testid', 'role', 'aria-label', 'name']) {
          const v = n.getAttribute && n.getAttribute(a);
          if (v) return s + '[' + a + '="' + v.slice(0, 24) + '"]';
        }
        let p = n.parentElement, hops = 0;   // overlay sin id/clase: ancla al ancestro útil más cercano
        while (p && hops < 4) {
          if (p.id) return '#' + CSS.escape(p.id) + ' > ' + s;
          const pc = (p.className && typeof p.className === 'string')
            ? p.className.trim().split(/\s+/).filter(Boolean)[0] : '';
          if (pc) return p.tagName.toLowerCase() + '.' + CSS.escape(pc) + ' > ' + s;
          p = p.parentElement; hops++;
        }
        return s;
      };
      out.covered_by = desc(top);
    }
  }
  return out;
}
"""

# Extrae los mismos fields que _JS_QUERY pero para UN elemento ya resuelto — usado cuando
# query resuelve por el motor de Playwright (text=/role=/:has-text que querySelectorAll rechaza).
_JS_QUERY_ONE = r"""
(el, fields) => {
  const r = el.getBoundingClientRect();
  const cs = getComputedStyle(el);
  const cssPath = (n) => {
    if (n.id) return '#' + CSS.escape(n.id);
    const cls = (n.className && typeof n.className === 'string')
      ? '.' + n.className.trim().split(/\s+/).slice(0, 2).map(CSS.escape).join('.') : '';
    return n.tagName.toLowerCase() + cls;
  };
  const out = {};
  for (const f of fields) {
    if (f === 'tag') out.tag = el.tagName.toLowerCase();
    else if (f === 'txt') out.txt = (el.innerText || el.value || '').trim().slice(0, 60);
    else if (f === 'vis') out.vis = r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none';
    else if (f === 'box') out.box = [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)];
    else if (f === 'classes') out.classes = (typeof el.className === 'string' ? el.className : '').trim().slice(0, 240);
    else if (f === 'sel') out.sel = cssPath(el);
    else if (f === 'href') out.href = el.getAttribute('href');
  }
  return out;
}
"""

_JS_AUDIT_MOTION = r"""
(args) => {
  const root = document.querySelector(args.scope) || document.body;
  const all = Array.from(root.querySelectorAll('*'));
""" + _JS_CSS_PATH + _JS_IS_MOTION + r"""
  const offenders = [];
  for (const el of all) {
    if (!isMotion(el)) continue;
    const cs = getComputedStyle(el);
    const props = cs.transitionProperty.split(',').map((s) => s.trim());
    const durs = cs.transitionDuration.split(',').map((s) => s.trim());
    const hasDur = durs.some((d) => parseFloat(d) > 0);   // 'all 0s' default NO es ofensor
    const isAll = props.indexOf('all') !== -1;
    const isTf = props.indexOf('transform') !== -1;
    if ((isAll || isTf) && hasDur) {
      offenders.push({ sel: cssPath(el), kind: isAll ? 'all' : 'transform',
        transition: `${cs.transitionProperty} ${cs.transitionDuration}` });
      if (offenders.length >= args.limit) break;
    }
  }
  return { scanned: all.length, offenders };
}
"""

_JS_INTERACTION_ANIM = r"""
(trigger, args) => new Promise((resolve) => {
  const start = performance.now();
  const samples = [];
  // si el selector resolvió a un hijo (ej. <span> dentro del <button>), anclar al
  // ancestro clickable/motion: es quien recibe whileHover/onClick (no el span interno).
  const clickable = trigger.closest('button, a, [role="button"], [data-projection-id]') || trigger;
  const qTarget = () => {
    // descendiente relativo al trigger ya resuelto: sigue automáticamente a trigger_nth,
    // sin nth global desalineado (el caso común de transform propagado padre→hijo).
    if (args.target_within_trigger) {
      try { return clickable.querySelectorAll(args.target_within_trigger)[args.target_nth || 0] || null; }
      catch (e) { return null; }
    }
    if (!args.target_selector) return clickable;   // sin target → mide el ancestro clickable (hover sobre sí mismo)
    try { return document.querySelectorAll(args.target_selector)[args.target_nth || 0] || null; }
    catch (e) { return null; }                   // selector no-CSS en target → tratado como "no encontrado"
  };
  let target = qTarget();
  let stableSince = null, last = null;
  const STABLE_MS = 120;
  // transform completo: translateX, translateY, scale (no solo Y).
  const parseTf = (cs) => {
    const tr = cs.transform;
    if (!tr || tr === 'none') return { tx: 0, ty: 0, sc: 1 };
    const m = tr.match(/matrix3?d?\(([^)]+)\)/);
    if (!m) return { tx: 0, ty: 0, sc: 1 };
    const p = m[1].split(',').map(parseFloat);
    if (p.length === 6) return { tx: p[4], ty: p[5], sc: Math.hypot(p[0], p[1]) };
    return { tx: p[12], ty: p[13], sc: Math.hypot(p[0], p[1], p[2]) };
  };
  if (args.event === 'hover') {
    // Motion/Framer whileHover escucha PointerEvent y filtra pointerType==='mouse';
    // un MouseEvent no tiene pointerType y lo ignora → hay que disparar PointerEvent.
    const pe = (t, b) => clickable.dispatchEvent(new PointerEvent(t, { bubbles: b, pointerType: 'mouse', isPrimary: true }));
    pe('pointerover', true); pe('pointerenter', false);
    clickable.dispatchEvent(new MouseEvent('mouseover', { bubbles: true }));
    clickable.dispatchEvent(new MouseEvent('mouseenter', { bubbles: false }));
  } else {
    clickable.click();
  }
  const finish = (now) => {
    if (!samples.length) { resolve({ missing: 'target', waited_ms: Math.round(now - start) }); return; }
    const f = samples[samples.length - 1];
    const opFinal = f.op;
    const rect = target.getBoundingClientRect();
    const size = Math.max(rect.width, rect.height) || 1;   // para normalizar scale a px visuales
    // per-eje: delta, final y overshoot (% sobre el step). Solo ejes que se movieron.
    const defs = [
      { axis: 'translateX', key: 'tx', thr: 2, norm: 1 },
      { axis: 'translateY', key: 'ty', thr: 2, norm: 1 },
      { axis: 'scale', key: 'sc', thr: 0.01, norm: size },
    ];
    const axes = [];
    for (const d of defs) {
      const vals = samples.map((s) => s[d.key]);
      const mx = Math.max(...vals), mn = Math.min(...vals);
      const delta = mx - mn;
      if (delta < d.thr) continue;
      const finalV = f[d.key], initV = samples[0][d.key];
      const dir = Math.sign(finalV - initV) || 1;
      const peak = dir >= 0 ? mx : mn;
      const overAbs = Math.max(0, dir >= 0 ? peak - finalV : finalV - peak);
      const step = Math.abs(finalV - initV);
      axes.push({
        axis: d.axis, delta: +delta.toFixed(2), final: +finalV.toFixed(2),
        overshoot_abs: +overAbs.toFixed(2),
        overshoot_pct: step > 0.001 ? +(100 * overAbs / step).toFixed(1) : 0,
        eff: delta * d.norm,
      });
    }
    axes.sort((a, b) => b.eff - a.eff);   // dominante visual primero (scale normalizado por tamaño)
    // settle full (opacity+transform) y settle solo-opacity (para comparar con ADRs basados en opacity)
    let settle = 0, opSettle = 0;
    for (let i = samples.length - 1; i > 0; i--) {
      const s = samples[i];
      if (Math.abs(s.op - opFinal) > 0.01 || Math.abs(s.tx - f.tx) > 1 || Math.abs(s.ty - f.ty) > 1 || Math.abs(s.sc - f.sc) > 0.005) { settle = s.t; break; }
    }
    for (let i = samples.length - 1; i > 0; i--) {
      if (Math.abs(samples[i].op - opFinal) > 0.01) { opSettle = samples[i].t; break; }
    }
    // limpiar el estado hover sintético (disparamos enter sin leave) para no contaminar
    // la próxima medición del mismo/relacionado elemento; reset:'none' lo conserva.
    if (args.event === 'hover' && args.reset !== 'none') {
      clickable.dispatchEvent(new PointerEvent('pointerout', { bubbles: true, pointerType: 'mouse' }));
      clickable.dispatchEvent(new PointerEvent('pointerleave', { bubbles: false, pointerType: 'mouse' }));
      clickable.dispatchEvent(new MouseEvent('mouseout', { bubbles: true }));
      clickable.dispatchEvent(new MouseEvent('mouseleave', { bubbles: false }));
    }
    resolve({
      settle_ms: Math.round(settle),
      opacity_settle_ms: Math.round(opSettle),
      opacity_final: +opFinal.toFixed(3),
      opacity_reached_1: opFinal >= 0.99,
      axes: axes.map(({ eff, ...rest }) => rest),
      max_overshoot_pct: axes.reduce((mx, a) => Math.max(mx, a.overshoot_pct), 0),
      samples: samples.length,
    });
  };
  const tick = (now) => {
    if (!target) target = qTarget();
    if (target) {
      const cs = getComputedStyle(target);
      const tf = parseTf(cs);
      const cur = { t: now - start, op: parseFloat(cs.opacity), tx: tf.tx, ty: tf.ty, sc: tf.sc };
      samples.push(cur);
      if (last && Math.abs(cur.op - last.op) < 0.005 && Math.abs(cur.tx - last.tx) < 0.5
          && Math.abs(cur.ty - last.ty) < 0.5 && Math.abs(cur.sc - last.sc) < 0.003) {
        if (stableSince === null) stableSince = now;
      } else {
        stableSince = null;
      }
      last = cur;
      if (stableSince !== null && now - stableSince >= STABLE_MS) return finish(now);
    }
    if (now - start < args.timeout_ms) requestAnimationFrame(tick);
    else return finish(now);
  };
  requestAnimationFrame(tick);
});
"""

_JS_COMPUTED_STYLE = r"""
(el, args) => {
  const cs = getComputedStyle(el);
  const out = {};
  for (const p of args.props) out[p] = cs.getPropertyValue(p) || cs[p] || '';
  return out;
}
"""

_JS_MEASURE_FPS = r"""
(args) => new Promise((resolve) => {
  const frames = [];
  let last = performance.now();
  const start = last;
  let rafId;
  if (args.action === 'scroll') {
    const steps = 30, dist = args.scroll_px / steps;
    let n = 0;
    const drive = () => { if (n++ < steps) { window.scrollBy(0, dist); requestAnimationFrame(drive); } };
    requestAnimationFrame(drive);
  } else if (args.action === 'hover' && args.selector) {
    const el = document.querySelector(args.selector);
    if (el) for (const t of ['pointerover', 'pointerenter', 'mouseover', 'mouseenter'])
      el.dispatchEvent(new MouseEvent(t, { bubbles: true }));
  }
  const loop = (t) => {
    frames.push(t - last); last = t;
    if (t - start < args.duration_ms) rafId = requestAnimationFrame(loop);
    else {
      cancelAnimationFrame(rafId);
      const durs = frames.slice(1);
      const n = durs.length || 1;
      const elapsed = (last - start) / 1000;
      const sorted = [...durs].sort((a, b) => a - b);
      const p95 = sorted[Math.min(n - 1, Math.floor(n * 0.95))] || 0;
      resolve({
        avg_fps: +(durs.length / (elapsed || 1)).toFixed(1),
        total: durs.length,
        dropped: durs.filter((d) => d > 1000 / 55).length,
        jank: durs.filter((d) => d > 50).length,
        worst_ms: +Math.max(0, ...durs).toFixed(1),
        p95_ms: +p95.toFixed(1),
      });
    }
  };
  requestAnimationFrame(loop);
});
"""

_JS_ARM_CLICK_LATENCY = r"""
(el) => {
  window.__wp_lat = null;
  const onClick = (e) => {
    el.removeEventListener('click', onClick, true);
    const evt = e.timeStamp;
    requestAnimationFrame(() => requestAnimationFrame(() => {
      window.__wp_lat = performance.now() - evt;
    }));
  };
  el.addEventListener('click', onClick, true);
  return true;
}
"""

_JS_READ_CLICK_LATENCY = "() => window.__wp_lat"

_JS_LONG_TASKS = r"""
(args) => new Promise((resolve) => {
  const tasks = [];
  const loaf = [];
  let obsLT, obsLoaf;
  try {
    obsLT = new PerformanceObserver((l) => {
      for (const e of l.getEntries())
        tasks.push({ dur: Math.round(e.duration), name: (e.attribution && e.attribution[0] && e.attribution[0].name) || 'script' });
    });
    obsLT.observe({ type: 'longtask', buffered: true });
  } catch (e) {}
  try {
    obsLoaf = new PerformanceObserver((l) => {
      for (const e of l.getEntries()) loaf.push(Math.round(e.duration));
    });
    obsLoaf.observe({ type: 'long-animation-frame', buffered: true });
  } catch (e) {}
  if (args.action === 'scroll') {
    const steps = 30, dist = args.scroll_px / steps;
    let n = 0;
    const drive = () => { if (n++ < steps) { window.scrollBy(0, dist); requestAnimationFrame(drive); } };
    requestAnimationFrame(drive);
  }
  setTimeout(() => {
    try { obsLT && obsLT.disconnect(); } catch (e) {}
    try { obsLoaf && obsLoaf.disconnect(); } catch (e) {}
    tasks.sort((a, b) => b.dur - a.dur);
    const loafBig = loaf.filter((d) => d > 50);
    resolve({
      long_tasks: tasks.length,
      total_blocked_ms: tasks.reduce((s, t) => s + t.dur, 0),
      loaf: loafBig.length,
      worst_loaf_ms: loaf.length ? Math.max(...loaf) : 0,
      top: tasks.slice(0, 3),
    });
  }, args.duration_ms);
});
"""

_JS_ENTRANCE = r"""
(el, args) => new Promise((resolve) => {
  const rm = matchMedia('(prefers-reduced-motion: reduce)').matches;
  const cs0 = getComputedStyle(el);
  const op0 = parseFloat(cs0.opacity);
  const tf0 = cs0.transform;
  let opMin = op0, opMax = op0, tfChanged = false, lastChangeT = 0;
  const start = performance.now();
  const tick = (t) => {
    const cs = getComputedStyle(el);
    const op = parseFloat(cs.opacity);
    const tf = cs.transform;
    if (op < opMin) opMin = op;
    if (op > opMax) opMax = op;
    if (tf !== tf0 && tf !== 'none') tfChanged = true;
    if (Math.abs(op - op0) > 0.01 || tf !== tf0) lastChangeT = t - start;
    if (t - start < args.settle_ms) requestAnimationFrame(tick);
    else {
      const anims = (el.getAnimations ? el.getAnimations() : []).length;
      const opacityAnimated = (opMax - opMin) > 0.05;
      const animated = opacityAnimated || tfChanged || anims > 0 || lastChangeT > 0;
      resolve({
        animated,
        op_from: +opMin.toFixed(2),
        op_to: +opMax.toFixed(2),
        tf_from: tf0 === 'none' ? 'none' : 'transform',
        tf_to: tfChanged ? 'changed' : (tf0 === 'none' ? 'none' : 'transform'),
        duration_ms: Math.round(lastChangeT),
        reduced_motion: rm,
      });
    }
  };
  requestAnimationFrame(tick);
});
"""

_JS_WEB_VITALS = r"""
(args) => new Promise((resolve) => {
  let lcp = null, cls = 0, tbt = 0, inp = 0;
  try {
    new PerformanceObserver((l) => { for (const e of l.getEntries()) lcp = Math.round(e.startTime); })
      .observe({ type: 'largest-contentful-paint', buffered: true });
  } catch (e) {}
  try {
    new PerformanceObserver((l) => { for (const e of l.getEntries()) if (!e.hadRecentInput) cls += e.value; })
      .observe({ type: 'layout-shift', buffered: true });
  } catch (e) {}
  try {
    new PerformanceObserver((l) => { for (const e of l.getEntries()) tbt += Math.max(0, e.duration - 50); })
      .observe({ type: 'longtask', buffered: true });
  } catch (e) {}
  try {
    new PerformanceObserver((l) => { for (const e of l.getEntries()) if (e.duration > inp) inp = e.duration; })
      .observe({ type: 'event', buffered: true, durationThreshold: 16 });
  } catch (e) {}
  setTimeout(() => resolve({
    lcp,
    cls: +cls.toFixed(3),
    tbt: Math.round(tbt),
    inp: inp ? Math.round(inp) : null,
  }), args.settle_ms);
});
"""


# ──────────────────────────────────────────────────────────────────────────
# Tools
# ──────────────────────────────────────────────────────────────────────────
async def _viewport_str(page) -> str:
    """Viewport + dpr REALES de la page (no los del CLI: un device los pisa, set_viewport también)."""
    vs = None
    try:
        vs = page.viewport_size
    except Exception:
        pass
    dpr = args.dpr
    try:
        dpr = await page.evaluate("window.devicePixelRatio")
    except Exception:
        pass
    wh = f"{vs['width']}x{vs['height']}" if vs else f"{args.viewport_w}x{args.viewport_h}"
    return f"{wh} dpr={dpr}"


async def _status_line() -> str:
    if not _any_alive():
        dflt = f" | default_device={_state.default_device}" if _state.default_device else ""
        return (f"webprobe v{WEBPROBE_VERSION} | running=false | "
                f"default_browser={_state.default_engine} | browsers={'+'.join(_VALID_ENGINES)}{dflt}")
    alive = [e for e in _VALID_ENGINES if _engine_alive(e)]
    parts = [f"webprobe v{WEBPROBE_VERSION}", "running=true",
             f"browsers_live={'+'.join(alive)}", f"tabs={len(_state.tabs)}", f"active={_state.active}"]
    if _state.active and _state.active in _state.tabs:
        info = _state.tabs[_state.active]
        parts.append(f"active_browser={info['engine']}")
        parts.append(f"device={info['device']}")
        parts.append(f"device_class={_tab_class(_state.active)}")
        if info.get("media"):
            parts.append(f"media={_media_tag(info['media'])}")
        try:
            parts.append(f"url={info['page'].url}")
        except Exception:
            pass
        parts.append(f"viewport={await _viewport_str(info['page'])}")
    else:
        parts.append(f"viewport={args.viewport_w}x{args.viewport_h} dpr={args.dpr}")
    # contexts vivos por engine: un device = un context (desktop y mobile conviven), y dentro
    # de cada tab su device_class (capacidad) — que particiona igual que el device.
    devs = sorted({f"{i['engine']}:{i['device']}:{_tab_class(t)}" for t, i in _state.tabs.items()})
    if devs:
        parts.append(f"live={'+'.join(devs)}")
    parts.append(f"headless={str(_state.headless_current).lower()}")
    parts.append(f"gpu_tier={_state.gpu_tier_current}")
    # el renderer REAL: pedir 'hardware' no garantiza obtenerlo. Si dice software, todo FPS
    # de canvas/WebGL medido acá está rasterizando por CPU y no representa a tu desktop.
    if _state.gpu_renderer:
        parts.append(f"gpu={_gpu_short(_state.gpu_renderer)}")
    else:
        parts.append("gpu=? (corré gpu_info)")
    # headless → scrollbars overlay/thin (no representativos, no honra ::-webkit-scrollbar);
    # headed → scrollbars clásicos (~16px, agarrables) = lo que ve el usuario real.
    parts.append(f"scrollbars={'overlay(no-repr)' if _state.headless_current else 'classic'}")
    parts.append(f"interact={str(bool(args.allow_interact)).lower()}")
    return " ".join(parts)


async def _open_cache_bypass(page):
    """Desactiva la caché HTTP (disco+memoria) vía CDP para forzar fetch de red en la próxima
    navegación. Chromium-only (firefox/webkit no exponen CDP → new_cdp_session lanza y devolvemos
    None). Devuelve la sesión CDP (para cerrarla luego) o None si no aplica/falla."""
    try:
        client = await page.context.new_cdp_session(page)
        await client.send("Network.setCacheDisabled", {"cacheDisabled": True})
        return client
    except Exception:
        return None


async def _close_cache_bypass(client):
    """Reactiva la caché y suelta la sesión CDP. Tragar errores (best-effort cleanup)."""
    if client is None:
        return
    try:
        await client.send("Network.setCacheDisabled", {"cacheDisabled": False})
    except Exception:
        pass
    try:
        await client.detach()
    except Exception:
        pass


def _cache_note(requested_bypass: bool, client) -> str:
    if not requested_bypass:
        return ""
    return " [cache bypass]" if client else " [bypass_cache ignorado: requiere chromium o chrome]"


async def _tool_goto(arguments: dict) -> str:
    notes = []
    page = await _ensure_page(arguments.get("tab"), arguments.get("browser"),
                              arguments.get("device"), notes_out=notes,
                              device_class=arguments.get("device_class"))
    url = _resolve_url(arguments["url"])
    bypass = bool(arguments.get("bypass_cache", False))
    cdp = await _open_cache_bypass(page) if bypass else None
    try:
        resp = await page.goto(url, wait_until=arguments.get("wait_until", "load"))
    finally:
        await _close_cache_bypass(cdp)
    status = resp.status if resp else "?"
    await _settle_redirect(page, url)   # capta el redirect client-side del guard de auth
    await _reapply_class(page)          # site-isolation puede haber cambiado de renderer
    title = await page.title()
    warn = "".join(f"\n⚠ {n}" for n in notes)
    return (f"ok {status} {page.url}{_cache_note(bypass, cdp)}{_redirect_warn(url, page.url)}\n"
            f"title: {title}\nviewport: {await _viewport_str(page)} "
            f"tab={_state.active} browser={_active_engine()} device={_active_device()} "
            f"class={_tab_class(_state.active)}{warn}")


async def _tool_reload(arguments: dict) -> str:
    page = await _ensure_page(arguments.get("tab"), device_class=arguments.get("device_class"))
    bypass = bool(arguments.get("bypass_cache", False))
    cdp = await _open_cache_bypass(page) if bypass else None
    try:
        resp = await page.reload(wait_until=arguments.get("wait_until", "load"))
    finally:
        await _close_cache_bypass(cdp)
    await _reapply_class(page)
    return (f"reloaded {resp.status if resp else '?'} {page.url}{_cache_note(bypass, cdp)} "
            f"{_class_tag(page)}")


async def _tool_set_viewport(arguments: dict) -> str:
    page = await _ensure_page(arguments.get("tab"))
    w, h = int(arguments["w"]), int(arguments["h"])
    await page.set_viewport_size({"width": w, "height": h})
    dev = _active_device()
    # solo-tamaño: no toca UA/touch/dpr. En una tab con device emulado eso es deseable
    # (rotar/probar alturas sin perder el resto de la emulación); en una tab desktop, no.
    hint = ("" if dev != _DEVICE_DESKTOP else
            "\n(solo tamaño: el sitio sigue viendo un desktop — UA de desktop, sin touch, "
            "pointer:fine. Para que detecte móvil pasá device= en goto/open_tab.)")
    return f"viewport: {await _viewport_str(page)} device={dev}{hint}"


async def _tool_set_mode(arguments: dict) -> str:
    rm = arguments.get("reduced_motion")
    headed_arg = arguments.get("headed")
    gpu_arg = arguments.get("gpu_tier")
    if rm is None and headed_arg is None and gpu_arg is None:
        return ("set_mode: pasá 'headed' (bool, headless↔headed), 'gpu_tier' "
                "('auto'|'hardware'|'software', backend gráfico — relanza el browser) y/o "
                "'reduced_motion' ('reduce' | 'no-preference', emula prefers-reduced-motion).")
    msgs = []

    # gpu_tier es flag de LAUNCH igual que headed → se resuelve con el mismo relaunch de abajo.
    if gpu_arg is not None:
        if gpu_arg not in ("auto", "hardware", "software"):
            return "gpu_tier debe ser 'auto', 'hardware' o 'software'"
        if gpu_arg == _state.gpu_tier_current and _any_alive():
            msgs.append(f"gpu_tier: ya está en '{gpu_arg}' (sin cambios)")
            gpu_arg = None
        else:
            _state.gpu_tier_current = gpu_arg
            _state.gpu_renderer = None   # invalidar el cache: hay que re-medir el renderer real
            msgs.append(f"gpu_tier: {gpu_arg} — verificá con gpu_info que se haya logrado "
                        f"(pedirlo no garantiza obtenerlo)")

    # reduced-motion: no requiere teardown — se emula por page (matchMedia lo refleja).
    if rm is not None:
        if rm not in ("reduce", "no-preference"):
            return "reduced_motion debe ser 'reduce' o 'no-preference'"
        async with _lock:
            _state.reduced_motion_current = rm
            pages = [info["page"] for info in _state.tabs.values()]
        for pg in pages:
            try:
                await pg.emulate_media(reduced_motion=rm)
            except Exception:
                pass
        msgs.append(f"reduced_motion: {rm} (aplicado a {len(pages)} tab(s) abiertas + las nuevas)")

    # headed/headless y gpu_tier: son flags de LAUNCH → teardown + relaunch.
    # `force_relaunch` cubre el caso "cambió gpu_tier pero el modo headed sigue igual": sin él
    # la guarda de abajo lo tomaría como no-op y las flags nuevas no llegarían nunca al browser.
    force_relaunch = gpu_arg is not None and _any_alive()
    if headed_arg is not None or force_relaunch:
        headed = bool(headed_arg) if headed_arg is not None else not _state.headless_current
        if headed and headed_arg is not None and not args.allow_headed:
            return ("set_mode(headed) deshabilitado en esta instancia (allow_headed=false). "
                    "Re-registrá sin --forbid-headed (allow_headed:true en mcps.json) para permitirlo.")
        new_headless = not headed
        to_relaunch, klass_by, lost = [], {}, []
        async with _lock:
            if _state.headless_current == new_headless and _any_alive() and not force_relaunch:
                msgs.append(f"modo: ya está {'headed' if headed else 'headless'} (sin cambios)")
            else:
                _state.headless_current = new_headless
                # relanzar los engines que estaban vivos (o el default si no había ninguno), cada
                # uno en el nuevo modo, con SUS devices y conservando la sesión: los ctx_kwargs de
                # cada context sobreviven al teardown → el iPhone vuelve como iPhone.
                to_relaunch = [(e, list(_state.engines[e]["contexts"].keys()))
                               for e in _VALID_ENGINES if _engine_alive(e)] or [(_state.default_engine, [])]
                # la device_class vive en la TAB, no en el context → si no la capturamos antes del
                # teardown, un relaunch por gpu_tier devolvería todas las tabs a 'desktop' y las
                # mediciones siguientes saldrían sin throttling sin que se note. Y como varias
                # clases comparten un mismo context (mismo device), hay que recrear una tab por
                # (device, clase): si no, un perf_matrix de 3 clases colapsa a una sola tab.
                klass_by = {}
                for i in _state.tabs.values():
                    klass_by.setdefault((i["engine"], i["device"]), []).append(
                        (i.get("klass") or _DEFAULT_CLASS, i.get("media")))
                lost = await _session_storage_report_locked()
                await _teardown_quiet_locked()
        if to_relaunch:
            # relanza ya, en el nuevo modo (conserva reduced_motion + device + class + sesión)
            async with _lock:
                for eng, devs in to_relaunch:
                    if not devs:
                        d, extra, _ = await _resolve_device_locked(None, eng)
                        devs = [d]
                        await _ensure_context_locked(eng, d, extra)
                    else:
                        for d in devs:
                            await _ensure_context_locked(eng, d)
                    for d in devs:
                        for k, m in (klass_by.get((eng, d)) or [(None, None)]):
                            await _new_tab_locked(eng, d, klass=k, media=m)
                _state.last_activity = time.monotonic()
            sb = ("scrollbars ahora clásicos (~16px, agarrables)" if headed
                  else "scrollbars vuelven a overlay/thin (no representativos)")
            what = "+".join(f"{e}[{','.join(d) if d else _DEVICE_DESKTOP}]" for e, d in to_relaunch)
            msgs.append(f"modo: {'headed' if headed else 'headless'} ({what} relanzado(s); {sb})")
            msgs += lost

    return " | ".join(msgs)


async def _tool_open_tab(arguments: dict) -> str:
    evicted = None
    engine = _norm_engine(arguments.get("browser"))
    media = _norm_media(arguments.get("media"))
    async with _lock:
        dev, ctx_extra, notes = await _resolve_device_locked(arguments.get("device"), engine)
        notes += _media_check_real(engine, media)
        real = _media_real_kinds(media)
        if real:
            # context propio con el permiso concedido: así las demás pestañas del motor siguen sin
            # poder abrir la cámara del dueño.
            dev = f"{dev}+real:{','.join(real)}"
            ctx_extra = {**ctx_extra, "permissions": [_MEDIA_PERMS[k] for k in real]}
        await _ensure_context_locked(engine, dev, ctx_extra)
        if len(_state.tabs) >= args.max_tabs:
            candidates = [(tid, info["last_used"]) for tid, info in _state.tabs.items() if tid != _state.active]
            if candidates:
                evicted = min(candidates, key=lambda x: x[1])[0]
                await _safe_close_page(evicted)
        tab_id = await _new_tab_locked(engine, dev, label=arguments.get("label"),
                                       klass=arguments.get("device_class"), media=media)
        _state.last_activity = time.monotonic()
    page = _state.tabs[tab_id]["page"]
    klass = _tab_class(tab_id)
    if klass != _DEFAULT_CLASS:
        for n in await _apply_class_to_page(page, klass):
            notes.append(n)
        _state.tabs[tab_id]["class_applied"] = klass
    msg = f"tab abierta: {tab_id} [{engine} · {dev} · {klass}]"
    if media:
        msg += f" media={_media_tag(media)}"
    if arguments.get("label"):
        msg += f" ({arguments['label']})"
    if arguments.get("url"):
        url = _resolve_url(arguments["url"])
        resp = await page.goto(url, wait_until="load")
        await _settle_redirect(page, url)
        msg += f" → {resp.status if resp else '?'} {page.url}{_redirect_warn(url, page.url)}"
    if dev != _DEVICE_DESKTOP:
        msg += f"\nviewport: {await _viewport_str(page)}"
    for n in notes:
        msg += f"\n⚠ {n}"
    if evicted:
        msg += f"\n(LRU-evict de {evicted} por max-tabs={args.max_tabs})"
    return msg


async def _tool_list_devices(arguments: dict) -> str:
    async with _lock:
        await _ensure_driver_locked()
        catalog = dict(_state.pw.devices)
    q = (arguments.get("filter") or "").strip().lower()
    names = [n for n in catalog if not q or q in n.lower()]
    if not names:
        return (f"(ningún device matchea '{q}' — probá 'iphone', 'pixel', 'galaxy', 'ipad'; "
                f"hay {len(catalog)} presets)")
    # sin filtro son ~133 presets: devolver solo los nombres (token-cheap). Con filtro, el detalle.
    if not q:
        return (f"{len(names)} devices (pasá `filter` para ver viewport/dpr/UA de un subconjunto):\n"
                + ", ".join(names))
    limit = int(arguments.get("limit") or 30)
    rows = []
    for n in names[:limit]:
        d = catalog[n]
        vp = d.get("viewport") or {}
        rows.append({
            "name": n,
            "viewport": f"{vp.get('width')}x{vp.get('height')}",
            "dpr": d.get("device_scale_factor"),
            "mobile": bool(d.get("is_mobile")),
            "touch": bool(d.get("has_touch")),
            "engine": d.get("default_browser_type"),
        })
    out = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
    if len(names) > limit:
        out += f"\n({len(names) - limit} más matchean '{q}': subí `limit` o afiná el filtro)"
    return out


async def _tool_list_tabs(arguments: dict) -> str:
    if not _state.tabs:
        return "(sin tabs)"
    now = time.monotonic()
    rows = []
    for tid, info in _state.tabs.items():
        try:
            url = info["page"].url
        except Exception:
            url = "?"
        rows.append({
            "id": tid, "label": info["label"], "browser": info["engine"],
            "device": info["device"], "url": url,
            "active": tid == _state.active, "idle_s": round(now - info["last_used"], 1),
        })
        if info.get("media"):
            rows[-1]["media"] = _media_tag(info["media"])
    return json.dumps(rows, ensure_ascii=False, separators=(",", ":"))


async def _tool_switch_tab(arguments: dict) -> str:
    tid = arguments["tab_id"]
    async with _lock:
        if tid not in _state.tabs:
            return f"tab desconocida: {tid}. Activas: {', '.join(_state.tabs) or '(ninguna)'}"
        _state.active = tid
        _state.tabs[tid]["last_used"] = time.monotonic()
        _state.last_activity = time.monotonic()
    try:
        await _state.tabs[tid]["page"].bring_to_front()
    except Exception:
        pass
    return f"activa: {tid}"


async def _tool_close_tab(arguments: dict) -> str:
    tid = arguments["tab_id"]
    async with _lock:
        if tid not in _state.tabs:
            return f"tab desconocida: {tid}"
        await _safe_close_page(tid)
    return f"tab cerrada: {tid} (quedan {len(_state.tabs)})"


async def _tool_close_browser(arguments: dict) -> str:
    target = arguments.get("browser")
    async with _lock:
        if target:
            engine = _norm_engine(target)
            had = _engine_alive(engine)
            lost = await _session_storage_report_locked(engine)
            await _teardown_engine_locked(engine)
            msg = f"browser {engine} cerrado" if had else f"no había browser {engine} activo"
            return " | ".join([msg] + lost)
        had = _any_alive()
        lost = await _session_storage_report_locked()
        await _teardown_quiet_locked()
    return " | ".join(["browsers cerrados" if had else "no había browser activo"] + lost)


async def _tool_inspect_buttons(arguments: dict) -> str:
    page = await _ensure_page(arguments.get("tab"))
    data = await page.evaluate(_JS_INSPECT_BUTTONS, {
        "scope": arguments.get("scope", "body"),
        "include_all": bool(arguments.get("include_all", False)),
        "limit": int(arguments.get("limit", 200)),
        "offenders_limit": int(arguments.get("offenders_limit", 20)),
    })
    if not data or data.get("total", 0) == 0:
        return f"(sin botones en scope '{arguments.get('scope', 'body')}')"
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


async def _query_via_locator(page, selector: str, limit: int, fields: list):
    """Resuelve query por el motor de Playwright (text=/role=/:has-text) — el MISMO que usan
    click/wait_for — para que lo que se INSPECCIONA sea exactamente lo que se ACCIONA. None si
    el selector tampoco es válido para Playwright."""
    loc = page.locator(selector)
    try:
        total = await loc.count()
    except Exception:
        return None
    items = []
    for i in range(min(total, limit)):
        try:
            items.append(await loc.nth(i).evaluate(_JS_QUERY_ONE, fields))
        except Exception:
            pass
    return {"total": total, "returned": len(items), "truncated": total > len(items),
            "items": items, "engine": "playwright"}


async def _tool_query(arguments: dict) -> str:
    page = await _ensure_page(arguments.get("tab"))
    selector = arguments["selector"]
    limit = int(arguments.get("limit", 20))
    fields = arguments.get("fields") or ["tag", "txt", "vis", "box", "classes"]
    if _looks_non_css(selector):
        # text=/role=/:has-text(...): querySelectorAll los rechaza → motor de Playwright,
        # el mismo de click/wait_for, así query refleja lo que se va a accionar.
        data = await _query_via_locator(page, selector, limit, fields)
    else:
        data = await page.evaluate(_JS_QUERY, {"selector": selector, "limit": limit, "fields": fields})
        if data is not None:
            data["engine"] = "css"
    if data is None:
        return f"(selector inválido: {selector})"
    if not data.get("items"):
        return f"(sin elementos para '{selector}')"
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


async def _tool_outer_html(arguments: dict) -> str:
    page = await _ensure_page(arguments.get("tab"))
    h = await _handle(page, arguments["selector"], int(arguments.get("nth", 0)))
    if h is None:
        return f"(sin elemento [{arguments.get('nth', 0)}] para '{arguments['selector']}')"
    data = await h.evaluate(_JS_OUTER_HTML, {"max_len": int(arguments.get("max_len", 2000))})
    await h.dispose()
    return data


async def _tool_audit_feel(arguments: dict) -> str:
    """CI de feel multi-ruta: por cada ruta, ofensores motion-transform + warns de botones + INP/CLS/LCP."""
    page = await _ensure_page(arguments.get("tab"))
    routes = arguments["routes"]
    base = arguments.get("base_url") or args.base_url
    settle = int(arguments.get("settle_ms", 2500))
    lines = ["ruta | motion_offenders | btn_warns | INP | CLS | LCP"]
    tot_off, tot_warn, errors = 0, 0, 0
    for route in routes:
        if "://" in route:
            url = route
        elif base:
            url = base.rstrip("/") + "/" + route.lstrip("/")
        else:
            lines.append(f"{route} | ERROR: ruta relativa sin base_url (pasá URL completa o el param base_url)")
            errors += 1
            continue
        try:
            resp = await page.goto(url, wait_until="load")
            if resp is not None and resp.status >= 400:
                raise Exception(f"HTTP {resp.status}")
        except Exception as e:
            lines.append(f"{route} | ERROR: {e}")
            errors += 1
            continue
        mo = await page.evaluate(_JS_AUDIT_MOTION, {"scope": "body", "limit": 999})
        ib = await page.evaluate(_JS_INSPECT_BUTTONS, {"scope": "body", "include_all": False})
        v = await page.evaluate(_JS_WEB_VITALS, {"settle_ms": settle})
        n_off = len(mo.get("offenders", []))
        n_warn = ib.get("warns", 0)
        tot_off += n_off
        tot_warn += n_warn
        inp = v.get("inp")
        lcp = v.get("lcp")
        lines.append(f"{route} | {n_off} | {n_warn} | {inp if inp is not None else 'n/a'} | {v.get('cls')} | {lcp if lcp is not None else 'n/a'}")
    ok_routes = len(routes) - errors
    if errors:
        verdict = f"error ({errors}/{len(routes)} rutas fallaron)"
    elif tot_off == 0 and tot_warn == 0:
        verdict = "ok"
    else:
        verdict = "revisar"
    lines.append(f"TOTAL: {tot_off} motion_offenders, {tot_warn} btn_warns, {errors} errores ({ok_routes}/{len(routes)} rutas ok) — verdict: {verdict}")
    return "\n".join(lines)


async def _tool_audit_motion_transform(arguments: dict) -> str:
    page = await _ensure_page(arguments.get("tab"))
    data = await page.evaluate(_JS_AUDIT_MOTION, {
        "scope": arguments.get("scope", "body"),
        "limit": int(arguments.get("limit", 30)),
    })
    offs = data.get("offenders", [])
    if not offs:
        return f"motion-vs-css-transform: OK — 0 ofensores ({data.get('scanned', 0)} nodos escaneados)"
    lines = [f"motion-vs-css-transform: {len(offs)} ofensor(es) — nodo Motion cuyo CSS transiciona transform/all:"]
    for o in offs:
        lines.append(f"  [{o['kind']}] {o['sel']} → transition-property: {o['transition']}")
    lines.append("verdict: fix_css_transition")
    return "\n".join(lines)


async def _tool_get_computed_style(arguments: dict) -> str:
    page = await _ensure_page(arguments.get("tab"))
    h = await _handle(page, arguments["selector"], int(arguments.get("nth", 0)))
    if h is None:
        return f"(sin elemento [{arguments.get('nth', 0)}] para '{arguments['selector']}')"
    data = await h.evaluate(_JS_COMPUTED_STYLE, {"props": arguments["props"]})
    await h.dispose()
    return "\n".join(f"{k}: {v}" for k, v in data.items())


async def _tool_measure_fps(arguments: dict) -> str:
    page = await _ensure_page(arguments.get("tab"), device_class=arguments.get("device_class"))
    action = arguments.get("action", "scroll")
    scroll_px = int(arguments.get("scroll_px", 2000))
    gesture_note = ""
    if action == "touch_scroll":
        # gesto REAL por el compositor (no window.scrollBy): es el único que ejercita el path
        # táctil del celu — el que se rompe con listeners no-passive. Ver _gesture_scroll.
        ok, gnote = await _gesture_scroll(page, scroll_px,
                                          int(arguments.get("duration_ms", 2000)),
                                          launch=True, blocking=False)
        gesture_note = f"\ngesture: {gnote}"
        action = "none" if ok else "scroll"
    r = await page.evaluate(_JS_MEASURE_FPS, {
        "action": action,
        "selector": arguments.get("selector"),
        "duration_ms": int(arguments.get("duration_ms", 2000)),
        "scroll_px": scroll_px,
    })
    total = r.get("total", 0) or 0
    dropped = r.get("dropped", 0)
    pct = round(100 * dropped / total) if total else 0
    avg, jank, worst = r.get("avg_fps", 0), r.get("jank", 0), r.get("worst_ms", 0)
    if avg >= 55 and jank == 0:
        verdict = "smooth"
    elif jank >= 3 or worst > 80:
        verdict = "janky"
    else:
        verdict = "degraded"
    # bajo CPU throttling alto el propio loop de medición (rAF en el main thread) compite con
    # la página: el observador altera lo observado. Decirlo en vez de fingir precisión.
    warn = ""
    if _DEVICE_CLASSES[_tab_class(_tab_of(page))]["cpu"] >= 4:
        warn = ("\n(nota: el contador de frames corre en el main thread throttleado — el avg_fps "
                "real puede ser algo mejor; el jank/worst sí son fiables. Para el conteo del "
                "compositor usá frame_stats.)")
    return (f"{_class_tag(page)}\navg_fps: {avg}\ndropped_frames: {dropped}/{total} ({pct}%)\n"
            f"jank_count: {jank}\nworst_frame_ms: {worst}\np95_frame_ms: {r.get('p95_ms', 0)}\n"
            f"verdict: {verdict}{gesture_note}{warn}")


async def _tool_button_latency(arguments: dict) -> str:
    page = await _ensure_page(arguments.get("tab"), device_class=arguments.get("device_class"))
    selector = arguments["selector"]
    nth = int(arguments.get("nth", 0))
    runs = int(arguments.get("runs", 5))
    base = page.locator(selector)
    try:
        cnt = await base.count()
    except Exception as e:
        return f"(selector inválido '{selector}': {e})"
    if cnt <= nth:
        return f"(sin elemento [{nth}] para '{selector}'; hay {cnt})"
    loc = base.nth(nth)
    url0 = page.url.split("#", 1)[0]   # ignora cambios de #hash (mismo doc, latencia sí medible)
    samples = []
    for _ in range(runs):
        try:
            h = await loc.element_handle(timeout=2000)
        except Exception:
            h = None
        if h is None:
            break
        await h.evaluate(_JS_ARM_CLICK_LATENCY)
        await h.dispose()
        try:
            await loc.click(timeout=5000)
        except Exception as e:
            return f"(no se pudo click en '{selector}'[{nth}]: {e})"
        await page.wait_for_timeout(60)
        if page.url.split("#", 1)[0] != url0:
            return (f"selector: {selector}[{nth}]\n"
                    f"[aviso] el click NAVEGÓ a {page.url} — latencia no medible (mediría otra página). "
                    f"Usá un botón que cambie estado sin navegar.")
        val = await page.evaluate(_JS_READ_CLICK_LATENCY)
        if isinstance(val, (int, float)) and val >= 0:
            samples.append(val)
        await page.wait_for_timeout(120)
    if not samples:
        return f"(no se capturó latencia para '{selector}'[{nth}]; ¿el click no dispara repaint?)"
    samples.sort()
    n = len(samples)
    avg = round(sum(samples) / n, 1)
    p95 = round(samples[min(n - 1, int(n * 0.95))], 1)
    worst = round(samples[-1], 1)
    verdict = "good" if avg < 100 else ("ok" if avg < 200 else "slow")
    return (f"{_class_tag(page)}\nselector: {selector}[{nth}]\n"
            f"click_to_paint_ms: avg={avg} p95={p95} worst={worst} ({n} runs)\n"
            f"verdict: {verdict}")


async def _tool_interaction_animation(arguments: dict) -> str:
    page = await _ensure_page(arguments.get("tab"))
    trig = arguments["trigger_selector"]
    tgt = arguments.get("target_selector")
    twt = arguments.get("target_within_trigger")
    tnth = int(arguments.get("trigger_nth", 0))
    gnth = int(arguments.get("target_nth", 0))
    ev = arguments.get("event", "click")
    reset = arguments.get("reset", "escape")
    # target_selector se inyecta a querySelectorAll → CSS puro. Fallar claro desde el
    # primer intento en vez de un timeout genérico "no apareció".
    if twt and _looks_non_css(twt):
        return (f"target_within_trigger '{twt}' debe ser CSS puro (se resuelve con "
                f"querySelectorAll dentro del trigger); quitá el motor text=/role=/:has-text(...).")
    if tgt and not twt and _looks_non_css(tgt):
        return (f"target_selector '{tgt}' usa un motor no-CSS (text=/role=/:has-text(...)); "
                f"target_selector solo soporta CSS puro (a diferencia de trigger_selector). "
                f"Para medir un descendiente del trigger usá target_within_trigger='<css relativo>' "
                f"(se resuelve dentro del trigger ya resuelto y sigue a trigger_nth automáticamente), "
                f"o pasá un selector CSS global.")
    if twt:
        tgt_label = f"{twt} (within trigger)"
    elif tgt:
        tgt_label = tgt
    else:
        tgt_label = "(self)"
    trigH = await _handle(page, trig, tnth, timeout=3000)
    if trigH is None:
        return f"(sin trigger '{trig}'[{tnth}])"
    r = await trigH.evaluate(_JS_INTERACTION_ANIM, {
        "target_selector": tgt or "", "target_within_trigger": twt or "", "target_nth": gnth,
        "event": ev, "reset": reset,
        "timeout_ms": int(arguments.get("timeout_ms", 2500)),
    })
    await trigH.dispose()
    if reset == "escape":
        try:
            await page.keyboard.press("Escape")
        except Exception:
            pass
    elif reset == "reload":
        try:
            await page.reload(wait_until="load")
        except Exception:
            pass
    if r.get("missing") == "target":
        hint = ("¿el descendiente existe dentro del trigger?" if twt
                else f"¿el {ev} abre ese nodo? (target_selector debe ser CSS; para un descendiente del trigger usá target_within_trigger)")
        return f"(el target '{tgt_label}'[{gnth}] no apareció tras {r.get('waited_ms')}ms; {hint})"
    reached = r["opacity_reached_1"]
    mo = r["max_overshoot_pct"]
    axes = r.get("axes", [])
    if not reached:
        verdict = "opacity_incompleta"
    elif mo > 15:
        verdict = "overshoot_fuerte"
    elif mo > 5:
        verdict = "overshoot_leve"
    else:
        verdict = "ok"
    if axes:
        parts = []
        for a in axes:
            unit = "" if a["axis"] == "scale" else "px"
            seg = f"{a['axis']} Δ{a['delta']}{unit} final={a['final']}"
            if a["overshoot_pct"]:
                seg += f" over={a['overshoot_pct']}%({a['overshoot_abs']}{unit})"
            parts.append(seg)
        axes_str = " | ".join(parts)
    else:
        axes_str = "(sin movimiento de transform; solo opacity)"
    return (f"trigger: {trig}[{tnth}] → target: {tgt_label}[{gnth}]\n"
            f"settle_ms: {r['settle_ms']} (opacity_settle: {r['opacity_settle_ms']}ms)\n"
            f"opacity_final: {r['opacity_final']} (reached_1: {str(reached).lower()})\n"
            f"axes: {axes_str}\n"
            f"max_overshoot: {mo}%\n"
            f"verdict: {verdict}")


async def _tool_long_tasks(arguments: dict) -> str:
    page = await _ensure_page(arguments.get("tab"), device_class=arguments.get("device_class"))
    r = await page.evaluate(_JS_LONG_TASKS, {
        "duration_ms": int(arguments.get("duration_ms", 3000)),
        "action": arguments.get("action", "none"),
        "scroll_px": int(arguments.get("scroll_px", 2000)),
    })
    lt = r.get("long_tasks", 0)
    total_blocked = r.get("total_blocked_ms", 0)
    lines = [_class_tag(page),
             f"long_tasks: {lt} (total {total_blocked}ms blocked)",
             f"loaf: {r.get('loaf', 0)} frames >50ms (worst {r.get('worst_loaf_ms', 0)}ms)"]
    if r.get("top"):
        lines.append("top_blockers:")
        for t in r["top"]:
            lines.append(f"  {t['dur']}ms @ {t['name']}")
    verdict = "main_thread_contention" if (total_blocked > 200 or lt >= 3) else "ok"
    lines.append(f"verdict: {verdict}")
    return "\n".join(lines)


async def _tool_entrance_animation_check(arguments: dict) -> str:
    page = await _ensure_page(arguments.get("tab"))
    selector = arguments["selector"]
    if arguments.get("reload_first", True):
        try:
            await page.reload(wait_until="domcontentloaded")
        except Exception:
            pass
    h = await _handle(page, selector, int(arguments.get("nth", 0)), timeout=3000)
    if h is None:
        return f"(sin elemento para '{selector}')"
    r = await h.evaluate(_JS_ENTRANCE, {"settle_ms": int(arguments.get("settle_ms", 1200))})
    await h.dispose()
    if r is None:
        return f"(sin elemento para '{selector}')"
    animated = bool(r.get("animated", False))
    return (f"selector: {selector}\n"
            f"animated: {str(animated).lower()}\n"
            f"opacity: {r.get('op_from')}→{r.get('op_to')}\n"
            f"transform: {r.get('tf_from')}→{r.get('tf_to')}\n"
            f"duration_observed_ms: {r.get('duration_ms', 0)}\n"
            f"reduced_motion_active: {str(r.get('reduced_motion', False)).lower()}\n"
            f"verdict: {'ok' if animated else 'no_entrance_animation'}")


async def _tool_web_vitals(arguments: dict) -> str:
    page = await _ensure_page(arguments.get("tab"), device_class=arguments.get("device_class"))
    if arguments.get("url"):
        await page.goto(_resolve_url(arguments["url"]), wait_until="load")
        await _reapply_class(page)
    r = await page.evaluate(_JS_WEB_VITALS, {"settle_ms": int(arguments.get("settle_ms", 4000))})
    lcp, cls, inp, tbt = r.get("lcp"), r.get("cls"), r.get("inp"), r.get("tbt")
    lines = [_class_tag(page),
             f"url: {page.url}",
             f"LCP: {lcp if lcp is not None else 'n/a'}ms (good<2500)",
             f"CLS: {cls} (good<0.1)",
             (f"INP: {inp}ms (good<200)" if inp is not None else "INP: n/a (sin interacción)"),
             f"TBT: {tbt}ms"]
    bad = []
    if isinstance(lcp, (int, float)) and lcp > 2500:
        bad.append("LCP")
    if isinstance(cls, (int, float)) and cls > 0.1:
        bad.append("CLS")
    if isinstance(inp, (int, float)) and inp > 200:
        bad.append("INP")
    lines.append(f"verdict: {'ok' if not bad else '+'.join(bad) + '_poor'}")
    return "\n".join(lines)


def _png_dims(path: str):
    """(w, h) reales del IHDR de un PNG, para reportar el tamaño efectivo de la captura
    (no asumir el viewport: una captura de elemento o full_page mide distinto). None si falla."""
    try:
        with open(path, "rb") as f:
            head = f.read(24)
        if len(head) >= 24 and head[:8] == b"\x89PNG\r\n\x1a\n":
            return struct.unpack(">II", head[16:24])
    except Exception:
        pass
    return None


async def _tool_screenshot(arguments: dict):
    page = await _ensure_page(arguments.get("tab"))
    ret = arguments.get("return", "inline")
    full_page = bool(arguments.get("full_page", False))
    selector = arguments.get("selector")
    clip_el = None
    if selector:
        clip_el = await page.query_selector(selector)
        if clip_el is None:
            return f"(sin elemento para '{selector}')"
    if ret == "inline":
        data = await (clip_el.screenshot(type="png") if clip_el is not None
                      else page.screenshot(full_page=full_page, type="png"))
        return types.ImageContent(type="image", data=base64.b64encode(data).decode("ascii"), mimeType="image/png")
    _state.artifact_counter += 1
    path = os.path.join(_artifact_dir(), f"shot-{int(time.time())}-{_state.artifact_counter}.png")
    if clip_el is not None:
        await clip_el.screenshot(path=path, type="png")
    else:
        await page.screenshot(path=path, full_page=full_page, type="png")
    size = os.path.getsize(path)
    dims = _png_dims(path)
    dim_str = f"{dims[0]}x{dims[1]}" if dims else f"{args.viewport_w}x{args.viewport_h}"
    return f"saved: {path} ({dim_str}, {size // 1024}KB)\n(para verla: Read sobre la ruta)"


async def _tool_record_trace(arguments: dict) -> str:
    page = await _ensure_page(arguments.get("tab"))
    _state.artifact_counter += 1
    path = os.path.join(_artifact_dir(), f"trace-{int(time.time())}-{_state.artifact_counter}.zip")
    ctx = page.context
    try:
        await ctx.tracing.start(screenshots=True, snapshots=True)
    except Exception:
        await ctx.tracing.stop()
        await ctx.tracing.start(screenshots=True, snapshots=True)
    if arguments.get("action") == "scroll":
        await page.evaluate("(px)=>window.scrollBy(0,px)", int(arguments.get("scroll_px", 2000)))
    await page.wait_for_timeout(int(arguments.get("duration_ms", 4000)))
    await ctx.tracing.stop(path=path)
    size = os.path.getsize(path)
    return f"trace saved: {path} ({size // 1024}KB)\nabrir con: npx playwright show-trace {path}"


# ──────────────────────────────────────────────────────────────────────────
# Primitivas de interacción (mutan la page) — gobernadas por --allow-interact.
# El resto del MCP mide/inspecciona; estas teclean/clickean/ejecutan JS para
# validar happy-paths autenticados (login → recorrer un flujo) end-to-end.
# Nota: button_latency/interaction_animation/measure_fps YA disparaban click/
# pointer events como parte de la medición; esto solo lo expone explícito.
# ──────────────────────────────────────────────────────────────────────────
def _interact_forbidden(tool: str) -> str:
    return (f"{tool} deshabilitado en esta instancia (allow_interact=false → solo medición). "
            f"Re-registrá sin --forbid-interact (allow_interact:true en mcps.json) para permitirlo.")


async def _settle_nav(page, url0: str, poll_ms: int = 800):
    """Tras una acción, espera una navegación ASYNC (submit → fetch → route SPA/pushState)
    hasta poll_ms, con early-exit en cuanto la URL cambia. Sin esto, una acción que dispara
    un login async se reporta como 'sin navegación' porque el fetch aún no resolvió. Coste:
    una acción que NO navega paga poll_ms (es el tope, no el típico)."""
    try:
        await page.wait_for_url(lambda u: u != url0, timeout=poll_ms)
    except Exception:
        pass
    try:
        await page.wait_for_load_state("load", timeout=800)
    except Exception:
        pass


async def _touch_report(loc):
    """Describe el elemento que una acción tocó (box + tag + covered_by). None si no se pudo."""
    try:
        return await loc.evaluate(_JS_TOUCH_REPORT)
    except Exception:
        return None


def _fmt_touch(report) -> str:
    """Línea compacta para anexar a la respuesta de una acción de interacción."""
    if not report:
        return ""
    line = f"\n→ elemento: {report.get('tag', '?')} @ {report.get('box')}"
    if report.get("covered_by"):
        line += (f"\n⚠ ese elemento está TAPADO por {report['covered_by']} — verificá que la "
                 f"acción cayó donde querías (¿nth/selector?)")
    return line


async def _tool_click(arguments: dict) -> str:
    if not args.allow_interact:
        return _interact_forbidden("click")
    page = await _ensure_page(arguments.get("tab"))
    selector = arguments["selector"]
    nth = int(arguments.get("nth", 0))
    timeout = int(arguments.get("timeout_ms", 5000))
    force = bool(arguments.get("force", False))
    # position: offset {x,y} EN PÍXELES dentro del bounding box del elemento (esquina top-left
    # = 0,0). Para clickear una coordenada precisa dentro del target: scrollbar, canvas, mapa,
    # slider, etc. — donde el centro no sirve. Solo aplica al click por coordenada (no con force).
    position = arguments.get("position")
    url0 = page.url
    loc = page.locator(selector).nth(nth)
    try:
        if force:
            # DOM-level: dispara el 'click' directo en el elemento (no por coordenada), así
            # ignora overlays que ganan el hit-test — caso típico, un <canvas> WebGL a pantalla
            # completa que intercepta el pointer aunque el botón sea clickable por el usuario.
            # OJO: el force coordenada-based de Playwright (skip-actionability) NO sirve acá —
            # entregaría el evento al canvas que está encima (falso "ok" sin disparar el handler).
            await loc.dispatch_event("click", timeout=timeout)
        else:
            click_kwargs = {"timeout": timeout}
            if position and position.get("x") is not None and position.get("y") is not None:
                click_kwargs["position"] = {"x": float(position["x"]), "y": float(position["y"])}
            await loc.click(**click_kwargs)
    except Exception as e:
        first = str(e).strip().splitlines()[0]
        hint = ""
        if not force and ("intercept" in str(e) or "Timeout" in first):
            cov = (await _touch_report(loc) or {}).get("covered_by")
            who = f"lo tapa {cov}" if cov else "algo lo tapa (overlay/canvas)"
            hint = (f" — {who} por coordenada: reintentá con force=true (dispara el click a "
                    f"nivel DOM), o press('Enter') si es un submit.")
        return f"(no se pudo click en '{selector}'[{nth}]: {first}{hint})"
    touch = await _touch_report(loc)   # capturado pre-navegación: el elemento aún existe
    await _settle_nav(page, url0)
    suffix = _fmt_touch(touch)
    if page.url != url0:
        try:
            title = await page.title()
        except Exception:
            title = "?"
        return f"click ok: {selector}[{nth}]\n→ navegó: {page.url} (title: {title}){suffix}"
    return (f"click ok: {selector}[{nth}] (sin navegación inmediata; url={page.url} "
            f"— usá wait_for si esperás un efecto async){suffix}")


async def _tool_fill(arguments: dict) -> str:
    if not args.allow_interact:
        return _interact_forbidden("fill")
    page = await _ensure_page(arguments.get("tab"))
    selector = arguments["selector"]
    # alias: el canónico es 'value', pero aceptamos 'text' (el param de `type`) para no tropezar
    # al confundir ambas tools.
    value = arguments.get("value")
    if value is None:
        value = arguments.get("text")
    if value is None:
        return "(fill: pasá 'value' (o su alias 'text') con el contenido a escribir)"
    nth = int(arguments.get("nth", 0))
    timeout = int(arguments.get("timeout_ms", 5000))
    force = bool(arguments.get("force", False))
    loc = page.locator(selector).nth(nth)
    try:
        # fill() limpia + setea el valor y dispara el evento 'input' (React lo capta).
        # force salta el check de editable/visibilidad (input tapado por overlay).
        await loc.fill(value, timeout=timeout, force=force)
    except Exception as e:
        return f"(no se pudo fill en '{selector}'[{nth}]: {e})"
    # NO se hace eco del valor (puede ser secreto: contraseña/token) — solo longitud.
    # Sí se reporta el tag+box del input tocado: detecta si el valor cayó en otro input homónimo.
    return f"fill ok: {selector}[{nth}] ← {len(value)} chars" + _fmt_touch(await _touch_report(loc))


async def _tool_type(arguments: dict) -> str:
    if not args.allow_interact:
        return _interact_forbidden("type")
    page = await _ensure_page(arguments.get("tab"))
    selector = arguments["selector"]
    # alias: el canónico es 'text', pero aceptamos 'value' (el param de `fill`) para no tropezar.
    text = arguments.get("text")
    if text is None:
        text = arguments.get("value")
    if text is None:
        return "(type: pasá 'text' (o su alias 'value') con el contenido a teclear)"
    nth = int(arguments.get("nth", 0))
    delay = int(arguments.get("delay_ms", 0))
    timeout = int(arguments.get("timeout_ms", 5000))
    loc = page.locator(selector).nth(nth)
    try:
        if arguments.get("clear", False):
            await loc.fill("", timeout=timeout)
        # tecla-a-tecla (keydown/keyup reales): para inputs que ignoran fill (máscaras,
        # handlers por tecla). Más lento que fill; usar solo si fill no dispara el framework.
        await loc.press_sequentially(text, delay=delay, timeout=timeout)
    except Exception as e:
        return f"(no se pudo type en '{selector}'[{nth}]: {e})"
    return f"type ok: {selector}[{nth}] ← {len(text)} chars (tecla-a-tecla)" + _fmt_touch(await _touch_report(loc))


async def _tool_press(arguments: dict) -> str:
    if not args.allow_interact:
        return _interact_forbidden("press")
    page = await _ensure_page(arguments.get("tab"))
    key = arguments["key"]
    selector = arguments.get("selector")
    nth = int(arguments.get("nth", 0))
    timeout = int(arguments.get("timeout_ms", 5000))
    force = bool(arguments.get("force", False))
    url0 = page.url
    try:
        if selector:
            await page.locator(selector).nth(nth).press(key, timeout=timeout, force=force)
            where = f" en {selector}[{nth}]"
        else:
            await page.keyboard.press(key)
            where = " (foco actual)"
    except Exception as e:
        return f"(no se pudo press '{key}': {e})"
    await _settle_nav(page, url0)
    msg = f"press '{key}'{where}"
    if page.url != url0:
        msg += f" → navegó: {page.url}"
    return msg


async def _tool_evaluate(arguments: dict) -> str:
    if not args.allow_interact:
        return _interact_forbidden("evaluate")
    page = await _ensure_page(arguments.get("tab"))
    expr = arguments["expression"]
    # arg (JSON-serializable) opcional → expr debe ser una función. Útil para sembrar
    # un token sin interpolarlo en el string: evaluate("(t)=>localStorage.setItem('k',t)", arg="...").
    has_arg = arguments.get("arg") is not None
    try:
        result = await (page.evaluate(expr, arguments["arg"]) if has_arg else page.evaluate(expr))
    except Exception as e:
        return f"(evaluate error: {e})"
    if result is None:
        return "evaluate ok (resultado: null/undefined)"
    try:
        s = json.dumps(result, ensure_ascii=False, default=str)
    except Exception:
        s = str(result)
    cap = int(arguments.get("max_len", 4000))
    if len(s) > cap:
        s = s[:cap] + f" …[+{len(s) - cap} chars]"
    return s


async def _tool_wait_for(arguments: dict) -> str:
    # NO muta → no gateado por allow_interact: sincroniza pasos de un flujo.
    page = await _ensure_page(arguments.get("tab"))
    selector = arguments["selector"]
    state = arguments.get("state", "visible")
    nth = int(arguments.get("nth", 0))
    timeout = int(arguments.get("timeout_ms", 8000))
    loc = page.locator(selector).nth(nth)
    try:
        await loc.wait_for(state=state, timeout=timeout)
    except Exception:
        return f"(wait_for '{selector}'[{nth}] estado '{state}' no se cumplió en {timeout}ms; url={page.url})"
    return f"wait_for ok: '{selector}'[{nth}] está {state} (url={page.url})"


async def _tool_set_input_files(arguments: dict) -> str:
    if not args.allow_interact:
        return _interact_forbidden("set_input_files")
    page = await _ensure_page(arguments.get("tab"))
    selector = arguments["selector"]
    files = arguments["files"]
    if isinstance(files, str):
        files = [files]
    files = [os.path.expanduser(f) for f in files]
    missing = [f for f in files if not os.path.isfile(f)]
    if missing:
        return f"(archivo(s) no encontrado(s) en disco: {', '.join(missing)})"
    nth = int(arguments.get("nth", 0))
    timeout = int(arguments.get("timeout_ms", 5000))
    loc = page.locator(selector).nth(nth)
    try:
        # setInputFiles: setea el FileList del <input type=file> sin abrir el picker nativo.
        await loc.set_input_files(files, timeout=timeout)
    except Exception as e:
        return f"(no se pudo set_input_files en '{selector}'[{nth}]: {e})"
    return f"set_input_files ok: {selector}[{nth}] ← {len(files)} archivo(s): {', '.join(os.path.basename(f) for f in files)}"


async def _tool_select_option(arguments: dict) -> str:
    if not args.allow_interact:
        return _interact_forbidden("select_option")
    page = await _ensure_page(arguments.get("tab"))
    selector = arguments["selector"]
    nth = int(arguments.get("nth", 0))
    timeout = int(arguments.get("timeout_ms", 5000))
    kwargs = {}
    if arguments.get("value") is not None:
        kwargs["value"] = arguments["value"]
    if arguments.get("label") is not None:
        kwargs["label"] = arguments["label"]
    if arguments.get("index") is not None:
        kwargs["index"] = int(arguments["index"])
    if not kwargs:
        return "select_option: pasá al menos uno de value/label/index (solo <select> nativo; dropdown custom → click)"
    loc = page.locator(selector).nth(nth)
    try:
        selected = await loc.select_option(timeout=timeout, **kwargs)
    except Exception as e:
        return f"(no se pudo select_option en '{selector}'[{nth}]: {e})"
    return f"select_option ok: {selector}[{nth}] → seleccionado: {selected}"


# ──────────────────────────────────────────────────────────────────────────
# Primitivas de mouse de bajo nivel (trusted, vía page.mouse.*) — para lo que
# click/fill no cubren: drag de scrollbars/sliders, drag-to-pan, drag&drop,
# wheel real (path del compositor), hover desacoplado. Todas gateadas por
# allow_interact (sintetizan input trusted que puede mutar estado).
# ──────────────────────────────────────────────────────────────────────────
async def _resolve_point(page, spec):
    """spec → (x, y) en coords del viewport. spec puede ser:
      - {"x": .., "y": ..}                  coordenada absoluta del viewport
      - {"selector": .., "nth"?, "offset_x"?, "offset_y"?}
        centro del bounding box del elemento (o esquina top-left + offset si se pasa).
    Devuelve None si no se pudo resolver (selector sin match / sin box)."""
    if not isinstance(spec, dict):
        return None
    if spec.get("x") is not None and spec.get("y") is not None:
        return float(spec["x"]), float(spec["y"])
    sel = spec.get("selector")
    if not sel:
        return None
    nth = int(spec.get("nth", 0))
    loc = page.locator(sel).nth(nth)
    try:
        await loc.scroll_into_view_if_needed(timeout=3000)
    except Exception:
        pass
    box = await loc.bounding_box()
    if not box:
        return None
    ox, oy = spec.get("offset_x"), spec.get("offset_y")
    x = box["x"] + (float(ox) if ox is not None else box["width"] / 2)
    y = box["y"] + (float(oy) if oy is not None else box["height"] / 2)
    return x, y


async def _tool_mouse(arguments: dict) -> str:
    if not args.allow_interact:
        return _interact_forbidden("mouse")
    page = await _ensure_page(arguments.get("tab"))
    action = arguments.get("action")
    if action not in ("down", "up", "move"):
        return "mouse: 'action' debe ser 'down' | 'up' | 'move'"
    button = arguments.get("button", "left")
    x, y = arguments.get("x"), arguments.get("y")
    has_xy = x is not None and y is not None
    try:
        if has_xy:
            await page.mouse.move(float(x), float(y))
        elif action == "move":
            return "mouse move: pasá 'x' e 'y' (coords del viewport)"
        if action == "down":
            await page.mouse.down(button=button)
        elif action == "up":
            await page.mouse.up(button=button)
    except Exception as e:
        return f"(mouse {action} error: {e})"
    pos = f" @ ({float(x):.0f},{float(y):.0f})" if has_xy else " (posición actual)"
    return f"mouse {action}{pos} button={button} ok"


async def _tool_drag(arguments: dict) -> str:
    if not args.allow_interact:
        return _interact_forbidden("drag")
    page = await _ensure_page(arguments.get("tab"))
    frm, to = arguments.get("from"), arguments.get("to")
    if not frm or not to:
        return ("drag: pasá 'from' y 'to' (cada uno {x,y} o {selector[,nth,offset_x,offset_y]}). "
                "Para arrastrar el thumb de un scrollbar/slider usá selector+offset, o coords directas.")
    p_from = await _resolve_point(page, frm)
    if p_from is None:
        return f"(drag: no pude resolver 'from' = {json.dumps(frm, ensure_ascii=False)})"
    p_to = await _resolve_point(page, to)
    if p_to is None:
        return f"(drag: no pude resolver 'to' = {json.dumps(to, ensure_ascii=False)})"
    steps = max(1, int(arguments.get("steps", 12)))
    button = arguments.get("button", "left")
    url0 = page.url
    try:
        await page.mouse.move(p_from[0], p_from[1])
        await page.mouse.down(button=button)
        await page.mouse.move(p_to[0], p_to[1], steps=steps)
        await page.mouse.up(button=button)
    except Exception as e:
        try:
            await page.mouse.up(button=button)  # no dejar el botón "pegado"
        except Exception:
            pass
        return f"(drag error: {e})"
    await _settle_nav(page, url0)
    nav = f" → navegó: {page.url}" if page.url != url0 else ""
    return (f"drag ok: ({p_from[0]:.0f},{p_from[1]:.0f}) → ({p_to[0]:.0f},{p_to[1]:.0f}) "
            f"steps={steps} button={button}{nav}")


async def _tool_scroll(arguments: dict) -> str:
    if not args.allow_interact:
        return _interact_forbidden("scroll")
    page = await _ensure_page(arguments.get("tab"))
    dx = float(arguments.get("delta_x", 0) or 0)
    dy = float(arguments.get("delta_y", 0) or 0)
    if dx == 0 and dy == 0:
        return "scroll: pasá delta_x y/o delta_y en px (+y baja / -y sube, +x derecha / -x izquierda)"
    # el wheel afecta al elemento BAJO el cursor → posicionarlo primero si se indicó dónde
    # (selector o x,y). Sin eso, scrollea lo que esté bajo la última posición del mouse.
    spec = None
    if arguments.get("selector"):
        spec = {"selector": arguments["selector"], "nth": arguments.get("nth", 0)}
    elif arguments.get("x") is not None and arguments.get("y") is not None:
        spec = {"x": arguments["x"], "y": arguments["y"]}
    moved = ""
    if spec is not None:
        pt = await _resolve_point(page, spec)
        if pt is None:
            return f"(scroll: no pude resolver el punto {json.dumps(spec, ensure_ascii=False)})"
        try:
            await page.mouse.move(pt[0], pt[1])
        except Exception as e:
            return f"(scroll: no pude posicionar el mouse: {e})"
        moved = f" sobre ({pt[0]:.0f},{pt[1]:.0f})"
    try:
        await page.mouse.wheel(dx, dy)
        # el wheel real va por el compositor (async): el scroll se commitea en frames siguientes,
        # no al volver de wheel(). Esperar 2 rAF para que la posición ya refleje el scroll cuando
        # el agente mida justo después (sin esto, un read inmediato de scrollTop da el valor viejo).
        await page.evaluate("()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
    except Exception as e:
        return f"(scroll error: {e})"
    return f"scroll ok: wheel(dx={dx:.0f}, dy={dy:.0f}){moved}"


async def _tool_hover(arguments: dict) -> str:
    if not args.allow_interact:
        return _interact_forbidden("hover")
    page = await _ensure_page(arguments.get("tab"))
    selector = arguments.get("selector")
    x, y = arguments.get("x"), arguments.get("y")
    try:
        if selector:
            nth = int(arguments.get("nth", 0))
            timeout = int(arguments.get("timeout_ms", 5000))
            force = bool(arguments.get("force", False))
            loc = page.locator(selector).nth(nth)
            await loc.hover(timeout=timeout, force=force)
            return f"hover ok: {selector}[{nth}]" + _fmt_touch(await _touch_report(loc))
        if x is not None and y is not None:
            await page.mouse.move(float(x), float(y))
            return f"hover ok @ ({float(x):.0f},{float(y):.0f})"
        return "hover: pasá 'selector' (o 'x' e 'y')"
    except Exception as e:
        return f"(hover error: {e})"


def _storage_path(arguments: dict) -> str:
    return os.path.expanduser(arguments.get("path") or os.path.join(_artifact_dir(), "storage-state.json"))


async def _tool_save_storage_state(arguments: dict) -> str:
    # NO muta la page → no gateado por allow_interact. Guarda la sesión a disco para reusarla
    # entre llamadas/arranques (incluso reinicios del proceso MCP).
    engine = _norm_engine(arguments.get("browser") or _active_engine())
    async with _lock:
        if _engine_alive(engine):
            await _capture_storage_engine_locked(engine)
        state = (_state.engines.get(engine) or {}).get("storage_state")
    if state is None:
        return f"(no hay sesión {engine} que guardar: arrancá ese browser con goto y autenticá primero)"
    path = _storage_path(arguments)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(state, f)
    except Exception as e:
        return f"(no se pudo escribir {path}: {e})"
    n_cookies = len(state.get("cookies", []))
    n_origins = len(state.get("origins", []))
    return f"storage_state guardado [{engine}]: {path} ({n_cookies} cookies, {n_origins} origin(s) con localStorage)"


async def _tool_load_storage_state(arguments: dict) -> str:
    path = _storage_path(arguments)
    if not os.path.isfile(path):
        return f"(no existe el archivo: {path})"
    try:
        with open(path, encoding="utf-8") as f:
            state = json.load(f)
    except Exception as e:
        return f"(no se pudo leer {path}: {e})"
    engine = _norm_engine(arguments.get("browser") or _active_engine())
    devs = []
    async with _lock:
        entry = _engine_entry(engine)
        if _engine_alive(engine):
            # storage_state solo se aplica al CREAR el context, no en caliente → hay que recrear
            # los contexts de este engine (uno por device vivo; el browser sigue arriba).
            # El teardown captura el state VIEJO en entry["storage_state"]; lo pisamos con el
            # cargado DESPUÉS, y la recreación lo toma.
            devs = list(entry["contexts"].keys())
            for d in devs:
                await _teardown_context_locked(engine, d)
        entry["storage_state"] = state
        for d in devs:   # mismos devices, ahora autenticados (ctx_kwargs sobrevivió al teardown)
            await _ensure_context_locked(engine, d)
            await _new_tab_locked(engine, d)
        if devs:
            _state.last_activity = time.monotonic()
    n_cookies = len(state.get("cookies", []))
    n_origins = len(state.get("origins", []))
    extra = (f" — context(s) recreado(s) [{', '.join(devs)}]; hacé goto a la app para que el "
             f"localStorage del origin aplique"
             if devs else f" — se aplicará al próximo arranque del browser {engine}")
    return f"storage_state cargado [{engine}]: {path} ({n_cookies} cookies, {n_origins} origin(s)){extra}"


# ──────────────────────────────────────────────────────────────────────────
# Perfil de capacidad: GPU real, calibración de CPU y clases de dispositivo
# ──────────────────────────────────────────────────────────────────────────
_JS_WEBGL_RENDERER = r"""
() => {
  const read = (gl) => {
    const ext = gl.getExtension('WEBGL_debug_renderer_info');
    return {
      renderer: ext ? gl.getParameter(ext.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER),
      vendor: ext ? gl.getParameter(ext.UNMASKED_VENDOR_WEBGL) : gl.getParameter(gl.VENDOR),
      version: gl.getParameter(gl.VERSION),
      max_texture: gl.getParameter(gl.MAX_TEXTURE_SIZE),
    };
  };
  // 1) canvas propio; 2) OffscreenCanvas; 3) un canvas ya vivo de la página (r3f/three ya tienen
  // uno y volver a pedirle el contexto devuelve el mismo). Un solo camino no alcanza: según el
  // backend gráfico, crear un canvas suelto puede no dar contexto y quedarías sin el dato.
  const tries = [
    () => document.createElement('canvas'),
    () => (typeof OffscreenCanvas !== 'undefined' ? new OffscreenCanvas(1, 1) : null),
    ...[...document.querySelectorAll('canvas')].map(c => () => c),
  ];
  let lastErr = null;
  for (const mk of tries) {
    try {
      const c = mk(); if (!c) continue;
      const gl = c.getContext('webgl2') || c.getContext('webgl');
      if (gl) return read(gl);
    } catch (e) { lastErr = String(e); }
  }
  return {error: lastErr || 'sin contexto WebGL disponible'};
}
"""

# Microbenchmark de CPU con la misma forma que el benchmarkIndex de Lighthouse: cuántas veces
# se puede llenar un Uint8Array de 100k en una ventana fija. Sirve para NORMALIZAR: "6x" en tu
# máquina no es "6x" en otra, así que un umbral fijo no es reproducible entre equipos ni en CI.
_JS_BENCH = r"""
(ms) => {
  const start = Date.now();
  let iterations = 0;
  while (Date.now() - start < ms) {
    const arr = new Uint8Array(100000);
    for (let j = 0; j < 100000; j++) arr[j] = j;
    iterations++;
  }
  const seconds = (Date.now() - start) / 1000;
  return Math.round(iterations / 10 / seconds);
}
"""

# Índices de referencia (benchmarkIndex de Lighthouse) de dispositivos reales. Son estimaciones
# de orden de magnitud, no specs: sirven para elegir el multiplicador, no para prometer fidelidad.
_BENCH_TARGETS = {
    "low_end_android":  250,   # Moto G4 / gama de entrada
    "mid_android":      700,   # gama media reciente
    "flagship_mobile": 1600,   # iPhone reciente / Android tope de gama
}


async def _browser_cdp(engine: str):
    """Sesión CDP a nivel BROWSER (no page): necesaria para SystemInfo/Tracing, que son
    dominios del browser. None fuera de chromium."""
    entry = _state.engines.get(engine) or {}
    br = entry.get("browser")
    if br is None or engine not in _CHROMIUM_FAMILY:
        return None
    try:
        return await br.new_browser_cdp_session()
    except Exception:
        return None


async def _tool_gpu_info(arguments: dict) -> str:
    """El renderer REAL. Headless suele caer a SwiftShader (rasterización por CPU) sin avisar,
    y entonces todo FPS de canvas/WebGL medido es el de una GPU por software — ni tu desktop
    ni un celu. Sin este dato las mediciones gráficas no son interpretables."""
    page = await _ensure_page(arguments.get("tab"))
    gl = await page.evaluate(_JS_WEBGL_RENDERER)
    renderer = gl.get("renderer") if isinstance(gl, dict) else None
    if renderer:
        _state.gpu_renderer = renderer
    lines = [f"webgl_renderer: {renderer or gl.get('error', 'n/a')}",
             f"webgl_vendor: {gl.get('vendor', 'n/a')}",
             f"webgl_version: {gl.get('version', 'n/a')}",
             f"gpu_tier_pedido: {_state.gpu_tier_current}",
             f"backend_real: {_gpu_short(renderer or '')}"]

    engine = _active_engine()
    cdp = await _browser_cdp(engine)
    # featureStatus del browser: es la fuente AUTORITATIVA. El renderer de WebGL puede no estar
    # disponible (según backend, un canvas suelto a veces no da contexto) y en ese caso no se
    # puede decidir nada mirando solo WebGL.
    feat_sw = None
    if cdp is not None:
        try:
            info = await cdp.send("SystemInfo.getInfo")
            feats = (info.get("gpu") or {}).get("featureStatus") or {}
            accel = [k for k, v in feats.items() if isinstance(v, str) and v.startswith("enabled")]
            soft = [k for k, v in feats.items() if isinstance(v, str) and "software" in v]
            lines.append(f"acelerado_por_gpu: {', '.join(accel) if accel else '(nada)'}")
            if soft:
                lines.append(f"por_software: {', '.join(soft)}")
            key = [k for k in ("gpu_compositing", "rasterization", "webgl") if k in feats]
            if key:
                feat_sw = all("software" in str(feats[k]) for k in key)
                # sin renderer de WebGL, esto es lo que alimenta status()
                if not renderer:
                    _state.gpu_renderer = "software (featureStatus)" if feat_sw else "hardware (featureStatus)"
        except Exception:
            pass
        try:
            await cdp.detach()
        except Exception:
            pass

    sw = feat_sw if feat_sw is not None else (_gpu_short(renderer or "") == "software")
    if sw:
        lines.append(
            "\nveredicto: SIN GPU real — se rasteriza por CPU (SwiftShader). Los FPS de canvas/"
            "WebGL/blur medidos acá NO representan tu desktop. Como proxy de una GPU móvil pobre "
            "es útil, pero sabelo: es una coincidencia, no una calibración. "
            "Para GPU real: set_mode(gpu_tier='hardware') (requiere driver/display; puede no lograrse).")
    else:
        lines.append("\nveredicto: GPU acelerada — las mediciones gráficas reflejan hardware real. "
                     "Para simular una GPU móvil pobre: set_mode(gpu_tier='software').")
    return "\n".join(lines)


async def _tool_calibrate(arguments: dict) -> str:
    """Mide la CPU del host y traduce un dispositivo objetivo a un multiplicador concreto.
    Sin esto, 'cpu 6x' significa cosas distintas en cada máquina y ningún umbral es portable."""
    page = await _ensure_page(arguments.get("tab"))
    ms = max(200, min(3000, int(arguments.get("duration_ms", 700))))
    tid = _tab_of(page)
    klass = _tab_class(tid)
    # medir SIEMPRE sin throttling: queremos el host, no el host ya ralentizado.
    cdp = await _cdp_of(page)
    if cdp is not None:
        try:
            await cdp.send("Emulation.setCPUThrottlingRate", {"rate": 1})
        except Exception:
            pass
    idx = await page.evaluate(_JS_BENCH, ms)
    if cdp is not None and klass != _DEFAULT_CLASS:
        try:
            await cdp.send("Emulation.setCPUThrottlingRate",
                           {"rate": float(_DEVICE_CLASSES[klass]["cpu"])})
        except Exception:
            pass
    _state.bench_index = idx

    lines = [f"host_benchmark_index: {idx}  (referencia: desktop típico 1000-2000)",
             f"cpu_cores_host: {os.cpu_count()}",
             "",
             "multiplicador necesario para emular cada dispositivo en ESTA máquina:"]
    for name, target in _BENCH_TARGETS.items():
        rate = round(idx / target, 1)
        lines.append(f"  {name:<16} idx≈{target:<5} → cpu {rate}x")
    lines.append("")
    lines.append("clases actuales del MCP (multiplicador FIJO) y a qué dispositivo equivalen acá:")
    for name, prof in _DEVICE_CLASSES.items():
        if prof["cpu"] == 1:
            continue
        eq = round(idx / prof["cpu"])
        closest = min(_BENCH_TARGETS.items(), key=lambda kv: abs(kv[1] - eq))
        lines.append(f"  {name:<9} cpu {prof['cpu']}x → idx≈{eq} (≈{closest[0]})")
    lines.append("")
    lines.append("Si una clase no cae donde querés, pasá cpu_rate a mano: "
                 "set_device_class(name='low_end', cpu_rate=<x>).")
    return "\n".join(lines)


async def _tool_set_device_class(arguments: dict) -> str:
    """Fija la clase de dispositivo (capacidad) de una tab. Pegajosa: sobrevive navegaciones."""
    name = arguments.get("name")
    if name is None:
        rows = [f"  {k:<9} cpu {v['cpu']}x · red {v['net']} · {v['cores'] or 'host'} cores · "
                f"{v['mem'] or 'host'}GB — {v['about']}" for k, v in _DEVICE_CLASSES.items()]
        return ("device_class emula la CAPACIDAD (device emula la FORMA). Clases:\n"
                + "\n".join(rows)
                + f"\n\nactiva en la tab: {_tab_class(_state.active)}")
    klass = _norm_class(name)
    page = await _ensure_page(arguments.get("tab"))
    notes = await _set_tab_class(page, klass)

    # override manual del multiplicador (lo que sugiere calibrate)
    rate = arguments.get("cpu_rate")
    if rate is not None:
        cdp = await _cdp_of(page)
        if cdp is None:
            notes.append("cpu_rate ignorado: requiere chromium o chrome")
        else:
            try:
                await cdp.send("Emulation.setCPUThrottlingRate", {"rate": float(rate)})
                notes.append(f"cpu_rate override: {rate}x (pisa el {_DEVICE_CLASSES[klass]['cpu']}x "
                             f"de la clase hasta el próximo cambio de clase)")
            except Exception as e:
                notes.append(f"cpu_rate falló: {e}")

    prof = _DEVICE_CLASSES[klass]
    out = [f"device_class: {klass} en tab {_tab_of(page)} — {prof['about']}",
           f"cpu: {prof['cpu']}x · red: {prof['net']} · cores: {prof['cores'] or 'host'} · "
           f"deviceMemory: {prof['mem'] or 'host'}GB"]
    if prof["mem"]:
        out.append("(deviceMemory aplica desde la próxima navegación: el documento vivo ya lo leyó)")
    out.append("recordá: esto NO toca la GPU. Si el jank es por blur/WebGL, usá gpu_tier.")
    out += [f"⚠ {n}" for n in notes]
    return "\n".join(out)


# ──────────────────────────────────────────────────────────────────────────
# Gestos de compositor + conteo de frames del lado del browser
# ──────────────────────────────────────────────────────────────────────────
async def _gesture_scroll(page, distance_px: int, duration_ms: int,
                          launch: bool = False, blocking: bool = True):
    """Scroll REAL por el compositor vía CDP Input.synthesizeScrollGesture (gesto táctil con
    fling), en vez de window.scrollBy desde JS. La diferencia importa: el scrollBy corre en el
    main thread y nunca toca el camino que un dedo recorre en un celu — justo el que se rompe
    cuando hay listeners touch/wheel no-passive. Devuelve (ok, nota)."""
    cdp = await _cdp_of(page)
    if cdp is None:
        return False, "no disponible (requiere chromium o chrome) → fallback a window.scrollBy (main thread)"
    try:
        vp = page.viewport_size or {"width": args.viewport_w, "height": args.viewport_h}
        speed = max(100, int(distance_px / max(0.1, duration_ms / 1000)))
        params = {
            "x": vp["width"] // 2, "y": vp["height"] // 2,
            "yDistance": -abs(distance_px),          # negativo = contenido sube = scroll hacia abajo
            "gestureSourceType": "touch",
            "speed": speed,
        }
        coro = cdp.send("Input.synthesizeScrollGesture", params)
        if blocking:
            await coro
        else:
            # el gesto corre mientras medimos: si esperáramos su fin, mediríamos la página quieta.
            asyncio.create_task(_swallow(coro))
        return True, f"touch fling real por el compositor ({distance_px}px @ {speed}px/s)"
    except Exception as e:
        return False, f"falló ({e}) → fallback a window.scrollBy"


async def _swallow(coro):
    try:
        await coro
    except Exception:
        pass


async def _measure_frames(page, duration_ms: int, action: str, scroll_px: int):
    """Cuenta frames dibujados/dropeados leyendo el trace del COMPOSITOR. Devuelve (dict|None, nota).
    Es más fiel que rAF bajo throttling: el contador rAF vive en el main thread ralentizado y
    compite con la misma página que está midiendo."""
    engine = _active_engine()
    cdp = await _browser_cdp(engine)
    if cdp is None:
        return None, "requiere chromium o chrome (usa el tracing del browser)"

    events = []
    done = asyncio.Event()
    cdp.on("Tracing.dataCollected", lambda p: events.extend(p.get("value") or []))
    cdp.on("Tracing.tracingComplete", lambda p: done.set())
    try:
        await cdp.send("Tracing.start", {
            "transferMode": "ReportEvents",
            # devtools.timeline se incluye solo para poder sembrar el marcador de abajo.
            "traceConfig": {"recordMode": "recordAsMuchAsPossible",
                            "includedCategories": ["devtools.timeline",
                                                   "disabled-by-default-devtools.timeline.frame"]},
        })
    except Exception as e:
        try:
            await cdp.detach()
        except Exception:
            pass
        return None, f"no se pudo arrancar el tracing: {e}"

    # El tracing es del BROWSER entero: con varias tabs vivas los frames de todas caen en el
    # mismo trace y el conteo se suma (3 tabs ⇒ "180fps"). Cada tab corre en su propio proceso
    # de renderer, así que sembramos un marcador desde ESTA page para descubrir su pid y quedarnos
    # solo con sus frames.
    marker = f"__wp_frames_{_tab_of(page)}__"
    try:
        await page.evaluate("(m)=>console.timeStamp(m)", marker)
    except Exception:
        marker = None

    note = ""
    if action == "touch_scroll":
        ok, note = await _gesture_scroll(page, scroll_px, duration_ms, blocking=False)
        if not ok:
            await page.evaluate("(px)=>window.scrollBy(0,px)", scroll_px)
    elif action == "scroll":
        await page.evaluate("(px)=>window.scrollBy(0,px)", scroll_px)
        note = "window.scrollBy (main thread — no ejercita el path táctil)"
    else:
        note = "sin acción (idle)"
    await page.wait_for_timeout(duration_ms)

    try:
        await cdp.send("Tracing.end")
        await asyncio.wait_for(done.wait(), timeout=20)
    except Exception:
        pass
    try:
        await cdp.detach()
    except Exception:
        pass

    # localizar el pid del renderer de esta tab por el marcador sembrado arriba
    pid = None
    if marker:
        for e in events:
            if e.get("name") == "TimeStamp" and marker in json.dumps(e.get("args") or {}):
                pid = e.get("pid")
                break
    scoped = [e for e in events if pid is None or e.get("pid") == pid]
    if pid is None:
        others = len([t for t in _state.tabs if t != _tab_of(page)])
        if others:
            note += (f" · ⚠ no pude aislar el proceso de esta tab: el conteo puede incluir los "
                     f"frames de las otras {others} tab(s) abiertas")

    drawn = sum(1 for e in scoped if e.get("name") == "DrawFrame")
    dropped = sum(1 for e in scoped if e.get("name") == "DroppedFrame")
    committed = sum(1 for e in scoped if e.get("name") == "Commit")
    total = drawn + dropped
    if total == 0:
        return None, (note + " · el trace no trajo eventos de frame (¿página totalmente quieta?)")
    return {"drawn": drawn, "dropped": dropped, "commits": committed, "total": total,
            "pct": round(100 * dropped / total),
            "fps": round(drawn / (duration_ms / 1000), 1)}, note


async def _tool_frame_stats(arguments: dict) -> str:
    page = await _ensure_page(arguments.get("tab"), device_class=arguments.get("device_class"))
    duration = int(arguments.get("duration_ms", 3000))
    r, note = await _measure_frames(page, duration, arguments.get("action", "touch_scroll"),
                                    int(arguments.get("scroll_px", 2000)))
    if r is None:
        return (f"{_class_tag(page)}\n(sin datos: {note})\n"
                f"Alternativa: measure_fps (cuenta por requestAnimationFrame).")
    verdict = "smooth" if r["pct"] < 5 else ("degraded" if r["pct"] < 20 else "janky")
    return (f"{_class_tag(page)}\n"
            f"compositor_fps: {r['fps']}\n"
            f"frames: {r['drawn']} dibujados / {r['dropped']} dropeados ({r['pct']}% perdidos)\n"
            f"commits: {r['commits']}\n"
            f"verdict: {verdict}\n"
            f"gesture: {note}\n"
            f"(medido por el compositor del browser — no lo afecta el CPU throttling del renderer)")


async def _tool_scroll_gesture(arguments: dict) -> str:
    if not args.allow_interact:
        return _interact_forbidden("scroll_gesture")
    page = await _ensure_page(arguments.get("tab"), device_class=arguments.get("device_class"))
    px = int(arguments.get("distance_px", 1500))
    dur = int(arguments.get("duration_ms", 500))
    ok, note = await _gesture_scroll(page, px, dur, blocking=True)
    y = await page.evaluate("window.scrollY")
    return f"scroll_gesture: {note}\nscrollY ahora: {round(y)}" if ok else f"scroll_gesture: {note}"


# ──────────────────────────────────────────────────────────────────────────
# Auditoría de causas de jank móvil (diagnóstico, no solo síntoma)
# ──────────────────────────────────────────────────────────────────────────
# Se instala ANTES del load para poder interceptar addEventListener: los listeners no-passive
# de touch/wheel son la causa clásica de scroll trabado en celu que en desktop no se nota,
# y solo se ven si estás mirando cuando se registran.
_JS_LISTENER_PROBE = r"""
(() => {
  if (window.__wpProbe) return;
  const blocking = ['touchstart','touchmove','wheel','mousewheel'];
  const hits = [];
  const orig = EventTarget.prototype.addEventListener;
  EventTarget.prototype.addEventListener = function (type, fn, opts) {
    try {
      if (blocking.includes(type)) {
        const passive = (opts && typeof opts === 'object') ? opts.passive : undefined;
        if (passive !== true) {
          let tgt = 'other';
          if (this === window) tgt = 'window';
          else if (this === document) tgt = 'document';
          else if (this === document.body) tgt = 'body';
          else if (this && this.tagName) tgt = this.tagName.toLowerCase() +
            (this.className && typeof this.className === 'string'
              ? '.' + this.className.trim().split(/\s+/).slice(0,2).join('.') : '');
          hits.push({type, target: tgt, passive: passive === undefined ? 'default' : passive,
                     stack: (new Error().stack || '').split('\n').slice(2,4).join(' | ').slice(0,220)});
        }
      }
    } catch (e) {}
    return orig.call(this, type, fn, opts);
  };
  window.__wpProbe = hits;
})();
"""

_JS_MOBILE_AUDIT = r"""
() => {
  const vw = innerWidth, vh = innerHeight, dpr = devicePixelRatio || 1;
  const vpArea = vw * vh;
  const all = [...document.querySelectorAll('*')];
  const sel = (e) => {
    const c = (e.className && typeof e.className === 'string')
      ? '.' + e.className.trim().split(/\s+/).slice(0,2).join('.') : '';
    return e.tagName.toLowerCase() + (e.id ? '#' + e.id : c);
  };
  const areaOf = (e) => { const r = e.getBoundingClientRect(); return Math.max(0, r.width) * Math.max(0, r.height); };

  // 1. blur / backdrop-filter: el asesino nº1 en GPU móvil. Lo que importa es el ÁREA, no el conteo.
  const blurs = [];
  for (const e of all) {
    const s = getComputedStyle(e);
    const bd = s.backdropFilter && s.backdropFilter !== 'none' ? s.backdropFilter : null;
    const fl = s.filter && s.filter.includes('blur') ? s.filter : null;
    if (!bd && !fl) continue;
    const a = areaOf(e);
    if (a < 100) continue;
    const m = (bd || fl).match(/blur\(([\d.]+)px\)/);
    blurs.push({sel: sel(e), kind: bd ? 'backdrop-filter' : 'filter', radius: m ? +m[1] : null,
                area_vp: +(a / vpArea).toFixed(2)});
  }
  blurs.sort((a, b) => b.area_vp - a.area_vp);

  // 2. animaciones que NO son transform/opacity → cada frame dispara layout o paint.
  const badProps = new Set();
  const animBad = [], animGood = [];
  try {
    for (const an of document.getAnimations()) {
      const eff = an.effect; if (!eff || !eff.getKeyframes) continue;
      const props = new Set();
      for (const kf of eff.getKeyframes())
        for (const k of Object.keys(kf))
          if (!['offset','composite','computedOffset','easing'].includes(k)) props.add(k);
      const t = eff.target ? sel(eff.target) : '?';
      const bad = [...props].filter(p => !['transform','opacity','filter','backdropFilter'].includes(p));
      if (bad.length) { bad.forEach(p => badProps.add(p)); animBad.push({sel: t, props: bad.slice(0,4)}); }
      else animGood.push(t);
    }
  } catch (e) {}

  // transiciones CSS declaradas sobre props que disparan layout.
  // Solo elementos REALMENTE renderizados: head/meta/link también heredan un `* {transition}`
  // y contarlos infla el número con ruido que no cuesta un solo frame.
  const NON_VISUAL = new Set(['HEAD','META','LINK','SCRIPT','STYLE','TITLE','BASE','NOSCRIPT']);
  const layoutProps = ['width','height','top','left','right','bottom','margin','padding','font-size'];
  const transBad = [];
  let transAll = 0;
  for (const e of all) {
    if (NON_VISUAL.has(e.tagName) || !e.getClientRects().length) continue;
    const s = getComputedStyle(e);
    if (!s.transitionProperty || s.transitionProperty === 'none') continue;
    const props = s.transitionProperty.split(',').map(x => x.trim());
    if (props.includes('all')) transAll++;
    const bad = props.filter(p => p === 'all' || layoutProps.some(l => p === l || p.startsWith(l + '-')));
    if (bad.length) transBad.push({sel: sel(e), props: bad.slice(0,3)});
  }

  // 3. will-change: cada uno promueve a capa propia → memoria de GPU. En celu es finita.
  const wc = all.filter(e => { const w = getComputedStyle(e).willChange; return w && w !== 'auto'; })
                .map(e => ({sel: sel(e), value: getComputedStyle(e).willChange}));

  // 4. imágenes sobredimensionadas: el decode se paga en CPU y en un celu duele.
  const imgs = [];
  for (const im of document.images) {
    if (!im.naturalWidth || !im.clientWidth) continue;
    const ratio = im.naturalWidth / (im.clientWidth * dpr);
    if (ratio > 1.6) imgs.push({src: (im.currentSrc || im.src).split('/').pop().slice(0, 48),
                                natural: im.naturalWidth + 'x' + im.naturalHeight,
                                shown: Math.round(im.clientWidth) + 'x' + Math.round(im.clientHeight),
                                waste: +ratio.toFixed(1)});
  }
  imgs.sort((a, b) => b.waste - a.waste);

  // 5. canvas: el fill rate se paga por píxel FÍSICO. A dpr 3 un canvas full-screen son 9x los píxeles.
  const canv = [...document.querySelectorAll('canvas')].map(c => {
    const r = c.getBoundingClientRect();
    return {px: c.width * c.height, buffer: c.width + 'x' + c.height,
            css: Math.round(r.width) + 'x' + Math.round(r.height),
            mpx: +((c.width * c.height) / 1e6).toFixed(2)};
  });

  // 6. filtros SVG (feGaussianBlur y amigos): rasterizados por CPU en muchos móviles.
  const svgFilters = document.querySelectorAll('svg filter').length;
  const svgBlur = document.querySelectorAll('svg feGaussianBlur, svg feDropShadow').length;
  const svgAnim = document.querySelectorAll('svg animate, svg animateTransform, svg animateMotion').length;

  // 7. sombras grandes: box-shadow con blur alto es paint caro cada frame si se anima.
  const shadows = [];
  for (const e of all) {
    const s = getComputedStyle(e).boxShadow;
    if (!s || s === 'none') continue;
    const m = s.match(/(\d+)px\s+(\d+)px/g);
    const radius = Math.max(...(s.match(/\d+px/g) || ['0px']).map(x => parseInt(x)));
    if (radius >= 40 && areaOf(e) > vpArea * 0.05) shadows.push({sel: sel(e), radius});
  }

  // 8. fixed/sticky: cada uno fuerza capa y en scroll móvil se recompone.
  const fixed = all.filter(e => ['fixed','sticky'].includes(getComputedStyle(e).position)).length;

  return {
    dom_nodes: all.length, dpr, viewport: vw + 'x' + vh,
    blur: {count: blurs.length, top: blurs.slice(0, 6),
           total_area_vp: +blurs.reduce((s, b) => s + b.area_vp, 0).toFixed(1)},
    animations: {bad: animBad.slice(0, 8), bad_count: animBad.length,
                 good_count: animGood.length, bad_props: [...badProps]},
    transitions_layout: {count: transBad.length, all_count: transAll, top: transBad.slice(0, 6)},
    will_change: {count: wc.length, top: wc.slice(0, 6)},
    oversized_images: {count: imgs.length, top: imgs.slice(0, 5)},
    canvas: canv,
    svg: {filters: svgFilters, blur_filters: svgBlur, smil_animations: svgAnim,
          nodes: document.querySelectorAll('svg *').length},
    big_shadows: {count: shadows.length, top: shadows.slice(0, 4)},
    fixed_sticky: fixed,
    listeners: window.__wpProbe || null,
  };
}
"""


async def _tool_mobile_perf_audit(arguments: dict) -> str:
    """Busca las CAUSAS típicas de jank en móvil. measure_fps dice que está lento;
    esto dice qué lo está poniendo lento."""
    page = await _ensure_page(arguments.get("tab"), device_class=arguments.get("device_class"))
    # el probe de listeners tiene que estar puesto antes de que la página registre los suyos
    reload_first = arguments.get("reload", True)
    if reload_first:
        try:
            await page.context.add_init_script(_JS_LISTENER_PROBE)
        except Exception:
            pass
        try:
            await page.reload(wait_until="load")
            await _reapply_class(page)
            await page.wait_for_timeout(int(arguments.get("settle_ms", 1200)))
        except Exception:
            pass

    r = await page.evaluate(_JS_MOBILE_AUDIT)
    L, findings = [], []
    L.append(_class_tag(page))
    L.append(f"url: {page.url}")
    L.append(f"dom_nodes: {r['dom_nodes']} · viewport: {r['viewport']} · dpr: {r['dpr']}")
    L.append("")

    # ── listeners no-passive ──
    lis = r.get("listeners")
    if lis is None:
        L.append("listeners_bloqueantes: (no medido — el probe se instala en el reload; "
                 "corré con reload=true)")
    elif lis:
        L.append(f"🔴 listeners NO-passive que bloquean el scroll: {len(lis)}")
        for h in lis[:6]:
            L.append(f"   {h['type']} en {h['target']} (passive={h['passive']})")
            if h.get("stack"):
                L.append(f"      ↳ {h['stack']}")
        findings.append(f"{len(lis)} listener(s) touch/wheel no-passive: el compositor tiene que "
                        f"esperar al JS antes de scrollear. Es LA causa de scroll trabado en celu "
                        f"que en desktop no se nota. Fix: {{passive:true}} en addEventListener")
    else:
        L.append("✅ listeners touch/wheel: todos passive (el scroll no espera al JS)")
    L.append("")

    # ── blur ──
    b = r["blur"]
    if b["count"]:
        L.append(f"blur / backdrop-filter: {b['count']} elemento(s), "
                 f"área total ≈ {b['total_area_vp']}x el viewport")
        for x in b["top"]:
            L.append(f"   {x['sel']} — {x['kind']} radius={x['radius']}px, "
                     f"área={x['area_vp']}x viewport")
        if b["total_area_vp"] >= 1.0:
            findings.append(f"blur sobre ≈{b['total_area_vp']}x el área del viewport. En GPU móvil "
                            f"el blur se paga por píxel y por frame: es el motivo nº1 de stutter "
                            f"que no aparece en desktop. Fix: menos radio, menos área, o reemplazar "
                            f"backdrop-filter por una capa semitransparente")
    else:
        L.append("blur / backdrop-filter: ninguno")

    # ── animaciones ──
    a = r["animations"]
    L.append("")
    L.append(f"animaciones activas: {a['good_count']} en transform/opacity (baratas), "
             f"{a['bad_count']} en otras props")
    if a["bad_count"]:
        for x in a["bad"][:6]:
            L.append(f"   ⚠ {x['sel']} anima {', '.join(x['props'])}")
        findings.append(f"{a['bad_count']} animación(es) sobre {', '.join(a['bad_props'][:5])}: "
                        f"cada frame dispara layout o paint en vez de ir por el compositor. "
                        f"Fix: pasarlas a transform/opacity")
    t = r["transitions_layout"]
    if t["count"]:
        L.append(f"   transiciones CSS sobre props de layout: {t['count']} elemento(s) visibles "
                 f"({t.get('all_count', 0)} con `transition: all`)")
        for x in t["top"][:4]:
            L.append(f"      {x['sel']}: transition {', '.join(x['props'])}")
        if t.get("all_count", 0) > 50:
            findings.append(f"{t['all_count']} elementos visibles con `transition: all` (regla global "
                            f"tipo `* {{transition:all}}`): cualquier cambio de estilo se vuelve "
                            f"animable, incluidos los que disparan layout. Fix: acotar la transición "
                            f"a las props que de verdad animás")

    # ── capas ──
    L.append("")
    wc = r["will_change"]
    L.append(f"will-change: {wc['count']} elemento(s) · position fixed/sticky: {r['fixed_sticky']}")
    if wc["count"] > 12:
        findings.append(f"{wc['count']} elementos con will-change: cada uno promueve una capa y "
                        f"consume memoria de GPU, que en un celu es escasa. Fix: aplicarlo solo "
                        f"mientras dura la animación, no permanente")

    # ── canvas ──
    if r["canvas"]:
        L.append("")
        for c in r["canvas"]:
            L.append(f"canvas: buffer {c['buffer']} ({c['mpx']} Mpx) mostrado a {c['css']}")
        big = [c for c in r["canvas"] if c["mpx"] > 1.5]
        if big:
            findings.append(f"canvas de {big[0]['mpx']} Mpx: el fill rate se paga por píxel físico. "
                            f"En un celu a dpr 2-3 esto se multiplica. Fix: capar el "
                            f"devicePixelRatio del renderer (en three.js: setPixelRatio(min(dpr,2)))")

    # ── svg ──
    s = r["svg"]
    if s["nodes"]:
        L.append("")
        L.append(f"svg: {s['nodes']} nodos · {s['filters']} filtros "
                 f"({s['blur_filters']} de blur/shadow) · {s['smil_animations']} animaciones SMIL")
        if s["blur_filters"]:
            findings.append(f"{s['blur_filters']} filtro(s) SVG de blur/drop-shadow: muchos móviles "
                            f"los rasterizan por CPU. Fix: pre-rasterizar a imagen o quitar el filtro")
        if s["smil_animations"] > 10:
            findings.append(f"{s['smil_animations']} animaciones SMIL: SMIL no va por el compositor "
                            f"y su soporte móvil es irregular. Fix: pasarlas a CSS/WAAPI")

    # ── imágenes ──
    im = r["oversized_images"]
    if im["count"]:
        L.append("")
        L.append(f"imágenes sobredimensionadas: {im['count']}")
        for x in im["top"]:
            L.append(f"   {x['src']}: {x['natural']} mostrada a {x['shown']} ({x['waste']}x)")
        findings.append(f"{im['count']} imagen(es) servidas mucho más grandes de lo que se muestran: "
                        f"el decode cuesta CPU y memoria en el celu. Fix: srcset/sizes")

    sh = r["big_shadows"]
    if sh["count"]:
        L.append("")
        L.append(f"box-shadow de radio grande sobre áreas grandes: {sh['count']} "
                 f"({', '.join(x['sel'] for x in sh['top'])})")

    L.append("")
    L.append("─" * 60)
    if findings:
        L.append(f"HALLAZGOS ({len(findings)}), del más probable al menos:")
        for i, f in enumerate(findings, 1):
            L.append(f"{i}. {f}")
    else:
        L.append("Sin causas estructurales evidentes de jank móvil. "
                 "Si igual stutea, medí con frame_stats en device_class='low_end' "
                 "y revisá el costo por frame del JS con long_tasks.")
    return "\n".join(L)


async def _tool_perf_matrix(arguments: dict) -> str:
    """La misma página medida en varias clases de dispositivo, lado a lado. Responde
    directamente '¿en qué punto se rompe?' — que es lo que no se ve midiendo solo en desktop."""
    url = arguments.get("url")
    classes = arguments.get("classes") or ["desktop", "mid", "low_end"]
    classes = [_norm_class(c) for c in classes]
    device = arguments.get("device")
    action = arguments.get("action", "touch_scroll")
    dur = int(arguments.get("duration_ms", 2500))
    scroll_px = int(arguments.get("scroll_px", 2000))
    engine = arguments.get("browser") or "chromium"
    if engine not in _CHROMIUM_FAMILY:
        return f"perf_matrix: browser='{engine}' no sirve (el throttling va por CDP): chromium o chrome."

    rows = []
    for klass in classes:
        page = await _ensure_page(browser=engine, device=device, device_class=klass)
        if url:
            try:
                await page.goto(_resolve_url(url), wait_until="load")
                await _reapply_class(page)
                await page.wait_for_timeout(600)
            except Exception as e:
                rows.append({"class": klass, "error": str(e)[:80]})
                continue
        try:
            await page.evaluate("()=>window.scrollTo(0,0)")
        except Exception:
            pass

        # el conteo autoritativo es el del compositor; rAF queda como respaldo si no hay trace
        frames, _note = await _measure_frames(page, dur, action, scroll_px)
        fps = await page.evaluate(_JS_MEASURE_FPS, {"action": "none", "selector": None,
                                                    "duration_ms": 900, "scroll_px": scroll_px})
        lt = await page.evaluate(_JS_LONG_TASKS, {"duration_ms": 1200, "action": "none",
                                                  "scroll_px": scroll_px})
        rows.append({
            "class": klass, "tab": _tab_of(page),
            "cfps": frames["fps"] if frames else None,
            "drop": frames["pct"] if frames else None,
            "fps": fps.get("avg_fps", 0), "jank": fps.get("jank", 0),
            "worst": fps.get("worst_ms", 0),
            "blocked": lt.get("total_blocked_ms", 0), "loaf": lt.get("loaf", 0),
        })

    dev_label = device or "desktop"
    gpu = _gpu_short(_state.gpu_renderer or "") if _state.gpu_renderer else "? (corré gpu_info)"
    out = [f"perf_matrix · url={url or '(la ya cargada)'} · device={dev_label} · "
           f"action={action} · gpu={gpu}", ""]
    out.append(f"{'clase':<10} {'cpu':>5} {'cFPS':>6} {'drop%':>6} {'rAFfps':>7} {'jank':>5} "
               f"{'worst':>7} {'blocked':>8} {'loaf':>5}  veredicto")
    out.append("─" * 82)
    for r in rows:
        if r.get("error"):
            out.append(f"{r['class']:<10} ERROR: {r['error']}")
            continue
        cpu = f"{_DEVICE_CLASSES[r['class']]['cpu']}x"
        drop = r["drop"]
        # el veredicto se decide por el compositor (drop%) cuando hay trace: el rAF puede decir
        # 60fps mientras el compositor está perdiendo frames, que es lo que el usuario siente.
        if drop is not None:
            v = "smooth" if drop < 5 else ("degraded" if drop < 20 else "janky")
        else:
            v = ("smooth" if r["fps"] >= 55 and r["jank"] == 0
                 else "janky" if r["jank"] >= 3 or r["worst"] > 80 else "degraded")
        cf = f"{r['cfps']}" if r["cfps"] is not None else "n/a"
        dp = f"{drop}%" if drop is not None else "n/a"
        out.append(f"{r['class']:<10} {cpu:>5} {cf:>6} {dp:>6} {r['fps']:>7} {r['jank']:>5} "
                   f"{r['worst']:>7} {r['blocked']:>8} {r['loaf']:>5}  {v}")
    out.append("")
    out.append("cFPS/drop% = compositor (lo que se siente) · rAFfps/jank = main thread · "
               "blocked = ms de main thread bloqueado")
    ok = [r for r in rows if not r.get("error")]
    if len(ok) >= 2:
        def bad(r):
            return (r["drop"] is not None and r["drop"] >= 5) or r["fps"] < 50 or r["jank"] >= 3
        first_bad = next((r for r in ok if bad(r)), None)
        out.append("")
        if first_bad:
            out.append(f"→ se rompe en '{first_bad['class']}'. Para saber POR QUÉ: "
                       f"mobile_perf_audit(tab='{first_bad['tab']}')")
        else:
            out.append("→ aguanta todas las clases probadas. Si igual stutea en el celu real, el "
                       "cuello es GPU (probá set_mode(gpu_tier='software')) o térmico (no simulable).")
    out.append("(cada clase vive en su propia tab: siguen abiertas para inspeccionarlas)")
    return "\n".join(out)


# ──────────────────────────────────────────────────────────────────────────
# Medios: cambiar los de una tab y ver los dispositivos (página + equipo)
# ──────────────────────────────────────────────────────────────────────────
async def _tool_set_media(arguments: dict) -> str:
    media = _norm_media(arguments.get("media"))
    if media is None:
        return "set_media: pasá `media` ({camera, microphone, video_file?, audio_file?})."
    page = await _ensure_page(arguments.get("tab"))
    tid = _tab_of(page)
    info = _state.tabs[tid]
    old = info.get("media")
    if _media_real_kinds(old) != _media_real_kinds(media):
        return (f"set_media: lo real vive en un context propio con el permiso concedido, así que no se "
                f"prende ni se apaga en una tab abierta ({_media_tag(old)} → {_media_tag(media)}). "
                f"Abrí otra con open_tab(media=...).")
    info["media"] = media
    if old is None:
        await _install_media(page, tid)
        return (f"{tid}: media={_media_tag(media)} — rige desde la próxima carga (el documento vivo no "
                f"tiene el shim): reload o goto.")
    ended = await page.evaluate(
        "(c) => { const m = globalThis.__webprobeMedia; return m && m.apply ? m.apply(c) : -1 }",
        _media_public(media))
    out = f"{tid}: media={_media_tag(media)}"
    if ended and ended > 0:
        out += f" — {ended} pista(s) falsa(s) terminada(s) con 'ended', como al retirar el permiso"
    elif ended == -1:
        out += " — la página actual no tiene el shim (¿about:blank o http no seguro?): rige al navegar"
    return out


_JS_MEDIA_REPORT = r"""
async ({probe, ms, engine}) => {
  const r = {url: location.href, secure: isSecureContext, media_devices: !!navigator.mediaDevices,
             shim: !!globalThis.__webprobeMedia};
  if (!navigator.mediaDevices) return r;
  try {
    r.devices = (await navigator.mediaDevices.enumerateDevices())
      .map(d => ({kind: d.kind, label: d.label, id: (d.deviceId || '').slice(0, 12)}));
  } catch (e) { r.devices_error = e.name + ': ' + e.message; }
  r.permissions = {};
  for (const n of ['camera', 'microphone']) {
    try { r.permissions[n] = (await navigator.permissions.query({name: n})).state; }
    catch (e) { r.permissions[n] = 'n/a'; }
  }
  const w = globalThis.__webprobeMedia;
  if (w) r.shim_state = {gum_calls: w.gum_calls, frames: w.frames, polyfilled: w.polyfilled,
                         live: w.live.map(t => t.label + ':' + t.readyState), errors: w.errors.slice(-5),
                         last_constraints: w.last_constraints};
  if (!probe.length) return r;
  const sleep = (t) => new Promise(res => setTimeout(res, t));
  r.probe = {};
  for (const kind of probe) {
    const out = r.probe[kind] = {};
    let s = null;
    try {
      s = await navigator.mediaDevices.getUserMedia({[kind === 'camera' ? 'video' : 'audio']: true});
      const t = s.getTracks()[0];
      out.label = t.label; out.state = t.readyState;
      const st = t.getSettings(); out.settings = {w: st.width, h: st.height, fps: st.frameRate,
                                                  rate: st.sampleRate, device: (st.deviceId || '').slice(0, 12)};
      const w = globalThis.__webprobeMedia;
      if (kind === 'camera' && engine === 'webkit') {
        // el WPE headless no saca cuadros de un MediaStream en <video> (y con un canvas en el DOM
        // tumba la página): se cuentan los cuadros que dibuja el shim, si la cámara es la falsa.
        const f0 = w ? w.frames : 0;
        await sleep(Math.min(1400, ms));
        out.pixels = 'n/a en webkit (un <video> con MediaStream no muestra cuadros en headless)';
        if (w && /^webprobe/.test(t.label)) { out.shim_frames = w.frames - f0; out.moving = out.shim_frames > 0; }
      } else if (kind === 'camera') {
        const v = document.createElement('video'); v.muted = true; v.playsInline = true; v.srcObject = s;
        await Promise.race([v.play(), sleep(3000).then(() => { throw new Error('el <video> no arrancó en 3 s'); })]);
        const c = document.createElement('canvas'); c.width = 160; c.height = 90;
        const x = c.getContext('2d', {willReadFrequently: true});
        await sleep(Math.min(700, ms / 2));
        x.drawImage(v, 0, 0, 160, 90); const a = x.getImageData(0, 0, 160, 90).data.slice();
        await sleep(Math.min(700, ms / 2));
        x.drawImage(v, 0, 0, 160, 90); const b = x.getImageData(0, 0, 160, 90).data;
        let diff = 0, sum = 0;
        for (let i = 0; i < a.length; i += 4) {
          diff += Math.abs(a[i] - b[i]) + Math.abs(a[i + 1] - b[i + 1]) + Math.abs(a[i + 2] - b[i + 2]);
          sum += a[i] + a[i + 1] + a[i + 2];
        }
        const px = a.length / 4;
        out.mean_luma = +(sum / px / 3).toFixed(1); out.frame_diff = +(diff / px / 3).toFixed(2);
        out.moving = out.frame_diff > 0.5;
        v.srcObject = null;
      } else {
        const ac = new (window.AudioContext || window.webkitAudioContext)();
        try { await ac.resume(); } catch (e) {}
        const an = ac.createAnalyser(); an.fftSize = 2048; ac.createMediaStreamSource(s).connect(an);
        const buf = new Float32Array(an.fftSize); let peak = 0, acc = 0, n = 0;
        const end = Date.now() + ms;
        while (Date.now() < end) {
          await sleep(50); an.getFloatTimeDomainData(buf);
          let e = 0; for (const v of buf) e += v * v; const rms = Math.sqrt(e / buf.length);
          peak = Math.max(peak, rms); acc += rms; n++;
        }
        out.rms_avg = +(acc / Math.max(1, n)).toFixed(4); out.rms_peak = +peak.toFixed(4);
        out.dbfs_peak = peak > 0 ? +(20 * Math.log10(peak)).toFixed(1) : null;
        out.audible = peak > 0.001; out.ctx_state = ac.state;
        await ac.close();
      }
    } catch (e) { out.error = e.name + ': ' + e.message; }
    if (s) { s.getTracks().forEach(t => t.stop()); out.released = s.getTracks().every(t => t.readyState === 'ended'); }
  }
  return r;
}
"""

# "Raw : yuyv422 : YUYV 4:2:2 : 1280x720 640x480": el nombre largo trae ':' propios, así que se separa
# por " : " con espacios.
_FFMPEG_FMT = re.compile(r"(Compressed|Raw)\s*:\s+(\S+)\s+:\s+(.*?)\s+:\s+(\d.*)$")


def _v4l2_formats(dev: str):
    """Formatos de captura de un /dev/video* según ffmpeg (consulta por ioctl: no abre el stream)."""
    try:
        p = subprocess.run(["ffmpeg", "-hide_banner", "-f", "v4l2", "-list_formats", "all", "-i", dev],
                           capture_output=True, text=True, timeout=6)
    except Exception as e:
        return f"ffmpeg falló: {e}"
    fmts = []
    for line in p.stderr.splitlines():
        m = _FFMPEG_FMT.search(line)
        if m:
            sizes = m.group(4).split()
            top = max(sizes, key=lambda z: [int(x) for x in z.split("x")] if re.fullmatch(r"\d+x\d+", z)
                      else [0, 0], default="?")
            fmts.append(f"{m.group(2)} ({m.group(3)}) hasta {top}")
    return fmts or "sin formatos de captura (suele ser el nodo de metadatos de la misma cámara)"


def _dev_users(dev: str) -> list:
    """Procesos (de este usuario) que tienen abierto el dispositivo."""
    users = []
    for fd_dir in glob.glob("/proc/[0-9]*/fd"):
        try:
            if any(os.readlink(os.path.join(fd_dir, fd)) == dev for fd in os.listdir(fd_dir)):
                pid = fd_dir.split("/")[2]
                with open(f"/proc/{pid}/comm") as fh:
                    users.append(f"{pid}:{fh.read().strip()}")
        except Exception:
            continue
    return users


def _host_media() -> dict:
    cams = []
    devs = sorted(glob.glob("/dev/video*"), key=lambda d: int(re.sub(r"\D", "", d) or 0))
    for dev in devs:
        n = os.path.basename(dev)
        try:
            with open(f"/sys/class/video4linux/{n}/name") as fh:
                name = fh.read().strip()
        except Exception:
            name = "?"
        row = {"dev": dev, "name": name, "access": os.access(dev, os.R_OK | os.W_OK)}
        if row["access"] and shutil.which("ffmpeg"):
            row["formats"] = _v4l2_formats(dev)
        users = _dev_users(dev)
        if users:
            row["in_use_by"] = users
        cams.append(row)
    out = {"cameras": cams or "no hay /dev/video*"}
    if not shutil.which("ffmpeg"):
        out["note"] = "sin ffmpeg: no se listan formatos"
    if shutil.which("pactl"):
        try:
            p = subprocess.run(["pactl", "list", "short", "sources"], capture_output=True, text=True, timeout=4)
            out["microphones"] = [ln.split("\t")[1] for ln in p.stdout.splitlines()
                                  if "\t" in ln and not ln.split("\t")[1].endswith(".monitor")]
        except Exception as e:
            out["microphones"] = f"pactl falló: {e}"
    return out


async def _tool_media_devices(arguments: dict) -> str:
    probe = arguments.get("probe") or []
    if probe is True:
        probe = ["camera", "microphone"]
    elif isinstance(probe, str):
        probe = [probe]
    probe = [k for k in probe if k in _MEDIA_KINDS]
    ms = max(300, min(int(arguments.get("probe_ms", 1200)), 5000))
    out = {"host": await asyncio.to_thread(_host_media)}
    if arguments.get("tab") or (_state.active in _state.tabs and _any_alive()):
        page = await _ensure_page(arguments.get("tab"))
        tid = _tab_of(page)
        info = _state.tabs.get(tid) or {}
        out["tab"] = {"id": tid, "browser": info.get("engine"), "media": _media_tag(info.get("media"))}
        out["page"] = await asyncio.wait_for(
            page.evaluate(_JS_MEDIA_REPORT, {"probe": probe, "ms": ms, "engine": info.get("engine")}),
            timeout=15 + len(probe) * (ms / 1000 + 5))
        pg = out["page"]
        if not pg.get("media_devices"):
            out["hint"] = ("la página no tiene navigator.mediaDevices: no es un contexto seguro "
                           "(about:blank o http fuera de localhost). Navegá a https:// o a localhost.")
    else:
        out["tab"] = "(sin pestaña viva: solo el equipo; no se arranca el browser para esto)"
    return json.dumps(out, ensure_ascii=False, indent=1)


_DISPATCH = {
    "set_media": _tool_set_media,
    "media_devices": _tool_media_devices,
    "gpu_info": _tool_gpu_info,
    "calibrate": _tool_calibrate,
    "set_device_class": _tool_set_device_class,
    "frame_stats": _tool_frame_stats,
    "scroll_gesture": _tool_scroll_gesture,
    "mobile_perf_audit": _tool_mobile_perf_audit,
    "perf_matrix": _tool_perf_matrix,
    "goto": _tool_goto,
    "save_storage_state": _tool_save_storage_state,
    "load_storage_state": _tool_load_storage_state,
    "click": _tool_click,
    "fill": _tool_fill,
    "type": _tool_type,
    "press": _tool_press,
    "mouse": _tool_mouse,
    "drag": _tool_drag,
    "scroll": _tool_scroll,
    "hover": _tool_hover,
    "evaluate": _tool_evaluate,
    "wait_for": _tool_wait_for,
    "set_input_files": _tool_set_input_files,
    "select_option": _tool_select_option,
    "reload": _tool_reload,
    "set_viewport": _tool_set_viewport,
    "set_mode": _tool_set_mode,
    "open_tab": _tool_open_tab,
    "list_devices": _tool_list_devices,
    "list_tabs": _tool_list_tabs,
    "switch_tab": _tool_switch_tab,
    "close_tab": _tool_close_tab,
    "close_browser": _tool_close_browser,
    "inspect_buttons": _tool_inspect_buttons,
    "query": _tool_query,
    "get_computed_style": _tool_get_computed_style,
    "outer_html": _tool_outer_html,
    "audit_motion_transform": _tool_audit_motion_transform,
    "audit_feel": _tool_audit_feel,
    "measure_fps": _tool_measure_fps,
    "button_latency": _tool_button_latency,
    "interaction_animation": _tool_interaction_animation,
    "long_tasks": _tool_long_tasks,
    "entrance_animation_check": _tool_entrance_animation_check,
    "web_vitals": _tool_web_vitals,
    "screenshot": _tool_screenshot,
    "record_trace": _tool_record_trace,
}


@app.list_tools()
async def list_tools() -> list[types.Tool]:
    tab = {"tab": {"type": "string", "description": "tab_id objetivo (default: la activa)"}}
    # `browser` elige el MOTOR. Los 3 conviven vivos en paralelo: el agente puede tener
    # chromium y firefox abiertos a la vez (cada tab recuerda su motor). Default: el de la tab
    # activa, o chromium si no hay ninguna.
    # `device` emula un dispositivo COMPLETO (viewport + dpr + user_agent + is_mobile + has_touch),
    # como el device toolbar de DevTools — a diferencia de set_viewport, que solo redimensiona.
    # Un device = un context propio ⇒ desktop y mobile conviven vivos, igual que los motores.
    device_param = {"device": {
        "description": (
            "Dispositivo a emular en esta tab. String = preset de Playwright ('iPhone 15 Pro', "
            "'Pixel 7', 'Galaxy S9+', 'iPad Pro 11'; list_devices los enumera), 'desktop' = sin "
            "emular. Objeto = preset + overrides, o device custom: "
            "{preset?, viewport?:{w,h}, dpr?, user_agent?, is_mobile?, has_touch?}. "
            "A diferencia de set_viewport (solo redimensiona ⇒ el sitio SIGUE viendo un desktop: "
            "UA desktop, sin touch, pointer:fine), esto emula el dispositivo entero, así que la "
            "detección de móvil del sitio ramifica de verdad. Cada device vive en su propio "
            "context ⇒ desktop y mobile conviven: podés comparar sin perder ninguno. "
            "OJO: el UA no cambia el MOTOR — para un iPhone fiel combiná device='iPhone 15 Pro' "
            "con browser='webkit' (Safari real); para Android, browser='chromium'."
        ),
        "anyOf": [
            {"type": "string"},
            {"type": "object", "properties": {
                "preset": {"type": "string", "description": "nombre de preset a usar como base (ver list_devices)"},
                "viewport": {"type": "object", "properties": {"w": {"type": "integer"}, "h": {"type": "integer"}},
                             "description": "pisa el tamaño del preset"},
                "dpr": {"type": "number", "description": "device_scale_factor (retina = 2 o 3)"},
                "user_agent": {"type": "string"},
                "is_mobile": {"type": "boolean", "description": "meta viewport + touch events (no soportado en firefox)"},
                "has_touch": {"type": "boolean", "description": "pointer:coarse + eventos touch"},
            }},
        ],
    }}
    browser_param = {"browser": {"type": "string", "enum": list(_VALID_ENGINES),
                                 "description": ("motor del navegador (chromium|firefox|webkit|chrome). Conviven en paralelo; "
                                                 "default: el de la tab activa o chromium. chrome = el Google Chrome del sistema: "
                                                 "lo que es solo-chromium (CDP, throttling, trazas) también vale ahí, y es el único "
                                                 "que en headless captura la cámara y el micrófono reales (media real).")}}
    media_param = {"media": {
        "description": (
            "Cámara y micrófono de esta tab. Modos por tipo: 'none' (no hay dispositivo: NotFoundError), "
            "'fake' (cámara = canvas que se mueve con reloj y número de cuadro, o `video_file`; micrófono = "
            "tono de 440 Hz, o `audio_file` en bucle), 'real' (los del equipo: solo browser='chrome', o "
            "chromium headed; va en un context propio con el permiso concedido), 'denied' (NotAllowedError, "
            "el control negativo). Lo falso va por un init script de la página: sobrevive a recargas, sirve "
            "en los 4 motores y enumerateDevices / permissions.query lo reflejan. Lo que no nombres queda "
            "en 'none'. String = el mismo modo para los dos ('fake'). Sin `media`, la tab se comporta como "
            "siempre (getUserMedia nativo)."),
        "anyOf": [
            {"type": "string", "enum": list(_MEDIA_MODES)},
            {"type": "object", "properties": {
                "camera": {"type": "string", "enum": list(_MEDIA_MODES)},
                "microphone": {"type": "string", "enum": list(_MEDIA_MODES)},
                "video_file": {"type": "string", "description": "video que hace de cámara (mp4/webm que el motor reproduzca), en bucle. Con camera='fake'"},
                "audio_file": {"type": "string", "description": "audio que hace de micrófono (wav/mp3/ogg), en bucle. Con microphone='fake'"},
            }},
        ],
    }}
    return [
        types.Tool(
            name="status",
            description=f"Estado de {SERVER_LABEL}: versión del server (para detectar si el proceso MCP quedó stale tras actualizar), running, qué navegadores están vivos (chromium/firefox/webkit/chrome conviven), tabs (cada una con su motor), url, modo. Barato: NO arranca el browser.",
            inputSchema={"type": "object", "properties": {}},
        ),
        types.Tool(
            name="goto",
            description=f"Navega a una URL en {SERVER_LABEL}. URL relativa se resuelve contra --base-url si está; si no, pasá la URL completa. El browser arranca solo si no estaba activo. `browser` elige el MOTOR (chromium|firefox|webkit) — los 3 conviven vivos a la vez para comparar el mismo flujo entre navegadores: goto(url, browser='firefox') abre/usa una tab de firefox SIN pisar la de chromium. `bypass_cache=true` fuerza fetch de red (ignora caché de disco+memoria) — úsalo tras reconstruir el frontend en apps SIN hashing de assets, para no validar el bundle viejo (chromium; en otros browsers se ignora con aviso).",
            inputSchema={"type": "object", "properties": {
                "url": {"type": "string", "description": "URL completa o ruta relativa a --base-url"},
                "wait_until": {"type": "string", "enum": ["load", "domcontentloaded", "networkidle", "commit"], "default": "load"},
                "bypass_cache": {"type": "boolean", "default": False, "description": "ignora la caché HTTP en esta navegación (hard-load, chromium)"},
                "device_class": {"type": "string", "enum": ["desktop", "flagship", "mid", "low_end"],
                                 "description": "capacidad a emular en esta tab (CPU/red/cores/RAM). `device` emula la FORMA, esto emula la CAPACIDAD: sin esto un viewport de celu sobre tu desktop siempre da verde. low_end = 6x CPU + slow_4g. Ver set_device_class."},
                **browser_param,
                **device_param,
                **tab,
            }, "required": ["url"]},
        ),
        types.Tool(
            name="save_storage_state",
            description="Guarda la sesión actual (cookies + localStorage) a disco para reusarla luego con load_storage_state — sobrevive reinicios del proceso MCP. Útil tras autenticar una vez: login (UI o evaluate) → save_storage_state → en adelante load_storage_state evita repetir el login. Nota: el server YA persiste la sesión en memoria entre recreaciones de context (idle/crash/set_mode) automáticamente; esto es para persistir a disco/entre sesiones. NO muta (no requiere allow_interact).",
            inputSchema={"type": "object", "properties": {
                "path": {"type": "string", "description": "ruta de salida (opcional; default: <artifact-dir>/storage-state.json)"},
                **browser_param,
            }},
        ),
        types.Tool(
            name="load_storage_state",
            description="Carga una sesión (cookies + localStorage) guardada con save_storage_state y relanza el context para aplicarla → salta el login. Tras cargar, hacé goto a la app para que el localStorage del origin aplique. NO muta (no requiere allow_interact).",
            inputSchema={"type": "object", "properties": {
                "path": {"type": "string", "description": "ruta a leer (opcional; default: <artifact-dir>/storage-state.json)"},
                **browser_param,
            }},
        ),
        types.Tool(
            name="click",
            description="Click en un elemento (valida happy-paths: botón Entrar/Generar/Aplicar/Aprobar). Selector soporta CSS, `text=\"Entrar\"`, `role=button[name=...]`, `:has-text(...)`; `nth` desambigua. Reporta si el click navegó (URL nueva + title) o cambió estado sin navegar. Si un overlay/canvas WebGL tapa el target por coordenada, el click normal da timeout → reintentá con force=true (dispara el click a nivel DOM, ignora el overlay), o press('Enter') si es un submit; el error nombra qué elemento lo tapa. Reporta el elemento realmente tocado (tag+box) y, si está tapado, quién — para no confiar a ciegas en el 'ok'. Requiere allow_interact.",
            inputSchema={"type": "object", "properties": {
                "selector": {"type": "string"},
                "nth": {"type": "integer", "default": 0, "description": "índice si el selector matchea varios"},
                "force": {"type": "boolean", "default": False, "description": "dispara el click a nivel DOM (dispatchEvent crudo) en vez de por coordenada — IDEAL para overlays decorativos (canvas/WebGL). OJO: NO sintetiza pointer events (handlers basados en pointerdown/mousedown pueden no correr) y NO hace hit-test, así que sobre un modal puede disparar el elemento de ATRÁS — ahí usá un selector más específico, no force"},
                "position": {"type": "object", "description": "offset {x,y} EN PÍXELES dentro del bounding box del elemento (top-left=0,0) para clickear una coordenada precisa: scrollbar, canvas, mapa, slider — donde el centro no sirve. Ignorado con force=true", "properties": {"x": {"type": "number"}, "y": {"type": "number"}}},
                "timeout_ms": {"type": "integer", "default": 5000},
                **tab,
            }, "required": ["selector"]},
        ),
        types.Tool(
            name="fill",
            description="Escribe un valor en un input/textarea (usuario, contraseña, intent, body…). Limpia + setea + dispara 'input' (React controlado lo capta). NO hace eco del valor (puede ser secreto) — solo reporta longitud. Selector CSS/text/role/:has-text; `nth` desambigua. El contenido va en `value` (alias aceptado: `text`, el param de `type`, para no tropezar). Para inputs que ignoran fill (máscaras/handlers por tecla) usá `type`. Reporta el tag+box del input realmente tocado (detecta si el valor cayó en otro input homónimo). Requiere allow_interact.",
            inputSchema={"type": "object", "properties": {
                "selector": {"type": "string"},
                "value": {"type": "string", "description": "contenido a escribir (alias: 'text')"},
                "text": {"type": "string", "description": "alias de 'value' (compat con `type`)"},
                "nth": {"type": "integer", "default": 0},
                "force": {"type": "boolean", "default": False, "description": "salta el check de editable/visibilidad (input tapado)"},
                "timeout_ms": {"type": "integer", "default": 5000},
                **tab,
            }, "required": ["selector"]},
        ),
        types.Tool(
            name="type",
            description="Teclea texto tecla-a-tecla (keydown/keyup reales) en un input — para los que ignoran fill (máscaras, handlers por tecla). Más lento que fill; preferí fill salvo que no dispare el framework. El contenido va en `text` (alias aceptado: `value`, el param de `fill`, para no tropezar). `clear=true` limpia antes; `delay_ms` entre teclas. Reporta el tag+box del input tocado. Requiere allow_interact.",
            inputSchema={"type": "object", "properties": {
                "selector": {"type": "string"},
                "text": {"type": "string", "description": "contenido a teclear (alias: 'value')"},
                "value": {"type": "string", "description": "alias de 'text' (compat con `fill`)"},
                "nth": {"type": "integer", "default": 0},
                "clear": {"type": "boolean", "default": False, "description": "limpiar el input antes de teclear"},
                "delay_ms": {"type": "integer", "default": 0, "description": "ms entre teclas"},
                "timeout_ms": {"type": "integer", "default": 5000},
                **tab,
            }, "required": ["selector"]},
        ),
        types.Tool(
            name="press",
            description="Pulsa una tecla o combo (Enter para submit, 'Control+a', 'Escape', 'Tab'…). Con `selector` la pulsa sobre ese elemento (lo enfoca); sin selector va al foco actual (page.keyboard). Reporta si navegó. Requiere allow_interact.",
            inputSchema={"type": "object", "properties": {
                "key": {"type": "string", "description": "tecla o combo Playwright: 'Enter', 'Escape', 'Control+a', 'ArrowDown', 'Tab'"},
                "selector": {"type": "string", "description": "elemento a enfocar antes de pulsar (opcional; sin él, foco actual)"},
                "nth": {"type": "integer", "default": 0},
                "force": {"type": "boolean", "default": False, "description": "con selector: salta el actionability check al enfocar"},
                "timeout_ms": {"type": "integer", "default": 5000},
                **tab,
            }, "required": ["key"]},
        ),
        types.Tool(
            name="mouse",
            description="Primitiva de mouse de BAJO NIVEL (trusted, vía page.mouse): 'down' | 'up' | 'move'. Para construir gestos a mano cuando drag no alcanza (down → varios move → up). Con x,y mueve a esa coord del viewport antes de la acción; sin x,y usa la posición actual (útil para down/up). 'button': left|middle|right. Para un arrastre simple preferí `drag`. Requiere allow_interact.",
            inputSchema={"type": "object", "properties": {
                "action": {"type": "string", "enum": ["down", "up", "move"]},
                "x": {"type": "number", "description": "coord X del viewport (opcional para down/up; requerido para move)"},
                "y": {"type": "number", "description": "coord Y del viewport"},
                "button": {"type": "string", "enum": ["left", "middle", "right"], "default": "left"},
                **tab,
            }, "required": ["action"]},
        ),
        types.Tool(
            name="drag",
            description="Arrastre TRUSTED por coordenadas (down→move→up real, lo que dispatchEvent sintético NO logra): arrastrar el thumb de un scrollbar/slider, drag-to-pan, drag&drop, handles de resize, selección por arrastre. `from` y `to` son cada uno {x,y} (coord viewport) o {selector,nth,offset_x,offset_y} (centro del elemento, o esquina+offset). `steps` = pasos intermedios del move (más = más suave/realista). Reporta si navegó. Requiere allow_interact.",
            inputSchema={"type": "object", "properties": {
                "from": {"type": "object", "description": "origen: {x,y} o {selector[,nth,offset_x,offset_y]}", "properties": {"x": {"type": "number"}, "y": {"type": "number"}, "selector": {"type": "string"}, "nth": {"type": "integer"}, "offset_x": {"type": "number"}, "offset_y": {"type": "number"}}},
                "to": {"type": "object", "description": "destino: {x,y} o {selector[,nth,offset_x,offset_y]}", "properties": {"x": {"type": "number"}, "y": {"type": "number"}, "selector": {"type": "string"}, "nth": {"type": "integer"}, "offset_x": {"type": "number"}, "offset_y": {"type": "number"}}},
                "steps": {"type": "integer", "default": 12, "description": "pasos intermedios del movimiento (suavidad/realismo)"},
                "button": {"type": "string", "enum": ["left", "middle", "right"], "default": "left"},
                **tab,
            }, "required": ["from", "to"]},
        ),
        types.Tool(
            name="scroll",
            description="Scroll por RUEDA trusted (page.mouse.wheel — ejercita el path del compositor: passive listeners, inertia, scroll horizontal por rueda) en vez del WheelEvent sintético. delta_y +baja/-sube, delta_x +derecha/-izquierda (px). Con `selector` o `x,y` posiciona el cursor sobre ese elemento ANTES (el wheel afecta lo que esté bajo el cursor) — clave para scrollear un contenedor interno y no el body. Requiere allow_interact.",
            inputSchema={"type": "object", "properties": {
                "delta_y": {"type": "number", "default": 0, "description": "px verticales (+ baja, - sube)"},
                "delta_x": {"type": "number", "default": 0, "description": "px horizontales (+ derecha, - izquierda)"},
                "selector": {"type": "string", "description": "posiciona el cursor sobre este elemento antes del wheel (scrollea ESE contenedor)"},
                "nth": {"type": "integer", "default": 0},
                "x": {"type": "number", "description": "alternativa a selector: coord X del viewport donde posar el cursor"},
                "y": {"type": "number", "description": "coord Y del viewport"},
                **tab,
            }},
        ),
        types.Tool(
            name="hover",
            description="Posa el mouse sobre un elemento o coordenada (mousemove trusted) para validar comportamientos hover-only (auto-scroll de un nombre, tooltip, menú, número de un dot) — desacoplado de la medición de animación (para eso está interaction_animation). Con `selector` (CSS/text/role/:has-text) hace hover sobre el elemento; con `x,y` mueve a esa coord del viewport. Requiere allow_interact.",
            inputSchema={"type": "object", "properties": {
                "selector": {"type": "string"},
                "nth": {"type": "integer", "default": 0},
                "x": {"type": "number", "description": "alternativa a selector: coord X del viewport"},
                "y": {"type": "number", "description": "coord Y del viewport"},
                "force": {"type": "boolean", "default": False, "description": "con selector: salta el actionability check"},
                "timeout_ms": {"type": "integer", "default": 5000},
                **tab,
            }},
        ),
        types.Tool(
            name="evaluate",
            description="Ejecuta JS arbitrario en la page y devuelve el resultado (JSON, capado a max_len). Escape hatch para lo que click/fill no cubren: leer estado del DOM/storage, disparar handlers, o SEMBRAR auth y saltar el login. Patrones de seed (según cómo guarda el SPA): (a) clave plana → evaluate(\"(t)=>localStorage.setItem('token',t)\", arg=\"<jwt>\"); (b) Zustand/Redux-persist (objeto JSON bajo UNA clave) → evaluate(\"(s)=>localStorage.setItem('auth',JSON.stringify(s))\", arg={state:{accessToken:'...',refreshToken:'...',user:{}},version:0}); (c) login programático → función async que hace fetch a tu endpoint y siembra el resultado. Tras sembrar, hacé goto/reload. `expression` = expresión JS o función flecha; `arg` (JSON) opcional se pasa a la función (evita interpolar secretos en el string). CONTRATO de `arg`: llega a tu función TAL CUAL lo mandás deserializado — si mandás un objeto, recibís un objeto (NO lo re-stringifiques con JSON.stringify dentro; si mandás un string, recibís un string). Para sembrar storage que espera un string defendé con `const v = (typeof s === 'string') ? s : JSON.stringify(s)` y evitás el doble-encode. Para REUSAR la sesión entre llamadas/arranques usá save_storage_state/load_storage_state (el server además persiste la sesión en memoria entre recreaciones de context). Requiere allow_interact.",
            inputSchema={"type": "object", "properties": {
                "expression": {"type": "string", "description": "expresión JS ('location.href') o función flecha ('()=>({k:localStorage.getItem(\"k\")})')"},
                "arg": {"description": "argumento JSON-serializable pasado a la función (opcional)"},
                "max_len": {"type": "integer", "default": 4000, "description": "cap del resultado serializado"},
                **tab,
            }, "required": ["expression"]},
        ),
        types.Tool(
            name="wait_for",
            description="Espera a que un elemento alcance un estado (visible|hidden|attached|detached) — sincroniza pasos de un happy-path en vez de adivinar timeouts: tras click 'Aplicar', wait_for('text=\"Guardado\"') o wait_for('.spinner', state='hidden') antes del siguiente paso. Selector CSS/text/role/:has-text. NO muta (no requiere allow_interact).",
            inputSchema={"type": "object", "properties": {
                "selector": {"type": "string"},
                "state": {"type": "string", "enum": ["visible", "hidden", "attached", "detached"], "default": "visible"},
                "nth": {"type": "integer", "default": 0},
                "timeout_ms": {"type": "integer", "default": 8000},
                **tab,
            }, "required": ["selector"]},
        ),
        types.Tool(
            name="set_input_files",
            description="Sube archivo(s) a un <input type=file> (Adjuntar/subir): setInputFiles, no abre el picker nativo del SO. `files` = ruta local o lista de rutas (se valida que existan en disco). El input puede estar oculto. Requiere allow_interact.",
            inputSchema={"type": "object", "properties": {
                "selector": {"type": "string", "description": "el <input type=file> (puede no ser visible)"},
                "files": {"type": ["string", "array"], "items": {"type": "string"}, "description": "ruta local o lista de rutas a subir"},
                "nth": {"type": "integer", "default": 0},
                "timeout_ms": {"type": "integer", "default": 5000},
                **tab,
            }, "required": ["selector", "files"]},
        ),
        types.Tool(
            name="select_option",
            description="Elige opción(es) de un <select> NATIVO por value, label (texto visible) o index (pasá al menos uno). Devuelve los values seleccionados. Para dropdowns custom (divs, no <select>) usá click para abrir + click en la opción. Requiere allow_interact.",
            inputSchema={"type": "object", "properties": {
                "selector": {"type": "string"},
                "value": {"type": "string", "description": "value del <option>"},
                "label": {"type": "string", "description": "texto visible del <option>"},
                "index": {"type": "integer", "description": "índice del <option>"},
                "nth": {"type": "integer", "default": 0},
                "timeout_ms": {"type": "integer", "default": 5000},
                **tab,
            }, "required": ["selector"]},
        ),
        types.Tool(
            name="reload",
            description="Recarga la page activa (o la tab indicada). `bypass_cache=true` = hard-reload (ignora caché de disco+memoria; chromium) — para revalidar tras rebuild del frontend sin comerte el bundle cacheado.",
            inputSchema={"type": "object", "properties": {
                "wait_until": {"type": "string", "enum": ["load", "domcontentloaded", "networkidle", "commit"], "default": "load"},
                "bypass_cache": {"type": "boolean", "default": False, "description": "hard-reload ignorando caché HTTP (chromium)"},
                "device_class": {"type": "string", "enum": ["desktop", "flagship", "mid", "low_end"],
                                 "description": "capacidad a emular en esta tab (CPU/red/cores/RAM). `device` emula la FORMA, esto emula la CAPACIDAD: sin esto un viewport de celu sobre tu desktop siempre da verde. low_end = 6x CPU + slow_4g. Ver set_device_class."},
                **tab,
            }},
        ),
        types.Tool(
            name="set_viewport",
            description="Cambia SOLO el tamaño del viewport (px) de la page activa. Para probar responsive NO suele alcanzar: redimensionar no convierte la tab en un móvil — el sitio sigue mandando UA de desktop, matchMedia('(pointer:coarse)') da false, no hay eventos touch y el dpr no cambia, así que todo lo que ramifique por DETECCIÓN de móvil (y no por media query de ancho) sigue tomando la rama desktop. Para eso usá `device` en goto/open_tab. Esto sirve para barrer breakpoints dentro de un mismo device, o probar alturas/rotación sin perder la emulación.",
            inputSchema={"type": "object", "properties": {
                "w": {"type": "integer"}, "h": {"type": "integer"}, **tab,
            }, "required": ["w", "h"]},
        ),
        types.Tool(
            name="set_mode",
            description="Ajusta modo de runtime: 'headed' (headless↔headed, teardown+relaunch; gobernado por allow_headed) y/o 'reduced_motion' (emula prefers-reduced-motion sin relanzar — valida la rama useReducedMotion/reduced-motion del DS: en 'reduce' las animaciones gateadas quedan estáticas; matchMedia y entrance_animation_check lo reflejan). SCROLLBARS: el chromium headless NO renderiza scrollbars clásicos (da ~2px thin y NO honra ::-webkit-scrollbar) → offsetWidth-clientWidth no representa lo que ve el usuario. Para auditar usabilidad de scroll/scrollbars (ancho real, thumb agarrable) activá headed=true: ahí el scrollbar es clásico (~16px, reserva espacio). Requiere display (WSLg en WSL). Pasá al menos uno; ambos opcionales. reduced_motion, la clase y los medios de cada tab persisten al relaunch, y las cookies + localStorage también. ⚠ El sessionStorage NO: relanzar un motor borra las sesiones que vivan ahí y las tabs vuelven en blanco — avisá antes al usuario si hay un login en curso (la respuesta lista qué tabs lo perdieron). headed aplica a TODOS los motores: si tenés chromium y firefox vivos, ambos se relanzan headed.",
            inputSchema={"type": "object", "properties": {
                "headed": {"type": "boolean", "description": "true=ventana visible (WSLg) — también habilita scrollbars clásicos (~16px) para auditarlos; false=headless (scrollbars thin/overlay no representativos)"},
                "reduced_motion": {"type": "string", "enum": ["reduce", "no-preference"], "description": "emula la media query prefers-reduced-motion ('reduce' = usuario pidió menos movimiento)"},
                "gpu_tier": {"type": "string", "enum": ["auto", "hardware", "software"],
                             "description": "backend gráfico (flag de LAUNCH → relanza el browser). 'software'=SwiftShader, buen proxy de GPU móvil pobre; 'hardware'=intenta GPU real. OJO: headless suele caer a software SIN avisar — confirmá siempre con gpu_info cuál te tocó."},
            }},
        ),
        types.Tool(
            name="open_tab",
            description=f"Abre una pestaña nueva (opcionalmente navega) en el motor `browser` (chromium|firefox|webkit|chrome; default chromium), el dispositivo `device` (default: desktop) y con la cámara/micrófono de `media` (falsos, reales, ausentes o negados). Respeta --max-tabs={args.max_tabs} con LRU-evict. Retorna su tab_id. Para tener chromium y firefox abiertos a la vez: open_tab(browser='chromium') + open_tab(browser='firefox'). Para auditar responsive comparando desktop vs móvil sin perder ninguno: open_tab(label='desk') + open_tab(browser='webkit', device='iPhone 15 Pro', label='mob') → cada tab queda viva en su propio context.",
            inputSchema={"type": "object", "properties": {
                "url": {"type": "string", "description": "URL/ruta a abrir (opcional)"},
                "label": {"type": "string", "description": "etiqueta legible (opcional)"},
                "device_class": {"type": "string", "enum": ["desktop", "flagship", "mid", "low_end"],
                                 "description": "capacidad a emular en esta tab (CPU/red/cores/RAM). `device` emula la FORMA, esto emula la CAPACIDAD: sin esto un viewport de celu sobre tu desktop siempre da verde. low_end = 6x CPU + slow_4g. Ver set_device_class."},
                **browser_param,
                **device_param,
                **media_param,
            }},
        ),
        types.Tool(
            name="set_media",
            description="Cambia los medios de una tab abierta sin recargar (la página le pregunta la config al server en cada getUserMedia). Pasar una cámara falsa a 'denied' o 'none' termina sus pistas vivas con 'ended', como al retirar el permiso: es el control negativo a mitad de llamada. Lo real no se prende ni se apaga acá (vive en su propio context): abrí otra tab.",
            inputSchema={"type": "object", "properties": {**media_param, **tab}, "required": ["media"]},
        ),
        types.Tool(
            name="media_devices",
            description="Qué cámaras y micrófonos hay. Del EQUIPO: /dev/video* con nombre, permiso, formatos (ffmpeg) y qué proceso lo tiene abierto, y las fuentes de audio (pactl). De la PÁGINA (si hay tab viva): enumerateDevices, permissions.query, y el estado del shim de medios (llamadas, cuadros, errores). `probe` abre una captura corta por tipo, mide (cuadros que cambian / nivel de audio) y la suelta. No arranca el browser si no hay tabs.",
            inputSchema={"type": "object", "properties": {
                "probe": {"anyOf": [{"type": "boolean"}, {"type": "array", "items": {"type": "string", "enum": ["camera", "microphone"]}}],
                          "description": "true = probar cámara y micrófono; o la lista de tipos. Usa el getUserMedia de la página (con los medios de la tab)."},
                "probe_ms": {"type": "integer", "default": 1200, "description": "duración de cada captura de prueba (300-5000)"},
                **tab,
            }},
        ),
        types.Tool(
            name="list_devices",
            description="Enumera los presets de dispositivo disponibles para `device` (los mismos que usa el device toolbar de DevTools). Sin `filter` devuelve solo los nombres (son ~133); con `filter` (substring, ej. 'iphone', 'pixel', 'galaxy', 'ipad') devuelve viewport, dpr, mobile, touch y el motor que cada uno emula. Barato: NO arranca el browser.",
            inputSchema={"type": "object", "properties": {
                "filter": {"type": "string", "description": "substring del nombre (case-insensitive), ej. 'iphone'"},
                "limit": {"type": "integer", "default": 30, "description": "máx. filas con detalle (solo aplica con filter)"},
            }},
        ),
        types.Tool(
            name="list_tabs",
            description="Lista las pestañas abiertas: id, label, browser (motor: chromium|firefox|webkit|chrome), device (dispositivo emulado, 'desktop' si ninguno; '+real:camera' = context con la cámara del equipo), url, cuál es la activa, idle_s y media (si la tab tiene medios).",
            inputSchema={"type": "object", "properties": {}},
        ),
        types.Tool(
            name="switch_tab",
            description="Marca otra pestaña como activa.",
            inputSchema={"type": "object", "properties": {"tab_id": {"type": "string"}}, "required": ["tab_id"]},
        ),
        types.Tool(
            name="close_tab",
            description="Cierra una pestaña por tab_id.",
            inputSchema={"type": "object", "properties": {"tab_id": {"type": "string"}}, "required": ["tab_id"]},
        ),
        types.Tool(
            name="close_browser",
            description="Cierra navegadores (libera RAM). Sin `browser` cierra TODOS los motores vivos; con `browser` cierra solo ese (chromium|firefox|webkit|chrome). La próxima llamada que lo necesite lo relanza solo, conservando cookies y localStorage. ⚠ El sessionStorage se pierde: la respuesta dice qué tabs lo tenían.",
            inputSchema={"type": "object", "properties": {**browser_param}},
        ),
        types.Tool(
            name="inspect_buttons",
            description="Resumen de botones/links de un DS: `{total, warns, signatures[], offenders[], offenders_truncated}`. NO devuelve clones — agrupa por firma (transition+willChange+motion+cursor+disabled) con conteo. `offenders` lista ejemplos de ofensores (warn high: motion+transiciona transform, o `transition:all` con duración>0) **acotado a `offenders_limit`** (el conteo total está en `warns`); `offenders_truncated:true` si se capó. `include_all=true` agrega el array completo `buttons`.",
            inputSchema={"type": "object", "properties": {
                "scope": {"type": "string", "default": "body", "description": "selector contenedor"},
                "offenders_limit": {"type": "integer", "default": 20, "description": "máx de ejemplos de ofensores (el total va en warns)"},
                "include_all": {"type": "boolean", "default": False, "description": "incluir el array completo de botones (no solo resumen+ofensores)"},
                "limit": {"type": "integer", "default": 200, "description": "cap del array completo si include_all"},
                **tab,
            }},
        ),
        types.Tool(
            name="query",
            description="Props clave de los elementos de un selector (sin volcar el DOM). Acepta el MISMO motor que click/wait_for: CSS y también `text=...`, `role=button[name=...]`, `:has-text(...)` — así lo que inspeccionás es exactamente lo que accionás (`engine` indica si resolvió por css o playwright). fields: tag,txt,vis,box,classes,sel,href (classes hasta 240 chars). Devuelve {total, returned, truncated, items, engine}.",
            inputSchema={"type": "object", "properties": {
                "selector": {"type": "string"},
                "limit": {"type": "integer", "default": 20},
                "fields": {"type": "array", "items": {"type": "string"}},
                **tab,
            }, "required": ["selector"]},
        ),
        types.Tool(
            name="get_computed_style",
            description="Estilos computados acotados a props explícitas (props requerido → no vuelca el CSSOM). Selector soporta CSS, `text=...`, `role=button[name=...]`, `:has-text(...)`.",
            inputSchema={"type": "object", "properties": {
                "selector": {"type": "string"},
                "props": {"type": "array", "items": {"type": "string"}},
                "nth": {"type": "integer", "default": 0},
                **tab,
            }, "required": ["selector", "props"]},
        ),
        types.Tool(
            name="outer_html",
            description="Devuelve el outerHTML de un elemento (truncado a max_len), para depurar qué clase/atributo ganó sin que se trunque como en query. Selector soporta CSS, `text=...`, `role=...`, `:has-text(...)`.",
            inputSchema={"type": "object", "properties": {
                "selector": {"type": "string"},
                "nth": {"type": "integer", "default": 0},
                "max_len": {"type": "integer", "default": 2000},
                **tab,
            }, "required": ["selector"]},
        ),
        types.Tool(
            name="audit_motion_transform",
            description="Audit de design system: escanea nodos gestionados por Motion (animan transform) y marca los que ADEMÁS lo transicionan por CSS (`transition-property: transform` o `all`) — el smell que rompe el feel (el CSS pelea con la animación de Motion). Output: lista de ofensores con selector + transición.",
            inputSchema={"type": "object", "properties": {
                "scope": {"type": "string", "default": "body", "description": "selector contenedor"},
                "limit": {"type": "integer", "default": 30},
                **tab,
            }},
        ),
        types.Tool(
            name="audit_feel",
            description="CI de feel multi-ruta: recibe una lista de rutas (relativas a --base-url o URLs completas), navega cada una y devuelve una tabla consolidada: motion_offenders (audit_motion_transform), btn_warns (inspect_buttons), INP/CLS/LCP. Valida el feel del design system entero de una.",
            inputSchema={"type": "object", "properties": {
                "routes": {"type": "array", "items": {"type": "string"}, "description": "rutas o URLs a auditar"},
                "base_url": {"type": "string", "description": "base para rutas relativas (ej. http://localhost:7220); si se omite usa --base-url. Sin ninguno, las relativas dan ERROR (no verde)"},
                "settle_ms": {"type": "integer", "default": 2500, "description": "ventana de medición de vitals por ruta"},
                **tab,
            }, "required": ["routes"]},
        ),
        types.Tool(
            name="measure_fps",
            description="Mide FPS/jank durante una acción con requestAnimationFrame. Output: avg_fps, dropped, jank, worst/p95, verdict smooth|degraded|janky, y SIEMPRE la device_class bajo la que se midió (un 'smooth' de desktop y uno de low_end no son comparables). Bajo throttling alto preferí frame_stats: el contador rAF vive en el main thread ralentizado y compite con la página que mide.",
            inputSchema={"type": "object", "properties": {
                "action": {"type": "string", "enum": ["touch_scroll", "scroll", "hover", "none"], "default": "scroll",
                           "description": "touch_scroll = fling táctil REAL por el compositor (el path del celu, el que se traba con listeners no-passive); scroll = window.scrollBy en el main thread"},
                "device_class": {"type": "string", "enum": ["desktop", "flagship", "mid", "low_end"],
                                 "description": "capacidad del dispositivo bajo la que medir (ver set_device_class). Medir en desktop cuando el problema es de celu da siempre verde."},

                "selector": {"type": "string", "description": "para action=hover"},
                "duration_ms": {"type": "integer", "default": 2000},
                "scroll_px": {"type": "integer", "default": 2000},
                **tab,
            }},
        ),
        types.Tool(
            name="button_latency",
            description="Latencia click→repaint (INP-like) de un botón: tiempo del evento al siguiente frame pintado, promediado en N runs. Selector soporta CSS, `text=\"Abrir\"`, `role=button[name=...]`, `:has-text(...)` (apuntar 'el botón que dice X' es estable ante cambios de layout); `nth` desambigua. Avisa si el click navega (rompe la medición). Output: avg/p95/worst + verdict good|ok|slow.",
            inputSchema={"type": "object", "properties": {
                "selector": {"type": "string"},
                "nth": {"type": "integer", "default": 0, "description": "índice si el selector matchea varios"},
                "runs": {"type": "integer", "default": 5},
                "device_class": {"type": "string", "enum": ["desktop", "flagship", "mid", "low_end"],
                                 "description": "capacidad del dispositivo bajo la que medir (ver set_device_class). Medir en desktop cuando el problema es de celu da siempre verde."},
                **tab,
            }, "required": ["selector"]},
        ),
        types.Tool(
            name="interaction_animation",
            description="Mide la animación disparada por una INTERACCIÓN (modal/drawer/overlay por click/hover): muestrea el target (translateX/Y + scale + opacity) desde el mismo frame. Reporta TODOS los ejes que se movieron (no solo Y → capta drawers left/right y el scale del pop), cada uno con delta + overshoot con MAGNITUD (% sobre el step, scale normalizado por tamaño del elemento). Reporta settle_ms (opacity+transform estables) y opacity_settle_ms (solo opacity, para comparar con ADRs basados en opacity), opacity_final/reached_1, max_overshoot y verdict (ok | overshoot_leve >5% | overshoot_fuerte >15% | opacity_incompleta). Cubre lo que entrance_animation_check (solo on-load) no. Para un transform propagado padre→hijo usá target_within_trigger (CSS relativo al trigger) en vez de adivinar el nth global del target.",
            inputSchema={"type": "object", "properties": {
                "trigger_selector": {"type": "string", "description": "elemento que se clickea/hover. Soporta CSS, `text=...`, `role=...`, `:has-text(...)`"},
                "trigger_nth": {"type": "integer", "default": 0, "description": "índice si el trigger matchea varios"},
                "target_selector": {"type": "string", "description": "elemento animado a medir (CSS PURO — se inyecta a querySelectorAll; NO acepta text=/role=/:has-text(...) como trigger_selector; se sondea en vivo porque puede montarse tras el evento). OMITIR para medir el propio trigger (ej. hover sobre un botón)"},
                "target_within_trigger": {"type": "string", "description": "CSS relativo al trigger YA RESUELTO (clickable.querySelectorAll) — para el caso común de transform propagado padre→hijo (Motion whileHover en un <a>, medido en su <span>/<svg> hijo). Sigue a trigger_nth automáticamente: cambiar trigger_nth mueve el target al icono de ESE trigger sin reindexar nth global (evita el falso negativo por desalineación). Tiene precedencia sobre target_selector"},
                "target_nth": {"type": "integer", "default": 0, "description": "índice del match (global con target_selector; dentro del trigger con target_within_trigger — normalmente 0)"},
                "event": {"type": "string", "enum": ["click", "hover"], "default": "click"},
                "reset": {"type": "string", "enum": ["escape", "reload", "none"], "default": "escape", "description": "cierra el overlay tras medir para destapar el próximo trigger (escape rápido pero app-dependiente; reload siempre funciona)"},
                "timeout_ms": {"type": "integer", "default": 2500},
                **tab,
            }, "required": ["trigger_selector"]},
        ),
        types.Tool(
            name="long_tasks",
            description="Detecta long tasks / long-animation-frames que bloquean el render durante una ventana. Output: total bloqueado, LoAF, top-3 ofensores, verdict.",
            inputSchema={"type": "object", "properties": {
                "duration_ms": {"type": "integer", "default": 3000},
                "action": {"type": "string", "enum": ["scroll", "none"], "default": "none"},
                "scroll_px": {"type": "integer", "default": 2000},
                "device_class": {"type": "string", "enum": ["desktop", "flagship", "mid", "low_end"],
                                 "description": "capacidad del dispositivo bajo la que medir (ver set_device_class). Medir en desktop cuando el problema es de celu da siempre verde."},
                **tab,
            }},
        ),
        types.Tool(
            name="entrance_animation_check",
            description="Verifica si la animación de ENTRADA on-load de un elemento realmente dispara (muestrea opacity/transform tras recargar) o si aparece estático ('no se siente'). Para animaciones disparadas por click/hover usá interaction_animation. Selector soporta CSS, `text=...`, `role=...`, `:has-text(...)`. Reporta prefers-reduced-motion.",
            inputSchema={"type": "object", "properties": {
                "selector": {"type": "string"},
                "nth": {"type": "integer", "default": 0},
                "settle_ms": {"type": "integer", "default": 1200},
                "reload_first": {"type": "boolean", "default": True},
                **tab,
            }, "required": ["selector"]},
        ),
        types.Tool(
            name="web_vitals",
            description="Core Web Vitals de la page (LCP, CLS, INP, TBT) vía PerformanceObserver. INP correlaciona con 'botones lentos'.",
            inputSchema={"type": "object", "properties": {
                "url": {"type": "string", "description": "navega antes de medir (opcional)"},
                "settle_ms": {"type": "integer", "default": 4000},
                "device_class": {"type": "string", "enum": ["desktop", "flagship", "mid", "low_end"],
                                 "description": "capacidad del dispositivo bajo la que medir (ver set_device_class). Medir en desktop cuando el problema es de celu da siempre verde."},
                **tab,
            }},
        ),
        types.Tool(
            name="screenshot",
            description="Captura PNG. return='inline' (default) devuelve la imagen base64 por el protocolo — se ve directo en el resultado, mejor para inspección visual humana o del agente. return='path' guarda en --artifact-dir y devuelve la ruta + las dimensiones REALES de la imagen (token-cheap, requiere un Read aparte para verla; útil en corridas largas con muchas capturas donde no hace falta ver cada una). Con `selector` recorta a ese elemento (scroll-into-view + bounding box); OJO: un ancestro con overflow (tabla en un div scrollable) puede clipear el contenido — para capturar todo usá full_page=true o apuntá el selector al contenedor scrollable. Las dims reportadas (≈viewport ⇒ probablemente recortó) ayudan a detectarlo. NOTA scrollbars: en headless el scrollbar sale thin/overlay (casi no se ve, no representa al usuario real); para captar/auditar el scrollbar clásico usá set_mode(headed=true).",
            inputSchema={"type": "object", "properties": {
                "selector": {"type": "string", "description": "recorta a un elemento (opcional)"},
                "full_page": {"type": "boolean", "default": False},
                "return": {"type": "string", "enum": ["path", "inline"], "default": "inline"},
                **tab,
            }},
        ),
        types.Tool(
            name="record_trace",
            description="Graba un Playwright trace (pesado, opt-in) a --artifact-dir. Abrir con 'npx playwright show-trace'.",
            inputSchema={"type": "object", "properties": {
                "duration_ms": {"type": "integer", "default": 4000},
                "action": {"type": "string", "enum": ["scroll", "none"], "default": "none"},
                "scroll_px": {"type": "integer", "default": 2000},
                **tab,
            }},
        ),
        # ── emulación de CAPACIDAD (el celu lento), distinta de la de FORMA (`device`) ──
        types.Tool(
            name="set_device_class",
            description=(
                "Emula la CAPACIDAD del dispositivo: CPU lenta, red móvil, pocos cores, poca RAM. "
                "Es el eje que le FALTA a `device`, que solo emula la forma (viewport/UA/touch) y por "
                "eso 'en responsive se ve perfecto' mientras en el celu real hay stutter. "
                "Clases: desktop (sin throttle) · flagship (1.5x, wifi) · mid (4x, fast_4g) · "
                "low_end (6x, slow_4g, 4 cores, 2GB). Pegajosa: la tab la conserva entre navegaciones, "
                "y cada clase vive en su propia tab (podés comparar sin perder ninguna). "
                "Sin `name` lista las clases. Solo chromium/chrome (va por CDP). "
                "OJO: NO toca la GPU — si el jank es por blur/WebGL, eso es gpu_tier."),
            inputSchema={"type": "object", "properties": {
                "name": {"type": "string", "enum": list(_DEVICE_CLASSES),
                         "description": "clase a aplicar; omitir para listar"},
                "cpu_rate": {"type": "number",
                             "description": "pisa el multiplicador de CPU de la clase (ver calibrate)"},
                **tab,
            }},
        ),
        types.Tool(
            name="calibrate",
            description=(
                "Mide la CPU de ESTA máquina (benchmark index estilo Lighthouse) y traduce cada "
                "dispositivo objetivo a un multiplicador concreto. Necesario porque '6x' significa "
                "cosas distintas en cada equipo: sin calibrar, ningún umbral de FPS es reproducible "
                "en otra máquina ni en CI."),
            inputSchema={"type": "object", "properties": {
                "duration_ms": {"type": "integer", "default": 700},
                **tab,
            }},
        ),
        types.Tool(
            name="gpu_info",
            description=(
                "Reporta el backend gráfico REAL (renderer WebGL + feature status del browser). "
                "Importa mucho más de lo que parece: headless suele caer a SwiftShader — rasterizado "
                "por CPU — sin avisar, y entonces todo FPS de canvas/WebGL/blur que midas no "
                "representa ni tu desktop ni un celu. Corrélo antes de creerle a una medición gráfica."),
            inputSchema={"type": "object", "properties": {**tab}},
        ),
        types.Tool(
            name="frame_stats",
            description=(
                "Frames dropeados según el COMPOSITOR del browser (vía trace), no vía requestAnimationFrame. "
                "Es más fiel que measure_fps bajo throttling: el contador rAF corre en el main thread "
                "ralentizado y compite con la página que está midiendo. Por defecto dispara un fling "
                "táctil real. Solo chromium/chrome."),
            inputSchema={"type": "object", "properties": {
                "duration_ms": {"type": "integer", "default": 3000},
                "action": {"type": "string", "enum": ["touch_scroll", "scroll", "none"],
                           "default": "touch_scroll"},
                "scroll_px": {"type": "integer", "default": 2000},
                "device_class": {"type": "string", "enum": list(_DEVICE_CLASSES)},
                **tab,
            }},
        ),
        types.Tool(
            name="scroll_gesture",
            description=(
                "Scroll por GESTO TÁCTIL real (fling del compositor, vía CDP), no window.scrollBy. "
                "La diferencia importa: scrollBy corre en el main thread y nunca recorre el camino "
                "que hace un dedo en un celu — justo el que se traba cuando hay listeners "
                "touch/wheel no-passive. Requiere allow_interact + chromium o chrome."),
            inputSchema={"type": "object", "properties": {
                "distance_px": {"type": "integer", "default": 1500},
                "duration_ms": {"type": "integer", "default": 500},
                "device_class": {"type": "string", "enum": list(_DEVICE_CLASSES)},
                **tab,
            }},
        ),
        types.Tool(
            name="mobile_perf_audit",
            description=(
                "Busca las CAUSAS del jank móvil, no el síntoma: listeners touch/wheel no-passive "
                "(la causa clásica de scroll trabado en celu que en desktop no se nota), área total "
                "de blur/backdrop-filter, animaciones sobre props que disparan layout, exceso de "
                "will-change, canvas por megapíxeles, filtros SVG, imágenes sobredimensionadas. "
                "Devuelve hallazgos priorizados con el fix de cada uno. Complementa measure_fps: "
                "ese dice que está lento, este dice qué lo pone lento."),
            inputSchema={"type": "object", "properties": {
                "reload": {"type": "boolean", "default": True,
                           "description": "recarga para instrumentar addEventListener; sin esto no "
                                          "se detectan los listeners no-passive"},
                "settle_ms": {"type": "integer", "default": 1200},
                "device_class": {"type": "string", "enum": list(_DEVICE_CLASSES)},
                **tab,
            }},
        ),
        types.Tool(
            name="perf_matrix",
            description=(
                "La misma página medida en varias device_class lado a lado (desktop/mid/low_end por "
                "defecto), en una tabla. Responde de una '¿en qué punto se rompe?' — que es "
                "exactamente lo que no se ve midiendo solo en desktop. Cada clase queda en su propia "
                "tab para inspeccionarla después con mobile_perf_audit."),
            inputSchema={"type": "object", "properties": {
                "url": {"type": "string", "description": "navega antes de medir (opcional)"},
                "classes": {"type": "array", "items": {"type": "string", "enum": list(_DEVICE_CLASSES)},
                            "description": "default: desktop, mid, low_end"},
                "device": {"type": "string", "description": "preset a emular en todas las filas "
                                                            "(ej. 'Pixel 7'); omitir = desktop"},
                "action": {"type": "string", "enum": ["touch_scroll", "scroll", "none"],
                           "default": "touch_scroll"},
                "duration_ms": {"type": "integer", "default": 2500},
                "scroll_px": {"type": "integer", "default": 2000},
                "browser": {"type": "string", "enum": list(_CHROMIUM_FAMILY), "default": "chromium",
                            "description": "motor (el throttling va por CDP: chromium o chrome)"},
            }},
        ),
    ]


@app.call_tool()
async def call_tool(name: str, arguments: dict):
    try:
        if name == "status":
            result = await _status_line()
        elif name in _DISPATCH:
            result = await _DISPATCH[name](arguments or {})
        else:
            result = f"Tool desconocido: {name}"
    except PWTimeout as e:
        result = f"[timeout] {name}: {e}"
    except PWError as e:
        msg = str(e)
        if any(s in msg for s in ("Target closed", "has been closed", "disconnected", "browser has been closed")):
            try:
                async with _lock:
                    await _teardown_quiet_locked()
            except Exception:
                pass
            result = f"[browser-reset] {name}: el browser se cerró; reintentá, se relanza solo."
        else:
            result = f"Error webprobe ({name}): {msg}"
    except Exception as e:
        result = f"Error ({name}): {e}"

    if isinstance(result, (types.ImageContent, types.TextContent)):
        return [result]
    return [types.TextContent(type="text", text=str(result))]


async def main():
    asyncio.create_task(_reaper_loop())
    async with stdio_server() as (read_stream, write_stream):
        await app.run(read_stream, write_stream, app.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
