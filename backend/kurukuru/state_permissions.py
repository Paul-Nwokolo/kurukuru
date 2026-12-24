"""Keep the state directory readable by its owner only, on Linux and macOS.

Until 0.2.0 the private key and the CLI token were locked down and everything
else took whatever the umask gave, which on Ubuntu is world-readable. The
database holds password hashes, a VM's disk holds everything in the VM, and its
``seed.iso`` holds the user-data somebody may have put a password in
(DECISIONS #88).

Two halves, because either alone leaves a gap:

* :func:`protect_state` repairs what already exists, at every start, so an
  install made by an older version is fixed by upgrading it.
* :func:`owner_only_umask` covers what is created while the backend runs,
  including by QEMU, which inherits it.

Permissions are only ever removed, never added, and symlinks inside the tree
are not followed: a disk linked to somewhere else is somebody's own decision.

Windows is left alone. Mode bits mean nothing there, and the state directory
inherits its access list from the user's profile (see ``fs_permissions``).
"""

from __future__ import annotations

import logging
import os
import stat
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

logger = logging.getLogger("kurukuru.fs")

#: Everything granted to group and other.
_NOT_OWNER = 0o077
#: SQLite's own files beside the database.
_SIDECARS = ("-wal", "-shm", "-journal")


@contextmanager
def owner_only_umask() -> Iterator[None]:
    """New files 0600 and directories 0700, for this process and its children."""
    if sys.platform == "win32":
        yield
        return
    previous = os.umask(_NOT_OWNER)
    try:
        yield
    finally:
        os.umask(previous)


def _close(path: Path, *, follow: bool = False) -> bool | None:
    """Take group and other off ``path``. True if changed, None if it could not be."""
    try:
        info = path.stat() if follow else path.lstat()
        if stat.S_ISLNK(info.st_mode):
            return False
        mode = stat.S_IMODE(info.st_mode)
        if not mode & _NOT_OWNER:
            return False
        os.chmod(path, mode & ~_NOT_OWNER)
        # Some filesystems accept the call and store nothing.
        return True if not path.stat().st_mode & _NOT_OWNER else None
    except FileNotFoundError:
        return False
    except OSError as exc:
        logger.debug("Could not restrict %s: %s", path, exc)
        return None


def _tree(root: Path) -> Iterator[Path]:
    for directory, names, files in os.walk(root, followlinks=False):
        for name in (*names, *files):
            yield Path(directory) / name


def protect_database(database: Path) -> None:
    """Restrict a database and its sidecars, creating it closed if it is new.

    SQLite gives ``-wal`` and ``-shm`` the mode of the database, so one that
    starts at 0600 never has an open sidecar, whatever the umask is.
    """
    if sys.platform == "win32":
        return
    if not database.exists() and database.parent.is_dir():
        try:
            database.touch(mode=0o600, exist_ok=True)
        except OSError:
            return  # opening it is about to fail, and says why better
    _report([p for p in (database, *(Path(f"{database}{s}") for s in _SIDECARS))
             if _close(p, follow=True) is None])


def protect_state(settings) -> None:
    """Restrict the state directory and what the backend keeps in it.

    The ISO directory is not walked: it may be set to a folder of the user's
    own, and installation media is not a secret. Under the state directory it
    is closed by its parent anyway.
    """
    if sys.platform == "win32":
        return
    changed, failed = 0, []
    own = [Path(value).expanduser() for value in
           (settings.qemu_dir, settings.cloud_init_dir, settings.db_backup_dir)]
    # The root first: once it is closed, nothing under it can be reached.
    for root in (Path(settings.state_dir).expanduser(), *own):
        result = _close(root, follow=True)
        changed += result is True
        if result is None:
            failed.append(root)
    for root in own:
        for path in _tree(root):
            result = _close(path)
            changed += result is True
            if result is None:
                failed.append(path)
    if changed:
        logger.info("Restricted %d item(s) under %s to your account", changed, settings.state_dir)
    _report(failed)


def _report(failed: list[Path]) -> None:
    if failed:
        logger.warning(
            "Other users of this machine may be able to read %s%s: its permissions "
            "could not be changed.", failed[0],
            f" and {len(failed) - 1} more" if len(failed) > 1 else "",
        )
