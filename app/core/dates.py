"""Utilidades de fechas, horas y zonas horarias.

Reglas del contrato interno:
- Fechas: YYYY-MM-DD
- Horas: HH:mm:ss
- Timestamps: ISO 8601 UTC (sufijo Z)
Conversiones a HiMed:
- CrearCita.fechaCita: dd-mm-YYYY
- consultarDisponibilidad.fechaInicial/fechaFinal: dd/mm/YYYY
"""

from __future__ import annotations

import calendar
import re
from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TIME_RE = re.compile(r"^\d{2}:\d{2}:\d{2}$")

MONTHS = {
    "enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6,
    "julio": 7, "agosto": 8, "septiembre": 9, "setiembre": 9, "octubre": 10,
    "noviembre": 11, "diciembre": 12,
}


def utcnow() -> datetime:
    """UTC naive, almacenado consistentemente en base de datos."""
    return datetime.now(UTC).replace(tzinfo=None)


def iso_utc(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(UTC).replace(tzinfo=None)
    return dt.replace(microsecond=0).isoformat() + "Z"


def today_local(timezone_name: str) -> date:
    return datetime.now(ZoneInfo(timezone_name)).date()


def parse_iso_date(value: str) -> date:
    if not isinstance(value, str) or not DATE_RE.match(value):
        raise ValueError("Fecha inválida. Formato requerido: YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("Fecha inválida. Formato requerido: YYYY-MM-DD") from exc


def parse_time(value: str) -> time:
    if not isinstance(value, str) or not TIME_RE.match(value):
        raise ValueError("Hora inválida. Formato requerido: HH:mm:ss")
    hour, minute, second = (int(part) for part in value.split(":"))
    if hour > 23 or minute > 59 or second > 59:
        raise ValueError("Hora inválida. Formato requerido: HH:mm:ss")
    return time(hour=hour, minute=minute, second=second)


def format_dmy_hyphen(value: date) -> str:
    """dd-mm-YYYY (CrearCita)."""
    return value.strftime("%d-%m-%Y")


def format_dmy_slash(value: date) -> str:
    """dd/mm/YYYY (consultarDisponibilidad)."""
    return value.strftime("%d/%m/%Y")


def add_months(value: date, months: int) -> date:
    """Suma meses calendario con ajuste al último día del mes resultante."""
    total = value.year * 12 + (value.month - 1) + months
    year, month_index = divmod(total, 12)
    month = month_index + 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def validate_date_range(start: date, end: date, *, max_months: int = 2, today: date | None = None) -> None:
    if end < start:
        raise ValueError("La fecha final no puede ser anterior a la fecha inicial.")
    if today is not None and start < today:
        raise ValueError("La fecha inicial no puede ser anterior a la fecha actual.")
    if end > add_months(start, max_months):
        raise ValueError(
            "El rango de fechas no puede superar dos meses desde la fecha inicial."
        )


def parse_himed_date(value: str) -> str:
    """Convierte fechas de HiMed (dd-mm-YYYY, dd/mm/YYYY o YYYY-MM-DD) a YYYY-MM-DD."""
    if not isinstance(value, str):
        raise ValueError("Fecha de HiMed inválida")
    value = value.strip()
    for fmt in ("%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            continue
    raise ValueError(f"Fecha de HiMed no reconocida: {value!r}")


def parse_himed_time(value: str) -> str:
    """Normaliza horas de HiMed: '12:15 PM' o '12:15:00' -> 'HH:mm:ss'."""
    if not isinstance(value, str):
        raise ValueError("Hora de HiMed inválida")
    raw = value.strip()
    for fmt in ("%I:%M %p", "%I:%M:%S %p", "%H:%M:%S", "%H:%M"):
        try:
            parsed = datetime.strptime(raw.upper(), fmt).time()
            return parsed.strftime("%H:%M:%S")
        except ValueError:
            continue
    raise ValueError(f"Hora de HiMed no reconocida: {value!r}")


def parse_spanish_datetime_label(label: str) -> tuple[str, str] | None:
    """Intenta extraer fecha y hora de etiquetas tipo
    'Lunes, 18 de diciembre - 02:00 PM'. Devuelve (fecha, hora) o None.

    NOTA: este formato no incluye año, por lo que no se usa para construir
    fechas de citas; solo es utilidad de diagnóstico.
    """
    match = re.search(r"(\d{1,2})\s+de\s+([a-zA-Záéíóúñ]+)\s*-\s*(\d{1,2}:\d{2}\s*[APap][Mm])", label or "")
    if not match:
        return None
    day = int(match.group(1))
    month_name = match.group(2).lower()
    if month_name not in MONTHS:
        return None
    try:
        hour = parse_himed_time(match.group(3))
    except ValueError:
        return None
    return f"--{MONTHS[month_name]:02d}-{day:02d}", hour
