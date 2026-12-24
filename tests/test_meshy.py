#!/usr/bin/env python3
"""Skill `meshy`: el inspector de GLB y, si hay numpy y Pillow, el mapa de texeles. El contrato madre-hija: test_skill_familias."""
import contextlib
import io
import json
import os
import struct
import sys
import tempfile
import unittest
import zlib

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKILL = os.path.join(REPO, ".claude", "skills", "meshy")
sys.path.insert(0, os.path.join(SKILL, "scripts"))
import inspecciona  # noqa: E402

try:
    import numpy as np
    import PIL  # noqa: F401
    HAY_NUMPY = True
except ImportError:
    HAY_NUMPY = False


def png(lado=4, color=(200, 30, 30)):
    def trozo(tipo, datos):
        return struct.pack(">I", len(datos)) + tipo + datos + struct.pack(">I", zlib.crc32(tipo + datos))
    filas = b"".join(b"\x00" + bytes(color) * lado for _ in range(lado))
    return (b"\x89PNG\r\n\x1a\n" + trozo(b"IHDR", struct.pack(">IIBBBBB", lado, lado, 8, 2, 0, 0, 0))
            + trozo(b"IDAT", zlib.compress(filas)) + trozo(b"IEND", b""))


TRIANGULO = ((0, 0, 0, 2, 0, 0, 0, 1, 0), (0, 0, 1, 0, 0, 1))


def glb_minimo(ruta, lado=4, pos=TRIANGULO[0], uv=TRIANGULO[1], uv_u16=False, requeridas=None):
    """Triángulos sueltos con color; por defecto uno que ocupa media textura, como lo mínimo que entrega Meshy."""
    n = len(pos) // 3
    uvs = struct.pack(f"<{2 * n}H", *(round(x * 65535) for x in uv)) if uv_u16 else struct.pack(f"<{2 * n}f", *uv)
    indices = struct.pack(f"<{n}H", *range(n))
    partes = [struct.pack(f"<{3 * n}f", *pos), uvs, indices + b"\x00" * (-len(indices) % 4), png(lado)]
    vistas, cuerpo = [], b""
    for p in partes:
        cuerpo += b"\x00" * (-len(cuerpo) % 4)
        vistas.append({"buffer": 0, "byteOffset": len(cuerpo), "byteLength": len(p)})
        cuerpo += p
    vistas[2]["byteLength"] = len(indices)
    cuerpo += b"\x00" * (-len(cuerpo) % 4)
    xs, ys, zs = pos[0::3], pos[1::3], pos[2::3]
    acc_uv = {"bufferView": 1, "componentType": 5123, "count": n, "type": "VEC2", "normalized": True} if uv_u16 else \
        {"bufferView": 1, "componentType": 5126, "count": n, "type": "VEC2"}
    j = {
        "asset": {"version": "2.0"}, "buffers": [{"byteLength": len(cuerpo)}], "bufferViews": vistas,
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": n, "type": "VEC3",
             "min": [min(xs), min(ys), min(zs)], "max": [max(xs), max(ys), max(zs)]},
            acc_uv,
            {"bufferView": 2, "componentType": 5123, "count": n, "type": "SCALAR"}],
        "images": [{"bufferView": 3, "mimeType": "image/png", "name": "color"}],
        "textures": [{"source": 0}],
        "materials": [{"name": "Material_0", "pbrMetallicRoughness": {"baseColorTexture": {"index": 0}}}],
        "meshes": [{"name": "Mesh_0", "primitives": [{"attributes": {"POSITION": 0, "TEXCOORD_0": 1}, "indices": 2, "material": 0}]}],
        "nodes": [{"mesh": 0}], "scenes": [{"nodes": [0]}], "scene": 0,
    }
    if requeridas:
        j["extensionsRequired"] = j["extensionsUsed"] = list(requeridas)
    js = json.dumps(j).encode()
    js += b" " * (-len(js) % 4)
    with open(ruta, "wb") as f:
        f.write(struct.pack("<4sII", b"glTF", 2, 28 + len(js) + len(cuerpo)))
        f.write(struct.pack("<I4s", len(js), b"JSON") + js + struct.pack("<I4s", len(cuerpo), b"BIN\x00") + cuerpo)


def callado(fn, *args):
    with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
        codigo = fn(*args)
    return codigo, out.getvalue() + err.getvalue()


class Inspector(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.glb = os.path.join(self.tmp.name, "m.glb")
        glb_minimo(self.glb)

    def tearDown(self):
        self.tmp.cleanup()

    def test_informe(self):
        inf = inspecciona.informe(self.glb)
        self.assertEqual((inf["triangulos"], inf["vertices"]), (1, 3))
        self.assertEqual(inf["caja"]["medida"], [2, 1, 0])
        self.assertFalse(inf["caja_local"])
        self.assertEqual(inf["materiales"][0]["mapas"], ["color"])
        self.assertEqual(tuple(inf["imagenes"][0]["lado"]), (4, 4))
        self.assertEqual(inf["textura_mayor"], 4)

    def test_presupuesto(self):
        inf = inspecciona.informe(self.glb)
        self.assertEqual(inspecciona.excesos(inf, triangulos=1, mb=1, textura=4), [])
        self.assertEqual(len(inspecciona.excesos(inf, triangulos=0, textura=2)), 2)
        inf["imagenes"].append({"nombre": "ktx", "tipo": "image/ktx2", "lado": None, "bytes": 9})
        self.assertEqual(inspecciona.excesos(inf, triangulos=1, mb=1), [])
        self.assertTrue(any("no pude medir" in e for e in inspecciona.excesos(inf, textura=4096)))
        self.assertEqual(callado(inspecciona.main, [self.glb])[0], 0)
        codigo, salida = callado(inspecciona.main, [self.glb, "--max-triangulos", "0"])
        self.assertEqual(codigo, 1)
        self.assertIn("FUERA DE PRESUPUESTO", salida)

    def test_json(self):
        _, salida = callado(inspecciona.main, [self.glb, "--json"])
        self.assertEqual(json.loads(salida)["mallas"][0]["nombre"], "Mesh_0")

    def test_lado_de_otros_formatos(self):
        jpeg = b"\xff\xd8\xff\xe0\x00\x04\x00\x00\xff\xc0\x00\x11\x08" + struct.pack(">HH", 300, 400) + b"\x00" * 12
        self.assertEqual(inspecciona.lado(jpeg), (400, 300))
        webp = b"RIFF\x00\x00\x00\x00WEBPVP8X\x0a\x00\x00\x00\x00\x00\x00\x00" + (1023).to_bytes(3, "little") + (511).to_bytes(3, "little")
        self.assertEqual(inspecciona.lado(webp), (1024, 512))
        self.assertIsNone(inspecciona.lado(b"nada"))

    def test_no_es_glb(self):
        ruta = os.path.join(self.tmp.name, "x.glb")
        with open(ruta, "wb") as f:
            f.write(b"hola mundo")
        with self.assertRaises(SystemExit):
            inspecciona.informe(ruta)


@unittest.skipUnless(HAY_NUMPY, "sin numpy y Pillow: el mapa de texeles se prueba con `uv run --with numpy --with pillow`")
class Texeles(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.glb = os.path.join(self.tmp.name, "m.glb")
        glb_minimo(self.glb, lado=16)

    def tearDown(self):
        self.tmp.cleanup()

    def test_mapa(self):
        import mapa
        from glb import Glb
        pos, cub = mapa.mapa(Glb(self.glb))
        self.assertEqual(pos.shape, (16, 16, 3))
        self.assertTrue(0.4 < cub.mean() < 0.7)
        self.assertTrue(cub[1, 1] and not cub[14, 14])
        dentro = pos[cub]
        self.assertTrue((dentro[:, 0] >= -0.2).all() and (dentro[:, 0] <= 2.2).all())
        self.assertTrue(np.allclose(dentro[:, 2], 0))

    def test_la_holgura_no_pisa_lo_que_otra_isla_cubre(self):
        import mapa
        from glb import Glb
        # Dos islas pegadas: A a la izquierda (z = 0) y B a la derecha (z = 9), en los dos órdenes.
        a = ((0, 0, 0, 1, 0, 0, 0, 1, 0), (0.0, 0.0, 0.5, 0.0, 0.0, 1.0))
        b = ((0, 0, 9, 1, 0, 9, 0, 1, 9), (0.52, 0.0, 1.0, 0.0, 0.52, 1.0))
        for primero, segundo in ((a, b), (b, a)):
            ruta = os.path.join(self.tmp.name, "dos.glb")
            glb_minimo(ruta, lado=64, pos=primero[0] + segundo[0], uv=primero[1] + segundo[1])
            pos, cub = mapa.mapa(Glb(ruta))
            self.assertTrue(cub[2, 2] and cub[2, 40])
            self.assertAlmostEqual(float(pos[2, 2, 2]), 0.0, places=5)
            self.assertAlmostEqual(float(pos[2, 40, 2]), 9.0, places=5)
            dentro_de_a = pos[1:8, 1:27, 2]
            self.assertTrue(np.allclose(dentro_de_a, 0.0), "una isla pisó el interior de la otra")

    def test_uv_enteros_normalizados(self):
        import mapa
        from glb import Glb
        glb_minimo(self.glb, lado=16, uv_u16=True)
        g = Glb(self.glb)
        self.assertLessEqual(float(g.malla()[1].max()), 1.0)
        self.assertTrue(0.4 < mapa.mapa(g)[1].mean() < 0.7)

    def test_rechaza_lo_comprimido(self):
        from glb import Glb
        glb_minimo(self.glb, requeridas=["EXT_meshopt_compression"])
        with self.assertRaises(ValueError):
            Glb(self.glb)

    def test_escribe_cada_formato_como_lo_que_es(self):
        from glb import Glb
        from PIL import Image
        g = Glb(self.glb)
        for tipo, firma in (("image/webp", b"RIFF"), ("image/jpeg", b"\xff\xd8"), ("image/png", b"\x89PNG")):
            g.j["images"][0]["mimeType"] = tipo
            g.poner_imagen(0, Image.new("RGB", (8, 8), (9, 9, 9)))
            self.assertTrue(g.vistas[g.j["images"][0]["bufferView"]].startswith(firma), tipo)
        g.j["images"][0]["mimeType"] = "image/ktx2"
        with self.assertRaises(ValueError):
            g.poner_imagen(0, Image.new("RGB", (8, 8)))

    def test_reempaque_estable(self):
        from glb import Glb
        from PIL import Image
        g = Glb(self.glb)
        self.assertEqual(g.imagen_de(), 0)
        g.poner_imagen(0, Image.new("RGB", (16, 16), (0, 255, 0)))
        ida, vuelta = os.path.join(self.tmp.name, "a.glb"), os.path.join(self.tmp.name, "b.glb")
        g.guardar(ida)
        h = Glb(ida)
        self.assertEqual(h.imagen(0).convert("RGB").getpixel((3, 3)), (0, 255, 0))
        self.assertTrue(np.array_equal(g.malla()[0], h.malla()[0]))
        h.guardar(vuelta)
        with open(ida, "rb") as a, open(vuelta, "rb") as b:
            self.assertEqual(a.read(), b.read())
        self.assertEqual(inspecciona.informe(ida)["triangulos"], 1)


if __name__ == "__main__":
    unittest.main()
