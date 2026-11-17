from io import StringIO

import pytest
from lxml import etree

from engine.models.domain_xml import (
    add_gpu_numa_spread,
    gpu_numa_cells,
    passthrough_gpu_numa_nodes,
)

NUMA_NODES = {
    "0": {"cpulist": "0-191,384-575"},
    "1": {"cpulist": "192-383,576-767"},
}
CARDS = ["03", "04", "63", "64", "85", "86", "e6", "e7"]


def _domain(
    buses=CARDS, machine="pc-q35-11.0", hugepages=None, companion=None, cputune=""
):
    hostdevs = []
    for i, bus in enumerate(buses):
        slot = 0x09 + i
        multi = " multifunction='on'" if companion == bus else ""
        hostdevs.append(
            "<hostdev mode='subsystem' type='pci' managed='yes'><source>"
            f"<address domain='0x0000' bus='0x{bus}' slot='0x00' function='0x0'/></source>"
            f"<address type='pci' slot='0x{slot:02x}' function='0x0'{multi}/></hostdev>"
        )
        if companion == bus:
            hostdevs.append(
                "<hostdev mode='subsystem' type='pci' managed='yes'><source>"
                f"<address domain='0x0000' bus='0x{bus}' slot='0x00' function='0x1'/></source>"
                f"<address type='pci' slot='0x{slot:02x}' function='0x1'/></hostdev>"
            )
    backing = (
        f"<memoryBacking><hugepages><page size='{hugepages}' unit='G'/></hugepages></memoryBacking>"
        if hugepages
        else ""
    )
    return (
        "<domain type='kvm'><name>d</name><memory unit='KiB'>1073741824</memory>"
        f"<currentMemory unit='KiB'>1073741824</currentMemory>{backing}"
        f"<vcpu placement='static'>128</vcpu>{cputune}"
        f"<os><type arch='x86_64' machine='{machine}'>hvm</type></os>"
        "<cpu mode='host-passthrough'><topology sockets='1' dies='1' cores='128' threads='1'/></cpu>"
        "<devices><controller type='pci' index='0' model='pcie-root'/>"
        "<controller type='pci' index='1' model='pcie-root-port'><target chassis='1' port='0x10'/>"
        "<address type='pci' domain='0x0000' bus='0x00' slot='0x02' function='0x0'/></controller>"
        + "".join(hostdevs)
        + "</devices></domain>"
    )


def _pci(nodes):
    return {f"0000:{bus}:00.0": node for bus, node in nodes.items()}


SPLIT_4_4 = _pci({b: (0 if b in ("03", "04", "63", "64") else 1) for b in CARDS})
SPLIT_2_6 = _pci({b: (0 if b in ("03", "04") else 1) for b in CARDS})
ALL_ON_0 = _pci({b: 0 for b in CARDS})


def _tree(xml):
    return etree.parse(StringIO(xml))


def _spread(xml, pci, **kw):
    return add_gpu_numa_spread(
        xml, passthrough_gpu_numa_nodes(xml, pci), NUMA_NODES, **kw
    )


def test_gpus_on_one_node_leave_the_xml_unchanged():
    xml = _domain()
    assert _spread(xml, ALL_ON_0) == xml


def test_no_known_gpu_node_leaves_the_xml_unchanged():
    xml = _domain()
    assert passthrough_gpu_numa_nodes(xml, {}) == {}
    assert _spread(xml, {}) == xml


def test_gpu_nodes_are_keyed_by_guest_slot():
    assert passthrough_gpu_numa_nodes(_domain(), SPLIT_4_4) == {
        0x09: 0,
        0x0A: 0,
        0x0B: 0,
        0x0C: 0,
        0x0D: 1,
        0x0E: 1,
        0x0F: 1,
        0x10: 1,
    }


def test_four_and_four_gives_two_equal_guest_cells():
    t = _tree(_spread(_domain(), SPLIT_4_4))
    cells = t.xpath("/domain/cpu/numa/cell")
    assert [(c.get("id"), c.get("cpus"), c.get("memory")) for c in cells] == [
        ("0", "0-63", "536870912"),
        ("1", "64-127", "536870912"),
    ]
    assert t.xpath("/domain/cpu/topology")


def test_each_vcpu_is_pinned_to_the_host_node_of_its_cell():
    t = _tree(_spread(_domain(), SPLIT_4_4))
    pins = {
        int(p.get("vcpu")): p.get("cpuset") for p in t.xpath("/domain/cputune/vcpupin")
    }
    assert len(pins) == 128
    assert {pins[v] for v in range(64)} == {"0-191,384-575"}
    assert {pins[v] for v in range(64, 128)} == {"192-383,576-767"}
    assert t.xpath("/domain/cputune/emulatorpin")[0].get("cpuset") == (
        "0-191,384-575,192-383,576-767"
    )


def test_memory_of_each_cell_is_bound_to_its_host_node():
    t = _tree(_spread(_domain(), SPLIT_4_4))
    nodes = [
        (m.get("cellid"), m.get("nodeset"), m.get("mode"))
        for m in t.xpath("/domain/numatune/memnode")
    ]
    assert nodes == [("0", "0", "preferred"), ("1", "1", "preferred")]
    assert not t.xpath("/domain/numatune/memory")


def test_each_gpu_sits_behind_the_expander_bus_of_its_cell():
    t = _tree(_spread(_domain(), SPLIT_4_4))
    pxbs = t.xpath("/domain/devices/controller[@model='pcie-expander-bus']")
    assert [
        (p.find("model").get("name"), p.find("target/node").text) for p in pxbs
    ] == [
        ("pxb-pcie", "0"),
        ("pxb-pcie", "1"),
    ]
    cell_of_bus = {}
    for rp in t.xpath("/domain/devices/controller[@model='pcie-root-port']"):
        parent = rp.find("address").get("bus")
        for pxb, cell in zip(pxbs, ("0", "1")):
            if int(parent, 16) == int(pxb.get("index")):
                cell_of_bus[int(rp.get("index"))] = cell
    seen = {}
    for h in t.xpath("/domain/devices/hostdev"):
        host_bus = h.find("source/address").get("bus")[2:]
        guest = h.find("address")
        assert guest.get("slot") == "0x00"
        seen[host_bus] = cell_of_bus[int(guest.get("bus"), 16)]
    assert seen == {
        "03": "0",
        "04": "0",
        "63": "0",
        "64": "0",
        "85": "1",
        "86": "1",
        "e6": "1",
        "e7": "1",
    }


def test_every_gpu_gets_its_own_root_port_and_indices_do_not_collide():
    t = _tree(_spread(_domain(), SPLIT_4_4))
    indices = [
        int(c.get("index")) for c in t.xpath("/domain/devices/controller[@type='pci']")
    ]
    assert len(indices) == len(set(indices))
    buses = [h.find("address").get("bus") for h in t.xpath("/domain/devices/hostdev")]
    assert len(set(buses)) == 8


def test_two_and_six_split_in_proportion():
    t = _tree(_spread(_domain(), SPLIT_2_6))
    cells = [
        (c.get("cpus"), int(c.get("memory"))) for c in t.xpath("/domain/cpu/numa/cell")
    ]
    assert cells == [("0-31", 268435456), ("32-127", 805306368)]


def test_hugepages_bind_strictly_only_where_the_node_has_enough_free():
    t = _tree(
        _spread(
            _domain(hugepages=1),
            SPLIT_4_4,
            numa_hugepages_free_kb={"0": 600 * 1048576, "1": 100 * 1048576},
        )
    )
    modes = [m.get("mode") for m in t.xpath("/domain/numatune/memnode")]
    assert modes == ["strict", "preferred"]
    assert all(
        int(c.get("memory")) % 1048576 == 0 for c in t.xpath("/domain/cpu/numa/cell")
    )


def test_without_libvirt_numa_no_numatune_but_cells_and_pins_stay():
    t = _tree(_spread(_domain(), SPLIT_4_4, emit_numatune=False))
    assert not t.xpath("/domain/numatune")
    assert len(t.xpath("/domain/cpu/numa/cell")) == 2
    assert len(t.xpath("/domain/cputune/vcpupin")) == 128


def test_a_locked_cputune_is_kept():
    locked = "<cputune><vcpupin vcpu='0' cpuset='7'/></cputune>"
    t = _tree(_spread(_domain(cputune=locked), SPLIT_4_4, emit_cputune=False))
    pins = t.xpath("/domain/cputune/vcpupin")
    assert [(p.get("vcpu"), p.get("cpuset")) for p in pins] == [("0", "7")]


def test_a_companion_function_moves_with_its_gpu():
    t = _tree(_spread(_domain(companion="e6"), SPLIT_4_4))
    e6 = [
        h.find("address")
        for h in t.xpath("/domain/devices/hostdev")
        if h.find("source/address").get("bus") == "0xe6"
    ]
    assert len(e6) == 2
    assert {a.get("bus") for a in e6} == {e6[0].get("bus")}
    assert sorted(a.get("function") for a in e6) == ["0x0", "0x1"]
    assert int(e6[0].get("bus"), 16) != 0


def test_a_machine_without_pcie_gets_cells_but_no_expander_buses():
    t = _tree(_spread(_domain(machine="pc-i440fx-9.0"), SPLIT_4_4))
    assert len(t.xpath("/domain/cpu/numa/cell")) == 2
    assert not t.xpath("/domain/devices/controller[@model='pcie-expander-bus']")


def test_unknown_host_node_leaves_the_xml_unchanged():
    xml = _domain()
    gpu_nodes = passthrough_gpu_numa_nodes(xml, SPLIT_4_4)
    assert add_gpu_numa_spread(xml, gpu_nodes, {"0": NUMA_NODES["0"]}) == xml


@pytest.mark.parametrize(
    "nodes,vcpus,expected",
    [
        ({1: 0, 2: 1, 3: 1}, 10, [(0, 2), (3, 9)]),
        ({1: 0, 2: 1}, 7, [(0, 3), (4, 6)]),
        ({1: 0, 2: 1}, 2, [(0, 0), (1, 1)]),
    ],
)
def test_cells_take_every_vcpu_and_at_least_one_each(nodes, vcpus, expected):
    cells = gpu_numa_cells(nodes, vcpus, 8 * 1048576, 1048576)
    assert [(c["first_vcpu"], c["last_vcpu"]) for c in cells] == expected
    assert sum(c["memory_kb"] for c in cells) == 8 * 1048576


def test_fewer_vcpus_than_nodes_is_not_split():
    assert gpu_numa_cells({1: 0, 2: 1}, 1, 1048576, 1048576) is None


def test_expander_buses_get_bus_ranges_that_do_not_overlap():
    t = _tree(_spread(_domain(), SPLIT_2_6))
    pxbs = t.xpath("/domain/devices/controller[@model='pcie-expander-bus']")
    ranges = []
    for pxb in pxbs:
        first = int(pxb.find("target").get("busNr"))
        ports = [
            rp
            for rp in t.xpath("/domain/devices/controller[@model='pcie-root-port']")
            if int(rp.find("address").get("bus"), 16) == int(pxb.get("index"))
        ]
        ranges.append((first, first + len(ports)))
    assert ranges == [(246, 248), (249, 255)]
    assert all(hi <= 255 for _, hi in ranges)
    assert ranges[0][1] < ranges[1][0]
