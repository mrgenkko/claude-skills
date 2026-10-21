# MCP Codex — los modelos de ChatGPT desde Claude Code

Servidor: `~/.claude/mcp-servers/codex/server.py` (fuente en `deployed/codex/`).
Versión 0.1.0. Depende solo de `mcp>=1.0`, en el venv de este repo. Skill: `/codex-chat`.

Envuelve `codex exec` con la sesión de ChatGPT de `~/.codex/auth.json`: sin
`OPENAI_API_KEY` y sin credenciales en `secrets.json`. Es el hermano de texto de
`/codex-imagegen`, pero como MCP, porque una conversación necesita estado entre
llamadas y un script suelto no lo tiene.

## Por qué no `codex mcp-server`

Las versiones viejas de Codex traían un `codex mcp-server` con las tools `codex` y
`codex-reply`. **codex-cli 0.162 ya no lo trae**: solo queda `app-server`, que es
experimental y habla otro protocolo. Envolver `exec` nos da además lo que aquel no
tenía: gate de escritura, índice de threads, verificación de cambios por git y
`models` en vivo.

## Instalar y registrar

```bash
bash scripts/install-codex-mcp.sh          # copia el server y verifica binario + sesión
/mcp-project add <proyecto> codex          # o add-mcp-to-project.py <ruta> --only codex
```

Entrada en `secrets.json`:

```json
{
  "name": "codex",
  "type": "codex",
  "codex_bin": "",
  "model": "gpt-6-luna",
  "effort": "low",
  "allow_write": false,
  "apps": true,
  "timeout_ms": 1800000
}
```

| Campo | Default | Para qué |
|---|---|---|
| `codex_bin` | vacío | vacío = `$CODEX_BIN` › `codex` en el `PATH` › el de la extensión ChatGPT de VSCode más nueva |
| `model` / `effort` | `gpt-6-luna` / `low` | defaults de `ask`. Cada llamada puede pasar otros |
| `allow_write` | `false` | habilita `sandbox: "workspace-write"` (el agente edita el cwd) |
| `apps` | `true` | conectores de la cuenta de ChatGPT (focusyn…). `false` = la instancia arranca sin ninguno; cada llamada lo puede cambiar con `apps` |
| `state_dir` | `~/.local/state/codex-mcp` | índice de threads y el directorio vacío del modo chat |
| `turn_timeout` | 600 | segundos por turno si la llamada no pasa `timeout` |
| `timeout_ms` | — | timeout del **cliente** MCP. Tiene que ser mayor que el del turno, para que gane el `[timeout]` del server y no un corte seco |

## Tools

| Tool | Qué hace |
|---|---|
| `ask` | abre un thread: `prompt`, y opcionales `model`, `effort`, `cwd`, `sandbox`, `schema`, `images`, `search`, `apps`, `timeout` |
| `reply` | continúa un thread con `exec resume`. Hereda modelo, esfuerzo, sandbox y cwd; se puede cambiar el modelo a mitad de la charla |
| `fork` | bifurca un thread (mismo historial, id nuevo); el original no cambia |
| `review` | `codex exec review`: `--uncommitted` por defecto, o `base` / `commit`. Siempre read-only |
| `models` | el catálogo **del plan actual** (`codex debug models`), con niveles de esfuerzo y contexto |
| `threads` | las conversaciones abiertas desde el MCP |
| `forget` | `codex delete --force` + lo saca del índice. Irreversible |
| `status` | binario, versión, sesión, defaults y gate |

La respuesta es el último mensaje del agente. Debajo de un `---` va el pie con `thread_id`,
modelo y esfuerzo, sandbox, tiempo, tokens, `acciones` (comandos, ediciones, búsquedas),
los mensajes intermedios y, con `workspace-write`, los `cambios (git status)`.

## Cómo corre cada turno

```
codex exec [resume <id> | fork <id> | review …] --json --ignore-user-config
  --skip-git-repo-check -m <modelo> -c model_reasoning_effort=<e>
  -c sandbox_mode="<sandbox>" -c web_search="live|disabled" [--disable apps] [-C <cwd>]
  [--output-schema <tmp>] - [-i <img>…]
```

- **El prompt va por stdin (`-`) y las imágenes al final.** `-i <FILE>...` es variádico y se comería un prompt posicional como si fuera otra imagen.
- **`--ignore-user-config`:** no arranca los MCPs ni la memoria del `~/.codex/config.toml` del usuario en cada turno (focusyn tarda en conectar). Como tampoco lee su `model`, el modelo y el esfuerzo van siempre explícitos.
- **Async:** el server usa `asyncio.create_subprocess_exec`, así que varios `ask` en paralelo no se bloquean entre sí ni bloquean el canal JSON-RPC. Hay un lock por thread: dos `reply` al mismo thread se serializan.

## Cosas que costó descubrir (codex-cli 0.162)

- **`resume` no acepta `-C`: corre en el cwd del proceso.** Por eso el server guarda el cwd de cada thread y lanza el `resume` desde ahí. Si el thread lo abrió otro cliente (la extensión de VSCode), el cwd sale del `session_meta`, la primera línea del registro `~/.codex/sessions/AAAA/MM/DD/rollout-*-<id>.jsonl`.
- **`exec` ignora `-c approval_policy`:** el `turn_context` del registro dice `never` aunque se pase otro valor. Un pedido de escalada se niega solo y el turno no se cuelga.
- **El catálogo depende del plan.** Con el plan free, `gpt-6-astra` no figura en `debug models` y la API responde `400 … not supported when using Codex with a ChatGPT account`. Por eso `models` lee el catálogo en vivo y no hay una lista fija en el código. ⚠️ `/codex-imagegen` usa `gpt-6-astra` por defecto: con el plan free hay que pasarle `--model`.
- **`tokens: in` suma todos los requests del turno.** ~10,5 k es un solo request (el prompt de sistema de Codex ronda los 10 k). 21 k son dos: el agente usó una herramienta. Sirve para diagnosticar: un turno de agente con ~10 k de entrada **no tocó** el repo, diga lo que diga.
- **`gpt-6-luna` en modo agente es poco fiable.** Lee «sandbox read-only» como «no puedo leer» y contesta sin intentarlo. El server le antepone al primer turno un preámbulo que aclara el cwd y que read-only impide escribir, no leer. Con el preámbulo mejora, pero todavía falla en ~1 de cada 3 turnos. En `workspace-write` llegó a decir «corregí» sin editar nada. `gpt-5.6-terra` editó bien en todas las pruebas.
- **Por eso el server no le cree al modelo:** con `workspace-write` toma `git status --porcelain -z` y el `stat` (tamaño + mtime) de cada archivo listado antes y después del turno, y reporta la diferencia. El `stat` hace falta porque un archivo que ya estaba modificado y se vuelve a editar deja la misma entrada de status; `-z`, porque con `core.quotePath` git escapa las rutas con tildes («diseño.md» → `"dise\303\261o.md"`) y no se podrían abrir.
- **Timeout:** codex corre en su propia sesión y al vencer se mata el grupo entero. Matar solo a codex deja vivos los comandos del agente (un dev server, un build) con los pipes abiertos, y el turno no termina nunca.
- **`review` no acepta `--uncommitted` / `--base` / `--commit` junto con un `[PROMPT]`** (`error: the argument '--uncommitted' cannot be used with '[PROMPT]'`). Con instrucciones extra, el server escribe el objetivo dentro del prompt.
- **El índice (`threads.json`) lo comparten todas las instancias**, una por proyecto: se escribe bajo `flock` y con un temporal único.
- **`codex delete` pide confirmación** si no hay tty. Con `--force` y el UUID no la pide. Justo después de un turno puede fallar con `failed to delete session`, y por eso `forget` reintenta una vez a los 3 s.
- **Búsqueda web:** `-c web_search="live"`. Los flags viejos `web_search_request` / `web_search_cached` están deprecados.
- **Los conectores de la cuenta llegan igual.** focusyn está configurado como conector en la cuenta de ChatGPT, y Codex lo expone vía `codex_apps` (en el pie: `mcp: codex_apps.focusyn.find_notes`) **aunque se pase `--ignore-user-config`**. La entrada `[mcp_servers."focusyn"]` del `config.toml` local no hace falta: cargada desde Codex, su helper de headers sale con error incluso con DBus en el entorno.
- **Las tools de un conector se cargan bajo demanda.** Si se le pregunta al modelo qué tools de focusyn tiene *sin* que llame ninguna, contesta que ninguna. Para saber si un conector está disponible hay que pedirle una llamada real (`map_vault` es lectura e inofensiva).
- **`--disable apps` apaga todos los conectores; `apps.<x>.enabled_tools` no filtra.** Con `apps.focusyn.enabled_tools=["find_notes"]`, `map_vault` se pudo llamar igual. No hay forma verificada de dejar solo las tools de lectura.

## Seguridad

- **Sandbox:** `read-only` por defecto, `workspace-write` solo con `allow_write`, y `danger-full-access` no tiene opt-in. **El sandbox limita la shell y el disco local, no los conectores.**
- **Conectores encendidos a propósito (decisión del usuario, octubre de 2026).** Con focusyn, Codex tiene `write_note`, `edit_note`, `delete_note`, `move_note`, `push_vault` y el resto de las tools de escritura, sin pedir aprobación y en cualquier sandbox. Si una tarea no debe tocar el vault, el prompt tiene que decirlo, y después hay que revisar las `acciones` del pie: cada llamada a un conector aparece como `mcp: codex_apps.<conector>.<tool>`. Para dejar a Codex como base, sin ningún conector, se pasa `apps: false` en la llamada (el thread lo hereda) o `apps: false` en `secrets.json` para toda la instancia. Por dentro es `--disable apps`.
- En modo agente Codex **lee todo el cwd** y lo manda a OpenAI. No apuntes `cwd` a un directorio con credenciales: `scripts/` de este repo tiene `secrets.json` (aunque ya solo guarda referencias `keyring:`).
- La red del sandbox está apagada (`network_access: false`); la búsqueda web es una tool del modelo, no red del shell.
- Los registros de sesión quedan en `~/.codex/sessions/` y aparecen en el historial de la extensión de Codex. `forget` los borra.

## Problemas

| Síntoma | Causa / arreglo |
|---|---|
| no aparecen las tools `mcp__codex__*` | no está registrado en el proyecto, o falta recargar VSCode |
| `no encontré Codex` | extensión ChatGPT de VSCode o `npm i -g @openai/codex`; o `codex_bin` |
| `… not supported when using Codex with a ChatGPT account` | modelo fuera del plan: `models` |
| `usage limit` | cuota del plan agotada |
| `[timeout]` | subir `timeout` (máx. 3600) y `timeout_ms` del registro |
| `no conozco el thread` | no está en el índice ni en `~/.codex/sessions`: `threads` |
