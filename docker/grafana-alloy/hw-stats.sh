#!/bin/sh
# Writes what the host's hardware reports as textfile metrics: hw-stats.sh smart|ipmi|gpu
# Metric and label names are those of smartctl_exporter, ipmi_exporter and nvidia_gpu_exporter.

OUT_DIR="${HW_STATS_DIR:-/var/lib/node-exporter}"
TMP_DIR="${HW_STATS_TMP_DIR:-/tmp}"
IPMI_DEVICE="${HW_STATS_IPMI_DEVICE:-/dev/ipmi0}"
NVIDIA_DRIVER="${HW_STATS_NVIDIA_DRIVER:-/proc/driver/nvidia/version}"

# No input removes the file, so hardware that stops answering leaves no old value behind.
publish() {
	target="$OUT_DIR/isardvdi_hw_$1.prom"
	tmp=$(mktemp "$OUT_DIR/.isardvdi_hw_$1.XXXXXX") || return 1
	sort -u > "$tmp"
	if [ -s "$tmp" ]; then
		chmod 644 "$tmp" && mv -fT "$tmp" "$target"
	else
		rm -f "$tmp" "$target"
	fi
}

# -n standby: never wakes a sleeping disk
smart() {
	smartctl --scan | while read -r path flag type _; do
		[ "$flag" = "-d" ] || continue
		device="${path#/dev/}"
		case "$type" in
		*,*) device="$device"_"$type" ;;
		esac
		timeout -k 5 60 smartctl --json=g -n standby -i -H -A -d "$type" "$path" < /dev/null |
			awk -v device="$(printf '%s' "$device" | tr -c 'A-Za-z0-9\n' '_')" '
			function text(v) { sub(/^"/, "", v); sub(/"$/, "", v); return v }
			{
				key = $1
				value = $0
				sub(/^[^ ]+ = /, "", value)
				sub(/;$/, "", value)
				got[key] = value
			}
			key ~ /^json\.ata_smart_attributes\.table\[[0-9]+\]\.name$/ { rows[++n] = substr(key, 1, length(key) - 5) }
			function put(metric, v) { if (v != "") printf "smartctl_device_%s{device=\"%s\"} %s\n", metric, device, v }
			END {
				passed = got["json.smart_status.passed"]
				if (passed == "") exit
				printf "smartctl_device{device=\"%s\",model_name=\"%s\",firmware_version=\"%s\"} 1\n", device,
					text(got["json.model_name"]), text(got["json.firmware_version"])
				put("smart_status", passed == "true" ? 1 : 0)
				put("capacity_bytes", got["json.user_capacity.bytes"] != "" ? got["json.user_capacity.bytes"] : got["json.nvme_total_capacity"])
				nvme = "json.nvme_smart_health_information_log."
				put("critical_warning", got[nvme "critical_warning"])
				put("percentage_used", got[nvme "percentage_used"])
				put("media_errors", got[nvme "media_errors"])
				for (i = 1; i <= n; i++) {
					name = text(got[rows[i] ".name"])
					if (name ~ /^(Reallocated_Sector_Ct|Current_Pending_Sector|Offline_Uncorrectable|Reported_Uncorrect)$/)
						printf "smartctl_device_attribute{device=\"%s\",attribute_name=\"%s\",attribute_id=\"%s\",attribute_value_type=\"raw\"} %s\n",
							device, name, got[rows[i] ".id"], got[rows[i] ".raw.value"]
				}
			}'
	done
}

# The kernel driver only: FreeIPMI's own probing would touch the BMC ports behind its back
ipmi_run() {
	tool="$1"
	shift
	timeout -k 5 60 "$tool" -D OPENIPMI "$@" < /dev/null 2> /dev/null
}

ipmi() {
	[ -c "$IPMI_DEVICE" ] || return 0

	if sensors=$(ipmi_run ipmi-sensors --quiet-cache --sdr-cache-recreate --sdr-cache-directory="$TMP_DIR" \
		--ignore-unrecognized-events --comma-separated-output --no-header-output --output-sensor-state); then
		echo 'ipmi_up{collector="ipmi"} 1'
		printf '%s\n' "$sensors" | awk -F, '
			BEGIN {
				state["Nominal"] = 0; state["Warning"] = 1; state["Critical"] = 2
				metric["RPM"] = "fan_speed_rpm"; metric["C"] = "temperature_celsius"
				metric["V"] = "voltage_volts"; metric["W"] = "power_watts"; metric["A"] = "current_amperes"
			}
			$4 in state {
				gsub(/^ +| +$/, "", $2)
				gsub(/["\\]/, "", $2)
				labels = "id=\"" $1 "\",name=\"" $2 "\""
				if ($6 in metric) {
					kind = metric[$6]
					if ($5 != "N/A") printf "ipmi_%s{%s} %s\n", kind, labels, $5
					if (kind != "fan_speed_rpm") sub(/_[a-z]+$/, "", kind)
					else kind = "fan_speed"
					printf "ipmi_%s_state{%s} %d\n", kind, labels, state[$4]
				} else
					printf "ipmi_sensor_state{%s,type=\"%s\"} %d\n", labels, $3, state[$4]
			}'
	else
		echo 'ipmi_up{collector="ipmi"} 0'
	fi

	if sel=$(ipmi_run ipmi-sel --info); then
		echo 'ipmi_up{collector="sel"} 1'
		printf '%s\n' "$sel" | awk -F: '/^Number of log entries/ { printf "ipmi_sel_logs_count %d\n", $2 }'
	else
		echo 'ipmi_up{collector="sel"} 0'
	fi
}

# Without a loaded driver nvidia-smi would load it, and a passthrough card must stay with vfio
gpu() {
	[ -e "$NVIDIA_DRIVER" ] || return 0
	timeout -k 5 30 chroot /rootfs nvidia-smi --format=csv,noheader,nounits \
		--query-gpu=uuid,name,driver_version,utilization.gpu,memory.used,memory.total,temperature.gpu,ecc.errors.uncorrected.volatile.total < /dev/null |
		awk -F', ' '
			function put(metric, v, factor) { if (v ~ /^[0-9.]+$/) printf "nvidia_smi_%s{uuid=\"%s\"} %.15g\n", metric, $1, v * factor }
			$1 ~ /^GPU-/ {
				sub(/^GPU-/, "", $1)
				printf "nvidia_smi_gpu_info{uuid=\"%s\",name=\"%s\",driver_version=\"%s\"} 1\n", $1, $2, $3
				put("utilization_gpu_ratio", $4, 0.01)
				put("memory_used_bytes", $5, 1048576)
				put("memory_total_bytes", $6, 1048576)
				put("temperature_gpu", $7, 1)
				put("ecc_errors_uncorrected_volatile_total", $8, 1)
			}'
}

case "$1" in
smart | ipmi | gpu) "$1" | publish "$1" ;;
*)
	echo "usage: hw-stats.sh smart|ipmi|gpu" >&2
	exit 2
	;;
esac
