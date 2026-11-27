# RethinkDB audit tools

What each service of the stack reads and writes in RethinkDB, to keep the per-table permissions of
`docker/db/provision.py` (`TABLES`) in step with the code. RethinkDB keeps no query log, so there are two
complementary ways to look, and the permissions must cover the union of both, never the intersection.

## `tables_static.py`: what the code names

```sh
python3 sysadm/rethinkdb-audit/tables_static.py . tables.json
```

Reads every source tree of the stack: Python with `ast` (chains that start at `r.table("x")`), Go with a regular
expression from `r.Table("x")` to the end of the query. Each table comes out as `r`, `w`, `c:<operation>` or `feed`.
A table whose name is computed at run time is reported as `<dynamic>`, and a service that goes through
`isardvdi_common` shows only its own tree: those need the capture. `docker/storage/tests/test_rethinkdb_table_permissions.py`
runs the same analysis and fails when the matrix and the code of a narrow service drift apart.

## `reql_sniff.py`: what the services really send

```sh
sudo nsenter -t $(docker inspect -f '{{.State.Pid}}' isard-db) -n \
  python3 sysadm/rethinkdb-audit/reql_sniff.py eth0 <seconds> capture.json
```

Listens on port 28015 from inside the network namespace of `isard-db`, where every query goes by, decodes each one
and records its tables and operations per client address, which `docker network inspect` turns into a service
name. It only reads packets. It cannot see a changefeed opened before it started: `rethinkdb.jobs` lists those, with
the user that opened them.

Capture over a full start of the stack, `make test-integration`, `make test-e2e` and a day of scheduled jobs before
narrowing a service that goes through `isardvdi_common`.
