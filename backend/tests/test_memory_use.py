"""The memory figures: the program's own, and the VMs', never mixed."""

from __future__ import annotations

import os
from types import SimpleNamespace

import psutil
import pytest
from sqlmodel import Session

from kurukuru import host_capacity
from kurukuru.cli.client import ApiClient
from kurukuru.models import Instance, InstanceStatus

from tests.test_cli import HEALTHY_DIAGNOSTICS, cli, make_cli  # noqa: F401
from tests.test_instances_api import client, iso_dir  # noqa: F401

MB = 1024**2


def _fake_processes(monkeypatch, table: dict[int, tuple[str, int]]) -> None:
    real = psutil.Process

    def process(pid=None):
        if pid is None:
            return real(os.getpid())
        if pid not in table:
            raise psutil.NoSuchProcess(pid)
        name, rss = table[pid]
        return SimpleNamespace(name=lambda: name, memory_info=lambda: SimpleNamespace(rss=rss))

    monkeypatch.setattr(host_capacity.psutil, "Process", process)


def _add(client, name, pid, status=InstanceStatus.RUNNING):  # noqa: F811
    with Session(client.db_engine) as db:
        db.add(Instance(name=name, pid=pid, status=status, engine="qemu"))
        db.commit()


def test_only_live_qemu_processes_of_running_vms_are_counted(client, monkeypatch):  # noqa: F811
    _fake_processes(monkeypatch, {
        101: ("qemu-system-x86_64.exe", 700 * MB),
        102: ("qemu-system-x86_64", 300 * MB),
        103: ("chrome.exe", 5000 * MB),     # a pid the OS has given to something else
        104: ("qemu-system-x86_64", 900 * MB),
    })
    _add(client, "a", 101)
    _add(client, "b", 102)
    _add(client, "reused", 103)
    _add(client, "stopped", 104, InstanceStatus.STOPPED)
    _add(client, "gone", 105)
    _add(client, "never", None)

    memory = client.get("/diagnostics").json()["memory"]

    assert (memory["vm_bytes"], memory["vm_count"]) == (1000 * MB, 2)
    assert 20 * MB < memory["kurukuru_bytes"] < 2000 * MB


def test_a_figure_that_cannot_be_measured_is_not_invented(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(host_capacity, "psutil", None)
    response = client.get("/diagnostics")
    assert response.status_code == 200
    assert response.json()["memory"] is None


@pytest.mark.parametrize("vms,expected", [
    ((0, 0), "no VMs running"),
    ((512 * MB, 1), "1 running VM uses 512.0 MB"),
    ((2048 * MB, 3), "3 running VMs use 2.0 GB"),
])
def test_doctor_says_it_in_words(cli, monkeypatch, vms, expected):  # noqa: F811
    memory = {"kurukuru_bytes": 110 * MB, "vm_bytes": vms[0], "vm_count": vms[1]}
    monkeypatch.setattr(
        ApiClient, "diagnostics", lambda self: {**HEALTHY_DIAGNOSTICS, "memory": memory})
    flat = " ".join(cli("doctor").output.split())
    assert "itself uses 110.0 MB" in flat
    assert expected in flat


def test_doctor_is_silent_about_a_backend_that_does_not_say(cli, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ApiClient, "diagnostics", lambda self: HEALTHY_DIAGNOSTICS)
    assert "itself uses" not in cli("doctor").output
