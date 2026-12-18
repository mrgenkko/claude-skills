---
name: codex-chat
description: Conversa con los modelos de ChatGPT (familia GPT-6: 6.3 y 6.2 Astra, 6.2 y 6.1 Sol, 6.1 Terra, Luna y anteriores; y las 5.6) y delega en el agente de Codex a través del MCP `codex`, con la sesión de ChatGPT del usuario. Conversaciones con memoria (thread_id), salida JSON con schema, búsqueda web, imágenes adjuntas, code review y un agente que lee —y con permiso edita— un repo. Úsala cuando el usuario pida "preguntale a GPT/ChatGPT/Codex", una segunda opinión de otro modelo, probar o comparar modelos de OpenAI (es el camino por defecto, no la API key), un review de Codex, o delegar en Codex una investigación acotada. Uso: /codex-chat <pedido> [--model slug] [--effort nivel] [--cwd ruta]
argument-hint: <pedido> [--model slug] [--effort nivel] [--cwd ruta]
allowed-tools: mcp__codex__ask, mcp__codex__reply, mcp__codex__fork, mcp__codex__review, mcp__codex__models, mcp__codex__threads, mcp__codex__forget, mcp__codex__status, Read, Bash
---

# codex-chat · Los modelos de ChatGPT desde Claude

El MCP `codex` envuelve `codex exec` con la sesión de ChatGPT que el usuario ya tiene iniciada (sin `OPENAI_API_KEY`). Cada conversación es un **thread** de Codex: `ask` lo abre, `reply` lo continúa y Codex recuerda todo lo anterior.

**Server:** `~/.claude/mcp-servers/codex/server.py` (fuente: `servers/codex/`). Guía completa: `guides/mcp-codex.md`.

Si las tools `mcp__codex__*` no aparecen, el MCP no está registrado en este proyecto: `/mcp-project add <proyecto> codex` y recargar VSCode.

## Cuándo sí

- **Segunda opinión:** un diseño, un diagnóstico o un texto que conviene contrastar con otro modelo antes de decidir.
- **Comparar modelos:** la misma pregunta a dos modelos, en paralelo.
- **Review de código:** `review` sobre los cambios sin commitear, contra una rama o de un commit.
- **Investigación en un repo, delegada:** `ask` con `cwd` y Codex lee y corre comandos ahí, en solo lectura.
- **Búsqueda web con otro buscador:** `search: true`.
- **Consultar el vault desde otro modelo:** Codex usa el conector focusyn de la cuenta («buscá con find_notes…»). Para que llame las tools con criterio, un modelo de trabajo (`gpt-6.2-sol`), no Luna.
- **Probar un modelo de OpenAI:** el plan es pago; antes de gastar una API key, se prueba acá (ver «Probar modelos»).

## Cuándo no

- Lo que podés resolver vos directamente: cada turno gasta la cuota del plan de ChatGPT del usuario.
- **Secretos:** nunca mandes claves, tokens, `.env` ni datos personales en el prompt. Tampoco apuntes `cwd` a un directorio con credenciales.
- Como fuente de verdad: lo que diga GPT es una opinión más. Verificala antes de actuar.

## Flujo

1. **Elegí el modelo.** `models` lista los habilitados *ahora* en el plan (cambia al renovar o cancelar). El default de la instancia es `gpt-6-luna`/`low`: pasá `model` según la tabla de abajo.
2. **Escribí el prompt completo.** Codex **no ve** esta conversación ni el proyecto. Pasale el texto, el fragmento de código o el error; en modo agente, las rutas. Decí qué formato querés de vuelta.
3. **Preguntá** con `ask`. Para preguntas independientes, lanzá varios `ask` en el **mismo mensaje**: el server los corre en paralelo.
4. **Seguí la charla** con `reply` y el `thread_id` del pie de la respuesta. Hereda modelo, esfuerzo, sandbox y cwd.
5. **Reportá atribuyendo:** «GPT-6 Luna opina que…». Si lo contrastás con tu propia opinión, decí en qué coinciden y en qué no.

## Modos

| Modo | Cómo | Qué ve Codex |
|---|---|---|
| chat | `ask` sin `cwd` | nada: un directorio vacío. Es el modelo pelado |
| agente | `ask` con `cwd` | ese directorio: lee archivos y corre comandos |
| agente que edita | además `sandbox: "workspace-write"` | puede escribir en el cwd. **Bloqueado** salvo que la instancia tenga `allow_write` |

**Conectores, en todos los modos.** Codex tiene los conectores de la cuenta de ChatGPT del usuario, entre ellos **focusyn**: puede buscar y leer el vault (`find_notes`, `read_note`, `map_vault`…) y también **escribir y borrar** (`write_note`, `edit_note`, `delete_note`, `push_vault`…). El sandbox no limita los conectores. Por eso:

- si la tarea no tiene que tocar el vault, decilo en el prompt («solo lectura: no escribas, edites, muevas ni borres notas»);
- después de cada turno revisá las `acciones` del pie: cada llamada aparece como `mcp: codex_apps.focusyn.<tool>`. Si hay una escritura que nadie pidió, avisale al usuario;
- para escribir en el vault desde Claude seguí usando tu propio MCP `focusyn`, no se lo delegues a Codex;
- **`apps: false`** deja a Codex como base, sin ningún conector (ni focusyn ni otros). Usalo cuando el pedido no necesite el vault, o cuando el usuario no quiera que Codex lo toque. El thread lo hereda; con `apps: true` en un `reply` se vuelven a cargar.

## Modelos y esfuerzo (plan pago desde el 2026-10-25)

`models` es la fuente de verdad. Lo que listaba el 2026-12-18, y para qué:

| Modelo | Contexto | Para |
|---|---:|---|
| `gpt-6.2-sol` | 500k | **el de trabajo**: agente, tools, código, reviews. Primera opción por defecto; el catálogo lo da como el de uso diario |
| `gpt-6.3-astra` | 272k | lo más difícil: diseño, diagnóstico profundo, la segunda opinión que importa. El más capaz del catálogo |
| `gpt-6.1-terra` | 500k | entender imágenes (capturas, mockups, diagramas) y uso de computadora |
| `gpt-6.2-astra` · `gpt-6-astra` | 272k | Astra anteriores: comparar contra 6.3 |
| `gpt-6.1-sol` · `gpt-6-sol` | 500k · 272k | Sol anteriores: comparar contra 6.2 |
| `gpt-6-luna` | 272k | chat rápido y barato (3–6 s). **No para agente**: en el plan free contestaba «no puedo leer» sin intentarlo en ~1 de cada 3 turnos |
| `gpt-5.6-luna` | 272k | generación vieja |

Con `all: true` aparecen ocultos `gpt-reserve`, `gpt-5.6-sol`, `gpt-5.6-terra` (la única que editó en todas las pruebas del plan free) y `codex-auto-review`, que es interno de Codex.

- Los modelos 6.1 en adelante todavía **no tienen comportamiento observado acá**: anotá lo que veas (si edita, si alucina acciones, tiempos) y actualizá esta tabla.
- **`effort`**: subilo para razonamiento difícil; Sol, Astra y Terra llegan hasta `ultra` (6.3 Astra suma `persistent`), Luna hasta `max`.
- Podés cambiar `model` en un `reply`: otro modelo sigue la misma charla. Sirve para que Astra critique lo que respondió Sol.

## Probar modelos

Para evaluar un modelo de OpenAI (calidad de una respuesta, extracción, un prompt) el camino es este MCP, con la sesión paga, no `OPENAI_API_KEY`:

- la misma tarea a varios modelos, en **un solo mensaje** con varios `ask` (corren en paralelo), con `apps: false` y `schema` para que la salida sea comparable;
- fijá `effort` explícito en cada brazo: el default cambia por modelo;
- el pie trae tiempo y tokens por brazo; la cuota es la del plan, así que una tanda grande se parte.

Lo que no cubre: medir latencia de API, volumen sostenido o un pipeline en producción. Para eso sigue haciendo falta la API key, con aval de gasto.

## Leer la respuesta

Después del `---` viene el pie: `thread_id`, modelo y esfuerzo, sandbox, tiempo, tokens y, en modo agente, `acciones` (los comandos que corrió de verdad).

- **No le creas al texto, creele al pie.** Si dice que leyó un archivo y no hay `acciones`, no lo leyó.
- Con `workspace-write`, `cambios (git status)` lo calcula el server, no el modelo: es lo que cambió de verdad. Antes de reportar un cambio, miralo con `git diff` o `Read`.
- `tokens: in` **suma todos los requests del turno**: cada herramienta que usa el agente vuelve a mandar el contexto entero.

## Salida estructurada

Con `schema` (un JSON Schema con `additionalProperties: false` y todos los campos en `required`), la respuesta llega como JSON que lo cumple. Sirve para extraer, clasificar o puntuar sin tener que parsear prosa.

## Problemas

| Síntoma | Qué hacer |
|---|---|
| `not supported when using Codex with a ChatGPT account` | el modelo no está en el plan: `models` y elegí otro |
| `usage limit` | se agotó la cuota: avisá al usuario, no reintentes en bucle |
| la sesión venció | el usuario corre `codex login` (es interactivo: no lo hagas vos) |
| «no puedo leer» en modo agente | reintentá con `gpt-6.2-sol` o con más esfuerzo |
| `Bloqueado: workspace-write` | el usuario decide si habilita `allow_write` en `mcps.json` |
| `no conozco el thread` | `threads` lista los abiertos desde el MCP |
| `[timeout]` | `timeout` más alto (máx. 3600 s) o partí la tarea |

`forget` borra un thread para siempre (índice y registro de Codex). Usalo solo si el usuario lo pide.
