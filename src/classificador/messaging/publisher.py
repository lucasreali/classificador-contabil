import asyncio
import json
import logging
from abc import ABC, abstractmethod
from collections.abc import Mapping

import aio_pika
from aio_pika.abc import AbstractChannel, AbstractConnection
from aio_pika.connection import make_url

from classificador.messaging.topology import Topology, declare

logger = logging.getLogger(__name__)


class EventPublisher(ABC):
    @abstractmethod
    async def publish(self, event_type: str, payload: object, message_id: str) -> None:
        """Retorna só depois que o broker confirmar (publisher confirm)."""


class UnroutableEventError(Exception):
    """Tipo de evento sem fila de destino: erro de programação, não do broker."""


class RabbitEventPublisher(EventPublisher):
    """Conecta na primeira publicação, e não na subida: com o RabbitMQ fora, a api sobe e
    aceita uploads normalmente; os eventos esperam no outbox até o broker voltar."""

    def __init__(
        self,
        url: str,
        routes: Mapping[str, str],
        topology: Topology,
        timeout_s: float,
    ) -> None:
        self._url = url
        self._routes = dict(routes)
        self._topology = topology
        self._timeout_s = timeout_s
        self._connection: AbstractConnection | None = None
        self._channel: AbstractChannel | None = None
        self._lock = asyncio.Lock()

    async def publish(self, event_type: str, payload: object, message_id: str) -> None:
        queue = self._routes.get(event_type)
        if queue is None:
            raise UnroutableEventError(f"evento sem destino: {event_type!r}")
        channel = await self._ensure_channel()
        message = aio_pika.Message(
            body=json.dumps(payload).encode(),
            content_type="application/json",
            delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
            message_id=message_id,
            type=event_type,
        )
        # Canal com publisher confirms (padrão do aio-pika): o await só volta com o ack do
        # broker. mandatory: se a fila não existir, o broker devolve e isso vira erro.
        await channel.default_exchange.publish(
            message, routing_key=queue, mandatory=True, timeout=self._timeout_s
        )

    async def close(self) -> None:
        if self._connection is not None:
            await self._connection.close()
            self._connection = None
            self._channel = None

    async def _connect(self) -> AbstractConnection:
        """Conexão simples, e não connect_robust: a reconexão já acontece aqui, na próxima
        publicação. Com o robust e um broker recusando o login, o desligamento da api chegou
        a travar nos testes, com uma task de reconexão pendente.

        Também não usa aio_pika.connect(): quando o connect() falha, ele não fecha a conexão
        que criou, e o __del__ dela agenda um close() no coletor de lixo, que vira
        "coroutine Connection.close was never awaited" se o event loop terminar antes."""
        connection = aio_pika.Connection(make_url(self._url))
        try:
            await connection.connect(timeout=self._timeout_s)
        except BaseException:
            await connection.close()
            raise
        return connection

    async def _ensure_channel(self) -> AbstractChannel:
        async with self._lock:
            if self._channel is not None and not self._channel.is_closed:
                return self._channel
            if self._connection is None or self._connection.is_closed:
                self._connection = await self._connect()
            channel = await self._connection.channel(publisher_confirms=True)
            await declare(channel, self._topology)
            self._channel = channel
            logger.info("conectado ao RabbitMQ")
            return channel
