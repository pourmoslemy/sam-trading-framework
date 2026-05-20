import asyncio
from collections.abc import Callable


class CircuitBreaker:
    def __init__(
        self,
        failure_threshold: int = 5,
        recovery_timeout: float = 60.0,
        clock: Callable[[], float] | None = None,
    ):
        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout
        self._clock = clock or self._default_clock

        self._failure_count = 0
        self._last_failure_time: float | None = None
        self._state = "CLOSED"  # CLOSED, OPEN, HALF_OPEN

    @staticmethod
    def _default_clock() -> float:
        try:
            return asyncio.get_running_loop().time()
        except RuntimeError:
            return 0.0

    def allow_request(self) -> bool:
        if self._state == "CLOSED":
            return True

        if self._state == "OPEN":
            if self._last_failure_time is None:
                return False
            if self._clock() - self._last_failure_time >= self.recovery_timeout:
                self._state = "HALF_OPEN"
                return True
            return False

        return True  # HALF_OPEN

    def record_success(self):
        self._failure_count = 0
        self._state = "CLOSED"

    def record_failure(self):
        self._failure_count += 1
        self._last_failure_time = self._clock()

        if self._failure_count >= self.failure_threshold:
            self._state = "OPEN"
