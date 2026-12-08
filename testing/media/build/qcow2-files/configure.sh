#!/bin/sh
# SPDX-License-Identifier: AGPL-3.0-or-later
# In-chroot setup run by build-qcow2.sh; $1 is the fixed-salt crypt hash for isard,
# $2 the image version and $3 the UUID of the ext4 data partition.
# Must stay deterministic: no timestamps, no randomness, no network.
set -eu
HASH="$1"; VERSION="${2:-v3}"; DATA_UUID="$3"

mkdir -p /usr/local/sbin /etc/init.d /etc/isard /data
echo isard-test > /etc/hostname
# Local hostname: xauth/sesman resolve it per session and a silent DHCP DNS costs 10 s each.
printf '127.0.0.1\tlocalhost localhost.localdomain\n127.0.1.1\tisard-test\n::1\t\tlocalhost localhost.localdomain\n' > /etc/hosts
echo "$VERSION" > /etc/isard/version

# --- Identity: public test credentials isard / pirineus (the default IsardVDI
#     guest credentials in the codebase). xrdp authenticates PAM against this.
adduser -D -u 1000 -s /bin/sh -g IsardVDI isard
awk -v h="$HASH" -F: 'BEGIN{OFS=":"} $1=="isard"{$2=h;$3=20000} {print}' /etc/shadow > /etc/shadow.n
mv /etc/shadow.n /etc/shadow; chmod 600 /etc/shadow
sed -i 's#^root:[^:]*:#root:!:#' /etc/shadow

# --- isard-rw: make the writable dirs writable over the read-only erofs root by
#     overlaying each with a tmpfs upper (in /run). Runs in sysinit, before any
#     service reads or writes /etc, /var, /home or /root.
cat > /etc/init.d/isard-rw <<'EOF'
#!/sbin/openrc-run
description="tmpfs overlays for the writable dirs over the read-only erofs root"
depend() { need dev; before bootmisc hostname syslog isard-net isard-ipbanner isard-data xrdp xrdp-sesman; keyword -timeout; }
start() {
    ebegin "Overlaying /etc /var /home /root with tmpfs"
    for d in /etc /var /home /root; do
        u="/run/rw${d}/u"; w="/run/rw${d}/w"
        mkdir -p "$u" "$w"
        mount -t overlay overlay -o "lowerdir=$d,upperdir=$u,workdir=$w" "$d" || return 1
    done
    # erofs is built --all-root, so the isard HOME is root-owned on the lower.
    # Hand it back now that /home is writable, or the RDP session (uid 1000) can't
    # write .Xauthority and xorgxrdp's Xorg :10 dies waiting for RandR outputs.
    chown -R isard:isard /home/isard 2>/dev/null || true
    # Probe logs readable through guest-exec; /run/user/1000 is the session the
    # engine's notifier walks to find who to notify.
    install -d -m 1777 /run/isard
    for f in input.log notify.log audio.log; do : > "/run/isard/$f"; chmod 666 "/run/isard/$f"; done
    install -d -m 700 -o isard -g isard /run/user/1000
    eend 0
}
EOF
chmod +x /etc/init.d/isard-rw
rc-update add isard-rw sysinit

cat > /etc/fstab <<'EOF'
tmpfs /tmp     tmpfs rw,nosuid,nodev,mode=1777 0 0
tmpfs /dev/shm tmpfs rw,nosuid,nodev,mode=1777 0 0
EOF

# --- DHCP on every ethernet NIC (default NAT NIC + the isard-vpn wireguard
#     overlay), applying the DHCP MTU (1386 on the overlay). No DNS needed.
#     -O staticroutes (DHCP option 121) installs the overlay's 10.0.0.0/14-via-
#     10.2.0.1 return route, so replies to user-VPN clients skip the NAT default.
cat > /etc/init.d/isard-net <<'EOF'
#!/sbin/openrc-run
description="DHCP on every ethernet NIC (incl. the isard-vpn wireguard overlay)"
depend() { need isard-rw; after bootmisc; provide net; }
start() {
    ebegin "Bringing up every ethernet NIC with DHCP"
    for d in /sys/class/net/eth*; do
        [ -e "$d" ] || continue
        n=${d##*/}; ip link set "$n" up
        udhcpc -i "$n" -b -t 6 -A 3 -p "/run/udhcpc.$n.pid" -O staticroutes -x hostname:isard-test >/dev/null 2>&1 || true
    done
    eend 0
}
stop() { for p in /run/udhcpc.eth*.pid; do [ -e "$p" ] && kill "$(cat "$p")" 2>/dev/null; done; return 0; }
EOF
chmod +x /etc/init.d/isard-net
rc-update add isard-net default

# --- IP banner to the serial (ttyS0, which IsardVDI logs) and video consoles.
cat > /usr/local/sbin/isard-ipbanner <<'EOF'
#!/bin/sh
banner() {
    nl='
'
    out="==================================================$nl  IsardVDI test desktop $(cat /etc/isard/version 2>/dev/null) is UP  (user: isard)$nl"
    for d in /sys/class/net/*; do
        n=${d##*/}; [ "$n" = lo ] && continue
        ip=$(ip addr show "$n" 2>/dev/null | awk '/inet /{printf "%s,",$2}')
        out="$out  $n  ip ${ip:-none}  mac $(cat "$d/address" 2>/dev/null)  mtu $(cat "$d/mtu" 2>/dev/null)$nl"
    done
    out="$out==================================================$nl"
    for c in /dev/tty0 /dev/ttyS0 /dev/console; do [ -w "$c" ] && printf '%s' "$out" > "$c" 2>/dev/null || true; done
}
if [ "${1:-}" = "--watch" ]; then
    last=""
    while :; do now=$(ip -o addr 2>/dev/null); [ "$now" != "$last" ] && { banner; last="$now"; }; sleep 60; banner; done
else banner; fi
EOF
chmod +x /usr/local/sbin/isard-ipbanner
cat > /etc/init.d/isard-ipbanner <<'EOF'
#!/sbin/openrc-run
description="IsardVDI IP banner to serial and video consoles"
command="/usr/local/sbin/isard-ipbanner"
command_args="--watch"
command_background=true
pidfile="/run/isard-ipbanner.pid"
depend() { after isard-net; }
EOF
chmod +x /etc/init.d/isard-ipbanner
rc-update add isard-ipbanner default

# --- qemu-guest-agent: IsardVDI reads the guest IP through it.
rc-update add qemu-guest-agent default 2>/dev/null || true

# --- Minimal console X on the QXL framebuffer so the SPICE viewer shows an
#     image. tty1 auto-logs in as root (/root is a writable overlay) and runs
#     startx; .xinitrc paints a background and keeps a terminal open.
cat > /usr/local/sbin/isard-autologin <<'EOF'
#!/bin/sh
exec /bin/login -f root
EOF
chmod +x /usr/local/sbin/isard-autologin
sed -i 's#^tty1::respawn:.*#tty1::respawn:/sbin/getty -n -l /usr/local/sbin/isard-autologin 38400 tty1 linux#' /etc/inittab
grep -q '^ttyS0::' /etc/inittab || echo 'ttyS0::respawn:/sbin/getty -L 115200 ttyS0 vt100' >> /etc/inittab

cat > /root/.profile <<'EOF'
if [ "$(tty)" = /dev/tty1 ] && [ -z "${DISPLAY:-}" ] && command -v startx >/dev/null; then
    exec startx /etc/isard/xinitrc -- -nolisten tcp vt1 >/dev/null 2>&1
fi
EOF
cat > /etc/isard/xinitrc <<'EOF'
#!/bin/sh
xsetroot -solid "#1b3a5b" 2>/dev/null || true
/usr/local/bin/isard-inputlog :0 >/dev/null 2>&1 &
( xterm -fn fixed -T "IsardVDI test desktop (isard / pirineus)" \
    -e sh -c '/usr/local/sbin/isard-ipbanner; echo; echo "IsardVDI minimal test desktop (console / SPICE)."; exec sh' & ) 2>/dev/null
exec sh -c 'while :; do sleep 3600; done'
EOF
chmod +x /etc/isard/xinitrc

# modesetting drives the QXL framebuffer; disable GLX/glamor so Xorg never
# needs libGL (the llvm/gallium stack is stripped from the image).
mkdir -p /etc/X11/xorg.conf.d
cat > /etc/X11/xorg.conf.d/10-isard.conf <<'EOF'
Section "ServerFlags"
    Option "AutoAddGPU" "off"
EndSection
Section "Module"
    Disable "glx"
    Disable "glamoregl"
EndSection
Section "Device"
    Identifier "qxl0"
    Driver "modesetting"
    Option "AccelMethod" "none"
EndSection
EOF

# --- RDP: xrdp + xorgxrdp. The RDP session (user isard, HOME on the writable
#     /home overlay) reuses the same tiny terminal. PAM auth against isard.
if [ -f /etc/xrdp/startwm.sh ]; then
    cat > /etc/xrdp/startwm.sh <<'EOF'
#!/bin/sh
xsetroot -solid "#1b3a5b" 2>/dev/null || true
/usr/local/bin/isard-inputlog "$DISPLAY" >/dev/null 2>&1 &
( xterm -fn fixed -T "IsardVDI test desktop via RDP (isard)" \
    -e sh -c 'echo "IsardVDI minimal test desktop over RDP. User: isard"; exec sh' & ) 2>/dev/null
exec sh -c 'while :; do sleep 3600; done'
EOF
    chmod +x /etc/xrdp/startwm.sh
fi
# waitforx's first XOpenDisplay can hang its whole 30 s racing a starting Xorg: retry a hung attempt.
if [ -x /usr/libexec/xrdp/waitforx ]; then
    mv /usr/libexec/xrdp/waitforx /usr/libexec/xrdp/waitforx.real
    cat > /usr/libexec/xrdp/waitforx <<'EOF'
#!/bin/sh
i=0; rc=1
while [ $i -lt 5 ]; do
    timeout 6 /usr/libexec/xrdp/waitforx.real "$@"; rc=$?
    case $rc in 0) exit 0 ;; 124|143) i=$((i + 1)) ;; *) exit $rc ;; esac
done
exit $rc
EOF
    chmod +x /usr/libexec/xrdp/waitforx
fi
for svc in xrdp xrdp-sesman sesman; do
    [ -f "/etc/init.d/$svc" ] && rc-update add "$svc" default 2>/dev/null || true
done
# xrdp TLS: Alpine ships an empty certificate=/key_file=. Point xrdp at a
# self-signed cert generated on first boot into the writable /etc overlay
# (kept out of the image -> reproducible, no key committed). A throwaway test
# cert for a public test image, not a secret.
sed -i 's#^certificate=.*#certificate=/etc/xrdp/cert.pem#; s#^key_file=.*#key_file=/etc/xrdp/key.pem#' /etc/xrdp/xrdp.ini 2>/dev/null || true
cat > /etc/init.d/isard-xrdp-cert <<'EOF'
#!/sbin/openrc-run
description="Generate the xrdp TLS cert and RSA keys on first boot (public test image)"
depend() { need isard-rw; before xrdp xrdp-sesman sesman; }
start() {
    ebegin "Generating xrdp TLS certificate and RSA keys"
    [ -s /etc/xrdp/cert.pem ] || openssl req -x509 -newkey rsa:2048 -nodes \
        -keyout /etc/xrdp/key.pem -out /etc/xrdp/cert.pem -days 3650 -subj "/CN=isard-test" >/dev/null 2>&1
    chmod 644 /etc/xrdp/cert.pem /etc/xrdp/key.pem 2>/dev/null
    [ -s /etc/xrdp/rsakeys.ini ] || xrdp-keygen xrdp auto >/dev/null 2>&1
    eend $?
}
EOF
chmod +x /etc/init.d/isard-xrdp-cert
rc-update add isard-xrdp-cert default 2>/dev/null || true

# --- /data: the writable ext4 partition (fsfreeze, consistent-copy tests).
cat > /etc/init.d/isard-data <<EOF
#!/sbin/openrc-run
description="Mount the writable ext4 data partition on /data"
depend() { need isard-rw; after udev-settle; }
start() {
    ebegin "Mounting /data"
    dev=\$(findfs UUID=$DATA_UUID 2>/dev/null)
    [ -n "\$dev" ] && mount -t ext4 -o noatime "\$dev" /data
    eend \$?
}
stop() { umount /data 2>/dev/null; return 0; }
EOF
chmod +x /etc/init.d/isard-data

mkdir -p /usr/local/bin
# --- isard-inputlog: every key/button an X server receives (XI2 raw), timestamped, to /run/isard/input.log.
cat > /usr/local/bin/isard-inputlog <<'EOF'
#!/bin/sh
disp="${1:-${DISPLAY:-:0}}"; export DISPLAY="$disp"
out=/run/isard/input.log
i=0; while [ $i -lt 30 ] && ! xinput list >/dev/null 2>&1; do sleep 1; i=$((i+1)); done
xinput list --short 2>/dev/null | sed "s/^/isard-inputlog disp=$disp device /" >> "$out"
tty=""; [ -w /dev/ttyS0 ] && tty=/dev/ttyS0
exec xinput test-xi2 --root 2>/dev/null | awk -v disp="$disp" -v out="$out" -v tty="$tty" '
/^EVENT type/ { ev = $4; gsub(/[()]/, "", ev); want = (ev ~ /^Raw(Key|Button)(Press|Release)$/); next }
want && $1 == "device:" { src = $3; gsub(/[()]/, "", src); next }
want && $1 == "time:" { xt = $2; next }
want && $1 == "detail:" {
    getline up < "/proc/uptime"; close("/proc/uptime"); split(up, u, " ")
    srand(); wall = srand()
    line = sprintf("isard-inputlog disp=%s xtime_ms=%s mono=%s wall=%s %s detail=%s src=%s", disp, xt, u[1], wall, ev, $2, src)
    print line >> out; fflush(out)
    if (tty != "") { print line > tty; fflush(tty) }
    want = 0
}'
EOF

# --- isard-writer: fsync'd files with their sums on /data, verify, write bench.
cat > /usr/local/bin/isard-writer <<'EOF'
#!/bin/sh
D="${ISARD_WRITER_DIR:-/data/writer}"
up() { cut -d' ' -f1 /proc/uptime; }
case "${1:-}" in
write)
    n="${2:?usage: isard-writer write N [KiB]}"; k="${3:-64}"; mkdir -p "$D"; touch "$D/SUMS"
    i=$(wc -l < "$D/SUMS"); end=$((i + n))
    while [ "$i" -lt "$end" ]; do
        i=$((i + 1)); f=$(printf 'f%06d' "$i")
        dd if=/dev/urandom of="$D/$f" bs=1024 count="$k" conv=fsync 2>/dev/null || exit 1
        echo "$(sha256sum "$D/$f" | cut -c1-64)  $f" >> "$D/SUMS"; sync -f "$D/SUMS"
    done
    echo "written=$n total=$i dir=$D" ;;
verify)
    dir="${2:-$D}"
    [ -f "$dir/SUMS" ] || { echo "total=0 good=0 bad=0 missing=0 (no SUMS in $dir)"; exit 2; }
    t=0; g=0; b=0; m=0
    while read -r sum f; do
        t=$((t + 1))
        if [ ! -f "$dir/$f" ]; then m=$((m + 1))
        elif [ "$(sha256sum "$dir/$f" | cut -c1-64)" = "$sum" ]; then g=$((g + 1))
        else b=$((b + 1)); fi
    done < "$dir/SUMS"
    echo "total=$t good=$g bad=$b missing=$m"; [ "$g" -eq "$t" ] ;;
bench)
    n="${2:-100}"; mkdir -p "$D"
    lat() { f="$1/.bench"; t0=$(up); i=0
        while [ $i -lt "$n" ]; do dd if=/dev/zero of="$f" bs=4096 count=1 seek=$i conv=notrunc,fsync 2>/dev/null; i=$((i + 1)); done
        t1=$(up); rm -f "$f"; awk -v a="$t0" -v b="$t1" -v n="$n" 'BEGIN { printf "%.2f", (b - a) * 1000 / n }'; }
    disk=$(lat "$D"); base=$(lat /tmp)
    seq=$(dd if=/dev/zero of="$D/.seq" bs=1048576 count=16 conv=fsync 2>&1 | tail -n 1); rm -f "$D/.seq"
    echo "fsync_4k_writes=$n disk_avg_ms=$disk tmpfs_baseline_avg_ms=$base"
    echo "seq_write_16MiB_fsync: $seq" ;;
clean) rm -rf "$D"; sync -f /data; echo cleaned ;;
*) echo "usage: isard-writer write N [KiB] | verify [DIR] | bench [N] | clean" >&2; exit 64 ;;
esac
EOF

# --- isard-netsvc: iperf3 server, TCP/UDP echo and the isard-diag port on demand, with a time limit.
#     Each connection to the diag port gets one isard-diag run: read without the agent or the hypervisor.
cat > /usr/local/bin/isard-netsvc <<'EOF'
#!/bin/sh
T="${2:-300}"; IP="${ISARD_IPERF_PORT:-5201}"; EP="${ISARD_ECHO_PORT:-7}"; DP="${ISARD_DIAG_PORT:-5202}"
case "${1:-}" in
start)
    "$0" stop >/dev/null 2>&1
    setsid timeout "$T" iperf3 -s -p "$IP" </dev/null >/run/isard/iperf3.log 2>&1 &
    setsid timeout "$T" nc -lk -p "$EP" -e /bin/cat </dev/null >/dev/null 2>&1 &
    setsid timeout "$T" nc -u -lk -p "$EP" -e /bin/cat </dev/null >/dev/null 2>&1 &
    setsid timeout "$T" nc -lk -p "$DP" -e /usr/local/bin/isard-diag </dev/null >/dev/null 2>&1 &
    sleep 1; "$0" status ;;
stop) pkill -f "iperf3 -s -p"; pkill -f "nc -lk -p"; pkill -f "nc -u -lk -p"; echo stopped ;;
status) netstat -lntu 2>/dev/null | grep -E ":($IP|$EP|$DP) " || echo "nothing listening" ;;
*) echo "usage: isard-netsvc start [SECONDS] | stop | status  (iperf3 :$IP, echo tcp/udp :$EP, isard-diag tcp :$DP)" >&2; exit 64 ;;
esac
EOF

# --- isard-diag: where it breaks, in one call (--serial also writes ttyS0).
cat > /usr/local/bin/isard-diag <<'EOF'
#!/bin/sh
{
echo "== isard-diag $(cat /etc/isard/version) uptime=$(cut -d' ' -f1 /proc/uptime)s kernel=$(uname -r)"
echo "== input devices (kernel)"
awk -F= '/^N: Name=/ { n = $2 } /^H: Handlers=/ { print "  " n " -> " $2 }' /proc/bus/input/devices
echo "== input devices (X :0)"; DISPLAY=:0 xinput list --short 2>&1 | sed 's/^/  /'
echo "== udev: $(pidof udevd >/dev/null && echo running || echo NOT running), input db entries $(ls /run/udev/data 2>/dev/null | grep -c '^c13:')"
echo "== nics"
for d in /sys/class/net/*; do n=${d##*/}
    echo "  $n mac=$(cat "$d/address") mtu=$(cat "$d/mtu") state=$(cat "$d/operstate") $(ip -4 -o addr show "$n" | awk '{ printf "%s ", $4 }')"
done
echo "== routes"; ip route | sed 's/^/  /'
echo "== mounts"; awk '$2 ~ /^\/(data|etc|var|home|root|tmp|run)?$/ { print "  " $2 " " $3 " " $1 " " $4 }' /proc/mounts
echo "== data: $(df -k /data 2>/dev/null | awk 'NR == 2 { print $3 "K used of " $2 "K" }')"
echo "== agent: $(pidof qemu-ga >/dev/null && echo running || echo NOT running) $(ls /dev/virtio-ports 2>/dev/null | tr '\n' ' ')"
echo "== services: $(rc-status -s 2>/dev/null | awk '/started/ { printf "%s ", $1 }')"
for svc in dropbear; do echo "  $svc: $(rc-service "$svc" status 2>/dev/null | awk '{ print $NF }')"; done
echo "== listening"; netstat -lntu 2>/dev/null | tail -n +3 | sed 's/^/  /'
echo "== x: Xorg pids $(pidof Xorg)"; tail -n 3 /run/isard/input.log 2>/dev/null | sed 's/^/  /'
} 2>&1 | if [ "${1:-}" = --serial ] && [ -w /dev/ttyS0 ]; then tee /dev/ttyS0; else cat; fi
EOF

# --- notify-send stand-in (no dbus): records who called it and with what.
cat > /usr/bin/notify-send <<'EOF'
#!/bin/sh
printf 'notify-send uptime=%s uid=%s user=%s display=%s dbus=%s args=%s\n' "$(cut -d' ' -f1 /proc/uptime)" \
    "$(id -u)" "$(id -un)" "${DISPLAY:-}" "${DBUS_SESSION_BUS_ADDRESS:-}" "$*" >> /run/isard/notify.log
EOF
chmod +x /usr/local/bin/isard-inputlog /usr/local/bin/isard-writer /usr/local/bin/isard-netsvc \
    /usr/local/bin/isard-diag /usr/bin/notify-send

# --- isard-tone: a generated 500 Hz square-wave WAV on the HDA card (tinyplay's raw mode plays nothing).
cat > /usr/local/bin/isard-tone <<'EOF'
#!/bin/sh
secs="${1:-3}"; f=/tmp/isard-tone.wav; p=/tmp/isard-tone.period
le() { n=$1; i=0; while [ $i -lt "$2" ]; do printf "\\$(printf %03o $((n & 255)))"; n=$((n >> 8)); i=$((i + 1)); done; }
: > "$p"; i=0; while [ $i -lt 48 ]; do printf '\000\040\000\040' >> "$p"; i=$((i + 1)); done
i=0; while [ $i -lt 48 ]; do printf '\000\340\000\340' >> "$p"; i=$((i + 1)); done
i=0; while [ $i -lt 9 ]; do cat "$p" "$p" > "$p.2"; mv "$p.2" "$p"; i=$((i + 1)); done  # 512 periods
len=$(( $(wc -c < "$p") * secs ))
{ printf RIFF; le $((36 + len)) 4; printf 'WAVEfmt '; le 16 4; le 1 2; le 2 2; le 48000 4; le 192000 4; le 4 2; le 16 2
  printf data; le "$len" 4; i=0; while [ $i -lt "$secs" ]; do cat "$p"; i=$((i + 1)); done; } > "$f"
log() { echo "isard-tone uptime=$(cut -d' ' -f1 /proc/uptime) $*" >> /run/isard/audio.log; }
log "start secs=$secs hz=500 card=0 device=0 bytes=$len"
tinyplay "$f" -D 0 -d 0 >/dev/null 2>&1; rc=$?
log "end rc=$rc"; rm -f "$f" "$p"; exit $rc
EOF
chmod +x /usr/local/bin/isard-tone

# --- dropbear: key-only, no root, not started at boot; host keys made on start, never in the image.
cat > /etc/conf.d/dropbear <<'EOF'
DROPBEAR_OPTS="-s -w"
EOF

# --- OpenRC runlevels: the minimum to boot, coldplug, net and shut down.
#     udev, not mdev: Alpine's Xorg finds input devices only through udev.
for s in devfs dmesg udev udev-trigger udev-settle; do rc-update add "$s" sysinit 2>/dev/null || true; done
for s in bootmisc hostname isard-data; do rc-update add "$s" boot 2>/dev/null || true; done
rc-update add local default 2>/dev/null || true
for s in killprocs mount-ro; do rc-update add "$s" shutdown 2>/dev/null || true; done

# --- Determinism / cleanup. Drop install-time-random files so the erofs root is
#     bit-reproducible (xrdp's post-install bakes a RANDOM cert + RSA key; both
#     are regenerated on first boot by isard-xrdp-cert).
rm -rf /var/cache/apk/* /root/.ash_history /var/log/* /var/cache/fontconfig/* 2>/dev/null || true
rm -f /etc/xrdp/rsakeys.ini /etc/xrdp/cert.pem /etc/xrdp/key.pem /etc/resolv.conf 2>/dev/null || true
: > /etc/machine-id 2>/dev/null || true
rm -f /etc/ssh/ssh_host_* /etc/dropbear/dropbear_*_host_key 2>/dev/null || true
for s in dropbear iperf3; do rc-update del "$s" default 2>/dev/null || true; done
