"""Events delivered as they happen (DECISIONS #91).

The tests of the route run a real uvicorn: TestClient waits for a response to
end before returning any of it, and a stream has no end. What it could not show,
such as whether Ctrl-C still stops the server, is exactly what needs testing.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time

import httpx
import pytest
from sqlmodel import Session, SQLModel, create_engine, select

import kurukuru.event_feed as event_feed
from kurukuru import auth
from kurukuru.cli import commands_events
from kurukuru.cli.client import ApiClient, use_client
from kurukuru.cli.errors import CliError, ExitCode
from kurukuru.cli.output import Output
from kurukuru.event_feed import MAX_WAITING, EventFeed, FeedItem, TooManyStreams
from kurukuru.events import record_event
from kurukuru.models import ApiToken, EventActor, EventKind, Instance

from tests.conftest import authenticate_test_client, redirect_db_engines


def item(n: int = 1) -> FeedItem:
    return FeedItem(id=str(n), instance_id=None, kind="started", body="{}")


# --------------------------------------------------------------------------- #
# The feed
# --------------------------------------------------------------------------- #
def test_an_event_from_another_thread_reaches_a_waiting_reader():
    async def go():
        feed = EventFeed()
        with feed.subscribe() as reader:
            threading.Timer(0.1, feed.publish, [item()]).start()
            return await reader.get(5)

    assert asyncio.run(go()) == item()


def test_a_reader_that_falls_behind_is_cut_off_and_the_others_are_not():
    async def go():
        feed = EventFeed()
        with feed.subscribe() as slow, feed.subscribe() as quick:
            seen = 0
            for n in range(MAX_WAITING + 50):
                feed.publish(item(n))
                await asyncio.sleep(0)
                assert (await quick.get(5)).id == str(n)
                seen += 1
            waiting = []
            while (one := await slow.get(5)) is not None:
                waiting.append(one.id)
            return seen, waiting, slow.closed, quick.closed

    seen, waiting, slow_closed, quick_closed = asyncio.run(go())
    assert seen == MAX_WAITING + 50
    # In order and without a gap, so its last id is a safe place to resume.
    assert waiting == [str(n) for n in range(MAX_WAITING)]
    assert slow_closed and not quick_closed


def test_a_reader_that_left_is_forgotten_and_one_too_many_is_refused(monkeypatch):
    monkeypatch.setattr(event_feed, "MAX_STREAMS", 2)

    async def go():
        feed = EventFeed()
        with feed.subscribe(), feed.subscribe():
            with pytest.raises(TooManyStreams), feed.subscribe():
                pass
        assert not feed.listening
        with feed.subscribe():
            assert feed.listening

    asyncio.run(go())


def test_publishing_to_a_reader_whose_loop_has_gone_does_nothing():
    feed = EventFeed()

    async def leave_open():
        feed._readers.add(event_feed.Subscription())

    asyncio.run(leave_open())
    feed.publish(item())


# --------------------------------------------------------------------------- #
# The route, on a real server
# --------------------------------------------------------------------------- #
@pytest.fixture()
def live(monkeypatch, tmp_path):
    """A running server over a file database, and a client signed in to it."""
    import uvicorn

    import kurukuru.routers.events as events_router
    from kurukuru.config import Settings, get_settings
    from kurukuru.database import get_session
    from kurukuru.main import app

    # A file, because that is what has a connection pool to run out of.
    engine = create_engine(f"sqlite:///{(tmp_path / 'live.db').as_posix()}",
                           connect_args={"check_same_thread": False}, pool_timeout=3)
    SQLModel.metadata.create_all(engine)
    redirect_db_engines(monkeypatch, engine)

    def sessions():
        with Session(engine) as session:
            yield session

    settings = Settings(state_dir=str(tmp_path / "state"))
    app.dependency_overrides[get_session] = sessions
    app.dependency_overrides[get_settings] = lambda: settings

    token = authenticate_test_client(httpx.Client(), engine)

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, port=port, lifespan="off", log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.02)

    class Live:
        pass

    live = Live()
    live.engine, live.token, live.router = engine, token, events_router
    live.url = f"http://127.0.0.1:{port}"
    live.http = httpx.Client(base_url=f"{live.url}/api", timeout=20,
                             headers={"Authorization": f"Bearer {token}"})
    yield live
    event_feed.feed.close()
    live.http.close()
    server.should_exit = True
    thread.join(10)
    app.dependency_overrides.clear()
    assert not thread.is_alive()


def first(lines) -> dict:
    """The next event, or a failure after 15 seconds of nothing."""
    for line in lines:
        assert line != ": still here", "no event came"
        if line.startswith("data: "):
            return json.loads(line[6:])
    raise AssertionError("the stream ended")


def record(name: str, kind: EventKind = EventKind.STARTED, instance_id: str | None = None):
    record_event(kind, name, instance_id=instance_id, instance_name=name,
                 actor=EventActor.SYSTEM)


def test_an_event_arrives_at_once_and_is_what_the_list_returns(live):
    with live.http.stream("GET", "/events/stream") as response:
        assert response.headers["content-type"].startswith("text/event-stream")
        lines = response.iter_lines()
        started = time.monotonic()
        record("web-01")
        event = first(lines)
        assert time.monotonic() - started < 2
    assert event == live.http.get("/events").json()[0]


def test_a_stream_can_be_narrowed_to_one_instance_and_one_kind(live):
    with Session(live.engine) as session:
        session.add(Instance(id="i-1", name="web-01"))
        session.commit()
    params = {"instance_id": "i-1", "kind": "stopped"}
    with live.http.stream("GET", "/events/stream", params=params) as response:
        lines = response.iter_lines()
        record("other", EventKind.STOPPED, "i-2")
        record("wrong kind", EventKind.STARTED, "i-1")
        record("this one", EventKind.STOPPED, "i-1")
        assert first(lines)["summary"] == "this one"
    assert live.http.get("/events/stream", params={"instance_id": "none"}).status_code == 404


def test_reconnecting_delivers_what_was_missed_once_and_in_order(live, monkeypatch):
    monkeypatch.setattr(live.router, "MAX_LIMIT", 2)  # so it takes several pages
    for n in range(6):
        record(f"e{n}")
    events = live.http.get("/events").json()[::-1]
    with live.http.stream("GET", "/events/stream",
                          headers={"Last-Event-ID": events[0]["id"]}) as response:
        lines = response.iter_lines()
        missed = [first(lines)["summary"] for _ in range(5)]
        record("new")
        assert missed == ["e1", "e2", "e3", "e4", "e5"]
        assert first(lines)["summary"] == "new"


def test_a_signed_out_reader_is_cut_off(live, monkeypatch):
    monkeypatch.setattr(live.router, "STREAM_CHECK_SECONDS", 0.3)
    with live.http.stream("GET", "/events/stream") as response:
        lines = response.iter_lines()
        while next(lines) != ": still here":
            pass
        with Session(live.engine) as session:
            row = session.exec(select(ApiToken)).one()
            row.revoked_at = auth._utcnow()
            session.add(row)
            session.commit()
        time.sleep(0.8)
        record("secret")
        assert next((line for line in lines if line.startswith("data: ")), "ended") == "ended"
    assert live.http.get("/events/stream").status_code == 401


def test_open_streams_do_not_use_up_the_database(live):
    """The pool holds fifteen connections and a request normally keeps one until
    its response ends. Without giving it back, this many streams freeze the API."""
    streams = [live.http.stream("GET", "/events/stream") for _ in range(20)]
    try:
        for stream in streams:
            stream.__enter__()
        assert live.engine.pool.checkedout() == 0
        assert live.http.get("/events").status_code == 200
    finally:
        for stream in streams:
            stream.__exit__(None, None, None)
    deadline = time.monotonic() + 5
    while event_feed.feed.listening and time.monotonic() < deadline:
        record("so the server notices they left")
        time.sleep(0.1)
    assert not event_feed.feed.listening


def test_one_stream_too_many_is_told_so(live, monkeypatch):
    monkeypatch.setattr(event_feed, "MAX_STREAMS", 1)
    with live.http.stream("GET", "/events/stream"):
        refused = live.http.get("/events/stream")
        assert refused.status_code == 503
        assert "Too many" in refused.json()["detail"]


# --------------------------------------------------------------------------- #
# Stopping the server
# --------------------------------------------------------------------------- #
def test_an_open_stream_does_not_stop_the_server_from_stopping(tmp_path):
    """uvicorn waits for open responses, and a stream never ends by itself."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    state = str(tmp_path / "state")
    env = {**os.environ, "KURUKURU_STATE_DIR": state}
    made = subprocess.run(
        [sys.executable, "-c",
         "from kurukuru.cli import host_admin;"
         "print(host_admin.create_owner('owner','a-long-test-password','t').token)"],
        env=env, capture_output=True, text=True, timeout=60)
    assert made.returncode == 0, made.stderr
    token = made.stdout.split()[-1]
    flags = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {}
    server = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "kurukuru.main:app", "--port", str(port)],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, **flags)
    try:
        base = f"http://127.0.0.1:{port}/api"
        deadline = time.monotonic() + 60
        while True:
            try:
                httpx.get(f"{base}/health", timeout=1)
                break
            except httpx.TransportError:
                assert time.monotonic() < deadline and server.poll() is None
                time.sleep(0.1)
        with httpx.stream("GET", f"{base}/events/stream", timeout=30,
                          headers={"Authorization": f"Bearer {token}"}) as response:
            assert response.status_code == 200, response.read()
            asked = time.monotonic()
            server.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGTERM)
            for _ in response.iter_lines():
                assert time.monotonic() - asked < 15, "the stream is still open"
            server.wait(20)
            assert time.monotonic() - asked < 15
    finally:
        if server.poll() is None:
            server.kill()
        output = server.communicate()[0]
    assert "Application shutdown complete" in output


# --------------------------------------------------------------------------- #
# kurukuru events --follow
# --------------------------------------------------------------------------- #
@pytest.fixture()
def quick(monkeypatch):
    monkeypatch.setattr(commands_events, "RECONNECT_SECONDS", 0)


class Scripted:
    """A client whose connections go as told: a list of events, or an error."""

    def __init__(self, *connections) -> None:
        self.connections, self.asked = list(connections), []

    def follow_events(self, *, instance_id, kind, after):
        self.asked.append(after)
        if not self.connections:
            raise KeyboardInterrupt
        connection = self.connections.pop(0)
        if isinstance(connection, CliError):
            raise connection
        yield None
        for n in connection:
            yield {"id": n, "kind": "started", "summary": f"Event {n}", "instance_name": "web"}


GONE = CliError("gone", ExitCode.UNREACHABLE)


def test_following_survives_a_restart_and_resumes_where_it_was(quick, capsys):
    client = Scripted(["1", "2"], GONE, GONE, ["3"])
    commands_events._follow(client, Output(json_mode=True), None, None)
    printed = capsys.readouterr()
    assert [json.loads(line)["id"] for line in printed.out.splitlines()] == ["1", "2", "3"]
    assert client.asked == [None, "2", "2", "2", "3"]
    assert "Reconnected" in printed.err


def test_following_prints_one_line_per_event_for_a_person(quick, capsys):
    commands_events._follow(Scripted(["1", "2"]), Output(), None, None)
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 2
    assert "web" in lines[0] and "Event 1" in lines[0]


@pytest.mark.parametrize("connections, code", [
    ([GONE], ExitCode.UNREACHABLE),
    ([["1"], CliError("signed out", ExitCode.UNAUTHENTICATED)], ExitCode.UNAUTHENTICATED),
])
def test_following_gives_up_when_trying_again_cannot_help(quick, connections, code):
    with pytest.raises(CliError) as caught:
        commands_events._follow(Scripted(*connections), Output(), None, None)
    assert caught.value.code is code


def test_the_client_reads_a_real_stream(live):
    client = ApiClient(live.url, token=live.token)
    with use_client(None):
        events = client.follow_events()
        assert next(events) is None
        record("web-01")
        assert next(events)["summary"] == "web-01"
        events.close()
        with pytest.raises(CliError) as caught:
            next(ApiClient(live.url, token="wrong").follow_events())
    client.close()
    assert caught.value.code is ExitCode.UNAUTHENTICATED
