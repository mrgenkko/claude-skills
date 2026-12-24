#!/usr/bin/env python3
"""Hijas de la skill `meshy`: `hija.py nueva <proyecto> <pieza>` y `hija.py revisa <proyecto | carpeta | SKILL.md>`."""
import os
import sys

AQUI = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(AQUI), "_comun"))
from familia import Familia  # noqa: E402

FAMILIA = Familia(
    AQUI,
    obligatorias=("Permiso y alcance", "Estilo", "Presupuesto técnico", "Rutas y nombres", "Cómo se mira"),
    de_la_madre=("Reglas duras", "La idea que ordena todo", "Lo que Meshy no hace", "Subir un archivo local"),
)

if __name__ == "__main__":
    sys.exit(FAMILIA.main())
