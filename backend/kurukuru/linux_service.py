"""
The systemd *user* service that keeps the backend running on Linux.

A user service, not a system one, for the reasons the Windows build uses a
logon task rather than a Windows service (DECISIONS #53, #71): no root to install
it, it runs as the user who owns the state directory so file permissions stay
what ``fs_permissions`` set them to, and there is no second account whose home
holds the VMs.

Two behaviours are stated here because the defaults would get them wrong:

* **VMs survive a service restart.** QEMU is spawned in its own session and
  tracked through the filesystem, so restarting the backend — an upgrade, a
  crash, ``systemctl --user restart`` — is meant to leave running VMs alone.
  systemd's default ``KillMode=control-group`` would kill every one of them,
  since they live in the service's cgroup. ``KillMode=process`` signals only
  the backend. (systemd prints a warning about leftover processes at the next
  start; that is the VMs, and it is the intended state.)
* **The service stops at logout unless lingering is on.** Without
  ``loginctl enable-linger``, systemd stops the user manager — and this unit —
  when the user's last session ends. The install reports which applies rather
  than implying the service always runs.

* **VMs are shut down when the user manager itself stops.** ``KillMode=process``
  has a cost: at logout without lingering, at a reboot, or when the user
  manager is restarted, the VMs are what is left over, and systemd ends them
  with SIGKILL — a power cut, for the guest. ``ExecStop`` runs on *every* stop
  of the unit, so :func:`stop_vms_if_manager_is_stopping` asks which kind this
  is, and only then sends each VM the ACPI shutdown ``kurukuru stop`` uses
  (DECISIONS #82).

* **That shutdown needs a limit only root can set.** systemd gives a user
  manager 120 s to stop, but Ubuntu ships a drop-in cutting it to 5, and VMs
  were killed at a real logout because of it. ``service install`` offers to
  raise it for this one account (:func:`raise_manager_stop_limit`, DECISIONS #89).

``systemctl`` is always called as an argument list with a timeout, ``sudo`` only
to change that limit and only after asking, and everything that decides *what*
to do is pure so it is tested on any OS.
"""

from __future__ import annotations

import logging
import os
import re
import shlex
import shutil
import subprocess
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

UNIT_NAME = "kurukuru.service"
SYSTEMCTL_TIMEOUT_SECONDS = 30
#: How long guests get to act on ACPI when the user manager is stopping, less
#: than the 90 s of an ordinary stop. systemd gives user@.service 120 s in all
#: before it kills everything, and inside that must fit this, the terminate
#: that follows it (up to 15 s), and the backend's own shutdown.
TEARDOWN_ACPI_SECONDS = 75
#: systemd's limit on the unit's stop. Above the two figures together, so it is
#: this code that gives up on a guest and terminates it, never systemd.
UNIT_STOP_TIMEOUT_SECONDS = 100
#: What the user manager itself needs, and systemd's own default for it: the
#: unit's limit, then the backend's shutdown.
MANAGER_STOP_SECONDS = 120
SYSTEM_UNIT_DIR = Path("/etc/systemd/system")
#: systemd applies drop-ins in order of file name, whichever directory they are
#: in, and the last one wins. Ubuntu's is ``timeout.conf``; this must sort after.
MANAGER_DROPIN_NAME = "zz-kurukuru.conf"
DOCS_URL = "https://github.com/Paul-Nwokolo/kurukuru/blob/main/docs/INSTALL-LINUX.md"


logger = logging.getLogger("kurukuru.linux_service")


class ServiceError(RuntimeError):
    """A systemctl step failed; the message carries systemctl's own words."""


def unit_dir(environ=None) -> Path:
    """``$XDG_CONFIG_HOME/systemd/user``, where systemd looks for user units."""
    environ = os.environ if environ is None else environ
    base = environ.get("XDG_CONFIG_HOME") or ""
    # Path.is_absolute, not startswith("/"): the string test treated a Windows
    # temp path as relative under test, fell back to the real home, and wrote a
    # unit file into the developer's ~/.config. Same meaning on Linux.
    root = Path(base) if base and Path(base).is_absolute() else Path.home() / ".config"
    return root / "systemd" / "user"


def render_unit(executable: str) -> str:
    """The unit file. ``executable`` must be absolute: a user manager's PATH is
    not the login shell's, and ``~/.local/bin`` — where pipx puts the command —
    is usually not on it."""
    if not executable.startswith("/"):
        raise ServiceError(f"The service needs an absolute path to kurukuru, not {executable!r}.")
    return f"""\
# Installed by `kurukuru service install`. Re-run that command after moving or
# reinstalling Kurukuru; `kurukuru service uninstall` removes this file.
[Unit]
Description=Kurukuru local cloud: API and dashboard on 127.0.0.1:7842
Documentation={DOCS_URL}

[Service]
Type=exec
ExecStart={executable} serve
# Does nothing on an ordinary stop or restart. When your user manager is itself
# stopping (logout without lingering, reboot), shuts running VMs down cleanly,
# because systemd is about to kill them.
ExecStop={executable} service stop-vms-at-teardown
TimeoutStopSec={UNIT_STOP_TIMEOUT_SECONDS}
Restart=on-failure
RestartSec=5
# Running VMs are separate QEMU processes the backend re-adopts on start, so a
# restart or an upgrade must not take them down with it. The default
# (control-group) would kill every VM in this unit's cgroup.
KillMode=process

[Install]
WantedBy=default.target
"""


def resolve_executable(argv0: str | None = None) -> str:
    """The absolute path of the ``kurukuru`` command running now.

    The one being run is the one to install, rather than whichever ``kurukuru``
    PATH happens to find first — a source checkout's venv and a pipx install
    side by side would otherwise install the wrong one silently.
    """
    import sys

    candidate = argv0 or sys.argv[0]
    path = Path(candidate)
    if not path.is_absolute():
        found = shutil.which(candidate) or shutil.which("kurukuru")
        if found is None:
            raise ServiceError("Could not find the kurukuru command to install as a service.")
        path = Path(found)
    return str(path.resolve())


@dataclass(frozen=True)
class InstallPlan:
    """What ``install`` will do, decided before anything is touched."""

    unit_path: Path
    content: str
    replaces: bool          # a unit file is already there
    unchanged: bool         # ...and it is byte-identical to this one


def plan_install(executable: str, environ=None) -> InstallPlan:
    path = unit_dir(environ) / UNIT_NAME
    content = render_unit(executable)
    existing = path.read_text(encoding="utf-8") if path.is_file() else None
    return InstallPlan(path, content, existing is not None, existing == content)


def systemctl(*args: str, runner=subprocess.run) -> str:
    """``systemctl --user ARGS``. Raises ServiceError with systemctl's stderr."""
    command = ["systemctl", "--user", *args]
    try:
        result = runner(command, capture_output=True, text=True,
                        timeout=SYSTEMCTL_TIMEOUT_SECONDS, check=False)
    except FileNotFoundError as exc:
        raise ServiceError("systemctl is not installed; this host does not run systemd.") from exc
    except subprocess.TimeoutExpired as exc:
        raise ServiceError(f"`{' '.join(command)}` did not finish in {SYSTEMCTL_TIMEOUT_SECONDS}s.") from exc
    if result.returncode != 0 and args[0] not in ("is-active", "is-enabled"):
        detail = (result.stderr or result.stdout or "").strip()
        raise ServiceError(f"`{' '.join(command)}` failed: {detail or f'exit {result.returncode}'}")
    return (result.stdout or "").strip()


def manager_is_stopping(*, runner=subprocess.run) -> bool:
    """Whether the user manager is shutting down, not just this unit.

    systemd reports ``stopping`` while its shutdown target is queued or active.
    Anything else — including no answer — is False: a restart that wrongly
    powered every VM off would be the worse mistake, and an upgrade does one.
    """
    command = ["systemctl", "--user", "is-system-running"]
    try:
        result = runner(command, capture_output=True, text=True,
                        timeout=SYSTEMCTL_TIMEOUT_SECONDS, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return (result.stdout or "").strip() == "stopping"


def _teardown_engine():
    from kurukuru.config import get_settings
    from kurukuru.engines.qemu import QemuEngine

    settings = get_settings()
    grace = min(settings.qemu_shutdown_timeout_seconds, TEARDOWN_ACPI_SECONDS)
    return QemuEngine(settings.model_copy(update={"qemu_shutdown_timeout_seconds": grace}))


def stop_vms_if_manager_is_stopping(
    *, runner=subprocess.run, engine_factory: Callable = _teardown_engine
) -> list[str] | None:
    """The unit's ``ExecStop``. Returns the VMs it stopped, or None if it is not
    a teardown and nothing was touched.

    All VMs at once: they share one deadline, so one guest that ignores ACPI
    must not use up another's. Goes to the engine and not the API, because at
    this point no credential is available and the backend may be the thing
    that failed.
    """
    if not manager_is_stopping(runner=runner):
        return None
    from kurukuru.models import InstanceStatus

    engine = engine_factory()
    names = [name for name, info in engine.list_instances().items()
             if info.status is InstanceStatus.RUNNING]
    if not names:
        return []

    def stop(name: str) -> bool:
        try:
            engine.stop_instance(name)
            return True
        except Exception:  # noqa: BLE001 - one VM's failure must not cost the others
            logger.exception("Could not shut down '%s'", name)
            return False

    with ThreadPoolExecutor(max_workers=len(names)) as pool:
        stopped = list(pool.map(stop, names))
    return [name for name, ok in zip(names, stopped) if ok]


_TIMESPAN_SECONDS = {"us": 1e-6, "ms": 1e-3, "s": 1, "min": 60, "h": 3600, "d": 86400, "w": 604800}


def parse_timespan(text: str) -> float | None:
    """Seconds in a duration as ``systemctl show`` prints it (``1min 30s``), or
    None if it is not one. ``infinity`` is ``inf``."""
    if text.strip() == "infinity":
        return float("inf")
    total, parts = 0.0, text.split()
    for part in parts:
        match = re.fullmatch(r"(\d+(?:\.\d+)?)([a-z]+)", part)
        if match is None or match[2] not in _TIMESPAN_SECONDS:
            return None
        total += float(match[1]) * _TIMESPAN_SECONDS[match[2]]
    return total if parts else None


def manager_stop_seconds(uid: int, *, runner=subprocess.run) -> float | None:
    """How long systemd lets this user's manager take to stop, or None if it
    does not say. Asked of the *system* manager, which owns ``user@.service``."""
    command = ["systemctl", "show", f"user@{uid}.service", "--property=TimeoutStopUSec", "--value"]
    try:
        result = runner(command, capture_output=True, text=True,
                        timeout=SYSTEMCTL_TIMEOUT_SECONDS, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return parse_timespan(result.stdout or "") if result.returncode == 0 else None


def manager_dropin_path(uid: int, root: Path = SYSTEM_UNIT_DIR) -> Path:
    """For ``user@<uid>``, not ``user@``: other accounts keep their own limit."""
    return root / f"user@{uid}.service.d" / MANAGER_DROPIN_NAME


def render_manager_dropin() -> str:
    return f"""\
# Written by `kurukuru service install`: time for running VMs to shut down
# cleanly at logout or reboot. Delete this file to undo it.
[Service]
TimeoutStopSec={MANAGER_STOP_SECONDS}
"""


def raise_manager_stop_limit(uid: int, *, runner=subprocess.run) -> None:
    """Write the drop-in with ``sudo`` and have systemd read it.

    No timeout, unlike every other call here: ``sudo`` may be waiting for
    somebody to type a password. It asks on the terminal, so stdin is free to
    carry the file.
    """
    steps = [
        (["sudo", "install", "-D", "-m", "644", "/dev/stdin", str(manager_dropin_path(uid))],
         render_manager_dropin()),
        (["sudo", "systemctl", "daemon-reload"], None),
    ]
    for command, text in steps:
        try:
            result = runner(command, input=text, text=True, check=False)
        except OSError as exc:
            raise ServiceError(f"Could not run sudo: {exc}") from exc
        if result.returncode != 0:
            raise ServiceError(f"`{' '.join(command)}` failed (exit {result.returncode}).")


def unit_state_dir(*, runner=subprocess.run) -> str | None:
    """``KURUKURU_STATE_DIR`` as the *service* has it, or None if it sets none.

    A drop-in can point the service at a store an interactive shell knows
    nothing about; only systemd can say so.
    """
    try:
        text = systemctl("show", UNIT_NAME, "--property=Environment", "--value", runner=runner)
        assignments = shlex.split(text)
    except (ServiceError, ValueError):
        return None
    for assignment in assignments:
        key, _, value = assignment.partition("=")
        if key == "KURUKURU_STATE_DIR" and value:
            return value
    return None


def install(executable: str, *, environ=None, runner=subprocess.run) -> InstallPlan:
    """Write the unit, reload, enable and start it. Idempotent."""
    plan = plan_install(executable, environ)
    plan.unit_path.parent.mkdir(parents=True, exist_ok=True)
    if not plan.unchanged:
        plan.unit_path.write_text(plan.content, encoding="utf-8", newline="\n")
    systemctl("daemon-reload", runner=runner)
    systemctl("enable", UNIT_NAME, runner=runner)
    # restart, not start: after an upgrade the running backend is the old code.
    systemctl("restart", UNIT_NAME, runner=runner)
    return plan


def uninstall(*, environ=None, runner=subprocess.run) -> bool:
    """Stop, disable and remove the unit. Never touches the state directory.

    Returns whether there was a unit to remove.
    """
    path = unit_dir(environ) / UNIT_NAME
    if not path.exists():
        return False
    systemctl("disable", "--now", UNIT_NAME, runner=runner)
    path.unlink()
    systemctl("daemon-reload", runner=runner)
    return True


def status(*, environ=None, runner=subprocess.run) -> dict[str, object]:
    path = unit_dir(environ) / UNIT_NAME
    if not path.exists():
        return {"installed": False, "unit_path": str(path)}
    return {
        "installed": True,
        "unit_path": str(path),
        # A unit written before 0.2.0 has no clean shutdown for VMs at logout.
        "stops_vms_at_teardown": "stop-vms-at-teardown" in path.read_text(encoding="utf-8"),
        "active": systemctl("is-active", UNIT_NAME, runner=runner) or "unknown",
        "enabled": systemctl("is-enabled", UNIT_NAME, runner=runner) or "unknown",
    }
