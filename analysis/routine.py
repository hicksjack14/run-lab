"""Jack's daily routine (one workout + one stretch a day) from config/daily_routine.json. Pure, unit-tested.

Used by the watch-face file (analysis/lineup.py -> docs/lineup.json) and the Garmin calendar
(tools/garmin_workouts.py schedule), so both always agree.
"""
import json
from datetime import date, datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

CONFIG = Path(__file__).resolve().parent.parent / "config" / "daily_routine.json"
WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def _hhmm(text, where):
    try:
        return time.fromisoformat(text)
    except (TypeError, ValueError):
        raise ValueError(f"{where}: '{text}' isn't a time like 10:00 or 14:30") from None


def validate(cfg):
    """Raise ValueError with a plain message if the config can't be used."""
    ZoneInfo(cfg["timezone"])
    for key in ("workout", "stretch"):
        if not (cfg[key].get("label") and int(cfg[key].get("min", 0)) > 0):
            raise ValueError(f"{key}: needs a label and a length in minutes")
    _hhmm(cfg["stretch"]["time"], "stretch.time")
    if set(cfg["stretch"].get("days", WEEKDAYS)) - set(WEEKDAYS):
        raise ValueError("stretch.days: use mon,tue,wed,thu,fri,sat,sun")
    for p in cfg["periods"]:
        name = p.get("name", "a period")
        for k in ("from", "until"):
            if k in p:
                date.fromisoformat(p[k])
        for day, t in p["workout"].items():
            if day not in WEEKDAYS:
                raise ValueError(f"{name}: unknown day '{day}' (use mon,tue,wed,thu,fri,sat,sun)")
            _hhmm(t, f"{name} {day}")


def load(path=CONFIG):
    cfg = json.loads(Path(path).read_text())
    validate(cfg)
    return cfg


def period_for(cfg, day):
    """The first period that covers this date, or None."""
    iso = day.isoformat()
    return next((p for p in cfg["periods"] if p.get("from", "0000") <= iso <= p.get("until", "9999")), None)


def workout_time(cfg, day):
    """Start time of that day's workout, or None on an off day."""
    p = period_for(cfg, day)
    t = p and p["workout"].get(WEEKDAYS[day.weekday()])
    return time.fromisoformat(t) if t else None


def stretch_time(cfg, day):
    """Start time of that day's stretch, or None if the stretch is off that weekday."""
    if WEEKDAYS[day.weekday()] not in cfg["stretch"].get("days", WEEKDAYS):
        return None
    return time.fromisoformat(cfg["stretch"]["time"])


def items_for(cfg, day):
    """[{key, label, min, start}] for one date, in time order; start is timezone-aware."""
    tz = ZoneInfo(cfg["timezone"])
    out = []
    for key, t in (("workout", workout_time(cfg, day)), ("stretch", stretch_time(cfg, day))):
        if t is not None:
            out.append({"key": key, "label": cfg[key]["label"], "min": int(cfg[key]["min"]),
                        "start": datetime.combine(day, t, tzinfo=tz)})
    return sorted(out, key=lambda i: i["start"])
