from classificador.messaging.routes import ALL_EVENT_TYPES, event_routes


def test_todo_tipo_de_evento_tem_fila_de_destino() -> None:
    """Um evento sem rota travaria o outbox: o relay para na primeira falha."""
    routes = event_routes("classifications")

    assert set(routes) == set(ALL_EVENT_TYPES)
    assert set(routes.values()) == {"classifications"}
