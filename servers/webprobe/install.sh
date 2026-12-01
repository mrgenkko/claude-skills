#!/usr/bin/env bash
set -euo pipefail
# Instala el MCP webprobe (diagnóstico de landings sobre Playwright):
#   1. la dependencia `playwright` en el venv compartido del repo,
#   2. los 3 motores chromium+firefox+webkit (machine-global en ~/.cache/ms-playwright;
#      una sola instancia del MCP los maneja vivos en paralelo — ver guides/mcp-webprobe.md),
#   3. las librerías del SO que los motores necesitan (webkit es el más exigente; requiere sudo),
#   4. copia el server.py a ~/.claude/mcp-servers/webprobe/.
SKILLS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
VENV_PY="${SKILLS_DIR}/.venv/bin/python"
VENV_PW="${SKILLS_DIR}/.venv/bin/playwright"
DEST="${HOME}/.claude/mcp-servers/webprobe"
PW_VERSION="1.65.2"

# El venv se crea con `uv venv`, que no trae pip: se instala con uv si está.
if command -v uv >/dev/null 2>&1; then
  uv pip install --python "${VENV_PY}" "playwright==${PW_VERSION}"
else
  "${VENV_PY}" -m pip install "playwright==${PW_VERSION}"
fi
# Sin GC: los MCP que siguen vivos con la versión anterior conservan sus motores hasta reconectar.
PLAYWRIGHT_SKIP_BROWSER_GC=1 "${VENV_PW}" install chromium firefox webkit
# El motor `chrome` es el Google Chrome del sistema (/usr/bin/google-chrome), no lo baja Playwright.
command -v google-chrome >/dev/null 2>&1 || echo "⚠ sin google-chrome: browser='chrome' no va a arrancar"

# Librerías del SO. Chromium/Firefox suelen traerlas; WebKit casi siempre necesita estas
# (libwoff1, libgstreamer*, libavif, libenchant, libsecret, libmanette). Requiere sudo: si no
# hay sudo no-interactivo, se omite con un aviso y el usuario lo corre a mano.
if sudo -n true 2>/dev/null; then
  sudo "${VENV_PW}" install-deps
else
  echo "⚠ deps del SO NO instaladas (sudo pidió contraseña). Corré a mano para habilitar WebKit:"
  echo "    sudo \"${VENV_PW}\" install-deps webkit"
fi

# Ubuntu 26.04: `playwright install webkit` deja el bundle sin las libs de Noble que le faltan.
if grep -q 'VERSION_ID="26.04"' /etc/os-release 2>/dev/null; then
  bash "${SKILLS_DIR}/servers/webprobe/fix-webkit-libs-ubuntu26.sh"
fi

mkdir -p "${DEST}"
cp "${SKILLS_DIR}/servers/webprobe/server.py" "${DEST}/server.py"

echo "Instalado: ${DEST}/server.py"
echo "Registrar en un proyecto:"
echo "  python3 \"${SKILLS_DIR}/tools/add-mcp-to-project.py\" /ruta/al/proyecto --only webprobe"
