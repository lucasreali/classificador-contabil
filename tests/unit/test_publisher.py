import asyncio
import gc

import aio_pika
import pytest

from classificador.messaging.publisher import RabbitEventPublisher
from classificador.messaging.topology import build_topology


def pending_connection_closes() -> list[asyncio.Task[object]]:
    return [
        task
        for task in asyncio.all_tasks()
        if "Connection.close" in getattr(task.get_coro(), "__qualname__", "")
    ]


async def test_conexao_que_falha_e_fechada_e_nao_fica_para_o_coletor_de_lixo() -> None:
    """Regressão: o aio_pika.connect não fecha a conexão quando o connect() falha. O
    objeto ia para o coletor de lixo, cujo __del__ agendava um close() que, se o event loop
    terminasse antes, virava 'coroutine Connection.close was never awaited'."""
    publisher = RabbitEventPublisher(
        "amqp://u:p@127.0.0.1:1/",  # porta sem ninguém: conexão recusada na hora
        {"import.completed": "q"},
        build_topology("q", [1_000]),
        timeout_s=2,
    )

    with pytest.raises(aio_pika.exceptions.AMQPConnectionError):
        await publisher.publish("import.completed", {}, message_id="1")
    gc.collect()

    unclosed = [
        obj
        for obj in gc.get_objects()
        if isinstance(obj, aio_pika.Connection) and not obj.is_closed
    ]
    assert unclosed == []
    assert pending_connection_closes() == []
