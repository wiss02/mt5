"""Antigüedad de ticks de los feeds MT5 de Nexus."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo


def quote_freshness(tick_time: datetime, now: datetime | None = None) -> tuple[str, int | None]:
    now = now or datetime.now(tick_time.tzinfo)
    seconds = (now - tick_time).total_seconds()
    if seconds < -5:
        return "Hora no verificada", None
    return ("Reciente" if seconds <= 60 else "Desactualizada"), max(0, int(seconds))


_NY_DST_GMT2_BROKERS = (
    "vantage",
    "icmarkets",
    "pepperstone",
    "eightcap",
    "tickmill",
    "roboforex",
    "ftmo",
)


def feed_offset(broker: str, now: datetime) -> timedelta:
    """Servidores MT5 con reloj Nueva York Close (GMT+2 invierno / GMT+3 verano EE. UU.)."""
    low = (broker or "").casefold()
    if any(tag in low for tag in _NY_DST_GMT2_BROKERS):
        return timedelta(hours=2) + now.astimezone(ZoneInfo("America/New_York")).dst()
    return timedelta()
