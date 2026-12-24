"""
Build the shipped artefacts from a clean checkout.

Runnable by somebody who is not the author, which is the actual requirement —
so every input is pinned, every check explains itself, and nothing depends on
the state of the machine that happened to run it last.

    python tools/build_installer.py --qemu "C:\\Program Files\\qemu"

Stages, in order:

1. **Refuse an unbuildable path.** Windows' 260-character limit has now broken
   this project three separate times. It is checked first because a failure
   here after twenty minutes of building is a failure that wasted twenty
   minutes.
2. **Build the dashboard** (``npm run build``).
3. **Freeze the backend** (PyInstaller, onedir).
4. **Collect QEMU**, trimmed to what an x86_64 host actually needs, with a
   SHA-256 recorded for every file.
5. **Verify** that manifest against what is on disk, immediately before
   packaging, so what ships is what was measured.

Signing is deliberately not here. It is a step applied to the finished
executable, so adding it later changes this file by an append rather than a
rewrite.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

#: Written out rather than escaped inline, because this file is edited by
#: scripts often enough that a collapsed escape has broken it twice.
NEWLINE = chr(10)

# --------------------------------------------------------------------------- #
# 1. The path budget
# --------------------------------------------------------------------------- #
#: Windows' classic maximum path length. Not advisory: with long paths
#: disabled, the Win32 file APIs return ERROR_FILENAME_EXCED_RANGE (206) and
#: the call simply fails.
MAX_PATH = 260

#: The longest path *inside* the build tree, measured rather than guessed:
#:
#:   dist\\kurukuru-backend\\_internal\\setuptools\\_vendor\\
#:       importlib_metadata-8.7.1.dist-info\\licenses\\LICENSE
#:
#: which is 102 characters. That exact path is what failed the first frozen
#: build of this project, from a 159-character build root — 262 total, over the
#: limit by **two characters**.
_MEASURED_DEEPEST = 102

#: Headroom over the measured worst case, because the deepest path is a
#: property of the dependency tree and a future package will be worse. A
#: dependency that adds 18 characters of nesting should fail this check with an
#: explanation, not fail the build with WinError 206.
_HEADROOM = 24

#: The most a build root may be. Everything above, applied.
MAX_BUILD_ROOT = MAX_PATH - 1 - _MEASURED_DEEPEST - _HEADROOM  # 133


class BuildError(RuntimeError):
    """Something is wrong with the build inputs. Always says what to do."""


def long_paths_enabled() -> bool:
    """Whether this machine has opted out of the 260-character limit.

    A per-machine registry flag, off by default on Windows 11. When it is on
    the limit genuinely does not apply and enforcing it would be superstition —
    so the check reports that rather than pretending.
    """
    if sys.platform != "win32":
        return True
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Control\FileSystem",
        ) as key:
            return bool(winreg.QueryValueEx(key, "LongPathsEnabled")[0])
    except OSError:
        return False


def check_build_root(root: Path) -> None:
    """Refuse a build root long enough to break the build. Loudly, and first.

    **This project's most repeated failure.** It has bitten three times: once
    creating the virtualenv, once on the first PyInstaller build, and once in
    the Phase 13 notes. Every time the symptom was an unrelated-looking error
    about a file deep inside a dependency, and every time the cause was the
    length of a directory nobody was thinking about.

    So it is checked before anything is built, and the message carries the
    arithmetic rather than the advice — "use a shorter path" is not actionable
    when you cannot see how much shorter.
    """
    root = root.resolve()
    length = len(str(root))
    if length <= MAX_BUILD_ROOT:
        return

    if long_paths_enabled():
        print(
            f"note: build root is {length} characters, over the "
            f"{MAX_BUILD_ROOT}-character budget — but long paths are enabled on "
            f"this machine, so the limit does not apply. Continuing.",
            file=sys.stderr,
        )
        return

    raise BuildError(
        f"The build root is too long for Windows.\n"
        f"\n"
        f"    path     {root}\n"
        f"    length   {length} characters\n"
        f"    budget   {MAX_BUILD_ROOT} characters\n"
        f"    over by  {length - MAX_BUILD_ROOT}\n"
        f"\n"
        f"Windows' limit is {MAX_PATH} characters for a whole path, and the "
        f"deepest file this build creates sits {_MEASURED_DEEPEST} characters "
        f"below the root (a nested .dist-info/licenses/ inside a vendored "
        f"dependency), with {_HEADROOM} characters of headroom reserved for the "
        f"next dependency that nests deeper.\n"
        f"\n"
        f"This is not a warning that can be worked around by retrying: the file "
        f"API returns ERROR_FILENAME_EXCED_RANGE and the build fails partway "
        f"through, with an error naming a file in a package you have never "
        f"heard of.\n"
        f"\n"
        f"Either build from a shorter path:\n"
        f"    python tools/build_installer.py --build-root C:\\kk-build\n"
        f"\n"
        f"or enable long path support machine-wide (needs an elevated shell, "
        f"and a reboot for some tools):\n"
        f"    Set-ItemProperty 'HKLM:\\SYSTEM\\CurrentControlSet\\Control\\FileSystem' "
        f"LongPathsEnabled 1"
    )


# --------------------------------------------------------------------------- #
# 4. QEMU: what to bundle, and proving it is what was tested
# --------------------------------------------------------------------------- #
#: The QEMU release this build is pinned to. Recorded in the manifest and
#: checked against the version the collected binaries actually report, because
#: a pin nobody verifies is a comment.
PINNED_QEMU_VERSION = "11.1.0"

#: Where the pinned QEMU comes from, and what it must hash to.
#:
#: Written down here rather than in the workflow YAML because it is a property
#: of *this release*, not of one way of building it: the same two constants
#: answer "what is in the bundle?" for a developer on a laptop and for a CI
#: runner that has never seen QEMU. A pin that only exists in a build script
#: somewhere is a pin nobody can check.
#:
#: This matters more than it did. Code signing (decision 62) requires builds
#: to come from CI "in a verifiable way", and a bundle assembled from whatever
#: QEMU happened to be installed on the author's machine is exactly what that
#: requirement exists to rule out. Verified by downloading it and installing
#: it silently — ``/S /D=<dir>``, an NSIS installer — which yields
#: ``QEMU emulator version 11.1.0 (v11.1.0-12130-ge470268ff4)``.
#:
#: The address is the year's folder, not ``/w64/``: that one only keeps the
#: newest few builds, and dropping this one stopped the 0.2.0 build with a 404.
QEMU_INSTALLER_URL = "https://qemu.weilnetz.de/w64/2026/qemu-w64-setup-20260811.exe"
QEMU_INSTALLER_SHA256 = (
    "f98a8aeb5f7faea9765b6dee28316c266cd179d80354a2fed8e50176f9a2e59f"
)

#: Firmware and option ROMs an x86_64 guest can actually load. Named explicitly
#: rather than copied wholesale: the full share/ directory carries ARM, RISC-V
#: and PPC firmware totalling hundreds of megabytes that this product can never
#: reach, because it ships one emulator.
QEMU_FIRMWARE = (
    "bios-256k.bin", "bios.bin", "bios-microvm.bin",
    "vgabios-stdvga.bin", "vgabios-virtio.bin", "vgabios-vmware.bin",
    "vgabios-qxl.bin", "vgabios-bochs-display.bin", "vgabios-ramfb.bin",
    "vgabios.bin", "kvmvapic.bin", "linuxboot.bin", "linuxboot_dma.bin",
    "pvh.bin", "multiboot.bin", "multiboot_dma.bin", "sgabios.bin",
    "efi-e1000e.rom", "efi-e1000.rom", "efi-virtio.rom", "efi-rtl8139.rom",
    "efi-ne2k_pci.rom", "efi-pcnet.rom", "efi-vmxnet3.rom",
    "pxe-e1000e.rom", "pxe-e1000.rom", "pxe-virtio.rom",
    "edk2-x86_64-code.fd", "edk2-i386-vars.fd", "edk2-i386-code.fd",
    "edk2-x86_64-secure-code.fd",
)

#: QEMU's own licence texts. **Not optional.** The binaries are GPLv2 and
#: distributing them obliges shipping these, so they are collected with the
#: same machinery as the executables and a missing one fails the build.
QEMU_LICENCES = ("COPYING", "COPYING.LIB")

MANIFEST_NAME = "qemu-manifest.json"


@dataclass
class Manifest:
    """What was collected, and the SHA-256 of every byte of it.

    **Why a checksum manifest rather than trusting the signature.** The upstream
    Windows build is signed with an expired certificate, which its own download
    page says. An expired signature is not a weaker signature; it is one that
    cannot be validated, so treating it as assurance would be theatre.

    What is actually wanted is narrower anyway: not "who published this" but
    "is this the same binary the suite and the live launch were run against".
    A checksum answers that exactly, and it is the same question Phase 13 could
    not answer when a shadowed ``qemu-img`` from an unrelated install produced
    results nobody could reproduce.
    """

    qemu_version: str
    source: str
    built_at: str
    files: dict[str, str] = field(default_factory=dict)

    def to_json(self) -> str:
        return json.dumps(
            {
                "qemu_version": self.qemu_version,
                "source": self.source,
                "built_at": self.built_at,
                "file_count": len(self.files),
                "files": dict(sorted(self.files.items())),
            },
            indent=2,
        )


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def qemu_version_of(binary: Path) -> str:
    """The version the collected emulator reports about itself.

    Run rather than assumed. The whole point of pinning is that the bundle is a
    known build, and a source directory that quietly contains a different one is
    exactly the mistake the pin exists to catch.
    """
    result = subprocess.run(
        [str(binary), "--version"], capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        raise BuildError(f"{binary} would not run: {result.stderr.strip()}")
    first = result.stdout.splitlines()[0] if result.stdout else ""
    # "QEMU emulator version 11.1.0 (v11.1.0-12130-ge470268ff4)"
    for token in first.split():
        if token[:1].isdigit():
            return token
    raise BuildError(f"Could not read a version out of: {first!r}")


def fetch_qemu(into: Path) -> Path:
    """Download the pinned QEMU installer, verify it, and install it silently.

    For a machine that has no QEMU — a CI runner, or somebody building this
    for the first time. Returns the directory to pass to :func:`collect_qemu`.

    The hash is checked **before** the installer is executed, not after. That
    ordering is the whole point: an installer is arbitrary code, and verifying
    it once it has already run verifies nothing. A mismatch aborts without the
    file ever being launched.
    """
    import urllib.request

    into.mkdir(parents=True, exist_ok=True)
    download = into / "qemu-setup.exe"

    if download.is_file() and sha256(download) == QEMU_INSTALLER_SHA256:
        print(f"      reusing verified {download.name}")
    else:
        print(f"      downloading {QEMU_INSTALLER_URL}")
        try:
            urllib.request.urlretrieve(QEMU_INSTALLER_URL, download)
        except OSError as exc:
            raise BuildError(
                f"Could not download the pinned QEMU installer:\n"
                f"    {QEMU_INSTALLER_URL}\n"
                f"    {exc}\n"
                f"\n"
                f"Install QEMU {PINNED_QEMU_VERSION} by hand and pass --qemu "
                f"with its directory instead."
            ) from exc

        actual = sha256(download)
        if actual != QEMU_INSTALLER_SHA256:
            download.unlink(missing_ok=True)
            raise BuildError(
                f"The QEMU installer is not the pinned one.\n"
                f"    expected  {QEMU_INSTALLER_SHA256}\n"
                f"    got       {actual}\n"
                f"\n"
                f"Upstream reuses its filenames, so this is most likely a new "
                f"build published under the same name. Verify the new one, run "
                f"the suite and a live launch against it, then update "
                f"QEMU_INSTALLER_SHA256 and PINNED_QEMU_VERSION together."
            )

    target = into / "qemu"
    if (target / "qemu-system-x86_64.exe").is_file():
        print(f"      already installed at {target}")
        return target

    # NSIS. `/S` is silent, and `/D` must come last and unquoted or it is
    # ignored and the installer lands in its own default location instead.
    #
    # Launched through PowerShell's Start-Process rather than subprocess
    # directly, because the installer's manifest requires elevation:
    # CreateProcess refuses it outright with WinError 740, while ShellExecute
    # — which Start-Process uses — performs the elevation. On a CI runner,
    # which is already administrator, that is silent; on a developer's machine
    # it is one UAC prompt, which is what installing QEMU by hand would have
    # cost anyway.
    print(f"      installing silently into {target}")
    completed = subprocess.run(
        [
            "powershell.exe", "-NoProfile", "-NonInteractive",
            "-ExecutionPolicy", "Bypass", "-Command",
            f"$p = Start-Process -FilePath '{download}' "
            f"-ArgumentList '/S','/D={target}' -Wait -PassThru; exit $p.ExitCode",
        ],
        check=False,
    )
    if completed.returncode != 0 or not (target / "qemu-system-x86_64.exe").is_file():
        raise BuildError(
            f"The QEMU installer exited {completed.returncode} and "
            f"{target / 'qemu-system-x86_64.exe'} is not there." + NEWLINE
            + NEWLINE
            + f"It requires elevation. If a UAC prompt was declined, accept it; "
            f"if this is running somewhere that cannot prompt, install QEMU "
            f"{PINNED_QEMU_VERSION} by hand and pass --qemu with its directory."
        )
    return target


def collect_qemu(source: Path, target: Path) -> Manifest:
    """Copy the x86_64 subset of a QEMU install, hashing as it goes.

    Trimmed hard, and the arithmetic is why: a full Windows QEMU install is
    ~1.9 GB across ~3,400 files, of which 60 emulators for other architectures
    are 713 MB and a *guest* driver ISO (``virtio-win.iso``) is another 693 MB.
    Neither is reachable from a product that launches one architecture on the
    host. The subset is ~190 MB.
    """
    if not source.is_dir():
        raise BuildError(
            f"No QEMU install at {source}.\n"
            f"Install the pinned build first:\n"
            f"    {QEMU_INSTALLER_URL}\n"
            f"then pass --qemu with its install directory."
        )

    emulator = source / "qemu-system-x86_64.exe"
    if not emulator.is_file():
        raise BuildError(f"{emulator} is missing; is {source} really a QEMU install?")

    found = qemu_version_of(emulator)
    if found != PINNED_QEMU_VERSION:
        raise BuildError(
            f"QEMU version mismatch.\n"
            f"    pinned    {PINNED_QEMU_VERSION}\n"
            f"    found     {found}  (at {source})\n"
            f"\n"
            f"The pin is what makes 'tested' mean anything. Either install the "
            f"pinned build, or — if you have deliberately moved to a newer one "
            f"— run the suite and a live Windows launch against it, then update "
            f"PINNED_QEMU_VERSION here and qemu_version_max_tested in "
            f"kurukuru/config.py together."
        )

    if target.exists():
        shutil.rmtree(target)
    (target / "share" / "keymaps").mkdir(parents=True)

    manifest = Manifest(
        qemu_version=found,
        source=str(source),
        built_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )

    def take(src: Path, relative: str) -> None:
        destination = target / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, destination)
        manifest.files[relative.replace("\\", "/")] = sha256(destination)

    take(emulator, "qemu-system-x86_64.exe")
    take(source / "qemu-img.exe", "qemu-img.exe")
    for dll in sorted(source.glob("*.dll")):
        take(dll, dll.name)

    for name in QEMU_LICENCES:
        licence = source / name
        if not licence.is_file():
            raise BuildError(
                f"{licence} is missing. QEMU is GPLv2 and its licence text must "
                f"ship with the binaries; a bundle without it is not "
                f"distributable."
            )
        take(licence, name)

    share = source / "share"
    for name in QEMU_FIRMWARE:
        blob = share / name
        if blob.is_file():
            take(blob, f"share/{name}")
    edk2 = share / "edk2-licenses.txt"
    if edk2.is_file():
        take(edk2, "share/edk2-licenses.txt")
    for keymap in sorted((share / "keymaps").glob("*")):
        if keymap.is_file():
            take(keymap, f"share/keymaps/{keymap.name}")

    (target / MANIFEST_NAME).write_text(manifest.to_json(), encoding="utf-8")
    return manifest


def verify_qemu(target: Path) -> int:
    """Re-hash everything the manifest names. Returns the number checked.

    Run immediately before packaging rather than only at collection, so that
    what ships is what was measured — a build that collected correctly and then
    had a file replaced, truncated by a full disk, or quarantined by antivirus
    would otherwise package the damage silently.
    """
    manifest_path = target / MANIFEST_NAME
    if not manifest_path.is_file():
        raise BuildError(f"No {MANIFEST_NAME} in {target}; nothing to verify against.")

    recorded = json.loads(manifest_path.read_text(encoding="utf-8"))["files"]
    problems: list[str] = []
    for relative, expected in sorted(recorded.items()):
        path = target / relative
        if not path.is_file():
            problems.append(f"  missing:  {relative}")
            continue
        actual = sha256(path)
        if actual != expected:
            problems.append(
                f"  changed:  {relative}\n"
                f"      expected {expected}\n"
                f"      found    {actual}"
            )

    # A file present but unrecorded is as much a problem as one missing: it
    # would ship without ever having been checked.
    for path in sorted(target.rglob("*")):
        if not path.is_file() or path.name == MANIFEST_NAME:
            continue
        relative = path.relative_to(target).as_posix()
        if relative not in recorded:
            problems.append(f"  unrecorded: {relative}")

    if problems:
        raise BuildError(
            "The bundled QEMU does not match its manifest:\n"
            + "\n".join(problems)
            + "\n\nRe-collect it rather than shipping this."
        )
    return len(recorded)


# --------------------------------------------------------------------------- #
# 2 & 3. The parts that are just builds
# --------------------------------------------------------------------------- #
def run(command: list[str], *, cwd: Path) -> None:
    print(f"  $ {subprocess.list2cmdline(command)}")
    result = subprocess.run(command, cwd=cwd, check=False)
    if result.returncode != 0:
        raise BuildError(
            f"{command[0]} exited {result.returncode} in {cwd}. "
            f"The output above is the actual error."
        )


def build_dashboard(out: Path) -> Path:
    frontend = REPO / "frontend"
    npm = shutil.which("npm") or shutil.which("npm.cmd")
    if npm is None:
        raise BuildError("npm is not on PATH; the dashboard cannot be built.")

    # `npm ci` rather than `npm install`: a release build installs exactly what
    # the lockfile pins, and resolves nothing. It deletes node_modules first,
    # which is the point — and also the one way this stage fails for a reason
    # that has nothing to do with the code.
    try:
        run([npm, "ci"], cwd=frontend)
    except BuildError as exc:
        raise BuildError(
            f"{exc}\n"
            f"\n"
            f"If that mentions EPERM or 'operation not permitted' on a file "
            f"under node_modules, something has it open. `npm ci` deletes the "
            f"whole directory before reinstalling, so a running dev server is "
            f"enough to stop it — the Vite dev server loads native modules from "
            f"there and holds them for as long as it runs.\n"
            f"\n"
            f"Find it:\n"
            f"    Get-NetTCPConnection -State Listen -LocalPort 5173\n"
            f"then stop that process and build again. The dev server is not "
            f"needed for a release build; the backend serves the built "
            f"dashboard itself."
        ) from exc

    run([npm, "run", "build"], cwd=frontend)

    dist = frontend / "dist"
    if not (dist / "index.html").is_file():
        raise BuildError(f"{dist} has no index.html; the dashboard build produced nothing.")

    # A bundle with an origin welded into it is broken for every user whose
    # origin differs from the build machine's, and it looks perfect on the
    # machine that built it. That shipped once; it is checked here so it cannot
    # ship again from an automated build that skipped `npm run verify`.
    run([npm, "run", "check:origin"], cwd=frontend)
    target = out / "dashboard"
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(dist, target)
    return target


def product_string(name: str) -> str:
    """One string from ``kurukuru/product.py``, read rather than imported.

    Same reasoning as :func:`version`: importing the backend would make the
    build depend on it being installed into the interpreter running the build.
    """
    import re

    text = (REPO / "backend" / "kurukuru" / "product.py").read_text(encoding="utf-8")
    match = re.search(rf'^{name} = "([^"]+)"', text, re.M)
    if not match:
        raise BuildError(f"Could not read {name} from backend/kurukuru/product.py")
    return match.group(1)


def installer_define(name: str) -> str:
    """One ``#define`` from ``packaging/windows/kurukuru.iss``.

    The publisher lives there, because that is the file Inno reads to stamp the
    installer. Reading it rather than repeating it is what makes the frozen
    executable and the installer agree — which is the consistency SignPath
    checks for across the artifacts in one release.
    """
    import re

    text = (REPO / "packaging" / "windows" / "kurukuru.iss").read_text(encoding="utf-8")
    match = re.search(rf'^#define\s+{name}\s+"([^"]+)"', text, re.M)
    if not match:
        raise BuildError(f"Could not read #define {name} from kurukuru.iss")
    return match.group(1)


def write_version_resource(out: Path) -> Path:
    """A Win32 VERSIONINFO resource for the frozen executable.

    **PyInstaller gives an executable no version resource unless it is handed
    one**, and this build never handed it one — so `kurukuru.exe` shipped in
    0.1.0, 0.1.1 and 0.1.2 with an empty ProductName, ProductVersion and
    FileVersion. Windows shows a blank Details tab for it, and anything that
    inventories software on a machine sees an anonymous binary.

    That was invisible because nothing looks at it: the installer carries its
    own metadata (Inno writes it from AppName and AppVersion), the dashboard
    reports the version over HTTP, and `kurukuru version` reads the installed
    package. Code signing is what surfaced it — SignPath requires a matching
    ProductName and a consistent ProductVersion on every signed artifact, and
    an empty field is not a match.

    Generated from ``product.py`` rather than written out here, so the frozen
    executable, the installer, ``/health`` and ``kurukuru version`` cannot
    disagree about what version they are.
    """
    release = version()
    name = product_string("PRODUCT_NAME")
    tagline = product_string("PRODUCT_TAGLINE")
    publisher = installer_define("AppPublisher")

    # Win32 wants four integers. A release is "0.1.2"; a working tree may be
    # "0.0.0-dev", so only the leading numeric parts are taken and the rest is
    # padded. The *string* fields keep the full version, including any suffix,
    # because that is the one a human reads.
    import re

    numbers = [int(part) for part in re.findall(r"\d+", release.split("-")[0])][:4]
    numbers += [0] * (4 - len(numbers))
    quad = ", ".join(str(n) for n in numbers)

    resource = out / "version-info.txt"
    resource.write_text(
        f"""# Generated by tools/build_installer.py. Do not edit.
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers=({quad}),
    prodvers=({quad}),
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0),
  ),
  kids=[
    StringFileInfo([
      StringTable(
        '040904B0',
        [
          StringStruct('CompanyName', {publisher!r}),
          StringStruct('FileDescription', {f"{name} - {tagline}"!r}),
          StringStruct('FileVersion', {release!r}),
          StringStruct('InternalName', 'kurukuru'),
          StringStruct('LegalCopyright', 'Apache-2.0. See LICENSE.'),
          StringStruct('OriginalFilename', 'kurukuru.exe'),
          StringStruct('ProductName', {name!r}),
          StringStruct('ProductVersion', {release!r}),
        ],
      )
    ]),
    VarFileInfo([VarStruct('Translation', [0x0409, 0x04B0])]),
  ],
)
""",
        encoding="utf-8",
    )
    return resource


def freeze_backend(out: Path, work: Path) -> Path:
    entry = out / "kurukuru-entry.py"
    entry.write_text(
        '"""Generated entry point: what the installed backend launches."""\n'
        "import sys\n\n"
        "from kurukuru.cli.main import main\n\n"
        'if __name__ == "__main__":\n'
        "    sys.exit(main() or 0)\n",
        encoding="utf-8",
    )
    run(
        [
            sys.executable, "-m", "PyInstaller", "--noconfirm", "--onedir",
            "--name", "kurukuru",
            "--distpath", str(out / "dist"),
            "--workpath", str(work),
            "--specpath", str(work),
            # Without this the executable has no version resource at all:
            # blank ProductName, blank ProductVersion. See
            # write_version_resource.
            "--version-file", str(write_version_resource(out)),
            # The product icon. Absent until 0.1.4, so every earlier
            # kurukuru.exe wore PyInstaller's default; verify_icon below is
            # what stops that coming back.
            "--icon", str(PRODUCT_ICON),
            # onedir, never onefile. Onefile unpacks itself to a temp directory
            # on every launch, which is behaviourally what a dropper does and is
            # the mode with the antivirus reputation — for a startup saving of
            # nothing, since this application's start time is dominated by a
            # QEMU capability probe rather than by Python.
            "--collect-all", "kurukuru",
            "--collect-all", "uvicorn",
            "--collect-all", "fastapi",
            "--collect-all", "pydantic",
            "--collect-all", "pydantic_settings",
            "--collect-all", "sqlmodel",
            "--collect-all", "sqlalchemy",
            "--collect-all", "pycdlib",
            "--collect-all", "argon2",
            "--hidden-import", "uvicorn.logging",
            "--hidden-import", "uvicorn.lifespan.on",
            str(entry),
        ],
        cwd=REPO / "backend",
    )
    frozen = out / "dist" / "kurukuru"
    if not frozen.is_dir():
        raise BuildError(f"PyInstaller produced nothing at {frozen}.")
    verify_icon(frozen / "kurukuru.exe")
    return frozen


# --------------------------------------------------------------------------- #
# The icon a binary actually carries
# --------------------------------------------------------------------------- #
#: The product icon both shipped executables must carry.
PRODUCT_ICON = REPO / "packaging" / "windows" / "kurukuru.ico"

_RT_ICON, _RT_GROUP_ICON = 3, 14
_LOAD_AS_DATAFILE = 0x00000002 | 0x00000020  # LOAD_LIBRARY_AS_DATAFILE | AS_IMAGE_RESOURCE


def ico_frames(path: Path) -> set[str]:
    """SHA-256 of every image in an ``.ico``.

    An ``.ico`` stores each frame's bytes exactly as Windows embeds them as an
    ``RT_ICON`` resource, so comparing hashes compares the icon itself rather
    than a rendering of it. A rendered comparison was tried first and is
    useless here: which frame Windows picks, and how it premultiplies alpha,
    differ between sources even for the same icon.
    """
    import struct

    data = path.read_bytes()
    _, _, count = struct.unpack_from("<HHH", data, 0)
    frames = set()
    for i in range(count):
        size, offset = struct.unpack_from("<II", data, 6 + 16 * i + 8)
        frames.add(hashlib.sha256(data[offset:offset + size]).hexdigest())
    return frames


def pe_icon_frames(exe: Path) -> list[set[str]]:
    """SHA-256 of every ``RT_ICON`` frame, one set per ``RT_GROUP_ICON``."""
    import ctypes
    import struct
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.LoadLibraryExW.restype = wintypes.HMODULE
    k32.LoadLibraryExW.argtypes = [wintypes.LPCWSTR, wintypes.HANDLE, wintypes.DWORD]
    k32.FindResourceW.restype = wintypes.HRSRC
    k32.FindResourceW.argtypes = [wintypes.HMODULE, wintypes.LPVOID, wintypes.LPVOID]
    k32.LoadResource.restype = wintypes.HGLOBAL
    k32.LoadResource.argtypes = [wintypes.HMODULE, wintypes.HRSRC]
    k32.LockResource.restype = ctypes.c_void_p
    k32.LockResource.argtypes = [wintypes.HGLOBAL]
    k32.SizeofResource.restype = wintypes.DWORD
    k32.SizeofResource.argtypes = [wintypes.HMODULE, wintypes.HRSRC]
    enum_proc = ctypes.WINFUNCTYPE(
        wintypes.BOOL, wintypes.HMODULE, wintypes.LPVOID, wintypes.LPVOID, ctypes.c_void_p
    )
    k32.EnumResourceNamesW.argtypes = [wintypes.HMODULE, wintypes.LPVOID, enum_proc, ctypes.c_void_p]
    k32.FreeLibrary.argtypes = [wintypes.HMODULE]

    module = k32.LoadLibraryExW(str(exe), None, _LOAD_AS_DATAFILE)
    if not module:
        raise BuildError(f"Could not open {exe} to read its icon (error {ctypes.get_last_error()}).")

    def resource(kind: int, name: int) -> bytes:
        found = k32.FindResourceW(module, ctypes.c_void_p(name), ctypes.c_void_p(kind))
        size = k32.SizeofResource(module, found)
        return ctypes.string_at(k32.LockResource(k32.LoadResource(module, found)), size)

    names: list[int] = []

    @enum_proc
    def collect(_module, _kind, name, _param):  # noqa: ANN001
        names.append(name)
        return True

    try:
        k32.EnumResourceNamesW(module, ctypes.c_void_p(_RT_GROUP_ICON), collect, None)
        groups = []
        for name in names:
            group = resource(_RT_GROUP_ICON, name)
            _, _, count = struct.unpack_from("<HHH", group, 0)
            ids = [struct.unpack_from("<H", group, 6 + 14 * i + 12)[0] for i in range(count)]
            groups.append({hashlib.sha256(resource(_RT_ICON, i)).hexdigest() for i in ids})
        return groups
    finally:
        k32.FreeLibrary(module)


def verify_icon(exe: Path, icon: Path = PRODUCT_ICON) -> None:
    """Refuse a binary that does not carry ``icon``, frame for frame.

    Exists because every release up to 0.1.4's first build shipped
    ``kurukuru.exe`` wearing PyInstaller's default icon — matched byte for byte
    against PyInstaller's ``icon-console.ico`` — since nothing ever passed
    ``--icon``. The installer carried the right one, so nobody looked at the
    binary that actually runs. On a product Windows already declines to trust,
    the stock Python-packager icon is the one visual signal that says "nobody
    finished this" (DECISIONS #66).
    """
    expected = ico_frames(icon)
    groups = pe_icon_frames(exe)
    if not any(group == expected for group in groups):
        best = max((len(g & expected) for g in groups), default=0)
        raise BuildError(
            f"{exe.name} does not carry {icon.name}: {len(groups)} icon group(s), the "
            f"closest sharing {best} of {len(expected)} frames. A build that dropped "
            f"--icon ships PyInstaller's default."
        )


# --------------------------------------------------------------------------- #
# 5. The installer
# --------------------------------------------------------------------------- #
#: Where Inno Setup's compiler lands. Checked in order; the per-user location
#: first, because ``winget install JRSoftware.InnoSetup`` puts it there and a
#: build machine is not necessarily one where anybody has administrator rights.
_ISCC_CANDIDATES = (
    Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Inno Setup 6" / "ISCC.exe",
    Path(os.environ.get("ProgramFiles(x86)", "")) / "Inno Setup 6" / "ISCC.exe",
    Path(os.environ.get("ProgramFiles", "")) / "Inno Setup 6" / "ISCC.exe",
)

BEFORE_INSTALL = """{name} {version}

WHAT THIS INSTALLS

  * {name} itself, with its own Python runtime. You do not need Python.
  * QEMU {qemu}, pinned and bundled. It is not installed system-wide and it
    does not touch any QEMU you already have.
  * A Start Menu entry, and optionally a startup task that runs {name} when
    you sign in.

Everything goes under your own user profile. No administrator rights are
needed and none are requested.


WINDOWS WILL WARN YOU ABOUT THIS INSTALLER

This build is not code-signed, so Windows SmartScreen will show a blue
"Windows protected your PC" dialog saying the publisher is unknown. That is
expected. To continue, click "More info" and then "Run anyway".

We would rather tell you this than have you meet it unexplained. A signing
certificate is a purchase and a yearly renewal; until there is one, an
unsigned build that says so honestly is better than pretending otherwise.


YOUR DATA

Your virtual machines, disks, images and database live in:

    %USERPROFILE%\\.kurukuru

Uninstalling does NOT delete that directory unless you explicitly ask it to.


LICENCE

{name} is Apache-2.0. The bundled QEMU is GPLv2 and is a separate program
invoked as a subprocess; its licence text and the written offer of source are
installed alongside it. See THIRD-PARTY-NOTICES.md.
"""


def find_iscc() -> Path | None:
    """Inno Setup's command-line compiler, or None."""
    for candidate in _ISCC_CANDIDATES:
        if candidate.is_file():
            return candidate
    found = shutil.which("iscc") or shutil.which("ISCC")
    return Path(found) if found else None


def stage_legal_texts(out: Path, qemu_version: str) -> None:
    """Put the licences and the pre-install notice where the installer wants them.

    The notice names the SmartScreen warning explicitly. A user who is surprised
    by that dialog is a user learning to click through security warnings, which
    is a worse outcome than the warning itself — so it is described before it
    appears, along with why it appears.
    """
    for name in ("LICENSE", "NOTICE", "THIRD-PARTY-NOTICES.md"):
        source = REPO / name
        if not source.is_file():
            raise BuildError(f"{source} is missing; the installer must ship it.")
        shutil.copyfile(source, out / name)

    (out / "BEFORE-INSTALL.txt").write_text(
        BEFORE_INSTALL.format(
            name="Kurukuru", version=version(), qemu=qemu_version
        ),
        encoding="utf-8",
    )


def version() -> str:
    """The one definition, read from the source rather than imported.

    Importing ``kurukuru`` here would make the build depend on the backend being
    installed into the interpreter running the build, which is exactly the kind
    of "works on the author's machine" coupling this script exists to avoid.
    """
    import re

    text = (REPO / "backend" / "kurukuru" / "product.py").read_text(encoding="utf-8")
    match = re.search(r'^VERSION = "([^"]+)"', text, re.M)
    if not match:
        raise BuildError("Could not read VERSION from backend/kurukuru/product.py")
    return match.group(1)


def check_powershell_scripts() -> None:
    """Refuse to build if a shipped .ps1 will not parse on the target.

    Windows PowerShell 5.1 decodes a script as the system ANSI codepage unless
    the file carries a UTF-8 BOM. Without one, every non-ASCII character becomes
    mojibake -- and mojibake inside a quoted string is a *parse error*, not a
    cosmetic problem.

    That is exactly how a correct script shipped inside a correct installer and
    then failed at "Registering the startup task..." with "The string is missing
    the terminator", pointing at a line that looked fine in every editor. The
    installer reported success; only the task was silently absent.

    Both properties are checked, because either alone would have missed it: the
    BOM, and that the parser actually accepts the file.
    """
    #: UTF-8 byte order mark, spelled as escapes rather than as the character
    #: itself -- a literal BOM inside a bytes literal is not valid Python source,
    #: and a file about encoding bugs should not contain one.
    bom = b"\xef\xbb\xbf"

    for script in sorted((REPO / "packaging").rglob("*.ps1")):
        if not script.read_bytes().startswith(bom):
            raise BuildError(
                f"{script} has no UTF-8 BOM." + NEWLINE + NEWLINE
                + "Windows PowerShell 5.1 will decode it as the system ANSI "
                  "codepage, turning every non-ASCII character into mojibake. If "
                  "any of them sit inside a quoted string the script fails to "
                  "parse at run time, and the installer reports success anyway."
                + NEWLINE + NEWLINE
                + "Re-save it as UTF-8 with BOM."
            )

        command = (
            "$errors = $null; "
            "[System.Management.Automation.Language.Parser]::ParseFile("
            f"'{script}', [ref]$null, [ref]$errors) | Out-Null; "
            "if ($errors -and $errors.Count) { "
            "Write-Output $errors[0].Message; exit 1 }"
        )
        probe = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
            capture_output=True, text=True, check=False,
        )
        if probe.returncode != 0:
            detail = (probe.stdout or probe.stderr).strip()
            raise BuildError(
                f"{script} does not parse:" + NEWLINE + f"  {detail}"
            )


def clear_previous_artefacts(dist: Path) -> list[Path]:
    """Remove artefacts from earlier runs, so what is here afterwards is ours.

    Three files named ``Kurukuru-0.1.0-Setup.exe*`` once sat in this directory
    at the same time: the real one, a ``.previous`` and a ``.stale``. All three
    claimed the same version, all three had different bytes, and two of them
    predated a fix to the code that protects the API token. Nothing in this
    script created the extra two — somebody moved them aside by hand, which is
    a reasonable instinct that produced an unreasonable directory.

    The risk is not disk space, it is uploading the wrong one. They
    tab-complete alike and nothing distinguishes them by eye; only a checksum
    does, and a checksum only helps somebody who already suspects a problem.

    Runs immediately before ISCC rather than at startup, so a build that fails
    earlier leaves the previous artefact alone. It does mean a *failed* compile
    leaves the directory empty, which is the right way round: nothing is
    honester than nothing, and a stale exe sitting where a fresh one should be
    is the trap this exists to close.

    Scoped to the artefact name rather than emptying the directory. This path
    is derived from ``--build-root``, and an ``rmtree`` on a caller-supplied
    directory is a worse failure than the one being prevented.
    """
    if not dist.is_dir():
        return []
    removed: list[Path] = []
    for path in sorted(dist.glob("Kurukuru-*-Setup.exe*")):
        if path.is_file():
            path.unlink()
            removed.append(path)
    return removed


def build_installer(out: Path, qemu_version: str) -> Path:
    """Compile the installer. Returns the produced .exe."""
    iscc = find_iscc()
    if iscc is None:
        raise BuildError(
            "Inno Setup's compiler (ISCC.exe) was not found.\n"
            "\n"
            "Install it and run this again:\n"
            "    winget install --id JRSoftware.InnoSetup --exact\n"
            "\n"
            "It installs per-user by default, which is why no administrator "
            "rights are needed to build."
        )

    check_powershell_scripts()
    for gone in clear_previous_artefacts(out.parent / "dist"):
        print(f"      cleared {gone.name} from a previous run")
    stage_legal_texts(out, qemu_version)
    script = REPO / "packaging" / "windows" / "kurukuru.iss"
    run(
        [
            str(iscc),
            f"/DAppVersion={version()}",
            f"/DStageDir={out}",
            str(script),
        ],
        cwd=script.parent,
    )
    # Named exactly, not "the newest thing matching the glob". The output
    # directory accumulates every version ever built here, and picking the
    # lexically-last one reported `Kurukuru-0.1.1-Setup.exe` after building
    # 0.1.0 — a build that tells you it produced a different artefact than it
    # did is worse than one that fails.
    produced = out.parent / "dist" / f"Kurukuru-{version()}-Setup.exe"
    if not produced.is_file():
        raise BuildError(
            f"ISCC reported success but {produced} is not there."
        )
    verify_icon(produced)
    return produced


# --------------------------------------------------------------------------- #
# Driver
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    parser.add_argument(
        "--build-root", type=Path, default=Path("C:/kk-build"),
        help="Where to build. Kept short on purpose; see check_build_root.",
    )
    parser.add_argument(
        "--qemu", type=Path, default=Path("C:/Program Files/qemu"),
        help="A QEMU install to bundle from.",
    )
    parser.add_argument(
        "--fetch-qemu", action="store_true",
        help=(
            "Download and silently install the pinned QEMU into the build "
            "root instead of using --qemu. What CI uses: it needs no QEMU on "
            "the machine and verifies the installer's SHA-256 before running it."
        ),
    )
    parser.add_argument(
        "--skip-dashboard", action="store_true",
        help="Reuse an existing frontend/dist instead of rebuilding it.",
    )
    parser.add_argument(
        "--check-only", action="store_true",
        help="Run the pre-flight checks and stop. Fast, and safe to run anywhere.",
    )
    parser.add_argument(
        "--skip-installer", action="store_true",
        help="Stage everything but do not compile the installer.",
    )
    args = parser.parse_args(argv)

    try:
        print(f"Kurukuru {version()}")
        print("[1/6] Checking the build root")
        check_build_root(args.build_root)
        print(f"      {args.build_root} — {len(str(args.build_root.resolve()))}"
              f"/{MAX_BUILD_ROOT} characters")
        if not args.skip_installer and find_iscc() is None:
            # Checked here rather than at the end, for the same reason the path
            # is: discovering a missing compiler after freezing and hashing
            # everything wastes the whole build.
            raise BuildError(
                "Inno Setup's compiler (ISCC.exe) was not found, and the "
                "installer is the point of this script.\n"
                "\n"
                "    winget install --id JRSoftware.InnoSetup --exact\n"
                "\n"
                "or pass --skip-installer to stage the parts without it."
            )
        if args.check_only:
            print("      --check-only, stopping here.")
            return 0

        out = args.build_root / "stage"
        out.mkdir(parents=True, exist_ok=True)

        print("[2/6] Building the dashboard")
        if args.skip_dashboard:
            print("      skipped")
        else:
            print(f"      -> {build_dashboard(out)}")

        print("[3/6] Freezing the backend")
        print(f"      -> {freeze_backend(out, args.build_root / 'work')}")

        print("[4/6] Collecting QEMU")
        qemu_source = args.qemu
        if args.fetch_qemu:
            qemu_source = fetch_qemu(args.build_root / "qemu-src")
        manifest = collect_qemu(qemu_source, out / "qemu")
        print(f"      QEMU {manifest.qemu_version}, {len(manifest.files)} files hashed")

        print("[5/6] Verifying the bundle against its manifest")
        print(f"      {verify_qemu(out / 'qemu')} files verified")

        if args.skip_installer:
            print(f"\nStaged at {out} (installer skipped)")
            return 0

        print("[6/6] Compiling the installer")
        installer = build_installer(out, manifest.qemu_version)
        size = installer.stat().st_size
        print(f"      -> {installer}  ({size / 1024 / 1024:.0f} MB)")
        print(f"\n{installer}")
        return 0
    except BuildError as exc:
        print(f"\nBuild failed.\n\n{exc}\n", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
