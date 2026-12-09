#!/bin/sh
# backupninja counts only ^Warning:/^Error: at column 0 of stdout, not the exit code
set -u

BACKUP_TARGET="${BACKUP_TARGET:-/backup}"
BORG_CACHE_DIR="${BORG_CACHE_DIR:-/backup/borg-cache}"
export BORG_RELOCATED_REPO_ACCESS_IS_OK=yes
export BORG_UNKNOWN_UNENCRYPTED_REPO_ACCESS_IS_OK=yes

me=$(hostname)

is_container_id() {
    printf '%s' "$1" | grep -Eq '^([0-9a-f]{12}|[0-9a-f]{64})$'
}

# Epoch second this container started; empty when unknown.
container_start() {
    proc=${BORG_PROC_ROOT:-/proc}
    btime=$(sed -n 's/^btime //p' "$proc/stat" 2>/dev/null)
    # comm may hold spaces and parentheses: cut up to the last ") ", starttime is then field 20
    ticks=$(sed 's/.*) //' "$proc/1/stat" 2>/dev/null | awk '{print $20}')
    case "$btime$ticks" in '' | *[!0-9]*) return ;; esac
    [ -n "$btime" ] && [ -n "$ticks" ] || return
    hz=$(getconf CLK_TCK 2>/dev/null) || hz=100
    case "$hz" in '' | 0 | *[!0-9]*) hz=100 ;; esac
    echo $((btime + ticks / hz))
}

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

start=$(container_start)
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
    why="from a previous container"
    left="container $host"
    if [ "$host" = "$me" ]; then
        # borg clears dead locks of this host, but not after a restart: the node id and pids change
        is_container_id "$host" && [ -n "$start" ] || continue
        mtime=$(stat -c %Y "$lockdir/$owner" 2>/dev/null)
        case "$mtime" in '' | *[!0-9]*) continue ;; esac
        [ "$mtime" -lt "$start" ] || continue
        why="before this container restarted"
        left="this container before it restarted"
    fi
    repo=$(repo_for "$dir")
    if [ -z "$repo" ]; then
        echo "Warning: borg lock $lockdir held by $owner and its repository is unknown; left in place"
        continue
    fi
    case "$done_repos" in *" $repo "*) continue ;; esac
    done_repos="$done_repos$repo "

    # Only a previous container of this service is known to be gone: another
    # named host may still be writing to a shared target.
    if ! is_container_id "$host"; then
        echo "Warning: borg repository $repo is locked by $owner, which is not a previous backupninja container; break it by hand once that host no longer uses it"
        continue
    fi
    if borg_running; then
        echo "Warning: borg repository $repo is locked by $owner $why; left in place while a borg process is running"
        continue
    fi
    if out=$(borg break-lock "$repo" 2>&1); then
        echo "Warning: Removed stale borg lock on $repo left by $left (no borg process running)"
    else
        echo "Error: could not remove stale borg lock on $repo left by $left: $out"
    fi
done
exit 0
