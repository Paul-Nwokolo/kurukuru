"""
Base image acquisition for the QEMU engine.

Phase 5 ships exactly one base image: the official Ubuntu 24.04 (noble) cloud
image, a qcow2 that already contains cloud-init and needs no installer. Every
instance disk is a copy-on-write overlay on top of it, so the (~600 MB)
download happens once per host and never again.

The download is streamed to a ``.part`` file and only renamed into place once
complete *and* checked against Canonical's signed checksum list, so neither an
interrupted download nor a substituted one can be mistaken for a usable image.
"""

from __future__ import annotations

import hashlib
import logging
import threading
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx

from kurukuru.config import Settings, get_settings
from kurukuru.engines import ubuntu_signing

logger = logging.getLogger("kurukuru.qemu.images")

# Log at most this often while streaming, so a 600 MB download produces a
# handful of lines rather than thousands.
_PROGRESS_STEP_BYTES = 32 * 1024 * 1024
_CHUNK_BYTES = 1024 * 1024

#: Held while a built-in image is downloaded. VMs launched together would
#: otherwise each fetch it, into the same ``.part`` file.
download_lock = threading.Lock()


class BaseImageError(Exception):
    """The base image could not be downloaded or is unusable."""


def base_images_dir(settings: Settings | None = None) -> Path:
    settings = settings or get_settings()
    return Path(settings.qemu_dir).expanduser() / "base-images"


def base_image_path(settings: Settings | None = None) -> Path:
    """Absolute path the base image occupies once downloaded (may not exist)."""
    settings = settings or get_settings()
    return base_images_dir(settings) / settings.qemu_base_image_name


#: The way out when the download cannot work at all. Named once so the two
#: messages below cannot drift, and phrased as a route through the product
#: rather than as a setting — the user reading this is not looking for
#: KURUKURU_QEMU_BASE_IMAGE_URL, they are looking for a working VM.
_OFFLINE_ROUTE = (
    "If this machine has no internet access, you can use an image you already "
    "have instead: Images -> Add image, then pick it when you launch."
)


def _download_failure_message(url: str, exc: Exception) -> str:
    """Why the base image could not be fetched, led by the likely cause.

    This message is what lands in ``Instance.error_message`` and is the entire
    explanation the user gets for a launch that failed before it started. It
    used to read:

        Base image download failed (https://cloud-images.ubuntu.com/...):
        [WinError 10060] A connection attempt failed because the connected
        party did not properly respond after a period of time...

    Every word of which is true, and none of which says "you are offline" or
    "here is what to do instead". So the plain sentence leads, the route out
    follows, and the raw error is kept underneath it — that last part is not
    politeness, it is what makes a bug report diagnosable.

    The lead is chosen from the exception *type* rather than by matching on
    its text: ``httpx`` already classifies these, and matching on "WinError
    10060" would be matching on one platform's spelling of one cause.
    """
    if isinstance(exc, httpx.HTTPStatusError):
        lead = (
            f"Couldn't download the Ubuntu base image — the server answered "
            f"HTTP {exc.response.status_code}. That is a problem at the other "
            f"end rather than on your machine, and it usually clears by "
            f"itself; try again in a few minutes."
        )
    elif isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
        lead = (
            "Couldn't download the Ubuntu base image — check your internet "
            "connection. Kurukuru fetches it once, about 600 MB, the first "
            "time you launch an instance."
        )
    elif isinstance(exc, httpx.TimeoutException):
        lead = (
            "Couldn't download the Ubuntu base image — the connection timed "
            "out part-way through. Check your internet connection and try "
            "again; the download resumes from nothing, so a slow link may "
            "need a few attempts."
        )
    else:
        lead = (
            "Couldn't download the Ubuntu base image — check your internet "
            "connection."
        )
    return f"{lead}\n\n{_OFFLINE_ROUTE}\n\nDetail: {url} — {exc!r}"


_UBUNTU_HOST = "cloud-images.ubuntu.com"


def _is_verifiable(settings: Settings) -> bool:
    url = settings.qemu_base_image_url
    if not settings.qemu_base_image_verify:
        logger.warning("Base image verification is turned off; %s is not checked", url)
        return False
    if urlsplit(url).hostname != _UBUNTU_HOST:
        logger.warning(
            "Base image %s is not from %s, so there is no signature to check it "
            "against", url, _UBUNTU_HOST,
        )
        return False
    return True


def _signed_checksum(url: str) -> str:
    """What Canonical's signed list says the file at ``url`` hashes to."""
    documents = {}
    for name in ("SHA256SUMS", "SHA256SUMS.gpg"):
        source = urljoin(url, name)
        try:
            response = httpx.get(source, follow_redirects=True, timeout=30.0)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise BaseImageError(_download_failure_message(source, exc)) from exc
        documents[name] = response.content
    try:
        signer = ubuntu_signing.verify(documents["SHA256SUMS"], documents["SHA256SUMS.gpg"])
        filename = urlsplit(url).path.rpartition("/")[2]
        checksum = ubuntu_signing.checksum_for(filename, documents["SHA256SUMS"])
    except ubuntu_signing.SignatureError as exc:
        raise BaseImageError(
            f"Couldn't confirm that the Ubuntu base image is genuine, so it was "
            f"not used: {exc}. Something between this machine and Ubuntu may be "
            f"altering downloads (a proxy or filter, for example), or Canonical "
            f"has changed its signing key. Try another network, and check for a "
            f"newer Kurukuru.\n\n{_OFFLINE_ROUTE}\n\nDetail: "
            f"{urljoin(url, 'SHA256SUMS')}"
        ) from exc
    logger.info("Ubuntu's checksum list is signed by %s", signer)
    return checksum


def ensure_base_image(settings: Settings | None = None) -> Path:
    """Return the local base image path, downloading it first if absent.

    Idempotent and safe to call on every provision: the common case is a single
    ``exists()`` check.
    """
    settings = settings or get_settings()
    with download_lock:
        return _ensure_base_image(settings)


def _ensure_base_image(settings: Settings) -> Path:
    target = base_image_path(settings)
    if target.exists() and target.stat().st_size > 0:
        logger.debug("Base image present: %s (%d bytes)", target, target.stat().st_size)
        return target

    url = settings.qemu_base_image_url
    target.parent.mkdir(parents=True, exist_ok=True)
    # Before the image, so a list that cannot be trusted costs seconds rather
    # than a 600 MB download.
    expected = _signed_checksum(url) if _is_verifiable(settings) else None
    digest = hashlib.sha256()
    partial = target.with_suffix(target.suffix + ".part")

    logger.info("Downloading base image %s -> %s", url, target)
    downloaded = 0
    next_log = _PROGRESS_STEP_BYTES
    try:
        with httpx.stream(
            "GET",
            url,
            follow_redirects=True,
            timeout=httpx.Timeout(settings.qemu_download_timeout_seconds, connect=30.0),
        ) as response:
            response.raise_for_status()
            total = int(response.headers.get("content-length") or 0)
            with partial.open("wb") as fh:
                for chunk in response.iter_bytes(_CHUNK_BYTES):
                    fh.write(chunk)
                    digest.update(chunk)
                    downloaded += len(chunk)
                    if downloaded >= next_log:
                        pct = f" ({downloaded * 100 // total}%)" if total else ""
                        logger.info(
                            "Base image download: %.1f MiB%s",
                            downloaded / 1048576,
                            pct,
                        )
                        next_log += _PROGRESS_STEP_BYTES
    except httpx.HTTPError as exc:
        partial.unlink(missing_ok=True)
        raise BaseImageError(_download_failure_message(url, exc)) from exc
    except OSError as exc:
        partial.unlink(missing_ok=True)
        raise BaseImageError(f"Could not write base image to {partial}: {exc}") from exc

    if downloaded == 0:
        partial.unlink(missing_ok=True)
        raise BaseImageError(
            f"Couldn't download the Ubuntu base image — the server sent an "
            f"empty file. Try again; if it keeps happening, the mirror is "
            f"broken rather than your connection.\n\n{_OFFLINE_ROUTE}\n\n"
            f"Detail: {url} returned 0 bytes"
        )

    if expected is not None and digest.hexdigest() != expected:
        # `current/` is a rolling path: Canonical may have published a new
        # build while this one was downloading. Ask once more, before calling
        # it anything else. The answer still has to be signed.
        try:
            expected = _signed_checksum(url)
        except BaseImageError:
            partial.unlink(missing_ok=True)
            raise
        if digest.hexdigest() != expected:
            partial.unlink(missing_ok=True)
            raise BaseImageError(
                f"The Ubuntu base image that arrived is not the one Canonical "
                f"signed, so it was discarded. The download may have been "
                f"corrupted or altered on the way; try again, and if it happens "
                f"twice, try another network.\n\n{_OFFLINE_ROUTE}\n\nDetail: "
                f"{url}\nexpected {expected}\ngot      {digest.hexdigest()}"
            )

    try:
        partial.replace(target)
    except OSError as exc:
        raise BaseImageError(f"Could not finalise base image at {target}: {exc}") from exc

    logger.info(
        "Base image ready: %s (%.1f MiB, %s)", target, downloaded / 1048576,
        "matches Canonical's signed checksum" if expected else "not verified",
    )
    return target
