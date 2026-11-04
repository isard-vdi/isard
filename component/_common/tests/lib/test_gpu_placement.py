"""Unit tests for the pure GPU card-placement ordering helper."""

from isardvdi_common.lib import gpu_pool_policy as gpp


def _card(gpu_id, free):
    return {"gpu_id": gpu_id, "free": free}


def test_pack_returns_first_in_input_order():
    cards = [_card("h-d4", 12), _card("h-83", 1), _card("h-84", 5)]
    chosen, cursor = gpp.order_free_cards(cards, "pack")
    assert chosen["gpu_id"] == "h-d4"  # discovery order preserved, not load
    assert cursor is None


def test_spread_picks_most_free():
    cards = [_card("h-83", 6), _card("h-84", 3), _card("h-d4", 12)]
    chosen, cursor = gpp.order_free_cards(cards, "spread")
    assert chosen["gpu_id"] == "h-d4"
    assert cursor is None


def test_spread_tie_break_stable_by_gpu_id():
    cards = [_card("h-84", 5), _card("h-83", 5)]
    chosen, _ = gpp.order_free_cards(cards, "spread")
    assert chosen["gpu_id"] == "h-83"  # lowest gpu_id wins ties (deterministic)


def test_round_robin_none_cursor_starts_at_first_sorted():
    cards = [_card("h-84", 3), _card("h-83", 6), _card("h-d4", 12)]
    chosen, cursor = gpp.order_free_cards(cards, "round_robin", cursor=None)
    assert chosen["gpu_id"] == "h-83"  # sorted-by-gpu_id first
    assert cursor == "h-83"


def test_round_robin_advances_to_next():
    cards = [_card("h-83", 6), _card("h-84", 3), _card("h-d4", 12)]
    chosen, cursor = gpp.order_free_cards(cards, "round_robin", cursor="h-83")
    assert chosen["gpu_id"] == "h-84"
    assert cursor == "h-84"


def test_round_robin_wraps_after_last():
    cards = [_card("h-83", 6), _card("h-84", 3), _card("h-d4", 12)]
    chosen, cursor = gpp.order_free_cards(cards, "round_robin", cursor="h-d4")
    assert chosen["gpu_id"] == "h-83"  # wrap to smallest
    assert cursor == "h-83"


def test_round_robin_cursor_card_gone_picks_next_greater():
    # cursor points at a card no longer free -> next gpu_id strictly greater
    cards = [_card("h-83", 6), _card("h-d4", 12)]
    chosen, cursor = gpp.order_free_cards(cards, "round_robin", cursor="h-84")
    assert chosen["gpu_id"] == "h-d4"
    assert cursor == "h-d4"


def test_unknown_mode_defaults_to_pack():
    cards = [_card("h-d4", 12), _card("h-83", 1)]
    chosen, cursor = gpp.order_free_cards(cards, "bogus")
    assert chosen["gpu_id"] == "h-d4"
    assert cursor is None


def test_empty_returns_none_and_preserves_cursor():
    chosen, cursor = gpp.order_free_cards([], "spread", cursor="x")
    assert chosen is None
    assert cursor == "x"


def test_single_card_all_modes():
    cards = [_card("h-83", 4)]
    for mode in ("pack", "spread", "round_robin"):
        chosen, _ = gpp.order_free_cards(cards, mode)
        assert chosen["gpu_id"] == "h-83"


def test_apply_pending_decrements_free_per_gpu():
    cards = [_card("h-83", 6), _card("h-84", 3), _card("h-d4", 12)]
    out = gpp.apply_pending(cards, {"h-d4": 11})
    by_id = {c["gpu_id"]: c["free"] for c in out}
    assert by_id == {"h-83": 6, "h-84": 3, "h-d4": 1}


def test_apply_pending_clamps_at_zero():
    cards = [_card("h-83", 2)]
    out = gpp.apply_pending(cards, {"h-83": 5})
    assert out[0]["free"] == 0


def test_apply_pending_does_not_mutate_input():
    cards = [_card("h-83", 6)]
    gpp.apply_pending(cards, {"h-83": 3})
    assert cards[0]["free"] == 6  # original untouched


def test_apply_pending_empty_pending_is_identity():
    cards = [_card("h-83", 6), _card("h-84", 3)]
    out = gpp.apply_pending(cards, {})
    assert [c["free"] for c in out] == [6, 3]


def test_spread_after_pending_avoids_herd():
    # 11 starts already committed to d4 leave it 1 free: spread picks h-83.
    cards = [_card("h-83", 6), _card("h-84", 3), _card("h-d4", 12)]
    adjusted = gpp.apply_pending(cards, {"h-d4": 11})
    chosen, _ = gpp.order_free_cards(adjusted, "spread")
    assert chosen["gpu_id"] == "h-83"
