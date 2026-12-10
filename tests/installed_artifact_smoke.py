"""Build and test the installed CLI offline, without importing source modules."""

import csv
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import venv
from zipfile import ZipFile


SOURCE = Path(__file__).resolve().parents[1]
# A configured Python search path must not mask a packaging error.
ENV = {key: value for key, value in os.environ.items()
       if key.upper() not in {"PYTHONPATH", "PYTHONHOME"}
       and not key.upper().startswith("PIP_")}
ENV["PIP_CONFIG_FILE"] = os.devnull
ENV["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
PIP = (sys.executable, "-m", "pip")
BUILD_OPTIONS = ("--no-index", "--no-deps", "--no-build-isolation", "--no-cache-dir")


def run(*argv, cwd, check=True):
    return subprocess.run(argv, cwd=cwd, env=ENV, check=check,
                          capture_output=not check, text=True, timeout=120)


def one_artifact(directory, pattern):
    matches = list(directory.glob(pattern))
    if len(matches) != 1:
        raise RuntimeError(f"Expected one {pattern} artifact in {directory}, got {matches}")
    return matches[0]


def write_feed(path, origin):
    with ZipFile(path, "w") as archive:
        archive.writestr("stops.txt", f"stop_id,stop_name\n{origin},Origin\nB,Destination\n")
        archive.writestr("calendar_dates.txt",
                         "service_id,date,exception_type\ns,20261207,1\n")
        archive.writestr("trips.txt", "route_id,service_id,trip_id\nr,s,t\n")
        archive.writestr(
            "stop_times.txt",
            "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
            f"t,23:30:00,23:30:00,{origin},1\nt,23:45:00,23:45:00,B,2\n",
        )


def clock(seconds):
    return f"{seconds // 3600:02}:{seconds // 60 % 60:02}:{seconds % 60:02}"


def write_frequency_feed(path, *, exact=True, bad_end=None):
    # Seven synthetic runs at 137-second headways, starting before midnight.
    first, headway, count = 23 * 3600 + 58 * 60 + 11, 137, 7

    def stops(anchor, trip):
        for seq, (stop, arrival, departure) in enumerate(
            (("anchor", -11, 0), ("origin", 50, 67), ("destination", 219, 230)), 1
        ):
            yield trip, clock(anchor + arrival), clock(anchor + departure), stop, seq

    def table(archive, name, header, records):
        data = io.StringIO(newline="")
        writer = csv.writer(data)
        writer.writerow(header)
        writer.writerows(records)
        archive.writestr(name + ".txt", data.getvalue())

    with ZipFile(path, "w") as archive:
        table(archive, "stops", ("stop_id", "stop_name"),
              ((stop, stop) for stop in ("anchor", "origin", "destination")))
        table(archive, "calendar_dates", ("service_id", "date", "exception_type"),
              [("s", "20241217", 1)])
        if exact:
            table(archive, "trips", ("trip_id", "route_id", "service_id"), [("template", "r", "s")])
            times = list(stops(23 * 3600 - 20, "template"))
            end = bad_end if bad_end is not None else clock(first + headway * (count - 1) + 1)
            table(archive, "frequencies",
                  ("trip_id", "start_time", "end_time", "headway_secs", "exact_times"),
                  [("template", clock(first), end, headway, 1)])
        else:
            names = [f"run{i}" for i in range(count)]
            table(archive, "trips", ("trip_id", "route_id", "service_id"),
                  ((trip, "r", "s") for trip in names))
            times = [
                row for i, trip in enumerate(names) for row in stops(first + headway * i, trip)
            ]
        table(archive, "stop_times",
              ("trip_id", "arrival_time", "departure_time", "stop_id", "stop_sequence"),
              reversed(times))


def exercise_frequency(command, label, cases):
    common = (command, "--before", "frequency-expanded.zip",
              "--before-date", "2024-12-17", "--after-date", "2024-12-17",
              "--origin", "origin", "--destination", "destination", "--format", "json")
    for lower, upper, count in (
        ("23:58:11", "24:16:00", 7),
        ("24:13:00", "24:15:32", 1),
        ("24:13:00", "24:15:31", 0),
    ):
        result = run(*common, "--after", "frequency-exact.zip", "--not-before", lower,
                     "--arrive-by", upper, cwd=cases, check=False)
        if result.returncode != 0:
            raise RuntimeError(f"{label}: exact frequency CLI failed: {result}")
        result_json = json.loads(result.stdout)
        for side, trip in (("before", "run6"), ("after", "template")):
            report = result_json[side]
            journey = report["latest_journey"]
            fields = (report["itinerary_count"], report["excluded_frequency_count"])
            if fields != (count, 0):
                raise RuntimeError(f"{label}: {side} {lower}–{upper} unexpected counts: {fields}")
            if count == 0:
                if journey is not None:
                    raise RuntimeError(f"{label}: one second too early still found a journey")
            elif not isinstance(journey, list) or len(journey) != 1 or (
                journey[0]["trip"], journey[0]["depart"], journey[0]["arrive"]
            ) != (trip, "24:13:00", "24:15:32") or "_run" in journey[0]:
                raise RuntimeError(f"{label}: {side} unexpected latest journey: {journey!r}")
        expected_change = "same_latest_departure" if count else "none"
        if result_json["change"] != expected_change:
            raise RuntimeError(f"{label}: expected comparison {expected_change}")
    for suffix, diagnostic in (
        ("second", "between 00:00 and 47:59:59"),
        ("aligned", "aligned to headway"),
    ):
        result = run(*common, "--after", f"frequency-bad-{suffix}.zip",
                     "--not-before", "23:58:11", "--arrive-by", "24:16:00",
                     cwd=cases, check=False)
        if result.returncode != 2 or result.stdout or diagnostic not in result.stderr:
            raise RuntimeError(f"{label}: invalid exact frequency {suffix} passed: {result}")
    print(f"{label}: exact vs explicit 7/1/0; invalid times and headway-aligned end exit 2")


def exercise(artifact, label, root, cases):
    environment = root / label
    venv.EnvBuilder(with_pip=True).create(environment)
    binary_dir = environment / ("Scripts" if os.name == "nt" else "bin")
    suffix = ".exe" if os.name == "nt" else ""
    python = binary_dir / ("python" + suffix)
    command = binary_dir / ("last-connection-watch" + suffix)
    run(python, "-m", "pip", "install", "--no-index", "--no-deps", artifact, cwd=cases)
    common = (command, "batch", "--before", "old.zip", "--after", "new.zip",
              "--before-date", "2026-12-07", "--after-date", "2026-12-07",
              "--format", "json", "--minimum-departure-loss", "2", "--watchlist")
    invalid = run(*common, "fixed.csv", cwd=cases, check=False)
    if (invalid.returncode != 2 or invalid.stdout
            or "Stop 'A' not in the feed" not in invalid.stderr):
        raise RuntimeError(f"{label}: fixed-ID negative control differs: {invalid}")
    valid = run(*common, "mapped.csv", cwd=cases, check=False)
    if valid.returncode != 0:
        raise RuntimeError(f"{label}: mapped CLI failed: {valid}")
    row, = json.loads(valid.stdout)["results"]
    observed = (row["origin"], row["after_origin"], row["change"],
                row["departure_delta_seconds"], row["before_departure"], row["after_departure"])
    expected = ("A", "R", "same_latest_departure", 0, "23:30:00", "23:30:00")
    if observed != expected:
        raise RuntimeError(f"{label}: {observed!r} differs from {expected!r}")
    print(f"{label}: fixed ID exit 2; mapped ID exit 0 and unchanged departure")
    exercise_frequency(command, label, cases)


def main():
    with TemporaryDirectory(prefix="lcw-installed-smoke-") as directory:
        root = Path(directory).resolve()
        direct, rebuilt, cases = (root / name for name in ("direct", "rebuilt", "cases"))
        for path in (direct, rebuilt, cases):
            path.mkdir()
        run(*PIP, "wheel", *BUILD_OPTIONS, "--wheel-dir", direct, SOURCE, cwd=root)
        run(sys.executable, "-c",
            "import sys; from setuptools.build_meta import build_sdist; build_sdist(sys.argv[1])",
            direct, cwd=SOURCE)
        sdist = one_artifact(direct, "*.tar.gz")
        run(*PIP, "wheel", *BUILD_OPTIONS, "--wheel-dir", rebuilt, sdist, cwd=root)
        write_feed(cases / "old.zip", "A")
        write_feed(cases / "new.zip", "R")
        write_frequency_feed(cases / "frequency-expanded.zip", exact=False)
        write_frequency_feed(cases / "frequency-exact.zip")
        write_frequency_feed(cases / "frequency-bad-second.zip", bad_end="24:01:60")
        write_frequency_feed(cases / "frequency-bad-aligned.zip", bad_end="24:14:10")
        header = "id,origin,destination,not_before,arrive_by"
        row = "journey,A,B,23:00,24:00"
        (cases / "fixed.csv").write_text(f"{header}\n{row}\n", encoding="ascii")
        (cases / "mapped.csv").write_text(f"{header},after_origin\n{row},R\n",
                                           encoding="ascii")
        exercise(one_artifact(direct, "*.whl"), "direct-wheel", root, cases)
        exercise(one_artifact(rebuilt, "*.whl"), "wheel-from-sdist", root, cases)


if __name__ == "__main__":
    main()
