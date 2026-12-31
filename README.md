# bussin-data

Data collection for [Bussin](https://github.com/building-with-ai-f26/cjs10016-bussin),
the NYU shuttle app. It watches Passio GO's public feed for NYU (system 1007)
and keeps two things: ridership, as evidence for suggesting route changes to
NYU Transportation, and how long trips really take to reach each stop, which
Bussin uses to plan trips ahead of time.

## What runs

`collect.py` polls the feed every 30 seconds (every 2 minutes when no bus is
out) for 5 h 45 min, then the workflow starts the next run, so there's always
one going. It writes:

- `arrivals/YYYY-MM-DD.jsonl`: a row each time a bus passes one of its stops
  (`arrive`) or pulls away from its route's first stop (`depart`): time (UTC),
  route, bus number, stop, and riders aboard. Roughly 2,000 rows a day.
- `data/YYYY-MM-DD.jsonl`: every bus every 15 minutes: riders aboard
  (`paxLoad`, from the bus's own passenger counter), capacity, and position.
  Same format as before Dec 2026.
- `schedules/YYYY-MM-DD.json`: that day's departures from each route's first
  stop, from Passio's timetable.

`aggregate.py` runs every Monday and writes `stop-times.json`: for each route,
stop, and time of day, the median minutes from a trip's scheduled departure
to reaching that stop, and how many trips that's based on. Bussin downloads it
and trusts a stop once it has 10 or more; until then it uses the timetable's
average pace.

Before Dec 3, 2026 the workflow asked for a run every 15 minutes, but GitHub
only started it about 3 times a day, so the older `data/` files are sparse.

## Locally

```
python3 -m unittest test_collect
python3 collect.py --minutes 2 --no-push
python3 aggregate.py
```

To stop collecting, disable the "Collect ridership" workflow in the Actions tab.
The repo is public, so Actions minutes are free. The feed has no personal data.
