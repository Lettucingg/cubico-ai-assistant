from datetime import date

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db import session_store as store
from app.services import contact_messages, delivery_cases, payment_receipts


@pytest.fixture
def sessions(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'sessions.db'}")
    store.BaseSesiones.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(store, "SessionSesiones", factory)
    return factory


def test_receipts_do_not_overwrite_and_archiving_keeps_other_receipt(sessions, monkeypatch):
    phone = "50760001111"
    with sessions() as db:
        db.add(store.Sesion(telefono=phone, codigo_cliente_verificado="CBC-TEST",
                            pago_reportado=True, comprobante_media_id="A", monto_pago_reportado=4))
        db.commit()
    assert payment_receipts.guardar_imagen(phone, "B", 6, {"metodo": "transferencia", "referencia": "XYZ"}).guardado
    assert not payment_receipts.guardar_imagen(phone, "B", 6, {}).guardado
    assert [r["id"] for r in payment_receipts.pendientes(store.obtener_sesion_existente(phone))] == ["A", "B"]
    payment_receipts.resolver(phone, "CBC-TEST", [{"id": "A"}], None, "staff", archivar=True)
    loaded = store.obtener_sesion_existente(phone)
    assert loaded.pago_reportado and loaded.monto_pago_reportado == 6 and not loaded.pago_confirmado
    assert [r["estado"] for r in payment_receipts.recibos(loaded)] == ["archivado", "pendiente"]
    def fake_payment(code, items):
        assert code == "CBC-TEST" and items[0]["referencia"] == "REF-CORREGIDA"
        return [{"monto_registrado": 6}]
    monkeypatch.setattr(payment_receipts, "registrar_lote_pagos_desde_panel", fake_payment)
    payment_receipts.resolver(phone, "CBC-TEST", [{"id": "B", "referencia": "REF-CORREGIDA"}],
                              [{"factura_codigo": "FAC", "monto": 6}], "staff")
    with pytest.raises(ValueError, match="ya fue revisado"):
        payment_receipts.resolver(phone, "CBC-TEST", [{"id": "B"}], [], "staff")


def test_manual_delivery_creates_candidate_without_inbound_chat(sessions, monkeypatch):
    monkeypatch.setattr(delivery_cases, "hoy", lambda: date(2026, 11, 30))
    args = ("50760002222", "CBC-TEST", "cbc", ["TRACK"], {
        "direccion": "Calle 1", "zona": "centro", "fecha_confirmada": "2026-11-30",
    }, "staff")
    ficha = delivery_cases.crear_domicilio_manual(*args)
    assert ficha["fecha_confirmada"] == "2026-11-30"
    s = store.obtener_sesion_existente(args[0])
    assert s.obtener_historial() == []
    assert s.solicitud_domicilio_pendiente and not s.domicilio_coordinado and not s.pago_confirmado
    with pytest.raises(ValueError, match="solicitud existente"):
        delivery_cases.crear_domicilio_manual(*args)


def test_contact_pause_blocks_outbound_text_and_uses_normalized_number(sessions, monkeypatch):
    from app.api import whatsapp
    import asyncio
    from unittest.mock import Mock

    contact_messages.guardar("+507 6000-1111", True, "staff")
    assert contact_messages.pausado("60001111")
    post = Mock(side_effect=AssertionError("No debe contactar a Meta"))
    monkeypatch.setattr(whatsapp.httpx, "AsyncClient", post)
    response = asyncio.run(whatsapp.enviar_mensaje_whatsapp("50760001111", "Prueba"))
    assert response.status_code == 403
    post.assert_not_called()
    contact_messages.guardar("60001111", False, "staff")
    assert not contact_messages.pausado("50760001111")


def test_receipt_burst_keeps_distinct_images_and_reserves_one_reply(sessions, monkeypatch):
    from datetime import UTC, datetime, timedelta

    phone = "50760003333"
    with sessions() as db:
        db.add(store.Sesion(telefono=phone))
        db.commit()

    class Clock(datetime):
        current = datetime(2026, 12, 3, 15, 0, tzinfo=UTC)

        @classmethod
        def now(cls, tz):
            return cls.current.astimezone(tz)

    monkeypatch.setattr(payment_receipts, "datetime", Clock)
    assert payment_receipts.guardar_imagen(phone, "A", 4, {}, agrupar_acuse=False) == (True, False)
    assert payment_receipts.guardar_imagen(phone, "B", 8, {}, agrupar_acuse=True) == (True, True)
    assert payment_receipts.guardar_imagen(phone, "C", 9, {}, agrupar_acuse=True) == (True, False)
    Clock.current += timedelta(seconds=91)
    assert payment_receipts.guardar_imagen(phone, "C", 9, {}, agrupar_acuse=True) == (False, False)
    assert payment_receipts.guardar_imagen(phone, "D", 2, {}, agrupar_acuse=True) == (True, True)
    assert [r["id"] for r in payment_receipts.pendientes(store.obtener_sesion_existente(phone))] == list("ABCD")
