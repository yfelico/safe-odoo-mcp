# Remote server (Streamable HTTP)

Runs the same tools over HTTP for several people, each with a token tied to their own Odoo API key
(so each person only sees what their Odoo user may see). The security model is in
[security.md](security.md#remote-transport).

## With Docker (Caddy + MCP server)

```bash
# 1. A master key for the token store. Keep it out of git and out of the data volume.
mkdir -p docker/secrets
uv run safe-odoo-mcp master-key | tr -d '\r\n' > docker/secrets/master.key
chmod 644 docker/secrets/master.key        # the container runs as a non-root user

# 2. Start the server and the TLS proxy (Odoo 19 must be running for the local demo).
docker compose --env-file .env -f docker/docker-compose.yml --profile odoo19 --profile remote up -d --build

# 3. Create one token per person. The Odoo key is typed hidden; the token is shown once.
docker compose --env-file .env -f docker/docker-compose.yml --profile remote run --rm mcp \
  token create --user alice --scopes read
docker compose --env-file .env -f docker/docker-compose.yml --profile remote run --rm mcp token list
docker compose --env-file .env -f docker/docker-compose.yml --profile remote run --rm mcp token revoke <id>
```

The endpoint is `https://localhost:8443/mcp` (`MCP_HTTPS_PORT` to change the port).

The variables below are read from `.env`, which every command above passes with `--env-file .env`;
without it Compose falls back to the defaults.

| Variable | Default | What it does |
| --- | --- | --- |
| `MCP_PUBLIC_HOST` | `localhost` | Host name clients use; also the only Host header accepted |
| `MCP_TLS` | `internal` | `internal` = Caddy's own CA (local tests). For a real domain use your email: Caddy gets a Let's Encrypt certificate |
| `MCP_HTTPS_PORT` | `8443` | Published HTTPS port |
| `MCP_ODOO_URL` | `http://odoo19:8069` | Odoo as seen from the container |
| `ODOO_MCP_WRITE_MODE` | `off` | `off`, `elicitation` or `client` (see [clients.md](clients.md)) |
| `MCP_ALLOWED_ORIGINS` | empty | Comma-separated browser origins allowed |
| `MCP_RATE_LIMIT_PER_MINUTE` | `60` | Requests per token per minute |

With `MCP_TLS=internal`, clients must trust Caddy's root certificate (inside the `caddy-data` volume:
`pki/authorities/local/root.crt`). Behind a real domain no extra step is needed.

## Without Docker

```bash
export ODOO_MCP_MASTER_KEY=$(uv run safe-odoo-mcp master-key)   # or ODOO_MCP_MASTER_KEY_FILE
uv run safe-odoo-mcp token create --user alice --scopes read,draft
uv run safe-odoo-mcp serve            # 127.0.0.1:8000, endpoint /mcp, health check /healthz
```

It listens on `127.0.0.1` by default. Do not expose it beyond localhost without TLS in front.

## Connecting a client

```bash
claude mcp add --transport http safe-odoo https://localhost:8443/mcp \
  --header "Authorization: Bearer somcp_..."
```

Any client that can send a static `Authorization` header works. Remote connectors that only support OAuth
(Claude Desktop and claude.ai "custom connectors") do not: that would need OAuth support, which is out of scope.

## Operations

- **Revoke** a token with `token revoke <id>`; it stops working on the next request. Revoke the Odoo key in Odoo too if it leaked.
- **Rotating the master key** is not automated: create the tokens again with a new key.
- **Backups**: the `mcp-data` volume holds the store; it is useless without the master key.
- **Logs** (stderr, one JSON line per call) carry `token_id`, never tokens or Odoo keys.
