import asyncio
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field


class RetryableError(Exception):
    """Falha que vale repetir. `retry_after_s`: espera mínima pedida pelo servidor."""

    def __init__(self, message: str, retry_after_s: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s


Sleep = Callable[[float], Awaitable[None]]


@dataclass(frozen=True)
class Backoff:
    """Backoff exponencial com full jitter: espera aleatória entre 0 e
    min(max_delay, base * 2^(tentativa-1)). O jitter evita que vários workers que falharam
    juntos voltem todos no mesmo instante. Se o servidor disser quanto esperar (429 com
    retryDelay), espera pelo menos isso."""

    max_attempts: int = 5
    base_delay_s: float = 2.0
    max_delay_s: float = 60.0
    sleep: Sleep = asyncio.sleep
    random: Callable[[], float] = field(default=random.random)

    async def run[T](
        self,
        operation: Callable[[], Awaitable[T]],
        on_retry: Callable[[RetryableError, int, float], None] | None = None,
    ) -> T:
        for attempt in range(1, self.max_attempts + 1):
            try:
                return await operation()
            except RetryableError as error:
                if attempt == self.max_attempts:
                    raise
                ceiling = min(self.max_delay_s, self.base_delay_s * 2 ** (attempt - 1))
                delay = self.random() * ceiling
                if error.retry_after_s is not None:
                    delay = max(delay, min(error.retry_after_s, self.max_delay_s))
                if on_retry:
                    on_retry(error, attempt, delay)
                await self.sleep(delay)
        raise AssertionError("inalcançável")  # pragma: no cover


class RateLimiter:
    """No máximo `per_minute` chamadas por minuto neste processo, espaçadas por igual.
    Respeitar o limite do lado do cliente custa menos que tomar 429 e esperar o backoff."""

    def __init__(
        self,
        per_minute: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._interval = 60.0 / per_minute
        self._clock = clock
        self._sleep = sleep
        self._next_slot = 0.0
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            now = self._clock()
            wait = self._next_slot - now
            if wait > 0:
                await self._sleep(wait)
                now += wait
            self._next_slot = now + self._interval
