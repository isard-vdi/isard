# Copyright 2017 the Isard-vdi project authors:
#      Alberto Larraz Dalmases
#      Josep Maria Viñolas Auquer
# License: AGPLv3

# Manage domain's xml

# coding=utf-8

# TODO: INFO TO DEVELOPER revisar si hacen falta todas estas librerías para este módulo

import os
import random
import re
import string
import traceback
import uuid
from collections import OrderedDict
from copy import deepcopy
from io import StringIO
from pprint import pprint

import xmltodict
from cachetools import cached
from isardvdi_common.helpers.synchronized_cache import SynchronizedTTLCache
from isardvdi_common.helpers.xml_compression import (
    decompress_xml,
    lazy_compress_in_place,
)
from lxml import etree
from schema import And, Optional, Schema, Use
from yattag import indent

from engine.services.db import (
    get_and_update_personal_vlan_id_from_domain_id,
    get_cluster_guest_mtu,
    get_dict_from_item_in_table,
    get_domain,
    get_graphics_types,
    get_interface,
    get_qos_disk_iotune,
    remove_fieds_when_stopped,
    rethink_conn,
    update_domain_status,
    update_domain_viewer_passwd,
    update_table_field,
)
from engine.services.db.config import get_config_branch
from engine.services.db.downloads import get_media
from engine.services.db.storage_pool import (
    get_category_storage_pool,
    get_path_storage_pool,
)
from engine.services.lib.functions import pop_key_if_zero, randomMAC
from engine.services.lib.storage import _get_filename
from engine.services.log import *
from engine.services.log import log, logs

DEFAULT_SPICE_VIDEO_COMPRESSION = "auto_glz"

CPU_MODEL_FALLBACK = "qemu64"

DEFAULT_BALLOON = 1

BUS_TYPES = ["sata", "ide", "virtio"]

BUS_LETTER = {"ide": "h", "sata": "s", "virtio": "v"}

# TTL caches for interface and QoS lookups during batch domain creation
# These avoid repeated DB queries for the same interface/QoS definitions
_interface_cache = SynchronizedTTLCache(maxsize=200, ttl=30)
_qos_net_cache = SynchronizedTTLCache(maxsize=100, ttl=30)
_videos_cache = SynchronizedTTLCache(maxsize=10, ttl=30)
_storage_cache = SynchronizedTTLCache(maxsize=200, ttl=30)


@cached(cache=_interface_cache)
def get_interface_cached(interface_id):
    """Get interface with TTL caching for batch operations."""
    return get_interface(interface_id)


@cached(cache=_qos_net_cache)
def get_qos_net_cached(qos_id):
    """Get QoS network config with TTL caching for batch operations."""
    return get_dict_from_item_in_table("qos_net", qos_id)


@cached(cache=_videos_cache)
def get_video_cached(video_id):
    """Get video config with TTL caching."""
    return get_dict_from_item_in_table("videos", video_id)


@cached(cache=_storage_cache)
def get_storage_cached(storage_id):
    """Get storage with TTL caching for batch operations."""
    return get_dict_from_item_in_table("storage", storage_id)


_guest_mtu_cache = SynchronizedTTLCache(maxsize=1, ttl=30)


@cached(cache=_guest_mtu_cache)
def get_cluster_guest_mtu_cached():
    """Tenant-overlay guest-MTU ceiling (cluster-wide, TTL-cached).

    ``None`` => the guest interface XML is emitted unchanged (no ``<mtu>``),
    preserving the previous DHCP-option-26-only behaviour with zero
    regression on older/mixed-version or freshly-installed clusters.
    """
    try:
        return get_cluster_guest_mtu()
    except Exception:
        return None


XML_SNIPPET_NETWORK = """
    <interface type="network">
      <source network="default"/>
      <mac address="xx:xx:xx:xx:xx:xx"/>
      <model type="virtio"/>
    </interface>
"""

XML_SNIPPET_BRIDGE = """
    <interface type='bridge'>
      <source bridge='n2m-bridge'/>
      <mac address='52:54:00:eb:b1:aa'/>
      <model type='virtio'/>
    </interface>
"""

XML_SNIPPET_OVS = """
    <interface type='bridge'>
      <source bridge='{ovs_br_name}'/>
      <mac address='52:54:00:eb:b1:aa'/>
      <virtualport type='openvswitch'></virtualport>
      <vlan>
        <tag id='{vlan_id}'/>
      </vlan>
      <model type="virtio"/>
    </interface>
"""

# Ethernet interface: libvirt only creates tap device, OVS port managed by ovs-worker
# Used for both admin interfaces (VLAN) and user_networks (OpenFlow metadata isolation)
XML_SNIPPET_ETHERNET = """
    <interface type='ethernet'>
      <mac address='52:54:00:eb:b1:aa'/>
      <model type='virtio'/>
      <driver name='vhost'/>
    </interface>
"""

XML_SNIPPET_CDROM = """
    <disk type="file" device="cdrom">
      <driver name="qemu" type="raw"/>
      <source file="{path_cdrom}"/>
      <target dev="sd{suffix_descriptor}" bus="sata"/>
      <readonly/>
    </disk>
"""

XML_SNIPPET_FLOPPY = """
    <disk type="file" device="floppy">
      <source file="{path_floppy}"/>
      <target dev="fda" bus="fdc"/>
    </disk>
"""

XML_SNIPPET_DISK_VIRTIO = """
    <disk type="file" device="disk">
      <driver name="qemu" type="qcow2"/>
      <source file="/path/to/disk.qcow"/>
      <target dev="vd{}" bus="virtio"/>
    </disk>
"""

XML_SNIPPET_DISK_CUSTOM = """
    <disk type="file" device="disk">
      <driver name="qemu" type="{type_disk}"/>
      <source file="{path_disk}"/>
      <target dev="{preffix_descriptor}d{suffix_descriptor}" bus="{bus}"/>
    </disk>
"""

XML_SNIPPET_METADATA = """
  <metadata>
    <isard:isard xmlns:isard="http://isardvdi.com">
      <isard:who user_id="{user_id}" group_id="{group_id}" category_id="{category_id}"/>
      <isard:parent parent_id="{parent_id}"/>
    </isard:isard>
  </metadata>

"""

XML_SNIPPET_QEMU_GUEST_AGENT = """
    <channel type='unix'>
      <source mode='bind' />
      <target type='virtio' name='org.qemu.guest_agent.0'/>
    </channel>
"""

# Buffered caches (no O_DIRECT) are incompatible with disk_io="native".
XML_OPTIONS_BUFFERED_CACHE = {"writethrough", "writeback", "unsafe"}


def get_xml_options(dict_domain):
    """Per-domain xml_options from create_dict.hardware, or {} when absent."""
    return ((dict_domain.get("create_dict") or {}).get("hardware") or {}).get(
        "xml_options"
    ) or {}


DISK_DISCARD_DEFAULT = "unmap"


def _opt(xo, key, global_default=None):
    """Resolve one option: per-domain value, else global_default, else None."""
    value = (xo or {}).get(key)
    if value not in (None, "", "default"):
        return value
    if global_default not in (None, "", "default"):
        return global_default
    return None


CPU_MODEL_NAMES = [
    "486",
    "pentium",
    "pentium2",
    "pentium3",
    "pentiumpro",
    "coreduo",
    "n270",
    "core2duo",
    "qemu32",
    "kvm32",
    "cpu64-rhel5",
    "cpu64-rhel6",
    "kvm64",
    "qemu64",
    "Conroe",
    "Penryn",
    "Nehalem",
    "Nehalem-IBRS",
    "Westmere",
    "Westmere-IBRS",
    "SandyBridge",
    "SandyBridge-IBRS",
    "IvyBridge",
    "IvyBridge-IBRS",
    "Haswell-noTSX",
    "Haswell-noTSX-IBRS",
    "Haswell",
    "Haswell-IBRS",
    "Broadwell-noTSX",
    "Broadwell-noTSX-IBRS",
    "Broadwell",
    "Broadwell-IBRS",
    "Skylake-Client",
    "Skylake-Client-IBRS",
    "Skylake-Server",
    "Skylake-Server-IBRS",
    "athlon",
    "phenom",
    "Opteron_G1",
    "Opteron_G2",
    "Opteron_G3",
    "Opteron_G4",
    "Opteron_G5",
    "EPYC",
    "EPYC-IBPB",
]

BANDWIDTH_SCHEMA = Schema(
    {
        Optional("inbound"): {
            Optional("@average"): And(Use(int)),
            Optional("@peak"): And(Use(int)),
            Optional("@floor"): And(Use(int)),
            Optional("@burst"): And(Use(int)),
        },
        Optional("outbound"): {
            Optional("@average"): And(Use(int)),
            Optional("@peak"): And(Use(int)),
            Optional("@burst"): And(Use(int)),
        },
    }
)

IOTUNE_SCHEMA = Schema(
    {
        # Optional("total_bytes_sec"): And(Use(int)),
        Optional("read_bytes_sec"): And(Use(int)),
        Optional("write_bytes_sec"): And(Use(int)),
        # Optional("total_iops_sec"): And(Use(int)),
        Optional("read_iops_sec"): And(Use(int)),
        Optional("write_iops_sec"): And(Use(int)),
        # Optional("total_bytes_sec_max"): And(Use(int)),
        Optional("read_bytes_sec_max"): And(Use(int)),
        Optional("write_bytes_sec_max"): And(Use(int)),
        # Optional("total_iops_sec_max"): And(Use(int)),
        Optional("read_iops_sec_max"): And(Use(int)),
        Optional("write_iops_sec_max"): And(Use(int)),
        Optional("size_iops_sec"): And(Use(int)),
        # Optional("total_bytes_sec_max_length"): And(Use(int)),
        Optional("read_bytes_sec_max_length"): And(Use(int)),
        Optional("write_bytes_sec_max"): And(Use(int)),
        # Optional("total_iops_sec_max_length"): And(Use(int)),
        Optional("read_iops_sec_max_length"): And(Use(int)),
        Optional("write_iops_sec_max"): And(Use(int)),
    }
)

index_to_char_suffix_disks = "a,b,c,d,e,f,g,h,i,j,k,l,m,n".split(",")


# Per-interface "lab options". Each flag, when True, relaxes one OVS port
# protection in the hypervisor (see docker/hypervisor/src/isardvdi_hypervisor/ovs_worker.py).
# Maps the lab_opts key (API/DB name) -> the <isard:mapping> attribute name.
LAB_OPT_ATTRS = {
    "mac_spoofing": "lab_mac_spoofing",
    "stp_bpdu": "lab_stp_bpdu",
    "broadcast_unlimited": "lab_bcast_unlimited",
    "multicast_unlimited": "lab_mcast_unlimited",
}


def normalize_lab_opts(lab_opts):
    """Strict bool coercion at the boundary: only an actual Python ``True``
    enables a relaxation flag. Defends against stringly-typed DB values ("false"
    is truthy in Python) and missing keys from non-API writers (populate.py,
    upgrade.py, direct rdb writes). The opt-in unicast meter keys are omitted
    when absent so a legacy row stays unmetered."""
    src = lab_opts if isinstance(lab_opts, dict) else {}
    out = {key: src.get(key) is True for key in LAB_OPT_ATTRS}
    if "unicast_limit" in src:
        out["unicast_limit"] = src.get("unicast_limit") is True
    if isinstance(src.get("unicast_rate"), int) and src["unicast_rate"] > 0:
        out["unicast_rate"] = src["unicast_rate"]
    if isinstance(src.get("unicast_burst"), int) and src["unicast_burst"] > 0:
        out["unicast_burst"] = src["unicast_burst"]
    return out


def set_domain_type_and_emulator(tree, type="kvm", emulator="/usr/bin/qemu-kvm"):
    # the hypervisor's qemu-kvm wrapper sets the qemu environment; libvirt's default emulator skips it
    try:
        domain = tree.xpath("/domain")[0]
        domain.attrib.pop("type", None)
        domain.set("type", type)
        found = tree.xpath("/domain/devices/emulator")
        if found:
            found[0].text = emulator
        else:
            element = etree.Element("emulator")
            element.text = emulator
            tree.xpath("/domain/devices")[0].insert(0, element)
    except Exception as e:
        log.error("Exception when setting domain type and emulator: {}".format(e))


class DomainXML(object):
    def __init__(self, xml, id_domain=None):
        # self.tree = etree.parse(StringIO(xml))

        parser = etree.XMLParser(remove_blank_text=True)
        try:
            self.tree = etree.parse(StringIO(xml), parser)
            self.parser = True
        except Exception as e:
            logs.exception_id.debug("0022")
            log.error("Exception when parse xml: {}".format(e))
            log.error("xml that fail: \n{}".format(xml))
            log.error("Traceback: {}".format(traceback.format_exc()))
            self.parser = False
            raise ValueError("Failed to parse XML")

        if id_domain:
            self.set_name(id_domain)
        self.vm_dict = self.dict_from_xml(xml_tree=self.tree, domain_id=id_domain)

        self.index_disks = {}
        self.index_disks["virtio"] = 0
        self.index_disks["ide"] = 0
        self.index_disks["sata"] = 0
        self.d_graphics_types = None

        # Collect mac→network mappings for ovs-worker
        # These are added to metadata via add_mac2network_metadata()
        self.mac2network_mappings = []

    # def update_xml(self,**kwargs):
    #     if kwargs.__contains__('vcpus'):
    #         log.debug(1.)

    def new_domain_uuid(self):
        "Create new uuid from random function uuid.uuid4()"
        new_uuid = str(uuid.uuid4())
        self.tree.xpath("/domain/uuid")[0].text = new_uuid
        return new_uuid

    def new_random_mac(self):
        new_mac = randomMAC()
        self.reset_mac_address(mac=new_mac)
        return new_mac

    def reset_mac_address(self, dev_index=0, mac=None):
        """delete the mac address from xml. In the next boot libvirt create a random mac
        If you want to fix mac address mac parameter is optional.
        If there are more than one network device, the dev_index indicates the network device position
        in the xml definition. dev_index = 0 is the first network interface defined in xml.
        """

        if mac is None:
            mac = randomMAC()

        self.tree.xpath("/domain/devices/interface")[dev_index].xpath("mac")[0].set(
            "address", mac
        )

    def dict_from_xml(self, xml_tree=False, domain_id=None):
        ## TODO INFO TO DEVELOPER: hay que montar excepciones porque si no el xml peta
        ## cuando no existe un atributo
        vm_dict = {}
        if xml_tree is False:
            xml_tree = self.tree

        if xml_tree.xpath("/domain/devices/graphics"):
            element_graphics = xml_tree.xpath("/domain/devices/graphics")[0]

            if "type" in self.tree.xpath("/domain/devices/graphics")[0].keys():
                type = self.tree.xpath("/domain/devices/graphics")[0].get("type")
            else:
                type = None

            if "defaultMode" in self.tree.xpath("/domain/devices/graphics")[0].keys():
                defaultMode = self.tree.xpath("/domain/devices/graphics")[0].get(
                    "defaultMode"
                )
            else:
                defaultMode = None

            vm_dict["graphics"] = {}
            vm_dict["graphics"]["type"] = type
            vm_dict["graphics"]["defaultMode"] = defaultMode

        # if 'passwd' in self.tree.xpath('/domain/devices/graphics')[0].keys():
        #     if 'viewer' not in vm_dict.keys():
        #         vm_dict['viewer'] = {}
        #     vm_dict['viewer']['passwd'] = self.tree.xpath('/domain/devices/graphics')[0].get('passwd')

        if xml_tree.xpath("/domain/name"):
            vm_dict["name"] = (
                xml_tree.xpath("/domain/name")[0].text if not domain_id else domain_id
            )

        if xml_tree.xpath("/domain/uuid"):
            vm_dict["uuid"] = xml_tree.xpath("/domain/uuid")[0].text

        if xml_tree.xpath("/domain/os/type"):
            if xml_tree.xpath("/domain/os/type")[0].get("machine"):
                vm_dict["machine"] = xml_tree.xpath("/domain/os/type")[0].get("machine")

        if xml_tree.xpath("/domain/memory"):
            vm_dict["memory"] = int(xml_tree.xpath("/domain/memory")[0].text)
            vm_dict["memory_unit"] = (
                xml_tree.xpath("/domain/memory")[0].get("unit")
                if xml_tree.xpath("/domain/memory")[0].get("unit") is None
                else "KiB"
            )

        if xml_tree.xpath("/domain/currentMemory"):
            vm_dict["currentMemory"] = int(
                xml_tree.xpath("/domain/currentMemory")[0].text
            )
            vm_dict["currentMemory_unit"] = (
                xml_tree.xpath("/domain/currentMemory")[0].get("unit")
                if xml_tree.xpath("/domain/currentMemory")[0].get("unit") is None
                else "KiB"
            )

        if xml_tree.xpath("/domain/maxMemory"):
            vm_dict["maxMemory"] = xml_tree.xpath("/domain/maxMemory")[0].text
            vm_dict["maxMemory_unit"] = (
                xml_tree.xpath("/domain/maxMemory")[0].get("unit")
                if xml_tree.xpath("/domain/maxMemory")[0].get("unit") is None
                else "KiB"
            )

        if xml_tree.xpath("/domain/vcpu"):
            vm_dict["vcpus"] = int(xml_tree.xpath("/domain/vcpu")[0].text)

        if xml_tree.xpath("/domain/devices/video/model"):
            vm_dict["video"] = {}
            for key in ("type", "ram", "vram", "vgamem", "heads"):
                if key in xml_tree.xpath("/domain/devices/video/model")[0].keys():
                    vm_dict["video"][key] = xml_tree.xpath(
                        "/domain/devices/video/model"
                    )[0].get(key)

        if xml_tree.xpath('/domain/devices/disk[@device="disk"]'):
            vm_dict["disks"] = list()
            for tree in xml_tree.xpath('/domain/devices/disk[@device="disk"]'):
                list_dict = {}
                # A disk may legitimately lack <source> before start: the engine
                # injects it from create_dict.hardware.disks (storage_id) at start
                # time. Guard every child lookup so this info pass never crashes
                # (matches the floppy/cdrom blocks below).
                if len(tree.xpath("driver")) != 0:
                    list_dict["type"] = tree.xpath("driver")[0].get("type")
                if len(tree.xpath("source")) != 0:
                    list_dict["file"] = tree.xpath("source")[0].get("file")
                if len(tree.xpath("target")) != 0:
                    list_dict["dev"] = tree.xpath("target")[0].get("dev")
                    list_dict["bus"] = tree.xpath("target")[0].get("bus")
                vm_dict["disks"].append(list_dict)

        if xml_tree.xpath('/domain/devices/disk[@device="floppy"]'):
            vm_dict["floppies"] = list()
            for tree in xml_tree.xpath('/domain/devices/disk[@device="floppy"]'):
                list_dict = {}
                # list_dict['type'] = tree.xpath('driver')[0].get('type')
                if len(tree.xpath("source")) != 0:
                    list_dict["file"] = tree.xpath("source")[0].get("file")
                list_dict["dev"] = tree.xpath("target")[0].get("dev")
                # list_dict['bus'] = tree.xpath('target')[0].get('bus')
                vm_dict["floppies"].append(list_dict)

        if xml_tree.xpath('/domain/devices/disk[@device="cdrom"]'):
            vm_dict["cdroms"] = list()
            for tree in xml_tree.xpath('/domain/devices/disk[@device="cdrom"]'):
                list_dict = {}
                # list_dict['type'] = tree.xpath('driver')[0].get('type')
                if len(tree.xpath("source")) != 0:
                    list_dict["file"] = tree.xpath("source")[0].get("file")
                list_dict["dev"] = tree.xpath("target")[0].get("dev")
                # list_dict['bus'] = tree.xpath('target')[0].get('bus')
                vm_dict["cdroms"].append(list_dict)

        if xml_tree.xpath("/domain/devices/interface"):
            vm_dict["interfaces"] = list()
            for tree in xml_tree.xpath("/domain/devices/interface"):
                list_dict = {}

                list_dict["type"] = tree.get("type")

                if tree.xpath("mac"):
                    list_dict["mac"] = tree.xpath("mac")[0].get("address")

                if list_dict["type"] == "network" and tree.xpath("source"):
                    # list_dict['id'] = tree.xpath('source')[0].get('network')
                    list_dict["net"] = tree.xpath("source")[0].get("network")

                if list_dict["type"] == "bridge" and tree.xpath("source"):
                    # list_dict['id'] = tree.xpath('source')[0].get('bridge')
                    list_dict["net"] = tree.xpath("source")[0].get("bridge")

                if tree.xpath("model"):
                    list_dict["model"] = tree.xpath("model")[0].get("type")

                if tree.xpath("bandwidth"):
                    bandwith_tree = tree.xpath("bandwidth")[0]
                    bandwidth_xml = etree.tostring(bandwith_tree, encoding="unicode")
                    list_dict["qos"] = xmltodict.parse(bandwidth_xml)["bandwidth"]
                else:
                    list_dict["qos"] = False

                vm_dict["interfaces"].append(list_dict)

        # Absolute XPath — query the full document, not the last interface
        # from the loop above. Using `tree` here raised UnboundLocalError
        # whenever the domain had no <interface> elements (also disk/floppy/
        # cdrom — `tree` is bound only as the loop variable of any of those).
        vm_dict["boot_order"] = [
            x.get("dev") for x in xml_tree.xpath("/domain/os/boot[@dev]")
        ]
        vm_dict["boot_menu_enable"] = [
            x.get("dev") for x in xml_tree.xpath("/domain/os/bootmenu[@enable]")
        ]

        ## OJO!!!!!!!!!!!!!!

        # EN SPICE SIEMPRE TIENE QUE ESTAR autoport='yes' listen='0.0.0.0'

        # CUANDO ESTÁ CORRIENDO APARECE EL PUERTO, PASSWORD
        # GENERAR EL PASSWORD ALEATORIAMENTE Y PASÁRSELO
        # Y OJO PORQUE HAY QUE CAMBIARLO A TLS Y GENERAR TICKETS
        # ESTÁ EN IMAGINARI
        self.vm_dict = vm_dict

        return vm_dict

    def set_description(self, description):
        if self.tree.xpath("/domain/description"):
            self.tree.xpath("/domain/description")[0].text = description

        else:
            element = etree.parse(
                StringIO("<description>{}</description>".format(description))
            ).getroot()

            if self.tree.xpath("/domain/title"):
                self.tree.xpath("/domain/title")[0].addnext(element)
            else:
                if self.tree.xpath("/domain/name"):
                    self.tree.xpath("/domain/name")[0].addnext(element)

    def set_title(self, title):
        if self.tree.xpath("/domain/title"):
            self.tree.xpath("/domain/title")[0].text = title

        else:
            element = etree.parse(StringIO("<title>{}</title>".format(title))).getroot()

            if self.tree.xpath("/domain/name"):
                self.tree.xpath("/domain/name")[0].addnext(element)

    def set_memory(self, memory, unit="KiB", current=-1, max=-1):
        # Validate memory to prevent hypervisor hangs
        # Convert to bytes for consistent validation (minimum 64MB = 67108864 bytes)
        unit_multipliers = {
            "b": 1,
            "bytes": 1,
            "KB": 1000,
            "K": 1024,
            "KiB": 1024,
            "MB": 1000000,
            "M": 1048576,
            "MiB": 1048576,
            "GB": 1000000000,
            "G": 1073741824,
            "GiB": 1073741824,
            "TB": 1000000000000,
            "T": 1099511627776,
            "TiB": 1099511627776,
        }
        multiplier = unit_multipliers.get(unit, 1024)  # Default to KiB if unknown
        memory_bytes = memory * multiplier
        min_memory_bytes = 26214400  # 25 MiB

        if not isinstance(memory, (int, float)) or memory_bytes < min_memory_bytes:
            raise ValueError(
                f"Invalid memory value: {memory} {unit} ({memory_bytes} bytes). "
                f"Must be >= 64MB (67108864 bytes)."
            )

        if self.tree.xpath("/domain/memory"):
            self.tree.xpath("/domain/memory")[0].set("unit", unit)
            self.tree.xpath("/domain/memory")[0].text = str(memory)
        else:
            element = etree.parse(
                StringIO("<memory unit='{}'>{}</memory>".format(unit, memory))
            ).getroot()
            self.tree.xpath("/domain/name")[0].addnext(element)

        if current <= 0:
            current_size = memory
        else:
            current_size = current

        if self.tree.xpath("/domain/currentMemory"):
            self.tree.xpath("/domain/currentMemory")[0].set("unit", unit)
            self.tree.xpath("/domain/currentMemory")[0].text = str(current_size)
        else:
            element = etree.parse(
                StringIO(
                    "<currentMemory unit='{}'>{}</currentMemory>".format(
                        unit, current_size
                    )
                )
            ).getroot()
            self.tree.xpath("/domain/memory")[0].addnext(element)

        if max > 0:
            if self.tree.xpath("/domain/maxMemory"):
                self.tree.xpath("/domain/maxMemory")[0].set("unit", unit)
                self.tree.xpath("/domain/maxMemory")[0].text = str(max)
            else:
                element = etree.parse(
                    StringIO("<maxMemory unit='{}'>{}</maxMemory>".format(unit, max))
                ).getroot()
                # maxMemory precedes memory in the libvirt schema; anchor on
                # /domain/memory (always present here — created above) rather
                # than the absent /domain/maxMemory (which would IndexError).
                self.tree.xpath("/domain/memory")[0].addprevious(element)

        else:
            if self.tree.xpath("/domain/maxMemory"):
                self.remove_branch("/domain/maxMemory")

    def set_vcpu(self, vcpus, placement="static"):
        # Validate vcpus to prevent hypervisor hangs
        if not isinstance(vcpus, int) or vcpus < 1:
            raise ValueError(f"Invalid vcpus value: {vcpus}. Must be integer >= 1.")

        # example from libvirt.org  <vcpu placement='static' cpuset="1-4,^3,6" current="1">2</vcpu>
        if self.tree.xpath("/domain/vcpu"):
            # self.tree.xpath('/domain/vcpu')[0].attrib.pop('placement')
            self.tree.xpath("/domain/vcpu")[0].set("placement", placement)
            self.tree.xpath("/domain/vcpu")[0].text = str(vcpus)
        else:
            element = etree.parse(
                StringIO("<vcpu placement='{}'>{}</vcpu>".format(placement, vcpus))
            ).getroot()
            self.tree.xpath("/domain/name")[0].addnext(element)

        # with machine=pc-q35 we need to parse vcpus in cpu entry
        if self.tree.xpath("/domain/cpu"):
            element = etree.parse(
                StringIO(
                    f"<topology sockets='1' dies='1' cores='{vcpus}' threads='1'/>"
                )
            ).getroot()
            cpu_xpath = self.tree.xpath("/domain/cpu")[0]
            for tag_topology in cpu_xpath.xpath("topology"):
                cpu_xpath.remove(tag_topology)
            cpu_xpath.append(element)

    def add_to_domain(
        self,
        xpath_same,
        element_tree,
        xpath_next="",
        xpath_previous="",
        xpath_parent="/domain",
        merge=False,
    ):
        if self.tree.xpath(xpath_parent):
            if self.tree.xpath(xpath_same):
                if merge:
                    for child in list(element_tree):
                        self.tree.xpath(xpath_same)[0].append(child)

                else:
                    self.tree.xpath(xpath_same)[-1].addnext(element_tree)

            elif xpath_next and self.tree.xpath(xpath_next):
                self.tree.xpath(xpath_next)[0].addprevious(element_tree)

            elif xpath_previous and self.tree.xpath(xpath_previous):
                self.tree.xpath(xpath_previous)[-1].addnext(element_tree)

            else:
                self.tree.xpath(xpath_parent)[0].insert(1, element_tree)

        else:
            log.debug(
                "element {} not found in xml_tree when adding to the domain".format(
                    xpath_parent
                )
            )

    def add_device(self, xpath_same, element_tree, xpath_next="", xpath_previous=""):
        # mejor añadir a la vez cds y discos para verificar que no hay lio con los hda, hdb...

        if not self.add_to_domain(
            xpath_same, element_tree, xpath_next, xpath_previous, "/domain/devices"
        ):
            return False

    def add_disk(
        self, index=0, path_disk="/path/to/disk.qcow", type_disk="qcow2", bus="virtio"
    ):
        global index_to_char_suffix_disks

        prefix = BUS_LETTER[bus]
        index_bus = self.index_disks[bus]
        xml_snippet = XML_SNIPPET_DISK_CUSTOM.format(
            type_disk=type_disk,
            path_disk=path_disk,
            preffix_descriptor=prefix,
            suffix_descriptor=index_to_char_suffix_disks[index_bus],
            bus=bus,
        )
        disk_etree = etree.parse(StringIO(xml_snippet))
        new_disk = disk_etree.xpath("/disk")[0]
        xpath_same = '/domain/devices/disk[@device="disk"]'
        xpath_next = '/domain/devices/disk[@device="cdrom"]'
        xpath_previous = "/domain/devices/emulator"
        self.add_device(
            xpath_same, new_disk, xpath_next=xpath_next, xpath_previous=xpath_previous
        )
        self.index_disks[bus] += 1

    def add_floppy(self, path_floppy="/path/to/floppy"):
        xml_snippet = XML_SNIPPET_FLOPPY.format(path_floppy=path_floppy)
        disk_etree = etree.parse(StringIO(xml_snippet))
        new_disk = disk_etree.xpath("/disk")[0]
        xpath_same = '/domain/devices/disk[@device="floppy"]'
        xpath_previous = '/domain/devices/disk[@device="disk"]'
        xpath_next = "/domain/devices/controller"
        self.add_device(
            xpath_same, new_disk, xpath_next=xpath_next, xpath_previous=xpath_previous
        )
        self.index_disks["ide"] += 1

    def add_cdrom(self, path_cdrom="/path/to/cdrom"):
        global index_to_char_suffix_disks
        # default bus sata

        index_bus = self.index_disks["sata"]
        xml_snippet = XML_SNIPPET_CDROM.format(
            suffix_descriptor=index_to_char_suffix_disks[index_bus],
            path_cdrom=path_cdrom,
        )
        disk_etree = etree.parse(StringIO(xml_snippet))
        new_disk = disk_etree.xpath("/disk")[0]
        xpath_same = '/domain/devices/disk[@device="cdrom"]'
        xpath_previous = '/domain/devices/disk[@device="disk"]'
        xpath_next = "/domain/devices/controller"
        self.add_device(
            xpath_same, new_disk, xpath_next=xpath_next, xpath_previous=xpath_previous
        )
        self.index_disks["sata"] += 1

    def add_interface(
        self,
        type_interface,
        mac,
        id_domain,
        id_interface,
        model_type="virtio",
        net="default",
        qos=False,
        lab_opts=None,
    ):
        """
        :param type_interface:' bridge' OR 'network' .
                     If bridge inserts xml code for bridge,
                     If network insert xml code for virtual network
        :return:
        """

        # Strict per-key bool coercion at the boundary (see normalize_lab_opts):
        # only an actual Python True enables a lab option, defending against
        # stringly-typed DB values from non-API writers such as populate.py,
        # upgrade.py, or direct rdb writes.
        lab_opts = normalize_lab_opts(lab_opts)

        # OVS/GENEVE tenant-overlay interfaces (ethernet snippet) must carry
        # the derived overlay MTU on the guest virtio NIC; n2m-bridge and the
        # NAT "network" ride the underlay directly and must NOT be clamped.
        is_overlay = False

        if type_interface == "bridge":
            interface_etree = etree.parse(StringIO(XML_SNIPPET_BRIDGE))
            interface_etree.xpath("/interface")[0].xpath("source")[0].set("bridge", net)

        elif type_interface == "ovs":
            # Use ethernet type - ovs-worker manages OVS port via OVSDB IDL
            interface_etree = etree.parse(StringIO(XML_SNIPPET_ETHERNET))
            is_overlay = True
            # Collect mapping for mac2network metadata
            self.mac2network_mappings.append(
                {
                    "mac": mac,
                    "kind": "interface",
                    "interface_id": id_interface,
                    "vlan_id": int(net),
                    "lab_opts": lab_opts,
                }
            )

        elif type_interface == "personal":
            vlan_id = False
            if type(net) == str:
                if net.find("-") > 0 and len(net[net.find("-") :]) > 1:
                    range = net.split("-")
                    if range[0].isnumeric() is True and range[1].isnumeric() is True:
                        if (
                            int(range[0]) < pow(2, 12)
                            and int(range[1]) < pow(2, 12)
                            and int(range[1]) > int(range[0])
                        ):
                            try:
                                vlan_id = (
                                    get_and_update_personal_vlan_id_from_domain_id(
                                        id_domain,
                                        id_interface,
                                        range_start=int(range[0]),
                                        range_end=int(range[1]),
                                    )
                                )
                            except Exception as e:
                                log.error(
                                    f"Exception when update_personal_vlan_id_from_domain_id {id_domain} with id_interface {id_interface}: {e}"
                                )
                                log.error(
                                    "Traceback in Exception: {}".format(
                                        traceback.format_exc()
                                    )
                                )
                                return -1
                            if vlan_id:
                                # Use ethernet type - ovs-worker manages OVS port via OVSDB IDL
                                interface_etree = etree.parse(
                                    StringIO(XML_SNIPPET_ETHERNET)
                                )
                                is_overlay = True
                                # Collect mapping for mac2network metadata
                                self.mac2network_mappings.append(
                                    {
                                        "mac": mac,
                                        "kind": "interface",
                                        "interface_id": id_interface,
                                        "vlan_id": vlan_id,
                                        "lab_opts": lab_opts,
                                    }
                                )
                            else:
                                log.error(f"vlan_id not available for personal network")
                        else:
                            log.error(
                                f"interface personal net with vlans_id numbers not valid (<4096?): {net}"
                            )
                    else:
                        log.error(
                            f"interface personal net is not defined as a range of numeric vlans_id as xxxx-yyyy. net: {net}"
                        )
                else:
                    log.error(
                        f"interface personal net is not defined as string with a range of vlans_id as xxxx-yyyy. net: {net}"
                    )
            else:
                log.error("interface personal net is not a string")
            if not vlan_id:
                return -1

        elif type_interface.find("ovs") == 0 and len(type_interface) > 3:
            # OVS with custom bridge (e.g., "ovs1" -> "ovsbr1")
            suffix_br = type_interface[3:]
            ovs_br_name = "ovsbr" + suffix_br
            # Use ethernet type - ovs-worker manages OVS port via OVSDB IDL
            interface_etree = etree.parse(StringIO(XML_SNIPPET_ETHERNET))
            is_overlay = True
            # Collect mapping for mac2network metadata (include bridge name)
            self.mac2network_mappings.append(
                {
                    "mac": mac,
                    "kind": "interface",
                    "interface_id": id_interface,
                    "vlan_id": int(net),
                    "bridge": ovs_br_name,  # Non-default bridge
                    "lab_opts": lab_opts,
                }
            )

        elif type_interface == "network":
            interface_etree = etree.parse(StringIO(XML_SNIPPET_NETWORK))
            interface_etree.xpath("/interface")[0].xpath("source")[0].set(
                "network", net
            )

        else:
            log.error(
                "type_interface of interface incorrect when adding interface in xml"
            )
            return -1

        interface_etree.xpath("/interface")[0].xpath("mac")[0].set("address", mac)
        interface_etree.xpath("/interface")[0].xpath("model")[0].set("type", model_type)

        # Enforce the tenant-overlay MTU on the guest virtio NIC
        # (VIRTIO_NET_F_MTU; honoured by Linux and Windows virtio drivers
        # regardless of DHCP/static config) so GENEVE+WireGuard guests do
        # not black-hole oversized frames. Omitted when the cluster does
        # not publish a value (older/mixed/fresh) -> XML unchanged.
        if is_overlay:
            guest_mtu = get_cluster_guest_mtu_cached()
            if guest_mtu:
                mtu_element = etree.fromstring(f"<mtu size='{int(guest_mtu)}'/>")
                interface_etree.xpath("/interface")[0].append(mtu_element)

        new_interface = interface_etree.xpath("/interface")[0]

        if type(qos) is dict:
            bandwidth_dict = {"bandwidth": qos}
            bandwidth_xml = indent(
                xmltodict.unparse(bandwidth_dict, full_document=False)
            )
            bandwidth_etree = etree.parse(StringIO(bandwidth_xml))
            bandwidth_element = bandwidth_etree.xpath("/bandwidth")[0]
            interface_element = interface_etree.xpath("/interface")[0]
            insert_index = len(interface_element.getchildren())
            interface_element.insert(insert_index, bandwidth_element)

        xpath_same = "/domain/devices/interface"
        xpath_next = "/domain/devices/input"
        xpath_previous = "/domain/devices/controller"

        self.add_device(
            xpath_same,
            new_interface,
            xpath_next=xpath_next,
            xpath_previous=xpath_previous,
        )

    def reset_viewer_passwd(self, ssl=True):
        passwd = "".join(
            [random.choice(string.ascii_letters + string.digits) for n in range(32)]
        )
        self.set_viewer_passwd(passwd, ssl)

    def set_cpu_host_model(self, cpu_host_model="host-model"):
        """update cpu host_model from xml original in domain,
        by default cpu_host_model is host-model (see libvirt xml help)
        cpu_host_mode: not-change, custom, host-model, host-passthrough"""

        if cpu_host_model == "not-change":
            return False

        fallback = etree.parse(
            StringIO("<model fallback='allow'>{}</model>".format(CPU_MODEL_FALLBACK))
        ).getroot()

        if cpu_host_model == "host-model" or cpu_host_model is False:
            # cpu = etree.Element('cpu', mode='host-model', check='partial')
            # cpu.append(etree.Element('model', fallback='allow'))

            # cpu = etree.parse(StringIO("<cpu mode='host-model' check='partial'>").getroot()
            cpu = etree.parse(StringIO("<cpu mode='host-model' > </cpu>")).getroot()
            cpu.append(fallback)

        elif cpu_host_model == "host-passthrough":
            cpu = etree.parse(
                StringIO("<cpu mode='{}' > </cpu>".format(cpu_host_model))
            ).getroot()
            cpu.append(fallback)

        elif cpu_host_model in CPU_MODEL_NAMES:
            exact_cpu = etree.parse(
                StringIO("<model>{}</model>".format(cpu_host_model))
            ).getroot()
            cpu = etree.parse(StringIO("<cpu mode='custom' > </cpu>")).getroot()
            cpu.append(exact_cpu)

        else:
            log.error(
                "cpu_host_model not supported, cpu section not modified: "
                + cpu_host_model
            )
            return False

        # delete old cpu section
        domain = self.tree.xpath("/domain")[0]

        cpu_old = domain.xpath("cpu")
        if len(cpu_old) == 1:
            domain.remove(cpu_old[0])

        num_vcpus = int(self.tree.xpath("/domain/vcpu")[0].text)
        element = etree.parse(
            StringIO(
                f"<topology sockets='1' dies='1' cores='{num_vcpus}' threads='1'/>"
            )
        ).getroot()
        cpu.append(element)

        # insert new cpu section
        xpath_same = "/domain/cpu"
        xpath_previous = "/domain/features"
        xpath_next = "/domain/clock"
        self.add_to_domain(xpath_same, cpu, xpath_next, xpath_previous)

    def fix_hyperv_dependency_chain(self):
        """Complete the Hyper-V enlightenments a domain asks for but did not declare.

        qemu enforces the dependencies between these: ``stimer`` needs
        ``synic``, and ``synic`` needs ``vpindex``. Before qemu 11 a missing
        link was tolerated, so XMLs written against older emulators declare
        ``synic`` and ``stimer`` alone -- including ``win10Virtio.xml``, which
        this product has seeded into every installation since 2020. On qemu 11
        the domain dies while connecting to the monitor, and the message names
        the MSR rather than Hyper-V, so it reads as anything but this:

            qemu-system-x86_64: Hyper-V synthetic interrupt controller
            (hv-synic) requires Hyper-V VP_INDEX MSR (hv-vpindex)

        The chain is a static rule of the emulator, not a per-host capability,
        so nothing has to be asked of libvirt to apply it.

        Only ADDS what is missing: an enlightenment the admin turned off stays
        off, and a domain whose XML declares no ``<hyperv>`` block is left
        alone. Returns the list of elements added, for the caller to log.
        """
        hyperv = self.tree.xpath("/domain/features/hyperv")
        if not hyperv:
            return []
        hyperv = hyperv[0]

        def _is_on(name):
            node = hyperv.find(name)
            return node is not None and node.get("state") == "on"

        added = []
        # Walk the chain from the leaf inwards, so enabling `stimer` pulls in
        # `synic`, and that in turn pulls in `vpindex`, in one pass.
        for needs, required in (("stimer", "synic"), ("synic", "vpindex")):
            if _is_on(needs) and not _is_on(required):
                node = hyperv.find(required)
                if node is not None:
                    node.set("state", "on")
                else:
                    hyperv.append(etree.Element(required, state="on"))
                added.append(required)

        # The chain leaves <hyperv> at its last link: `stimer` also needs the
        # `hypervclock` TIMER, which lives under <clock>. libvirt refuses the
        # domain with "'stimer' hyperv feature requires 'hypervclock' timer" --
        # a third cryptic message for the same missing dependency, and one that
        # completing the enlightenments alone does not answer. Both templates
        # this product ships declare it, so a domain descended from them is
        # fine; one written by hand or by an older tool may not be.
        if _is_on("stimer"):
            clock = self.tree.xpath("/domain/clock")
            if clock:
                clock = clock[0]
                timer = clock.find("timer[@name='hypervclock']")
                if timer is None:
                    clock.append(
                        etree.Element("timer", name="hypervclock", present="yes")
                    )
                    added.append("hypervclock")
                elif timer.get("present") != "yes":
                    timer.set("present", "yes")
                    added.append("hypervclock")
        return added

    def add_shared_folder(self):
        webdav_xml = """  <channel type='spiceport'>
                 <source channel='org.spice-space.webdav.0'/>
                 <target type='virtio' name='org.spice-space.webdav.0'/>
            </channel>"""
        element = etree.parse(StringIO(webdav_xml)).getroot()

        # remove webdav if exists
        source_elements = self.tree.xpath(
            "/domain/devices/channel[@type='spiceport']/source[@channel='org.spice-space.webdav.0']"
        )
        if len(source_elements):
            for s in source_elements:
                parent = s.getparent()
                parent.getparent().remove(parent)

        xpath_same = "/domain/devices/channel[@type='spiceport']"
        xpath_previous = "/domain/devices/redirdev"
        xpath_next = "/domain/devices/memballoon"
        self.add_device(xpath_same, element, xpath_next, xpath_previous)

    def _video_model_node(self):
        """The <video><model> node, created when the XML carries none.

        Returns None only when there is no <devices> to hang it from.
        """
        node = self.tree.xpath("/domain/devices/video/model")
        if node:
            return node[0]
        video = self.tree.xpath("/domain/devices/video")
        if not video:
            devices = self.tree.xpath("/domain/devices")
            if not devices:
                return None
            video = [etree.SubElement(devices[0], "video")]
        return etree.SubElement(video[0], "model")

    def set_video_type(self, video):
        model = self._video_model_node()
        if model is None:
            return
        if video.get("type", "none") != "qxl":
            # libvirt rejects the domain if vram and friends survive on a
            # non-qxl model, so strip everything but the type.
            for key in list(model.keys()):
                if key != "type":
                    try:
                        del model.attrib[key]
                    except Exception as e:
                        logs.exception_id.debug("0023")
                        print(
                            f"Exception when remove attribute from video model none in xml: {e}"
                        )
            if self.tree.xpath("/domain/devices/video/alias"):
                self.tree.xpath("/domain/devices/video/alias")[-1].getparent().remove(
                    self.tree.xpath("//domain/devices/video/alias")[-1]
                )

        model.set("type", str(video["type"]))
        if video.get("heads"):
            model.set("heads", str(video["heads"]))
        if video.get("vram"):
            model.set("vram", str(video["vram"]))
        if video["type"] == "qxl":
            if video.get("ram"):
                model.set("ram", str(video["ram"]))

    def add_metadata_isard(self, user_id, group_id, category_id, parent_id):
        xpath_same = "/domain/metadata"
        xpath_previous = "/domain/name"
        xpath_next = "/domain/memory"
        xml_snippet = XML_SNIPPET_METADATA.format(
            user_id=user_id,
            group_id=group_id,
            category_id=category_id,
            parent_id=parent_id,
        )

        metadata_etree = etree.parse(StringIO(xml_snippet)).getroot()
        self.add_to_domain(
            xpath_same, metadata_etree, xpath_next, xpath_previous, merge=True
        )

    def add_mac2network_metadata(self, mappings: list):
        """
        Add mac2network mappings to XML metadata for ovs-worker.

        Args:
            mappings: List of dicts with keys:
                - mac: MAC address
                - kind: "interface" (VLAN) or "user_network" (metadata isolation)
                - interface_id/network_id: Reference to interfaces/user_networks table
                - vlan_id (for kind="interface") or metadata_id (for kind="user_network")

        Example:
            [
                {"mac": "52:54:00:aa:bb:01", "kind": "interface", "interface_id": "wireguard", "vlan_id": 4095},
                {"mac": "52:54:00:aa:bb:02", "kind": "user_network", "network_id": "uuid-here", "metadata_id": 12345},
            ]
        """
        if not mappings:
            return

        isard_ns = "http://isardvdi.com"
        metadata = self.tree.xpath("/domain/metadata")

        if not metadata:
            log.warning("No metadata element found, cannot add mac2network")
            return

        # Find or create isard element
        isard = metadata[0].find(f"{{{isard_ns}}}isard")
        if isard is None:
            log.warning("No isard metadata element found, cannot add mac2network")
            return

        # Create mac2network element
        mac2network = etree.SubElement(isard, f"{{{isard_ns}}}mac2network")

        for mapping in mappings:
            mapping_elem = etree.SubElement(mac2network, f"{{{isard_ns}}}mapping")
            mapping_elem.set("mac", mapping["mac"])
            mapping_elem.set("kind", mapping["kind"])

            if mapping["kind"] == "interface":
                mapping_elem.set("interface_id", mapping.get("interface_id", ""))
                mapping_elem.set("vlan_id", str(mapping.get("vlan_id", "")))
                # Optional: non-default bridge (e.g., "ovsbr1" instead of "ovsbr0")
                if mapping.get("bridge"):
                    mapping_elem.set("bridge", mapping["bridge"])
                # Per-interface lab options: each flag, when True, relaxes one
                # OVS port protection in the ovs-worker (mac spoofing, BPDU
                # tunneling, broadcast/multicast meter ceilings). Each attribute
                # is emitted explicitly as "true"/"false" (never omitted) so the
                # hypervisor hook reads the default. Strict identity check
                # ('is True'): only an actual bool True enables a flag.
                lab = mapping.get("lab_opts") or {}
                for opt_key, attr_name in LAB_OPT_ATTRS.items():
                    mapping_elem.set(
                        attr_name, "true" if lab.get(opt_key) is True else "false"
                    )
                # absent fields keep the hypervisor's flow 198 unmetered
                if "unicast_limit" in lab:
                    mapping_elem.set(
                        "lab_unicast_limit",
                        "true" if lab.get("unicast_limit") is True else "false",
                    )
                if isinstance(lab.get("unicast_rate"), int):
                    mapping_elem.set("lab_unicast_rate", str(lab["unicast_rate"]))
                if isinstance(lab.get("unicast_burst"), int):
                    mapping_elem.set("lab_unicast_burst", str(lab["unicast_burst"]))
            elif mapping["kind"] == "user_network":
                mapping_elem.set("network_id", mapping.get("network_id", ""))
                mapping_elem.set("metadata_id", str(mapping.get("metadata_id", "")))

    def add_qemu_guest_agent(self):
        xpath_same = "/domain/devices/channel"
        xpath_previous = "/domain/devices/console"
        xpath_next = "/domain/devices/interface"

        if not self.tree.xpath(
            '/domain/devices/channel/target[@name="org.qemu.guest_agent.0"]'
        ):
            guest_agent_etree = etree.parse(
                StringIO(XML_SNIPPET_QEMU_GUEST_AGENT)
            ).getroot()
            self.add_device(xpath_same, guest_agent_etree, xpath_next, xpath_previous)

    def add_vnc_with_websockets(self):
        xpath_same = "/domain/devices/graphics"
        xpath_previous = "/domain/devices/interface"
        xpath_next = "/domain/devices/video"
        # VNC protocol limits passwords to 8 characters
        # https://qemu.readthedocs.io/en/latest/system/vnc-security.html#with-passwords
        passwd = self.viewer_passwd[:8]

        xpath_vnc = '/domain/devices/graphics[@type="vnc"]'

        # remove if exist vnc
        if self.tree.xpath("/domain/devices"):
            if self.tree.xpath(xpath_vnc):
                self.tree.xpath(xpath_vnc)[0].getparent().remove(
                    self.tree.xpath(xpath_vnc)[0]
                )
        else:
            log.debug("element /domain/devices not found in xml_etree when adding disk")
            return False

        # vnc_string_xml = "<graphics type='vnc' port=auto autoport='no' websocket='-1' listen='0.0.0.0'>. <listen type='address' address='0.0.0.0'/>"

        vnc_string_xml = (
            f"    <graphics type='vnc' passwd='{passwd}' autoport='yes' websocket='-1' listen='0.0.0.0' > \n"
            + "        <listen type='address' address='0.0.0.0'/> \n"
            + "    </graphics>"
        )
        vnc = etree.parse(StringIO(vnc_string_xml)).getroot()
        self.add_to_domain(xpath_same, vnc, xpath_next, xpath_previous)

    def set_spice_video_options(self, id_graphics="default"):
        xpath_spice = '/domain/devices/graphics[@type="spice"]'

        self.d_graphics_types = get_graphics_types(id_graphics)

        if self.d_graphics_types is None:
            d_spice_options = {
                "image": {"compression": "auto_glz"},
                "jpeg": {"compression": "always"},
                "playback": {"compression": "off"},
                "streaming": {"mode": "all"},
                "zlib": {"compression": "always"},
            }
        else:
            d_spice_options = self.d_graphics_types["spice"]["options"]

        # add spice graphics if not exists
        if not self.tree.xpath(xpath_spice):
            self.add_spice_graphics_if_not_exist()

        # remove all options in spice
        tree_spice = self.tree.xpath(xpath_spice)[0]
        for i in tree_spice.getchildren():
            tree_spice.remove(i)

        # add all options in spice
        for p, v in d_spice_options.items():
            element = etree.Element(p, **v)
            tree_spice.insert(-1, element)

        # libvirt adds the following audio by default if only spice graphic is enabled
        # but we also add vnc
        # https://libvirt.org/formatdomain.html#spice-audio-backend
        if not self.tree.xpath('/domain/devices/audio[@id="1"][@type="spice"]'):
            self.add_to_domain(
                "/domain/devices/audio",
                etree.parse(StringIO('<audio id="1" type="spice"/>')).getroot(),
                "",
                "/domain/devices/sound",
            )

    def add_spice_graphics_if_not_exist(self, video_compression=None):
        xpath_spice = '/domain/devices/graphics[@type="spice"]'

        if not self.tree.xpath(xpath_spice):
            xpath_same = "/domain/devices/graphics"
            xpath_previous = "/domain/devices/interface"
            xpath_next = "/domain/devices/video"

            if video_compression is None:
                video_compression = DEFAULT_SPICE_VIDEO_COMPRESSION

            string_xml = (
                '    <graphics type="spice" port="-1" tlsPort="-1" autoport="yes">\n'
                + f'        <image compression="{video_compression}"/>\n'
                + "    </graphics>"
            )

            spice_graphics = etree.parse(StringIO(string_xml)).getroot()
            self.add_to_domain(xpath_same, spice_graphics, xpath_next, xpath_previous)

    def set_viewer_passwd(self, passwd, ssl=True):
        # if self.tree.xpath('/domain/devices/graphics')[0].get('type') == 'spice':
        if (
            "password"
            in self.tree.xpath('/domain/devices/graphics[@type="spice"]')[0].keys()
        ):
            self.tree.xpath('/domain/devices/graphics[@type="spice"]')[0].attrib.pop(
                "password"
            )
        self.tree.xpath('/domain/devices/graphics[@type="spice"]')[0].set(
            "passwd", passwd
        )
        self.viewer_passwd = passwd
        if ssl is True:
            # mode secure if you not use websockets
            # self.tree.xpath('/domain/devices/graphics[@type="spice"]')[0].set('defaultMode','secure')
            # defaultMode=any is the default value, if you pop defaultMode attrib is the same
            self.tree.xpath('/domain/devices/graphics[@type="spice"]')[0].set(
                "defaultMode", "any"
            )
        else:
            if (
                "defaultMode"
                in self.tree.xpath('/domain/devices/graphics[@type="spice"]')[0].keys()
            ):
                self.tree.xpath('/domain/devices/graphics[@type="spice"]')[
                    0
                ].attrib.pop("defaultMode")
                # else:
                #     log.error('domain {} has not spice graphics and can not change password of spice connection'.format(self.vm_dict['name']))

    def set_domain_type_and_emulator(self, type="kvm", emulator="/usr/bin/qemu-kvm"):
        set_domain_type_and_emulator(self.tree, type, emulator)

    def remove_devices_beyond(self, xpath, keep):
        """Remove the devices matching ``xpath`` past the first ``keep``.

        ``remove_device(order_num=-1)`` removes every match, so it cannot be
        used to drop only the surplus.
        """
        for device in reversed(self.tree.xpath(xpath)[keep:]):
            device.getparent().remove(device)

    def remove_disk(self, order=-1):
        xpath = '/domain/devices/disk[@device="disk"]'
        self.remove_device(xpath, order_num=order)

    def remove_cdrom(self, order=-1):
        xpath = '/domain/devices/disk[@device="cdrom"]'
        self.remove_device(xpath, order_num=order)

    def remove_floppy(self, order=-1):
        xpath = '/domain/devices/disk[@device="floppy"]'
        self.remove_device(xpath, order_num=order)

    def remove_interface(self, order=-1):
        xpath = "/domain/devices/interface"
        self.remove_device(xpath, order_num=order)

    def remove_gpu_hostdev(self):
        """Remove all engine-managed GPU hostdev entries (mdev + PCI passthrough +
        vfio-variant vGPU VF).

        The vfio-variant vGPU is a ``managed='no'`` pci hostdev (the VF stays
        nvidia-bound), so it is NOT matched by ``@managed='yes'`` -- it is matched
        by its engine alias marker ``ua-isard-vgpu-*`` instead, so teardown strips
        it without depending on @managed and without touching an unrelated
        managed='no' device the desktop may carry."""
        self.remove_device("/domain/devices/hostdev[@type='mdev']", order_num=-1)
        self.remove_device(
            "/domain/devices/hostdev[@type='pci'][@managed='yes']", order_num=-1
        )
        self.remove_device(
            "/domain/devices/hostdev[starts-with(alias/@name, 'ua-isard-vgpu-')]",
            order_num=-1,
        )

    def remove_device(self, xpath, order_num=-1):
        if self.tree.xpath("/domain/devices"):
            if self.tree.xpath(xpath):
                if order_num == -1:
                    remaining = len(self.tree.xpath(xpath))
                    while remaining:
                        self.tree.xpath(xpath)[remaining - 1].getparent().remove(
                            self.tree.xpath(xpath)[remaining - 1]
                        )
                        remaining = len(self.tree.xpath(xpath))
                    return True
                l = len(self.tree.xpath(xpath))
                if order_num >= -1 and order_num < l:
                    self.tree.xpath(xpath)[order_num].getparent().remove(
                        self.tree.xpath(xpath)[order_num]
                    )
                    return True
                else:
                    log.debug("index error in remove_device function")
            else:
                log.debug("remove disk fail, there are not more disks to remove")
        else:
            log.debug("element /domain/devices not found in xml_etree when adding disk")
            return False

    def create_dict(self):
        self.vm_dict["name"] = self.name
        self.vm_dict["uuid"] = self.uuid
        self.vm_dict["machine"] = self.machine
        self.vm_dict["disk"] = []
        self.vm_dict["disk"].append(self.primary_disk)
        self.vm_dict["net"] = []
        self.vm_dict["net"].append(self.primary_net)
        self.vm_dict["spice"] = {}
        self.vm_dict["spice"]["port"] = self.spice_port
        self.vm_dict["spice"]["passwd"] = self.spice_passwd

    def get_graphics_port(self):
        if (
            "tlsPort"
            in self.tree.xpath('/domain/devices/graphics[@type="spice"]')[0].keys()
        ):
            spice_tls = self.tree.xpath('/domain/devices/graphics[@type="spice"]')[
                0
            ].get("tlsPort")
        else:
            spice_tls = None

        if (
            "port"
            in self.tree.xpath('/domain/devices/graphics[@type="spice"]')[0].keys()
        ):
            spice = self.tree.xpath('/domain/devices/graphics[@type="spice"]')[0].get(
                "port"
            )
        else:
            spice = None

        if "port" in self.tree.xpath('/domain/devices/graphics[@type="vnc"]')[0].keys():
            vnc = self.tree.xpath('/domain/devices/graphics[@type="vnc"]')[0].get(
                "port"
            )
        else:
            vnc = None

        if (
            "websocket"
            in self.tree.xpath('/domain/devices/graphics[@type="vnc"]')[0].keys()
        ):
            vnc_websocket = self.tree.xpath('/domain/devices/graphics[@type="vnc"]')[
                0
            ].get("websocket")
        else:
            vnc_websocket = None

        return spice, spice_tls, vnc, vnc_websocket

    def remove_selinux_options(self):
        self.remove_recursive_tag("seclabel", self.tree.getroot())

    def remove_recursive_tag(self, tag, parent):
        for child in parent.getchildren():
            if tag == child.tag:
                parent.remove(child)
            else:
                self.remove_recursive_tag(tag, child)

    def spice_remove_passwd_nossl(self):
        if "password" in self.tree.xpath("/domain/devices/graphics")[0].keys():
            self.tree.xpath("/domain/devices/graphics")[0].attrib.pop("password")
        if "passwd" in self.tree.xpath("/domain/devices/graphics")[0].keys():
            self.tree.xpath("/domain/devices/graphics")[0].attrib.pop("passwd")
        if "defaultMode" in self.tree.xpath("/domain/devices/graphics")[0].keys():
            # self.tree.xpath('/domain/devices/graphics')[0].attrib.pop('defaultMode')
            self.tree.xpath("/domain/devices/graphics")[0].set(
                "defaultMode", "insecure"
            )

    def remove_branch(self, xpath, index=0):
        self.tree.xpath(xpath)[index].getparent().remove(self.tree.xpath(xpath)[index])

    def remove_uuid(self):
        self.remove_branch("/domain/uuid")

    def remove_mac(self):
        self.remove_branch("/domain/devices/interface/mac")

        # <on_poweroff>destroy</on_poweroff>
        # <on_reboot>restart</on_reboot>
        # <on_crash>restart</on_crash>

    def remove_boot_order_and_danger_options_from_disks(self):
        for disk_xpath in self.tree.xpath("/domain/devices/disk"):
            for tag_to_remove in ["boot", "backingStore", "alias", "address"]:
                for tag_xpath in disk_xpath.xpath(tag_to_remove):
                    disk_xpath.remove(tag_xpath)

    def update_boot_order(self, list_ordered_devs, boot_menu_enable=False):
        # number of boot devices
        boot_elements = self.tree.xpath("/domain/os/boot")
        diff_elements = len(boot_elements) - len(list_ordered_devs)
        if diff_elements < 0:
            # add boot elements
            for i in range(abs(diff_elements)):
                element_boot = etree.Element("boot", dev="disk")
                self.tree.xpath("/domain/os")[0].insert(-1, element_boot)
            pass
        elif diff_elements > 0:
            # remove boot elements:
            for i in range(diff_elements):
                self.tree.xpath("/domain/os/boot")[-1].getparent().remove(
                    self.tree.xpath("/domain/os/boot")[-1]
                )

        # set devs in boot order:
        for i, device in zip(range(len(list_ordered_devs)), list_ordered_devs):
            if device in ["iso", "cd"]:
                device = "cdrom"
            elif device in ["pxe", "net"]:
                device = "network"
            elif device in ["floppy"]:
                device = "fd"
            elif device in ["disk"]:
                device = "hd"

            self.tree.xpath("/domain/os/boot")[i].set("dev", device)

        # boot menu
        if len(self.tree.xpath("/domain/os/bootmenu")) > 0:
            if boot_menu_enable is True:
                self.tree.xpath("/domain/os/bootmenu")[0].set("enable", "yes")
            else:
                self.tree.xpath("/domain/os/bootmenu")[0].set("enable", "no")
        elif boot_menu_enable is True:
            element_bootmenu = etree.Element("bootmenu", enable="yes")
            self.tree.xpath("/domain/os")[0].insert(-1, element_bootmenu)

    def set_name(self, new_name):
        self.tree.xpath("/domain/name")[0].text = new_name

        # TODO INFO TO DEVELOPER: modificamos las variables internas del objeto??
        # creo que mejor no, es más curro y no se utilizará.
        # vale más la pena ddedicar tiempo a poner excepciones
        # self.name = new_name
        # self.vm_dict['name'] = new_name

    def set_disk_driver_cache(self, override=None):
        cache = override or os.environ.get("ENGINE_GUESTS_DISK_DRIVER_CACHE")
        if cache is None:
            return
        for index, disk in enumerate(
            self.tree.xpath('/domain/devices/disk[@device="disk"]')
        ):
            self.tree.xpath('/domain/devices/disk[@device="disk"]')[index].xpath(
                "driver"
            )[0].set("cache", cache)

    def set_disk_driver_perf(self, io=None, discard=None, discard_fallback=None):
        """Set @io/@discard; downgrade native->io_uring when @cache is buffered."""
        for driver in self.tree.xpath('/domain/devices/disk[@device="disk"]/driver'):
            if io:
                eff_io = io
                if (
                    eff_io == "native"
                    and driver.get("cache") in XML_OPTIONS_BUFFERED_CACHE
                ):
                    eff_io = "io_uring"
                driver.set("io", eff_io)
            if discard:
                driver.set("discard", discard)
            elif discard_fallback and driver.get("discard") is None:
                driver.set("discard", discard_fallback)

    def set_memballoon_model(self, model):
        """Set @model on <memballoon>, creating it under <devices> if absent."""
        memballoons = self.tree.xpath("/domain/devices/memballoon")
        if memballoons:
            memballoons[0].set("model", model)
        else:
            devices = self.tree.xpath("/domain/devices")
            if devices:
                etree.SubElement(devices[0], "memballoon", model=model)

    def set_cpu_migratable(self, value):
        """Set @migratable ("on"/"off") on <cpu> if its mode is passthrough/maximum."""
        cpus = self.tree.xpath("/domain/cpu")
        if cpus and cpus[0].get("mode") in ("host-passthrough", "maximum"):
            cpus[0].set("migratable", value)

    def set_vdisk(self, new_path_vdisk, index=0, type_disk="qcow2", force_bus=False):
        if self.tree.xpath('/domain/devices/disk[@device="disk"]'):
            disk_el = self.tree.xpath('/domain/devices/disk[@device="disk"]')[index]
            # The disk may have no <source>/<driver> yet (e.g. authored via the
            # XML editor): the engine injects the storage path here, so create
            # the elements when missing instead of assuming they already exist.
            source_els = disk_el.xpath("source")
            if source_els:
                source_els[0].set("file", new_path_vdisk)
            else:
                etree.SubElement(disk_el, "source", file=new_path_vdisk)
            driver_els = disk_el.xpath("driver")
            if driver_els:
                driver_els[0].set("type", type_disk)
            else:
                etree.SubElement(disk_el, "driver", name="qemu", type=type_disk)
            # Cache attribute is applied at the top of recreate_xml_to_start
            # under the `disk_cache not in protected` guard. Calling it here
            # would bypass that guard whenever the disk path changes (Redmine
            # #15065 audit finding) and silently override an admin lock.
            path = (
                self.tree.xpath('/domain/devices/disk[@device="disk"]')[index]
                .xpath("source")[0]
                .get("file")
            )
            if force_bus is False:
                bus = (
                    self.tree.xpath('/domain/devices/disk[@device="disk"]')[index]
                    .xpath("target")[0]
                    .get("bus")
                )
                if bus is None:
                    bus = "sata"
            else:
                bus = force_bus
                self.tree.xpath('/domain/devices/disk[@device="disk"]')[index].xpath(
                    "target"
                )[0].set("bus", bus)

            dev = "{}d{}".format(
                BUS_LETTER[bus], index_to_char_suffix_disks[self.index_disks[bus]]
            )
            self.tree.xpath('/domain/devices/disk[@device="disk"]')[index].xpath(
                "target"
            )[0].set("dev", dev)
            self.index_disks[bus] += 1
            return path

    def set_qos_disk(self, d_iotune):
        xml_iotune = "  <iotune>\n"
        add_iotune = False
        for k, v in d_iotune.items():
            if type(v) is int and v > 0:
                s = f"    <{k}>{v}</{k}>\n"
                xml_iotune += s
                add_iotune = True
        xml_iotune += "  </iotune>"
        template_iotune = etree.parse(StringIO(xml_iotune)).getroot()

        if add_iotune is True:
            # deepcopy per disk: lxml's `.addnext` *moves* the element if it
            # already has a parent, so reusing one element across the loop made
            # only the last disk in a multi-disk domain receive iotune.
            for tree_disk in self.tree.xpath('/domain/devices/disk[@device="disk"]'):
                tree_disk[-1].addnext(deepcopy(template_iotune))
                log.debug(etree.tostring(tree_disk, pretty_print=True).decode())

    def set_cdrom(self, new_path_cdrom, index=0):
        if self.tree.xpath('/domain/devices/disk[@device="cdrom"]'):
            self.tree.xpath('/domain/devices/disk[@device="cdrom"]')[index].xpath(
                "source"
            )[0].set("file", new_path_cdrom)
            path = (
                self.tree.xpath('/domain/devices/disk[@device="cdrom"]')[index]
                .xpath("source")[0]
                .get("file")
            )

            bus = "sata"
            dev = "{}d{}".format(
                BUS_LETTER[bus], index_to_char_suffix_disks[self.index_disks[bus]]
            )

            self.tree.xpath('/domain/devices/disk[@device="cdrom"]')[index].xpath(
                "target"
            )[0].set("bus", bus)
            self.tree.xpath('/domain/devices/disk[@device="cdrom"]')[index].xpath(
                "target"
            )[0].set("dev", dev)

            self.index_disks[bus] += 1
            return path

    def set_floppy(self, new_path_floppy, index=0):
        if self.tree.xpath('/domain/devices/disk[@device="floppy"]'):
            self.tree.xpath('/domain/devices/disk[@device="floppy"]')[index].xpath(
                "source"
            )[0].set("file", new_path_floppy)
            path = (
                self.tree.xpath('/domain/devices/disk[@device="floppy"]')[index]
                .xpath("source")[0]
                .get("file")
            )

            return path

    def randomize_vm(self, mac=False, uuid=True):
        if mac:
            self.new_random_mac()
        if uuid:
            self.new_domain_uuid()
        self.dict_from_xml()

    def print_vm_dict(self):
        pprint(self.vm_dict)

    def return_xml(self):
        return indent(etree.tostring(self.tree, encoding="unicode"))

    def print_xml(self):
        log.debug(self.return_xml())

    def print_tag(self, tag, to_log=False):
        x = self.return_xml()
        str_out = x[
            x.find("<{}".format(tag)) : x.rfind("</{}>".format(tag)) + len(tag) + 4
        ]
        if to_log is False:
            print(str_out)
        elif to_log is None:
            pass
        else:
            log.debug(str_out)
        return str_out

    # def __repr__(self):
    #    return self.return_xml()

    def __str__(self):
        return self.return_xml()


def remove_recursive_tag(tag, parent):
    for child in parent.getchildren():
        if tag == child.tag:
            parent.remove(child)
        else:
            remove_recursive_tag(tag, child)

    return parent


def create_template_from_dict(dict_template_new):
    pass


XPATH_DISKS = '/domain/devices/disk[@device="disk"]'
XPATH_CDROMS = '/domain/devices/disk[@device="cdrom"]'
XPATH_FLOPPIES = '/domain/devices/disk[@device="floppy"]'


def devices_match_hardware(x, xpath, wanted, id_domain):
    """The start XML must carry one device per hardware entry, no more, no less."""
    found = len(x.tree.xpath(xpath))
    if found != len(wanted):
        log.error(
            f"Domain {id_domain}: start XML has {found} devices for {xpath}, "
            f"hardware lists {len(wanted)}"
        )
        return False
    return True


def resolve_hardware_from_create_dict(domain):
    """Resolve hardware specifications from create_dict without storing to database.

    This function generates a fully resolved hardware dictionary on-demand from
    the create_dict.hardware specifications. It resolves:
    - Disk storage_id to full disk info (file path, parent, directory_path)
    - Video ID to full video configuration
    - Interface IDs to full interface configurations with QoS
    - Media IDs (ISOs/floppies) to file paths
    - Memory/CPU settings

    Args:
        domain: Domain dictionary containing 'create_dict' with hardware specifications

    Returns:
        dict: Fully resolved hardware dictionary ready for XML generation
    """
    create_dict = domain["create_dict"]
    id_domain = domain["id"]
    resolved_hardware = {}

    # DISKS - resolve storage_id to full disk info
    if "disks" in create_dict["hardware"]:
        resolved_hardware["disks"] = []
        for disk in create_dict["hardware"]["disks"]:
            storage_id = disk.get("storage_id")
            bus = disk.get("bus")
            if not bus or bus == "default":
                bus = create_dict["hardware"].get("disk_bus", "virtio")
                if bus == "default":
                    bus = "virtio"
            resolved_disk = {
                "storage_id": storage_id,
                "bus": bus,
            }
            if storage_id:
                storage = get_storage_cached(storage_id)
                if storage:
                    resolved_disk.update(
                        {
                            "file": _get_filename(storage),
                            "parent": storage.get("parent"),
                            "path_selected": storage.get("directory_path"),
                        }
                    )
                else:
                    log.error(
                        f"disk storage_id {storage_id} in domain {id_domain} not found in storage table"
                    )
            resolved_hardware["disks"].append(resolved_disk)

    # ISOs and FLOPPIES - resolve media IDs to paths
    for media_type in ["isos", "floppies"]:
        if media_type in create_dict["hardware"]:
            resolved_hardware[media_type] = []
            for media_item in create_dict["hardware"][media_type]:
                media = get_media(media_item["id"])
                if media is None:
                    log.error(
                        f"media with id {media_item['id']} not found in media table"
                    )
                    continue
                path = media.get("path_downloaded")
                if path is None:
                    log.error(
                        f"media with id {media_item['id']} has no path_downloaded in media table"
                    )
                    continue
                resolved_hardware[media_type].append({"path": path})

    resolved_hardware["name"] = id_domain
    resolved_hardware["uuid"] = None

    # MEMORY and CPUS
    resolved_hardware["vcpus"] = create_dict["hardware"]["vcpus"]
    resolved_hardware["currentMemory"] = create_dict["hardware"].get(
        "currentMemory", int(create_dict["hardware"]["memory"] * DEFAULT_BALLOON)
    )
    resolved_hardware["memory"] = create_dict["hardware"]["memory"]
    resolved_hardware["currentMemory_unit"] = "KiB"
    resolved_hardware["memory_unit"] = "KiB"

    # VIDEO - resolve video ID to full configuration. With none listed the
    # base XML keeps the video it inherited from its template.
    videos = create_dict["hardware"].get("videos")
    if videos:
        resolved_hardware["video"] = create_dict_video_from_id(videos[0])

    # BOOT MENU
    if "boot_order" in create_dict["hardware"]:
        resolved_hardware["boot_order"] = create_dict["hardware"]["boot_order"]
    if "boot_menu_enable" in create_dict["hardware"]:
        resolved_hardware["boot_menu_enable"] = create_dict["hardware"][
            "boot_menu_enable"
        ]

    return resolved_hardware


def create_dict_video_from_id(id_video):
    dict_video = get_video_cached(id_video)
    d = {
        "heads": dict_video["heads"],
        "ram": dict_video["ram"],
        "type": dict_video["model"],
        "vram": dict_video["vram"],
    }

    return d


def file_spice_shared_folder_enabled(dict_domain):
    """Whether the Spice viewer requests a shared folder. ``or {}`` at each level
    so a deselected viewer (persisted as bare ``None``) doesn't raise."""
    file_spice_options = (
        ((dict_domain.get("guest_properties") or {}).get("viewers") or {}).get(
            "file_spice"
        )
        or {}
    ).get("options") or {}
    return (
        isinstance(file_spice_options, dict)
        and file_spice_options.get("shared_folder") is True
    )


# Values seen in storage_pool.qos_disk_id that mean "none": the JSON null a
# form posts arrives as the string "null", and older rows carry False or "".
NON_QOS_DISK_IDS = frozenset({"", "null", "None", "false", "False"})


def usable_qos_disk_id(storage_pool):
    """The pool's qos_disk_id, or None when it is absent or a stored non-value."""
    value = (storage_pool or {}).get("qos_disk_id")
    if not isinstance(value, str) or value in NON_QOS_DISK_IDS:
        return None
    return value


def resolve_qos_disk_iotune(storage_pool, hardware, lookup):
    """The iotune to apply, and the ids that named a qos_disk which is not there.

    The pool wins when it resolves; otherwise the domain's own id is still
    honoured, so a pool carrying a dead id cannot leave a desktop unthrottled.
    """
    unresolved = []
    pool_id = usable_qos_disk_id(storage_pool)
    if pool_id:
        iotune = lookup(pool_id)
        if iotune:
            return iotune, unresolved
        unresolved.append((pool_id, (storage_pool or {}).get("id")))
    own_id = (hardware or {}).get("qos_disk_id")
    if own_id:
        iotune = lookup(own_id)
        if iotune:
            return iotune, unresolved
        unresolved.append((own_id, None))
    return None, unresolved


def recreate_xml_to_start(id_domain, ssl=True, cpu_host_model=False):
    remove_fieds_when_stopped(id_domain)
    dict_domain = get_domain(id_domain)

    # Validate hardware values before starting domain
    errors = []
    if "create_dict" in dict_domain and isinstance(dict_domain["create_dict"], dict):
        if "hardware" in dict_domain["create_dict"] and isinstance(
            dict_domain["create_dict"]["hardware"], dict
        ):
            hw = dict_domain["create_dict"]["hardware"]
            if "vcpus" in hw:
                if not isinstance(hw["vcpus"], int) or hw["vcpus"] < 1:
                    errors.append(
                        f"Invalid create_dict vcpus={hw['vcpus']} (must be integer >= 1)"
                    )
            if "memory" in hw:
                if not isinstance(hw["memory"], (int, float)) or hw["memory"] < 0.025:
                    errors.append(
                        f"Invalid create_dict memory={hw['memory']}GB (must be >= 0.025GB / 25MB)"
                    )

    if errors:
        error_detail = "Invalid hardware configuration: " + "; ".join(errors)
        log.error(f"Domain {id_domain} cannot start: {error_detail}")
        update_domain_status(
            "Failed",
            id_domain,
            detail=error_detail,
        )
        return False

    raw_xml = dict_domain.get("xml")
    xml = decompress_xml(raw_xml)
    # One-shot lazy migration: if the row is still legacy plain str,
    # compress it in place. Atomic via r.branch in the helper, so
    # concurrent writers (offline script, parallel start, editor merge)
    # turn this into a no-op.
    if isinstance(raw_xml, str) and xml:
        with rethink_conn() as _conn:
            lazy_compress_in_place(id_domain, xml, conn=_conn)
    x = DomainXML(xml, id_domain=id_domain)
    if x.parser is False:
        # error when parsing xml
        return False

    # Sections protected from engine modification by admin
    protected = set(
        dict_domain.get("create_dict", {}).get("xml_protected_sections", [])
    )
    if protected:
        log.info(f"Domain {id_domain}: xml_protected_sections={sorted(protected)}")

    # RAW mode (sentinel ['raw']): the uploaded <domain> is authoritative; apply
    # only the isard-essentials and leave everything else verbatim.
    if protected == {"raw"}:
        log.info(f"Domain {id_domain}: RAW XML mode")
        return recreate_xml_to_start_raw(dict_domain, x, ssl)

    x.set_name(id_domain)
    try:
        uuid.UUID(id_domain)
        domain_uuid = id_domain
    except ValueError:
        domain_uuid = str(uuid.uuid5(uuid.NAMESPACE_OID, id_domain))
    x.tree.xpath("/domain/uuid")[0].text = domain_uuid

    ##### Resolve hardware from create_dict #####
    hw = resolve_hardware_from_create_dict(dict_domain)

    # Memory
    if "memory" not in protected:
        x.set_memory(
            memory=hw["memory"],
            unit=hw["memory_unit"],
            current=int(hw.get("currentMemory", hw["memory"]) * DEFAULT_BALLOON),
        )

    # vCPUs
    if "vcpus" not in protected:
        x.set_vcpu(hw["vcpus"])

    # Video
    if "video" not in protected and "video" in hw:
        x.set_video_type(hw["video"])

    # Boot order
    if "boot_order" not in protected:
        if "boot_order" in hw:
            x.update_boot_order(hw["boot_order"], hw.get("boot_menu_enable", False))

    # Disks - already resolved by resolve_hardware_from_create_dict()
    if "disks" not in protected:
        total_disks_in_xml = len(x.tree.xpath('/domain/devices/disk[@device="disk"]'))
        if "disks" in hw:
            if total_disks_in_xml > len(hw["disks"]):
                x.remove_devices_beyond(XPATH_DISKS, len(hw["disks"]))
                total_disks_in_xml = len(hw["disks"])
            for i, disk in enumerate(hw["disks"]):
                if not disk.get("file"):
                    log.error(f"disk {i} in domain {id_domain} not resolved")
                    return False
                s = disk["file"]
                type_disk = (
                    "qcow2" if s[s.rfind(".") :].lower().find("qcow") == 1 else "raw"
                )

                if i >= total_disks_in_xml:
                    force_bus = disk.get("bus") or "virtio"
                    x.add_disk(index=i, path_disk=s, type_disk=type_disk, bus=force_bus)
                else:
                    force_bus = disk.get("bus") or False
                    if force_bus:
                        x.set_vdisk(
                            s, index=i, type_disk=type_disk, force_bus=force_bus
                        )
                    else:
                        x.set_vdisk(s, index=i, type_disk=type_disk)
            if not devices_match_hardware(x, XPATH_DISKS, hw["disks"], id_domain):
                return False
        elif total_disks_in_xml > 0:
            for i in range(total_disks_in_xml):
                x.remove_disk()

    # ISOs
    if "isos" not in protected:
        total_cdroms_in_xml = len(x.tree.xpath('/domain/devices/disk[@device="cdrom"]'))
        if "isos" in hw:
            if total_cdroms_in_xml > len(hw["isos"]):
                x.remove_devices_beyond(XPATH_CDROMS, len(hw["isos"]))
                total_cdroms_in_xml = len(hw["isos"])
            for i in range(len(hw["isos"])):
                if i >= total_cdroms_in_xml:
                    x.add_cdrom(path_cdrom=hw["isos"][i]["path"])
                else:
                    x.set_cdrom(hw["isos"][i]["path"], index=i)
            if not devices_match_hardware(x, XPATH_CDROMS, hw["isos"], id_domain):
                return False
        elif total_cdroms_in_xml > 0:
            for i in range(total_cdroms_in_xml):
                x.remove_cdrom()

    # Custom floppy
    if "floppies" not in protected:
        if "custom" in dict_domain:
            if type(dict_domain["custom"]) is dict:
                if "path_custom_fd" in dict_domain["custom"]:
                    x.add_floppy(path_floppy=dict_domain["custom"]["path_custom_fd"])

    # Floppies
    if "floppies" not in protected:
        total_floppies_in_xml = len(
            x.tree.xpath('/domain/devices/disk[@device="floppy"]')
        )
        if "floppies" in hw:
            if total_floppies_in_xml > len(hw["floppies"]):
                x.remove_devices_beyond(XPATH_FLOPPIES, len(hw["floppies"]))
                total_floppies_in_xml = len(hw["floppies"])
            for i in range(len(hw["floppies"])):
                if i >= total_floppies_in_xml:
                    x.add_floppy(path_floppy=hw["floppies"][i]["path"])
                else:
                    x.set_floppy(hw["floppies"][i]["path"], index=i)
            if not devices_match_hardware(x, XPATH_FLOPPIES, hw["floppies"], id_domain):
                return False
        elif total_floppies_in_xml > 0:
            for i in range(total_floppies_in_xml):
                x.remove_floppy()

    ##### actions to customize xml

    # metadata
    user_id = dict_domain["user"]
    group_id = dict_domain["group"]
    category_id = dict_domain["category"]
    parent_id = dict_domain["create_dict"].get("origin", "")
    x.add_metadata_isard(user_id, group_id, category_id, parent_id)

    xo = get_xml_options(dict_domain)
    g = get_config_branch("guest_perf_defaults") or {}
    if "disk_cache" not in protected:
        try:
            # perf runs after cache so the native->io_uring guard sees @cache.
            x.set_disk_driver_cache(
                override=_opt(xo, "disk_cache", g.get("disk_cache"))
            )
            x.set_disk_driver_perf(
                io=_opt(xo, "disk_io", g.get("disk_io")),
                discard=_opt(xo, "disk_discard", g.get("disk_discard")),
                discard_fallback=DISK_DISCARD_DEFAULT,
            )
        except Exception as e:
            log.error(
                "Exception when setting domain {} disk cache: {}".format(id_domain, e)
            )

    # qos
    if "qos_disk" not in protected:
        # Bind QoS to the pool the boot disk physically lives in, not the pool
        # currently mapped to the domain's category. They diverge once a
        # category is reassigned to another pool: the disk stays on the old
        # pool's filesystem but the category points elsewhere, so the old code
        # applied the wrong pool's iotune. Fall back to the category mapping
        # when the disk path can't be resolved.
        storage_pool = None
        disks = dict_domain["create_dict"]["hardware"].get("disks", [])
        if disks and disks[0].get("storage_id"):
            boot_storage = get_storage_cached(disks[0]["storage_id"])
            if boot_storage:
                storage_pool = get_path_storage_pool(boot_storage.get("directory_path"))
        if storage_pool is None:
            storage_pool = get_category_storage_pool(category_id)
        iotune, unresolved = resolve_qos_disk_iotune(
            storage_pool,
            dict_domain["create_dict"]["hardware"],
            get_qos_disk_iotune,
        )
        for qos_disk_id, pool_id in unresolved:
            log.error(
                f"qos_disk_id {qos_disk_id} from storage_pool {pool_id} not found in qos_disk table"
                if pool_id
                else f"qos_disk_id {qos_disk_id} not found in qos_disk table"
            )
        if iotune:
            x.set_qos_disk(iotune)

    # cpu
    if "cpu" not in protected:
        if (
            not dict_domain.get("create_dict", {})
            .get("hardware", {})
            .get("not_change_cpu_section")
        ):
            cpu_mode_opt = _opt(xo, "cpu_mode")
            if cpu_mode_opt:
                x.set_cpu_host_model(cpu_mode_opt)
            elif (
                dict_domain.get("create_dict", {})
                .get("hardware", {})
                .get("virtualization_nested")
            ):
                x.set_cpu_host_model("host-passthrough")
            else:
                x.set_cpu_host_model(
                    _opt(None, "cpu_mode", g.get("cpu_mode")) or cpu_host_model
                )
            cpu_migratable_opt = _opt(xo, "cpu_migratable", g.get("cpu_migratable"))
            if cpu_migratable_opt:
                x.set_cpu_migratable(cpu_migratable_opt)

    if "memballoon" not in protected:
        memballoon_opt = _opt(xo, "memballoon_model", g.get("memballoon_model"))
        if memballoon_opt:
            x.set_memballoon_model(memballoon_opt)

    # Hyper-V enlightenments: qemu refuses a partial chain. Not gated on a
    # protected section -- there is none for <features>, and a domain missing a
    # link cannot boot at all, so there is no admin intent to preserve here.
    # An admin who wants the XML untouched has the `raw` sentinel, which
    # returns above and keeps this from running.
    hyperv_added = x.fix_hyperv_dependency_chain()
    if hyperv_added:
        log.info(
            f"Domain {id_domain}: added missing Hyper-V enlightenments "
            f"{hyperv_added} -- qemu requires the full dependency chain"
        )

    # spice video compression
    if "graphics" not in protected:
        graphics_list = (
            dict_domain.get("create_dict", {}).get("hardware", {}).get("graphics", [])
        )
        id_graphics = graphics_list[0] if graphics_list else "default"
        x.set_spice_video_options(id_graphics)

    # spice password (always engine-managed for security)
    if ssl is True:
        # recreate random password in x.viewer_passwd
        x.reset_viewer_passwd()
    else:
        # only for test purposes, not use in production
        x.spice_remove_passwd_nossl()

    # add vnc access (always engine-managed for viewer connectivity)
    x.add_vnc_with_websockets()

    # recreate xml interfaces from create_dict
    if "network" not in protected:
        recreate_xml_interfaces(dict_domain, x)

    # Strip GPU hostdev entries — balancer re-adds the correct one at start time
    if "hostdev" not in protected:
        x.remove_gpu_hostdev()

    # Add mac2network metadata for ovs-worker (always engine-managed)
    if x.mac2network_mappings:
        x.add_mac2network_metadata(x.mac2network_mappings)

    # Shared folder
    if "shared_folder" not in protected:
        if file_spice_shared_folder_enabled(dict_domain):
            x.add_shared_folder()

    # Stripping all <seclabel> would wipe an admin-locked custom security label.
    if "seclabel" not in protected:
        x.remove_selinux_options()

    if "domain_type" not in protected:
        x.set_domain_type_and_emulator()

    # remove boot order in disk definition that conflict with /os/boot order in
    # xml. Skip when disks are admin-locked so a hand-pinned <boot>/<address>
    # (e.g. a passthrough-fixed PCI slot) is preserved.
    if "disks" not in protected:
        x.remove_boot_order_and_danger_options_from_disks()

    # Ensure there's always QEMU guest agent
    if "qemu_guest_agent" not in protected:
        x.add_qemu_guest_agent()

    x.dict_from_xml()

    # Note: Hardware resolution now happens on-demand from create_dict,
    # so we no longer need to persist the generated XML to the database.
    # The stored xml field is now a static base template.

    # Password will be passed to worker thread via action payload
    # No need to write to DB here (eliminates race condition)
    viewer_passwd = x.viewer_passwd if "viewer_passwd" in x.__dict__.keys() else ""
    if not viewer_passwd:
        log.error("viewer password not found in domain {}".format(id_domain))

    xml = x.return_xml()
    # Guarantee every <iothreadpin iothread="N"/> has a matching declared
    # iothread. Stored XML can carry an orphan iothreadpin (admin-pasted custom
    # XML, or the independently-editable cputune/iothreads protected sections)
    # with no <iothreads>; libvirt then rejects the domain at start with
    # "Cannot find 'iothread' : N". This repair runs on every start path,
    # including the ones that don't regenerate pinning (add_iothread_pinning).
    xml = ensure_iothreads_declared(xml)
    # log.debug('#####################################################')
    # log.debug(xml)
    # log.debug('#####################################################')

    return xml, viewer_passwd


def recreate_xml_to_start_raw(dict_domain, x, ssl=True):
    """RAW mode start XML — apply ONLY the isard-essential adaptations.

    Activated by create_dict.xml_protected_sections == ['raw']. The uploaded
    <domain> XML is authoritative; the engine only:
      - sets name/uuid to the desktop id,
      - injects the isard-managed disk <source> paths (storage),
      - rebuilds interfaces from create_dict + the mac2network metadata the OVS
        worker needs (networking),
      - injects the isard <metadata> (ownership),
      - ensures the spice/vnc viewer with a fresh password (video/viewer).
    Everything else (memory, vcpu, cpu, features, os, video model, custom
    devices, qemu:commandline, cputune, hostdev, …) is left exactly as uploaded.
    """
    id_domain = dict_domain["id"]

    # name + uuid (isard identity)
    x.set_name(id_domain)
    try:
        uuid.UUID(id_domain)
        domain_uuid = id_domain
    except ValueError:
        domain_uuid = str(uuid.uuid5(uuid.NAMESPACE_OID, id_domain))
    uuid_nodes = x.tree.xpath("/domain/uuid")
    if uuid_nodes:
        uuid_nodes[0].text = domain_uuid
    else:
        name_node = x.tree.xpath("/domain/name")[0]
        uuid_el = etree.Element("uuid")
        uuid_el.text = domain_uuid
        name_node.addnext(uuid_el)

    # storage — inject isard-resolved disk source paths into the existing disks
    hw = resolve_hardware_from_create_dict(dict_domain)
    if "disks" in hw:
        total_disks_in_xml = len(x.tree.xpath('/domain/devices/disk[@device="disk"]'))
        for i, disk in enumerate(hw["disks"]):
            if not disk.get("file"):
                log.error(f"RAW: disk {i} in domain {id_domain} not resolved")
                return False
            s = disk["file"]
            type_disk = (
                "qcow2" if s[s.rfind(".") :].lower().find("qcow") == 1 else "raw"
            )
            if i >= total_disks_in_xml:
                x.add_disk(
                    index=i,
                    path_disk=s,
                    type_disk=type_disk,
                    bus=disk.get("bus") or "virtio",
                )
            else:
                x.set_vdisk(s, index=i, type_disk=type_disk)

    # metadata (isard ownership)
    x.add_metadata_isard(
        dict_domain["user"],
        dict_domain["group"],
        dict_domain["category"],
        dict_domain["create_dict"].get("origin", ""),
    )

    # viewer — ensure spice graphics + fresh password + vnc websockets
    x.add_spice_graphics_if_not_exist()
    if ssl is True:
        x.reset_viewer_passwd()
    else:
        x.spice_remove_passwd_nossl()
    x.add_vnc_with_websockets()

    # networking — rebuild interfaces from create_dict + mac2network metadata
    recreate_xml_interfaces(dict_domain, x)
    if x.mac2network_mappings:
        x.add_mac2network_metadata(x.mac2network_mappings)

    x.dict_from_xml()
    viewer_passwd = x.viewer_passwd if "viewer_passwd" in x.__dict__.keys() else ""
    if not viewer_passwd:
        log.error(f"RAW: viewer password not found in domain {id_domain}")
    return x.return_xml(), viewer_passwd


def recreate_xml_interfaces(dict_domain, x):
    id_domain = dict_domain["id"]
    # redo network
    list_interfaces = []
    list_interfaces_mac = []
    try:
        interfaces = dict_domain["create_dict"]["hardware"].get("interfaces", None)
        if interfaces:
            list_interfaces = [i["id"] for i in interfaces]
            list_interfaces_mac = [i["mac"] for i in interfaces]
    except:
        log.error(
            "domain {} interfaces error in create_dict. Starting without any interface!".format(
                id_domain
            )
        )

    # clean interfaces saving the mac...
    mac_address = []
    x.remove_interface()  # -1 removes it all
    """ for interface_index in range(len(x.vm_dict['interfaces'])):
        x.remove_interface(order=interface_index) """

    custom_mac = False
    if "custom" in dict_domain.keys():
        if type(dict_domain["custom"]) is dict:
            if "mac" in dict_domain["custom"].keys():
                custom_mac = dict_domain["custom"]["mac"]
                log.debug(f"custom mac when starting: {custom_mac}")

    for interface_index, id_interface in enumerate(list_interfaces):
        d_interface = get_interface_cached(id_interface)
        qos_id = d_interface["qos_id"]
        if qos_id:
            try:
                dict_qos = get_qos_net_cached(qos_id)
                try:
                    # validate and convert str to int
                    dict_bandwidth = BANDWIDTH_SCHEMA.validate(dict_qos["bandwidth"])
                    # remove elements with zero
                    dict_bandwidth = pop_key_if_zero(dict_bandwidth)
                except:
                    dict_bandwidth = False
            except:
                dict_bandwidth = False
        else:
            dict_bandwidth = False

        ## add custom_mac in first interface:
        if interface_index == 0 and bool(custom_mac) is True:
            mac_selected = custom_mac
        else:
            mac_selected = list_interfaces_mac[interface_index]

        x.add_interface(
            type_interface=d_interface["kind"],
            model_type=d_interface["model"],
            id_interface=d_interface["id"],
            id_domain=id_domain,
            net=d_interface["net"],
            qos=dict_bandwidth,
            mac=mac_selected,
            # Per-interface lab options, read from the stored interfaces-table
            # row. normalize_lab_opts() in add_interface applies strict per-key
            # 'is True' coercion, so a missing field on legacy rows, an empty
            # dict, or any stringly-typed value all resolve to False -> strict.
            # Only the API path (cerberus-validated) writes real bool True flags.
            lab_opts=d_interface.get("lab_opts"),
        )

        interface_index += 1


def recreate_xml_if_start_paused(xml, memory_mb=64):
    xml = xml
    unit = "KiB"
    mem_size = memory_mb * 1024

    parser = etree.XMLParser(remove_blank_text=True)
    try:
        tree = etree.parse(StringIO(xml), parser)
    except Exception as e:
        logs.exception_id.debug("0024")
        log.error(
            "Exception when parsing xml in recreate_xml_to_start_paused: {}".format(e)
        )
        log.error("xml that fail: \n{}".format(xml))
        log.error("Traceback: {}".format(traceback.format_exc()))
        return xml

    # Remove mac2network metadata - start_paused domains shouldn't have OVS mappings
    # This metadata is added by recreate_xml_to_start() but must be stripped for test domains
    isard_nsmap = {"isard": "http://isardvdi.com"}
    for mac2net in tree.xpath("//isard:mac2network", namespaces=isard_nsmap):
        mac2net.getparent().remove(mac2net)

    set_domain_type_and_emulator(tree)

    for tag in ["memory", "currentMemory", "maxMemory"]:
        if tree.xpath(f"/domain/{tag}"):
            tree.xpath(f"/domain/{tag}")[0].set("unit", unit)
            tree.xpath(f"/domain/{tag}")[0].text = str(mem_size)

    # Update to only one cpu - minimizes resources for validation
    tree.xpath("/domain/vcpu")[0].text = "1"

    # Remove CPU topology to avoid mismatch with vcpu count
    for topology in tree.xpath("/domain/cpu/topology"):
        topology.getparent().remove(topology)

    # Strip unnecessary devices - not needed for disk validation
    # Note: redirdev and audio with type="spice*" require spice graphics
    for device_type in ["graphics", "video", "sound", "channel", "redirdev", "audio"]:
        for elem in tree.xpath(f"/domain/devices/{device_type}"):
            elem.getparent().remove(elem)

    # Add libvirt_flags metadata to indicate this is a start_paused domain
    # This allows the OVS worker to skip applying flows for test domains
    metadata = tree.xpath("/domain/metadata")
    isard_ns = "http://isardvdi.com"

    if metadata:
        # Metadata exists, find or create isard element
        isard = metadata[0].find(f"{{{isard_ns}}}isard")
        if isard is None:
            isard = etree.SubElement(metadata[0], f"{{{isard_ns}}}isard")
            isard.set(f"{{http://www.w3.org/2000/xmlns/}}isard", isard_ns)
        flags_elem = etree.SubElement(isard, f"{{{isard_ns}}}libvirt_flags")
        flags_elem.text = "start_paused"
    else:
        # No metadata, insert after <name>
        metadata_xml = """<metadata>
    <isard:isard xmlns:isard="http://isardvdi.com">
      <isard:libvirt_flags>start_paused</isard:libvirt_flags>
    </isard:isard>
  </metadata>"""
        metadata_elem = etree.fromstring(metadata_xml)
        name_elem = tree.xpath("/domain/name")[0]
        name_elem.addnext(metadata_elem)

    xml_output = indent(etree.tostring(tree, encoding="unicode"))
    return xml_output


def _machine_family_and_version(machine):
    """Split ``pc-i440fx-5.1`` into ``("pc-i440fx", (5, 1))``.

    The chipset family is everything before the trailing version. A machine
    whose tail is not a dotted number -- ``pc-i440fx-hirsute``, which a real
    installation was found carrying -- sorts as the oldest of its family, which
    is what we want: it is certainly older than any numbered revision.
    """
    if not machine:
        return None, ()
    head, _, tail = machine.rpartition("-")
    if not head:
        return machine, ()
    try:
        return head, tuple(int(p) for p in tail.split("."))
    except ValueError:
        return head, ()


def normalize_machine_type(xml, accepted_machines):
    """Move a domain's machine type onto one the target emulator accepts.

    qemu removes machine types between majors -- qemu 11 dropped everything
    below ``pc-i440fx-5.1`` -- and a domain that pins a removed one fails to
    define, with a message that names the emulator rather than the desktop.

    The replacement is always OF THE SAME CHIPSET: switching i440fx to q35
    removes the floppy controller and turns IDE into SATA, so a domain carrying
    either would stop booting for a brand new reason.

    Within the chipset the target depends on WHICH WAY the pin is wrong. Too
    old takes the OLDEST accepted revision, because it
    changes least of what the guest sees. Too new takes the NEWEST revision
    that is not newer than the pin, because there the oldest would be a
    decade-wide downgrade applied silently, and a guest that was working is
    worse off than it was when libvirt simply refused and named the type.

    Args:
        xml: the domain XML.
        accepted_machines: what the chosen hypervisor reported it accepts. An
            EMPTY list means the hypervisor could not tell us, and is treated
            as "do not touch" -- never as "supports nothing", which would
            rewrite every domain on the strength of a failed probe.

    Returns:
        (xml, old_machine, new_machine). ``new_machine`` is None when nothing
        was changed, and ``old_machine`` is then whatever it already was.
    """
    if not accepted_machines:
        return xml, None, None
    try:
        tree = etree.parse(StringIO(xml))
    except Exception:
        return xml, None, None
    nodes = tree.xpath("/domain/os/type")
    if not nodes:
        return xml, None, None
    current = nodes[0].get("machine")
    # No machine attribute: libvirt picks its own default, which is by
    # definition one the emulator has. Nothing to correct.
    if not current or current in set(accepted_machines):
        return xml, current, None

    family, current_version = _machine_family_and_version(current)
    candidates = [
        m for m in accepted_machines if _machine_family_and_version(m)[0] == family
    ]
    if not candidates:
        # Same chipset is gone entirely. Leave it: libvirt's own refusal names
        # the machine type and is a better diagnosis than a silent chipset swap.
        return xml, current, None

    # Too old wants the oldest accepted revision; too new wants the newest one
    # that is not newer than the pin.
    not_newer = [
        m
        for m in candidates
        if current_version and _machine_family_and_version(m)[1] <= current_version
    ]
    if not_newer:
        replacement = max(not_newer, key=lambda m: _machine_family_and_version(m)[1])
    else:
        replacement = min(candidates, key=lambda m: _machine_family_and_version(m)[1])
    nodes[0].set("machine", replacement)
    return (
        etree.tostring(tree, pretty_print=True).decode("utf-8"),
        current,
        replacement,
    )


def domain_is_raw(domain):
    """True when the domain is in RAW XML mode.

    RAW mode is signalled by the sentinel ``xml_protected_sections == ['raw']``:
    the uploaded <domain> XML is authoritative and the engine applies only the
    isard-essential adaptations (name/uuid, storage paths, networking, viewer,
    metadata). 'raw' therefore reads as "everything locked".
    """
    return (domain.get("create_dict") or {}).get("xml_protected_sections") == ["raw"]


def hostdev_locked(domain):
    """True when the admin locked the <hostdev> XML section for this domain.

    When create_dict.xml_protected_sections contains "hostdev", the manual
    passthrough <hostdev> entries are authoritative: the engine must not also
    reserve/inject a managed GPU on top of them (otherwise recreate_xml_if_gpu
    would append an extra balancer-selected <hostdev>, with no dedup). RAW mode
    ('raw' sentinel) locks every section, hostdev included.
    """
    protected = (domain.get("create_dict") or {}).get("xml_protected_sections") or []
    return "hostdev" in protected or "raw" in protected


# Base guest PCI slot for the first passed-through GPU. Picked from a high free
# range to avoid colliding with libvirt's default device placement on q35 /
# i440fx topologies; GPU N lands on GUEST_GPU_SLOT_BASE + N. Highest slot on a
# single PCI bus is 0x1f.
GUEST_GPU_SLOT_BASE = 0x09
GUEST_GPU_SLOT_MAX = 0x1F


def pinned_cpuset_from_xml(xml):
    """Union of a domain's CPU-pinning cpusets as a cpulist string
    (e.g. ``"48-71,92-93"``), or None when the domain is not CPU-pinned.

    Reads ``<cputune><vcpupin cpuset=.../>`` and ``<vcpu cpuset=...>``. The GPU
    carve uses it to place a desktop's passed-through GPU(s) on the NUMA node
    matching its pinned vCPUs.
    """
    try:
        tree = etree.parse(StringIO(xml), etree.XMLParser(remove_blank_text=True))
    except Exception:
        return None
    parts = []
    for el in tree.xpath("/domain/cputune/vcpupin"):
        cs = el.get("cpuset")
        if cs:
            parts.append(cs)
    for el in tree.xpath("/domain/vcpu"):
        cs = el.get("cpuset")
        if cs:
            parts.append(cs)
    joined = ",".join(parts)
    return joined or None


def vcpus_from_xml(xml, default=1):
    """Number of vCPUs from ``<vcpu>`` in a domain XML, or ``default``.

    Used to weigh a desktop's CPU footprint when balancing it across NUMA nodes.
    """
    try:
        tree = etree.parse(StringIO(xml), etree.XMLParser(remove_blank_text=True))
        el = tree.xpath("/domain/vcpu")
        if el and el[0].text:
            return int(el[0].text)
    except Exception:
        pass
    return default


def count_passthrough_gpus_in_xml(xml):
    """Number of passed-through GPUs in a domain XML.

    Counts managed PCI ``<hostdev>`` entries whose source PCI function is ``0``
    (the GPU itself), so an audio companion at function ``1`` of the same card
    is not double-counted. Used to decide whether the guest needs the larger
    64-bit prefetchable MMIO window (``pcie-root-port.pref64-reserve``): with two
    or more large-BAR cards (e.g. RTX PRO 6000) the second card's BAR fails to
    map without it.
    """
    try:
        tree = etree.parse(StringIO(xml), etree.XMLParser(remove_blank_text=True))
    except Exception:
        return 0
    return len(
        tree.xpath(
            "/domain/devices/hostdev[@type='pci'][@managed='yes']"
            "/source/address[@function='0x0']"
        )
    )


def numa_opts_allowed(domain):
    """Which engine start-time XML injections are permitted for this domain.

    `add_memory_backing`, `add_numa_pinning` (cputune/numatune) and
    `add_iothread_pinning` are applied at start by the controller. When the admin
    has locked the corresponding XML section via
    create_dict.xml_protected_sections, the hand-tuned XML is authoritative and
    must not be overwritten — return False for that section so the controller
    skips (or, for cputune/numatune, disables that half of) the injection. RAW
    mode ('raw' sentinel) disables all of them.
    """
    protected = set(
        (domain.get("create_dict") or {}).get("xml_protected_sections") or []
    )
    raw = "raw" in protected
    return {
        "memory_backing": not raw and "memory_backing" not in protected,
        "cputune": not raw and "cputune" not in protected,
        "numatune": not raw and "numatune" not in protected,
        "iothreads": not raw and "iothreads" not in protected,
    }


def recreate_xml_if_gpu(
    xml,
    mdev_uid,
    pci_bus_id=None,
    is_passthrough=False,
    companion_pci_bdfs=None,
    is_mig=False,
    guest_index=0,
    vgpu_vf_bdf=None,
):
    """Inject the appropriate GPU hostdev(s) into a domain XML.

    For passthrough mode, when ``companion_pci_bdfs`` is non-empty the
    GPU's main function and each companion (typically the .1 HD-audio
    function on display-mode NVIDIA boards) are emitted as a multifunction
    pair on a single guest PCI slot so the guest sees them as one logical
    device — matching bare-metal topology so the GPU driver finds its
    audio codec at the expected offset.

    ``guest_index`` is the GPU's 0-based position in the desktop's reservable
    list. It deterministically fixes the guest-side PCI slot
    (``GUEST_GPU_SLOT_BASE + guest_index``) for every passthrough hostdev
    (single-function and the GPU+companion multifunction pair), so a desktop
    with several passthrough GPUs — built by calling this once per card,
    threading the returned XML back in — lands each on its own stable slot and
    the guest sees its GPUs at the SAME PCI addresses on every start regardless
    of which host card the carve picked. Without it libvirt auto-assigns the
    slot, which drifts between starts / with carve order and re-shuffles
    in-guest GPU enumeration (``nvidia-smi`` index, ``CUDA_VISIBLE_DEVICES``,
    Docker ``--gpus`` and LLM device maps). mdev (vGPU) hostdevs get no explicit
    guest address and never collide, so this does not apply to them.
    """
    xml = xml

    parser = etree.XMLParser(remove_blank_text=True)
    try:
        tree = etree.parse(StringIO(xml), parser)
    except Exception as e:
        logs.exception_id.debug("0024")
        log.error("Exception when parse xml in recreate_xml_if_gpu: {}".format(e))
        log.error("xml that fail: \n{}".format(xml))
        log.error("Traceback: {}".format(traceback.format_exc()))
        raise ValueError("recreate_xml_if_gpu: invalid domain XML: {}".format(e)) from e

    uid = mdev_uid
    extra_hostdev_xmls = []

    if os.environ.get("GPU_FAKE") == "true":
        xml_hostdev = f"""    <gpufake:gpufake xmlns:gpufake="http://gpufake.com">
          <gpufake:mdev uuid="{uid}"/>
        </gpufake:gpufake>"""
        xpath_parent = "/domain/metadata"
    elif is_passthrough and pci_bus_id:
        # PCI passthrough: pass the whole GPU device via VFIO
        # pci_bus_id format: "pci_0000_21_00_0" -> domain=0x0000, bus=0x21, slot=0x00, function=0x0
        if not re.fullmatch(
            r"pci_[0-9a-fA-F]{4}_[0-9a-fA-F]{2}_[0-9a-fA-F]{2}_[0-9a-fA-F]",
            pci_bus_id,
        ):
            raise ValueError(
                "recreate_xml_if_gpu: malformed pci_bus_id {!r}; expected "
                "'pci_DDDD_BB_SS_F' (hex)".format(pci_bus_id)
            )
        parts = pci_bus_id.replace("pci_", "").split("_")
        domain = "0x" + parts[0]
        bus = "0x" + parts[1]
        slot = "0x" + parts[2]
        function = "0x" + parts[3]
        # Deterministic guest-side slot from the GPU's reservable index, so the
        # guest always sees this GPU at the same PCI address across starts.
        guest_slot_num = GUEST_GPU_SLOT_BASE + int(guest_index)
        if guest_slot_num > GUEST_GPU_SLOT_MAX:
            raise ValueError(
                "recreate_xml_if_gpu: guest_index {} exceeds available guest PCI "
                "slots (base 0x{:02x}..0x{:02x})".format(
                    guest_index, GUEST_GPU_SLOT_BASE, GUEST_GPU_SLOT_MAX
                )
            )
        guest_slot = "0x{:02x}".format(guest_slot_num)
        companions = list(companion_pci_bdfs or [])
        if companions:
            # GPU + its companion(s) (e.g. the .1 HD-audio function) as a
            # multifunction pair on the one guest slot (guest_slot above), so the
            # guest sees one logical device matching bare-metal topology.
            xml_hostdev = (
                "  <hostdev mode='subsystem' type='pci' managed='yes'>\n"
                "    <source>\n"
                f"      <address domain='{domain}' bus='{bus}' slot='{slot}' function='{function}'/>\n"
                "    </source>\n"
                f"    <address type='pci' slot='{guest_slot}' function='0x0' multifunction='on'/>\n"
                "  </hostdev>"
            )
            for idx, cbdf in enumerate(companions, start=1):
                if not re.fullmatch(
                    r"[0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-9a-fA-F]",
                    cbdf,
                ):
                    raise ValueError(
                        "recreate_xml_if_gpu: malformed companion PCI BDF "
                        "{!r}; expected 'DDDD:BB:SS.F' (hex)".format(cbdf)
                    )
                c_parts = cbdf.split(":")
                c_domain = "0x" + c_parts[0]
                c_bus = "0x" + c_parts[1]
                c_slot, _, c_function = c_parts[2].partition(".")
                c_slot = "0x" + c_slot
                c_function = "0x" + c_function
                extra_hostdev_xmls.append(
                    "  <hostdev mode='subsystem' type='pci' managed='yes'>\n"
                    "    <source>\n"
                    f"      <address domain='{c_domain}' bus='{c_bus}' slot='{c_slot}' function='{c_function}'/>\n"
                    "    </source>\n"
                    f"    <address type='pci' slot='{guest_slot}' function='0x{idx:x}'/>\n"
                    "  </hostdev>"
                )
        else:
            # Single-function GPU: pin the guest slot deterministically too, so
            # multi-GPU desktops keep a stable, carve-order-independent guest
            # PCI layout (single function → no multifunction flag).
            xml_hostdev = (
                "  <hostdev mode='subsystem' type='pci' managed='yes'>\n"
                "    <source>\n"
                f"      <address domain='{domain}' bus='{bus}' slot='{slot}' function='{function}'/>\n"
                "    </source>\n"
                f"    <address type='pci' slot='{guest_slot}' function='0x0'/>\n"
                "  </hostdev>"
            )
        xpath_parent = "/domain/devices"
    elif vgpu_vf_bdf:
        # Vendor-specific VFIO framework (Ubuntu 24.04+): the vGPU is an ordinary
        # vfio-pci passthrough of an SR-IOV VF (no mdev). It is headless on this
        # path, so display='off' is REQUIRED (the guest drives the vGPU via the
        # in-VM NVIDIA driver; IsardVDI video rides its own viewer path).
        #
        # managed='no' is LOAD-BEARING: the VF stays bound to the NVIDIA driver,
        # which IS the VFIO provider for the variant framework (the vGPU only
        # exists while current_vgpu_type is set on the nvidia-bound VF). With
        # managed='yes' libvirt would unbind the VF from nvidia and bind vfio-pci
        # to it -- that destroys the vGPU and HANGS in an unkillable D-state
        # (nvidia cannot release an active vGPU VF), wedging the host. So we must
        # NOT let libvirt touch the binding; the VF is already VFIO-ready.
        #
        # Tag the hostdev with a libvirt USER alias ('ua-' prefix) so the host-side
        # pool reconcile / teardown can distinguish an engine-managed vGPU VF
        # from a whole-card passthrough (both are type='pci') and never rebind a
        # VF that is a live vGPU.
        if not re.fullmatch(
            r"[0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-9a-fA-F]",
            vgpu_vf_bdf,
        ):
            raise ValueError(
                "recreate_xml_if_gpu: malformed vgpu_vf_bdf {!r}; expected "
                "'DDDD:BB:SS.F' (hex)".format(vgpu_vf_bdf)
            )
        v_dom, v_rest = vgpu_vf_bdf.split(":", 1)
        v_bus, v_rest = v_rest.split(":", 1)
        v_slot, _, v_func = v_rest.partition(".")
        domain = "0x" + v_dom
        bus = "0x" + v_bus
        slot = "0x" + v_slot
        function = "0x" + v_func
        alias = "ua-isard-vgpu-" + vgpu_vf_bdf.replace(":", "-").replace(".", "-")
        guest_slot_num = GUEST_GPU_SLOT_BASE + int(guest_index)
        if guest_slot_num > GUEST_GPU_SLOT_MAX:
            raise ValueError(
                "recreate_xml_if_gpu: guest_index {} exceeds available guest PCI "
                "slots (base 0x{:02x}..0x{:02x})".format(
                    guest_index, GUEST_GPU_SLOT_BASE, GUEST_GPU_SLOT_MAX
                )
            )
        guest_slot = "0x{:02x}".format(guest_slot_num)
        xml_hostdev = (
            "  <hostdev mode='subsystem' type='pci' managed='no' display='off'>\n"
            "    <source>\n"
            f"      <address domain='{domain}' bus='{bus}' slot='{slot}' function='{function}'/>\n"
            "    </source>\n"
            f"    <alias name='{alias}'/>\n"
            f"    <address type='pci' slot='{guest_slot}' function='0x0'/>\n"
            "  </hostdev>"
        )
        xpath_parent = "/domain/devices"
    else:
        # MIG-backed mdevs are compute slices with no display engine, so the
        # guest hostdev MUST set display='off' (display='on' would fail to
        # start). Plain vGPU mdevs keep libvirt's default (unchanged behaviour).
        display_attr = " display='off'" if is_mig else ""
        xml_hostdev = f"""  <hostdev mode='subsystem' type='mdev' model='vfio-pci'{display_attr}>
        <source>
          <address uuid='{uid}'/>
        </source>
      </hostdev>"""
        xpath_parent = "/domain/devices"

    element_tree = etree.parse(StringIO(xml_hostdev)).getroot()
    tree.xpath(xpath_parent)[0].insert(-1, element_tree)
    # Place each companion immediately after the main hostdev so document
    # order matches function order (.0 then .1). insert(-1) on the parent
    # would reverse them when devices has zero or one existing child.
    anchor = element_tree
    for extra_xml in extra_hostdev_xmls:
        extra_tree = etree.parse(StringIO(extra_xml)).getroot()
        anchor.addnext(extra_tree)
        anchor = extra_tree
    xml_output = indent(etree.tostring(tree, encoding="unicode"))
    return xml_output


def add_memory_backing(xml, hugepage_size="1", hugepage_unit="G", alloc_threads=8):
    """Add <memoryBacking> with hugepages to domain XML.

    Reduces VFIO IOMMU memory mapping time for GPU desktops by using
    hugepages instead of standard 4K pages.  Only called when the target
    hypervisor has hugepages available.

    NUMA-local allocation is handled by <numatune> (added by add_numa_pinning),
    not by a nodeset attribute on <page>.  The nodeset attribute on <page>
    refers to guest NUMA cells and requires explicit guest NUMA topology
    (<cpu><numa>) which we do not configure.

    See https://libvirt.org/formatdomain.html#memory-backing
    """
    parser = etree.XMLParser(remove_blank_text=True)
    try:
        tree = etree.parse(StringIO(xml), parser)
    except Exception as e:
        log.error("Exception parsing xml in add_memory_backing: {}".format(e))
        return xml

    existing = tree.xpath("/domain/memoryBacking")
    if existing:
        mb_elem = existing[0]
        # Remove only hugepages/allocation/locked children (which we'll re-add),
        # preserving other children like <source type="memfd"/> and
        # <access mode="shared"/> needed by virtiofs.
        for tag in ("hugepages", "allocation", "locked"):
            for child in mb_elem.findall(tag):
                mb_elem.remove(child)
    else:
        mb_elem = etree.Element("memoryBacking")
        # Insert after currentMemory (standard libvirt XML ordering)
        current_mem = tree.xpath("/domain/currentMemory")
        if current_mem:
            current_mem[0].addnext(mb_elem)
        elif tree.xpath("/domain/memory"):
            tree.xpath("/domain/memory")[0].addnext(mb_elem)
        else:
            tree.xpath("/domain")[0].insert(0, mb_elem)

    # Add hugepages, allocation mode, and locked flag
    xml_hugepages = (
        "<hugepages>\n"
        f'  <page size="{hugepage_size}" unit="{hugepage_unit}"/>\n'
        "</hugepages>"
    )
    mb_elem.insert(0, etree.parse(StringIO(xml_hugepages)).getroot())
    mb_elem.append(
        etree.parse(
            StringIO(f'<allocation mode="immediate" threads="{alloc_threads}"/>')
        ).getroot()
    )
    mb_elem.append(etree.parse(StringIO("<locked/>")).getroot())

    xml_output = indent(etree.tostring(tree, encoding="unicode"))
    return xml_output


def remove_memory_backing(xml):
    """Strip hugepage <memoryBacking> so the guest falls back to 4K pages.

    Exact inverse of ``add_memory_backing``: removes the hugepages / allocation /
    locked children (preserving virtiofs ``<source>``/``<access>``) and drops the
    whole ``<memoryBacking>`` element if nothing else remains -- yielding the same
    XML the engine's native low-hugepage 4K path produces. Used by the start path
    to RETRY a domain that hard-failed ``unable to map backing store for guest
    RAM`` (the 1 GiB hugepage pool momentarily exhausted -- concurrent GPU starts
    can over-commit it faster than the balancer's free-hugepage view refreshes)
    with normal RAM, so a GPU desktop STARTS (slower VFIO mapping) instead of
    failing.
    """
    parser = etree.XMLParser(remove_blank_text=True)
    try:
        tree = etree.parse(StringIO(xml), parser)
    except Exception as e:
        log.error("Exception parsing xml in remove_memory_backing: {}".format(e))
        return xml

    for mb_elem in tree.xpath("/domain/memoryBacking"):
        for tag in ("hugepages", "allocation", "locked"):
            for child in mb_elem.findall(tag):
                mb_elem.remove(child)
        if len(mb_elem) == 0:
            mb_elem.getparent().remove(mb_elem)

    return indent(etree.tostring(tree, encoding="unicode"))


def _expand_cpulist(cpulist_str):
    """Expand a kernel cpulist string into a sorted list of CPU IDs.

    Examples:
        "0-3,8-11"  -> [0, 1, 2, 3, 8, 9, 10, 11]
        "0,2,4"     -> [0, 2, 4]
        "0-3"       -> [0, 1, 2, 3]
    """
    cpus = []
    for part in cpulist_str.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            start, end = part.split("-", 1)
            cpus.extend(range(int(start), int(end) + 1))
        else:
            cpus.append(int(part))
    return sorted(set(cpus))


def add_numa_pinning(
    xml,
    numa_node,
    cpulist_str,
    vcpus,
    memory_mode="preferred",
    emit_numatune=True,
    emit_cputune=True,
):
    """Add <cputune> and (optionally) <numatune> for NUMA-local CPU pinning.

    When vcpus <= len(node_cpus): pins each vCPU to the node's full CPU
    set (via <vcpupin>) plus <emulatorpin>, so the host scheduler spreads
    vCPUs across the node's free threads instead of nailing every guest to
    the same first-N CPUs.

    When vcpus > len(node_cpus): skips per-vCPU pinning (would cause
    harmful contention) and only sets <vcpu cpuset='...'> to constrain
    to the node.

    Args:
        xml: Domain XML string
        numa_node: NUMA node ID (int)
        cpulist_str: CPU list string for the node (e.g. "0-15,32-47")
        vcpus: Number of vCPUs in the domain
        memory_mode: "strict" for GPU+hugepages (guaranteed node-local),
                     "preferred" for non-GPU (hint, can fall back).
                     Ignored when emit_numatune=False.
        emit_numatune: When True, add <numatune memory nodeset=N/> to bind
                       guest memory to the NUMA cell. Set to False on hosts
                       where libvirt's capability XML reports broken NUMA
                       cell IDs (libvirt-in-container can produce duplicate
                       id='0' cells); libvirt would reject <numatune> as
                       "NUMA node X is unavailable" in that case. CPU
                       pinning still works because <cputune>/cpuset
                       reference CPU IDs, not cell IDs, and the kernel's
                       first-touch policy provides soft memory locality.
        emit_cputune: When True (default), (re)build <cputune> (and the
                      <vcpu cpuset> on the contention path). Set False when the
                      admin has locked the cputune XML section so the
                      hand-tuned CPU pinning is preserved.

    See https://libvirt.org/formatdomain.html#cpu-tuning
    See https://libvirt.org/formatdomain.html#numa-node-tuning
    """
    parser = etree.XMLParser(remove_blank_text=True)
    try:
        tree = etree.parse(StringIO(xml), parser)
    except Exception as e:
        log.error(f"Exception parsing xml in add_numa_pinning: {e}")
        return xml

    node_cpus = _expand_cpulist(cpulist_str)
    if not node_cpus:
        return xml

    # Remove existing cputune (only when we will rebuild it) and numatune
    # (idempotent). When the admin has locked <cputune> (emit_cputune=False) it
    # must be left untouched; <numatune> can still be emitted independently.
    rebuild_tags = []
    if emit_cputune:
        rebuild_tags.append("cputune")
    if emit_numatune:
        rebuild_tags.append("numatune")
    for tag in rebuild_tags:
        for elem in tree.xpath(f"/domain/{tag}"):
            elem.getparent().remove(elem)

    if emit_cputune and vcpus <= len(node_cpus):
        # Pin every vCPU to the node's full CPU set (not a single CPU) so the
        # host scheduler can spread vCPUs across the node's free threads.
        # Pinning each vCPU to one CPU nailed every same-node guest to the same
        # first-N threads, serialising them onto a handful of cores while the
        # rest of the node sat idle. We decide the NUMA node, not the placement
        # within it.
        pins = []
        for i in range(vcpus):
            pins.append(f"  <vcpupin vcpu='{i}' cpuset='{cpulist_str}'/>")
        pins.append(f"  <emulatorpin cpuset='{cpulist_str}'/>")
        cputune_xml = "<cputune>\n{}\n</cputune>".format("\n".join(pins))

        cputune_elem = etree.parse(StringIO(cputune_xml)).getroot()

        # Insert after memoryBacking, or after vcpu
        mem_backing = tree.xpath("/domain/memoryBacking")
        vcpu_elem = tree.xpath("/domain/vcpu")
        if mem_backing:
            mem_backing[0].addnext(cputune_elem)
        elif vcpu_elem:
            vcpu_elem[0].addnext(cputune_elem)
        else:
            tree.xpath("/domain")[0].insert(0, cputune_elem)
    elif emit_cputune:
        # Too many vCPUs for the node: don't force per-vCPU pinning (it would
        # oversubscribe cores and add contention). Constrain every vCPU to the
        # node via <vcpu cpuset='...'> and let the host scheduler distribute
        # within it -- but STILL pin the QEMU emulator threads to the node so
        # they stay NUMA-local with the guest's memory and GPUs (otherwise the
        # emulator floats across all nodes). add_iothread_pinning() adds
        # <iothreadpin> into this same <cputune>.
        vcpu_elem = tree.xpath("/domain/vcpu")
        if vcpu_elem:
            vcpu_elem[0].set("cpuset", cpulist_str)
        cputune_xml = "<cputune>\n  <emulatorpin cpuset='{}'/>\n</cputune>".format(
            cpulist_str
        )
        cputune_elem = etree.parse(StringIO(cputune_xml)).getroot()
        mem_backing = tree.xpath("/domain/memoryBacking")
        if mem_backing:
            mem_backing[0].addnext(cputune_elem)
        elif vcpu_elem:
            vcpu_elem[0].addnext(cputune_elem)
        else:
            tree.xpath("/domain")[0].insert(0, cputune_elem)

    if emit_numatune:
        # Add numatune
        numatune_xml = (
            f"<numatune><memory mode='{memory_mode}' nodeset='{numa_node}'/></numatune>"
        )
        numatune_elem = etree.parse(StringIO(numatune_xml)).getroot()

        # Insert after cputune if present, else after memoryBacking, else after vcpu
        cputune = tree.xpath("/domain/cputune")
        mem_backing = tree.xpath("/domain/memoryBacking")
        vcpu_elem = tree.xpath("/domain/vcpu")
        if cputune:
            cputune[0].addnext(numatune_elem)
        elif mem_backing:
            mem_backing[0].addnext(numatune_elem)
        elif vcpu_elem:
            vcpu_elem[0].addnext(numatune_elem)
        else:
            tree.xpath("/domain")[0].insert(0, numatune_elem)

    return indent(etree.tostring(tree, encoding="unicode"))


_PAGE_UNIT_KB = {"k": 1, "kib": 1, "m": 1024, "mib": 1024, "g": 1048576, "gib": 1048576}


def _hex(value):
    return int(value, 16) if str(value).lower().startswith("0x") else int(value)


def _bdf(address):
    return "{:04x}:{:02x}:{:02x}.{:x}".format(
        _hex(address.get("domain", "0")),
        _hex(address.get("bus", "0")),
        _hex(address.get("slot", "0")),
        _hex(address.get("function", "0")),
    )


def passthrough_gpu_numa_nodes(xml, pci_numa_nodes):
    """Host NUMA node of each passed-through GPU, keyed by its guest PCI slot."""
    tree = etree.parse(StringIO(xml), etree.XMLParser(remove_blank_text=True))
    nodes = {}
    for hostdev in tree.xpath("/domain/devices/hostdev[@type='pci']"):
        source = hostdev.find("source/address")
        guest = hostdev.find("address")
        if source is None or guest is None or guest.get("slot") is None:
            continue
        if _hex(guest.get("bus", "0")) != 0:
            continue
        node = pci_numa_nodes.get(_bdf(source))
        if node is None or int(node) < 0:
            continue
        nodes.setdefault(_hex(guest.get("slot")), int(node))
    return nodes


def gpu_numa_cells(gpu_nodes, vcpus, memory_kb, unit_kb):
    """Split vCPUs and memory between host nodes by GPU share; None if there are too few to split."""
    counts = {}
    for node in gpu_nodes.values():
        counts[node] = counts.get(node, 0) + 1
    order = sorted(counts)
    total = sum(counts.values())
    units = memory_kb // unit_kb
    if vcpus < len(order) or units < len(order):
        return None

    def share(amount):
        exact = [amount * counts[n] / total for n in order]
        parts = [max(1, int(x)) for x in exact]
        by_remainder = sorted(
            range(len(order)), key=lambda i: exact[i] - int(exact[i]), reverse=True
        )
        i = 0
        while sum(parts) < amount:
            parts[by_remainder[i % len(order)]] += 1
            i += 1
        while sum(parts) > amount:
            j = max(range(len(order)), key=lambda k: parts[k])
            parts[j] -= 1
        return parts

    cpu_parts = share(vcpus)
    mem_parts = share(units)
    cells, first = [], 0
    for i, node in enumerate(order):
        memory = mem_parts[i] * unit_kb
        if i == len(order) - 1:
            memory += memory_kb - units * unit_kb
        cells.append(
            {
                "node": node,
                "gpus": counts[node],
                "first_vcpu": first,
                "last_vcpu": first + cpu_parts[i] - 1,
                "memory_kb": memory,
            }
        )
        first += cpu_parts[i]
    return cells


def add_gpu_numa_spread(
    xml,
    gpu_nodes,
    numa_nodes,
    numa_hugepages_free_kb=None,
    emit_numatune=True,
    emit_cputune=True,
):
    """Spread a guest whose GPUs sit on several host NUMA nodes over those nodes."""
    if len(set(gpu_nodes.values())) < 2:
        return xml
    parser = etree.XMLParser(remove_blank_text=True)
    tree = etree.parse(StringIO(xml), parser)
    domain = tree.getroot()

    vcpu_elem = domain.find("vcpu")
    vcpus = int(vcpu_elem.text) if vcpu_elem is not None and vcpu_elem.text else 1
    mem_elem = domain.find("memory")
    memory_kb = int(mem_elem.text) * _PAGE_UNIT_KB.get(
        (mem_elem.get("unit") or "KiB").lower(), 1
    )
    page = domain.find("memoryBacking/hugepages/page")
    page_kb = (
        int(page.get("size"))
        * _PAGE_UNIT_KB.get((page.get("unit") or "KiB").lower(), 1)
        if page is not None
        else 0
    )
    cells = gpu_numa_cells(gpu_nodes, vcpus, memory_kb, page_kb or 1024)
    if cells is None or any(str(c["node"]) not in numa_nodes for c in cells):
        return xml

    cpu = domain.find("cpu")
    if cpu is None:
        cpu = etree.Element("cpu")
        (vcpu_elem if vcpu_elem is not None else domain[0]).addnext(cpu)
    for old in cpu.findall("numa"):
        cpu.remove(old)
    numa = etree.SubElement(cpu, "numa")
    for cell_id, cell in enumerate(cells):
        etree.SubElement(
            numa,
            "cell",
            id=str(cell_id),
            cpus="{}-{}".format(cell["first_vcpu"], cell["last_vcpu"]),
            memory=str(cell["memory_kb"]),
            unit="KiB",
        )

    anchor = domain.find("memoryBacking")
    if anchor is None:
        anchor = vcpu_elem
    host_cpus = [numa_nodes[str(c["node"])].get("cpulist", "") for c in cells]
    if emit_cputune:
        for old in domain.findall("cputune"):
            domain.remove(old)
        cputune = etree.Element("cputune")
        for cell, cpulist in zip(cells, host_cpus):
            for v in range(cell["first_vcpu"], cell["last_vcpu"] + 1):
                etree.SubElement(cputune, "vcpupin", vcpu=str(v), cpuset=cpulist)
        etree.SubElement(cputune, "emulatorpin", cpuset=",".join(host_cpus))
        anchor.addnext(cputune)
        anchor = cputune
    if emit_numatune:
        for old in domain.findall("numatune"):
            domain.remove(old)
        numatune = etree.Element("numatune")
        free = numa_hugepages_free_kb or {}
        for cell_id, cell in enumerate(cells):
            strict = page_kb and free.get(str(cell["node"]), 0) >= cell["memory_kb"]
            etree.SubElement(
                numatune,
                "memnode",
                cellid=str(cell_id),
                mode="strict" if strict else "preferred",
                nodeset=str(cell["node"]),
            )
        anchor.addnext(numatune)

    machine = (
        (domain.find("os/type").get("machine") or "")
        if domain.find("os/type") is not None
        else ""
    )
    devices = domain.find("devices")
    if "q35" in machine and devices is not None:
        _attach_gpus_to_cell_buses(devices, gpu_nodes, cells)

    return indent(etree.tostring(tree, encoding="unicode"))


def _attach_gpus_to_cell_buses(devices, gpu_nodes, cells):
    indices = [
        int(c.get("index"))
        for c in devices.findall("controller[@type='pci']")
        if c.get("index") is not None
    ]
    slots_of_cell = [
        sorted(s for s, n in gpu_nodes.items() if n == cell["node"]) for cell in cells
    ]
    # An expander bus and its root ports take busNr..busNr+ports; libvirt picks
    # colliding ranges on its own and the firmware then hangs enumerating them.
    bus_numbers, top = [], 0xFF
    for slots in reversed(slots_of_cell):
        top -= len(slots)
        bus_numbers.insert(0, top)
        top -= 1
    if bus_numbers[0] <= max(indices, default=0):
        return
    next_index = max(indices, default=0) + 1
    controllers = []
    bus_of_slot = {}
    for cell_id, slots in enumerate(slots_of_cell):
        expander = next_index
        next_index += 1
        pxb = etree.Element(
            "controller", type="pci", index=str(expander), model="pcie-expander-bus"
        )
        etree.SubElement(pxb, "model", name="pxb-pcie")
        target = etree.SubElement(pxb, "target", busNr=str(bus_numbers[cell_id]))
        etree.SubElement(target, "node").text = str(cell_id)
        controllers.append(pxb)
        for port, slot in enumerate(slots):
            root_port = next_index
            next_index += 1
            rp = etree.Element(
                "controller", type="pci", index=str(root_port), model="pcie-root-port"
            )
            etree.SubElement(rp, "model", name="pcie-root-port")
            etree.SubElement(
                rp, "target", chassis=str(root_port), port="0x{:x}".format(port)
            )
            etree.SubElement(
                rp,
                "address",
                type="pci",
                domain="0x0000",
                bus="0x{:02x}".format(expander),
                slot="0x{:02x}".format(port),
                function="0x0",
            )
            controllers.append(rp)
            bus_of_slot[slot] = root_port
    for hostdev in devices.findall("hostdev[@type='pci']"):
        guest = hostdev.find("address")
        if (
            guest is None
            or guest.get("slot") is None
            or _hex(guest.get("bus", "0")) != 0
        ):
            continue
        bus = bus_of_slot.get(_hex(guest.get("slot")))
        if bus is None:
            continue
        guest.set("domain", "0x0000")
        guest.set("bus", "0x{:02x}".format(bus))
        guest.set("slot", "0x00")
    existing = devices.findall("controller")
    if existing:
        for c in reversed(controllers):
            existing[-1].addnext(c)
    else:
        for c in controllers:
            devices.append(c)


def add_qemu_pcie_reserve(xml, reserve_size="256G"):
    """Add qemu:commandline for PCIe BAR memory reservation.

    Needed for GPU passthrough when large GPUs or multiple GPUs compete
    for prefetchable 64-bit MMIO address space.  The -global flag applies
    to ALL pcie-root-ports in the domain.

    Uses string manipulation instead of lxml because lxml's nsmap is
    immutable after element creation, making namespace addition fragile.

    See QEMU docs: -global pcie-root-port.pref64-reserve
    """
    QEMU_NS = 'xmlns:qemu="http://libvirt.org/schemas/domain/qemu/1.0"'
    qemu_block = (
        "  <qemu:commandline>\n"
        "    <qemu:arg value='-global'/>\n"
        f"    <qemu:arg value='pcie-root-port.pref64-reserve={reserve_size}'/>\n"
        "  </qemu:commandline>\n"
    )

    # Add qemu namespace to <domain> if not already present
    if QEMU_NS not in xml:
        xml = xml.replace("<domain ", f"<domain {QEMU_NS} ", 1)
        if QEMU_NS not in xml:
            # Handle <domain type="..."> without space before type
            xml = xml.replace("<domain", f"<domain {QEMU_NS}", 1)

    # Remove any existing commandline block, regardless of namespace prefix.
    # The XML-section editor (ElementTree) may have re-serialized the block with
    # a different prefix (e.g. <ns0:commandline>); a prefix-literal match would
    # miss it and we would append a second block (duplicate qemu:commandline).
    import re as _re

    xml = _re.sub(
        r"\s*<(?:\w+:)?commandline\b.*?</(?:\w+:)?commandline>\s*",
        "\n",
        xml,
        flags=_re.DOTALL,
    )

    # Insert before closing </domain>
    xml = xml.replace("</domain>", qemu_block + "</domain>")
    return xml


def ensure_iothreads_declared(xml):
    """Guarantee every ``<iothreadpin iothread="N"/>`` has a matching declared
    iothread.

    libvirt rejects a domain whose ``<cputune>`` references an iothread id that
    is not declared by a top-level ``<iothreads>N</iothreads>`` (or an explicit
    ``<iothreadids>``), failing at start with
    ``unsupported configuration: Cannot find 'iothread' : N``. Stored XML can
    carry an orphan ``<iothreadpin>`` without the matching ``<iothreads>`` —
    from admin-pasted custom XML, or because the ``cputune`` and ``iothreads``
    XML sections are independently editable/protectable. This repair declares
    enough iothreads so the domain is valid.

    Chosen strategy: declare (don't drop). Raising ``<iothreads>`` to cover the
    highest referenced id preserves the admin's iothread-pinning intent; an
    otherwise-unused declared iothread is harmless to libvirt. Idempotent, and a
    no-op when there are no iothreadpins or they are already declared.
    """
    parser = etree.XMLParser(remove_blank_text=True)
    try:
        tree = etree.parse(StringIO(xml), parser)
    except Exception as e:
        log.error(f"Exception parsing xml in ensure_iothreads_declared: {e}")
        return xml

    pin_ids = []
    for pin in tree.xpath("/domain/cputune/iothreadpin"):
        try:
            pin_ids.append(int(pin.get("iothread")))
        except (TypeError, ValueError):
            continue
    if not pin_ids:
        return xml
    max_id = max(pin_ids)
    if max_id < 1:
        return xml

    # Which iothread ids are already declared? <iothreads>N</iothreads> declares
    # ids 1..N; <iothreadids><iothread id="K"/></iothreadids> declares K's.
    iothreads_elems = tree.xpath("/domain/iothreads")
    declared_count = 0
    if iothreads_elems and (iothreads_elems[0].text or "").strip().isdigit():
        declared_count = int(iothreads_elems[0].text.strip())
    declared_ids = set(range(1, declared_count + 1))
    for idel in tree.xpath("/domain/iothreadids/iothread"):
        try:
            declared_ids.add(int(idel.get("id")))
        except (TypeError, ValueError):
            continue

    if all(pid in declared_ids for pid in pin_ids):
        return xml

    # Raise the <iothreads> count to cover the highest referenced id. A plain
    # count (declaring 1..max_id) is the simplest declaration that satisfies the
    # contiguous pin set the engine itself emits (see add_iothread_pinning); we
    # don't synthesize <iothreadids>.
    needed = max(max_id, declared_count)
    if iothreads_elems:
        iothreads_elems[0].text = str(needed)
    else:
        iothreads_elem = etree.Element("iothreads")
        iothreads_elem.text = str(needed)
        vcpu_elem = tree.xpath("/domain/vcpu")
        if vcpu_elem:
            vcpu_elem[0].addnext(iothreads_elem)
        else:
            tree.xpath("/domain")[0].insert(0, iothreads_elem)

    return indent(etree.tostring(tree, encoding="unicode"))


def add_iothread_pinning(xml, cpulist_str):
    """Add IO threads pinned to a NUMA node for disk I/O locality.

    Creates one IO thread per virtio disk, pins each to the node's cpuset,
    and assigns the IO thread to the disk's <driver> element.

    Only affects virtio-bus disks.  Must be called AFTER add_numa_pinning()
    so <cputune> already exists.

    See https://libvirt.org/formatdomain.html#iothreads-allocation
    See https://libvirt.org/formatdomain.html#cpu-tuning
    """
    parser = etree.XMLParser(remove_blank_text=True)
    try:
        tree = etree.parse(StringIO(xml), parser)
    except Exception as e:
        log.error(f"Exception parsing xml in add_iothread_pinning: {e}")
        return xml

    # Find virtio disks
    virtio_disks = tree.xpath('//devices/disk[@device="disk"][target/@bus="virtio"]')
    if not virtio_disks:
        return xml

    num_iothreads = len(virtio_disks)

    # Remove existing iothreads element
    for elem in tree.xpath("/domain/iothreads"):
        elem.getparent().remove(elem)

    # Add <iothreads>N</iothreads> after <vcpu>
    iothreads_elem = etree.Element("iothreads")
    iothreads_elem.text = str(num_iothreads)
    vcpu_elem = tree.xpath("/domain/vcpu")
    if vcpu_elem:
        vcpu_elem[0].addnext(iothreads_elem)
    else:
        tree.xpath("/domain")[0].insert(0, iothreads_elem)

    # Add <iothreadpin> entries to <cputune> (create if missing)
    cputune = tree.xpath("/domain/cputune")
    if not cputune:
        cputune_elem = etree.SubElement(tree.getroot(), "cputune")
        # Insert after memoryBacking or vcpu for proper XML order
        mem_backing = tree.xpath("/domain/memoryBacking")
        vcpu_elem = tree.xpath("/domain/vcpu")
        if mem_backing:
            mem_backing[0].addnext(cputune_elem)
        elif vcpu_elem:
            vcpu_elem[0].addnext(cputune_elem)
        cputune = [cputune_elem]
    else:
        # Remove existing iothreadpin entries
        for pin in cputune[0].xpath("iothreadpin"):
            cputune[0].remove(pin)
    for i in range(1, num_iothreads + 1):
        pin_elem = etree.SubElement(cputune[0], "iothreadpin")
        pin_elem.set("iothread", str(i))
        pin_elem.set("cpuset", cpulist_str)

    # Assign iothread to each virtio disk's <driver>
    for i, disk in enumerate(virtio_disks, start=1):
        driver = disk.find("driver")
        if driver is not None:
            driver.set("iothread", str(i))

    return indent(etree.tostring(tree, encoding="unicode"))
