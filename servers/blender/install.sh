#!/usr/bin/env bash
set -euo pipefail
# Instala el MCP oficial de Blender Lab con el commit y las dependencias fijados.
# Subir de versión = cambiar COMMIT a mano, regenerar requirements.lock (guía) y volver
# a probar: el servidor ejecuta en Blender el Python que le mande el agente.
# requirements.lock sale del pyproject del servidor más construccion.in (setuptools).
#   install.sh           el servidor (alcanza para las tools *_for_cli, sin Blender abierto)
#   install.sh --addon   además construye el add-on de ese commit y lo instala en Blender
COMMIT="dbbf836ad4b1025f14a2b3b504c43903f39e0b04"   # código de 1.0.3 + documentación de 5.2
REPO="https://projects.blender.org/lab/blender_mcp.git"

SKILLS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
DEST="${HOME}/.claude/mcp-servers/blender"
BLENDER="${BLENDER_PATH:-$(command -v blender || true)}"

command -v uv >/dev/null || { echo "Falta uv." >&2; exit 1; }
command -v git >/dev/null || { echo "Falta git." >&2; exit 1; }

mkdir -p "${DEST}"
SRC="${DEST}/src"
if [ "$(git -C "${SRC}" rev-parse HEAD 2>/dev/null || true)" != "${COMMIT}" ]; then
  rm -rf "${SRC}"
  git init -q "${SRC}"
  git -C "${SRC}" fetch -q --depth 1 "${REPO}" "${COMMIT}"
  git -C "${SRC}" -c advice.detachedHead=false checkout -q FETCH_HEAD
fi
# El hash de un commit de git cubre todo su contenido: si coincide, el árbol es el fijado.
[ "$(git -C "${SRC}" rev-parse HEAD)" = "${COMMIT}" ] || { echo "El commit bajado no es el fijado." >&2; exit 1; }

uv venv -q --allow-existing --python ">=3.11" "${DEST}/venv"
uv pip install -q --python "${DEST}/venv/bin/python" --require-hashes -r "${SKILLS_DIR}/servers/blender/requirements.lock"
# setuptools también viene del bloqueo: sin aislar la construcción, no se baja nada sin hash.
uv pip install -q --python "${DEST}/venv/bin/python" --no-deps --no-build-isolation --reinstall "${SRC}/mcp"
[ -x "${DEST}/venv/bin/blender-mcp" ] || { echo "No quedó el ejecutable blender-mcp." >&2; exit 1; }
echo "Instalado: ${DEST}/venv/bin/blender-mcp (commit ${COMMIT:0:7})"

if [ "${1:-}" = "--addon" ]; then
  [ -n "${BLENDER}" ] || { echo "No encuentro blender: pásalo en BLENDER_PATH." >&2; exit 1; }
  ZIP="${DEST}/mcp-addon-${COMMIT:0:7}.zip"
  "${BLENDER}" -c extension build --source-dir "${SRC}/addon/blender_mcp_addon" --output-filepath "${ZIP}" >/dev/null
  "${BLENDER}" -c extension install-file "${ZIP}" --repo=user_default --enable | tail -1
  echo "Add-on instalado en $("${BLENDER}" --version | head -1). Atiende solo si Blender arranca con --online-mode"
  echo "o con «Allow Online Access» marcado en Preferencias."
fi
