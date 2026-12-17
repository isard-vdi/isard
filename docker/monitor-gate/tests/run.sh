#!/bin/sh
# Boots the gate for real in front of two stand-in backends and checks who may do what.
set -u

gate_cfg="$(cd "$(dirname "$0")/.." && pwd)/haproxy.cfg"
work="$(mktemp -d)"
trap 'for p in "$work"/*.pid; do [ -f "$p" ] && kill "$(cat "$p")" 2>/dev/null; done; rm -rf "$work"' EXIT
failures=0

cat > "$work/backends.cfg" <<'EOF'
defaults
    mode http
    timeout connect 1s
    timeout client 5s
    timeout server 5s
frontend victoriametrics
    bind 127.0.0.1:18428
    http-request return status 200 content-type text/plain string "victoriametrics"
frontend loki
    bind 127.0.0.1:13100
    http-request return status 200 content-type text/plain string "loki"
EOF

export MONITOR_WRITE_USER=isard-writer MONITOR_WRITE_PASSWORD=writer-pass
export MONITOR_READ_USER=isard-reader MONITOR_READ_PASSWORD=reader-pass
export MONITOR_BACKUP_USER=isard-backup MONITOR_BACKUP_PASSWORD=backup-pass
export MONITOR_CONSULTA_USER=isard-consulta MONITOR_CONSULTA_PASSWORD=consulta-pass
export GATE_VICTORIAMETRICS_ADDR=127.0.0.1:18428 GATE_LOKI_ADDR=127.0.0.1:13100

haproxy -D -p "$work/backends.pid" -f "$work/backends.cfg" || exit 1
haproxy -D -p "$work/gate.pid" -f "$gate_cfg" || exit 1

request() {
	# request <method> <path> [user:password] -> "<status> <body>"
	auth="X-Anonymous: 1"
	[ -n "${3:-}" ] && auth="Authorization: Basic $(printf '%s' "$3" | base64)"
	url="http://127.0.0.1:${PORT:-8427}$2"
	rm -f "$work/body"
	case "$1:$2" in
		GET:*//* | GET:*/.* | GET:*%* | POST:*//* | POST:*/.* | POST:*%*) ;;
		GET:*)
			wget -S -q -O "$work/body" --header "$auth" "$url" 2>&1 | sed -n 's/^ *HTTP\/1\.[01] \([0-9]*\).*/\1/p' | head -1 | tr -d '\n'
			echo " $(cat "$work/body" 2>/dev/null)"
			return
			;;
		POST:*)
			wget -S -q -O "$work/body" --post-data= --header "$auth" "$url" 2>&1 | sed -n 's/^ *HTTP\/1\.[01] \([0-9]*\).*/\1/p' | head -1 | tr -d '\n'
			echo " $(cat "$work/body" 2>/dev/null)"
			return
			;;
	esac
	# Raw, for what wget cannot send; the gate answers these itself, so the early half-close is harmless.
	printf "%s %s HTTP/1.1\r\nHost: gate\r\n%s\r\nContent-Length: 0\r\nConnection: close\r\n\r\n" "$1" "$2" "$auth" |
		nc -w 5 127.0.0.1 "${PORT:-8427}" | tr -d '\r' | sed -n '1s/^HTTP\/1\.[01] \([0-9]*\).*/\1 -/p'
}

expect() {
	# expect <status> <backend that answered, or -> <method> <path> [user]
	case "${5:-}" in
		writer) credential="isard-writer:writer-pass" ;;
		reader) credential="isard-reader:reader-pass" ;;
		backup) credential="isard-backup:backup-pass" ;;
		consulta) credential="isard-consulta:consulta-pass" ;;
		wrong-consulta) credential="isard-consulta:reader-pass" ;;
		wrong) credential="isard-reader:writer-pass" ;;
		stranger) credential="stranger:reader-pass" ;;
		*) credential="" ;;
	esac
	got="$(request "$3" "$4" "$credential")"
	if [ "${got%% *}" = "$1" ] && { [ "$2" = - ] || [ "${got#* }" = "$2" ]; }; then
		echo "ok   ${5:-anonymous} $3 $4 -> $1 $2"
	else
		echo "FAIL ${5:-anonymous} $3 $4: want $1 $2, got '$got'"
		failures=$((failures + 1))
	fi
}

for _ in 1 2 3 4 5 6 7 8 9 10; do
	case "$(request GET /-/gate/health)" in 200*) break ;; esac
	sleep 0.5
done

expect 200 - GET /-/gate/health

expect 200 victoriametrics POST /api/v1/write writer
expect 200 loki POST /loki/api/v1/push writer
expect 403 - GET /api/v1/write writer
expect 403 - GET /loki/api/v1/push writer
expect 403 - GET /api/v1/query writer
expect 403 - GET /loki/api/v1/query_range writer
expect 403 - GET /loki/api/v1/tail writer

for path in query query_range query_exemplars series labels metadata rules alerts format_query parse_query \
	label/__name__/values status/buildinfo; do
	expect 200 victoriametrics GET "/api/v1/$path?query=up" reader
done
expect 200 victoriametrics POST /api/v1/query reader
for path in query query_range labels series tail patterns detected_fields detected_labels drilldown-limits \
	format_query rules label/job/values detected_field/level/values index/stats index/volume index/volume_range; do
	expect 200 loki GET "/loki/api/v1/$path" reader
done
expect 403 - POST /api/v1/write reader
expect 403 - POST /loki/api/v1/push reader
expect 403 - DELETE /api/v1/query reader
expect 403 - GET /api/v1/queryX reader
expect 403 - GET /api/v1/query/ reader

expect 200 victoriametrics POST /snapshot/create backup
expect 200 victoriametrics GET "/snapshot/delete?snapshot=20261126153935-18EBA22141EF6CF2" backup
expect 200 loki POST /flush backup
expect 403 - GET /flush backup
expect 403 - GET /snapshot/delete_all backup
expect 403 - GET /api/v1/query backup
expect 403 - POST /api/v1/write backup

# A person through a tunnel: what the reader reads, plus the VictoriaMetrics web UI, and nothing else
for path in query query_range query_exemplars series labels metadata rules alerts format_query parse_query \
	label/__name__/values status/buildinfo; do
	expect 200 victoriametrics GET "/api/v1/$path?query=up" consulta
done
expect 200 victoriametrics POST /api/v1/query consulta
for path in query query_range labels series tail patterns detected_fields detected_labels drilldown-limits \
	format_query rules label/job/values detected_field/level/values index/stats index/volume index/volume_range; do
	expect 200 loki GET "/loki/api/v1/$path" consulta
done
for path in /vmui /vmui/ /vmui/index.html /vmui/favicon.svg /vmui/manifest.json \
	/vmui/static/js/main.4f1c2b3a.js /vmui/static/css/main.9e8d7c6b.css; do
	expect 200 victoriametrics GET "$path" consulta
done
expect 403 - POST /vmui/ consulta
expect 403 - GET /vmuiX consulta
expect 403 - GET /vmui-admin consulta
expect 403 - POST /api/v1/write consulta
expect 403 - POST /loki/api/v1/push consulta
expect 403 - GET /api/v1/write consulta
expect 403 - GET /loki/api/v1/push consulta
expect 403 - POST /snapshot/create consulta
expect 403 - GET /snapshot/create consulta
expect 403 - GET "/snapshot/delete?snapshot=20261126153935-18EBA22141EF6CF2" consulta
expect 403 - GET /snapshot/list consulta
expect 403 - POST /flush consulta
expect 403 - GET /flush consulta
expect 403 - DELETE /api/v1/query consulta
expect 403 - GET /api/v1/queryX consulta

# The UI is for people: the reader, the writer and the backup user never get it
for user in writer reader backup; do
	for path in /vmui /vmui/ /vmui/index.html /vmui/static/js/main.4f1c2b3a.js; do
		expect 403 - GET "$path" "$user"
	done
done

for user in writer reader backup consulta; do
	while read -r method path; do
		expect 403 - "$method" "$path" "$user"
	done <<'EOF'
POST /api/v1/admin/tsdb/delete_series?match[]=up
GET /api/v1/admin/tsdb/delete_series?match[]=up
POST /loki/api/v1/delete?query={job="x"}
GET /loki/api/v1/delete
GET /snapshot/delete_all
GET /api/v1/admin/tsdb/snapshot
GET /internal/force_merge
GET /internal/resetRollupResultCache
GET /flags
GET /config
GET /metrics
GET /debug/pprof/
POST /log_level?log_level=warn
POST /api/v1/import
POST /influx/write
GET /api/v1/export?match[]=up
GET /federate?match[]=up
POST /-/reload
GET /-/reload
GET /prometheus/api/v1/query?query=up
POST /otlp/v1/logs
POST /api/prom/push
EOF
done

expect 401 - GET /api/v1/query
expect 401 - GET /loki/api/v1/labels
expect 401 - POST /api/v1/write
expect 401 - GET /api/v1/query wrong
expect 401 - GET /api/v1/query stranger
expect 401 - GET /api/v1/query wrong-consulta
expect 401 - GET /vmui/ wrong-consulta
expect 401 - GET /vmui/

expect 400 - GET //api/v1/admin/tsdb/delete_series reader
expect 400 - GET /api/v1/query/../admin/tsdb/delete_series reader
expect 400 - GET /api/v1/query%2F..%2Fadmin%2Ftsdb%2Fdelete_series reader
expect 400 - GET /loki/api/v1/./delete reader
expect 400 - GET /vmui/../api/v1/admin/tsdb/delete_series consulta
expect 400 - GET /vmui//api/v1/write consulta
expect 400 - GET /vmui/%2e%2e/flush consulta

PORT=9090
expect 200 - GET /metrics

for missing in empty unset consulta-empty consulta-unset; do
	case "$missing" in
		empty) MONITOR_WRITE_PASSWORD="" haproxy -c -f "$gate_cfg" > "$work/check.log" 2>&1 ;;
		unset) env -u MONITOR_READ_PASSWORD haproxy -c -f "$gate_cfg" > "$work/check.log" 2>&1 ;;
		consulta-empty) MONITOR_CONSULTA_PASSWORD="" haproxy -c -f "$gate_cfg" > "$work/check.log" 2>&1 ;;
		consulta-unset) env -u MONITOR_CONSULTA_PASSWORD haproxy -c -f "$gate_cfg" > "$work/check.log" 2>&1 ;;
	esac
	refused=$?
	label="$missing"
	case "$missing" in consulta-*) label="${missing#consulta-} consulta" ;; esac
	if [ "$refused" -eq 0 ]; then
		echo "FAIL the gate accepts a configuration with an $label password"
		failures=$((failures + 1))
	else
		echo "ok   the gate refuses to start with an $label password"
	fi
done

if [ "$failures" -ne 0 ]; then
	echo "$failures check(s) failed"
	exit 1
fi
echo "all checks passed"
