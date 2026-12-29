"""
Unit tests for the QEMU engine's pure logic.

Nothing here boots a VM: command construction, port allocation, seed-ISO
contents and state derivation are all testable without QEMU, and that is where
the mistakes that cost an hour of live debugging actually live. The live
end-to-end run is the separate, manual proof that these pieces compose.

``qemu_dir`` is redirected to a tmp_path in every test, so no test can touch the
real ``~/.kurukuru/qemu`` tree.
"""

from __future__ import annotations

import json
import socket
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

import kurukuru.engines.qemu as qemu_module
from kurukuru.config import Settings
from kurukuru.engines.base import (
    ComputeEngineError,
    ComputeTimeoutError,
    HypervisorUnavailableError,
    LaunchOptions,
)
from kurukuru.engines.ports import (
    PortAllocationError,
    allocate_port,
    is_port_free,
    wait_for_port_free,
    why_unavailable,
)
from kurukuru.engines.qemu import (
    HOST_IP,
    WINDOWS_WHPX_CPU,
    InstanceRuntime,
    QemuEngine,
    guest_profile,
)
from kurukuru.engines.qmp import QmpError
from kurukuru.engines.seed import VOLUME_LABEL, build_meta_data, build_seed_iso, read_seed_file
from kurukuru.models import InstanceStatus


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    return Settings(qemu_dir=str(tmp_path / "qemu"))


@pytest.fixture()
def eng(settings: Settings) -> QemuEngine:
    engine = QemuEngine(settings)
    engine._accel = "whpx"  # skip the live probe; acceleration is tested apart
    return engine


def _runtime(**overrides) -> InstanceRuntime:
    base = {"ssh_port": 2200, "qmp_port": 4400, "vnc_port": 5901, "cpus": 2,
            "memory": "2G", "accel": "whpx"}
    return InstanceRuntime(**{**base, **overrides})


# --------------------------------------------------------------------------- #
# Overlay disk command
# --------------------------------------------------------------------------- #
def test_overlay_command_is_a_backed_qcow2(eng, settings):
    cmd = eng.build_overlay_command("web", "5G")

    assert cmd[0] == settings.qemu_img_binary
    assert cmd[1] == "create"
    # -F declares the *backing* file's format; omitting it makes modern qemu-img
    # refuse (or, worse, probe) — which is exactly the bug this asserts against.
    assert cmd[2:4] == ["-f", "qcow2"]
    assert cmd[4:6] == ["-F", "qcow2"]
    assert cmd[6] == "-b"
    assert cmd[7].endswith(settings.qemu_base_image_name)
    assert cmd[8].endswith("disk.qcow2") and "web" in cmd[8]
    assert cmd[9] == "5G"  # size comes last, from the flavor


# --------------------------------------------------------------------------- #
# Launch command
# --------------------------------------------------------------------------- #
def test_launch_command_wires_ports_and_devices(eng, settings):
    cmd = eng.build_launch_command("web", _runtime())

    assert cmd[0] == settings.qemu_system_binary

    def value_after(flag: str) -> str:
        return cmd[cmd.index(flag) + 1]

    assert value_after("-name") == "web"
    assert value_after("-machine") == "q35"
    assert value_after("-smp") == "2"
    assert value_after("-m") == "2G"
    # SSH forward must be loopback-only: a VM port on 0.0.0.0 would expose the
    # guest to the whole LAN.
    assert value_after("-netdev") == f"user,id=n0,hostfwd=tcp:{HOST_IP}:2200-:22"
    assert value_after("-device") == "virtio-net-pci,netdev=n0"
    assert value_after("-qmp") == f"tcp:{HOST_IP}:4400,server,nowait"
    # -vnc takes a *display* number, not a port: 5901 -> :1
    assert value_after("-vnc") == f"{HOST_IP}:1,audiodev=noaudio"
    assert value_after("-display") == "none"
    assert value_after("-serial").startswith("file:")

    drives = [cmd[i + 1] for i, a in enumerate(cmd) if a == "-drive"]
    assert any(d.endswith("if=virtio,format=qcow2") and "disk.qcow2" in d for d in drives)
    assert any("seed.iso" in d and "media=cdrom" in d for d in drives)


def test_no_vm_opens_the_hosts_audio(eng):
    """QEMU's VNC server opens the host's default audio backend unless it is
    given one, which tied headless VMs to the desktop's PipeWire (PORTABILITY
    finding 34). The backend named has to exist and be the silent one, and
    `-audio none` must not come back: QEMU 8.0 and 8.1 exit on it."""
    for guest_os in ("linux", "windows"):
        cmd = eng.build_launch_command("web", _runtime(guest_os=guest_os))
        backend = cmd[cmd.index("-audiodev") + 1]
        assert backend == "none,id=noaudio"
        assert cmd[cmd.index("-vnc") + 1].endswith(",audiodev=noaudio")
        assert "-audio" not in cmd


def test_vnc_and_qmp_are_bound_to_loopback_only(eng):
    """Security guarantee behind the web console.

    The console proxy is meant to be the *only* route to a VM's framebuffer. If
    -vnc ever bound 0.0.0.0, every VM's screen — already logged in, no password
    on the RFB socket — would be served to the whole LAN. Same for QMP, which is
    full control of the hypervisor process.
    """
    cmd = eng.build_launch_command("web", _runtime())
    vnc = cmd[cmd.index("-vnc") + 1]
    qmp = cmd[cmd.index("-qmp") + 1]
    hostfwd = cmd[cmd.index("-netdev") + 1]

    assert vnc.startswith("127.0.0.1:")
    assert qmp.startswith("tcp:127.0.0.1:")
    assert "hostfwd=tcp:127.0.0.1:" in hostfwd
    for arg in cmd:
        assert "0.0.0.0" not in arg
        assert "::" not in arg  # no accidental IPv6 wildcard either


def test_launch_command_uses_whpx_when_accelerated(eng):
    cmd = eng.build_launch_command("web", _runtime())
    assert cmd[cmd.index("-accel") + 1] == "whpx,kernel-irqchip=off"


def test_launch_command_falls_back_to_tcg(settings):
    engine = QemuEngine(settings)
    engine._accel = "tcg"
    cmd = engine.build_launch_command("web", _runtime(accel="tcg"))
    # kernel-irqchip=off is a WHPX requirement and must not leak into TCG.
    assert cmd[cmd.index("-accel") + 1] == "tcg"


def test_cpu_model_is_whpx_safe_when_accelerated(eng):
    """WHPX dies with "Unexpected VP exit code 4" on -cpu max/host, before the
    guest writes a single serial line — so accelerated boots use qemu64."""
    cmd = eng.build_launch_command("web", _runtime())
    assert eng.cpu_model() == "qemu64"
    assert cmd[cmd.index("-cpu") + 1] == "qemu64"


def test_cpu_model_is_max_under_tcg(settings):
    engine = QemuEngine(settings)
    engine._accel = "tcg"
    assert engine.cpu_model() == "max"


def test_cpu_model_can_be_overridden_by_settings(tmp_path: Path):
    engine = QemuEngine(Settings(qemu_dir=str(tmp_path), qemu_cpu_model="Skylake-Client"))
    engine._accel = "whpx"
    assert engine.cpu_model() == "Skylake-Client"


# --------------------------------------------------------------------------- #
# ISO boot
# --------------------------------------------------------------------------- #
def test_blank_disk_command_has_no_backing_file(eng, settings):
    """An installer must write to empty space, not on top of someone's rootfs."""
    cmd = eng.build_blank_disk_command("inst", "10G")

    assert cmd[:4] == [settings.qemu_img_binary, "create", "-f", "qcow2"]
    assert "-b" not in cmd and "-F" not in cmd
    assert cmd[-1] == "10G"
    assert cmd[-2].endswith("disk.qcow2")


def test_iso_launch_attaches_media_and_boots_cd_first(eng):
    cmd = eng.build_launch_command("inst", _runtime(iso_path="C:\\isos\\alpine.iso"))

    drives = [cmd[i + 1] for i, a in enumerate(cmd) if a == "-drive"]
    assert any("alpine.iso" in d and "media=cdrom" in d for d in drives)
    # order=dc: CD first so the installer runs, disk second so the installed
    # system takes over once the CD is removed.
    assert cmd[cmd.index("-boot") + 1] == "order=dc,menu=on"


def test_iso_launch_carries_no_cloud_init_seed(eng):
    """A generic ISO ignores NoCloud; a second CD-ROM would only confuse boot."""
    cmd = eng.build_launch_command("inst", _runtime(iso_path="C:\\isos\\alpine.iso"))
    drives = [cmd[i + 1] for i, a in enumerate(cmd) if a == "-drive"]
    assert not any("seed.iso" in d for d in drives)


# --------------------------------------------------------------------------- #
# Guest OS drives the hardware (Phase 13)
# --------------------------------------------------------------------------- #
def _devices(cmd: list[str]) -> list[str]:
    return [cmd[i + 1] for i, a in enumerate(cmd) if a == "-device"]


def _drives(cmd: list[str]) -> list[str]:
    return [cmd[i + 1] for i, a in enumerate(cmd) if a == "-drive"]


def test_a_linux_guest_is_unchanged_by_the_windows_work(eng):
    """The regression that would matter most: Windows support must not have
    quietly re-specified every existing VM's hardware."""
    cmd = eng.build_launch_command("web", _runtime())

    assert any("if=virtio" in d for d in _drives(cmd))
    assert any(d.startswith("virtio-net-pci,") for d in _devices(cmd))
    assert "ich9-ahci,id=ahci" not in _devices(cmd)
    assert eng.cpu_model("whpx", "linux") == "qemu64"
    # DECISIONS #54 is a Windows-only fix. A Linux command line has to come out
    # byte-for-byte what it always has — same machine string, no -rtc flag at
    # all — the same bar the disk/NIC/display profile work was held to.
    assert cmd[cmd.index("-machine") + 1] == "q35"
    assert "-rtc" not in cmd


def test_a_windows_guest_gets_hardware_setup_has_drivers_for(eng):
    """The three inbox devices, together. Windows Setup finds no disk on
    virtio-blk and no network on virtio-net, and reports neither as a driver
    problem — it just shows an empty list."""
    cmd = eng.build_launch_command("win", _runtime(guest_os="windows"))

    devices = _devices(cmd)
    assert "ich9-ahci,id=ahci" in devices
    assert "ide-hd,bus=ahci.0,drive=hd0" in devices
    assert any(d.startswith("e1000e,") for d in devices)
    assert not any("virtio" in d for d in devices)
    assert not any("if=virtio" in d for d in _drives(cmd))


def test_windows_gets_the_copy_phase_fix(eng):
    """DECISIONS #54: q35 stalled Setup's copy phase below 30% on every
    attempt; an i440fx-family machine with hpet=off, plus -rtc
    base=localtime, took a real Windows 10 install through the entire copy
    phase reliably. Gated on guest_os == "windows" — see the paired Linux
    assertion in test_a_linux_guest_is_unchanged_by_the_windows_work."""
    cmd = eng.build_launch_command("win", _runtime(guest_os="windows"))

    assert cmd[cmd.index("-machine") + 1] == "pc,hpet=off"
    assert cmd[cmd.index("-rtc") + 1] == "base=localtime"


def test_the_ahci_controller_precedes_every_disk_that_names_it(eng):
    """A ``bus=ahci.N`` reference has to resolve to a controller QEMU has
    already seen, so argument order is load-bearing, not cosmetic."""
    cmd = eng.build_launch_command(
        "win", _runtime(guest_os="windows", volumes=["C:\\v\\data.qcow2"])
    )

    controller = cmd.index("ich9-ahci,id=ahci")
    referencing = [i for i, a in enumerate(cmd) if a.startswith(("ide-hd,", "ide-cd,"))]
    assert referencing, "expected at least one disk on the controller"
    assert controller < min(referencing)


def test_windows_volumes_get_their_own_ahci_ports_in_attach_order(eng):
    cmd = eng.build_launch_command(
        "win",
        _runtime(guest_os="windows", volumes=["C:\\v\\a.qcow2", "C:\\v\\b.qcow2"]),
    )

    devices = _devices(cmd)
    # Root disk on port 0, then volumes in the order the runtime file records.
    assert "ide-hd,bus=ahci.0,drive=hd0" in devices
    assert "ide-hd,bus=ahci.1,drive=hd1" in devices
    assert "ide-hd,bus=ahci.2,drive=hd2" in devices
    drives = _drives(cmd)
    assert any("a.qcow2" in d and "id=hd1" in d for d in drives)
    assert any("b.qcow2" in d and "id=hd2" in d for d in drives)


def test_the_windows_installer_iso_lands_after_the_data_disks(eng):
    """The CD takes the port after the last disk, so adding a volume never
    renumbers a disk the guest has already partitioned."""
    cmd = eng.build_launch_command(
        "win", _runtime(guest_os="windows", volumes=["C:\\v\\a.qcow2"],
                        iso_path="C:\\isos\\server.iso")
    )

    assert "ide-cd,bus=ahci.2,drive=cd0" in _devices(cmd)
    assert cmd[cmd.index("-boot") + 1] == "order=dc,menu=on"


def test_windows_gets_a_cpu_with_sse42(eng):
    """Windows 11 and Server 2025 refuse to run without SSE4.2/POPCNT, which
    qemu64 does not carry — so the Phase 5 "WHPX means qemu64" rule had to
    narrow to "WHPX and Linux means qemu64"."""
    assert eng.cpu_model("whpx", "windows") == WINDOWS_WHPX_CPU
    assert eng.cpu_model("whpx", "linux") == "qemu64"
    # The accelerator still has the final say where it must: host-derived
    # models are what break WHPX, and neither guest gets one.
    assert eng.cpu_model("whpx", "windows") not in ("max", "host")


def test_windows_is_never_given_virtio_gpu(eng):
    """Windows Setup has no virtio-gpu driver, so 'modern' graphics is not a
    slower choice there, it is a blank screen. Requesting it is ignored rather
    than honoured into an unusable console."""
    cmd = eng.build_launch_command(
        "win", _runtime(guest_os="windows", display="virtio")
    )
    assert cmd[cmd.index("-vga") + 1] == "std"
    # Linux may still ask for it.
    linux = eng.build_launch_command("web", _runtime(display="virtio"))
    assert linux[linux.index("-vga") + 1] == "virtio"


def test_an_unknown_guest_os_falls_back_to_linux_hardware(eng):
    """Runtime files predate this field. Reading one written before Windows
    existed must produce exactly the hardware that VM was built with."""
    assert guest_profile(None).disk_bus == "virtio"
    assert guest_profile("plan9").disk_bus == "virtio"


def test_no_seed_is_attached_when_none_was_generated(eng):
    """QEMU refuses to start if told to open a CD-ROM file that isn't there.

    An image without cloud-init gets no seed, so the launch args must not name
    one — otherwise the VM dies instantly with "Could not open seed.iso".
    """
    cmd = eng.build_launch_command("plain", _runtime(ssh_enabled=False))
    drives = [cmd[i + 1] for i, a in enumerate(cmd) if a == "-drive"]

    assert not any("seed.iso" in d for d in drives)
    assert any("disk.qcow2" in d for d in drives)


def test_seed_is_attached_for_cloud_images(eng):
    cmd = eng.build_launch_command("cloud", _runtime(ssh_enabled=True))
    drives = [cmd[i + 1] for i, a in enumerate(cmd) if a == "-drive"]
    assert any("seed.iso" in d and "media=cdrom" in d for d in drives)


def test_image_launch_has_no_boot_override(eng):
    """Cloud images boot from disk; forcing an order would be noise."""
    cmd = eng.build_launch_command("inst", _runtime())
    assert "-boot" not in cmd


def test_iso_instance_advertises_no_ssh_endpoint(eng):
    """No key injection means no SSH — the row must not imply otherwise."""
    eng._write_runtime("inst", _runtime(pid=99, iso_path="C:\\isos\\alpine.iso"))
    with (
        patch("kurukuru.engines.qemu.pid_alive", return_value=True),
        patch("kurukuru.engines.qemu.is_responsive", return_value=True),
    ):
        info = eng.get_instance_info("inst")

    assert info.status is InstanceStatus.RUNNING
    assert info.ip_address is None
    assert info.ssh_port is None
    assert info.vnc_port == 5901  # the console still works — that's the way in


def test_image_without_cloud_init_advertises_no_ssh_either(eng):
    """Same rule, different cause: no key injected means no endpoint to offer."""
    eng._write_runtime("plain", _runtime(pid=99, ssh_enabled=False))
    with (
        patch("kurukuru.engines.qemu.pid_alive", return_value=True),
        patch("kurukuru.engines.qemu.is_responsive", return_value=True),
    ):
        info = eng.get_instance_info("plain")

    assert info.status is InstanceStatus.RUNNING
    assert info.ip_address is None and info.ssh_port is None


def test_legacy_iso_runtime_file_still_hides_ssh(eng):
    """runtime.json written before ssh_enabled existed defaults it to True; an
    ISO VM already on disk must not start advertising SSH after an upgrade."""
    eng._write_runtime(
        "legacy", _runtime(pid=99, iso_path=r"C:\isos\alpine.iso", ssh_enabled=True)
    )
    with (
        patch("kurukuru.engines.qemu.pid_alive", return_value=True),
        patch("kurukuru.engines.qemu.is_responsive", return_value=True),
    ):
        info = eng.get_instance_info("legacy")

    assert info.ip_address is None and info.ssh_port is None


def test_iso_path_survives_a_stop_start_cycle(eng):
    """Restarting must re-attach the same media, not boot a blank disk."""
    eng._write_runtime("inst", _runtime(iso_path="C:\\isos\\alpine.iso"))
    assert eng._read_runtime("inst").iso_path == "C:\\isos\\alpine.iso"


# --------------------------------------------------------------------------- #
# Accelerator policy — speed vs. a console that can actually render
# --------------------------------------------------------------------------- #
def test_display_defaults_to_standard_graphics(eng):
    """std VGA needs no guest driver, so *something* renders for any OS —
    which is the whole point of arbitrary-guest ISO boot."""
    cmd = eng.build_launch_command("web", _runtime())
    assert cmd[cmd.index("-vga") + 1] == "std"


def test_display_can_be_switched_to_virtio(eng):
    """The -vga virtio form: one device, virtio-gpu plus VGA compatibility."""
    cmd = eng.build_launch_command("web", _runtime(display="virtio"))
    assert cmd[cmd.index("-vga") + 1] == "virtio"
    # Exactly one display adapter — never both.
    assert cmd.count("-vga") == 1


def test_display_survives_a_stop_start_cycle(eng):
    """Handing a restarted guest different hardware than it bound drivers to
    would break the console it was launched for."""
    eng._write_runtime("web", _runtime(display="virtio"))
    assert eng._read_runtime("web").display == "virtio"


def test_legacy_runtime_file_defaults_to_std(eng):
    """runtime.json written before the field existed ran std VGA."""
    import json
    path = eng._dir("old") / "runtime.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"ssh_port": 2200, "qmp_port": 4400, "vnc_port": 5900}))
    assert eng._read_runtime("old").display == "std"


def test_info_reports_the_display(eng):
    eng._write_runtime("web", _runtime(pid=1, display="virtio"))
    with (
        patch("kurukuru.engines.qemu.pid_alive", return_value=True),
        patch("kurukuru.engines.qemu.is_responsive", return_value=True),
    ):
        assert eng.get_instance_info("web").display == "virtio"


def test_hardware_acceleration_is_the_default_for_every_boot_mode(eng):
    """The forced-TCG rule for ISO instances is gone.

    It rested on "accelerated VMs can't render a console", which turned out to
    apply only to guests sitting in VGA text mode — and an ISO installer is
    exactly the kind of guest that switches to a framebuffer. Paying a ~30x boot
    penalty for that was a cost with no benefit.
    """
    assert eng.resolve_accel(None) == "whpx"
    assert eng.resolve_accel("auto") == "whpx"


def test_only_an_explicit_request_selects_software_emulation(eng):
    assert eng.resolve_accel("tcg") == "tcg"
    assert eng.resolve_accel("whpx") == "whpx"


def test_console_caveat_flags_only_text_mode_vga_under_whpx():
    """The real rule, not "WHPX means no console".

    Verified live: an Ubuntu cloud image (never leaves 80x25 text) renders
    nothing on std VGA under WHPX, while the same guest on virtio-gpu and an
    Alpine ISO on std VGA both render live.
    """
    caveat = QemuEngine.console_caveat("whpx", "std")
    assert caveat is not None and "text mode" in caveat

    # Every other combination is expected to work.
    assert QemuEngine.console_caveat("whpx", "virtio") is None
    assert QemuEngine.console_caveat("tcg", "std") is None
    assert QemuEngine.console_caveat("tcg", "virtio") is None


def test_console_caveat_treats_a_missing_display_as_std():
    """Pre-Phase-7 rows recorded no display; they all ran std VGA."""
    assert QemuEngine.console_caveat("whpx", None) is not None


def test_whpx_request_falls_back_when_unavailable(settings):
    engine = QemuEngine(settings)
    engine._accel = "tcg"  # host without Windows Hypervisor Platform
    assert engine.resolve_accel("whpx") == "tcg"


# --------------------------------------------------------------------------- #
# Platform-aware acceleration (Phase 9, Part A)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("platform", "expected"),
    [("win32", "whpx"), ("linux", "kvm"), ("darwin", "hvf"), ("freebsd", None)],
)
def test_the_accelerator_candidate_follows_the_platform(settings, monkeypatch, platform, expected):
    """Each OS has exactly one; probing for another host's is guaranteed to fail.

    The probe used to ask for WHPX unconditionally, so on Linux it always got
    an immediate error and every VM silently fell back to ~30x slower software
    emulation.
    """
    monkeypatch.setattr(qemu_module.sys, "platform", platform)
    assert QemuEngine(settings).native_accel() == expected


@pytest.mark.parametrize(
    ("accel", "expected"),
    [
        # kernel-irqchip=off is mandatory for WHPX and accepted by nothing else.
        ("whpx", "whpx,kernel-irqchip=off"),
        ("kvm", "kvm"),
        ("hvf", "hvf"),
        ("tcg", "tcg"),
        # An unknown name must never reach QEMU as an accelerator.
        ("nonsense", "tcg"),
    ],
)
def test_accel_argument_is_correct_per_backend(accel, expected):
    assert QemuEngine._accel_arg(accel) == expected


@pytest.mark.parametrize(
    ("accel", "expected"),
    [("whpx", "qemu64"), ("kvm", "host"), ("hvf", "host"), ("tcg", "max")],
)
def test_cpu_model_follows_the_accelerator(settings, accel, expected):
    """The WHPX workaround must not hobble guests on other accelerators.

    `qemu64` exists solely because WHPX dies on `max`/`host`. Under KVM, `host`
    is both correct and materially faster — passing the real CPU through gives
    the guest AES-NI and AVX instead of emulated substitutes.
    """
    assert QemuEngine(settings).cpu_model(accel) == expected


def test_a_foreign_accelerator_request_resolves_to_this_host(settings):
    """Asking for WHPX on a KVM host is a request QEMU cannot satisfy.

    Refusing the launch would be worse than honouring the spirit of it: the
    caller wanted hardware acceleration, and this host has some.
    """
    engine = QemuEngine(settings)
    engine._accel = "kvm"
    assert engine.resolve_accel("whpx") == "kvm"
    assert engine.resolve_accel("kvm") == "kvm"
    # An explicit request for software emulation is still honoured exactly.
    assert engine.resolve_accel("tcg") == "tcg"


def test_accelerated_means_hardware_backed_not_whpx(settings, monkeypatch):
    """`/health` and `/host/capacity` report this; it was `== "whpx"`.

    On a KVM host that reported accel_available: false while KVM was working
    perfectly, which is the dashboard telling the user to go fix a non-problem.
    """
    engine = QemuEngine(settings)
    monkeypatch.setattr(engine, "is_available", lambda: True)
    for accel, accelerated in (("whpx", True), ("kvm", True), ("hvf", True), ("tcg", False)):
        engine._accel = accel
        assert engine.describe()["accelerated"] is accelerated


def test_kvm_device_problems_are_reported_with_their_remedy(monkeypatch, tmp_path):
    """"Permission denied on /dev/kvm" has a specific fix; say it.

    Left to QEMU's own message this appears as a one-line stderr the fallback
    warning truncates, and the user concludes their CPU lacks virtualization.
    """
    import kurukuru.engines.qemu as module

    missing = tmp_path / "definitely-absent"
    monkeypatch.setattr(module, "Path", lambda p: missing if p == "/dev/kvm" else Path(p))
    reason = QemuEngine._kvm_unavailable_reason()
    assert reason is not None and "does not exist" in reason

    present = tmp_path / "kvm"
    present.write_bytes(b"")
    monkeypatch.setattr(module, "Path", lambda p: present if p == "/dev/kvm" else Path(p))
    monkeypatch.setattr(module.os, "access", lambda path, mode: False)
    reason = QemuEngine._kvm_unavailable_reason()
    assert reason is not None and "kvm' group" in reason


def test_accel_is_taken_from_the_runtime_not_the_host(settings):
    """Two VMs on one host can run under different accelerators."""
    engine = QemuEngine(settings)
    engine._accel = "whpx"
    tcg_cmd = engine.build_launch_command("a", _runtime(accel="tcg"))
    whpx_cmd = engine.build_launch_command("b", _runtime(accel="whpx"))

    assert tcg_cmd[tcg_cmd.index("-accel") + 1] == "tcg"
    assert tcg_cmd[tcg_cmd.index("-cpu") + 1] == "max"
    assert whpx_cmd[whpx_cmd.index("-accel") + 1] == "whpx,kernel-irqchip=off"
    assert whpx_cmd[whpx_cmd.index("-cpu") + 1] == "qemu64"


def test_info_reports_the_accelerator(eng):
    eng._write_runtime("web", _runtime(pid=1234, accel="tcg"))
    with (
        patch("kurukuru.engines.qemu.pid_alive", return_value=True),
        patch("kurukuru.engines.qemu.is_responsive", return_value=True),
    ):
        assert eng.get_instance_info("web").accel == "tcg"


def test_probe_falls_back_to_tcg_when_qemu_exits_immediately(settings, monkeypatch):
    """An accelerator QEMU refuses to start under is not available.

    The platform is pinned so the probe actually reaches QEMU: on Linux the
    /dev/kvm pre-check answers first and QEMU is never run, which is correct
    behaviour and made this assertion about *how* the answer was reached fail
    on the Part B host.
    """
    monkeypatch.setattr(qemu_module.sys, "platform", "win32")
    engine = QemuEngine(settings)
    with patch("kurukuru.engines.qemu.subprocess.run") as run:
        run.return_value = subprocess.CompletedProcess(
            args=[], returncode=1, stdout="", stderr="whpx: Failed to enable partition"
        )
        assert engine.accel() == "tcg"
    assert engine.accel() == "tcg"  # cached, no second probe
    assert run.call_count == 1


@pytest.mark.parametrize("platform, expected", [("win32", "whpx"), ("linux", "kvm"), ("darwin", "hvf")])
def test_probe_reports_the_platform_accelerator_when_qemu_stays_up(
    settings, monkeypatch, platform, expected
):
    """A probe that survives its timeout means the accelerator works.

    Parameterised over the platform rather than asserting "whpx", which is what
    this test used to do — so it passed on the machine it was written on and
    failed on Linux, where the probe correctly reports kvm (or tcg when
    /dev/kvm is missing, as on the Part B host). The mechanism under test is
    the same everywhere: QEMU started with -S sits there, so the timeout *is*
    the success signal.
    """
    monkeypatch.setattr(qemu_module.sys, "platform", platform)
    # The Linux candidate is gated on /dev/kvm; this test is about the probe.
    monkeypatch.setattr(QemuEngine, "_kvm_unavailable_reason", staticmethod(lambda: None))
    engine = QemuEngine(settings)
    with patch(
        "kurukuru.engines.qemu.subprocess.run",
        side_effect=subprocess.TimeoutExpired(cmd="qemu", timeout=6),
    ):
        assert engine.accel() == expected


def test_probe_skips_qemu_entirely_when_dev_kvm_is_missing(settings, monkeypatch):
    """No point starting QEMU to be told what /dev/kvm already said.

    This is the Part B host's situation: a cloud VM whose provider exposes no
    nested virtualization. The reason reaches the log in the user's terms
    instead of as a truncated QEMU stderr.
    """
    monkeypatch.setattr(qemu_module.sys, "platform", "linux")
    monkeypatch.setattr(
        QemuEngine, "_kvm_unavailable_reason", staticmethod(lambda: "/dev/kvm does not exist")
    )
    engine = QemuEngine(settings)
    with patch("kurukuru.engines.qemu.subprocess.run") as run:
        assert engine.accel() == "tcg"
    run.assert_not_called()


# --------------------------------------------------------------------------- #
# Port allocation
# --------------------------------------------------------------------------- #
def _a_free_port() -> int:
    """Probe the OS for a port that is free *right now*.

    Hardcoding numbers here would make these tests depend on whatever else the
    host happens to be listening on — including a VM this project itself left
    running on 2200.
    """
    import socket

    with socket.socket() as probe:
        probe.bind((HOST_IP, 0))
        return probe.getsockname()[1]


def test_allocate_port_returns_the_lowest_free_port():
    port = _a_free_port()
    assert allocate_port(port, port + 5) == port


def test_allocate_port_skips_reserved():
    port = _a_free_port()
    assert allocate_port(port, port + 5, reserved={port}) != port


def test_allocate_port_skips_a_port_in_use():
    import socket

    with socket.socket() as held:
        held.bind((HOST_IP, 0))
        held.listen(1)
        busy = held.getsockname()[1]
        assert is_port_free(busy) is False
        assert allocate_port(busy, busy + 5) != busy


def test_allocate_port_exhausted_range_raises():
    port = _a_free_port()
    with pytest.raises(PortAllocationError):
        allocate_port(port, port + 2, reserved={port, port + 1, port + 2})


def test_allocate_port_rejects_an_inverted_range():
    with pytest.raises(PortAllocationError):
        allocate_port(2300, 2200)


# --------------------------------------------------------------------------- #
# is_port_free against real sockets — DECISIONS #76 and #80
#
# All three cases, because each alone passes against a wrong probe: "says free
# after a TIME_WAIT" is also true of a probe that ignores listeners entirely.
# --------------------------------------------------------------------------- #
def _leave_time_wait(*, listener_reuses_address: bool) -> int:
    import socket

    with socket.socket() as listener:
        if listener_reuses_address:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((HOST_IP, 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        with socket.create_connection((HOST_IP, port), timeout=5) as client:
            server, _ = listener.accept()
            server.close()  # the VM's side first, as when QEMU exits
            assert client.recv(1) == b""
    return port


def test_a_port_a_stopped_vm_left_in_time_wait_is_free():
    """The defect shipped in 0.1.5: an SSH session open across a stop made the
    next start fail with "in use by another process" for up to 60 seconds."""
    port = _leave_time_wait(listener_reuses_address=True)  # as QEMU's does on POSIX
    assert is_port_free(port) is True


@pytest.mark.posix
@pytest.mark.skipif(sys.platform == "win32", reason="Windows never refuses a TIME_WAIT")
def test_a_time_wait_from_a_plain_listener_is_still_taken():
    """Linux lets a bind past only if both sockets reuse addresses. QEMU's bind
    would be refused here, so "free" would be the wrong answer."""
    port = _leave_time_wait(listener_reuses_address=False)
    assert is_port_free(port) is False


@pytest.mark.parametrize("reuses", [True, False])
def test_a_live_listener_is_never_free(reuses):
    """With the reusing listener this is the Windows trap: SO_REUSEADDR on the
    probe would bind straight over a live port there and call it free."""
    import socket

    with socket.socket() as held:
        if reuses:
            held.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        held.bind((HOST_IP, 0))
        held.listen(1)
        assert is_port_free(held.getsockname()[1]) is False


def test_the_backend_starts_again_while_its_old_connections_fade():
    """A followed event stream open across a service restart kept the backend down
    for 67 s: `serve` took the TIME_WAIT for another program."""
    from kurukuru.cli.serve import _refuse_if_port_unusable

    _refuse_if_port_unusable(HOST_IP, _leave_time_wait(listener_reuses_address=True))


@pytest.mark.parametrize("reuses", [True, False])
def test_the_backend_still_refuses_a_port_something_listens_on(reuses):
    import socket

    from kurukuru.cli.errors import CliError
    from kurukuru.cli.serve import _refuse_if_port_unusable

    with socket.socket() as held:
        if reuses:
            held.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        held.bind((HOST_IP, 0))
        held.listen(1)
        with pytest.raises(CliError, match="already listening"):
            _refuse_if_port_unusable(*held.getsockname())


class _ReservedSocket:
    """A bind refused the way Windows refuses one in an excluded port range.
    Faked because which ranges exist changes at every reboot."""

    def __init__(self, *args): ...
    def __enter__(self): return self
    def __exit__(self, *args): ...
    def setsockopt(self, *args): ...

    def bind(self, address):
        exc = PermissionError(13, "forbidden by its access permissions")
        exc.winerror = 10013
        raise exc


def test_a_port_windows_reserved_is_not_blamed_on_a_process(monkeypatch):
    """Found live: 11 consecutive ports refused with nothing listening on any.
    The ranges move at reboot, so a VM's pinned port can land in one."""
    from kurukuru.engines import ports

    monkeypatch.setattr(ports.socket, "socket", _ReservedSocket)
    assert is_port_free(22300) is False
    reason = why_unavailable(22300)
    assert "reserved by Windows" in reason and "excludedportrange" in reason
    with pytest.raises(PortAllocationError, match=r"2 reserved by Windows"):
        allocate_port(22300, 22302, reserved={22301})


def _reserve(monkeypatch, *ranges):
    """Refuse those ports the way Windows does, and leave the rest to the system."""
    from kurukuru.engines import ports

    class Socket(ports.socket.socket):
        def bind(self, address):
            if any(low <= address[1] <= high for low, high in ranges):
                _ReservedSocket().bind(address)
            super().bind(address)

    monkeypatch.setattr(ports.socket, "socket", Socket)


def test_a_pool_windows_took_whole_does_not_stop_a_launch(eng, monkeypatch):
    """Found live: 2180-2379 went in the middle of a session, and with it every
    launch until the next restart."""
    s = eng._settings
    _reserve(monkeypatch, (s.qemu_ssh_port_min - 20, s.qemu_ssh_port_max + 80))
    first = eng._allocate_runtime("a", cpus=1, memory="1G", accel="tcg")
    second = eng._allocate_runtime("b", cpus=1, memory="1G", accel="tcg")
    spare = s.qemu_ssh_port_min + 20000
    assert spare <= first.ssh_port < second.ssh_port < spare + 800
    assert s.qemu_qmp_port_min <= first.qmp_port <= s.qemu_qmp_port_max


def test_the_spare_pool_is_only_for_ports_windows_took(monkeypatch):
    """A pool full of our own VMs is a limit someone set."""
    port = 21300
    with pytest.raises(PortAllocationError):
        allocate_port(port, port + 1, reserved={port, port + 1})


def test_a_stopped_vm_whose_port_windows_took_starts_on_another(eng, monkeypatch):
    runtime = eng._allocate_runtime("a", cpus=1, memory="1G", accel="tcg")
    old = runtime.ssh_port
    _reserve(monkeypatch, (old, old))
    monkeypatch.setattr(eng, "_spawn", lambda name, r: None)
    monkeypatch.setattr(eng, "_wait_for_ssh", lambda *a: 0.0)
    eng.start_instance("a")
    moved = eng._read_runtime("a")
    assert moved.ssh_port != old
    assert (moved.qmp_port, moved.vnc_port) == (runtime.qmp_port, runtime.vnc_port)


def test_a_port_a_process_holds_is_still_called_in_use():
    import socket

    with socket.socket() as held:
        held.bind((HOST_IP, 0))
        held.listen(1)
        port = held.getsockname()[1]
        assert why_unavailable(port) == "in use by another process"
        with pytest.raises(PortAllocationError) as caught:
            allocate_port(port, port)
        assert "Windows" not in str(caught.value)


# --------------------------------------------------------------------------- #
# wait_for_port_free — the just-killed-our-own-process race
#
# Forced for real per CONTRIBUTING's rule ("prove a new guard fires. Break
# something on purpose."): a mock proves the retry loop's arithmetic, not that
# it survives the actual OS behaviour it exists for. A single is_port_free()
# check right after TerminateProcess is empirically racy on this host — see
# wait_for_port_free's docstring — so these bind a real port in a real child
# process and kill it the same way QemuEngine._force_off does.
# --------------------------------------------------------------------------- #
def _spawn_port_holder() -> tuple[subprocess.Popen, int]:
    """A child process that binds a port, prints it, and holds it until killed."""
    proc = subprocess.Popen(
        [
            sys.executable, "-c",
            "import socket,time\n"
            "s = socket.socket()\n"
            "s.bind(('127.0.0.1', 0))\n"
            "print(s.getsockname()[1], flush=True)\n"
            "s.listen(1)\n"
            "time.sleep(30)\n",
        ],
        stdout=subprocess.PIPE, text=True,
    )
    port = int(proc.stdout.readline())
    return proc, port


def test_wait_for_port_free_recovers_from_a_just_killed_processs_race():
    """The race this function exists for, forced rather than hoped for: kill a
    process holding a port and attempt the rebind immediately, with no delay
    at all -- the worst case start_instance can actually hit after
    stop_instance's forced-kill backstop."""
    proc, port = _spawn_port_holder()
    try:
        # The premise: genuinely busy before anything happens.
        with socket.socket() as probe, pytest.raises(OSError):
            probe.bind(("127.0.0.1", port))

        proc.kill()  # TerminateProcess on Windows -- what _force_off does
        # No sleep here on purpose: this is the exact moment start_instance's
        # retry has to survive.
        assert wait_for_port_free(port, timeout=2.0) is True
    finally:
        proc.kill()
        proc.wait(timeout=5)


def test_wait_for_port_free_still_refuses_a_port_someone_else_genuinely_holds():
    """The other branch of the same guard: a port held for the *entire*
    window is a real conflict, not the transient race above, and must still
    be reported as not-free rather than the retry papering over it forever."""
    with socket.socket() as held:
        held.bind((HOST_IP, 0))
        held.listen(1)
        assert wait_for_port_free(held.getsockname()[1], timeout=0.2) is False


def test_runtime_allocation_gives_three_distinct_ports_in_range(monkeypatch, eng, settings):
    # Windows may have set aside the whole pool on the computer running this.
    monkeypatch.setattr("kurukuru.engines.ports._bind_error", lambda port, host: None)
    runtime = eng._allocate_runtime("web", cpus=1, memory="1G")

    assert settings.qemu_ssh_port_min <= runtime.ssh_port <= settings.qemu_ssh_port_max
    assert settings.qemu_qmp_port_min <= runtime.qmp_port <= settings.qemu_qmp_port_max
    assert settings.qemu_vnc_port_min <= runtime.vnc_port <= settings.qemu_vnc_port_max
    assert len({runtime.ssh_port, runtime.qmp_port, runtime.vnc_port}) == 3


def test_ports_of_other_instances_are_reserved_even_when_stopped(eng):
    """A stopped VM's ports are unbound but still belong to it."""
    first = eng._allocate_runtime("one", cpus=1, memory="1G")
    eng._write_runtime("one", first)  # 'one' is not running: nothing is bound

    second = eng._allocate_runtime("two", cpus=1, memory="1G")
    assert second.ssh_port != first.ssh_port
    assert second.qmp_port != first.qmp_port
    assert second.vnc_port != first.vnc_port


# --------------------------------------------------------------------------- #
# NoCloud seed ISO
# --------------------------------------------------------------------------- #
def test_seed_iso_round_trips_user_data(tmp_path: Path):
    user_data = "#cloud-config\nusers:\n  - name: iaas\n"
    iso = build_seed_iso(
        tmp_path / "seed.iso", user_data=user_data, meta_data=build_meta_data("web")
    )

    assert iso.exists()
    assert read_seed_file(iso, "user-data") == user_data


def test_seed_iso_meta_data_carries_instance_id_and_hostname(tmp_path: Path):
    iso = build_seed_iso(
        tmp_path / "seed.iso", user_data="#cloud-config\n", meta_data=build_meta_data("web-01")
    )
    meta = read_seed_file(iso, "meta-data")
    assert "instance-id: web-01" in meta
    assert "local-hostname: web-01" in meta


def test_seed_iso_volume_label_is_cidata(tmp_path: Path):
    """NoCloud finds the volume *by label*; get this wrong and no VM has a user."""
    import pycdlib

    iso_path = build_seed_iso(
        tmp_path / "seed.iso", user_data="#cloud-config\n", meta_data=build_meta_data("web")
    )
    iso = pycdlib.PyCdlib()
    iso.open(str(iso_path))
    try:
        label = iso.pvd.volume_identifier.decode("utf-8").strip()
    finally:
        iso.close()
    assert label == VOLUME_LABEL == "CIDATA"


def test_seed_iso_omits_network_config_when_not_supplied(tmp_path: Path):
    from kurukuru.engines.seed import SeedIsoError

    iso = build_seed_iso(
        tmp_path / "seed.iso", user_data="#cloud-config\n", meta_data=build_meta_data("web")
    )
    with pytest.raises(SeedIsoError):
        read_seed_file(iso, "network-config")


def test_network_config_overrides_the_dhcp_nameserver(eng):
    """SLIRP's DNS proxy NXDOMAINs everything on Windows, so the guest must be
    told to use real resolvers *instead of* the DHCP-supplied one."""
    import yaml

    config = yaml.safe_load(eng._build_network_config())
    ethernet = config["ethernets"]["default"]

    assert config["version"] == 2
    assert ethernet["dhcp4"] is True  # address/route still come from DHCP
    assert ethernet["dhcp4-overrides"]["use-dns"] is False
    assert ethernet["nameservers"]["addresses"] == ["1.1.1.1", "8.8.8.8"]
    assert ethernet["match"]["name"] == "en*"


def test_network_config_is_omitted_when_nameservers_are_empty(tmp_path: Path):
    engine = QemuEngine(Settings(qemu_dir=str(tmp_path), qemu_guest_nameservers=[]))
    assert engine._build_network_config() is None


def test_engine_seed_carries_the_network_config(eng, tmp_path: Path):
    (eng._dir("web")).mkdir(parents=True)
    rendered = tmp_path / "web.yaml"
    rendered.write_text("#cloud-config\n", encoding="utf-8")
    eng._write_seed("web", str(rendered))

    network = read_seed_file(eng._dir("web") / "seed.iso", "network-config")
    assert "1.1.1.1" in network


def test_engine_seed_matches_the_generated_cloud_init(eng, tmp_path: Path, monkeypatch):
    """The ISO must carry byte-identical YAML to what Multipass would receive."""
    from kurukuru import cloud_init

    document = cloud_init.render_user_data(
        "web", Settings(ssh_key_dir=str(tmp_path / "keys"))
    )
    rendered = tmp_path / "web.yaml"
    rendered.write_text(document, encoding="utf-8")

    (eng._dir("web")).mkdir(parents=True)
    eng._write_seed("web", str(rendered))

    assert read_seed_file(eng._dir("web") / "seed.iso", "user-data") == document
    assert document.startswith("#cloud-config\n")
    # The *configured* default, not a literal. This asserted "iaas" until
    # 0.1.2 renamed it, which made a test about "the seed carries our login"
    # fail for a reason that had nothing to do with seeds.
    from kurukuru.config import get_settings

    assert get_settings().default_vm_user in document
    assert "ssh_authorized_keys" in document


# --------------------------------------------------------------------------- #
# Graceful stop
# --------------------------------------------------------------------------- #
class _Guest:
    """A VM on a fake clock that powers off ``off_after`` seconds after the
    ``needs``-th press of its power button, or never."""

    def __init__(self, monkeypatch, *, needs: int, off_after: float = 3.0, fail_press: int = 0):
        self.now, self.presses, self.off_at, self.killed = 0.0, [], None, False
        self.needs, self.off_after, self.fail_press = needs, off_after, fail_press
        monkeypatch.setattr("kurukuru.engines.qemu.time.monotonic", lambda: self.now)
        monkeypatch.setattr("kurukuru.engines.qemu.time.sleep", self._sleep)
        monkeypatch.setattr("kurukuru.engines.qemu.system_powerdown", self._press)
        monkeypatch.setattr("kurukuru.engines.qemu.pid_alive", lambda pid: self.alive)
        monkeypatch.setattr(QemuEngine, "_force_off", self._force_off)

    @property
    def alive(self) -> bool:
        return self.off_at is None or self.now < self.off_at

    def _sleep(self, seconds):
        self.now += seconds

    def _press(self, host, port):
        self.presses.append(self.now)
        if len(self.presses) == self.fail_press:
            raise QmpError("connection refused")
        if len(self.presses) == self.needs:
            self.off_at = self.now + self.off_after

    def _force_off(self, name, runtime):
        self.killed = True


def test_a_windows_guest_with_its_display_off_is_asked_twice(eng, monkeypatch):
    """The first press only wakes the display (DECISIONS #95)."""
    eng._write_runtime("win", _runtime(pid=1234, guest_os="windows"))
    guest = _Guest(monkeypatch, needs=2)
    eng.stop_instance("win")

    assert guest.presses == [0.0, 5.0]
    assert not guest.killed
    assert eng._read_runtime("win").pid is None


def test_a_guest_that_is_off_within_five_seconds_is_asked_once(eng, monkeypatch):
    eng._write_runtime("win", _runtime(pid=1234, guest_os="windows"))
    guest = _Guest(monkeypatch, needs=1)
    eng.stop_instance("win")

    assert guest.presses == [0.0]
    assert not guest.killed


def test_a_windows_guest_that_never_answers_is_asked_twice_then_killed(eng, monkeypatch, settings):
    eng._write_runtime("win", _runtime(pid=1234, guest_os="windows"))
    guest = _Guest(monkeypatch, needs=99)
    eng.stop_instance("win")

    assert len(guest.presses) == 2
    assert guest.killed and guest.now == settings.qemu_shutdown_timeout_seconds


def test_a_second_press_that_is_not_delivered_does_not_fail_the_stop(eng, monkeypatch):
    """The guest can power off between the check and the press."""
    eng._write_runtime("win", _runtime(pid=1234, guest_os="windows"))
    guest = _Guest(monkeypatch, needs=1, off_after=6.0, fail_press=2)
    eng.stop_instance("win")

    assert len(guest.presses) == 2
    assert not guest.killed


def test_a_linux_guest_is_still_asked_once(eng, monkeypatch):
    eng._write_runtime("web", _runtime(pid=1234))
    guest = _Guest(monkeypatch, needs=1, off_after=20.0)
    eng.stop_instance("web")

    assert guest.presses == [0.0]
    assert not guest.killed


# --------------------------------------------------------------------------- #
# State derivation
# --------------------------------------------------------------------------- #
def test_info_missing_directory_means_terminated(eng):
    info = eng.get_instance_info("ghost")
    assert info.exists is False and info.status is None


def test_info_dead_pid_means_stopped_with_ports_retained(eng):
    eng._write_runtime("web", _runtime(pid=None))
    with patch("kurukuru.engines.qemu.pid_alive", return_value=False):
        info = eng.get_instance_info("web")

    assert info.exists is True
    assert info.status is InstanceStatus.STOPPED
    assert info.ip_address is None  # nothing to connect to while powered off
    assert info.ssh_port == 2200 and info.vnc_port == 5901 and info.qmp_port == 4400
    assert info.pid is None


def test_info_live_pid_and_responsive_qmp_means_running(eng):
    eng._write_runtime("web", _runtime(pid=1234))
    with (
        patch("kurukuru.engines.qemu.pid_alive", return_value=True),
        patch("kurukuru.engines.qemu.is_responsive", return_value=True),
        patch.object(QemuEngine, "_probe_ssh_banner", return_value="SSH-2.0-x"),
    ):
        info = eng.get_instance_info("web")

    assert info.status is InstanceStatus.RUNNING
    assert info.ip_address == HOST_IP
    assert info.pid == 1234


def test_a_booting_guest_is_running_but_has_no_address_yet(eng):
    """The VM process is up; the guest is not. Those are different claims.

    QMP answers about a second after spawn, while the guest takes anywhere from
    twenty seconds to four minutes to start sshd — measured at 254s on a TCG
    host. Reporting an address on liveness alone let a background reconcile
    pass promote the row to Running mid-boot, so `launch --wait` returned on an
    instance that refused connections for another four minutes.
    """
    eng._write_runtime("web", _runtime(pid=1234))
    with (
        patch("kurukuru.engines.qemu.pid_alive", return_value=True),
        patch("kurukuru.engines.qemu.is_responsive", return_value=True),
        patch.object(QemuEngine, "_probe_ssh_banner", return_value=None),  # still booting
    ):
        info = eng.get_instance_info("web")

    assert info.status is InstanceStatus.RUNNING  # the hypervisor is running it
    assert info.ip_address is None                # but there is nowhere to go yet
    # The port is still reported: it is pinned for the instance's life, and the
    # UI shows where SSH *will* be.
    assert info.ssh_port == 2200


def test_the_readiness_probe_is_skipped_for_guests_with_no_key(eng):
    """An ISO guest never serves SSH, so probing it would only cost a second."""
    eng._write_runtime("inst", _runtime(pid=99, iso_path="/isos/alpine.iso"))
    with (
        patch("kurukuru.engines.qemu.pid_alive", return_value=True),
        patch("kurukuru.engines.qemu.is_responsive", return_value=True),
        patch.object(QemuEngine, "_probe_ssh_banner") as probe,
    ):
        info = eng.get_instance_info("inst")

    probe.assert_not_called()
    assert info.status is InstanceStatus.RUNNING and info.ip_address is None


def test_info_live_pid_but_nothing_bound_to_qmp_is_not_running(eng):
    """Guards against a recycled pid being read as 'the VM is up'.

    A dead QEMU releases its QMP port, so nothing is bound to it. That, rather
    than a failed handshake, is what identifies a stale pid — see _liveness.
    """
    eng._write_runtime("web", _runtime(pid=1234))
    with (
        patch("kurukuru.engines.qemu.pid_alive", return_value=True),
        patch("kurukuru.engines.qemu.is_responsive", return_value=False),
        patch("kurukuru.engines.qemu.is_port_free", return_value=True),
    ):
        assert eng.get_instance_info("web").status is InstanceStatus.STOPPED


def test_info_directory_without_runtime_is_error(eng):
    eng._dir("halfbuilt").mkdir(parents=True)
    info = eng.get_instance_info("halfbuilt")
    assert info.exists is True and info.status is InstanceStatus.ERROR


def test_list_instances_covers_every_directory(eng):
    eng._write_runtime("a", _runtime(ssh_port=2200, qmp_port=4400, vnc_port=5900))
    eng._write_runtime("b", _runtime(ssh_port=2201, qmp_port=4401, vnc_port=5901))
    with patch("kurukuru.engines.qemu.pid_alive", return_value=False):
        listing = eng.list_instances()

    assert set(listing) == {"a", "b"}
    assert all(i.status is InstanceStatus.STOPPED for i in listing.values())


def test_list_instances_empty_when_nothing_provisioned(eng):
    assert eng.list_instances() == {}


# --------------------------------------------------------------------------- #
# Runtime persistence
# --------------------------------------------------------------------------- #
def test_runtime_round_trips_through_disk(eng):
    eng._write_runtime("web", _runtime(pid=99, accel="whpx"))
    loaded = eng._read_runtime("web")

    assert loaded == _runtime(pid=99, accel="whpx")
    assert loaded.vnc_display == 1  # 5901 -> :1


def test_unreadable_runtime_file_is_tolerated(eng):
    path = eng._dir("web") / "runtime.json"
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    assert eng._read_runtime("web") is None


def test_runtime_file_from_a_future_schema_is_ignored(eng):
    path = eng._dir("web") / "runtime.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"ssh_port": 2200, "unexpected": True}), encoding="utf-8")
    assert eng._read_runtime("web") is None


def test_start_without_runtime_state_fails_loudly(eng):
    eng._dir("web").mkdir(parents=True)
    with pytest.raises(ComputeEngineError, match="No QEMU runtime state"):
        eng.start_instance("web")


def test_start_refuses_when_a_pinned_port_was_taken(eng):
    """A port held for the whole wait window is a genuine conflict, not the
    transient just-killed-our-own-process race wait_for_port_free exists for
    — it must still be refused, just after waiting rather than instantly."""
    import socket

    eng._settings.qemu_port_release_timeout_seconds = 0.05
    with socket.socket() as held:
        held.bind((HOST_IP, 0))
        held.listen(1)
        eng._write_runtime("web", _runtime(ssh_port=held.getsockname()[1]))
        with patch("kurukuru.engines.qemu.pid_alive", return_value=False):
            with pytest.raises(ComputeEngineError, match="pinned SSH port"):
                eng.start_instance("web")


def test_destroy_is_idempotent_for_an_unknown_instance(eng):
    eng.destroy_instance("never-existed")  # must not raise


def test_destroy_removes_the_instance_directory(eng):
    eng._write_runtime("web", _runtime(pid=None))
    (eng._dir("web") / "disk.qcow2").write_bytes(b"stub")
    with patch("kurukuru.engines.qemu.pid_alive", return_value=False):
        eng.destroy_instance("web")
    assert not eng._dir("web").exists()


# --------------------------------------------------------------------------- #
# Subprocess failure translation
# --------------------------------------------------------------------------- #
def test_missing_binary_raises_hypervisor_unavailable(eng):
    with patch("kurukuru.engines.qemu.subprocess.run", side_effect=FileNotFoundError()):
        with pytest.raises(HypervisorUnavailableError):
            eng._run(["qemu-img", "info"], timeout=5)


def test_timeout_raises_compute_timeout(eng):
    with patch(
        "kurukuru.engines.qemu.subprocess.run",
        side_effect=subprocess.TimeoutExpired(cmd="qemu-img", timeout=5),
    ):
        with pytest.raises(ComputeTimeoutError):
            eng._run(["qemu-img", "info"], timeout=5)


def test_nonzero_exit_carries_stderr(eng):
    with patch("kurukuru.engines.qemu.subprocess.run") as run:
        run.return_value = subprocess.CompletedProcess(
            args=[], returncode=1, stdout="", stderr="Could not open backing file"
        )
        with pytest.raises(ComputeEngineError) as exc:
            eng._run(["qemu-img", "create"], timeout=5)

    assert exc.value.returncode == 1
    assert "backing file" in (exc.value.stderr or "")


def test_is_available_false_when_qemu_is_missing(eng):
    with patch("kurukuru.engines.qemu.subprocess.run", side_effect=FileNotFoundError()):
        assert eng.is_available() is False


def test_windows_does_not_get_a_different_accelerator(eng):
    """A Windows-specific TCG default lived here briefly and was withdrawn.

    It was added on "WHPX stalls, TCG progresses" and removed once longer runs
    showed TCG stalling too — further along, still writing nothing to disk. The
    default would have cost a ~30x slowdown and bought no working install, so
    the honest state is that guest OS does not steer the accelerator.
    """
    assert eng.resolve_accel(None, "windows") == eng.accel()
    assert eng.resolve_accel(None, "linux") == eng.accel()
    assert eng.resolve_accel(None) == eng.accel()


def test_an_explicit_accelerator_is_still_honoured(eng):
    assert eng.resolve_accel("tcg", "windows") == "tcg"
    assert eng.resolve_accel(eng.accel(), "windows") == eng.accel()


# --------------------------------------------------------------------------- #
# clone_disk's timeout-vs-completed race — measured directly (DECISIONS #58):
# a real Windows disk's `qemu-img convert` can finish writing every byte and
# only then be killed by Python's own subprocess timeout before it returns,
# reporting a completed clone as failed. clone_disk must verify before
# trusting that verdict.
# --------------------------------------------------------------------------- #
def _stage_source_disk(eng, name: str) -> Path:
    disk = eng._disk_path(name)
    disk.parent.mkdir(parents=True, exist_ok=True)
    disk.write_bytes(b"not a real qcow2, just needs to exist")
    return disk


def test_clone_disk_treats_a_timed_out_but_intact_conversion_as_success(eng):
    """The exact scenario measured: convert times out, but the file it wrote
    is complete. clone_disk must not report failure for a clone that actually
    finished."""
    _stage_source_disk(eng, "web")

    def fake_run(cmd, **kwargs):
        if "convert" in cmd:
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=kwargs.get("timeout"))
        # "check" -- report intact, as the real qemu-img did on the file this
        # bug was found against.
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    with patch("kurukuru.engines.qemu.subprocess.run", side_effect=fake_run):
        eng.clone_disk("web", "webclone")  # must not raise


def test_clone_disk_still_raises_when_the_timed_out_image_is_broken(eng):
    """The other branch: a timeout whose file genuinely is not intact is a
    real failure, not this timing artifact, and must still be reported --
    naming the setting to change, per CONTRIBUTING's rule that a failure
    message should tell the reader what to do, not just that something broke.
    """
    _stage_source_disk(eng, "web")

    def fake_run(cmd, **kwargs):
        if "convert" in cmd:
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=kwargs.get("timeout"))
        return subprocess.CompletedProcess(
            args=cmd, returncode=1, stdout="", stderr="qcow2: Image is corrupt"
        )

    with patch("kurukuru.engines.qemu.subprocess.run", side_effect=fake_run):
        with pytest.raises(ComputeTimeoutError, match="qemu_snapshot_timeout_seconds"):
            eng.clone_disk("web", "webclone")


# --------------------------------------------------------------------------- #
# Cloning carries the guest family
# --------------------------------------------------------------------------- #
def _clone_engine(eng):
    """boot_cloned_instance with the two side effects that need a real VM
    stubbed out, so the runtime file it writes can be inspected directly."""
    return patch.object(eng, "_spawn"), patch.object(eng, "_wait_for_ssh", return_value=1.0)


def test_cloning_a_windows_instance_keeps_windows_hardware(eng):
    """The clone route passes guest_os and explains why; this method used to
    drop it, defaulting the runtime to Linux. That gave the copy a virtio root
    disk for a disk whose drivers bound to SATA — an unbootable VM, and one
    that would have looked like a mysterious boot failure rather than a
    dropped argument.
    """
    spawn, wait = _clone_engine(eng)
    with spawn, wait:
        eng.boot_cloned_instance(
            "winclone", cpus=2, memory="4096",
            options=LaunchOptions(guest_os="windows", display="std"),
        )
    runtime = eng._read_runtime("winclone")
    assert runtime is not None
    assert runtime.guest_os == "windows"

    cmd = eng.build_launch_command("winclone", runtime)
    assert "ich9-ahci,id=ahci" in cmd
    assert any(a.startswith("ide-hd,bus=ahci.0") for a in cmd)
    assert not any("if=virtio" in a for a in cmd)
    assert any(a.startswith("e1000e,") for a in cmd)


def test_a_windows_clone_is_not_waited_on_for_ssh(eng, settings):
    """Windows gets no NoCloud seed and therefore no key, so there is no SSH
    to become ready. Waiting anyway burns the whole boot timeout and then
    reports a healthy clone as a failure."""
    spawn, wait = _clone_engine(eng)
    with spawn, wait as wait_mock:
        eng.boot_cloned_instance(
            "winclone", cpus=2, memory="4096",
            options=LaunchOptions(guest_os="windows"),
        )
    wait_mock.assert_not_called()

    runtime = eng._read_runtime("winclone")
    assert runtime.ssh_enabled is False
    # No seed on disk, and none named on the command line.
    assert not (Path(settings.qemu_dir) / "instances" / "winclone" / "seed.iso").exists()
    assert not any("seed.iso" in a for a in eng.build_launch_command("winclone", runtime))


def test_cloning_a_linux_instance_is_unchanged(eng):
    """The fix must not quietly turn off cloud-init for the guests that use it."""
    spawn, wait = _clone_engine(eng)
    with spawn, patch.object(eng, "_write_seed") as seed, wait as wait_mock:
        eng.boot_cloned_instance("webclone", cpus=1, memory="1024")
    seed.assert_called_once()
    wait_mock.assert_called_once()

    runtime = eng._read_runtime("webclone")
    assert runtime.guest_os == "linux"
    assert runtime.ssh_enabled is True
    assert any("if=virtio" in a for a in eng.build_launch_command("webclone", runtime))


# --------------------------------------------------------------------------- #
# Liveness: a busy QMP socket is not a stopped VM
# --------------------------------------------------------------------------- #
def test_a_live_pid_with_a_silent_qmp_is_unreachable_not_stopped(eng):
    """QMP serves one client at a time.

    While anything else holds the socket, the handshake cannot complete. The
    old two-factor check read that as "not running" and the reconciler rewrote
    a healthy instance to Stopped and cleared its pid — observed as a 40-minute
    flap that stopped the moment the competing client disconnected.
    """
    runtime = _runtime(pid=4242)
    with patch("kurukuru.engines.qemu.pid_alive", return_value=True), \
         patch("kurukuru.engines.qemu.is_responsive", return_value=False), \
         patch("kurukuru.engines.qemu.is_port_free", return_value=False):
        assert eng._liveness(runtime) == "unreachable"
        assert eng._is_running(runtime) is True


def test_a_recycled_pid_is_still_caught(eng):
    """The case the two-factor check was built for, kept working.

    QEMU is gone, so its QMP port is bindable again — and the pid we recorded
    now belongs to some unrelated process. That is a genuinely stopped VM, and
    the port is what tells it apart from a merely busy monitor.
    """
    runtime = _runtime(pid=4242)
    with patch("kurukuru.engines.qemu.pid_alive", return_value=True), \
         patch("kurukuru.engines.qemu.is_responsive", return_value=False), \
         patch("kurukuru.engines.qemu.is_port_free", return_value=True):
        assert eng._liveness(runtime) == "stopped"
        assert eng._is_running(runtime) is False


def test_a_dead_pid_is_stopped_whatever_qmp_says(eng):
    runtime = _runtime(pid=4242)
    with patch("kurukuru.engines.qemu.pid_alive", return_value=False), \
         patch("kurukuru.engines.qemu.is_responsive", return_value=True):
        assert eng._liveness(runtime) == "stopped"
        assert eng._is_running(runtime) is False


def test_a_healthy_vm_is_running(eng):
    runtime = _runtime(pid=4242)
    with patch("kurukuru.engines.qemu.pid_alive", return_value=True), \
         patch("kurukuru.engines.qemu.is_responsive", return_value=True):
        assert eng._liveness(runtime) == "running"
        assert eng._is_running(runtime) is True


def test_a_busy_monitor_does_not_let_a_clone_read_a_live_disk(eng, tmp_path):
    """_refuse_if_running guards clone and snapshot against reading a disk a
    running QEMU is writing. Treating a busy monitor as stopped would have
    quietly removed that guard exactly when another tool was poking the VM."""
    (eng._dir("web")).mkdir(parents=True, exist_ok=True)
    eng._write_runtime("web", _runtime(pid=4242))
    with patch("kurukuru.engines.qemu.pid_alive", return_value=True), \
         patch("kurukuru.engines.qemu.is_responsive", return_value=False), \
         patch("kurukuru.engines.qemu.is_port_free", return_value=False):
        with pytest.raises(ComputeEngineError):
            eng._refuse_if_running("web", "clone")


# --------------------------------------------------------------------------- #
# USB HID input — without it the Windows console cannot be driven at all
# --------------------------------------------------------------------------- #
def test_windows_gets_a_usb_keyboard_and_tablet(eng):
    """QMP send-key does not reach a PS/2 keyboard with -display none and no
    VNC client attached. Measured: a whole Setup key sequence sent blind left
    the disk at its initial 393,216 bytes, while the same sequence with USB HID
    attached drove Setup screen by screen. Windows has no SSH, so the console is
    the only way in and this is what makes it work.
    """
    cmd = eng.build_launch_command("win", _runtime(guest_os="windows"))
    assert "qemu-xhci,id=xhci" in cmd
    assert "usb-kbd,bus=xhci.0" in cmd
    assert "usb-tablet,bus=xhci.0" in cmd


def test_the_usb_controller_precedes_the_devices_that_reference_it(eng):
    """`bus=xhci.0` must resolve to something already on the command line, the
    same ordering rule the AHCI controller follows."""
    cmd = eng.build_launch_command("win", _runtime(guest_os="windows"))
    assert cmd.index("qemu-xhci,id=xhci") < cmd.index("usb-kbd,bus=xhci.0")
    assert cmd.index("qemu-xhci,id=xhci") < cmd.index("usb-tablet,bus=xhci.0")


def test_linux_keeps_ps2_and_gains_no_usb_devices(eng):
    """Linux guests are reached over SSH and already work. Adding devices would
    change the hardware under every instance already on disk for no gain."""
    cmd = eng.build_launch_command("web", _runtime())
    assert not any("xhci" in a or "usb-kbd" in a or "usb-tablet" in a for a in cmd)


def test_a_windows_clone_also_gets_usb_input(eng):
    """The clone carries guest_os, so it must carry the console hardware too —
    a clone nobody can type into is not a usable clone."""
    with patch.object(eng, "_spawn"), patch.object(eng, "_wait_for_ssh", return_value=1.0):
        eng.boot_cloned_instance(
            "winclone", cpus=2, memory="2048",
            options=LaunchOptions(guest_os="windows"),
        )
    cmd = eng.build_launch_command("winclone", eng._read_runtime("winclone"))
    assert "usb-kbd,bus=xhci.0" in cmd


def test_info_reports_an_unreachable_monitor_without_calling_it_stopped(eng):
    """The state that produced 40 minutes of Running/Stopped flapping, now
    carried out of the engine instead of only logged."""
    eng._write_runtime("web", _runtime(pid=4242))
    with patch("kurukuru.engines.qemu.pid_alive", return_value=True), \
         patch("kurukuru.engines.qemu.is_responsive", return_value=False), \
         patch("kurukuru.engines.qemu.is_port_free", return_value=False):
        info = eng.get_instance_info("web")

    assert info.status is InstanceStatus.RUNNING
    assert info.monitor_reachable is False


def test_info_reports_a_healthy_monitor(eng):
    eng._write_runtime("web", _runtime(pid=4242))
    with patch("kurukuru.engines.qemu.pid_alive", return_value=True), \
         patch("kurukuru.engines.qemu.is_responsive", return_value=True), \
         patch.object(QemuEngine, "_probe_ssh_banner", return_value=None):
        info = eng.get_instance_info("web")

    assert info.monitor_reachable is True


def test_a_stopped_instance_has_no_monitor_to_report_on(eng):
    """None, not False. A stopped VM has no monitor, and reporting it as
    unanswering would put every stopped instance into a warning state."""
    eng._write_runtime("web", _runtime(pid=4242))
    with patch("kurukuru.engines.qemu.pid_alive", return_value=False):
        info = eng.get_instance_info("web")

    assert info.status is InstanceStatus.STOPPED
    assert info.monitor_reachable is None


def test_machines_launched_at_the_same_moment_get_different_ports(eng, monkeypatch):
    """Two launches 20 ms apart were both given 2200, 4401 and 5901, and the
    second QEMU died at boot. The wait stands in for the gap between looking
    and writing down."""
    from concurrent.futures import ThreadPoolExecutor
    from time import sleep

    from kurukuru.engines import qemu as module

    real = module.allocate_port
    monkeypatch.setattr(
        module, "allocate_port", lambda *a, **k: (sleep(0.02), real(*a, **k))[1]
    )
    with ThreadPoolExecutor(4) as pool:
        made = list(pool.map(
            lambda n: eng._allocate_runtime(n, cpus=1, memory="1G"),
            ["one", "two", "three", "four"],
        ))
    for port in ("ssh_port", "qmp_port", "vnc_port"):
        assert len({getattr(r, port) for r in made}) == 4, port
