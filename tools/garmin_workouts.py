"""Run Lab's stretch + workout routines -> Garmin Connect workouts, scheduled on the Garmin calendar.

The routines are read straight from the Stretches/Workouts page data (web/js/lib/*-data.js, via
tools/dump_routines.mjs), so editing a routine in Run Lab and re-running `sync` updates the watch.

    python -m tools.garmin_workouts dry-run [--only KEY] [--stretch-sport mobility|yoga|strength]
    python -m tools.garmin_workouts login        # Jack only, in Terminal, once (password is never stored)
    python -m tools.garmin_workouts devices      # which watch(es) the account has
    python -m tools.garmin_workouts sync [--only KEY] [--stretch-sport ...]
    python -m tools.garmin_workouts schedule --days 14 [--circuit KEY] [--dry-run]   # days from config/daily_routine.json
    python -m tools.garmin_workouts schedule --days 14 --circuit-days mon,wed,fri       # override the workout days
    python -m tools.garmin_workouts unschedule [--from YYYY-MM-DD]
    python -m tools.garmin_workouts status

Keys: stretch, circuit, fedoseev, athletic, emom, runner.
Safe to re-run: each workout is found again by its id (data/garmin/state.json) or its exact name, then
updated in place (same id, so calendar entries stay valid), or skipped if nothing changed. Never a duplicate.
Uses the unofficial `garminconnect` library, imported only by the commands that talk to Garmin;
`dry-run` needs nothing installed. Tokens live in data/garmin/ (gitignored). Claude never runs `login`.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

from analysis import routine

ROOT = Path(__file__).resolve().parent.parent
GARMIN_DIR = ROOT / "data" / "garmin"
STATE_FILE = GARMIN_DIR / "state.json"
PREFIX = "Run Lab: "
NOTE_MAX = 200           # characters of form cue kept in each step's note
MAX_SCHEDULE_DAYS = 120  # guard against flooding the calendar by typo

# Garmin ids (match garminconnect.workout: SportType / StepType / ConditionType).
SPORTS = {"mobility": (11, "mobility"), "yoga": (7, "yoga"),
          "strength": (5, "strength_training"), "cardio": (6, "cardio_training")}
STEP_INTERVAL = {"stepTypeId": 3, "stepTypeKey": "interval", "displayOrder": 3}
STEP_REST = {"stepTypeId": 5, "stepTypeKey": "rest", "displayOrder": 5}
STEP_REPEAT = {"stepTypeId": 6, "stepTypeKey": "repeat", "displayOrder": 6}
COND_TIME = {"conditionTypeId": 2, "conditionTypeKey": "time", "displayOrder": 2, "displayable": True}
COND_REPS = {"conditionTypeId": 10, "conditionTypeKey": "reps", "displayOrder": 10, "displayable": True}
COND_ITER = {"conditionTypeId": 7, "conditionTypeKey": "iterations", "displayOrder": 7, "displayable": False}
NO_TARGET = {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target", "displayOrder": 1}

# Garmin exercise-catalog ids (category, exerciseName), checked against garminconnect.exercises.
# None = no matching exercise; the watch shows the step note instead.
STRETCH_EXERCISES = {
    "hops": ("WARM_UP", "WARM_UP"), "swings": ("WARM_UP", "THORACIC_ROTATION"),
    "catcow": ("WARM_UP", "STRETCH_CAT_COW"), "kneechest": ("WARM_UP", "STRETCH_LYING_KNEE_TO_CHEST"),
    "figure4": ("WARM_UP", "STRETCH_LYING_PIRIFORMIS"), "hamstring": ("WARM_UP", "STRETCH_HAMSTRING"),
    "deadbug": ("HIP_STABILITY", "DEAD_BUG"), "hipflexor": ("WARM_UP", "STRETCH_LUNGING_HIP_FLEXOR"),
    "itband": ("WARM_UP", "STRETCH_STANDING_IT_BAND"), "calf": ("WARM_UP", "STRETCH_CALF"),
    "soleus": ("WARM_UP", "STRETCH_CALF"), "toes": None, "ankle": ("WARM_UP", "ANKLE_CIRCLES"),
}
# Matched against the move name, first hit wins.
STRENGTH_EXERCISES = [
    ("pull-up", ("PULL_UP", "PULL_UP")), ("push-up", ("PUSH_UP", "PUSH_UP")),
    ("leg raise", ("LEG_RAISE", "HANGING_LEG_RAISE")), ("squat", ("SQUAT", "AIR_SQUAT")),
    ("lunge", ("LUNGE", "LUNGE")), ("crunch", ("CRUNCH", "CRUNCH")),
    ("calf raise", ("CALF_RAISE", "SINGLE_LEG_STANDING_CALF_RAISE")), ("glute bridge", ("HIP_RAISE", "HIP_RAISE")),
]

WORKOUT_NAMES = {"stretch": "Stretch 15", "circuit": "Daily Circuit"}
CIRCUIT_ROUNDS = 5  # the circuit is a 20-min clock; 5 rounds is the ceiling, stop when time is up
WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


# ----------------------------------------------------------------- reading the routines

def load_routines() -> dict:
    """Run tools/dump_routines.mjs and return {stretch, circuit, routines} exactly as the pages see them."""
    node = shutil.which("node") or "/opt/homebrew/bin/node"
    out = subprocess.run([node, "--no-warnings", str(ROOT / "tools" / "dump_routines.mjs")],
                         capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


# ----------------------------------------------------------------- building Garmin workouts (pure)

def _note(*parts: str) -> str:
    text = " ".join(p.strip() for p in parts if p and p.strip())
    return text if len(text) <= NOTE_MAX else text[: NOTE_MAX - 1].rstrip() + "…"


def _exercise_for(name: str):
    low = name.lower()
    for word, ids in STRENGTH_EXERCISES:
        if word in low:
            return ids
    return None


def _step(order: int, *, cond: dict, value: float, note: str, exercise=None, rest: bool = False) -> dict:
    step = {"type": "ExecutableStepDTO", "stepOrder": order,
            "stepType": dict(STEP_REST if rest else STEP_INTERVAL),
            "endCondition": dict(cond), "endConditionValue": float(value),
            "targetType": dict(NO_TARGET)}
    if note:
        step["description"] = note
    if exercise:
        step["category"], step["exerciseName"] = exercise
    return step


def _workout(name: str, sport: str, steps: list, secs: int, description: str) -> dict:
    sid, skey = SPORTS[sport]
    sport_type = {"sportTypeId": sid, "sportTypeKey": skey, "displayOrder": sid}
    return {"workoutName": PREFIX + name, "description": description, "sportType": sport_type,
            "estimatedDurationInSecs": int(secs),
            "workoutSegments": [{"segmentOrder": 1, "sportType": dict(sport_type), "workoutSteps": steps}]}


def stretch_workout(routine: list, seconds: int, sport: str = "mobility", exercises: bool = True) -> dict:
    """Each move is a timed step; a two-sided move becomes one step per side (right first, as on the page)."""
    steps, order = [], 1
    for move in routine:
        ex = STRETCH_EXERCISES.get(move["id"]) if exercises else None
        cues = move.get("cues", [])
        sides = move.get("sides") or [[None, move["secs"]]]
        for side, secs in sides:
            label = f"{move['name']} ({side})" if side else move["name"]
            steps.append(_step(order, cond=COND_TIME, value=secs, exercise=ex,
                               note=_note(label + ":", *cues[:2])))
            order += 1
    desc = "Run Lab's 15-minute stretch. Mild pull, about 4 out of 10, never sharp pain. Each step's note has the move and cue."
    return _workout(WORKOUT_NAMES["stretch"], sport, steps, seconds, desc)


def circuit_workout(circuit: dict) -> dict:
    """The 20-minute circuit: one round of rep steps inside a repeat. Press lap when each set is done."""
    inner = [_step(i + 2, cond=COND_REPS, value=e["reps"], exercise=_exercise_for(e["name"]),
                   note=_note(f"{e['name']}:", e.get("cue", "")))
             for i, e in enumerate(circuit["exercises"])]
    repeat = {"type": "RepeatGroupDTO", "stepOrder": 1, "stepType": dict(STEP_REPEAT),
              "numberOfIterations": CIRCUIT_ROUNDS, "smartRepeat": False,
              "endCondition": dict(COND_ITER), "endConditionValue": float(CIRCUIT_ROUNDS),
              "workoutSteps": inner}
    desc = _note(f"{circuit['minutes']}-minute circuit. Start a clock and stop when time is up; "
                 f"{CIRCUIT_ROUNDS} rounds is the ceiling. Rest whenever you need to.")
    return _workout(WORKOUT_NAMES["circuit"], "strength", [repeat], circuit["minutes"] * 60, desc)


def guided_workout(routine: dict) -> dict:
    """A guided routine, step for step: reps (lap button), timed (clock) and rest (clock)."""
    steps = []
    for order, st in enumerate(routine["steps"], start=1):
        if st["kind"] == "rest":
            steps.append(_step(order, cond=COND_TIME, value=st["secs"], rest=True, note=st["name"]))
        elif st["kind"] == "timed":
            steps.append(_step(order, cond=COND_TIME, value=st["secs"], exercise=_exercise_for(st["name"]),
                               note=_note(f"{st['name']}: {st.get('target', '')}.", st.get("cue", ""))))
        else:
            steps.append(_step(order, cond=COND_REPS, value=st["reps"], exercise=_exercise_for(st["name"]),
                               note=_note(f"{st['name']}:", st.get("cue", ""))))
    name = routine["name"].replace("×", "x")
    return _workout(name, "strength", steps, routine["seconds"], _note(routine.get("blurb", "")))


def build_all(data: dict, stretch_sport: str = "mobility", stretch_exercises: bool = True) -> dict:
    """{key: workout dict} for every routine, in a stable order."""
    out = {"stretch": stretch_workout(data["stretch"]["routine"], data["stretch"]["seconds"],
                                      stretch_sport, stretch_exercises),
           "circuit": circuit_workout(data["circuit"])}
    for r in data["routines"]:
        out[r["id"]] = guided_workout(r)
    return out


def content_hash(workout: dict) -> str:
    return hashlib.sha256(json.dumps(workout, sort_keys=True).encode()).hexdigest()[:12]


# ----------------------------------------------------------------- scheduling (pure)

def plan_dates(start: dt.date, days: int, circuit_days: set[str] | None = None,
               routine_cfg: dict | None = None) -> list[tuple[str, str]]:
    """[(YYYY-MM-DD, 'stretch'|'circuit')].

    With a routine config (config/daily_routine.json): the stretch on its stretch days, the circuit on that date's
    workout days (they change with the semester). circuit_days (weekday names) overrides the workout days.
    Without one: the stretch every day, the circuit on circuit_days."""
    if not 1 <= days <= MAX_SCHEDULE_DAYS:
        raise ValueError(f"--days must be 1 to {MAX_SCHEDULE_DAYS}")
    out = []
    for i in range(days):
        d = start + dt.timedelta(days=i)
        if circuit_days is not None:
            workout = WEEKDAYS[d.weekday()] in circuit_days
        else:
            workout = routine_cfg is not None and routine.workout_time(routine_cfg, d) is not None
        if workout:                                   # the workout is earlier in the day than the bedtime stretch
            out.append((d.isoformat(), "circuit"))
        if routine_cfg is None or routine.stretch_time(routine_cfg, d) is not None:
            out.append((d.isoformat(), "stretch"))
    return out


def _slot_time(cfg: dict | None, day: str, slot: str) -> str:
    """' at 10:00' from the routine config, for the printed listing ('' if it has no time for that day)."""
    if cfg is None:
        return ""
    d = dt.date.fromisoformat(day)
    t = routine.stretch_time(cfg, d) if slot == "stretch" else routine.workout_time(cfg, d)
    return f" at {t:%H:%M}" if t else ""


def parse_weekdays(text: str | None) -> set[str]:
    if not text:
        return set()
    days = {t.strip().lower()[:3] for t in text.split(",") if t.strip()}
    bad = days - set(WEEKDAYS)
    if bad:
        raise ValueError(f"unknown day(s): {', '.join(sorted(bad))} (use mon,tue,wed,thu,fri,sat,sun)")
    return days


def scheduled_pairs(payload) -> set[tuple[str, int]]:
    """Pull (date, workoutId) pairs out of a Garmin calendar response, whatever its exact shape."""
    found = set()

    def walk(x):
        if isinstance(x, dict):
            wid = x.get("workoutId")
            day = x.get("date") or x.get("calendarDate") or x.get("scheduledDate")
            if wid and isinstance(day, str):
                found.add((day[:10], int(wid)))
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(payload)
    return found


# ----------------------------------------------------------------- state + Garmin client

def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {"workouts": {}, "scheduled": {}}


def save_state(state: dict) -> None:
    GARMIN_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2, sort_keys=True))


def _garmin():
    try:
        from garminconnect import Garmin
    except ImportError:
        sys.exit("garminconnect isn't installed in this Python. See 'Garmin workouts' in CLAUDE.md.")
    if not (GARMIN_DIR / "garmin_tokens.json").exists():
        sys.exit("Not signed in yet. Jack runs: .venv/bin/python -m tools.garmin_workouts login")
    g = Garmin()
    g.login(str(GARMIN_DIR))
    return g


def _my_runlab_workouts(g) -> list[dict]:
    out, start = [], 0
    while True:
        page = g.get_workouts(start, 100, my_workouts_only=True) or []
        out += [w for w in page if str(w.get("workoutName", "")).startswith(PREFIX)]
        if len(page) < 100:
            return out
        start += 100


# ----------------------------------------------------------------- commands

def cmd_dry_run(args) -> None:
    built = build_all(load_routines(), args.stretch_sport)
    keys = [args.only] if args.only else list(built)
    for k in keys:
        w = built[k]
        steps = w["workoutSegments"][0]["workoutSteps"]
        n = sum(len(s.get("workoutSteps", [])) or 1 for s in steps)
        print(f"{k:9} {w['workoutName']:30} {w['sportType']['sportTypeKey']:18} {n:3} steps  "
              f"{w['estimatedDurationInSecs'] // 60:3} min", file=sys.stderr)
    print(json.dumps({k: built[k] for k in keys}, indent=2))
    print("\nDry run: nothing was sent to Garmin.", file=sys.stderr)


def cmd_login(args) -> None:
    import getpass
    try:
        from garminconnect import Garmin
    except ImportError:
        sys.exit("garminconnect isn't installed in this Python. See 'Garmin workouts' in CLAUDE.md.")
    GARMIN_DIR.mkdir(parents=True, exist_ok=True)
    GARMIN_DIR.chmod(0o700)
    email = input("Garmin email: ").strip()
    password = getpass.getpass("Garmin password (typing stays hidden): ")
    g = Garmin(email, password, prompt_mfa=lambda: input("Garmin code (email or app): ").strip())
    g.login(str(GARMIN_DIR))
    print("Signed in. Tokens saved in data/garmin/ (private, gitignored). Your password was not saved.")


def cmd_devices(args) -> None:
    g = _garmin()
    devices = g.get_devices() or []
    if not devices:
        print("No devices on this account.")
    for d in devices:
        name = d.get("productDisplayName") or d.get("displayName") or d.get("deviceTypeName") or "?"
        print(f"- {name}  (device id {d.get('deviceId', '?')}, software {d.get('currentFirmwareVersion', '?')})")


def _upload(g, key: str, workout: dict, existing_id):
    if existing_id:
        g.update_workout(existing_id, workout)
        return existing_id, "updated"
    resp = g.upload_workout(workout)
    return int(resp["workoutId"]), "created"


def cmd_sync(args) -> None:
    built = build_all(load_routines(), args.stretch_sport)
    if args.only:
        built = {args.only: built[args.only]}
    g = _garmin()
    state = load_state()
    remote = _my_runlab_workouts(g)
    by_id = {int(w["workoutId"]): w for w in remote}
    for key, workout in built.items():
        h = content_hash(workout)
        mine = state["workouts"].get(key, {})
        wid = mine.get("id") if mine.get("id") in by_id else None
        if wid is None:
            same_name = sorted(int(w["workoutId"]) for w in remote if w["workoutName"] == workout["workoutName"])
            if len(same_name) > 1:
                print(f"! {workout['workoutName']}: {len(same_name)} copies on Garmin (ids {same_name}). "
                      f"Keeping {same_name[0]}; delete the others in Garmin Connect.")
            wid = same_name[0] if same_name else None
        if wid and mine.get("id") == wid and mine.get("hash") == h:
            print(f"= {workout['workoutName']}: unchanged")
            continue
        try:
            wid, what = _upload(g, key, workout, wid)
        except Exception as e:  # Garmin may reject exercise ids inside a mobility/yoga workout
            if key == "stretch" and args.stretch_sport != "strength":
                print(f"  {workout['workoutName']}: Garmin refused it with exercise ids ({e}); retrying without them.")
                workout = build_all(load_routines(), args.stretch_sport, stretch_exercises=False)["stretch"]
                h = content_hash(workout)
                wid, what = _upload(g, key, workout, wid)
            else:
                raise
        state["workouts"][key] = {"id": wid, "hash": h, "name": workout["workoutName"]}
        save_state(state)
        print(f"+ {workout['workoutName']}: {what} (id {wid})")
    print("Done. Open Garmin Connect > Training > Workouts to check, then send one to your watch.")


def cmd_schedule(args) -> None:
    state = load_state()
    keys = {"stretch": "stretch", "circuit": args.circuit}
    for k in set(keys.values()):
        if k not in state["workouts"]:
            if not args.dry_run:
                sys.exit(f"'{k}' isn't on Garmin yet. Run sync first.")
            state["workouts"][k] = {"id": None, "name": f"{PREFIX}{WORKOUT_NAMES.get(k, k)} (not synced yet)"}
    start = dt.date.fromisoformat(args.start) if args.start else dt.date.today()
    cfg = routine.load(getattr(args, "routine", None) or routine.CONFIG)
    plan = plan_dates(start, args.days, parse_weekdays(args.circuit_days) if args.circuit_days else None, cfg)
    # entries this script added earlier inside the window that the routine no longer wants (e.g. an old Friday circuit)
    wanted = {f"{day}|{keys[slot]}" for day, slot in plan}
    last = (start + dt.timedelta(days=args.days - 1)).isoformat()
    stale = sorted(t for t in state["scheduled"] if start.isoformat() <= t[:10] <= last and t not in wanted)
    remote = set()
    g = None
    if not args.dry_run:
        g = _garmin()
        months = sorted({(int(d[:4]), int(d[5:7])) for d, _ in plan})
        for y, m in months:
            try:
                remote |= scheduled_pairs(g.get_scheduled_workouts(y, m))
            except Exception as e:
                print(f"  (couldn't read the {y}-{m:02d} calendar: {e}; using the local record only)")
    added = skipped = 0
    for day, slot in plan:
        key = keys[slot]
        wid = state["workouts"][key]["id"]
        tag = f"{day}|{key}"
        if tag in state["scheduled"] or (day, wid) in remote:
            skipped += 1
            continue
        if args.dry_run:
            print(f"would add {day} {dt.date.fromisoformat(day):%a} {state['workouts'][key]['name']}"
                  f"{_slot_time(cfg, day, slot)}")
            added += 1
            continue
        resp = g.schedule_workout(wid, day) or {}
        state["scheduled"][tag] = resp.get("workoutScheduleId") or resp.get("id") or True
        save_state(state)
        added += 1
    verb = "Would add" if args.dry_run else "Added"
    print(f"{verb} {added} calendar entries, {skipped} already there.")
    if stale:
        print(f"Not in the routine any more (added earlier, left in place): {', '.join(stale)}. "
              f"To clear them: unschedule --from {stale[0][:10]}, then schedule again.")


def cmd_unschedule(args) -> None:
    state = load_state()
    since = args.from_date or dt.date.today().isoformat()
    todo = {t: sid for t, sid in state["scheduled"].items() if t[:10] >= since}
    if not todo:
        print("Nothing scheduled by this script from that date on.")
        return
    g = _garmin()
    for tag, sid in sorted(todo.items()):
        if isinstance(sid, int) and not isinstance(sid, bool):
            g.unschedule_workout(sid)
        del state["scheduled"][tag]
        save_state(state)
    print(f"Removed {len(todo)} calendar entries this script had added (from {since}).")


def cmd_status(args) -> None:
    state = load_state()
    if not state["workouts"]:
        print("Nothing synced yet.")
    for k, w in sorted(state["workouts"].items()):
        print(f"{k:9} {w['name']:30} id {w['id']}")
    days = sorted({t[:10] for t in state["scheduled"]})
    print(f"Scheduled: {len(state['scheduled'])} entries" + (f", {days[0]} to {days[-1]}" if days else ""))


def main(argv=None) -> None:
    p = argparse.ArgumentParser(prog="python -m tools.garmin_workouts", description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    keys = ["stretch", "circuit", "fedoseev", "athletic", "emom", "runner"]
    for name in ("dry-run", "sync"):
        s = sub.add_parser(name)
        s.add_argument("--only", choices=keys)
        s.add_argument("--stretch-sport", choices=["mobility", "yoga", "strength"], default="mobility")
    sub.add_parser("login")
    sub.add_parser("devices")
    s = sub.add_parser("schedule")
    s.add_argument("--days", type=int, default=14)
    s.add_argument("--circuit-days", help="e.g. mon,wed,fri: overrides the workout days in config/daily_routine.json")
    s.add_argument("--routine", help="routine file (default config/daily_routine.json)")
    s.add_argument("--circuit", choices=[k for k in keys if k != "stretch"], default="circuit",
                   help="which workout goes on circuit days")
    s.add_argument("--start", help="YYYY-MM-DD (default today)")
    s.add_argument("--dry-run", action="store_true")
    s = sub.add_parser("unschedule")
    s.add_argument("--from", dest="from_date", help="YYYY-MM-DD (default today)")
    sub.add_parser("status")
    args = p.parse_args(argv)
    {"dry-run": cmd_dry_run, "login": cmd_login, "devices": cmd_devices, "sync": cmd_sync,
     "schedule": cmd_schedule, "unschedule": cmd_unschedule, "status": cmd_status}[args.cmd](args)


if __name__ == "__main__":
    main()
