# Reproducing the MBTA proof

Use these official archives as listed in the [MBTA index](https://cdn.mbta.com/archive/archived_feeds.txt):

- https://cdn.mbtace.com/archive/20261124.zip, SHA-256 `ab6e6f9f66ddc22f8892e9a83e3b517aaf08c93c0cf1bbe6baa82b506f39574a`
- https://cdn.mbtace.com/archive/20261126.zip, SHA-256 `3621e2cbfe7f141f769627fa3b1789d05fe4730e0167053996d5061241e47722`

These feeds are not redistributed. To rerun the performance comparison (requires both ZIP files):

```sh
python benchmarks/compare_pilot.py --before 20261124.zip --after 20261126.zip \
  --before-date 2026-11-24 --after-date 2026-11-26 \
  --watchlist examples/mbta-watchlist.csv
```

[Machine timing result](mbta-run.json). This measures a real-input same-workload comparison, not a guaranteed speedup. Each row was evaluated by the unmodified pilot and the candidate; the benchmark checks complete report equivalence for all watched journeys. Reusing the parse does not replace the underlying transfer search for each distinct query. Results depend on operating system, filesystem cache, feed and journey mix, and host load. It is not a comparison with OpenTripPlanner or GTFS Semantic Diff.

Two explicit transfer-loss report examples: [Porter to Lowell](mbta-porter-lowell.json), [Porter to Salem](mbta-porter-salem.json). These compare a sample weekday to a holiday timetable, not unplanned disruptions. Both endpoints kept identical sets of available boarding/alighting routes in the specified window. The route-presence signal remains unchanged, while an origin-to-destination computation identifies the lost journeys. An exact 22:30–27:00 interval and 3–45 minute same-stop transfer wait are assumed. The Thanksgiving holiday is not alleged to be a service error.
