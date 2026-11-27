"""Command line: ``token`` administration, ``serve`` (HTTP) and the default stdio server."""

import argparse
import getpass
import hashlib
import logging
import sys
from collections.abc import Callable, Sequence

import httpx
import uvicorn

from safe_odoo_mcp.adapters.odoo_json2 import OdooJson2Gateway
from safe_odoo_mcp.auth.crypto import SecretBox, generate_master_key
from safe_odoo_mcp.auth.store import DRAFT, READ, TokenStore
from safe_odoo_mcp.config import Settings, load_master_key, split_list
from safe_odoo_mcp.domain.models import ERPError
from safe_odoo_mcp.http_app import HttpOptions, create_remote_app

SCOPE_NAMES = {"read": READ, "draft": DRAFT}
ID_COLUMN = 10


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="safe-odoo-mcp token")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create", help="create a token for one Odoo user")
    create.add_argument("--user", required=True, help="a label for the user, e.g. their login")
    create.add_argument(
        "--scopes", default="read", help="comma-separated: read, draft (default: read)"
    )
    commands.add_parser("list", help="list tokens (never shows tokens or keys)")
    revoke = commands.add_parser("revoke", help="revoke a token by its id")
    revoke.add_argument("token_id")
    return parser


def _scopes(text: str) -> frozenset[str]:
    names = split_list(text)
    unknown = [name for name in names if name not in SCOPE_NAMES]
    if unknown or not names:
        raise ValueError(f"Unknown scope {unknown}: use {', '.join(SCOPE_NAMES)}")
    return frozenset(SCOPE_NAMES[name] for name in names)


def run_token_command(
    argv: Sequence[str],
    *,
    store: TokenStore,
    read_secret: Callable[[str], str],
    validate: Callable[[str], str],
    write: Callable[[str], object],
) -> int:
    args = _parser().parse_args(argv)
    if args.command == "list":
        for record in store.list():
            state = "revoked" if record.revoked_at else "active"
            scopes = ",".join(sorted(record.scopes))
            write(f"{record.token_id:<{ID_COLUMN}} {record.user}  [{scopes}]  {state}")
        return 0
    if args.command == "revoke":
        if store.revoke(args.token_id):
            write(f"Token {args.token_id} revoked.")
            return 0
        write(f"No active token with id {args.token_id}.")
        return 1
    return _create(args, store, read_secret, validate, write)


def _create(
    args: argparse.Namespace,
    store: TokenStore,
    read_secret: Callable[[str], str],
    validate: Callable[[str], str],
    write: Callable[[str], object],
) -> int:
    try:
        scopes = _scopes(args.scopes)
        odoo_api_key = read_secret(f"Odoo API key of {args.user} (hidden): ")
        odoo_user = validate(odoo_api_key)
        token, record = store.create(args.user, odoo_api_key, scopes)
    except (ValueError, ERPError) as err:
        write(f"Error: {err}")
        return 1
    write(f"Token for {args.user} (Odoo user: {odoo_user}), id {record.token_id}.")
    write("Shown once; it cannot be recovered. Use it as 'Authorization: Bearer <token>':")
    write(token)
    return 0


def _validate_with_odoo(settings: Settings) -> Callable[[str], str]:
    def validate(odoo_api_key: str) -> str:
        gateway = OdooJson2Gateway(
            url=settings.odoo_url,
            db=settings.odoo_db,
            api_key=odoo_api_key,
            timeout=settings.odoo_timeout_seconds,
        )
        gateway.check_version()
        return gateway.current_user()

    return validate


def _gateway_factory(settings: Settings) -> Callable[[str], OdooJson2Gateway]:
    client = httpx.Client(timeout=settings.odoo_timeout_seconds)  # shared by every user

    def build(odoo_api_key: str) -> OdooJson2Gateway:
        return OdooJson2Gateway(
            url=settings.odoo_url, db=settings.odoo_db, api_key=odoo_api_key, client=client
        )

    return build


def serve(settings: Settings) -> None:
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    master_key = load_master_key(settings)
    store = TokenStore(settings.odoo_mcp_token_db, SecretBox(master_key))
    # Fail early if Odoo is unreachable or older than 19.
    OdooJson2Gateway.from_settings(settings).check_version()
    state_key = hashlib.sha256(b"request-state:" + master_key.encode()).hexdigest()
    app = create_remote_app(
        store,
        _gateway_factory(settings),
        settings.odoo_mcp_write_mode,
        state_key=state_key,
        options=HttpOptions(
            allowed_hosts=split_list(settings.odoo_mcp_allowed_hosts),
            allowed_origins=split_list(settings.odoo_mcp_allowed_origins),
            max_body_bytes=settings.odoo_mcp_max_body_bytes,
            rate_limit_per_minute=settings.odoo_mcp_rate_limit_per_minute,
            stateless=settings.odoo_mcp_http_stateless,
        ),
    )
    logging.getLogger(__name__).info(
        "serving on %s:%s, write mode: %s",
        settings.odoo_mcp_http_host,
        settings.odoo_mcp_http_port,
        settings.odoo_mcp_write_mode.value,
    )
    uvicorn.run(
        app,
        host=settings.odoo_mcp_http_host,
        port=settings.odoo_mcp_http_port,
        log_level="warning",
    )


def _read_secret(prompt: str) -> str:
    """Hidden prompt on a terminal; from stdin when piped (scripts, ``docker run -T``)."""
    if sys.stdin.isatty():
        return getpass.getpass(prompt)
    return sys.stdin.readline().strip()


def _token_main(args: list[str]) -> int:
    settings = Settings()
    try:
        store = TokenStore(settings.odoo_mcp_token_db, SecretBox(load_master_key(settings)))
        return run_token_command(
            args,
            store=store,
            read_secret=_read_secret,
            validate=_validate_with_odoo(settings),
            write=lambda line: sys.stdout.write(line + "\n"),
        )
    except ValueError as err:
        sys.stderr.write(f"Error: {err}\n")
        return 1


def main(argv: Sequence[str] | None = None) -> None:
    args = list(sys.argv[1:] if argv is None else argv)
    command = args[0] if args else "stdio"
    if command == "stdio":
        from safe_odoo_mcp.server import main as stdio_main  # noqa: PLC0415

        stdio_main()
    elif command == "serve":
        serve(Settings())
    elif command == "master-key":
        sys.stdout.write(generate_master_key() + "\n")
    elif command == "token":
        sys.exit(_token_main(args[1:]))
    else:
        sys.stderr.write("usage: safe-odoo-mcp [stdio | serve | master-key | token ...]\n")
        sys.exit(2)


if __name__ == "__main__":
    main()
