"""
Reading the event log.

Two views of one table: a global feed and a per-instance history. Both are
read-only — there is no endpoint that writes an event, and deliberately so. An
event describes something this system did; one that could be posted from outside
would describe something it might not have.

Ordering is newest-first everywhere, because the question is nearly always "what
just happened". Pagination is keyset rather than offset (``before`` is a
timestamp, not a page number): the feed grows at the head, so an offset page 2
would shift under the reader between requests and show them the same row twice.
"""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncIterator
from datetime import datetime

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, StreamingResponse
from sqlmodel import Session, col, select

from kurukuru import auth
from kurukuru.database import engine as db_engine
from kurukuru.database import get_session
from kurukuru.event_feed import FeedItem, Subscription, TooManyStreams, feed
from kurukuru.events import as_feed_item
from kurukuru.models import EventKind, Instance, InstanceEvent, InstanceEventRead

logger = logging.getLogger("kurukuru.events")

router = APIRouter(tags=["events"])

#: A page size a dashboard can render and a terminal can scroll. The hard cap
#: matters more than the default: this table is the one place in the API where
#: a single request could otherwise ask for a hundred thousand rows.
DEFAULT_LIMIT = 50
MAX_LIMIT = 500

#: How often a stream proves it is alive, and that its reader may still read it.
STREAM_CHECK_SECONDS = 15.0


def _page(
    session: Session,
    *,
    instance_id: str | None,
    kind: EventKind | None,
    limit: int,
    before: datetime | None,
) -> list[InstanceEvent]:
    """One page of events, newest first."""
    stmt = select(InstanceEvent)
    if instance_id is not None:
        stmt = stmt.where(InstanceEvent.instance_id == instance_id)
    if kind is not None:
        stmt = stmt.where(InstanceEvent.kind == kind)
    if before is not None:
        # Strictly before, so passing the last row's timestamp back never
        # repeats it. Two events in the same microsecond would be lost across
        # a page boundary; they are ordered by a clock with microsecond
        # resolution and written one operation at a time, so that is theory.
        stmt = stmt.where(col(InstanceEvent.occurred_at) < before)
    stmt = stmt.order_by(col(InstanceEvent.occurred_at).desc()).limit(limit)
    return list(session.exec(stmt).all())


@router.get(
    "/events",
    response_model=list[InstanceEventRead],
    summary="Global event feed",
)
def list_events(
    instance_id: str | None = Query(None, description="Only events for this instance"),
    kind: EventKind | None = Query(None, description="Only events of this kind"),
    limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
    before: datetime | None = Query(
        None, description="Only events strictly older than this timestamp (UTC)"
    ),
    session: Session = Depends(get_session),
) -> list[InstanceEvent]:
    """Everything that has happened, newest first.

    Includes events with no ``instance_id`` — an image import is not about any
    one instance but is still part of the history of the install.
    """
    return _page(
        session, instance_id=instance_id, kind=kind, limit=limit, before=before
    )


@router.get(
    "/instances/{instance_id}/events",
    response_model=list[InstanceEventRead],
    summary="One instance's history",
)
def list_instance_events(
    instance_id: str,
    kind: EventKind | None = Query(None, description="Only events of this kind"),
    limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
    before: datetime | None = Query(
        None, description="Only events strictly older than this timestamp (UTC)"
    ),
    session: Session = Depends(get_session),
) -> list[InstanceEvent]:
    """This instance's history, newest first.

    404s on an unknown instance rather than returning an empty list, so a typo
    in an id is distinguishable from an instance that genuinely has no events.
    Terminated instances still answer: their row is retained, and their history
    is retained with it until it ages out.
    """
    if session.get(Instance, instance_id) is None:
        raise HTTPException(status_code=404, detail=f"Instance '{instance_id}' not found")
    return _page(
        session, instance_id=instance_id, kind=kind, limit=limit, before=before
    )


# --------------------------------------------------------------------------- #
# The live stream
# --------------------------------------------------------------------------- #
class _EventStream(StreamingResponse):
    """A response that is subscribed before its headers go out.

    So a client that has the headers cannot miss an event after them, and the
    subscription ends with the response however the response ends.
    """

    def __init__(self, request: Request, since: str | None, wanted) -> None:
        self._request, self._since, self._wanted = request, since, wanted
        super().__init__(
            iter(()),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    async def __call__(self, scope, receive, send) -> None:
        try:
            with feed.subscribe() as reader:
                self.body_iterator = _stream(self._request, reader, self._since, self._wanted)
                await super().__call__(scope, receive, send)
        except TooManyStreams:
            await JSONResponse(
                {"detail": "Too many event streams are open. Close some and try again."},
                status_code=503,
            )(scope, receive, send)


async def _stream(
    request: Request, reader: Subscription, since: str | None, wanted
) -> AsyncIterator[str]:
    yield ": connected\n\n"
    # What was missed comes from the table. An event recorded meanwhile is both
    # there and waiting in the feed, so the feed's copy is skipped.
    sent: set[str] = set()
    while since is not None:
        page = await run_in_threadpool(_after, since)
        for item in page:
            sent.add(item.id)
            if wanted(item):
                yield _message(item)
        since = page[-1].id if page else None

    checked = time.monotonic()
    while True:
        remaining = checked + STREAM_CHECK_SECONDS - time.monotonic()
        if remaining <= 0:
            # Nothing else would end a stream whose reader signed out, whose
            # token was revoked, or whose account is gone.
            if not await run_in_threadpool(_may_still_read, request):
                return
            yield ": still here\n\n"
            checked = time.monotonic()
            continue
        try:
            item = await reader.get(remaining)
        except TimeoutError:
            continue
        if item is None:
            return
        if item.id not in sent and wanted(item):
            yield _message(item)


def _message(item: FeedItem) -> str:
    return f"id: {item.id}\ndata: {item.body}\n\n"


def _after(event_id: str) -> list[FeedItem]:
    """The events after this one, oldest first, a page at a time.

    Empty if it is unknown, which is what an event that has aged out looks like:
    a reader that far behind has to read the current state anyway.
    """
    with Session(db_engine) as session:
        last = session.get(InstanceEvent, event_id)
        if last is None:
            return []
        rows = session.exec(
            select(InstanceEvent)
            .where(col(InstanceEvent.occurred_at) > last.occurred_at)
            .order_by(col(InstanceEvent.occurred_at))
            .limit(MAX_LIMIT)
        ).all()
        return [as_feed_item(row) for row in rows]


def _may_still_read(request: Request) -> bool:
    try:
        with Session(db_engine) as session:
            return auth.resolve_principal(request, session) is not None
    except Exception:  # noqa: BLE001 - not knowing is not permission
        logger.exception("Could not re-check who is reading the event stream")
        return False


@router.get(
    "/events/stream",
    summary="Events as they happen",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}},
)
async def stream_events(
    request: Request,
    instance_id: str | None = Query(None, description="Only events for this instance"),
    kind: EventKind | None = Query(None, description="Only events of this kind"),
    last_event_id: str | None = Header(
        None, description="Start after this event. Browsers send it when they reconnect"
    ),
    session: Session = Depends(get_session),
) -> StreamingResponse:
    """Server-sent events: one message per event, with the JSON ``/events`` returns.

    Only what happens from now on, unless ``Last-Event-ID`` says where to start.
    To wait for a state without a race: open the stream, read the instance, and
    read it again after each message.
    """
    if instance_id is not None and session.get(Instance, instance_id) is None:
        raise HTTPException(status_code=404, detail=f"Instance '{instance_id}' not found")
    # FastAPI closes a request's session after the response, which for this one
    # is hours away. The guard uses the same session, and fifteen streams each
    # holding a connection would leave none for anything else.
    session.close()

    def wanted(item: FeedItem) -> bool:
        return (instance_id is None or item.instance_id == instance_id) and (
            kind is None or item.kind == kind.value
        )

    return _EventStream(request, last_event_id, wanted)
