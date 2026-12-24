---
name: meshy-{{pieza}}
description: POR LLENAR. Qué pieza de qué proyecto se hace con Meshy y dónde queda montada. Úsala cuando pidan una versión nueva de {{pieza}}, cambiarle color, material o una parte, o montarla en {{proyecto}}.
metadata:
  hereda: meshy
  madre: "{{madre}}"
---

# meshy-{{pieza}} · {{pieza}} en {{proyecto}}

Hija de `meshy`. **Carga primero la skill `meshy`** (tool `Skill`) si no está cargada: allí están las herramientas,
los costos, el orden de trabajo y las reglas duras. Aquí va solo lo propio de este proyecto. Si algo choca, manda
esta hija, salvo las reglas duras de la madre.

## Permiso y alcance

POR LLENAR. Qué se puede generar aquí y qué no; quién aprueba el gasto y hasta cuánto sin preguntar; qué licencia o
manifiesto exige el proyecto para un asset generado; qué reglas de su `CLAUDE.md` tocan a Meshy.

## Estilo

POR LLENAR. La dirección visual en dos o tres líneas, la paleta, los materiales (mate, metal, vidrio) y las
referencias aprobadas con su ruta. Lo que el dueño ya rechazó, con sus palabras.

## Presupuesto técnico

POR LLENAR. Sin número no hay gate.

| Qué | Valor |
|---|---|
| Destino (motor o visor) | |
| Triángulos, como máximo | |
| Textura, lado mayor en px | |
| Peso del archivo, en MB | |
| Escala y unidades | |
| Eje que mira al frente y origen | |
| Formato de entrega | |

## Parámetros de Meshy

POR LLENAR, solo lo que cambia respecto de la madre: `ai_model`, `topology`, `target_polycount`, `enable_pbr`,
`pose_mode`, proporción y fondo de las imágenes, una vista o varias.

## Rutas y nombres

POR LLENAR. Dónde van las fuentes bajadas de Meshy, dónde lo publicado, cómo se nombra y se numera (`-vNN`), y dónde
quedan láminas e informes.

## Cómo se mira

POR LLENAR. La ruta o escena donde se monta, cómo se añade una versión, con qué se capturan las vistas y a qué tamaño.

## Cadena propia

POR LLENAR, o borra la sección. Los pasos que siguen a la descarga, en orden, cada uno con su comando y lo que necesita del anterior. Si la cadena
pasa de unas veinte líneas, va en `cadena.md` al lado de este archivo y aquí queda la lista con una línea por paso.

## Decidido por el dueño

POR LLENAR. Fecha y palabras. Lo que está aprobado no se retoca sin que lo pida.

## Aprendido aquí

POR LLENAR, o borra la sección. Solo lo que vale para esta pieza. Lo que valdría en otro proyecto sube a la skill madre.
