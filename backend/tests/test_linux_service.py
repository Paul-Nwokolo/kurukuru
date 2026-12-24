"""The systemd user unit and the steps that install it.

The unit text and every systemctl call are checked here with a fake runner,
so this runs on any OS. Whether systemd actually starts, restarts and survives
logout with it is the WSL live check (PORTABILITY, Phase 18) — these tests say
what is asked of systemd, not what systemd does.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from kurukuru import linux_service as svc


class FakeSystemctl:
    def __init__(self, fail_on: str | None = None):
        self.calls: list[list[str]] = []
        self.fail_on = fail_on

    def __call__(self, command, **kwargs):
        assert kwargs.get("timeout"), "every systemctl call carries a timeout"
        assert isinstance(command, list), "an argument list, never a shell string"
        self.calls.append(command)
        failed = self.fail_on is not None and self.fail_on in command
        return subprocess.CompletedProcess(command, 1 if failed else 0,
                                           stdout="active\n", stderr="boom" if failed else "")


@pytest.fixture(autouse=True)
def no_real_home(tmp_path: Path, monkeypatch):
    """Every fallback to the home directory lands in tmp_path.

    The first version of these tests wrote a unit file into the developer's
    real ~/.config/systemd/user — a "relative" XDG_CONFIG_HOME check that
    called a Windows path relative fell back to Path.home(). The fix is in
    unit_dir; this makes the class of mistake unable to reach a real home again.
    """
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    return fake_home


@pytest.fixture()
def env(tmp_path: Path) -> dict[str, str]:
    config = tmp_path / "config"
    assert svc.unit_dir({"XDG_CONFIG_HOME": str(config)}).is_relative_to(tmp_path)
    return {"XDG_CONFIG_HOME": str(config)}


def test_the_unit_keeps_vms_alive_across_a_restart():
    """systemd's default KillMode=control-group would kill every QEMU in the
    service's cgroup on stop, restart or upgrade. VMs are designed to outlive
    the backend; this is what lets them."""
    unit = svc.render_unit("/home/ada/.local/bin/kurukuru")
    assert "\nKillMode=process\n" in unit
    assert "\nExecStart=/home/ada/.local/bin/kurukuru serve\n" in unit
    assert "\nWantedBy=default.target\n" in unit
    assert "\nRestart=on-failure\n" in unit


def test_the_unit_needs_an_absolute_executable():
    """A user manager's PATH is not the login shell's; ~/.local/bin, where
    pipx puts kurukuru, is usually not on it."""
    with pytest.raises(svc.ServiceError, match="absolute path"):
        svc.render_unit("kurukuru")


def test_the_unit_goes_where_systemd_looks(env, no_real_home):
    assert svc.unit_dir(env) == Path(env["XDG_CONFIG_HOME"]) / "systemd" / "user"
    assert svc.unit_dir({"XDG_CONFIG_HOME": "relative"}) == no_real_home / ".config" / "systemd" / "user"


def test_install_writes_reloads_enables_and_restarts(env):
    fake = FakeSystemctl()
    plan = svc.install("/opt/kk/bin/kurukuru", environ=env, runner=fake)

    assert plan.unit_path.read_text(encoding="utf-8") == svc.render_unit("/opt/kk/bin/kurukuru")
    assert b"\r" not in plan.unit_path.read_bytes()
    assert fake.calls == [
        ["systemctl", "--user", "daemon-reload"],
        ["systemctl", "--user", "enable", svc.UNIT_NAME],
        # restart, not start: after an upgrade the running backend is the old code.
        ["systemctl", "--user", "restart", svc.UNIT_NAME],
    ]


def test_reinstalling_is_idempotent_and_reports_a_change(env):
    svc.install("/opt/kk/bin/kurukuru", environ=env, runner=FakeSystemctl())
    again = svc.plan_install("/opt/kk/bin/kurukuru", environ=env)
    moved = svc.plan_install("/home/ada/.local/bin/kurukuru", environ=env)

    assert again.replaces and again.unchanged
    assert moved.replaces and not moved.unchanged


def test_a_failing_systemctl_step_says_what_systemctl_said(env):
    with pytest.raises(svc.ServiceError, match="boom"):
        svc.install("/opt/kk/bin/kurukuru", environ=env, runner=FakeSystemctl(fail_on="enable"))


def test_uninstall_removes_the_unit_and_nothing_else(env, tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    (state / "kurukuru.db").write_bytes(b"precious")
    svc.install("/opt/kk/bin/kurukuru", environ=env, runner=FakeSystemctl())
    fake = FakeSystemctl()

    assert svc.uninstall(environ=env, runner=fake) is True
    assert not (svc.unit_dir(env) / svc.UNIT_NAME).exists()
    assert ["systemctl", "--user", "disable", "--now", svc.UNIT_NAME] in fake.calls
    assert (state / "kurukuru.db").read_bytes() == b"precious"


def test_uninstalling_nothing_is_not_an_error(env):
    fake = FakeSystemctl()
    assert svc.uninstall(environ=env, runner=fake) is False
    assert fake.calls == []


def test_no_systemctl_is_reported_as_no_systemd(env):
    def missing(command, **kwargs):
        raise FileNotFoundError(command[0])

    with pytest.raises(svc.ServiceError, match="does not run systemd"):
        svc.systemctl("daemon-reload", runner=missing)


# --------------------------------------------------------------------------- #
# VMs at user-manager teardown (PORTABILITY findings 30 and 32)
# --------------------------------------------------------------------------- #
def _says(state: str):
    def run(command, **kwargs):
        assert command == ["systemctl", "--user", "is-system-running"]
        # systemctl exits non-zero for every state but "running".
        return subprocess.CompletedProcess(command, 0 if state == "running" else 1,
                                           stdout=f"{state}\n", stderr="")
    return run


class FakeEngine:
    def __init__(self, statuses: dict[str, str], fails: tuple[str, ...] = ()):
        from kurukuru.engines.base import InstanceInfo
        from kurukuru.models import InstanceStatus

        self.fails = fails
        self.stopped: list[str] = []
        self.infos = {
            name: InstanceInfo(name=name, status=InstanceStatus(status), ip_address=None, exists=True)
            for name, status in statuses.items()
        }

    def list_instances(self):
        return self.infos

    def stop_instance(self, name):
        if name in self.fails:
            raise RuntimeError("no monitor")
        self.stopped.append(name)


@pytest.mark.parametrize("state", ["running", "degraded", "starting", "offline", "unknown", ""])
def test_an_ordinary_stop_leaves_vms_alone(state):
    """`kurukuru restart` and every upgrade stop the unit. If that powered VMs
    off, KillMode=process would be protecting nothing."""
    def no_engine():
        raise AssertionError("the engine must not even be built")

    assert svc.stop_vms_if_manager_is_stopping(
        runner=_says(state), engine_factory=no_engine) is None


def test_no_answer_from_systemd_counts_as_an_ordinary_stop():
    def absent(command, **kwargs):
        raise FileNotFoundError("systemctl")

    def hangs(command, **kwargs):
        raise subprocess.TimeoutExpired(command, 30)

    assert svc.manager_is_stopping(runner=absent) is False
    assert svc.manager_is_stopping(runner=hangs) is False


def test_teardown_shuts_down_every_running_vm_and_only_those():
    engine = FakeEngine({"web": "Running", "db": "Running", "old": "Stopped"}, fails=("db",))
    stopped = svc.stop_vms_if_manager_is_stopping(
        runner=_says("stopping"), engine_factory=lambda: engine)

    assert engine.stopped == ["web"]
    assert stopped == ["web"], "a VM that could not be stopped is not claimed as stopped"


def test_the_unit_calls_the_teardown_and_leaves_it_time():
    unit = svc.render_unit("/home/ada/.local/bin/kurukuru")
    assert "\nExecStop=/home/ada/.local/bin/kurukuru service stop-vms-at-teardown\n" in unit
    assert f"\nTimeoutStopSec={svc.UNIT_STOP_TIMEOUT_SECONDS}\n" in unit
    # ACPI grace, then _force_off's terminate (5 s) and wait (10 s), inside the
    # unit's limit; and that inside what user@.service is given.
    assert svc.TEARDOWN_ACPI_SECONDS + 15 < svc.UNIT_STOP_TIMEOUT_SECONDS < svc.MANAGER_STOP_SECONDS


def test_the_command_the_unit_names_exists():
    from typer.testing import CliRunner

    from kurukuru.cli.main import app

    result = CliRunner().invoke(app, ["service", "stop-vms-at-teardown", "--help"])
    assert result.exit_code == 0


def test_status_recognises_a_unit_from_before_the_teardown(env):
    plan = svc.install("/opt/kk/bin/kurukuru", environ=env, runner=FakeSystemctl())
    assert svc.status(environ=env, runner=FakeSystemctl())["stops_vms_at_teardown"] is True

    old = "\n".join(l for l in plan.content.splitlines() if not l.startswith("ExecStop"))
    plan.unit_path.write_text(old, encoding="utf-8")
    assert svc.status(environ=env, runner=FakeSystemctl())["stops_vms_at_teardown"] is False


@pytest.mark.parametrize("shown, expected", [
    ("KURUKURU_STATE_DIR=/srv/kurukuru/state OTHER=1", "/srv/kurukuru/state"),
    ('"KURUKURU_STATE_DIR=/srv/my state"', "/srv/my state"),
    ("OTHER=1", None),
    ("", None),
])
def test_the_services_own_state_dir_is_read_from_systemd(shown, expected):
    def run(command, **kwargs):
        return subprocess.CompletedProcess(command, 0, stdout=shown + "\n", stderr="")

    assert svc.unit_state_dir(runner=run) == expected


# --------------------------------------------------------------------------- #
# The user manager's own stop limit (PORTABILITY finding 42)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("shown, seconds", [
    ("5s\n", 5), ("2min", 120), ("1min 30s", 90), ("500ms", 0.5),
    ("infinity", float("inf")), ("", None), ("soon", None),
])
def test_systemds_durations_are_understood(shown, seconds):
    assert svc.parse_timespan(shown) == seconds


def test_the_limit_is_read_from_the_system_manager():
    def run(command, **kwargs):
        assert "--user" not in command and "user@1000.service" in command
        return subprocess.CompletedProcess(command, 0, stdout="5s\n", stderr="")

    def absent(command, **kwargs):
        raise FileNotFoundError("systemctl")

    assert svc.manager_stop_seconds(1000, runner=run) == 5
    assert svc.manager_stop_seconds(1000, runner=absent) is None


def test_the_dropin_beats_ubuntus_and_covers_one_account():
    """The last file name wins, across directories: a name before Ubuntu's
    timeout.conf would be written, loaded and overridden."""
    path = svc.manager_dropin_path(1000)
    assert path.name > "timeout.conf"
    assert path.parent.name == "user@1000.service.d"
    assert f"\n[Service]\nTimeoutStopSec={svc.MANAGER_STOP_SECONDS}\n" in svc.render_manager_dropin()


def test_raising_the_limit_writes_then_reloads_and_stops_at_a_failure():
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs.get("input")))
        return subprocess.CompletedProcess(command, code)

    code = 0
    svc.raise_manager_stop_limit(1000, runner=run)
    assert [c[:2] for c, _ in calls] == [["sudo", "install"], ["sudo", "systemctl"]]
    assert calls[0][0][-1] == str(svc.manager_dropin_path(1000))
    assert calls[0][1] == svc.render_manager_dropin()

    calls.clear()
    code = 1
    with pytest.raises(svc.ServiceError, match="failed"):
        svc.raise_manager_stop_limit(1000, runner=run)
    assert len(calls) == 1


@pytest.fixture()
def offer(monkeypatch):
    """Runs the offer; returns (what was asked, what sudo was asked to do)."""
    from kurukuru.cli import commands_service
    from kurukuru.cli.output import Output

    def run(limits, *, interactive=True, answer=True):
        asked, raised, left = [], [], list(limits)
        monkeypatch.setattr(commands_service.os, "getuid", lambda: 1000, raising=False)
        monkeypatch.setattr(svc, "manager_stop_seconds", lambda uid: left.pop(0))
        monkeypatch.setattr(svc, "raise_manager_stop_limit", raised.append)
        monkeypatch.setattr(Output, "interactive", property(lambda self: interactive))
        monkeypatch.setattr(commands_service.typer, "confirm",
                            lambda text, **kw: asked.append(text) or answer)
        commands_service._offer_stop_limit(Output())
        return len(asked), raised
    return run


def test_the_limit_is_raised_only_when_short_and_only_if_agreed(offer):
    assert offer([5, 120]) == (1, [1000])
    assert offer([5], answer=False) == (1, [])
    assert offer([5], interactive=False) == (0, []), "a script must not be left at a prompt"
    assert offer([120]) == (0, [])
    assert offer([None]) == (0, [])


def test_a_limit_something_else_overrides_is_not_reported_as_raised(offer, capsys):
    offer([5, 5])
    shown = capsys.readouterr()
    assert "still 5 s" in " ".join(shown.err.split())
    assert "Raised" not in shown.out
