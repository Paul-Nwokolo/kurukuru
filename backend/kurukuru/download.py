"""
Downloading a large file over a connection that may drop.

A cloud image is several hundred megabytes. On a slow connection that is long
enough for something to cut it off, and starting again from nothing can mean it
never finishes at all. So a transfer that breaks is picked up where it stopped,
for as long as it keeps getting further (DECISIONS #96).
"""

from __future__ import annotations

import hashlib
import logging
import re
import time
from collections.abc import Callable
from pathlib import Path

import httpx

logger = logging.getLogger("kurukuru.download")

#: How long to wait before each attempt that follows one which got nowhere.
_PAUSES = (1.0, 3.0, 10.0, 20.0, 30.0)
#: A connection that has gone quiet this long is not coming back.
_STALLED_SECONDS = 60.0


def download(
    url: str,
    target: Path,
    *,
    timeout: float,
    check_size: Callable[[int], None] = lambda size: None,
    progress: Callable[[int, int], None] = lambda received, total: None,
) -> tuple[int, str]:
    """Fetch ``url`` into ``target``; returns its size and SHA-256.

    ``check_size`` is given the size the server declares and then every running
    total, and stops the download by raising. Raises ``httpx.HTTPError`` when it
    cannot be finished, and leaves the file for the caller to clear up.

    Nothing is retried until something has arrived: a computer that is offline
    should hear so at once.
    """
    digest = hashlib.sha256()
    received = total = 0
    validator = None
    failures = 0
    may_continue = True
    limits = httpx.Timeout(min(timeout, _STALLED_SECONDS), connect=30.0)

    with target.open("wb") as fh:
        while True:
            before = received
            response = None
            headers = {}
            if received and may_continue:
                headers = {"Range": f"bytes={received}-"}
                if validator:
                    headers["If-Range"] = validator
            try:
                with httpx.stream(
                    "GET", url, follow_redirects=True, timeout=limits, headers=headers
                ) as response:
                    response.raise_for_status()
                    if received and not _continues(response, received, total):
                        if response.status_code == 206:
                            # Some other part of the file, so of no use even as
                            # its start. Ask for all of it from here on.
                            may_continue = False
                            continue
                        logger.info("%s cannot be continued; starting again", url)
                        fh.seek(0)
                        fh.truncate()
                        digest = hashlib.sha256()
                        received = 0
                    if not received:
                        total = int(response.headers.get("content-length") or 0)
                        validator = _validator(response)
                        check_size(total)
                    # As they arrive. Asked for a chunk size, httpx collects one
                    # first, and loses what it has when the connection breaks.
                    for chunk in response.iter_bytes():
                        received += len(chunk)
                        check_size(received)
                        fh.write(chunk)
                        digest.update(chunk)
                        progress(received, total)
                return received, digest.hexdigest()
            except httpx.TransportError as exc:
                # Counted from the last time it got further, so a connection that
                # drops every few minutes still finishes.
                failures = 0 if received > before else failures + 1
                if not received or failures >= len(_PAUSES):
                    raise
                if response is not None:
                    # The same mirror: another one's copy has its own identity.
                    url = str(response.url)
                logger.warning(
                    "Download of %s broke off at %.1f MiB (%s); continuing",
                    url, received / 1048576, exc,
                )
                time.sleep(_PAUSES[failures])


def _validator(response: httpx.Response) -> str | None:
    """What tells the server to continue only if the file is still the same one."""
    etag = response.headers.get("etag")
    if etag and not etag.startswith("W/"):
        return etag
    return response.headers.get("last-modified")


def _continues(response: httpx.Response, received: int, total: int) -> bool:
    if response.status_code != 206:
        return False
    match = re.match(r"bytes (\d+)-\d+/(\d+)$", response.headers.get("content-range", ""))
    return bool(match) and int(match[1]) == received and int(match[2]) == total
