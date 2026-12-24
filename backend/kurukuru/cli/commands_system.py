"""
System commands: serve, capacity, doctor, version, completion.

``doctor`` is the centre of gravity here. It is the first thing a confused user
runs, so every line it prints answers two questions — what is wrong, and what to
do about it — and the remedies are written for someone who has never seen this
project before.

The facts it reports come from the API (``/health``, ``/diagnostics``). That is
not ceremony: the checks are about the machine the *backend* runs on, and a CLI
that probed its own filesystem would confidently describe the wrong host the
moment those differ.
"""

from __future__ import annotations

import os
import platform
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Annotated

import typer
from rich.markup import escape
from rich.table import Table

from kurukuru.cli.client import ApiClient
from kurukuru.cli.errors import CliError, ExitCode
from kurukuru.cli.formats import format_bytes, format_memory
from kurukuru.cli.naming import CLI_NAME, cli_version, env_var
from kurukuru.product import PRODUCT_NAME
from kurukuru.cli.output import Output
from kurukuru.cli.support import client_of, config_of

#: Below this, an instance store is close enough to full to be worth a warning:
#: the Ubuntu base image alone is ~600 MB and every instance adds an overlay.
_LOW_DISK_GB = 10

PASS, WARN, FAIL = "PASS", "WARN", "FAIL"

_CHECK_STYLES = {PASS: "green", WARN: "yellow", FAIL: "red"}


def register(app: typer.Typer) -> None:
    app.command("capacity")(capacity)
    app.command("doctor")(doctor)
    app.command("version")(version)
    app.command("completion")(completion)


# --------------------------------------------------------------------------- #
# capacity
# --------------------------------------------------------------------------- #
def capacity(
    ctx: typer.Context,
    json_out: Annotated[bool, typer.Option("--json", help="Emit JSON only.")] = False,
) -> None:
    """What the host can still give a new instance.

    Three numbers per resource, because a limit you cannot see the arithmetic
    behind is not actionable: what exists, what is already spoken for, and what
    is left.
    """
    out = Output(json_mode=json_out)
    data = client_of(ctx).capacity()

    if json_out:
        out.emit(data)
        return

    table = Table(box=None, pad_edge=False, header_style="dim")
    table.add_column("RESOURCE")
    table.add_column("TOTAL", justify="right")
    table.add_column("COMMITTED", justify="right")
    table.add_column("ALLOCATABLE", justify="right")
    table.add_column("MAX/INSTANCE", justify="right")

    cpu = data["cpu"]
    table.add_row(
        "vCPU",
        str(cpu["total"]),
        str(cpu["committed"]),
        str(cpu["allocatable"]),
        str(cpu["max_per_instance"]),
    )
    memory = data["memory_mb"]
    table.add_row(
        "memory",
        format_memory(memory["total"]),
        format_memory(memory["committed"]),
        format_memory(memory["allocatable"]),
        format_memory(memory["max_per_instance"]),
    )
    disk = data["disk_gb"]
    table.add_row(
        "disk",
        f"{disk['total']}G",
        f"{disk['committed']}G",
        f"{disk['allocatable']}G",
        f"{disk['max_per_instance']}G",
    )
    out.human(table)
    out.human(
        f"\n[dim]accelerator[/dim] {data.get('accel') or 'none'}"
        f"   [dim]host memory free[/dim] {format_memory(data.get('memory_available_mb'))}"
    )
    # vCPUs timeshare, so an allocatable figure above the core count is correct
    # rather than a bug — say so before someone reports it as one.
    if cpu["allocatable"] > cpu["total"]:
        out.human(
            "[dim]vCPU allocatable exceeds the core count because vCPUs are "
            "oversubscribed; no single instance may exceed MAX/INSTANCE.[/dim]"
        )
    if data.get("degraded"):
        out.warn("Capacity limits are not being enforced:")
    for warning in data.get("warnings", []):
        out.warn(warning)


# --------------------------------------------------------------------------- #
# doctor
# --------------------------------------------------------------------------- #
@dataclass
class Check:
    """One diagnostic line: a verdict, what was seen, and what to do."""

    name: str
    status: str
    detail: str
    remedy: str | None = None


def doctor(
    ctx: typer.Context,
    json_out: Annotated[bool, typer.Option("--json", help="Emit JSON only.")] = False,
) -> None:
    """Check that everything this tool depends on is actually working.

    Exits 3 if the API cannot be reached (nothing else can be checked without
    it), 1 if any check FAILs, and 0 otherwise. WARN never fails the run: a
    missing accelerator is slow, not broken.
    """
    out = Output(json_mode=json_out)
    cfg = config_of(ctx)
    client = client_of(ctx)

    checks: list[Check] = [_check_cli()]
    unreachable = False

    try:
        health = client.health()
        checks.insert(
            0,
            Check(
                "API",
                PASS,
                f"{health.get('service', 'backend')} at {cfg.api_url}",
            ),
        )
    except CliError as exc:
        unreachable = exc.code is ExitCode.UNREACHABLE
        checks.insert(
            0,
            Check(
                "API",
                FAIL,
                exc.message,
                f"Start the backend with '{CLI_NAME} serve'. If it runs elsewhere, "
                f"set ${env_var('API_URL')} or pass --api-url.",
            ),
        )

    if not unreachable:
        checks.extend(_backend_checks(client))

    _render_doctor(out, checks)

    if unreachable:
        raise typer.Exit(ExitCode.UNREACHABLE)
    if any(check.status == FAIL for check in checks):
        raise typer.Exit(ExitCode.FAILURE)


def _check_cli() -> Check:
    """The CLI's own runtime. Cheap, and rules out the boring explanation."""
    python = platform.python_version()
    supported = tuple(int(part) for part in python.split(".")[:2]) >= (3, 11)
    return Check(
        f"{CLI_NAME} CLI",
        PASS if supported else FAIL,
        f"v{cli_version()} on Python {python}",
        None if supported else "This project needs Python 3.11 or newer.",
    )


#: How a version verdict reads in `doctor`, and what to do about it. Every one
#: is a WARN: an out-of-range build is a thing to know before filing a bug, not
#: a reason to refuse to work. Only a build we cannot identify at all is worth
#: more, and even that is a warning, because the launch path does not care.
_VERSION_VERDICTS: dict[str, tuple[str, str]] = {
    "too-old": (
        "below the minimum this build targets",
        "Upgrade QEMU. Older builds are missing devices and command-line "
        "options used here, and the errors do not say so.",
    ),
    "untested": (
        "newer than the highest tested version",
        "Probably fine. Mention it first in any bug report, and bump "
        "KURUKURU_QEMU_VERSION_MAX_TESTED once it has been through the suite.",
    ),
    "prerelease": (
        "a development build, not a release",
        "Fine for local work. Pin a released version for anything shared — "
        "nobody else can install this exact build.",
    ),
    "unknown": (
        "could not be identified",
        "Everything below is unverified. Check KURUKURU_QEMU_SYSTEM_BINARY points "
        "at a real qemu-system-x86_64.",
    ),
}


def _support_checks(support: object) -> list[Check]:
    """Version-range verdict and capability findings, as separate lines.

    Separate on purpose. "QEMU 10.0.94" passing tells you the binary runs;
    it tells you nothing about whether this build can give a guest a TPM, and
    that is the question that decides whether Windows 11 will install. A single
    green QEMU line covering both would be the most reassuring possible way to
    be wrong.
    """
    if not isinstance(support, dict):
        return []

    checks: list[Check] = []
    status = str(support.get("status") or "unknown")
    if status != "ok":
        summary, remedy = _VERSION_VERDICTS.get(
            status, (status, "Check the configured version range.")
        )
        raw = support.get("raw") or support.get("version") or "unknown build"
        checks.append(Check("QEMU version", WARN, f"{raw} — {summary}", remedy))

    for capability in support.get("capabilities") or []:
        if not isinstance(capability, dict) or capability.get("available"):
            continue
        checks.append(
            Check(
                str(capability.get("label") or capability.get("key") or "Capability"),
                WARN,
                str(capability.get("detail") or "unavailable"),
                str(capability.get("consequence") or ""),
            )
        )
    return checks


def _application_control_checks(data: dict, *, engine_ok: bool) -> list[Check]:
    """Whether Windows will let this install run its own bundled programs.

    The check that did not exist when it was needed. On a fresh Windows 11
    machine Smart App Control is on by default and refuses anything it does
    not recognise; Kurukuru is not code-signed, so it refuses Kurukuru. What
    the user saw was an engine that reported unavailable with a working QEMU
    sitting beside it, and a status code in the billions.

    The verdict depends on whether the engine actually got blocked, because
    the same state means two different things. Enforcing *and* the engine is
    down is the diagnosis. Enforcing while everything works means this install
    has been allowed through — worth knowing before the next upgrade replaces
    the files it was allowed on, but not a fault today.
    """
    sac = data.get("smart_app_control") or {}
    state = str(sac.get("state") or "unknown")
    detail = str(sac.get("detail") or "")

    if state in ("unsupported", "off"):
        # Nothing to say when the feature is absent or off — except when
        # something clearly blocked the engine anyway, in which case the
        # useful fact is that it was *not* Smart App Control.
        if state == "off" and not engine_ok:
            return [
                Check(
                    "Application control",
                    PASS,
                    "Smart App Control is off",
                    "So it is not what stopped QEMU. If QEMU failed with a "
                    "0xC0E90002 status, this machine has some other "
                    "application-control policy — on a work machine that is "
                    "managed by your IT administrator, who has to allow it.",
                )
            ]
        return []

    if state == "unknown":
        return [
            Check(
                "Application control",
                WARN,
                detail or "Smart App Control's state could not be read",
                "Not a fault in itself. It matters only if Kurukuru or QEMU "
                "will not start, which this cannot now rule in or out.",
            )
        ]

    if state == "enforced":
        return [
            Check(
                "Application control",
                FAIL if not engine_ok else WARN,
                detail,
                (
                    "This is why QEMU will not run. Kurukuru's build is not "
                    "code-signed, so Smart App Control refuses to load it — "
                    "nothing is wrong with your install or your QEMU. To use "
                    "Kurukuru, turn Smart App Control off in Windows Security "
                    "-> App & browser control -> Smart App Control. That is a "
                    "machine-wide security setting protecting everything else "
                    "you run, so weigh it rather than just clicking through."
                    if not engine_ok
                    else "Kurukuru is running, so this install has been let "
                    "through. Worth knowing before an upgrade: new files have "
                    "to earn that again, and a future release may be blocked "
                    "where this one was not."
                ),
            )
        ]

    # Evaluation mode: blocking nothing yet, may start.
    return [
        Check(
            "Application control",
            WARN,
            detail,
            "Nothing to do today. If Kurukuru stops working after a Windows "
            "update, this is the first thing to re-check.",
        )
    ]


#: Where a Windows user without the installer is sent: the installer bundles a
#: tested QEMU and is the supported way to run Kurukuru on Windows.
WINDOWS_INSTALLER_URL = "https://github.com/Paul-Nwokolo/kurukuru/releases/latest"


def _qemu_missing_remedy(host: dict, *, on_linux: bool, qemu_install: object) -> str:
    """What to do when QEMU cannot be run, for the host *and* the install kind.

    A wheel bundles no QEMU on any platform, so on Windows a pip or pipx user
    needs different advice from someone who ran the installer — and "reinstall"
    would send them round in a circle. ``host["install"]`` is absent from a
    backend older than 0.1.5; that keeps the advice it always gave.
    """
    if on_linux and qemu_install:
        # Linux does not bundle QEMU (DECISIONS #70), so the answer is the
        # distribution's package — named for this distribution.
        return (f"Kurukuru uses your distribution's QEMU on Linux. Install it:\n"
                f"       {qemu_install}")
    install = host.get("install")
    if install == "package":
        return (
            "This is a pip/pipx install, and the Python package does not include "
            "QEMU. On Windows the supported route is the installer, which bundles a "
            f"tested QEMU: {WINDOWS_INSTALLER_URL}\n"
            "     To keep this install instead, install QEMU for Windows from "
            "https://www.qemu.org/download/#windows and put qemu-system-x86_64 and "
            "qemu-img on PATH, or point KURUKURU_QEMU_SYSTEM_BINARY and "
            "KURUKURU_QEMU_IMG_BINARY at them. Reinstalling the package will not "
            "add QEMU."
        )
    if install == "installer":
        # The installed Windows build bundles QEMU and finds it for itself.
        return ("QEMU ships with this build and is found automatically — if it "
                "cannot run, the check above is the usual reason, and reinstalling "
                "is the fix for a damaged bundle.")
    if install == "source":
        return ("Running from a checkout: install QEMU and put qemu-system-x86_64 "
                "and qemu-img on the backend's PATH.")
    # Unknown (an older backend): both cases, in the order that matches who
    # most likely hits it.
    return ("On an installed build QEMU ships with Kurukuru and is found "
            "automatically — if this fails there, the check above is the "
            "usual reason, and reinstalling is the fix for a damaged "
            "bundle. Running from a checkout, install QEMU and put "
            "qemu-system-x86_64 and qemu-img on the backend's PATH.")


def _override_checks(data: dict) -> list[Check]:
    """Whether someone has pointed this install at a QEMU by hand.

    Kurukuru bundles QEMU and resolves it beside its own executable, so an
    override is almost always a leftover. The 0.1.0 release note told people
    to set these two variables to work around the bug where nothing pointed at
    the bundle — advice that was right for 0.1.0 and has been actively harmful
    since 0.1.1, which resolves the bundle correctly on its own. Left in place
    it replaces a working answer with a hardcoded path that an upgrade, a move
    or a different install shape can invalidate.
    """
    overrides = data.get("qemu_overrides") or {}
    if not isinstance(overrides, dict) or not overrides:
        return []

    checks: list[Check] = []
    for env, info in overrides.items():
        if not isinstance(info, dict):
            continue
        in_use = str(info.get("in_use") or "?")
        would_be = str(info.get("would_be") or "?")
        exists = bool(info.get("exists"))
        checks.append(
            Check(
                "QEMU override",
                FAIL if not exists else WARN,
                f"{env} points at {in_use}"
                + ("" if exists else " — and there is no file there"),
                # Not `setx VAR ""`. Windows rejects that as invalid syntax and
                # leaves the old value completely untouched, so somebody can
                # follow the instruction, see nothing they read as an error,
                # and still be overridden. This project's own 0.1.0 release
                # note gave that advice.
                f"Kurukuru would otherwise use {would_be}. If you set this to "
                f"work around the 0.1.0 bundled-QEMU bug, that workaround is "
                f"for 0.1.0 only and should be removed: this build finds its "
                f"own QEMU. Remove it in PowerShell with\n"
                f"       [Environment]::SetEnvironmentVariable(\"{env}\", $null, \"User\")\n"
                f"     then sign out and back in, so the startup task stops "
                f"inheriting it.",
            )
        )
    return checks


#: Same package, three spellings: what ssh-keygen ships in per family.
_OPENSSH_PACKAGES = (
    "openssh-client (Debian, Ubuntu), openssh-clients (Fedora), openssh (Arch, "
    "openSUSE)"
)

_RELOGIN = (
    "Group membership is fixed when a login session starts, so this takes "
    "effect only after you log out completely and back in (or reboot). If the "
    "backend runs as a systemd user service with lingering on, your user "
    "manager outlives the logout and keeps the old groups — restart it too: "
    "sudo systemctl restart user@$(id -u).service. That stops your VMs too, so "
    "stop them first with 'kurukuru stop'"
)


def _linux_checks(host: dict, engine_ok: bool) -> list[Check]:
    """What only a Linux host can be asked: KVM access, the state tree, linger.

    Built from the backend's own report of its host (kurukuru.linux_host), so
    the advice is for the machine the backend runs on, which is where a fix
    has to be made. Every remedy here names a Linux command; nothing in this
    function may mention Windows, and ``test_doctor_on_linux_names_nothing_windows``
    holds it to that.
    """
    linux = host.get("linux") or {}
    checks: list[Check] = []

    kvm = linux.get("kvm") or {}
    state = kvm.get("state")
    group = kvm.get("group") or "kvm"
    if state == "absent":
        checks.append(Check(
            "KVM",
            WARN,
            "no /dev/kvm on this host",
            "VMs still run, under software emulation, roughly 30x slower. "
            "Either virtualization is off in the firmware (enable VT-x or "
            "AMD-V), the kvm module is not loaded (sudo modprobe kvm_intel, or "
            "kvm_amd), or this machine is itself a VM without nested "
            "virtualization — WSL2 usually is.",
        ))
    elif state == "not-in-group":
        checks.append(Check(
            "KVM",
            WARN,
            f"/dev/kvm belongs to the '{group}' group, and {kvm.get('user') or 'this user'} "
            f"is not in it — QEMU gets 'Permission denied' and VMs fall back to "
            f"slow software emulation",
            f"sudo usermod -aG {group} $USER\n     {_RELOGIN}",
        ))
    elif state == "relogin-needed":
        checks.append(Check(
            "KVM",
            WARN,
            f"{kvm.get('user') or 'this user'} is in the '{group}' group, but the "
            f"backend was started before that and does not have it",
            f"Nothing more to add. {_RELOGIN}",
        ))
    elif state == "denied":
        checks.append(Check(
            "KVM",
            WARN,
            f"/dev/kvm ({kvm.get('mode')}, group {group}) cannot be opened, and "
            f"group membership does not explain why",
            "Something else is refusing access — an ACL, a container's device "
            "policy, or a security module. Check `getfacl /dev/kvm` and the "
            "system log.",
        ))
    elif state == "ok" and kvm.get("via") == "acl":
        # Opened through an ACL, not the group: on a desktop that is logind's
        # uaccess grant to whoever holds the active seat, and it is removed when
        # that session ends. Working now is the fact; how long it lasts is the
        # caveat, and it bites only if something outlives the session.
        user = kvm.get("user") or "this user"
        membership = (
            f"{user} is listed in '{group}', but this backend was started before "
            f"that and does not carry it"
            if kvm.get("listed_in_group")
            else f"{user} is not in the '{group}' group"
        )
        checks.append(Check(
            "KVM",
            WARN if linux.get("linger") else PASS,
            f"/dev/kvm usable, through an ACL rather than the group ({membership})",
            "A seat ACL from systemd-logind lasts only while you are logged in "
            "at this machine. A backend that keeps running after logout "
            "(lingering) or is started over SSH alone cannot rely on it; group "
            "membership is what lasts"
            + (f". {_RELOGIN}" if kvm.get("listed_in_group")
               else f": sudo usermod -aG {group} $USER\n     {_RELOGIN}"),
        ))
    elif state == "ok":
        # An unrecognised or unknown reason is reported as unknown, never as the
        # group: crediting the group by default is the defect decision 75 fixed.
        how = {"group": f"group {group}", "owner": "as its owner", "root": "as root",
               "other": "open to every user"}.get(
            kvm.get("via"), "what grants access could not be determined")
        checks.append(Check("KVM", PASS, f"/dev/kvm usable ({how})"))

    store = host.get("state") or {}
    if store.get("path"):
        if store.get("dotfile_tree_in_use") and store.get("xdg_tree_exists"):
            checks.append(Check(
                "State directory",
                WARN,
                f"{store['path']} is in use, and a second tree exists at "
                f"{store.get('xdg_path')} — that one is ignored",
                "Kurukuru uses ~/.kurukuru whenever it exists, so your VMs are "
                "never split across two places. If the other tree holds "
                "anything you need, stop the backend and merge it by hand; "
                "nothing does that for you.",
            ))
        elif store.get("dotfile_tree_in_use"):
            checks.append(Check(
                "State directory",
                PASS,
                f"{store['path']} (the pre-0.1.5 location, kept because it exists)",
                f"New Linux installs use {store.get('xdg_path')}. Yours stays "
                f"where it is unless you move it: stop the backend, then "
                f"mv ~/.kurukuru {store.get('xdg_path')} — and move kurukuru.env "
                f"and cli.toml, if you have them, to ~/.config/kurukuru/. "
                f"Nothing moves it for you.",
            ))
        else:
            checks.append(Check("State directory", PASS, str(store["path"])))

    linger = linux.get("linger")
    if linux.get("wsl"):
        # Lingering cannot do its job here: WSL stops the whole distribution
        # when its last window closes, and the service with it. Measured in
        # Phase 18 with Linger=yes. Said instead of either linger line below,
        # both of which would be wrong under WSL.
        checks.append(Check(
            "Lingering",
            WARN,
            "this is WSL, which stops the whole distribution when its last "
            "window closes — the service runs only while a WSL session is open, "
            "lingering or not",
            "Keep a WSL window open while you use Kurukuru. The service starts "
            "again by itself the next time the distribution starts.",
        ))
    elif linger is False:
        checks.append(Check(
            "Lingering",
            WARN,
            # Measured: PORTABILITY Phase 19, Q5 arm B.
            "off — a Kurukuru user service stops when your last session ends, "
            "and running VMs with it",
            "If you want it to keep running after you log out: "
            "sudo loginctl enable-linger $USER. Not needed if you only use "
            "Kurukuru while logged in.",
        ))
    elif linger is True:
        checks.append(Check("Lingering", PASS, "on — the user service survives logout"))

    return checks


def _backend_checks(client: ApiClient) -> list[Check]:
    """Everything only the backend's host can answer."""
    try:
        data = client.diagnostics()
    except CliError as exc:
        # Two very different causes wear the same failure here, and the old
        # remedy named only the rarer one — so a user who had simply not
        # signed in was told their install was out of date and to reinstall
        # it. Told apart by the exit code rather than by reading the message:
        # 401 has a code of its own precisely so callers need not match on
        # prose, and `doctor` should be the last place that does.
        unauthenticated = exc.code is ExitCode.UNAUTHENTICATED
        return [
            Check(
                "Diagnostics",
                FAIL,
                exc.message,
                f"Sign in first: '{CLI_NAME} auth login'."
                if unauthenticated
                else "The backend answered /health but not /diagnostics — it "
                "is probably an older build than this CLI. Upgrade it.",
            )
        ]

    checks: list[Check] = []
    engine = data.get("engine") or {}
    engine_ok = bool(engine.get("available") and engine.get("version"))
    # The backend's host, which is where any fix has to be made. Absent from a
    # backend older than 0.1.5; the remedies then keep naming both platforms.
    host = data.get("host") or {}
    on_linux = str(host.get("platform") or "").startswith("linux")
    qemu_install = (host.get("linux") or {}).get("qemu_install")

    # Before QEMU, because it explains QEMU. An enforcing Smart App Control is
    # the reason the engine is unavailable, not a separate finding, and a
    # reader who meets "install QEMU" first will act on that instead.
    checks.extend(_application_control_checks(data, engine_ok=engine_ok))

    if engine_ok:
        checks.append(Check("QEMU", PASS, str(engine["version"])))
        checks.extend(_support_checks(engine.get("support")))
    else:
        checks.append(
            Check(
                "QEMU",
                FAIL,
                str(engine.get("error") or "qemu-system-x86_64 could not be run"),
                _qemu_missing_remedy(host, on_linux=on_linux, qemu_install=qemu_install),
            )
        )

    # An override is a choice wherever nothing is bundled — Linux, and a pip or
    # pipx install or a checkout on Windows — and is reported as the fact it is.
    # Only the installer build treats one as a probable 0.1.0 leftover. A
    # backend older than 0.1.5 does not say how it was installed; it gets the
    # installer's treatment, which is what it always had.
    if on_linux or host.get("install") in ("package", "source"):
        # Nothing is bundled on Linux, so pointing at a particular QEMU is a
        # choice, not a leftover from the 0.1.0 workaround — reported as the
        # fact it is, and failed only if the file is not there.
        for env, info in (data.get("qemu_overrides") or {}).items():
            if isinstance(info, dict):
                exists = bool(info.get("exists"))
                checks.append(Check(
                    "QEMU binary",
                    PASS if exists else FAIL,
                    f"{env} = {info.get('in_use')}" + ("" if exists else " — no such file"),
                    None if exists else f"Point {env} at a real binary, or unset it "
                    f"to use the one on PATH.",
                ))
    else:
        checks.extend(_override_checks(data))

    if engine.get("accel_available"):
        checks.append(Check("Accelerator", PASS, str(engine.get("accel"))))
    else:
        checks.append(
            Check(
                "Accelerator",
                WARN,
                f"hardware acceleration unavailable (using {engine.get('accel') or 'tcg'})",
                "VMs still run, roughly 30x slower. See the KVM line for why."
                if on_linux
                # A backend that says it is on Windows gets Windows advice only;
                # one too old to say gets both, as it always did. Found by the
                # Windows pipx CI job, whose doctor told a Windows host about
                # /dev/kvm.
                else "VMs still run, roughly 30x slower. Enable 'Windows "
                "Hypervisor Platform' in Windows Features and reboot."
                if str(host.get("platform") or "").startswith("win")
                else "VMs still run, roughly 30x slower. On Windows, enable "
                "'Windows Hypervisor Platform' in Windows Features and reboot; on "
                "Linux, make sure /dev/kvm exists and you can read it.",
            )
        )

    if on_linux:
        checks.extend(_linux_checks(host, engine_ok))

    if engine.get("base_image_present"):
        checks.append(Check("Base image", PASS, str(engine.get("base_image"))))
    else:
        checks.append(
            Check(
                "Base image",
                WARN,
                "the Ubuntu cloud image has not been downloaded yet",
                f"Nothing to do — it downloads once (~600 MB) on the first "
                f"'{CLI_NAME} launch'. Only a problem if this host has no internet.",
            )
        )

    store = data.get("instance_store") or {}
    free_gb = (store.get("free_bytes") or 0) / 1024**3
    if not store.get("writable"):
        checks.append(
            Check(
                "Instance store",
                FAIL,
                f"{store.get('path')} is not writable by the backend",
                "Create the directory and give the account running the backend "
                "write access, or point KURUKURU_QEMU_DIR somewhere it has.",
            )
        )
    elif free_gb < _LOW_DISK_GB:
        checks.append(
            Check(
                "Instance store",
                WARN,
                f"{store.get('path')} — only {format_bytes(store.get('free_bytes'))} free",
                "Each instance is a sparse overlay that grows towards its disk "
                "size. Free some space or move KURUKURU_QEMU_DIR to a larger volume.",
            )
        )
    else:
        checks.append(
            Check(
                "Instance store",
                PASS,
                f"{store.get('path')} — {format_bytes(store.get('free_bytes'))} free",
            )
        )

    key = data.get("ssh_key") or {}
    if key.get("present"):
        checks.append(Check("SSH keypair", PASS, str(key.get("private_key_path"))))
    else:
        checks.append(
            Check(
                "SSH keypair",
                FAIL,
                str(key.get("error") or "the orchestrator has no keypair"),
                f"The backend generates one with ssh-keygen, which must be on its "
                f"PATH: install {_OPENSSH_PACKAGES}. Without a key, new instances "
                f"cannot be logged into."
                if on_linux
                else "The backend generates one with ssh-keygen, which must be on "
                "its PATH. On Windows, install the 'OpenSSH Client' optional "
                "feature. Without a key, new instances cannot be logged into.",
            )
        )

    api = data.get("api") or {}
    checks.append(
        Check(
            "Backend",
            PASS,
            f"v{api.get('version', '?')} on Python {data.get('python', '?')}",
        )
    )

    # Absent from a backend older than 0.2.0, or when it could not be measured.
    memory = data.get("memory")
    if memory:
        count = memory["vm_count"]
        vms = (
            f"; {count} running VM{'' if count == 1 else 's'} "
            f"{'uses' if count == 1 else 'use'} {format_bytes(memory['vm_bytes'])}"
            if count else "; no VMs running"
        )
        checks.append(Check(
            "Memory", PASS,
            f"{PRODUCT_NAME} itself uses {format_bytes(memory['kurukuru_bytes'])}{vms}",
        ))
    return checks


def _render_doctor(out: Output, checks: list[Check]) -> None:
    if out.json_mode:
        out.emit([asdict(check) for check in checks])
        return

    for check in checks:
        style = _CHECK_STYLES[check.status]
        out.human(f"[{style}]{check.status}[/] {check.name}: {escape(check.detail)}")
        if check.remedy:
            out.human(f"     [dim]{escape(check.remedy)}[/dim]")


# --------------------------------------------------------------------------- #
# version
# --------------------------------------------------------------------------- #
def version(
    ctx: typer.Context,
    json_out: Annotated[bool, typer.Option("--json", help="Emit JSON only.")] = False,
) -> None:
    """Print the CLI, API, QEMU and web-framework versions.

    The one command that does not fail when the API is unreachable: "what
    version is this?" is a question people ask precisely when things are broken,
    and the API's absence is reported as a null rather than an exit code.
    """
    out = Output(json_mode=json_out)
    payload: dict[str, object] = {
        "cli": cli_version(),
        "api": None,
        "qemu": None,
        "framework": loaded_framework_versions(),
    }

    try:
        data = client_of(ctx).diagnostics()
        payload["api"] = (data.get("api") or {}).get("version")
        payload["qemu"] = (data.get("engine") or {}).get("version")
    except CliError as exc:
        out.warn(exc.message)

    if json_out:
        out.emit(payload)
        return
    out.human(f"{CLI_NAME}  {payload['cli']}")
    out.human(f"api   {payload['api'] or 'unreachable'}")
    out.human(f"qemu  {payload['qemu'] or 'unknown'}")
    framework = payload["framework"]
    out.human(f"web   fastapi {framework['fastapi']}, starlette {framework['starlette']}")


def loaded_framework_versions() -> dict[str, str]:
    """The FastAPI and Starlette this process actually imported.

    Read from the imported modules' ``__version__``, deliberately not from
    package metadata. Metadata answers "which ``.dist-info`` did the finder
    pick", and an upgrade that left the previous version's ``dist-info`` beside
    the new one — which every installer before 0.1.4 did — can answer that
    either way. The module attribute is the code that is running. The release
    workflow's upgrade check reads this from the *installed* executable, so a
    security release's version claim is checked against what loads, not what
    was meant to (DECISIONS #66).

    The CLI and the server are the same frozen executable over the same
    ``_internal``, so what the CLI imports is what ``serve`` imports.
    """
    import fastapi
    import starlette

    return {"fastapi": fastapi.__version__, "starlette": starlette.__version__}


# --------------------------------------------------------------------------- #
# completion
# --------------------------------------------------------------------------- #
def completion(
    shell: Annotated[
        str,
        typer.Argument(help="bash, zsh, fish, powershell or pwsh."),
    ],
) -> None:
    """Print a shell completion script.

    Printed rather than installed, so the user decides where it goes:

        {cli} completion bash >> ~/.bashrc
        {cli} completion zsh  > ~/.zfunc/_{cli}
        {cli} completion powershell >> $PROFILE
    """
    from typer._completion_classes import completion_init
    from typer._completion_shared import Shells, get_completion_script

    known = [member.value for member in Shells]
    if shell not in known:
        raise CliError(
            f"Unknown shell '{shell}'. Known: {', '.join(known)}.",
            ExitCode.USAGE,
        )

    completion_init()
    Output().human(
        get_completion_script(
            prog_name=CLI_NAME,
            complete_var=f"_{CLI_NAME.replace('-', '_').upper()}_COMPLETE",
            shell=shell,
        ),
        highlight=False,
        markup=False,
    )


completion.__doc__ = (completion.__doc__ or "").format(cli=CLI_NAME)
