# Mi Skills Workspace — Contexto para Claude Code

## ¿Qué es este repositorio?

Directorio de trabajo central para skills, guías y servidores MCP usados con Claude Code.
Contiene las herramientas que se despliegan en mis proyectos.

## Estructura

```
Skills/
├── CLAUDE.md                    ← tu archivo real (gitignoreado)
├── CLAUDE.example.md            ← esta plantilla
├── README.md
├── requirements.txt             ← dependencias Python de los MCPs
├── .gitignore
├── config/                      ← gitignoreado salvo el example
│   ├── mcps.json                ← configuración de los MCPs; claves SOLO como keyring:<id> (0600)
│   └── mcps.example.json        ← plantilla pública
├── tools/                       ← registro de MCPs y credenciales
│   ├── add-mcp-to-project.py    ← registra MCPs en un proyecto (--sweep: re-registra todos)
│   ├── mcp-secrets.py           ← claves en el llavero del SO (set/check/list/delete/migrate)
│   ├── mcp-launch.py            ← lanzador: lee las claves del llavero al arrancar cada MCP
│   └── secret_refs.py           ← referencias keyring:<id> y ruta de config/mcps.json (compartido)
├── servers/                     ← fuente de cada MCP; install.sh lo copia a ~/.claude/mcp-servers/
│   ├── blender/                 ← MCP oficial de Blender Lab, commit y dependencias fijados · install.sh, requirements.lock
│   ├── codex/                   ← modelos de ChatGPT vía Codex CLI · server.py, install.sh
│   ├── computer-use-android/    ← el celular real por ADB (conexión, pantalla, Chrome por DevTools) · server.py, requirements.txt, install.sh
│   ├── computer-use-linux/      ← control del escritorio real (binario de terceros fijado) · server.py (filtro), install.sh
│   ├── gcloud/                  ← gcloud multi-proyecto · server.py
│   ├── gh/                      ← GitHub CLI (despliegues/Actions/PRs + escritura gated) · server.py, install.sh
│   ├── lottie/                  ← Lottie Creator (npm oficial) · install.sh, run.sh
│   ├── modal/                   ← modal.com: apps, endpoints, volúmenes, billing · server.py, install.sh
│   ├── pixelorama/              ← pixel art → .pxo · server.py, requirements.txt, install.sh
│   ├── postgres/                ← postgres (read + write) · server.py
│   ├── redis/                   ← redis multi-instancia · server.py
│   ├── ssh/                     ← shell + SFTP · server.py
│   └── webprobe/                ← diagnóstico de landings (Playwright) · server.py, requirements.txt,
│                                   install.sh, fix-webkit-libs-ubuntu26.sh
├── .claude/skills/              ← cada skill lleva su script; se enlazan a otros proyectos con ln -s
│   ├── _comun/                  ← familia.py e hijas.md: el contrato madre-hija que comparten meshy y blender
│   ├── blender/                 ← SKILL.md (madre), hija.py, plantilla-hija.md, scripts/ (salud.py, control.py), referencia/
│   ├── codex-chat/              ← SKILL.md
│   ├── codex-imagegen/          ← SKILL.md, codex-imagegen.py
│   ├── computer-use-android/    ← SKILL.md (reglas para manejar el celular)
│   ├── computer-use-linux/      ← SKILL.md (reglas para manejar el escritorio)
│   ├── mcp-project/             ← SKILL.md
│   ├── meshy/                   ← SKILL.md (madre), hija.py, plantilla-hija.md, scripts/, referencia/
│   └── prosa/                   ← SKILL.md, prose_check.py (medidor único de densidad de prosa)
├── tests/                       ← test_*.py (unittest discover -s tests); el CI corre en Linux/macOS/Windows
└── guides/
    ├── secrets.md               ← credenciales: llavero del SO, mcp-secrets.py, mcp-launch.py
    ├── cursor.md                ← MCP global en Cursor (~/.cursor/mcp.json)
    ├── codex.md                 ← MCP por proyecto en Codex CLI (<repo>/.codex/config.toml)
    ├── mcp-focusyn.md           ← vault vía gateway (MCP remoto http)
    ├── mcp-cloudflare.md        ← API de Cloudflare: oficial remoto, token de solo lectura
    ├── mcp-computer-use-android.md ← el celular real por ADB: instalar, permisos, Wi-Fi, fallas
    ├── mcp-computer-use-linux.md ← control del escritorio real: instalar, permisos, fallas
    ├── mcp-blender.md · mcp-codex.md · mcp-databases.md · mcp-figma.md · mcp-gcloud.md
    └── mcp-gh.md · mcp-lottie-creator.md · mcp-meshy.md · mcp-modal.md · mcp-pixelorama.md
        mcp-redis.md · mcp-ssh.md · mcp-webprobe.md
```

## MCPs activos

Completar con los MCPs propios. Ejemplo de estructura:

| Nombre              | Tipo          | Proyecto / BD              |
|---------------------|---------------|----------------------------|
| `gcloud-proyecto-a` | Python custom | mi-proyecto-gcp            |
| `gcloud-proyecto-b` | Python custom | mi-otro-proyecto-gcp       |
| `postgres-bd-1`     | Python custom | DB: mi_base_de_datos       |
| `postgres-bd-2`     | Python custom | DB: mi_otra_base           |
| `ssh-servidor-01`   | Python custom | 192.168.1.100              |
| `focusyn`               | HTTP remoto   | Vault vía gateway (reads + writes auditados) |
| `cloudflare-*`          | HTTP remoto (oficial) | API de Cloudflare (DNS, analítica, SSL, WAF…) con token de solo lectura en el llavero |
| `lottiefiles-creator`   | npm oficial   | Creator + `~/.claude/mcp-servers/lottie/` |
| `gh-*`                  | Python custom | GitHub CLI multi-account (token por org): despliegues/Actions/PRs (lectura) + merge/release (escritura gated) |
| `webprobe`              | Python custom | Diagnóstico de landings (Playwright): FPS/jank/INP/latencia de botón + entrance-check + cámara y micrófono por pestaña (falsos, reales, negados) en chromium/firefox/webkit/chrome |
| `codex`                 | Python custom | Modelos de ChatGPT vía Codex CLI (sesión de `codex login`): threads con memoria, review, agente read-only (escritura gated); los conectores de la cuenta de ChatGPT quedan disponibles y el sandbox no los limita |
| `computer-use-linux` | Binario de terceros (Rust, fijado en 0.7.73) | **Escritorio real** en GNOME/Wayland: leer ventanas y botones por accesibilidad, clic, teclado, mover ventanas, capturas. Actúa con el usuario del equipo y no limita apps: delante va un filtro propio (`server.py`) que tapa la línea de comandos de las terminales y bloquea `list_apps`, `run_batch`, `run_shell` y el REPL. El filtro reemplaza por `[oculto:tipo#n]` lo que parece credencial en títulos y textos (el valor solo vuelve con `reveal`, que pregunta siempre), no captura una ventana cuyo título traía una, y aplica **perfiles de uso**: leer una ventana nombrada no pregunta; operar una app pide una sola aprobación por sesión (`profile` con esas apps, o `escritorio`); terminales, el editor del agente y las apps de claves no se operan nunca, y toda acción lleva `window_id`. Los permisos van a mano en cada proyecto: un `allow` con comodín y `ask` para `profile` (la guía trae el bloque). El script solo lo agrega con `--only` explícito, y nunca a Codex. Reglas en la skill homónima; ver `guides/mcp-computer-use-linux.md` |
| `computer-use-android` | Python custom | **Celular Android real** por ADB (envuelve `adb`; probado con 34.0.5 contra un Samsung A03, Android 13, Chrome 159). `prepare` deja la pantalla siempre encendida y conecta por USB o **Wi-Fi** (`adb tcpip` + `connect`); `release` devuelve cada ajuste a su valor previo. Depura el **Chrome del celular por DevTools**: `web_open`, `web_console`, `web_perf`, `web_fps` (desliza con el dedo real), `web_screenshot`, `web_tap`, `web_type` (Unicode). Pantalla nativa: `ui_tree`, `tap`, `swipe`, `key`. `reverse` deja el dev server de la PC como `http://localhost:PUERTO` en el celular. Los puentes mueren con cada reinicio de `adbd` y el server los rehace al empezar cada llamada. Bloquea apps de claves y billeteras (`blocked_packages` suma las propias), tapa campos de contraseña y lo que parece credencial; `shell` va apagada salvo `allow_shell`. **Perfiles de uso** (`desarrollo` → `navegador` → `telefono`): el primero no pregunta nada y cubre páginas locales o de `trusted_hosts` en pestañas propias; subir es una sola aprobación por sesión con la tool `profile`. **Credenciales**: lo que parece una sale como `[oculto:tipo#n]` y solo vuelve con `reveal` (a un archivo 0600 por defecto, o al chat); `profile`, `reveal`, `web_eval_external`, `grant` y `shell` preguntan siempre, con cualquier perfil y en cualquier modo de permisos. El script solo lo agrega con `--only` explícito, y nunca a Codex. Reglas en la skill homónima; ver `guides/mcp-computer-use-android.md` |

El servidor gcloud está en: `~/.claude/mcp-servers/gcloud/server.py`  
El servidor postgres está en: `~/.claude/mcp-servers/postgres/server.py`  
El servidor SSH está en: `~/.claude/mcp-servers/ssh/server.py`  
El servidor gh está en: `~/.claude/mcp-servers/gh/server.py` (instalar con `servers/gh/install.sh`). Multi-account por **token por instancia** (`GH_TOKEN`): `gh` es stateless, sin deriva de cuenta. Una instancia por org; cada llamada recibe `repo` (`owner/repo`). Mutaciones (`pr merge`, `release create`, `workflow run`...) bloqueadas salvo `allow_write: true`. Ver `guides/mcp-gh.md`.  
Lottie: `~/.claude/mcp-servers/lottie/node_modules/@lottiefiles/creator-mcp/dist/index.mjs` (instalar con `servers/lottie/install.sh`).  
El servidor webprobe está en: `~/.claude/mcp-servers/webprobe/server.py` (instalar con `servers/webprobe/install.sh`; agrega `playwright` 1.65.2 al venv + `playwright install chromium firefox webkit`; el motor `chrome` es el Google Chrome del sistema). Una sola instancia genérica; el agente pasa la URL en `goto`. Ver `guides/mcp-webprobe.md`.  
El servidor codex está en: `~/.claude/mcp-servers/codex/server.py` (instalar con `servers/codex/install.sh`). Sin credenciales: usa la sesión de ChatGPT de `~/.codex/auth.json`. `models` lee el catálogo del plan en vivo; `workspace-write` solo con `allow_write: true`. Ver `guides/mcp-codex.md`.  
Ambas instancias gcloud usan el mismo binario con distintos `--project` y `--account`.  
Ambas instancias postgres usan el mismo binario con distintos `--db`.  
En **Cursor**, Lottie suele ir en `~/.cursor/mcp.json` (global). Ver `guides/mcp-lottie-creator.md` y `guides/cursor.md`.

## Quirk importante: VSCode Extension

La extensión VSCode de Claude Code **ignora** `~/.claude/mcp.json` y `~/.claude/settings.json`.
Los MCPs se deben registrar directamente en `~/.claude.json` bajo `projects["/ruta/proyecto"]["mcpServers"]`.

Usar `tools/add-mcp-to-project.py` para registrar los MCPs en un proyecto nuevo.

## Vault (focusyn)

El vault se lee y se escribe con el MCP remoto `focusyn` (gateway con audit trail, GraphRAG y
commit+push): `get_context` antes de crear o buscar notas, `find_notes`/`search_notes` para
encontrar, `write_note`/`edit_note`/`append_note` para escribir y `add_attachment` para binarios.
Detalle de las tools y del registro: `guides/mcp-focusyn.md`.

### Estructura del vault

```
~/ObsidianVault/         ← contenedor (no es repo Git)
├── wiki/               ← repo vault-wiki: conocimiento acumulativo
│   ├── CONTEXT.md      ← convenciones globales (leer con get_context)
│   ├── templates/      ← plantillas transversales (ADR, documentación)
│   ├── index.md        ← catálogo maestro por categoría
│   ├── log.md          ← registro append-only de ingestas y queries
│   ├── schema.md       ← convenciones, plantilla de página y protocolos
│   ├── conceptos/
│   ├── herramientas/
│   ├── personas/
│   ├── patrones/
│   └── attachments/    ← imágenes y PDFs (![[filename]])
├── claude-memory/      ← symlinks a memorias de proyecto (no editar)
└── <org>/              ← una carpeta (repo) por organización
    ├── CONTEXT.md      ← portal de la org (get_context org="<org>")
    └── ecosistema/     ← infra propia de la org
```

## Wiki de Conocimiento

La carpeta `wiki/` es un cerebro externo acumulativo — crece con cada fuente procesada y mejora con el tiempo.

### Cuándo hacer ingest

- Al recibir un artículo, paper, video, imagen o URL relevante
- Al descubrir un patrón de arquitectura o técnica no trivial
- Al resolver un problema que otros podrían volver a enfrentar

### Cuándo NO ingestar

- Info específica de un proyecto → `<org>/proyectos/<nombre>/` en el vault
- Decisiones de negocio → `ecosistema/` en el vault
- Estado efímero de la conversación → `claude-memory/` (automático)

### Protocolo ingest

1. Leer/ver la fuente completa antes de ingestar
2. Identificar páginas wiki afectadas (mínimo 3, máximo 15)
3. Actualizar cada página: agregar/refinar secciones + cross-refs bidireccionales
4. Si el concepto no existe → crear página con la plantilla de `wiki/schema.md`
5. Registrar en `wiki/log.md` antes de cerrar la sesión
6. Si hay categoría nueva → actualizar `wiki/index.md`

### Protocolo imágenes y attachments

1. Llamar `add_attachment(source_path, filename)` para copiar al vault
2. Leer la imagen con el tool `Read` para extraer su contenido
3. Referenciar en la nota con `![[filename.png]]`

### Protocolo lint (al detectar >30 días sin lint en `wiki/log.md`)

1. Páginas huérfanas (sin incoming links)
2. Contradicciones entre páginas relacionadas
3. Claims sin fuente en frontmatter `sources`
4. Reportar hallazgos al usuario — no corregir automáticamente

## Convenciones

- Los servidores MCP custom van en `~/.claude/mcp-servers/<nombre>/server.py`
- El venv para los MCP Python es `~/Mrgenkko Skills/.venv`
- Las service account keys van en `~/keys/<proyecto>/` (nunca en el repo)
- La configuración de los MCPs va en `config/mcps.json` (gitignoreado); las **credenciales**, en el llavero del sistema, referenciadas como `keyring:<id>` (ver `guides/secrets.md`). Nunca un valor en el JSON ni en `~/.claude.json`
