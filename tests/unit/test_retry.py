from collections.abc import Awaitable, Callable

import pytest

from classificador.common.retry import Backoff, RateLimiter, RetryableError


class Recorder:
    def __init__(self) -> None:
        self.sleeps: list[float] = []
        self.now = 0.0

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def clock(self) -> float:
        return self.now


def flaky(
    failures: int, retry_after_s: float | None = None
) -> tuple[Callable[[], Awaitable[str]], dict[str, int]]:
    calls = {"n": 0}

    async def operation() -> str:
        calls["n"] += 1
        if calls["n"] <= failures:
            raise RetryableError("429", retry_after_s)
        return "ok"

    return operation, calls


async def test_backoff_exponencial_com_jitter() -> None:
    recorder = Recorder()
    backoff = Backoff(
        max_attempts=4, base_delay_s=1, max_delay_s=3, sleep=recorder.sleep, random=lambda: 1.0
    )
    operation, calls = flaky(3)

    assert await backoff.run(operation) == "ok"
    assert calls["n"] == 4
    # teto: 1, 2, 4 -> limitado a 3
    assert recorder.sleeps == [1, 2, 3]


async def test_espera_pelo_menos_o_que_o_servidor_pediu() -> None:
    recorder = Recorder()
    backoff = Backoff(base_delay_s=1, max_delay_s=60, sleep=recorder.sleep, random=lambda: 0.0)
    operation, _ = flaky(1, retry_after_s=17)

    await backoff.run(operation)

    assert recorder.sleeps == [17]


async def test_esgota_as_tentativas_e_propaga() -> None:
    recorder = Recorder()
    backoff = Backoff(max_attempts=3, sleep=recorder.sleep, random=lambda: 0.5)
    operation, calls = flaky(10)

    with pytest.raises(RetryableError):
        await backoff.run(operation)
    assert calls["n"] == 3
    assert len(recorder.sleeps) == 2


async def test_erro_que_nao_e_retentavel_nao_e_repetido() -> None:
    calls = 0

    async def operation() -> None:
        nonlocal calls
        calls += 1
        raise ValueError("400")

    with pytest.raises(ValueError, match="400"):
        await Backoff(sleep=Recorder().sleep).run(operation)
    assert calls == 1


async def test_rate_limiter_espaca_as_chamadas() -> None:
    recorder = Recorder()
    limiter = RateLimiter(per_minute=30, clock=recorder.clock, sleep=recorder.sleep)

    for _ in range(3):
        await limiter.acquire()

    assert recorder.sleeps == [2.0, 2.0]
