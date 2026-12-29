"""
Host port allocation for QEMU instances.

Each VM needs three host ports pinned for its whole life: the SSH forward
(``hostfwd``), the QMP control socket, and the VNC display. They are chosen
once at provision time and persisted, so "Copy SSH" keeps working across
stop/start and backend restarts.

Two things must be true of a candidate port:
  1. nothing is currently listening on it — proved by actually binding, which
     is the only check that isn't a race with the OS, and
  2. it isn't already reserved by another instance, including *stopped* ones
     whose ports are unbound but still spoken for.
"""

from __future__ import annotations

import logging
import socket
import sys
import time
from collections.abc import Iterable

logger = logging.getLogger("kurukuru.qemu.ports")

_BIND_HOST = "127.0.0.1"

#: Whether the probe sets SO_REUSEADDR, which is whatever QEMU's own listeners
#: do on this platform. The same name means opposite things: on POSIX it lets a
#: bind past a TIME_WAIT and still refuses a live listener; on Windows it lets a
#: bind *steal* a live listener's port, and a TIME_WAIT never blocked a plain
#: bind there to begin with. Both measured by tools/timewait_bind.py
#: (DECISIONS #80), and QEMU itself sets it on POSIX only.
_PROBE_REUSES_ADDRESS = sys.platform != "win32"


class PortAllocationError(Exception):
    """No free port was available in the requested range."""


def is_port_free(port: int, host: str = _BIND_HOST) -> bool:
    """True iff QEMU could bind ``port`` right now on ``host``.

    Not a general "is this port free": it mirrors the socket options of the
    listeners it stands in for. A connection open when a VM stops leaves a
    TIME_WAIT on the VM's port for 60 s on Linux. A plain bind is refused for
    all of it, while QEMU binds without trouble, so the plain probe this used to
    be put instances into Error for a port nobody held (DECISIONS #76).

    An SO_REUSEADDR probe gets past a TIME_WAIT only when the listener that
    left it set SO_REUSEADDR too. All three of ours do on Linux — the slirp
    forward, QMP and VNC, each checked against a real QEMU — so if a future
    forward backend does not, this reports the port as taken, which is the
    truth about what its bind would do as well.
    """
    return _bind_error(port, host) is None


def _bind_error(port: int, host: str) -> OSError | None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        if _PROBE_REUSES_ADDRESS:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
        except OSError as exc:
            return exc
    return None


#: WSAEACCES. For a bind on loopback it means Windows has the port in an
#: excluded range, not that a process holds it (that is 10048).
_WSAEACCES = 10013

_RESERVED_HELP = (
    "Windows sets aside blocks of ports for Hyper-V and WSL, and picks new ones "
    "at every reboot, so restarting the computer usually frees it. "
    "`netsh int ipv4 show excludedportrange protocol=tcp` lists them"
)


#: Added to a pool's ports to get its spare: 2200 becomes 22200. A block Windows
#: takes is 100 ports wide and they come in runs, so one next to the pool could be
#: gone as well.
_SPARE_OFFSET = 20000
_SPARE_SIZE = 800


def is_reserved_by_windows(port: int, host: str = _BIND_HOST) -> bool:
    return _is_reserved(_bind_error(port, host))


def _is_reserved(exc: OSError | None) -> bool:
    return getattr(exc, "winerror", None) == _WSAEACCES


def why_unavailable(port: int, host: str = _BIND_HOST) -> str:
    """Why ``port`` cannot be bound, as the end of a sentence about it.

    A reserved port has no process behind it, so "in use by another process"
    sends someone looking for one that does not exist.
    """
    if _is_reserved(_bind_error(port, host)):
        return f"reserved by Windows, not in use by a program. {_RESERVED_HELP}"
    return "in use by another process"


def wait_for_port_free(
    port: int,
    host: str = _BIND_HOST,
    *,
    timeout: float = 5.0,
    poll_interval: float = 0.05,
) -> bool:
    """Poll :func:`is_port_free` until it says yes, or ``timeout`` elapses.

    Exists for one specific scenario, confirmed by forcing it directly (bind a
    port in a child process, kill the child the same way
    ``QemuEngine._force_off`` does, then hammer-rebind with no delay at all):
    the OS can still refuse a bind for a short window *after* the killed
    process is confirmed gone by ``pid_alive()`` — every forced trial saw the
    first several rebind attempts fail before one finally succeeded. A single
    :func:`is_port_free` check right after a forced kill cannot tell that
    transient window apart from a genuinely different process now owning the
    port. Retrying for a short, bounded window resolves the former without
    meaningfully delaying detection of the latter: a real conflict still
    reports not-free after ``timeout``.

    Not a general "wait for anything" helper — it exists only to bridge this
    one measured race, which is why the default timeout is short.
    """
    deadline = time.monotonic() + timeout
    while True:
        if is_port_free(port, host):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(poll_interval)


def allocate_port(
    low: int,
    high: int,
    *,
    reserved: Iterable[int] = (),
    host: str = _BIND_HOST,
) -> int:
    """Return the lowest free port in ``[low, high]`` not in ``reserved``.

    Deterministic (lowest-first) rather than random so a fresh host hands out
    2200, 2201, ... — predictable ports make the live SSH story friendlier.

    If Windows has set aside what is left of the range, a port comes from the
    spare one instead: that can last until the computer restarts, and no VM could
    be launched until then (DECISIONS #97).
    """
    if low > high:
        raise PortAllocationError(f"Invalid port range {low}-{high}")
    taken = set(reserved)
    refused_by_windows = 0
    for port in range(low, high + 1):
        if port in taken:
            continue
        error = _bind_error(port, host)
        if error is None:
            return port
        refused_by_windows += _is_reserved(error)
    if refused_by_windows:
        first = low + _SPARE_OFFSET
        for port in range(first, min(first + _SPARE_SIZE, 65536)):
            if port not in taken and _bind_error(port, host) is None:
                logger.warning(
                    "Windows has reserved the ports %d-%d; using %d", low, high, port
                )
                return port
    message = (
        f"No free port in range {low}-{high} "
        f"({len(taken)} held for existing instances"
    )
    if refused_by_windows:
        raise PortAllocationError(
            f"{message}, {refused_by_windows} reserved by Windows). {_RESERVED_HELP}"
        )
    raise PortAllocationError(f"{message})")
