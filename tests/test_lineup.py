"""Daily routine config + the watch face's lineup.json: periods, today/tomorrow window, planned-run rule, cap, privacy."""
import json
from datetime import date, datetime, time, timezone

import pytest

from analysis import lineup, routine

UTC = timezone.utc


@pytest.fixture(scope="module")
def cfg():
    return routine.load()  # the real config/daily_routine.json


def utc(*a):
    return int(datetime(*a, tzinfo=UTC).timestamp())


# ----------------------------------------------------------------- routine periods

@pytest.mark.parametrize("day, want", [
    (date(2026, 11, 30), time(10, 0)),   # Mon, fall semester
    (date(2026, 12, 1), time(14, 30)),   # Tue
    (date(2026, 12, 2), time(10, 0)),    # Wed
    (date(2026, 12, 3), time(14, 30)),   # Thu
    (date(2026, 12, 4), None),           # Fri: rest
    (date(2026, 12, 6), None),           # Sun
    (date(2026, 12, 10), time(14, 30)),  # Thu, last day of the semester period
    (date(2026, 12, 11), time(10, 0)),   # Fri, first day of winter break
    (date(2026, 12, 12), None),          # Sat, break weekend
    (date(2027, 1, 11), time(10, 0)),    # Mon, last day of break
    (date(2027, 1, 12), time(10, 0)),    # Tue, first day of spring
    (date(2027, 1, 13), None),           # Wed, spring off day
    (date(2027, 1, 14), time(10, 0)),    # Thu
    (date(2027, 1, 15), time(10, 0)),    # Fri
    (date(2027, 1, 16), None),           # Sat
])
def test_workout_times_by_period(cfg, day, want):
    assert routine.workout_time(cfg, day) == want


def test_stretch_every_day_at_1030pm(cfg):
    for d in range(1, 32):
        assert routine.stretch_time(cfg, date(2026, 12, d)) == time(22, 30)


def test_items_for_a_day_in_time_order(cfg):
    items = routine.items_for(cfg, date(2026, 12, 1))
    assert [(i["label"], i["min"], i["start"].strftime("%H:%M")) for i in items] == [
        ("WORKOUT", 20, "14:30"), ("STRETCH", 15, "22:30")]
    assert [i["label"] for i in routine.items_for(cfg, date(2026, 12, 5))] == ["STRETCH"]


def test_bad_config_is_refused(cfg):
    bad = json.loads(json.dumps(cfg))
    bad["periods"][0]["workout"]["mon"] = "10am"
    with pytest.raises(ValueError, match="10am"):
        routine.validate(bad)
    bad = json.loads(json.dumps(cfg))
    bad["periods"][0]["workout"]["monday"] = "10:00"
    with pytest.raises(ValueError, match="monday"):
        routine.validate(bad)


# ----------------------------------------------------------------- lineup.json

RUNS = [
    {"start_local": "2026-11-24T11:32:36", "start_utc": "2026-11-24T17:32:36Z", "distance_m": 2951.9},
    {"start_local": "2026-11-20T11:31:17", "start_utc": "2026-11-20T17:31:17Z", "distance_m": 4854.9},
]


def test_today_and_tomorrow_with_hand_checked_times(cfg):
    now = datetime(2026, 11, 30, 18, 0, tzinfo=UTC)                 # Mon Nov 30, 1 PM in New York
    out = lineup.build(cfg, [], RUNS, now)
    assert out["updated"] == utc(2026, 11, 30, 18, 0)
    assert out["items"] == [
        {"at": utc(2026, 11, 30, 15, 0), "min": 20, "label": "WORKOUT"},   # 10:00 EST = 15:00 UTC
        {"at": utc(2026, 12, 1, 3, 30), "min": 15, "label": "STRETCH"},    # 22:30 EST
        {"at": utc(2026, 12, 1, 19, 30), "min": 20, "label": "WORKOUT"},   # Tue 14:30 EST
        {"at": utc(2026, 12, 2, 3, 30), "min": 15, "label": "STRETCH"},
    ]
    assert out["lastRun"] == {"m": 2952, "at": utc(2026, 11, 24, 17, 32, 36)}


def test_today_is_the_new_york_date_not_utc(cfg):
    now = datetime(2026, 12, 1, 3, 0, tzinfo=UTC)                   # still Mon Nov 30, 10 PM in New York
    days = {datetime.fromtimestamp(i["at"], UTC).date() for i in lineup.build(cfg, [], [], now)["items"]}
    assert min(days) == date(2026, 11, 30) and max(days) == date(2026, 12, 2)  # Tue's 22:30 stretch is Wed in UTC


def test_planned_run_is_an_all_day_item_at_local_midnight(cfg):
    plan = [{"date": "2026-12-01", "distance_mi": 5.04}, {"date": "2026-12-05", "distance_mi": 8.0}]
    out = lineup.build(cfg, plan, RUNS, datetime(2026, 11, 30, 18, 0, tzinfo=UTC))
    runs = [i for i in out["items"] if i["label"] == "RUN"]
    assert runs == [{"at": utc(2026, 12, 1, 5, 0), "min": 1440, "label": "RUN", "mi": 5.0, "allDay": True}]
    assert out["items"][2] == runs[0]                                  # sorted: Tue midnight before Tue's workout


def test_planned_run_disappears_once_a_run_is_logged_that_day(cfg):
    plan = [{"date": "2026-11-30", "distance_mi": 3.0}, {"date": "2026-12-01", "distance_mi": 4.0}]
    logged = RUNS + [{"start_local": "2026-11-30T07:05:00", "start_utc": "2026-11-30T12:05:00Z", "distance_m": 1609.3}]
    out = lineup.build(cfg, plan, logged, datetime(2026, 11, 30, 18, 0, tzinfo=UTC))
    assert [i["mi"] for i in out["items"] if i["label"] == "RUN"] == [4.0]   # today's done, tomorrow's still shows
    assert out["lastRun"] == {"m": 1609, "at": utc(2026, 11, 30, 12, 5)}     # newest run, whatever the list order


def test_no_runs_and_no_plan(cfg):
    out = lineup.build(cfg, [], [], datetime(2026, 12, 5, 15, 0, tzinfo=UTC))   # Sat + Sun: stretch only
    assert [i["label"] for i in out["items"]] == ["STRETCH", "STRETCH"]
    assert out["lastRun"] is None


def test_daylight_saving_switch(cfg):
    out = lineup.build(cfg, [{"date": "2027-03-15", "distance_mi": 3.0}], [],
                       datetime(2027, 3, 14, 16, 0, tzinfo=UTC))         # Sun Mar 14 2027, clocks went forward
    assert out["items"][1:3] == [{"at": utc(2027, 3, 15, 4, 0), "min": 1440, "label": "RUN", "mi": 3.0, "allDay": True},
                                 {"at": utc(2027, 3, 15, 14, 0), "min": 20, "label": "WORKOUT"}]   # 10:00 EDT


def test_capped_at_eight_items(cfg, monkeypatch):
    many = lambda c, d: [{"label": "WORKOUT", "min": 20, "start": datetime.combine(d, time(h), tzinfo=UTC)}
                         for h in range(6, 12)]
    monkeypatch.setattr(routine, "items_for", many)
    items = lineup.build(cfg, [], [], datetime(2026, 11, 30, 18, 0, tzinfo=UTC))["items"]
    assert len(items) == lineup.MAX_ITEMS
    assert [i["at"] for i in items] == sorted(i["at"] for i in items)


def test_only_names_times_and_distances(cfg):
    out = lineup.build(cfg, [{"date": "2026-12-01", "distance_mi": 5}], RUNS, datetime(2026, 11, 30, 18, 0, tzinfo=UTC))
    assert set(out) == {"updated", "items", "lastRun"}
    assert set(out["lastRun"]) == {"m", "at"}
    for i in out["items"]:
        assert set(i) <= {"at", "min", "label", "mi", "allDay"}
