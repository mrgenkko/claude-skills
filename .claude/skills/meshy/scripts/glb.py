"""Leer y reescribir un GLB: malla, texturas (como PIL) y reempaque con las texturas cambiadas."""
import io
import json
import struct

import numpy as np
from PIL import Image

TIPOS = {5120: np.int8, 5121: np.uint8, 5122: np.int16, 5123: np.uint16, 5125: np.uint32, 5126: np.float32}
N = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}
COMPRIMIDO = {"KHR_draco_mesh_compression", "EXT_meshopt_compression", "KHR_mesh_quantization"}
FORMATO = {"image/png": "PNG", "image/jpeg": "JPEG", "image/webp": "WEBP"}


class Glb:
    def __init__(self, ruta):
        with open(ruta, "rb") as f:
            b = f.read()
        n = struct.unpack("<I", b[12:16])[0]
        self.j = json.loads(b[20:20 + n])
        no_leo = COMPRIMIDO & set(self.j.get("extensionsRequired", []))
        if no_leo or any(v.get("buffer", 0) != 0 for v in self.j["bufferViews"]):
            raise ValueError(f"{ruta}: GLB comprimido o con varios buffers ({', '.join(sorted(no_leo)) or 'buffer externo'}). "
                             "Este lector trabaja sobre el modelo sin aligerar.")
        ini = 20 + n + 8
        self.bin = b[ini:ini + struct.unpack("<I", b[20 + n:24 + n])[0]]
        self.vistas = []
        for v in self.j["bufferViews"]:
            o = v.get("byteOffset", 0)
            self.vistas.append(self.bin[o:o + v["byteLength"]])

    def acc(self, i):
        a = self.j["accessors"][i]
        v = self.j["bufferViews"][a["bufferView"]]
        dt = np.dtype(TIPOS[a["componentType"]])
        n = N[a["type"]]
        paso = v.get("byteStride") or dt.itemsize * n
        datos = self.vistas[a["bufferView"]]
        o = a.get("byteOffset", 0)
        if paso == dt.itemsize * n:
            x = np.frombuffer(datos, dt, a["count"] * n, o).reshape(a["count"], n).copy()
        else:
            x = np.stack([np.frombuffer(datos, dt, n, o + k * paso) for k in range(a["count"])])
        if a.get("normalized") and dt.kind in "iu":
            x = np.maximum(x.astype(np.float32) / np.iinfo(dt).max, -1.0)
        return x

    def malla(self, i=0, primitiva=0):
        """Posiciones, UV y triángulos de una primitiva; por defecto la primera, que es la única en un GLB recién bajado."""
        p = self.j["meshes"][i]["primitives"][primitiva]
        at = p["attributes"]
        return self.acc(at["POSITION"]), self.acc(at["TEXCOORD_0"]), self.acc(p["indices"]).reshape(-1, 3)

    def imagen(self, i):
        return Image.open(io.BytesIO(self.vistas[self.j["images"][i]["bufferView"]]))

    def imagen_de(self, material=0, mapa="baseColorTexture"):
        """Índice de la imagen que un material usa como color (o el mapa de `pbrMetallicRoughness` que se pida)."""
        tex = self.j["materials"][material]["pbrMetallicRoughness"][mapa]["index"]
        return self.j["textures"][tex]["source"]

    def poner_imagen(self, i, im):
        tipo = self.j["images"][i].get("mimeType", "image/png")
        if tipo not in FORMATO:
            raise ValueError(f"no sé escribir una imagen {tipo}")
        s = io.BytesIO()
        if tipo == "image/jpeg":
            im.convert("RGB").save(s, "JPEG", quality=95, subsampling=0)
        elif tipo == "image/webp":
            im.save(s, "WEBP", lossless=True)
        else:
            im.save(s, "PNG")
        self.vistas[self.j["images"][i]["bufferView"]] = s.getvalue()

    def guardar(self, ruta):
        cuerpo = bytearray()
        for v, d in zip(self.j["bufferViews"], self.vistas):
            while len(cuerpo) % 4:
                cuerpo.append(0)
            v["byteOffset"] = len(cuerpo)
            v["byteLength"] = len(d)
            cuerpo += d
        while len(cuerpo) % 4:
            cuerpo.append(0)
        self.j["buffers"][0]["byteLength"] = len(cuerpo)
        js = json.dumps(self.j, separators=(",", ":")).encode()
        js += b" " * (-len(js) % 4)
        total = 12 + 8 + len(js) + 8 + len(cuerpo)
        with open(ruta, "wb") as f:
            f.write(struct.pack("<4sII", b"glTF", 2, total))
            f.write(struct.pack("<I4s", len(js), b"JSON") + js)
            f.write(struct.pack("<I4s", len(cuerpo), b"BIN\x00") + bytes(cuerpo))
