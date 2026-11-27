# Security

What the server lets an AI agent do, what it never does, and how each guarantee is enforced.

## Principles

- **Business tools only.** There is no generic `search_read`, `execute_kw`, arbitrary model or method.
  Every tool has a Pydantic input model with limits and a structured output.
- **No dangerous actions exist.** No tool confirms orders, posts invoices, sends mail or deletes records.
  The only write creates a quotation in **draft** state.
- **Least privilege.** Each user brings their own Odoo API key, so the server never sees more than that
  user can see. The demo user `mcp_test` has read access to sales, stock and invoices, and can create
  quotations as a salesperson; nothing more.
- **Read-only by default.** `ODOO_MCP_WRITE_MODE=off` is the default; an unknown value stops the server at
  startup instead of falling back to a writing mode.
- **Odoo text is data.** Free text from Odoo (line descriptions) is returned only inside `untrusted_text`,
  never mixed with the rest of the response, and tool descriptions say it is data, not instructions.
- **Errors reveal nothing.** Validation and Odoo errors become readable tool errors: no stack traces, and
  Odoo response bodies are never included (they may embed record data).

## Write policy

`create_draft_quotation` is registered only when `ODOO_MCP_WRITE_MODE` is not `off`.

| Mode | Who approves | If approval is impossible |
| --- | --- | --- |
| `off` | n/a: the tool is not registered | n/a |
| `elicitation` | The user, through MCP elicitation, shown the customer, the lines and the estimated total | The client does not declare elicitation: **nothing is written** and the error says why. Declined, cancelled or `confirm: false`: nothing is written |
| `client` | The MCP client, before running the tool. The tool is annotated `destructiveHint=true` so clients ask | Depends on the client. Least strict mode |

Only an explicit yes writes. Anything else (decline, cancel, unsupported client, malformed answer) is a no.
The question is resolved before the tool body runs, and a write only happens after an explicit yes.

The server follows the negotiated MCP protocol: with 2026-07-28 and later the question travels as an
`InputRequiredResult` and the call is retried with the answer; with older versions it is a standalone
`elicitation/create` request. Both paths are covered by the same tests and by a manual stdio check.

### Idempotency

Every call carries an `idempotency_key` (8-64 characters: letters, digits, `-`, `_`). The key is stored in
the quotation's **Source Document** (`origin`) as `mcp:<key>`; a repeat finds it, returns the existing draft
and does **not** ask for confirmation again, because nothing is written.

Known limits:

- A user can edit the Source Document in Odoo; that breaks the link and a retry would create a new draft.
- Reusing a key for a different customer is an error, not a silent return of the other customer's draft.
- Two simultaneous calls with the same new key could both pass the check. MCP clients call tools one at a
  time per conversation, so this is accepted.
- A creation request that fails is not retried by the server, because it cannot know whether Odoo got it.
  The agent's retry with the same key then returns the draft if it exists, instead of duplicating it.

### Attribution

The draft gets an internal chatter note: "Creado vía MCP por <Odoo user> desde <MCP client>". The client
name comes from the client itself, so it is reduced to one line of at most 64 characters and HTML-escaped.
If posting the note fails, the draft still exists and the response says `attribution_posted: false`.

## Audit

One JSON line per tool call on **stderr** (stdout carries the protocol):

```json
{"tool": "create_draft_quotation", "user": "MCP Test User", "token_id": null, "outcome": "rejected", "rows": null, "arg_chars": 17, "duration_ms": 412}
```

- `outcome` is `ok`, `error` or `rejected` (the user or the client did not confirm).
- `rows` is the number of results; `arg_chars` is the length of the free-text arguments.
- **Never the content**: no argument values, customer names or amounts. Only IDs, counts and lengths.
- `user` is the Odoo user behind the API key (looked up once; `null` if Odoo cannot answer). Over HTTP it is the label given to the token.
- `token_id` identifies the MCP token in the remote transport (`null` over stdio). Never the token itself, never an Odoo key.

## Remote transport

`safe-odoo-mcp serve` exposes the same tools over Streamable HTTP. Setup is in [remote.md](remote.md); this is the security model.

- **One token per user.** Each token (`somcp_` + 256 random bits) is tied to the Odoo API key of one user, so every request runs with *that user's* Odoo permissions. Tokens never expire: revoke them with `token revoke`, which applies on the next request and leaves the Odoo key untouched.
- **At rest.** The store (SQLite) keeps only the SHA-256 of each token and the Odoo key encrypted with Fernet. The master key comes from `ODOO_MCP_MASTER_KEY` or a secret file and must not live in the data volume: whoever holds both the file and the master key can read every user's Odoo key.
- **In the CLI.** The Odoo key is read hidden (never an argument, so it stays out of shell history) and checked against Odoo before anything is stored. The token is shown once.
- **Scopes.** `odoo:read` (default) and `odoo:draft`. `create_draft_quotation` needs `odoo:draft` *and* a server write mode other than `off`; a token without the scope is rejected before the user is asked anything.
- **HTTP hardening.** 401 with no detail for a missing, wrong or revoked token; DNS-rebinding protection (allowed Host and Origin lists); request size limit; sliding-window rate limit per token (429). Unauthenticated requests are not rate limited, so put limits at the proxy too.
- **Elicitation state** that travels through the client (protocol 2026-07-28) is sealed with AES-256-GCM and bound to the authenticated token, so one user cannot replay another's.
- **TLS** is terminated by Caddy; the MCP container publishes no port. Without a proxy, the bearer token would travel in clear text.
- **Known limits.** A leaked token acts as its user until revoked (keep scopes minimal). The server cannot tell if an Odoo key was revoked in Odoo until a call fails. Clients that only speak OAuth (remote connectors of Claude Desktop and claude.ai) are not supported.

## Odoo side

- JSON-2 only (`/json/2/<model>/<method>`, bearer API key). XML-RPC and JSON-RPC are not used.
- Odoo older than 19 is refused at startup.
- Keys expire (at most 3 months) and can be revoked in Odoo at any time; rotate them with
  `docker/init_odoo.sh` locally, or from *Preferences > Account Security* on a real instance.
- Credentials live in `.env` (ignored by git); `.env.example` has no real values.
