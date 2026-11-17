"""NVLink bridge groups: cards wired together by an NVLink bridge (e.g. H200 NVL)."""


def pci_bdf_to_vgpu_id(hyper_id, pci_bdf):
    """``0000:03:00.0`` on ``hyp`` -> ``hyp-pci_0000_03_00_0`` (the vgpus id)."""
    normalized = pci_bdf.lower()
    if len(normalized.split(":")[0]) > 4:
        normalized = "0000:" + normalized.split(":", 1)[1]
    return f"{hyper_id}-pci_" + normalized.replace(":", "_").replace(".", "_")


def nvlink_groups_from_peers(peers_by_card):
    """Connected components of the bridge graph, ``{card: sorted group}``."""
    adj = {}
    for card, peers in (peers_by_card or {}).items():
        for peer in peers or []:
            if peer == card:
                continue
            adj.setdefault(card, set()).add(peer)
            adj.setdefault(peer, set()).add(card)
    groups = {}
    for start in adj:
        if start in groups:
            continue
        seen, stack = set(), [start]
        while stack:
            node = stack.pop()
            if node in seen:
                continue
            seen.add(node)
            stack.extend(adj.get(node, ()))
        group = sorted(seen)
        for node in group:
            groups[node] = group
    return groups


def resolve_nvlink_group(existing, reported, seen_cards):
    """The group to store for a card: a partial reading only adds, a complete one replaces."""
    existing = list(existing or [])
    reported = list(reported or [])
    if existing and all(card in seen_cards for card in existing):
        merged = set(reported)
    else:
        merged = set(existing) | set(reported)
    return sorted(merged) if len(merged) > 1 else []


def card_group_ids(card, cards):
    """``gpus`` ids of every card in ``card``'s NVLink group, ``card`` included."""
    group = set(card.get("nvlink_group") or [])
    if card.get("physical_device") not in group:
        return [card["id"]]
    return sorted(c["id"] for c in cards if c.get("physical_device") in group)


def complete_groups(cards, group_size):
    """Split the ``gpus`` rows enabling a group reservable into sets of ``group_size`` ids."""
    by_group = {}
    for card in cards:
        group = tuple(sorted(card.get("nvlink_group") or []))
        if len(group) < 2 or card.get("physical_device") not in group:
            continue
        by_group.setdefault(group, []).append(card["id"])
    result = []
    for group in sorted(by_group):
        ids = sorted(set(by_group[group]))
        for start in range(0, len(ids) - group_size + 1, group_size):
            result.append(ids[start : start + group_size])
    return result


def nvlink_peer_cards(card, cards):
    """``[{id, name}]`` of the other cards in ``card``'s NVLink group."""
    group = set(card.get("nvlink_group") or [])
    return [
        {"id": c["id"], "name": c.get("name")}
        for c in sorted(cards, key=lambda c: c["id"])
        if c.get("physical_device") in group and c["id"] != card["id"]
    ]


def reservable_total_units(reservable, enabling_cards):
    """``total_units`` of a reservable from the attached cards that enable it."""
    units = reservable.get("units") or 0
    group_size = reservable.get("group_size")
    if group_size:
        return len(complete_groups(enabling_cards, group_size)) * units
    return len(enabling_cards) * units


def delegation_splits_group(members, target_ids, category):
    """True when delegating ``target_ids`` to ``category`` splits a group delegated as one."""
    before = {m.get("category") or None for m in members}
    after = {
        (category or None) if m["id"] in target_ids else (m.get("category") or None)
        for m in members
    }
    return len(before) == 1 and len(after) > 1


def group_is_split(members):
    """True when the cards of one NVLink group are delegated differently."""
    return len({m.get("category") or None for m in members}) > 1
