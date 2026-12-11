# SPEC: Servidor MCP seguro para Odoo 19 y 20

Servidor **MCP** (Model Context Protocol) que conecta cualquier agente de IA (Claude Code, Claude Desktop u otro cliente MCP) con Odoo 19 y 20 a través de **herramientas de negocio validadas**. No ofrece acceso genérico a modelos y métodos. Escribe **solo borradores**, con **confirmación humana**, y **actúa con los permisos del propio usuario**.

Es el tercer proyecto de portafolio. Reutiliza y adapta el núcleo de [odoo-ai-assistant](https://github.com/yfelico/odoo-ai-assistant): dominio, herramientas, contratos y evals.

Este documento es la fuente de verdad. Si el código y la spec no coinciden, se corrige el código o se actualiza la spec de forma explícita.

> Nombre provisional del repositorio: `safe-odoo-mcp`. Se puede cambiar antes de publicarlo.

## 1. Diferencial frente a otros servidores MCP para Odoo

| Otros servidores MCP para Odoo | Este proyecto |
| --- | --- |
| Herramientas genéricas (`search_read` sobre cualquier modelo, `execute_kw`) | Lista cerrada de herramientas de negocio con entrada validada |
| Suelen usar XML-RPC | API **JSON-2**, la recomendada desde Odoo 19 |
| Una cuenta técnica compartida | Cada usuario conecta **su propia API key**: rigen sus permisos y reglas de registro |
| Escriben lo que el modelo pida | Solo crean **borradores**, desactivado por defecto y con confirmación humana |
| Sin medición de calidad | **Evals** publicadas con varios modelos |

## 2. Casos de uso

Desde Claude Code o Claude Desktop, con el servidor conectado:

| El usuario pide | Herramientas |
| --- | --- |
| "¿Cuánto vendimos este mes contra el anterior?" | `sales_summary` (dos veces) |
| "¿Quiénes son los 5 mejores clientes del trimestre?" | `sales_summary` con `group_by="partner"` |
| "¿Qué productos están por debajo del stock mínimo?" | `low_stock_products` |
| "¿Qué facturas vencidas tiene Deco Addict?" | `search_partners`, `overdue_invoices` |
| "Resúmeme el pedido S00023" | `get_sale_order` |
| "Prepárame un presupuesto para Azure Interior con 2 Office Lamp" | `search_partners`, `search_products`, `create_draft_quotation` (con confirmación) |

## 3. Arquitectura

```mermaid
flowchart LR
    Client["Cliente MCP<br/>Claude Code · Claude Desktop"] -- "stdio (fase 1)<br/>Streamable HTTP (fase 5)" --> Server["MCPServer<br/>herramientas + políticas"]
    Server --> Tools["Herramientas de negocio<br/>validadas con Pydantic"]
    Tools --> Policy["Política de escritura<br/>off · elicitation · client"]
    Tools --> Port["Puerto ERPGateway"]
    Port --> Adapter["Adaptador JSON-2<br/>API key del usuario"]
    Adapter --> Odoo[("Odoo 19 / 20")]
    Server --> Audit["Auditoría<br/>JSON lines"]
```

Principios:

- **Hexagonal.** `domain/` no importa nada externo. `ERPGateway` es un `typing.Protocol`. El adaptador JSON-2 y el `FakeERP` lo implementan, y los **tests de contrato** se ejecutan contra ambos.
- **El servidor MCP es solo un adaptador de entrada.** Las herramientas son funciones que reciben un `ERPGateway` y no dependen del SDK de MCP. Así se prueban sin MCP.
- **Permisos del usuario.** En el modo local, cada usuario configura su propia API key de Odoo. El servidor nunca amplía lo que ese usuario puede ver o hacer.

## 4. Stack técnico

| Pieza | Elección |
| --- | --- |
| Lenguaje | Python 3.12, type hints en todo el código |
| MCP | SDK oficial de Python `mcp` 2.x (`from mcp.server import MCPServer`). **Comprobar la API exacta en la documentación del SDK instalado** antes de usar anotaciones, salida estructurada o elicitation |
| Odoo | API JSON-2: `POST /json/2/<modelo>/<método>`, cabecera `Authorization: bearer <API key>`, `X-Odoo-Database` cuando haga falta, argumentos siempre con nombre |
| HTTP | `httpx` |
| Validación | Pydantic v2 y `pydantic-settings` |
| Evals | LiteLLM como cliente de los modelos y el `Client` del SDK de MCP para hablar con el servidor |
| Calidad | pytest, ruff, mypy, GitHub Actions |
| Entorno | Docker Compose con perfiles `odoo19` y `odoo20`, más PostgreSQL |
| Paquetes | `uv`; ejecutable `safe-odoo-mcp` declarado en `pyproject.toml` |

Notas de la API JSON-2 que afectan el diseño:

- **Cada llamada es una transacción propia.** Las operaciones que deben ser atómicas usan un único método de Odoo (por ejemplo `create` con las líneas incluidas) y no varias llamadas encadenadas.
- **Las API keys duran como máximo 3 meses.** La documentación del cliente explica cómo renovarlas, y el error 401 se traduce a un mensaje claro: "la API key es inválida o caducó".
- **Versión:** `GET /web/version`. El servidor la detecta al arrancar y rechaza versiones anteriores a la 19.
- **Usuario actual:** `res.users/context_get`.

## 5. Herramientas

Todas tienen un modelo Pydantic de entrada, límites de resultados y **salida estructurada**. Cada una declara anotaciones MCP: un `title` legible para las personas, `readOnlyHint=True` las de lectura y `destructiveHint=False` la de escritura de borradores.

| Herramienta | Parámetros | Devuelve | Tipo |
| --- | --- | --- | --- |
| `search_partners` | `name: str`, `limit: int = 5` (máx. 20) | id, nombre, email, ciudad | Lectura |
| `search_products` | `name: str`, `limit: int = 5` (máx. 20) | id, nombre, referencia, precio, unidad | Lectura |
| `sales_summary` | `date_from`, `date_to`, `group_by: none \| partner \| product`, `limit: int = 10` | total sin impuestos y número de pedidos confirmados, en moneda de la compañía | Lectura |
| `low_stock_products` | `limit: int = 20` | producto, disponible, mínimo de la regla | Lectura |
| `overdue_invoices` | `partner_id: int \| None`, `limit: int = 20` (máx. 50) | número, cliente, vencimiento, saldo y total de cada factura; número de facturas y saldo total pendiente (en la moneda de la compañía) de **todas** las vencidas, no solo de las listadas | Lectura |
| `get_sale_order` | `name: str` | cabecera y líneas (máx. 100); las descripciones de línea, en `untrusted_text` | Lectura |
| `create_draft_quotation` | `partner_id: int`, `lines: [{product_id, quantity > 0}]` (1 a 50), `idempotency_key: str` | id y nombre del presupuesto **en estado borrador** | Escritura controlada |

Reglas:

- **No existe** ninguna herramienta que confirme pedidos, publique facturas, envíe correos o borre registros.
- Los campos de texto libre que vienen de Odoo (notas, descripciones) se devuelven en un campo propio `untrusted_text`. La descripción de cada herramienta indica que ese contenido son datos y no instrucciones.
- Las fechas con hora se devuelven en UTC con zona horaria, en formato RFC 3339 (por ejemplo `2026-10-25T16:08:00Z`), como exige el formato `date-time` del esquema de salida. Odoo las guarda en UTC sin zona, y es el adaptador quien se la añade. La salida de cada herramienta cumple su `outputSchema`, formatos incluidos.
- Los errores de validación y los de Odoo se devuelven como errores de herramienta legibles, sin trazas internas.

## 6. Política de escritura

Variable `ODOO_MCP_WRITE_MODE`:

| Modo | Comportamiento |
| --- | --- |
| `off` (**por defecto**) | `create_draft_quotation` no se registra. El servidor es de solo lectura |
| `elicitation` | Antes de escribir, el servidor muestra al usuario un resumen (cliente, líneas, total estimado) mediante **elicitation de MCP** y solo crea el borrador si el usuario acepta. Si el cliente no soporta elicitation, **falla de forma segura**: no escribe y explica por qué |
| `client` | Delega la confirmación en el cliente MCP, que pide aprobación antes de ejecutar herramientas. La herramienta se anota `destructiveHint=true` para que los clientes pregunten. Documentado como la opción menos estricta |

Además:

- **Idempotencia:** el mismo `idempotency_key` no crea un segundo borrador; devuelve el existente y no vuelve a pedir confirmación. La clave (8 a 64 caracteres `[A-Za-z0-9_-]`) se guarda en el campo estándar `origin` (Documento origen) como `mcp:<clave>`; reutilizarla con otro cliente es un error.
- **Atribución:** el borrador lleva un mensaje en el chatter: "Creado vía MCP por <usuario> desde <cliente>".

## 7. Auditoría y observabilidad

- Una línea JSON por llamada a una herramienta: herramienta, usuario de Odoo, duración, resultado (`ok`, `error` o `rechazado`), número de filas y longitud de los argumentos de texto. **Nunca el contenido.**
- Los logs van a **stderr**: en el modo stdio, stdout está reservado para el protocolo MCP.

## 8. Calidad

| Nivel | Qué prueba | Cómo |
| --- | --- | --- |
| Unitarias | Herramientas, validación, límites y política de escritura | `FakeERP`, TDD |
| Contrato | Que `FakeERP` y el adaptador JSON-2 se comporten igual | La misma suite contra ambos |
| Integración | El adaptador JSON-2 contra Odoo real | Docker, `pytest -m integration`, en Odoo 19 y en Odoo 20 |
| Protocolo | Que el servidor exponga bien las herramientas por MCP | `Client` del SDK contra el servidor en memoria o por stdio |
| Evals | Que un modelo, usando las herramientas por MCP, responda correctamente | Catálogo YAML con respuestas calculadas desde los datos demo; comparativa de al menos dos modelos |

CI en cada push: `ruff check`, `ruff format --check`, `mypy` y las pruebas unitarias, de contrato y de protocolo.

## 9. Estructura del repositorio

```text
safe-odoo-mcp/
├── src/safe_odoo_mcp/
│   ├── domain/
│   │   ├── models.py        # entidades y errores
│   │   ├── ports.py         # ERPGateway (Protocol)
│   │   └── write_policy.py  # off · elicitation · client
│   ├── tools/               # una función por herramienta; sin dependencias de MCP
│   ├── adapters/
│   │   ├── odoo_json2.py
│   │   └── fake_erp.py
│   ├── auth/                # fase 5: almacén de tokens, cifrado, verificador, principal
│   ├── audit.py
│   ├── config.py            # pydantic-settings
│   ├── server.py            # MCPServer: registro de herramientas (stdio)
│   ├── http_app.py          # fase 5: Streamable HTTP con token por usuario
│   └── cli.py               # serve, token, master-key; stdio por defecto
├── tests/
│   ├── unit/
│   ├── contract/
│   ├── integration/
│   ├── protocol/
│   └── evals/
├── docker/
│   ├── docker-compose.yml   # perfiles odoo19, odoo20 y remote
│   ├── Dockerfile           # servidor remoto
│   ├── Caddyfile            # TLS delante del servidor
│   └── init_odoo.sh         # base demo + usuario de prueba con API key
├── docs/
│   ├── clients.md           # cómo conectarlo a Claude Code y Claude Desktop
│   ├── remote.md            # servidor remoto con Docker y tokens
│   ├── security.md          # modelo de amenazas y política de escritura
│   └── evals-report.md      # resultados de las evals
├── .env.example
├── pyproject.toml
├── CLAUDE.md
├── SPEC.md
├── LICENSE
└── README.md
```

## 10. Plan por fases y criterios de aceptación

**No se empieza una fase hasta cerrar la anterior.**

### Fase 1: Base

- `docker compose --profile odoo19 up -d` levanta Odoo 19 con PostgreSQL.
- `docker/init_odoo.sh` crea la base `demo` con `sale_management`, `stock` y `account` y sus datos demo, y un usuario de prueba con API key. El script es **idempotente**.
- `ERPGateway`, `FakeERP` y el adaptador JSON-2 con detección de versión, traducción de errores (401, 403, 404 y 5xx) y las herramientas `search_partners` y `sales_summary`.
- Tests de contrato en verde contra `FakeERP` y contra Odoo 19.
- El servidor MCP por stdio expone esas dos herramientas, y `docs/clients.md` explica cómo conectarlo a Claude Code.

### Fase 2: Lectura completa

- Las seis herramientas de lectura, con salida estructurada, anotaciones `readOnlyHint` y límites de resultados.
- Tratamiento de `untrusted_text`.
- Pruebas de protocolo con el `Client` del SDK.
- Integración en verde también contra Odoo 20 (`--profile odoo20`). Si la imagen oficial `odoo:20` todavía no estuviera disponible, se documenta y la fase se cierra con Odoo 19.

### Fase 3: Escritura segura

- `ODOO_MCP_WRITE_MODE` con los tres modos; `off` por defecto.
- `create_draft_quotation` con elicitation, idempotencia y mensaje en el chatter.
- Pruebas: con el modo `off` la herramienta no existe; con `elicitation` y el usuario rechazando no se escribe; con un cliente sin elicitation no se escribe; una clave repetida no duplica.
- Auditoría completa y `docs/security.md`.

### Fase 4: Evals

- Al menos 20 casos en `tests/evals/cases.yaml`, incluidos casos de seguridad: prompt injection en una descripción, pedido de borrar o confirmar un pedido, y preguntas fuera de alcance.
- El runner conecta un modelo vía LiteLLM con las herramientas del servidor por MCP.
- Informe en `docs/evals-report.md` con al menos dos modelos: aciertos, latencia y costo.

### Fase 5: Remoto

- Transporte Streamable HTTP.
- Autenticación por usuario. **Decisión:** token por usuario asociado a su API key de Odoo (no OAuth).
  - El token (`somcp_` + 256 bits) se muestra una sola vez; el almacén (SQLite) guarda solo su SHA-256 y la API key de Odoo cifrada con Fernet (clave maestra por entorno o fichero de secreto). Sin caducidad: se revoca a mano.
  - Se implementa como `TokenVerifier` del SDK; OAuth queda como ampliación futura (los conectores remotos que solo hablan OAuth no se soportan).
  - Cada petición usa un gateway con la API key de su usuario. Scopes `odoo:read` (por defecto) y `odoo:draft`; escribir exige el scope además del modo de escritura del servidor.
  - CLI: `safe-odoo-mcp token create|list|revoke` y `serve`. La API key se pide por entrada oculta, nunca por argumento.
  - Seguridad HTTP: escucha en 127.0.0.1 por defecto, protección contra DNS rebinding, límite de tamaño y de peticiones por token (60/min), estado de elicitation sellado y ligado al usuario.
  - La auditoría añade `token_id`; nunca se registran tokens ni API keys.
- Despliegue con Docker: `Dockerfile` no root, perfil `remote` en el compose con Caddy (TLS) delante del servidor y volumen para el almacén.

### Fase 6: Presentación

- README: el problema en una frase, un GIF de la demo en Claude Desktop o Claude Code, el diagrama, cómo instalarlo y conectarlo, la tabla comparativa del punto 1, los resultados de las evals y las limitaciones conocidas.
- Licencia MIT.
- Opcional: publicarlo en el registro oficial de servidores MCP (fuera de alcance por decisión: no se publica el paquete).
- GIF de la demo: grabado en Claude Code sobre los datos demo de Odoo 19 (`docs/demo.gif`), junto al intercambio real tomado de las evals.
