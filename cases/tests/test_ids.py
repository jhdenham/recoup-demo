import re
from datetime import UTC, datetime, timedelta

from recoup_cases.ids import decode, new_id, uuid7


def test_new_id_matches_spec_pattern() -> None:
    for prefix in ("cas", "cus", "act", "idn", "fct", "mpr"):
        assert re.fullmatch(rf"{prefix}_[0-9A-Z]{{26}}", new_id(prefix))


def test_id_is_a_uuid7_carrying_its_timestamp() -> None:
    at = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    u = decode(new_id("cas", at).removeprefix("cas_"))
    assert u.version == 7
    assert u.variant == "specified in RFC 4122"
    assert u.int >> 80 == int(at.timestamp() * 1000)


def test_ids_sort_by_time() -> None:
    base = datetime(2026, 1, 1, tzinfo=UTC)
    ids = [new_id("cas", base + timedelta(milliseconds=i)) for i in range(50)]
    assert ids == sorted(ids)


def test_uuid7_round_trips_through_encoding() -> None:
    from recoup_cases.ids import encode

    u = uuid7()
    assert decode(encode(u)) == u
