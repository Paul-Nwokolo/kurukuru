"""Ready-made apps (DECISIONS #93): what is asked of a guest, and believed of it."""

from __future__ import annotations

import hashlib
import re
import shutil
import socket
import subprocess

import pytest
import yaml
from sqlmodel import Session, select

from kurukuru.apps import _FETCH, APPS, AppState, cloud_config, get_app, state_in_console
from kurukuru.cli import commands_apps
from kurukuru.cloud_init import render_user_data
from kurukuru.engines import EngineRegistry
from kurukuru.engines.qemu import QemuEngine
from kurukuru.models import InstanceEvent, PortForward
from kurukuru.routers import instances as router
from kurukuru.user_data_check import check_user_data

from tests.test_cli import cli, make_cli  # noqa: F401 - fixtures
from tests.test_instances_api import client, iso_dir  # noqa: F401 - fixtures

BIG = {"cpus": 1, "memory_mb": 2048, "disk_gb": 20}


@pytest.fixture()
def says(monkeypatch):
    """What each guest has written to its console."""
    lines: dict[str, str] = {}
    monkeypatch.setattr(
        "tests.test_instances_api.FakeQemuEngine.read_console",
        lambda self, name: lines.get(name, ""),
    )
    return lines


def _launch(client, name="db", app="postgresql", **body):  # noqa: F811
    r = client.post("/instances", json={"name": name, "app": app, **body})
    assert r.status_code == 202, r.text
    return client.get(f"/instances/{r.json()['id']}").json()


def _reconcile(client):  # noqa: F811
    with Session(client.db_engine) as session:
        router.reconcile_all(session, EngineRegistry({"qemu": lambda: client.fake}))


def _state(client, instance):  # noqa: F811
    return client.get(f"/instances/{instance['id']}").json()["app_state"]


def _events(client, kind):  # noqa: F811
    with Session(client.db_engine) as session:
        return [e.summary for e in session.exec(select(InstanceEvent)).all() if e.kind == kind]


# What is sent to the guest ------------------------------------------------- #
@pytest.mark.parametrize("app", APPS, ids=lambda a: a.id)
def test_an_apps_cloud_config_has_no_mistakes_we_would_tell_a_user_about(app):
    text = "#cloud-config\n" + yaml.safe_dump(cloud_config(app, "someone"))
    assert check_user_data(text) == []


@pytest.mark.parametrize("app", APPS, ids=lambda a: a.id)
def test_an_apps_scripts_are_valid_shell(app):
    sh = shutil.which("sh")
    if sh is None:
        pytest.skip("no sh here")
    for file in cloud_config(app, "someone")["write_files"]:
        done = subprocess.run([sh, "-n"], input=file["content"].encode(), capture_output=True)
        assert done.returncode == 0, done.stderr.decode()


@pytest.mark.parametrize("app", APPS, ids=lambda a: a.id)
def test_setup_run_again_first_finishes_what_a_stop_interrupted(app):
    """apt refuses everything until dpkg has configured what it unpacked."""
    script = cloud_config(app, "someone")["write_files"][0]["content"]
    if "apt install" not in script:
        pytest.skip("installs no packages")
    assert 0 < script.index("dpkg --configure -a") < script.index("apt update")


@pytest.mark.parametrize("right", [True, False])
def test_a_download_is_kept_only_if_it_is_what_was_expected(tmp_path, right):
    sh = shutil.which("sh")
    if sh is None or shutil.which("curl") is None:
        pytest.skip("no sh or curl here")
    (tmp_path / "there").write_bytes(b"hello")
    expected = hashlib.sha256(b"hello" if right else b"other").hexdigest()
    url = (tmp_path / "there").as_uri()
    done = subprocess.run(
        [sh, "-c", f"set -eu\n{_FETCH}fetch '{url}' {expected} here"],
        cwd=tmp_path, capture_output=True,
    )
    assert (done.returncode == 0) is right, done.stderr.decode()
    assert (tmp_path / "here").exists() is right


@pytest.mark.parametrize("app", APPS, ids=lambda a: a.id)
def test_an_app_downloads_only_through_that_check(app):
    script = app.script.replace(_FETCH, "")
    assert not re.search(r"\bwget\b|curl[^\n]*https:", script)
    assert len(re.findall(r"^\s*fetch ", script, re.MULTILINE)) == len(
        re.findall(r"^\w+=[0-9a-f]{64}$", script, re.MULTILINE)
    )


def test_a_cluster_in_use_is_ready_whatever_its_web_server_answers():
    """Waiting for "not found" made setup, run again, fail once a site was there."""
    script = get_app("kubernetes").script
    assert 'curl -s -m 5 -o /dev/null "http://$address/"; do' in script
    assert "http_code" not in script


def test_a_port_below_1024_is_not_asked_for_on_this_computer(client):  # noqa: F811
    instance = _launch(client, "k8s", "kubernetes")
    forwards = client.get(f"/instances/{instance['id']}/forwards").json()
    hosts = {f["guest_port"]: f["host_port"] for f in forwards}
    assert hosts[80] >= 8080 and hosts[6443] >= 6443


def test_the_users_own_commands_run_after_the_apps():
    text = render_user_data(
        "db", public_keys=["ssh-ed25519 AAAA x"], vm_user="someone",
        custom_user_data="#cloud-config\nruncmd: [mine]\n", app=get_app("docker"),
    )
    config = yaml.safe_load(text)
    assert config["runcmd"] == [["/usr/local/sbin/app-setup"], "mine"]
    assert "APP_USER='someone'" in config["write_files"][0]["content"]
    assert config["users"]


def test_no_app_adds_nothing():
    config = yaml.safe_load(render_user_data("db", public_keys=["ssh-ed25519 AAAA x"]))
    assert "runcmd" not in config and "write_files" not in config


# What the guest says ------------------------------------------------------- #
@pytest.mark.parametrize("text, state", [
    ("", None),
    ("boot\r\nAPP-SETUP installing\r\n", AppState.INSTALLING),
    ("APP-SETUP installing\r\nnoise\r\nAPP-SETUP ready\r\n", AppState.READY),
    ("APP-SETUP ready\nAPP-SETUP failed\n", AppState.FAILED),
    ("APP-SETUP rubbish\n", None),
    ("echo APP-SETUP ready\n", None),
])
def test_the_last_whole_line_is_the_state(text, state):
    assert state_in_console(text) is state


def test_a_very_long_console_is_read_from_its_end(tmp_path, monkeypatch):
    engine = QemuEngine.__new__(QemuEngine)
    monkeypatch.setattr(QemuEngine, "_dir", lambda self, name: tmp_path / name)
    assert engine.read_console("none") == ""
    (tmp_path / "vm").mkdir()
    (tmp_path / "vm" / "qemu.log").write_bytes(b"\xff" * 3_000_000 + b"\nAPP-SETUP ready\n")
    text = engine.read_console("vm")
    assert len(text) <= 256 * 1024
    assert state_in_console(text) is AppState.READY


# Launching ----------------------------------------------------------------- #
def test_an_app_brings_its_size_and_its_port(client):  # noqa: F811
    instance = _launch(client)
    app = get_app("postgresql")
    assert (instance["memory_mb"], instance["disk_gb"]) == (app.memory_mb, app.disk_gb)
    assert (instance["app"], instance["app_state"]) == ("postgresql", "installing")
    forwards = client.get(f"/instances/{instance['id']}/forwards").json()
    assert 5432 in [f["guest_port"] for f in forwards]
    assert client.fake.forwards["db"], "the engine was never told"


def test_a_second_database_gets_the_next_port_and_its_steps_say_so(client):  # noqa: F811
    ids = [_launch(client, name)["id"] for name in ("one", "two")]
    with Session(client.db_engine) as session:
        ports = {f.instance_id: f.host_port for f in session.exec(select(PortForward)).all()}
    assert ports[ids[0]] != ports[ids[1]]
    for id_ in ids:
        steps = client.get(f"/instances/{id_}/app").json()["steps"]
        assert f"127.0.0.1:{ports[id_]}" in [s["text"] for s in steps]


def test_a_port_another_program_holds_is_passed_over(client):  # noqa: F811
    with socket.socket() as holder:
        try:
            holder.bind(("127.0.0.1", 5432))
            holder.listen()
        except OSError:
            pass  # A real PostgreSQL is there, which is the case under test.
        instance = _launch(client)
    with Session(client.db_engine) as session:
        forward = session.exec(select(PortForward)).one()
    assert forward.instance_id == instance["id"]
    assert forward.host_port > 5432


@pytest.mark.parametrize("body, says_so", [
    ({"app": "nope"}, "postgresql"),
    ({"app": "docker", "memory_mb": 1024}, "at least 2048 MB"),
    ({"app": "docker", "preset": "small"}, "at least"),
    ({"app": "docker", "iso": "some.iso"}, "built-in Ubuntu"),
])
def test_a_launch_that_could_not_work_is_refused(client, iso_dir, body, says_so):  # noqa: F811
    (iso_dir / "some.iso").write_bytes(b"x" * 2048)
    body = {**(BIG if "preset" not in body else {}), **body}
    r = client.post("/instances", json={"name": "db", **body})
    assert r.status_code == 422, r.text
    assert says_so in r.json()["detail"]
    assert client.get("/instances").json() == []


# Ready and failed ---------------------------------------------------------- #
def test_ready_is_recorded_once(client, says):  # noqa: F811
    instance = _launch(client)
    _reconcile(client)
    assert _state(client, instance) == "installing"
    says["db"] = "APP-SETUP ready\n"
    _reconcile(client)
    _reconcile(client)
    assert _state(client, instance) == "ready"
    assert _events(client, "app_ready") == ["PostgreSQL is ready"]


def test_failed_can_become_ready_and_ready_is_final(client, says):  # noqa: F811
    instance = _launch(client)
    for line, expected in (("failed", "failed"), ("ready", "ready"), ("failed", "ready")):
        says["db"] = f"APP-SETUP {line}\n"
        _reconcile(client)
        assert _state(client, instance) == expected
    assert _events(client, "app_failed") == ["PostgreSQL could not be set up"]


def test_a_stopped_vms_old_console_is_not_news(client, says):  # noqa: F811
    instance = _launch(client)
    client.post(f"/instances/{instance['id']}/stop")
    says["db"] = "APP-SETUP ready\n"
    _reconcile(client)
    assert _state(client, instance) == "installing"


def test_a_vm_without_an_app_is_never_asked(client, says):  # noqa: F811
    r = client.post("/instances", json={"name": "plain"})
    says["plain"] = "APP-SETUP ready\n"
    _reconcile(client)
    row = client.get(f"/instances/{r.json()['id']}").json()
    assert row["app"] is None and row["app_state"] is None
    assert client.get(f"/instances/{row['id']}/app").status_code == 404


def test_a_clone_has_the_app_and_a_port_of_its_own(client, says):  # noqa: F811
    instance = _launch(client)
    says["db"] = "APP-SETUP ready\n"
    _reconcile(client)
    client.post(f"/instances/{instance['id']}/stop")
    r = client.post(f"/instances/{instance['id']}/clone", json={"name": "copy"})
    assert r.status_code == 202, r.text
    copy = client.get(f"/instances/{r.json()['id']}").json()
    assert (copy["app"], copy["app_state"]) == ("postgresql", "ready")
    ports = [client.get(f"/instances/{i['id']}/forwards").json() for i in (instance, copy)]
    hosts = [f["host_port"] for rows in ports for f in rows if f["guest_port"] == 5432]
    assert len(set(hosts)) == 2


# The command line ---------------------------------------------------------- #
def test_apps_lists_them(cli):  # noqa: F811
    out = cli("apps").output
    assert all(app.id in out for app in APPS)


@pytest.mark.parametrize("state, code", [("ready", 0), ("failed", 1)])
def test_wait_waits_for_the_app_as_well(cli, monkeypatch, state, code):  # noqa: F811
    from kurukuru.cli.client import ApiClient

    real, asked = ApiClient.instance, []

    def instance(self, id_):
        row = real(self, id_)
        if row["status"] == "Running":
            asked.append(id_)
            if len(asked) > 2:
                row["app_state"] = state
        return row

    monkeypatch.setattr(ApiClient, "instance", instance)
    monkeypatch.setattr(commands_apps, "POLL_SECONDS", 0)
    result = cli("launch", "db", "--app", "postgresql", "--wait")
    assert result.exit_code == code, result.output
    assert len(asked) > 2
    if state == "failed":
        assert "could not be set up" in result.output
        # Only root can read that log.
        assert "sudo tail" in result.output


def test_wordpress_admin_address_is_served_and_checked():
    """Without its own DirectoryIndex, /wp-admin/ redirects to itself: Apache looks
    for index.html first and FallbackResource answers for it. Setup checks the
    address it tells people to open, not only the sign-in page."""
    script = get_app("wordpress").script
    directory = script[script.index("<Directory $site>"):script.index("</Directory>")]
    assert "DirectoryIndex index.php\n" in directory
    assert "http://localhost:8080/wp-admin/" in script
