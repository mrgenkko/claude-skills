# Catálogo de Meshy · foto del 2026-12-23, con correcciones del 2026-12-24

Fuente: `docs.meshy.ai/en/api/remote-mcp`, `/en/api/pricing`, `/en/api/v2/image-to-3d`, `/en/api/v2/rigging`,
`/en/api/v2/animation` y `/en/api/v2/asset-retention`. Esto cambia: **las tools cargadas en la sesión y lo que
devuelve `get_account` mandan sobre esta página**. Si algo no cuadra, se corrige aquí con la fecha.

Marcas: **[usado]** = comprobado en una sesión real con cuenta Pro; sin marca = solo documentado.

## Tools del MCP remoto (`https://mcp.meshy.ai/mcp`)

| Tool | Qué hace | Créditos |
|---|---|---|
| `get_balance` **[usado]** | Saldo y descargas disponibles | 0 |
| `get_account` | Plan y lo que permite | 0 |
| `get_task` **[usado]** | Estado de una tarea; `wait_seconds` hasta 45 | 0 |
| `list_tasks` | Lo hecho en la web o por el MCP | 0 |
| `list_animations` | Biblioteca de animaciones | 0 |
| `text_to_image` | Texto a imagen | 3 a 9 según el modelo |
| `image_to_image` **[usado]** | Editar o derivar una imagen | 3 a 12 según el modelo |
| `image_to_3d` **[usado]** | Una imagen a 3D | 30 con textura 2K |
| `multi_image_to_3d` **[usado]** | 2 a 4 vistas a 3D | 30 con textura 2K |
| `text_to_3d_preview` / `text_to_3d_refine` | Texto a 3D, en dos pasos | 20 solo malla, 30 con textura |
| `texture_model` **[usado]** | Repintar entero un modelo, o texturizar uno hecho sin textura | 10 (15 en 8K) |
| `remesh_model` | Bajar caras, cambiar topología | 5 |
| `resize_model` | Escalar a una altura o lado mayor, en metros | 1 |
| `check_rigging` **[usado]** | Si el modelo se puede riggear | 1 |
| `rig_model` | Huesos, con caminar y correr | 5 |
| `animate_model` | Animación sobre un rig de `rig_model` | 3 por acción, hasta 10 |
| `text_to_motion` | Movimiento desde texto | `prime` 10, `swift` 3 |
| `image_to_relief` | Bajorrelieve y mapa de profundidad desde una foto | 20 |
| `create_upload` **[usado]** | Subir un archivo local como entrada | 0 |
| `download_model` **[usado]** | Enlace de descarga; cuenta una descarga del plan | 0 |

Solo lectura: `get_balance`, `get_account`, `get_task`, `list_tasks`, `list_animations`. Son las únicas que la skill
pre-aprueba. El resto inicia tareas, crea subidas o cuenta descargas.

Sin tool remota: convertir formatos de un archivo ajeno, UV unwrap, cancelar o borrar tareas, impresión 3D. Están en
la CLI de Meshy o en su MCP local, que deja de funcionar el 2027-03-15.

## Imagen: costo por modelo

| Modelo | `text_to_image` | `image_to_image` |
|---|---|---|
| `nano-banana`, `nano-banana-2-lite` | 3 | 3 |
| `nano-banana-2-1`, `nano-banana-3` | 4 | 4 |
| `nano-banana-2` | 6 | 6 |
| `nano-banana-pro` **[usado]** | 9 | 9 |
| GPT Image | 9 | 12 |

## 3D: costo por modelo y textura

| `ai_model` | Solo malla | Textura 2K/4K | Textura 8K |
|---|---|---|---|
| `latest` (= `meshy-7.5`), `meshy-7.1`, `meshy-6` | 20 | 30 | 35 |
| `meshy-6-lite`, `meshy-t2`, `meshy-t2.5` | 5 | 15 | 20 |
| `meshy-t3-preview` | 10 | 20 | 25 |

**Al 2026-12-24** las tools ya no ofrecen `meshy-6` ni `meshy-6-lite`. `image_to_3d` admite `latest`, `meshy-7.5`,
`meshy-7.1`, `meshy-7`, `meshy-smart-topology-latest`, `meshy-t3-preview`, `meshy-t2.5` y `meshy-t2`;
`multi_image_to_3d`, solo `latest`, `meshy-7.5` y `meshy-7`. La textura se elige aparte, con `texture_model`:
`meshy-7` (PBR, hasta 8K) o `meshy-n1` (solo color, 2K). Los precios vigentes los da `get_balance`.

Según `docs.meshy.ai/en/api/v2/models`: el 7.1 «alinea la forma de cerca con la imagen»; el 7.5 mejora la malla
base y las vistas múltiples **[usados los dos]**.

Recargos: geometría ultra (`geometry_resolution` 2k o 4k) +5; `add_low_poly` +10, solo con `meshy-7.5` o `latest`.
`multi_image_to_3d` no admite `t2`, `t2.5` ni `t3-preview`.

**Retiros anunciados:** `lowpoly` el 2026-10-30 (ya pasó), `meshy-7` como generador 3D el 2026-12-31 (sigue como
modelo de textura), `meshy-6` el 2027-01-28. Por eso el valor por defecto de la skill es `latest`: no fijes un
modelo con número en una hija sin anotar su fecha de retiro.

## Parámetros de generación 3D

| Parámetro | Valores | Nota |
|---|---|---|
| `ai_model` | ver tabla | por defecto `latest` |
| `enable_pbr` | bool, por defecto `false` | añade metal, rugosidad y relieve; la skill lo pone en `true` |
| `topology` | `triangle`, `quad` | `quad` por defecto solo con `t3-preview` y `smart-topology` |
| `target_polycount` | 100 a 300 000, por defecto 30 000 | topes menores con `t2` (15 000) y `t2.5` (30 000) |
| `should_remesh` | bool | remalla a unas 30 000 caras |
| `pose_mode` | `a-pose`, `t-pose` | obligatorio de hecho para riggear un humanoide |
| `texture_prompt` | hasta 800 caracteres | no se combina con `texture_image_url`; pesa poco **[usado]** |
| `texture_resolution` | `2k`, `4k`, `8k` | 4k y 8k solo con el modelo de textura `meshy-7` |
| `origin_at` | `bottom`, `center` | dónde queda el origen |
| `target_formats` | `glb`, `obj`, `fbx`, `stl`, `usdz`, `3mf` | por defecto `glb` |
| `symmetry_mode` | no documentado en la página leída | |
| `should_texture` | bool, por defecto `true` | `false` da solo la malla, por 20 **[usado]** |
| `image_enhancement` | bool, por defecto `true` | limpia la imagen de entrada; el MCP no lo expone (2026-12-24) |
| `auto_size` | bool | estima la altura real y escala a metros; con `origin_at` |

Un `.glb` recién bajado, medido **[usado]**: 30 000 triángulos, una malla y un material, tres texturas de 2048 px
(color, metal-rugosidad y relieve), entre 4 y 11 MB. La imagen 0 es el relieve, no el color.

## Rig y animación

- Solo personajes **bípedos o cuadrúpedos**; el humanoide en T o en A, mirando a +Z. Si no encuentra personaje falla
  con `model_not_riggable` y devuelve los créditos. Una cabeza sola: `riggable: false`, `not_a_character` **[usado]**.
- Hasta 380 000 triángulos. `height_meters` fija la altura; sin él, conserva su tamaño.
- `skeleton_template` (solo bípedo, por defecto `mixamo`): `meshyrig`, `mixamo`, `ue5_mannequin`, `max_biped`,
  `unity_humanoid`, `maya_human_ik`, `blender_rigify_basic_human`, `cc5_hd_neutral_base`, `daz_genesis9`.
  `include_fingers` añade dedos sin costo.
- La API acepta un GLB propio por `model_url`. Por el MCP, en la sesión de dic-2026 `rig_model` solo tomó una tarea
  hecha en Meshy **[usado]**: compruébalo antes de prometer que se riggea un `.glb` retocado aquí.
- La animación se crea antes de que caduque el rig. `post_process`: `change_fps` (24, 25, 30, 60), `fbx2usdz`,
  `extract_armature`.

## Límites y vigencia

- **Subidas:** imágenes PNG, JPG o WebP hasta 20 MB; modelos GLB, glTF, OBJ, FBX o STL hasta 100 MiB. El enlace se
  usa en 15 minutos y el `upload_id` en 24 horas. Tope de 100 archivos y 2 GB al día.
- **Lo generado por el MCP** se guarda como lo de la web, no con la retención de 3 días de la API. Los enlaces de
  `get_task` y `download_model` caducan: se pide otro.
- **Descargas al mes:** dependen del plan; el número no está documentado. Pro, según el dueño de la cuenta: sin límite.
- **Licencia** (`meshy.ai/terms-of-use`, versión del 2026-12-04, leída el 2026-12-24): en el plan gratis lo
  generado es CC BY 4.0, con crédito a Meshy; en un plan pago es del cliente (§3.2). Lo compartido en la página de
  comunidad es CC0 1.0 (§3.3), pero bajarlo no da derechos sobre material de terceros que contenga (§3.7). Que el
  dueño la confirme antes de publicar.
- **Plan:** la API de pago exige Pro; el MCP por OAuth funciona en cualquier plan. La geometría ultra no está en el gratis.
