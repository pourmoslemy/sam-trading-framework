import asyncio
from collections import deque
from collections.abc import Callable


class RateLimiter:
    def __init__(self, max_calls: int, period: float, clock: Callable[[], float] | None = None):
        self.max_calls = max_calls
        self.period = period
        self.calls = deque()
        self._lock = asyncio.Lock()
        self._clock = clock or self._default_clock

    @staticmethod
    def _default_clock() -> float:
        try:
            return asyncio.get_running_loop().time()
        except RuntimeError:
            return 0.0

    async def acquire(self):
        async with self._lock:
            now = self._clock()

            while self.calls and self.calls[0] <= now - self.period:
                self.calls.popleft()

            if len(self.calls) >= self.max_calls:
                sleep_time = self.period - (now - self.calls[0])
                await asyncio.sleep(max(sleep_time, 0))

            self.calls.append(self._clock())
