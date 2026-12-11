#!/usr/bin/env python3
"""Watch NYU's shuttles for a few hours and log what they do.

One run polls Passio GO's public feed every 30 seconds for up to `--minutes`
(GitHub stops a job at 6 hours), and writes three kinds of rows:

- arrivals/YYYY-MM-DD.jsonl (New York date): one row each time a bus passes
  one of its stops ("arrive"), plus one when it pulls away from its route's
  first stop ("depart"), with the riders aboard at that moment. This is what
  teaches Bussin how long trips really take to reach each stop (aggregate.py).
- data/YYYY-MM-DD.jsonl (UTC date): a snapshot of every bus every 15 minutes,
  the same rows this repo has always logged (riders, capacity, position).
- schedules/YYYY-MM-DD.json (New York date): that day's departure times from
  each route's first stop, as Passio publishes them, so arrivals can be
  matched to trips.

Timestamps are UTC. It commits and pushes every hour, so a cancelled run loses
at most an hour. Nothing personal is in the feed.

    python3 collect.py --minutes 2 --no-push   # try it locally
"""
import argparse
import datetime
import json
import math
import pathlib
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

BASE = "https://passio3.com/www/mapGetData.php?"
SYSTEM = json.dumps({"s0": "1007", "sA": 1})
LETTERED = {"74768", "74769", "74770", "74771", "74772", "74773", "74774"}
NY = ZoneInfo("America/New_York")

POLL_SECONDS = 30
QUIET_POLL_SECONDS = 120     # overnight, when no bus is out
SNAPSHOT_EVERY = 15 * 60
COMMIT_EVERY = 60 * 60
AT_STOP_METERS = 40          # a bus's path passing this close to a stop counts as reaching it
LEFT_START_METERS = 60       # and this far from its first stop, it has left
LOOK_AHEAD = 3               # a bus's next stop is one of the next few in route order


def post(query):
    body = urllib.parse.urlencode({"json": SYSTEM}).encode()
    req = urllib.request.Request(BASE + query, data=body,
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    return json.load(urllib.request.urlopen(req, timeout=30))


def get(query):
    return json.load(urllib.request.urlopen(BASE + query, timeout=30))


def meters(a, b):
    """Flat-earth distance between (lat, lng) points, plenty for a few blocks."""
    dx = (a[1] - b[1]) * 111_320 * math.cos(math.radians(a[0]))
    dy = (a[0] - b[0]) * 111_132
    return math.hypot(dx, dy)


def closest_on_segment(p, a, b):
    """How close the straight path from a to b comes to p, and how far along it (0 to 1)."""
    lat0 = math.radians(p[0])
    ax, ay = (a[1] - p[1]) * 111_320 * math.cos(lat0), (a[0] - p[0]) * 111_132
    bx, by = (b[1] - p[1]) * 111_320 * math.cos(lat0), (b[0] - p[0]) * 111_132
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    t = 0.0 if length2 == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / length2))
    return math.hypot(ax + t * dx, ay + t * dy), t


def routes_from(raw):
    """Each lettered route's stops in order: [(stopId, name, lat, lng)], from getStops=2."""
    stops = {}
    for s in (raw.get("stops") or {}).values():
        stops[str(s["id"])] = (s.get("name", ""), float(s["latitude"]), float(s["longitude"]))
    routes = {}
    for rid, entry in (raw.get("routes") or {}).items():
        if rid not in LETTERED or not isinstance(entry, list):
            continue
        ids = [str(x[1]) for x in entry[2:] if isinstance(x, list) and len(x) > 1]
        if len(ids) > 1 and ids[0] == ids[-1]:
            ids = ids[:-1]                     # a loop lists its first stop again at the end
        ordered = [(sid, *stops[sid]) for sid in ids if sid in stops]
        if ordered:
            routes[rid] = {"name": entry[0], "stops": ordered}
    return routes


def parse_schedule(raw, route_id, stop_id, day):
    """Departure times ("6:30 PM") from Passio's schedule=4 answer, as ISO times in New York."""
    rs = raw.get("routes")
    rs = list(rs.values()) if isinstance(rs, dict) else (rs or [])
    rs = [r for r in rs if isinstance(r, dict)]
    route = next((r for r in rs if str(r.get("routeId")) == route_id), rs[0] if rs else None)
    if not route:
        return []
    rstops = [s for s in (route.get("routeStops") or []) if isinstance(s, dict)]
    stop = next((s for s in rstops if str(s.get("stopId")) == stop_id), rstops[0] if rstops else None)
    points = (stop or {}).get("timepoints") or {}
    texts = (points.get("past") or []) + (points.get("next") or [])
    midnight = datetime.datetime.combine(day, datetime.time(), NY)
    out, extra = [], 0
    for text in texts:
        try:
            clock = datetime.datetime.strptime(text.strip(), "%I:%M %p")
        except ValueError:
            continue
        when = midnight + datetime.timedelta(days=extra, hours=clock.hour, minutes=clock.minute)
        if out and when < out[-1]:             # after midnight
            extra += 1
            when += datetime.timedelta(days=1)
        out.append(when)
    return [t.isoformat() for t in out]


def save_schedules(routes, day):
    path = pathlib.Path("schedules") / f"{day:%Y-%m-%d}.json"
    if path.exists():
        return
    when = urllib.parse.quote(f"{day:%Y-%m-%d} 12:00")
    result = {}
    for rid, r in routes.items():
        first = r["stops"][0][0]
        try:
            raw = get(f"schedule=4&routeId={rid}&stopId={first}&timelineIsActive=1&timelineDatetime={when}")
            result[rid] = {"stopId": first, "departures": parse_schedule(raw, rid, first, day)}
        except Exception as e:                 # a missing timetable just means unmatched trips
            print(f"schedule {rid}: {e}", file=sys.stderr)
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(result, indent=1) + "\n")


def append(folder, day, rows):
    if not rows:
        return
    path = pathlib.Path(folder) / f"{day:%Y-%m-%d}.jsonl"
    path.parent.mkdir(exist_ok=True)
    with path.open("a") as f:
        for row in rows:
            f.write(json.dumps(row) + "\n")


class Watcher:
    """Turns successive bus positions into stop arrivals and first-stop departures.

    Between two polls a bus drives a short way; if that path passes within 40 m
    of a stop, the bus reached it, at the point along the path where it was
    closest. Only the next few stops in route order count, so on a street the
    route runs both ways, the stop on the wrong side isn't logged.
    """

    def __init__(self, routes):
        self.routes = routes
        self.last = {}        # bus -> (time, (lat, lng), routeId)
        self.next_index = {}  # bus -> index of the stop it should reach next, once known
        self.at_start = {}    # bus -> whether it was at its route's first stop last poll

    def update(self, now, bus, route_id, pos, riders):
        events = []
        route = self.routes.get(route_id)
        prev = self.last.get(bus)
        self.last[bus] = (now, pos, route_id)
        if not route:
            return events
        stops = route["stops"]
        start = (stops[0][2], stops[0][3])
        if not prev or prev[2] != route_id or (now - prev[0]).total_seconds() > 5 * 60:
            self.next_index.pop(bus, None)     # new bus, new route, or a long gap: start fresh
            self.at_start[bus] = meters(pos, start) < LEFT_START_METERS
            return events

        then, before = prev[0], prev[1]
        n = len(stops)
        known = self.next_index.get(bus)
        candidates = range(n) if known is None else [(known + k) % n for k in range(min(LOOK_AHEAD, n))]
        moved = meters(before, pos) > 15
        passed = []
        for i in candidates:
            d, t = closest_on_segment((stops[i][2], stops[i][3]), before, pos)
            if d <= AT_STOP_METERS:
                passed.append((t, i))
        for t, i in sorted(passed):
            if not moved and (i == 0 or known is None):
                continue                       # parked, not arriving
            if i == 0 and self.at_start.get(bus):
                continue                       # pulling away from the first stop: that's the "depart"
            at = then + (now - then) * t
            events.append(self.row("arrive", at, bus, route_id, stops[i], riders))
            self.next_index[bus] = (i + 1) % n

        near_start = meters(pos, start) < LEFT_START_METERS
        if self.at_start.get(bus) and not near_start:
            events.append(self.row("depart", then + (now - then) / 2, bus, route_id, stops[0], riders))
            self.next_index[bus] = 1 % n
        self.at_start[bus] = near_start
        return events

    def row(self, event, at, bus, route_id, stop, riders):
        return {"ts": at.isoformat(timespec="seconds"), "event": event, "routeId": route_id,
                "route": self.routes[route_id]["name"], "bus": bus, "stopId": stop[0],
                "stop": stop[1], "riders": riders}


def buses_now():
    raw = post("getBuses=2")
    groups = raw.get("buses") or {}
    if not isinstance(groups, dict):           # PHP emits [] when empty
        return []
    return [b for g in groups.values() for b in g if b.get("routeId") in LETTERED]


def snapshot_rows(now, buses):
    return [{
        "ts": now.isoformat(timespec="seconds"),
        "routeId": b.get("routeId"), "route": b.get("route"), "bus": b.get("bus"),
        "riders": b.get("paxLoad"), "capacity": b.get("totalCap"),
        "lat": b.get("latitude"), "lng": b.get("longitude"),
        "outOfService": b.get("outOfService"), "outdated": b.get("outdated"),
    } for b in buses]


def commit(push):
    subprocess.run(["git", "add", "data", "arrivals", "schedules"], check=False)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    done = subprocess.run(["git", "commit", "-q", "-m", f"collect {stamp}"], check=False)
    if done.returncode == 0 and push:
        subprocess.run(["git", "pull", "-q", "--rebase"], check=False)
        subprocess.run(["git", "push", "-q"], check=False)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=345)
    ap.add_argument("--no-push", action="store_true")
    args = ap.parse_args()

    end = time.monotonic() + args.minutes * 60
    routes = routes_from(post("getStops=2"))
    watcher = Watcher(routes)
    last_snapshot = last_commit = None
    schedule_day = None
    logged = 0
    while time.monotonic() < end:
        started = time.monotonic()
        now = datetime.datetime.now(datetime.timezone.utc)
        day = now.astimezone(NY).date()
        buses = []
        try:
            if day != schedule_day:
                save_schedules(routes, day)
                schedule_day = day
            buses = buses_now()
            events = []
            for b in buses:
                if b.get("outOfService") or b.get("outdated"):
                    continue
                try:
                    pos = (float(b["latitude"]), float(b["longitude"]))
                except (KeyError, TypeError, ValueError):
                    continue
                events += watcher.update(now, str(b.get("bus")), b["routeId"], pos, b.get("paxLoad"))
            append("arrivals", day, events)
            logged += len(events)
            if last_snapshot is None or started - last_snapshot >= SNAPSHOT_EVERY:
                append("data", now.date(), snapshot_rows(now, buses))
                last_snapshot = started
        except Exception as e:                 # Passio hiccup: wait and try again
            print(f"{now:%H:%M:%S} {e}", file=sys.stderr)
        if last_commit is None:
            last_commit = started
        elif started - last_commit >= COMMIT_EVERY:
            commit(not args.no_push)
            last_commit = started
        wait = POLL_SECONDS if buses else QUIET_POLL_SECONDS
        left = end - time.monotonic()
        if left <= 0:
            break
        time.sleep(max(1.0, min(wait - (time.monotonic() - started), left)))
    commit(not args.no_push)
    print(f"logged {logged} stop events")


if __name__ == "__main__":
    main()
