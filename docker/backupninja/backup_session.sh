#!/bin/sh
# Sourced: tags SESSION_START/END markers with the pass that owns them.

# The start time keeps a reused pid from passing for a dead owner.
backup_session_starttime() {
    [ -r "/proc/$1/stat" ] || return 0
    sed 's/^.*) //' "/proc/$1/stat" 2>/dev/null | cut -d' ' -f20
}

backup_session_ppid() {
    sed 's/^.*) //' "/proc/$1/stat" 2>/dev/null | cut -d' ' -f2
}

# Outermost, not nearest: backupninja may fork per action and both markers must agree.
backup_session_owner() {
    _bs_pid=$1
    _bs_owner=$1
    while [ -n "$_bs_pid" ] && [ "$_bs_pid" -gt 1 ] 2>/dev/null; do
        if [ "$(cat "/proc/$_bs_pid/comm" 2>/dev/null)" = "backupninja" ]; then
            _bs_owner=$_bs_pid
        fi
        _bs_pid=$(backup_session_ppid "$_bs_pid")
    done
    echo "$_bs_owner"
}

# Goes at the end of the marker: the report parser reads the start of the line.
backup_session_tag() {
    _bs_o=$(backup_session_owner "${1:-$$}")
    echo "session=$_bs_o-$(backup_session_starttime "$_bs_o")"
}

backup_session_alive() {
    _bs_p=${1%%-*}
    _bs_t=${1#*-}
    [ -n "$_bs_t" ] && [ "$(backup_session_starttime "$_bs_p")" = "$_bs_t" ]
}
