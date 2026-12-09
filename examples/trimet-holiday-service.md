# TriMet: earlier last MAX train on Christmas

This timetable audit compares two Fridays in one published schedule. In the
21:30 to 03:00 service-day window, the latest **direct** Route 100 journey
from Gresham Central to Beaverton left 63 minutes 30 seconds earlier on
Christmas, even though the routes serving both endpoints in that window
were unchanged. This is scheduled service, not a transfer journey, observed
train movement, a missed connection, or live travel advice.

## Get the data

Download the static ZIP yourself from [TriMet Developer Resources](https://developer.trimet.org/GTFS.shtml);
it is not bundled here. The [current schedule ZIP](https://developer.trimet.org/schedule/gtfs.zip)
is rolling. On December 9, 2026, the downloaded feed's `feed_info.txt`
reported version `20261129-20261208-2100` and coverage from November 29,
2026, through February 27, 2027. Its ZIP was 27,239,836 bytes, with SHA-256:

```text
5d32d092e26bf4eb7b361ecac567ffba7ac640c392bb2aaa228dde1e682b2b52
```

To download the rolling ZIP and print its fingerprint, run these from the
project checkout (or download it in a browser and run just the second line):

```sh
curl --fail --location https://developer.trimet.org/schedule/gtfs.zip --output trimet.zip
python -c 'import hashlib; from pathlib import Path; print(hashlib.sha256(Path("trimet.zip").read_bytes()).hexdigest())'
```

If the hash differs, the ZIP is not byte-for-byte the tested input. Check
`feed_info.txt` and try the comparison only if both service dates are still
covered; even then the result can differ. Once the dates roll out, look for
a dated snapshot in [Mobility Database's TriMet dataset history](https://mobilitydatabase.org/feeds/gtfs/mdb-247).
That catalog provides alternative snapshots, not a guarantee that the
exact ZIP is archived. If no archived feed covers both dates, use two dates
covered by a feed you can obtain and report the new dates, hash and result
rather than calling it a reproduction. Review [TriMet's developer terms](https://developer.trimet.org/terms_of_use.shtml)
before redistributing any data. This is an independent example, not a TriMet
endorsement.

## Run the comparison

Use the same ZIP on both sides to isolate the service-date comparison:

```sh
python -B last_connection.py --before trimet.zip --after trimet.zip \
  --before-date 2026-12-18 --after-date 2026-12-25 \
  --origin station-130 --destination station-96 \
  --not-before 21:30 --arrive-by 27:00 --format json
```

The command exited 0 and reported `change: earlier` and
`latest_departure_delta_seconds: -3810`. Both results used the same GTFS
platform IDs, `8360` → `9818`.

| Service date | Route | Departs Gresham Central | Arrives Beaverton |
| --- | --- | --- | --- |
| Fri Dec 18, 2026 | 100 | 23:59:00 | 25:09:25 |
| Fri Dec 25, 2026 | 100 | 22:55:30 | 24:06:50 |

GTFS service-day times above 24:00 are after midnight the next calendar
day (for example, 25:09:25 is 01:09:25 the next day). In both CLI reports
the origin route set was `["100"]` and the destination route set was
`["100", "90"]`. A route-list comparison alone would miss this change.
