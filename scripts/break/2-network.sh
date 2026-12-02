#!/usr/bin/env bash
# Break it 2: the GCBA API unreachable, in two ways.
#   dns:       a name that doesn't exist (.invalid never resolves)
#   blackhole: an IP that drops packets, so TCP connect never gets an answer
# Questions: how long does each failure take, does the worker back off and
# retry, and does the rest of the app keep answering meanwhile?
# Each case watches the app for $WATCH seconds (default 45).
. "$(dirname "$0")/lib.sh"
WATCH=${WATCH:-45}

db_up
for case in dns:https://notibondi-test.invalid blackhole:https://10.255.255.1; do
	name=${case%%:*}
	url=${case#*:}
	step "$name: GCBA_BASE_URL=$url"
	start_app "$name" LIVE_FEEDS=gcba GCBA_BASE_URL="$url"
	wait_ready || exit 1
	timed /health
	timed "/api/v1/stops/nearby?lat=-34.6037&lon=-58.3816&radius=300"
	echo "$(now) watching for $WATCH s..."
	sleep "$WATCH"
	timed /health
	echo "-- worker log:"
	app_log "$name" | grep -E "refresh|feed|vehicles|route names"
	kill "${PIDS[-1]}"
	wait "${PIDS[-1]}" 2>/dev/null
done
