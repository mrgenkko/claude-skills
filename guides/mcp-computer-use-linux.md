# MCP computer-use-linux — control del escritorio real

Binario de terceros (Rust, MIT): <https://github.com/agent-sh/computer-use-linux>. Versión fijada
**0.7.73**, en `~/.claude/mcp-servers/computer-use-linux/`. Maneja mouse, teclado y ventanas del equipo
en el que corre, también en Wayland. Reglas de uso: skill `/computer-use-linux`.

Claude no habla con el binario sino con `server.py`, un filtro nuestro que va delante:

- Reemplaza `command_line` por `[oculto]`. El binario la incluye por cada terminal abierta en
  `list_windows`, `focused_window`, `get_app_state` y otras, y ahí puede haber claves. La tapa
  también dentro de cadenas con JSON, el formato en que el `doctor` devuelve la lista de ventanas.
- Bloquea `list_apps` (argumentos de todos los procesos), `run_batch` (varias acciones con una sola
  confirmación), `run_shell` y el REPL (`js`, `js_reset`).
- Descarta las variables `COMPUTER_USE_LINUX_*` heredadas, que podrían encender `run_shell`.

No tapa títulos de ventana, texto del árbol ni capturas: de eso se ocupan las reglas de la skill.

Se eligió sobre NVIDIA NOCA (dic-2026) porque el controlador de NOCA 0.0.1 no soporta Wayland y NOCA no
expone un servidor MCP.

## Instalar

```bash
servers/computer-use-linux/install.sh           # filtro y binarios, verificados contra un sha256
servers/computer-use-linux/install.sh --setup   # además: accesibilidad y extensión de GNOME
# cerrar sesión y volver a entrar: GNOME carga las extensiones nuevas al iniciar
.venv/bin/python tools/add-mcp-to-project.py /ruta/al/proyecto --only computer-use-linux
```

Sin `--only` el script no lo agrega (`SOLO_NOMBRADOS`), para que un registro masivo no reparta el control
del escritorio; si ya está, `--update` sí lo refresca. En Codex no se registra: los permisos de abajo son de
Claude Code.

`--setup` cambia dos cosas: `toolkit-accessibility` a `true` y la extensión
`computer-use-linux@avifenesh.dev` en `~/.local/share/gnome-shell/extensions/`. El valor previo de la
primera queda en `~/.claude/mcp-servers/computer-use-linux/gnome-antes.txt`.

## Configuración (`config/mcps.json`)

| Campo | Default | Efecto |
|---|---|---|
| `hide_typed_text` | `true` | El aviso en pantalla no muestra lo que se escribe |
| `persist_portal_grants` | `false` | `true` guarda lo autorizado en el portal (teclado, portapapeles y puntero) en `~/.local/state/computer-use-linux/`; en `false`, GNOME pregunta en cada arranque del MCP |

## Permisos en Claude Code

El registro no los escribe: van a mano en `.claude/settings.local.json` de cada proyecto. Sin ellos, que se
pida confirmación depende del modo de permisos de la sesión.

```json
{"permissions": {
  "allow": ["mcp__computer-use-linux__doctor", "mcp__computer-use-linux__list_windows",
            "mcp__computer-use-linux__focused_window", "mcp__computer-use-linux__get_app_state",
            "mcp__computer-use-linux__get_tree_page"],
  "ask": ["mcp__computer-use-linux__screenshot", "mcp__computer-use-linux__activate_window",
          "mcp__computer-use-linux__click", "mcp__computer-use-linux__drag",
          "mcp__computer-use-linux__move_window", "mcp__computer-use-linux__perform_action",
          "mcp__computer-use-linux__press_key", "mcp__computer-use-linux__reset_portal_session",
          "mcp__computer-use-linux__resize_window", "mcp__computer-use-linux__scroll",
          "mcp__computer-use-linux__set_value", "mcp__computer-use-linux__setup_accessibility",
          "mcp__computer-use-linux__setup_window_targeting", "mcp__computer-use-linux__type_text"],
  "deny": ["mcp__computer-use-linux__list_apps", "mcp__computer-use-linux__run_batch"]
}}
```

## Cómo llega cada acción en GNOME

| Acción | Vía | Diálogo |
|---|---|---|
| Leer botones y textos, `set_value`, `perform_action` | AT-SPI | no |
| Mouse | `/dev/uinput` (el usuario ya tiene permiso, sin root) | no |
| Teclado | portal RemoteDesktop | sí, por arranque del MCP |
| Ventanas y capturas | extensión de GNOME; sin ella, portal | con extensión, no |

Rechazar el diálogo del teclado no corta el mouse ni AT-SPI, que no pasan por el portal. Para cortar todo:
desconectar el MCP desde `/mcp` o cerrar la sesión de Claude Code.

## Fallas

**«failed to connect to AT-SPI bus … No such file»** con el `doctor` en verde. El servicio está vivo, pero su
socket fue borrado; el `doctor` solo pregunta la dirección. Comprobar y reparar:

```bash
ls /run/user/$(id -u)/at-spi/bus                      # si no existe, es esto
systemctl --user restart at-spi-dbus-bus.service      # o cerrar sesión; después, reabrir las apps
```

**`type_text` rechaza el texto**: las tildes, ¿ y ¡ no se pueden teclear con `latam`. Usar `set_value` o
`paste_fallback: true`. Con tildes y saltos de línea juntos falla también con `paste_fallback`: mandar una
línea por llamada con `press_key` Enter en medio, o `set_value` con el texto completo.

**`can_capture_screenshots: false`** con estado `unverified`: es normal, el `doctor` no hace capturas. Se
comprueba con `screenshot` sobre una ventana.

**El resultado no refleja la acción**: `resize_window` devuelve el tamaño anterior, y `content` recorta el
salto de línea final. Releer con `list_windows`, o mirar `character_count` y `caret_offset`.

**`can_query_windows: false`**: falta cerrar sesión después de `--setup`.

**Página con tablas en una app WebKitGTK que se cierra** al leer el árbol: issue #591, abierto en 0.7.73.

## Actualizar

El proyecto publica varias versiones por mes y depende casi por completo de una persona. Leer el CHANGELOG,
cambiar `VERSION` y los dos `SHA_*` en `install.sh`, correrlo con `--setup` y cerrar sesión. Revisar también
si alguna tool nueva devuelve comandos de procesos con otro nombre de campo: el filtro solo conoce
`command_line`.

## Quitar

Con `persist_portal_grants` en `true`, pedir antes `reset_portal_session` con `devices: "all"`.

```bash
.venv/bin/python tools/add-mcp-to-project.py /ruta/al/proyecto --remove --only computer-use-linux
gnome-extensions disable computer-use-linux@avifenesh.dev
rm -r ~/.local/share/gnome-shell/extensions/computer-use-linux@avifenesh.dev
# volver la accesibilidad a su valor previo, antes de borrar la carpeta que lo guarda
gsettings set org.gnome.desktop.interface toolkit-accessibility \
  "$(sed -n 's/^toolkit-accessibility=//p' ~/.claude/mcp-servers/computer-use-linux/gnome-antes.txt)"
rm -r ~/.claude/mcp-servers/computer-use-linux
rm -rf ~/.local/state/computer-use-linux          # permisos del portal guardados, si los hubo
```
