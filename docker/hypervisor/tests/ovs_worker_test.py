"""Unit tests for the OVS worker daemon.

Run locally:
    cd docker/hypervisor && python -m pytest tests/ovs_worker_test.py -v
"""

import pytest
from isardvdi_hypervisor import ovs_worker


def _worker_without_init():
    """Bypass OvsWorker.__init__ (which shells out to ovs-vsctl); the
    methods under test do not depend on instance attributes."""
    return object.__new__(ovs_worker.OvsWorker)


def _domain_xml(mappings_xml: str) -> str:
    return (
        "<domain>"
        "<metadata>"
        '<isard:isard xmlns:isard="http://isardvdi.com">'
        f"<isard:mac2network>{mappings_xml}</isard:mac2network>"
        "</isard:isard>"
        "</metadata>"
        "</domain>"
    )


# lab_opts key -> the lab_* attribute name carried on <isard:mapping>.
_LAB_ATTR_NAMES = {
    "mac_spoofing": "lab_mac_spoofing",
    "stp_bpdu": "lab_stp_bpdu",
    "broadcast_unlimited": "lab_bcast_unlimited",
    "multicast_unlimited": "lab_mcast_unlimited",
}
_LAB_FLAGS = list(_LAB_ATTR_NAMES)


def _lab_attrs(**flags) -> str:
    """Build the lab_* XML attribute string; values are used verbatim,
    e.g. _lab_attrs(mac_spoofing="true", stp_bpdu="false")."""
    return "".join(f' {_LAB_ATTR_NAMES[k]}="{v}"' for k, v in flags.items())


def _all_lab_attrs(value: str) -> str:
    return _lab_attrs(**{f: value for f in _LAB_FLAGS})


def _unicast_attrs(limit=None, rate=None, burst=None) -> str:
    """Build the per-network unicast-limit XML attribute string."""
    out = ""
    if limit is not None:
        out += f' lab_unicast_limit="{limit}"'
    if rate is not None:
        out += f' lab_unicast_rate="{rate}"'
    if burst is not None:
        out += f' lab_unicast_burst="{burst}"'
    return out


def _expect_lab_opts(bools_value, unicast_limit=False, rate=10000, burst=20000):
    """The full parse_lab_opts shape: four relaxation bools + the per-network
    unicast meter (OPT-IN: off by default, rate/burst parsed to the module
    defaults so they are ready if enabled)."""
    d = {f: bools_value for f in _LAB_FLAGS}
    d.update(unicast_limit=unicast_limit, unicast_rate=rate, unicast_burst=burst)
    return d


# --------------------------------------------------------------------------
# _parse_mac2network_metadata: lab_* attributes -> iface["lab_opts"] dict
# --------------------------------------------------------------------------


def test_parse_mac2network_all_lab_flags_true():
    xml = _domain_xml(
        '<isard:mapping mac="52:54:00:aa:bb:01" kind="interface"'
        ' interface_id="if-lab" vlan_id="1002"' + _all_lab_attrs("true") + "/>"
    )
    parsed = _worker_without_init()._parse_mac2network_metadata(xml)
    assert parsed["52:54:00:aa:bb:01"]["lab_opts"] == _expect_lab_opts(True)


def test_parse_mac2network_all_lab_flags_false_explicit():
    xml = _domain_xml(
        '<isard:mapping mac="52:54:00:aa:bb:02" kind="interface"'
        ' interface_id="if-prod" vlan_id="1003"' + _all_lab_attrs("false") + "/>"
    )
    parsed = _worker_without_init()._parse_mac2network_metadata(xml)
    assert parsed["52:54:00:aa:bb:02"]["lab_opts"] == _expect_lab_opts(False)


def test_parse_mac2network_lab_flags_missing_default_false():
    """Legacy XML (pre-feature) has no lab_* attributes -> every flag False."""
    xml = _domain_xml(
        '<isard:mapping mac="52:54:00:aa:bb:03" kind="interface"'
        ' interface_id="if-legacy" vlan_id="1004"/>'
    )
    parsed = _worker_without_init()._parse_mac2network_metadata(xml)
    assert parsed["52:54:00:aa:bb:03"]["lab_opts"] == _expect_lab_opts(False)


@pytest.mark.parametrize("flag", _LAB_FLAGS)
def test_parse_mac2network_single_flag(flag):
    xml = _domain_xml(
        '<isard:mapping mac="52:54:00:aa:bb:07" kind="interface"'
        ' interface_id="if" vlan_id="1002"' + _lab_attrs(**{flag: "true"}) + "/>"
    )
    parsed = _worker_without_init()._parse_mac2network_metadata(xml)
    lab = parsed["52:54:00:aa:bb:07"]["lab_opts"]
    assert lab[flag] is True
    assert all(lab[other] is False for other in _LAB_FLAGS if other != flag)


@pytest.mark.parametrize("raw_value", ["true", "TRUE", "True", "tRuE"])
def test_parse_mac2network_lab_flag_case_insensitive(raw_value):
    xml = _domain_xml(
        '<isard:mapping mac="52:54:00:aa:bb:04" kind="interface"'
        ' interface_id="if" vlan_id="1005"' + _lab_attrs(mac_spoofing=raw_value) + "/>"
    )
    parsed = _worker_without_init()._parse_mac2network_metadata(xml)
    assert parsed["52:54:00:aa:bb:04"]["lab_opts"]["mac_spoofing"] is True


@pytest.mark.parametrize("raw_value", ["1", "yes", "on", "garbage", ""])
def test_parse_mac2network_lab_flag_non_true_strings_are_false(raw_value):
    xml = _domain_xml(
        '<isard:mapping mac="52:54:00:aa:bb:05" kind="interface"'
        ' interface_id="if" vlan_id="1006"' + _lab_attrs(mac_spoofing=raw_value) + "/>"
    )
    parsed = _worker_without_init()._parse_mac2network_metadata(xml)
    assert parsed["52:54:00:aa:bb:05"]["lab_opts"]["mac_spoofing"] is False


def test_parse_mac2network_user_network_has_no_lab_opts():
    """kind="user_network" is wireguard infrastructure; lab options never
    apply there and the parser must not expose a lab_opts dict for it."""
    xml = _domain_xml(
        '<isard:mapping mac="52:54:00:aa:bb:06" kind="user_network"'
        ' network_id="net-x" metadata_id="42"' + _all_lab_attrs("true") + "/>"
    )
    parsed = _worker_without_init()._parse_mac2network_metadata(xml)
    assert (
        "lab_opts" not in parsed["52:54:00:aa:bb:06"]
    ), "wireguard/user_network must never expose lab options"


# --------------------------------------------------------------------------
# _parse_interfaces propagates lab_opts into iface dicts
# --------------------------------------------------------------------------


def _full_domain_xml(target_dev: str, mac: str, lab_attrs: str = ""):
    return f"""<domain>
  <metadata>
    <isard:isard xmlns:isard="http://isardvdi.com">
      <isard:mac2network>
        <isard:mapping mac="{mac}" kind="interface"
                       interface_id="if-x" vlan_id="1002"{lab_attrs}/>
      </isard:mac2network>
    </isard:isard>
  </metadata>
  <devices>
    <interface type="ethernet">
      <mac address="{mac}"/>
      <target dev="{target_dev}"/>
      <model type="virtio"/>
    </interface>
  </devices>
</domain>"""


def test_parse_interfaces_propagates_lab_opts():
    xml = _full_domain_xml(
        "vnet99", "52:54:00:00:01:01", _lab_attrs(mac_spoofing="true")
    )
    interfaces = _worker_without_init()._parse_interfaces(xml)
    assert len(interfaces) == 1
    assert interfaces[0]["lab_opts"]["mac_spoofing"] is True
    assert interfaces[0]["lab_opts"]["stp_bpdu"] is False


def test_parse_interfaces_lab_opts_missing_defaults_all_false():
    """Legacy domain XML without lab_* attributes -> all flags False."""
    xml = _full_domain_xml("vnet99", "52:54:00:00:01:03", lab_attrs="")
    interfaces = _worker_without_init()._parse_interfaces(xml)
    assert interfaces[0]["lab_opts"] == _expect_lab_opts(False)


# --------------------------------------------------------------------------
# _flow_add: flag-driven flow set
# --------------------------------------------------------------------------


def _domain_xml_with_vlan(mac: str, vlan_id: str, lab_attrs: str = ""):
    """Like _full_domain_xml but with a configurable vlan_id."""
    return f"""<domain>
  <metadata>
    <isard:isard xmlns:isard="http://isardvdi.com">
      <isard:mac2network>
        <isard:mapping mac="{mac}" kind="interface"
                       interface_id="if-x" vlan_id="{vlan_id}"{lab_attrs}/>
      </isard:mac2network>
    </isard:isard>
  </metadata>
  <devices>
    <interface type="ethernet">
      <mac address="{mac}"/>
      <target dev="vnet42"/>
      <model type="virtio"/>
    </interface>
  </devices>
</domain>"""


# ofport stubbed to 42 -> meter_base = 100 + 42*10 = 520
_OFPORT = 42
_METER_BASE = 100 + _OFPORT * 10
_METER_BCAST = _METER_BASE + 2
_METER_MCAST = _METER_BASE + 3
_METER_UNICAST = _METER_BASE + 4


def _worker_ready_for_flow_add(monkeypatch, captured_flows, captured_meters):
    """Build a worker with __init__ bypassed and every dependency of
    _flow_add stubbed so the only observable side effects are the list of
    OpenFlow rules (captured_flows) and the meter specs (captured_meters)."""
    import threading
    from collections import defaultdict

    worker = _worker_without_init()
    worker.domains = defaultdict(ovs_worker.DomainState)
    worker.lock = threading.Lock()
    worker.process_queue = type("Q", (), {"qsize": staticmethod(lambda: 0)})()
    worker.guests_infra_cidr = "10.0.0.0/24"
    worker.geneve_port = "9"
    worker._add_port_to_ovs = lambda *a, **k: True
    worker._get_port_ofport = lambda port: _OFPORT
    worker._set_port_tag = lambda *a, **k: None
    worker._ofctl_mod_port = lambda *a, **k: True

    # BPDU-tunnel side effects (groups, from-geneve flow, port RSTP) go through
    # _ofctl / _set_port_rstp_enable, not the captured add-flows; record them.
    worker._rstp_calls = []
    worker._set_port_rstp_enable = lambda port, enabled: worker._rstp_calls.append(
        (port, enabled)
    )
    worker._ofctl_calls = []
    worker._ofctl = lambda *args: (worker._ofctl_calls.append(args), True)[1]
    worker._ofctl_del_flows = lambda matches: worker._ofctl_calls.append(
        ("del-flows", tuple(matches))
    )

    def fake_create_meters_batch(specs, in_place=False):
        captured_meters.extend(specs)
        return list(specs)

    worker._create_meters_batch = fake_create_meters_batch

    def fake_subprocess_run(cmd, **kwargs):
        if "add-flows" in cmd and kwargs.get("input"):
            captured_flows.extend(kwargs["input"].decode().strip().splitlines())
        return type("CP", (), {"returncode": 0, "stdout": b"", "stderr": b""})()

    monkeypatch.setattr(ovs_worker.subprocess, "run", fake_subprocess_run)
    return worker


def _meter_rate(meters, meter_id):
    for spec in meters:
        if spec[0] == meter_id:
            return spec[1]
    return None


def test_flow_add_default_is_strict(monkeypatch):
    """No lab options -> the strict anti-MAC-spoofing set, unchanged."""
    flows, meters = [], []
    worker = _worker_ready_for_flow_add(monkeypatch, flows, meters)
    worker._flow_add("dom", _domain_xml_with_vlan("52:54:00:00:10:01", "1002"))

    assert any(f"priority=198,in_port={_OFPORT},dl_src=" in f for f in flows)
    assert any("priority=197" in f and "actions=drop" in f for f in flows)
    assert not any("priority=201" in f for f in flows)
    assert not any("priority=202" in f for f in flows)


def test_flow_add_mac_spoofing_emits_permissive(monkeypatch):
    """mac_spoofing outside VLAN 4095 -> no priority=197 drop, no dl_src
    gate; permissive 200-202 set + unicast meter."""
    flows, meters = [], []
    worker = _worker_ready_for_flow_add(monkeypatch, flows, meters)
    worker._flow_add(
        "dom",
        _domain_xml_with_vlan(
            "52:54:00:00:10:02", "1002", _lab_attrs(mac_spoofing="true")
        ),
    )

    assert not any("priority=197" in f and "actions=drop" in f for f in flows)
    assert not any("dl_src=" in f and "priority=198" in f for f in flows)
    assert any("priority=200" in f and "meter:" in f for f in flows)
    assert any("priority=202" in f for f in flows)
    assert _meter_rate(meters, _METER_UNICAST) == ovs_worker.MAC_SPOOF_UNICAST_RATE


def test_flow_add_mac_spoofing_catchall_unicast_has_no_in_port(monkeypatch):
    """The any-src unicast catch-all (priority=200) must NOT carry IN_PORT:
    reflecting EVERY unicast back to the sender would self-echo and MAC-flap
    nested guest bridges. Only the desktop's own MAC and frames destined TO
    its own MAC hairpin (see the own-unicast / to-own-MAC tests below)."""
    flows, meters = [], []
    worker = _worker_ready_for_flow_add(monkeypatch, flows, meters)
    worker._flow_add(
        "dom",
        _domain_xml_with_vlan(
            "52:54:00:00:10:02", "1002", _lab_attrs(mac_spoofing="true")
        ),
    )
    unicast = [f for f in flows if "priority=200" in f]
    assert unicast, "expected a priority=200 unicast catch-all; flows: " + repr(flows)
    for f in unicast:
        assert "IN_PORT" not in f, "catch-all must not reflect to in_port: " + f
        assert "NORMAL" in f


def test_flow_add_mac_spoofing_own_unicast_hairpins(monkeypatch):
    """The desktop's own-MAC unicast (priority=204, dl_src=D) must carry
    NORMAL,IN_PORT so the desktop's own stack can reach a nested node behind
    its own OVS port — the D->nested direction of the ticket #2277 matrix.
    This deliberately replaces the old regression that forbade it: same-port
    unicast hairpin for the own MAC is now required, and is consistent with
    the own broadcast/multicast (206/205) that already carry IN_PORT."""
    flows, meters = [], []
    worker = _worker_ready_for_flow_add(monkeypatch, flows, meters)
    mac = "52:54:00:00:10:02"
    worker._flow_add(
        "dom", _domain_xml_with_vlan(mac, "1002", _lab_attrs(mac_spoofing="true"))
    )
    own_uni = [f for f in flows if f"priority=204,in_port={_OFPORT},dl_src={mac}," in f]
    assert len(own_uni) == 1, "expected own-MAC unicast (204): " + repr(flows)
    assert "NORMAL,IN_PORT" in own_uni[0], own_uni[0]


def test_flow_add_mac_spoofing_to_own_mac_hairpins(monkeypatch):
    """A frame destined to the desktop's own MAC arriving on its own port
    (nested node -> desktop's own stack, the nested->D direction of #2277)
    must hairpin via IN_PORT. Its priority sits below the 52:54:00
    anti-impersonation drop (203) — so a 52:54:00 impostor targeting D is
    dropped, not hairpinned — and above the unicast catch-all (200)."""
    import re

    flows, meters = [], []
    worker = _worker_ready_for_flow_add(monkeypatch, flows, meters)
    mac = "52:54:00:00:10:02"
    worker._flow_add(
        "dom", _domain_xml_with_vlan(mac, "1002", _lab_attrs(mac_spoofing="true"))
    )
    to_own = [
        f for f in flows if f"in_port={_OFPORT},dl_dst={mac}" in f and "IN_PORT" in f
    ]
    assert len(to_own) == 1, "expected nested->D hairpin (dl_dst=D): " + repr(flows)
    prio = int(re.search(r"priority=(\d+)", to_own[0]).group(1))
    assert 200 < prio < 203, f"hairpin priority {prio} must be between 200 and 203"


def test_flow_add_mac_spoofing_bcast_mcast_keep_hairpin(monkeypatch):
    """Broadcast (202) / multicast (201) keep NORMAL,IN_PORT so sibling
    endpoints sharing one OVS port (GNS3 cloud) still receive the flood."""
    flows, meters = [], []
    worker = _worker_ready_for_flow_add(monkeypatch, flows, meters)
    worker._flow_add(
        "dom",
        _domain_xml_with_vlan(
            "52:54:00:00:10:02", "1002", _lab_attrs(mac_spoofing="true")
        ),
    )
    flood = [
        f
        for f in flows
        if ("priority=202" in f and "ff:ff:ff:ff:ff:ff" in f)
        or ("priority=201" in f and "01:00:00:00:00:00/01:00:00:00:00:00" in f)
    ]
    assert len(flood) == 2, "expected non-KVM bcast(202)+mcast(201): " + repr(flows)
    assert all("NORMAL,IN_PORT" in f for f in flood)


def test_flow_add_mac_spoofing_kvm_oui_guard(monkeypatch):
    """mac_spoofing must drop OTHER IsardVDI/KVM (52:54:00) source MACs so a
    lab VM cannot impersonate another desktop, while still allowing this
    desktop's own MAC and keeping non-KVM source MACs permissive."""
    flows, meters = [], []
    worker = _worker_ready_for_flow_add(monkeypatch, flows, meters)
    mac = "52:54:00:00:10:02"
    worker._flow_add(
        "dom", _domain_xml_with_vlan(mac, "1002", _lab_attrs(mac_spoofing="true"))
    )
    # priority=203: drop any 52:54:00 source MAC (other desktops)
    assert any(
        "priority=203" in f
        and "dl_src=52:54:00:00:00:00/ff:ff:ff:00:00:00" in f
        and "actions=drop" in f
        for f in flows
    ), "expected priority=203 KVM-OUI source drop; flows: " + repr(flows)
    # own-MAC allowed above the drop: 206 bcast + 205 mcast + 204 unicast,
    # all scoped to dl_src=mac
    assert any(
        "priority=206" in f and f"dl_src={mac}" in f and "ff:ff:ff:ff:ff:ff" in f
        for f in flows
    ), "expected own-MAC bcast allow; flows: " + repr(flows)
    assert any(
        "priority=205" in f
        and f"dl_src={mac}" in f
        and "01:00:00:00:00:00/01:00:00:00:00:00" in f
        for f in flows
    ), "expected own-MAC mcast allow; flows: " + repr(flows)
    assert any(
        "priority=204" in f and f"dl_src={mac}" in f for f in flows
    ), "expected own-MAC unicast allow; flows: " + repr(flows)
    # non-KVM catch-all (200 unicast no IN_PORT, 202 bcast, 201 mcast)
    assert any(
        "priority=200" in f and "NORMAL" in f and "IN_PORT" not in f for f in flows
    )
    assert any("priority=202" in f and "ff:ff:ff:ff:ff:ff" in f for f in flows)
    assert any(
        "priority=201" in f and "01:00:00:00:00:00/01:00:00:00:00:00" in f
        for f in flows
    )


def test_flow_add_mac_spoofing_bcast_strictly_above_mcast(monkeypatch):
    """ff:ff:ff:ff:ff:ff also satisfies the 01:00:.../01:00:... multicast
    mask; equal-priority overlap is undefined in OpenFlow, so the broadcast
    flow must sit strictly ABOVE its multicast sibling in every layer
    (own-MAC 206>205, non-KVM 202>201) so a broadcast storm is always
    accounted to the broadcast meter."""
    flows, meters = [], []
    worker = _worker_ready_for_flow_add(monkeypatch, flows, meters)
    worker._flow_add(
        "dom",
        _domain_xml_with_vlan(
            "52:54:00:00:10:02", "1002", _lab_attrs(mac_spoofing="true")
        ),
    )
    import re

    bcast = {
        int(re.search(r"priority=(\d+)", f).group(1))
        for f in flows
        if "ff:ff:ff:ff:ff:ff" in f
    }
    mcast = {
        int(re.search(r"priority=(\d+)", f).group(1))
        for f in flows
        if "01:00:00:00:00:00/01:00:00:00:00:00" in f
    }
    assert not bcast & mcast, (
        "broadcast and multicast flows must never share a priority: "
        f"bcast={bcast} mcast={mcast}"
    )


def test_flow_add_strict_bcast_strictly_above_mcast(monkeypatch):
    """Strict mode: broadcast meter flow at 200, multicast at 199 — never the
    same priority (broadcast also matches the multicast mask)."""
    flows, meters = [], []
    worker = _worker_ready_for_flow_add(monkeypatch, flows, meters)
    worker._flow_add("dom", _domain_xml_with_vlan("52:54:00:00:10:01", "1002"))
    assert any(
        "priority=200" in f and "ff:ff:ff:ff:ff:ff" in f and "meter:" in f
        for f in flows
    ), "expected strict bcast meter flow at 200; flows: " + repr(flows)
    assert any(
        "priority=199" in f
        and "01:00:00:00:00:00/01:00:00:00:00:00" in f
        and "meter:" in f
        for f in flows
    )
    assert not any("priority=199" in f and "ff:ff:ff:ff:ff:ff" in f for f in flows)


def test_flow_add_user_network_bcast_strictly_above_mcast(monkeypatch):
    """user_network (wireguard) metadata mode: same split, bcast 200 over
    mcast 199."""
    flows, meters = [], []
    worker = _worker_ready_for_flow_add(monkeypatch, flows, meters)
    mac = "52:54:00:00:10:08"
    xml = f"""<domain>
  <metadata>
    <isard:isard xmlns:isard="http://isardvdi.com">
      <isard:mac2network>
        <isard:mapping mac="{mac}" kind="user_network"
                       network_id="net-x" metadata_id="42"/>
      </isard:mac2network>
    </isard:isard>
  </metadata>
  <devices>
    <interface type="ethernet">
      <mac address="{mac}"/>
      <target dev="vnet42"/>
      <model type="virtio"/>
    </interface>
  </devices>
</domain>"""
    worker._flow_add("dom", xml)
    assert any(
        "priority=200" in f and "ff:ff:ff:ff:ff:ff" in f and "meter:" in f
        for f in flows
    ), "expected user_network bcast meter flow at 200; flows: " + repr(flows)
    assert any(
        "priority=199" in f
        and "01:00:00:00:00:00/01:00:00:00:00:00" in f
        and "meter:" in f
        for f in flows
    )
    assert not any("priority=199" in f and "ff:ff:ff:ff:ff:ff" in f for f in flows)


def test_flow_add_every_port_drops_forged_tunnel_mac(monkeypatch):
    """A guest must never source frames to BPDU_TUNNEL_MAC: it is multicast
    (flooded over geneve by the mcast catch-alls) and the remote from-geneve
    flow would rewrite it into a genuine BPDU on the far side. Every port
    kind gets a priority=250 ingress drop for it."""
    cases = [
        ("strict", _domain_xml_with_vlan("52:54:00:00:10:0a", "1002")),
        (
            "mac_spoofing",
            _domain_xml_with_vlan(
                "52:54:00:00:10:0b", "1002", _lab_attrs(mac_spoofing="true")
            ),
        ),
        (
            "stp_bpdu",
            _domain_xml_with_vlan(
                "52:54:00:00:10:0c", "1002", _lab_attrs(stp_bpdu="true")
            ),
        ),
        (
            "vlan4095",
            _domain_xml_with_vlan("52:54:00:00:10:0d", "4095"),
        ),
        (
            "user_network",
            """<domain>
  <metadata>
    <isard:isard xmlns:isard="http://isardvdi.com">
      <isard:mac2network>
        <isard:mapping mac="52:54:00:00:10:0e" kind="user_network"
                       network_id="net-x" metadata_id="42"/>
      </isard:mac2network>
    </isard:isard>
  </metadata>
  <devices>
    <interface type="ethernet">
      <mac address="52:54:00:00:10:0e"/>
      <target dev="vnet42"/>
      <model type="virtio"/>
    </interface>
  </devices>
</domain>""",
        ),
    ]
    for label, xml in cases:
        flows, meters = [], []
        worker = _worker_ready_for_flow_add(monkeypatch, flows, meters)
        worker._flow_add("dom-" + label, xml)
        assert any(
            "priority=250" in f
            and f"dl_dst={ovs_worker.BPDU_TUNNEL_MAC}" in f
            and "actions=drop" in f
            for f in flows
        ), f"expected forged-tunnel-MAC drop for {label}; flows: " + repr(flows)


def test_flow_add_strict_has_no_kvm_oui_guard(monkeypatch):
    """The 52:54:00 OUI drop is a mac_spoofing-only construct; strict mode
    (default) must not emit it."""
    flows, meters = [], []
    worker = _worker_ready_for_flow_add(monkeypatch, flows, meters)
    worker._flow_add("dom", _domain_xml_with_vlan("52:54:00:00:10:09", "1002"))
    assert not any("priority=203" in f for f in flows)
    assert not any("ff:ff:ff:00:00:00" in f for f in flows)


def test_flow_add_vlan_4095_ignores_all_lab_flags(monkeypatch):
    """Central security invariant: every lab flag is ignored on VLAN 4095
    (wireguard infra) — always strict priority=197 drop, never 201/202."""
    flows, meters = [], []
    worker = _worker_ready_for_flow_add(monkeypatch, flows, meters)
    worker._flow_add(
        "dom-4095",
        _domain_xml_with_vlan("52:54:00:00:40:95", "4095", _all_lab_attrs("true")),
    )
    assert any("priority=197" in f and "actions=drop" in f for f in flows)
    assert not any("priority=201" in f for f in flows)
    assert not any("priority=202" in f for f in flows)
    assert not any("priority=203" in f for f in flows)  # no mac_spoofing KVM guard
    # stp_bpdu is also ignored on 4095: no tunnel ingress flow, no group built.
    assert not any("priority=251" in f for f in flows)
    assert not worker._ofctl_calls


def test_flow_add_broadcast_unlimited_raises_bcast_meter(monkeypatch):
    """broadcast_unlimited raises the broadcast meter to the lab ceiling,
    independently of mac_spoofing (strict flows still present)."""
    flows, meters = [], []
    worker = _worker_ready_for_flow_add(monkeypatch, flows, meters)
    worker._flow_add(
        "dom",
        _domain_xml_with_vlan(
            "52:54:00:00:10:03", "1002", _lab_attrs(broadcast_unlimited="true")
        ),
    )
    assert _meter_rate(meters, _METER_BCAST) == ovs_worker.BCAST_LAB_RATE
    # mac_spoofing was NOT set -> strict set still applies
    assert any("priority=197" in f and "actions=drop" in f for f in flows)


def test_flow_add_multicast_unlimited_raises_mcast_meter(monkeypatch):
    flows, meters = [], []
    worker = _worker_ready_for_flow_add(monkeypatch, flows, meters)
    worker._flow_add(
        "dom",
        _domain_xml_with_vlan(
            "52:54:00:00:10:04", "1002", _lab_attrs(multicast_unlimited="true")
        ),
    )
    assert _meter_rate(meters, _METER_MCAST) == ovs_worker.MCAST_LAB_RATE


def test_flow_add_default_meters_are_storm_protection(monkeypatch):
    """Without lab flags the bcast/mcast meters keep their strict defaults."""
    flows, meters = [], []
    worker = _worker_ready_for_flow_add(monkeypatch, flows, meters)
    worker._flow_add("dom", _domain_xml_with_vlan("52:54:00:00:10:05", "1002"))
    assert _meter_rate(meters, _METER_BCAST) == 10
    assert _meter_rate(meters, _METER_MCAST) == 500


# --------------------------------------------------------------------------
# _flow_add: BPDU tunneling (stp_bpdu)
# --------------------------------------------------------------------------

_METER_BPDU = _METER_BASE + 5


def test_flow_add_stp_bpdu_ingress_meter_and_rstp(monkeypatch):
    """stp_bpdu installs the priority=251 ingress flow targeting the per-VLAN
    ALL group, meters it, and disables port-level RSTP so ovsbr0 does not eat
    the guest BPDU."""
    flows, meters = [], []
    worker = _worker_ready_for_flow_add(monkeypatch, flows, meters)
    worker._flow_add(
        "dom",
        _domain_xml_with_vlan("52:54:00:00:10:06", "1002", _lab_attrs(stp_bpdu="true")),
    )
    ingress = [
        f for f in flows if "priority=251" in f and "in_port=" + str(_OFPORT) in f
    ]
    assert ingress, "expected a priority=251 BPDU ingress flow; flows: " + repr(flows)
    assert any("dl_dst=01:80:c2:00:00:00" in f and "group:1002" in f for f in ingress)
    assert _meter_rate(meters, _METER_BPDU) == ovs_worker.BPDU_TUNNEL_RATE
    # port-level RSTP disabled
    assert (
        "vnet42",
        False,
    ) in worker._rstp_calls or any(not en for (_, en) in worker._rstp_calls)


def test_flow_add_stp_bpdu_builds_groups_and_geneve_flow(monkeypatch):
    """stp_bpdu (re)builds both per-VLAN groups (ALL=vlan, LOCAL=8000+vlan) and
    installs the from-geneve reverse-rewrite flow."""
    flows, meters = [], []
    worker = _worker_ready_for_flow_add(monkeypatch, flows, meters)
    worker._flow_add(
        "dom",
        _domain_xml_with_vlan("52:54:00:00:10:07", "1002", _lab_attrs(stp_bpdu="true")),
    )
    joined = " || ".join(" ".join(map(str, c)) for c in worker._ofctl_calls)
    # ALL group: local port + geneve rewrite bucket
    assert "group_id=1002,type=all" in joined
    assert "mod_dl_dst:" + ovs_worker.BPDU_TUNNEL_MAC in joined
    assert "output:" + str(_OFPORT) in joined
    # LOCAL group: id 8000+vlan
    assert "group_id=9002,type=all" in joined
    # from-geneve reverse-rewrite flow back to the canonical BPDU MAC
    assert "dl_dst=" + ovs_worker.BPDU_TUNNEL_MAC in joined
    assert "mod_dl_dst:01:80:c2:00:00:00" in joined


def test_sync_bpdu_groups_geneve_bucket_pushes_vlan_tag(monkeypatch):
    """The geneve bucket egresses via a raw output: action, which bypasses
    the access-port tagging that only NORMAL applies — so the bucket itself
    must push the VLAN tag (mod_vlan_vid) or the remote from-geneve flow
    (dl_vlan=N) can never match and the tunnel silently drops every BPDU."""
    flows, meters = [], []
    worker = _worker_ready_for_flow_add(monkeypatch, flows, meters)
    worker._flow_add(
        "dom",
        _domain_xml_with_vlan("52:54:00:00:10:07", "1002", _lab_attrs(stp_bpdu="true")),
    )
    group_calls = [
        " ".join(map(str, c))
        for c in worker._ofctl_calls
        if "group_id=1002,type=all" in " ".join(map(str, c))
    ]
    assert group_calls, "ALL group was not built: " + repr(worker._ofctl_calls)
    all_group = group_calls[-1]
    # geneve bucket: rewrite + tag push + output to the geneve trunk
    assert (
        f"mod_dl_dst:{ovs_worker.BPDU_TUNNEL_MAC},mod_vlan_vid:1002,output:9"
        in all_group
    ), ("geneve bucket must push the VLAN tag before output: " + all_group)
    # local buckets stay untagged (they feed access ports)
    local_bucket = f"bucket=actions=output:{_OFPORT}"
    assert local_bucket in all_group


def test_sync_bpdu_groups_installs_from_geneve_flood_delivery(monkeypatch):
    """rstp-enable=false on the lab port excludes it from OVS NORMAL's flood
    domain, so cross-host ARP/broadcast/multicast/unlearned-unicast on the
    VLAN never reaches the lab port without an explicit rule. The fix
    installs a priority=200 from-geneve delivery flow that fans out via the
    local-only group (group_id=8000+vlan). It must NOT fall through to NORMAL
    (NORMAL would unicast to a learned lab port and duplicate every learned
    frame)."""
    flows, meters = [], []
    worker = _worker_ready_for_flow_add(monkeypatch, flows, meters)
    worker._flow_add(
        "dom",
        _domain_xml_with_vlan("52:54:00:00:10:08", "1002", _lab_attrs(stp_bpdu="true")),
    )
    add_flow_calls = [
        " ".join(map(str, c)) for c in worker._ofctl_calls if "add-flow" in c
    ]
    delivery = [
        c
        for c in add_flow_calls
        if "priority=200" in c and "in_port=9" in c and "dl_vlan=1002" in c
    ]
    assert delivery, (
        "expected a priority=200 from-geneve delivery add-flow for vlan 1002; "
        "add-flow calls: " + repr(add_flow_calls)
    )
    flow = delivery[0]
    # Must reuse the local-only group (group_id=8000+vlan) so deliveries fan
    # out only to local lab-STP ports, never re-egress to geneve.
    assert "group:9002" in flow, (
        "must reuse group_id=8000+vlan (9002) for from-geneve delivery: " + flow
    )
    # Must strip the VLAN tag before the group hits the access port.
    assert "strip_vlan" in flow, "must strip_vlan before delivering: " + flow
    # MUST NOT fall through to NORMAL — NORMAL learns A's MAC at the lab port
    # on the outgoing direction, then on the reply path unicasts to the same
    # port a second time, duplicating every learned-MAC frame (verified via
    # ofproto/trace: Datapath actions: pop_vlan,N,N).
    assert "NORMAL" not in flow, (
        "from-geneve flood-delivery must NOT fall through to NORMAL: " + flow
    )


def test_sync_bpdu_groups_teardown_when_no_ports(monkeypatch):
    """When the last lab-STP port on a VLAN is gone, _sync_bpdu_groups deletes
    both groups and the from-geneve flow (no dangling tunnel)."""
    import threading
    from collections import defaultdict

    worker = _worker_without_init()
    worker.domains = defaultdict(ovs_worker.DomainState)  # no bpdu ports anywhere
    worker.lock = threading.Lock()
    worker.geneve_port = "9"
    worker._ofctl_calls = []
    worker._ofctl = lambda *args: (worker._ofctl_calls.append(args), True)[1]
    worker._ofctl_del_flows = lambda matches: worker._ofctl_calls.append(
        ("del-flows", tuple(matches))
    )

    worker._sync_bpdu_groups({1002})

    joined = " || ".join(" ".join(map(str, c)) for c in worker._ofctl_calls)
    assert "del-groups" in joined and "group_id=1002" in joined
    assert "group_id=9002" in joined
    assert "del-flows" in joined
    # The teardown del-flows match must be broad enough (no dl_dst constraint)
    # to remove BOTH the priority=251 BPDU rewrite flow AND the new priority=200
    # from-geneve flood-delivery flow with a single call.
    del_calls = [c for c in worker._ofctl_calls if c[0] == "del-flows"]
    assert any(
        any("in_port=9,dl_vlan=1002" in m and "dl_dst=" not in m for m in c[1])
        for c in del_calls
    ), (
        "teardown match must omit dl_dst so it catches the priority=200 flow too: "
        + str(del_calls)
    )


class _OfportLookup:
    """Stands in for subprocess.run on `ovs-vsctl get Interface <x> ofport`;
    ``ofports`` maps an interface to its ofport, absent = no such port."""

    def __init__(self, ofports):
        self.ofports = ofports
        self.calls = 0

    def __call__(self, cmd, **kwargs):
        import subprocess

        self.calls += 1
        name = cmd[3]
        if name not in self.ofports:
            raise subprocess.CalledProcessError(1, cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout=self.ofports[name] + "\n")


def test_geneve_port_created_after_start_is_found(monkeypatch):
    """geneve-only: a tunnel port that appears after the worker started is picked up."""
    monkeypatch.setenv("DOMAIN", "hyper.example")
    lookup = _OfportLookup({})
    monkeypatch.setattr(ovs_worker.subprocess, "run", lookup)
    clock = [100.0]
    monkeypatch.setattr(ovs_worker.time, "monotonic", lambda: clock[0])

    worker = _worker_without_init()
    worker._discover_geneve_port()
    assert worker.geneve_port is None

    lookup.ofports["vpn-geneve"] = "7"
    clock[0] += ovs_worker.OvsWorker.GENEVE_PORT_RETRY_S
    assert worker.geneve_port == "7"

    # once found it is not looked up again
    calls = lookup.calls
    assert worker.geneve_port == "7"
    assert lookup.calls == calls


def test_missing_geneve_port_lookup_is_throttled(monkeypatch):
    monkeypatch.setenv("DOMAIN", "")
    lookup = _OfportLookup({})
    monkeypatch.setattr(ovs_worker.subprocess, "run", lookup)
    clock = [100.0]
    monkeypatch.setattr(ovs_worker.time, "monotonic", lambda: clock[0])

    worker = _worker_without_init()
    worker._discover_geneve_port()
    calls = lookup.calls
    for _ in range(5):
        assert worker.geneve_port is None
    assert lookup.calls == calls, "looked up again before the retry interval"


def test_geneve_port_without_ofport_is_not_taken(monkeypatch):
    monkeypatch.setenv("DOMAIN", "")
    monkeypatch.setattr(
        ovs_worker.subprocess, "run", _OfportLookup({"vpn-geneve": "[]"})
    )
    worker = _worker_without_init()
    assert worker._discover_geneve_port() is None


def test_wireguard_geneve_port_is_named_after_the_domain(monkeypatch):
    monkeypatch.setenv("DOMAIN", "hyper.example")
    monkeypatch.setattr(
        ovs_worker.subprocess,
        "run",
        _OfportLookup({"hyper.example": "3", "vpn-geneve": "8"}),
    )
    worker = _worker_without_init()
    assert worker._discover_geneve_port() == "3"


# --------------------------------------------------------------------------
# Per-network unicast rate meter on the strict (non-4095) flow 198. OPT-IN:
# absent -> off (plain NORMAL, as main). Covers parsing, the unset/legacy
# default (no meter), enabling with a value, the disable path, and VLAN 4095.
# --------------------------------------------------------------------------


def _parse_one(mac, vlan, lab_attrs=""):
    xml = _domain_xml_with_vlan(mac, vlan, lab_attrs)
    return _worker_without_init()._parse_mac2network_metadata(xml)[mac]["lab_opts"]


def test_parse_unicast_limit_absent_is_disabled():
    lab = _parse_one("52:54:00:00:20:01", "1002")
    assert lab["unicast_limit"] is False
    # rate/burst still parse to the module defaults, ready if enabled later
    assert lab["unicast_rate"] == ovs_worker.STRICT_UNICAST_RATE
    assert lab["unicast_burst"] == ovs_worker.STRICT_UNICAST_BURST


def test_parse_unicast_limit_enabled_custom_values():
    lab = _parse_one(
        "52:54:00:00:20:02",
        "1002",
        _unicast_attrs(limit="true", rate=50000, burst=80000),
    )
    assert lab["unicast_limit"] is True
    assert lab["unicast_rate"] == 50000
    assert lab["unicast_burst"] == 80000


def test_parse_unicast_limit_only_true_enables():
    # explicit false and any non-"true" string alike leave it disabled
    assert (
        _parse_one("52:54:00:00:20:03", "1002", _unicast_attrs(limit="false"))[
            "unicast_limit"
        ]
        is False
    )
    assert (
        _parse_one("52:54:00:00:20:06", "1002", _unicast_attrs(limit="1"))[
            "unicast_limit"
        ]
        is False
    )
    assert (
        _parse_one("52:54:00:00:20:07", "1002", _unicast_attrs(limit="true"))[
            "unicast_limit"
        ]
        is True
    )


def test_parse_unicast_burst_clamped_to_rate():
    lab = _parse_one("52:54:00:00:20:04", "1002", _unicast_attrs(rate=40000, burst=10))
    assert lab["unicast_rate"] == 40000
    assert lab["unicast_burst"] == 40000  # burst < rate -> clamped up to rate


def test_parse_unicast_invalid_rate_uses_default():
    lab = _parse_one("52:54:00:00:20:05", "1002", _unicast_attrs(rate="abc"))
    assert lab["unicast_rate"] == ovs_worker.STRICT_UNICAST_RATE


def test_flow_add_strict_unicast_unset_is_plain_normal(monkeypatch):
    """No unicast attributes (upgrade / untouched network) -> flow 198 stays bare
    NORMAL and no unicast meter is created: identical to main."""
    flows, meters = [], []
    worker = _worker_ready_for_flow_add(monkeypatch, flows, meters)
    worker._flow_add("dom", _domain_xml_with_vlan("52:54:00:00:20:10", "1002"))
    p198 = [f for f in flows if "priority=198,in_port=" in f and "dl_src=" in f]
    assert p198
    for f in p198:
        assert "meter:" not in f and "NORMAL" in f
    assert _meter_rate(meters, _METER_UNICAST) is None


def test_flow_add_strict_unicast_enabled_is_metered(monkeypatch):
    """Enabling the limit (no explicit rate) meters flow 198 at the module rate
    and creates the unicast meter."""
    flows, meters = [], []
    worker = _worker_ready_for_flow_add(monkeypatch, flows, meters)
    worker._flow_add(
        "dom",
        _domain_xml_with_vlan(
            "52:54:00:00:20:15", "1002", _unicast_attrs(limit="true")
        ),
    )
    p198 = [f for f in flows if "priority=198,in_port=" in f and "dl_src=" in f]
    assert any(f"meter:{_METER_UNICAST}" in f and "NORMAL" in f for f in p198)
    assert _meter_rate(meters, _METER_UNICAST) == ovs_worker.STRICT_UNICAST_RATE


def test_flow_add_strict_unicast_enabled_custom_rate(monkeypatch):
    flows, meters = [], []
    worker = _worker_ready_for_flow_add(monkeypatch, flows, meters)
    worker._flow_add(
        "dom",
        _domain_xml_with_vlan(
            "52:54:00:00:20:11",
            "1002",
            _unicast_attrs(limit="true", rate=50000, burst=90000),
        ),
    )
    assert any(
        f"meter:{_METER_UNICAST}" in f for f in flows if "priority=198,in_port=" in f
    )
    assert _meter_rate(meters, _METER_UNICAST) == 50000


def test_flow_add_strict_unicast_disabled_is_plain_normal(monkeypatch):
    """Explicitly disabling the limit leaves flow 198 as bare NORMAL and creates
    no unicast meter."""
    flows, meters = [], []
    worker = _worker_ready_for_flow_add(monkeypatch, flows, meters)
    worker._flow_add(
        "dom",
        _domain_xml_with_vlan(
            "52:54:00:00:20:12", "1002", _unicast_attrs(limit="false")
        ),
    )
    p198 = [f for f in flows if "priority=198,in_port=" in f and "dl_src=" in f]
    assert p198
    for f in p198:
        assert "meter:" not in f and "NORMAL" in f
    assert _meter_rate(meters, _METER_UNICAST) is None


def test_flow_add_vlan_4095_unicast_not_metered(monkeypatch):
    """VLAN 4095 (infra) keeps its flow-204 path: flow 198 stays bare NORMAL even
    when the network enables the unicast limit."""
    flows, meters = [], []
    worker = _worker_ready_for_flow_add(monkeypatch, flows, meters)
    worker._flow_add(
        "dom-4095",
        _domain_xml_with_vlan(
            "52:54:00:00:40:96", "4095", _unicast_attrs(limit="true", rate=50000)
        ),
    )
    p198 = [f for f in flows if "priority=198,in_port=" in f]
    assert p198
    for f in p198:
        assert "meter:" not in f
    assert _meter_rate(meters, _METER_UNICAST) is None


def test_flow_add_legacy_no_unicast_attr_is_unmetered(monkeypatch):
    """Backward compat: a domain from an OLD engine carries no lab_unicast_*
    attributes -> NO meter (identical to main). An upgrade changes nothing."""
    flows, meters = [], []
    worker = _worker_ready_for_flow_add(monkeypatch, flows, meters)
    worker._flow_add("dom", _domain_xml_with_vlan("52:54:00:00:20:13", "1002"))
    assert _meter_rate(meters, _METER_UNICAST) is None


def test_flow_add_mac_spoofing_unicast_meter_unchanged(monkeypatch):
    """mac_spoofing keeps its own unicast meter rate, independent of the strict
    per-network limit."""
    flows, meters = [], []
    worker = _worker_ready_for_flow_add(monkeypatch, flows, meters)
    worker._flow_add(
        "dom",
        _domain_xml_with_vlan(
            "52:54:00:00:20:14", "1002", _lab_attrs(mac_spoofing="true")
        ),
    )
    assert _meter_rate(meters, _METER_UNICAST) == ovs_worker.MAC_SPOOF_UNICAST_RATE


# --------------------------------------------------------------------------
# Lifecycle against a restarted or dead ovs-vswitchd
# --------------------------------------------------------------------------


def _cp(returncode=0, stdout=b""):
    return type("CP", (), {"returncode": returncode, "stdout": stdout, "stderr": b""})()


def _queueing_worker(monkeypatch, tmp_path, flows, meters):
    from queue import PriorityQueue

    monkeypatch.setattr(ovs_worker, "LOG_FILE", tmp_path / "worker.log")
    worker = _worker_ready_for_flow_add(monkeypatch, flows, meters)
    worker.process_queue = PriorityQueue()
    worker._task_counter = 0
    worker.stats = {"processed": 0, "skipped": 0, "coalesced": 0}
    worker.deleted_ports = []
    worker._del_ports_batch = lambda infos: worker.deleted_ports.extend(infos) or 0
    return worker


def _drain(worker):
    while not worker.process_queue.empty():
        _, _, task = worker.process_queue.get()
        task()


@pytest.mark.parametrize("reconnects", [1, 2])
def test_reconnect_of_a_running_domain_keeps_its_flows_and_ports(
    monkeypatch, tmp_path, reconnects
):
    flows, meters = [], []
    worker = _queueing_worker(monkeypatch, tmp_path, flows, meters)
    xml = _domain_xml_with_vlan("52:54:00:00:20:01", "4095")
    worker._flow_add("dom", xml)
    before = list(worker.domains["dom"].flows)

    for _ in range(reconnects):
        worker._handle_event({"domain": "dom", "status": "reconnect", "xml": xml})
        _drain(worker)

    state = worker.domains.get("dom")
    assert state is not None and state.running, "reconnect left the domain unmanaged"
    assert state.flows == before
    assert worker.deleted_ports == []


def test_reconnect_of_an_unknown_domain_adds_it(monkeypatch, tmp_path):
    flows, meters = [], []
    worker = _queueing_worker(monkeypatch, tmp_path, flows, meters)
    xml = _domain_xml_with_vlan("52:54:00:00:20:03", "4095")
    worker._handle_event({"domain": "dom", "status": "reconnect", "xml": xml})
    _drain(worker)
    assert worker.domains["dom"].running and flows


def test_flow_add_reads_the_geneve_ofport_again(monkeypatch):
    flows, meters = [], []
    worker = _worker_ready_for_flow_add(monkeypatch, flows, meters)
    worker.geneve_port = "1"
    monkeypatch.setenv("DOMAIN", "")
    fake = ovs_worker.subprocess.run

    def geneve_moved(cmd, **kwargs):
        if cmd == ["ovs-vsctl", "get", "Interface", "vpn-geneve", "ofport"]:
            return _cp(stdout="3\n")
        return fake(cmd, **kwargs)

    monkeypatch.setattr(ovs_worker.subprocess, "run", geneve_moved)
    worker._flow_add("dom", _domain_xml_with_vlan("52:54:00:00:20:02", "4095"))

    delivery = [f for f in flows if "priority=221," in f]
    assert delivery and all("in_port=3," in f for f in delivery), delivery


def test_flow_add_against_a_dead_ovs_vswitchd_adds_no_port(monkeypatch):
    flows, meters = [], []
    worker = _worker_ready_for_flow_add(monkeypatch, flows, meters)
    added = []
    worker._add_port_to_ovs = lambda *a, **k: added.append(a) or True
    fake = ovs_worker.subprocess.run

    def vswitchd_dead(cmd, **kwargs):
        if cmd[0] == "ovs-appctl":
            return _cp(returncode=1)
        return fake(cmd, **kwargs)

    monkeypatch.setattr(ovs_worker.subprocess, "run", vswitchd_dead)
    worker._flow_add("dom", _domain_xml_with_vlan("52:54:00:00:20:04", "4095"))

    assert added == []
    assert not worker.domains["dom"].running


def test_an_add_port_timeout_is_a_failed_port_not_a_crash(monkeypatch):
    worker = _worker_without_init()

    def hung(cmd, **kwargs):
        if "add-port" in cmd:
            raise ovs_worker.subprocess.TimeoutExpired(cmd, 5)
        return _cp(returncode=1 if "port-to-br" in cmd else 0)

    monkeypatch.setattr(ovs_worker.subprocess, "run", hung)
    assert worker._add_port_to_ovs("vnet1", vlan_tag=4095) is False


def _resyncing_worker(monkeypatch, tmp_path, flows, meters):
    worker = _queueing_worker(monkeypatch, tmp_path, flows, meters)
    worker.last_stats_time = 0
    worker.stats_interval = 3600
    for n in (1, 2):
        worker._flow_add(
            f"dom{n}", _domain_xml_with_vlan(f"52:54:00:00:30:0{n}", "4095")
        )
    worker._start_processor_thread()
    return worker


def _record_virsh(monkeypatch, virsh, add_flows_fails=False):
    fake = ovs_worker.subprocess.run

    def run(cmd, **kwargs):
        if cmd[0] == "virsh":
            virsh.append(cmd[1:])
            return _cp()
        if add_flows_fails and "add-flows" in cmd:
            raise ovs_worker.subprocess.CalledProcessError(1, cmd)
        return fake(cmd, **kwargs)

    monkeypatch.setattr(ovs_worker.subprocess, "run", run)
    monkeypatch.setattr(ovs_worker.time, "sleep", lambda s: None)


def test_a_resync_reapplies_every_running_domain_and_renews_dhcp(monkeypatch, tmp_path):
    flows, meters = [], []
    worker = _resyncing_worker(monkeypatch, tmp_path, flows, meters)
    installed = list(flows)
    flows.clear()
    virsh = []
    _record_virsh(monkeypatch, virsh)

    reply = worker._handle_event({"domain": "*", "status": "resync", "bounce": True})

    assert reply == {"ok": True, "domains": 2, "failed": []}
    assert sorted(flows) == sorted(installed)
    assert all(worker.domains[d].running for d in ("dom1", "dom2"))
    assert "*" not in worker.domains
    assert virsh == [
        ["domif-setlink", "dom1", "vnet42", "down"],
        ["domif-setlink", "dom2", "vnet42", "down"],
        ["domif-setlink", "dom1", "vnet42", "up"],
        ["domif-setlink", "dom2", "vnet42", "up"],
    ]


def test_a_resync_that_cannot_reapply_a_live_desktop_reports_failure(
    monkeypatch, tmp_path
):
    flows, meters = [], []
    worker = _resyncing_worker(monkeypatch, tmp_path, flows, meters)
    worker._get_port_ofport = lambda port, retries=3: _OFPORT
    virsh = []
    _record_virsh(monkeypatch, virsh, add_flows_fails=True)

    reply = worker._handle_event({"domain": "*", "status": "resync", "bounce": True})

    assert reply["ok"] is False
    assert sorted(reply["failed"]) == ["dom1", "dom2"]
    assert virsh == []


def test_a_resync_drops_a_desktop_whose_ports_are_gone(monkeypatch, tmp_path):
    flows, meters = [], []
    worker = _resyncing_worker(monkeypatch, tmp_path, flows, meters)
    worker._add_port_to_ovs = lambda *a, **k: False
    worker._get_port_ofport = lambda port, retries=3: None
    _record_virsh(monkeypatch, [])

    reply = worker._handle_event({"domain": "*", "status": "resync", "bounce": False})

    assert reply == {"ok": True, "domains": 2, "failed": []}
    assert "dom1" not in worker.domains and "dom2" not in worker.domains


def _recording_run(monkeypatch, worker, bundle_fails=False):
    """Record every command; the bundle input lines go to worker.bundles."""
    worker.commands, worker.bundles = [], []
    fake = ovs_worker.subprocess.run

    def run(cmd, **kwargs):
        worker.commands.append(list(cmd))
        if "--bundle" in cmd:
            worker.bundles.append(kwargs["input"].decode().splitlines())
            if bundle_fails:
                raise ovs_worker.subprocess.CalledProcessError(
                    1, cmd, stderr=b"refused"
                )
        return fake(cmd, **kwargs)

    monkeypatch.setattr(ovs_worker.subprocess, "run", run)


def test_a_reconnect_replaces_the_flows_in_one_bundle_without_a_window(
    monkeypatch, tmp_path
):
    flows, meters = [], []
    worker = _queueing_worker(monkeypatch, tmp_path, flows, meters)
    xml = _domain_xml_with_vlan("52:54:00:00:40:01", "4095")
    worker._flow_add("dom", xml)
    worker._ofctl_calls.clear()
    _recording_run(monkeypatch, worker)

    worker._handle_event({"domain": "dom", "status": "reconnect", "xml": xml})
    _drain(worker)

    cookie = f"cookie={ovs_worker.domain_cookie('dom'):#x}"
    assert len(worker.bundles) == 1
    bundle = worker.bundles[0]
    assert bundle[0] == f"delete {cookie}/-1"
    assert bundle[1:] and all(line.startswith(f"add {cookie},") for line in bundle[1:])
    assert any("priority=197" in line and "actions=drop" in line for line in bundle)
    removals = [
        c
        for c in worker._ofctl_calls
        if c and c[0] in ("del-flows",) or "del-meter" in c
    ]
    assert removals == [], removals


def test_an_unknown_geneve_port_installs_no_delivery_flow(monkeypatch):
    flows, meters = [], []
    worker = _worker_ready_for_flow_add(monkeypatch, flows, meters)
    worker.geneve_port = None
    added = []
    worker._add_port_to_ovs = lambda *a, **k: added.append(a) or True
    fake = ovs_worker.subprocess.run

    def geneve_gone(cmd, **kwargs):
        if cmd[:3] == ["ovs-vsctl", "get", "Interface"]:
            return _cp(stdout="-1\n")
        return fake(cmd, **kwargs)

    monkeypatch.setattr(ovs_worker.subprocess, "run", geneve_gone)
    assert (
        worker._flow_add("dom", _domain_xml_with_vlan("52:54:00:00:40:02", "4095"))
        is False
    )
    assert flows == [] and added == []
    assert not worker.domains["dom"].running


def test_an_add_port_timeout_takes_the_half_added_port_out(monkeypatch):
    worker = _worker_without_init()
    calls = []

    def hung(cmd, **kwargs):
        calls.append(cmd)
        if "add-port" in cmd:
            raise ovs_worker.subprocess.TimeoutExpired(cmd, 5)
        return _cp(returncode=1 if "port-to-br" in cmd else 0)

    monkeypatch.setattr(ovs_worker.subprocess, "run", hung)
    assert worker._add_port_to_ovs("vnet1", vlan_tag=4095) is False
    assert [
        "ovs-vsctl",
        "--no-wait",
        "--if-exists",
        "del-port",
        "ovsbr0",
        "vnet1",
    ] in calls


def test_a_refused_reapply_keeps_the_previous_flows(monkeypatch, tmp_path):
    flows, meters = [], []
    worker = _queueing_worker(monkeypatch, tmp_path, flows, meters)
    xml = _domain_xml_with_vlan("52:54:00:00:40:03", "4095")
    worker._flow_add("dom", xml)
    before = list(worker.domains["dom"].flows)
    _recording_run(monkeypatch, worker, bundle_fails=True)

    assert worker._flow_reconnect("dom", xml) is False
    state = worker.domains["dom"]
    assert state.running and state.degraded and state.flows == before
    assert worker.deleted_ports == []


def test_a_refused_first_apply_leaves_no_port_behind(monkeypatch, tmp_path):
    flows, meters = [], []
    worker = _queueing_worker(monkeypatch, tmp_path, flows, meters)
    _recording_run(monkeypatch, worker, bundle_fails=True)

    assert (
        worker._flow_add("dom", _domain_xml_with_vlan("52:54:00:00:40:04", "4095"))
        is False
    )
    assert not worker.domains["dom"].running
    assert [p["port"] for p in worker.deleted_ports] == ["vnet42"]


def test_a_domain_whose_ports_all_failed_is_not_marked_running(monkeypatch):
    flows, meters = [], []
    worker = _worker_ready_for_flow_add(monkeypatch, flows, meters)
    worker._add_port_to_ovs = lambda *a, **k: False
    worker._flow_add("dom", _domain_xml_with_vlan("52:54:00:00:20:05", "4095"))
    assert not worker.domains["dom"].running
    assert flows == []


# ovs-ofctl -O OpenFlow13 meter-stats: colon-delimited on OVS 3.7.1 and 4.0.0,
# band on its own line; the only producer of meter stats.
_REAL_METER_STATS = (
    "OFPST_METER reply (OF1.3) (xid=0x2):\n"
    "meter:522 flow_count:1 packet_in_count:900 byte_in_count:100000 duration:5.0s bands:\n"
    "0: packet_count:123 byte_count:9000\n"
    "meter:524 flow_count:1 packet_in_count:50 byte_in_count:6000 duration:5.0s bands:\n"
    "0: packet_count:7 byte_count:500\n"
)


def test_parse_meter_stats_decodes_real_ovs_format():
    """The real colon-delimited meter-stats text decodes: both meters map to
    ofport 42 ((id-100)//10), the +2/+4 type offsets, and the in/dropped counts
    read from the own-line band. Was the tripwire that pinned the format bug."""
    out = _worker_without_init()._parse_meter_stats(_REAL_METER_STATS, {})
    assert len(out) == 1, repr(out)
    entry = out[0]
    assert entry["port"] == "port42"
    assert entry["total_dropped"] == 123 + 7
    assert entry["meters"]["broadcast"] == {"in": 900, "dropped": 123}  # +2
    assert entry["meters"]["unicast"] == {"in": 50, "dropped": 7}  # +4


# Every meter-type offset, plus a sub-100 and an out-of-range-type meter that
# must be skipped. Real colon format, band on its own line; base = 100 + ofport*10.
_METER_STATS_ALL_TYPES = (
    "meter:520 flow_count:1 packet_in_count:5 byte_in_count:1 duration:5.0s bands:\n"
    "0: packet_count:1 byte_count:1\n"  # ofport 42 arp(+0)
    "meter:522 flow_count:1 packet_in_count:900 byte_in_count:1 duration:5.0s bands:\n"
    "0: packet_count:123 byte_count:1\n"  # ofport 42 broadcast(+2)
    "meter:523 flow_count:1 packet_in_count:800 byte_in_count:1 duration:5.0s bands:\n"
    "0: packet_count:45 byte_count:1\n"  # ofport 42 multicast(+3)
    "meter:524 flow_count:1 packet_in_count:50 byte_in_count:1 duration:5.0s bands:\n"
    "0: packet_count:7 byte_count:1\n"  # ofport 42 unicast(+4)
    "meter:525 flow_count:1 packet_in_count:20 byte_in_count:1 duration:5.0s bands:\n"
    "0: packet_count:3 byte_count:1\n"  # ofport 42 bpdu(+5)
    "meter:172 flow_count:1 packet_in_count:10 byte_in_count:1 duration:5.0s bands:\n"
    "0: packet_count:200 byte_count:1\n"  # ofport 7 broadcast(+2)
    "meter:50 flow_count:1 packet_in_count:999 byte_in_count:1 duration:5.0s bands:\n"
    "0: packet_count:999 byte_count:1\n"  # <100 -> skip
    "meter:528 flow_count:1 packet_in_count:1 byte_in_count:1 duration:5.0s bands:\n"
    "0: packet_count:1 byte_count:1\n"  # idx 8 -> skip
)


def test_parse_meter_stats_meter_id_map_and_ofport_math():
    """Locks the meter-id -> type map, the ofport formula ((id-100)//10), the
    dropped/in counts, the top-3-by-total_dropped ordering and the port_map
    enrichment, over the real colon format."""
    port_map = {
        42: {
            "domain": "d-a",
            "mac": "52:54:00:00:10:02",
            "port": "vnet42",
            "interface_id": "if-a",
        },
        7: {
            "domain": "d-b",
            "mac": "52:54:00:00:10:07",
            "port": "vnet7",
            "network_id": "net-b",
        },
    }
    out = _worker_without_init()._parse_meter_stats(_METER_STATS_ALL_TYPES, port_map)

    # sub-100 and out-of-range-type meters skipped -> only ofports 42 and 7
    assert len(out) == 2, repr(out)
    # ordered by total_dropped desc: ofport 7 (200) before ofport 42 (179)
    assert out[0]["domain"] == "d-b"
    assert out[0]["total_dropped"] == 200
    assert out[0]["network"] == "net-b"  # network_id -> "network"
    assert "interface" not in out[0]

    a = out[1]
    assert a["domain"] == "d-a"
    assert a["interface"] == "if-a"  # interface_id -> "interface"
    assert a["total_dropped"] == 1 + 123 + 45 + 7 + 3
    m = a["meters"]
    # the offsets a refactor would silently break
    assert m["arp"]["in"] == 5  # +0
    assert m["broadcast"]["dropped"] == 123  # +2
    assert m["multicast"]["dropped"] == 45  # +3
    assert m["unicast"]["dropped"] == 7  # +4  (mac_spoofing unicast catch-all)
    assert m["bpdu"]["dropped"] == 3  # +5  (stp_bpdu tunnel)
    assert "dhcp" not in m  # +1 not present in this fixture


def test_parse_meter_stats_all_zero_dropped_returns_empty():
    """Meters with zero dropped packets are not reported (only exceedances)."""
    zero = (
        "meter:522 flow_count:1 packet_in_count:900 byte_in_count:1 duration:5.0s bands:\n"
        "0: packet_count:0 byte_count:0\n"
        "meter:523 flow_count:1 packet_in_count:800 byte_in_count:1 duration:5.0s bands:\n"
        "0: packet_count:0 byte_count:0\n"
    )
    assert _worker_without_init()._parse_meter_stats(zero, {}) == []


_REAL_DUMP_FLOWS = (
    "NXST_FLOW reply (xid=0x4):\n"
    " cookie=0x0, duration=1.0s, table=0, n_packets=11, n_bytes=1, priority=250,in_port=42,dl_dst=01:80:c2:00:00:00 actions=drop\n"
    " cookie=0x0, duration=1.0s, table=0, n_packets=22, n_bytes=1, priority=207,ip,in_port=42,nw_src=10.0.0.0/24 actions=drop\n"
    " cookie=0x0, duration=1.0s, table=0, n_packets=33, n_bytes=1, priority=197,in_port=42 actions=drop\n"
    " cookie=0x0, duration=1.0s, table=0, n_packets=44, n_bytes=1, priority=205,in_port=42,dl_dst=ff:ff:ff:ff:ff:ff actions=drop\n"
    " cookie=0x0, duration=1.0s, table=0, n_packets=55, n_bytes=1, priority=205,in_port=42,dl_dst=01:00:00:00:00:00/01:00:00:00:00:00 actions=drop\n"
    " cookie=0x0, duration=1.0s, table=0, n_packets=66, n_bytes=1, priority=205,ipv6,in_port=42 actions=drop\n"
    " cookie=0x0, duration=1.0s, table=0, n_packets=77, n_bytes=1, priority=203,in_port=42,dl_src=52:54:00:00:00:00/ff:ff:ff:00:00:00 actions=drop\n"
    " cookie=0x0, duration=1.0s, table=0, n_packets=0, n_bytes=0, priority=250,in_port=99,dl_dst=01:80:c2:00:00:00 actions=drop\n"
)


def test_parse_blocked_flows_categories_and_zero_skip():
    """Each priority band lands in its category; the 52:54:00 impostor drop
    (203) folds into 'spoofing' with 207 and the 197 catch-all for the same
    ofport; and an n_packets=0 line is ignored."""
    port_map = {
        42: {
            "domain": "d-a",
            "mac": "52:54:00:00:10:02",
            "port": "vnet42",
            "interface_id": "if-a",
        }
    }
    out = _worker_without_init()._parse_blocked_flows(_REAL_DUMP_FLOWS, port_map)

    assert out["bpdu"][0]["packets"] == 11
    assert out["bpdu"][0]["interface"] == "if-a"
    # 207 (22) + 197-drop (33) + 203 KVM-OUI impostor drop (77) -> spoofing
    assert out["spoofing"][0]["packets"] == 22 + 33 + 77
    assert out["broadcast"][0]["packets"] == 44
    assert out["multicast"][0]["packets"] == 55
    assert out["ipv6"][0]["packets"] == 66
    assert "ip_blocked" not in out
    # the n_packets=0 line on in_port=99 contributed nothing
    assert all(e["packets"] > 0 for cat in out.values() for e in cat)
    assert len(out["bpdu"]) == 1


# priority=205 is a real multicast DROP only on VLAN 4095; in mac_spoofing mode
# the same priority is an own-MAC multicast ALLOW (meter + NORMAL + IN_PORT).
_DUMP_FLOWS_205_MCAST_ALLOW_VS_DROP = (
    "NXST_FLOW reply (xid=0x4):\n"
    " cookie=0x0, duration=1.0s, table=0, n_packets=10, n_bytes=1, priority=205,in_port=42,dl_dst=01:00:00:00:00:00/01:00:00:00:00:00 actions=drop\n"
    " cookie=0x0, duration=1.0s, table=0, n_packets=999, n_bytes=1, priority=205,in_port=43,dl_src=52:54:00:00:10:03,dl_dst=01:00:00:00:00:00/01:00:00:00:00:00 actions=meter:533,NORMAL,IN_PORT\n"
)


def test_parse_blocked_flows_metered_multicast_allow_not_counted():
    """The mac_spoofing own-MAC multicast at priority=205 is metered+NORMAL, an
    ALLOW: however busy it must not be reported as 'blocked'. Only the VLAN-4095
    priority=205 drop counts."""
    out = _worker_without_init()._parse_blocked_flows(
        _DUMP_FLOWS_205_MCAST_ALLOW_VS_DROP, {}
    )
    ports = {e["port"] for e in out["multicast"]}
    assert ports == {"port42"}, repr(out["multicast"])
    assert out["multicast"][0]["packets"] == 10


# Real `ovs-appctl rstp/show` output captured live on ovsbr0: a fixed-width
# table that reports a blocked port as "Discarding", never legacy stp "Blocking".


def test_parse_rstp_blocked_states_and_enrichment():
    output = (
        "---- ovsbr0 ----\n"
        "Root ID:\n"
        "  stp-priority    32768\n"
        "  root-port       vnet99\n"
        "  root-path-cost  2000\n"
        "\n"
        "Bridge ID:\n"
        "  stp-priority    32768\n"
        "  stp-system-id   d6:71:9b:50:a7:4a\n"
        "\n"
        "  Interface  Role       State      Cost     Pri.Nbr \n"
        "  ---------- ---------- ---------- -------- -------\n"
        "  vnet42     Alternate  Discarding 2000     128.2\n"
        "  vnet7      Backup     Discarding 2000     128.3\n"
        "  vnet99     Designated Forwarding 2000     128.1\n"
    )
    port_map = {
        42: {
            "domain": "d-a",
            "mac": "52:54:00:00:10:02",
            "port": "vnet42",
            "interface_id": "if-a",
        },
        7: {
            "domain": "d-b",
            "mac": "52:54:00:00:10:07",
            "port": "vnet7",
            "network_id": "net-b",
        },
    }
    out = _worker_without_init()._parse_rstp_blocked(output, port_map)

    # Preamble, separator and the Forwarding line ignored; blocked ports in order.
    assert [e["port"] for e in out] == ["vnet42", "vnet7"]
    assert out[0]["state"] == "Discarding"
    assert out[0]["domain"] == "d-a"
    assert out[0]["interface"] == "if-a"
    assert out[1]["state"] == "Discarding"
    assert out[1]["network"] == "net-b"


def test_build_port_map_only_running_with_ofport():
    import threading

    worker = _worker_without_init()
    worker.lock = threading.Lock()
    worker.domains = {}

    running = ovs_worker.DomainState()
    running.running = True
    running.ports = [
        {
            "port": "vnet42",
            "mac": "52:54:00:00:10:02",
            "ofport": 42,
            "interface_id": "if-a",
            "network_id": None,
        },
        {"port": "vnetX", "mac": "52:54:00:00:10:03", "ofport": None},  # no ofport
    ]
    worker.domains["d-a"] = running

    stopped = ovs_worker.DomainState()
    stopped.running = False
    stopped.ports = [{"port": "vnetZ", "mac": "x", "ofport": 9}]
    worker.domains["d-b"] = stopped

    pm = worker._build_port_map()

    assert set(pm) == {42}  # only running + real ofport
    assert pm[42]["domain"] == "d-a"
    assert pm[42]["port"] == "vnet42"
    assert pm[42]["interface_id"] == "if-a"
    assert 9 not in pm  # stopped domain excluded


# Disabling RSTP on a non-lab port would drop it from ovsbr0's spanning tree.


def test_flow_add_non_lab_ports_never_disable_rstp(monkeypatch):
    mac = "52:54:00:00:10:02"
    cases = [
        _domain_xml_with_vlan(mac, "1002"),  # strict
        _domain_xml_with_vlan(mac, "1002", _lab_attrs(mac_spoofing="true")),  # spoof
        _domain_xml_with_vlan(mac, "4095", _all_lab_attrs("true")),  # infra
        f"""<domain>
  <metadata>
    <isard:isard xmlns:isard="http://isardvdi.com">
      <isard:mac2network>
        <isard:mapping mac="{mac}" kind="user_network"
                       network_id="net-x" metadata_id="42"/>
      </isard:mac2network>
    </isard:isard>
  </metadata>
  <devices>
    <interface type="ethernet"><mac address="{mac}"/>
      <target dev="vnet42"/><model type="virtio"/></interface>
  </devices>
</domain>""",
    ]
    for xml in cases:
        flows, meters = [], []
        worker = _worker_ready_for_flow_add(monkeypatch, flows, meters)
        worker._flow_add("dom", xml)
        assert (
            worker._rstp_calls == []
        ), "non-lab port must never disable RSTP: " + repr(worker._rstp_calls)


def test_flow_add_every_port_drops_stp_bpdu_mac(monkeypatch):
    """Every port kind installs the priority=250 STP-BPDU (01:80:c2:00:00:00)
    ingress drop. On a lab-STP port the priority=251 tunnel wins, but the 250
    drop must still be emitted for the standard-BPDU case."""
    mac = "52:54:00:00:10:02"
    cases = [
        ("strict", _domain_xml_with_vlan(mac, "1002")),
        ("spoof", _domain_xml_with_vlan(mac, "1002", _lab_attrs(mac_spoofing="true"))),
        ("stp", _domain_xml_with_vlan(mac, "1002", _lab_attrs(stp_bpdu="true"))),
        ("vlan4095", _domain_xml_with_vlan(mac, "4095")),
        (
            "user_network",
            f"""<domain>
  <metadata>
    <isard:isard xmlns:isard="http://isardvdi.com">
      <isard:mac2network>
        <isard:mapping mac="{mac}" kind="user_network"
                       network_id="net-x" metadata_id="42"/>
      </isard:mac2network>
    </isard:isard>
  </metadata>
  <devices>
    <interface type="ethernet"><mac address="{mac}"/>
      <target dev="vnet42"/><model type="virtio"/></interface>
  </devices>
</domain>""",
        ),
    ]
    for label, xml in cases:
        flows, meters = [], []
        worker = _worker_ready_for_flow_add(monkeypatch, flows, meters)
        worker._flow_add("dom-" + label, xml)
        assert any(
            "priority=250" in f
            and "dl_dst=01:80:c2:00:00:00" in f
            and "actions=drop" in f
            for f in flows
        ), f"missing priority=250 STP-BPDU drop for {label}: " + repr(flows)


def test_flow_add_vlan4095_blocks_infra_ip_spoofing(monkeypatch):
    """VLAN 4095 must drop guests forging an infrastructure source IP/ARP
    (priority=207 arp_spa/nw_src == guests_infra_cidr)."""
    flows, meters = [], []
    worker = _worker_ready_for_flow_add(monkeypatch, flows, meters)
    cidr = worker.guests_infra_cidr
    worker._flow_add("dom", _domain_xml_with_vlan("52:54:00:00:40:95", "4095"))
    assert any(
        "priority=207" in f
        and "arp," in f
        and f"arp_spa={cidr}" in f
        and "actions=drop" in f
        for f in flows
    ), "missing priority=207 ARP anti-spoof: " + repr(flows)
    assert any(
        "priority=207" in f
        and "ip," in f
        and f"nw_src={cidr}" in f
        and "actions=drop" in f
        for f in flows
    ), "missing priority=207 IP anti-spoof: " + repr(flows)


def test_flow_add_vlan4095_delivers_from_geneve(monkeypatch):
    """VLAN 4095 installs the priority=221 from-geneve delivery to the guest,
    scoped to the geneve in_port, stripping the VLAN tag."""
    flows, meters = [], []
    worker = _worker_ready_for_flow_add(monkeypatch, flows, meters)
    mac = "52:54:00:00:40:95"
    worker._flow_add("dom", _domain_xml_with_vlan(mac, "4095"))
    assert any(
        f"priority=221,in_port={worker.geneve_port}" in f
        and f"dl_dst={mac}" in f
        and "dl_vlan=4095" in f
        and "strip_vlan" in f
        and f"output:{_OFPORT}" in f
        for f in flows
    ), "missing priority=221 from-geneve delivery: " + repr(flows)


def test_create_meters_batch_deletes_then_adds():
    worker = _worker_without_init()
    calls = []
    worker._ofctl = lambda *a: (calls.append(a), True)[1]

    created = worker._create_meters_batch([(522, 1000, 2000), (524, 10000, 20000)])

    assert created == [522, 524]
    del522 = ("-O", "OpenFlow13", "del-meter", "ovsbr0", "meter=522")
    add522 = (
        "-O",
        "OpenFlow13",
        "add-meter",
        "ovsbr0",
        "meter=522,pktps,burst,bands=type=drop,rate=1000,burst_size=2000",
    )
    add524 = (
        "-O",
        "OpenFlow13",
        "add-meter",
        "ovsbr0",
        "meter=524,pktps,burst,bands=type=drop,rate=10000,burst_size=20000",
    )
    assert del522 in calls
    assert add522 in calls
    assert add524 in calls
    # every id is deleted before it is (re)added (idempotent replace)
    assert calls.index(del522) < calls.index(add522)
