from datetime import UTC, datetime, timedelta

import pytest

from tests.conftest import FakeClock


def test_clock_can_advance_and_reset(clock: FakeClock) -> None:
    start = datetime(2025, 1, 1, tzinfo=UTC)

    assert clock.now() == start
    assert clock.advance(timedelta(minutes=5)) == start + timedelta(minutes=5)
    assert clock.reset() == start


def test_clock_rejects_naive_times() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        FakeClock(initial_time=datetime(2025, 1, 1))

    clock = FakeClock()
    with pytest.raises(ValueError, match="timezone-aware"):
        clock.reset(datetime(2025, 1, 2))
