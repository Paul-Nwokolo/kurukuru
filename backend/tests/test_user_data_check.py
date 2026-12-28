"""Finding mistakes in a cloud-config before a VM is launched.

Whether the rules are followed the way cloud-init follows them is measured
against cloud-init itself, by ``tools/compare_cloud_config_check.py`` on an
Ubuntu machine. These tests are about what a person is told.
"""

from __future__ import annotations

import json
import time

import pytest

from kurukuru.user_data import UserDataError, parse_user_data
from kurukuru.user_data_check import _MAX_PROBLEMS, _rules, check_user_data, rules_version

from tests.test_cli import cli, make_cli  # noqa: F401
from tests.test_instances_api import client, iso_dir  # noqa: F401

GOOD = """\
#cloud-config
packages:
  - git
  - [nginx, 1.24.0-2ubuntu7]
package_update: true
write_files:
  - path: /etc/motd
    content: |
      hello
    permissions: "0644"
runcmd:
  - [systemctl, enable, nginx]
  - echo done > /root/done
users:
  - name: deploy
    ssh_authorized_keys: [ssh-ed25519 AAAA deploy]
"""


def only(text: str):
    problems = check_user_data(text)
    assert len(problems) == 1, problems
    return problems[0]


def test_a_correct_document_has_nothing_to_report():
    assert check_user_data(GOOD) == []


@pytest.mark.parametrize("text, line, path, words", [
    ("a: &x 1\npakages: [git]\n", None, None, None),
    ("pakages:\n  - git\n", 1, "", "Did you mean 'packages'?"),
    ("write_files:\n  - path: /a\n    contents: x\n", 3, "write_files[0]", "Did you mean 'content'?"),
    ("write_files:\n  - path: /a\n    permissions: 0644\n", 3,
     "write_files[0].permissions", "Put quotes around it."),
    ("write_files:\n  - content: x\n", 2, "write_files[0]", "'path' is missing."),
    ("hostname: a\nruncmd: apt update\n", 2, "runcmd", "Should be a list, not text."),
    ("runcmd:\n", 1, "runcmd", "Has nothing in it."),
    ("users:\n  - name: a\n    expiredate: 2027-01-31\n", 3, "users[0].expiredate",
     "Put quotes around it."),
    ("users:\n  - name: a\n    expiredate: '31-01-2027'\n", 3, "users[0].expiredate",
     "Should be a date"),
    ("power_state:\n  mode: restart\n", 2, "power_state.mode", "Should be poweroff, reboot or halt."),
])
def test_a_mistake_is_named_and_placed(text, line, path, words):
    if words is None:
        assert len(check_user_data(text)) == 2  # both keys, not only the first
        return
    problem = only(text)
    assert (problem.line, problem.path) == (line, path)
    assert words in problem.message
    assert not problem.blocks_launch


def test_a_misspelled_password_setting_is_not_explained_as_something_else():
    """Users can be given a password or a random one, and the rules list both
    forms. Complaining that the type is not RANDOM would point at the wrong line."""
    problems = check_user_data(
        "chpasswd:\n  users:\n    - name: a\n      pasword: hunter2\n      type: text\n"
    )
    assert any("Did you mean 'password'?" in p.message for p in problems)
    assert not any("RANDOM" in p.message for p in problems)


def test_a_setting_given_twice_is_reported():
    """YAML keeps the last and says nothing; the first runcmd never runs."""
    problem = only("runcmd: [a]\npackages: [b]\nruncmd: [c]\n")
    assert problem.line == 3
    assert "first on line 1" in problem.message


def test_a_mistake_in_a_repeated_setting_is_placed_in_the_one_that_counts():
    wrong = [p for p in check_user_data("runcmd: [a]\nruncmd: b\n") if "a list" in p.message]
    assert [p.line for p in wrong] == [2]


@pytest.mark.parametrize("users", ["bob", "{bob: {}}", "null"])
def test_replacing_the_login_is_reported(users):
    """Lists are added to; anything else replaces ours (DECISIONS #16), and the
    VM comes up with no way in."""
    assert any("kurukuru ssh" in p.message for p in check_user_data(f"users: {users}\n"))


def test_a_jinja_template_is_reported():
    assert "Jinja" in only("## template: jinja\nhostname: a\n").message


@pytest.mark.parametrize("text, line, words", [
    ("", None, "empty"),
    ("\n\npackages:\n\t- git\n", 4, "tab"),
    ("a: 1\nb: [\n", 3, "Not valid YAML"),
    ("- git\n", None, "mapping"),
    ("#!/bin/bash\necho hi\n", 1, "runcmd"),
    ("#!/bin/bash\nset -e\nx: y\n", 1, "runcmd"),
    ("a: 2026-13-45\n", None, "date or number"),
    ("a: " + "9" * 5000 + "\n", None, "date or number"),
    ("a: " + "[" * 3000, None, "nested too deeply"),
], ids=["empty", "tab", "unclosed", "list", "script", "script with a colon", "bad date",
        "huge number", "nested"])
def test_what_cannot_be_read_blocks_a_launch(client, text, line, words):  # noqa: F811
    problem = only(text)
    assert problem.blocks_launch
    assert problem.line == line
    assert words in problem.message
    if text:  # an empty one means "none given" to a launch
        response = client.post("/instances", json={"name": "web-01", "user_data": text})
        assert response.status_code == 422, response.text


def test_an_indented_document_is_read_as_it_is_written():
    """Stripping the text first took the indent off its first line only."""
    assert parse_user_data("\n  packages: [a]\n  runcmd: [b]\n") == {
        "packages": ["a"], "runcmd": ["b"]}
    with pytest.raises(UserDataError) as caught:
        parse_user_data("\n\n\na: [\n")
    assert caught.value.line == 5


def test_no_value_is_ever_repeated():
    """Values hold passwords, and messages end up in terminals and CI logs."""
    secret = "hunter2-correct-horse"
    text = (
        f"password: [{secret}]\nchpasswd: {secret}\nwrite_files: {secret}\n"
        f"users:\n  - name: a\n    passwd: [{secret}]\n    uid: [{secret}]\n"
        f"runcmd: {secret}\nssh_pwauth: {secret}\nbootcmd: {secret}\n"
        f"runcmd: {secret}\npower_state: {{mode: {secret}, delay: {secret}}}\n"
    )
    problems = check_user_data(text)
    assert len(problems) >= 9
    assert secret not in str(problems)


@pytest.mark.parametrize("text", [
    # Aliases: a few kilobytes that stand for tens of millions of commands.
    "x: &a [" + "p, " * 50 + "p]\ny: &b [" + "*a, " * 5000 + "*a]\n"
    "bootcmd: [" + "*b, " * 5000 + "*b]\n",
    "runcmd: &a [*a]\n",
    "packages: [" + ", ".join(f"p{i}" for i in range(20000)) + "]\n",
    "\n".join(f"unknown{i}: 1" for i in range(3000)),
], ids=["aliases", "recursive", "long list", "many mistakes"])
def test_a_hostile_document_is_answered_quickly(text):
    started = time.monotonic()
    problems = check_user_data(text)
    assert time.monotonic() - started < 20
    assert len(problems) <= _MAX_PROBLEMS


def test_a_document_too_large_to_finish_says_so():
    text = ("x: &b [" + "a, " * 5000 + "a]\nruncmd: [" + "*b, " * 5000 + "*b]\n")
    assert any("too large to check" in p.message for p in check_user_data(text))


def test_every_rule_in_the_file_is_one_the_checker_knows():
    """An unknown keyword would be skipped, and mistakes with it."""
    from kurukuru.user_data_check import _Checker

    def walk(rule):
        for keyword, value in rule.items():
            if keyword != "$defs":
                assert hasattr(_Checker, f"_{keyword.lstrip('$')}"), keyword
            if keyword in ("properties", "patternProperties", "$defs"):
                for inner in value.values():
                    walk(inner)
            elif isinstance(value, dict):
                walk(value)
            elif isinstance(value, list) and keyword in ("oneOf", "anyOf", "allOf"):
                for inner in value:
                    walk(inner)

    walk(_rules()["schema"])


# --------------------------------------------------------------------------- #
# API
# --------------------------------------------------------------------------- #
def test_the_api_reports_problems_and_launches_nothing(client):  # noqa: F811
    response = client.post("/user-data/check", json={"user_data": "pakages: [git]\n"})
    assert response.status_code == 200
    body = response.json()
    assert body["cloud_init_version"] == rules_version()
    assert body["problems"] == [{
        "message": "'pakages' is not a cloud-init setting. Did you mean 'packages'?",
        "line": 1, "path": "", "blocks_launch": False,
    }]
    assert client.get("/instances").json() == []


def test_a_launch_goes_ahead_with_a_setting_the_rules_do_not_know(client):  # noqa: F811
    """The guest's cloud-init may be newer than these rules."""
    response = client.post(
        "/instances", json={"name": "web-01", "user_data": "brand_new_setting: 1\n"})
    assert response.status_code == 202, response.text


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def test_the_cli_checks_a_file(cli, tmp_path):  # noqa: F811
    file = tmp_path / "setup.yaml"
    file.write_text(GOOD, encoding="utf-8")
    result = cli("check-user-data", str(file))
    assert result.exit_code == 0, result.output
    assert "No problems found" in result.stdout

    file.write_text("runcmd: apt update\n", encoding="utf-8")
    result = cli("check-user-data", str(file))
    assert result.exit_code == 6
    assert "line 1, runcmd: Should be a list, not text." in result.stdout


def test_the_cli_reads_standard_input_and_prints_json(cli):  # noqa: F811
    result = cli("check-user-data", "-", "--json", input="write_files: [{content: a}]\n")
    assert result.exit_code == 6
    assert json.loads(result.stdout)["problems"][0]["path"] == "write_files[0]"


def test_a_launch_from_the_cli_sends_the_file_and_warns(cli, tmp_path):  # noqa: F811
    file = tmp_path / "setup.yaml"
    text = "pakages: [git]\n"
    file.write_bytes(text.encode())
    result = cli("launch", "web-one", "--user-data", str(file), "--json")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["user_data"] == text
    assert "Did you mean 'packages'?" in result.stderr


def test_a_launch_from_the_cli_is_refused_when_the_file_cannot_be_read(cli, tmp_path):  # noqa: F811
    file = tmp_path / "setup.yaml"
    file.write_text("a: [\n", encoding="utf-8")
    assert cli("launch", "web-one", "--user-data", str(file)).exit_code == 6
    file.write_text(GOOD, encoding="utf-16")
    result = cli("launch", "web-one", "--user-data", str(file))
    assert result.exit_code == 2
    assert "UTF-16" in result.stderr
    assert cli("launch", "web-one", "--user-data", str(tmp_path / "none")).exit_code == 2
    assert json.loads(cli("ls", "--json").stdout) == []
