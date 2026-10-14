#!/bin/bash
# Sourced by setup.sh and flows.sh.
# Compute guest infrastructure IPs from WG_GUESTS_NETS
eval $(python3 -c "
import ipaddress, os
gn = ipaddress.ip_network(os.environ.get('WG_GUESTS_NETS', '10.2.0.0/16'), strict=False)
hn = ipaddress.ip_network(os.environ.get('WG_HYPERS_NET', '10.1.0.0/24'), strict=False)
print(f'GUESTS_GW={gn[1]}')
print(f'GUESTS_BASTION={gn[2]}')
print(f'GUESTS_SAMBA={gn[3]}')
print(f'GUESTS_GUAC={gn[4]}')
print(f'GUESTS_INFRA_CIDR={ipaddress.ip_network(str(gn.network_address) + \"/28\", strict=False)}')
print(f'WG_HYPERS_GW={hn[1]}')
" 2>/dev/null) || {
  # Fallback: shell-based extraction for containers without python3
  _NET_BASE=$(echo "${WG_GUESTS_NETS:-10.2.0.0/16}" | cut -d/ -f1)
  _PREFIX=${_NET_BASE%.*}
  GUESTS_GW="${_PREFIX}.1"
  GUESTS_BASTION="${_PREFIX}.2"
  GUESTS_SAMBA="${_PREFIX}.3"
  GUESTS_GUAC="${_PREFIX}.4"
  GUESTS_INFRA_CIDR="${_NET_BASE}/28"
  _HYPERS_BASE=$(echo "${WG_HYPERS_NET:-10.1.0.0/24}" | cut -d/ -f1)
  _HYPERS_PREFIX=${_HYPERS_BASE%.*}
  WG_HYPERS_GW="${_HYPERS_PREFIX}.1"
}
