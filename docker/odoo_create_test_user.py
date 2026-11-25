"""Create or refresh the MCP test user and its API key.

Runs inside ``odoo shell`` (which provides ``env``), fed through stdin by
docker/init_odoo.sh. Prints exactly one ``ODOO_API_KEY=<key>`` line on stdout.
Re-running rotates the key.
"""

import os
import secrets

LOGIN = os.environ.get("ODOO_TECH_LOGIN", "mcp_test")
KEY_NAME = "safe-odoo-mcp"
# Least privilege available with standard groups: read all sales, stock and invoices.
GROUP_XMLIDS = (
    "base.group_user",
    "sales_team.group_sale_salesman_all_leads",
    "stock.group_stock_user",
    "account.group_account_readonly",
)

env = globals()["env"]  # injected by odoo shell
group_ids = [env.ref(xmlid).id for xmlid in GROUP_XMLIDS]
users = env["res.users"].with_context(no_reset_password=True)
# Odoo 19 renamed res.users.groups_id to group_ids.
groups_field = "group_ids" if "group_ids" in users._fields else "groups_id"
user = users.search([("login", "=", LOGIN)], limit=1)
values = {groups_field: [(6, 0, group_ids)]}
if user:
    user.write(values)
else:
    user = users.create(
        {
            "name": "MCP Test User",
            "login": LOGIN,
            "email": f"{LOGIN}@example.com",
            # Never used: the MCP server authenticates with the API key only.
            "password": secrets.token_urlsafe(32),
            **values,
        }
    )

api_keys = env["res.users.apikeys"]
api_keys.sudo().search([("user_id", "=", user.id), ("name", "=", KEY_NAME)]).unlink()
# Generated in sudo so no expiration date is required; the key still belongs to the
# test user. Rotate it by re-running init_odoo.sh.
key = api_keys.with_user(user).sudo()._generate("rpc", KEY_NAME, None)
env.cr.commit()

# The key line is consumed by init_odoo.sh.
print(f"ODOO_API_KEY={key}")  # noqa: T201
