"""A download that breaks off is continued (DECISIONS #96)."""

from __future__ import annotations

import hashlib

import httpx
import pytest

import kurukuru.download as module
from kurukuru.download import download

DATA = bytes(range(256)) * 400
URL = "https://one.example/image"
MIRROR = "https://mirror.example/image"


class Broken(httpx.SyncByteStream):
    """Sends ``data`` and then loses the connection."""

    def __init__(self, data: bytes) -> None:
        self.data = data

    def __iter__(self):
        yield self.data
        raise httpx.RemoteProtocolError("peer closed connection")


@pytest.fixture()
def web(monkeypatch):
    """A server that gives ``gives`` bytes per connection and honours Range."""

    class Web:
        data, etag, gives, ranges = DATA, '"v1"', 30_000, True
        requests: list[httpx.Request] = []
        pauses: list[float] = []

        def answer(self, request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            headers = {"etag": self.etag, "content-length": str(len(self.data))}
            start, status = 0, 200
            wanted = request.headers.get("range")
            if wanted and self.ranges and request.headers.get("if-range") == self.etag:
                start, status = int(wanted[6:-1]), 206
                headers["content-range"] = f"bytes {start}-{len(self.data) - 1}/{len(self.data)}"
                headers["content-length"] = str(len(self.data) - start)
            rest = self.data[start:]
            stream = httpx.ByteStream(rest) if len(rest) <= self.gives else Broken(
                rest[: self.gives])
            return httpx.Response(status, headers=headers, stream=stream)

    web = Web()
    web.requests, web.pauses = [], []
    http = httpx.Client(transport=httpx.MockTransport(lambda r: web.answer(r)))
    monkeypatch.setattr(module.httpx, "stream", http.stream)
    monkeypatch.setattr(module.time, "sleep", web.pauses.append)
    yield web
    http.close()


def fetch(path, **kwargs):
    return download(URL, path, timeout=60, **kwargs)


def test_a_broken_transfer_is_continued_and_the_checksum_is_of_the_whole(web, tmp_path):
    size, digest = fetch(tmp_path / "f")
    assert (tmp_path / "f").read_bytes() == DATA
    assert (size, digest) == (len(DATA), hashlib.sha256(DATA).hexdigest())
    assert [r.headers.get("range") for r in web.requests] == [
        None, "bytes=30000-", "bytes=60000-", "bytes=90000-"]


def test_it_outlasts_more_breaks_than_it_would_retry_without_progress(web, tmp_path):
    web.gives = 5_000
    fetch(tmp_path / "f")
    assert len(web.requests) > len(module._PAUSES) * 2
    assert (tmp_path / "f").read_bytes() == DATA


def test_a_file_that_changed_meanwhile_is_started_again_not_joined(web, tmp_path):
    plain = web.answer

    def change(request):
        response = plain(request)
        web.data, web.etag, web.gives = DATA[::-1], '"v2"', 10**9
        return response

    web.answer = change
    _, digest = fetch(tmp_path / "f")
    assert (tmp_path / "f").read_bytes() == DATA[::-1]
    assert digest == hashlib.sha256(DATA[::-1]).hexdigest()


def test_a_server_that_cannot_continue_is_asked_from_the_start(web, tmp_path):
    web.ranges, seen = False, []
    plain = web.answer

    def second_time_whole(request):
        response = plain(request)
        web.gives = 10**9
        return response

    web.answer = second_time_whole
    fetch(tmp_path / "f", check_size=seen.append)
    assert (tmp_path / "f").read_bytes() == DATA
    assert max(seen) == len(DATA), "the first attempt's bytes do not count twice"


def test_it_goes_back_to_the_mirror_it_was_sent_to(web, tmp_path):
    plain = web.answer
    web.answer = lambda r: (
        httpx.Response(302, headers={"location": MIRROR}) if r.url == URL else plain(r))
    fetch(tmp_path / "f")
    assert {str(r.url) for r in web.requests} == {MIRROR}
    assert (tmp_path / "f").read_bytes() == DATA


def test_being_offline_is_said_at_once(web, tmp_path):
    def offline(request):
        raise httpx.ConnectError("no route")

    web.answer = offline
    with pytest.raises(httpx.ConnectError):
        fetch(tmp_path / "f")
    assert web.pauses == []


def test_it_gives_up_when_it_stops_getting_further(web, tmp_path):
    plain, calls = web.answer, []

    def once(request):
        calls.append(1)
        if len(calls) > 1:
            raise httpx.ConnectError("no route")
        return plain(request)

    web.answer = once
    with pytest.raises(httpx.ConnectError):
        fetch(tmp_path / "f")
    assert len(calls) == 1 + len(module._PAUSES)


def test_a_size_that_is_refused_stops_it(web, tmp_path):
    def limit(size):
        if size > 50_000:
            raise ValueError("too big")

    with pytest.raises(ValueError):
        fetch(tmp_path / "f", check_size=limit)
    assert len(web.requests) == 1


def test_a_server_that_continues_from_somewhere_else_is_not_believed(web, tmp_path):
    plain = web.answer

    def elsewhere(request):
        response = plain(request)
        web.gives = 10**9
        if response.status_code == 206:
            end = len(DATA) - 1
            return httpx.Response(
                206, headers={"content-range": f"bytes 100-{end}/{len(DATA)}"},
                stream=httpx.ByteStream(DATA[100:]))
        return response

    web.answer = elsewhere
    _, digest = fetch(tmp_path / "f")
    assert (tmp_path / "f").read_bytes() == DATA
    assert digest == hashlib.sha256(DATA).hexdigest()
    assert [r.headers.get("range") for r in web.requests] == [None, "bytes=30000-", None]


def test_a_server_that_always_does_that_does_not_keep_it_trying_for_ever(web, tmp_path):
    plain = web.answer

    def elsewhere(request):
        response = plain(request)
        if response.status_code == 206:
            response.headers["content-range"] = f"bytes 100-200/{len(DATA)}"
        return response

    web.answer = elsewhere
    with pytest.raises(httpx.TransportError):
        fetch(tmp_path / "f")
    assert len(web.requests) < 10


def test_a_size_the_server_never_declared_is_still_limited(web, tmp_path):
    def limit(size):
        if size > 50_000:
            raise ValueError("too big")

    web.answer = lambda request: httpx.Response(200, stream=httpx.ByteStream(DATA))
    with pytest.raises(ValueError):
        fetch(tmp_path / "f", check_size=limit)
    assert (tmp_path / "f").stat().st_size <= 50_000
