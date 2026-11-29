"""Retry com atraso usando só recursos nativos do RabbitMQ (sem plugin):

    classifications ──falha──> classifications.retry.<atraso> ──TTL expira──> classifications
    classifications ──esgotou──> classifications.dlq (parada, para análise e reprocesso)

Uma fila por atraso: com uma fila só e TTL por mensagem, o RabbitMQ só expira a mensagem
da cabeça, e uma de 2 min seguraria as de 5 s atrás dela (head-of-line blocking).
"""

from collections.abc import Sequence
from dataclasses import dataclass, field

from aio_pika.abc import AbstractChannel
from pamqp.common import FieldTable


@dataclass(frozen=True, slots=True)
class QueueSpec:
    name: str
    arguments: FieldTable = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class RetryQueueSpec(QueueSpec):
    delay_ms: int = 0


@dataclass(frozen=True, slots=True)
class Topology:
    main: QueueSpec
    # A N-ésima retentativa espera retries[N-1].delay_ms.
    retries: tuple[RetryQueueSpec, ...]
    dead_letter: QueueSpec

    def all_queues(self) -> list[QueueSpec]:
        return [self.main, *self.retries, self.dead_letter]


def build_topology(main_queue: str, retry_delays_ms: Sequence[int]) -> Topology:
    if not retry_delays_ms:
        raise ValueError("pelo menos um atraso de retry")
    return Topology(
        main=QueueSpec(main_queue),
        retries=tuple(
            RetryQueueSpec(
                name=f"{main_queue}.retry.{format_delay(delay)}",
                delay_ms=delay,
                arguments={
                    "x-message-ttl": delay,
                    # Exchange padrão ('') roteia pelo nome da fila: volta para a principal.
                    "x-dead-letter-exchange": "",
                    "x-dead-letter-routing-key": main_queue,
                },
            )
            for delay in retry_delays_ms
        ),
        dead_letter=QueueSpec(f"{main_queue}.dlq"),
    )


async def declare(channel: AbstractChannel, topology: Topology) -> None:
    """Idempotente: declarar de novo com os mesmos argumentos não muda nada. A api e o
    worker declaram, então tanto faz quem sobe primeiro."""
    for queue in topology.all_queues():
        await channel.declare_queue(queue.name, durable=True, arguments=queue.arguments or None)


def format_delay(ms: int) -> str:
    if ms % 60_000 == 0:
        return f"{ms // 60_000}m"
    if ms % 1_000 == 0:
        return f"{ms // 1_000}s"
    return f"{ms}ms"
