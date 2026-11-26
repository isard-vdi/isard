#!/bin/sh
# Detect orphaned backup sessions on container startup and report them as
# CRITICAL. Without this, a container that is killed or restarted in the
# middle of a backup leaves a SESSION_START in the log with no matching
# SESSION_END: no report is ever posted, and the rethinkdb `backups` table
# has no record for that day, so the failure is silent.
# Markers are paired by their session= tag, so overlapping passes are covered;
# untagged markers from older images keep the last-START/last-END rule.
set -u

# The isardvdi-backupninja console scripts live in the image venv; make them
# resolvable by name regardless of the (cron-scrubbed) PATH this runs under.
export PATH="/workspace/.venv/bin:$PATH"

LOG_FILE="${LOG_FILE:-/var/log/backupninja.log}"
BACKUP_SESSION_LIB="${BACKUP_SESSION_LIB:-/usr/local/bin/backup_session.sh}"
[ -f "$LOG_FILE" ] || exit 0
# shellcheck source=backup_session.sh
. "$BACKUP_SESSION_LIB"

# An "aborted" END is ours and closes the session for good.
open_sessions=$(awk '
    /BACKUP_SESSION_(START|END):/ {
        if (!match($0, /session=[0-9]+-[0-9]*/)) next
        id = substr($0, RSTART + 8, RLENGTH - 8)
        if ($0 ~ /BACKUP_SESSION_START:/) {
            starts[id]++
            if (!(id in first)) first[id] = $0
        } else if ($0 ~ / aborted/) {
            closed[id] = 1
        } else {
            ends[id]++
        }
    }
    END {
        for (id in starts)
            if (!(id in closed) && starts[id] > ends[id] + 0) print id "\t" first[id]
    }
' "$LOG_FILE")

orphans=""
tab=$(printf '\t')
if [ -n "$open_sessions" ]; then
    while IFS="$tab" read -r id start_line; do
        [ -n "$id" ] || continue
        backup_session_alive "$id" && continue
        orphans="$orphans$id$tab${start_line%% Info:*}
"
    done <<EOF
$open_sessions
EOF
fi

legacy_orphan=""
last_start=$(grep -n 'BACKUP_SESSION_START:' "$LOG_FILE" | grep -v 'session=' | tail -1 | cut -d: -f1)
last_end=$(grep -n 'BACKUP_SESSION_END:' "$LOG_FILE" | grep -v 'session=' | tail -1 | cut -d: -f1)
if [ -n "$last_start" ] && { [ -z "$last_end" ] || [ "$last_end" -lt "$last_start" ]; }; then
    legacy_orphan=1
fi

[ -n "$orphans" ] || [ -n "$legacy_orphan" ] || exit 0

ts=$(date '+%Y-%m-%dT%H:%M:%S')
{
    echo "$ts Info: >>>> starting action /virtual/aborted-session"
    if [ -n "$legacy_orphan" ]; then
        echo "$ts Fatal: Previous backup session was interrupted before completion (container restart or crash); no SESSION_END was written"
    fi
    printf '%s' "$orphans" | while IFS="$tab" read -r id started; do
        [ -n "$id" ] || continue
        echo "$ts Fatal: Backup session started $started was interrupted before completion (its process is gone); no SESSION_END was written (session=$id)"
    done
    echo "$ts Fatal: <<<< finished action /virtual/aborted-session: FATAL"
    if [ -n "$legacy_orphan" ]; then
        echo "$ts Info: BACKUP_SESSION_END: automated full backup aborted"
    fi
    printf '%s' "$orphans" | while IFS="$tab" read -r id started; do
        [ -n "$id" ] || continue
        echo "$ts Info: BACKUP_SESSION_END: automated full backup aborted session=$id"
    done
} >>"$LOG_FILE"
sync

echo "Detected orphaned backup session; sending CRITICAL report to API..."
export BACKUP_TYPE="automated"
isardvdi-backupninja-report || echo "Warning: failed to send orphaned-session report"
