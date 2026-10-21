# Mrgenkko Skills

Repositorio de herramientas, guías y servidores MCP para Claude Code, orientado a mejorar la experiencia de trabajo en la extensión VSCode.

Incluye servidores MCP para conectar Claude a bases de datos PostgreSQL, proyectos de Google Cloud, servidores SSH, vaults de Obsidian, LottieFiles Creator y Blender, junto con scripts y guías para registrarlos en cada proyecto de trabajo.

**Cuándo ejecutar `add-mcp-to-project.py`:**  
Una vez por proyecto de VSCode que quieras que tenga acceso a los MCPs. No hace falta repetirlo a menos que cambies credenciales (usa `--update`) o agregues un proyecto nuevo. Los proyectos que no lo tengan registrado simplemente no verán los MCPs.

## Estructura

```
Mrgenkko Skills/
├── CLAUDE.example.md            ← plantilla de contexto para Claude (tu CLAUDE.md va en .gitignore)
├── README.md
├── requirements.txt             ← dependencias Python de los MCPs
├── .gitignore
├── .claude/skills/              ← skills de Claude Code (se enlazan a cada proyecto, ver «Skills»)
├── scripts/
│   ├── add-mcp-to-project.py   ← registra MCPs en un proyecto nuevo (--sweep: re-registra todos)
│   ├── mcp-secrets.py          ← claves de los MCP en el llavero del SO (set/check/migrate)
│   ├── mcp-launch.py           ← lanzador: lee las claves del llavero al arrancar cada MCP
│   ├── secret_refs.py          ← referencias keyring:<id> (compartido)
│   ├── codex-imagegen.py       ← genera/edita imágenes con el image_gen de Codex (skill /codex-imagegen)
│   ├── install-codex-mcp.sh    ← copia el MCP codex y verifica binario + sesión de ChatGPT
│   ├── prose_check.py          ← medidor único de densidad de prosa del ecosistema (skill /prosa)
│   ├── test_prose_check.py     ← su validación: fixtures, oráculos, mutantes y repos git temporales
│   ├── install-lottie-mcp.sh   ← instala @lottiefiles/creator-mcp en ~/.claude/mcp-servers/lottie
│   ├── run-lottie-mcp.sh       ← arranque Lottie para Claude Code (stdio)
│   ├── secrets.json            ← configuración de los MCPs; las claves solo como keyring:<id> (gitignoreado)
│   └── secrets.example.json    ← plantilla de secrets
├── guides/
│   ├── secrets.md              ← credenciales de los MCP en el llavero del SO
│   ├── cursor.md               ← MCP en Cursor IDE (~/.cursor/mcp.json, global)
│   ├── mcp-databases.md        ← cómo crear MCPs de bases de datos
│   ├── mcp-blender.md          ← Blender Lab oficial (add-on + servidor MCP)
│   ├── mcp-codex.md            ← modelos de ChatGPT y agente de Codex vía `codex exec` (skill /codex-chat)
│   ├── mcp-gcloud.md           ← cómo crear MCPs para Google Cloud
│   ├── mcp-lottie-creator.md   ← LottieFiles Creator (npm + browser bridge)
│   ├── mcp-obsidian.md         ← MCP vault Obsidian raw (legacy/fallback)
│   ├── focusyn.md     ← MCP vault Obsidian vía gateway a2a (reads + writes)
│   └── mcp-ssh.md              ← cómo crear MCPs para servidores SSH
├── examples/
│   ├── mcp-database/server.py      ← MCP mínimo para PostgreSQL
│   ├── mcp-gcloud/server.py        ← MCP mínimo para gcloud CLI
│   ├── mcp-ssh/server.py           ← MCP mínimo para SSH
│   ├── mcp-obsidian/server.py      ← MCP mínimo para vault de Obsidian (raw)
│   ├── focusyn/server.py  ← MCP cliente del gateway a2a (reads + writes)
│   └── mcp-webprobe/server.py      ← MCP mínimo de diagnóstico de landings (interacción + web vitals)
└── deployed/
    ├── gcloud/server.py        ← servidor gcloud (multi-proyecto)
    ├── postgres/server.py      ← servidor postgres (read + write)
    ├── ssh/server.py           ← servidor SSH (shell + SFTP)
    ├── obsidian/server.py      ← servidor Obsidian raw (legacy/fallback)
    ├── focusyn/server.py  ← servidor Obsidian vía gateway a2a (reads + writes auditados)
    ├── webprobe/server.py      ← diagnóstico de landings (Playwright): feel/perf + interacción
    └── codex/server.py         ← modelos de ChatGPT vía Codex CLI: conversaciones, review, agente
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
cp scripts/secrets.example.json scripts/secrets.json
# Editar secrets.json con tus proyectos y BDs. Los campos secretos van como
# "password": "keyring:<mcp>/password" — el valor NO va en el archivo:
.venv/bin/python scripts/mcp-secrets.py set postgres-mi-bd/password   # lo pide sin mostrarlo
.venv/bin/python scripts/mcp-secrets.py check                         # ¿están todas?
```

Las claves viven en el llavero del sistema (GNOME Keyring / Administrador de credenciales) y
nunca se escriben en `~/.claude.json` ni en ningún config: ver [guides/secrets.md](guides/secrets.md).
Un `secrets.json` viejo con claves en texto plano se pasa con `mcp-secrets.py migrate`.

**3. Copiar contexto de Claude:**

```bash
cp CLAUDE.example.md CLAUDE.md
# Editar CLAUDE.md con tus MCPs activos
```

---

## Agregar MCPs a un proyecto nuevo

**Por qué hace falta este paso:**  
La extensión VSCode de Claude Code no lee `~/.claude/settings.json` ni `~/.claude/mcp.json` — esos archivos los usa el CLI de línea de comandos, no la extensión. La extensión guarda su configuración en `~/.claude.json` (archivo en tu home directory, fuera de cualquier proyecto), donde cada proyecto tiene su propia entrada con los MCPs que puede usar. Sin registrar el proyecto ahí, Claude no ve ningún MCP aunque estén instalados.

`add-mcp-to-project.py` automatiza ese registro: lee `secrets.json`, construye la configuración de cada servidor y la escribe en `~/.claude.json` para el proyecto que le indiques.

```bash
# Ver todos los proyectos registrados y qué MCPs tienen
python3 ~/Mrgenkko\ Skills/scripts/add-mcp-to-project.py

# Registrar todos los MCPs en un proyecto nuevo
python3 ~/Mrgenkko\ Skills/scripts/add-mcp-to-project.py /ruta/absoluta/al/proyecto

# Actualizar entradas ya existentes (cuando cambian argumentos)
python3 ~/Mrgenkko\ Skills/scripts/add-mcp-to-project.py /ruta/absoluta/al/proyecto --update

# Re-registrar en TODOS los proyectos donde ya están (Claude + Codex); --dry-run primero
python3 ~/Mrgenkko\ Skills/scripts/add-mcp-to-project.py --sweep --dry-run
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
py -3 scripts\add-mcp-to-project.py C:\ruta\al\proyecto
```

El script detecta la plataforma y registra `.venv\Scripts\python.exe` en vez de
`.venv/bin/python`, arma las rutas con el separador nativo y lee/escribe
`~/.claude.json` forzando UTF-8 (sin eso, Windows lo abre con la codepage ANSI y
corrompe las rutas de proyecto con acentos al reescribirlo).

Los `server.py` de `deployed/` todavía no están validados en Windows: varios
asumen rutas y binarios POSIX. Lo que está cubierto es el **registro**.

### Tests

Sin `secrets.json` ni llavero real (los tests inyectan uno en memoria):

```bash
.venv/bin/python -m unittest discover -s scripts -p "test_*.py" -v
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
| `/codex-imagegen` | Genera o edita imágenes con el `image_gen` integrado de Codex CLI, con la sesión de ChatGPT del usuario. Claude escribe el prompt, llega crudo a `image_gen` y la imagen sale con su `.prompt.txt`. Script: `scripts/codex-imagegen.py` |
| `/codex-chat` | Conversa con los modelos de ChatGPT (Luna, Terra, Astra según el plan) y delega en el agente de Codex vía el MCP `codex`: threads con memoria, schema JSON, búsqueda web, review y un agente que lee —y con permiso edita— un repo. Guía: `guides/mcp-codex.md` |
| `/prosa` | Mide y gatea la densidad de prosa del código (LAIT-DEC-445: techo 25 %, objetivo 15 %), con dos varas opcionales y `--solo-prosa` para verificar podas. Un solo medidor para Python, TS/JS, Go, C/C++, shell, CMake, Dockerfile y HTML, configurado por el `.prose-check.toml` de cada repo. Script: `scripts/prose_check.py` |
| `/mcp-project` | Agrega, actualiza o elimina MCPs por proyecto en Claude Code y Codex |
| `/nuevo-proyecto-obsidian` | Scaffold de un proyecto en el vault |
| `/link-memoria-obsidian` | Vincula la claude-memory de un proyecto con el vault |

---

## Servidores MCP incluidos

### gcloud (`deployed/gcloud/server.py`)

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

### postgres (`deployed/postgres/server.py`)

Servidor Python custom para PostgreSQL. Soporta lectura y escritura.  
Una instancia por base de datos, mismo binario con distintos `--db`.

| Tool       | Descripción                                       |
|------------|---------------------------------------------------|
| `query`    | Ejecuta cualquier SQL (SELECT/INSERT/UPDATE/DELETE/DDL) |
| `tables`   | Lista tablas del schema público con tamaño        |
| `describe` | Describe columnas de una tabla                    |

### ssh (`deployed/ssh/server.py`)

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

### obsidian (`deployed/obsidian/server.py`) — legacy/fallback

Servidor Python raw que lee y escribe notas directo al filesystem de un vault local
(`--vault-path`). Reemplazado por `focusyn` en los proyectos activos; se conserva
solo como fallback local. Tools: `read_note`, `write_note`, `append_note`, `edit_note`,
`search_notes` (grep), `list_notes`, `delete_note`, `add_attachment`.

### lottiefiles-creator (npm oficial)

Paquete `@lottiefiles/creator-mcp` instalado en `~/.claude/mcp-servers/lottie/`. Bridge con [creator.lottiefiles.com](https://creator.lottiefiles.com) (WebSocket + stdio). No va en `secrets.json` ni en `add-mcp-to-project.py`.

| Contexto | Configuración |
|----------|----------------|
| **Cursor** (todos los workspaces) | `~/.cursor/mcp.json` → ver `guides/cursor.md` y `guides/mcp-lottie-creator.md` |
| **Claude Code VSCode** | `~/.claude.json` por proyecto → `scripts/run-lottie-mcp.sh` |

Instalación: `bash scripts/install-lottie-mcp.sh`

### blender (Blender Lab oficial)

MCP oficial de Blender Lab para conectar un cliente MCP con una sesión local de Blender.
Usa un add-on dentro de Blender y un servidor MCP local que se comunica por `stdio` hacia el cliente y por TCP hacia Blender.

No va en `secrets.json` ni en `add-mcp-to-project.py`; se registra manualmente porque depende del artefacto oficial instalado (`.mcpb` o ejecutable local `blender-mcp`).

| Contexto | Configuración |
|----------|----------------|
| **Cursor** (todos los workspaces o por proyecto) | `~/.cursor/mcp.json` o importación del bundle oficial `.mcpb` |
| **Claude Code VSCode** | `~/.claude.json` por proyecto |
| **Blender** | add-on / extensión oficial de Blender Lab con host y puerto configurados |

Guía completa: `guides/mcp-blender.md`

### codex (`deployed/codex/server.py`)

Los modelos de ChatGPT desde Claude, con la sesión de `codex login` (sin `OPENAI_API_KEY` ni
credenciales en `secrets.json`). Envuelve `codex exec`: `ask` abre un thread, `reply` lo
continúa con `exec resume` y `fork` lo bifurca. Sin `cwd` es chat puro; con `cwd`, el agente
de Codex lee y corre comandos ahí. Escribir en el cwd (`workspace-write`) requiere
`allow_write: true`, y entonces el server verifica con `git status` lo que cambió de verdad.
`models` lee el catálogo del plan en vivo. Default `gpt-6-luna` en `low`.
Codex también tiene los conectores de la cuenta de ChatGPT (focusyn, con lectura y escritura del
vault). El sandbox no los limita.

Instalación: `bash scripts/install-codex-mcp.sh` · Skill: `/codex-chat` · Guía: `guides/mcp-codex.md`

---

## Archivos MCP en el sistema

Los servidores MCP viven en `~/.claude/mcp-servers/` (fuera de este repositorio).  
La configuración por proyecto se guarda en `~/.claude.json` (también fuera del repo).

```
~/                              ← home directory
├── .cursor/mcp.json            ← MCPs globales de Cursor IDE (gcloud, postgres, obsidian, lottie, blender, …)
├── .claude.json                ← config global de Claude Code (VSCode): MCPs por proyecto
└── .claude/
    └── mcp-servers/
        ├── gcloud/server.py    ← servidor gcloud activo
        ├── postgres/server.py  ← servidor postgres activo
        ├── ssh/server.py        ← servidor SSH activo
        ├── focusyn/server.py ← servidor Obsidian activo (vía gateway a2a, reads + writes)
        ├── obsidian/server.py   ← servidor Obsidian raw (legacy/fallback)
        ├── codex/server.py      ← modelos de ChatGPT vía Codex CLI
        ├── lottie/             ← npm: @lottiefiles/creator-mcp (node_modules/…/dist/index.mjs)
        └── blender/            ← instalación local del servidor MCP oficial (si usas stdio en vez de `.mcpb`)
```
