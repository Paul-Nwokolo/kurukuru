"""``kurukuru up`` and ``down``: several machines from one file (DECISIONS #98)."""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from kurukuru.cli import commands_machines as module
from kurukuru.cli import support
from kurukuru.cli.errors import CliError
from kurukuru.cloud_init import _name_peers, render_user_data
from kurukuru.config import get_settings
from tests.test_cli import (  # noqa: F401 - fixtures
    FailingEngine, cli, cli_app, launch, make_cli, runner, use_client,
)

SHOP = """\
machines:
  db:
    memory: 1G
    ports: [15432:5432]
  web:
    cpus: 2
    disk: 8G
    user-data: web.yaml
    ports:
      - 18080:80
      - 1553:53/udp
"""


@pytest.fixture()
def shop(tmp_path, monkeypatch):
    folder = tmp_path / "shop"
    folder.mkdir()
    (folder / "web.yaml").write_text("#cloud-config\npackages: [nginx]\n")
    (folder / "kurukuru.yaml").write_text(SHOP)
    monkeypatch.chdir(folder)
    monkeypatch.setattr(support, "POLL_SECONDS", 0)
    return folder


def rows(cli, *scope) -> dict[str, dict]:  # noqa: F811
    result = cli(*scope, "ls", "--json")
    assert result.exit_code == 0, result.output
    return {row["name"]: row for row in json.loads(result.stdout)}


def forwards(cli, name) -> set:  # noqa: F811
    listed = json.loads(cli("net", "forwards", name, "--json").stdout)
    return {(f["host_port"], f["guest_port"], f["protocol"]) for f in listed if not f["derived"]}


# --------------------------------------------------------------------------- #
# up
# --------------------------------------------------------------------------- #
def test_up_makes_what_the_file_says_in_a_project_named_after_the_folder(cli, shop):  # noqa: F811
    result = cli("up")
    assert result.exit_code == 0, result.output
    made = rows(cli, "--project", "shop")
    assert set(made) == {"db", "web"}
    assert {r["status"] for r in made.values()} == {"Running"}
    assert made["db"]["memory_mb"] == 1024
    assert (made["web"]["cpus"], made["web"]["disk_gb"]) == (2, 8)
    assert "nginx" in made["web"]["user_data"]
    assert forwards(cli, "db") == {(15432, 5432, "tcp")}
    assert forwards(cli, "web") == {(18080, 80, "tcp"), (1553, 53, "udp")}
    assert "127.0.0.1:18080 -> 80" in result.output


def test_up_again_changes_nothing(cli, shop):  # noqa: F811
    cli("up")
    before = rows(cli)
    result = cli("up")
    assert result.exit_code == 0, result.output
    assert "aunching" not in result.output, "nothing was launched"
    assert {n: r["id"] for n, r in rows(cli).items()} == {n: r["id"] for n, r in before.items()}
    assert len(forwards(cli, "web")) == 2


def test_up_makes_a_missing_machine_and_starts_a_stopped_one(cli, shop):  # noqa: F811
    cli("up")
    before = rows(cli)
    cli("rm", "web", "--yes")
    cli("stop", "db")
    assert cli("up").exit_code == 0
    after = rows(cli)
    assert after["db"]["id"] == before["db"]["id"] and after["db"]["status"] == "Running"
    assert after["web"]["id"] != before["web"]["id"]


def test_a_changed_size_is_said_and_not_applied(cli, shop):  # noqa: F811
    cli("up")
    (shop / "kurukuru.yaml").write_text(SHOP.replace("memory: 1G", "memory: 2G"))
    result = cli("up")
    assert result.exit_code == 0
    assert "db already exists with another memory" in " ".join(result.output.split())
    assert rows(cli)["db"]["memory_mb"] == 1024


def test_a_machine_of_that_name_elsewhere_is_not_taken_over(cli, shop):  # noqa: F811
    launch(cli, "web")
    cli("projects", "create", "shop")
    result = cli("up")
    assert result.exit_code == 5, result.output
    assert set(rows(cli)) == {"web"}, "nothing may be launched"
    # And down, which has nothing of its own, leaves it alone too.
    assert cli("down", "--remove", "--yes").exit_code == 0
    assert rows(cli)["web"]["status"] == "Running"


def test_a_scoped_command_stays_in_its_project(cli, shop):  # noqa: F811
    cli("projects", "create", "claude")
    assert cli("--project", "claude", "up").exit_code == 0
    assert set(rows(cli, "--project", "claude")) == {"db", "web"}
    assert "shop" not in cli("projects", "ls").output


def test_a_misspelled_image_stops_it_before_the_first_launch(cli, shop):  # noqa: F811
    (shop / "kurukuru.yaml").write_text("machines:\n  db:\n  web: {image: debain}\n")
    assert cli("up").exit_code == 4
    assert rows(cli) == {}


def test_a_refusal_half_way_names_the_machine_and_what_went_ahead(cli, shop):  # noqa: F811
    (shop / "kurukuru.yaml").write_text("machines:\n  db:\n  web: {cpus: 4000}\n")
    result = cli("up")
    assert result.exit_code == 6
    said = " ".join(result.output.split())
    assert "web: " in said and "db went ahead" in said


def test_one_machine_that_fails_is_reported_and_blocks_the_next_up(make_cli, shop):  # noqa: F811
    http, _ = make_cli(FailingEngine())

    def broken(*args):
        with use_client(http):
            return runner.invoke(cli_app, list(args))

    result = broken("up")
    assert result.exit_code == 1, result.output
    assert "No space left" in result.output
    assert broken("up").exit_code == 5
    assert broken("down", "--remove", "--yes").exit_code == 0
    assert rows(broken) == {}


def test_json_is_only_json(cli, shop):  # noqa: F811
    result = cli("up", "--json")
    listed = json.loads(result.stdout)
    assert [r["name"] for r in listed] == ["db", "web"] and listed[1]["forwards"]


# --------------------------------------------------------------------------- #
# down
# --------------------------------------------------------------------------- #
def test_down_stops_and_remove_destroys_only_the_files_machines(cli, shop):  # noqa: F811
    launch(cli, "mine")
    cli("up")
    assert cli("down").exit_code == 0
    after = rows(cli)
    assert after["db"]["status"] == after["web"]["status"] == "Stopped"
    assert after["mine"]["status"] == "Running"

    refused = cli("down", "--remove")
    assert refused.exit_code == 2 and "db" in rows(cli), "no terminal to ask in"
    assert cli("down", "--remove", "--yes").exit_code == 0
    assert set(rows(cli)) == {"mine"}
    assert "Nothing to do" in cli("down").output


# --------------------------------------------------------------------------- #
# The file
# --------------------------------------------------------------------------- #
def test_ports_are_read_as_written(shop):
    """YAML reads 2222:22 as 133342, a time in base 60."""
    (shop / "f.yaml").write_text("machines:\n  web:\n    ports: [2222:22]\n")
    assert module.read_machines("f.yaml").machines[0].ports == [(2222, 22, "tcp")]


@pytest.mark.parametrize("text, said", [
    ("machines:\n  web: {memroy: 2G}\n", "Did you mean 'memory'?"),
    ("machine:\n  web:\n", "needs a 'machines:' section"),
    ("machines: {}\n", "there are none"),
    ("machines:\n  Web:\n", "lowercase"),
    ("machines:\n  web:\n  web:\n", "line 3: 'web' is given twice"),
    ("machines:\n  web: {ports: [80]}\n", "such as 8080:80"),
    ("machines:\n  web: {ports: ['70000:80']}\n", "such as 8080:80"),
    ("machines:\n  web: {memory: lots}\n", "not a size"),
    ("machines:\n  web: {cpus: two}\n", "not a number"),
    ("machines:\n  web: {app: }\n", "needs a value"),
    ("machines:\n  web: {user-data: none.yaml}\n", "Cannot read"),
    ("machines:\n  web: [a]\n", "lines of their own"),
    ("machines:\n  db: {ports: ['1:1']}\n  web: {ports: ['1:2']}\n", "already given to db"),
    ("machines:\n  web: {a\n", "line"),
    ("project: []\nmachines:\n  web:\n", "project"),
])
def test_a_mistake_in_the_file_is_named(shop, text, said):
    (shop / "f.yaml").write_text(text)
    with pytest.raises(CliError) as caught:
        module.read_machines("f.yaml")
    assert said in caught.value.message


def test_every_mistake_is_listed_at_once(shop):
    (shop / "f.yaml").write_text("machines:\n  a: {cpus: x}\n  web: {ram: 1}\n")
    with pytest.raises(CliError) as caught:
        module.read_machines("f.yaml")
    assert "3 problems" in caught.value.message


def test_without_a_file_it_says_which_one_it_looked_for(cli, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.chdir(tmp_path)
    result = cli("up")
    assert result.exit_code == 2 and "kurukuru.yaml" in result.output


# --------------------------------------------------------------------------- #
# Names that reach each other
# --------------------------------------------------------------------------- #
def test_each_machine_is_told_the_others_names(cli, shop, monkeypatch):  # noqa: F811
    import kurukuru.routers.instances as instances_module

    told = {}
    build = instances_module.build_cloud_init
    monkeypatch.setattr(
        instances_module, "build_cloud_init",
        lambda name, *a, **k: told.update({name: k["peers"]}) or build(name, *a, **k))
    assert cli("up").exit_code == 0
    assert told == {"db": ["web"], "web": ["db"]}


def test_the_names_are_in_the_setup_beside_the_users_own_bootcmd():
    text = render_user_data(
        "web", get_settings(), public_keys=["ssh-ed25519 AAAA"], peers=["db"],
        custom_user_data="#cloud-config\nbootcmd: [echo mine]\n")
    assert "10.0.2.2 db" in text and "echo mine" in text
    assert "bootcmd" not in render_user_data("web", get_settings(), public_keys=["k"])


@pytest.mark.skipif(not shutil.which("bash"), reason="needs a shell")
def test_a_name_is_added_once_and_not_mistaken_for_part_of_another(tmp_path):
    hosts = tmp_path / "hosts"
    hosts.write_text("127.0.1.1 my-db db-2\n", newline="\n")
    command = _name_peers(["db", "db-2"]).replace("/etc/hosts", "hosts")
    for _ in range(2):
        subprocess.run([shutil.which("bash"), "-c", command], cwd=tmp_path, check=True)
    assert hosts.read_text() == "127.0.1.1 my-db db-2\n10.0.2.2 db\n"


@pytest.mark.parametrize("name", ["a'; reboot #", "Web", "", "a b"])
def test_what_is_not_a_machine_name_is_refused(cli, name):  # noqa: F811
    from kurukuru.models import InstanceCreate

    with pytest.raises(ValueError):
        InstanceCreate(name="web", peers=[name])
