"""The identity seam must be enforced before the accounts module exists (ADR-012)."""

from __future__ import annotations

from fastapi.testclient import TestClient

from skyloft.app import create_app
from skyloft.core.authz import Principal, Role
from tests.helpers import MINIMAL, REPO, modules_root, settings_for, write_module

UNGUARDED_BACKEND = """
from skyloft.sdk import APIRouter

router = APIRouter()


@router.get("/ping")
def ping():
    return {"ok": True}


def register(ctx):
    return router
"""


def resolver(role: Role):
    return lambda _request: Principal(id="user-1", name="User One", role=role, auth="test")


def client_for(tmp_path, role: Role, modules_dir=None) -> TestClient:
    app = create_app(
        settings_for(tmp_path, modules_dir or REPO / "modules"),
        principal_resolver=resolver(role),
    )
    return TestClient(app)


def test_health_is_public(tmp_path):
    assert client_for(tmp_path, Role.GUEST).get("/api/health").status_code == 200


def test_guest_may_call_a_guest_permission(tmp_path):
    assert client_for(tmp_path, Role.GUEST).get("/api/m/hello/greeting").status_code == 200


def test_guest_is_denied_a_member_permission(tmp_path):
    response = client_for(tmp_path, Role.GUEST).post("/api/m/hello/echo", json={"x": 1})

    assert response.status_code == 403
    assert response.json()["detail"]["permission"] == "hello:write"


def test_member_may_call_a_member_permission(tmp_path):
    response = client_for(tmp_path, Role.MEMBER).post("/api/m/hello/echo", json={"x": 1})

    assert response.status_code == 200
    assert response.json() == {"echo": {"x": 1}}


def test_system_endpoints_are_operator_only(tmp_path):
    assert client_for(tmp_path, Role.MEMBER).get("/api/system/modules").status_code == 403
    assert client_for(tmp_path, Role.OWNER).get("/api/system/modules").status_code == 200


def test_a_route_without_permission_is_denied_to_non_owners(tmp_path):
    root = modules_root(tmp_path)
    write_module(root, "open", MINIMAL.replace('id = "demo"', 'id = "open"'), UNGUARDED_BACKEND)

    member = client_for(tmp_path, Role.MEMBER, root).get("/api/m/open/ping")
    owner = client_for(tmp_path, Role.OWNER, root).get("/api/m/open/ping")

    assert member.status_code == 403
    assert "operator only" in member.json()["detail"]["reason"]
    assert owner.status_code == 200


def test_admin_is_below_owner_for_undeclared_routes(tmp_path):
    assert client_for(tmp_path, Role.ADMIN).get("/api/system/info").status_code == 403


def test_principal_is_attached_to_the_request(tmp_path):
    seen: dict[str, object] = {}

    def capture(request):
        principal = Principal(id="p-9", name="Nine", role=Role.MEMBER, auth="test")
        seen["id"] = principal.id
        return principal

    app = create_app(settings_for(tmp_path, REPO / "modules"), principal_resolver=capture)
    TestClient(app).get("/api/m/hello/greeting")

    assert seen["id"] == "p-9"
