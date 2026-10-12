from pathlib import Path

RUN_SH = Path(__file__).resolve().parents[1] / "run.sh"


def test_the_admin_is_not_pid_1_so_the_vswitchd_watchdog_can_stop_it():
    lines = [line.strip() for line in RUN_SH.read_text().splitlines()]
    assert "pkill -TERM -f isardvdi-vpn-admin" in lines
    assert "isardvdi-vpn-admin" in lines
    assert "exec isardvdi-vpn-admin" not in lines
