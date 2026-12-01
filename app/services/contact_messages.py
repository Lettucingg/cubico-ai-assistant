"""Persistent WhatsApp sending preference per destination."""
import re
from datetime import UTC, datetime

from app.db import session_store as store


def telefono_normalizado(valor):
    numero = re.sub(r"[ +().-]", "", str(valor or ""))
    if re.fullmatch(r"[2-9][0-9]{6,7}", numero):
        numero = "507" + numero
    return numero if re.fullmatch(r"[1-9][0-9]{7,14}", numero) else None


def pausado(telefono):
    numero = telefono_normalizado(telefono)
    if numero:
        with store.SessionSesiones() as db:
            fila = db.get(store.PausaMensajes, numero)
            return bool(fila and fila.pausado)
    return False


def guardar(telefono, pausa, usuario):
    numero = telefono_normalizado(telefono)
    if not numero or type(pausa) is not bool:
        raise ValueError("Teléfono o preferencia inválidos")
    with store.SessionSesiones() as db:
        db.merge(store.PausaMensajes(telefono=numero, pausado=pausa, usuario=usuario,
                                    actualizado_en=datetime.now(UTC).replace(tzinfo=None)))
        db.commit()
    return pausa
