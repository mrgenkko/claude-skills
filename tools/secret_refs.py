"""Referencias `keyring:<id>` al llavero del SO, compartidas por mcp-secrets.py,
add-mcp-to-project.py y mcp-launch.py. Stdlib puro: `keyring` se importa al usarlo."""

import os

SERVICE = "mrgenkko-mcp"
# MRGENKKO_MCP_CONFIG apunta a otro mcps.json.
CONFIG_FILE = os.environ.get("MRGENKKO_MCP_CONFIG") or os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config", "mcps.json")
PREFIX = "keyring:"

# Credenciales por tipo → (variable de entorno o header de los remotos, flag legacy o None).
# Única tabla: el registro y el --sweep salen de acá. gcloud.key_file no está: es una ruta,
# y gcloud necesita el archivo.
SECRET_FIELDS = {
    "postgres": {"password": ("MCP_PASSWORD", "--password")},
    "redis": {"password": ("MCP_PASSWORD", "--password")},
    "ssh": {"password": ("MCP_PASSWORD", "--password"),
            "sudo_password": ("MCP_SUDO_PASSWORD", "--sudo-password")},
    "gh": {"token": ("GH_TOKEN", None)},
    "modal": {"token_id": ("MODAL_TOKEN_ID", None), "token_secret": ("MODAL_TOKEN_SECRET", None)},
    "focusyn": {"agent_key": ("X-Agent-Key", None)},
    "cloudflare": {"api_token": ("Authorization", None)},
}
# Esquema que va delante del valor en el header: el llavero guarda la clave sola.
PREFIJO_HEADER = {"cloudflare": {"api_token": "Bearer "}}


def is_ref(value) -> bool:
    return isinstance(value, str) and value.startswith(PREFIX)


def ref_id(value: str) -> str:
    return value[len(PREFIX):]


def make_ref(rid: str) -> str:
    return PREFIX + rid


def default_id(name: str, field: str) -> str:
    """Id que asigna la migración: una entrada por instancia."""
    return f"{name}/{field}"


def secret_fields(entry: dict) -> tuple:
    return tuple(SECRET_FIELDS.get(entry.get("type"), {}))


def destino(kind: str, campo: str) -> tuple:
    """(variable o header, flag legacy o None) de un campo secreto."""
    return SECRET_FIELDS[kind][campo]


def prefijo_header(kind: str, campo: str) -> str:
    return PREFIJO_HEADER.get(kind, {}).get(campo, "")


def explain(exc: BaseException, rid: str) -> str:
    """Mensaje accionable, sin valores. Sin D-Bus, keyring dice «No recommended backend» aunque el backend esté."""
    kind = type(exc).__name__
    if kind == "NoKeyringError":
        return (f"no hay llavero disponible para leer keyring:{rid}. Fuera de la sesión de "
                f"escritorio (SSH, cron) no hay D-Bus: estas claves solo se leen desde la sesión gráfica.")
    if kind == "KeyringLocked":
        return (f"el llavero está bloqueado o se canceló el desbloqueo (keyring:{rid}). Desbloqueá "
                f"«Inicio de sesión» en Contraseñas y claves y reintentá.")
    return f"no se pudo usar el llavero para keyring:{rid} ({kind})."
