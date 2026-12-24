"""install.ps1 must never run a file it has not checked.

Each test runs the real script against a local stand-in for GitHub's release
pages. Only two strings are swapped: the address, and the process name it looks
for, because the machine running this may have a VM of its own up. The
"installer" is a copy of a harmless Windows program that rejects the arguments,
so "it was run" and "it was not" give different errors.

In CI these start Windows PowerShell from under PowerShell 7, which hides some of
its cmdlets. That is how Get-FileHash turned out not to be safe to use.

The real installer is run for real by the ``one-line-install`` job in verify.yml.
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "install.ps1"
RELEASES = "https://github.com/Paul-Nwokolo/kurukuru/releases"
NAME = "Kurukuru-9.9.9-Setup.exe"
RAN = "The installer stopped with code"

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="runs Windows PowerShell")


def test_the_script_is_plain_ascii():
    """5.1 reads anything else as the ANSI codepage, and a BOM breaks `iex`."""
    SCRIPT.read_bytes().decode("ascii")


def test_the_installer_identity_matches():
    iss = (REPO / "packaging" / "windows" / "kurukuru.iss").read_text(encoding="utf-8")
    guid = re.search(r'#define AppIdGuid\s+"([^"]+)"', iss).group(1)
    assert "{" + guid + "}_is1" in SCRIPT.read_text(encoding="ascii")


@pytest.fixture()
def release():
    """Serves one release. Tests change ``files`` and ``location``."""
    program = Path(os.environ["SystemRoot"], "System32", "whoami.exe").read_bytes()
    state = {
        "location": "/releases/tag/v9.9.9",
        "files": {
            NAME: program,
            NAME + ".sha256": f"{hashlib.sha256(program).hexdigest()}  {NAME}\n".encode(),
        },
    }

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if self.path == "/releases/latest":
                self.send_response(302)
                self.send_header("Location", state["location"])
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body = state["files"].get(self.path.rsplit("/", 1)[-1])
            self.send_response(200 if body is not None else 404)
            self.send_header("Content-Length", str(len(body or b"")))
            self.end_headers()
            self.wfile.write(body or b"")

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state["url"] = f"http://127.0.0.1:{server.server_port}/releases"
    yield state
    server.shutdown()
    server.server_close()


def _run(release, tmp_path, *, process="no-such-process-xyz", cut="\0") -> str:
    text = SCRIPT.read_text(encoding="ascii")
    for old, new in ((f"'{RELEASES}'", f"'{release['url']}'"),
                     ("'qemu-system-x86_64'", f"'{process}'")):
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    copy = tmp_path / "copy.ps1"
    copy.write_text(text.split(cut)[0], encoding="ascii")
    temp = tmp_path / "temp"
    temp.mkdir()
    result = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command",
         f"Get-Content -Raw '{copy}' | Invoke-Expression"],
        capture_output=True, text=True, timeout=60,
        env={**os.environ, "TEMP": str(temp), "TMP": str(temp)},
    )
    assert result.returncode != 0
    assert list(temp.glob("kurukuru-*")) == [], "the download was left behind"
    # PowerShell wraps errors at the console width.
    return " ".join((result.stdout + result.stderr).split())


@windows_only
def test_a_file_that_matches_is_run(release, tmp_path):
    """The control: without it, every refusal below could be a broken script."""
    out = _run(release, tmp_path)
    assert "Checksum matches" in out and RAN in out


@windows_only
@pytest.mark.parametrize("checksum", [b"0" * 64 + b"  x\n", b"<html>not found</html>", b"\n"])
def test_a_file_that_does_not_match_is_not_run(release, tmp_path, checksum):
    release["files"][NAME + ".sha256"] = checksum
    out = _run(release, tmp_path)
    assert "does not match" in out
    assert RAN not in out


@windows_only
def test_a_missing_checksum_is_not_run(release, tmp_path):
    del release["files"][NAME + ".sha256"]
    out = _run(release, tmp_path)
    assert "404" in out and RAN not in out


@windows_only
def test_an_unexpected_release_address_stops_it(release, tmp_path):
    release["location"] = "/releases"
    out = _run(release, tmp_path)
    assert "Could not find the latest release" in out


@windows_only
def test_it_refuses_while_a_vm_is_running(release, tmp_path):
    out = _run(release, tmp_path, process="powershell")
    assert "would cut its power" in out
    assert "Downloading" not in out


@windows_only
def test_a_script_cut_short_does_nothing(release, tmp_path):
    # Cut between two complete statements, after the part that installs.
    out = _run(release, tmp_path, cut="    $key = ")
    assert "Downloading" not in out
