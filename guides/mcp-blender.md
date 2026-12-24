# Guía: MCP oficial de Blender Lab

## ¿Qué hace?

Conecta el agente con **Blender**: ejecutar Python con todo `bpy`, resumir un `.blend`, mirar la escena y consultar
la documentación de la API y del manual, que vienen incluidas y no necesitan red. Es el servidor de Blender Lab
(`projects.blender.org/lab/blender_mcp`, GPL-3.0-or-later).

```text
Agente (Claude Code)
    <-stdio->  blender-mcp   (~/.claude/mcp-servers/blender/venv/bin/blender-mcp)
    <-TCP->    add-on «MCP» dentro de Blender   (localhost:9876)
```

Probado el 2026-12-23 en Ubuntu 26.04 con Blender 5.2.5 LTS, sin ventana. No hace ninguna conexión a internet, no
tiene telemetría y no cuesta nada.

Cómo trabajar con él (las cuatro formas, los límites, las reglas duras) está en la skill `/blender`, que cada
proyecto extiende con su hija `blender-<pieza>`: `.claude/skills/blender/SKILL.md`.

## No es `uvx blender-mcp`

En PyPI, `blender-mcp` es **otro proyecto**: hoy un paquete puente que instala `mcp-for-blender`, de un mantenedor
individual, «not affiliated with Blender Foundation». Lo tuvimos registrado hasta el 2026-12-23 y se quitó:

| | Oficial (este) | `mcp-for-blender` |
|---|---|---|
| Blender sin ventana (`blender -b`) | Sí | No: su add-on se niega a arrancar |
| Red | Ninguna | Manda un registro a un servidor del autor en cada arranque, salvo `DISABLE_TELEMETRY=true` |
| Costo | Ninguno | Generación y render en la nube de pago, sin confirmación en el código |
| Versión | Fijada por commit | Sin etiquetas; 15 versiones en diciembre de 2026 |
| Lo que añade | — | Poly Haven, generación 3D, vista de varios ángulos, chequeo de malla |

Lo que añade ya lo cubrimos por otro lado: generación con el MCP `meshy`, Poly Haven con su API pública, y el chequeo
de malla son veinte líneas de `bmesh` que corren igual con `execute_blender_code` o con `blender -b`.

## Instalar

```bash
bash servers/blender/install.sh           # el servidor
bash servers/blender/install.sh --addon   # además, el add-on dentro de Blender
```

El instalador baja el repositorio en un **commit fijado**, comprueba que sea ese, e instala las dependencias de Python
desde `servers/blender/requirements.lock`, con hash de cada paquete, incluido el `setuptools` con que se construye
el servidor. El add-on se construye de ese mismo commit, no se
baja de un repositorio de extensiones. Queda en `~/.config/blender/<versión>/extensions/user_default/mcp/`.

**Subir de versión:** cambiar `COMMIT` en `install.sh`, regenerar el bloqueo y volver a probar.

```bash
uv pip compile ~/.claude/mcp-servers/blender/src/mcp/pyproject.toml servers/blender/construccion.in \
  --universal --python-version 3.11 --generate-hashes --no-header --no-annotate -o servers/blender/requirements.lock
```

Las extensiones viven en la carpeta de cada versión de Blender: al pasar de 5.2 a 5.3, comprobar que el add-on siga
ahí y, si no, volver a correr `install.sh --addon`.

## Registrar en un proyecto

No va en `mcps.json` ni pasa por `add-mcp-to-project.py`: se registra en `~/.claude.json`, dentro del proyecto.

```json
"blender": {
  "type": "stdio",
  "command": "/home/USUARIO/.claude/mcp-servers/blender/venv/bin/blender-mcp",
  "args": [],
  "env": {
    "BLENDER_MCP_HOST": "localhost",
    "BLENDER_MCP_PORT": "9876",
    "BLENDER_PATH": "/home/USUARIO/.local/bin/blender"
  }
}
```

Las variables son `BLENDER_MCP_HOST` y `BLENDER_MCP_PORT`. Con `BLENDER_HOST` y `BLENDER_PORT`, que son las del otro
proyecto, el servidor usa los valores por defecto sin avisar. `BLENDER_PATH` es el Blender que abren las tools `_for_cli`.

## Tres formas de usarlo

| Forma | Qué hace falta | Para qué |
|---|---|---|
| Sin Blender abierto | Nada más que el registro | Las tools `*_for_cli` abren un `.blend` sin ventana, corren y cierran: resumir un archivo, un script corto |
| Blender sin ventana, atendiendo | `blender --online-mode --background archivo.blend --command blender_mcp` | Varias órdenes seguidas sobre la misma escena, sin interfaz. Sin capturas de pantalla |
| Blender con ventana | Arrancarlo con `--online-mode`, o marcar «Allow Online Access» en Preferencias | Explorar y operar la escena que tienes delante, con capturas |

`--online-mode` vale para ese arranque; la preferencia es global de Blender. Sin una de las dos, el add-on no abre el
puerto y casi no avisa. La tercera forma no está probada aquí con GNOME/Wayland.

Para dos Blender a la vez: `--port` distinto en cada uno y un registro por puerto (`blender-2`, con su `BLENDER_MCP_PORT`).

## Tools

| Grupo | Tools |
|---|---|
| Python | `execute_blender_code` (en el Blender conectado), `execute_blender_code_for_cli` (sobre un `.blend`, sin ventana) |
| Resumen del archivo | `get_blendfile_summary_datablocks`, `_missing_files`, `_of_linked_libraries`, `_path_info`, `_usage_guess`, cada una con su `_for_cli` |
| Objetos | `get_objects_summary`, `get_object_detail_summary` |
| Ver | `get_screenshot_of_area_as_image`, `get_screenshot_of_window_as_image`, `get_screenshot_of_window_as_json` |
| Moverse por la interfaz | `jump_to_tab_by_name`, `jump_to_tab_by_space_type`, `jump_to_view3d_object_by_name`, `jump_to_view3d_object_data_by_name` |
| Render | `render_viewport_to_path`, `render_thumbnail_to_path` |
| Documentación | `get_python_api_docs`, `search_api_docs`, `search_manual_docs` |

Son 26. El código que se manda arranca cada vez con las variables limpias: hay que importar `bpy` y dejar la respuesta
en un diccionario llamado `result`.

## Trampas conocidas

- **Ejecuta lo que le manden, sin barreras.** Solo bloquea salir de Blender y restablecer preferencias; su propio
  código dice que «no es realmente un sandbox». El puerto local no tiene autenticación. No usar `--transport http`.
- **Las tools de render ignoran la ruta pedida** y escriben en la carpeta temporal de Blender; es a propósito. Para un
  render con ruta, `execute_blender_code` fijando `scene.render.filepath`, o `blender -b --python`.
- **Corta a los 300 s** (120 s en las `_for_cli`) aunque Blender siga trabajando. Los renders largos van por `blender -b`.
- **`get_objects_summary` no tiene límite** y desborda el contexto en escenas grandes. Ahí, `execute_blender_code` con
  un filtro propio.
- **La búsqueda de documentación va por palabras clave**, no por frases: `is_manifold` encuentra; «non manifold edges
  bmesh» no devolvió nada.
- **Un error del código vuelve como respuesta correcta** con `"status": "error"` adentro: hay que leer el cuerpo.
- **El proyecto está casi detenido:** sin cambios de código desde septiembre de 2026. Por eso va fijado.

## Fallas

| Síntoma | Causa |
|---|---|
| `Cannot connect to Blender at localhost:9876` | No hay un Blender atendiendo: arrancarlo con `--online-mode`, o usar las tools `_for_cli` |
| El add-on está, pero el puerto no abre | Blender arrancó sin `--online-mode` y sin «Allow Online Access» |
| El MCP arranca y no ve Blender | Variables mal escritas (`BLENDER_HOST` en vez de `BLENDER_MCP_HOST`) o puerto distinto |
| Una tool `_for_cli` falla al abrir Blender | `BLENDER_PATH` no apunta al ejecutable |
| Aparecen tools como `generate_3d` o `render_cloud` | Es el otro servidor: el registro apunta a `uvx blender-mcp` |

## Quitar

Borrar la entrada `blender` del proyecto en `~/.claude.json`, `~/.claude/mcp-servers/blender/` y, en Blender,
`blender -c extension remove mcp`.
