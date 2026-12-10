# CLAUDE.md: Servidor MCP seguro para Odoo

Servidor MCP que conecta agentes de IA con Odoo 19 y 20 mediante herramientas de negocio validadas, usando la API JSON-2. **Lee `SPEC.md` antes de cualquier tarea**: es la fuente de verdad del alcance, las herramientas, la política de escritura y los criterios de aceptación de cada fase.

## Comandos

```bash
docker compose --env-file .env -f docker/docker-compose.yml --profile odoo19 up -d   # Odoo 19 en ODOO_PORT (8069 por defecto)
docker compose --env-file .env -f docker/docker-compose.yml --profile odoo20 up -d   # Odoo 20 en ODOO20_PORT (8021 por defecto)
./docker/init_odoo.sh                     # base demo + usuario de prueba (idempotente)
uv sync
uv run safe-odoo-mcp                      # servidor por stdio
uv run pytest -m "not integration and not evals"   # pruebas rápidas
uv run pytest tests/unit/test_tools.py::test_name  # una sola prueba
uv run pytest -m integration              # requiere Odoo levantado
uv run pytest -m evals                    # requiere Odoo y una clave de LLM
uv run ruff check . --fix && uv run ruff format .
uv run mypy src
```

Si un comando no existe todavía o falla, dímelo: no inventes una alternativa.

## Reglas de arquitectura

- `domain/` no importa `mcp`, `httpx` ni nada externo. `ERPGateway` es un `typing.Protocol`.
- Las herramientas de `tools/` reciben un `ERPGateway` y **no importan el SDK de MCP**. Solo `server.py` conoce MCP.
- Todo acceso a Odoo pasa por `ERPGateway` y usa **JSON-2**. Nunca uses XML-RPC ni JSON-RPC: están obsoletos desde Odoo 19.
- **Prohibido** crear herramientas genéricas (`search_read` libre, `execute_kw`, modelos o métodos arbitrarios) y herramientas que confirmen pedidos, publiquen facturas, envíen correos o borren registros.
- Cada herramienta nueva necesita: modelo Pydantic de entrada, límites, salida estructurada, anotaciones MCP, pruebas unitarias y un caso en los tests de contrato.

## SDK de MCP

- Se usa el SDK oficial `mcp` 2.x: `from mcp.server import MCPServer`. **No uses `FastMCP` ni `mcp.server.fastmcp`**, que son de la versión 1.
- Antes de usar anotaciones de herramientas, salida estructurada, elicitation o transportes, **consulta la documentación del SDK instalado** (py.sdk.modelcontextprotocol.io) o su código fuente. No adivines firmas de la API.
- En el modo stdio, **nada se escribe en stdout** salvo el protocolo. Los logs van a stderr.

## Seguridad

- `ODOO_MCP_WRITE_MODE=off` es el valor por defecto y debe seguir siéndolo.
- En el modo `elicitation`, si el cliente no soporta elicitation, **no se escribe**: el sistema falla de forma segura.
- Credenciales solo en `.env` (ignorado por git), con `.env.example` actualizado y sin valores reales.
- Nunca registres en logs el contenido de los argumentos ni datos de clientes: solo IDs, conteos y longitudes.
- El texto libre que viene de Odoo se devuelve en `untrusted_text`, nunca mezclado con el resto de la respuesta.

## Flujo de trabajo

1. Trabaja **fase por fase** según `SPEC.md`. No adelantes funcionalidades de fases futuras.
2. Antes de cada fase, preséntame un plan breve (archivos, enfoque, dudas) y espera mi visto bueno.
3. **TDD:** escribe la prueba, muéstrame que falla y luego implementa lo mínimo para que pase. Nunca modifiques una prueba para que pase sin preguntarme.
4. Si algo de `SPEC.md` es ambiguo o parece incorrecto, pregunta. Si acordamos un cambio, actualiza `SPEC.md` en el mismo commit.
5. Commits pequeños con Conventional Commits. Haz commit solo cuando te lo pida.

## Estilo

- Python 3.12, type hints en todo, sin `Any` salvo justificación. `mypy` sin errores.
- Código, nombres y docstrings en inglés. La conversación conmigo, en español.
- Comentarios solo para explicar el porqué.

## Definición de terminado (por fase)

- [ ] Criterios de aceptación de la fase en `SPEC.md` cumplidos.
- [ ] `ruff`, `mypy` y las pruebas rápidas en verde; las de integración también si la fase toca Odoo.
- [ ] `.env.example`, `docs/` y README actualizados si cambió la configuración o el uso.
- [ ] Resumen al terminar: qué se hizo, qué pruebas se añadieron y dudas abiertas.
