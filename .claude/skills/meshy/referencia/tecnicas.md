# Después de Meshy · lo que se hace aquí, sin créditos

Técnicas probadas sobre un `.glb` bajado de Meshy (dic-2026, una cabeza de androide para three.js, 24 versiones).
Los scripts genéricos están en `~/Mrgenkko Skills/.claude/skills/meshy/scripts/`; los de cada pieza, en su proyecto.

```bash
M="$HOME/Mrgenkko Skills/.claude/skills/meshy/scripts"
python3 "$M/inspecciona.py" modelo.glb            # stdlib: qué trae y cuánto pesa
uv run "$M/mapa.py" modelo.glb mapa.npz           # numpy + pillow, los resuelve uv
uv run --with numpy --with pillow python mi-paso.py   # un paso propio que importa glb.py
```

El `python3` del sistema no trae numpy: los pasos que lo usan van con `uv run`.

## Repintar una zona de la textura

Para cambiar el color de una zona sin volver a generar. La textura de Meshy viene en islas sueltas, así que no se
puede pintar a mano sobre la imagen plana: hay que saber qué punto del modelo pinta cada texel.

1. `mapa.py` saca ese mapa (`pos`, `cub`). Con él, «la zona» se define en coordenadas del modelo (una caja, un
   plano, una distancia a un punto) y se traduce sola a texeles.
2. Separa lo que cambia por color **y** por forma. Lleva el color al nuevo conservando las luces como sombra suave;
   un relleno plano se ve pegado.
3. Iguala también el brillo (el mapa de metal y rugosidad), no solo el color.
4. Rellena el margen de cada isla. Si no, queda un hilo del color viejo en las costuras.
5. `Glb.poner_imagen` y `Glb.guardar` reempacan el modelo sin pasar por un exportador. Mira un antes y un después
   hechos con los texeles antes de montarlo en el proyecto.

No hace falta abrir Blender, así que no se cruza con otro agente que lo esté usando.

## Clasificar por objeto, nunca por texel

Cuando hay que pintar «las mangueras» o «los tubos» de un modelo, decidir texel a texel o por lo que se ve desde un
lado deja las piezas a medias, y se nota enseguida.

- Parte la malla por sus pliegues cóncavos (8° sirvió) y cada parte se pinta entera o no se pinta.
- Una regla automática no basta. Funciona **regla + lista de excepciones a mano**: un archivo de texto donde un
  punto sobre una vista de control elige el objeto.
- Un objeto se pinta entero aunque el límite de la zona lo cruce. Cortar en el borde deja la punta de otro color.
- Al decidir de qué objeto es cada texel, rasteriza sin holgura y da los texeles de borde por cercanía sobre el
  modelo. Con holgura, la isla vecina se queda con el borde y salen motas en las costuras.
- Un trazo se ubica mirando la vista de control, no calculándolo desde una captura en perspectiva. Después de
  pintar desde una vista, mira las otras tres.

## Lo que se gradúa no se pinta

Si el dueño va a querer mover un valor, no lo hornees en la textura.

- **Un tono** va como `baseColorFactor` del material, y la página lo gradúa.
- **Una luz** va como máscara en `emissiveTexture`, y la página la enciende, la tiñe y la anima.
- Un dato extra por punto cabe en un canal libre de una textura que ya viaja (el rojo de metal-rugosidad).
- **Lo pintado y quieto sobre algo que se mueve se nota.** Una sombra de contacto va en su propia pieza.

## Piezas aparte y cadenas

Un modelo de Meshy es una sola malla. Lo que tiene que moverse o cambiarse solo (un ojo, un párpado, una puerta) se
saca como pieza aparte, y cada pieza es un paso de una **cadena**.

- Cada paso vive en su carpeta con un `todo.sh` que lo rehace entero desde el resultado del anterior.
- El orden queda escrito en la hija, con la regla: **si se rehace un paso, se corren después todos los que siguen.**
- Cada paso termina con un `comprueba.py` que confirma que lo demás quedó idéntico, byte a byte, a lo aprobado.
  Es lo que deja tocar una pieza sin miedo a mover otra.
- Las piezas se montan en el `.glb` directamente (nodos, mallas, pieles), sin reexportar desde Blender: el
  exportador reordena y recomprime lo que ya estaba aprobado.
- Las fuentes de la cadena no van donde se publica. Publicar es copiar el resultado con nombre nuevo.

## Huesos y movimiento

Meshy solo riggea personajes de cuerpo entero. Para lo demás:

- El esqueleto se hace en Blender, sin ventana (`blender -b … --python`), y se guarda en un `.blend` que también
  admite retoque a mano. Un script lee del `.blend` lo que haya y otro lo mete en el `.glb`.
- Los pesos van por sitio, no por pieza, para que lo que se toca se mueva junto.
- El movimiento se escribe en el motor del proyecto. El modelo lleva los huesos y las posiciones guardadas.

## Aligerar para web y teléfono

- Dos rutas: la de experimento, con todo y pesando lo que pese, y la optimizada, con las opciones ya fijas. Lo fijo
  lo decide el dueño viéndolo, no el agente.
- `gltf-transform` (Node): texturas a 2K y 1K en WebP, compresión de malla, y hornear en el modelo lo que quedó fijo.
  En la cabeza de referencia: de 18,2 MB a 2,8 MB.
- La calidad se comprueba con capturas de las dos rutas en la misma pose y diferencia píxel a píxel.
- **La emulación no reemplaza al teléfono.** Lo que no alcanza en gama baja es la tarjeta gráfica, y eso solo se ve
  en el aparato (skill `computer-use-android`).
- El relieve en WebP pierde algo que no se ve. AVIF es más fiel pero falla en iPhone viejos.

## Cómo se muestra

Una imagen por decisión: una lámina con las versiones rotuladas, la misma cámara, y una línea por versión que diga
qué cambió. La cámara no cambia entre versiones, para que lo único distinto sea lo que se está probando.
