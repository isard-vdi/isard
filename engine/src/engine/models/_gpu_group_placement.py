"""Pick the free cards of one NVLink group for a group reservable."""

from isardvdi_common.lib.gpu_pool_policy import order_free_cards


def choose_group(
    free_cards,
    groups_by_card,
    group_size,
    preferred=(),
    forbidden=(),
    mode=None,
    cursor=None,
):
    """``group_size`` free cards of one NVLink group, or ``None``; a planned set wins."""
    forbidden = set(forbidden)
    free = [c for c in free_cards if c not in forbidden]

    def same_group(cards):
        group = groups_by_card.get(cards[0])
        return bool(group) and all(groups_by_card.get(c) == group for c in cards)

    for planned in preferred:
        cards = [c for c in free if c in planned]
        if len(cards) >= group_size and same_group(cards[:group_size]):
            return cards[:group_size]

    candidates = []
    seen = set()
    for card in free:
        group = groups_by_card.get(card)
        if not group or len(group) < group_size or group in seen:
            continue
        seen.add(group)
        members = [c for c in free if groups_by_card.get(c) == group]
        if len(members) >= group_size:
            candidates.append(members[:group_size])
    if not candidates:
        return None
    entries = [{"gpu_id": g[0], "free": len(g), "cards": g} for g in candidates]
    picked, _ = order_free_cards(entries, mode, cursor)
    return picked["cards"]
