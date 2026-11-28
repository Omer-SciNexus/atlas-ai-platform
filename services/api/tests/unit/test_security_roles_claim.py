"""Roles from a configurable flat claim (Auth0 needs a namespaced name)."""

import uuid
from typing import Any

from app.core.rbac import Role
from tests.support import FakeIdP, make_settings

TENANT = uuid.uuid4()
CLAIM = "https://atlas.demo/roles"


def claim(value: object) -> dict[str, Any]:
    return {CLAIM: value}


async def test_namespaced_roles_claim() -> None:
    idp = FakeIdP()
    verifier = idp.verifier(make_settings(oidc_roles_claim=CLAIM))
    token = idp.token(tenant_id=TENANT, roles=[], **claim(["editor", "admin"]))
    assert (await verifier.verify(token)).role is Role.ADMIN


async def test_single_string_role_is_accepted() -> None:
    idp = FakeIdP()
    verifier = idp.verifier(make_settings(oidc_roles_claim=CLAIM))
    token = idp.token(tenant_id=TENANT, roles=[], **claim("owner"))
    assert (await verifier.verify(token)).role is Role.OWNER


async def test_realm_roles_are_still_read_with_a_custom_claim() -> None:
    idp = FakeIdP()
    verifier = idp.verifier(make_settings(oidc_roles_claim=CLAIM))
    token = idp.token(tenant_id=TENANT, roles=["editor"])
    assert (await verifier.verify(token)).role is Role.EDITOR


async def test_a_namespaced_claim_is_ignored_unless_configured() -> None:
    idp = FakeIdP()
    verifier = idp.verifier(make_settings())
    token = idp.token(tenant_id=TENANT, roles=[], **claim(["owner"]))
    assert (await verifier.verify(token)).role is Role.VIEWER


async def test_unknown_roles_fall_back_to_viewer() -> None:
    idp = FakeIdP()
    verifier = idp.verifier(make_settings(oidc_roles_claim=CLAIM))
    token = idp.token(tenant_id=TENANT, roles=[], **claim(["superuser"]))
    assert (await verifier.verify(token)).role is Role.VIEWER
