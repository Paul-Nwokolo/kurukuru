"""The base image is the one Canonical signed, or it is not used (DECISIONS #83).

``tests/data/ubuntu-noble-SHA256SUMS{,.gpg}`` are the real files, fetched from
cloud-images.ubuntu.com on 2026-12-23, and ``gpgv`` accepted them against
Ubuntu's keyring package that day. So the accepting test is against Canonical's
signature rather than one made by the code under test.
"""

from __future__ import annotations

import base64
import hashlib
from pathlib import Path

import httpx
import pytest

from kurukuru.config import get_settings
from kurukuru.engines import images, ubuntu_signing
from kurukuru.engines.ubuntu_signing import SignatureError, checksum_for, verify

DATA = Path(__file__).parent / "data"
SUMS = (DATA / "ubuntu-noble-SHA256SUMS").read_bytes()
SIG = (DATA / "ubuntu-noble-SHA256SUMS.gpg").read_bytes()
IMAGE = "noble-server-cloudimg-amd64.img"
SIGNER = "D2EB44626FDDC30B513D5BB71A5D6C4C7DB87C81"


# --------------------------------------------------------------------------- #
# The signature
# --------------------------------------------------------------------------- #
def test_canonicals_real_signature_is_accepted():
    assert verify(SUMS, SIG) == SIGNER
    assert checksum_for(IMAGE, SUMS) == (
        "8b30889c4dd7210ebb9a875fb57ea0a678064afcbeea2c73fc921352dacf8757")


def test_each_bundled_key_is_the_key_its_fingerprint_names():
    for fingerprint, body in ubuntu_signing.UBUNTU_CLOUD_IMAGE_KEYS.items():
        raw = base64.b64decode(body)
        packet = b"\x99" + len(raw).to_bytes(2, "big") + raw
        assert hashlib.sha1(packet).hexdigest().upper() == fingerprint


@pytest.mark.parametrize("document", [
    SUMS.replace(b"8b30889c", b"8b30889d"),
    SUMS + b"0" * 64 + b" *extra.img\n",
    SUMS.replace(b"\n", b"\r\n"),
    b"",
])
def test_a_changed_list_is_refused(document):
    with pytest.raises(SignatureError):
        verify(document, SIG)


def test_every_corrupted_byte_of_the_signature_is_refused_cleanly():
    """Refused, and as SignatureError: a stray IndexError here would reach a
    first launch as a crash instead of an explanation. The unhashed subpacket
    and the digest hint are outside what is signed, so flipping those may
    still verify; nothing else may."""
    raw = ubuntu_signing._dearmor(SIG)
    header = 3
    hashed_end = header + 6 + int.from_bytes(raw[header + 4:header + 6], "big")
    unsigned = range(hashed_end, len(raw) - 514)
    still_verified = 0
    for at in range(len(raw)):
        damaged = bytearray(raw)
        damaged[at] ^= 0x01
        armored = (b"-----BEGIN PGP SIGNATURE-----\n\n" + base64.b64encode(bytes(damaged))
                   + b"\n-----END PGP SIGNATURE-----\n")
        try:
            verify(SUMS, armored)
        except SignatureError:
            continue
        assert at in unsigned, f"byte {at} changed and the signature still passed"
        still_verified += 1
    # Proves the re-armouring above produces something verify() can accept.
    assert still_verified > 0


@pytest.mark.parametrize("signature", [
    b"", b"not a signature", SIG[:300], SIG.replace(b"SIGNATURE", b"MESSAGE"),
    b"-----BEGIN PGP SIGNATURE-----\n\nAAAA\n-----END PGP SIGNATURE-----\n",
])
def test_something_that_is_not_a_signature_is_refused(signature):
    with pytest.raises(SignatureError):
        verify(SUMS, signature)


def test_a_good_signature_by_an_untrusted_key_is_refused():
    other = {k: v for k, v in ubuntu_signing.UBUNTU_CLOUD_IMAGE_KEYS.items() if k != SIGNER}
    assert other
    with pytest.raises(SignatureError, match="not signed by a key"):
        verify(SUMS, SIG, other)


def test_a_file_missing_from_the_list_is_refused():
    with pytest.raises(SignatureError, match="no entry for"):
        checksum_for("server-cloudimg-amd64.img", SUMS)  # a suffix of a real name


# --------------------------------------------------------------------------- #
# The download that depends on it
# --------------------------------------------------------------------------- #
GOOD = b"a genuine image"
BASE = "https://cloud-images.ubuntu.com/noble/current/"


@pytest.fixture()
def mirror(monkeypatch, tmp_path):
    """cloud-images.ubuntu.com, serving whatever ``files`` holds.

    The signature step is replaced only where a test needs a list for bytes
    Canonical never signed; ``fake_signature`` says so in the test.
    """
    files = {IMAGE: GOOD, "SHA256SUMS": SUMS, "SHA256SUMS.gpg": SIG}
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        name = request.url.path.rpartition("/")[2]
        requested.append(name)
        content = files.get(name)
        if callable(content):
            content = content()
        return httpx.Response(404) if content is None else httpx.Response(200, content=content)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(images.httpx, "get", client.get)
    monkeypatch.setattr(images.httpx, "stream", client.stream)

    class Mirror:
        settings = get_settings().model_copy(update={
            "qemu_dir": str(tmp_path / "qemu"), "qemu_base_image_url": BASE + IMAGE})

        def __init__(self):
            self.files, self.requested = files, requested

        def fake_signature(self):
            monkeypatch.setattr(images.ubuntu_signing, "verify", lambda *a: "test")

        def stored(self):
            directory = tmp_path / "qemu" / "base-images"
            return sorted(p.name for p in directory.iterdir()) if directory.exists() else []

    yield Mirror()
    client.close()


def _sums(content: bytes) -> bytes:
    return f"{hashlib.sha256(content).hexdigest()} *{IMAGE}\n".encode()


def test_a_genuine_image_is_kept(mirror):
    mirror.fake_signature()
    mirror.files["SHA256SUMS"] = _sums(GOOD)
    assert images.ensure_base_image(mirror.settings).read_bytes() == GOOD
    assert mirror.stored() == [IMAGE]


def test_a_substituted_image_is_discarded(mirror):
    """The real signed list, and an image that is not the one it describes."""
    with pytest.raises(images.BaseImageError, match="not the one Canonical signed"):
        images.ensure_base_image(mirror.settings)
    assert mirror.stored() == [], "neither the image nor a .part may be left behind"


def test_a_rewritten_list_is_refused_before_the_image_is_downloaded(mirror):
    """What an attacker holding the whole connection would do: matching image
    and list. Only the signature catches it."""
    mirror.files["SHA256SUMS"] = _sums(GOOD)
    with pytest.raises(images.BaseImageError, match="genuine"):
        images.ensure_base_image(mirror.settings)
    assert IMAGE not in mirror.requested
    assert mirror.stored() == []


@pytest.mark.parametrize("missing", ["SHA256SUMS", "SHA256SUMS.gpg"])
def test_a_missing_list_or_signature_fails_closed(mirror, missing):
    mirror.files[missing] = None
    with pytest.raises(images.BaseImageError):
        images.ensure_base_image(mirror.settings)
    assert IMAGE not in mirror.requested


def test_an_image_republished_mid_download_is_not_called_tampering(mirror):
    mirror.fake_signature()
    answers = iter([_sums(b"yesterday's build"), _sums(GOOD)])
    mirror.files["SHA256SUMS"] = lambda: next(answers)
    assert images.ensure_base_image(mirror.settings).read_bytes() == GOOD


@pytest.mark.parametrize("changes", [
    {"qemu_base_image_verify": False},
    {"qemu_base_image_url": f"https://mirror.example/{IMAGE}"},
    # A lookalike host must not count as Ubuntu's, nor as an error.
    {"qemu_base_image_url": f"https://cloud-images.ubuntu.com.example/{IMAGE}"},
])
def test_an_unverifiable_source_still_works_and_says_so(mirror, changes, caplog):
    settings = mirror.settings.model_copy(update=changes)
    with caplog.at_level("INFO"):
        assert images.ensure_base_image(settings).read_bytes() == GOOD
    assert mirror.requested == [IMAGE]
    assert "not verified" in caplog.text


def test_an_image_already_here_is_not_fetched_or_rechecked(mirror):
    """The store is the user's own disk, and `current/` has moved on since."""
    target = images.base_image_path(mirror.settings)
    target.parent.mkdir(parents=True)
    target.write_bytes(b"downloaded last year")
    assert images.ensure_base_image(mirror.settings) == target
    assert mirror.requested == []
