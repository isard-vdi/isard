#!/bin/sh

when = $BACKUP_STATS_WHEN

# escaped so envsubst never writes the password into the job file; curl reads it from stdin to keep it off argv
gate_curl() {
    printf 'user = "%s:%s"\n' "$${my_empty_variable}MONITOR_BACKUP_USER" "$${my_empty_variable}MONITOR_BACKUP_PASSWORD" |
        curl -sS --fail -K - "$${my_empty_variable}@"
}

#
# VictoriaMetrics
#
# vmbackup logs the snapshot URL with any credential in it, so the snapshot is made here and handed over by name
snapshot=$(gate_curl -X POST "${VICTORIAMETRICS_ADDRESS}/snapshot/create" | sed -n 's/.*"snapshot":"\([^"]*\)".*/\1/p')
if [ -z "$${my_empty_variable}snapshot" ]; then
    echo "Fatal: could not create the VictoriaMetrics snapshot at ${VICTORIAMETRICS_ADDRESS}" >&2
    exit 1
fi

vmbackup \
    -storageDataPath=/opt/isard/stats/victoriametrics \
    -snapshotName="$${my_empty_variable}snapshot" \
    -dst=fs:///opt/isard/stats/victoriametrics-backup
result=$${my_empty_variable}?

gate_curl -o /dev/null "${VICTORIAMETRICS_ADDRESS}/snapshot/delete?snapshot=$${my_empty_variable}snapshot" ||
    echo "Warning: VictoriaMetrics snapshot $${my_empty_variable}snapshot was not deleted" >&2

if [ "$${my_empty_variable}result" -ne 0 ]; then
    echo "Fatal: vmbackup failed" >&2
    exit 1
fi

#
# Loki
#
if ! gate_curl -o /dev/null -X POST -H "Content-Type: application/json" "${LOKI_ADDRESS}/flush"; then
    echo "Fatal: Loki flush failed - unable to reach Loki at ${LOKI_ADDRESS}" >&2
    exit 1
fi
