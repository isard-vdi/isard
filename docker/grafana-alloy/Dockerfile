FROM grafana/alloy:v1.20.1@sha256:2aa2099af76c0098d4af7a4d6e48f86cb66dc1a000222ad927a1c67c6542d13f

# For hw-stats.sh; the wildcard takes Ubuntu's security rebuilds, the old ones leave the archive
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
    freeipmi-tools=1.6.13-* \
    smartmontools=7.4-* && \
    rm -rf /var/lib/apt/lists/*
