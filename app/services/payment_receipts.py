"""Queue WhatsApp receipt images independently of their allocation to invoices."""
import json
from datetime import datetime, timedelta, UTC
from decimal import Decimal, InvalidOperation
from typing import NamedTuple

from sqlalchemy import text

from app.db import session_store as store
from app.tools.facturas import registrar_lote_pagos_desde_panel


def recibos(sesion):
    return json.loads(getattr(sesion, "comprobantes_recibidos_json", None) or "[]")


def pendientes(sesion):
    return [r for r in recibos(sesion) if r["estado"] == "pendiente"]


def _bloquear(db, telefono):
    if db.get_bind().dialect.name == "sqlite":
        db.execute(text("BEGIN IMMEDIATE"))
    sesion = db.query(store.Sesion).filter_by(telefono=telefono).with_for_update().one_or_none()
    if sesion is None:
        raise ValueError("No existe esa conversación")
    return sesion


def _guardar(sesion, lista, *, procesado=False):
    sesion.comprobantes_recibidos_json = json.dumps(lista, ensure_ascii=False)
    activos = [r for r in lista if r["estado"] == "pendiente"]
    ultimo = activos[-1] if activos else {}
    sesion.pago_reportado = bool(activos)
    sesion.pago_confirmado = procesado and not activos
    sesion.comprobante_media_id = ultimo.get("id")
    sesion.monto_pago_reportado = ultimo.get("monto")
    sesion.metodo_pago_reportado = ultimo.get("metodo")
    sesion.referencia_pago_reportado = ultimo.get("referencia")
    sesion.fecha_pago_reportado = ultimo.get("fecha")
    ahora = datetime.now(UTC).replace(tzinfo=None)
    sesion.actualizado_en = sesion.solicitud_actualizada_en = ahora


class RecepcionComprobante(NamedTuple):
    guardado: bool
    acusar_recibo: bool


def guardar_imagen(telefono, media_id, monto, campos, *, agrupar_acuse=False):
    with store.SessionSesiones() as db:
        s = _bloquear(db, telefono)
        lista = recibos(s)
        anterior = s.comprobante_media_id
        if media_id == anterior or any(r["id"] == media_id for r in lista):
            return RecepcionComprobante(False, False)
        if anterior and s.pago_reportado and not s.pago_confirmado and not any(r["id"] == anterior for r in lista):
            lista.append(dict(id=anterior, monto=s.monto_pago_reportado,
                              metodo=s.metodo_pago_reportado, referencia=s.referencia_pago_reportado,
                              fecha=s.fecha_pago_reportado, estado="pendiente"))
        ahora = datetime.now(UTC)
        limite = (ahora - timedelta(seconds=90)).isoformat()
        acusar = agrupar_acuse and not any(
            (r.get("acuse_reservado_en") or "") > limite for r in lista
        )
        recibo = dict(id=media_id, monto=monto, metodo=campos.get("metodo"),
                      referencia=campos.get("referencia"), fecha=campos.get("fecha"), estado="pendiente")
        if acusar:
            recibo["acuse_reservado_en"] = ahora.isoformat()
        lista.append(recibo)
        if s.entregado:
            s.entregado = s.paquetes_preparados = s.domicilio_coordinado = False
        _guardar(s, lista)
        db.commit()
        return RecepcionComprobante(True, acusar)


def _importe(valor):
    try:
        monto = Decimal(str(valor))
        if monto.is_finite() and monto > 0 and monto == monto.quantize(Decimal(".01")):
            return monto
    except (InvalidOperation, ValueError):
        pass
    raise ValueError("Completa un monto válido para cada comprobante seleccionado")


def resolver(telefono, cliente, seleccion, asignaciones, usuario, *, archivar=False):
    if not isinstance(seleccion, list) or not 1 <= len(seleccion) <= 50:
        raise ValueError("Selecciona al menos un comprobante")
    if any(not isinstance(r, dict) or not isinstance(r.get("id"), str) for r in seleccion):
        raise ValueError("Selección de comprobantes inválida")
    ids = {r["id"] for r in seleccion}
    if len(ids) != len(seleccion):
        raise ValueError("Selecciona cada comprobante una sola vez")
    with store.SessionSesiones() as db:
        s = _bloquear(db, telefono)
        if not archivar and (not cliente or s.codigo_cliente_verificado != cliente):
            raise ValueError("Verifica primero el cliente de esta conversación")
        lista = recibos(s)
        activos = {r["id"]: r for r in lista if r["estado"] == "pendiente"}
        if not ids <= activos.keys():
            raise ValueError("Algún comprobante ya fue revisado; recarga el caso")
        if not archivar:
            if not isinstance(asignaciones, list) or not asignaciones:
                raise ValueError("Selecciona la factura a la que corresponde el pago")
            if any(not isinstance(a, dict) or not isinstance(a.get("factura_codigo"), str)
                   or not a["factura_codigo"].strip() for a in asignaciones):
                raise ValueError("Distribución de pago inválida")
            montos = [_importe(r.get("monto", activos[r["id"]]["monto"])) for r in seleccion]
            if sum(montos) != sum(_importe(a.get("monto")) for a in asignaciones):
                raise ValueError("El total seleccionado debe coincidir con lo asignado")
            if len(seleccion) > 1 and len(asignaciones) != 1:
                raise ValueError("Varios comprobantes se aplican a una factura por vez")
            lote = []
            for r, monto in zip(seleccion, montos):
                original = activos[r["id"]]
                referencia = str(r.get("referencia", original["referencia"]) or "").strip()
                if len(referencia) > 150:
                    raise ValueError("La referencia es demasiado larga")
                metodo = str(r.get("metodo", original["metodo"]) or "")
                if metodo.strip().lower() == "efectivo" or not referencia:
                    raise ValueError("Cada comprobante electrónico requiere su propia referencia bancaria")
                lote.append(dict(monto=monto, metodo=metodo, referencia=referencia, fecha=original["fecha"],
                                 asignaciones=asignaciones if len(seleccion) == 1 else [
                                     {"factura_codigo": asignaciones[0]["factura_codigo"], "monto": monto}]))
            resultado = registrar_lote_pagos_desde_panel(cliente, lote)
        else:
            resultado = None
        for indice, r in enumerate(seleccion):
            original = activos[r["id"]]
            original.update(estado="archivado" if archivar else "aprobado",
                            revisado_por=usuario, revisado_en=datetime.now(UTC).isoformat())
            if not archivar:
                original["aplicacion"] = resultado[indice]
                original["referencia_confirmada"] = lote[indice]["referencia"]
        _guardar(s, lista, procesado=not archivar)
        db.commit()
        return resultado
