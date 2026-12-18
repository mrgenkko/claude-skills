# Guía: MCP de Cloudflare (`cloudflare-*`)

## Qué es

El server **oficial y remoto** de Cloudflare: `https://mcp.cloudflare.com/mcp` (Streamable HTTP).
No hay `server.py` en este repo: acá solo se registra y se le pone la credencial.

Funciona en *Code Mode*: toda la API de Cloudflare (unos 2.600 endpoints, GraphQL Analytics
incluida) con pocas tools genéricas en vez de una por endpoint. Lo que expone de verdad
(`tools/list`, 2026-12-18), más de lo que dice su documentación:

| Tool | Qué hace |
|---|---|
| `search` | Busca en la spec OpenAPI. No llama a la API |
| `execute` | Corre JavaScript en un sandbox de Cloudflare con `cloudflare.request()`. Acepta `account_id`. Marcada *destructive*: el token es lo que la limita |
| `dns_records` | Lista los registros DNS de una zona, con filtro de correo (MX, SPF, DKIM, DMARC). Solo lectura |
| `workers_diagram` | Arquitectura de un Worker: bindings, rutas, dominios, triggers. Solo lectura |
| `d1_studio` | SQL de solo lectura contra una base D1 |
| `docs` | Busca en la documentación de Cloudflare |
| `whoami` | Con qué usuario o cuenta está conectado |
| `submit_feedback` | **Manda un reporte a Cloudflare.** Solo si el usuario lo pide |

Los servers por producto (`graphql.mcp.cloudflare.com`, `dns-analytics`, `observability`,
`radar`, `logs`, `bindings`…) están **deprecados**: Cloudflare pide usar el unificado. Con
`?codemode=false` en la URL expone una tool por endpoint, a costa de ~244.000 tokens.

## El gate es el token

`execute` acepta cualquier método HTTP y el server no tiene un modo de solo lectura. Lo único que
frena una escritura es el permiso del token. Por eso el token es **de solo lectura**: es el mismo
rol que `allow_write` en gh o modal, pero aplicado por Cloudflare.

Verificado el 2026-12-18: con un token de solo lectura, doce tipos de escritura (DNS, settings,
certificados, firewall, page rules, rulesets, workers routes, email routing, health checks, load
balancers, waiting rooms, logpush) sobre dos zonas devolvieron 403.

## Token

1. https://dash.cloudflare.com/profile/api-tokens → **Create token** → plantilla
   **Read All Resources**: lectura de cuenta, zonas y usuario.
2. **Sin filtro por IP.** Las llamadas salen de los servers de Cloudflare, no de esta máquina, y el
   MCP no admite tokens con *Client IP Address Filtering*.
3. Guardarlo en el llavero, desde una terminal (pide el valor sin mostrarlo):

   ```bash
   .venv/bin/python tools/mcp-secrets.py set cloudflare-<cuenta>/api_token
   ```

   Rotar es repetir el `set`: no hace falta volver a registrar.

**El MCP exige `user:read` o `account:read` al conectar.** Un token con permisos solo de zona sirve
contra la API REST, pero el MCP lo rechaza con 403 `insufficient_scope`. Los permisos que lo
destraban son *User Details Read* o *Account Settings Read*; la plantilla de arriba trae los dos.

El llavero guarda **solo** el token. El esquema `Bearer ` lo agrega el lanzador
(`secret_refs.PREFIJO_HEADER`).

## Registro

```json
{
  "name": "cloudflare-melquiades",
  "type": "cloudflare",
  "api_token": "keyring:cloudflare-melquiades/api_token"
}
```

```bash
.venv/bin/python tools/add-mcp-to-project.py "/ruta/al/proyecto" --only cloudflare-melquiades
# o: /mcp-project add <proyecto> cloudflare-melquiades   (--both para Codex también)
```

Lo que queda escrito:

- `~/.claude.json`: `{"type": "http", "url": ".../mcp", "headersHelper": "<helper>"}`. Ningún valor.
- `~/.claude/mcp-servers/_launch/headers-cloudflare-melquiades`: corre
  `mcp-launch.py headers 'Authorization=Bearer keyring:cloudflare-melquiades/api_token'` e imprime
  el header en cada conexión.

Variantes de la entrada:

| Campo | Efecto |
|---|---|
| `api_token` en texto plano | Error al registrar: el token va al llavero (`mcp-secrets.py migrate` o `set`) |
| sin `api_token` | Sin header: queda para OAuth, que se autoriza con `/mcp` en una sesión interactiva |
| `url` | Otra URL (por defecto `https://mcp.cloudflare.com/mcp`) |
| `timeout_ms` | Tope por llamada del lado del cliente |

Multi-cuenta: una instancia por cuenta (`cloudflare-<cuenta>`), cada una con su token.

## Smoke test

```bash
# El helper resuelve el header (imprime solo los nombres, nunca el valor):
~/.claude/mcp-servers/_launch/headers-cloudflare-melquiades | .venv/bin/python -c 'import json,sys; print(list(json.load(sys.stdin)))'
# → ['Authorization']
```

Después, en una sesión nueva: `/mcp` debe mostrarlo conectado y `whoami` debe responder
`{"id": "user:…", "email": …}`. Un `execute` que intente escribir tiene que volver con 403 y el
permiso que faltaría (`DNS Write`…): si no, el token no es de solo lectura.

## Plan Free: qué da la analítica

| Dataset GraphQL | Ventana |
|---|---|
| `httpRequestsAdaptiveGroups` | 30 días; muestreado en rangos largos; sin ASN ni referer |
| `httpRequests1hGroups` | 3 días |
| `httpRequests1dGroups` | 1 año; totales exactos |
| `firewallEventsAdaptiveGroups` | No disponible: los eventos de seguridad solo se ven en el panel |

## Troubleshooting

| Síntoma | Causa |
|---|---|
| 403 `insufficient_scope` al conectar | Al token le falta `user:read` / `account:read` (ver arriba) |
| 403 Error 1010 `browser_signature_banned` probando a mano | Cloudflare bloquea el User-Agent por defecto de `urllib`/`curl` de scripts: poner uno propio. Claude Code no tiene el problema |
| El MCP no conecta y el helper sale con 1 | Llavero bloqueado o clave inexistente: ver `guides/secrets.md` |
| `whoami` no muestra cuenta | Token sin permisos de cuenta |
