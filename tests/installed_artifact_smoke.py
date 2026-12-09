"""Build and test the installed CLI offline, without importing source modules."""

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
        header = "id,origin,destination,not_before,arrive_by"
        row = "journey,A,B,23:00,24:00"
        (cases / "fixed.csv").write_text(f"{header}\n{row}\n", encoding="ascii")
        (cases / "mapped.csv").write_text(f"{header},after_origin\n{row},R\n",
                                           encoding="ascii")
        exercise(one_artifact(direct, "*.whl"), "direct-wheel", root, cases)
        exercise(one_artifact(rebuilt, "*.whl"), "wheel-from-sdist", root, cases)


if __name__ == "__main__":
    main()
