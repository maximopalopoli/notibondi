#!/usr/bin/env bash
# Break it 1: start the app twice on the same port.
# Questions: what error does the second one give, does it exit (with which
# code) or stay up doing nothing, and how do you find who holds the port?
. "$(dirname "$0")/lib.sh"

db_up
step "First instance"
start_app A LIVE_FEEDS=off
wait_ready || exit 1

step "Second instance, same port (gives up after 30 s if it doesn't exit)"
start=$EPOCHREALTIME
env LIVE_FEEDS=off timeout 30 .venv/bin/uvicorn notibondi.main:app \
	--host 127.0.0.1 --port "$PORT" >"$LOGDIR/B.log" 2>&1
rc=$?
printf '%s exit code %s after %.1f s (124 = timeout killed it: still running)\n' \
	"$(now)" "$rc" "$(awk "BEGIN{print $EPOCHREALTIME - $start}")"
app_log B

step "Who holds :$PORT"
ss -tlnp "sport = :$PORT"
