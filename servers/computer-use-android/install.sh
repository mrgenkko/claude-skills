#!/usr/bin/env bash
set -euo pipefail
# Instala el MCP computer-use-android (el celular real por ADB):
#   1. verifica `adb` (el server lo llama por subprocess),
#   2. Pillow en el venv compartido, para achicar las capturas (sin él salen en PNG entero),
#   3. copia server.py a ~/.claude/mcp-servers/computer-use-android/.
SKILLS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
VENV="${SKILLS_DIR}/.venv"
DEST="${HOME}/.claude/mcp-servers/computer-use-android"

if ! command -v adb >/dev/null 2>&1; then
  echo "ERROR: 'adb' no está instalado o no está en PATH." >&2
  echo "Debian/Ubuntu: sudo apt install adb   (o fijá adb_bin en config/mcps.json)" >&2
  exit 1
fi
echo "adb detectado: $(adb version | head -n1)"

# El venv del repo está hecho con uv y no trae pip.
if command -v uv >/dev/null 2>&1; then
  VIRTUAL_ENV="${VENV}" uv pip install -q "Pillow>=10.0"
else
  "${VENV}/bin/python" -m pip install -q "Pillow>=10.0"
fi

mkdir -p "${DEST}"
install -m 0644 "${SKILLS_DIR}/servers/computer-use-android/server.py" "${DEST}/"
echo "Instalado: ${DEST}/server.py"

echo
echo "En el celular (una sola vez): Ajustes → Acerca del teléfono → tocar 7 veces «Número de"
echo "compilación»; después Opciones de desarrollador → Depuración por USB. Al enchufarlo,"
echo "aceptar «¿Permitir depuración por USB?» marcando «Permitir siempre»."
echo "Celulares que ADB ve ahora:"
adb devices -l | tail -n +2 | sed 's/^/  /'
echo "Registrar en un proyecto:"
echo "  python3 \"${SKILLS_DIR}/tools/add-mcp-to-project.py\" /ruta/al/proyecto --only computer-use-android"
