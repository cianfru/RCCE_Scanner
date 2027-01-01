import asyncio
import logging
import time

from loop_watch import LoopWatch


def stuck():
    time.sleep(0.4)


def test_a_blocked_loop_is_logged_once_with_the_place(caplog):
    async def go():
        task = asyncio.create_task(LoopWatch(slow_s=0.15, tick_s=0.02).run())
        await asyncio.sleep(0.3)                 # a free loop logs nothing
        assert not caplog.records
        stuck()
        await asyncio.sleep(0.2)
        task.cancel()
    with caplog.at_level(logging.WARNING, logger="loop_watch"):
        asyncio.run(go())
    lines = [r.getMessage() for r in caplog.records]
    assert len(lines) == 1 and " stuck < " in lines[0] and "s (cpu 0.0s) at " in lines[0], lines
