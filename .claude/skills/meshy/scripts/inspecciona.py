#!/usr/bin/env python3
"""Qué trae un GLB: mallas, triángulos, caja, materiales, texturas y peso; con topes, sirve de gate."""
import argparse
import json
import os
import struct
import sys

MAPAS = (("pbrMetallicRoughness.baseColorTexture", "color"), ("pbrMetallicRoughness.metallicRoughnessTexture", "metal-rugosidad"),
         ("normalTexture", "relieve"), ("emissiveTexture", "luz"), ("occlusionTexture", "oclusion"))
SOF = set(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}


def leer(ruta):
    with open(ruta, "rb") as f:
        b = f.read()
    if b[:4] != b"glTF":
        raise SystemExit(f"{ruta}: no es un GLB")
    n = struct.unpack("<I", b[12:16])[0]
    j = json.loads(b[20:20 + n])
    ini, cuerpo = 20 + n, b""
    if ini + 8 <= len(b):
        cuerpo = b[ini + 8:ini + 8 + struct.unpack("<I", b[ini:ini + 4])[0]]
    return j, cuerpo, len(b)


def lado(d):
    """(ancho, alto) de un PNG, JPEG o WebP leyendo solo su cabecera; None si no se reconoce."""
    if d[:8] == b"\x89PNG\r\n\x1a\n":
        return struct.unpack(">II", d[16:24])
    if d[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < len(d):
            if d[i] != 0xFF:
                i += 1
                continue
            m = d[i + 1]
            if m in SOF:
                alto, ancho = struct.unpack(">HH", d[i + 5:i + 9])
                return ancho, alto
            if m in (0xFF, 0x01, 0xD8) or 0xD0 <= m <= 0xD7:
                i += 1 if m == 0xFF else 2
                continue
            i += 2 + struct.unpack(">H", d[i + 2:i + 4])[0]
    if d[:4] == b"RIFF" and d[8:12] == b"WEBP":
        t = d[12:16]
        if t == b"VP8X":
            return 1 + int.from_bytes(d[24:27], "little"), 1 + int.from_bytes(d[27:30], "little")
        if t == b"VP8L":
            v = int.from_bytes(d[21:25], "little")
            return 1 + (v & 0x3FFF), 1 + ((v >> 14) & 0x3FFF)
        if t == b"VP8 ":
            ancho, alto = struct.unpack("<HH", d[26:30])
            return ancho & 0x3FFF, alto & 0x3FFF
    return None


def _hondo(d, ruta):
    for k in ruta.split("."):
        d = d.get(k) if isinstance(d, dict) else None
    return d


def informe(ruta):
    j, cuerpo, peso = leer(ruta)
    acc, vistas, nodos = j.get("accessors", []), j.get("bufferViews", []), j.get("nodes", [])
    usos = {}
    for n in nodos:
        if "mesh" in n:
            usos[n["mesh"]] = usos.get(n["mesh"], 0) + 1
    mallas, lo, hi = [], [float("inf")] * 3, [float("-inf")] * 3
    for i, m in enumerate(j.get("meshes", [])):
        v = t = 0
        for p in m["primitives"]:
            a = acc[p["attributes"]["POSITION"]]
            v += a["count"]
            if p.get("mode", 4) == 4:
                t += (acc[p["indices"]]["count"] if "indices" in p else a["count"]) // 3
            if "min" in a and "max" in a:
                lo = [min(x, y) for x, y in zip(lo, a["min"])]
                hi = [max(x, y) for x, y in zip(hi, a["max"])]
        mallas.append({"nombre": m.get("name"), "primitivas": len(m["primitives"]), "vertices": v,
                       "triangulos": t, "usos": usos.get(i, 0)})
    imagenes = []
    for im in j.get("images", []):
        if "bufferView" in im:
            v = vistas[im["bufferView"]]
            d = cuerpo[v.get("byteOffset", 0):v.get("byteOffset", 0) + v["byteLength"]]
            imagenes.append({"nombre": im.get("name"), "tipo": im.get("mimeType"), "lado": lado(d), "bytes": len(d)})
        else:
            imagenes.append({"nombre": im.get("name"), "tipo": "externa", "lado": None, "bytes": 0})
    materiales = [{"nombre": m.get("name"), "alfa": m.get("alphaMode", "OPAQUE"),
                   "mapas": [n for r, n in MAPAS if _hondo(m, r)]} for m in j.get("materials", [])]
    movido = any(k in n for n in nodos for k in ("matrix", "scale", "rotation", "translation"))
    hay_caja = lo[0] != float("inf")
    return {
        "archivo": ruta, "mb": round(peso / 1e6, 2), "mallas": mallas,
        "triangulos": sum(m["triangulos"] * max(m["usos"], 1) for m in mallas),
        "vertices": sum(m["vertices"] for m in mallas),
        "caja": {"min": lo, "max": hi, "medida": [round(b - a, 4) for a, b in zip(lo, hi)]} if hay_caja else None,
        "caja_local": movido, "materiales": materiales, "imagenes": imagenes,
        "textura_mayor": max((max(i["lado"]) for i in imagenes if i["lado"]), default=0),
        "huesos": sum(len(s.get("joints", [])) for s in j.get("skins", [])),
        "animaciones": len(j.get("animations", [])), "extensiones": j.get("extensionsUsed", []),
    }


def excesos(inf, triangulos=None, mb=None, textura=None):
    pares = (("triangulos", triangulos, "triángulos"), ("mb", mb, "MB"), ("textura_mayor", textura, "px de textura"))
    mal = [f"{inf[k]} {nombre} (tope {tope})" for k, tope, nombre in pares if tope is not None and inf[k] > tope]
    if textura is not None:
        mal += [f"no pude medir la imagen {i['nombre']!r} ({i['tipo']}): el tope de textura queda sin comprobar"
                for i in inf["imagenes"] if not i["lado"]]
    return mal


def imprimir(inf):
    print(f"{os.path.basename(inf['archivo'])}: {inf['mb']} MB · {inf['triangulos']} triángulos · {inf['vertices']} vértices")
    if inf["caja"]:
        nota = " (local: hay nodos con transformación)" if inf["caja_local"] else ""
        print(f"  caja {inf['caja']['medida']} desde {[round(x, 4) for x in inf['caja']['min']]}{nota}")
    for m in inf["mallas"]:
        print(f"  malla {m['nombre']!r}: {m['triangulos']} triángulos, {m['primitivas']} primitiva(s), {m['usos']} uso(s)")
    for m in inf["materiales"]:
        print(f"  material {m['nombre']!r}: {m['alfa']}, mapas: {', '.join(m['mapas']) or 'ninguno'}")
    for i in inf["imagenes"]:
        medida = "×".join(map(str, i["lado"])) if i["lado"] else "?"
        print(f"  imagen {i['nombre']!r}: {i['tipo']} {medida}, {round(i['bytes'] / 1e6, 2)} MB")
    extra = [f"{inf['huesos']} huesos" if inf["huesos"] else "", f"{inf['animaciones']} animaciones" if inf["animaciones"] else "",
             "extensiones: " + ", ".join(inf["extensiones"]) if inf["extensiones"] else ""]
    if any(extra):
        print("  " + " · ".join(x for x in extra if x))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("glb", nargs="+")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--max-triangulos", type=int)
    ap.add_argument("--max-mb", type=float)
    ap.add_argument("--max-textura", type=int, help="lado mayor de la textura más grande, en px")
    a = ap.parse_args(argv)
    informes, mal = [informe(r) for r in a.glb], 0
    if a.json:
        print(json.dumps(informes if len(informes) > 1 else informes[0], ensure_ascii=False, indent=2))
    for inf in informes:
        if not a.json:
            imprimir(inf)
        for e in excesos(inf, a.max_triangulos, a.max_mb, a.max_textura):
            mal += 1
            print(f"  FUERA DE PRESUPUESTO: {e}", file=sys.stderr)
    return 1 if mal else 0


if __name__ == "__main__":
    sys.exit(main())
