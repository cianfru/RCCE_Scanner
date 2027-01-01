"""
loop_watch.py
~~~~~~~~~~~~~
Names whatever stops the event loop. While the loop is stopped no request is answered; from outside one only sees a
slow reply. A task marks the time every TICK_S; a thread notes where the main thread stands once the mark is older
than SLOW_S, and logs it when the loop moves again:

    Event loop blocked 2.4s (cpu 0.2s) at hl_persistence.py:690 save_position_changes < hl_intelligence.py:934 ...

Little cpu means it waited for the disk or a lock; cpu close to the whole pause means it was computing.
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
import threading
import time
from typing import Optional

logger = logging.getLogger(__name__)

TICK_S = 0.25
SLOW_S = 1.0
FRAMES = 6
_HERE = os.path.dirname(os.path.abspath(__file__))


def where(frame, limit: int = FRAMES) -> str:
    """The innermost frames of this app's own code, innermost first."""
    out = []
    while frame is not None and len(out) < limit:
        path = frame.f_code.co_filename
        if path.startswith(_HERE) and path != __file__:
            out.append(f"{os.path.relpath(path, _HERE)}:{frame.f_lineno} {frame.f_code.co_name}")
        frame = frame.f_back
    return " < ".join(out) or "outside the app's code"


class LoopWatch:
    def __init__(self, slow_s: float = SLOW_S, tick_s: float = TICK_S):
        self.slow_s, self.tick_s = slow_s, tick_s
        self.beat = time.monotonic()
        self.cpu = time.process_time()
        self.stop = threading.Event()
        self.main: Optional[int] = None

    async def run(self) -> None:
        self.main, self.beat = threading.get_ident(), time.monotonic()
        threading.Thread(target=self._watch, name="loop-watch", daemon=True).start()
        try:
            while True:
                self.cpu, self.beat = time.process_time(), time.monotonic()
                await asyncio.sleep(self.tick_s)
        finally:
            self.stop.set()

    def _watch(self) -> None:
        while not self.stop.wait(self.tick_s):
            beat, cpu = self.beat, self.cpu
            if time.monotonic() - beat < self.slow_s:
                continue
            at = where(sys._current_frames().get(self.main))
            while self.beat == beat and not self.stop.wait(0.05):
                pass
            logger.warning("Event loop blocked %.1fs (cpu %.1fs) at %s", (self.beat if self.beat != beat else time.monotonic()) - beat,
                           time.process_time() - cpu, at)
