#!/bin/sh
set -e

if [ ! $(which docker) ]; then
	echo "REQUIREMENT: docker not found in system."
	echo "             Follow guide at https://docs.docker.com/engine/install/"
	echo "             or use scripts in sysadmin folder."
	exit 1
fi

if [ ! "$(docker compose version 2> /dev/null)" ]; then

	if [ ! $(which docker-compose) ]; then
		echo "REQUIREMENT: docker-compose not found in system."
		echo "             Follow guide at https://docs.docker.com/compose/install/"
		echo "             or use scripts in sysadmin folder."
		exit 1

	else
		export DOCKER_COMPOSE="docker-compose"
	fi
else
	export DOCKER_COMPOSE="docker compose"
fi

# Use sudo when required
SUDO=""
if [ "$(id -u)" != 0 ] && command -v sudo >/dev/null 2>&1; then
	SUDO="sudo"
fi

# We need docker-compose >= 1.28 to use service profiles
# docker-compose >= 1.27.3 to use depends_on with service_healthy
# docker-compose < 1.26 preserves environment variable quotations
# Use SKIP_CHECK_DOCKER_COMPOSE_VERSION=true environment variable to skip the check
REQUIRED_DOCKER_COMPOSE_VERSION="1.28"

GITLAB_PROJECT_ID="21522757"
CHANGELOG_URL="https://gitlab.com/isard/isardvdi/-/releases/"

PARTS_PATH=docker-compose-parts
ALLINONE_KEY="all-in-one"
ALLINONE_PARTS="
	network
	db
	db-stats
	engine
	static
	portal
	hypervisor
	websockify
	squid
	squid-hypervisor
	webapp
	stats
	monitor
	scheduler
	authentication
	vpn
	guac
	redis
	storage
	backupninja
	infrastructure
	check
	notifier
	sessions
	bastion
	apiv4
	socketio
	changefeed
	change-handler
"
HYPERVISOR_KEY="hypervisor"
HYPERVISOR_PARTS="
	network
	video
	hypervisor
	websockify
	squid
	squid-hypervisor
	stats
	storage
	backupninja
"
HYPERVISOR_STANDALONE_KEY="hypervisor-standalone"
HYPERVISOR_STANDALONE_PARTS="
	network
	hypervisor
	stats
	storage
	backupninja
"
VIDEO_STANDALONE_KEY="video-standalone"
VIDEO_STANDALONE_PARTS="
	network
	video
	websockify
	squid
	stats
"
STORAGE_KEY="storage"
STORAGE_PARTS="
	network
	storage
	stats
	backupninja
"
WEB_KEY="web"
WEB_PARTS="
	network
	db
	db-stats
	engine
	static
	portal
	webapp
	scheduler
	authentication
	vpn
	stats
	guac
	redis
	infrastructure
	notifier
	sessions
	bastion
	backupninja
	apiv4
	socketio
	changefeed
	change-handler
"
MONITOR_STANDALONE_KEY="monitor"
MONITOR_STANDALONE_PARTS="
	network
	stats
	monitor
	monitor-proxy
"
WEB_MONITOR_KEY="web+monitor"
# We remove the stats part, since it's already in the web parts. Also the proxy, since web already has one
WEB_MONITOR_PARTS="
	$WEB_PARTS
	$(echo "$MONITOR_STANDALONE_PARTS" | sed -e '/stats/d' -e '/monitor-proxy/d')
"

BACKUPNINJA_STANDALONE_KEY="backupninja"
BACKUPNINJA_STANDALONE_PARTS="
	network
	backupninja
"

CHECK_STANDALONE_KEY="check"
CHECK_STANDALONE_PARTS="
	network
	check
"

WEB_STORAGE_KEY="web+storage"
WEB_STORAGE_PARTS="
	$WEB_PARTS
	storage
"

WEB_STORAGE_VIDEO_KEY="web+storage+video"
WEB_STORAGE_VIDEO_PARTS="
	$WEB_PARTS
	storage
	$(echo "$VIDEO_STANDALONE_PARTS" | sed -e '/network/d' -e '/video/d' -e '/stats/d')
"

WEB_STORAGE_MONITOR_KEY="web+storage+monitor"
WEB_STORAGE_MONITOR_PARTS="
	$WEB_PARTS
	storage
	$(echo "$MONITOR_STANDALONE_PARTS" | sed -e '/network/d' -e '/monitor-proxy/d')
"

WEB_STORAGE_VIDEO_MONITOR_KEY="web+storage+video+monitor"
WEB_STORAGE_VIDEO_MONITOR_PARTS="
	$WEB_PARTS
	storage
	$(echo "$VIDEO_STANDALONE_PARTS" | sed -e '/network/d' -e '/video/d' -e '/stats/d')
	$(echo "$MONITOR_STANDALONE_PARTS" | sed -e '/network/d' -e '/monitor-proxy/d')
"

# BASE image builds
HAPROXY_BUILD_KEY="haproxy"
HAPROXY_BUILD_PARTS="
	haproxy
"
docker_compose_version(){
	$DOCKER_COMPOSE version --short | sed 's/^docker-compose version \([^,]\+\),.*$/\1/'
}

check_docker_compose_version(){
	# We cannot use sort -C because is not included in BusyBox v1.33.1 of docker:dind image
	{
		echo "$REQUIRED_DOCKER_COMPOSE_VERSION"
		docker_compose_version
	} | sort -c -V 2> /dev/null
}

get_config_files(){
	ls isardvdi*.cfg 2>/dev/null
}

get_config_name(){
	echo "$1" | sed -n 's/^isardvdi\.\?\(.*\)\.cfg$/\1/p'
}

is_official_build(){
	if \
		${GITLAB_CI-false} \
		&& [ "$CI_PROJECT_ID" = "$GITLAB_PROJECT_ID" ] \
		&& (
			[ "$CI_COMMIT_BRANCH" = "$CI_DEFAULT_BRANCH" ] \
			|| echo "$CI_COMMIT_TAG" | grep -q "^v"
		)
	then
		return 0
	else
		return 1
	fi
}

flavour_parts(){
	case $1 in
		$ALLINONE_KEY)
			echo "$ALLINONE_PARTS"
			;;
		$HYPERVISOR_KEY)
			echo "$HYPERVISOR_PARTS"
			;;
		$HYPERVISOR_STANDALONE_KEY)
			echo "$HYPERVISOR_STANDALONE_PARTS"
			;;
		$VIDEO_STANDALONE_KEY)
			echo "$VIDEO_STANDALONE_PARTS"
			;;
		$STORAGE_KEY)
			echo "$STORAGE_PARTS"
			;;
		$WEB_KEY)
			echo "$WEB_PARTS"
			;;
		$WEB_STORAGE_KEY)
			echo "$WEB_STORAGE_PARTS"
			;;
		$WEB_STORAGE_VIDEO_KEY)
			echo "$WEB_STORAGE_VIDEO_PARTS"
			;;
		$WEB_STORAGE_MONITOR_KEY)
			echo "$WEB_STORAGE_MONITOR_PARTS"
			;;
		$WEB_STORAGE_VIDEO_MONITOR_KEY)
			echo "$WEB_STORAGE_VIDEO_MONITOR_PARTS"
			;;
		$MONITOR_STANDALONE_KEY)
			echo "$MONITOR_STANDALONE_PARTS"
			;;
		$WEB_MONITOR_KEY)
			echo "$WEB_MONITOR_PARTS"
			;;
		$BACKUPNINJA_STANDALONE_KEY)
			echo "$BACKUPNINJA_STANDALONE_PARTS"
			;;
		$CHECK_STANDALONE_KEY)
			echo "$CHECK_STANDALONE_PARTS"
			;;
		$HAPROXY_BUILD_KEY)
			echo "$HAPROXY_BUILD_PARTS"
			;;
		*)
			return 1
			;;
	esac
}

SECRET_NAMES="API_ISARDVDI_SECRET API_HYPERVISORS_SECRET REDIS_PASSWORD RETHINKDB_ADMIN_PASSWORD RETHINKDB_APIV4_PASSWORD RETHINKDB_ENGINE_PASSWORD RETHINKDB_WEBAPP_PASSWORD RETHINKDB_SCHEDULER_PASSWORD RETHINKDB_SOCKETIO_PASSWORD RETHINKDB_CHANGEFEED_PASSWORD RETHINKDB_CHANGE_HANDLER_PASSWORD RETHINKDB_VPN_PASSWORD RETHINKDB_AUTHENTICATION_PASSWORD RETHINKDB_BASTION_PASSWORD RETHINKDB_ORCHESTRATOR_PASSWORD RETHINKDB_STORAGE_PASSWORD RETHINKDB_BACKUP_PASSWORD RETHINKDB_STATS_PASSWORD RETHINKDB_CONSULTA_PASSWORD MONITOR_WRITE_PASSWORD MONITOR_READ_PASSWORD MONITOR_BACKUP_PASSWORD MONITOR_CONSULTA_PASSWORD"
# Spliced unquoted into URLs and configuration files, and kept from the services that take the whole cfg
PLAIN_SECRET_NAMES="RETHINKDB_ADMIN_PASSWORD RETHINKDB_APIV4_PASSWORD RETHINKDB_ENGINE_PASSWORD RETHINKDB_WEBAPP_PASSWORD RETHINKDB_SCHEDULER_PASSWORD RETHINKDB_SOCKETIO_PASSWORD RETHINKDB_CHANGEFEED_PASSWORD RETHINKDB_CHANGE_HANDLER_PASSWORD RETHINKDB_VPN_PASSWORD RETHINKDB_AUTHENTICATION_PASSWORD RETHINKDB_BASTION_PASSWORD RETHINKDB_ORCHESTRATOR_PASSWORD RETHINKDB_STORAGE_PASSWORD RETHINKDB_BACKUP_PASSWORD RETHINKDB_STATS_PASSWORD RETHINKDB_CONSULTA_PASSWORD MONITOR_WRITE_PASSWORD MONITOR_READ_PASSWORD MONITOR_BACKUP_PASSWORD MONITOR_CONSULTA_PASSWORD"

default_secret(){
	# Anchored: the example also names the secrets in comments
	grep -E "^$1=" isardvdi.cfg.example | head -1 | cut -d= -f2- | tr -d "\"'"
}

has_part(){
	case " $(echo $2) " in
		*" $1 "*) return 0 ;;
	esac
	return 1
}

generate_secrets(){
	config_file="$1"
	# Read the way create_env reads it, so both see the same flavour
	flavour="$(FLAVOUR=""; . "./$config_file" >/dev/null 2>&1; echo "$FLAVOUR")"
	# An unknown flavour is reported by create_docker_compose_file
	parts="$(flavour_parts "${flavour:-$ALLINONE_KEY}")" || return 0
	# The node with apiv4 is the one that owns the secrets; the others get them from it
	has_part apiv4 "$parts" || return 0

	for secret_name in $SECRET_NAMES
	do
		current_secret="$(. "./$config_file" >/dev/null 2>&1; eval "echo \"\${$secret_name:-}\"")"
		[ -n "$current_secret" ] && [ "$current_secret" != "$(default_secret "$secret_name")" ] && continue

		new_secret="$(head -c 32 /dev/urandom | base64)"
		# hex: clients splice it unquoted into redis:// URLs and configuration files
		has_part "$secret_name" "REDIS_PASSWORD $PLAIN_SECRET_NAMES" && new_secret="$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n')"
		if grep -qE "^${secret_name}=" "$config_file"
		then
			# '|' is not in the base64 alphabet, so it is a safe sed delimiter.
			sed -i "s|^${secret_name}=.*|${secret_name}=${new_secret}|" "$config_file"
		else
			echo "${secret_name}=${new_secret}" >> "$config_file"
		fi
		case "$secret_name" in
			API_ISARDVDI_SECRET | API_HYPERVISORS_SECRET | REDIS_PASSWORD)
				echo "WARNING: $config_file had no own $secret_name; generated a new one. Set the same value on every other host of the installation." >&2
				;;
			*)
				echo "WARNING: $config_file had no own $secret_name; generated a new one. Copy it only to the other hosts whose build.sh asks for it." >&2
				;;
		esac
	done
}

# The part's yml passes the secret on, but this node runs nothing that reads it
secret_unused_by_part(){
	case "$1:$2" in
		API_ISARDVDI_SECRET:storage | REDIS_PASSWORD:storage)
			[ "${REDIS_WORKERS:-1}" = "0" ]
			;;
		API_ISARDVDI_SECRET:stats | MONITOR_READ_PASSWORD:stats)
			case "${STATS_FLAVOUR:-$FLAVOUR}" in
				all-in-one | web | web+*) return 1 ;;
			esac
			;;
		# Only the operator tool storage db-cleanup reads it, never the worker
		RETHINKDB_STORAGE_PASSWORD:storage)
			return 0
			;;
		RETHINKDB_BACKUP_PASSWORD:backupninja)
			[ "${BACKUP_DB_ENABLED:-false}" != "true" ]
			;;
		MONITOR_BACKUP_PASSWORD:backupninja)
			[ "${BACKUP_STATS_ENABLED:-false}" != "true" ]
			;;
		*)
			return 1
			;;
	esac
}

require_secrets(){
	config_file="$1"
	shift
	missing=""
	for secret_name in $SECRET_NAMES
	do
		used=""
		for part in "$@"
		do
			secret_unused_by_part "$secret_name" "$part" && continue
			grep -qs "$secret_name" "$PARTS_PATH/$part.yml" "$PARTS_PATH/$part".*.yml && used=1 && break
		done
		[ -z "$used" ] && continue
		eval "value=\${$secret_name:-}"
		[ -n "$value" ] && [ "$value" != "$(default_secret "$secret_name")" ] && continue
		missing="$missing $secret_name"
	done
	[ -z "$missing" ] && return 0
	if has_part apiv4 "$*"
	then
		echo "ERROR: $config_file has no own$missing. Set your own value (head -c 32 /dev/urandom | base64)." >&2
	else
		echo "ERROR: flavour $FLAVOUR needs$missing in $config_file. Copy the value from the main node (the one running apiv4)." >&2
	fi
	exit 1
}

check_secret_charset(){
	for secret_name in $PLAIN_SECRET_NAMES
	do
		eval "value=\${$secret_name:-}"
		case "$value" in
			*[!A-Za-z0-9._~-]*)
				echo "ERROR: $secret_name may only hold letters, digits and . _ ~ - (it goes unquoted into URLs and configuration files)." >&2
				exit 1
				;;
		esac
	done
}

check_monitor_addresses(){
	for address in "${VICTORIAMETRICS_ADDRESS:-${PROMETHEUS_ADDRESS:-}}" "${LOKI_ADDRESS:-}"
	do
		case "$address" in
			*isard-victoriametrics* | *isard-loki*)
				echo "ERROR: VICTORIAMETRICS_ADDRESS, PROMETHEUS_ADDRESS or LOKI_ADDRESS names a container only the monitor gate reaches now." >&2
				echo "       Remove the line to use http://isard-monitor-gate:8427, or point it at http://<monitor host>:9090 or :3100." >&2
				exit 1
				;;
		esac
	done
}

write_services_env(){
	grep -vE "^($(echo $PLAIN_SECRET_NAMES | tr ' ' '|'))=" .env > .env.services
}

create_env(){
	cp "$1" .env
	# Add an empty line to the end of the .env file
	echo "" >> .env
	## BUILD_ROOT_PATH env
	# This is a workarround for
	# https://github.com/docker/compose/issues/7873
	# See also BUILD_ROOT_PATH sed section at the end of file
	echo "BUILD_ROOT_PATH=$(pwd)" >> .env
	. ./.env
	echo SRC_COMMIT_SHA="${CI_COMMIT_SHORT_SHA:-$(git rev-parse --short HEAD 2>/dev/null)}" >> .env
	# Only display numbered version in official builds via gitlab-ci
	if is_official_build && test -e .VERSION
	then
		version="$(cat .VERSION)"
		version_date="$(date +%Y-%m-%d)"
		version_id="$version $version_date"
		echo SRC_VERSION_ID="$version_id" >> .env
		echo SRC_VERSION_LINK="${CHANGELOG_URL}v${version}" >> .env
	else
		echo SRC_VERSION_LINK= >> .env
		if [ -n "$CI_COMMIT_REF_SLUG" ]
		then
			echo SRC_VERSION_ID="$CI_COMMIT_REF_SLUG" >> .env
		else
			version="$(git name-rev --name-only --always --no-undefined HEAD)"
			if ! git diff --quiet
			then
				version="$version-dirty"
			fi
			echo SRC_VERSION_ID="$version" >> .env
		fi
	fi
	write_services_env
}

parts_files(){
	for part in $@
	do
		local file="$PARTS_PATH/$part.yml"
		if [ -f "$file" ]
		then
			echo -n "-f $file "
		fi
	done
}
merge(){
	local version_args="$1"
	shift || return 0
	local config_name="$1"
	shift || return 0
	local args="$(parts_files $@)"
	if [ -n "$*" -a -n "$args" ]
	then
		if [ -z "$config_name" ]
		then
			local delimiter=""
		else
			local delimiter="."
		fi
		local target="docker-compose$delimiter$config_name.yml"
		# dot prefix: must not match the later docker-compose*.yml globs
		local rendered=".$target.tmp"
		if ! $DOCKER_COMPOSE $version_args $args config > "$rendered"
		then
			rm -f "$rendered"
			echo "ERROR: docker compose could not render $target; the previous one, if any, is left untouched." >&2
			exit 1
		fi
		# Fix for Docker Compose v2.24+ which defaults create_host_path to false
		sed -i -e 's/create_host_path: false/create_host_path: true/g' \
		       -e 's/bind: {}/bind: {create_host_path: true}/g' \
		       -e 's/bind: {propagation:/bind: {create_host_path: true, propagation:/g' \
		       "$rendered"
		# Handle multi-line bind with propagation but no create_host_path (Docker Compose v5+)
		sed -i '/bind:$/{N;N;/create_host_path/!s/\(bind:\n\)\([[:space:]]*\)\(propagation:[^\n]*\n\)/\1\2create_host_path: true\n\2\3/}' \
		       "$rendered"
		mv -f "$rendered" "$target"
	fi
}
parts_variant(){
	local variant="$1"
	shift || return 0
	for part in $@
	do
		if ! echo $parts | grep -q "\(^\|\s\)$part\(\s\|$\)"
		then
			parts="$parts $part "
		fi
		parts="$parts $part.$variant "
	done
	echo -n $parts
}
variants(){
	local config_name="$1"
	shift || return 0
	if check_docker_compose_version
	then
		local version="current"
		# docker-compose config v2 hide not specified profiles
		local version_args="--profile test"
	else
		local version="legacy"
		local version_args=""
	fi
	case $USAGE in
		production)
			merge "$version_args" "$config_name" $(parts_variant $version $(parts_variant $FLAVOUR $@))
			;;
		build)
			merge "$version_args" "$config_name" $(parts_variant $version $(parts_variant $FLAVOUR $@) $(parts_variant build $@))
			;;
		test)
			merge "$version_args" "$config_name" $(parts_variant $version $(parts_variant $FLAVOUR $@) $(parts_variant build $@) $(parts_variant test $@))
			;;
		devel)
			merge "$version_args" "$config_name" $(parts_variant $version $(parts_variant $FLAVOUR $@) $(parts_variant test $@) $(parts_variant build $@) $(parts_variant devel $@))
			;;
		*)
			echo "Error: unknow usage $USAGE"
			exit 1
			;;
	esac
}
flavour(){
## Usage of flavour function
#
# flavour <config-name> <part-1> <part-2> ...
# - <config-name> is used for the filename: docker-compose.<config-name>.yml
# - <part-1> and <part-2> ... should be files like:
# docker-compose-parts/<part>[.<current/legacy>].yml
# docker-compose-parts/<part>.<test/build/devel>[.<current/legacy>].yml
# docker-compose-parts/<part>.<flavour>[.<current/legacy>].yml

	local config_name="$1"
	shift || return 0
	local parts=""
	for part in $@
	do
		parts="$parts $part"
	done

	# Handle HYPERVISOR_HOST_TRUNK_INTERFACE mapping logic
	if [ -n "$HYPERVISOR_HOST_TRUNK_INTERFACE" ]; then
		if echo "$parts" | grep -q "\(^\|\s\)hypervisor\(\s\|$\)"; then
			# Hypervisor is present, add hypervisor-vlans
			parts="$parts hypervisor-vlans"
			echo "WARNING: Will take host interface $HYPERVISOR_HOST_TRUNK_INTERFACE and put it inside hypervisor container"
			echo "         So interface WILL DISSAPPEAR from host"
			echo "         With this configuration, when you restart container the interface could be missing,"
			echo "         so, better do '$DOCKER_COMPOSE -f docker-compose.hypervisor.yml down' and wait a minute"
			echo "         till the interface $HYPERVISOR_HOST_TRUNK_INTERFACE is visible in the host again!"
			echo ""
		elif echo "$parts" | grep -q "\(^\|\s\)vpn\(\s\|$\)"; then
			# No hypervisor but VPN is present, add vpn-vlans
			parts="$parts vpn-vlans"
			echo "WARNING: Will take host interface $HYPERVISOR_HOST_TRUNK_INTERFACE and put it inside vpn container"
			echo "         So interface WILL DISSAPPEAR from host"
			echo "         With this configuration, when you restart container the interface could be missing,"
			echo "         so, better do '$DOCKER_COMPOSE -f docker-compose.yml down' and wait a minute"
			echo "         till the interface $HYPERVISOR_HOST_TRUNK_INTERFACE is visible in the host again!"
			echo ""
		fi
	fi

	# Handle INFRASTRUCTURE_HOST_IP port opening logic
	if [ -n "$INFRASTRUCTURE_HOST_IP" ]; then
		echo "INFO: INFRASTRUCTURE_HOST_IP is set to $INFRASTRUCTURE_HOST_IP"
		echo "      Opening core infrastructure service ports on this IP"
		
		# Check which core infrastructure services are present and add their infrastructure-ports parts
		if echo "$parts" | grep -q "\(^\|\s\)db\(\s\|$\)"; then
			parts="$parts db.infrastructure-ports"
			echo "      - Database port 28015 exposed on $INFRASTRUCTURE_HOST_IP"
		fi
		if echo "$parts" | grep -q "\(^\|\s\)redis\(\s\|$\)"; then
			parts="$parts redis.infrastructure-ports"
			echo "      - Redis port 6379 exposed on $INFRASTRUCTURE_HOST_IP"
		fi
		# Check for monitor service (contains loki and victoriametrics)
		if echo "$parts" | grep -q "\(^\|\s\)monitor\(\s\|$\)"; then
			parts="$parts monitor.infrastructure-ports"
			echo "      - Monitor gate (Loki and VictoriaMetrics) on ports 3100 and 9090 of $INFRASTRUCTURE_HOST_IP"
		fi
		# Pyroscope (only present on monitor/all-in-one when PYROSCOPE_EBPF=true)
		# needs its ingest port reachable so remote flavours can ship eBPF profiles.
		if echo "$parts" | grep -q "\(^\|\s\)monitor-pyroscope\(\s\|$\)"; then
			parts="$parts monitor-pyroscope.infrastructure-ports"
			echo "      - Pyroscope port 4040 exposed on $INFRASTRUCTURE_HOST_IP"
		fi
		# A hypervisor PUBLISHES here rather than consuming. Skipped when the
		# vpn part is present: it already publishes that udp port on this IP.
		if echo "$parts" | grep -q "\(^\|\s\)hypervisor\(\s\|$\)"; then
			if echo "$parts" | grep -q "\(^\|\s\)vpn\(\s\|$\)"; then
				echo "      - Hypervisor ports left to the vpn part (same node)"
			elif [ -f docker-compose-open-ports.yml ]; then
				echo "      - Hypervisor ports left to your docker-compose-open-ports.yml"
				echo "        (now redundant: remove it and they move into docker-compose.yml)"
			else
				parts="$parts hypervisor.infrastructure-ports"
				echo "      - Hypervisor ssh port 2022 exposed on $INFRASTRUCTURE_HOST_IP"
				echo "      - Hypervisor tunnel port ${WG_HYPERS_PORT:-4443}/udp exposed on $INFRASTRUCTURE_HOST_IP"
			fi
		fi
		echo ""
	fi

	# Add IPv6 sysctl for squid if IPv6 is available on the host
	if [ -f /proc/sys/net/ipv6/conf/all/disable_ipv6 ]; then
		if echo "$parts" | grep -q "\(^\|\s\)squid\(\s\|$\)"; then
			parts="$parts squid.ipv6"
		fi
	fi

	# Only when the host has the device: docker refuses to start a container
	# whose devices entry has no source.
	if [ -c /dev/kvm ]; then
		if echo "$parts" | grep -q "\(^\|\s\)storage\(\s\|$\)"; then
			parts="$parts storage.kvm"
			echo "INFO: /dev/kvm found, isard-storage gets hardware acceleration for libguestfs"
			echo ""
		fi
	fi

	variants "$config_name" $parts
}

remove_part() {
    local part="$1"
    sed "s/\(^\|[[:blank:]]\)${part}\([[:blank:]]\|$\)/\1\2/g"
}

# now (it resolves the policy at enqueue time and ships it in the task payload).
# A flavour that does not run apiv4 declaring them means the operator thinks the
# geometry applies there when it is inert -- exactly the silent-geometry-loss
# trap. Fail loud so "everything is centralised" is checkable, not a promise.
create_docker_compose_file(){
	config_file="$1"
	create_env "$config_file"
	config_name="$(get_config_name "$config_file")"

	if [ -z "$USAGE" ]
	then
		USAGE="production"
	fi
	if [ -z "$ENABLE_STATS" ]
	then
		ENABLE_STATS="true"
	fi
	if [ -z "$BACKUP_DB_ENABLED" ]
	then
		BACKUP_DB_ENABLED="false"
	fi
	if [ -z "$BACKUP_DISKS_ENABLED" ]
	then
		BACKUP_DISKS_ENABLED="false"
	fi
	if [ -z "$BACKUP_POOLS_ENABLED" ]
	then
		BACKUP_POOLS_ENABLED="false"
	fi
	if [ -z "$FLAVOUR" ]
	then
		FLAVOUR="all-in-one"
	fi
	parts="$(flavour_parts "$FLAVOUR")" || {
		echo "Error: Flavour $FLAVOUR of $config_file not found"
		exit 1
	}

	central_host="${CENTRAL_METRICS_URL#http://}"
	case "$CENTRAL_METRICS_URL" in
		"" | https://*) central_host=localhost ;;
		http://*) central_host="${central_host%%[:/]*}" ;;
		*) central_host="" ;;
	esac
	case "$central_host" in
		localhost | 127.0.0.1) central_ok=true ;;
		"" | *[!0-9.]*) central_ok=false ;;
		100.6[4-9].* | 100.[7-9][0-9].* | 100.1[01][0-9].* | 100.12[0-7].*) central_ok=true ;;
		*) central_ok=false ;;
	esac
	if [ "$central_ok" = "false" ]; then
		echo "ERROR: CENTRAL_METRICS_URL must be https://, or http:// only to a tailnet address or localhost"
		exit 1
	fi

	if [ -n "$ENABLE_STATS" -a "$ENABLE_STATS" != "true" ]; then
                parts=$(echo $parts | remove_part "monitor" | remove_part  "db-stats" | remove_part "stats")
	else
		TARGET_DIR="/opt/isard/monitor/grafana/data"
		REQUIRED_UID=472
		REQUIRED_GID=472

		# Check if directory exists
		if [ -d "$TARGET_DIR" ]; then
			# Directory exists, check ownership
			CURRENT_UID=$(stat -c "%u" "$TARGET_DIR")
			CURRENT_GID=$(stat -c "%g" "$TARGET_DIR")

			if [ "$CURRENT_UID" -eq "$REQUIRED_UID" ] && [ "$CURRENT_GID" -eq "$REQUIRED_GID" ]; then
				echo "✔ Grafana data directory exists with correct ownership. Skipping setup."
			else
				echo "⚠ Warning: Grafana data directory exists but has incorrect ownership."
				echo "   Current:  UID=$CURRENT_UID, GID=$CURRENT_GID"
				echo "   Expected: UID=$REQUIRED_UID, GID=$REQUIRED_GID"
			fi
		else
			echo "📂 Creating Grafana data directory..."
			if $SUDO mkdir -p "$TARGET_DIR" 2>/dev/null; then
				echo "✔ Directory created successfully."
			else
				echo "❌ Error: Failed to create directory. Check permissions."
			fi
		fi

		# Ensure correct ownership
		if $SUDO chown -R "$REQUIRED_UID:$REQUIRED_GID" "$TARGET_DIR" 2>/dev/null; then
			echo "✔ Ownership set correctly for Grafana data."
		else
			echo "⚠ Warning: Insufficient permissions to change ownership."
			echo "   Please run the following manually:"
			echo "   sudo chown -R $REQUIRED_UID:$REQUIRED_GID $TARGET_DIR"
		fi
	fi

	if [ "$BACKUP_DB_ENABLED" = "false" ] && [ "$BACKUP_DISKS_ENABLED" = "false" ] && [ "$BACKUP_POOLS_ENABLED" = "false" ]
	then
		if [ "$FLAVOUR" = "backupninja" ]
		then
			echo "ERROR: flavour backupninja needs at least BACKUP_DB_ENABLED, BACKUP_DISKS_ENABLED or BACKUP_POOLS_ENABLED in cfg"
			exit 1
		fi
		parts="$(echo $parts | remove_part "backupninja")"
	fi

	if [ -z "$INFRASTRUCTURE_MANAGEMENT" ] || [ "$INFRASTRUCTURE_MANAGEMENT" != "true" ]
	then
		parts="$(echo $parts | remove_part "infrastructure")"

		# If the flavour is check, it doesn't require INFRASTRUCTURE_MANAGEMENT to be set
		if [ "$FLAVOUR" != "check" ]
		then
			parts="$(echo $parts | remove_part "check")"
		fi
	fi

	if [ -z "$BASTION_ENABLED" ] || [ "$BASTION_ENABLED" != "true" ]
	then
		# If BASTION_ENABLED is not true, remove the bastion part
		echo "BASTION_ENABLED is not true, removing bastion part"
		parts="$(echo $parts | remove_part "bastion")"
	else
		# If BASTION_ENABLED is true, we need to ensure that the bastion-open-port part is included if BASTION_SSH_PORT is set
		# and is different from HTTPS_PORT (to avoid port conflict when both use 443)
		if [ -n "$BASTION_SSH_PORT" ] && [ "$BASTION_SSH_PORT" != "${HTTPS_PORT:-443}" ]
		then
			parts="$parts bastion-open-port"
		fi
	fi

	# apiv4 presence in $parts does not change below, so the qcow2/flavour guard
	# can run here (and stays out of the storage-composition block the vdo-stats
	# test extracts and runs in isolation).

	# Normalised the way init.sh normalises it, so one cfg value cannot mean two
	# things on the same node.
	case "$(printf '%s' "${CAPABILITIES_DISK:-true}" | tr '[:upper:]' '[:lower:]')" in
		false|f|0|no|n|off) _cap_disk_enabled=0 ;;
		*) _cap_disk_enabled=1 ;;
	esac
	if [ "$_cap_disk_enabled" -eq 0 ]
	then
		if [ "$FLAVOUR" = "$STORAGE_KEY" ]
		then
			echo "ERROR: flavour $FLAVOUR serves storage; CAPABILITIES_DISK=false leaves it with nothing to do"
			exit 1
		fi
		# Without the capability isard-storage starts and goes straight to sleeping.
		echo "CAPABILITIES_DISK is false, removing storage part"
		parts="$(echo $parts | remove_part "storage")"
	fi

	# The VDO fill needs a privileged container; everything else about the pools
	# is measured and published by isard-storage without one.
	case "$(printf '%s' "${STORAGE_POOL_VDO_STATS:-false}" | tr '[:upper:]' '[:lower:]')" in
		true|t|1|yes|y|on) _vdo_stats_enabled=1 ;;
		*) _vdo_stats_enabled=0 ;;
	esac
	# The sidecar runs the same publisher, so a node with no storage worker would
	# publish its root disk under the pool's key from here instead.
	if [ "$_vdo_stats_enabled" -eq 1 ] && { [ "${REDIS_WORKERS:-1}" = "0" ] || [ "$_cap_disk_enabled" -eq 0 ]; }
	then
		echo "STORAGE_POOL_VDO_STATS is true but this node serves no storage (REDIS_WORKERS=0 or CAPABILITIES_DISK=false); ignoring it"
		_vdo_stats_enabled=0
	fi
	if [ "$_vdo_stats_enabled" -eq 1 ]
	then
		case " $(echo $parts) " in
			*" storage "*)
				echo "STORAGE_POOL_VDO_STATS is true, adding storage-vdo-stats part"
				parts="$parts storage-vdo-stats"
				;;
			*)
				echo "WARNING: STORAGE_POOL_VDO_STATS is true but flavour $FLAVOUR has no storage part; ignoring it"
				;;
		esac
	fi

	# Add openapi container
	if [ "$ENABLE_OPENAPI" = "true" ]
	then
		echo "Adding openapi"
		parts="$parts openapi"
	fi

	# the pyroscope server runs only on monitor/all-in-one; other flavours ship to it

	if [ "$PYROSCOPE_EBPF" = "true" ] && { [ "$FLAVOUR" = "monitor" ] || [ "$FLAVOUR" = "all-in-one" ]; }
	then
		echo "Adding Pyroscope"
		parts="$parts monitor-pyroscope"
	fi

	# One central sender per installation: the host whose composition runs VictoriaMetrics
	CENTRAL_SENDER=false
	if [ -n "$CENTRAL_METRICS_URL" ]
	then
		case " $(echo $parts) " in
			*" monitor "*) CENTRAL_SENDER=true ;;
		esac
	fi
	export CENTRAL_SENDER

	check_secret_charset
	check_monitor_addresses
	# Images carry no secrets, so building them needs none
	[ "$USAGE" = "build" ] || require_secrets "$config_file" $parts

	# Build the docker-compose.yml
	flavour "$config_name" $parts

	if [ "$FARO_ENABLED" != "true" ]
	then
		echo "Clean Faro vars"
		sed -i '/\bFARO_.*/d' docker-compose*.yml
	fi

	if [ "$PYROSCOPE_EBPF" != "true" ]
	then
		echo "Clean Pyroscope"
		sed -i '/\bPYROSCOPE.*/d' docker-compose*.yml
	fi


	if [ "$BACKUP_NFS_ENABLED" = "true" ]
	then
		if [ -z "$BACKUP_NFS_SERVER" ] || [ -z "$BACKUP_NFS_FOLDER" ]
		then
			echo "ERROR: backupninja with nfs enabled needs setting BACKUP_NFS_SERVER and BACKUP_NFS_FOLDER in cfg"
			exit 1
		fi
		if [ ! -z "$BACKUP_DIR" ]
		then
			echo "ERROR: backupninja with nfs enabled needs BACKUP_DIR to be commented/removed as conflicts"
			exit 1
		fi
		sed -i '/\/backup:\/backup/d' docker-compose*.yml
	fi

}

generate_code(){
	create_env "$1"

	if [ -z "$USAGE" ]
	then
		USAGE="production"
	fi

	case "$USAGE" in
	build | devel)
		if ! docker buildx version >/dev/null 2>&1; then
			echo "ERROR: 'docker buildx' is required to build the codegen image. Install the docker-buildx package for your distribution." >&2
			exit 1
		fi
		DOCKER_IMAGE="${DOCKER_IMAGE_PREFIX}codegen:${DOCKER_IMAGE_TAG}"
		docker build --pull -t "$DOCKER_IMAGE" -f ./docker/codegen/Dockerfile .
		;;
	test | production)
		DOCKER_IMAGE="${DOCKER_IMAGE_PREFIX}codegen:${DOCKER_IMAGE_TAG}"
		docker pull "$DOCKER_IMAGE"
		;;
	*)
		echo "Error: unknown usage $USAGE for code generation"
		exit 1
		;;
	esac

        # Ensure the codegen cache directory exists
	CODEGEN_CACHE="${XDG_CACHE_HOME:-$HOME/.cache}/isardvdi/codegen"
	mkdir -p "$CODEGEN_CACHE"

	docker run --rm -u "$(id -u)" -e HOME=/tmp -v "$(pwd):/build" -v "$CODEGEN_CACHE:/cache" "$DOCKER_IMAGE"
	echo "Generated the code successfully"
}

if !(${SKIP_CHECK_DOCKER_COMPOSE_VERSION-false} || check_docker_compose_version)
then
	echo "ERROR: Please use docker-compose greather than or equal to $REQUIRED_DOCKER_COMPOSE_VERSION.
Use SKIP_CHECK_DOCKER_COMPOSE_VERSION=true environment variable to skip the check" >&2
	exit 1
fi

git submodule init
git submodule update --recursive

CONFIG_FILES=$(get_config_files)
if [ -z "$CONFIG_FILES" ]; then
	echo "ERROR: no isardvdi*.cfg found in $(pwd)." >&2
	echo "Copy isardvdi.cfg.example to isardvdi.cfg and set USAGE=." >&2
	exit 1
fi

# With no argument every isardvdi*.cfg is built, which is what the fleet's
# upgrade path relies on. An argument selects one of them.
if [ -n "$1" ]
then
	if ! echo "$CONFIG_FILES" | grep -qxF -- "$1"
	then
		echo "ERROR: '$1' is not an isardvdi*.cfg in $(pwd)." >&2
		echo "Found: $(echo $CONFIG_FILES)" >&2
		exit 1
	fi
	CONFIG_FILES="$1"
fi

for config_file in $CONFIG_FILES
do
	generate_secrets "$config_file"
	(create_docker_compose_file "$config_file")

	if [ "$CODEGEN" != "false" ]; then
		(generate_code "$config_file")
	fi
done

## BUILD_ROOT_PATH sed section
# Fix the context parameter in the docker-compose file
# See also BUILD_ROOT_PATH env section above
sed -i "s|$(pwd)|.|g" docker-compose*.yml

# isard-network MTU drift handling.  Two env-var knobs (same convention as
# SKIP_CHECK_DOCKER_COMPOSE_VERSION above):
#   SKIP_CHECK_ISARD_NETWORK_MTU=true   acknowledge the drift and continue the
#                                       build without changing anything
#   ISARD_RECREATE_ISARD_NETWORK=true   perform the destructive recreate
#                                       (docker compose down -> docker network
#                                       rm isard-network -> docker compose up
#                                       -d) so the new MTU actually applies.
#                                       This restarts the stack on THIS host
#                                       and kills running desktops on a host
#                                       running the hypervisor role.
_isard_net_drift(){
	# Echo "<live>|<requested>" when the live isard-network MTU differs from
	# what the freshly generated docker-compose.yml requests; echo nothing
	# and return 0 when there is no drift or it cannot be determined.
	# Single source of truth, used by the gate and the recreate.
	command -v docker >/dev/null 2>&1 || return 0
	docker network ls >/dev/null 2>&1 || return 0
	docker network inspect isard-network >/dev/null 2>&1 || return 0

	_req=$(awk -F: '/com\.docker\.network\.driver\.mtu/ {gsub(/[^0-9]/,"",$2); print $2; exit}' docker-compose.yml 2>/dev/null)
	[ -z "$_req" ] && return 0

	_live=$(docker network inspect isard-network --format '{{index .Options "com.docker.network.driver.mtu"}}' 2>/dev/null)
	{ [ -z "$_live" ] || [ "$_live" = "<no value>" ]; } && _live=1500

	[ "$_live" = "$_req" ] && return 0
	echo "$_live|$_req"
}

recreate_isard_network(){
	# Destructive opt-in: the only mechanism that actually applies a new MTU.
	# Reached only via ISARD_RECREATE_ISARD_NETWORK=true.  The env var IS the
	# consent: build.sh runs non-interactively under sysadm/upgrade.sh, so
	# there is deliberately no y/N prompt.
	_drift=$(_isard_net_drift) || true  # || true: detector may abort under set -e if docker-compose.yml is absent; empty => no drift
	if [ -z "$_drift" ]; then
		echo "isard-network MTU already correct, nothing to do."
		exit 0
	fi
	_live=${_drift%|*}
	_req=${_drift#*|}
	_compose="$DOCKER_COMPOSE -f docker-compose.yml"
	[ -f docker-compose-open-ports.yml ] && _compose="$_compose -f docker-compose-open-ports.yml"

	cat >&2 <<EOF

================================================================================
RECREATING docker network 'isard-network'  (MTU $_live -> $_req)

This runs '$_compose down' on THIS host: the IsardVDI control plane
stops, and on a host running the hypervisor role every running desktop on
this node is killed (can take minutes on a busy node).  Proceeding because
ISARD_RECREATE_ISARD_NETWORK=true was set.
================================================================================

EOF

	$_compose down || { echo "ERROR: '$_compose down' failed; stack may be partially down — run '$_compose up -d' to restore. isard-network NOT recreated; re-run with ISARD_RECREATE_ISARD_NETWORK=true once resolved." >&2; exit 1; }

	if docker network inspect isard-network >/dev/null 2>&1; then
		_rmlog=$(mktemp)
		if ! docker network rm isard-network >"$_rmlog" 2>&1; then
			if grep -q 'active endpoints' "$_rmlog"; then
				echo "ERROR: isard-network still has active endpoints after '$_compose down'." >&2
				echo "       Something outside this compose project is attached to it." >&2
				echo "       Detach/stop it, then re-run with ISARD_RECREATE_ISARD_NETWORK=true." >&2
			else
				echo "ERROR: 'docker network rm isard-network' failed:" >&2
				cat "$_rmlog" >&2
			fi
			rm -f "$_rmlog"
			exit 1
		fi
		rm -f "$_rmlog"
	fi

	$_compose up -d || { echo "ERROR: '$_compose up -d' failed after network removal; re-run build.sh to recover." >&2; exit 1; }

	_after=$(_isard_net_drift) || true
	if [ -z "$_after" ]; then
		echo "OK: isard-network recreated, MTU is now $_req."
		exit 0
	fi
	echo "FAIL: isard-network MTU still wrong after recreate ($_after); investigate." >&2
	exit 1
}

check_isard_network_mtu(){
	# Gate. No drift -> return 0 (build continues). On drift, in order:
	#   SKIP_CHECK_ISARD_NETWORK_MTU=true -> acknowledge, continue
	#   ISARD_RECREATE_ISARD_NETWORK=true -> perform the recreate (exits)
	#   otherwise                         -> FATAL, exit 1
	_drift=$(_isard_net_drift) || true  # || true: detector may abort under set -e if docker-compose.yml is absent; empty => no drift
	[ -z "$_drift" ] && return 0

	if [ "${SKIP_CHECK_ISARD_NETWORK_MTU:-false}" = "true" ]; then
		echo "isard-network MTU drift acknowledged via SKIP_CHECK_ISARD_NETWORK_MTU, continuing." >&2
		return 0
	fi

	if [ "${ISARD_RECREATE_ISARD_NETWORK:-false}" = "true" ]; then
		recreate_isard_network
		return 0
	fi

	_live=${_drift%|*}
	_req=${_drift#*|}
	cat >&2 <<EOF

================================================================================
FATAL: docker network 'isard-network' MTU drift
  live network    : $_live
  compose requests: $_req

Docker cannot change a network's MTU in place. 'docker compose up -d' keeps the
OLD network and silently fragments/drops geneve traffic. Build stopped.

To fix (maintenance window — restarts the stack on THIS host; kills running
desktops on a hypervisor node):

  sudo ISARD_RECREATE_ISARD_NETWORK=true bash build.sh     # guided down->rm->up
      (or by hand:)
  sudo $DOCKER_COMPOSE down && sudo docker network rm isard-network && sudo $DOCKER_COMPOSE up -d
      (add '-f docker-compose-open-ports.yml' to the down and up commands if you use open ports)

Already handled / fresh install / intentional / CI?
  export SKIP_CHECK_ISARD_NETWORK_MTU=true   and re-run build.sh
================================================================================

EOF
	exit 1
}
check_isard_network_mtu

notify_prometheus_migration_pending() {
	# Warn if the variable fallback still references the removed isard-prometheus container
	if [ -n "$PROMETHEUS_ADDRESS" ] && [ -z "$VICTORIAMETRICS_ADDRESS" ]; then
		case "$PROMETHEUS_ADDRESS" in
		*isard-prometheus*)
			echo "WARNING: PROMETHEUS_ADDRESS references the removed isard-prometheus and VICTORIAMETRICS_ADDRESS is not set." >&2
			echo "         Unset the PROMETHEUS_ADDRESS variable in isardvdi.cfg." >&2
			;;
		esac
	fi

	# The Prometheus -> VictoriaMetrics data import is NO LONGER run in-band here.
	# On a monitor with real retention it takes hours and needs disk for the old
	# TSDB, the snapshot and the imported data at once, which is unsafe inside the
	# build/upgrade window. It is now an on-demand admin script:
	#   sysadm/migrate-prometheus-to-victoriametrics.sh
	_prometheus_dir="/opt/isard/stats/prometheus"
	_marker="/opt/isard/stats/victoriametrics/.migrated-from-prometheus"
	[ -d "$_prometheus_dir" ] || return 0
	[ -f "$_marker" ] && return 0

	echo ""
	echo "NOTE: existing Prometheus metrics were found at $_prometheus_dir."
	echo "      VictoriaMetrics starts empty and collects new metrics from now on."
	echo "      To import the old history into VictoriaMetrics, run the migration ON DEMAND"
	echo "      (it can take hours and needs free disk space -- do it outside the window):"
	echo "         sudo nohup bash sysadm/migrate-prometheus-to-victoriametrics.sh >./migrate-prometheus-to-victoriametrics.log 2>&1 &"
	echo ""
	return 0
}
notify_prometheus_migration_pending

echo "You have the docker-compose files. Have fun!"
echo "You can download the prebuild images and bring it up:"
echo "   $DOCKER_COMPOSE pull && $DOCKER_COMPOSE up -d"
echo "Or build it yourself:"
echo "   $DOCKER_COMPOSE build && $DOCKER_COMPOSE up -d"
