#!/usr/bin/env python3
"""Turn logged stop arrivals into stop-times.json: how long trips take to reach each stop.

For every "arrive" row, find the trip it belongs to: the same bus's last
"depart" from its route's first stop, within 90 minutes. That departure is
matched to the timetable (schedules/) when one is within 5 minutes early to
15 minutes late, since Bussin plans from the scheduled time; otherwise the
real departure stands in. Minutes from departure to arrival are grouped by
route, stop, and time of day (morning before 11, midday to 4, evening after),
and the median is kept with how many trips it's based on. Bussin only trusts
a stop with 10 or more.

Uses the last 28 days, so a changed timetable or detour washes out in a month.

    python3 aggregate.py            # writes stop-times.json
"""
import collections
import datetime
import json
import pathlib
import statistics
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
WINDOW_DAYS = 28
TRIP_MAX = datetime.timedelta(minutes=90)
EARLY, LATE = datetime.timedelta(minutes=5), datetime.timedelta(minutes=15)


def period(departure):
    hour = departure.astimezone(NY).hour
    return "morning" if hour < 11 else "midday" if hour < 16 else "evening"


def load_rows(root, since):
    rows = []
    for path in sorted((root / "arrivals").glob("*.jsonl")):
        if path.stem < since.isoformat():
            continue
        for line in path.read_text().splitlines():
            if line.strip():
                row = json.loads(line)
                row["at"] = datetime.datetime.fromisoformat(row["ts"])
                rows.append(row)
    return sorted(rows, key=lambda r: r["at"])


def load_schedules(root, since):
    """routeId -> sorted scheduled departures, across all days."""
    out = collections.defaultdict(list)
    for path in sorted((root / "schedules").glob("*.json")):
        if path.stem < since.isoformat():
            continue
        for rid, info in json.loads(path.read_text()).items():
            out[rid] += [datetime.datetime.fromisoformat(t) for t in info.get("departures", [])]
    return {rid: sorted(set(ts)) for rid, ts in out.items()}


def scheduled(actual, departures):
    """The timetable departure this real one was running, if any."""
    best = None
    for d in departures:
        if d - EARLY <= actual <= d + LATE and (best is None or abs(actual - d) < abs(actual - best)):
            best = d
    return best or actual


def stop_times(rows, schedules):
    samples = collections.defaultdict(list)    # (route, stop, period) -> minutes
    last_departure = {}                        # (bus, route) -> (departure time, first stop)
    for r in rows:
        key = (r["bus"], r["routeId"])
        if r["event"] == "depart":
            last_departure[key] = (scheduled(r["at"], schedules.get(r["routeId"], [])), r["stopId"])
            continue
        dep = last_departure.get(key)
        if not dep or r["stopId"] == dep[1]:
            continue                           # no trip known, or back at the first stop
        minutes = (r["at"] - dep[0]).total_seconds() / 60
        if r["at"] - dep[0] > TRIP_MAX or minutes < 0:
            continue
        samples[(r["routeId"], r["stopId"], period(dep[0]))].append(minutes)

    routes = collections.defaultdict(lambda: collections.defaultdict(dict))
    for (rid, sid, per), values in sorted(samples.items()):
        routes[rid][sid][per] = {"minutes": round(statistics.median(values), 1), "count": len(values)}
    return routes


def main(root=pathlib.Path("."), today=None):
    today = today or datetime.datetime.now(NY).date()
    since = today - datetime.timedelta(days=WINDOW_DAYS)
    rows = load_rows(root, since)
    routes = stop_times(rows, load_schedules(root, since))
    out = {"generated": today.isoformat(), "routes": routes}
    (root / "stop-times.json").write_text(json.dumps(out, indent=1, sort_keys=True) + "\n")
    stops = sum(len(s) for s in routes.values())
    print(f"{len(rows)} rows -> {stops} route stops in stop-times.json")


if __name__ == "__main__":
    main()
