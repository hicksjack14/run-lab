"""The watch face's file (docs/lineup.json): today's and tomorrow's workout, stretch and planned run, plus the last run.

The snapshot site is public, so this holds names, times and distances only (no GPS, songs or heart rate).
Format (the Fenix face parses these exact names):
    {"updated": unix, "items": [{"at": unix start, "min": 20, "label": "WORKOUT"}, ...,
                                {"at": unix local midnight, "min": 1440, "label": "RUN", "mi": 5.0, "allDay": true}],
     "lastRun": {"m": metres, "at": unix start}}
"""
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from analysis import routine

MAX_ITEMS = 8


def runs_from_db(conn):
    return [dict(r) for r in conn.execute("SELECT start_local, start_utc, distance_m FROM runs")]


def _unix(dt):
    return int(dt.timestamp())


def _utc(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def build(cfg, plan_workouts, runs, now):
    """plan_workouts: /api/plan 'workouts' (date, distance_mi). runs: dicts with start_local, start_utc, distance_m.
    now: timezone-aware. A planned run is left out once any run is logged that local date."""
    tz = ZoneInfo(cfg["timezone"])
    today = now.astimezone(tz).date()
    run_days = {r["start_local"][:10] for r in runs}
    planned = {}
    for w in plan_workouts:
        planned[w["date"]] = max(planned.get(w["date"], 0), w.get("distance_mi") or 0)
    items = []
    for day in (today, today + timedelta(days=1)):
        items += [{"at": _unix(i["start"]), "min": i["min"], "label": i["label"]} for i in routine.items_for(cfg, day)]
        iso = day.isoformat()
        if planned.get(iso, 0) > 0 and iso not in run_days:
            items.append({"at": _unix(datetime.combine(day, time(0), tzinfo=tz)), "min": 1440, "label": "RUN",
                          "mi": round(planned[iso], 1), "allDay": True})
    items.sort(key=lambda i: i["at"])
    last = max(runs, key=lambda r: _utc(r["start_utc"]), default=None)
    return {"updated": _unix(now), "items": items[:MAX_ITEMS],
            "lastRun": {"m": int(round(last["distance_m"] or 0)), "at": _unix(_utc(last["start_utc"]))} if last else None}
