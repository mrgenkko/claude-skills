"""Qué trae un .blend y cómo están sus mallas: inventario de la escena, caras, aristas no-manifold y de borde,
vértices sueltos, pesos y escala.

    blender -b --factory-startup --python-exit-code 1 archivo.blend --python salud.py -- [--inventario] [--json ficha.json] [--estricto]

--inventario  añade cámaras, luces, mundo, motor, resolución, materiales e imágenes sin archivo
--json RUTA   escribe la ficha completa en un archivo (la salida estándar lleva también las líneas de Blender)
--estricto    sale con 1 si hay aristas no-manifold, vértices sueltos o vértices sin peso

Por el MCP, el mismo archivo deja la ficha en `result`: exec(open("<ruta>/salud.py").read()).
"""
import json
import os
import sys

import bmesh
import bpy

OPCIONES = {"--inventario": 0, "--json": 1, "--estricto": 0}


def topologia(o):
    bm = bmesh.new()
    try:
        bm.from_mesh(o.data)
        lados = [len(f.verts) for f in bm.faces]
        return {
            "tris": lados.count(3), "quads": lados.count(4), "ngons": sum(1 for n in lados if n > 4),
            "no_manifold": sum(1 for e in bm.edges if not e.is_manifold and not e.is_boundary),
            "borde": sum(1 for e in bm.edges if e.is_boundary),
            "sueltos": sum(1 for v in bm.verts if not v.link_edges),
        }
    finally:
        bm.free()


def pesos(o):
    """Vértices que ningún hueso deformador mueve; None si la malla no lleva esqueleto por modificador."""
    arm = next((m.object for m in o.modifiers if m.type == "ARMATURE" and m.object), None)
    if arm is None:
        return None
    deforman = {b.name for b in arm.data.bones if b.use_deform}
    grupos = {g.index for g in o.vertex_groups if g.name in deforman}
    return sum(1 for v in o.data.vertices if not any(g.group in grupos and g.weight > 0 for g in v.groups))


def inventario():
    sc = bpy.context.scene
    por_tipo = {}
    for o in bpy.data.objects:
        por_tipo[o.type] = por_tipo.get(o.type, 0) + 1
    sin_archivo = [i.name for i in bpy.data.images
                   if i.source == "FILE" and not i.packed_file and i.filepath and not os.path.exists(bpy.path.abspath(i.filepath, library=i.library))]
    return {
        "objetos": por_tipo, "camara_activa": sc.camera.name if sc.camera else None,
        "luces": [o.name for o in bpy.data.objects if o.type == "LIGHT"],
        "mundo": sc.world.name if sc.world else None, "motor": sc.render.engine,
        "resolucion": [sc.render.resolution_x, sc.render.resolution_y, sc.render.resolution_percentage],
        "vista": sc.view_settings.view_transform, "materiales": sorted(m.name for m in bpy.data.materials),
        "imagenes": len(bpy.data.images), "imagenes_sin_archivo": sin_archivo,
    }


def ficha():
    mallas = []
    for o in sorted((o for o in bpy.data.objects if o.type == "MESH"), key=lambda o: o.name):
        mallas.append({"nombre": o.name, **topologia(o), "sin_peso": pesos(o), "hueso": o.parent_bone or None,
                       "escala_aplicada": all(abs(s - 1) < 1e-6 for s in o.scale)})
    return {
        "archivo": bpy.data.filepath, "blender": bpy.app.version_string, "escena": inventario(), "mallas": mallas,
        "esqueletos": {a.name: [b.name for b in a.data.bones] for a in bpy.data.objects if a.type == "ARMATURE"},
        "malas": [m["nombre"] for m in mallas if m["no_manifold"] or m["sueltos"] or m["sin_peso"]],
    }


def argumentos(argv):
    args, pedido = (argv[argv.index("--") + 1:] if "--" in argv else []), {}
    while args:
        nombre = args.pop(0)
        if nombre not in OPCIONES or len(args) < OPCIONES[nombre]:
            print(f"salud.py: no entiendo «{nombre}». Opciones: --inventario, --json RUTA, --estricto", file=sys.stderr)
            sys.exit(2)
        pedido[nombre] = args.pop(0) if OPCIONES[nombre] else True
    return pedido


def imprimir(f, con_inventario):
    if con_inventario:
        e = f["escena"]
        print("objetos:", ", ".join(f"{n} {t}" for t, n in sorted(e["objetos"].items())))
        print(f"cámara activa: {e['camara_activa'] or 'NINGUNA'} · luces: {len(e['luces'])} · mundo: {e['mundo'] or 'NINGUNO'}")
        print(f"motor: {e['motor']} · {e['resolucion'][0]}×{e['resolucion'][1]} al {e['resolucion'][2]} % · vista {e['vista']}")
        print(f"materiales ({len(e['materiales'])}): {', '.join(e['materiales'])}")
        print(f"imágenes: {e['imagenes']} · sin archivo: {', '.join(e['imagenes_sin_archivo']) or 'ninguna'}")
    print(f"{'malla':34} {'tris':>7} {'quads':>6} {'ngons':>5} {'no-man':>6} {'borde':>6} {'suelt':>5}  pesos")
    for m in f["mallas"]:
        p = "-" if m["sin_peso"] is None else f"{m['sin_peso']} sin peso"
        p = f"hueso {m['hueso']}" if m["hueso"] and m["sin_peso"] is None else p
        aviso = "" if m["escala_aplicada"] else "  · escala sin aplicar"
        print(f"{m['nombre'][:34]:34} {m['tris']:7} {m['quads']:6} {m['ngons']:5} {m['no_manifold']:6} {m['borde']:6} {m['sueltos']:5}  {p}{aviso}")
    for nombre, huesos in f["esqueletos"].items():
        print(f"esqueleto {nombre}: {', '.join(huesos)}")
    print("mallas con problema:", ", ".join(f["malas"]) or "ninguna")


result = ficha()

if __name__ == "__main__":
    pedido = argumentos(sys.argv)
    imprimir(result, "--inventario" in pedido)
    if "--json" in pedido:
        with open(pedido["--json"], "w", encoding="utf-8") as salida:
            json.dump(result, salida, ensure_ascii=False, indent=2)
        print("ficha escrita en", os.path.abspath(pedido["--json"]))
    if "--estricto" in pedido and result["malas"]:
        sys.exit(1)
