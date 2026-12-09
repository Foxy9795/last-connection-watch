from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from test_exact_frequencies import A_TIMES, B_TIMES, report, write_feed


class FrequencyPlatformRules(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def feed(self, rules=(), exact_template="A", alternate=False):
        source, result = self.root / "seed.zip", self.root / "combined.zip"
        times = [*A_TIMES, *B_TIMES]
        trips = [("A", "R1", "both"), ("B", "R2", "both"), ("inactive", "R4", "other")]
        if exact_template == "A":
            times = [*A_TIMES,
                     ("B", "24:17:00", "24:17:00", "x", 1, 0, 0),
                     ("B", "24:37:00", "24:37:00", "b", 2, 0, 0)]
            windows = [("A", "23:52:00", "23:53:00", 600, 1)]
        else:
            times = [("A", "23:52:00", "23:52:00", "a", 1, 0, 0),
                     ("A", "24:12:00", "24:12:00", "x", 2, 0, 0), *B_TIMES]
            windows = [("B", "24:17:00", "24:18:00", 600, 1)]
        windows.append(("inactive", "24:17:00", "24:18:00", 600, 1))
        if alternate:
            other = [("ALT", *row[1:]) for row in A_TIMES]
            times += other
            trips.append(("ALT", "R3", "both"))
            windows.append(("ALT", "23:52:00", "23:53:00", 600, 1))
        write_feed(source, trips, times, windows=windows, transfers=rules)
        with ZipFile(source) as inp, ZipFile(result, "w") as out:
            for name in inp.namelist():
                data = ("stop_id,stop_name,parent_station\na,Origin,\nx,Platform,s\n"
                        "b,Destination,\ns,Station,\ny,Other platform,s\n"
                        if name == "stops.txt" else inp.read(name))
                out.writestr(name, data)
        return result

    def inspect(self, *args, **kwargs):
        return report(self.feed(*args, **kwargs), start="23:45")

    def test_mixed_template_rules_for_inbound_and_outbound_exact_runs(self):
        for exact in ("A", "B"):
            for endpoints in (("s", "x"), ("x", "s")):
                for kind, minimum in ((3, ""), (2, 301), (2, 300)):
                    with self.subTest(exact=exact, endpoints=endpoints, kind=kind, minimum=minimum):
                        got = self.inspect([(*endpoints, kind, minimum, "A", "B")], exact_template=exact)
                        if minimum == 300:
                            legs = got["latest_journey"]
                            self.assertEqual([l["trip"] for l in legs], ["A", "B"])
                            self.assertNotIn("_run", legs[0])
                        else:
                            self.assertIsNone(got["latest_journey"])
                            short = got["closest_short_same_stop_transfer"]
                            if kind == 3:
                                self.assertIsNone(short)
                            else:
                                self.assertEqual((short["wait_seconds"], short["required_seconds"]), (300, 301))
                                self.assertNotIn("_run", short["first_leg"])

    def test_cli_selected_type2_minimum(self):
        import json
        import subprocess
        import sys
        from test_exact_frequencies import DAY

        def cli(bad_feed, good_feed):
            args = [sys.executable, str(Path(__file__).with_name("last_connection.py")),
                    "--before", str(good_feed), "--after", str(bad_feed),
                    "--before-date", DAY.isoformat(), "--after-date", DAY.isoformat(),
                    "--origin", "a", "--destination", "b",
                    "--not-before", "23:45", "--arrive-by", "25:00"]
            return subprocess.run(args, capture_output=True, text=True)

        good = self.feed()
        baseline = good.with_name("known-good.zip")
        baseline.write_bytes(good.read_bytes())
        for endpoints in (("s", "x"), ("x", "s")):
            for raw in ("", "-1", "+0", "1_0", "3.0", " 3", "٣"):
                with self.subTest(endpoints=endpoints, raw=raw):
                    got = cli(self.feed([(*endpoints, 2, raw, "A", "B")]), baseline)
                    self.assertEqual(got.returncode, 2)
                    self.assertEqual(got.stdout, "")
                    self.assertIn("combined.zip: transfers.txt type 2 rule", got.stderr)
                    self.assertIn("requires a non-negative integer min_transfer_time", got.stderr)
                    self.assertNotIn("Traceback", got.stderr)
            for minimum, expected in (("0", True), ("000", True), ("300", True), ("301", False)):
                with self.subTest(endpoints=endpoints, minimum=minimum):
                    got = cli(self.feed([(*endpoints, 2, minimum, "A", "B")]), baseline)
                    self.assertEqual(got.returncode, 0, got.stderr)
                    self.assertEqual(json.loads(got.stdout)["after"]["latest_journey"] is not None, expected)
            for scoped in (("inactive", "B"), ("A", "inactive")):
                got = cli(self.feed([(*endpoints, 2, "-1", *scoped)]), baseline)
                self.assertEqual(got.returncode, 0, got.stderr)
                self.assertIsNotNone(json.loads(got.stdout)["after"]["latest_journey"])
            got = cli(self.feed([(*endpoints, 2, "", "", ""),
                                 ("x", "x", 2, 300, "A", "B")]), baseline)
            self.assertEqual(got.returncode, 0, got.stderr)
            self.assertIsNotNone(json.loads(got.stdout)["after"]["latest_journey"])

    def test_specificity_ties_and_different_template(self):
        preferred = self.inspect([("x", "x", 3, "", "", ""), ("s", "x", 2, 300, "A", "B")])
        self.assertIsNotNone(preferred["latest_journey"])
        got = self.inspect([("s", "x", 3, "", "A", "B")], alternate=True)
        self.assertEqual([l["trip"] for l in got["latest_journey"]], ["ALT", "B"])
        rules = [("s", "x", 3, "", "A", "B"), ("x", "s", 2, 300, "A", "B")]
        for order in (rules, rules[::-1]):
            with self.assertRaisesRegex(ValueError, "equally specific transfer rules"):
                self.inspect(order)

    def test_linked_before_ordinary_stop_filter_and_inactive_control(self):
        for kind in (4, 5):
            for start, end in (("", ""), ("y", "b")):
                with self.subTest(kind=kind, start=start, end=end):
                    with self.assertRaisesRegex(ValueError, "linked-trip transfers"):
                        self.inspect([(start, end, kind, "", "A", "B")])
                    kept = self.inspect([(start, end, kind, "", "inactive", "B")])
                    self.assertIsNotNone(kept["latest_journey"])
