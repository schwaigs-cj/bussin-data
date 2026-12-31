"""python3 -m unittest test_collect"""
import datetime
import json
import pathlib
import tempfile
import unittest

import aggregate
import collect

UTC = datetime.timezone.utc


def t(minutes):
    return datetime.datetime(2026, 12, 3, 14, 0, tzinfo=UTC) + datetime.timedelta(minutes=minutes)


# A route running north up one avenue: first stop at 0 m, then stops every 400 m.
LAT0, LNG0 = 40.73, -73.99
def north(m):
    return (LAT0 + m / 111_132, LNG0)

ROUTES = {"74772": {"name": "Route F", "stops": [
    ("hub", "715 Broadway", *north(0)),
    ("s1", "First", *north(400)),
    ("s2", "Second", *north(800)),
    ("s3", "Third", *north(1200)),
]}}


class WatcherTests(unittest.TestCase):
    def drive(self, positions, start=0):
        w = collect.Watcher(ROUTES)
        events = []
        for k, m in enumerate(positions):
            events += w.update(t(start + k * 0.5), "2119", "74772", north(m), 12)
        return events

    def test_a_bus_leaving_the_first_stop_departs_then_reaches_each_stop(self):
        # Parked at the hub, then 5 m/s north: 150 m every 30 seconds.
        events = self.drive([0, 0, 0, 150, 300, 450, 600, 750, 900, 1050, 1200, 1350])
        self.assertEqual([e["event"] for e in events], ["depart", "arrive", "arrive", "arrive"])
        self.assertEqual([e["stopId"] for e in events[1:]], ["s1", "s2", "s3"])
        # Reached s1 (400 m) between the 300 m and 450 m polls, two thirds of the way.
        at = datetime.datetime.fromisoformat(events[1]["ts"])
        self.assertAlmostEqual((at - t(2)).total_seconds(), 20, delta=1)
        self.assertEqual(events[1]["riders"], 12)

    def test_a_parked_bus_logs_nothing(self):
        self.assertEqual(self.drive([400, 402, 399, 401]), [])

    def test_only_stops_ahead_count(self):
        # Coming back south past s2 when it should be heading for s3: not an arrival.
        w = collect.Watcher(ROUTES)
        for k, m in enumerate([0, 150, 300, 450, 600, 750, 900]):
            w.update(t(k * 0.5), "2119", "74772", north(m), 0)
        self.assertEqual(w.next_index["2119"], 3, "passed s2, s3 is next")
        events = w.update(t(4), "2119", "74772", north(700), 0)
        self.assertEqual(events, [])

    def test_schedule_times_after_midnight_move_to_the_next_day(self):
        raw = {"routes": [{"routeId": 1, "routeStops": [{"stopId": "9", "timepoints": {
            "past": ["11:40 PM"], "next": ["12:20 AM"]}}]}]}
        out = collect.parse_schedule(raw, "1", "9", datetime.date(2026, 12, 2))
        self.assertEqual(out, ["2026-12-02T23:40:00-05:00", "2026-12-03T00:20:00-05:00"])


class AggregateTests(unittest.TestCase):
    def test_minutes_are_counted_from_the_scheduled_departure(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            (root / "arrivals").mkdir()
            (root / "schedules").mkdir()
            # Scheduled 9:00 AM New York = 14:00 UTC; this bus left 2 minutes late.
            (root / "schedules" / "2026-12-03.json").write_text(json.dumps(
                {"74772": {"stopId": "hub", "departures": ["2026-12-03T09:00:00-05:00"]}}))
            rows = []
            for trip in range(12):
                base = trip * 60
                rows += [
                    {"ts": t(base + 2).isoformat(), "event": "depart", "routeId": "74772", "bus": "2119", "stopId": "hub"},
                    {"ts": t(base + 8).isoformat(), "event": "arrive", "routeId": "74772", "bus": "2119", "stopId": "s1"},
                    {"ts": t(base + 30).isoformat(), "event": "arrive", "routeId": "74772", "bus": "2119", "stopId": "hub"},
                ]
            (root / "arrivals" / "2026-12-03.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
            aggregate.main(root, today=datetime.date(2026, 12, 4))
            out = json.loads((root / "stop-times.json").read_text())
            s1 = out["routes"]["74772"]["s1"]
            # The 9:02 departure matched the 9:00 timetable: 8 minutes. The rest had no timetable
            # to match, so their real departures count: 6 minutes. 9 and 10 AM are morning.
            self.assertEqual(s1["morning"], {"minutes": 7.0, "count": 2})
            self.assertEqual(s1["midday"], {"minutes": 6.0, "count": 5})
            self.assertEqual(s1["evening"], {"minutes": 6.0, "count": 5})
            self.assertNotIn("hub", out["routes"]["74772"], "the first stop is the trip's start, not a stop time")


if __name__ == "__main__":
    unittest.main()
