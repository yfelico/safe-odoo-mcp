# Connecting clients

The server speaks MCP over **stdio**. It reads its Odoo connection from environment variables or from a
`.env` file in its working directory (see `.env.example`). Each user uses **their own** Odoo API key, so
the server never sees more than that user can see in Odoo.

## 1. Prepare Odoo and the key

Local demo (Odoo 19 in Docker):

```bash
cp .env.example .env            # set POSTGRES_PASSWORD (and ODOO_PORT if 8069 is taken)
./docker/init_odoo.sh           # creates the demo database, user mcp_test and its API key in .env
uv sync
```

Against your own Odoo, create an API key in *Preferences > Account Security > New API Key* and set
`ODOO_URL`, `ODOO_DB` and `ODOO_API_KEY` in `.env`. Keys last at most 3 months; when the server answers
"The Odoo API key is invalid or has expired", create a new one and update `.env`.

The server refuses to start against Odoo versions older than 19.

## 2. Claude Code

```bash
claude mcp add safe-odoo -- uv --directory /absolute/path/to/safe-odoo-mcp run safe-odoo-mcp
```

On Windows use the project path with forward slashes, for example `C:/Develop/Personal/safe-odoo-mcp`.
`--directory` makes the server run from the project folder, so it finds `.env`. Check it with `claude mcp list`
or `/mcp` inside Claude Code, then ask: *"Search the partner Azure Interior"* or *"How much did we sell in 2026?"*.

To keep the key out of `.env`, pass it explicitly instead:

```bash
claude mcp add safe-odoo -e ODOO_URL=https://odoo.example.com -e ODOO_DB=prod -e ODOO_API_KEY=... \
  -- uv --directory /absolute/path/to/safe-odoo-mcp run safe-odoo-mcp
```

## 3. Claude Desktop

Add to `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "safe-odoo": {
      "command": "uv",
      "args": ["--directory", "/absolute/path/to/safe-odoo-mcp", "run", "safe-odoo-mcp"]
    }
  }
}
```

## Phase 1 tools

| Tool | Purpose |
| --- | --- |
| `search_partners` | Find partners by name (limit 1-20, default 5) |
| `sales_summary` | Untaxed total and confirmed order count for a period, optionally by partner or product |

Both are read-only. Logs go to stderr as one JSON line per call (tool, outcome, rows, duration); stdout is
reserved for the protocol.
