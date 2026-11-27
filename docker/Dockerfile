# Remote MCP server (Streamable HTTP). Build context: the repository root.
FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

# Dependencies come from uv.lock, so the image has the versions the tests ran with.
COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev
ENV PATH="/app/.venv/bin:$PATH"

# Not root. /data holds the token store and is the only writable place.
RUN useradd --system --uid 10001 --no-create-home app \
    && mkdir /data \
    && chown app /data
USER app
VOLUME /data

ENV ODOO_MCP_HTTP_HOST=0.0.0.0 \
    ODOO_MCP_TOKEN_DB=/data/tokens.db

EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"

# `docker compose run mcp token create ...` runs the administration commands.
ENTRYPOINT ["safe-odoo-mcp"]
CMD ["serve"]
