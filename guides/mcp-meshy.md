# Guía: MCP de Meshy (oficial remoto) y la familia de skills `meshy`

## ¿Qué hace?

Conecta el agente con la cuenta de [Meshy](https://www.meshy.ai): generar imágenes de diseño, pasarlas a 3D,
texturizar, remallar, riggear personajes y descargar el `.glb`. Lo generado queda también en la cuenta, como si se
hubiera hecho en la web.

```
Agente (Claude Code)
    ←HTTP + OAuth→  https://mcp.meshy.ai/mcp  (servidor remoto de Meshy)
```

No se instala nada en el equipo. No hay API key en `mcps.json` ni en el llavero: el cliente negocia OAuth y guarda
el login. Meshy también acepta `Authorization: Bearer msy_…`, que aquí no se usa.

El MCP local de Meshy (`@meshy-ai/meshy-mcp-server`) deja de funcionar el 2027-03-15: no lo instales.

## Registrarlo en un proyecto

Es de tipo `http` con OAuth, como Figma: **no pasa por `add-mcp-to-project.py`**. Se registra en `~/.claude.json`,
dentro del proyecto. El nombre tiene que ser `meshy`: la skill pre-aprueba sus tools de lectura por ese nombre.

```bash
python3 - "/ruta/absoluta/al/proyecto" <<'EOF'
import json, os, sys
ruta, proyecto = os.path.expanduser("~/.claude.json"), sys.argv[1]
d = json.load(open(ruta))
if proyecto not in d["projects"]:
    sys.exit(f"{proyecto}: abre el proyecto una vez en Claude Code antes de registrarle un MCP")
d["projects"][proyecto].setdefault("mcpServers", {})["meshy"] = {"type": "http", "url": "https://mcp.meshy.ai/mcp"}
json.dump(d, open(ruta, "w"), indent=2)
print("meshy registrado en", proyecto)
EOF
```

Después, en el proyecto: `/mcp` → `meshy` → autenticar. Claude Code guarda el login **por endpoint**, así que un
proyecto nuevo con el mismo nombre y la misma URL debería entrar sin volver a iniciar sesión. Está documentado así,
pero no lo hemos comprobado con un segundo proyecto: si pide login, se inicia y ya.

Comprobar: «¿cuál es mi saldo de Meshy?» responde con `get_balance`.

En Codex CLI no está probado.

## Permisos

La skill pre-aprueba solo lo que no gasta: `get_balance`, `get_account`, `get_task`, `list_tasks`,
`list_animations`. Todo lo demás inicia una tarea que cuesta créditos o cuenta una descarga del plan, y pasa por el
modo de permisos del proyecto. Si quieres que cada gasto pregunte aunque el modo sea automático, añade al
`.claude/settings.json` del proyecto:

```json
{ "permissions": { "ask": [
  "mcp__meshy__text_to_image",
  "mcp__meshy__image_to_image",
  "mcp__meshy__image_to_3d",
  "mcp__meshy__multi_image_to_3d",
  "mcp__meshy__text_to_3d_preview",
  "mcp__meshy__text_to_3d_refine",
  "mcp__meshy__texture_model",
  "mcp__meshy__remesh_model",
  "mcp__meshy__resize_model",
  "mcp__meshy__check_rigging",
  "mcp__meshy__rig_model",
  "mcp__meshy__animate_model",
  "mcp__meshy__text_to_motion",
  "mcp__meshy__image_to_relief",
  "mcp__meshy__download_model"
] } }
```

Son todas las que gastan créditos o cuentan una descarga, según el catálogo del 2026-12-23. No sirve pedir `ask` sobre el
servidor entero: una regla `ask` gana sobre la pre-aprobación de las de lectura, y hasta consultar el saldo preguntaría.
Si Meshy añade una tool, añádela aquí.

## La familia de skills

| Skill | Dónde | Qué sabe |
|---|---|---|
| `meshy` (madre) | Este repo, enlazada con `ln -s` | Cómo funciona Meshy: herramientas, costos, orden de trabajo, reglas duras, técnicas de retoque sin créditos |
| `meshy-<pieza>` (hija) | `.claude/skills/` de cada proyecto | Lo del proyecto: permiso, estilo, presupuesto, rutas, cómo se mira, cadena, decisiones |

Habilitar la familia en un proyecto, de una vez:

```bash
H="$HOME/Mrgenkko Skills/.claude/skills/meshy/hija.py"
python3 "$H" nueva  /ruta/al/proyecto <pieza>    # crea la hija desde la plantilla y enlaza la madre
python3 "$H" revisa /ruta/al/proyecto            # comprueba el contrato de todas sus hijas
```

`nueva` deja las secciones en «POR LLENAR» y `revisa` no pasa hasta que estén llenas: una hija sin estilo ni
presupuesto no sirve. El contrato completo (quién manda en qué, qué no lleva una hija, por qué no se inyecta la
madre) está en `.claude/skills/_comun/hijas.md`.

Solo la madre, sin hija, para una prueba suelta:

```bash
mkdir -p /ruta/al/proyecto/.claude/skills
ln -s "$HOME/Mrgenkko Skills/.claude/skills/meshy" /ruta/al/proyecto/.claude/skills/meshy
```

## Scripts de la madre

| Script | Dependencias | Para qué |
|---|---|---|
| `scripts/inspecciona.py` | stdlib | Qué trae un `.glb` (mallas, triángulos, caja, materiales, texturas, peso). Con `--max-triangulos`, `--max-mb` o `--max-textura` sale con error si se pasa del presupuesto de la hija |
| `scripts/mapa.py` | numpy, pillow (`uv run` los resuelve) | El mapa de texeles: qué punto del modelo pinta cada texel. Es la base para repintar una zona sin gastar créditos |
| `scripts/glb.py` | numpy, pillow | Leer la malla y las texturas de un `.glb` y reempacarlo con una textura cambiada |
| `hija.py` | stdlib | Crear y revisar hijas |

Pruebas: `python3 tests/test_meshy.py` (stdlib; el mapa de texeles se salta sin numpy) y, completo,
`uv run --with numpy --with pillow python tests/test_meshy.py`.

## Lo que cambia y hay que volver a mirar

`.claude/skills/meshy/referencia/catalogo.md` es una foto de la documentación del 2026-12-23: tools, créditos,
parámetros y límites. Meshy retira modelos con fecha (`meshy-7` como generador el 2026-12-31, `meshy-6` el
2027-01-28). Si una tool o un costo no coincide con lo que se ve en la sesión, manda la sesión y se corrige el
catálogo, subiendo un patch en `metadata.version` de la madre.

## Fallas conocidas

| Síntoma | Causa |
|---|---|
| El MCP no aparece en el proyecto | Falta registrarlo en `~/.claude.json` de ese proyecto, o reconectar con `/mcp` |
| `check_rigging` devuelve `riggable: false`, `not_a_character` | No es un personaje de cuerpo entero. Los huesos se hacen en Blender |
| La subida falla | El `PUT` no llevó exactamente las cabeceras que devolvió `create_upload`, o pasaron los 15 minutos |
| El enlace de descarga ya no abre | Caducó. Se pide otro con `download_model` |
| `webprobe` no abre `meshy.ai` | La web pide verificación humana. `docs.meshy.ai` sí abre |
