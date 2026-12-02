from recoup_cases.holdout import holdout_bucket, is_holdout

IDS = [f"cus_{i:026d}" for i in range(2000)]


def test_deterministic() -> None:
    assert [holdout_bucket(i) for i in IDS[:50]] == [holdout_bucket(i) for i in IDS[:50]]


def test_zero_and_hundred_percent() -> None:
    assert not any(is_holdout(i, 0) for i in IDS)
    assert all(is_holdout(i, 100) for i in IDS)


def test_roughly_the_configured_share() -> None:
    share = sum(is_holdout(i, 10) for i in IDS) / len(IDS)
    assert 0.07 < share < 0.13
