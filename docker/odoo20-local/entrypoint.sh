#!/bin/sh
# Makes the local Odoo 20 development image accept the same arguments as the official
# one ("odoo -d demo20 -i sale ...", "odoo shell -d demo20"): database settings come from
# HOST/USER/PASSWORD. Odoo 20 takes a subcommand (default: server) and the database
# options go after it.
set -eu

# The image does not set it; the mounted source tree must be importable.
export PYTHONPATH=/opt/odoo/src

if [ "${1:-}" = "odoo" ]; then
  shift
fi

subcommand=server
case "${1:-}" in
  "" | -*) ;;
  *)
    subcommand="$1"
    shift
    ;;
esac

exec python /opt/odoo/src/setup/odoo \
  --addons-path=/opt/odoo/src/odoo/addons \
  "$subcommand" \
  --db_host="${HOST:-db}" --db_user="${USER:-odoo}" --db_password="${PASSWORD:-odoo}" \
  --data-dir=/var/lib/odoo --http-interface=0.0.0.0 \
  "$@"
