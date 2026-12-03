"""Pairing codes, handshake and encrypted channel (mirrored in static/proto.js).

Handshake (one WebSocket connection):
  phone -> {"t": "pair", "v": 1, "pub": Cs, "ce": Ce}      first-time pairing (code typed / from QR)
  phone -> {"t": "conn", "v": 1, "id": device_id, "ce": Ce} reconnect of a paired phone
  server -> {"t": "hs", "v": 1, "se": Se, "spk": Ss}
Both sides compute
  k1 = X25519(Cs, Ss)   static-static: proves both identities
  k2 = X25519(Ce, Se)   ephemeral-ephemeral: forward secrecy, fresh keys per connection
  h  = SHA-512("boardpad-v1/" + mode || k1 || k2 || Ce || Se || Cs || Ss || len(psk) || psk)
  key phone->server = h[0:32], key server->phone = h[32:64]
psk is the pairing code for "pair" and empty for "conn". Every later frame is
binary: XSalsa20-Poly1305 (NaCl secretbox) with an implicit per-direction
message counter as nonce, so frames cannot be replayed, reordered or dropped
unnoticed. The first phone frame proves it knows the keys; a wrong code or
unknown phone simply fails to decrypt.
"""

from __future__ import annotations

import base64
import json
import secrets
import struct

from nacl.bindings import (
    crypto_box_keypair,
    crypto_scalarmult,
    crypto_secretbox,
    crypto_secretbox_open,
)
from nacl.exceptions import CryptoError
from nacl.hash import sha512
from nacl.encoding import RawEncoder

PROTOCOL_VERSION = 1
PAIR_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"  # no 0/O, 1/I/L
PAIR_CODE_LEN = 8


class HandshakeError(Exception):
    pass


def b64e(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def b64d(s: str) -> bytes:
    if not isinstance(s, str) or len(s) > 200:
        raise HandshakeError("bad base64 field")
    try:
        return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
    except Exception as e:
        raise HandshakeError("bad base64 field") from e


PAIR_SECRET_LEN = 6  # + 2 characters that carry the last number of the computer's IPv4 address


def encode_ip_hint(ip) -> str:
    """Two code characters for the last octet of an IPv4 address.

    The phone uses them to find the computer again after its IP address
    changed (same network, new last number). Without an IP, an out-of-range
    value is used so the phone ignores it."""
    n = len(PAIR_ALPHABET)
    try:
        octet = int(str(ip).split(".")[3])
        assert 0 <= octet <= 255
    except Exception:
        octet = secrets.randbelow(n * n - 256) + 256
    return PAIR_ALPHABET[octet // n] + PAIR_ALPHABET[octet % n]


def decode_ip_hint(code: str):
    c = normalize_code(code)
    if len(c) != PAIR_CODE_LEN:
        return None
    n = len(PAIR_ALPHABET)
    v = PAIR_ALPHABET.index(c[-2]) * n + PAIR_ALPHABET.index(c[-1])
    return v if v <= 255 else None


def new_pairing_code(ip=None) -> str:
    """8 characters: 6 secret + 2 address hint. Guessing is limited to a few
    tries per code, and the handshake keeps it safe from Wi-Fi eavesdroppers."""
    return "".join(secrets.choice(PAIR_ALPHABET) for _ in range(PAIR_SECRET_LEN)) + encode_ip_hint(ip)


def normalize_code(code: str) -> str:
    return "".join(c for c in code.upper() if c in PAIR_ALPHABET)


def format_code(code: str) -> str:
    return code[:4] + "-" + code[4:]


def new_keypair():
    """(secret_key, public_key) for X25519."""
    pk, sk = crypto_box_keypair()
    return sk, pk


def derive_keys(mode: str, k1: bytes, k2: bytes, ce: bytes, se: bytes, cpk: bytes, spk: bytes, psk: bytes = b""):
    if len(psk) > 255:
        raise ValueError("psk too long")
    h = sha512(b"boardpad-v1/" + mode.encode() + k1 + k2 + ce + se + cpk + spk + bytes([len(psk)]) + psk,
               encoder=RawEncoder)
    return h[:32], h[32:]


def _nonce(counter: int) -> bytes:
    return struct.pack("<Q", counter) + bytes(16)


class Channel:
    def __init__(self, send_key: bytes, recv_key: bytes):
        self._sk, self._rk = send_key, recv_key
        self._sn = self._rn = 0

    def seal(self, obj) -> bytes:
        data = json.dumps(obj, separators=(",", ":")).encode()
        ct = crypto_secretbox(data, _nonce(self._sn), self._sk)
        self._sn += 1
        return ct

    def open(self, frame: bytes):
        try:
            data = crypto_secretbox_open(bytes(frame), _nonce(self._rn), self._rk)
        except CryptoError as e:
            raise HandshakeError("decryption failed") from e
        self._rn += 1
        return json.loads(data)


def server_handshake(hello: dict, server_sk: bytes, server_pk: bytes, client_pk: bytes, psk: bytes = b""):
    """Answer a phone hello. Returns (reply_dict, channel)."""
    mode = hello.get("t")
    if mode not in ("pair", "conn"):
        raise HandshakeError("unknown hello")
    if hello.get("v") != PROTOCOL_VERSION:
        raise HandshakeError("protocol version mismatch")
    ce = b64d(hello.get("ce", ""))
    if len(ce) != 32 or len(client_pk) != 32:
        raise HandshakeError("bad key length")
    esk, epk = new_keypair()
    try:
        k1 = crypto_scalarmult(server_sk, client_pk)
        k2 = crypto_scalarmult(esk, ce)
    except Exception as e:  # libsodium rejects low-order points
        raise HandshakeError("bad public key") from e
    c2s, s2c = derive_keys(mode, k1, k2, ce, epk, client_pk, server_pk, psk)
    return {"t": "hs", "v": PROTOCOL_VERSION, "se": b64e(epk), "spk": b64e(server_pk)}, Channel(s2c, c2s)


def client_handshake_start(mode: str, client_sk: bytes, client_pk: bytes, device_id: str = None):
    """Python mirror of the phone side (used by tests)."""
    esk, epk = new_keypair()
    hello = {"t": mode, "v": PROTOCOL_VERSION, "ce": b64e(epk)}
    if mode == "pair":
        hello["pub"] = b64e(client_pk)
    else:
        hello["id"] = device_id

    def complete(reply: dict, psk: bytes = b"", pinned_spk: bytes = None) -> Channel:
        se, spk = b64d(reply["se"]), b64d(reply["spk"])
        if pinned_spk is not None and spk != pinned_spk:
            raise HandshakeError("server key mismatch")
        k1 = crypto_scalarmult(client_sk, spk)
        k2 = crypto_scalarmult(esk, se)
        c2s, s2c = derive_keys(mode, k1, k2, epk, se, client_pk, spk, psk)
        return Channel(c2s, s2c)

    return hello, complete
