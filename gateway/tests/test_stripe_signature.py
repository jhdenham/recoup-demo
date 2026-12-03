import time

import pytest

from recoup_gateway.providers import SignatureError
from recoup_gateway.providers.stripe import sign, verify_signature

SECRET = "whsec_test_signature"
RAW = b'{"id": "evt_1", "type": "invoice.payment_failed"}'


def test_valid_signature_passes() -> None:
    now = int(time.time())
    verify_signature(RAW, sign(RAW, SECRET, now), SECRET, now=now)


def test_tampered_body_fails() -> None:
    now = int(time.time())
    with pytest.raises(SignatureError):
        verify_signature(RAW + b" ", sign(RAW, SECRET, now), SECRET, now=now)


def test_wrong_secret_fails() -> None:
    now = int(time.time())
    with pytest.raises(SignatureError):
        verify_signature(RAW, sign(RAW, "whsec_other", now), SECRET, now=now)


def test_timestamp_older_than_five_minutes_fails() -> None:
    now = int(time.time())
    header = sign(RAW, SECRET, now - 301)
    with pytest.raises(SignatureError, match="too old"):
        verify_signature(RAW, header, SECRET, now=now)
    # Just inside the window still passes.
    verify_signature(RAW, sign(RAW, SECRET, now - 299), SECRET, now=now)


def test_changing_the_timestamp_breaks_the_signature() -> None:
    now = int(time.time())
    header = sign(RAW, SECRET, now - 600).replace(f"t={now - 600}", f"t={now}")
    with pytest.raises(SignatureError):
        verify_signature(RAW, header, SECRET, now=now)


@pytest.mark.parametrize("header", [None, "", "garbage", "t=123", "v1=abc", "t=abc,v1=abc"])
def test_missing_or_malformed_header_fails(header: str | None) -> None:
    with pytest.raises(SignatureError):
        verify_signature(RAW, header, SECRET)


def test_any_matching_v1_passes() -> None:
    # Stripe sends a signature per active secret while one is being rolled.
    now = int(time.time())
    good = sign(RAW, SECRET, now).split("v1=")[1]
    header = f"t={now},v1={'0' * 64},v0=ignored,v1={good}"
    verify_signature(RAW, header, SECRET, now=now)
