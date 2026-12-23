"""Does a TIME_WAIT left on a port stop a new bind to it? (DECISIONS #76, #80)

Kurukuru's port check asks "could QEMU bind this port right now?", and a
connection that was open when a VM stopped leaves a TIME_WAIT behind that can
make a plain bind say no when QEMU's own bind would succeed. Which combination
of socket options is refused is a property of the OS, so it is measured here
rather than remembered. Standard library only; run it on any host:

    python tools/timewait_bind.py

Each row builds a listener, connects to it, closes the *server* side first (as
QEMU does when it exits, which is what puts the TIME_WAIT on the forwarded
port), confirms the TIME_WAIT is really there, then tries the bind.
"""

from __future__ import annotations

import platform
import socket
import subprocess
import sys

HOST = "127.0.0.1"


def _socket(reuse: bool) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if reuse:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    return sock


def can_bind(port: int, *, reuse: bool, listen: bool = False) -> bool:
    with _socket(reuse) as sock:
        try:
            sock.bind((HOST, port))
            if listen:
                sock.listen(1)
        except OSError:
            return False
    return True


def leave_time_wait(*, listener_reuse: bool) -> int:
    """A closed listener whose port has one TIME_WAIT on it. Returns the port."""
    with _socket(listener_reuse) as listener:
        listener.bind((HOST, 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        with socket.create_connection((HOST, port), timeout=5) as client:
            server, _ = listener.accept()
            server.close()            # server side first: it gets the TIME_WAIT
            assert client.recv(1) == b""
    return port


def has_time_wait(port: int) -> bool | None:
    """Whether the OS lists a TIME_WAIT whose *local* port is ``port``."""
    command = ["netstat", "-ano", "-p", "TCP"] if sys.platform == "win32" else ["ss", "-Htan", "state", "time-wait"]
    try:
        out = subprocess.run(command, capture_output=True, text=True, timeout=30, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    for line in out.splitlines():
        fields = line.split()
        if sys.platform == "win32":
            if len(fields) > 3 and fields[1].endswith(f":{port}") and fields[3] == "TIME_WAIT":
                return True
        elif len(fields) > 3 and fields[2].endswith(f":{port}"):
            return True
    return False


def main() -> int:
    print(f"{platform.platform()}, Python {platform.python_version()}")
    print(f"{'listener':<16}{'state':<14}{'probe':<16}bind")
    for listener_reuse in (False, True):
        name = "SO_REUSEADDR" if listener_reuse else "plain"
        for probe_reuse in (False, True):
            probe = "SO_REUSEADDR" if probe_reuse else "plain"
            port = leave_time_wait(listener_reuse=listener_reuse)
            seen = {True: "TIME_WAIT", False: "NO TIME_WAIT", None: "unconfirmed"}[has_time_wait(port)]
            result = "allowed" if can_bind(port, reuse=probe_reuse, listen=True) else "refused"
            print(f"{name:<16}{seen:<14}{probe:<16}{result}")

            with _socket(listener_reuse) as live:
                live.bind((HOST, 0))
                live.listen(1)
                result = "allowed" if can_bind(live.getsockname()[1], reuse=probe_reuse) else "refused"
            print(f"{name:<16}{'LISTENING':<14}{probe:<16}{result}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
