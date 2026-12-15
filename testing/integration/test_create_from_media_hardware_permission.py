# SPDX-License-Identifier: AGPL-3.0-or-later

"""Creating from a medium cannot give a user hardware they are not granted."""

from __future__ import annotations

import os

import pytest
from isardvdi_apiv4_client.api.role_user import (
    create_desktop_from_media,
    get_desktop_details,
)
from isardvdi_apiv4_client.models.create_desktop_from_media import (
    CreateDesktopFromMedia,
)
from isardvdi_apiv4_client.models.desktop_details_response import DesktopDetailsResponse
from isardvdi_apiv4_client.models.domain_guest_properties_input import (
    DomainGuestPropertiesInput,
)
from isardvdi_apiv4_client.models.guest_properties_viewers_input import (
    GuestPropertiesViewersInput,
)
from isardvdi_apiv4_client.models.media_hardware import MediaHardware
from isardvdi_apiv4_client.models.media_hardware_boot_order_item import (
    MediaHardwareBootOrderItem,
)
from isardvdi_apiv4_client.models.media_kind_enum import MediaKindEnum
from isardvdi_apiv4_client.models.viewer_config import ViewerConfig

from .helpers.client import IsardClient
from .helpers.responses import created_id, expect

USER01_USERNAME = os.environ.get("E2E_USER01_USERNAME", "user01")
USER01_PASSWORD = os.environ.get("E2E_USER01_PASSWORD", "a?)49hgT")
USER01_CATEGORY = os.environ.get("E2E_USER01_CATEGORY", "default")
SEED_MEDIA_ID = "empty-iso"
OS_TEMPLATE = os.environ.get("E2E_OS_TEMPLATE", "win7Virtio")


def _interface_ids(client: IsardClient) -> set[str]:
    hardware = client.get("/api/v4/item/user/get-allowed-hardware")
    return {i["id"] for i in hardware.get("interfaces", [])}


@pytest.mark.real
def test_user_cannot_force_a_disallowed_interface_from_media(
    admin_client: IsardClient, test_namespace: str
):
    user = IsardClient()
    user.login(USER01_USERNAME, USER01_PASSWORD, category_id=USER01_CATEGORY)

    restricted = sorted(_interface_ids(admin_client) - _interface_ids(user))
    if not restricted:
        pytest.skip("the seed grants user01 every interface")
    media = user.get("/api/v4/items/media/get-allowed").get("rows", [])
    if SEED_MEDIA_ID not in {m["id"] for m in media}:
        pytest.skip(f"seeded media {SEED_MEDIA_ID} is not usable by user01")

    resp = create_desktop_from_media.sync_detailed(
        client=user.apiv4(),
        body=CreateDesktopFromMedia(
            media_id=SEED_MEDIA_ID,
            kind=MediaKindEnum.ISO,
            os_template=OS_TEMPLATE,
            name=f"{test_namespace}forced_interface",
            description="",
            guest_properties=DomainGuestPropertiesInput(
                viewers=GuestPropertiesViewersInput(browser_vnc=ViewerConfig()),
            ),
            hardware=MediaHardware(
                boot_order=[MediaHardwareBootOrderItem.DISK],
                disk_bus="default",
                disk_size=1,
                interfaces=[restricted[0]],
                memory=0.5,
                vcpus=1,
                videos=["default"],
            ),
        ),
    )
    # The quota layer strips a hardware item the user is not granted (it
    # never answers 403), so a refusal and a stripped desktop are both safe.
    if resp.status_code == 403:
        return
    desktop_id = created_id(resp)
    details = expect(
        get_desktop_details.sync_detailed(desktop_id=desktop_id, client=user.apiv4())
    )
    assert isinstance(details, DesktopDetailsResponse)
    attached = {i.id for i in details.interfaces}
    assert (
        restricted[0] not in attached
    ), f"desktop built with interface {restricted[0]!r} not granted to user01: {attached}"
