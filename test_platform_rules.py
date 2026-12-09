import json, subprocess, sys, unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile
from test_last_connection import CLI, invoke, zip_fixture


class PlatformRules(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.old, self.new = (self.root / n for n in ("old.zip", "new.zip"))
        self.fixture(self.old)

    def fixture(self, target, rules=(), departure="x", parent="s"):
        source = self.root / "fixture.zip"
        zip_fixture(source)
        with ZipFile(source) as src, ZipFile(target, "w") as out:
            for name in src.namelist():
                data = src.read(name).decode()
                if name == "stops.txt":
                    data = data.replace("x,Interchange,\n", f"x,Interchange,{parent}\n")
                    data += "s,Station,\ny,Sibling,s\n"
                if name == "stop_times.txt":
                    data = data.replace("two,24:17:00,24:17:00,x,1", f"two,24:17:00,24:17:00,{departure},1")
                out.writestr(name, data)
            if rules:
                out.writestr("transfers.txt", "from_stop_id,to_stop_id,transfer_type,min_transfer_time,"
                             "from_route_id,to_route_id,from_trip_id,to_trip_id\n" + "\n".join(rules) + "\n")

    def report(self):
        p = invoke(self.old, self.new)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)

    def test_both_directions(self):
        for endpoints in ("s,x", "x,s"):
            with self.subTest(endpoints=endpoints):
                self.fixture(self.new, [endpoints + ",3,,,,,"])
                got = self.report()
                self.assertEqual(got["change"], "lost")
                self.assertIsNone(got["after"]["closest_short_same_stop_transfer"])
                self.fixture(self.new, [endpoints + ",2,300,,,,"])
                self.assertEqual(self.report()["change"], "same_latest_departure")
                self.fixture(self.new, [endpoints + ",2,301,,,,"])
                short = self.report()["after"]["closest_short_same_stop_transfer"]
                self.assertEqual((short["wait_seconds"], short["required_seconds"]), (300, 301))

    def test_precedence_scope_and_alias_dedup(self):
        keep, lose = "same_latest_departure", "lost"
        for rules, expected in (
            (["x,x,3,,,,,", "s,x,2,300,,,one,"], keep),
            (["s,s,3,,,,,", "x,x,2,300,,,,", "x,s,3,,,,,"], keep),
            (["s,s,2,300,,,,", "x,s,3,,,,,"], lose),
            (["x,x,4,,,,one,two", "s,x,3,,,,,"], lose),
            (["x,x,5,,,,one,two", "s,x,2,300,,,,"], keep),
            (["s,y,3,,,,,", "y,s,3,,,,,", "y,y,3,,,,,"], keep),
        ):
            with self.subTest(rules=rules):
                self.fixture(self.new, rules)
                self.assertEqual(self.report()["change"], expected)
        self.fixture(self.new, ["x,y,2,0,,,,", "s,s,2,0,,,,"], departure="y")
        self.assertEqual(self.report()["change"], lose)
        self.fixture(self.new, ["x,x,2,300,,,,"], parent="x")
        self.assertEqual(self.report()["change"], keep)

    def test_equal_rank_errors_in_either_order(self):
        rules = ["s,x,3,,,,,", "x,s,2,300,,,,"]
        for order in (rules, rules[::-1]):
            self.fixture(self.new, order)
            p = invoke(self.old, self.new)
            self.assertEqual((p.returncode, p.stdout), (2, ""))
            self.assertIn("equally specific transfer rules", p.stderr)

    def test_batch_matches_single(self):
        self.fixture(self.new, ["x,s,2,301,,,,"])
        watch = self.root / "watch.csv"
        watch.write_text("id,origin,destination,not_before,arrive_by,transfer_min,transfer_max\n"
                         "mixed,a,b,23:45,25:00,,\n", encoding="utf8")
        p = subprocess.run([sys.executable, str(CLI), "batch", "--before", str(self.old),
             "--after", str(self.new), "--before-date", "2026-12-07", "--after-date", "2026-12-08",
             "--watchlist", str(watch), "--format", "json"], text=True, capture_output=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout)["results"][0]["journey"], self.report())
