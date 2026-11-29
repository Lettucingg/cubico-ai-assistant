from datetime import datetime
from unittest.mock import AsyncMock
from app.services import pickup_hours as hours, operational_context as notices


def test_confirmed_holiday_is_closed_and_skipped():
    stamp = lambda day, hour: datetime(2026, 11, day, hour, tzinfo=hours.PANAMA)
    assert hours.pickup_window(stamp(10, 8)) == (False, stamp(11, 10))
    assert hours.pickup_window(stamp(10, 11)) == (False, stamp(11, 10))
    assert hours.pickup_window(stamp(9, 17)) == (False, stamp(11, 10))
    assert hours.pickup_window(stamp(11, 10))[0]


def test_manual_closure_overrides_open_context(monkeypatch):
    monkeypatch.setattr(notices, 'service_block', lambda service: {
        'avisos': [{'mensaje': 'Cerrado por feriado'}]} if service == 'local' else None)
    result = hours.pickup_time_context()
    assert 'RETIRO SUSPENDIDO' in result and 'Cerrado por feriado' in result
    assert 'El local está abierto' not in result


def test_worker_does_not_send_when_panel_suspends_pickup(monkeypatch):
    import asyncio
    from app.api import notificaciones as api
    monkeypatch.setattr(api, 'pickup_window', lambda: (True, None))
    monkeypatch.setattr(api, 'service_block', lambda service: {'suspension_operativa': True})
    send = AsyncMock()
    monkeypatch.setattr(api, '_enviar_carga_llegada', send)
    asyncio.run(api.procesar_avisos_retiro())
    send.assert_not_awaited()


def test_independence_day_saturday_blocks_regular_hours(monkeypatch):
    from datetime import timezone

    monkeypatch.setattr(notices, "service_block", lambda service: None)
    saturday = datetime(2026, 11, 28, 17, tzinfo=timezone.utc)
    monday = datetime(2026, 11, 30, 10, tzinfo=hours.PANAMA)
    assert hours.pickup_window(saturday) == (False, monday)
    assert hours.pickup_window(monday)[0]
    context = hours.pickup_time_context(saturday)
    assert "cerrado por feriado" in context
    assert "lunes 30/11/2026" in context
    assert "El local está abierto" not in context


def test_calendar_recurs_and_handles_movable_days():
    from datetime import date

    assert hours._holiday(date(2027, 2, 9)) == "Martes de Carnaval"
    assert hours._holiday(date(2027, 3, 26)) == "Viernes Santo"
    assert hours._holiday(date(2027, 11, 29)) == "Independencia de Panamá de España"
    assert hours._holiday(date(2028, 11, 27)) == "Independencia de Panamá de España"
    assert hours._holiday(date(2026, 12, 21))
    assert hours._holiday(date(2026, 1, 9))
    assert not hours._holiday(date(2026, 1, 12))


def test_fast_reply_uses_closure_instead_of_static_hours(monkeypatch):
    from app.ai import orchestrator

    monkeypatch.setattr(notices, "service_block", lambda service: None)
    now = datetime(2026, 11, 28, 12, tzinfo=hours.PANAMA)
    monkeypatch.setattr(orchestrator, "pickup_time_context", lambda: hours.pickup_time_context(now))
    assert "cerrado por feriado" in orchestrator.buscar_respuesta_fija("¿Qué horario tienen?")


def test_worker_does_not_send_during_national_holiday(monkeypatch):
    import asyncio
    from app.api import notificaciones as api

    now = datetime(2026, 11, 28, 12, tzinfo=hours.PANAMA)
    monkeypatch.setattr(api, "pickup_window", lambda: hours.pickup_window(now))
    send = AsyncMock()
    monkeypatch.setattr(api, "_enviar_carga_llegada", send)
    asyncio.run(api.procesar_avisos_retiro())
    send.assert_not_awaited()
