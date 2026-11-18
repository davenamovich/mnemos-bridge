# Mnemos Bridge

A token-gated HTTP face on Dave's Mnemos memory store, so every agent
in the stack — Muse, the Agent37 (Hermes) workforce, and later a
member's own agent — reads and writes **one shared memory** instead of
each keeping (or losing) its own. Built at Dave's order, 2026-11-18:
"ship Mnemos with the stack and connect Muse and Agent37 via bridge."

Mnemos itself (github.com/Riley-Coyote/mnemos-mcp, Apache-2.0) is a
local stdio MCP server; this bridge is the network door in front of
it. Design notes live at the top of `bridge.py`.

## Endpoints

- `GET /health` — unauthenticated; reports only whether the bridge is
  configured and the store file exists. No memory content, ever.
- `POST /mcp` — MCP JSON-RPC (streamable-HTTP style, stateless).
  Requires `Authorization: Bearer <MNEMOS_BRIDGE_TOKEN>`.

## Scopes

One store: agent identity is fixed to the household store
(`mnemos-agent`). Callers segment memory with headers:

- `X-Mnemos-Person` — whose memory. Dave is `user`. Workforce jobs
  done for Dave write `user`; jobs done for a member write
  `member-<member id>`, so member memories never mix into Dave's.
- `X-Mnemos-Project` — context (`global` default; e.g. `whoparmy`).

Defaults when headers are absent: person `user`, project `global`.

## Client wiring

**Any MCP client** that supports streamable HTTP:

```json
{
  "mcpServers": {
    "mnemos": {
      "url": "https://<bridge-host>/mcp",
      "headers": {
        "Authorization": "Bearer <token>",
        "X-Mnemos-Person": "user",
        "X-Mnemos-Project": "global"
      }
    }
  }
}
```

**Agent37 / Hermes**: add the same remote MCP server to the
instance's MCP config. (Mnemos also ships a first-party
`mnemos hermes install` for a *local* per-instance store — that is
NOT this bridge; the bridge is what makes the memory shared.)

**The token** lives in the Railway service variables
(`MNEMOS_BRIDGE_TOKEN` on the mnemos-bridge service) — copy it from
the Railway dashboard when wiring a new client. Never commit it,
never put it in a chat message.

## Running locally

```bash
MNEMOS_BRIDGE_TOKEN=<32+ chars> \
MNEMOS_BIN=~/workspace/tools/mnemos-mcp/.venv/bin/mnemos \
MNEMOS_DB_PATH=~/.mnemos/mnemos-agent.db \
python3 bridge.py   # :8377
```

## Deploy (Railway)

Service `mnemos-bridge` in the ralph-bot project, built from this
repo's Dockerfile, with a volume mounted at `/data` (the store lives
at `/data/mnemos-agent.db` — without the volume the memory would
reset on every redeploy) and `MNEMOS_BRIDGE_TOKEN` set as a service
variable.
