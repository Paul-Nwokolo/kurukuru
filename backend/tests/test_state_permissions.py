"""Nobody but the owner can read the state directory (DECISIONS #88).

Everything runs under umask 0002, Ubuntu's default and the one that left the
database world-readable. Under a stricter umask these would pass without the fix.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from sqlmodel import create_engine

import kurukuru.database as db_module
from kurukuru import state_permissions
from kurukuru.config import Settings

pytestmark = [
    pytest.mark.posix,
    pytest.mark.skipif(sys.platform == "win32", reason="mode bits"),
]


@pytest.fixture(autouse=True)
def ubuntu_umask():
    previous = os.umask(0o002)
    yield
    os.umask(previous)


@pytest.fixture()
def install(tmp_path, monkeypatch):
    """Settings and a file-backed engine at the default layout, not yet started."""
    settings = Settings(state_dir=str(tmp_path / "install"),
                        database_url=f"sqlite:///{tmp_path}/install/kurukuru.db")
    engine = create_engine(settings.resolved_database_url)
    monkeypatch.setattr(db_module, "get_settings", lambda: settings)
    monkeypatch.setattr(db_module, "engine", engine)
    yield settings
    engine.dispose()


def _mode(path: Path) -> int:
    return path.stat().st_mode & 0o777


def _open_to_others(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root.parent)): oct(_mode(p))
            for p in (root, *root.rglob("*")) if not p.is_symlink() and _mode(p) & 0o077}


def _old_install(root: Path) -> None:
    """What 0.1.5 leaves behind, with an unfolded WAL."""
    for name in ("qemu/instances/web", "qemu/base-images", "cloud-init", "backups"):
        (root / name).mkdir(parents=True)
    for name in ("qemu/instances/web/disk.qcow2", "qemu/instances/web/seed.iso",
                 "qemu/instances/web/qemu.log", "qemu/instances/web/qemu-process.log",
                 "cloud-init/web.yaml", "backups/kurukuru-20260101-000000-pre-migration.db"):
        (root / name).write_text("x")
    for suffix in ("", "-wal", "-shm"):
        (root / f"kurukuru.db{suffix}").touch()


def test_a_new_install_is_never_readable_by_others(install):
    db_module.init_db()
    root = Path(install.state_dir)
    with db_module.engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA journal_mode=WAL")
        connection.exec_driver_sql("CREATE TABLE t (x)")
        connection.commit()
        assert (root / "kurukuru.db-wal").exists()
        assert _open_to_others(root) == {}
    assert _mode(root) == 0o700
    assert _mode(root / "kurukuru.db") == 0o600


def test_starting_repairs_an_install_made_by_an_older_version(install):
    root = Path(install.state_dir)
    _old_install(root)
    assert len(_open_to_others(root)) > 10  # the fixture really is open

    db_module.init_db()

    assert _open_to_others(root) == {}
    assert (root / "qemu/instances/web/disk.qcow2").read_text() == "x"


def test_a_backup_is_owner_only(tmp_path):
    source = tmp_path / "source.db"
    connection = sqlite3.connect(source)
    connection.executescript("CREATE TABLE instances (id); INSERT INTO instances VALUES (1);")
    connection.close()

    made = db_module.backup_database_file(source, tmp_path / "copies")

    assert made is not None
    assert (_mode(made), _mode(made.parent)) == (0o600, 0o700)


def test_a_database_elsewhere_is_closed_and_its_folder_left_alone(tmp_path, monkeypatch):
    shared = tmp_path / "shared"
    shared.mkdir(mode=0o755)
    database = shared / "mine.db"
    database.touch()
    settings = Settings(state_dir=str(tmp_path / "install"), database_url=f"sqlite:///{database}")
    monkeypatch.setattr(db_module, "get_settings", lambda: settings)
    monkeypatch.setattr(db_module, "engine", create_engine(settings.resolved_database_url))

    db_module.init_db()

    assert (_mode(database), _mode(shared)) == (0o600, 0o755)


def test_a_symlink_out_of_the_tree_is_not_followed(install, tmp_path):
    root = Path(install.state_dir)
    _old_install(root)
    outside = tmp_path / "outside.qcow2"
    outside.touch(mode=0o644)
    before = _mode(outside)
    (root / "qemu/instances/web/linked.qcow2").symlink_to(outside)

    state_permissions.protect_state(install)

    assert _mode(outside) == before


def test_permissions_are_only_ever_removed(install):
    root = Path(install.state_dir)
    _old_install(root)
    kept = root / "backups/kept.db"
    kept.touch()
    kept.chmod(0o444)

    state_permissions.protect_state(install)

    assert _mode(kept) == 0o400


def test_a_mode_that_did_not_stick_is_reported(install, monkeypatch, caplog):
    _old_install(Path(install.state_dir))
    monkeypatch.setattr(state_permissions.os, "chmod", lambda *a, **k: None)
    with caplog.at_level(logging.WARNING, logger="kurukuru.fs"):
        state_permissions.protect_state(install)
    assert "Other users of this machine may be able to read" in caplog.text


def test_what_the_running_backend_and_qemu_create_is_owner_only(tmp_path):
    """QEMU opens its serial log itself, so the child's umask is what counts."""
    from fastapi.testclient import TestClient

    from kurukuru.main import app

    with TestClient(app, base_url="http://127.0.0.1"):
        subprocess.run(["touch", str(tmp_path / "qemu.log")], check=True)
        (tmp_path / "web").mkdir()
    assert (_mode(tmp_path / "qemu.log"), _mode(tmp_path / "web")) == (0o600, 0o700)

    (tmp_path / "later").touch()
    assert _mode(tmp_path / "later") == 0o664  # and it is put back
