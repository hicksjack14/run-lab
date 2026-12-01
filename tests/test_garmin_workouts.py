"""Run Lab routines -> Garmin workouts: conversion, re-run safety and scheduling, with a fake Garmin client."""
import copy
import datetime as dt
import types

import pytest

from tools import garmin_workouts as gw


@pytest.fixture(scope="module")
def data():
    return gw.load_routines()


@pytest.fixture(scope="module")
def built(data):
    return gw.build_all(data)


def steps_of(w):
    return w["workoutSegments"][0]["workoutSteps"]


def flat(w):
    out = []
    for s in steps_of(w):
        out += s.get("workoutSteps") or [s]
    return out


def test_reads_the_page_data(data):
    assert data["stretch"]["seconds"] == 900
    assert len(data["stretch"]["routine"]) == 13
    assert [e["reps"] for e in data["circuit"]["exercises"]] == [10, 20, 25, 50]
    assert {r["id"] for r in data["routines"]} == {"fedoseev", "athletic", "emom", "runner"}


def test_every_workout_built_once_with_prefix(built):
    assert list(built) == ["stretch", "circuit", "fedoseev", "athletic", "emom", "runner"]
    names = [w["workoutName"] for w in built.values()]
    assert len(set(names)) == len(names)
    assert all(n.startswith("Run Lab: ") for n in names)
    assert built["fedoseev"]["workoutName"] == "Run Lab: Fedoseev 3x"  # no × on the watch


def test_stretch_is_timed_one_step_per_side(data, built):
    w = built["stretch"]
    assert w["sportType"]["sportTypeKey"] == "mobility"
    steps = steps_of(w)
    expected = sum(len(m["sides"]) if m.get("sides") else 1 for m in data["stretch"]["routine"])
    assert len(steps) == expected == 22
    assert all(s["endCondition"]["conditionTypeKey"] == "time" for s in steps)
    assert sum(s["endConditionValue"] for s in steps) == 900 == w["estimatedDurationInSecs"]
    calf = [s for s in steps if s["description"].startswith("Calf stretch, straight knee")]
    assert [s["endConditionValue"] for s in calf] == [60, 30]  # right side first and longer
    assert calf[0]["description"].startswith("Calf stretch, straight knee (Right):")
    assert calf[0]["category"] == "WARM_UP" and calf[0]["exerciseName"] == "STRETCH_CALF"
    toe = next(s for s in steps if s["description"].startswith("Toe and ball-of-foot"))
    assert "category" not in toe  # no catalog match: the note carries the name


def test_stretch_sport_and_plain_options(data):
    w = gw.build_all(data, stretch_sport="yoga", stretch_exercises=False)["stretch"]
    assert w["sportType"]["sportTypeId"] == 7
    assert not any("category" in s for s in steps_of(w))


def test_circuit_is_a_repeat_of_rep_steps(built):
    w = built["circuit"]
    assert w["sportType"]["sportTypeKey"] == "strength_training"
    (rep,) = steps_of(w)
    assert rep["type"] == "RepeatGroupDTO" and rep["numberOfIterations"] == gw.CIRCUIT_ROUNDS
    assert [s["endConditionValue"] for s in rep["workoutSteps"]] == [10, 20, 25, 50]
    assert all(s["endCondition"]["conditionTypeKey"] == "reps" for s in rep["workoutSteps"])
    assert [s["exerciseName"] for s in rep["workoutSteps"]] == ["PULL_UP", "PUSH_UP", "CRUNCH", "AIR_SQUAT"]
    assert w["estimatedDurationInSecs"] == 1200


def test_guided_routines_match_step_for_step(data, built):
    for r in data["routines"]:
        steps = steps_of(built[r["id"]])
        assert len(steps) == len(r["steps"])
        for st, g in zip(r["steps"], steps):
            if st["kind"] == "reps":
                assert g["endCondition"]["conditionTypeKey"] == "reps" and g["endConditionValue"] == st["reps"]
            else:
                assert g["endCondition"]["conditionTypeKey"] == "time" and g["endConditionValue"] == st["secs"]
            assert (g["stepType"]["stepTypeKey"] == "rest") == (st["kind"] == "rest")
        assert built[r["id"]]["estimatedDurationInSecs"] == r["seconds"]
    emom = steps_of(built["emom"])
    assert emom[0]["description"].startswith("Pull-ups: 6 pull-ups.")
    fin = steps_of(built["fedoseev"])[-1]
    assert fin["endConditionValue"] == 100 and fin["exerciseName"] == "AIR_SQUAT"


def test_step_orders_unique_and_notes_short(built):
    for w in built.values():
        orders = [s["stepOrder"] for s in steps_of(w)]
        orders += [s["stepOrder"] for s in flat(w) if s not in steps_of(w)]
        assert len(orders) == len(set(orders))
        assert all(len(s.get("description", "")) <= gw.NOTE_MAX for s in flat(w))


def test_hash_changes_only_when_content_changes(built):
    w = copy.deepcopy(built["circuit"])
    h = gw.content_hash(w)
    assert gw.content_hash(copy.deepcopy(w)) == h
    w["workoutSegments"][0]["workoutSteps"][0]["workoutSteps"][0]["endConditionValue"] = 12.0
    assert gw.content_hash(w) != h


def test_plan_dates():
    plan = gw.plan_dates(dt.date(2026, 11, 30), 7, {"mon", "wed", "fri"})  # Nov 30 2026 is a Monday
    assert [p for p in plan if p[1] == "circuit"] == [("2026-11-30", "circuit"), ("2026-12-02", "circuit"),
                                                       ("2026-12-04", "circuit")]
    assert sum(1 for p in plan if p[1] == "stretch") == 7
    with pytest.raises(ValueError):
        gw.plan_dates(dt.date(2026, 11, 30), 0, set())
    with pytest.raises(ValueError):
        gw.plan_dates(dt.date(2026, 11, 30), gw.MAX_SCHEDULE_DAYS + 1, set())
    assert gw.parse_weekdays("Mon, Wednesday,fri") == {"mon", "wed", "fri"}
    with pytest.raises(ValueError):
        gw.parse_weekdays("mon,funday")


def test_plan_dates_from_the_routine():
    from analysis import routine
    cfg = routine.load()
    plan = gw.plan_dates(dt.date(2026, 11, 30), 14, routine_cfg=cfg)
    assert [d for d, slot in plan if slot == "circuit"] == [
        "2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03",     # fall: Mon-Thu, no Fri/weekend
        "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10",
        "2026-12-11"]                                               # Fri Dec 11 = winter break (weekdays)
    assert sum(1 for _, slot in plan if slot == "stretch") == 14
    spring = gw.plan_dates(dt.date(2027, 1, 11), 7, routine_cfg=cfg)
    assert [d for d, slot in spring if slot == "circuit"] == ["2027-01-11", "2027-01-12", "2027-01-14", "2027-01-15"]
    override = gw.plan_dates(dt.date(2026, 11, 30), 7, {"sat"}, cfg)  # --circuit-days still wins
    assert [d for d, slot in override if slot == "circuit"] == ["2026-12-05"]
    with pytest.raises(ValueError):
        gw.plan_dates(dt.date(2026, 11, 30), gw.MAX_SCHEDULE_DAYS + 1, routine_cfg=cfg)


def schedule_args(**kw):
    return types.SimpleNamespace(**({"days": 7, "circuit_days": None, "circuit": "circuit",
                                     "start": "2026-11-30", "dry_run": False} | kw))


def test_schedule_uses_the_routine_and_flags_old_entries(fake, capsys):
    gw.cmd_sync(sync_args())
    st = gw.load_state()
    st["scheduled"] = {"2026-12-04|circuit": 7}   # left from the old mon,wed,fri schedule
    gw.save_state(st)
    gw.cmd_schedule(schedule_args())
    circuit_id = gw.load_state()["workouts"]["circuit"]["id"]
    days = [c[2] for c in fake.calls if c[0] == "schedule" and c[1] == circuit_id]
    assert days == ["2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03"]
    assert sum(1 for c in fake.calls if c[0] == "schedule") == 4 + 7
    out = capsys.readouterr().out
    assert "Not in the routine any more" in out and "2026-12-04|circuit" in out
    assert not [c for c in fake.calls if c[0] == "unschedule"]   # it only reports; unschedule stays a separate step


def test_schedule_dry_run_lists_days_and_times(fake, capsys):
    gw.cmd_schedule(schedule_args(dry_run=True, days=3))
    out = capsys.readouterr().out
    assert "would add 2026-12-01 Tue Run Lab: Daily Circuit (not synced yet) at 14:30" in out
    assert "would add 2026-12-01 Tue Run Lab: Stretch 15 (not synced yet) at 22:30" in out
    assert "Would add 6 calendar entries" in out   # Mon-Wed: workout + stretch each
    assert fake.calls == [] and not gw.STATE_FILE.exists()


def test_scheduled_pairs_reads_any_shape():
    payload = {"calendarItems": [{"itemType": "workout", "workoutId": 42, "date": "2026-12-01"},
                                 {"itemType": "activity", "date": "2026-12-01"}],
               "nested": [{"workoutId": "7", "calendarDate": "2026-12-02T00:00:00"}]}
    assert gw.scheduled_pairs(payload) == {("2026-12-01", 42), ("2026-12-02", 7)}


# ----------------------------------------------------------------- fake Garmin: proves re-runs never duplicate

class FakeGarmin:
    def __init__(self):
        self.workouts, self.next_id, self.calls, self.calendar = {}, 100, [], []

    def get_workouts(self, start, limit, my_workouts_only=None):
        items = [{"workoutId": i, "workoutName": w["workoutName"]} for i, w in sorted(self.workouts.items())]
        return items[start:start + limit]

    def upload_workout(self, w):
        self.calls.append(("upload", w["workoutName"]))
        self.next_id += 1
        self.workouts[self.next_id] = w
        return {"workoutId": self.next_id}

    def update_workout(self, wid, w):
        self.calls.append(("update", wid))
        self.workouts[wid] = w

    def get_scheduled_workouts(self, y, m):
        return {"calendarItems": [{"workoutId": wid, "date": d} for d, wid in self.calendar]}

    def schedule_workout(self, wid, day):
        self.calls.append(("schedule", wid, day))
        self.calendar.append((day, wid))
        return {"workoutScheduleId": len(self.calendar)}

    def unschedule_workout(self, sid):
        self.calls.append(("unschedule", sid))


@pytest.fixture
def fake(tmp_path, monkeypatch, data):
    g = FakeGarmin()
    monkeypatch.setattr(gw, "GARMIN_DIR", tmp_path)
    monkeypatch.setattr(gw, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(gw, "_garmin", lambda: g)
    monkeypatch.setattr(gw, "load_routines", lambda: copy.deepcopy(data))
    return g


def sync_args(**kw):
    return types.SimpleNamespace(**({"only": None, "stretch_sport": "mobility"} | kw))


def test_sync_twice_creates_once(fake, capsys):
    gw.cmd_sync(sync_args())
    assert [c[0] for c in fake.calls] == ["upload"] * 6
    fake.calls.clear()
    gw.cmd_sync(sync_args())
    assert fake.calls == []
    assert capsys.readouterr().out.count("unchanged") == 6


def test_edit_updates_in_place(fake, monkeypatch, data):
    gw.cmd_sync(sync_args())
    first_id = gw.load_state()["workouts"]["circuit"]["id"]
    edited = copy.deepcopy(data)
    edited["circuit"]["exercises"][0]["reps"] = 12
    monkeypatch.setattr(gw, "load_routines", lambda: copy.deepcopy(edited))
    fake.calls.clear()
    gw.cmd_sync(sync_args())
    assert fake.calls == [("update", first_id)]
    assert len(fake.workouts) == 6


def test_lost_state_finds_workouts_by_name(fake):
    gw.cmd_sync(sync_args())
    gw.STATE_FILE.unlink()
    fake.calls.clear()
    gw.cmd_sync(sync_args())
    assert all(c[0] == "update" for c in fake.calls) and len(fake.workouts) == 6


def test_stretch_falls_back_without_exercise_ids(fake, monkeypatch):
    real = fake.upload_workout

    def picky(w):
        if w["sportType"]["sportTypeKey"] == "mobility" and any("category" in s for s in steps_of(w)):
            raise RuntimeError("400 Bad Request")
        return real(w)
    monkeypatch.setattr(fake, "upload_workout", picky)
    gw.cmd_sync(sync_args(only="stretch"))
    (w,) = fake.workouts.values()
    assert not any("category" in s for s in steps_of(w))


def test_schedule_twice_adds_once(fake):
    gw.cmd_sync(sync_args())
    args = types.SimpleNamespace(days=7, circuit_days="mon,wed,fri", circuit="runner",
                                 start="2026-11-30", dry_run=False)
    gw.cmd_schedule(args)
    first = [c for c in fake.calls if c[0] == "schedule"]
    assert len(first) == 10
    runner_id = gw.load_state()["workouts"]["runner"]["id"]
    assert sum(1 for c in first if c[1] == runner_id) == 3
    fake.calls.clear()
    gw.cmd_schedule(args)
    assert fake.calls == []
    st = gw.load_state()  # local record lost...
    st["scheduled"] = {}
    gw.save_state(st)
    gw.cmd_schedule(args)  # Garmin's calendar still says they're there
    assert not [c for c in fake.calls if c[0] == "schedule"]


def test_dry_run_sends_and_saves_nothing(fake, capsys):
    gw.cmd_dry_run(sync_args())
    assert fake.calls == [] and not gw.STATE_FILE.exists()
    assert '"workoutName": "Run Lab: Stretch 15"' in capsys.readouterr().out


# ----------------------------------------------------------------- against the real library, once it's installed

def test_exercise_ids_are_in_garmins_catalog():
    ex = pytest.importorskip("garminconnect.exercises")
    pairs = {(c, e) for _, c, e in ex._RAW}
    ours = [v for v in gw.STRETCH_EXERCISES.values() if v] + [v for _, v in gw.STRENGTH_EXERCISES]
    assert [p for p in ours if p not in pairs] == []


def test_payloads_fit_the_librarys_workout_model(built):
    wm = pytest.importorskip("garminconnect.workout")
    for w in built.values():
        model = wm.BaseWorkout(**w)
        assert model.to_dict()["workoutName"] == w["workoutName"]
