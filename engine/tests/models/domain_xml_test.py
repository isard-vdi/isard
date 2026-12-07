from io import StringIO

import pytest
from lxml import etree

import engine.models.domain_xml as dxml
from engine.models.domain_xml import (
    DomainXML,
    add_iothread_pinning,
    add_memory_backing,
    add_numa_pinning,
    add_qemu_pcie_reserve,
    count_passthrough_gpus_in_xml,
    domain_is_raw,
    ensure_iothreads_declared,
    file_spice_shared_folder_enabled,
    hostdev_locked,
    numa_opts_allowed,
    pinned_cpuset_from_xml,
    recreate_xml_if_gpu,
    recreate_xml_if_start_paused,
    recreate_xml_to_start_raw,
    remove_memory_backing,
    resolve_qos_disk_iotune,
    usable_qos_disk_id,
)


def test_add_metadata_isard():
    cases = [
        {
            "in_xml": """<domain type="kvm"></domain>""",
            "expected_xml": """<domain type="kvm">
  <metadata>
    <isard:isard xmlns:isard="http://isardvdi.com">
      <isard:who user_id="user" group_id="group" category_id="category"/>
      <isard:parent parent_id="parent"/>
    </isard:isard>
  </metadata>
</domain>""",
        },
        {
            "in_xml": """<domain type="kvm">
    <metadata>
        <libosinfo:libosinfo xmlns:libosinfo="http://libosinfo.org/xmlns/libvirt/domain/1.0">
        <libosinfo:os id="http://debian.org/debian/10"/>
        </libosinfo:libosinfo>
    </metadata>
</domain>""",
            "expected_xml": """<domain type="kvm">
  <metadata>
    <libosinfo:libosinfo xmlns:libosinfo="http://libosinfo.org/xmlns/libvirt/domain/1.0">
      <libosinfo:os id="http://debian.org/debian/10"/>
    </libosinfo:libosinfo>
    <isard:isard xmlns:isard="http://isardvdi.com">
      <isard:who user_id="user" group_id="group" category_id="category"/>
      <isard:parent parent_id="parent"/>
    </isard:isard>
  </metadata>
</domain>""",
        },
    ]

    for c in cases:
        xml = DomainXML(c["in_xml"])
        xml.add_metadata_isard("user", "group", "category", "parent")
        assert xml.return_xml() == c["expected_xml"]


def test_qemu_guest_agent():
    cases = [
        {
            "in_xml": """
        <domain type="kvm">
            <devices></devices>
        </domain>
        """,
            "expected_xml": """<domain type="kvm">
  <devices>
    <channel type="unix">
      <source mode="bind"/>
      <target type="virtio" name="org.qemu.guest_agent.0"/>
    </channel>
  </devices>
</domain>""",
        },
        {
            "in_xml": """<domain type="kvm">
    <devices>
        <channel type="spicevmc">
            <target type="virtio" name="com.redhat.spice.0"/>
        </channel>
    </devices>
</domain>""",
            "expected_xml": """<domain type="kvm">
  <devices>
    <channel type="spicevmc">
      <target type="virtio" name="com.redhat.spice.0"/>
    </channel>
    <channel type="unix">
      <source mode="bind"/>
      <target type="virtio" name="org.qemu.guest_agent.0"/>
    </channel>
  </devices>
</domain>""",
        },
        {
            "in_xml": """<domain type="kvm">
    <devices>
        <channel type="unix">
            <source mode="bind"/>
            <target type="virtio" name="org.qemu.guest_agent.0"/>
        </channel>
        <channel type="spicevmc">
            <target type="virtio" name="com.redhat.spice.0"/>
        </channel>
    </devices>
</domain>""",
            "expected_xml": """<domain type="kvm">
  <devices>
    <channel type="unix">
      <source mode="bind"/>
      <target type="virtio" name="org.qemu.guest_agent.0"/>
    </channel>
    <channel type="spicevmc">
      <target type="virtio" name="com.redhat.spice.0"/>
    </channel>
  </devices>
</domain>""",
        },
    ]

    for c in cases:
        xml = DomainXML(c["in_xml"])
        xml.add_qemu_guest_agent()
        assert xml.return_xml() == c["expected_xml"]


def _parse(xml_str):
    """Helper: parse XML string into an lxml tree."""
    return etree.parse(StringIO(xml_str), etree.XMLParser(remove_blank_text=True))


def test_add_memory_backing_no_existing():
    """add_memory_backing creates memoryBacking when none exists."""
    xml = (
        '<domain type="kvm">'
        "<memory>8388608</memory>"
        "<currentMemory>8388608</currentMemory>"
        "<devices/>"
        "</domain>"
    )
    result = add_memory_backing(xml, "1", "G")
    tree = _parse(result)
    mb = tree.xpath("/domain/memoryBacking")
    assert len(mb) == 1
    assert mb[0].find("hugepages") is not None
    assert mb[0].find("hugepages/page").get("size") == "1"
    assert mb[0].find("allocation") is not None
    assert mb[0].find("locked") is not None


def test_add_memory_backing_preserves_virtiofs():
    """add_memory_backing must preserve <source type='memfd'/> and
    <access mode='shared'/> needed by virtiofs filesystems."""
    xml = (
        '<domain type="kvm">'
        "<memory>8388608</memory>"
        "<currentMemory>8388608</currentMemory>"
        "<devices>"
        '  <filesystem type="mount" accessmode="passthrough">'
        '    <driver type="virtiofs" queue="1024"/>'
        '    <source dir="/data"/>'
        '    <target dir="data"/>'
        "  </filesystem>"
        "</devices>"
        "<memoryBacking>"
        '  <source type="memfd"/>'
        '  <access mode="shared"/>'
        "</memoryBacking>"
        "</domain>"
    )
    result = add_memory_backing(xml, "1", "G")
    tree = _parse(result)
    mb = tree.xpath("/domain/memoryBacking")
    assert len(mb) == 1

    # Hugepages added
    assert mb[0].find("hugepages") is not None
    assert mb[0].find("allocation") is not None
    assert mb[0].find("locked") is not None

    # virtiofs children preserved
    source = mb[0].find("source")
    assert source is not None, "memoryBacking <source> lost"
    assert source.get("type") == "memfd"
    access = mb[0].find("access")
    assert access is not None, "memoryBacking <access> lost"
    assert access.get("mode") == "shared"


def test_add_memory_backing_idempotent():
    """Calling add_memory_backing twice replaces hugepages, keeps virtiofs."""
    xml = (
        '<domain type="kvm">'
        "<memory>8388608</memory>"
        "<currentMemory>8388608</currentMemory>"
        "<memoryBacking>"
        '  <source type="memfd"/>'
        '  <access mode="shared"/>'
        "</memoryBacking>"
        "<devices/>"
        "</domain>"
    )
    result = add_memory_backing(xml, "1", "G")
    result = add_memory_backing(result, "2", "M")
    tree = _parse(result)
    mb = tree.xpath("/domain/memoryBacking")
    assert len(mb) == 1

    # Only one hugepages block (the 2M one)
    hp = mb[0].findall("hugepages")
    assert len(hp) == 1
    assert hp[0].find("page").get("size") == "2"


def test_remove_memory_backing_round_trip():
    """add_memory_backing then remove_memory_backing -> no <memoryBacking> (the
    native 4K shape), guest RAM untouched. This is the start-path OOM fallback."""
    xml = (
        '<domain type="kvm">'
        "<memory>16777216</memory>"
        "<currentMemory>16777216</currentMemory>"
        "<devices/>"
        "</domain>"
    )
    backed = add_memory_backing(xml, "1", "G")
    assert _parse(backed).xpath("/domain/memoryBacking/hugepages")  # sanity
    stripped = remove_memory_backing(backed)
    tree = _parse(stripped)
    assert tree.xpath("/domain/memoryBacking") == []  # whole element dropped
    assert tree.xpath("/domain/memory/text()")[0] == "16777216"  # RAM intact


def test_remove_memory_backing_keeps_virtiofs():
    """remove_memory_backing drops only hugepages/allocation/locked; a virtiofs
    <source>/<access> memoryBacking must survive (just without hugepages)."""
    xml = (
        '<domain type="kvm">'
        "<memory>8388608</memory>"
        "<currentMemory>8388608</currentMemory>"
        "<memoryBacking>"
        '  <source type="memfd"/>'
        '  <access mode="shared"/>'
        "</memoryBacking>"
        "<devices/>"
        "</domain>"
    )
    backed = add_memory_backing(xml, "1", "G")  # adds hugepages alongside virtiofs
    stripped = remove_memory_backing(backed)
    tree = _parse(stripped)
    mb = tree.xpath("/domain/memoryBacking")
    assert len(mb) == 1  # kept (still has virtiofs children)
    assert mb[0].find("hugepages") is None and mb[0].find("locked") is None
    assert mb[0].find("source").get("type") == "memfd"
    assert mb[0].find("access").get("mode") == "shared"

    # virtiofs children still there
    assert mb[0].find("source") is not None
    assert mb[0].find("access") is not None


def test_set_memory_inserts_missing_currentmemory():
    """Regression: when <currentMemory> is absent, set_memory built the element
    with etree.parse() (an _ElementTree) and passed it to .addnext(), raising
    'expected _Element, got _ElementTree' and Failing the desktop on start. The
    .getroot() fix must insert <currentMemory> without raising."""
    xml = (
        '<domain type="kvm">'
        "<name>vm</name>"
        "<memory unit='KiB'>1048576</memory>"
        "<devices/>"
        "</domain>"
    )
    x = DomainXML(xml)
    x.set_memory(memory=1048576, unit="KiB", current=524288)
    tree = _parse(x.return_xml())
    assert tree.xpath("/domain/currentMemory/text()")[0] == "524288"


def test_set_memory_inserts_missing_memory_and_currentmemory():
    """Both <memory> and <currentMemory> absent: both are inserted after <name>
    without raising the lxml _ElementTree TypeError."""
    xml = '<domain type="kvm"><name>vm</name><devices/></domain>'
    x = DomainXML(xml)
    x.set_memory(memory=2097152, unit="KiB", current=1048576)
    tree = _parse(x.return_xml())
    assert tree.xpath("/domain/memory/text()")[0] == "2097152"
    assert tree.xpath("/domain/currentMemory/text()")[0] == "1048576"


def test_set_memory_maxmemory_inserts_before_memory():
    """maxMemory hotplug path: when <maxMemory> is absent the element must be
    inserted (it previously indexed the missing node -> IndexError) and ordered
    before <memory> per the libvirt schema."""
    xml = '<domain type="kvm"><name>vm</name><devices/></domain>'
    x = DomainXML(xml)
    x.set_memory(memory=1048576, unit="KiB", current=1048576, max=2097152)
    tree = _parse(x.return_xml())
    assert tree.xpath("/domain/maxMemory/text()")[0] == "2097152"
    order = [
        el.tag
        for el in tree.xpath("/domain/*")
        if el.tag in ("maxMemory", "memory", "currentMemory")
    ]
    assert order == ["maxMemory", "memory", "currentMemory"]


def test_recreate_xml_if_gpu_preserves_channel():
    """GPU passthrough injection must not corrupt guest agent channel."""
    xml = (
        '<domain type="kvm">'
        "<devices>"
        '<channel type="unix">'
        '  <source mode="bind"/>'
        '  <target type="virtio" name="org.qemu.guest_agent.0"/>'
        "</channel>"
        '<channel type="spicevmc">'
        '  <target type="virtio" name="com.redhat.spice.0"/>'
        "</channel>"
        '<filesystem type="mount" accessmode="passthrough">'
        '  <driver type="virtiofs" queue="1024"/>'
        '  <source dir="/data"/>'
        '  <target dir="data"/>'
        "</filesystem>"
        "</devices>"
        "<memoryBacking>"
        '  <source type="memfd"/>'
        '  <access mode="shared"/>'
        "</memoryBacking>"
        "</domain>"
    )
    result = recreate_xml_if_gpu(
        xml, "fake-uid", pci_bus_id="pci_0000_01_00_0", is_passthrough=True
    )
    tree = _parse(result)

    # Channel preserved with both children
    ga = tree.xpath('//channel[@type="unix"]/target[@name="org.qemu.guest_agent.0"]')
    assert len(ga) == 1, "guest agent target missing"
    ga_src = tree.xpath('//channel[@type="unix"]/source[@mode="bind"]')
    assert len(ga_src) == 1, "guest agent source missing"

    # GPU hostdev added
    hd = tree.xpath('//hostdev[@type="pci"][@managed="yes"]')
    assert len(hd) == 1

    # filesystem preserved
    assert len(tree.xpath("//filesystem")) == 1


def test_recreate_xml_if_gpu_passthrough_with_audio_companion():
    """Display-mode NVIDIA boards must emit GPU + .1 audio as a multifunction
    pair on a single guest PCI slot, matching bare-metal topology so the GPU
    driver finds its HDMI/DP audio codec at the expected offset."""
    xml = '<domain type="kvm"><devices/></domain>'
    result = recreate_xml_if_gpu(
        xml,
        "fake-uid",
        pci_bus_id="pci_0000_86_00_0",
        is_passthrough=True,
        companion_pci_bdfs=["0000:86:00.1"],
    )
    tree = _parse(result)

    hostdevs = tree.xpath('//hostdev[@type="pci"][@managed="yes"]')
    assert len(hostdevs) == 2, "expected one hostdev for .0 + one for .1"

    # Main function: source 86:00.0, guest-side multifunction='on'
    main = hostdevs[0]
    main_src = main.find("source/address")
    assert main_src.get("bus") == "0x86"
    assert main_src.get("slot") == "0x00"
    assert main_src.get("function") == "0x0"
    main_guest = main.find("address")
    assert main_guest.get("multifunction") == "on"
    assert main_guest.get("function") == "0x0"
    main_guest_slot = main_guest.get("slot")

    # Companion: source 86:00.1, same guest slot at function 0x1
    companion = hostdevs[1]
    comp_src = companion.find("source/address")
    assert comp_src.get("bus") == "0x86"
    assert comp_src.get("slot") == "0x00"
    assert comp_src.get("function") == "0x1"
    comp_guest = companion.find("address")
    assert comp_guest.get("slot") == main_guest_slot
    assert comp_guest.get("function") == "0x1"
    # Companion is not the first function — must NOT carry multifunction
    assert comp_guest.get("multifunction") is None


def test_recreate_xml_if_gpu_passthrough_single_function_deterministic_slot():
    """Compute-mode boards (no audio companion) now get a deterministic guest
    PCI slot from guest_index (default 0 -> 0x09), single function, NOT
    multifunction, so multi-GPU guests keep a stable carve-order-independent
    PCI layout."""
    xml = '<domain type="kvm"><devices/></domain>'
    result = recreate_xml_if_gpu(
        xml,
        "fake-uid",
        pci_bus_id="pci_0000_c1_00_0",
        is_passthrough=True,
        companion_pci_bdfs=[],
    )
    tree = _parse(result)
    hostdevs = tree.xpath('//hostdev[@type="pci"][@managed="yes"]')
    assert len(hostdevs) == 1
    guest_addr = hostdevs[0].find("address")
    assert guest_addr is not None
    assert guest_addr.get("slot") == "0x09"
    assert guest_addr.get("function") == "0x0"
    assert guest_addr.get("multifunction") is None


def test_recreate_xml_if_gpu_guest_index_distinct_slots():
    """Two GPUs on one desktop get distinct, index-derived guest slots
    (index 0 -> 0x09, index 1 -> 0x0a) regardless of which host card."""
    xml = '<domain type="kvm"><devices/></domain>'
    r0 = recreate_xml_if_gpu(
        xml, "u", pci_bus_id="pci_0000_03_00_0", is_passthrough=True, guest_index=0
    )
    r1 = recreate_xml_if_gpu(
        xml, "u", pci_bus_id="pci_0000_63_00_0", is_passthrough=True, guest_index=1
    )
    s0 = _parse(r0).xpath("//hostdev/address")[0].get("slot")
    s1 = _parse(r1).xpath("//hostdev/address")[0].get("slot")
    assert s0 == "0x09"
    assert s1 == "0x0a"
    assert s0 != s1


def test_recreate_xml_if_gpu_guest_index_deterministic_across_calls():
    """Same guest_index + same source card -> byte-identical XML (stable guest
    PCI address across starts)."""
    xml = '<domain type="kvm"><devices/></domain>'
    a = recreate_xml_if_gpu(
        xml, "u", pci_bus_id="pci_0000_03_00_0", is_passthrough=True, guest_index=2
    )
    b = recreate_xml_if_gpu(
        xml, "u", pci_bus_id="pci_0000_03_00_0", is_passthrough=True, guest_index=2
    )
    assert a == b
    assert _parse(a).xpath("//hostdev/address")[0].get("slot") == "0x0b"


def test_recreate_xml_if_gpu_companion_uses_guest_index_slot():
    """Companion multifunction pair lands on the index-derived slot (index 2 ->
    0x0b), .0 multifunction='on', .1 same slot at function 0x1."""
    xml = '<domain type="kvm"><devices/></domain>'
    result = recreate_xml_if_gpu(
        xml,
        "u",
        pci_bus_id="pci_0000_86_00_0",
        is_passthrough=True,
        companion_pci_bdfs=["0000:86:00.1"],
        guest_index=2,
    )
    hostdevs = _parse(result).xpath('//hostdev[@type="pci"][@managed="yes"]')
    assert len(hostdevs) == 2
    g0 = hostdevs[0].find("address")
    g1 = hostdevs[1].find("address")
    assert g0.get("slot") == "0x0b"
    assert g0.get("multifunction") == "on"
    assert g0.get("function") == "0x0"
    assert g1.get("slot") == "0x0b"
    assert g1.get("function") == "0x1"


def test_recreate_xml_if_gpu_guest_index_overflow_raises():
    """guest_index beyond the available guest PCI slots is a clear error, not a
    silently malformed address."""
    xml = '<domain type="kvm"><devices/></domain>'
    with pytest.raises(ValueError):
        recreate_xml_if_gpu(
            xml,
            "u",
            pci_bus_id="pci_0000_03_00_0",
            is_passthrough=True,
            guest_index=0x20,
        )


def test_recreate_xml_if_gpu_mig_mdev_sets_display_off():
    """A MIG-backed vGPU mdev (compute slice, no display engine) must emit
    display='off' on the hostdev; otherwise the guest fails to start."""
    xml = '<domain type="kvm"><devices/></domain>'
    result = recreate_xml_if_gpu(xml, "fake-uid", is_mig=True)
    tree = _parse(result)
    hd = tree.xpath('//hostdev[@type="mdev"]')
    assert len(hd) == 1
    assert hd[0].get("display") == "off"


def test_recreate_xml_if_gpu_plain_vgpu_mdev_keeps_default_display():
    """A plain (non-MIG) vGPU mdev keeps libvirt's default — no display
    attribute is injected (unchanged behaviour)."""
    xml = '<domain type="kvm"><devices/></domain>'
    result = recreate_xml_if_gpu(xml, "fake-uid")
    tree = _parse(result)
    hd = tree.xpath('//hostdev[@type="mdev"]')
    assert len(hd) == 1
    assert hd[0].get("display") is None


def test_recreate_xml_if_gpu_vfio_variant_vgpu_vf_hostdev():
    """On the vendor-specific VFIO framework (Ubuntu 24.04+) a vGPU is a vfio-pci
    passthrough of an SR-IOV VF with display='off', NOT an mdev hostdev. It must
    carry a 'ua-isard-vgpu-*' user alias so host-side reconcile can tell an
    engine-managed vGPU VF apart from a whole-card passthrough (both type='pci')."""
    xml = '<domain type="kvm"><devices/></domain>'
    result = recreate_xml_if_gpu(xml, "unused-uid", vgpu_vf_bdf="0000:05:00.4")
    tree = _parse(result)
    # vfio-pci VF passthrough, not an mdev
    assert tree.xpath('//hostdev[@type="mdev"]') == []
    # managed='no' is load-bearing: the VF stays nvidia-bound (the variant driver
    # is the VFIO provider); managed='yes' would unbind it and hang the host.
    hd = tree.xpath('//hostdev[@type="pci"][@managed="no"]')
    assert len(hd) == 1
    assert tree.xpath('//hostdev[@managed="yes"]') == []  # never managed for a vGPU VF
    assert hd[0].get("display") == "off"  # vGPU is headless on this path
    # source address points at the VF BDF 0000:05:00.4
    src = hd[0].xpath("./source/address")[0]
    assert src.get("domain") == "0x0000"
    assert src.get("bus") == "0x05"
    assert src.get("slot") == "0x00"
    assert src.get("function") == "0x4"
    # the load-bearing marker (libvirt user aliases must start with 'ua-')
    alias = hd[0].xpath("./alias")[0].get("name")
    assert alias.startswith("ua-isard-vgpu-")
    assert "0000-05-00-4" in alias


def test_remove_gpu_hostdev_strips_vfio_vgpu_by_alias_not_unrelated_managed_no():
    """Teardown must strip the managed='no' vfio vGPU VF hostdev via its
    'ua-isard-vgpu-*' alias marker, WITHOUT removing an unrelated managed='no'
    pci hostdev the desktop may carry."""
    base = '<domain type="kvm"><devices/></domain>'
    # engine-emitted vfio vGPU VF (managed='no' + alias marker)
    xml = recreate_xml_if_gpu(base, "u", vgpu_vf_bdf="0000:05:00.4")
    # splice in an UNRELATED managed='no' pci hostdev (no isard alias)
    x0 = DomainXML(xml)
    other = etree.fromstring(
        "<hostdev mode='subsystem' type='pci' managed='no'>"
        "<source><address domain='0x0000' bus='0x99' slot='0x00' function='0x0'/></source>"
        "<alias name='ua-user-other'/></hostdev>"
    )
    x0.tree.xpath("/domain/devices")[0].append(other)

    x = DomainXML(etree.tostring(x0.tree, encoding="unicode"))
    x.remove_gpu_hostdev()
    tree = x.tree
    # the engine vGPU VF (alias ua-isard-vgpu-*) is gone
    assert tree.xpath("//hostdev[starts-with(alias/@name,'ua-isard-vgpu-')]") == []
    # the unrelated managed='no' hostdev survives
    assert len(tree.xpath("//hostdev[alias/@name='ua-user-other']")) == 1


def test_recreate_xml_if_gpu_vfio_variant_rejects_malformed_vf_bdf():
    with pytest.raises(ValueError):
        recreate_xml_if_gpu(
            '<domain type="kvm"><devices/></domain>', "u", vgpu_vf_bdf="bad-bdf"
        )


# ---- engine bug fixes surfaced during the Redmine #15065 audit -------------


def _two_disk_domain_xml():
    return (
        '<domain type="kvm">'
        "<devices>"
        "<emulator>/usr/bin/qemu-kvm</emulator>"
        '<disk type="file" device="disk">'
        '  <driver name="qemu" type="qcow2"/>'
        '  <source file="/var/isard/a.qcow2"/>'
        '  <target dev="vda" bus="virtio"/>'
        "</disk>"
        '<disk type="file" device="disk">'
        '  <driver name="qemu" type="qcow2"/>'
        '  <source file="/var/isard/b.qcow2"/>'
        '  <target dev="vdb" bus="virtio"/>'
        "</disk>"
        "</devices>"
        "</domain>"
    )


def test_set_qos_disk_inserts_iotune_in_every_disk(monkeypatch):
    """set_qos_disk on a multi-disk domain must add <iotune> to every <disk>,
    not just the last. The previous code reused a single lxml element across
    the loop and `.addnext` *moves* a parented element, so disk 0 silently
    lost its iotune as soon as disk 1 was processed."""
    # ``engine.services.log`` is stubbed by ``engine/tests/conftest.py`` so
    # ``from engine.services.log import *`` doesn't bring ``log`` into
    # ``domain_xml``'s namespace under pytest. Inject a real logger only for
    # the duration of this test so the production ``log.debug(...)`` line
    # exercises without NameError.
    import logging

    from engine.models import domain_xml as _dx

    monkeypatch.setattr(_dx, "log", logging.getLogger(__name__), raising=False)
    x = DomainXML(_two_disk_domain_xml())
    x.set_qos_disk(
        {
            "read_bytes_sec": 1048576,
            "write_iops_sec": 200,
        }
    )
    tree = _parse(x.return_xml())
    iotunes = tree.xpath('//disk[@device="disk"]/iotune')
    assert (
        len(iotunes) == 2
    ), f"expected one <iotune> per disk on a 2-disk domain; got {len(iotunes)}"
    for io in iotunes:
        assert io.find("read_bytes_sec") is not None
        assert io.find("read_bytes_sec").text == "1048576"
        assert io.find("write_iops_sec") is not None
        assert io.find("write_iops_sec").text == "200"


def test_set_qos_disk_skips_zero_and_non_int_values():
    """No <iotune> is added if every value is 0 / non-int — the iotune element
    would be empty and libvirt rejects empty <iotune>."""
    x = DomainXML(_two_disk_domain_xml())
    x.set_qos_disk({"read_bytes_sec": 0, "write_iops_sec": "ignore-strings"})
    tree = _parse(x.return_xml())
    assert tree.xpath('//disk[@device="disk"]/iotune') == []


def test_set_vdisk_does_not_apply_cache_attribute(monkeypatch):
    """set_vdisk used to call self.set_disk_driver_cache() inline, which
    bypassed the top-level `disk_cache not in protected` guard in
    recreate_xml_to_start. Removing the inline call means changing a disk
    path no longer silently overrides an admin's locked cache setting."""
    monkeypatch.setenv("ENGINE_GUESTS_DISK_DRIVER_CACHE", "writeback")
    xml = (
        '<domain type="kvm">'
        "<devices>"
        "<emulator>/usr/bin/qemu-kvm</emulator>"
        '<disk type="file" device="disk">'
        '  <driver name="qemu" type="qcow2"/>'
        '  <source file="/var/isard/old.qcow2"/>'
        '  <target dev="vda" bus="virtio"/>'
        "</disk>"
        "</devices>"
        "</domain>"
    )
    x = DomainXML(xml)
    x.set_vdisk("/var/isard/new.qcow2", index=0, type_disk="qcow2")
    tree = _parse(x.return_xml())
    driver = tree.xpath('//disk[@device="disk"]/driver')[0]
    # cache must not have been silently set by set_vdisk's side effect.
    assert driver.get("cache") is None, (
        "set_vdisk silently set cache attribute; admin disk_cache lock would "
        "be bypassed on path migration"
    )
    # path/type changes still apply
    assert (
        tree.xpath('//disk[@device="disk"]/source')[0].get("file")
        == "/var/isard/new.qcow2"
    )
    assert driver.get("type") == "qcow2"


def test_set_disk_driver_perf_io_downgrade_is_per_disk():
    """The native->io_uring downgrade is decided per disk."""
    xml = (
        '<domain type="kvm">'
        "<devices>"
        "<emulator>/usr/bin/qemu-kvm</emulator>"
        '<disk type="file" device="disk">'
        '  <driver name="qemu" type="qcow2" cache="writeback"/>'
        '  <source file="/var/isard/a.qcow2"/>'
        '  <target dev="vda" bus="virtio"/>'
        "</disk>"
        '<disk type="file" device="disk">'
        '  <driver name="qemu" type="qcow2" cache="none"/>'
        '  <source file="/var/isard/b.qcow2"/>'
        '  <target dev="vdb" bus="virtio"/>'
        "</disk>"
        "</devices>"
        "</domain>"
    )
    x = DomainXML(xml)
    x.set_disk_driver_perf(io="native", discard="unmap")
    drivers = _parse(x.return_xml()).xpath('//disk[@device="disk"]/driver')
    # disk0 (buffered) downgraded; disk1 (none/O_DIRECT) keeps native
    assert drivers[0].get("io") == "io_uring"
    assert drivers[1].get("io") == "native"
    for d in drivers:
        assert d.get("discard") == "unmap"


def test_set_disk_driver_cache_top_level_still_applies():
    """Top-level set_disk_driver_cache (the legitimate apply path used by
    recreate_xml_to_start when disk_cache is NOT protected) still mutates
    every disk's <driver cache=…/> as before — the set_vdisk-inline-call
    removal must not have broken the canonical path."""
    xml = (
        '<domain type="kvm">'
        "<devices>"
        '<disk type="file" device="disk">'
        '  <driver name="qemu" type="qcow2"/>'
        '  <source file="/a.qcow2"/>'
        '  <target dev="vda" bus="virtio"/>'
        "</disk>"
        '<disk type="file" device="disk">'
        '  <driver name="qemu" type="qcow2"/>'
        '  <source file="/b.qcow2"/>'
        '  <target dev="vdb" bus="virtio"/>'
        "</disk>"
        "</devices>"
        "</domain>"
    )
    import os

    prev = os.environ.get("ENGINE_GUESTS_DISK_DRIVER_CACHE")
    os.environ["ENGINE_GUESTS_DISK_DRIVER_CACHE"] = "writeback"
    try:
        x = DomainXML(xml)
        x.set_disk_driver_cache()
        tree = _parse(x.return_xml())
        drivers = tree.xpath('//disk[@device="disk"]/driver')
        assert len(drivers) == 2
        assert all(d.get("cache") == "writeback" for d in drivers)
    finally:
        if prev is None:
            del os.environ["ENGINE_GUESTS_DISK_DRIVER_CACHE"]
        else:
            os.environ["ENGINE_GUESTS_DISK_DRIVER_CACHE"] = prev


# ---- XML-edit GPU/hostdev robustness fixes (#6-#9) -------------------------


def test_hostdev_locked_true_when_section_protected():
    """#6: hostdev_locked is True iff create_dict.xml_protected_sections
    contains 'hostdev' — the signal that managed GPU reservation/injection
    must be skipped because the manual passthrough <hostdev> is authoritative."""
    assert hostdev_locked(
        {"create_dict": {"xml_protected_sections": ["memory", "hostdev"]}}
    )


def test_hostdev_locked_false_variants():
    """#6: anything that is not an explicit 'hostdev' lock yields False:
    other sections, empty/None list, missing create_dict, empty doc."""
    assert not hostdev_locked({"create_dict": {"xml_protected_sections": ["memory"]}})
    assert not hostdev_locked({"create_dict": {"xml_protected_sections": []}})
    assert not hostdev_locked({"create_dict": {"xml_protected_sections": None}})
    assert not hostdev_locked({"create_dict": {}})
    assert not hostdev_locked({"create_dict": None})
    assert not hostdev_locked({})


def test_recreate_xml_if_gpu_raises_clear_error_on_invalid_xml():
    """#7: a parse failure raises a clear ValueError instead of falling
    through to an unbound `tree` and surfacing as a confusing
    NameError/UnboundLocalError that masks the real cause."""
    with pytest.raises(ValueError, match="invalid domain XML"):
        recreate_xml_if_gpu("<domain><not-closed>", "fake-uid")


def test_recreate_xml_if_gpu_rejects_malformed_pci_bus_id():
    """#8: a malformed pci_bus_id raises a clear ValueError naming the
    offending value, instead of an opaque IndexError from split('_')."""
    xml = '<domain type="kvm"><devices/></domain>'
    with pytest.raises(ValueError, match="pci_bus_id"):
        recreate_xml_if_gpu(
            xml, "fake-uid", pci_bus_id="not-a-bdf", is_passthrough=True
        )


def test_recreate_xml_if_gpu_valid_pci_bus_id_address():
    """#8: a well-formed pci_bus_id still yields the correct <hostdev pci>
    source address (regression guard for the new validation gate)."""
    xml = '<domain type="kvm"><devices/></domain>'
    result = recreate_xml_if_gpu(
        xml, "fake-uid", pci_bus_id="pci_0000_21_00_0", is_passthrough=True
    )
    tree = _parse(result)
    addr = tree.xpath('//hostdev[@type="pci"]/source/address')
    assert len(addr) == 1
    assert addr[0].get("domain") == "0x0000"
    assert addr[0].get("bus") == "0x21"
    assert addr[0].get("slot") == "0x00"
    assert addr[0].get("function") == "0x0"


def test_remove_device_emits_no_stdout(capsys):
    """#9: remove_device must not print debug noise ('ORDER NUM:' /
    'REMAINING:') on the hot start path, while still removing every match."""
    x = DomainXML(
        '<domain type="kvm"><devices>'
        "<hostdev mode='subsystem' type='pci'><source/></hostdev>"
        "<hostdev mode='subsystem' type='pci'><source/></hostdev>"
        "</devices></domain>"
    )
    assert x.remove_device("/domain/devices/hostdev", order_num=-1) is True
    tree = _parse(x.return_xml())
    assert tree.xpath("//hostdev") == []
    captured = capsys.readouterr()
    assert captured.out == ""


def _devices_domain_xml():
    return '<domain type="kvm"><devices></devices></domain>'


@pytest.mark.parametrize(
    "type_interface, net, expect_mtu",
    [
        ("ovs", "100", True),  # default OVS/GENEVE tenant overlay
        ("ovs1", "100", True),  # custom ovsbr1 overlay
        ("network", "default", False),  # NAT default — rides underlay
        ("bridge", "default", False),  # n2m-bridge — rides underlay
    ],
)
def test_add_interface_overlay_gets_virtio_mtu(
    monkeypatch, type_interface, net, expect_mtu
):
    monkeypatch.setattr(
        "engine.models.domain_xml.get_cluster_guest_mtu_cached", lambda: 1386
    )
    x = DomainXML(_devices_domain_xml())
    x.add_interface(type_interface, "52:54:00:aa:bb:cc", "dom1", "if1", net=net)
    mtus = _parse(x.return_xml()).xpath("/domain/devices/interface/mtu")
    if expect_mtu:
        assert len(mtus) == 1 and mtus[0].get("size") == "1386"
    else:
        assert mtus == []


def test_add_interface_overlay_no_mtu_when_cluster_value_none(monkeypatch):
    """None => XML unchanged (no <mtu>), interface still added: zero regression
    on older/mixed/fresh clusters that do not publish vpn.guest_mtu yet."""
    monkeypatch.setattr(
        "engine.models.domain_xml.get_cluster_guest_mtu_cached", lambda: None
    )
    x = DomainXML(_devices_domain_xml())
    x.add_interface("ovs", "52:54:00:aa:bb:cc", "dom1", "if1", net="100")
    tree = _parse(x.return_xml())
    assert tree.xpath("/domain/devices/interface/mtu") == []


# ---- ensure_iothreads_declared: orphan <iothreadpin> repair on load ---------


def _iothreadpin_domain_xml(iothread_id="1", with_iothreads=None):
    """A domain with a <cputune><iothreadpin> referencing iothread_id. When
    with_iothreads is None no <iothreads> is declared (the orphan/bug shape);
    otherwise a <iothreads>{with_iothreads}</iothreads> is emitted after <vcpu>.
    """
    iothreads = (
        f"<iothreads>{with_iothreads}</iothreads>" if with_iothreads is not None else ""
    )
    return (
        '<domain type="kvm">'
        "<name>d1</name>"
        "<vcpu>24</vcpu>"
        f"{iothreads}"
        "<cputune>"
        '  <vcpupin vcpu="0" cpuset="48-71"/>'
        f'  <iothreadpin iothread="{iothread_id}" cpuset="92-93"/>'
        "</cputune>"
        "<devices/>"
        "</domain>"
    )


def test_ensure_iothreads_declared_inserts_missing():
    """Orphan <iothreadpin iothread='1'/> with no <iothreads> => declare
    <iothreads>1</iothreads> right after <vcpu> (the libvirt-correct order)."""
    result = ensure_iothreads_declared(_iothreadpin_domain_xml(iothread_id="1"))
    tree = _parse(result)
    iothreads = tree.xpath("/domain/iothreads")
    assert len(iothreads) == 1
    assert iothreads[0].text == "1"
    # Declared after <vcpu> and before <cputune>.
    children = [c.tag for c in tree.xpath("/domain")[0]]
    assert children.index("iothreads") == children.index("vcpu") + 1
    assert children.index("iothreads") < children.index("cputune")
    # Pinning preserved, not dropped.
    assert len(tree.xpath("/domain/cputune/iothreadpin")) == 1


def test_ensure_iothreads_declared_bumps_too_small():
    """<iothreads>1</iothreads> but a pin references iothread 3 => bump to 3."""
    result = ensure_iothreads_declared(
        _iothreadpin_domain_xml(iothread_id="3", with_iothreads="1")
    )
    tree = _parse(result)
    assert tree.xpath("/domain/iothreads")[0].text == "3"
    assert len(tree.xpath("/domain/iothreads")) == 1


def test_ensure_iothreads_declared_noop_when_already_covered():
    """A pin id already within <iothreads>N is left untouched (idempotent)."""
    xml = _iothreadpin_domain_xml(iothread_id="1", with_iothreads="2")
    result = ensure_iothreads_declared(xml)
    tree = _parse(result)
    assert tree.xpath("/domain/iothreads")[0].text == "2"


def test_ensure_iothreads_declared_noop_without_iothreadpin():
    """No <iothreadpin> => no <iothreads> synthesized, XML unchanged."""
    xml = (
        '<domain type="kvm"><name>d</name><vcpu>4</vcpu>'
        '<cputune><vcpupin vcpu="0" cpuset="0-3"/></cputune>'
        "<devices/></domain>"
    )
    result = ensure_iothreads_declared(xml)
    assert _parse(result).xpath("/domain/iothreads") == []


def test_ensure_iothreads_declared_honors_explicit_iothreadids():
    """An explicit <iothreadids><iothread id='5'/></iothreadids> already declares
    id 5 => a pin to 5 is a no-op (no spurious <iothreads> count added)."""
    xml = (
        '<domain type="kvm"><name>d</name><vcpu>8</vcpu>'
        '<iothreadids><iothread id="5"/></iothreadids>'
        '<cputune><iothreadpin iothread="5" cpuset="0-3"/></cputune>'
        "<devices/></domain>"
    )
    result = ensure_iothreads_declared(xml)
    tree = _parse(result)
    assert tree.xpath("/domain/iothreads") == []
    assert len(tree.xpath('/domain/iothreadids/iothread[@id="5"]')) == 1


# ---- pinned_cpuset_from_xml: NUMA-aware GPU placement input ----------------


def test_pinned_cpuset_from_xml_unions_vcpupin():
    """Union every <vcpupin cpuset/> into one cpulist string (the carve maps it
    to a NUMA node)."""
    xml = (
        '<domain type="kvm"><name>d</name><vcpu>24</vcpu>'
        '<cputune><vcpupin vcpu="0" cpuset="48-71"/>'
        '<vcpupin vcpu="1" cpuset="92-93"/>'
        '<iothreadpin iothread="1" cpuset="92-93"/></cputune>'
        "<devices/></domain>"
    )
    assert pinned_cpuset_from_xml(xml) == "48-71,92-93"


def test_pinned_cpuset_from_xml_reads_vcpu_attr():
    """A whole-domain <vcpu cpuset="..."> pin is also picked up."""
    xml = '<domain type="kvm"><vcpu cpuset="0-15">16</vcpu><devices/></domain>'
    assert pinned_cpuset_from_xml(xml) == "0-15"


def test_pinned_cpuset_from_xml_none_when_unpinned():
    """No pinning => None, so the carve keeps its default placement."""
    xml = '<domain type="kvm"><vcpu>4</vcpu><devices/></domain>'
    assert pinned_cpuset_from_xml(xml) is None


def test_pinned_cpuset_from_xml_none_on_bad_xml():
    """Malformed XML => None (never raises)."""
    assert pinned_cpuset_from_xml("<domain><not-closed>") is None


def test_count_passthrough_gpus_none():
    """No passthrough hostdevs => 0."""
    assert count_passthrough_gpus_in_xml("<domain><devices/></domain>") == 0


def test_count_passthrough_gpus_single():
    """One passed-through GPU => 1."""
    xml = recreate_xml_if_gpu(
        '<domain type="kvm"><devices/></domain>',
        "fake-uid",
        pci_bus_id="pci_0000_e7_00_0",
        is_passthrough=True,
    )
    assert count_passthrough_gpus_in_xml(xml) == 1


def test_count_passthrough_gpus_audio_companion_not_double_counted():
    """A GPU + its .1 audio companion is still ONE GPU (function 0x1 ignored)."""
    xml = recreate_xml_if_gpu(
        '<domain type="kvm"><devices/></domain>',
        "fake-uid",
        pci_bus_id="pci_0000_86_00_0",
        is_passthrough=True,
        companion_pci_bdfs=["0000:86:00.1"],
    )
    # two hostdevs (GPU + audio) but only one function-0 device => 1 GPU
    assert len(_parse(xml).xpath('//hostdev[@type="pci"][@managed="yes"]')) == 2
    assert count_passthrough_gpus_in_xml(xml) == 1


def test_count_passthrough_gpus_two_cards():
    """Two passed-through GPUs on distinct guest slots => 2 (the >=2 case that
    requires the pcie-root-port.pref64-reserve large-BAR window)."""
    xml = '<domain type="kvm"><devices/></domain>'
    xml = recreate_xml_if_gpu(
        xml, "uid-0", pci_bus_id="pci_0000_e7_00_0", is_passthrough=True, guest_index=0
    )
    xml = recreate_xml_if_gpu(
        xml, "uid-1", pci_bus_id="pci_0000_86_00_0", is_passthrough=True, guest_index=1
    )
    assert count_passthrough_gpus_in_xml(xml) == 2


def test_count_passthrough_gpus_bad_xml():
    """Malformed XML => 0 (never raises)."""
    assert count_passthrough_gpus_in_xml("<domain><not-closed>") == 0


def test_add_numa_pinning_excess_vcpus_still_pins_emulator():
    # More vCPUs (8) than the node has CPUs (0-3 = 4): per-vCPU pinning is
    # intentionally skipped to avoid core oversubscription, but the emulator
    # threads MUST still be pinned to the node and every vCPU constrained to it.
    xml = "<domain type='kvm'><vcpu placement='static'>8</vcpu><devices></devices></domain>"
    out = add_numa_pinning(xml, 0, "0-3", 8, emit_numatune=False)
    tree = etree.parse(StringIO(out))
    emu = tree.xpath("/domain/cputune/emulatorpin")
    assert emu and emu[0].get("cpuset") == "0-3"
    assert tree.xpath("/domain/vcpu")[0].get("cpuset") == "0-3"
    assert not tree.xpath(
        "/domain/cputune/vcpupin"
    )  # no per-vCPU pins when oversubscribed


def test_add_numa_pinning_fits_pins_all_vcpus_and_emulator():
    # 4 vCPUs on a 4-CPU node: full per-vCPU pinning + emulatorpin (regression lock).
    xml = "<domain type='kvm'><vcpu placement='static'>4</vcpu><devices></devices></domain>"
    out = add_numa_pinning(xml, 0, "0-3", 4, emit_numatune=False)
    tree = etree.parse(StringIO(out))
    assert len(tree.xpath("/domain/cputune/vcpupin")) == 4
    assert tree.xpath("/domain/cputune/emulatorpin")[0].get("cpuset") == "0-3"


# ---- B5: reset_mac_address off-by-one --------------------------------------


def test_reset_mac_address_targets_second_interface():
    """B5: reset_mac_address(dev_index=1) must set the SECOND interface's mac
    (an interface has exactly one <mac>), not raise IndexError."""
    xml = (
        '<domain type="kvm"><devices>'
        '<interface type="network"><source network="default"/>'
        '<mac address="52:54:00:00:00:01"/><model type="virtio"/></interface>'
        '<interface type="network"><source network="default"/>'
        '<mac address="52:54:00:00:00:02"/><model type="virtio"/></interface>'
        "</devices></domain>"
    )
    x = DomainXML(xml)
    x.reset_mac_address(dev_index=1, mac="52:54:00:ab:cd:ef")
    macs = _parse(x.return_xml()).xpath("/domain/devices/interface/mac")
    assert macs[0].get("address") == "52:54:00:00:00:01"
    assert macs[1].get("address") == "52:54:00:ab:cd:ef"


# ---- B6: dict_from_xml on a diskless + interfaceless domain -----------------


def test_dict_from_xml_diskless_interfaceless_domain():
    """B6: dict_from_xml must not raise UnboundLocalError ('tree') when the
    domain has no <disk device='disk'> and no <interface> (the boot_order
    comprehension used the loop variable instead of the document tree)."""
    xml = (
        '<domain type="kvm"><name>n</name><uuid>u</uuid>'
        "<memory>1048576</memory><vcpu>1</vcpu>"
        '<os><type arch="x86_64" machine="q35">hvm</type><boot dev="hd"/></os>'
        "<devices><emulator>/usr/bin/qemu-kvm</emulator></devices></domain>"
    )
    d = DomainXML(xml).dict_from_xml()
    assert d["boot_order"] == ["hd"]


# ---- NUMA / iothread pinning consistency (guards for B1 changes) -----------


def _numa_base_xml(vcpus=8):
    return (
        '<domain type="kvm">'
        "<memory>8388608</memory><currentMemory>8388608</currentMemory>"
        f'<vcpu placement="static">{vcpus}</vcpu>'
        "<devices><emulator>/usr/bin/qemu-kvm</emulator></devices></domain>"
    )


def _virtio_disks_domain(n):
    disks = "".join(
        '<disk type="file" device="disk"><driver name="qemu" type="qcow2"/>'
        f'<source file="/isard/d{i}.qcow2"/>'
        f'<target dev="vd{chr(97 + i)}" bus="virtio"/></disk>'
        for i in range(n)
    )
    return (
        '<domain type="kvm">'
        "<memory>8388608</memory><currentMemory>8388608</currentMemory>"
        '<vcpu placement="static">8</vcpu>'
        f"<devices><emulator>/usr/bin/qemu-kvm</emulator>{disks}</devices></domain>"
    )


def test_add_numa_pinning_per_vcpu_when_fit():
    result = add_numa_pinning(_numa_base_xml(8), 1, "24-47", 8, "strict", True)
    tree = _parse(result)
    assert len(tree.xpath("/domain/cputune/vcpupin")) == 8
    # Each vCPU is pinned to the node's full CPU set, not a single CPU, so the
    # scheduler spreads same-node guests instead of stacking every guest on the
    # node's first N threads.
    assert all(
        p.get("cpuset") == "24-47" for p in tree.xpath("/domain/cputune/vcpupin")
    )
    assert len(tree.xpath("/domain/cputune/emulatorpin")) == 1
    nt = tree.xpath("/domain/numatune/memory")
    assert (
        len(nt) == 1 and nt[0].get("nodeset") == "1" and nt[0].get("mode") == "strict"
    )


def test_add_numa_pinning_cpuset_only_when_overcommit():
    result = add_numa_pinning(_numa_base_xml(24), 0, "0-3", 24, "preferred", True)
    tree = _parse(result)
    assert tree.xpath("/domain/cputune/vcpupin") == []
    assert tree.xpath("/domain/vcpu")[0].get("cpuset") == "0-3"


def test_add_iothread_pinning_three_disks():
    result = add_iothread_pinning(_virtio_disks_domain(3), "24-47")
    tree = _parse(result)
    io = tree.xpath("/domain/iothreads")
    assert len(io) == 1 and io[0].text == "3"
    pins = tree.xpath("/domain/cputune/iothreadpin")
    assert sorted(p.get("iothread") for p in pins) == ["1", "2", "3"]
    drivers = tree.xpath('/domain/devices/disk[@device="disk"]/driver')
    assert sorted(d.get("iothread") for d in drivers) == ["1", "2", "3"]


def test_add_iothread_pinning_no_orphan_iothreadpin():
    """Invariant from a prior production bug: every <iothreadpin> id must be
    <= the declared <iothreads> count (no orphan pin libvirt would reject)."""
    result = add_iothread_pinning(_virtio_disks_domain(2), "24-47")
    tree = _parse(result)
    count = int(tree.xpath("/domain/iothreads")[0].text)
    ids = [int(p.get("iothread")) for p in tree.xpath("/domain/cputune/iothreadpin")]
    assert ids and all(1 <= i <= count for i in ids)
    assert len(ids) == len(set(ids)) == count


def test_add_iothread_pinning_no_virtio_disks_unchanged():
    base = (
        '<domain type="kvm"><vcpu>4</vcpu><devices>'
        "<emulator>/usr/bin/qemu-kvm</emulator>"
        '<disk type="file" device="disk"><driver name="qemu" type="qcow2"/>'
        '<source file="/x.iso"/><target dev="sda" bus="sata"/></disk>'
        "</devices></domain>"
    )
    assert add_iothread_pinning(base, "0-3") == base


# ---- #4: qemu:commandline dedup must be namespace-prefix agnostic -----------


def test_add_qemu_pcie_reserve_dedups_ns0_prefixed_block():
    """#4: an editor-stored <ns0:commandline> block must be deduped, not left in
    place so a second <qemu:commandline> is appended (duplicate)."""
    xml = (
        '<domain xmlns:ns0="http://libvirt.org/schemas/domain/qemu/1.0" type="kvm">'
        "<name>d</name>"
        '<ns0:commandline><ns0:arg value="-global"/>'
        '<ns0:arg value="pcie-root-port.pref64-reserve=256G"/></ns0:commandline>'
        "</domain>"
    )
    result = add_qemu_pcie_reserve(xml, "256G")
    # exactly one commandline block survives (2 = one open + one close tag)
    assert result.count("commandline") == 2


# ---- B1: protected sections honored at engine start ------------------------


def test_add_numa_pinning_emit_cputune_false_preserves_existing_cputune():
    """B1: with emit_cputune=False a pre-existing (admin-protected) <cputune>
    must be left intact, while <numatune> can still be emitted independently."""
    base = _numa_base_xml(8).replace(
        "<devices>",
        "<cputune><vcpupin vcpu='0' cpuset='5'/></cputune><devices>",
    )
    result = add_numa_pinning(base, 1, "24-47", 8, "strict", True, emit_cputune=False)
    tree = _parse(result)
    pins = tree.xpath("/domain/cputune/vcpupin")
    assert len(pins) == 1 and pins[0].get("cpuset") == "5"  # untouched
    assert len(tree.xpath("/domain/numatune")) == 1  # numatune still emitted


def test_numa_opts_allowed_respects_protected_sections():
    """B1: a protected memory_backing/cputune/numatune/iothreads section must
    gate OFF the engine's start-time injection so it cannot overwrite the
    admin-locked XML."""
    d = {"create_dict": {"xml_protected_sections": ["memory_backing", "numatune"]}}
    allow = numa_opts_allowed(d)
    assert allow["memory_backing"] is False
    assert allow["numatune"] is False
    assert allow["cputune"] is True
    assert allow["iothreads"] is True


def test_numa_opts_allowed_default_when_nothing_protected():
    for d in (
        {"create_dict": {"xml_protected_sections": []}},
        {"create_dict": {"xml_protected_sections": None}},
        {"create_dict": {}},
        {"create_dict": None},
        {},
    ):
        assert all(numa_opts_allowed(d).values()), f"unexpected gate for {d!r}"


# ---- RAW XML mode ('raw' sentinel) -----------------------------------------


def test_domain_is_raw_and_locks_everything():
    raw = {"create_dict": {"xml_protected_sections": ["raw"]}}
    assert domain_is_raw(raw) is True
    assert domain_is_raw({"create_dict": {"xml_protected_sections": ["cpu"]}}) is False
    assert domain_is_raw({"create_dict": {}}) is False
    # 'raw' locks hostdev and disables every NUMA/hugepage/iothread injection.
    assert hostdev_locked(raw) is True
    assert all(v is False for v in numa_opts_allowed(raw).values())


_RAW_DOMAIN = (
    '<domain type="kvm">'
    "<name>placeholder</name>"
    '<memory unit="KiB">8388608</memory>'
    '<currentMemory unit="KiB">8388608</currentMemory>'
    '<vcpu placement="static">8</vcpu>'
    '<features><acpi/><apic/><kvm><hidden state="on"/></kvm></features>'
    '<os><type arch="x86_64" machine="q35">hvm</type><boot dev="hd"/></os>'
    '<cpu mode="host-passthrough"/>'
    "<devices>"
    "<emulator>/usr/bin/qemu-system-x86_64</emulator>"
    '<disk type="file" device="disk"><driver name="qemu" type="qcow2"/>'
    '<source file="/foreign/orig.qcow2"/><target dev="vda" bus="virtio"/></disk>'
    '<interface type="bridge"><source bridge="virbr0"/>'
    '<mac address="52:54:00:11:22:33"/><model type="virtio"/></interface>'
    '<video><model type="qxl"/></video>'
    "</devices>"
    '<qemu:commandline xmlns:qemu="http://libvirt.org/schemas/domain/qemu/1.0">'
    '<qemu:arg value="-cpu"/><qemu:arg value="host,+vmx"/>'
    "</qemu:commandline>"
    "</domain>"
)


def test_recreate_xml_to_start_raw_injects_essentials_keeps_the_rest(monkeypatch):
    dom_id = "11111111-2222-3333-4444-555555555555"
    dict_domain = {
        "id": dom_id,
        "user": "u",
        "group": "g",
        "category": "c",
        "create_dict": {
            "origin": "tpl",
            "xml_protected_sections": ["raw"],
            "hardware": {
                "disks": [{"storage_id": "s1"}],
                "interfaces": [{"id": "n1", "mac": "52:54:00:aa:bb:cc"}],
            },
        },
    }
    monkeypatch.setattr(
        dxml,
        "resolve_hardware_from_create_dict",
        lambda d: {"disks": [{"file": "/isard/managed/" + d["id"] + ".qcow2"}]},
    )

    def fake_ifaces(dd, x):
        # mimic isard networking: replace the interface + record a mac2network map
        for el in x.tree.xpath("/domain/devices/interface"):
            el.getparent().remove(el)
        ifc = etree.fromstring(
            '<interface type="bridge"><source bridge="ovs-br0"/>'
            '<mac address="52:54:00:aa:bb:cc"/><model type="virtio"/></interface>'
        )
        x.tree.xpath("/domain/devices")[0].append(ifc)
        x.mac2network_mappings = [
            {
                "mac": "52:54:00:aa:bb:cc",
                "kind": "interface",
                "interface_id": "n1",
                "vlan_id": "100",
            }
        ]

    monkeypatch.setattr(dxml, "recreate_xml_interfaces", fake_ifaces)

    x = DomainXML(_RAW_DOMAIN, id_domain=dom_id)
    out, passwd = recreate_xml_to_start_raw(dict_domain, x, ssl=True)
    t = _parse(out)

    # identity = desktop id
    assert t.xpath("/domain/name")[0].text == dom_id
    assert t.xpath("/domain/uuid")[0].text == dom_id
    # storage: isard-managed path injected, foreign path gone
    assert "/isard/managed/" in out and "/foreign/orig.qcow2" not in out
    # networking rebuilt + mac2network metadata emitted
    assert t.xpath('/domain/devices/interface/source[@bridge="ovs-br0"]')
    assert "mapping" in out and "52:54:00:aa:bb:cc" in out
    # viewer: spice + vnc + a fresh 32-char password
    assert t.xpath('/domain/devices/graphics[@type="spice"]')
    assert t.xpath('/domain/devices/graphics[@type="vnc"]')
    assert len(passwd) == 32
    # isard metadata injected
    assert t.xpath("/domain/metadata")
    # EVERYTHING ELSE preserved verbatim
    assert t.xpath("/domain/features/kvm/hidden")
    assert "host,+vmx" in out  # qemu:commandline untouched
    assert t.xpath("/domain/cpu")[0].get("mode") == "host-passthrough"
    assert t.xpath("/domain/memory")[0].text == "8388608"
    assert t.xpath("/domain/vcpu")[0].text == "8"
    assert t.xpath("/domain/devices/video/model")[0].get("type") == "qxl"


def test_dict_from_xml_disk_without_source_does_not_raise():
    # A disk may legitimately lack <source> before start: the engine injects it
    # from create_dict.hardware.disks (storage_id) at start time. dict_from_xml
    # is an info pass that must not crash on this state (regression: IndexError
    # on tree.xpath("source")[0] aborted every start of such a domain).
    xml = (
        '<domain type="kvm">'
        "<devices>"
        "<emulator>/usr/bin/qemu-kvm</emulator>"
        '<disk type="file" device="disk">'
        '  <driver name="qemu" type="qcow2"/>'
        '  <target dev="vda" bus="virtio"/>'
        "</disk>"
        "</devices>"
        "</domain>"
    )
    x = DomainXML(xml)
    disks = x.vm_dict["disks"]
    assert len(disks) == 1
    assert disks[0].get("file") is None
    assert disks[0]["dev"] == "vda"
    assert disks[0]["bus"] == "virtio"
    assert disks[0]["type"] == "qcow2"


def test_set_vdisk_creates_missing_source():
    # A disk authored via the XML editor may have <driver>/<target> but no
    # <source>. set_vdisk injects the storage path at start time and must
    # create the <source> element when absent instead of indexing source[0]
    # (regression: IndexError in set_vdisk aborted the start).
    xml = (
        '<domain type="kvm">'
        "<devices>"
        "<emulator>/usr/bin/qemu-kvm</emulator>"
        '<disk type="file" device="disk">'
        '  <driver name="qemu" type="qcow2" cache="none"/>'
        '  <target dev="vda" bus="virtio"/>'
        "</disk>"
        "</devices>"
        "</domain>"
    )
    x = DomainXML(xml)
    path = x.set_vdisk("/isard/groups/new.qcow2", index=0, type_disk="qcow2")
    tree = _parse(x.return_xml())
    sources = tree.xpath('//disk[@device="disk"]/source')
    assert len(sources) == 1
    assert sources[0].get("file") == "/isard/groups/new.qcow2"
    assert path == "/isard/groups/new.qcow2"
    assert tree.xpath('//disk[@device="disk"]/driver')[0].get("type") == "qcow2"


def test_set_memory_rejects_below_minimum():
    """set_memory must reject memory below the 25 MiB floor."""
    x = DomainXML('<domain type="kvm"><name>vm</name><devices/></domain>')
    with pytest.raises(ValueError, match="Invalid memory value"):
        x.set_memory(memory=8, unit="KiB")


def test_file_spice_shared_folder_enabled_handles_none_at_every_level():
    """A deselected viewer persisted as bare ``None`` must not raise."""
    assert file_spice_shared_folder_enabled({}) is False
    assert file_spice_shared_folder_enabled({"guest_properties": None}) is False
    assert (
        file_spice_shared_folder_enabled({"guest_properties": {"viewers": None}})
        is False
    )
    assert (
        file_spice_shared_folder_enabled(
            {"guest_properties": {"viewers": {"file_spice": None}}}
        )
        is False
    )
    assert (
        file_spice_shared_folder_enabled(
            {"guest_properties": {"viewers": {"file_spice": {"options": None}}}}
        )
        is False
    )


def test_file_spice_shared_folder_enabled_true_only_when_requested():
    assert (
        file_spice_shared_folder_enabled(
            {
                "guest_properties": {
                    "viewers": {"file_spice": {"options": {"shared_folder": True}}}
                }
            }
        )
        is True
    )
    assert (
        file_spice_shared_folder_enabled(
            {
                "guest_properties": {
                    "viewers": {"file_spice": {"options": {"shared_folder": False}}}
                }
            }
        )
        is False
    )


# --------------------------------------------------------------------------
# per-interface lab options in <isard:mapping> (lab_* attributes)
# --------------------------------------------------------------------------

_ISARD_NS = {"isard": "http://isardvdi.com"}

# lab_opts flag (API/DB name) -> attribute emitted on <isard:mapping>
_LAB_FLAG_TO_ATTR = {
    "mac_spoofing": "lab_mac_spoofing",
    "stp_bpdu": "lab_stp_bpdu",
    "broadcast_unlimited": "lab_bcast_unlimited",
    "multicast_unlimited": "lab_mcast_unlimited",
}


def _domain_xml_with_isard_metadata():
    # A placeholder interface is required: DomainXML.__init__ binds its loop
    # variable `tree` only while iterating existing interfaces, and reuses it
    # for boot_order parsing — a zero-interface domain raises UnboundLocalError.
    # Real domains always have at least one interface. This placeholder is NOT
    # added to mac2network_mappings (only add_interface() populates those).
    return (
        '<domain type="kvm">'
        "<metadata>"
        '<isard:isard xmlns:isard="http://isardvdi.com"/>'
        "</metadata>"
        "<devices>"
        '<interface type="network"><source network="default"/></interface>'
        "</devices>"
        "</domain>"
    )


def _mapping_of(x):
    return _parse(x.return_xml()).xpath(
        "//isard:mac2network/isard:mapping", namespaces=_ISARD_NS
    )


@pytest.mark.parametrize("flag, attr", list(_LAB_FLAG_TO_ATTR.items()))
@pytest.mark.parametrize(
    "type_interface, net",
    [
        ("ovs", "1002"),
        ("ovs1", "1002"),  # custom bridge variant
    ],
)
def test_mac2network_lab_flag_propagates_to_xml(
    monkeypatch, type_interface, net, flag, attr
):
    """A single lab_opts flag set True for an OVS-family type emits its
    lab_* attribute as 'true' and leaves the other three 'false'."""
    monkeypatch.setattr(
        "engine.models.domain_xml.get_cluster_guest_mtu_cached", lambda: None
    )
    x = DomainXML(_domain_xml_with_isard_metadata())
    x.add_interface(
        type_interface,
        "52:54:00:aa:bb:01",
        "dom1",
        "if-lab",
        net=net,
        lab_opts={flag: True},
    )
    x.add_mac2network_metadata(x.mac2network_mappings)
    mapping = _mapping_of(x)
    assert len(mapping) == 1
    assert mapping[0].get(attr) == "true"
    for other in set(_LAB_FLAG_TO_ATTR.values()) - {attr}:
        assert mapping[0].get(other) == "false"


def test_mac2network_lab_opts_default_all_false(monkeypatch):
    """When lab_opts is not specified, every lab_* attribute is emitted as
    'false' (explicit, not omitted) so the hypervisor reads the default."""
    monkeypatch.setattr(
        "engine.models.domain_xml.get_cluster_guest_mtu_cached", lambda: None
    )
    x = DomainXML(_domain_xml_with_isard_metadata())
    x.add_interface("ovs", "52:54:00:aa:bb:02", "dom1", "if-prod", net="1003")
    x.add_mac2network_metadata(x.mac2network_mappings)
    mapping = _mapping_of(x)
    assert len(mapping) == 1
    for attr in _LAB_FLAG_TO_ATTR.values():
        assert mapping[0].get(attr) == "false"


def test_mac2network_lab_opts_stringly_typed_coerced_to_false(monkeypatch):
    """Strict identity ('is True'): stringly-typed values such as the string
    "true" from non-API DB writers must NOT enable an option — they resolve
    to 'false'."""
    monkeypatch.setattr(
        "engine.models.domain_xml.get_cluster_guest_mtu_cached", lambda: None
    )
    x = DomainXML(_domain_xml_with_isard_metadata())
    x.add_interface(
        "ovs",
        "52:54:00:aa:bb:03",
        "dom1",
        "if-prod2",
        net="1004",
        lab_opts={
            "mac_spoofing": "true",
            "stp_bpdu": "false",
            "broadcast_unlimited": 1,
        },
    )
    x.add_mac2network_metadata(x.mac2network_mappings)
    mapping = _mapping_of(x)
    assert mapping[0].get("lab_mac_spoofing") == "false"
    assert mapping[0].get("lab_stp_bpdu") == "false"
    assert mapping[0].get("lab_bcast_unlimited") == "false"


def test_mac2network_lab_opts_missing_from_mapping_defaults_to_false():
    """A legacy mapping dict without 'lab_opts' still emits all lab_*
    attributes as 'false' — backward compatible behavior."""
    x = DomainXML(_domain_xml_with_isard_metadata())
    x.add_mac2network_metadata(
        [
            {
                "mac": "52:54:00:aa:bb:04",
                "kind": "interface",
                "interface_id": "if-legacy",
                "vlan_id": 1005,
                # no 'lab_opts' key — legacy row from before this feature
            },
        ]
    )
    mapping = _mapping_of(x)
    for attr in _LAB_FLAG_TO_ATTR.values():
        assert mapping[0].get(attr) == "false"
    # And the per-network unicast attributes are NOT emitted for a legacy row,
    # so the hypervisor applies its default (enabled at its module rate).
    for attr in ("lab_unicast_limit", "lab_unicast_rate", "lab_unicast_burst"):
        assert mapping[0].get(attr) is None


# --------------------------------------------------------------------------
# Per-network unicast rate meter: normalize + XML emit
# --------------------------------------------------------------------------


def test_normalize_preserves_unicast_fields():
    out = dxml.normalize_lab_opts(
        {"unicast_limit": True, "unicast_rate": 50000, "unicast_burst": 80000}
    )
    assert out["unicast_limit"] is True
    assert out["unicast_rate"] == 50000
    assert out["unicast_burst"] == 80000


def test_normalize_omits_absent_unicast_fields():
    """Absent -> omitted so the hypervisor default applies (not fabricated here)."""
    out = dxml.normalize_lab_opts({})
    assert "unicast_limit" not in out
    assert "unicast_rate" not in out
    assert "unicast_burst" not in out


def test_normalize_unicast_only_actual_true_enables():
    assert dxml.normalize_lab_opts({"unicast_limit": True})["unicast_limit"] is True
    # stringly-typed value must NOT enable the limit (stays off, strict)
    assert dxml.normalize_lab_opts({"unicast_limit": "true"})["unicast_limit"] is False


def test_normalize_unicast_rejects_non_positive_or_nonint():
    out = dxml.normalize_lab_opts({"unicast_rate": 0, "unicast_burst": "80000"})
    assert "unicast_rate" not in out
    assert "unicast_burst" not in out


def test_mac2network_unicast_values_propagate(monkeypatch):
    monkeypatch.setattr(
        "engine.models.domain_xml.get_cluster_guest_mtu_cached", lambda: None
    )
    x = DomainXML(_domain_xml_with_isard_metadata())
    x.add_interface(
        "ovs",
        "52:54:00:aa:bb:20",
        "dom1",
        "if-uni",
        net="1002",
        lab_opts={"unicast_limit": True, "unicast_rate": 50000, "unicast_burst": 80000},
    )
    x.add_mac2network_metadata(x.mac2network_mappings)
    mapping = _mapping_of(x)
    assert mapping[0].get("lab_unicast_limit") == "true"
    assert mapping[0].get("lab_unicast_rate") == "50000"
    assert mapping[0].get("lab_unicast_burst") == "80000"


def test_mac2network_unicast_disabled_propagates(monkeypatch):
    monkeypatch.setattr(
        "engine.models.domain_xml.get_cluster_guest_mtu_cached", lambda: None
    )
    x = DomainXML(_domain_xml_with_isard_metadata())
    x.add_interface(
        "ovs",
        "52:54:00:aa:bb:21",
        "dom1",
        "if-uni2",
        net="1002",
        lab_opts={"unicast_limit": False},
    )
    x.add_mac2network_metadata(x.mac2network_mappings)
    mapping = _mapping_of(x)
    assert mapping[0].get("lab_unicast_limit") == "false"


def test_mac2network_unicast_absent_not_emitted(monkeypatch):
    """A network with no unicast setting emits no lab_unicast_* attributes."""
    monkeypatch.setattr(
        "engine.models.domain_xml.get_cluster_guest_mtu_cached", lambda: None
    )
    x = DomainXML(_domain_xml_with_isard_metadata())
    x.add_interface("ovs", "52:54:00:aa:bb:22", "dom1", "if-plain", net="1002")
    x.add_mac2network_metadata(x.mac2network_mappings)
    mapping = _mapping_of(x)
    for attr in ("lab_unicast_limit", "lab_unicast_rate", "lab_unicast_burst"):
        assert mapping[0].get(attr) is None


class TestHypervDependencyChain:
    """qemu 11 enforces stimer -> synic -> vpindex; older XMLs declare gaps.

    The domains this bites are not exotic: ``win10Virtio.xml``, seeded into
    every installation since 2020, declares ``synic`` and ``stimer`` with no
    ``vpindex``, and every Windows desktop cloned from it inherits the gap.
    """

    def _hyperv(self, inner):
        return DomainXML(
            f"<domain type='kvm'><features><acpi/><apic/>"
            f"<hyperv>{inner}</hyperv></features></domain>"
        )

    def _state(self, x, name):
        node = x.tree.xpath(f"/domain/features/hyperv/{name}")
        return node[0].get("state") if node else None

    def test_the_shipped_win10_gap_is_completed(self):
        """synic + stimer and no vpindex — the exact shape we ship."""
        x = self._hyperv("<relaxed state='on'/><synic state='on'/><stimer state='on'/>")
        assert x.fix_hyperv_dependency_chain() == ["vpindex"]
        assert self._state(x, "vpindex") == "on"
        # untouched neighbours stay exactly as they were
        assert self._state(x, "relaxed") == "on"
        assert self._state(x, "synic") == "on"

    def test_stimer_alone_pulls_in_both_links(self):
        """One pass has to walk the whole chain, not just the first link."""
        x = self._hyperv("<stimer state='on'/>")
        assert x.fix_hyperv_dependency_chain() == ["synic", "vpindex"]
        assert self._state(x, "synic") == "on"
        assert self._state(x, "vpindex") == "on"

    def test_a_complete_chain_is_not_touched(self):
        x = self._hyperv("<synic state='on'/><stimer state='on'/><vpindex state='on'/>")
        assert x.fix_hyperv_dependency_chain() == []

    def test_an_off_link_is_turned_on_rather_than_duplicated(self):
        """A declared-but-off requirement must be flipped, not appended twice —
        two <vpindex> elements are not valid libvirt."""
        x = self._hyperv("<synic state='on'/><vpindex state='off'/>")
        assert x.fix_hyperv_dependency_chain() == ["vpindex"]
        assert len(x.tree.xpath("/domain/features/hyperv/vpindex")) == 1
        assert self._state(x, "vpindex") == "on"

    def test_an_enlightenment_the_admin_turned_off_stays_off(self):
        """synic off means the guest does not want it; nothing depends on it,
        so we must not switch it on to satisfy a rule nobody invoked."""
        x = self._hyperv("<synic state='off'/><relaxed state='on'/>")
        assert x.fix_hyperv_dependency_chain() == []
        assert self._state(x, "synic") == "off"
        assert self._state(x, "vpindex") is None

    def test_a_domain_without_a_hyperv_block_is_left_alone(self):
        """Linux guests carry no <hyperv>; they must not grow one."""
        x = DomainXML("<domain type='kvm'><features><acpi/></features></domain>")
        assert x.fix_hyperv_dependency_chain() == []
        assert x.tree.xpath("/domain/features/hyperv") == []

    def test_running_it_twice_changes_nothing_the_second_time(self):
        """It runs on every start, so it has to be idempotent."""
        x = self._hyperv("<synic state='on'/><stimer state='on'/>")
        assert x.fix_hyperv_dependency_chain() == ["vpindex"]
        assert x.fix_hyperv_dependency_chain() == []
        assert len(x.tree.xpath("/domain/features/hyperv/vpindex")) == 1


class TestNormalizeMachineType:
    """qemu 11 removed everything below pc-i440fx-5.1.

    One install had 179 domains that could not boot because of it, all
    descended from the win10Virtio template this product has shipped since
    2020 with ``machine='pc-i440fx-2.8'`` pinned in it.
    """

    ACCEPTED = [
        "pc-i440fx-5.1",
        "pc-i440fx-8.2",
        "pc-i440fx-10.0",
        "pc-q35-6.1",
        "pc-q35-10.0",
    ]

    def _xml(self, machine=None):
        attr = f" machine='{machine}'" if machine else ""
        return (
            f"<domain type='kvm'><os><type arch='x86_64'{attr}>hvm</type></os></domain>"
        )

    def _machine_of(self, xml):
        return etree.parse(StringIO(xml)).xpath("/domain/os/type")[0].get("machine")

    def test_a_removed_type_moves_to_the_oldest_of_its_own_chipset(self):
        """5.1, not 10.0: the oldest accepted revision changes least of what
        the guest sees."""
        xml, old, new = dxml.normalize_machine_type(
            self._xml("pc-i440fx-2.8"), self.ACCEPTED
        )
        assert (old, new) == ("pc-i440fx-2.8", "pc-i440fx-5.1")
        assert self._machine_of(xml) == "pc-i440fx-5.1"

    def test_it_never_crosses_to_another_chipset(self):
        """i440fx has a floppy controller and IDE; q35 has neither. Swapping
        chipset would stop the domain booting for a brand new reason."""
        xml, _old, new = dxml.normalize_machine_type(
            self._xml("pc-q35-2.8"), self.ACCEPTED
        )
        assert new == "pc-q35-6.1"
        assert self._machine_of(xml).startswith("pc-q35")

    def test_a_non_numeric_tail_is_treated_as_the_oldest(self):
        """`pc-i440fx-hirsute` was found on a real install."""
        _xml, old, new = dxml.normalize_machine_type(
            self._xml("pc-i440fx-hirsute"), self.ACCEPTED
        )
        assert (old, new) == ("pc-i440fx-hirsute", "pc-i440fx-5.1")

    def test_an_accepted_type_is_left_exactly_as_it_is(self):
        xml, old, new = dxml.normalize_machine_type(
            self._xml("pc-i440fx-8.2"), self.ACCEPTED
        )
        assert (old, new) == ("pc-i440fx-8.2", None)
        assert self._machine_of(xml) == "pc-i440fx-8.2"

    def test_no_machine_attribute_is_left_alone(self):
        """libvirt then picks its own default, which the emulator has by
        definition — there is nothing to correct."""
        _xml, old, new = dxml.normalize_machine_type(self._xml(), self.ACCEPTED)
        assert (old, new) == (None, None)

    def test_an_empty_report_means_do_not_know_not_supports_nothing(self):
        """If a failed probe were read as "supports nothing", every domain in
        the installation would be rewritten on the strength of it."""
        xml, old, new = dxml.normalize_machine_type(self._xml("pc-i440fx-2.8"), [])
        assert (old, new) == (None, None)
        assert self._machine_of(xml) == "pc-i440fx-2.8"

    def test_a_chipset_with_no_accepted_revision_is_left_for_libvirt_to_refuse(self):
        """libvirt's own refusal names the machine type; that is a better
        diagnosis than a silent swap to something that will not boot."""
        _xml, old, new = dxml.normalize_machine_type(
            self._xml("pc-foobar-1.0"), self.ACCEPTED
        )
        assert (old, new) == ("pc-foobar-1.0", None)

    def test_versions_compare_as_numbers_not_as_text(self):
        """'10.0' < '8.2' as strings; picking by text would choose the wrong one."""
        _xml, _old, new = dxml.normalize_machine_type(
            self._xml("pc-i440fx-2.8"), ["pc-i440fx-10.0", "pc-i440fx-8.2"]
        )
        assert new == "pc-i440fx-8.2"

    def test_unparseable_xml_does_not_raise(self):
        xml, old, new = dxml.normalize_machine_type("<domain", self.ACCEPTED)
        assert (xml, old, new) == ("<domain", None, None)


class TestHypervclockTimer:
    """The chain does not end inside <hyperv>: `stimer` also needs the
    `hypervclock` timer, which lives under <clock>. libvirt refuses with
    "'stimer' hyperv feature requires 'hypervclock' timer" -- measured on
    staging, 31/08/2026, on a domain whose enlightenments were already complete.
    """

    def _dom(self, clock, stimer="on"):
        return DomainXML(
            f"<domain type='kvm'><features><hyperv>"
            f"<synic state='on'/><stimer state='{stimer}'/><vpindex state='on'/>"
            f"</hyperv></features>{clock}</domain>"
        )

    def _timer(self, x):
        n = x.tree.xpath("/domain/clock/timer[@name='hypervclock']")
        return n[0].get("present") if n else None

    def test_a_clock_without_the_timer_gets_it(self):
        x = self._dom("<clock offset='utc'/>")
        assert x.fix_hyperv_dependency_chain() == ["hypervclock"]
        assert self._timer(x) == "yes"

    def test_a_timer_declared_absent_is_turned_on(self):
        x = self._dom(
            "<clock offset='utc'><timer name='hypervclock' present='no'/></clock>"
        )
        assert x.fix_hyperv_dependency_chain() == ["hypervclock"]
        assert len(x.tree.xpath("/domain/clock/timer[@name='hypervclock']")) == 1

    def test_a_clock_that_already_has_it_is_untouched(self):
        x = self._dom(
            "<clock offset='utc'><timer name='hypervclock' present='yes'/></clock>"
        )
        assert x.fix_hyperv_dependency_chain() == []

    def test_no_stimer_means_no_timer_is_added(self):
        """Nothing needs it, so we must not add it."""
        x = self._dom("<clock offset='utc'/>", stimer="off")
        assert "hypervclock" not in x.fix_hyperv_dependency_chain()
        assert self._timer(x) is None

    def test_a_domain_with_no_clock_section_does_not_raise(self):
        x = DomainXML(
            "<domain type='kvm'><features><hyperv>"
            "<synic state='on'/><stimer state='on'/><vpindex state='on'/>"
            "</hyperv></features></domain>"
        )
        assert x.fix_hyperv_dependency_chain() == []


class TestNormalizeMachineTypeTooNew:
    """A pin can be wrong in the OTHER direction, and then "oldest" is the
    worst possible answer.

    Same fleet, same feature: a domain pinned while the hypervisors ran a newer
    qemu, a template carried in from a newer installation, or an image rolled
    back after an incident. Before this the domain simply failed to define and
    libvirt named the machine type; taking the oldest accepted revision would
    instead boot a Windows guest on a chipset a decade older than the one it
    was installed on, silently.
    """

    # A qemu 10 host, as the hypervisor-side discovery describes one:
    # "qemu 10 went from pc-i440fx-2.4 up, qemu 11 starts at pc-i440fx-5.1".
    QEMU10 = [
        "pc-i440fx-2.4",
        "pc-i440fx-2.12",
        "pc-i440fx-5.1",
        "pc-i440fx-8.2",
        "pc-i440fx-10.0",
    ]

    def _xml(self, machine):
        return f"<domain type='kvm'><os><type arch='x86_64' machine='{machine}'>hvm</type></os></domain>"

    def test_a_pin_newer_than_the_host_takes_the_newest_it_can_define(self):
        """10.0, not 2.4 — the smallest step the emulator can actually take."""
        _x, old, new = dxml.normalize_machine_type(
            self._xml("pc-i440fx-11.0"), self.QEMU10
        )
        assert (old, new) == ("pc-i440fx-11.0", "pc-i440fx-10.0")

    def test_a_pin_one_minor_too_new_does_not_fall_to_the_bottom(self):
        _x, _old, new = dxml.normalize_machine_type(
            self._xml("pc-i440fx-10.1"), self.QEMU10
        )
        assert new == "pc-i440fx-10.0"

    def test_the_too_old_direction_still_takes_the_oldest(self):
        """The too-old direction must not regress: nothing accepted is older than the
        pin, so the oldest accepted revision is still the answer."""
        _x, _old, new = dxml.normalize_machine_type(
            self._xml("pc-i440fx-2.0"), self.QEMU10
        )
        assert new == "pc-i440fx-2.4"

    def test_a_non_numeric_pin_still_takes_the_oldest(self):
        """`pc-i440fx-hirsute` parses to no version, so there is no direction
        to read — the oldest accepted revision stays the safe default."""
        _x, _old, new = dxml.normalize_machine_type(
            self._xml("pc-i440fx-hirsute"), self.QEMU10
        )
        assert new == "pc-i440fx-2.4"

    def test_versions_of_different_length_compare_as_numbers(self):
        """(10,) vs (5,1): a pin of `pc-i440fx-10` is newer than 5.1."""
        _x, _old, new = dxml.normalize_machine_type(
            self._xml("pc-i440fx-10"), ["pc-i440fx-5.1", "pc-i440fx-11.0"]
        )
        assert new == "pc-i440fx-5.1"

    def test_an_unversioned_accepted_entry_never_beats_a_real_revision(self):
        """An entry whose tail does not parse sorts as the empty tuple. It must
        not win the too-new branch over a real, newer revision."""
        _x, _old, new = dxml.normalize_machine_type(
            self._xml("pc-i440fx-11.0"),
            ["pc-i440fx-hirsute", "pc-i440fx-5.1", "pc-i440fx-8.2"],
        )
        assert new == "pc-i440fx-8.2"


class TestSetVideoTypeWithoutAVideoDevice:
    """A domain whose XML carries no <video><model> used to raise IndexError.

    It surfaced on a real start: recreate_xml_to_start calls set_video_type
    because create_dict declares a video, the xpath returned nothing, and the
    [0] took the whole start down. The desktop was left Failed with
    "Engine failed to build XML for start: list index out of range" -- a detail
    that names neither the device nor the domain.
    """

    QXL = {"type": "qxl", "heads": 1, "ram": 65536, "vram": 65536}

    def _model(self, x):
        node = x.tree.xpath("/domain/devices/video/model")
        return node[0] if node else None

    def test_a_domain_with_no_video_device_gets_one(self):
        x = DomainXML("<domain type='kvm'><devices/></domain>")
        x.set_video_type(self.QXL)
        model = self._model(x)
        assert model is not None
        assert model.get("type") == "qxl"
        assert model.get("ram") == "65536"

    def test_a_video_element_without_a_model_gets_one(self):
        x = DomainXML("<domain type='kvm'><devices><video/></devices></domain>")
        x.set_video_type(self.QXL)
        assert self._model(x).get("type") == "qxl"
        assert len(x.tree.xpath("/domain/devices/video")) == 1

    def test_a_domain_with_no_devices_at_all_does_not_raise(self):
        """Nothing to hang a video device from; the start must still proceed."""
        x = DomainXML("<domain type='kvm'><name>d</name></domain>")
        x.set_video_type(self.QXL)
        assert x.tree.xpath("/domain/devices/video/model") == []

    def test_an_existing_model_is_still_updated_in_place(self):
        x = DomainXML(
            "<domain type='kvm'><devices>"
            "<video><model type='cirrus' vram='16384'/></video></devices></domain>"
        )
        x.set_video_type(self.QXL)
        assert self._model(x).get("type") == "qxl"
        assert len(x.tree.xpath("/domain/devices/video/model")) == 1

    def test_a_non_qxl_type_still_strips_the_attributes_libvirt_refuses(self):
        x = DomainXML(
            "<domain type='kvm'><devices>"
            "<video><model type='qxl' ram='65536' vram='65536' heads='1'/>"
            "</video></devices></domain>"
        )
        x.set_video_type({"type": "none"})
        model = self._model(x)
        assert model.get("type") == "none"
        assert model.get("ram") is None and model.get("vram") is None


class TestUsableQosDiskId:
    @pytest.mark.parametrize(
        "stored", [None, "", "null", "None", "false", "False", False, 0]
    )
    def test_a_stored_non_value_is_not_an_id(self, stored):
        assert usable_qos_disk_id({"id": "pool-1", "qos_disk_id": stored}) is None

    def test_a_pool_without_the_key_or_no_pool_at_all(self):
        assert usable_qos_disk_id({"id": "pool-1"}) is None
        assert usable_qos_disk_id(None) is None

    @pytest.mark.parametrize("stored", ["unlimited", "limit50MBps", "16f766aa-80b0"])
    def test_a_real_id_survives(self, stored):
        assert usable_qos_disk_id({"id": "pool-1", "qos_disk_id": stored}) == stored


class TestResolveQosDiskIotune:
    IOTUNE = {"total_bytes_sec": 100}

    def _lookup(self, known):
        return lambda qos_id: self.IOTUNE if qos_id in known else False

    def test_a_pool_that_resolves_wins(self):
        iotune, unresolved = resolve_qos_disk_iotune(
            {"id": "p", "qos_disk_id": "unlimited"},
            {"qos_disk_id": "limit50MBps"},
            self._lookup({"unlimited", "limit50MBps"}),
        )
        assert iotune == self.IOTUNE
        assert unresolved == []

    def test_a_pool_storing_the_string_null_falls_through_silently(self):
        iotune, unresolved = resolve_qos_disk_iotune(
            {"id": "p", "qos_disk_id": "null"},
            {"qos_disk_id": "limit50MBps"},
            self._lookup({"limit50MBps"}),
        )
        assert iotune == self.IOTUNE
        assert unresolved == []

    def test_a_pool_naming_a_missing_qos_disk_still_honours_the_domain(self):
        iotune, unresolved = resolve_qos_disk_iotune(
            {"id": "p", "qos_disk_id": "gone"},
            {"qos_disk_id": "limit50MBps"},
            self._lookup({"limit50MBps"}),
        )
        assert iotune == self.IOTUNE
        assert unresolved == [("gone", "p")]

    def test_nothing_to_apply_reports_nothing_missing(self):
        assert resolve_qos_disk_iotune({"id": "p"}, {}, self._lookup(set())) == (
            None,
            [],
        )


class TestStartXmlCarriesTheHardwareDevices:
    """The start XML must carry exactly the disks, CD-ROMs and floppies in the
    hardware, whatever the stored base XML carries.

    The stored XML is a base template: a desktop inherits its template's, and the
    hardware can list fewer devices than it holds (an ISO removed from the
    desktop). Trimming the surplus used to wipe every device of that kind, so a
    desktop with two ISOs over a three-CD-ROM base started with none and UEFI
    fell through to network boot.
    """

    # Everything except the device kinds, so only the device reconciliation
    # touches the XML.
    PROTECTED = [
        "memory",
        "vcpus",
        "video",
        "boot_order",
        "disk_cache",
        "qos_disk",
        "cpu",
        "graphics",
        "network",
        "hostdev",
        "shared_folder",
        "seclabel",
        "domain_type",
        "qemu_guest_agent",
    ]
    KINDS = {
        "disk": ("disks", "file", "/isard/groups/d{}.qcow2", "vd", "virtio"),
        "cdrom": ("isos", "path", "/isard/media/iso{}.iso", "sd", "sata"),
        "floppy": ("floppies", "path", "/isard/media/fd{}.img", "fd", "fdc"),
    }

    def _base_xml(self, counts):
        devices = []
        for device, n in counts.items():
            _key, _field, path, prefix, bus = self.KINDS[device]
            for i in range(n):
                devices.append(
                    f'<disk type="file" device="{device}">'
                    '<driver name="qemu" type="raw"/>'
                    f'<source file="{path.format(f"base{i}")}"/>'
                    f'<target dev="{prefix}{"abcdefgh"[i]}" bus="{bus}"/>'
                    "</disk>"
                )
        return (
            '<domain type="kvm"><name>d</name><uuid>u</uuid>'
            "<memory unit='KiB'>1048576</memory><vcpu>1</vcpu>"
            "<os><type arch='x86_64' machine='q35'>hvm</type><boot dev='cdrom'/></os>"
            "<devices><emulator>/usr/bin/qemu-kvm</emulator>"
            + "".join(devices)
            + "<graphics type='spice' autoport='yes'/>"
            "</devices></domain>"
        )

    def _start_xml(self, monkeypatch, base_counts, hw_counts):
        hw = {"memory": 1, "memory_unit": "GiB", "vcpus": 1}
        for device, n in hw_counts.items():
            key, field, path, _prefix, _bus = self.KINDS[device]
            hw[key] = [{field: path.format(i)} for i in range(n)]
        dict_domain = {
            "id": "d",
            "xml": self._base_xml(base_counts),
            "user": "u",
            "group": "g",
            "category": "c",
            "create_dict": {
                "hardware": {},
                "xml_protected_sections": self.PROTECTED,
            },
        }
        monkeypatch.setattr(dxml, "remove_fieds_when_stopped", lambda _id: None)
        monkeypatch.setattr(dxml, "get_domain", lambda _id: dict_domain)
        monkeypatch.setattr(dxml, "lazy_compress_in_place", lambda *a, **k: None)
        monkeypatch.setattr(dxml, "resolve_hardware_from_create_dict", lambda _d: hw)
        result = dxml.recreate_xml_to_start("d")
        assert result, "the start was refused"
        return _parse(result[0])

    def _sources(self, tree, device):
        return [
            d.xpath("source")[0].get("file")
            for d in tree.xpath(f'/domain/devices/disk[@device="{device}"]')
        ]

    @pytest.mark.parametrize("device", ["disk", "cdrom", "floppy"])
    @pytest.mark.parametrize(
        "in_base, in_hw",
        [(3, 2), (2, 1), (3, 1), (1, 1), (2, 2), (1, 3), (0, 2), (2, 0)],
    )
    def test_the_start_xml_has_exactly_the_hardware_devices(
        self, monkeypatch, device, in_base, in_hw
    ):
        _key, _field, path, _prefix, _bus = self.KINDS[device]
        tree = self._start_xml(monkeypatch, {device: in_base}, {device: in_hw})
        assert self._sources(tree, device) == [path.format(i) for i in range(in_hw)]

    def test_trimming_one_kind_leaves_the_others_alone(self, monkeypatch):
        tree = self._start_xml(
            monkeypatch,
            {"disk": 1, "cdrom": 3, "floppy": 1},
            {"disk": 1, "cdrom": 2, "floppy": 1},
        )
        assert self._sources(tree, "disk") == ["/isard/groups/d0.qcow2"]
        assert self._sources(tree, "cdrom") == [
            "/isard/media/iso0.iso",
            "/isard/media/iso1.iso",
        ]
        assert self._sources(tree, "floppy") == ["/isard/media/fd0.img"]

    def test_a_device_that_could_not_be_added_refuses_the_start(self, monkeypatch):
        monkeypatch.setattr(DomainXML, "add_cdrom", lambda self, path_cdrom: None)
        with pytest.raises(AssertionError, match="refused"):
            self._start_xml(monkeypatch, {"cdrom": 1}, {"cdrom": 2})


def test_remove_devices_beyond_keeps_the_first_ones_in_order():
    base = TestStartXmlCarriesTheHardwareDevices()._base_xml({"disk": 1, "cdrom": 3})
    x = DomainXML(base)
    x.remove_devices_beyond('/domain/devices/disk[@device="cdrom"]', 1)
    tree = _parse(x.return_xml())
    cdroms = tree.xpath('//disk[@device="cdrom"]/source/@file')
    assert cdroms == ["/isard/media/isobase0.iso"]
    assert tree.xpath('//disk[@device="disk"]/source/@file') == [
        "/isard/groups/dbase0.qcow2"
    ]


class TestHardwareWithoutAVideo:
    """A create_dict can list no video: rows left behind by older code on vGPU
    desktops whose template carries ``["none"]`` hold ``[]``. Resolving it used
    to raise IndexError and the desktop could never start; the base XML, which
    came from the template, already carries the right video.
    """

    def _create_dict(self, videos):
        return {
            "id": "d",
            "create_dict": {"hardware": {"vcpus": 1, "memory": 1, "videos": videos}},
        }

    def test_no_video_listed_resolves_without_one(self):
        hw = dxml.resolve_hardware_from_create_dict(self._create_dict([]))
        assert "video" not in hw

    def test_a_listed_video_is_still_resolved(self, monkeypatch):
        monkeypatch.setattr(dxml, "create_dict_video_from_id", lambda i: {"id": i})
        hw = dxml.resolve_hardware_from_create_dict(self._create_dict(["qxl32"]))
        assert hw["video"] == {"id": "qxl32"}

    def test_the_start_keeps_the_base_video(self, monkeypatch):
        start = TestStartXmlCarriesTheHardwareDevices()
        base = start._base_xml({}).replace(
            "</devices>", "<video><model type='none'/></video></devices>"
        )
        dict_domain = {
            "id": "d",
            "xml": base,
            "user": "u",
            "group": "g",
            "category": "c",
            "create_dict": {
                "hardware": {"vcpus": 1, "memory": 1, "videos": []},
                "xml_protected_sections": [p for p in start.PROTECTED if p != "video"],
            },
        }
        monkeypatch.setattr(dxml, "remove_fieds_when_stopped", lambda _id: None)
        monkeypatch.setattr(dxml, "get_domain", lambda _id: dict_domain)
        monkeypatch.setattr(dxml, "lazy_compress_in_place", lambda *a, **k: None)
        result = dxml.recreate_xml_to_start("d")
        assert result, "the start was refused"
        tree = _parse(result[0])
        assert tree.xpath("/domain/devices/video/model/@type") == ["none"]


_EMULATOR_XML = (
    '<domain type="qemu">'
    "<name>vm</name>"
    "<memory unit='KiB'>1048576</memory>"
    "<vcpu>2</vcpu>"
    "<devices>{}<disk type='file' device='disk'/></devices>"
    "</domain>"
)


def test_set_domain_type_and_emulator_inserts_missing_emulator():
    x = DomainXML(_EMULATOR_XML.format(""))
    x.set_domain_type_and_emulator()
    tree = _parse(x.return_xml())
    assert tree.xpath("/domain/@type") == ["kvm"]
    devices = tree.xpath("/domain/devices")[0]
    assert devices[0].tag == "emulator"
    assert devices[0].text == "/usr/bin/qemu-kvm"
    assert len(devices.findall("emulator")) == 1


def test_set_domain_type_and_emulator_keeps_existing_emulator():
    xml = _EMULATOR_XML.format("<emulator>/usr/bin/qemu-kvm</emulator>").replace(
        'type="qemu"', 'type="kvm"'
    )
    before = DomainXML(xml).return_xml()
    x = DomainXML(xml)
    x.set_domain_type_and_emulator()
    assert x.return_xml() == before


def test_set_domain_type_and_emulator_rewrites_existing_emulator_path():
    x = DomainXML(
        _EMULATOR_XML.format("<emulator>/usr/bin/qemu-system-x86_64</emulator>")
    )
    x.set_domain_type_and_emulator()
    tree = _parse(x.return_xml())
    assert tree.xpath("/domain/@type") == ["kvm"]
    assert tree.xpath("/domain/devices/emulator/text()") == ["/usr/bin/qemu-kvm"]


def test_recreate_xml_if_start_paused_inserts_missing_emulator():
    tree = _parse(recreate_xml_if_start_paused(_EMULATOR_XML.format("")))
    assert tree.xpath("/domain/@type") == ["kvm"]
    devices = tree.xpath("/domain/devices")[0]
    assert devices[0].tag == "emulator"
    assert devices[0].text == "/usr/bin/qemu-kvm"


# ---- per-domain XML performance options (xml_options) ----------------------


def test_set_disk_driver_cache_override_beats_env(monkeypatch):
    """A per-domain disk_cache override wins over the env default."""
    monkeypatch.setenv("ENGINE_GUESTS_DISK_DRIVER_CACHE", "writeback")
    x = DomainXML(_two_disk_domain_xml())
    x.set_disk_driver_cache(override="none")
    drivers = _parse(x.return_xml()).xpath('//disk[@device="disk"]/driver')
    assert len(drivers) == 2
    assert all(d.get("cache") == "none" for d in drivers)


def test_set_disk_driver_perf_downgrades_native_when_cache_buffered():
    """Native io is downgraded to io_uring under a buffered cache."""
    xml = (
        '<domain type="kvm">'
        "<devices>"
        '<disk type="file" device="disk">'
        '  <driver name="qemu" type="qcow2" cache="writeback"/>'
        '  <source file="/a.qcow2"/>'
        '  <target dev="vda" bus="virtio"/>'
        "</disk>"
        "</devices>"
        "</domain>"
    )
    x = DomainXML(xml)
    x.set_disk_driver_perf(io="native")
    driver = _parse(x.return_xml()).xpath('//disk[@device="disk"]/driver')[0]
    assert driver.get("io") == "io_uring"
    assert driver.get("cache") == "writeback"


def test_set_disk_driver_perf_sets_io_uring_and_discard():
    """With an unbuffered cache, io and discard apply to every data disk."""
    x = DomainXML(_two_disk_domain_xml())
    x.set_disk_driver_perf(io="io_uring", discard="unmap")
    drivers = _parse(x.return_xml()).xpath('//disk[@device="disk"]/driver')
    assert len(drivers) == 2
    assert all(d.get("io") == "io_uring" for d in drivers)
    assert all(d.get("discard") == "unmap" for d in drivers)


def test_set_memballoon_model_sets_and_creates():
    """set_memballoon_model sets an existing <memballoon> or creates one."""
    # existing memballoon
    xml = (
        '<domain type="kvm">'
        "<devices>"
        '<memballoon model="virtio"/>'
        "</devices>"
        "</domain>"
    )
    x = DomainXML(xml)
    x.set_memballoon_model("none")
    mb = _parse(x.return_xml()).xpath("/domain/devices/memballoon")
    assert len(mb) == 1
    assert mb[0].get("model") == "none"

    # no memballoon -> created
    x2 = DomainXML('<domain type="kvm"><devices/></domain>')
    x2.set_memballoon_model("virtio")
    mb2 = _parse(x2.return_xml()).xpath("/domain/devices/memballoon")
    assert len(mb2) == 1
    assert mb2[0].get("model") == "virtio"


def test_set_cpu_migratable_sets_attr():
    """set_cpu_migratable sets @migratable on a host-passthrough <cpu>."""
    xml = '<domain type="kvm"><cpu mode="host-passthrough"/></domain>'
    x = DomainXML(xml)
    x.set_cpu_migratable("off")
    cpu = _parse(x.return_xml()).xpath("/domain/cpu")[0]
    assert cpu.get("migratable") == "off"


@pytest.mark.parametrize("mode", ["host-model", "custom"])
def test_set_cpu_migratable_skips_modes_libvirt_refuses(mode):
    """libvirt refuses @migratable outside host-passthrough and maximum."""
    x = DomainXML(f'<domain type="kvm"><cpu mode="{mode}"/></domain>')
    x.set_cpu_migratable("on")
    assert _parse(x.return_xml()).xpath("/domain/cpu")[0].get("migratable") is None


def test_xml_options_all_default_is_noop():
    """xml_options all at "default" add no attribute."""
    xo = {
        "disk_cache": "default",
        "disk_io": "default",
        "disk_discard": "default",
        "memballoon_model": "default",
        "cpu_mode": "default",
        "cpu_migratable": "default",
    }
    # every key resolves to None
    for key in xo:
        assert dxml._opt(xo, key) is None
    # get_xml_options unwraps create_dict.hardware.xml_options
    assert (
        dxml.get_xml_options({"create_dict": {"hardware": {"xml_options": xo}}}) == xo
    )
    assert dxml.get_xml_options({}) == {}

    x = DomainXML(_two_disk_domain_xml())
    x.set_disk_driver_cache(override=dxml._opt(xo, "disk_cache"))
    x.set_disk_driver_perf(
        io=dxml._opt(xo, "disk_io"), discard=dxml._opt(xo, "disk_discard")
    )
    drivers = _parse(x.return_xml()).xpath('//disk[@device="disk"]/driver')
    for d in drivers:
        assert d.get("cache") is None
        assert d.get("io") is None
        assert d.get("discard") is None


# ---- global guest_perf_defaults precedence (_opt 3rd arg) ------------------


def test_opt_per_domain_beats_global():
    """A per-domain xml_options value wins over the global default."""
    xo = {"disk_cache": "none"}
    assert dxml._opt(xo, "disk_cache", "writeback") == "none"


def test_opt_global_used_when_per_domain_unset():
    """An unset per-domain value falls back to the global default."""
    assert dxml._opt({}, "disk_cache", "writeback") == "writeback"
    assert dxml._opt({"disk_cache": "default"}, "disk_cache", "none") == "none"
    assert dxml._opt({"disk_cache": ""}, "disk_cache", "unmap") == "unmap"
    assert dxml._opt(None, "cpu_mode", "host-passthrough") == "host-passthrough"


def test_opt_both_unset_is_none():
    """Both unset resolve to None, leaving the env or hardcoded default."""
    assert dxml._opt({}, "disk_cache") is None
    assert dxml._opt({}, "disk_cache", "default") is None
    assert dxml._opt({"disk_cache": "default"}, "disk_cache", "default") is None
    assert dxml._opt({"disk_cache": ""}, "disk_cache", "") is None


def test_opt_global_native_io_downgraded_at_apply():
    """A global native io still gets the buffered-cache downgrade."""
    # Resolve as the engine does: no per-domain override, global says native.
    io = dxml._opt({}, "disk_io", "native")
    assert io == "native"
    # A buffered cache is already present (e.g. via global disk_cache=writeback).
    cache = dxml._opt({}, "disk_cache", "writeback")
    x = DomainXML(_two_disk_domain_xml())
    x.set_disk_driver_cache(override=cache)
    x.set_disk_driver_perf(io=io)
    drivers = _parse(x.return_xml()).xpath('//disk[@device="disk"]/driver')
    assert len(drivers) == 2
    assert all(d.get("cache") == "writeback" for d in drivers)
    assert all(d.get("io") == "io_uring" for d in drivers)


def test_opt_env_still_applies_when_global_and_per_domain_unset(monkeypatch):
    """With both unset, the env still sets the cache."""
    monkeypatch.setenv("ENGINE_GUESTS_DISK_DRIVER_CACHE", "writeback")
    x = DomainXML(_two_disk_domain_xml())
    # override resolves to None (both unset) -> env is the fallback.
    x.set_disk_driver_cache(override=dxml._opt({}, "disk_cache"))
    drivers = _parse(x.return_xml()).xpath('//disk[@device="disk"]/driver')
    assert all(d.get("cache") == "writeback" for d in drivers)


# ---- Guest disk discard: unmap by default ----------------------------------


class TestDiskDiscardDefault:
    """Precedence: desktop xml_options > guest_perf_defaults > XML > unmap."""

    PROTECTED = [
        "memory",
        "vcpus",
        "video",
        "boot_order",
        "disks",
        "isos",
        "floppies",
        "qos_disk",
        "cpu",
        "graphics",
        "network",
        "hostdev",
        "shared_folder",
        "seclabel",
        "domain_type",
        "qemu_guest_agent",
    ]

    def _base_xml(self, boot_discard=None):
        extra = f' discard="{boot_discard}"' if boot_discard else ""
        return (
            '<domain type="kvm"><name>d</name><uuid>u</uuid>'
            "<memory unit='KiB'>1048576</memory><vcpu>1</vcpu>"
            "<os><type arch='x86_64' machine='q35'>hvm</type><boot dev='hd'/></os>"
            "<devices><emulator>/usr/bin/qemu-kvm</emulator>"
            '<disk type="file" device="disk">'
            f'<driver name="qemu" type="qcow2"{extra}/>'
            '<source file="/isard/groups/boot.qcow2"/>'
            '<target dev="vda" bus="virtio"/></disk>'
            '<disk type="file" device="disk">'
            '<driver name="qemu" type="qcow2"/>'
            '<source file="/isard/groups/data.qcow2"/>'
            '<target dev="sda" bus="scsi"/></disk>'
            '<disk type="file" device="disk">'
            '<driver name="qemu" type="qcow2"/>'
            '<source file="/isard/groups/sata.qcow2"/>'
            '<target dev="sdb" bus="sata"/></disk>'
            '<disk type="file" device="cdrom">'
            '<driver name="qemu" type="raw"/>'
            '<source file="/isard/media/a.iso"/>'
            '<target dev="sdc" bus="sata"/><readonly/></disk>'
            '<disk type="file" device="floppy">'
            '<driver name="qemu" type="raw"/>'
            '<source file="/isard/media/a.img"/>'
            '<target dev="fda" bus="fdc"/></disk>'
            "<controller type='scsi' model='virtio-scsi'/>"
            "<graphics type='spice' autoport='yes'/>"
            "</devices></domain>"
        )

    def _start(
        self,
        monkeypatch,
        xml_options=None,
        global_defaults=None,
        protected=None,
        boot_discard=None,
    ):
        monkeypatch.delenv("ENGINE_GUESTS_DISK_DRIVER_CACHE", raising=False)
        hardware = {}
        if xml_options is not None:
            hardware["xml_options"] = xml_options
        dict_domain = {
            "id": "d",
            "xml": self._base_xml(boot_discard),
            "user": "u",
            "group": "g",
            "category": "c",
            "create_dict": {
                "hardware": hardware,
                "xml_protected_sections": (
                    self.PROTECTED if protected is None else protected
                ),
            },
        }
        monkeypatch.setattr(dxml, "remove_fieds_when_stopped", lambda _id: None)
        monkeypatch.setattr(dxml, "get_domain", lambda _id: dict_domain)
        monkeypatch.setattr(dxml, "lazy_compress_in_place", lambda *a, **k: None)
        monkeypatch.setattr(
            dxml,
            "resolve_hardware_from_create_dict",
            lambda _d: {"memory": 1, "memory_unit": "GiB", "vcpus": 1},
        )
        monkeypatch.setattr(
            dxml, "get_config_branch", lambda _branch: dict(global_defaults or {})
        )
        result = dxml.recreate_xml_to_start("d")
        assert result, "the start was refused"
        return _parse(result[0])

    def _disk_discards(self, tree):
        return [
            d.get("discard")
            for d in tree.xpath('/domain/devices/disk[@device="disk"]/driver')
        ]

    def _media_discards(self, tree):
        return [
            d.get("discard")
            for d in tree.xpath(
                '/domain/devices/disk[@device="cdrom" or @device="floppy"]/driver'
            )
        ]

    def test_by_default_every_disk_gets_unmap(self, monkeypatch):
        tree = self._start(monkeypatch)
        assert self._disk_discards(tree) == ["unmap", "unmap", "unmap"]

    def test_the_default_does_not_touch_isos_or_floppies(self, monkeypatch):
        tree = self._start(monkeypatch)
        assert self._media_discards(tree) == [None, None]

    @pytest.mark.parametrize(
        "xml_options, global_defaults, expected",
        [
            ({}, {}, "unmap"),
            ({"disk_discard": "default"}, {"disk_discard": "default"}, "unmap"),
            ({"disk_discard": "ignore"}, {}, "ignore"),
            ({}, {"disk_discard": "ignore"}, "ignore"),
            ({"disk_discard": "default"}, {"disk_discard": "ignore"}, "ignore"),
            ({"disk_discard": "unmap"}, {"disk_discard": "ignore"}, "unmap"),
            ({"disk_discard": "ignore"}, {"disk_discard": "unmap"}, "ignore"),
            ({}, {"disk_discard": "unmap"}, "unmap"),
            ({"disk_discard": "unmap"}, {}, "unmap"),
        ],
    )
    def test_desktop_then_install_then_default(
        self, monkeypatch, xml_options, global_defaults, expected
    ):
        tree = self._start(
            monkeypatch, xml_options=xml_options, global_defaults=global_defaults
        )
        assert self._disk_discards(tree) == [expected] * 3
        assert self._media_discards(tree) == [None, None]

    @pytest.mark.parametrize("written", ["ignore", "unmap"])
    def test_the_default_respects_a_discard_already_written_in_the_xml(
        self, monkeypatch, written
    ):
        tree = self._start(monkeypatch, boot_discard=written)
        assert self._disk_discards(tree) == [written, "unmap", "unmap"]

    @pytest.mark.parametrize(
        "xml_options, global_defaults",
        [({"disk_discard": "unmap"}, {}), ({}, {"disk_discard": "unmap"})],
    )
    def test_an_explicit_value_overrides_a_discard_written_in_the_xml(
        self, monkeypatch, xml_options, global_defaults
    ):
        tree = self._start(
            monkeypatch,
            xml_options=xml_options,
            global_defaults=global_defaults,
            boot_discard="ignore",
        )
        assert self._disk_discards(tree) == ["unmap"] * 3

    def test_protected_disk_cache_section_is_not_touched(self, monkeypatch):
        tree = self._start(monkeypatch, protected=self.PROTECTED + ["disk_cache"])
        assert self._disk_discards(tree) == [None, None, None]

    def test_raw_mode_is_not_touched(self, monkeypatch):
        monkeypatch.setattr(dxml, "recreate_xml_interfaces", lambda *a, **k: None)
        tree = self._start(monkeypatch, protected=["raw"])
        assert self._disk_discards(tree) == [None, None, None]


class TestCpuModePrecedence:
    """Desktop cpu_mode > virtualization_nested > install cpu_mode > hypervisor."""

    def _start(
        self,
        monkeypatch,
        nested=False,
        xml_options=None,
        global_defaults=None,
        host=False,
        protected_cpu=False,
        not_change_cpu_section=False,
    ):
        base = TestDiskDiscardDefault()
        protected = [p for p in base.PROTECTED if p != "cpu"] + ["disk_cache"]
        if protected_cpu:
            protected.append("cpu")
        hardware = {"virtualization_nested": nested}
        if xml_options is not None:
            hardware["xml_options"] = xml_options
        if not_change_cpu_section:
            hardware["not_change_cpu_section"] = True
        xml = base._base_xml().replace(
            "<devices>", "<cpu mode='custom'><model>qemu64</model></cpu><devices>", 1
        )
        dict_domain = {
            "id": "d",
            "xml": xml,
            "user": "u",
            "group": "g",
            "category": "c",
            "create_dict": {"hardware": hardware, "xml_protected_sections": protected},
        }
        monkeypatch.setattr(dxml, "remove_fieds_when_stopped", lambda _id: None)
        monkeypatch.setattr(dxml, "get_domain", lambda _id: dict_domain)
        monkeypatch.setattr(dxml, "lazy_compress_in_place", lambda *a, **k: None)
        monkeypatch.setattr(
            dxml,
            "resolve_hardware_from_create_dict",
            lambda _d: {"memory": 1, "memory_unit": "GiB", "vcpus": 1},
        )
        monkeypatch.setattr(
            dxml, "get_config_branch", lambda _b: dict(global_defaults or {})
        )
        result = dxml.recreate_xml_to_start("d", cpu_host_model=host)
        assert result, "the start was refused"
        cpus = _parse(result[0]).xpath("/domain/cpu")
        assert len(cpus) == 1
        return cpus[0]

    @pytest.mark.parametrize(
        "kwargs, expected",
        [
            (dict(nested=True), "host-passthrough"),
            (
                dict(nested=True, global_defaults={"cpu_mode": "host-model"}),
                "host-passthrough",
            ),
            (
                dict(nested=True, xml_options={"cpu_mode": "host-model"}),
                "host-model",
            ),
            (dict(nested=True, host="host-model"), "host-passthrough"),
            (
                dict(global_defaults={"cpu_mode": "host-passthrough"}),
                "host-passthrough",
            ),
            (dict(), "host-model"),
            (dict(host="host-passthrough"), "host-passthrough"),
            (
                dict(
                    global_defaults={"cpu_mode": "host-model"}, host="host-passthrough"
                ),
                "host-model",
            ),
            (
                dict(
                    xml_options={"cpu_mode": "host-passthrough"},
                    global_defaults={"cpu_mode": "host-model"},
                ),
                "host-passthrough",
            ),
            (
                dict(
                    nested=True,
                    xml_options={"cpu_mode": "default"},
                    global_defaults={"cpu_mode": "host-model"},
                ),
                "host-passthrough",
            ),
            (
                dict(
                    nested=True,
                    xml_options={"cpu_mode": "host-model"},
                    global_defaults={"cpu_mode": "host-passthrough"},
                    host="host-passthrough",
                ),
                "host-model",
            ),
        ],
    )
    def test_cpu_mode_order(self, monkeypatch, kwargs, expected):
        assert self._start(monkeypatch, **kwargs).get("mode") == expected

    @pytest.mark.parametrize(
        "kwargs",
        [
            dict(protected_cpu=True),
            dict(not_change_cpu_section=True),
        ],
    )
    def test_cpu_section_left_alone(self, monkeypatch, kwargs):
        cpu = self._start(
            monkeypatch,
            nested=True,
            global_defaults={"cpu_mode": "host-model", "cpu_migratable": "on"},
            **kwargs,
        )
        assert cpu.get("mode") == "custom"
        assert cpu.get("migratable") is None

    @pytest.mark.parametrize(
        "kwargs, expected",
        [
            (dict(nested=True, global_defaults={"cpu_migratable": "on"}), "on"),
            (
                dict(
                    global_defaults={"cpu_mode": "host-passthrough"},
                    xml_options={"cpu_migratable": "off"},
                ),
                "off",
            ),
            (dict(global_defaults={"cpu_migratable": "on"}), None),
            (
                dict(
                    nested=True,
                    xml_options={"cpu_mode": "host-model", "cpu_migratable": "on"},
                ),
                None,
            ),
            (
                dict(
                    global_defaults={"cpu_mode": "host-model", "cpu_migratable": "off"}
                ),
                None,
            ),
            (
                dict(
                    nested=True,
                    global_defaults={"cpu_mode": "host-model", "cpu_migratable": "on"},
                ),
                "on",
            ),
        ],
    )
    def test_migratable_only_on_host_passthrough(self, monkeypatch, kwargs, expected):
        assert self._start(monkeypatch, **kwargs).get("migratable") == expected
