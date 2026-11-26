#!/bin/sh
# backupninja counts only ^Warning:/^Error: at column 0 of stdout, not the exit code
set -u

BACKUP_TARGET="${BACKUP_TARGET:-/backup}"
BORG_CACHE_DIR="${BORG_CACHE_DIR:-/backup/borg-cache}"
export BORG_RELOCATED_REPO_ACCESS_IS_OK=yes
export BORG_UNKNOWN_UNENCRYPTED_REPO_ACCESS_IS_OK=yes

me=$(hostname)

borg_running() {
    for c in "${BORG_PROC_ROOT:-/proc}"/[0-9]*/comm; do
        [ "$(cat "$c" 2>/dev/null)" = "borg" ] && return 0
    done
    return 1
}

# A cache lock names no repository; its config remembers where the repository was.
repo_for() {
    if grep -q '^\[repository\]' "$1/config" 2>/dev/null; then
        echo "$1"
    else
        sed -n 's/^previous_location = //p' "$1/config" 2>/dev/null
    fi
}

done_repos=" "
for lockdir in "$BACKUP_TARGET"/*/lock.exclusive "$BACKUP_TARGET"/*/*/lock.exclusive \
    "$BORG_CACHE_DIR"/*/lock.exclusive; do
    [ -d "$lockdir" ] || continue
    dir=${lockdir%/lock.exclusive}
    owner=""
    for f in "$lockdir"/*; do
        [ -e "$f" ] && owner=${f##*/} && break
    done
    [ -n "$owner" ] || continue
    host=${owner%%@*}
    # borg itself clears locks of dead processes on this same host
    [ "$host" = "$me" ] && continue
    repo=$(repo_for "$dir")
    if [ -z "$repo" ]; then
        echo "Warning: borg lock $lockdir held by $owner and its repository is unknown; left in place"
        continue
    fi
    case "$done_repos" in *" $repo "*) continue ;; esac
    done_repos="$done_repos$repo "

    # Only a previous container of this service is known to be gone: another
    # named host may still be writing to a shared target.
    if ! printf '%s' "$host" | grep -Eq '^([0-9a-f]{12}|[0-9a-f]{64})$'; then
        echo "Warning: borg repository $repo is locked by $owner, which is not a previous backupninja container; break it by hand once that host no longer uses it"
        continue
    fi
    if borg_running; then
        echo "Warning: borg repository $repo is locked by $owner from a previous container; left in place while a borg process is running"
        continue
    fi
    if out=$(borg break-lock "$repo" 2>&1); then
        echo "Warning: Removed stale borg lock on $repo left by container $host (no borg process running)"
    else
        echo "Error: could not remove stale borg lock on $repo left by container $host: $out"
    fi
done
exit 0
