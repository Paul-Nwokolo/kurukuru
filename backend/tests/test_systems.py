"""Debian and Fedora beside Ubuntu: which file each is, and when it is fetched."""

from __future__ import annotations

import hashlib
import re
import threading
import time
from pathlib import Path

import httpx
import pytest
from sqlmodel import Session, select

import kurukuru.image_store as image_store
import kurukuru.routers.instances as instances_module
from kurukuru.engines import images as base_images
from kurukuru.image_store import ImageError, ensure_system_image
from kurukuru.models import Image, ImageSource, ImageStatus, Instance
from kurukuru.routers.images import builtin_image, ensure_builtin_image, sync_builtin_image
from kurukuru.systems import SYSTEMS, System
from tests.test_images_api import (  # noqa: F401 - fixtures
    client, make_qcow2, needs_qemu_img, settings, store,
)

GOOD = b"a genuine system"
TOY = System(
    id="toy", name="Toy 1 (cloud)",
    urls=("https://one.example/toy-1.qcow2", "https://two.example/moved/toy-1.qcow2"),
    sha256=hashlib.sha256(GOOD).hexdigest(), disk_gb=2,
)


@pytest.fixture()
def web(monkeypatch):
    """Serves ``pages`` by URL; what is not in it is a 404."""
    pages: dict[str, bytes] = {TOY.urls[0]: GOOD}
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        content = pages.get(str(request.url))
        time.sleep(0.05)  # long enough for a second launch to arrive meanwhile
        return httpx.Response(404) if content is None else httpx.Response(200, content=content)

    http = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(image_store.httpx, "stream", http.stream)
    yield pages, asked
    http.close()


def by_system(client, system: str) -> dict:
    return next(i for i in client.get("/images").json() if i["system"] == system)


def launch(client, name: str, **body):
    return client.post("/instances", json={"name": name, "flavor": "small", **body})


# --------------------------------------------------------------------------- #
# The catalogue
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("system", SYSTEMS, ids=lambda s: s.id)
def test_a_system_names_one_exact_build(system: System):
    assert re.fullmatch(r"[0-9a-f]{64}", system.sha256)
    assert all(url.startswith("https://") for url in system.urls)
    assert all(url.endswith("/" + system.filename) for url in system.urls)
    assert "latest" not in system.urls[0], "a rolling path has no fixed checksum"


def test_a_launch_that_names_no_image_still_gets_ubuntu(client, monkeypatch):
    """There are three built-in rows now, and which comes first is SQLite's choice."""
    with Session(client.db_engine) as session:
        ubuntu = builtin_image(session)
        assert ubuntu.system == "ubuntu"
        # As an earlier version left it, and moved behind the others.
        row = Image(**{**ubuntu.model_dump(), "id": "zz", "system": None})
        session.delete(ubuntu)
        session.add(row)
        session.commit()
        assert builtin_image(session).id == "zz"
    assert launch(client, "plain").json()["image_id"] == "zz"


def test_a_disk_too_small_for_the_system_is_refused_before_the_download(client, web):
    fedora = by_system(client, "fedora")
    assert fedora["status"] == "Importing" and fedora["virtual_size_bytes"] == 5 * 1024**3
    answer = launch(client, "tiny", image_id=fedora["id"], disk_gb=4)
    assert answer.status_code == 422 and "5 GB" in answer.text
    assert web[1] == []


@pytest.mark.parametrize("system", ["debian", "fedora"])
def test_ready_made_apps_stay_on_ubuntu(client, system):
    answer = launch(client, "app", image_id=by_system(client, system)["id"], app="docker")
    assert answer.status_code == 422 and "Ubuntu" in answer.json()["detail"]


# --------------------------------------------------------------------------- #
# The download
# --------------------------------------------------------------------------- #
def test_it_is_fetched_once_for_machines_launched_together(web, settings, store):
    pages, asked = web
    results = []
    threads = [
        threading.Thread(target=lambda: results.append(
            ensure_system_image(TOY, TOY.filename, settings)))
        for _ in range(4)
    ]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results == [store / TOY.filename] * 4
    assert asked == [TOY.urls[0]]


def test_ubuntu_is_fetched_once_for_machines_launched_together(monkeypatch, settings, store):
    fetched = []

    def slow_fetch(_settings):
        if not (store / "u").exists():
            time.sleep(0.05)
            fetched.append(1)
            (store / "u").write_bytes(GOOD)

    monkeypatch.setattr(base_images, "_ensure_base_image", slow_fetch)
    threads = [threading.Thread(target=base_images.ensure_base_image, args=(settings,))
               for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert fetched == [1]


def test_the_second_address_is_used_when_the_first_has_moved(web, settings, store):
    pages, asked = web
    pages[TOY.urls[1]] = pages.pop(TOY.urls[0])
    assert ensure_system_image(TOY, TOY.filename, settings).read_bytes() == GOOD
    assert asked == list(TOY.urls)


def test_other_bytes_are_refused_and_not_kept(web, settings, store):
    pages, _asked = web
    pages.update({url: b"something else" for url in TOY.urls})
    with pytest.raises(ImageError, match="Checksum mismatch"):
        ensure_system_image(TOY, TOY.filename, settings)
    assert list(store.iterdir()) == []


def test_a_failed_download_is_the_instances_error_and_the_next_launch_tries_again(
    client, web, monkeypatch, settings
):
    debian = by_system(client, "debian")
    created = launch(client, "deb", image_id=debian["id"]).json()
    row = client.get(f"/instances/{created['id']}").json()
    assert row["status"] == "Error" and "Couldn't download Debian" in row["error_message"]
    assert launch(client, "deb2", image_id=debian["id"]).status_code == 202


@needs_qemu_img
def test_the_first_launch_downloads_it_and_boots_from_it(client, monkeypatch, tmp_path, store):
    debian = by_system(client, "debian")

    def fetch(url, filename, **kwargs):
        assert kwargs["expected_sha256"] == SYSTEMS[0].sha256
        return make_qcow2(store / filename, "3G")

    monkeypatch.setattr(image_store, "fetch_into_store", fetch)
    seen = []
    build = instances_module._build_launch_options
    monkeypatch.setattr(
        instances_module, "_build_launch_options",
        lambda *a: seen.append(build(*a)) or seen[-1])
    launch(client, "deb", image_id=debian["id"])
    assert Path(seen[0].backing_image) == store / debian["filename"]
    assert by_system(client, "debian")["status"] == "Available"
    assert by_system(client, "fedora")["status"] == "Importing"


# --------------------------------------------------------------------------- #
# An update that names a newer build
# --------------------------------------------------------------------------- #
@needs_qemu_img
def test_a_newer_build_replaces_only_what_was_never_downloaded(client, settings, store):
    with Session(client.db_engine) as session:
        for system in ("debian", "fedora"):
            row = session.exec(select(Image).where(Image.system == system)).one()
            row.filename, row.name = f"old-{system}.qcow2", f"Old {system}"
            session.add(row)
        session.commit()
    make_qcow2(store / "old-debian.qcow2", "3G")

    ensure_builtin_image(settings)

    debian, fedora = by_system(client, "debian"), by_system(client, "fedora")
    assert (debian["filename"], debian["name"]) == ("old-debian.qcow2", "Old debian")
    assert debian["status"] == "Available"
    assert fedora["filename"] == SYSTEMS[1].filename and fedora["name"] == SYSTEMS[1].name
    # And a VM can still be made from the older one.
    assert ensure_system_image(SYSTEMS[0], "old-debian.qcow2", settings).exists()
    assert len(client.get("/images").json()) == 3
