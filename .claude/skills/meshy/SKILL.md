---
name: meshy
description: Genera y edita modelos 3D con Meshy (MCP `meshy`). Úsala cuando pidan generar, texturizar, remallar, riggear o descargar un modelo en Meshy, pasar una imagen o un diseño a 3D, retocar un `.glb` bajado sin gastar créditos, revisarlo contra un presupuesto, o crear la skill hija de un proyecto. Es la skill madre, con lo que vale en cualquier proyecto (qué herramienta para qué, cuánto cuesta, el orden de trabajo, las trampas); lo propio de cada proyecto (permiso, estilo, presupuesto, rutas, cadena) vive en su skill hija `meshy-<pieza>`.
argument-hint: <qué generar o cambiar>
allowed-tools: mcp__meshy__get_balance, mcp__meshy__get_account, mcp__meshy__get_task, mcp__meshy__list_tasks, mcp__meshy__list_animations, Read
metadata:
  version: "0.1.1"
---

# meshy · Modelos 3D con Meshy

Skill madre. Sale de la primera cadena completa hecha con Meshy (una cabeza de androide para web, dic-2026) y de
la documentación oficial leída el 2026-12-23. Guía de instalación: `~/Mrgenkko Skills/guides/mcp-meshy.md`.

## Madre e hijas

Esta skill sabe **cómo funciona Meshy**. No sabe nada de tu proyecto: ni el estilo, ni cuánto puede pesar un
modelo, ni dónde se guarda, ni quién aprueba el gasto. Eso lo dice la **hija**, una skill propia del proyecto que
se llama `meshy-<pieza>` y vive en su `.claude/skills/`.

1. **Antes de generar, busca la hija.** En la lista de skills disponibles, las que empiezan por `meshy-`. Si hay una
   para la pieza pedida, cárgala (tool `Skill`) y trabaja con las dos.
2. **Quién manda.** La hija manda en permiso y alcance, estilo, presupuesto, parámetros por defecto, rutas, cómo se
   mira y la cadena propia. La madre manda en cómo se usa cada herramienta y en las reglas duras de abajo, que ninguna hija afloja.
3. **Sin hija.** Para una prueba suelta, sigue con los valores por defecto de aquí y guarda en la carpeta de trabajo
   de la sesión. Si el trabajo va a repetirse, propón crear la hija antes de la segunda vuelta:
   `python3 "$HOME/Mrgenkko Skills/.claude/skills/meshy/hija.py" nueva /ruta/al/proyecto <pieza>`.
4. **Dónde va lo que se aprende.** Lo que valdría en otro proyecto sube a la madre (este repo). Lo que solo vale
   para esa pieza se queda en la hija. Contrato completo: `~/Mrgenkko Skills/.claude/skills/_comun/hijas.md`.

## Reglas duras

- **Saldo y costo antes de gastar.** `get_balance`, y una línea que diga qué se va a generar y cuántos créditos
  cuesta. Si son varias generaciones, el total. Quién aprueba el gasto lo dice la hija; sin hija, pregunta.
- **El proyecto puede prohibir lo generado.** Si su `CLAUDE.md` o la hija limitan los assets generativos o piden
  un manifiesto de licencias, eso va primero. Meshy no documenta la licencia de lo generado en las páginas de su
  API: antes de publicar algo comercial, que el dueño la confirme para su plan.
- **Nada se juzga por la miniatura de Meshy.** Su luz lava el material. Se mira en el destino real del proyecto,
  con capturas que tú mismo abres con `Read` antes de entregar.
- **Lo que se le muestra al dueño antes de pasar a 3D es el diseño en 2D.** Corregir una imagen cuesta 9 créditos;
  corregir un modelo, 30 y rehacer toda la cadena que le sigue.
- **Cada imagen y cada modelo se guardan con su prompt y el id de la tarea** (`<archivo>.prompt.txt`).
- **Nombre nuevo en cada versión publicada** (`-vNN`): el navegador y los motores guardan el modelo por nombre.
- **Las credenciales no pasan por el chat.** El MCP entra por OAuth desde el cliente; nunca pidas una API key.

## La idea que ordena todo

**En Meshy el diseño se edita en 2D, no en 3D.** No hay herramienta para decirle a un modelo «pon esta zona en
blanco» o «quita esa pieza». Lo que hay:

| Lo que se quiere | Herramienta | Créditos |
|---|---|---|
| Crear o cambiar el diseño (color, material, una pieza) | `text_to_image` / `image_to_image` | 3 a 12 según el modelo; `nano-banana-pro` 9 |
| Sacar perfil y espalda de un frente aprobado | `image_to_image` | igual |
| Pasar a 3D desde una imagen | `image_to_3d` | 30 con textura 2K |
| Pasar a 3D desde 2 a 4 vistas | `multi_image_to_3d` (el frente primero) | 30 |
| Pasar a 3D desde un texto, sin diseño previo | `text_to_3d_preview` → `text_to_3d_refine` | 20 solo la malla, 30 con textura |
| Repintar entero un modelo, sin tocar su forma | `texture_model` | 10 |
| Bajar caras o cambiar topología | `remesh_model` | 5 |
| Llevarlo a una altura en metros | `resize_model` | 1 |
| Saber si se puede riggear | `check_rigging` | 1 |
| Huesos y animación de un personaje de cuerpo entero | `rig_model` → `animate_model` | 5 y 3 por acción |
| Cambiar el color de una zona de un modelo ya bajado | Aquí, sobre su textura (ver abajo) | 0 |

Tabla completa, parámetros, límites y fechas de retiro de modelos: [referencia/catalogo.md](referencia/catalogo.md).
**Las tools que ves cargadas en la sesión son la verdad**; el catálogo es una foto con fecha.

## Pasos

1. **Hija y saldo.** Carga la hija si existe. `get_balance`. Di qué vas a generar y cuánto cuesta.
2. **Diseño de frente, en 2D.** `image_to_image` (o `text_to_image` si se parte de cero) con la proporción y el
   fondo que pida la hija; sin hija, `3:4` y fondo gris liso. Para editar: «Edit this image changing only … and
   keeping everything else exactly as it is», nombrando lo que no cambia. Muéstralo y espera el sí.
3. **Vistas extra**, desde el frente aprobado: «the exact same object, strict side / back view, same scale, same
   height in the frame, same plain grey background». Solo si la espalda importa (ver «Lo aprendido»).
4. **3D.** Parámetros de la hija; sin hija, `ai_model: latest`, `enable_pbr: true`, y `request_id` nuevo en cada
   generación. Un personaje que se va a riggear necesita `pose_mode` (`a-pose` o `t-pose`) desde aquí.
5. **Esperar** con `get_task(wait_seconds: 45)`, que es el tope. No encadenes consultas cortas.
6. **Descargar y medir.** `download_model` devuelve un enlace que caduca: bájalo con `curl -fL` a la ruta de fuentes
   de la hija y mídelo contra su presupuesto:
   `python3 "$HOME/Mrgenkko Skills/.claude/skills/meshy/scripts/inspecciona.py" <modelo.glb> [--max-triangulos N --max-mb X --max-textura PX]`
7. **Montar y mirar** donde diga la hija. Capturas de frente, tres cuartos, perfil y atrás, con la misma cámara
   entre versiones, y una lámina con las cuatro.
8. **Entregar** la lámina con la ruta completa y una línea por versión que diga qué cambió. Anota en la hija lo
   decidido, con las palabras del dueño y la fecha.

## Después de Meshy

Lo que sigue a la descarga se hace aquí, sin créditos, y está en [referencia/tecnicas.md](referencia/tecnicas.md).
Léelo antes de tocar un modelo bajado:

- **Repintar una zona** sobre la textura, con el mapa de texeles (`scripts/mapa.py`, `scripts/glb.py`).
- **Separar piezas** (un ojo, una puerta) y armar una **cadena** de pasos que se puede rehacer entera.
- **Huesos** en Blender cuando Meshy no riggea, y el movimiento en el motor del proyecto.
- **Aligerar** el modelo para web o teléfono y comprobar que no se nota.

## Lo que Meshy no hace

- Editar una zona de un modelo 3D, ni por texto ni por máscara.
- Riggear algo que no sea un personaje de cuerpo entero, bípedo o cuadrúpedo. Una cabeza, un objeto o un vehículo
  devuelven `riggable: false`. La biblioteca de animaciones son acciones de cuerpo, ninguna de cara.
- Abrir posts de la comunidad o traer el modelo de otra persona por el MCP. La web `meshy.ai` pide verificación
  humana y `webprobe` no la pasa: las referencias las pega el usuario como captura. `docs.meshy.ai` sí abre.
- Por el MCP remoto tampoco hay UV unwrap, cancelar o borrar tareas, ni impresión 3D (eso está en su CLI).

## Subir un archivo local

`create_upload` (purpose `image` o `model`, formato y tamaño exacto en bytes con `wc -c`) → `curl --fail -X PUT -T
<archivo>` con **exactamente** las cabeceras que devuelve → pasar el `upload_id`. El enlace de subida dura 15
minutos y el `upload_id`, 24 horas. Imágenes hasta 20 MB; modelos hasta 100 MiB. Lo hecho en Meshy no hace falta
subirlo: sirve su `image_urls` o el id de su tarea.

## Lo aprendido

- **El texto no cambia el material.** `texture_prompt` casi no pesa frente a la imagen. Si el color está mal, se
  corrige la imagen y se vuelve a generar.
- **`texture_model` no es un editor de zonas.** Rehace toda la textura: conserva la forma, pero puede empeorar lo
  que ya estaba bien.
- **Una vista o varias.** Con una, la espalda sale lisa y sin detalle, pero limpia. Con tres, hay más detalle
  atrás, pero Meshy puede repetir ahí el dibujo del frente con otro color. Si se manda espalda, que sea simple.
- **El detalle fino es relieve pintado, no malla.** Un modelo de 30 000 triángulos trae tubos, ranuras y broches en
  el mapa de normales. No se pueden separar ni mover como piezas sin rehacerlos.
- **El modelo llega con escala y origen arbitrarios.** O se pide con `origin_at` (si la tool lo ofrece), o se ajusta con
  `resize_model`, o lo centra y escala el visor del proyecto. Decide uno en la hija y no los mezcles.
- **Lo generado queda en la cuenta de Meshy** como en su web, y `list_tasks` lo encuentra. Los enlaces caducan: se
  pide otro, no se guarda el enlace.
- **Primero la malla en gris, después la textura** (2026-12-24). `image_to_3d` con `should_texture: false` cuesta
  20; se mira en gris junto al diseño y solo a la aprobada se le pasa `texture_model` (10, igual a 2k que a 4k).
  Comparar dos modelos así cuesta 50 y no 60.
- **`meshy-7.5` para superficie dura; `meshy-7.1` copia la textura como geometría** (2026-12-24, una cabina de
  metal). El 7.1 sigue más de cerca la imagen y por eso volvió abolladuras el metal martillado del diseño.
- **Una imagen hecha fuera de Meshy sirve tal cual** (2026-12-24): subida con `create_upload`, forma y textura
  salieron fieles. No hace falta regenerarla con `image_to_image`, y cada corrección del diseño sale gratis.
- **Antes de generar, mirar la comunidad de Meshy.** Lo compartido ahí es CC0 (ver el catálogo). Viene en una sola
  malla fundida y a veces con más de un millón de caras, texto o diseños de películas y juegos: se revisa uno a uno.

## Mantener la skill

Un cambio aquí llega a todos los proyectos enlazados, así que entra solo lo comprobado, con fecha. Al cambiarla:
sube **un patch** en `metadata.version`, corre `python3 "$HOME/Mrgenkko Skills/tests/test_meshy.py"` y revisa las
hijas con `hija.py revisa /ruta/al/proyecto`, que avisa de las escritas contra una versión anterior.
