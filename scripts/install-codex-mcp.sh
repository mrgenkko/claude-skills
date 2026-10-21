#!/usr/bin/env bash
set -euo pipefail
# Instala el MCP codex (conversar con los modelos de ChatGPT y delegar en el agente de Codex):
#   1. copia el server.py a ~/.claude/mcp-servers/codex/,
#   2. informa qué binario de Codex va a usar y si tiene sesión iniciada.
#
# Sin dependencias nuevas: el server solo necesita `mcp`, que ya está en el venv.
# Sin credenciales: usa la sesión de ChatGPT de ~/.codex/auth.json. `codex login`
# es interactivo y lo corre el usuario.
SKILLS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEST="${HOME}/.claude/mcp-servers/codex"

mkdir -p "${DEST}"
cp "${SKILLS_DIR}/deployed/codex/server.py" "${DEST}/server.py"
echo "Instalado: ${DEST}/server.py"

# Misma resolución que el server: $CODEX_BIN › PATH › la extensión ChatGPT más nueva.
CODEX="${CODEX_BIN:-$(command -v codex || true)}"
if [ -z "${CODEX}" ]; then
  # Ordena por la versión de la extensión, no por la ruta completa: con `sort -V` sobre
  # la ruta, .cursor < .vscode ganaría por nombre de carpeta y no por versión.
  CODEX="$(for p in "${HOME}"/.vscode*/extensions/openai.chatgpt-*/bin/*/codex \
                    "${HOME}"/.cursor/extensions/openai.chatgpt-*/bin/*/codex; do
             [ -x "${p}" ] || continue
             ext="${p%/bin/*}"
             printf '%s\t%s\n' "${ext##*/openai.chatgpt-}" "${p}"
           done | sort -V -k1,1 | tail -1 | cut -f2-)"
fi
if [ -z "${CODEX}" ] || [ ! -x "${CODEX}" ]; then
  echo "⚠ Codex NO encontrado. Instalá la extensión ChatGPT de VSCode o \`npm i -g @openai/codex\`,"
  echo "  o fijá codex_bin en secrets.json."
else
  echo "Codex: ${CODEX} ($("${CODEX}" --version 2>/dev/null))"
  if "${CODEX}" login status >/dev/null 2>&1; then
    echo "Sesión: $("${CODEX}" login status 2>&1)"
  else
    echo "⚠ Sin sesión. El usuario corre: ${CODEX} login"
  fi
fi
echo "Registrar en un proyecto:"
echo "  python3 \"${SKILLS_DIR}/scripts/add-mcp-to-project.py\" /ruta/al/proyecto --only codex"
