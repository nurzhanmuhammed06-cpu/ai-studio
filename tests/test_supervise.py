import asyncio

import pytest

from app.main import supervise


def test_supervise_restarts_after_crash_with_backoff():
    calls, sleeps = [], []

    async def main():
        calls.append(1)
        if len(calls) < 3:
            raise ConnectionError("network down")

    async def fake_sleep(d):
        sleeps.append(d)

    asyncio.run(supervise(main, base_delay_s=5, max_delay_s=8, sleep=fake_sleep))
    assert len(calls) == 3
    assert sleeps == [5, 8]


def test_supervise_stops_on_system_exit():
    async def main():
        raise SystemExit(2)

    async def fake_sleep(d):
        raise AssertionError("should not sleep")

    with pytest.raises(SystemExit):
        asyncio.run(supervise(main, sleep=fake_sleep))
