"""
Events, passed on the moment they are recorded.

``record_event`` hands each committed event to :data:`feed`, which passes it to
every open ``GET /events/stream``. The table stays the record; this is only the
telling, so nothing here can fail a launch or make one wait. See DECISIONS #91.

Events are recorded on worker threads and streams live on the event loop, so
``publish`` crosses over with ``call_soon_threadsafe``.
"""

from __future__ import annotations

import asyncio
import logging
import signal
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

logger = logging.getLogger("kurukuru.events")

#: Events waiting for one reader. A reader further behind is disconnected, and
#: picks up from the table when it reconnects, so nothing is lost and memory is
#: bounded.
MAX_WAITING = 200

#: Open streams. Far more than one install needs; a script that opens them in a
#: loop should be refused before it uses up the process's sockets.
MAX_STREAMS = 100


@dataclass(frozen=True)
class FeedItem:
    """What a stream needs of an event: enough to filter it, and its JSON."""

    id: str
    instance_id: str | None
    kind: str
    body: str


class TooManyStreams(Exception):
    pass


class Subscription:
    """One reader. Everything but the constructor runs on its event loop."""

    def __init__(self) -> None:
        self.loop = asyncio.get_running_loop()
        self._queue: asyncio.Queue[FeedItem | None] = asyncio.Queue()
        self.closed = False

    def put(self, item: FeedItem) -> None:
        if self.closed:
            return
        if self._queue.qsize() >= MAX_WAITING:
            self.close()
            return
        self._queue.put_nowait(item)

    def close(self) -> None:
        """End the stream, after what is already waiting."""
        if not self.closed:
            self.closed = True
            self._queue.put_nowait(None)

    async def get(self, timeout: float) -> FeedItem | None:
        """The next event, or None once closed. ``TimeoutError`` if neither."""
        return await asyncio.wait_for(self._queue.get(), timeout)


class EventFeed:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._readers: set[Subscription] = set()

    @property
    def listening(self) -> bool:
        """Whether preparing an event for :meth:`publish` is worth anything."""
        return bool(self._readers)

    @contextmanager
    def subscribe(self) -> Iterator[Subscription]:
        reader = Subscription()
        with self._lock:
            if len(self._readers) >= MAX_STREAMS:
                raise TooManyStreams
            self._readers.add(reader)
        try:
            yield reader
        finally:
            with self._lock:
                self._readers.discard(reader)

    def publish(self, item: FeedItem) -> None:
        """Pass an event on. Safe from any thread, and never waits for a reader."""
        self._each(lambda reader: reader.loop.call_soon_threadsafe(reader.put, item))

    def close(self) -> None:
        """End every open stream."""
        self._each(lambda reader: reader.loop.call_soon_threadsafe(reader.close))

    def _each(self, act) -> None:
        with self._lock:
            readers = list(self._readers)
        for reader in readers:
            try:
                act(reader)
            except RuntimeError:  # its loop has gone, and the reader with it
                pass


feed = EventFeed()


async def close_feed_when_server_stops() -> None:
    """End the streams as soon as the server is asked to stop.

    uvicorn waits for open responses *before* it tells the application it is
    shutting down, and a stream never ends by itself, so Ctrl-C would hang for
    as long as a dashboard is open. The only sign the application can see in
    time is on the server object, which is reachable as the owner of the signal
    handler uvicorn installs. Without one, as in tests, there is nothing to do.
    """
    server = getattr(signal.getsignal(signal.SIGINT), "__self__", None)
    if not hasattr(server, "should_exit"):
        return
    while not server.should_exit:
        await asyncio.sleep(0.2)
    feed.close()
