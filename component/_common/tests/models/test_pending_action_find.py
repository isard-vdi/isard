# SPDX-License-Identifier: AGPL-3.0-or-later

"""#8797: a disk whose file an observer refresh could not find is flagged for a
search, not deleted. That needs a new pending action, ``find``, declared in the
``PENDING_ACTIONS`` table AND in the ``StoragePendingAction`` enum that every
consumer (apiv4, frontend) reads -- the two must never drift
(``test_pending_actions_contract``).

Fails on ``main``, which has no ``find`` action: the observer refresh has nowhere
to record "the file was not where I looked" short of deleting the row.
"""

from isardvdi_common.models.storage import PENDING_ACTIONS
from isardvdi_common.schemas.storage import StoragePendingAction


def test_find_is_a_declared_pending_action():
    assert "find" in PENDING_ACTIONS, "the 'find' pending action is not declared"
    entry = PENDING_ACTIONS["find"]
    assert entry["flagged_by"], "'find' does not say who flags it"
    assert entry["cleared_by"], "'find' does not say what clears it"


def test_find_is_in_the_enum_consumers_read():
    assert "find" in {
        action.value for action in StoragePendingAction
    }, "the 'find' action is missing from StoragePendingAction"
