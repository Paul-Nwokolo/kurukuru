"""
Is this ``SHA256SUMS`` the one Canonical signed?

The base image is fetched from a rolling path, so its checksum cannot be pinned
in a release, and a checksum fetched from the same host as the image proves only
that the two agree. Canonical signs the checksum list, and that signature is
what ties the image to somebody other than whoever answered the request
(DECISIONS #83).

**Why this is written out rather than imported.** Checking the signature needs
one operation, an RSA public-key ``pow``, on public data, with no secret to
leak through timing. The alternatives are GnuPG, which a Windows host does not
have, or a compiled cryptography package several times the size of this
application. What goes wrong in hand-written RSA verification is *parsing* the
padding leniently, so nothing here parses it: the one correct block is built
and compared whole.

Deliberately narrow: version 4 RSA signatures over binary data, SHA-256 or
stronger, by the keys below. Anything else is refused, not interpreted.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import re

#: Canonical's cloud-image signing keys, as OpenPGP public-key packet bodies,
#: by fingerprint. Taken from ``ubuntu-cloudimage-keyring.gpg`` in Ubuntu's own
#: ``ubuntu-keyring`` package (noble), not from the server the image comes from.
#: A test recomputes each fingerprint from the bytes.
UBUNTU_CLOUD_IMAGE_KEYS = {
    "D2EB44626FDDC30B513D5BB71A5D6C4C7DB87C81": (
        "BEqwKTUBEAC8V01JGfeYVVlwlcr0dmwF8n+We/lbxwArjR/gZlH7/MJEZnALQHUrDTpD3Skf"
        "bsjQgeNt8eS3Jyzoc2r3t2nos4rXPH4kIzAvtqslz6Ns4ZYjoHVkVC2oV8vYbxER+3/lDjTW"
        "VII7omtDVvqH33QlqYZ8+bQbs21lZb2ROJIQCiH0YzaqYR0I2SEykBL873V0ygdyW/mCMwni"
        "XTLUyGAUV4/28NOzw/6LGvJElJe4UqwQxl/aXtPIJjPka8LA8+nDi5/u6WEgDWgBhLEHvQG1"
        "BNdttm3WCjbu4zS3mNfNBidTamZfOaMJUZVYxhOB5kNQqyR4eYqFK/U+305eLrZ05ocadsmc"
        "QWkHQVbgt+g4yyFNl56N5AirkFjVtfArkUJfINGgJ7gkSeyqTJK24f33vsIpPwRQ5eFn7H4P"
        "wGc0Piym73YLJnlR94LNEG0ceOJ7u1r+WuaesIj+lKIZsG/rRLf7besaMCCtPcimVgEAmBoI"
        "dpTpdP3aa54w/dvfSwW47mGY14G5PBk/0MDy2Y5HOeXat3RXpGZZFh7zbwSQ93RhYH3bNPNd"
        "5lMu3ZRkYX19FWxoLCi5lx4K3flYhiolZ5i4KxJCoGRobsKjm74Xv2QlvCXYyAk5BnAQCsu5"
        "hKZ1sOhQADCcKz1Zbg8JRc3vmelaJ/VFvHTzs4hJTUvOowARAQAB"
    ),
    "4A3CE3CD565D7EB5C810E2B97FF3F408476CF100": (
        "BFCMc9EBEADDKn9mOi9VZhW+0cxmu3aFZWMg0p7NEKuIokkEdd6P+BRITccOddDLaBuuamMb"
        "t/V1vrxWC5J+UXe33TwgO6KGfH+ECnXD5gYdEOyjVKkUyIzYV5RVU5BMrxTukHuh+PkcMVUy"
        "5vossCk9MivtCRIqM6eRqfeXv6IBV9MFkAbG3x96ZNI/TqaWTlaHGszz2Axf9JccHCNfb3mu"
        "LI2uVnUaojtDiZPm9SHTn6O0p7Tz7M7+P8qyvc6bdn5FYAk+Wbo+zejYVBG/HLLE4+fNZPES"
        "GVCWZtbZODBPxppTnNVm3E84CTFtpmWFBvBE/q2G9e8s5/mP2ATrzLdUKMxr3vcbNX+NY1Uy"
        "vn0Z02PjbxThiz1G+4qh6Ct7gprtwXPOB/bCITZL9YLrchwXiNgLLKcGF0XjlpD1hfELGi0a"
        "PZaHFLAa6qq8Ro9WSJljY/Z0g3woj6sXpM9TdWe/zaWhxBGmteJl33WBV7a1GucN0zF1dHIv"
        "ev4Fkrp13Uej3bMWLKUWCmZ01OHStLASshTqVxIBj2rgsxIcqH66DKTSdZWyBQtgm/kCqBvu"
        "oQLFfUgIlGZihTQ96YZXqn+VfBiFbpnh1vLt24CfnVdKmzibp48KkhfqduDEXxx/f/uZENH7"
        "t8xCuNd3p+u1zemGNnxuO8jxS6Ico3bvnJaG4DAl48vaBQARAQAB"
    ),
}

#: OpenPGP hash algorithm id -> (hashlib name, ASN.1 DigestInfo prefix).
_HASHES = {
    8: ("sha256", bytes.fromhex("3031300d060960864801650304020105000420")),
    9: ("sha384", bytes.fromhex("3041300d060960864801650304020205000430")),
    10: ("sha512", bytes.fromhex("3051300d060960864801650304020305000440")),
}
_RSA = 1
_SIGNATURE_PACKET = 2
_BINARY_DOCUMENT = 0x00


class SignatureError(Exception):
    """The signature is missing, malformed, or not Canonical's."""


def _mpi(data: bytes, at: int) -> tuple[int, int]:
    """An OpenPGP multiprecision integer, and the offset after it."""
    size = (int.from_bytes(data[at:at + 2], "big") + 7) // 8
    end = at + 2 + size
    if at + 2 > len(data) or end > len(data):
        raise SignatureError("the signature is truncated")
    return int.from_bytes(data[at + 2:end], "big"), end


def _public_key(packet_body: str) -> tuple[int, int]:
    body = base64.b64decode(packet_body)
    # version (4), creation time (4 bytes), algorithm (RSA), n, e
    if body[0] != 4 or body[5] != _RSA:
        raise SignatureError("unsupported key")
    n, at = _mpi(body, 6)
    e, _ = _mpi(body, at)
    return n, e


def _dearmor(armored: bytes) -> bytes:
    match = re.search(
        rb"-----BEGIN PGP SIGNATURE-----\r?\n(?:[^\r\n]+\r?\n)*\r?\n"
        rb"([A-Za-z0-9+/=\r\n]+?)(?:\r?\n=[A-Za-z0-9+/]{4})?\r?\n-----END PGP SIGNATURE-----",
        armored,
    )
    if match is None:
        raise SignatureError("there is no PGP signature in the file")
    try:
        return base64.b64decode(b"".join(match.group(1).split()), validate=True)
    except binascii.Error as exc:
        raise SignatureError("the signature is not valid base64") from exc


def _packets(data: bytes):
    """``(tag, body)`` for each packet. Partial lengths are not supported."""
    at = 0
    while at < len(data):
        header = data[at]
        if not header & 0x80 or at + 1 >= len(data):
            raise SignatureError("the signature is malformed")
        if header & 0x40:                                   # new format
            tag, first = header & 0x3F, data[at + 1]
            if first < 192:
                size, at = first, at + 2
            elif first < 224 and at + 2 < len(data):
                size, at = ((first - 192) << 8) + data[at + 2] + 192, at + 3
            elif first == 255:
                size, at = int.from_bytes(data[at + 2:at + 6], "big"), at + 6
            else:
                raise SignatureError("the signature is malformed")
        else:                                               # old format
            tag, length_type = (header >> 2) & 0x0F, header & 0x03
            if length_type == 3:
                raise SignatureError("the signature is malformed")
            width = 1 << length_type
            size, at = int.from_bytes(data[at + 1:at + 1 + width], "big"), at + 1 + width
        if at + size > len(data):
            raise SignatureError("the signature is truncated")
        yield tag, data[at:at + size]
        at += size


def _signed_by(document: bytes, packet: bytes, n: int, e: int) -> bool:
    if len(packet) < 6 or packet[0] != 4:
        return False
    sig_class, key_algo, hash_algo = packet[1], packet[2], packet[3]
    if sig_class != _BINARY_DOCUMENT or key_algo != _RSA or hash_algo not in _HASHES:
        return False
    hashed_end = 6 + int.from_bytes(packet[4:6], "big")
    unhashed_end = hashed_end + 2 + int.from_bytes(packet[hashed_end:hashed_end + 2], "big")
    if unhashed_end + 2 > len(packet):
        return False
    # Two bytes of the digest follow, a hint for the reader; not evidence.
    signature, _ = _mpi(packet, unhashed_end + 2)

    name, prefix = _HASHES[hash_algo]
    hashed = packet[:hashed_end]
    trailer = b"\x04\xff" + len(hashed).to_bytes(4, "big")
    digest = hashlib.new(name, document + hashed + trailer).digest()

    size = (n.bit_length() + 7) // 8
    tail = b"\x00" + prefix + digest
    expected = b"\x00\x01" + b"\xff" * (size - 2 - len(tail)) + tail
    return 0 < signature < n and pow(signature, e, n).to_bytes(size, "big") == expected


def verify(document: bytes, armored_signature: bytes,
           keys: dict[str, str] | None = None) -> str:
    """The fingerprint of the key that signed ``document``, or SignatureError."""
    trusted = UBUNTU_CLOUD_IMAGE_KEYS if keys is None else keys
    for tag, packet in _packets(_dearmor(armored_signature)):
        if tag != _SIGNATURE_PACKET:
            continue
        for fingerprint, body in trusted.items():
            if _signed_by(document, packet, *_public_key(body)):
                return fingerprint
    raise SignatureError("it is not signed by a key this version of Kurukuru trusts")


def checksum_for(filename: str, sums: bytes) -> str:
    """``filename``'s SHA-256 in a ``SHA256SUMS`` document already verified."""
    for line in sums.decode("utf-8", errors="replace").splitlines():
        digest, _, name = line.partition(" ")
        if name.lstrip(" *") == filename and re.fullmatch(r"[0-9a-f]{64}", digest):
            return digest
    raise SignatureError(f"the signed list has no entry for {filename}")
