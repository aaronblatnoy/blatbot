# Connection registry

Each bot keeps its own list of the MCP servers it can reach, in its own instance folder,
instead of borrowing them from one harness's config file. Code: `inkbox_claude/gate/registry.py`.

## Where connections live

`<CONNECTIONS_HOME>` (default `<INKBOX_CLAUDE_HOME>/connections`; Blatbot `~/blatbot/connections`,
Gondroid `~/gondroid/connections`):

| File | Holds |
|---|---|
| `servers.json` | one definition per hand-set server: `transport` (stdio, http, sse), `command`/`args`/`env` or `url`/`headers`, `title`, `logo`, and per-harness hints (`claude_code.keys`, `claude_code.extra`). No secret values. |
| `secrets.json` | the values the definitions reference as `{"secret": "<server>.<field>.<key>"}`. Mode 0600; never logged or printed. |
| `connections.json` | connections added from the console or a chat (`gate/connections.py`), unchanged. |

An env value whose name looks like a credential, every header value, token-like arguments and URLs
with a query string or a password are stored as references. Paths, ports, regions and plain URLs
stay in `servers.json`, so the file reads as a description of the bot's connections.

Patient-data servers (AdvancedMD, Availity, the ODC Google Workspace) are never imported and
never loaded, even if written into `servers.json` by hand.

## How a harness reads it

A harness adapter turns the registry into what that harness launches. `ADAPTERS["claude_code"]`
gives Claude Code's `mcpServers` shape; the gate's executor passes it to the Claude Agent SDK with
`strict_mcp_config`, so Claude Code loads nothing else. The Jev agent's ToolBox reads the same
shape. A new harness adds an adapter; the registry does not change.

`registry.harness_config("claude_code")` is the one entry point (`executor._USER_MCP_SERVERS`,
`jevagent.mcp_config_from_claude_json`, `connections.existing_servers` all go through it).

## Switch and fallback

* No `servers.json`: the bot runs from `~/.claude.json` exactly as before.
* `servers.json` present: the registry is the source.
* `CONNECTION_REGISTRY=claude_json` in the bot's env file: back to `~/.claude.json` (one line,
  then restart). A damaged `servers.json` also falls back, with a warning in the log.

## Commands (run in the bot's own environment)

```
inkbox-claude connections list              # every server, its scopes and where it is defined
inkbox-claude connections import [NAME ...] # copy from ~/.claude.json; --replace to refresh
inkbox-claude connections check [--live]    # old config vs registry; --live starts each scoped server both ways
```

Blatbot: `cd ~/blatbot/app && set -a && . ../.env && set +a && .venv/bin/inkbox-claude connections check`.
Gondroid: the same with `HOME=~/gondroid/home INSTANCE_PROFILE=~/blatbot/app/deploy/instances/gondroid.yaml`.

Adding a server by hand now ends with `inkbox-claude connections import <name>` and a restart:
a server only in `~/.claude.json` does not reach a bot that has a registry.
