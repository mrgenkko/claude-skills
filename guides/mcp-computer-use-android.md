# MCP computer-use-android — el celular real por ADB

Servidor propio: `~/.claude/mcp-servers/computer-use-android/server.py` (fuente en
`servers/computer-use-android/`). Versión **0.1.0**. Envuelve `adb` con stdlib y `mcp`; `Pillow`, si
está, achica las capturas. Reglas de uso: skill `/computer-use-android`.

Reemplaza el ritual manual de cada sesión (`adb devices`, `adb tcpip`, `adb connect`,
`adb reverse tcp:…`, `adb forward tcp:9333 localabstract:chrome_devtools_remote`, tocar la pantalla
para que no se apague) por dos llamadas: `prepare` al empezar y `release` al terminar.

Probado contra un Samsung A03 (SM-A035M, Android 13, Chrome 159) con adb 34.0.5.

## Instalar

```bash
servers/computer-use-android/install.sh     # verifica adb, Pillow al venv, copia server.py
.venv/bin/python tools/add-mcp-to-project.py /ruta/al/proyecto --only computer-use-android
ln -s "$HOME/Mrgenkko Skills/.claude/skills/computer-use-android" /ruta/al/proyecto/.claude/skills/
```

En el celular, una sola vez: Ajustes → Acerca del teléfono → tocar siete veces «Número de
compilación»; después Opciones de desarrollador → Depuración por USB. Al enchufarlo, aceptar
«¿Permitir depuración por USB?» marcando «Permitir siempre».

Sin `--only` el script no lo agrega (`SOLO_NOMBRADOS`), igual que a `computer-use-linux`: maneja el
teléfono personal entero. En Codex no se registra, porque los permisos de abajo son de Claude Code.

## Configuración (`config/mcps.json`)

| Campo | Default | Efecto |
|---|---|---|
| `serial` | `""` | Celular por defecto (serial, modelo o `ip:puerto`). Vacío: el único conectado |
| `prefer` | `"usb"` | Transporte cuando el mismo celular está por los dos. `wifi on` lo cambia solo |
| `allow_shell` | `false` | Habilita la tool `shell` (`adb shell` arbitrario) |
| `blocked_packages` | `[]` | Paquetes que no se leen ni se tocan, con comodines (`com.mibanco.*`). Se suman a los gestores de claves, autenticadores y billeteras que ya vienen bloqueados |
| `browser` | `com.android.chrome` | Navegador para `grant` y para abrir la primera pestaña |
| `adb_bin` | `""` | Ruta de `adb`; vacío = el del `PATH` |
| `tcp_port` | `5555` | Puerto de ADB por Wi-Fi |
| `wifi_screen_timeout_ms` | `1800000` | Tiempo de espera de pantalla mientras se trabaja sin cable |
| `max_image_side` | `1600` | Lado mayor de las capturas; por encima se achican |

## Tools

| Grupo | Tools |
|---|---|
| Conexión | `devices`, `status`, `prepare`, `wifi`, `reverse`, `release`, `grant` |
| Pantalla | `screenshot`, `ui_tree`, `tap`, `swipe`, `type_text`, `key`, `open_app` |
| Web (DevTools) | `web_tabs`, `web_open`, `web_close`, `web_eval`, `web_tap`, `web_type`, `web_console`, `web_screenshot`, `web_perf`, `web_fps` |
| Diagnóstico | `logcat`, `shell` (gate `allow_shell`) |

## Permisos en Claude Code

El registro no los escribe: van a mano en `.claude/settings.local.json` de cada proyecto. Propuesta:
conexión y lectura sin preguntar, todo lo que actúa sobre el teléfono con confirmación.

```json
{"permissions": {
  "allow": ["mcp__computer-use-android__devices", "mcp__computer-use-android__status",
            "mcp__computer-use-android__prepare", "mcp__computer-use-android__release",
            "mcp__computer-use-android__wifi", "mcp__computer-use-android__reverse",
            "mcp__computer-use-android__ui_tree", "mcp__computer-use-android__web_tabs",
            "mcp__computer-use-android__web_console", "mcp__computer-use-android__web_perf",
            "mcp__computer-use-android__web_screenshot", "mcp__computer-use-android__logcat"],
  "ask": ["mcp__computer-use-android__screenshot", "mcp__computer-use-android__tap",
          "mcp__computer-use-android__swipe", "mcp__computer-use-android__type_text",
          "mcp__computer-use-android__key", "mcp__computer-use-android__open_app",
          "mcp__computer-use-android__web_open", "mcp__computer-use-android__web_eval",
          "mcp__computer-use-android__web_tap", "mcp__computer-use-android__web_type",
          "mcp__computer-use-android__web_fps", "mcp__computer-use-android__web_close",
          "mcp__computer-use-android__grant", "mcp__computer-use-android__shell"]
}}
```

Las de `allow` no pueden dañar nada por diseño: `prepare` y `wifi` solo tocan ajustes que `release`
devuelve, `web_tabs` solo lista, y `web_console` y `web_perf` recargan sin `tab` explícito únicamente
las pestañas que abrió el MCP. Dar permisos a Chrome (`grant`) y cerrar pestañas (`web_close`) son
tools aparte justamente para que queden en `ask`. Con un celular solo de pruebas, las demás `web_*`
pueden pasar a `allow`.

## Qué cambia en el celular, y cómo vuelve

`prepare` guarda el valor previo de cada ajuste antes de tocarlo, en
`~/.local/state/computer-use-android/state.json`, y `release` lo restaura aunque el MCP se haya
reiniciado en el medio. Si el ajuste no existía, `release` lo borra.

| Ajuste | Valor | Cuándo |
|---|---|---|
| `global stay_on_while_plugged_in` | `7` (cargador, USB e inalámbrico) | siempre |
| `system screen_off_timeout` | `wifi_screen_timeout_ms` | solo por Wi-Fi: sin cargar, lo anterior no rige |
| `system show_touches` | `1` | con `show_touches: true` |
| permisos del navegador (`pm grant`) | cámara, micrófono, ubicación, notificaciones | con la tool `grant`; **no se revocan**, porque `pm revoke` mata el proceso de Chrome |

El mismo archivo guarda la dirección Wi-Fi de cada celular y la lista de puentes que tienen que
existir. Los valores son números y puertos; no hay credenciales.

Dos sesiones sobre el mismo celular comparten ese archivo: cada tool toma un candado de archivo
(`lock`, al lado) mientras corre, así que se turnan en vez de pisarse.

## Wi-Fi

`prepare` con `wifi: true` (o `wifi` con `action: on`) hace, con el cable puesto:

1. lee la IP de `wlan0` y exige que sea de red local;
2. `adb tcpip 5555`, que reinicia `adbd` en modo TCP;
3. `adb connect ip:5555`, con reintentos;
4. recrea en el transporte nuevo los puentes que había;
5. sube el tiempo de espera de la pantalla.

Si el paso 3 falla porque la PC no llega al celular (red de invitados, clientes aislados), `adbd` vuelve
a USB en el momento: el puerto no queda abierto en una red donde no sirve.

El modo TCP dura hasta reiniciar el celular. Mientras tanto, cualquier sesión se reconecta sola a la
dirección recordada. `release` con `usb: true` (o `wifi` con `action: off`) devuelve `adbd` a USB y
cierra el puerto; se niega si el cable no está, porque el celular quedaría sin ADB.

El puerto 5555 queda abierto en la red local mientras dure. ADB sigue pidiendo la clave de esta PC, así
que otro equipo vería el diálogo de autorización en el celular y no una sesión; aun así, en una red que
no sea la propia conviene cerrarlo al terminar.

Depuración inalámbrica de Android 11+ (emparejada con código): el emparejamiento se hace una vez a
mano con `adb pair ip:puerto` en una terminal. Después, `wifi` con `address: "ip:puerto"` conecta, y
`devices` lista lo que el celular anuncia por mDNS.

## Lo que costó descubrir

- **Los puentes mueren con cada reinicio de `adbd`**: cambio de transporte, USB re-enumerado, Wi-Fi
  caído. Recrearlos una vez no alcanza. El server anota los que deben existir, incluidos los que
  encontró hechos a mano al empezar, y los rehace al inicio de cada llamada.
- **`adb reverse --list` es global**: lista los `reverse` de todos los transportes, y un puerto no se
  puede pedir dos veces. `adb forward --list` sí distingue por serial.
- **Samsung abre «¿Permitir acceso a datos del teléfono?»** (`com.samsung.android.mtp`) cada vez que
  `adbd` se reinicia con el cable puesto, y queda delante de Chrome. La vez que quedó abierto, los
  puentes se perdieron al rato; cerrándolo enseguida, no (28 s de seguimiento). El server lo cierra
  con `back`, que no concede nada.
- **`/json/new` devuelve 500 en Chrome de Android.** Las pestañas se abren con `Target.createTarget`
  por el WebSocket del navegador (`/json/version`); si falla, con un intent `VIEW`.
- **DevTools rechaza un WebSocket con cabecera `Origin`** salvo `--remote-allow-origins`. El cliente
  del server no la manda.
- **`input text` solo escribe ASCII**: con una ñ lanza `NullPointerException` en Android 13. Por eso
  existe `web_type`, que usa `Input.insertText` y acepta cualquier Unicode.
- **`input text` lee `%s` como un espacio**, sin forma de escaparlo: «100%sure» salía «100 ure».
  `type_text` parte el texto entre el `%` y la `s` y lo manda en dos órdenes.
- **`adb reverse` llega a un dev server que escucha solo en `::1`** (Vite y Node 17+ con `localhost`):
  prueba 127.0.0.1 y después IPv6. El aviso de «no hay nada escuchando» mira las dos.
- **`focus()` por JavaScript no da el foco de Android.** Sin un toque real en el campo, las teclas de
  `type_text` van a la barra de direcciones de Chrome.
- **Chrome no publica la página en el árbol de accesibilidad** si no hay un servicio activo: `ui_tree`
  ve la barra y un nodo «Vista web» vacío.
- **`stay_on_while_plugged_in` solo rige cargando.** Desenchufado, la pantalla se apaga por tiempo.
- **Un formulario con campo de contraseña abre la hoja de contraseñas guardadas de Chrome** al
  enfocar el usuario, y `ui_tree` lee las cuentas que lista. Se cierra con `back`; elegir una
  rellenaría la clave en la página.
- **Tras reabrir Chrome, DevTools solo lista las pestañas ya cargadas.** Las restauradas aparecen
  cuando el usuario las toca; no contestan a nada mientras tanto.
- **`replMode` de DevTools no espera las promesas.** Admite `await` suelto, pero una expresión que
  devuelve una promesa (`fetch(…).then(…)`, una función `async`) sale como `{}`. `web_eval` evalúa
  normal y solo ante un `SyntaxError` reintenta en `replMode` y dentro de un bloque, que además
  evita el «Identifier has already been declared» de dos llamadas seguidas con el mismo `const`.
- **Un `forward` pertenece a un transporte.** El hecho por USB no figura al listar por Wi-Fi. El
  server mira los de todos los transportes del mismo celular.
- **Un deslizamiento hacia arriba que empieza con la página en el tope es el pull-to-refresh de
  Chrome**: recarga la página y se lleva el contador de frames. `web_fps` lee `scrollY` antes de cada
  gesto y solo sube lejos del tope; en una página sin recorrido desliza siempre hacia abajo.
- **`scrollIntoView` respeta `scroll-behavior: smooth`**: devuelve el control con el scroll a medio
  camino y el rectángulo medido queda viejo. `web_tap` lo pide con `behavior: 'instant'`.
- **Un menú o un desplegable enfoca una ventana `PopupWindow:…`**, sin nombre de paquete. El bloqueo
  de apps mira además `mFocusedApp`, que sigue nombrando a la app que lo abrió.
- **Los sockets `stetho_*_devtools_remote`** son el inspector interno de otras apps (Mensajes de
  Google, por ejemplo), no páginas web. Se descartan.

## Fallas

**«el celular está conectado pero no autorizó esta PC»**: desbloquearlo y aceptar el diálogo de
depuración. Si no aparece, revocar las autorizaciones en Opciones de desarrollador y reenchufar.

**«no pude conectar a ip:5555»**: la PC y el celular no se ven. Las redes de invitados y algunos
routers aíslan los clientes entre sí; probar con el punto de acceso de la PC o del celular.

**«X no respondió en Ns»** en una tool `web_*`: la pestaña está en segundo plano o la pantalla apagada,
y Chrome no dibuja. `prepare`, y `web_open` con ese `tab`.

**«adelante está …, no el navegador»** en `web_fps`: hay otra app o un diálogo encima. `web_fps` se
niega para no deslizar sobre otra cosa.

**«uiautomator no pudo leer la pantalla»**: hay una animación continua, un video o una ventana
protegida. `screenshot`, o `web_eval` si es una página.

**Captura negra**: la app marca la ventana como segura (bancos, gestores de claves). Es deliberado.

## Sin probar en el aparato

La depuración inalámbrica emparejada con código (mDNS). Lo demás se probó en el A03: USB, paso a
Wi-Fi y vuelta, trabajo con el cable desenchufado (carga, FPS, escritura, pantalla encendida más
allá del tiempo original), reconexión sola desde un `adb devices` vacío, `release` por Wi-Fi, la
negativa a volver a USB sin cable, `grant`, `web_open` con Chrome cerrado y el celular bloqueado
con PIN.

## Quitar

```bash
# con el celular conectado: release con usb=true, para cerrar el puerto TCP y restaurar los ajustes
.venv/bin/python tools/add-mcp-to-project.py /ruta/al/proyecto --remove --only computer-use-android
rm -r ~/.claude/mcp-servers/computer-use-android ~/.local/state/computer-use-android
```
