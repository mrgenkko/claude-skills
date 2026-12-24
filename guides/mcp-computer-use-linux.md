# MCP computer-use-linux — control del escritorio real

Binario de terceros (Rust, MIT): <https://github.com/agent-sh/computer-use-linux>. Versión fijada
**0.7.73**, en `~/.claude/mcp-servers/computer-use-linux/`. Maneja mouse, teclado y ventanas del equipo
en el que corre, también en Wayland. Reglas de uso: skill `/computer-use-linux`.

Claude no habla con el binario sino con `server.py` (0.1.2), un filtro nuestro que va delante:

- **Tapa lo que parece una credencial** en todo lo que devuelve el binario. `command_line`, que viene
  por cada terminal abierta, sale como `[oculto]`. Títulos de ventana y textos del árbol pasan por los
  mismos patrones que el MCP del celular: una URL con `code=`, `state=` o `token=`, un `Bearer`, un
  JWT, un `clave=valor`. Se agregó tras ver el `code` de un callback de OAuth en el título de una
  pestaña.
- **Decide por perfil de uso** qué apps se pueden operar sin preguntar (sección «Perfiles»).
- Bloquea `list_apps` (argumentos de todos los procesos), `run_batch` (varias acciones juntas, sin
  pasar una por una por el perfil), `run_shell` y el REPL (`js`, `js_reset`).
- Descarta las variables `COMPUTER_USE_LINUX_*` heredadas, que podrían encender `run_shell`.

No tapa lo que no parezca una credencial ni el contenido de las capturas: de eso se ocupan las reglas
de la skill.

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
| `auto_apps` | `[]` | Apps que se operan sin pedir el perfil, por `app_id` o `wm_class` o una parte (`"pixelorama"`). Para las que no manejan nada privado |
| `blocked_apps` | `[]` | Apps que ni se leen ni se operan, con comodines (`"*mibanco*"`). Se suman a los gestores de claves |
| `default_profile` | `"lectura"` | `"escritorio"` arranca con todo habilitado y no pregunta nunca |

## Perfiles de uso

El filtro decide qué pasa según el perfil activo, así que Claude Code no pregunta en cada clic.

| Perfil | Cómo se obtiene | Qué cubre |
|---|---|---|
| `lectura` | es el inicial, no pregunta | `doctor`, `list_windows`, `focused_window`, y `get_app_state` / `get_tree_page` de una ventana nombrada que no sea una terminal ni el editor |
| `apps` | una aprobación por sesión, nombrando las apps | Todas las acciones y la captura de ventana sobre esas apps (y las de `auto_apps`). Otra app pide otra aprobación, que se suma |
| `escritorio` | una aprobación por sesión | Cualquier app, la captura de pantalla entera, y mirar el contenido de una terminal o del editor |

Cuando una acción cae fuera del perfil, el filtro la rechaza diciendo qué pedir. El agente llama a
`profile` con el motivo, y **ese es el único aviso que ve el usuario**; vale hasta que termina la
sesión. `profile` y `reveal` son tools del filtro, no del binario, y van marcadas
(`anthropic/requiresUserInteraction`) para que Claude Code pregunte siempre, igual que las tres de
configuración (`setup_accessibility`, `setup_window_targeting`, `reset_portal_session`).

Tres límites que no dependen del perfil:

- **Toda acción y toda lectura dicen sobre qué ventana.** Vale `window_id`, `pid`, `app_id` o
  `wm_class`, también cuando la llamada nombra un elemento: un `element_index` o un `snapshot_id`
  solos no alcanzan, porque sin ventana el teclado va a la que tenga el foco. Por título, por
  coordenadas sueltas o con el foco actual se rechaza. Los campos de terminal (`tty`, `terminal_*`)
  y `browser_tab` no se aceptan: el binario los combina con otros destinos a su manera.
- **Los atajos del escritorio no se mandan.** `press_key` rechaza Super, Ctrl+Alt y los de Alt que
  toma GNOME Shell (Alt+F2 abre «Ejecutar un comando», Alt+Tab cambia de ventana): con una app
  cualquiera aprobada alcanzaban para salir de ella.
  La app tiene que estar en el último `list_windows`, y se elige en el orden del binario (`window_id`,
  `pid`, `app_id`, `wm_class`): al binario le llega solo ese campo. Un elemento (`element_index`,
  `element_identifier`, `name`…) tiene que ser de la misma app que la ventana de destino.
- **Un punto tiene que quedar atado a la ventana.** `click` y `scroll` por coordenadas piden
  `relative: true` (el punto medido desde la esquina de la captura de esa ventana, y dentro de su
  tamaño) o `delivery: "background"`, donde el binario exige que caiga sobre ella. En píxeles del
  escritorio podría caer en la terminal de al lado o en el «Permitir» del editor. `drag` con la
  entrega normal ignora la ventana de destino: solo pasa con `delivery: "background"`.
- **Terminales y el editor donde corre el agente no se operan nunca.** Escribir en una terminal
  saltea los permisos de Bash, y en VSCode el agente se aprobaría sus propios avisos. Mirar su
  contenido pide `escritorio`: es donde más fácil hay una clave a la vista (un `cat .env`, un archivo
  abierto). Se reconocen por la marca `terminal` de `list_windows` y por nombre (`code`, `cursor`,
  `ptyxis`…).
- **Las apps de claves ni se leen**: KeePassXC, Bitwarden, 1Password, Contraseñas y claves, el
  diálogo del llavero y los de polkit, más las de `blocked_apps`.

## Credenciales: tapadas, y a pedido

Todo texto que sale del server pasa por un tapado: lo que parece una credencial se reemplaza por
`[oculto:tipo#n]`. Reconoce cabeceras `Authorization` y `Cookie`, `Bearer`, URLs con usuario y clave,
JWT, parámetros de OAuth en una URL (`code`, `state`, `access_token`…), pares `clave=valor` cuyo nombre
las delata (`password`, `secret`, `token`, `api_key`, `*_KEY`…), prefijos conocidos (`ghp_`, `sk-`,
`sk_live_`, `AKIA`, `ya29.`…), bloques de clave privada y tiras largas que mezclan minúsculas,
mayúsculas y dígitos. No toca ids de pestañas, hashes, rutas ni literales como `false`.

El valor queda en memoria del proceso, y **solo vuelve con `reveal`**, que pregunta al usuario en cada
llamada, con cualquier perfil:

- `to: "file"` (por defecto) lo escribe en ``~/.local/state/computer-use-linux/revelados/`` con permisos 0600 y devuelve la ruta. El
  valor no aparece en la conversación: se usa desde un script que lo lee del archivo.
- `to: "chat"` lo muestra. Solo si el usuario pidió verlo.

Una captura no se puede tapar: `screenshot` se niega sobre una ventana cuyo título traía una credencial,
y sobre la pantalla entera si esa ventana o una app de claves están a la vista. Su árbol sí se lee,
tapado. `screenshot_after` pasa por las mismas reglas, y `get_app_state` llega sin imagen cuando
`screenshot` sobre esa ventana no pasaría (en `lectura`, siempre). Los
identificadores que el agente tiene que devolver tal cual (`object_ref`, `snapshot_id`) no se tocan.
Cuando un árbol no entra en la respuesta, el binario lo vuelca a un archivo con el texto crudo: el
filtro no entrega esa ruta y manda a paginar con `get_tree_page`, que sí pasa por el tapado.

Lo que el tapado no alcanza, y por eso queda en las reglas de la skill: una credencial sin forma
reconocible (un código de 6 dígitos de un SMS, una clave en hexadecimal sin nombre) y cualquier cosa
dentro de una imagen.

### Qué se probó en el escritorio real

Contra el binario 0.7.73, con el filtro instalado: lecturas, tapado de títulos y de `command_line`,
`reveal` a archivo sobre una credencial real y todos los rechazos de esta guía (28 comprobaciones).
**No se probó una acción aprobada** (un clic con `relative: true`, un `drag` con
`delivery: "background"`, `screenshot_after`): pasan por el filtro en los tests con el binario falso,
pero cómo responde el binario real a esas formas está por verse en el primer uso.

## Permisos en Claude Code

Con los perfiles alcanza un comodín. Van a mano en `.claude/settings.local.json` de cada proyecto:

```json
{"permissions": {
  "allow": ["mcp__computer-use-linux__*"],
  "ask": ["mcp__computer-use-linux__profile", "mcp__computer-use-linux__reveal",
          "mcp__computer-use-linux__setup_accessibility",
          "mcp__computer-use-linux__setup_window_targeting", "mcp__computer-use-linux__reset_portal_session"],
  "deny": ["mcp__computer-use-linux__list_apps", "mcp__computer-use-linux__run_batch"]
}}
```

Las reglas `ask` ganan sobre `allow` y se muestran también en modo auto; repiten lo que el filtro ya
marca. El bloque anterior, con cada acción en `ask`, sigue funcionando pero pregunta en cada paso.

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
si alguna tool nueva devuelve comandos de procesos con otro nombre de campo (el filtro solo conoce
`command_line`) y si las acciones nuevas aceptan `window_id`: una tool que el filtro no conoce se
trata como acción y pide perfil. Revisar también si aparece un campo de destino nuevo: el filtro quita los que conoce
(`title`, `window_title`, `app_name_or_bundle_identifier`) y rechaza los de terminal, pero uno nuevo pasaría.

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
