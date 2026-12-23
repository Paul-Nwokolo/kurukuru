"""A viewer can look at everything and change nothing (DECISIONS #85).

Like ``test_auth_coverage``, the central test names no route. It walks what the
application registered, so a write added next year is refused to viewers or
fails here.
"""

from __future__ import annotations

import pytest
from sqlmodel import Session

from kurukuru import auth
from kurukuru.models import Instance, InstanceStatus, User
from kurukuru.security import ADMIN_READS, PUBLIC_ROUTES, VIEWER_WRITES, table_key

from tests.test_auth_coverage import _concrete, _http_routes
from tests.test_instances_api import anon_client, client, iso_dir  # noqa: F401

PASSWORD = "viewer-password-1"
SECRET = "#cloud-config\npassword: hunter2hunter2\n"
WRITES = [(p, m) for p, m in _http_routes()
          if m != "GET" and table_key(p) not in PUBLIC_ROUTES]


@pytest.fixture(autouse=True)
def _clear_throttle():
    auth.throttle.reset()
    yield
    auth.throttle.reset()


def _add(client, username="guest"):  # noqa: F811
    return client.post("/auth/users", json={"username": username, "password": PASSWORD})


@pytest.fixture()
def viewer(client, anon_client):  # noqa: F811
    """A browser signed in as a viewer, sending its CSRF token."""
    created = _add(client)
    assert created.status_code == 201, created.text
    response = anon_client.post(
        "/auth/login", json={"username": "guest", "password": PASSWORD}
    )
    assert response.status_code == 200, response.text
    anon_client.headers[auth.CSRF_HEADER] = response.headers[auth.CSRF_HEADER]
    anon_client.user_id = created.json()["id"]
    return anon_client


def _absolute(c, path: str) -> str:
    return f"{c.base_url.scheme}://{c.base_url.netloc.decode('ascii')}" + _concrete(path)


def test_there_are_writes_to_check():
    assert len(WRITES) > 25


@pytest.mark.parametrize("path,method", WRITES, ids=lambda v: str(v))
def test_a_viewer_is_refused_every_write_not_listed(viewer, path, method):
    if (method, table_key(path)) in VIEWER_WRITES:
        return
    response = viewer.request(method, _absolute(viewer, path))
    assert response.status_code == 403, (
        f"{method} {path} answered {response.status_code} to a viewer. If a "
        f"viewer may do this, add it to security.VIEWER_WRITES with the reason."
    )
    assert "viewer" in response.json()["detail"]


def test_the_tables_name_real_routes():
    registered = {(m, table_key(p)) for p, m in _http_routes()}
    assert set(VIEWER_WRITES) <= registered
    assert {("GET", p) for p in ADMIN_READS} <= registered


@pytest.mark.parametrize("path", [
    "/instances", "/images", "/keypairs", "/volumes", "/networks", "/projects",
    "/events", "/settings", "/host/capacity", "/auth/whoami",
])
def test_a_viewer_can_read(viewer, path):
    assert viewer.get(path).status_code == 200


def test_a_viewer_cannot_list_accounts(viewer):
    assert viewer.get("/auth/users").status_code == 403


def _instance_with_user_data(client) -> str:  # noqa: F811
    with Session(client.db_engine) as db:
        row = Instance(name="web", status=InstanceStatus.STOPPED, engine="qemu",
                       user_data=SECRET)
        db.add(row)
        db.commit()
        return row.id


def test_user_data_is_hidden_from_a_viewer_and_said_to_be(client, viewer):  # noqa: F811
    instance_id = _instance_with_user_data(client)

    one = viewer.get(f"/instances/{instance_id}")
    listed = viewer.get("/instances")
    assert "hunter2" not in one.text + listed.text
    assert one.json()["user_data_hidden"] is True

    mine = client.get(f"/instances/{instance_id}").json()
    assert mine["user_data"] == SECRET
    assert mine["user_data_hidden"] is False


def test_a_viewers_token_is_a_viewer_too(viewer, client):  # noqa: F811
    token = viewer.post("/auth/tokens", json={"name": "script"}).json()["token"]
    viewer.cookies.clear()
    bearer = {"Authorization": f"Bearer {token}"}

    assert viewer.get("/instances", headers=bearer).status_code == 200
    assert viewer.post("/instances/refresh", headers=bearer).status_code == 403


def test_a_viewer_can_change_its_own_password(viewer):
    response = viewer.post("/auth/password", json={
        "current_password": PASSWORD, "new_password": "another-password-1"})
    assert response.status_code == 204


def test_an_unknown_role_is_read_only(client, viewer):  # noqa: F811
    """A row written by a newer version must not become an administrator here."""
    with Session(client.db_engine) as db:
        user = db.get(User, viewer.user_id)
        user.role = "operator"
        db.add(user)
        db.commit()
    assert viewer.post("/instances/refresh").status_code == 403


def test_removing_a_viewer_ends_its_session_and_tokens(client, viewer):  # noqa: F811
    token = viewer.post("/auth/tokens", json={"name": "script"}).json()["token"]
    assert client.delete(f"/auth/users/{viewer.user_id}").status_code == 204

    assert viewer.get("/instances").status_code == 401
    viewer.cookies.clear()
    assert viewer.get(
        "/instances", headers={"Authorization": f"Bearer {token}"}).status_code == 401
    assert [u["username"] for u in client.get("/auth/users").json()] == ["owner"]


def test_the_owner_cannot_be_removed(client):  # noqa: F811
    owner = client.get("/auth/whoami").json()
    assert owner["role"] == "admin"
    assert client.delete(f"/auth/users/{owner['id']}").status_code == 409
    assert client.get("/auth/whoami").status_code == 200


def test_a_name_is_used_once(client):  # noqa: F811
    assert _add(client).status_code == 201
    assert _add(client).status_code == 409


@pytest.mark.parametrize("body", [
    {"username": "a b", "password": PASSWORD},
    {"username": "guest", "password": "short"},
])
def test_a_bad_name_or_password_is_refused(client, body):  # noqa: F811
    assert client.post("/auth/users", json=body).status_code == 422
