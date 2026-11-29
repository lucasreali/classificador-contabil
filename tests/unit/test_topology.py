import pytest

from classificador.messaging.topology import build_topology


def test_uma_fila_de_retry_por_atraso_nomeada_pelo_atraso() -> None:
    topology = build_topology("classifications", [5_000, 30_000, 120_000, 250])

    assert [queue.name for queue in topology.all_queues()] == [
        "classifications",
        "classifications.retry.5s",
        "classifications.retry.30s",
        "classifications.retry.2m",
        "classifications.retry.250ms",
        "classifications.dlq",
    ]


def test_fila_de_retry_expira_de_volta_para_a_principal() -> None:
    retry = build_topology("classifications", [5_000]).retries[0]

    assert retry.delay_ms == 5_000
    assert retry.arguments == {
        "x-message-ttl": 5_000,
        "x-dead-letter-exchange": "",
        "x-dead-letter-routing-key": "classifications",
    }


def test_sem_atrasos_e_erro_de_configuracao() -> None:
    with pytest.raises(ValueError, match="atraso"):
        build_topology("classifications", [])
