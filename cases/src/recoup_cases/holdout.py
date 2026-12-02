"""Holdout assignment: a fixed share of customers get no automated recovery, for comparison.

Deterministic per customer, so every case for a customer lands on the same side, and
stable across processes and restarts. The share comes from `Settings.holdout_percent`.
"""

import hashlib

_BUCKETS = 10_000  # percent resolution of 0.01


def holdout_bucket(customer_id: str) -> int:
    """The customer's bucket in [0, 10000), from the first 8 bytes of SHA-256 of its ID."""
    digest = hashlib.sha256(customer_id.encode()).digest()
    return int.from_bytes(digest[:8], "big") % _BUCKETS


def is_holdout(customer_id: str, percent: float) -> bool:
    """True if the customer is in the holdout group for `percent` (0-100)."""
    if percent <= 0:
        return False
    return holdout_bucket(customer_id) < round(percent * _BUCKETS / 100)
