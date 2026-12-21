# SPDX-License-Identifier: AGPL-3.0-or-later

"""hw-stats.sh turns what the host's tools print into textfile metrics."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = (
    Path(__file__).resolve().parents[3] / "docker" / "grafana-alloy" / "hw-stats.sh"
)

NVME = """json = {};
json.device.name = "/dev/nvme0";
json.model_name = "Micron_7450_MTFDKBA480TFR";
json.serial_number = "SN1";
json.firmware_version = "E2MU200";
json.nvme_total_capacity = 480103981056;
json.smart_status.passed = true;
json.nvme_smart_health_information_log.critical_warning = 0;
json.nvme_smart_health_information_log.percentage_used = 3;
json.nvme_smart_health_information_log.media_errors = 0;
"""

SATA = """json = {};
json.model_name = "SEAGATE ST4000";
json.serial_number = "SN2";
json.firmware_version = "SN04";
json.user_capacity.bytes = 4000787030016;
json.ata_smart_attributes.table[0].id = 5;
json.ata_smart_attributes.table[0].name = "Reallocated_Sector_Ct";
json.ata_smart_attributes.table[0].value = 98;
json.ata_smart_attributes.table[0].raw.value = 24;
json.ata_smart_attributes.table[0].raw.string = "24";
json.ata_smart_attributes.table[1].id = 9;
json.ata_smart_attributes.table[1].name = "Power_On_Hours";
json.ata_smart_attributes.table[1].raw.value = 100;
json.smart_status.passed = false;
"""

SENSORS = """4,CPU Temp,Temperature,Nominal,62.00,C,'OK'
674,FAN1,Fan,Critical,0.00,RPM,'At or Below (<=) Lower Critical Threshold'
741,FAN2,Fan,N/A,N/A,RPM,N/A
1076,12V,Voltage,Warning,11.90,V,'OK'
2148,PS1 Status,Power Supply,Critical,N/A,N/A,'Power Supply input lost (AC/DC)'
2282,NVMe_SSDA Temp ,Temperature,N/A,N/A,C,N/A
"""

SEL = """SEL version                            : 1.5
Number of log entries                  : 412
Recent addition timestamp              : 12/16/2026 - 11:09:07
"""

GPU = """GPU-1111, NVIDIA A16-8Q, 580.65.05, 25, 1024, 15356, 41, 3
GPU-2222, NVIDIA A16, 580.65.05, [N/A], 0, 15356, 39, [N/A]
"""


@pytest.fixture
def host(tmp_path):
    if shutil.which("awk") is None or shutil.which("timeout") is None:
        pytest.skip("the script needs awk and timeout")
    (tmp_path / "bin").mkdir()
    (tmp_path / "out").mkdir()
    return tmp_path


def _stub(host, name, body):
    path = host / "bin" / name
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(0o755)


def _prints(host, name, text):
    (host / f"{name}.txt").write_text(text, encoding="utf-8")
    return f"cat {host / f'{name}.txt'}"


def _run(host, probe, ipmi_device="/dev/null", nvidia_driver="/dev/null"):
    done = subprocess.run(
        ["sh", str(SCRIPT), probe],
        capture_output=True,
        text=True,
        env={
            "PATH": f"{host / 'bin'}:{os.environ['PATH']}",
            "HW_STATS_DIR": str(host / "out"),
            "HW_STATS_TMP_DIR": str(host),
            "HW_STATS_IPMI_DEVICE": ipmi_device,
            "HW_STATS_NVIDIA_DRIVER": nvidia_driver,
        },
    )
    assert done.returncode == 0, done.stderr
    assert not list((host / "out").glob(".*")), "a temporary file was left behind"
    target = host / "out" / f"isardvdi_hw_{probe}.prom"
    return target.read_text(encoding="utf-8").splitlines() if target.exists() else None


def test_smart_reads_every_disk_the_scan_lists(host):
    nvme, sata = _prints(host, "nvme", NVME), _prints(host, "sata", SATA)
    scan = _prints(
        host,
        "scan",
        "/dev/nvme0 -d nvme # /dev/nvme0, NVMe device\n"
        "/dev/bus/0 -d megaraid,8 # /dev/bus/0 [megaraid_disk_08], SCSI device\n",
    )
    _stub(
        host,
        "smartctl",
        f'case "$*" in --scan) {scan} ;; *megaraid*) {sata}; exit 8 ;; *) {nvme} ;; esac',
    )
    lines = _run(host, "smart")
    assert (
        'smartctl_device{device="nvme0",model_name="Micron_7450_MTFDKBA480TFR",'
        'firmware_version="E2MU200"} 1'
    ) in lines
    assert 'smartctl_device_smart_status{device="nvme0"} 1' in lines
    assert 'smartctl_device_percentage_used{device="nvme0"} 3' in lines
    assert 'smartctl_device_media_errors{device="nvme0"} 0' in lines
    assert 'smartctl_device_capacity_bytes{device="nvme0"} 480103981056' in lines
    assert 'smartctl_device_smart_status{device="bus_0_megaraid_8"} 0' in lines
    assert (
        'smartctl_device_attribute{device="bus_0_megaraid_8",'
        'attribute_name="Reallocated_Sector_Ct",attribute_id="5",attribute_value_type="raw"} 24'
    ) in lines
    assert (
        'smartctl_device_capacity_bytes{device="bus_0_megaraid_8"} 4000787030016'
        in lines
    )
    assert not any("Power_On_Hours" in line for line in lines)
    assert not any("SN1" in line or "SN2" in line for line in lines)


def test_smart_never_wakes_a_sleeping_disk(host):
    scan = _prints(host, "scan", "/dev/sda -d sat # /dev/sda [SAT], ATA device\n")
    _stub(
        host,
        "smartctl",
        f'echo "$*" >> {host}/calls\ncase "$*" in --scan) {scan} ;; esac',
    )
    assert _run(host, "smart") is None
    calls = (host / "calls").read_text(encoding="utf-8").splitlines()
    assert len(calls) == 2 and "-n standby" in calls[1]


def test_a_disk_without_smart_is_left_out(host):
    scan = _prints(host, "scan", "/dev/sda -d scsi # /dev/sda, SCSI device\n")
    _stub(
        host,
        "smartctl",
        f'case "$*" in --scan) {scan} ;; *) echo \'json.model_name = "QEMU";\' ;; esac',
    )
    assert _run(host, "smart") is None


def _bmc(host):
    _stub(host, "ipmi-sensors", _prints(host, "sensors", SENSORS))
    _stub(host, "ipmi-sel", _prints(host, "sel", SEL))


def test_ipmi_maps_units_and_states(host):
    _bmc(host)
    lines = _run(host, "ipmi")
    assert 'ipmi_up{collector="ipmi"} 1' in lines
    assert 'ipmi_temperature_celsius{id="4",name="CPU Temp"} 62.00' in lines
    assert 'ipmi_temperature_state{id="4",name="CPU Temp"} 0' in lines
    assert 'ipmi_fan_speed_rpm{id="674",name="FAN1"} 0.00' in lines
    assert 'ipmi_fan_speed_state{id="674",name="FAN1"} 2' in lines
    assert 'ipmi_voltage_state{id="1076",name="12V"} 1' in lines
    assert 'ipmi_sensor_state{id="2148",name="PS1 Status",type="Power Supply"} 2' in (
        lines
    )
    assert "ipmi_sel_logs_count 412" in lines
    assert not any("FAN2" in line or "SSDA" in line for line in lines)


def test_ipmi_only_uses_the_kernel_driver(host):
    for tool in ("ipmi-sensors", "ipmi-sel"):
        _stub(host, tool, f'echo "$*" >> {host}/calls')
    _run(host, "ipmi")
    calls = (host / "calls").read_text(encoding="utf-8").splitlines()
    assert len(calls) == 2 and all(c.startswith("-D OPENIPMI ") for c in calls)


def test_a_bmc_that_does_not_answer_is_down_and_leaves_no_old_value(host):
    _bmc(host)
    _run(host, "ipmi")
    _stub(host, "ipmi-sensors", "exit 1")
    _stub(host, "ipmi-sel", "exit 1")
    assert _run(host, "ipmi") == [
        'ipmi_up{collector="ipmi"} 0',
        'ipmi_up{collector="sel"} 0',
    ]


def test_a_host_without_a_bmc_writes_nothing(host):
    _bmc(host)
    assert _run(host, "ipmi", ipmi_device="/nonexistent") is None


def test_gpu_converts_units_and_skips_what_the_card_does_not_report(host):
    _stub(
        host,
        "chroot",
        f'[ "$1 $2" = "/rootfs nvidia-smi" ] || exit 1\n{_prints(host, "gpu", GPU)}',
    )
    lines = _run(host, "gpu")
    assert (
        'nvidia_smi_gpu_info{uuid="1111",name="NVIDIA A16-8Q",driver_version="580.65.05"} 1'
    ) in lines
    assert 'nvidia_smi_utilization_gpu_ratio{uuid="1111"} 0.25' in lines
    assert 'nvidia_smi_memory_used_bytes{uuid="1111"} 1073741824' in lines
    assert 'nvidia_smi_memory_total_bytes{uuid="1111"} 16101933056' in lines
    assert 'nvidia_smi_temperature_gpu{uuid="2222"} 39' in lines
    assert 'nvidia_smi_ecc_errors_uncorrected_volatile_total{uuid="1111"} 3' in lines
    for missing in ("utilization", "ecc_errors"):
        assert not any(missing in line and "2222" in line for line in lines)


def test_gpu_never_runs_nvidia_smi_without_a_loaded_driver(host):
    _stub(host, "chroot", f"touch {host}/called")
    assert _run(host, "gpu", nvidia_driver="/nonexistent") is None
    assert not (host / "called").exists()


def test_a_gpu_that_stops_answering_leaves_no_old_value(host):
    _stub(host, "chroot", _prints(host, "gpu", GPU))
    assert _run(host, "gpu")
    _stub(host, "chroot", 'echo "Unable to determine the device handle"; exit 15')
    assert _run(host, "gpu") is None


def test_an_unknown_probe_is_refused(host):
    done = subprocess.run(["sh", str(SCRIPT), "x; id"], capture_output=True, text=True)
    assert done.returncode == 2 and done.stdout == ""
