#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["numpy", "pillow"]
# ///
"""El mapa de posiciones de un GLB: para cada texel de la textura, qué punto del modelo pinta.

    uv run mapa.py <modelo.glb> <mapa.npz> [lado]

Guarda `pos` (lado × lado × 3) y `cub` (qué texeles pinta algún triángulo).
"""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from glb import Glb  # noqa: E402

HOLGURA = 0.02  # baricéntrica: rellena el borde de cada isla, solo donde nada se ha escrito todavía


def mapa(g, lado=None, malla=0):
    P, UV, T = g.malla(malla)
    H = W = lado or g.imagen(g.imagen_de()).size[0]
    pos = np.zeros((H, W, 3), np.float32)
    cub = np.zeros((H, W), bool)
    uv = UV * [W, H] - 0.5
    for t in T:
        a, b, c = uv[t]
        x0, x1 = int(np.floor(min(a[0], b[0], c[0]))), int(np.ceil(max(a[0], b[0], c[0])))
        y0, y1 = int(np.floor(min(a[1], b[1], c[1]))), int(np.ceil(max(a[1], b[1], c[1])))
        x0, y0, x1, y1 = max(x0, 0), max(y0, 0), min(x1, W - 1), min(y1, H - 1)
        if x1 < x0 or y1 < y0:
            continue
        xs, ys = np.meshgrid(np.arange(x0, x1 + 1), np.arange(y0, y1 + 1))
        d = (b[1] - c[1]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[1] - c[1])
        if abs(d) < 1e-12:
            continue
        w0 = ((b[1] - c[1]) * (xs - c[0]) + (c[0] - b[0]) * (ys - c[1])) / d
        w1 = ((c[1] - a[1]) * (xs - c[0]) + (a[0] - c[0]) * (ys - c[1])) / d
        w2 = 1 - w0 - w1
        dentro = (w0 >= 0) & (w1 >= 0) & (w2 >= 0)
        borde = (w0 >= -HOLGURA) & (w1 >= -HOLGURA) & (w2 >= -HOLGURA) & ~dentro & ~cub[ys, xs]
        m = dentro | borde
        if not m.any():
            continue
        pos[ys[m], xs[m]] = w0[m, None] * P[t[0]] + w1[m, None] * P[t[1]] + w2[m, None] * P[t[2]]
        cub[ys[m], xs[m]] = True
    return pos, cub


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    pos, cub = mapa(Glb(argv[0]), int(argv[2]) if len(argv) > 2 else None)
    np.savez_compressed(argv[1], pos=pos, cub=cub)
    print("cubiertos", round(float(cub.mean()), 4))
    return 0


if __name__ == "__main__":
    sys.exit(main())
