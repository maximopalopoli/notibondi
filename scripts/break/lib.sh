# Shared helpers for the "break it on purpose" scripts (stage 9). Sourced, not run.
#
# They run a dev copy of the app from the repo (with .env) on 127.0.0.1:$PORT,
# not notibondi.service: no sudo, and the installed service is never touched.
# Postgres (the db container) is started if needed and left as it was found.

cd "$(dirname "${BASH_SOURCE[0]}")/../.." || exit 1
PORT=${PORT:-8100}
LOGDIR=$(mktemp -d /tmp/notibondi-break.XXXXXX)
PIDS=()
DB_WAS_UP=

step() { printf '\n== %s\n' "$*"; }
now() { date +%T.%3N; }

db_up() {
	if [ -z "$DB_WAS_UP" ]; then
		[ -n "$(docker compose ps -q --status running db)" ] && DB_WAS_UP=1 || DB_WAS_UP=0
	fi
	docker compose up -d --wait db >/dev/null 2>&1
}

# start_app NAME [VAR=value ...]: uvicorn in the background, log in $LOGDIR/NAME.log.
# Straight from the venv (not `uv run`), so $! is uvicorn itself and kill reaches it.
start_app() {
	local name=$1
	shift
	env "$@" .venv/bin/uvicorn notibondi.main:app --host 127.0.0.1 --port "$PORT" \
		>"$LOGDIR/$name.log" 2>&1 &
	PIDS+=($!)
	echo "$(now) started $name (pid $!), log: $LOGDIR/$name.log"
}

wait_ready() {
	for _ in $(seq 60); do
		curl -s -m 2 -o /dev/null "http://127.0.0.1:$PORT/health" && {
			echo "$(now) answering on :$PORT"
			return 0
		}
		sleep 1
	done
	echo "$(now) not answering after 60 s" >&2
	return 1
}

# timed PATH: one request, with status, time and the start of the body
timed() {
	local out rc
	out=$(curl -s -m 30 -o "$LOGDIR/body" -w "%{http_code} in %{time_total}s" \
		"http://127.0.0.1:$PORT$1")
	rc=$?
	printf '%s  %-28s %s (curl exit %s)  %s\n' "$(now)" "$1" "$out" "$rc" \
		"$(head -c 100 "$LOGDIR/body" 2>/dev/null)"
}

# The app's log without traceback bodies (indented lines) and access lines
app_log() { grep -vE '^\s|^INFO: +[]0-9:.[]+:[0-9]+ - ' "$LOGDIR/$1.log"; }

cleanup() {
	for pid in "${PIDS[@]}"; do kill "$pid" 2>/dev/null; done
	wait 2>/dev/null
	[ "$DB_WAS_UP" = 0 ] && docker compose stop db >/dev/null 2>&1
	echo
	echo "logs: $LOGDIR"
}
trap cleanup EXIT
