"""
The systems a VM can start from besides Ubuntu.

Each is one build of the distribution's own cloud image, pinned by SHA-256: a
release of ours names exactly the bytes it was tested with. The guest's own
package manager brings it up to date, so an older build costs a longer first
upgrade and nothing else (DECISIONS #96).

Ubuntu is not here. It is the default, comes from a rolling path, and is checked
against Canonical's signature (``engines/images.py``).
"""

from __future__ import annotations

from dataclasses import dataclass

#: The ``Image.system`` of the default image.
UBUNTU = "ubuntu"


@dataclass(frozen=True)
class System:
    id: str
    name: str
    #: Tried in order. The file keeps the last part of the first one as its name.
    urls: tuple[str, ...]
    sha256: str
    #: The size of the disk inside, which is the least a VM can be given.
    disk_gb: int

    @property
    def filename(self) -> str:
        return self.urls[0].rpartition("/")[2]


_FEDORA_45 = (
    "/fedora/linux/releases/45/Cloud/x86_64/images/"
    "Fedora-Cloud-Base-Generic-45-1.4.x86_64.qcow2"
)

SYSTEMS: tuple[System, ...] = (
    System(
        id="debian",
        name="Debian 13 (cloud)",
        # ``generic``, not ``genericcloud``: the latter leaves out drivers for
        # hardware a cloud does not have, and we add devices like a PC's.
        urls=(
            "https://cloud.debian.org/images/cloud/trixie/20261217-2695/"
            "debian-13-generic-amd64-20261217-2695.qcow2",
        ),
        sha256="92a8719093c4412930e76414d0a45cda31015dad9a655654a7b30e5aa59ac745",
        disk_gb=3,
    ),
    System(
        id="fedora",
        name="Fedora 45 (cloud)",
        # A release moves to the archive about a month after support for it ends.
        urls=(
            "https://dl.fedoraproject.org/pub" + _FEDORA_45,
            "https://archives.fedoraproject.org/pub/archive" + _FEDORA_45,
        ),
        sha256="50bdc5e70f6a24f540932d15411c1c6ae9fcfa40fb990d876d83c5cc823b2ad0",
        disk_gb=5,
    ),
)


def get_system(system_id: str | None) -> System | None:
    return next((s for s in SYSTEMS if s.id == system_id), None)
