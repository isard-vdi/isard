# isard-grafana-alloy

Metrics, logs and profiling collector. `run.sh` copies the always-on files into
`/etc/alloy` and adds the optional ones when their key is set:

| File | Copied when |
|---|---|
| `config.alloy`, `logs.alloy`, `metrics.alloy` | always |
| `profiling.alloy` | `PYROSCOPE_EBPF=true` |
| `faro.alloy` | `FARO_ENABLED=true` |
| `debug.alloy` | `LOG_LEVEL=debug` |
| `journal.alloy` | always, unless `HOST_JOURNAL_LOGS=false` |
| `cluster.alloy` | `HA_CLUSTER_EXPORTER_ENABLED=true`: scrapes the `ha_cluster_exporter` of the host, port 9664 |
| `central.alloy` | `CENTRAL_SENDER` (build.sh: `CENTRAL_METRICS_URL` set and the `monitor` part composed) and the token file |

Alloy has no conditionals in its config language, so this copy-per-key pattern in
`run.sh` is how a collector gets gated. A config change needs only a container
restart: the directory is bind-mounted, not baked into an image.

## Host journal

`journal.alloy` ships the host's systemd journal as `{job="journal"}` with `unit`,
`level` and `transport` labels. The faults that explain an outage of the host itself
are only there, never in a container log: a hung NIC queue (`NETDEV WATCHDOG`),
iSCSI sessions dropping (`detected conn error`), an NFS server not responding, hung
tasks, OOM kills, a cluster resource moving.

- **Paths:** the default journal locations are read, so it works with a persistent
  journal (`/var/log/journal`, through the `/var/log` bind) and with a volatile one
  (`/run/log/journal`, through `/var/run`, which is `/run` in the image). libsystemd
  opens only the journal directory named after the machine id, so the compose binds
  the host's `/etc/machine-id`: without it the source starts healthy and reads
  nothing.
- **Allow-list, not deny-list:** the kernel plus the units named in the relabel
  rule. `sshd`, `sudo` and `systemd-logind` stay on the host on purpose: they name
  people. Adding a unit for every installation means adding it to the regex; a
  unit only one host runs goes in `HOST_JOURNAL_EXTRA_UNITS` instead (comma or
  space separated, a bare name means `<name>.service`), which `run.sh` turns into
  an extra alternative of the same rule. Invalid names are logged and skipped.
  `nvidia-vgpu-mgr` is there
  because it is the only place that says a vGPU was disabled at start (a guest
  driver older than the host accepts): the desktop boots without its GPU and
  nothing else records it.
- **Dropped:** firewall per-packet kernel lines (`[UFW …]`, `IN=… OUT=… SRC=`),
  which carry client IPs and can be thousands per minute on a public host, plus
  lines containing any of the `|`-separated texts in `HOST_JOURNAL_EXTRA_DROP`.
  `run.sh` escapes them into the drop expression: they are plain text on purpose,
  because a regex that does not compile stops the whole collector, metrics included.
- **Rate limit:** 20 lines/s with a burst of 200, so a kernel stuck in a loop cannot
  flood Loki; the first lines are the useful ones.
- **Off switch:** `HOST_JOURNAL_LOGS=false` (the file is removed on the next start).

## Viewer latency

`loki.process "viewer_latency"` reads the HAProxy JSON lines of `isard-portal` and
`isard-video` that carry a `viewer` field (`novnc`, `rdp-browser`, `spice`,
`rdp-gateway`) and exports `viewer_client_rtt_seconds` (histogram),
`viewer_connections_total`, `viewer_slow_connections_total` (RTT above
`VIEWER_SLOW_RTT_MS`, 120 by default), `viewer_aborted_total`,
`viewer_retransmits_total` and `viewer_lost_total`.

- **Separate component:** `stage.metrics` labels a metric with every label the entry
  has at that point, so the pipeline keeps only `viewer`, `frontend` and `backend`.
  Doing that inside `loki.process "containers"` would strip the same labels from
  Loki; `containers` forwards a copy instead, and `viewer_latency` forwards nothing.
- **Names:** Alloy prefixes them with `loki_process_custom_` and they are stored that
  way, which is how the central contract selects them; the `alloy_self` relabel only
  removes the `component_*` labels.
- **RTT:** the inner HTTP line's `client_rtt_ms` (RTT at connection start, passed
  through a PROXY v2 TLV) and, for the RDP gateway, the outer line's `rtt_ms`. A
  line is written when the connection closes.
- **Retransmits and lost packets** exist only on the outer TCP line, so only
  `spice` and `rdp-gateway` have them; browser viewers share the portal TLS
  connection with the web.

## Collector policy

The `set_collectors` lists in `metrics.alloy` are not "everything node_exporter
offers": every entry must have a consumer in `docker/grafana/dashboards` or
`docker/vmalert/rules`, and must be cheap enough to run on every host of every
installation. Grep before adding one, and add its panel in the same change — a
collector nobody queries is pure cost, and a panel with no collector reads as a
broken dashboard.

Deliberately left out, with their panels removed: `arp`, `interrupts` (per-CPU ×
per-IRQ, hundreds of series), `processes` (walks every `/proc/<pid>`, which undoes
the work done to keep this container cheap at rest), `sockstat`, `softnet`,
and `powersupplyclass` — server
boards expose no `/sys/class/power_supply`, so on real hardware it is silent.

### Why there are four unix exporters

The container has its own network namespace, so anything the kernel serves from
`/proc/net` — `netdev`, `netstat`, `conntrack`, `sockstat`, `softnet`, `arp`,
`nfs`, `nfsd` — describes the container and not the host. The compose runs this
container with `pid: host`, so PID 1 is the host init and **`/proc/1/net` is the
host namespace**; those collectors therefore live in exporters with
`procfs_path = "/proc/1"` and reach the real interfaces, sockets and RPC counters.
From the container namespace the nfsd request counter reads 0 for ever while the
thread count is the host's, which is what `NfsServerCounterFlat` looks for.

There are two of these only because `nfs` and `nfsd` emit about 190 series of
which three have a consumer: the third exporter keeps
`node_nfsd_server_rpcs_total`, `node_nfsd_server_threads` and
`node_nfs_rpc_retransmissions_total` and drops the rest before remote write. Its
series carry `job="node_exporter_host_nfs"`; the first two keep the exporter's
`job="integrations/unix"`.

The fourth runs `systemd` alone, every 2 minutes: it makes one D-Bus call per
service and emits five states per unit. It reaches the host's systemd through the
`/var/run` bind and keeps only `node_systemd_unit_state{state="failed"}`, which
`HostUnitFailed` reads, and whether the collector worked, which
`HostUnitsNotReadable` reads. Its series carry `job="node_exporter_host_systemd"`.

Keep the split when adding a collector: per-namespace ones go in the second
exporter (or the third, adding the series to its keep list), everything else in
the first. Putting the same collector in two produces duplicate series — `lo`
exists in every namespace.

`netclass` is the exception that stays in the first: it reads the bind-mounted
host `/sys`, so it already sees the real interfaces — it does still report every
bridge and veth the container runtime creates, which is churn worth filtering
separately. Mount-namespace collectors
(`mountstats`) see whatever is propagated through the `/:/rootfs:ro,rslave` bind.
Everything else (`cpu`, `meminfo`, `diskstats`, `filesystem`, `hwmon`, `vmstat`,
`timex`, …) is namespace-independent.

## Host textfile metrics

The `textfile` collector reads `*.prom` files from the host directory
`/opt/isard-local/stats/node-exporter` (bound to `/var/lib/node-exporter`). It is
the channel for metrics produced outside the containers, with no Alloy change:
a host agent writes the file atomically (temporary file in the same directory,
then `rename`) and the series ship with every other node metric, labelled with
this host's `domain`.

The UPS (SAI) metrics come this way: a host-side source reads the UPS and
writes `ups.prom` with `ups_*` gauges (and one counter,
`ups_input_line_bads_total`) labelled `ups` and `node`. Any UPS works. The usual
source is NUT: a periodic dump of `upsc` that keeps the UPS-MIB names and adds
`ups_nut_up`, `ups_nut_low_battery` and `ups_nut_forced_shutdown`; the
`isardvdi-sais` controller in the same GitLab group writes the same names
without the `ups_nut_*` ones. `ups_value_unreliable{object,reason}` marks the
values a card reports wrongly; the dashboard hides them and no alert uses
them. Their consumers are the "UPS / SAI" dashboard
(`docker/grafana/dashboards/Hypervisors/ups.json`) and the Grafana alerts in
`docker/grafana/alerting/ups.yaml`. A standard NUT exporter works too: the
alerts also read `network_ups_tools_ups_status{flag}`, `network_ups_tools_battery_runtime`
and `network_ups_tools_battery_runtime_low`. Nothing appears on installs without a UPS
source. A file the agent stopped refreshing keeps being exported with its
last values, so a producer should carry its own timestamp gauge
(`ups_last_poll_timestamp_seconds` here) for a staleness alert.

## Fans and temperatures

In-band via the `hwmon` and `thermal_zone` collectors, which read the host `/sys`
bind mount: `node_hwmon_temp_celsius`, `node_hwmon_temp_crit_celsius`,
`node_cooling_device_cur_state`. No dependencies, no credentials, works on every
host — but **`hwmon` exposes temperatures only: fan RPM comes from the BMC**. On a
server board measured for this, the five chips (CPU package, both NVMe, both NIC
ASICs) yielded seventeen temperature inputs and **zero fan inputs**. A virtual
machine has none of it, so expect silence there and readings only on bare metal.

## Disks, BMC and GPU

`run.sh` runs `hw-stats.sh` in the background, unless `HW_STATS_ENABLED=false`. It
writes `isardvdi_hw_{smart,ipmi,gpu}.prom` into the textfile directory, with the
names of `smartctl_exporter`, `ipmi_exporter` and `nvidia_gpu_exporter`, and
writes nothing for hardware the host does not have.

| Probe | Every | Runs when | Command |
|---|---|---|---|
| `smart` | hour | `smartctl --scan` lists disks | `smartctl -i -H -A`, never waking a disk in standby |
| `ipmi` | 5 minutes | `/dev/ipmi0` exists | FreeIPMI in-band through the kernel driver, no BMC credentials |
| `gpu` | minute | the NVIDIA driver is already loaded | the host's own `nvidia-smi`, through `/rootfs` |

The arguments are fixed and nothing received from the network reaches them. A
probe that gets no answer removes its file, so no old value stays behind; a BMC
that does not answer reports `ipmi_up 0`.

Setting the BMC fan profile is a host operation, not a monitoring one; on
Supermicro boards it is `ipmitool raw 0x30 0x45 0x01 0x02` for the optimized
profile and `ipmitool raw 0x30 0x45 0x00` to read the current one.
