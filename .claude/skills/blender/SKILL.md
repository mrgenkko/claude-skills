---
name: blender
description: Trabaja con Blender 5.2 por consola (`blender -b`) y con el MCP oficial `blender`. Úsala cuando pidan abrir, revisar o modificar un `.blend`, modelar o poner huesos, renderizar, sacar una imagen de control, medir o comprobar una malla, consultar la API de `bpy`, o crear la skill hija de un proyecto. Es la skill madre, con lo que vale en cualquier proyecto (las cuatro formas de trabajar, los límites del MCP, las reglas duras, las trampas de la API); lo propio de cada proyecto (permiso, convenciones de escena, render, rutas, cadena) vive en su skill hija `blender-<pieza>`.
argument-hint: <qué hacer en Blender>
allowed-tools: mcp__blender__get_blendfile_summary_datablocks, mcp__blender__get_blendfile_summary_datablocks_for_cli, mcp__blender__get_blendfile_summary_missing_files, mcp__blender__get_blendfile_summary_missing_files_for_cli, mcp__blender__get_blendfile_summary_of_linked_libraries, mcp__blender__get_blendfile_summary_of_linked_libraries_for_cli, mcp__blender__get_blendfile_summary_path_info, mcp__blender__get_blendfile_summary_path_info_for_cli, mcp__blender__get_blendfile_summary_usage_guess, mcp__blender__get_blendfile_summary_usage_guess_for_cli, mcp__blender__get_objects_summary, mcp__blender__get_object_detail_summary, mcp__blender__get_python_api_docs, mcp__blender__search_api_docs, mcp__blender__search_manual_docs, mcp__blender__get_screenshot_of_area_as_image, mcp__blender__get_screenshot_of_window_as_image, mcp__blender__get_screenshot_of_window_as_json, Read
metadata:
  version: "0.1.0"
---

# blender · Blender por consola y por MCP

Skill madre. Sale de lo trabajado con Blender en tres proyectos (una cabeza con huesos para web, un mundo 3D para
fondos, una pieza para una landing) y de probar el MCP oficial el 2026-12-23 con Blender 5.2.5 LTS en Ubuntu.
Instalación, registro y fallas: `~/Mrgenkko Skills/guides/mcp-blender.md`.

## Madre e hijas

Esta skill sabe **cómo se trabaja con Blender**. No sabe nada de tu proyecto: ni las unidades, ni el motor de
render, ni qué GPU se puede usar, ni dónde se guarda. Eso lo dice la **hija**, `blender-<pieza>`, en el
`.claude/skills/` del proyecto.

1. **Antes de tocar nada, busca la hija** entre las skills disponibles (las que empiezan por `blender-`) y cárgala.
2. **Quién manda.** La hija, en permiso y alcance, convenciones de escena, render, rutas, cómo se mira y la cadena
   propia. La madre, en cómo se usa Blender y en las reglas duras de abajo, que ninguna hija afloja.
3. **Sin hija**, para una consulta suelta, sigue con lo de aquí y guarda en la carpeta de trabajo de la sesión. Si
   el trabajo va a repetirse:
   `python3 "$HOME/Mrgenkko Skills/.claude/skills/blender/hija.py" nueva /ruta/al/proyecto <pieza>`.
4. Lo que valdría en otro proyecto sube a la madre; lo de esa pieza se queda en la hija. Contrato completo:
   `~/Mrgenkko Skills/.claude/skills/_comun/hijas.md`.

## Reglas duras

- **Lo aprobado no se pisa.** Un `.blend` aprobado se abre para leer. Lo nuevo se guarda con nombre nuevo (`-vNN`).
- **Sin ventana por defecto.** No abras un Blender con ventana en el escritorio del usuario salvo que lo pida.
- **El MCP ejecuta lo que le mandes, sin barreras.** Lee el código antes de enviarlo. Nada que borre o escriba fuera
  de la carpeta de trabajo. No instales ni actives add-ons sin el OK del dueño.
- **Lo largo va por consola.** Un render que pueda pasar de un minuto, una animación o un horneado no se lanzan por
  el MCP: corta a los 300 segundos y Blender sigue trabajando solo.
- **La GPU la decide la hija.** Sin una hija que lo diga, Cycles con CPU. EEVEE y Workbench dibujan con la tarjeta
  gráfica: sin permiso de GPU no se usan.
- **Lo que se va a repetir es un script en el proyecto**, no una orden suelta por el MCP. La orden suelta sirve
  para explorar; el paso que alguien va a rehacer queda en un archivo con su comando.
- **Se mira antes de entregar.** Abre con `Read` el PNG que vas a mostrar.
- **`uvx blender-mcp` no es este MCP.** Si ves tools como `generate_3d` o `render_cloud`, la sesión tiene cargado
  el otro servidor: no las uses, avisa y sigue por consola.

## Cuatro formas de trabajar

| Forma | Cómo | Para qué | Límite |
|---|---|---|---|
| **Consola** | El comando de abajo | Todo lo repetible: armar, medir, hornear, renderizar, exportar | Ninguno del MCP. Es la que más se usa |
| **MCP sin Blender abierto** | Tools `*_for_cli`, con `blend_file` | Preguntarle a un archivo: qué trae, qué le falta, un script corto | 120 s por llamada. Abre y cierra Blender cada vez |
| **MCP con Blender sin ventana** | Dejar uno atendiendo (abajo) y usar las tools sin `_for_cli` | Probar sobre la misma escena cuando el paso siguiente depende de lo que viste | 300 s por orden. Sin capturas de pantalla |
| **MCP con ventana** | El usuario abre Blender con `--online-mode` | Operar la escena que tiene delante, con capturas | 300 s. Bloquea su interfaz mientras corre |

**Cómo elegir.** Si el resultado tiene que poder rehacerse, consola. Si los valores a probar se saben de antemano,
también: es un bucle en un script y una lámina. Si es una pregunta sobre un archivo, `_for_cli`. El Blender
atendiendo es para cuando el siguiente paso depende de lo que viste en el anterior. Con ventana, solo si el usuario
quiere verlo o señalar algo.

### El comando de consola

```bash
blender -b --factory-startup --python-exit-code 1 [archivo.blend] --python paso.py -- <args>
```

Es uno solo y va siempre completo. `--factory-startup` deja fuera las preferencias y los add-ons del usuario: el
mismo script da lo mismo en otra máquina. `--python-exit-code 1` va **antes** de `--python` y hace que un error del
script se note: sin él, Blender sale con 0 aunque el script reviente. Los argumentos del script van después de `--`.

- **No lo pases por una tubería** (`| tail`, `| grep`) sin `set -o pipefail`: la tubería tapa el código de salida.
- **Lo que pase de un par de minutos se lanza en segundo plano** con la salida a un archivo de registro. Al terminar
  se mira el código de salida y el PNG, no el registro.

### Un Blender sin ventana atendiendo

```bash
TRABAJO=<carpeta de trabajo de la sesión>     # repítelo en cada llamada: las variables no persisten
[ "$(ss -ltn | grep -c ':9876 ')" = 0 ] || echo "9876 ocupado por otro Blender: no lo mates"
blender --online-mode --background archivo.blend --command blender_mcp > "$TRABAJO/blender-mcp.log" 2>&1 &
echo $! > "$TRABAJO/blender-mcp.pid"
sleep 3; ss -ltnp | grep -c ":9876 .*pid=$(cat "$TRABAJO/blender-mcp.pid"),"   # 1 = atiende EL TUYO
kill "$(cat "$TRABAJO/blender-mcp.pid")"      # al terminar: solo el tuyo, por su número
```

Si el puerto ya está ocupado, el tuyo muere con «Address already in use» (queda en el registro) y las órdenes le
llegarían al Blender de otro, con otra escena. En ese caso usa las tools `_for_cli`, o levanta el tuyo en otro
puerto con `--command blender_mcp --port 9877` (el `--port` va después) y un registro del MCP que apunte a ese puerto
(guía, «Tres formas de usarlo»).

## Las tools del MCP

| Tool | Argumentos | Devuelve | Pide permiso |
|---|---|---|---|
| `execute_blender_code` | `code` | El diccionario `result` de tu código | Sí |
| `execute_blender_code_for_cli` | `blend_file`, `code` | Lo mismo, sobre un archivo sin abrir Blender | Sí |
| `get_blendfile_summary_datablocks` | — | **Cuentas** por tipo (objetos, mallas, materiales…), motor y áreas de trabajo. No nombres | No |
| `get_blendfile_summary_missing_files` | — | Archivos externos que faltan | No |
| `get_blendfile_summary_path_info`, `_of_linked_libraries`, `_usage_guess` | — | Ruta y guardado; bibliotecas enlazadas; para qué parece servir el archivo | No |
| `get_objects_summary` | — | Colecciones y objetos, **sin tope** | No |
| `get_object_detail_summary` | `name` | Un objeto: medidas, padre, modificadores, materiales | No |
| `get_python_api_docs` | `identifier` | La ficha de un identificador de la API | No |
| `search_api_docs`, `search_manual_docs` | `query`, `max_results` | Trozos de la documentación incluida | No |
| `get_screenshot_of_area_as_image`, `_of_window_as_image`, `_of_window_as_json` | — | Captura o disposición de la ventana. Solo con ventana | No |
| `render_viewport_to_path`, `render_thumbnail_to_path` | `output_path` | Un render a la carpeta temporal de Blender | Sí |
| `jump_to_*` | `name` o `space_type` | Mueve la interfaz del usuario | Sí |

Las cinco `get_blendfile_summary_*` tienen su par `_for_cli`, que añade `blend_file`. Las rutas, siempre absolutas.

**Código para el MCP:**

- Cada orden arranca con las variables limpias: `import bpy` siempre.
- La respuesta se deja en un **diccionario** llamado `result`. Una lista o un `print` no vuelven.
- Un error de tu código vuelve como respuesta correcta con `"status": "error"` y el traceback adentro: lee el cuerpo.
- Pide poco: nombres y números, no la escena entera.

```python
import bpy
o = bpy.data.objects["Cabeza"]
result = {"vertices": len(o.data.vertices), "materiales": [m.name for m in o.data.materials]}
```

## Límites del MCP

- **Las tools de render ignoran la ruta pedida** y escriben en la carpeta temporal de Blender: es el diseño del MCP,
  para no escribir fuera de ahí. Para un render con ruta, `execute_blender_code` fijando `scene.render.filepath`, o
  consola. Hay reportes de que `render_thumbnail_to_path` renderiza a resolución completa.
- **`get_objects_summary` no tiene tope** y desborda el contexto en escenas grandes. Ahí, `execute_blender_code` con
  tu propio filtro.
- **La documentación se busca por palabras clave**, no por frases: `is_manifold` encuentra, una pregunta larga no.
  `get_python_api_docs` quiere el identificador completo (`bmesh.types.BMEdge.is_manifold`).
- **Sin ventana no hay capturas.** Para ver, la imagen de control de abajo.
- **Cada render por el MCP, chico.** Si puede pasar de un minuto, consola.
- **No sale de Blender ni restablece preferencias**: es lo único que bloquea.

## Antes de tocar un archivo

Dos scripts de la madre, en `~/Mrgenkko Skills/.claude/skills/blender/scripts/`. Ninguno guarda el archivo.

```bash
B="blender -b --factory-startup --python-exit-code 1"
S="$HOME/Mrgenkko Skills/.claude/skills/blender/scripts"
$B archivo.blend --python "$S/salud.py"   -- --inventario [--json ficha.json] [--estricto]
$B archivo.blend --python "$S/control.py" -- salida.png [frente|atras|lado|tres-cuartos|arriba] [lado_px=800] [muestras=48]
```

1. **Qué trae** (`salud.py --inventario`): objetos por tipo, cámara activa, luces, mundo, motor, resolución,
   materiales e imágenes sin archivo. Por el MCP, lo mismo sale de las `get_blendfile_summary_*_for_cli`.
2. **Cómo están sus mallas** (`salud.py`): caras, aristas no-manifold y de borde, vértices sueltos, vértices sin
   peso y escalas sin aplicar. Con `--estricto` sale con 1 si algo falla: sirve de gate al final de un paso.
   `--json ruta` escribe la ficha a un archivo; la salida estándar lleva también las líneas de Blender.
3. **Cómo se ve** (`control.py`): una imagen chica con su propia cámara ortográfica, un sol suave y un mundo gris,
   en Cycles con CPU. **Un archivo sin luz ni mundo renderiza negro sin dar error**: por eso no usa los de la escena.
   No reemplaza al pase con la luz del proyecto, que es de la hija.
4. Trabaja sobre una copia o guarda con nombre nuevo.

## Lo que cuesta descubrir

Trampas de la API de 5.x, de Blender sin ventana, de la luz, de los huesos y de exportar a glTF, con la fecha y el
proyecto de donde salió cada una: [referencia/tecnicas.md](referencia/tecnicas.md). Léela antes de escribir un script
de render, de compositor, de esqueleto o de exportación.

## Mantener la skill

Un cambio aquí llega a todos los proyectos enlazados: entra solo lo comprobado, con fecha. Al cambiarla, sube **un
patch** en `metadata.version`, corre `python3 "$HOME/Mrgenkko Skills/tests/test_skill_familias.py"` y revisa las hijas
con `hija.py revisa /ruta/al/proyecto`.
