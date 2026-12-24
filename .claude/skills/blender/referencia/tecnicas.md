# Blender · lo que cuesta descubrir

Cada nota dice de dónde salió. **[5.2.5]** = comprobada en Blender 5.2.5 LTS el 2026-12-23. Las demás vienen de las
notas de un proyecto y valen como punto de partida: compruébalas si el resultado depende de ellas.

## La API de 5.x cambió

- **[5.2.5]** `scene.node_tree` ya no existe. El compositor es un grupo de nodos en `scene.compositing_node_group`.
  Hay que crear los enlaces explícitos (Render Layers → … → Group Output) o el render sale negro. (landing, jun-2026)
- **[5.2.5]** `scene.eevee.use_bloom` ya no existe. El brillo se hace con el nodo Glare del compositor, cuyos
  parámetros ahora son **entradas** del nodo (`inputs["Type"]` acepta `"Bloom"`), no propiedades. (landing, jun-2026)
- **[5.2.5]** El motor de EEVEE se llama `BLENDER_EEVEE`; `BLENDER_EEVEE_NEXT` da `TypeError`. Los tres que hay:
  `BLENDER_EEVEE`, `BLENDER_WORKBENCH`, `CYCLES`.
- **[5.2.5]** No te fíes de la lista de valores de un enumerado para saber qué motores hay: la de
  `scene.render.engine` solo trae `BLENDER_EEVEE` aunque Cycles se pueda asignar. Asigna dentro de `try/except
  TypeError`; el mensaje del error dice los valores que valen.
- **[5.2.5]** La luz se enlaza a colecciones con `luz.light_linking.receiver_collection` y `blocker_collection`.
- Un nodo de material se busca por tipo, nunca por nombre: los nombres cambian con el idioma.
  `next(n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED")`.
- El color de un material va en las entradas de su nodo; `material.diffuse_color` solo cambia cómo se ve en el visor.

## Sin ventana

- El comando es el de la skill, siempre completo. Los argumentos del script van después de `--` y se leen con
  `sys.argv[sys.argv.index("--") + 1:]`. Para abrir un archivo, su ruta va antes de `--python`.
- **[5.2.5]** `sys.exit(1)` dentro del script hace que Blender salga con 1: sirve para encadenar pasos con `set -e`.
- **[5.2.5]** Un error de Python **no** cambia el código de salida: Blender sale con 0. Con `--python-exit-code 1`
  **antes** de `--python`, sale con 1. Sin esa opción, una cadena con `set -e` sigue adelante con un paso roto.
- **[5.2.5]** El `python3` del sistema no es el de Blender y no trae `bpy`. Dentro de Blender, numpy ya viene; lo
  que necesite numpy fuera de Blender va con `uv run --with numpy`.
- `bpy.ops` depende del contexto y falla sin ventana más de lo que parece. Para construir malla, `bmesh` y
  `bpy.data`; para aplicar modificadores, `bpy.data.meshes.new_from_object`. (mundo, dic-2026)

## Medir y registrar

- `bpy_extras.object_utils.world_to_camera_view` dice dónde cae un punto del mundo en el cuadro, con el desplazamiento
  del lente incluido. **Depende de la resolución de la escena:** fíjala antes de medir. (mundo, dic-2026)
- Que cada pase guarde un `.json` con lo que midió (dónde cae cada pieza en píxeles). La lámina y los veredictos
  salen de ahí, sin renderizar de nuevo. (mundo, dic-2026)
- El encuadre se acomoda desplazando el lente (`shift_x`, `shift_y`), no girando la cámara: las verticales siguen
  verticales. Va en fracción del ancho del cuadro. (mundo, dic-2026)
- **[5.2.5]** Muchas aristas de borde en un modelo importado de glTF no son un defecto por sí solas: el importador
  trae `merge_vertices` apagado y no funde los vértices que el archivo parte en las costuras de la textura. Lo que marca un problema son las
  aristas no-manifold y los vértices sueltos.

## Malla

- **La booleana «EXACT» falla callada si las piezas se cruzan entre sí.** Se resta solo sobre las piezas que no se
  tocan y el resto de la malla se suma después. (mundo, dic-2026)
- Los cortes booleanos van con caras planas; con sombreado suave, el corte se raya. (cabeza, dic-2026)
- **Aplica la escala** de un objeto antes de darle una textura por coordenadas de objeto. (mundo, dic-2026)
- Un tramo modular es una malla y muchas instancias, girado para cada uso. (mundo, dic-2026)
- Un kit modular bajado viene desarmado, con las piezas separadas para exhibirlas: se ensambla midiendo la caja de
  cada pieza, no por su posición de origen. Y trae variantes juntas (nueva y gastada): se elige una. (mundo, dic-2026)

## Luz y render

- **Las luces de Cycles no se ven en cámara.** Lo que debe verse encendido es geometría con material emisor; si
  además debe iluminar fuerte, se le suma una luz. (mundo, dic-2026)
- La luz se decide antes que el material: una pieza blanca en el catálogo es una silueta oscura en la escena. No se
  juzga un asset por su miniatura. (mundo, dic-2026)
- **AgX desatura los emisores.** Para un color de marca que debe salir tal cual, otra transformación de vista y el
  brillo en el compositor. (landing, jun-2026)
- La bruma de volumen es lo que más encarece un render. Una vista previa chica y con pocas muestras sale en segundos
  y basta para decidir casi todo. (mundo, dic-2026)
- Luz rasante para leer relieve: de frente a la cámara, el mismo relieve desaparece. (mundo, dic-2026)
- **Con la máquina cargada, los tiempos de CPU no valen** como referencia. (mundo, dic-2026)
- **[5.2.5]** EEVEE y Workbench dibujan con la tarjeta gráfica. Para no tocar la GPU: Cycles con
  `scene.cycles.device = "CPU"`.
- **La GPU se elige por nombre, con el permiso que diga la hija.** Con `--factory-startup` las preferencias de Cycles
  arrancan de fábrica, así que un script que no la active renderiza con CPU sin avisar. Se activa en
  `preferences.addons["cycles"].preferences`: probar `compute_device_type` en `OPTIX` y luego `CUDA`,
  `refresh_devices()`, dejar `use` solo en los dispositivos cuyo nombre contenga el texto pedido y poner
  `scene.cycles.device = "GPU"`. Que el script imprima con qué renderizó. `nvidia-smi` sin argumentos lista también
  los procesos gráficos; con `--query-compute-apps`, no. (mundo, dic-2026)
- **[5.2.5]** Un mundo nuevo (`bpy.data.worlds.new`) ya trae sus nodos Background y Output. No toques `use_nodes`:
  está marcado para irse en Blender 6.
- **[5.2.5]** Un archivo sin luz ni mundo renderiza negro y sale con 0. Sin cámara sí da error.

## Huesos y pesos

- El esqueleto se arma con un script que escribe un `.blend`, y otro script **lee del `.blend` lo que haya**. Así un
  retoque a mano en Blender sobrevive: la cadena tiene un modo «desde cero» y un modo «respeta lo retocado». (cabeza)
- Los pesos van por sitio, no por pieza, para que lo que se toca se mueva junto. Una pieza rígida (un ojo) no lleva
  pesos: cuelga de su hueso. (cabeza, dic-2026)
- Las fotos de control de una postura salen de un script con la misma cámara y el mismo reparto de giros que usa el
  motor final. Si no, lo que se aprueba en Blender no es lo que se ve en la página. (cabeza, dic-2026)

## Hacia glTF

- **No pases por el exportador de Blender lo que ya está aprobado.** Reordena y recomprime. Lo nuevo (huesos, una
  pieza) se lee del `.blend` a un archivo de datos y se monta en el `.glb` directamente. (cabeza, dic-2026)
- Los ejes cambian: en glTF, arriba es Y; en Blender, Z. Una rotación pensada en un lado se reescribe para el otro.
- El fondo de una pieza importada de glTF queda en su Y máxima. (mundo, dic-2026)
- Lo que no da sombra en el visor final (pelo fino) puede necesitar otro grosor al exportar. (cabeza, dic-2026)

## Cómo se mira

Una imagen por decisión: una lámina con las versiones rotuladas, la misma cámara, y una línea por versión que diga
qué cambió. Una variante cambia una sola cosa respecto de la base. (mundo y cabeza, dic-2026)
