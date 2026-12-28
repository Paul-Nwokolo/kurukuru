"""``--project`` confines every command, and ``kurukuru cp`` (DECISIONS #92)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kurukuru.cli import commands_instances as module

from tests.test_cli import cli, launch, make_cli  # noqa: F401 - fixtures


@pytest.fixture()
def two(cli):  # noqa: F811
    """The user's own machine, and one filed under the project ``claude``."""
    assert cli("projects", "create", "claude").exit_code == 0
    launch(cli, "mine")
    result = cli("--project", "claude", "launch", "theirs", "--wait")
    assert result.exit_code == 0, result.output
    return cli


@pytest.mark.parametrize("command", [
    ["rm", "mine", "--yes"], ["stop", "mine"], ["start", "mine"], ["show", "mine"],
    ["ssh", "mine"], ["cp", "mine:x", "."], ["console", "mine", "--print"],
    ["snapshot", "ls", "mine"], ["net", "forwards", "mine"], ["events", "mine"],
], ids=lambda c: c[0])
def test_a_command_in_a_project_cannot_name_a_machine_outside_it(two, command):
    result = two("--project", "claude", *command)
    assert result.exit_code == 4, result.output
    assert "in project 'claude'" in " ".join(result.output.split())
    assert "Running" in two("show", "mine").output


def test_an_id_does_not_get_around_the_project(two):
    mine = json.loads(two("show", "mine", "--json").stdout)
    assert two("--project", "claude", "rm", mine["id"], "--yes").exit_code == 4


def test_a_command_in_a_project_finds_its_own_machines(two):
    assert two("--project", "claude", "rm", "theirs", "--yes").exit_code == 0


def test_a_project_that_does_not_exist_stops_the_command(two):
    assert two("--project", "claud", "rm", "mine", "--yes").exit_code == 4
    assert "Running" in two("show", "mine").output


@pytest.fixture()
def ran(monkeypatch):
    """What cp would run, and where, in place of running it."""
    calls = []
    monkeypatch.setattr(module, "_exec", lambda command, cwd=None: calls.append((command, cwd)))
    monkeypatch.setattr(module, "wait_for_ssh_service", lambda *a, **k: True)
    return calls


def test_cp_in_uses_the_machines_port_and_never_gives_scp_a_drive_letter(two, ran, tmp_path):
    (tmp_path / "notes.txt").write_text("hello")
    result = two("cp", str(tmp_path / "notes.txt"), "mine:/tmp/")
    assert result.exit_code == 0, result.output
    [(command, cwd)] = ran
    port = json.loads(two("show", "mine", "--json").stdout)["ssh_port"]
    assert command[0] == "scp"
    assert command[command.index("-P") + 1] == str(port) and "-p" not in command
    assert command[-2] == "./notes.txt" and command[-1].endswith(":/tmp/")
    assert Path(cwd) == tmp_path


def test_cp_out_into_a_folder_and_to_a_new_name(two, ran, tmp_path):
    assert two("cp", "mine:out.txt", str(tmp_path)).exit_code == 0
    assert two("cp", "mine:", str(tmp_path / "home"), "-r").exit_code == 0
    (first, where), (second, _) = ran
    assert first[-2].endswith(":out.txt") and first[-1] == "." and Path(where) == tmp_path
    assert second[-2].endswith(":.") and second[-1] == "./home" and "-r" in second


def test_cp_refuses_what_cannot_work_before_connecting(two, ran, tmp_path):
    for arguments, code in [
        (["a.txt", "b.txt"], 6),
        (["mine:a", "mine:b"], 6),
        ([str(tmp_path / "missing"), "mine:"], 4),
        ([str(tmp_path), "mine:"], 6),
        (["mine:a", str(tmp_path / "no" / "such")], 4),
    ]:
        assert two("cp", *arguments).exit_code == code, arguments
    assert ran == []


def test_a_drive_letter_is_not_a_machine(monkeypatch):
    # Not by patching os.name, which pathlib also reads.
    assert module._instance_path("web:/etc") == ("web", "/etc")
    assert module._instance_path("web:") == ("web", "")
    assert module._instance_path("./web:x") is None
    if module.os.name == "nt":
        assert module._instance_path("C:/notes.txt") is None
