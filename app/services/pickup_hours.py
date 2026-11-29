"""Regular office pickup hours in Panama local time."""
from functools import lru_cache
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

PANAMA = ZoneInfo("America/Panama")
PICKUP_HOURS = "Lunes a viernes de 10:00 a 17:00; sábados de 10:00 a 13:00; domingos cerrado."

# Default office policy: close on recurring nationwide holidays. One-off
# operational closures are recorded in the panel, not inferred from public-sector decrees.
# Sources: Código de Trabajo arts. 46–47; Ley 118 de 2013 and Ley 291 de 2022.
FIXED_HOLIDAYS = {
    (1, 1): "Año Nuevo",
    (1, 9): "Día de la Soberanía Nacional",
    (5, 1): "Día del Trabajador",
    (11, 3): "Separación de Panamá de Colombia",
    (11, 5): "Consolidación de la Separación de Panamá de Colombia",
    (11, 10): "Primer Grito de Independencia",
    (11, 28): "Independencia de Panamá de España",
    (12, 8): "Día de las Madres",
    (12, 20): "Día de Duelo Nacional",
    (12, 25): "Navidad",
}
WEEKDAYS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")


def _easter_sunday(year: int) -> date:
    # Gregorian computus (Meeus/Jones/Butcher).
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    h = (19 * a + b - d - (b - (b + 8) // 25 + 1) // 3 + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return date(year, month, day + 1)


@lru_cache(maxsize=8)
def _national_holidays(year: int) -> dict[date, str]:
    holidays = {}
    for (month, day), name in FIXED_HOLIDAYS.items():
        observed = date(year, month, day)
        weekday = observed.weekday()
        if (month, day) == (11, 28) and weekday in (1, 2, 3, 4):
            # Keep the national date closed by policy; also close the observed bridge day.
            holidays[observed] = name
            observed += timedelta(days=-weekday if weekday <= 2 else 7 - weekday)
        elif weekday == 6 and (month, day) != (1, 9):
            holidays[observed] = name
            observed += timedelta(days=1)
        holidays[observed] = name
    easter = _easter_sunday(year)
    holidays[easter - timedelta(days=47)] = "Martes de Carnaval"
    holidays[easter - timedelta(days=2)] = "Viernes Santo"
    return holidays


def _holiday(day: date) -> str | None:
    return _national_holidays(day.year).get(day)


def pickup_window(now: datetime | None = None) -> tuple[bool, datetime]:
    """Return whether the office is open and the start of the available window."""
    local = now.astimezone(PANAMA) if now is not None else datetime.now(PANAMA)
    start = local.replace(hour=10, minute=0, second=0, microsecond=0)
    day = local.weekday()
    close = time(13 if day == 5 else 17)
    if day != 6 and not _holiday(local.date()) and time(10) <= local.time() < close:
        return True, start
    if local.time() >= close:
        start += timedelta(days=1)
    while start.weekday() == 6 or _holiday(start.date()):
        start += timedelta(days=1)
    return False, start


def pickup_time_context(now: datetime | None = None) -> str:
    # Team-authored closures override the normal weekly schedule.
    from app.services.operational_context import service_block
    blocked = service_block("local") or service_block("retiros")
    if blocked:
        messages = " ".join(notice["mensaje"] for notice in blocked["avisos"])
        return ("RETIRO SUSPENDIDO según el aviso vigente del equipo: " + messages +
                " No afirmes que estamos abiertos ni prometas reapertura sin confirmación. "
                "Horario habitual de referencia, no vigente durante el cierre: " + PICKUP_HOURS)

    now = now.astimezone(PANAMA) if now is not None else datetime.now(PANAMA)
    is_open, opening = pickup_window(now)
    reason = _holiday(now.date())
    day = WEEKDAYS[opening.weekday()]
    status = ("abierto según el horario habitual" if is_open else
              f"cerrado {'por feriado (' + reason + ')' if reason else 'según el horario habitual'}. Próxima apertura prevista: {day} {opening:%d/%m/%Y} a las 10:00 a. m")
    upcoming = []
    for offset in range(1, 8):
        future = now.date() + timedelta(days=offset)
        if name := _holiday(future):
            upcoming.append(f"{future:%d/%m/%Y} ({name})")
    next_holidays = f" Próximos cierres por feriado: {', '.join(upcoming)}." if upcoming else ""
    return f"El local está {status}. Horario habitual de retiro: {PICKUP_HOURS}{next_holidays}"
