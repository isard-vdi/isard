# SPDX-License-Identifier: AGPL-3.0-or-later

"""Guest performance options (disk cache, I/O, hugepages) can only be set by an admin."""

import pytest
from tests.routes.helpers import MockJWT

ADMIN_ONLY = [
    ("GET", "/admin/items/guest-perf-defaults", None),
    ("PUT", "/admin/item/guest-perf-defaults", {"disk_cache": "unsafe"}),
    ("GET", "/admin/item/domain/desktop-1/xml_options", None),
    ("POST", "/admin/item/domain/desktop-1/xml_options", {"disk_cache": "unsafe"}),
]


@pytest.mark.parametrize("role", ["manager", "advanced", "user"])
@pytest.mark.parametrize("method,url,body", ADMIN_ONLY)
def test_guest_perf_endpoints_refuse_non_admins(
    monkeypatch, test_client, role, method, url, body
):
    def must_not_run(*args, **kwargs):
        raise AssertionError("service reached by a non-admin")

    for target in (
        "api.routes.admin.guest_perf_defaults.AdminGuestPerfDefaultsService.get_guest_perf_defaults",
        "api.routes.admin.guest_perf_defaults.AdminGuestPerfDefaultsService.set_guest_perf_defaults",
        "api.routes.admin.domains.AdminDomainsService.get_domain_xml_options",
        "api.routes.admin.domains.AdminDomainsService.set_domain_xml_options",
    ):
        monkeypatch.setattr(target, staticmethod(must_not_run))

    response = test_client(url=url, method=method, body=body, jwt=MockJWT(role_id=role))

    assert response.status_code == 403


@pytest.mark.parametrize("role", ["manager", "advanced"])
def test_bulk_edit_drops_xml_options_from_hardware(monkeypatch, test_client, role):
    captured = {}

    def fake_bulk_edit(ids, data, payload):
        captured["data"] = data
        return {"ids": ids}

    monkeypatch.setattr(
        "api.services.desktops.DesktopService.bulk_edit_desktops",
        staticmethod(fake_bulk_edit),
    )

    response = test_client(
        url="/items/desktops/bulk-edit",
        method="PUT",
        body={
            "ids": ["desktop-1"],
            "hardware": {
                "vcpus": 2,
                "xml_options": {"disk_cache": "unsafe"},
                "hugepages": True,
            },
        },
        jwt=MockJWT(role_id=role),
    )

    assert response.status_code == 200
    assert "xml_options" not in captured["data"]["hardware"]
    assert "hugepages" not in captured["data"]["hardware"]


@pytest.mark.parametrize(
    "schema, body",
    [
        ("CreateDesktopRequest", {"name": "test-desktop", "template_id": "template-1"}),
        ("DesktopEditRequest", {}),
    ],
)
def test_user_desktop_requests_cannot_carry_xml_options(schema, body):
    from api.schemas.domains import desktops

    model = getattr(desktops, schema)(
        **body,
        hardware={"vcpus": 2, "memory": 2, "xml_options": {"cpu_mode": "host-model"}},
    )
    hardware = model.model_dump(exclude_unset=True)["hardware"]
    assert hardware == {"vcpus": 2, "memory": 2}


def test_deployment_desktops_cannot_carry_xml_options():
    from api.schemas.deployments import CreateDeploymentRequest

    model = CreateDeploymentRequest(
        name="test-desktop",
        allowed={"users": ["user-1"]},
        desktops=[
            {
                "name": "test-desktop",
                "template_id": "template-1",
                "hardware": {"vcpus": 2, "xml_options": {"disk_cache": "unsafe"}},
            }
        ],
    )
    desktop = model.model_dump(exclude_unset=True)["desktops"][0]
    assert desktop["hardware"] == {"vcpus": 2}


def test_admin_xml_options_endpoints_work_on_a_template(monkeypatch, test_client):
    from isardvdi_common.lib.domains.xml_sections import XmlSectionsProcessed

    stored = {"template-1": {"disk_discard": "ignore"}}
    monkeypatch.setattr(
        XmlSectionsProcessed,
        "get_domain_xml_options",
        classmethod(lambda cls, domain_id: dict(stored[domain_id])),
    )
    monkeypatch.setattr(
        XmlSectionsProcessed,
        "update_domain_xml_options",
        classmethod(
            lambda cls, domain_id, options: stored.update({domain_id: options})
        ),
    )
    url = "/admin/item/domain/template-1/xml_options"

    read = test_client(url=url, method="GET", jwt=MockJWT(role_id="admin"))
    assert read.status_code == 200
    assert read.json()["disk_discard"] == "ignore"
    assert read.json()["cpu_mode"] == "default"

    write = test_client(
        url=url,
        method="POST",
        body={"cpu_mode": "host-model", "disk_discard": "default"},
        jwt=MockJWT(role_id="admin"),
    )
    assert write.status_code == 200
    assert stored["template-1"] == {"cpu_mode": "host-model"}
