# syntax=docker/dockerfile:1.20

FROM alpine:3.24@sha256:28bd5fe8b56d1bd048e5babf5b10710ebe0bae67db86916198a6eec434943f8b AS backupninja-src
ARG ALPINE_MIRROR
RUN if [ -n "$ALPINE_MIRROR" ]; then sed -i -E "s#https?://dl-cdn.alpinelinux.org/alpine#$ALPINE_MIRROR#" /etc/apk/repositories; fi
RUN apk add --no-cache automake autoconf bash gcc git make
RUN git clone https://gitlab.com/isard/backupninja.git && \
    cd backupninja && \
    git checkout 183b8c30911d9fa96b66c9f5b436813457240f86 && \
    bash ./autogen.sh && bash configure && \
    make && make install

FROM alpine:3.24@sha256:28bd5fe8b56d1bd048e5babf5b10710ebe0bae67db86916198a6eec434943f8b AS builder
COPY --from=ghcr.io/astral-sh/uv:0.13.6@sha256:af22a52f5eafef3d78e551599d405c02df61919d18028f0cea8eda93bc9986d0 /uv /usr/local/bin/
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=auto \
    UV_PYTHON_INSTALL_DIR=/opt/uv/python

ARG ALPINE_MIRROR
RUN if [ -n "$ALPINE_MIRROR" ]; then sed -i -E "s#https?://dl-cdn.alpinelinux.org/alpine#$ALPINE_MIRROR#" /etc/apk/repositories; fi
RUN apk add --no-cache build-base libffi-dev libjpeg-turbo-dev musl-dev openssl-dev zlib-dev

WORKDIR /workspace
COPY --parents ./**/pyproject.toml ./uv.lock ./.python-version ./
RUN uv sync --frozen --no-dev --package isardvdi-backupninja --no-editable --no-install-workspace
COPY . .
RUN uv sync --frozen --no-dev --package isardvdi-backupninja --no-editable

FROM alpine:3.24@sha256:28bd5fe8b56d1bd048e5babf5b10710ebe0bae67db86916198a6eec434943f8b AS runtime
RUN apk -U upgrade --no-cache
RUN apk add --no-cache \
    bash borgbackup~1.4 coreutils curl envsubst flock jq libffi libjpeg-turbo \
    logrotate nfs-utils openssl redis zlib

# Bring the built virtualenv AND its uv-managed Python interpreter, keeping
# the venv at its build path (/workspace/.venv) so the rethinkdb-* console
# script shebangs stay valid. Mirrors docker/db. The previous relocate to
# /.venv left the shebang pointing at a missing /workspace/.venv/bin/python
# and never copied an interpreter, so rethinkdb-dump/-restore were unusable.
COPY --from=builder /opt/uv/python /opt/uv/python
COPY --from=builder /workspace/.venv /workspace/.venv
ENV PATH="/workspace/.venv/bin:$PATH"

COPY --from=victoriametrics/vmbackup:v1.147.0@sha256:911a96ab75fd83f9380ac8021681e978a1a7570409f44f7086d7ba23c0fe61ef /vmbackup-prod /usr/local/bin/vmbackup
COPY --from=victoriametrics/vmrestore:v1.147.0@sha256:4de4c9d1c185638260c0846f55ac0de01311da509bc8dbd0bce878f6cdd3f53c /vmrestore-prod /usr/local/bin/vmrestore

COPY --from=backupninja-src /usr/local/sbin/backupninja /usr/local/sbin/backupninja
COPY --from=backupninja-src /usr/local/sbin/ninjahelper /usr/local/sbin/ninjahelper
COPY --from=backupninja-src /usr/local/etc/backupninja.conf /usr/local/etc/backupninja.conf
COPY --from=backupninja-src /usr/local/lib/backupninja /usr/local/lib/backupninja
COPY --from=backupninja-src /usr/local/share/backupninja /usr/local/share/backupninja
RUN sed -i '/^reportemail =/s/^/#/' /usr/local/etc/backupninja.conf
RUN sed -i '/^reportprom =/s/^/#/' /usr/local/etc/backupninja.conf
RUN sed -i 's|^configdirectory = /etc/backup.d|configdirectory = /usr/local/etc/backup.d|' /usr/local/etc/backupninja.conf
RUN ln -s /usr/local/sbin/backupninja /etc/periodic/hourly/backupninja
RUN ln -s /workspace/.venv/bin/isardvdi-backupninja-metrics /etc/periodic/15min/backupninja-metrics

COPY docker/backupninja/run.sh /usr/local/bin/
COPY docker/backupninja/nfs_mount.sh /usr/local/bin/
COPY docker/backupninja/nfs_umount.sh /usr/local/bin/
COPY docker/backupninja/send_backup_report.sh /usr/local/bin/
COPY docker/backupninja/borg_integrity_template.sh /usr/local/bin/
COPY docker/backupninja/session_preflight.sh /usr/local/bin/
COPY docker/backupninja/borg_compact.sh /usr/local/bin/
COPY docker/backupninja/detect_orphaned_session.sh /usr/local/bin/
COPY docker/backupninja/borg_stale_lock.sh /usr/local/bin/
COPY docker/backupninja/backup_session.sh /usr/local/bin/
COPY docker/backupninja/self_heal.sh /etc/periodic/15min/backupninja-self-heal
COPY docker/backupninja/logrotate.conf /usr/local/etc/logrotate-backupninja.conf
# logrotate refuses a config writable by group/other
RUN chmod 644 /usr/local/etc/logrotate-backupninja.conf
COPY docker/backupninja/logrotate_backupninja.sh /etc/periodic/hourly/backupninja-logrotate
RUN chmod +x /usr/local/bin/send_backup_report.sh
RUN chmod +x /usr/local/bin/borg_integrity_template.sh
RUN chmod +x /usr/local/bin/session_preflight.sh
RUN chmod +x /usr/local/bin/borg_compact.sh
RUN chmod +x /usr/local/bin/detect_orphaned_session.sh
RUN chmod +x /usr/local/bin/borg_stale_lock.sh
RUN chmod +x /etc/periodic/15min/backupninja-self-heal
RUN chmod +x /etc/periodic/hourly/backupninja-logrotate
COPY docker/backupninja/backup.d /usr/local/share/backup.d

WORKDIR /
ENTRYPOINT [ "run.sh" ]
