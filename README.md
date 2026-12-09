# Last Connection Watch

Detect when a **specific scheduled late-night journey** stops being possible across two published GTFS schedules, even if both routes still run. Run this on extracts for a draft timetable, a holiday, or a service revision to review journeys people rely on after work or events.

This is a timetable audit, not a live travel planner. It reports what its limited model can establish, not what service actually ran.

## Try it

Python 3.10+, no runtime dependencies:

```sh
python -m pip install .
last-connection-watch batch --help
python demo.py
python -m unittest -v
```

Source installs and builds (a checkout or source archive) require setuptools 77.0.3 or newer. For an offline source install, provide a compatible setuptools wheel in a local wheelhouse and point pip at it with `--no-index --find-links`. Installing the prebuilt project wheel does not need setuptools or a source build.

The demo makes two small synthetic feeds where both routes still run. A transfer that used to have five minutes of slack now has one minute available, below the three-minute minimum.

## Compare a watchlist

```sh
last-connection-watch batch --before old.zip --after next.zip \
  --before-date 2026-11-24 --after-date 2026-11-26 \
  --watchlist examples/mbta-watchlist.csv --format csv --minimum-departure-loss 15
```

CSV columns: `id,origin,destination,not_before,arrive_by`. The origin and destination are GTFS stop IDs in the before feed and are reused
in the after feed by default. If a reviewed feed change renumbers a stop, add
optional CSV columns `after_origin` and/or `after_destination` with the
corresponding after-feed IDs; a blank value reuses the before ID for that
endpoint. Review the equivalence yourself: names, locations, and aliases are
not inferred. A changed after ID must name a stop/platform (GTFS
`location_type` 0 or blank) or a station (type 1). An unknown ID or a
non-routing override (for instance, a station entrance) is an input error,
not a lost journey.
CSV and JSON include both resolved after IDs for every row when at least one
journey has a different after ID; otherwise the existing output fields stay
unchanged. Optional `transfer_min,transfer_max` are integer minutes and default to 3 and 45. Up to 1,000 rows. Time bounds are inclusive and relative to the specified service day; 00:30 the following calendar day is `24:30` on that service day. Use `--format json` for routes, exact stops and matched legs; CSV is a compact reviewable report; text emphasizes the departure and closest too-short connection if available.

Exit status: 0 report produced, 2 invalid inputs, 3 report produced and a journey was lost or moved earlier by at least the configured number of minutes. Without the threshold flag, losses appear in the report without failing the command.

To audit one journey, call the same command without `batch`, replace the watchlist with `--origin STOP --destination STOP --not-before 22:30 --arrive-by 27:00`, and omit the batch threshold flag.

## Verified with real schedules

The [November 24 and Thanksgiving November 26, 2026 MBTA feed archives](https://cdn.mbta.com/archive/archived_feeds.txt) both showed Fitchburg and Lowell service. In the specified 22:30 to 03:00 service-day window, the tool found a Porter → Lowell transfer at North Station on Tuesday (23:26 → 23:40, then 23:45 → 00:32), but **no supported journey on Thanksgiving**, despite identical route-presence sets at the endpoints. The archived holiday Fitchburg trip from Porter that reached North Station in the late window left Porter at 22:17, before the requested window. The same pattern hid loss of a Porter → Salem trip. This is scheduled service, not a live missed train. See [method and raw report links](benchmarks/README.md).

## How it differs from other checks

[GTFS Semantic Diff](https://diff.gtfs.jp/) reports changes to routes, stops and timetables; a route-presence-only check could not distinguish the two Porter cases. A general router like [OpenTripPlanner](https://docs.opentripplanner.org/api/dev-2.x/graphql-gtfs/queries/plan) can be queried for both schedules; Last Connection Watch directly takes two archives and a CSV of journeys, emits changes, and lets a review or CI job fail when a selected journey is lost. These are capability differences, **not** speed or completeness comparisons against other routers.

The batch mode reuses the parsed tables instead of decompressing and scanning every feed once per journey. See the included same-input benchmark against this project's original single-journey implementation.

## Limits

- Applicable same-stop transfer rules follow [GTFS selector specificity](https://gtfs.org/documentation/schedule/reference/#transferstxt): trip selectors outrank route selectors. For a selector tie, an exact stop retains precedence over its parent station. Ties remaining at that scope produce an input error instead of a guessed connection.
- Named service day only; scheduled direct trips and at most one transfer at the same stop ID. Parent-station IDs expand to child stops at endpoints. No between-platform walking or cross-stop transfers, multiple transfers, fare or access checks, realtime data, non-exact frequency-based service, or time interpolation.
- [GTFS exact schedule frequencies](https://gtfs.org/documentation/schedule/reference/#frequenciestxt) (`exact_times=1`) expand at stated headways from each inclusive first departure up to its exclusive end. A valid exact window ends strictly between the last departure and the next possible headway-aligned departure. Adjacent valid windows may meet. Shifts are based on the first template departure. Arrival/departure offsets, including overnight times, stay on the original service day. Output legs retain the public GTFS template trip ID; separate runs are tracked internally. Only complete ordered stop-time templates with explicit arrival and departure times are supported; no interpolation or linked-trip transfers (types 4/5) for exact templates. Invalid/overlapping active exact windows fail with an input error instead of a partial itinerary. Broad queries fail if more than 250,000 exact shifted stop events or 250,000 exact-related leg/transfer combination checks would be needed; narrow the query or watchlist window.
- `excluded_frequency_count` counts unique trip IDs with unsupported non-exact frequency rules in the feed, even if inactive on the named date; fully exact schedules are not counted as excluded. Headway-based or ambiguous schedules are not evidence of a guaranteed itinerary.
- Compares the latest feasible boarding, not whether a train delay would still let that connection work. Changes in route presence are observations about available eligible boarding and alighting at endpoints, not proof about all service on a route.
- It does not determine why a timetable was revised or guarantee that a rider could make the trip in practice. Manually review important cases before acting. An empty service day is refused instead of silently interpreted as a regression.

MIT licensed.

### Same-stop transfer rules with station aliases

For legs that share the same physical stop, ordinary transfer rules may use
the stop or its direct parent on either endpoint. Trip and route selectors
rank first; more exact stop endpoints break ties before ambiguity errors.
Type 3 vetoes the connection and type 2 uses the greater minimum. A selected type 2 rule must provide a non-negative decimal integer in `min_transfer_time`; invalid values stop the report with a diagnostic. In-seat
types 4 and 5 are not evaluated. These rules do not create a walk or a
cross-platform connection.

With exact-frequency trips, selectors still match the original GTFS trip
ID on every generated run. Run identity is internal and does not appear in
the public report. An in-seat type 4 or 5 row referencing an active exact
template remains unsupported and is rejected before normal stop-rule
matching, including when its stop endpoints are unspecified.
