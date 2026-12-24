"""Imagen de control de un .blend: chica y barata, con cámara, luz y mundo propios. No guarda el archivo.

    blender -b --factory-startup --python-exit-code 1 archivo.blend --python control.py -- salida.png [vista] [lado_px] [muestras]

vista: frente (por defecto), atras, lado, tres-cuartos o arriba. Cycles con CPU. Encuadra las mallas que se renderizan.
Un archivo sin luz ni mundo renderiza negro sin dar error: por eso apaga las luces de la escena y no usa su mundo,
su secuenciador, su compositor, su recorte ni su exposición.
"""
import math
import os
import sys

import bpy
from mathutils import Quaternion, Vector

# Desde dónde mira la cámara, con el frente del modelo hacia -Y (la vista «Front» de Blender).
VISTAS = {"frente": (0, -1, 0), "atras": (0, 1, 0), "lado": (1, 0, 0), "tres-cuartos": (0.72, -1, 0.28), "arriba": (0, -0.001, 1)}
MARGEN = 1.12
GRIS = (0.35, 0.35, 0.35, 1.0)


def se_renderiza(o):
    """El objeto sale en el render: ni él ni todas sus colecciones están ocultos para render."""
    return not o.hide_render and any(not c.hide_render for c in o.users_collection)


def main(args):
    if not args or args[0].startswith("-"):
        sys.exit("control.py: falta la ruta de salida. Uso: -- salida.png [vista] [lado_px] [muestras]")
    salida, vista = os.path.abspath(args[0]), (args[1] if len(args) > 1 else "frente")
    if not salida.lower().endswith(".png"):
        sys.exit(f"control.py: la salida tiene que terminar en .png (recibí {args[0]})")
    lado, muestras = (int(args[2]) if len(args) > 2 else 800), (int(args[3]) if len(args) > 3 else 48)
    if vista not in VISTAS:
        sys.exit(f"control.py: no conozco la vista «{vista}». Vistas: {', '.join(VISTAS)}")
    sc = bpy.context.scene
    visibles = [o for o in bpy.context.view_layer.objects if se_renderiza(o)]
    puntos = [o.matrix_world @ Vector(c) for o in visibles if o.type == "MESH" for c in o.bound_box]
    if not puntos:
        sys.exit("control.py: no hay mallas que renderizar")
    centro = sum(puntos, Vector()) / len(puntos)

    desde = Vector(VISTAS[vista]).normalized()
    giro = (-desde).to_track_quat("-Z", "Y")
    en_camara = [giro.inverted() @ (p - centro) for p in puntos]
    xs, ys = [p.x for p in en_camara], [p.y for p in en_camara]
    ancho, alto = (max(xs) - min(xs)) or 1e-3, (max(ys) - min(ys)) or 1e-3
    centro = centro + giro @ Vector(((max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2, 0))
    fondo = max(abs(p.z) for p in en_camara)

    datos = bpy.data.cameras.new("Control")
    datos.type, datos.ortho_scale = "ORTHO", max(ancho, alto) * MARGEN
    datos.clip_start, datos.clip_end = 0.01, 2 * fondo + 20
    cam = bpy.data.objects.new("Control", datos)
    cam.location, cam.rotation_mode, cam.rotation_quaternion = centro + desde * (fondo + 10), "QUATERNION", giro
    sc.collection.objects.link(cam)
    sc.camera = cam

    for o in sc.objects:
        if o.type == "LIGHT":
            o.hide_render = True
    luz = bpy.data.lights.new("Control_Sol", "SUN")
    luz.energy, luz.angle = 2.5, math.radians(20)
    sol = bpy.data.objects.new("Control_Sol", luz)
    sol.rotation_mode, sol.rotation_quaternion = "QUATERNION", giro @ Quaternion((1, 0, 0), math.radians(-20))
    sc.collection.objects.link(sol)

    mundo = bpy.data.worlds.new("Control_Mundo")
    nodo = next((n for n in mundo.node_tree.nodes if n.type == "BACKGROUND"), None) if mundo.node_tree else None
    if nodo is None:
        sys.exit("control.py: el mundo nuevo no trae nodo Background en esta versión de Blender")
    nodo.inputs[0].default_value, nodo.inputs[1].default_value = GRIS, 1.0
    sc.world = mundo

    try:
        sc.render.engine = "CYCLES"
    except TypeError as e:
        sys.exit(f"control.py: no hay Cycles ({e})")
    sc.cycles.device, sc.cycles.samples, sc.cycles.use_denoising = "CPU", muestras, False
    mayor = max(ancho, alto)
    sc.render.resolution_x = max(64, round(lado * ancho / mayor / 2) * 2)
    sc.render.resolution_y = max(64, round(lado * alto / mayor / 2) * 2)
    sc.render.resolution_percentage, sc.render.film_transparent = 100, False
    sc.render.use_sequencer = sc.render.use_compositing = sc.render.use_border = False
    vs = sc.view_settings
    vs.view_transform, vs.look, vs.exposure, vs.gamma = "Standard", "None", 0.0, 1.0
    sc.render.image_settings.file_format, sc.render.filepath = "PNG", salida
    bpy.ops.render.render(write_still=True)
    if not os.path.isfile(salida):
        sys.exit(f"control.py: no se escribió {salida}")
    print(f"CONTROL {salida} · {vista} · {sc.render.resolution_x}×{sc.render.resolution_y} · {muestras} muestras · CPU")


if __name__ == "__main__":
    main(sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else [])
