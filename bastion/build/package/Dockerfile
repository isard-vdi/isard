#
# Build phase
#
ARG GOLANG_BUILD_IMAGE=golang:1.26.10-alpine3.24@sha256:9ce231b28998b32e116927c61aa5c406183061d4f3f2d61b292c88e7f6bdf7ca
ARG GOLANG_RUN_IMAGE=alpine:3.24@sha256:28bd5fe8b56d1bd048e5babf5b10710ebe0bae67db86916198a6eec434943f8b

FROM ${GOLANG_BUILD_IMAGE} as build

WORKDIR /build

COPY go.mod /build
COPY go.sum /build

RUN go mod download

WORKDIR /

COPY pkg /build/pkg
COPY bastion /build/bastion

WORKDIR /build/bastion

RUN CGO_ENABLED=0 go build -o bin/bastion cmd/bastion/main.go


#
# Bastion
#
FROM ${GOLANG_RUN_IMAGE}

RUN echo "@community http://dl-cdn.alpinelinux.org/alpine/edge/community" >> /etc/apk/repositories
RUN apk -U upgrade --no-cache
RUN apk add --no-cache \
    openvswitch@community=~4.0

# apk silently falls back to stable's OVS when the tagged repository lacks 4.0.
RUN ovs-vsctl --version | head -1 | grep -qE ' 4\.0\.' \
    || { echo "FATAL: openvswitch is not 4.0.x -- edge moved, revisit the pin" >&2; exit 1; }

RUN /usr/bin/ovsdb-tool create /etc/openvswitch/conf.db
RUN mkdir -pv /var/run/openvswitch/

COPY --from=build /build/bastion/build/package/run.sh /run.sh
COPY --from=build /build/bastion/bin/bastion /bastion

CMD [ "/run.sh" ]
