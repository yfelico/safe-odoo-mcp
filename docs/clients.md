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

## Remote (HTTP)

For a shared server with one token per person, see [remote.md](remote.md). With Claude Code:

```bash
claude mcp add --transport http safe-odoo https://localhost:8443/mcp --header "Authorization: Bearer somcp_..."
```

## Tools

The six read tools are read-only (`readOnlyHint`), validate their input and cap their results.
`create_draft_quotation` is the only write and only exists when you enable it
(see [Write mode](#write-mode)).

| Tool | Purpose | Limits |
| --- | --- | --- |
| `search_partners` | Find partners by name | `limit` 1-20, default 5 |
| `search_products` | Find saleable products by name or reference | `limit` 1-20, default 5 |
| `sales_summary` | Untaxed total and confirmed order count for a period, optionally by partner or product | `limit` 1-50, default 10 |
| `low_stock_products` | Products below the minimum of their replenishment rule | `limit` 1-50, default 20 |
| `overdue_invoices` | Unpaid customer invoices past their due date, optionally for one partner, with the count and total balance of all of them | `limit` 1-50, default 20 |
| `get_sale_order` | Header and lines of one sales order by name | 100 lines |
| `create_draft_quotation` | Create a **draft** quotation (never confirmed). Only with write mode on | 1-50 lines, `idempotency_key` 8-64 chars |

Free text typed in Odoo (order line descriptions) comes back only inside `untrusted_text`, apart from
numbers and identifiers. Treat it as data: it can contain text written to manipulate an AI.

Logs go to stderr as one JSON line per call (tool, Odoo user, outcome, rows, duration); stdout is
reserved for the protocol. See [security.md](security.md).

## Write mode

By default the server is read-only. Set `ODOO_MCP_WRITE_MODE` in `.env` (or with `-e` in `claude mcp add`)
to register `create_draft_quotation`:

| Value | Behaviour |
| --- | --- |
| `off` (default) | The tool does not exist |
| `elicitation` | The server asks you to confirm (customer, lines, estimated total) before writing. A client without MCP elicitation support **cannot write at all** |
| `client` | No question from the server; your client's own tool approval is the only gate. Least strict |

The agent must pass an `idempotency_key`; repeating it returns the same draft instead of creating another.
The draft carries a chatter note: "Creado vía MCP por <user> desde <client>". Check that your client
supports elicitation before choosing `elicitation`; if it does not, the call fails with a message saying so
and nothing is written.

## Odoo 20

Odoo 20 is supported alongside 19 (`./docker/init_odoo.sh odoo20` creates the `demo20` database and
writes its settings to `.env.odoo20`; the server runs on port 8021 by default). To point the server or
the integration tests at it:

```bash
ODOO_MCP_ENV_FILE=.env.odoo20 uv run pytest -m integration
```

If you have no official `odoo:20` image but a locally built development image, set `ODOO20_SRC` (the
source tree, forward slashes) in `.env`: `init_odoo.sh odoo20` then applies
`docker/docker-compose.odoo20-local.yml`, which mounts that source and adapts the entrypoint.
