# Madre e hijas · el contrato

Vale para toda skill madre de este repo que tenga un `hija.py` (hoy `meshy` y `blender`). Claude Code no tiene
herencia entre skills: esto es una convención, sostenida por los nombres, una instrucción en cada lado y un script
que revisa.

## Las piezas

| Pieza | Dónde vive | Qué lleva |
|---|---|---|
| Madre `<herramienta>` | `~/Mrgenkko Skills/.claude/skills/<herramienta>/`, enlazada con `ln -s` en cada proyecto | Cómo funciona la herramienta: formas de uso, límites, reglas duras, técnicas, scripts |
| Hija `<herramienta>-<pieza>` | `.claude/skills/<herramienta>-<pieza>/` del proyecto, como archivo propio | Lo del proyecto: permiso, convenciones, rutas, cómo se mira, cadena, decisiones |
| `cadena.md` y otros | Al lado del `SKILL.md` de la hija | Lo largo: los pasos de la cadena, la crónica |

Un proyecto puede tener varias hijas de la misma madre (`meshy-personajes`, `meshy-callejon`) y hijas de varias
madres para la misma pieza (`meshy-suri` y `blender-suri`). Una hija es una pieza o una familia de piezas que
comparten convenciones.

## Cómo se encuentran

- **Si se dispara la hija** (el pedido nombra la pieza), su primera instrucción es cargar la madre con la tool `Skill`.
- **Si se dispara la madre** (el pedido nombra la herramienta), su primer paso es buscar una hija `<herramienta>-*`
  entre las skills disponibles y cargarla.

Por eso la `description` de la hija nombra la pieza y el proyecto, no la herramienta a secas: así no compite con la madre.

## Quién manda

| Tema | Manda |
|---|---|
| Cómo se usa la herramienta, sus límites y sus costos | Madre |
| Reglas duras de la madre | Madre, siempre |
| Qué se puede hacer aquí, quién aprueba, qué recursos se pueden usar | Hija, y puede ser más estricta que la madre |
| Estilo, convenciones, presupuesto, parámetros por defecto | Hija; si calla, los de la madre |
| Rutas, nombres, dónde se monta y cómo se mira | Hija |

Una hija puede **restringir**. No puede **aflojar** una regla dura.

## Lo que la hija no lleva

- Lo que es de la madre: cómo funciona la herramienta, sus tablas, sus límites. Copiarlo es cómo empiezan a
  contradecirse. `revisa` da error si la hija repite una sección reservada de su madre.
- La crónica de cada vuelta. En la hija queda el estado y la regla; la historia va en `cadena.md`, en el informe
  del encargo o en la memoria del proyecto.
- Más de 200 líneas.

## Crear y revisar

Cada madre tiene su `hija.py`, con el mismo uso:

```bash
H="$HOME/Mrgenkko Skills/.claude/skills/<herramienta>/hija.py"
python3 "$H" nueva  /ruta/al/proyecto <pieza>   # crea la hija desde la plantilla y enlaza la madre
python3 "$H" revisa /ruta/al/proyecto           # todas las hijas de esa madre en el proyecto
```

`revisa` da **error** si falta `hereda: <herramienta>`, si el nombre no empieza por `<herramienta>-` o no coincide
con la carpeta, si falta una sección obligatoria o sigue sin llenar, si la hija repite una sección de la madre o si
pasa del techo de líneas. Da **aviso** si se escribió contra una versión anterior de la madre, si no tiene «Decidido
por el dueño», si una sección opcional sigue con el texto de la plantilla o si la madre no está enlazada junto a ella.

Las secciones obligatorias y las reservadas las declara cada madre en su `hija.py`; la lógica común está en
`_comun/familia.py`.

## Cuando cambia la madre

La hija guarda en `metadata.madre` la versión contra la que se escribió. Si la madre sube, `revisa` avisa: se relee
la madre, se ajusta la hija si hace falta y se actualiza el número. Es un aviso, no un bloqueo.

## Por qué no se inyecta la madre en la hija

Claude Code permite que una skill ejecute un comando al cargarse y pegue su salida. Se descartó a propósito: si el
comando falla, la skill entera no carga; su comportamiento en la extensión de VSCode no está documentado; y pegaría
la madre completa en cada carga de cada hija. Dos skills que se llaman por nombre fallan menos y se leen mejor.

## Añadir una madre nueva

Una carpeta con `SKILL.md` (con `metadata.version`), `plantilla-hija.md` y un `hija.py` de diez líneas que declare sus
secciones. Añadirla a `FAMILIAS` en `tests/test_skill_familias.py`.
