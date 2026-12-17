# IsardVDI System Administration

This directory contains system administration tools and configuration files for IsardVDI.

## Files and Directories

- `upgrade.sh` - Automated upgrade script with comprehensive features
- `migrate-prometheus-to-victoriametrics.sh` - On-demand import of a legacy Prometheus TSDB into VictoriaMetrics (see [Metrics migration](#metrics-migration-prometheus--victoriametrics))
- `template-transfer/` - Port a template (disk + DB docs + card) to another install over SSH (see `template-transfer/README.md`)
- `isardvdi.service` - Systemd service file for running IsardVDI as a system service
- `INSTALL.md` - Installation guide for new deployments
- `hypervisor/` - Hypervisor-specific configuration files
- `hugepages/` - Detect and configure 1G hugepages for GPU desktops
- `psi/` - Check kernel Pressure Stall Information, which the storage task governor uses to back off under load
- `old/` - Legacy upgrade scripts (deprecated, kept for reference)

## Network Configuration

By default, IsardVDI opens the following container ports:

* `80/tcp` - HTTP traffic (redirects to HTTPS) and SPICE video protocol TLS tunnel
* `443/tcp` - HTTPS web interface and HTML5 video protocols
* `443/udp` - WireGuard VPN for user connections
* `4443/udp` - WireGuard VPN for hypervisor connections

Docker handles iptables rules automatically (default Docker behavior), but a properly configured firewall is still essential for security.

## Deployment Architectures

### Single Node Deployment (All-in-One)

For complete single-node installations:
- Uses the default `docker-compose.yml` (all-in-one flavor)
- Contains all services: web interface, engine, hypervisor, database, etc.

### Multi-Node with Internal Hypervisors

When using one public IsardVDI node with internal hypervisors:

**Main IsardVDI node:**
- Uses `web` flavor (creates `docker-compose.web.yml`)
- Publicly accessible on ports 80, 443 (TCP/UDP), 4443 (UDP)

**Internal hypervisors:**
- Use `hypervisor-standalone` flavor (creates `docker-compose.hypervisor-standalone.yml`)
- Require firewall configuration to forward specific ports to the main node

#### Building Different Flavors

Use the build script to create configuration for different deployment types:

```bash
# All-in-one (default)
FLAVOUR=all-in-one bash build.sh

# Web-only (for main node)
FLAVOUR=web bash build.sh

# Standalone hypervisor
FLAVOUR=hypervisor-standalone bash build.sh

# Hypervisor with video services
FLAVOUR=hypervisor bash build.sh
```

#### Firewall Configuration for Internal Hypervisors

Configure firewall zones for secure access:

**Infrastructure Zone** (for internal networks):
```bash
firewall-cmd --permanent --new-zone=infrastructure
firewall-cmd --permanent --zone=infrastructure --add-source=172.31.0.0/21
firewall-cmd --permanent --zone=infrastructure --add-rich-rule='rule family="ipv4" source address="172.31.0.0/21" accept'
```

**Hypervisor Zone** (for main IsardVDI access):
```bash
firewall-cmd --permanent --new-zone=hyper
# Allow specific source IPs (main IsardVDI nodes)
firewall-cmd --permanent --zone=hyper --add-source=172.16.254.200/32
firewall-cmd --permanent --zone=hyper --add-source=172.16.254.201/32

# SSH monitoring port (2022)
firewall-cmd --permanent --zone=hyper --add-rich-rule='rule family="ipv4" source address="172.16.254.200/32" port port="2022" protocol="tcp" accept'
firewall-cmd --permanent --zone=hyper --add-forward-port=port=2022:proto=tcp:toport=2022:toaddr=172.31.255.17

# Video ports (5900-7899)
firewall-cmd --permanent --zone=hyper --add-rich-rule='rule family="ipv4" source address="172.16.254.200/32" port port="5900-7899" protocol="tcp" accept'
firewall-cmd --permanent --zone=hyper --add-forward-port=port=5900-7899:proto=tcp:toport=5900-7899:toaddr=172.31.255.17
```

### Multi-Node with Public Hypervisors

For deployments where each hypervisor has a public IP:

**Main IsardVDI node (web-only):**
- Uses `web` flavor: `FLAVOUR=web bash build.sh`
- Opens: 80/tcp, 443/tcp, 443/udp, 4443/udp

**Public hypervisors:**
- Use `hypervisor` flavor: `FLAVOUR=hypervisor bash build.sh`
- Need SSH monitoring access from main node (port 2022)
- Provide video proxy access (ports 80/443 or custom ports)

Example firewall for public hypervisors:
```bash
firewall-cmd --permanent --new-zone=hyper
firewall-cmd --permanent --zone=hyper --add-source=83.53.72.181/32
firewall-cmd --permanent --zone=hyper --add-rich-rule='rule family="ipv4" source address="83.53.72.181/32" port port="2022" protocol="tcp" accept'
firewall-cmd --permanent --zone=hyper --add-forward-port=port=2022:proto=tcp:toport=2022:toaddr=172.31.255.17
```

### Available Deployment Flavors

The build system supports multiple deployment flavors:

- `all-in-one`: Complete single-node installation (default)
- `web`: Web interface and management services only
- `hypervisor`: Hypervisor with video proxy services  
- `hypervisor-standalone`: Hypervisor without video services
- `video-standalone`: Video proxy services only
- `storage`: Storage services only
- `monitor`: Monitoring services (Grafana, VictoriaMetrics, Loki)
- `web+monitor`: Combined web and monitoring
- `web+storage`: Combined web and storage
- `backupninja`: Standalone backup services

## Upgrade Management

### Automated Upgrades

Use the comprehensive upgrade script:

```bash
# Basic upgrade to latest version
./sysadm/upgrade.sh upgrade

# Upgrade to specific version
./sysadm/upgrade.sh upgrade v14.79.4

# Show changes before upgrading
./sysadm/upgrade.sh show-changes

# Setup automated weekly upgrades
./sysadm/upgrade.sh cron
```

### Upgrade Features

- **Version Management**: Supports version tags and branch names
- **Safety Checks**: Prevents downgrades and validates major version changes
- **Database Backup**: Automatic backup before upgrades
- **Multi-Config Support**: Handles multiple deployment configurations
- **Comprehensive Logging**: Detailed upgrade reports in `/opt/isard-local/upgrade-logs/`
- **Dry-Run Mode**: Preview changes with `show-changes` action

### Legacy Upgrade Scripts

Older upgrade scripts have been moved to the `old/` directory:
- `old/isard-upgrade-cron.sh` - Legacy upgrade script
- `old/pacemaker-upgrade-cron.sh` - Legacy Pacemaker-aware upgrade script

These are kept for reference but are deprecated. Use the new `upgrade.sh` script instead.

## Metrics migration (Prometheus -> VictoriaMetrics)

From the release that switches the metrics backend to VictoriaMetrics, `isard-prometheus`
is gone. After the upgrade **VictoriaMetrics starts empty and collects new metrics from
now on** — no history is lost going forward, but the old Prometheus history is not imported
automatically. `build.sh` only prints a NOTE when it finds a legacy TSDB at
`/opt/isard/stats/prometheus`; it no longer imports in-band, because on a monitor with real
retention the import takes hours and needs disk for the old TSDB, the snapshot and the
imported data at once — unsafe inside the build/upgrade window.

To import the old history, run the migration **on demand, outside the window**:

```bash
# Foreground
sudo bash sysadm/migrate-prometheus-to-victoriametrics.sh

# Background (recommended — it can run for hours)
sudo nohup bash sysadm/migrate-prometheus-to-victoriametrics.sh \
    >./migrate-prometheus-to-victoriametrics.log 2>&1 &
```

- **Idempotent:** guarded by a marker (`/opt/isard/stats/victoriametrics/.migrated-from-prometheus`);
  re-running after a successful migration is a no-op.
- **Retention check:** VictoriaMetrics drops samples older than its retention, so the script
  refuses to start when the Prometheus history is older than the retention the live
  `isard-victoriametrics` runs with. Raise `VICTORIAMETRICS_RETENTION_TIME` in `isardvdi.cfg`
  (then `build.sh` and recreate the container), or pass `--trim-to-retention` to import only
  what the current retention keeps.
- **The original TSDB is never opened:** a throwaway Prometheus (no scrape targets, no
  retention) snapshots a working copy whose blocks are hard links and whose WAL is copied.
- **No downtime:** `vmctl` imports into the running `isard-victoriametrics`, up to the first
  sample it already holds, so the imported history does not overlap the metrics collected
  since the upgrade.
- **Verified before it is marked done:** VictoriaMetrics must report series for a day inside
  the imported range; only then is the old TSDB archived to
  `/opt/isard/stats/prometheus.migrated-<timestamp>` and the marker written. Delete the
  archive once you have verified VictoriaMetrics.
- **Free-space check** before starting (override with `--force`).
- Overrides: `ISARD_DIR` (install dir, default autodetected then `/opt/isard`) and `STATS_DIR`
  (default derived from `monitor.yml`, then `/opt/isard/stats`).

### Published port

On multi-node deployments the metrics and logs backends are published on the infrastructure IP
for the Alloy of the other nodes. Both ports are **kept at `9090`** (the legacy Prometheus port)
and `3100` (Loki), so existing addresses and firewall rules keep working, but both now lead to
the monitor gate (`isard-monitor-gate`, port `8427` inside), which routes by path and asks for a
credential: `isard-writer` may only push, `isard-reader` may only query, `isard-backup` may only
snapshot and flush, and nobody may delete. VictoriaMetrics, Loki and vmalert sit on the internal
`isard-monitor` network, where nothing but the gate reaches them; from the monitor host itself
their container IPs still answer, which is how this script imports. Neither is reachable through
the HTTPS portal: `/victoriametrics`, `/prometheus` and `/loki` answer 404, and people read the
data through Grafana.

### The consulta user (for people)

`isard-consulta` (name in `MONITOR_CONSULTA_USER`, password in `MONITOR_CONSULTA_PASSWORD`) lets Development
read the metrics and logs of an installation without the Grafana credential. Reach the published ports `9090`
(VictoriaMetrics) and `3100` (Loki) through an SSH tunnel to the monitor host, never from outside the
infrastructure network.

- **It can**: everything `isard-reader` can query, Loki live tail included, plus the VictoriaMetrics web UI
  (`GET /vmui` and the static files under it).
- **It cannot**: write or push, snapshot or flush, delete, or reach any other admin path (`/api/v1/admin/...`,
  `/-/reload`, `/config`...): all answer 403. `isard-reader` does not get `/vmui`.
- **Where the password comes from**: `build.sh` generates it (64 hex) on the node that runs apiv4 and writes it
  to `isardvdi.cfg`; only the monitor gate container receives it. Read it from that cfg on the monitor node.
- **Never give a person** the `MONITOR_READ_PASSWORD` (Grafana and isard-stats-go use it) or the
  `MONITOR_WRITE_PASSWORD` (every node's Alloy uses it): hand over the consulta one only.

> **Non-standard monitor layouts (e.g. a hand-built VictoriaMetrics using a `vmdata` volume
> and publishing on a custom port as a remote-write gateway) do NOT match the standard
> `/opt/isard/stats/victoriametrics` bind layout and need a site-specific reconciliation plan
> coordinated with Systems before upgrading — do not rely on this script for them.**

## RethinkDB credentials

RethinkDB asks every connection for a user and a password. Each service has its own user
(`isard_apiv4`, `isard_engine`, ...) with only the permissions its role needs, and `isard-db`
creates or updates them from the `RETHINKDB_*_PASSWORD` keys of `isardvdi.cfg` each time it
starts. Only `isard-db` knows `RETHINKDB_ADMIN_PASSWORD`. The web console is off unless
`USAGE=devel`, and then it acts as admin without asking for a password. The cluster port only
listens inside the container.

- **First start or upgrade:** nothing to do. `build.sh` generates the keys, and `isard-db` sets
  the admin password at start while the database has none, then creates the users. Until that is
  done the container is not healthy and the services wait for it.
- **Query a database without being able to change it:** `isard_consulta` is the account for
  people (Development, support), not for a service. It holds `read` on the `isard` database and
  nothing else: it cannot write, create or drop tables and indexes, read the users, permissions
  or server status, make HTTP requests with `r.http` (it has no global `connect`) or grant
  itself anything. Its password is `RETHINKDB_CONSULTA_PASSWORD` in `isardvdi.cfg` (generated by
  `build.sh`), and only `isard-db` receives it. Read it on the host without printing it in a
  shared log, and connect to `isard-db:28015` as `isard_consulta`. Never hand out `admin` to
  query: it can change and delete everything, and its password opens the users table too.
- **Per-table permissions:** with `RETHINKDB_PERMISSIONS=table` (the default) the services with a narrow job reach
  only the tables listed for them in `docker/db/provision.py`, and `isard-db` keeps those grants in place as the
  engine creates tables. A `ReqlPermissionError` in the log of one of them names the user and the table: add it to
  its list (and see `sysadm/rethinkdb-audit/`), or set `RETHINKDB_PERMISSIONS=role`, `bash build.sh`,
  `docker compose down` and `docker compose up -d` to give every service its role on the whole database again.
  `isard_consulta` is not narrowed: it keeps `read` on the whole database in both modes.
- **Back up by hand:** `docker exec isard-db isard-db-dump` (it takes the `rethinkdb-dump`
  options and logs in as admin without the password reaching the command line).
- **Change a service password:** change it in `isardvdi.cfg`, then `bash build.sh`,
  `docker compose down` and `docker compose up -d`. A plain `up -d` would recreate `isard-db`
  alone, and the engine does not recover from a database restart.
- **Change the admin password:** the admin password in the cfg is only applied while the
  database has none, so change it in the database first (`read` asks for it without echoing):

  ```sh
  read -rs NEW && export NEW
  docker exec -e NEW isard-db /workspace/.venv/bin/python -c "
  import os
  from rethinkdb import r
  c = r.connect('127.0.0.1', 28015, user='admin', password=os.environ['RETHINKDB_ADMIN_PASSWORD'])
  print(r.db('rethinkdb').table('users').get('admin').update({'password': os.environ['NEW']}).run(c))"
  ```

  then in the cfg, and restart as for a service password. Until then `isard-db` reports itself
  unhealthy: its healthcheck still logs in with the old one.
- **Go back to a version without credentials:** remove the admin password before downgrading.
  The service users stay in the database and do no harm:

  ```sh
  docker exec isard-db /workspace/.venv/bin/python -c "
  import os
  from rethinkdb import r
  c = r.connect('127.0.0.1', 28015, user='admin', password=os.environ['RETHINKDB_ADMIN_PASSWORD'])
  print(r.db('rethinkdb').table('users').get('admin').update({'password': False}).run(c))"
  ```

- **Admin password lost** (for example a data directory brought from another installation):
  the `isard-db` log says "The admin password of this database is not RETHINKDB_ADMIN_PASSWORD"
  and the container never becomes healthy. Clear it, then start as usual, which applies the
  password of the cfg again:

  ```sh
  docker compose stop isard-db
  docker compose run --rm --entrypoint isard-db-reset-admin isard-db
  docker compose up -d
  ```

  `isard-db-reset-admin` starts the server once with its web console on the container loopback
  only, where the console asks for no password, and clears the admin password through it.

## Template Transfer

`template_transfer.py` ports an IsardVDI **template** — its flattened qcow2 disk, its
`domains` + `storage` documents and the user card — from one installation to another over
SSH. It is the automated successor to the manual convert+sparsify+scp+reinsert recipe and
the old `dump.py`.

Run it on the **source** host; it only needs `docker`, `ssh` and `rsync` (RethinkDB and
qemu-img work happens inside `isard-storage` via `docker exec`). It is fail-closed: every
pre-flight gate must pass before any write, the source is never modified, and the
destination is never clobbered (rollback on error). Always `--dry-run` first.

```bash
# Preview: run every gate, report what would be pruned, change nothing
./sysadm/template-transfer/template_transfer.py transfer-templates \
    --domains UUID1,UUID2 --remote-host root@dest --remote-user <dest-user-id> --dry-run

# Transfer (LAN profile: fast + resumable)
./sysadm/template-transfer/template_transfer.py transfer-templates \
    --domains UUID1,UUID2 --remote-host root@dest --remote-user <dest-user-id> --fast
```

Both installs must be on **v11.7.13 or newer** (storage refactor). See
[`template-transfer/README.md`](template-transfer/README.md) for the full gate list, the
import normalisation rules and every flag.

## System Service

To run IsardVDI as a systemd service:

```bash
# Copy service file
sudo cp sysadm/isardvdi.service /etc/systemd/system/

# Enable and start service
sudo systemctl daemon-reload
sudo systemctl enable isardvdi
sudo systemctl start isardvdi

# Check status
sudo systemctl status isardvdi
```

## Security Considerations

1. **Firewall**: Always maintain proper firewall rules even with Docker's automatic iptables management
2. **VPN Access**: Configure WireGuard properly for secure remote access
3. **Network Segmentation**: Use appropriate network zones for different access levels
4. **Regular Updates**: Implement automated upgrade monitoring and testing
5. **Backup Strategy**: Regular database backups and configuration backup procedures

For detailed installation instructions, see `INSTALL.md`.
