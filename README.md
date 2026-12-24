# Mrgenkko Skills

Repositorio de herramientas, guías y servidores MCP para Claude Code, orientado a mejorar la experiencia de trabajo en la extensión VSCode.

Incluye servidores MCP para conectar Claude a bases de datos PostgreSQL, proyectos de Google Cloud, servidores SSH, el vault vía focusyn, Cloudflare, LottieFiles Creator y Blender, junto con scripts y guías para registrarlos en cada proyecto de trabajo.

**Cuándo ejecutar `add-mcp-to-project.py`:**  
Una vez por proyecto de VSCode que quieras que tenga acceso a los MCPs. No hace falta repetirlo a menos que cambies credenciales (usa `--update`) o agregues un proyecto nuevo. Los proyectos que no lo tengan registrado simplemente no verán los MCPs.

## Estructura

```
Mrgenkko Skills/
├── CLAUDE.example.md            ← plantilla de contexto para Claude (tu CLAUDE.md va en .gitignore)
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

---

## Configuración inicial (una sola vez)

**1. Crear el entorno Python:**

```bash
cd ~/Mrgenkko\ Skills
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

**2. Configurar los MCPs y sus claves:**

```bash
cp config/mcps.example.json config/mcps.json
# Editar mcps.json con tus proyectos y BDs. Los campos secretos van como
# "password": "keyring:<mcp>/password" — el valor NO va en el archivo:
.venv/bin/python tools/mcp-secrets.py set postgres-mi-bd/password   # lo pide sin mostrarlo
.venv/bin/python tools/mcp-secrets.py check                         # ¿están todas?
```

Las claves viven en el llavero del sistema (GNOME Keyring / Administrador de credenciales) y
nunca se escriben en `~/.claude.json` ni en ningún config: ver [guides/secrets.md](guides/secrets.md).
Un `mcps.json` viejo con claves en texto plano se pasa con `mcp-secrets.py migrate`.

**3. Copiar contexto de Claude:**

```bash
cp CLAUDE.example.md CLAUDE.md
# Editar CLAUDE.md con tus MCPs activos
```

---

## Agregar MCPs a un proyecto nuevo

**Por qué hace falta este paso:**  
La extensión VSCode de Claude Code no lee `~/.claude/settings.json` ni `~/.claude/mcp.json` — esos archivos los usa el CLI de línea de comandos, no la extensión. La extensión guarda su configuración en `~/.claude.json` (archivo en tu home directory, fuera de cualquier proyecto), donde cada proyecto tiene su propia entrada con los MCPs que puede usar. Sin registrar el proyecto ahí, Claude no ve ningún MCP aunque estén instalados.

`add-mcp-to-project.py` automatiza ese registro: lee `mcps.json`, construye la configuración de cada servidor y la escribe en `~/.claude.json` para el proyecto que le indiques.

```bash
# Ver todos los proyectos registrados y qué MCPs tienen
python3 ~/Mrgenkko\ Skills/tools/add-mcp-to-project.py

# Registrar todos los MCPs en un proyecto nuevo
python3 ~/Mrgenkko\ Skills/tools/add-mcp-to-project.py /ruta/absoluta/al/proyecto

# Actualizar entradas ya existentes (cuando cambian argumentos)
python3 ~/Mrgenkko\ Skills/tools/add-mcp-to-project.py /ruta/absoluta/al/proyecto --update

# Re-registrar en TODOS los proyectos donde ya están (Claude + Codex); --dry-run primero
python3 ~/Mrgenkko\ Skills/tools/add-mcp-to-project.py --sweep --dry-run
```

Rotar una clave **no** requiere re-registrar: `mcp-secrets.py set <id>` y reconectar el MCP.

Por defecto no sobreescribe entradas existentes; usa `--update` para forzarlo.  
Después de ejecutarlo, **reiniciar Claude Code en VSCode** para que carguen los nuevos MCPs.

### Windows

`add-mcp-to-project.py` corre igual en Windows. El venv se crea con el layout nativo:

```powershell
cd "$env:USERPROFILE\Mrgenkko Skills"
py -3 -m venv .venv
.venv\Scripts\pip install -r requirements.txt
py -3 tools\add-mcp-to-project.py C:\ruta\al\proyecto
```

El script detecta la plataforma y registra `.venv\Scripts\python.exe` en vez de
`.venv/bin/python`, arma las rutas con el separador nativo y lee/escribe
`~/.claude.json` forzando UTF-8 (sin eso, Windows lo abre con la codepage ANSI y
corrompe las rutas de proyecto con acentos al reescribirlo).

Los `server.py` de `servers/` todavía no están validados en Windows: varios
asumen rutas y binarios POSIX. Lo que está cubierto es el **registro**.

### Tests

Sin `mcps.json` ni llavero real (los tests inyectan uno en memoria):

```bash
.venv/bin/python -m unittest discover -s tests -p "test_*.py" -v
```

Con un `python3` sin las dependencias de los servers (psycopg2, redis, paramiko), los tests de
`test_servers_env.py` se saltean; el resto es stdlib puro.

CI los corre en Linux, Windows y macOS sobre Python 3.11 y 3.13
(`.github/workflows/tests.yml`).

**Sobre el `env` de cada MCP:** el cliente spawnea los servidores con
`{...whitelist_heredada, ...env_declarado}` — o sea, `PATH`, `HOME`/`SystemRoot`
y compañía ya llegan solos, y lo que este script declare **gana** sobre lo
heredado. Por eso el `env` se deja mínimo: solo overrides deliberados
(`GH_TOKEN`, `CLOUDSDK_CONFIG`, `GIO_MODULE_DIR`). Volcar `os.environ` ahí
persistiría el entorno entero —secretos incluidos— en texto plano en
`~/.claude.json`, pisaría esos overrides y congelaría un snapshot del entorno del
momento del registro. Hay un test que lo impide.

---

## Skills

Viven en `.claude/skills/` de este repo y se usan **desde cualquier proyecto con un enlace simbólico**, sin copiarlas: hay un solo repo que mantener y el cambio llega a todos los proyectos enlazados al instante.

```bash
mkdir -p /ruta/al/proyecto/.claude/skills
ln -s "$HOME/Mrgenkko Skills/.claude/skills/codex-imagegen" /ruta/al/proyecto/.claude/skills/codex-imagegen
```

Claude Code descubre la skill a través del enlace (verificado). El enlace apunta a una ruta absoluta de esta máquina: si el `.claude/` del proyecto no está en su `.gitignore`, no lo commitees.

| Skill | Qué hace |
|---|---|
| `/codex-imagegen` | Genera o edita imágenes con el `image_gen` integrado de Codex CLI, con la sesión de ChatGPT del usuario. Claude escribe el prompt, llega crudo a `image_gen` y la imagen sale con su `.prompt.txt`. Script: `.claude/skills/codex-imagegen/codex-imagegen.py` |
| `/codex-chat` | Conversa con los modelos de ChatGPT (Luna, Terra, Astra según el plan) y delega en el agente de Codex vía el MCP `codex`: threads con memoria, schema JSON, búsqueda web, review y un agente que lee —y con permiso edita— un repo. Guía: `guides/mcp-codex.md` |
| `/computer-use-android` | Reglas y flujo para manejar el celular real con el MCP `computer-use-android`: `prepare` siempre primero (pantalla despierta, USB o Wi-Fi), probar páginas en el Chrome del celular, qué no se mira (chats, notificaciones, claves) y qué no se acepta (PIN, diálogos de permisos) |
| `/computer-use-linux` | Reglas y flujo para manejar el escritorio real con el MCP `computer-use-linux`: qué ventanas no se miran (secretos), qué diálogos no se pulsan (permisos) y cómo escribir tildes con el teclado `latam` |
| `/prosa` | Mide y gatea la densidad de prosa del código (LAIT-DEC-445: techo 25 %, objetivo 15 %), con dos varas opcionales y `--solo-prosa` para verificar podas. Un solo medidor para Python, TS/JS, Go, C/C++, shell, CMake, Dockerfile y HTML, configurado por el `.prose-check.toml` de cada repo. Script: `.claude/skills/prosa/prose_check.py` |
| `/blender` | Skill **madre** para Blender 5.2: las cuatro formas de trabajar (consola con `blender -b`, MCP sin Blender abierto, MCP con Blender sin ventana, MCP con ventana), los límites del MCP oficial (corta a los 300 s, el render ignora la ruta), reglas duras y las trampas de la API verificadas en 5.2.5. Trae `scripts/salud.py` (inventario, mallas, pesos y escalas de un `.blend`, con `--estricto` como gate) y `scripts/control.py` (imagen de control con cámara, luz y mundo propios, en CPU). Cada proyecto la extiende con una **hija** `blender-<pieza>` (convenciones de escena, render, rutas, cadena). Guía: `guides/mcp-blender.md` |
| `/meshy` | Skill **madre** para Meshy (MCP `meshy`): qué herramienta para qué y cuánto cuesta, del diseño en 2D al 3D, descarga, y retoque del `.glb` aquí sin gastar créditos (`scripts/inspecciona.py`, `mapa.py`, `glb.py`). Cada proyecto la extiende con una **hija** `meshy-<pieza>` propia (estilo, presupuesto, rutas, cadena), que se crea y se revisa con `hija.py`. Guía: `guides/mcp-meshy.md` |
| `/mcp-project` | Agrega, actualiza o elimina MCPs por proyecto en Claude Code y Codex |

---

## Servidores MCP incluidos

### gcloud (`servers/gcloud/server.py`)

Servidor Python para controlar proyectos GCP via `gcloud` CLI.  
Una instancia por proyecto GCP, mismo binario con distintos argumentos.

| Tool               | Descripción                              |
|--------------------|------------------------------------------|
| `gcloud`           | Ejecuta cualquier comando gcloud CLI     |
| `cloud_run_status` | Estado de servicios Cloud Run            |
| `gcloud_logs`      | Logs de un servicio Cloud Run            |
| `secret_list`      | Lista secrets de Secret Manager          |
| `secret_get`       | Obtiene el valor de un secret            |
| `shell`            | Ejecuta un comando shell en el workdir   |

### postgres (`servers/postgres/server.py`)

Servidor Python custom para PostgreSQL. Soporta lectura y escritura.  
Una instancia por base de datos, mismo binario con distintos `--db`.

| Tool       | Descripción                                       |
|------------|---------------------------------------------------|
| `query`    | Ejecuta cualquier SQL (SELECT/INSERT/UPDATE/DELETE/DDL) |
| `tables`   | Lista tablas del schema público con tamaño        |
| `describe` | Describe columnas de una tabla                    |

### ssh (`servers/ssh/server.py`)

Servidor Python para controlar servidores Ubuntu/Linux privados vía SSH.  
Una instancia por servidor, mismo binario con distintos `--host` y `--user`.  
Autenticación por clave privada (`--key-file`) o contraseña (`--password`).

| Tool         | Descripción                                      |
|--------------|--------------------------------------------------|
| `shell`      | Ejecuta un comando bash en el servidor remoto    |
| `read_file`  | Lee el contenido de un archivo remoto (SFTP)     |
| `write_file` | Escribe contenido a un archivo remoto (SFTP)     |
| `list_dir`   | Lista el contenido de un directorio remoto       |

### focusyn (MCP remoto Streamable HTTP — `/mcp` in-process del gateway)

MCP remoto **HTTP** del gateway `focusyn` (endpoint `/mcp`). **Reemplazo completo** del
MCP `obsidian` raw: reads y writes del vault pasan por el gateway (audit trail + GraphRAG).
Registrado como MCP **global** (user-scope, `mcpServers` top-level de `~/.claude.json`) con
header `X-Agent-Key`. Reemplaza al wrapper stdio legacy (retirado jun-2026).
Ver `guides/mcp-focusyn.md`.

| Tool             | Descripción                                                      |
|------------------|------------------------------------------------------------------|
| `get_context`    | CONTEXT.md del vault + global de `wiki` — llamar siempre primero  |
| `read_note`      | Lee un doc + entidades GraphRAG + documentos relacionados         |
| `list_notes`     | Lista docs indexados de un vault (índice Postgres)               |
| `map_vault`      | Árbol del vault por nivel (progressive disclosure); sin args = los 3 vaults |
| `find_notes`     | Encontrar docs rápido (lista rankeada, retrieval-only, sin LLM, p95<2s) |
| `search_notes`   | Preguntar: búsqueda semántica GraphRAG con respuesta sintetizada (más lento) |
| `write_note`     | Crea o reemplaza un doc (propose+apply, audit, commit+push)       |
| `append_note`    | Agrega contenido al final (lee + reescribe completo)             |
| `delete_note`    | Elimina un doc (requiere `id` en frontmatter + indexado)          |
| `add_attachment` | Sube un binario al NAS vía gateway y retorna `markdown_ref` (proxy estable) |
| `delete_attachment` | Borra un binario suelto del NAS por `file_id` (idempotente; cascade de un doc = `delete_note`) |

### cloudflare (oficial remoto — `https://mcp.cloudflare.com/mcp`)

El MCP de Cloudflare para toda su API (DNS, analítica GraphQL, SSL, WAF, Workers…) en *Code Mode*:
`search` y `execute`, más `dns_records`, `workers_diagram`, `d1_studio`, `docs` y `whoami`. No hay server propio: `add-mcp-to-project.py` lo registra
como `http` con un helper que lee el token del llavero y manda `Authorization: Bearer …`.
`execute` acepta cualquier método, así que el token es **de solo lectura**: ese es el gate.
Una instancia por cuenta (`cloudflare-<cuenta>`). Ver `guides/mcp-cloudflare.md`.

### lottiefiles-creator (npm oficial)

Paquete `@lottiefiles/creator-mcp` instalado en `~/.claude/mcp-servers/lottie/`. Bridge con [creator.lottiefiles.com](https://creator.lottiefiles.com) (WebSocket + stdio). No va en `mcps.json` ni en `add-mcp-to-project.py`.

| Contexto | Configuración |
|----------|----------------|
| **Cursor** (todos los workspaces) | `~/.cursor/mcp.json` → ver `guides/cursor.md` y `guides/mcp-lottie-creator.md` |
| **Claude Code VSCode** | `~/.claude.json` por proyecto → `servers/lottie/run.sh` |

Instalación: `bash servers/lottie/install.sh`

### blender (Blender Lab oficial)

MCP oficial de Blender Lab para conectar un cliente MCP con una sesión local de Blender.
Usa un add-on dentro de Blender y un servidor MCP local que se comunica por `stdio` hacia el cliente y por TCP hacia Blender.

Ejecuta Python con todo `bpy`, resume un `.blend`, mira la escena y consulta la documentación de la API sin red. Funciona con Blender abierto, con Blender sin ventana (`--background --command blender_mcp`) y sin Blender abierto (tools `*_for_cli`). Sin telemetría ni costos.

**No es `uvx blender-mcp`**: ese nombre en PyPI es otro proyecto (`mcp-for-blender`), con telemetría y generación de pago, que no funciona sin ventana.

No va en `mcps.json` ni en `add-mcp-to-project.py`: se registra a mano en `~/.claude.json`, con `BLENDER_MCP_HOST`, `BLENDER_MCP_PORT` y `BLENDER_PATH`.

Instalación: `bash servers/blender/install.sh --addon` (commit fijado y dependencias con hash) · Guía: `guides/mcp-blender.md`

### codex (`servers/codex/server.py`)

Los modelos de ChatGPT desde Claude, con la sesión de `codex login` (sin `OPENAI_API_KEY` ni
credenciales en `mcps.json`). Envuelve `codex exec`: `ask` abre un thread, `reply` lo
continúa con `exec resume` y `fork` lo bifurca. Sin `cwd` es chat puro; con `cwd`, el agente
de Codex lee y corre comandos ahí. Escribir en el cwd (`workspace-write`) requiere
`allow_write: true`, y entonces el server verifica con `git status` lo que cambió de verdad.
`models` lee el catálogo del plan en vivo. Default `gpt-6-luna` en `low`.
Codex también tiene los conectores de la cuenta de ChatGPT (focusyn, con lectura y escritura del
vault). El sandbox no los limita.

Instalación: `bash servers/codex/install.sh` · Skill: `/codex-chat` · Guía: `guides/mcp-codex.md`

### computer-use-android (`servers/computer-use-android/server.py`)

El celular Android real por ADB. Reemplaza el ritual de cada sesión (`adb devices`, `tcpip`, `connect`, `reverse`, `forward` a DevTools, tocar la pantalla para que no se apague) por `prepare` al empezar y `release` al terminar. Conecta por USB o Wi-Fi, deja el dev server de la PC como `http://localhost:PUERTO` en el celular y depura el Chrome del aparato por DevTools: consola, métricas de carga, FPS con deslizamiento real, capturas e interacción. También maneja la pantalla nativa por accesibilidad. Es tu teléfono personal: bloquea las apps de claves, tapa lo que parece una credencial y solo se agrega con `--only`, nunca a Codex. Trabaja por perfiles de uso: en `desarrollo` (páginas locales o de confianza en pestañas propias) no pregunta nada; otros sitios y la pantalla nativa piden una sola aprobación por sesión. Lo que parece una credencial sale tapado y solo vuelve con `reveal`, que pregunta siempre.

Instalación: `bash servers/computer-use-android/install.sh` · Skill: `/computer-use-android` · Guía: `guides/mcp-computer-use-android.md`

### computer-use-linux

Control del escritorio real (GNOME/Wayland): ventanas, botones, mouse y teclado del equipo donde corre. Es un binario de terceros con versión y sha256 fijados. Actúa con tu usuario y no limita qué apps toca, así que el script solo lo agrega si se lo nombra con `--only`, y nunca a Codex. Delante va un filtro propio que tapa lo que parece una credencial (la línea de comandos de las terminales, títulos y textos con tokens), bloquea las tools que saltean el control y aplica perfiles de uso: leer no pregunta, y operar una app pide una sola aprobación por sesión. Terminales, el editor donde corre el agente y las apps de claves no se operan nunca. Las credenciales tapadas solo vuelven con `reveal`, que pregunta siempre.

Instalación: `bash servers/computer-use-linux/install.sh --setup` y cerrar sesión · Skill: `/computer-use-linux` · Guía: `guides/mcp-computer-use-linux.md`

---

## Archivos MCP en el sistema

Los servidores MCP viven en `~/.claude/mcp-servers/` (fuera de este repositorio).  
La configuración por proyecto se guarda en `~/.claude.json` (también fuera del repo).

```
~/                              ← home directory
├── .cursor/mcp.json            ← MCPs globales de Cursor IDE (gcloud, postgres, lottie, blender, …)
├── .claude.json                ← config global de Claude Code (VSCode): MCPs por proyecto
└── .claude/
    └── mcp-servers/
        ├── gcloud/server.py    ← servidor gcloud activo
        ├── postgres/server.py  ← servidor postgres activo
        ├── ssh/server.py        ← servidor SSH activo
        ├── codex/server.py      ← modelos de ChatGPT vía Codex CLI
        ├── lottie/             ← npm: @lottiefiles/creator-mcp (node_modules/…/dist/index.mjs)
        └── blender/            ← MCP oficial de Blender Lab: src/ (commit fijado) y venv/bin/blender-mcp
```
