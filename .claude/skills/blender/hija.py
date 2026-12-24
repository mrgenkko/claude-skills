#!/usr/bin/env python3
"""Hijas de la skill `blender`: `hija.py nueva <proyecto> <pieza>` y `hija.py revisa <proyecto | carpeta | SKILL.md>`."""
import os
import sys

AQUI = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(AQUI), "_comun"))
from familia import Familia  # noqa: E402

FAMILIA = Familia(
    AQUI,
    obligatorias=("Permiso y alcance", "Convenciones de escena", "Render", "Rutas y nombres", "Cómo se mira"),
    de_la_madre=("Reglas duras", "Cuatro formas de trabajar", "Las tools del MCP", "Límites del MCP"),
)

if __name__ == "__main__":
    sys.exit(FAMILIA.main())
