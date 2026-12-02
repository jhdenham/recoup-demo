"""Typed IDs: a prefix plus a UUIDv7 written as 26 Crockford base32 characters.

The spec describes IDs as "a prefix plus a UUIDv7" and constrains them to
``^<prefix>_[0-9A-Z]{26}$``. Encoding the UUID's 128 bits in Crockford base32
(as ULIDs do) satisfies both, and the IDs still sort by creation time.
"""

import os
import time
import uuid
from datetime import datetime

CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def uuid7(at: datetime | None = None) -> uuid.UUID:
    """A UUIDv7 (RFC 9562): 48-bit Unix ms timestamp, version 7, variant 10, random rest."""
    ms = int(at.timestamp() * 1000) if at is not None else time.time_ns() // 1_000_000
    rand = int.from_bytes(os.urandom(10), "big")  # 80 random bits, 74 of them used
    value = (ms & ((1 << 48) - 1)) << 80
    value |= 0x7 << 76  # version
    value |= ((rand >> 62) & 0xFFF) << 64  # rand_a, 12 bits
    value |= 0b10 << 62  # variant
    value |= rand & ((1 << 62) - 1)  # rand_b, 62 bits
    return uuid.UUID(int=value)


def encode(u: uuid.UUID) -> str:
    """Encode 128 bits as 26 Crockford base32 characters (the first carries 3 bits)."""
    n = u.int
    return "".join(CROCKFORD[(n >> (5 * i)) & 31] for i in range(25, -1, -1))


def decode(text: str) -> uuid.UUID:
    """Inverse of :func:`encode`."""
    n = 0
    for ch in text:
        n = (n << 5) | CROCKFORD.index(ch)
    return uuid.UUID(int=n)


def new_id(prefix: str, at: datetime | None = None) -> str:
    """A new typed ID such as ``cas_01JF3Q8Z7K2M4P6R8T0V2X4Z6B``. ``at`` backdates it."""
    return f"{prefix}_{encode(uuid7(at))}"
