#!/usr/bin/env bash
# Break it 3: stop Postgres with the app running, then bring it back.
# Questions: what does /health answer while the database is gone (and should
# it?), how long does a request that needs the database take to fail, and
# does the app recover by itself when Postgres comes back?
# Fixture feeds, so /health doesn't depend on the GCBA API.
. "$(dirname "$0")/lib.sh"
NEARBY="/api/v1/stops/nearby?lat=-34.6037&lon=-58.3816&radius=300"

db_up
step "App up, database up"
start_app app LIVE_FEEDS=fixtures
wait_ready || exit 1
timed /health
timed "$NEARBY"

step "Database down"
docker compose stop db >/dev/null 2>&1
echo "$(now) db stopped"
timed /health
timed "$NEARBY"
timed "$NEARBY"

step "Database back"
docker compose start db >/dev/null 2>&1
docker compose up -d --wait db >/dev/null 2>&1
echo "$(now) db healthy"
for _ in 1 2 3; do timed "$NEARBY"; done

step "App log (warnings and errors, without tracebacks)"
app_log app | grep -E "WARNING|ERROR|Exception|Error" | cut -c1-200 | tail -15
