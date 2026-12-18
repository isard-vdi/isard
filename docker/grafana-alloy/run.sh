#!/bin/sh

cp /usr/local/etc/alloy/config.alloy /etc/alloy/config.alloy
cp /usr/local/etc/alloy/logs.alloy /etc/alloy/logs.alloy
cp /usr/local/etc/alloy/metrics.alloy /etc/alloy/metrics.alloy

journal_units_regex() {
	set -f
	for unit in $(printf '%s' "$1" | tr ',' ' '); do
		case "$unit" in
		*[!A-Za-z0-9@._:-]*)
			echo "HOST_JOURNAL_EXTRA_UNITS: ignoring invalid unit name '$unit'" >&2
			continue
			;;
		*.*) ;;
		*) unit="$unit.service" ;;
		esac
		printf '|%s' "$(printf '%s' "$unit" | sed 's/\./\\./g')"
	done
	set +f
}

# Literal texts only: a regex that fails to compile stops the whole collector.
journal_drop_regex() {
	set -f
	old_ifs=$IFS
	IFS='|'
	for text in $1; do
		text=$(printf '%s' "$text" | sed 's/^ *//; s/ *$//')
		[ -n "$text" ] || continue
		printf '|%s' "$(printf '%s' "$text" | sed 's/[][\\.^$*+?(){}|]/\\&/g')"
	done
	IFS=$old_ifs
	set +f
}

JOURNAL_EXTRA_UNITS_REGEX=$(journal_units_regex "$HOST_JOURNAL_EXTRA_UNITS")
if [ -n "$JOURNAL_EXTRA_UNITS_REGEX" ]; then
	JOURNAL_EXTRA_UNITS_REGEX="|[^;]*;(${JOURNAL_EXTRA_UNITS_REGEX#|})"
fi
JOURNAL_EXTRA_DROP_REGEX=$(journal_drop_regex "$HOST_JOURNAL_EXTRA_DROP")
export JOURNAL_EXTRA_UNITS_REGEX JOURNAL_EXTRA_DROP_REGEX

if [ "$HOST_JOURNAL_LOGS" != "false" ]; then
	cp /usr/local/etc/alloy/journal.alloy /etc/alloy/journal.alloy
else
	rm -f /etc/alloy/journal.alloy
fi

# The probe reaches the container that serves 443 by its name: DOMAIN may resolve to this
# very container (a host /etc/hosts entry pointing it at 127.0.0.1 is inherited).
case "$FLAVOUR" in
	all-in-one | *web*) CERT_PROBE_ADDRESS="isard-portal:${HTTPS_PORT:-443}" ;;
	monitor) CERT_PROBE_ADDRESS="isard-monitor-proxy:${HTTPS_PORT:-443}" ;;
	*) CERT_PROBE_ADDRESS="" ;;
esac
export CERT_PROBE_ADDRESS
if [ -n "$CERT_PROBE_ADDRESS" ]; then
	cp /usr/local/etc/alloy/certificates.alloy /etc/alloy/certificates.alloy
else
	rm -f /etc/alloy/certificates.alloy
fi

version=${SRC_VERSION_ID%% *}
build_info=$(mktemp /var/lib/node-exporter/.isardvdi_build_info.XXXXXX) &&
	printf 'isardvdi_build_info{version="%s",commit="%s"} 1\n' "${version#tags/}" "$SRC_COMMIT_SHA" > "$build_info" &&
	mv -fT "$build_info" /var/lib/node-exporter/isardvdi_build_info.prom

# build.sh sets CENTRAL_SENDER on the host that runs the VictoriaMetrics: one sender per installation
export CENTRAL_INSTALL_ID="${CENTRAL_INSTALL_ID:-$DOMAIN}"
if [ "$CENTRAL_SENDER" = "true" ] && [ -n "$CENTRAL_METRICS_URL" ] && [ -s /var/lib/alloy/central/token ]; then
	cp /usr/local/etc/alloy/central.alloy /etc/alloy/central.alloy
else
	rm -f /etc/alloy/central.alloy
fi

# The nightly block of central.alloy sends only while this reads open: one hourly read a day
central_night() {
	if [ "$(date +%H)" = "03" ]; then echo open; else echo closed; fi
}
central_night > /tmp/central-night
if [ -f /etc/alloy/central.alloy ]; then
	# Both edges flip one second after the hour, so the open span is exactly one read period
	while sleep $((3601 - $(date +%s) % 3600)); do
		central_night > /tmp/central-night.new && mv -f /tmp/central-night.new /tmp/central-night
	done &
fi

# One loop each: a BMC or a GPU that hangs must not stop the others
hw_stats_loop() {
	while true; do
		/usr/local/etc/alloy/hw-stats.sh "$1"
		sleep "$2"
	done
}
if [ "$HW_STATS_ENABLED" != "false" ]; then
	hw_stats_loop smart 3600 &
	hw_stats_loop ipmi 300 &
	hw_stats_loop gpu 60 &
else
	rm -f /var/lib/node-exporter/isardvdi_hw_*.prom
fi

if [ "$HA_CLUSTER_EXPORTER_ENABLED" = "true" ]; then
	cp /usr/local/etc/alloy/cluster.alloy /etc/alloy/cluster.alloy
else
	rm -f /etc/alloy/cluster.alloy
fi

if [ "$PYROSCOPE_EBPF" = "true" ]; then
	cp /usr/local/etc/alloy/profiling.alloy /etc/alloy/profiling.alloy
fi

if [ "$LOG_LEVEL" = "DEBUG" ] || [ "$LOG_LEVEL" = "debug" ]; then
	cp /usr/local/etc/alloy/debug.alloy /etc/alloy/debug.alloy
fi

if [ "$FARO_ENABLED" = "true" ]; then
	cp /usr/local/etc/alloy/faro.alloy /etc/alloy/faro.alloy
fi

alloy run \
        --storage.path=/var/lib/alloy/data \
        --server.http.listen-addr=0.0.0.0:12345 \
        --server.http.ui-path-prefix=/debug/grafana-alloy \
        /etc/alloy
