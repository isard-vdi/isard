# syntax=docker/dockerfile:1.20

FROM debian:12-slim@sha256:96e378d7e6531ac9a15ad505478fcc2e69f371b10f5cdf87857c4b8188404716 AS ovmf
# ovmf from a frozen Debian snapshot + hash-pinned virt-firmware: the enrolled
# varstore stays byte-reproducible even when the live Debian mirror moves on.
RUN rm -f /etc/apt/sources.list.d/debian.sources && \
    printf '%s\n' \
      'deb [check-valid-until=no] http://snapshot.debian.org/archive/debian/20250401T000000Z/ bookworm main' \
      'deb [check-valid-until=no] http://snapshot.debian.org/archive/debian-security/20250401T000000Z/ bookworm-security main' \
      > /etc/apt/sources.list && \
    apt-get -o Acquire::Check-Valid-Until=false update && \
    apt-get -o Acquire::Check-Valid-Until=false install -y --no-install-recommends \
      ovmf=2022.11-6+deb12u2 python3 python3-pip && \
    rm -rf /var/lib/apt/lists/*
COPY docker/hypervisor/firmware/ /firmware-src/
RUN pip3 install --break-system-packages --no-cache-dir --require-hashes \
      -r /firmware-src/requirements-firmware.txt
# generate-isard-vars.sh enrolls the keys and fails the build on a bad varstore.
RUN bash /firmware-src/generate-isard-vars.sh

FROM alpine:3.24@sha256:28bd5fe8b56d1bd048e5babf5b10710ebe0bae67db86916198a6eec434943f8b AS mdevctl-build
ARG ALPINE_MIRROR
RUN if [ -n "$ALPINE_MIRROR" ]; then sed -i -E "s#https?://dl-cdn.alpinelinux.org/alpine#$ALPINE_MIRROR#" /etc/apk/repositories; fi
RUN apk add --no-cache cargo git make py3-docutils uuidgen
# mdevctl v1.2.0
RUN cd /opt && git clone https://github.com/mdevctl/mdevctl && \
    git -C mdevctl checkout ec4b9a04ce15ad7dccef2dc99b20a53987eb16bc
WORKDIR /opt/mdevctl
RUN CARGO_INCREMENTAL=0 cargo build --release
RUN make install || true

# Patched spice-server. Two defects in the packaged 0.16.0 hit every desktop:
# JPEG compression is silently disabled (spice#97), and the net_test_id==0
# sentinel collides with musl's first rand(), closing the first SPICE viewer of
# each qemu process after 60s. See docker/hypervisor/spice-dev/fix-*.patch.
# Plain alpine, not the python: base the runtime uses: meson needs the pyparsing
# module that py3-parsing installs into Alpine's python3, and the python: image
# shadows that interpreter with its own. Same Alpine release, repos and upgrade as
# the runtime, so the .apk still links against the C libraries the runtime ships.
FROM alpine:3.24@sha256:28bd5fe8b56d1bd048e5babf5b10710ebe0bae67db86916198a6eec434943f8b AS spice-build

RUN echo "@edge http://dl-cdn.alpinelinux.org/alpine/edge/main" >> /etc/apk/repositories && \
    echo "@testing http://dl-cdn.alpinelinux.org/alpine/edge/testing" >> /etc/apk/repositories && \
    echo "@community http://dl-cdn.alpinelinux.org/alpine/edge/community" >> /etc/apk/repositories
ARG ALPINE_MIRROR
RUN if [ -n "$ALPINE_MIRROR" ]; then sed -i -E "s#https?://dl-cdn.alpinelinux.org/alpine#$ALPINE_MIRROR#" /etc/apk/repositories; fi
RUN apk -U upgrade --no-cache
RUN apk add --no-cache alpine-sdk sudo

RUN adduser -D builder && addgroup builder abuild && \
    echo "builder ALL=(ALL) NOPASSWD: ALL" >> /etc/sudoers
USER builder
RUN abuild-keygen -ain

# abuild names the repo after the APKBUILD's grandparent dir, so this lands in
# /home/builder/packages/builder/x86_64/. Moving the dir moves the output path.
COPY --chown=builder:builder docker/hypervisor/spice-dev/ /home/builder/spice/
WORKDIR /home/builder/spice
# apk update is required: the layers above use --no-cache, so no index is left
# on disk and abuild's own `apk add` of the makedepends would find nothing.
# abuild refuses to run as root, which is what the USER above is for, so this
# one command has to reach for privilege.
# hadolint ignore=DL3004
RUN sudo apk update && abuild -r

# Since QEMU 10.2 the iothread event loop runs on io_uring when qemu is built
# against liburing, as Alpine's is. The kernel accounts that idle wait as IO
# wait, so every running desktop adds an entry to procs_blocked and pins
# /proc/pressure/io near 100% — which also makes the storage governor defer
# heavy tasks on any host running storage workers beside qemu. The patch is
# pve-qemu's 0002-fdmon-io_uring-avoid-idle-event-loop-being-accounted, gated on
# IORING_FEAT_NO_IOWAIT. Drop this stage once upstream qemu carries an equivalent.
FROM alpine:3.24@sha256:28bd5fe8b56d1bd048e5babf5b10710ebe0bae67db86916198a6eec434943f8b AS qemu-build
ARG ALPINE_MIRROR
RUN if [ -n "$ALPINE_MIRROR" ]; then sed -i -E "s#https?://dl-cdn.alpinelinux.org/alpine#$ALPINE_MIRROR#" /etc/apk/repositories; fi
RUN apk add --no-cache alpine-sdk git python3 sudo && \
    adduser -D builder && addgroup builder abuild && \
    echo "builder ALL=(ALL) NOPASSWD: ALL" >> /etc/sudoers
USER builder
RUN abuild-keygen -ain
WORKDIR /home/builder
# trim-targets.py cuts the build to the four packages this image installs; stock
# Alpine builds 113, including every foreign-arch target. qemu-modules is kept on
# purpose: the spice, qxl and virtio-gpu modules are the viewer.
#
# Pinned to the aports commit this was built and measured against: the APKBUILD
# is edited below, so an unpinned checkout would move under those edits.
RUN git clone --filter=blob:none --sparse https://gitlab.alpinelinux.org/alpine/aports.git && \
    git -C aports sparse-checkout set community/qemu && \
    git -C aports checkout ec08a958d131be54f6cccc5a5ca9769e07c93d69
COPY docker/hypervisor/qemu-dev/fdmon-noiowait.patch aports/community/qemu/
COPY docker/hypervisor/qemu-dev/trim-targets.py aports/community/qemu/
WORKDIR /home/builder/aports/community/qemu
# Appending the source assignment keeps our patch LAST, after Alpine's own
# liburing.patch, which also touches util/fdmon-io_uring.c. pkgrel is bumped so
# this build outranks the identically-versioned repo package deterministically.
# hadolint ignore=DL3004
RUN printf '\nsource="$source fdmon-noiowait.patch"\n' >> APKBUILD && \
    sed -i 's|^pkgrel=.*|pkgrel=100|' APKBUILD && \
    python3 trim-targets.py && \
    sudo apk update && abuild checksum && abuild -r


# Alpine's libvirt lacks numactl: it fakes the NUMA topology (all cells id 0) and refuses <numatune>.
# Same package with numactl-dev; pkgrel is bumped so it outranks the repo one.
FROM alpine:3.24@sha256:28bd5fe8b56d1bd048e5babf5b10710ebe0bae67db86916198a6eec434943f8b AS libvirt-build
ARG ALPINE_MIRROR
RUN if [ -n "$ALPINE_MIRROR" ]; then sed -i -E "s#https?://dl-cdn.alpinelinux.org/alpine#$ALPINE_MIRROR#" /etc/apk/repositories; fi
RUN apk add --no-cache alpine-sdk git sudo && \
    adduser -D builder && addgroup builder abuild && \
    echo "builder ALL=(ALL) NOPASSWD: ALL" >> /etc/sudoers
USER builder
RUN abuild-keygen -ain
WORKDIR /home/builder
# Pinned to the aports commit of the libvirt the runtime installs (12.3.0-r0).
RUN git clone --filter=blob:none --sparse https://gitlab.alpinelinux.org/alpine/aports.git && \
    git -C aports sparse-checkout set community/libvirt && \
    git -C aports checkout 7df84aafa4a6b9775b2d2f9f8ae772e24f689753
WORKDIR /home/builder/aports/community/libvirt
# hadolint ignore=DL3004
RUN sed -i 's|^pkgrel=.*|pkgrel=100|' APKBUILD && \
    sed -i 's|^makedepends="$|makedepends="\n\tnumactl-dev|' APKBUILD && \
    grep -q numactl-dev APKBUILD && \
    sudo apk update && abuild -r


FROM python:3.14-alpine3.24@sha256:bc62fbcb684904b1bb81a6240041bb60e9c1ee19ddeaf17a6b4297e1cc9c95d2 AS builder
COPY --from=ghcr.io/astral-sh/uv:0.13.6@sha256:af22a52f5eafef3d78e551599d405c02df61919d18028f0cea8eda93bc9986d0 /uv /usr/local/bin/
# UV_PROJECT_ENVIRONMENT pins the venv at the runtime path so the
# venv's hard-coded shebangs keep resolving after the cross-stage COPY.
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/.venv

ARG ALPINE_MIRROR
RUN if [ -n "$ALPINE_MIRROR" ]; then sed -i -E "s#https?://dl-cdn.alpinelinux.org/alpine#$ALPINE_MIRROR#" /etc/apk/repositories; fi
RUN apk add --no-cache build-base cargo git libffi-dev make musl-dev openssl-dev py3-docutils python3-dev uuidgen

WORKDIR /workspace
COPY --parents ./**/pyproject.toml ./uv.lock ./.python-version ./
RUN uv sync --frozen --no-dev --package isardvdi-hypervisor --no-editable --no-install-workspace
COPY . .
RUN uv sync --frozen --no-dev --package isardvdi-hypervisor --no-editable

# Runtime = python:3.14-alpine (Alpine 3.24) with qemu 11 from @edge, which needs
# libspice-server's spice_qxl_gl_scanout2@@SPICE_SERVER_0.16; without that symbol
# qemu cannot load its spice module and every qxl SPICE desktop fails to start
# (8047b99695, caused by a stale hand-built 1.14.3 override). The spice-build stage
# overrides the packaged spice with the SAME upstream 0.16.0 plus local patches, so
# the symbol is preserved. Never override it with a different upstream version.
FROM python:3.14-alpine3.24@sha256:bc62fbcb684904b1bb81a6240041bb60e9c1ee19ddeaf17a6b4297e1cc9c95d2 AS runtime

RUN echo "@edge http://dl-cdn.alpinelinux.org/alpine/edge/main" >> /etc/apk/repositories
RUN echo "@testing http://dl-cdn.alpinelinux.org/alpine/edge/testing" >> /etc/apk/repositories
RUN echo "@community http://dl-cdn.alpinelinux.org/alpine/edge/community" >> /etc/apk/repositories

RUN apk -U upgrade --no-cache

RUN mkdir -p /lib64 && \
    ln -sf /lib/ld-linux-x86-64.so.2 /lib64/ld-linux-x86-64.so.2

# eudev provides the `udevadm` CLI (eudev-libs alone does not). GPU discovery's
# SR-IOV VF cycle settles the kernel with `udevadm settle` after
# `sriov-manage -e` so the new VFs rebind to nvidia before mdev enumeration.
# Without it the settle is skipped and slower cards (e.g. A16 with many VFs)
# time out the VF-bound poll and fall back to a disruptive per-card
# `nvidia-smi -r` bus reset.
RUN apk add --no-cache \
    alsa-lib augeas-libs bash bridge-utils cairo cdparanoia-libs coreutils curl \
    dbus eudev eudev-libs fontconfig freetype fribidi gcompat graphite2 gst-plugins-base \
    gstreamer harfbuzz iproute2 libcap libcrypto3 libdrm libepoxy libffi libgcrypt \
    libgpg-error libjpeg-turbo libogg libpcap libpciaccess libpng libseccomp \
    libtheora libusb libvirt libvirt-common-drivers libvirt-daemon libvirt-qemu \
    libvorbis libx11 libxau libxcb libxdamage libxdmcp libxext libxfixes libxft \
    libxkbcommon libxml2-utils libxrender libxshmfence libxslt libxv libxxf86vm \
    lz4-libs lzo mesa mesa-egl mesa-gbm mesa-gl netcf-libs openssh "openssh-server>=10.3_p1-r2" openssl \
    openvswitch@community=~4.0 opus orc ovmf pango pciutils pixman polkit qemu \
    qemu-img qemu-modules qemu-system-x86_64 rsync shadow snappy speedtest-cli \
    spice-server swtpm tshark usbredir virglrenderer virtiofsd \
    wayland-libs-client wayland-libs-egl wayland-libs-server wireguard-tools

# apk silently falls back to stable's OVS when the tagged repository lacks 4.0.
RUN ovs-vsctl --version | head -1 | grep -qE ' 4\.0\.' \
    || { echo "FATAL: openvswitch is not 4.0.x -- edge moved, revisit the pin" >&2; exit 1; }

# See docker/vpn/Dockerfile: the host wg-quick AppArmor profile attaches by path.
RUN install -D /usr/bin/wg-quick /isard/bin/wg-quick

# Swap in the patched spice-server. The package is named `spice` and declares
# provides=spice-server, so apk replaces it without disturbing qemu's dependency.
COPY --from=spice-build /home/builder/packages/builder/x86_64/ /tmp/spice-apks/
RUN apk add --no-cache --allow-untrusted /tmp/spice-apks/spice-0.16.0-r*.apk && \
    rm -rf /tmp/spice-apks

# Swap in the patched qemu built above (see the qemu-build stage for why).
COPY --from=qemu-build /home/builder/packages/community/ /tmp/qemu-repo/
RUN apk add --no-cache --allow-untrusted --upgrade --repository /tmp/qemu-repo \
        qemu qemu-img qemu-modules qemu-system-x86_64 && \
    rm -rf /tmp/qemu-repo

# Swap in the libvirt built with numactl (see the libvirt-build stage for why).
COPY --from=libvirt-build /home/builder/packages/community/ /tmp/libvirt-repo/
RUN apk add --no-cache --allow-untrusted --upgrade --repository /tmp/libvirt-repo \
        libvirt libvirt-client libvirt-common-drivers libvirt-daemon libvirt-libs \
        libvirt-qemu && \
    rm -rf /tmp/libvirt-repo

RUN /usr/bin/ovsdb-tool create /etc/openvswitch/conf.db
RUN mkdir -pv /var/run/openvswitch/

COPY docker/hypervisor/kvm/qemu-kvm /usr/libexec/qemu-kvm
COPY docker/hypervisor/kvm/qemu-kvm /usr/bin/qemu-kvm
RUN chmod a+x /usr/bin/qemu-kvm
RUN chmod a+x /usr/libexec/qemu-kvm
RUN ln -s /usr/bin/qemu-system-x86_64 /usr/local/bin/qemu-system-x86_64

RUN rm -rf /usr/share/OVMF
COPY --from=ovmf /usr/share/OVMF /usr/share/OVMF
COPY --from=ovmf /usr/share/ovmf/OVMF.fd /usr/share/OVMF

RUN sed -i \
    -e 's|^[#]*PermitRootLogin .*|PermitRootLogin prohibit-password|' \
    -e 's|^[#]*PasswordAuthentication .*|PasswordAuthentication no|' \
    -e 's|^[#]*PubkeyAuthentication .*|PubkeyAuthentication yes|' \
    -e 's|^[#]*KbdInteractiveAuthentication .*|KbdInteractiveAuthentication no|' \
    -e 's|^[#]*ChallengeResponseAuthentication .*|ChallengeResponseAuthentication no|' \
    -e 's|[#]*UsePAM yes|UsePAM yes|g' \
    -e 's|^[#]*Port 22$|Port 2022|' \
    /etc/ssh/sshd_config
# registration rewrites .ssh/authorized_keys, so other services' keys come from a ro mount
RUN sed -i 's|^#*AuthorizedKeysFile.*|AuthorizedKeysFile .ssh/authorized_keys /etc/ssh/isard-authorized-keys/authorized_keys|' /etc/ssh/sshd_config \
    && test "$(grep -c '^AuthorizedKeysFile .ssh/authorized_keys /etc/ssh/isard-authorized-keys/authorized_keys$' /etc/ssh/sshd_config)" = 1
# The control plane ssh-keyscans this sshd on every registration, and OpenSSH 10
# penalises unauthenticated connections per source by default. The host keys are
# only here so that sshd -t can reject an openssh that does not know the option.
RUN echo "PerSourcePenalties no" >> /etc/ssh/sshd_config \
    && ssh-keygen -A >/dev/null && sshd -t \
    && test "$(sshd -T -C user=root,host=localhost,addr=127.0.0.1 | grep -cxE 'permitrootlogin (prohibit-password|without-password)|passwordauthentication no|kbdinteractiveauthentication no|port 2022')" = 4 \
    && rm -f /etc/ssh/ssh_host_*

COPY docker/hypervisor/kvm/50-libvirt.rules /etc/polkit-1/rules.d/50-libvirt.rules
RUN sed -i "/^wheel:x:10:root/c\wheel:x:10:root,qemu" /etc/group
RUN sed -i "/^kvm:x:34:kvm/c\kvm:x:34:kvm,qemu" /etc/group
RUN echo -e 'listen_tls = 0\n \
    listen_tcp = 1\n \
    unix_sock_group = "kvm"' >> /etc/libvirt/libvirtd.conf
RUN echo -e 'spice_listen = "0.0.0.0"\n \
    spice_listen = "0.0.0.0"\n \
    spice_tls = 1\n \
    spice_tls_x509_cert_dir = "/etc/pki/libvirt-spice"\n \
    remember_owner = 0\n \
    dynamic_ownership = 0' >> /etc/libvirt/qemu.conf

RUN mkdir -p /etc/pki/libvirt-spice
RUN mkdir /root/.ssh

COPY docker/hypervisor/networks/ /opt/default_networks

RUN mkdir -p \
    /etc/mdevctl.d \
    /usr/sbin \
    /etc/mdevctl.d/scripts.d/callouts \
    /etc/mdevctl.d/scripts.d/notifiers
COPY --from=mdevctl-build /usr/sbin/mdevctl /usr/sbin/mdevctl

COPY --from=builder /.venv /.venv
# The Python code ships as the installed isardvdi_hypervisor package in /.venv;
# /src only carries the shell/XML assets start.sh and the hooks reference by
# absolute path. Excluding the package dir keeps a second, shadowing copy of it
# off the WORKDIR (cwd precedes site-packages on sys.path).
COPY --exclude=isardvdi_hypervisor docker/hypervisor/src /src
# gpu_probe._load_shared and setup.py load the shared GPU builders / storage-pool
# constant from here BY PATH (isardvdi-common is not a dependency of this
# package), so this copy is load-bearing.
COPY component/_common/src/isardvdi_common /src/isardvdi_common
COPY docker/hypervisor/kvm/hooks /etc/libvirt/hooks

ENV PATH="/.venv/bin:$PATH"
ENV G_MESSAGES_DEBUG=all
WORKDIR /src
CMD ["/src/start.sh"]
