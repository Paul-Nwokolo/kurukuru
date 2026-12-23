"""Who the current request is, for the event log.

``record_event`` is called from some thirty places, several of them jobs that
run after the response has gone. Passing the caller to each would make
attribution something every new call site has to remember, and the one that
forgot would write an event that looks anonymous. So the guard states it once
per request and ``record_event`` reads it.

**A mutable holder, not a plain context variable.** The guard is a synchronous
dependency, so FastAPI runs it in a worker thread on a *copy* of the context: a
variable set there is gone by the time the handler runs. The middleware puts an
empty holder in the context first; every copy then refers to the same object,
including the one a background job runs in.

Outside a request — the reconciler, the watchdog, startup — there is no holder,
and nothing is attributed to anyone.
"""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass


@dataclass
class Caller:
    username: str | None = None
    #: How they proved it: ``session`` (the dashboard) or ``token``.
    via: str | None = None
    #: Which token. One account may be used by a person and by several scripts,
    #: and this is what tells those apart.
    token_name: str | None = None
    read_only: bool = False


_caller: ContextVar[Caller | None] = ContextVar("kurukuru_caller", default=None)


def current_caller() -> Caller | None:
    """The authenticated caller, or None outside a request or before the guard."""
    caller = _caller.get()
    return caller if caller is not None and caller.username else None


def caller_is_read_only() -> bool:
    """Whether this request comes from a viewer. False outside a request."""
    caller = current_caller()
    return caller is not None and caller.read_only


def identify(
    username: str, via: str, token_name: str | None, *, read_only: bool = False
) -> None:
    """Called by the guard, once it knows."""
    holder = _caller.get()
    if holder is not None:
        holder.username, holder.via, holder.token_name = username, via, token_name
        holder.read_only = read_only


class CallerMiddleware:
    """Gives each HTTP request its own empty holder."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        reset = _caller.set(Caller())
        try:
            await self.app(scope, receive, send)
        finally:
            _caller.reset(reset)
