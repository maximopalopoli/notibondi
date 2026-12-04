#!/usr/bin/env bash
# Write the server's .env from deploy/env.prod.example, with a random password
# for the owner and another for notibondi_app, readable only by you.
#   scripts/make_prod_env.sh [path]     (default: .env)
# It never overwrites: a new password over a database that exists would lock
# the owner out (see deploy/env.prod.example). The GCBA keys stay for you.
set -euo pipefail

out="${1:-.env}"
example="$(dirname "$0")/../deploy/env.prod.example"

if [[ -e "$out" ]]; then
    echo "$out already exists: not touching it" >&2
    exit 1
fi

owner="$(openssl rand -hex 32)"
app="$(openssl rand -hex 32)"

# 600 from the start: umask, so the file is never readable by others,
# not even for the moment before a chmod
umask 077
sed -e "s/^POSTGRES_PASSWORD=$/POSTGRES_PASSWORD=$owner/" \
    -e "s/^APP_DB_PASSWORD=$/APP_DB_PASSWORD=$app/" \
    "$example" > "$out"

echo "Wrote $out ($(stat -c %a "$out")). Now fill GCBA_CLIENT_ID and GCBA_CLIENT_SECRET."
