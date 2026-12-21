#!/usr/bin/env bash
set -euo pipefail
# Instala el MCP computer-use-linux (control del escritorio real) con versión y hash
# fijados. Subir de versión = cambiar VERSION y los dos sha256 a mano, tras leer el
# CHANGELOG: el binario maneja mouse y teclado con tu usuario.
#   install.sh           los binarios y server.py, el filtro que va delante
#   install.sh --setup   además activa la accesibilidad de GNOME y su extensión
VERSION="0.7.73"
SHA_MAIN="cd7586b0acde48cc195f57d975927bf00e91790758a38591284710966e6741cc"
SHA_INDICATOR="4ffee7dda522dfa993ceb147c2a62e56b208da2e37d44936feefea4c5c8b6745"

SKILLS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
DEST="${HOME}/.claude/mcp-servers/computer-use-linux"
BASE="https://github.com/agent-sh/computer-use-linux/releases/download/v${VERSION}"
TRIPLE="x86_64-unknown-linux-gnu"

if [ "$(uname -sm)" != "Linux x86_64" ]; then
  echo "Solo están fijados los hashes de Linux x86_64." >&2
  exit 1
fi

TMP="$(mktemp -d)"
trap 'rm -rf "${TMP}"' EXIT

bajar() {
  local nombre="$1" sha="$2"
  curl -fsSL -o "${TMP}/${nombre}" "${BASE}/${nombre}-${TRIPLE}"
  echo "${sha}  ${TMP}/${nombre}" | sha256sum -c --quiet -
}
bajar computer-use-linux "${SHA_MAIN}"
bajar computer-use-linux-indicator "${SHA_INDICATOR}"

# La extensión de GNOME solo atiende ejecutables cuyo nombre empiece por
# "computer-use-linux": no renombrarlos.
mkdir -p "${DEST}"
install -m 0755 "${TMP}/computer-use-linux" "${TMP}/computer-use-linux-indicator" "${DEST}/"
install -m 0644 "${SKILLS_DIR}/servers/computer-use-linux/server.py" "${DEST}/"
echo "Instalado: ${DEST}/computer-use-linux (v${VERSION})"

# Los subcomandos salen con 0 aunque fallen, y su JSON puede traer la línea de comandos
# de las terminales abiertas: se muestra solo el mensaje. $1 = clave con el {ok, detail}.
configurar() {
  "${DEST}/computer-use-linux" "$2" > "${TMP}/$2.json"
  python3 -I - "$1" "${TMP}/$2.json" <<'PY'
import json, sys
clave, ruta = sys.argv[1:]
with open(ruta, encoding="utf-8") as f:
    d = json.load(f)
print(d["message"])
if not d[clave]["ok"]:
    sys.exit(f"ERROR: {d[clave]['detail']}")
if d.get("requires_shell_reload"):
    print("Cierra sesión y vuelve a entrar para que GNOME cargue la extensión.")
PY
}

if [ "${1:-}" = "--setup" ]; then
  ANTES="${DEST}/gnome-antes.txt"
  if [ ! -e "${ANTES}" ]; then
    previo="$(gsettings get org.gnome.desktop.interface toolkit-accessibility)"
    echo "toolkit-accessibility=${previo}" > "${ANTES}"
  fi
  configurar accessibility_command setup
  configurar enable_command setup-window-targeting
fi

echo "Diagnóstico: ${DEST}/computer-use-linux doctor"
echo "Registrar en un proyecto:"
echo "  python3 \"${SKILLS_DIR}/tools/add-mcp-to-project.py\" /ruta/al/proyecto --only computer-use-linux"
