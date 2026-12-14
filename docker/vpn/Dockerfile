# syntax=docker/dockerfile:1.20

ARG GOLANG_BUILD_IMAGE=golang:1.26.10-alpine3.24@sha256:9ce231b28998b32e116927c61aa5c406183061d4f3f2d61b292c88e7f6bdf7ca

FROM ${GOLANG_BUILD_IMAGE} AS rdpgw-build
WORKDIR /build
COPY go.mod /build
COPY go.sum /build
RUN go mod download
WORKDIR /
COPY pkg /build/pkg
COPY rdpgw /build/rdpgw
WORKDIR /build/rdpgw
RUN CGO_ENABLED=0 go build -o bin/rdpgw cmd/rdpgw/main.go

FROM python:3.14-alpine3.24@sha256:bc62fbcb684904b1bb81a6240041bb60e9c1ee19ddeaf17a6b4297e1cc9c95d2 AS builder
COPY --from=ghcr.io/astral-sh/uv:0.13.6@sha256:af22a52f5eafef3d78e551599d405c02df61919d18028f0cea8eda93bc9986d0 /uv /usr/local/bin/
# UV_PROJECT_ENVIRONMENT pins the venv at the runtime path so the
# venv's hard-coded shebangs keep resolving after the cross-stage COPY.
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/.venv

ARG ALPINE_MIRROR
RUN if [ -n "$ALPINE_MIRROR" ]; then sed -i -E "s#https?://dl-cdn.alpinelinux.org/alpine#$ALPINE_MIRROR#" /etc/apk/repositories; fi
RUN apk add --no-cache \
    autoconf automake build-base git libffi-dev libtool linux-headers \
    musl-dev openssl-dev python3-dev

WORKDIR /workspace
COPY --parents ./**/pyproject.toml ./uv.lock ./.python-version ./
RUN uv sync --frozen --no-dev --package isardvdi-vpn --no-editable --no-install-workspace
COPY . .
RUN uv sync --frozen --no-dev --package isardvdi-vpn --no-editable

# RDP plugin rebuilt with guacd-patches/. 0001 (GUACAMOLE-2221) and 0002 (GUACAMOLE-2255) are
# upstream in 1.6.1 and 0006 (GUACAMOLE-2306) in the unreleased 1.7.0; 0003-0005 are ours and
# are not, so moving to 1.6.1 drops 0001-0002 and keeps rebuilding the plugin with the rest.
FROM python:3.14-alpine3.24@sha256:bc62fbcb684904b1bb81a6240041bb60e9c1ee19ddeaf17a6b4297e1cc9c95d2 AS guacd-rdp-build
ARG GUACAMOLE_SERVER_VERSION=1.6.0
RUN echo "@community http://dl-cdn.alpinelinux.org/alpine/edge/community" >> /etc/apk/repositories
ARG ALPINE_MIRROR
RUN if [ -n "$ALPINE_MIRROR" ]; then sed -i -E "s#https?://dl-cdn.alpinelinux.org/alpine#$ALPINE_MIRROR#" /etc/apk/repositories; fi
RUN apk -U upgrade --no-cache
RUN apk add --no-cache \
    build-base cairo-dev freerdp2-dev@community libjpeg-turbo-dev libpng-dev \
    libssh2-dev libwebp-dev openssl-dev ossp-uuid-dev pango-dev perl
ADD --checksum=sha256:8bc45675da96d7b6f39728160181e3d4ff3c08f460f6d26de5805b642bf13f2b \
    https://archive.apache.org/dist/guacamole/${GUACAMOLE_SERVER_VERSION}/source/guacamole-server-${GUACAMOLE_SERVER_VERSION}.tar.gz /build/
COPY docker/vpn/guacd-patches /build/patches
WORKDIR /build
RUN tar xzf guacamole-server-${GUACAMOLE_SERVER_VERSION}.tar.gz
WORKDIR /build/guacamole-server-${GUACAMOLE_SERVER_VERSION}
RUN for p in /build/patches/*.patch; do patch -p1 --forward -F0 < "$p" || exit 1; done
RUN CFLAGS="-Wno-error" ./configure --prefix=/usr --sysconfdir=/etc --localstatedir=/var \
    --disable-static --with-ssl --with-pango --with-terminal --with-rdp --with-ssh --with-webp \
    --without-vnc --without-telnet --without-websockets --without-winsock
RUN make -j"$(nproc)"
COPY docker/vpn/rdp-auth-check /build/rdp-auth-check
RUN gcc -O2 -Wall -Werror -o /build/rdp-auth-check/rdp-auth-check /build/rdp-auth-check/rdp-auth-check.c \
    $(pkg-config --cflags --libs freerdp2 freerdp-client2 winpr2)

FROM python:3.14-alpine3.24@sha256:bc62fbcb684904b1bb81a6240041bb60e9c1ee19ddeaf17a6b4297e1cc9c95d2 AS runtime
RUN echo "@edge http://dl-cdn.alpinelinux.org/alpine/edge/main" >> /etc/apk/repositories
RUN echo "@testing http://dl-cdn.alpinelinux.org/alpine/edge/testing" >> /etc/apk/repositories
RUN echo "@community http://dl-cdn.alpinelinux.org/alpine/edge/community" >> /etc/apk/repositories
RUN apk -U upgrade --no-cache
# @community (edge) is load-bearing here: Alpine stable also ships guacamole, so dropping
# it silently downgrades guacd 1.6 -> 1.5.5 and breaks RDP Browser against the 1.6 client.
RUN apk add --no-cache \
    conntrack-tools dnsmasq guacamole-server@community \
    guacamole-server-dev@community guacamole-server-rdp@community \
    iptables libffi openssl \
    openvswitch@community=~4.0 wireguard-tools

# apk silently falls back to stable's OVS when the tagged repository lacks 4.0.
RUN ovs-vsctl --version | head -1 | grep -qE ' 4\.0\.' \
    || { echo "FATAL: openvswitch is not 4.0.x -- edge moved, revisit the pin" >&2; exit 1; }

RUN apk info -v | grep -qx 'guacamole-server-rdp-1\.6\.0-r[0-9]*' \
    || { echo "guacamole-server-rdp is no longer 1.6.0: re-check guacd-patches/" >&2; exit 1; }
COPY --from=guacd-rdp-build /build/guacamole-server-1.6.0/src/protocols/rdp/.libs/libguac-client-rdp.so.0.0.0 /usr/lib/
COPY --from=guacd-rdp-build /build/rdp-auth-check/rdp-auth-check /usr/local/bin/

# The host AppArmor profile attaches to /usr/bin/wg-quick and Docker does not
# namespace AppArmor, so we call a copy the profile does not match.
RUN install -D /usr/bin/wg-quick /isard/bin/wg-quick

RUN /usr/bin/ovsdb-tool create /etc/openvswitch/conf.db
RUN mkdir -pv /var/run/openvswitch/
COPY docker/vpn/ovs /ovs

ENV XTABLES_LIBDIR=/usr/lib/xtables
RUN ln -s /usr/sbin/iptables /sbin/iptables

COPY --from=builder /.venv /.venv
COPY docker/vpn/dnsmasq-hook /dnsmasq-hook
COPY docker/vpn/run.sh /
COPY --from=rdpgw-build /build/rdpgw/bin/rdpgw /rdpgw
ENV PATH="/.venv/bin:$PATH"
WORKDIR /
CMD ["sh", "run.sh"]
