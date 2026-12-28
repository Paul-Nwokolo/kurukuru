"""The Claude plugin only tells Claude to run commands that exist, confined.

A renamed option would leave the plugin teaching something that fails, and a
missing ``--project claude`` would let Claude name the user's own machines.
"""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path

import pytest
import typer

from kurukuru.cli.main import app

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "plugins" / "kurukuru"
SKILL = (PLUGIN / "skills" / "sandbox" / "SKILL.md").read_text(encoding="utf-8")
_, FRONT, BODY = SKILL.split("---\n", 2)

#: Commands that name no machine, so there is nothing to confine.
UNSCOPED = {"capacity", "projects", "auth", "cp --help"}

COMMANDS = sorted(
    {line for block in re.findall(r"```\n(.*?)```", BODY, re.S) for line in block.splitlines()}
    | {" ".join(c.split()) for c in re.findall(r"`(kurukuru [^`]+)`", BODY)}
)


def test_the_commands_were_found():
    assert len(COMMANDS) > 12


@pytest.mark.parametrize("command", COMMANDS)
def test_every_command_in_the_skill_is_one_the_cli_accepts(command):
    words = shlex.split(command)[1:]
    if words[:2] == ["--project", "claude"]:
        words = words[2:]
    else:
        assert {words[0], " ".join(words[:2])} & UNSCOPED, f"not confined: {command}"
    if "--help" in words:
        words.remove("--help")
        assert words[0] in typer.main.get_command(app).commands
        return
    group = typer.main.get_command(app)
    while hasattr(group, "commands"):
        group = group.commands[words.pop(0)]
    group.make_context(group.name, words)  # exits on an option it does not have


def test_what_runs_without_asking_is_confined_and_cannot_reach_this_computer():
    rules = re.findall(r"- (?:Bash|PowerShell)\((.+)\)", FRONT)
    assert rules
    for rule in rules:
        words = rule.split()
        if words[1:3] == ["--project", "claude"]:
            # launch takes memory; ssh and cp can reach the user's files.
            assert words[3] in {"ls", "show", "start", "stop", "rm", "snapshot"}, rule
        else:
            assert rule in {
                "kurukuru projects create claude *", "kurukuru projects ls *",
                "kurukuru capacity *", "kurukuru cp --help",
            }, rule


def test_the_marketplace_lists_the_plugin_under_its_own_name():
    market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text("utf-8"))
    manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text("utf-8"))
    [entry] = market["plugins"]
    assert entry["name"] == manifest["name"]
    assert (ROOT / entry["source"]).resolve() == PLUGIN.resolve()
