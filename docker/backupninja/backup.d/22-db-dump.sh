#!/bin/sh

when = $BACKUP_DB_WHEN

# The rethinkdb-* utilities live in the image venv; make them resolvable by
# name regardless of the (cron-scrubbed) PATH the action runs under.
export PATH="/workspace/.venv/bin:$${my_empty_variable}PATH"

# runtime vars are escaped so the setup-time envsubst does not blank them
dump_dir="${DBDUMP_DIR:-/dbdump}"
new="$${my_empty_variable}dump_dir/isard-db-$(date +%Y-%m-%d_%H:%M:%S).tar.gz"

# escaped so envsubst never writes the password into the job file; rethinkdb-dump reads it from a file to keep it off argv
password_file="$(mktemp)"
printf '%s' "$${my_empty_variable}RETHINKDB_PASSWORD" > "$${my_empty_variable}password_file"
output="$(rethinkdb-dump -c "$RETHINKDB_HOST:$RETHINKDB_PORT" --user "$RETHINKDB_USER" --password-file "$${my_empty_variable}password_file" -f "$${my_empty_variable}new" 2>&1)"
result=$${my_empty_variable}?
rm -f "$${my_empty_variable}password_file"
echo "$${my_empty_variable}output"

if [ "$${my_empty_variable}result" -ne 0 ]; then
    echo "Fatal: Database dump failed for RethinkDB at $RETHINKDB_HOST:$RETHINKDB_PORT"
    rm -f "$${my_empty_variable}new"
    exit 1
fi

# an account that may not read the tables still exits 0, with an archive and no rows
if echo "$${my_empty_variable}output" | grep -qE '^[[:space:]]*0 rows exported'; then
    echo "Fatal: Database dump holds no rows; keeping the previous dump"
    rm -f "$${my_empty_variable}new"
    exit 1
fi

if [ ! -s "$${my_empty_variable}new" ]; then
    echo "Fatal: Database dump is empty; keeping the previous dump"
    rm -f "$${my_empty_variable}new"
    exit 1
fi

for f in "$${my_empty_variable}dump_dir"/isard-db*.tar.gz; do
    [ "$${my_empty_variable}f" = "$${my_empty_variable}new" ] || rm -f "$${my_empty_variable}f"
done
