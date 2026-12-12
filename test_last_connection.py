from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile
import json
import subprocess
import sys
import unittest

CLI = Path(__file__).with_name("last_connection.py")
def zip_fixture(path, departing='24:17:00', exception='', transfer=None, late_direct=False):
    with ZipFile(path,'w') as z:
        z.writestr('stops.txt','stop_id,stop_name,parent_station\na,Origin,\nx,Interchange,\nb,Destination,\n')
        z.writestr('calendar.txt','service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\nweek,1,1,1,1,1,0,0,20260101,20261231\n')
        z.writestr('calendar_dates.txt','service_id,date,exception_type\n'+exception)
        z.writestr('trips.txt','route_id,service_id,trip_id\nR1,week,one\nR2,week,two\n'+('R3,week,direct\n' if late_direct else ''))
        z.writestr('stop_times.txt','trip_id,arrival_time,departure_time,stop_id,stop_sequence,pickup_type,drop_off_type\none,23:55:00,23:55:00,a,1,0,0\none,24:12:00,24:12:00,x,2,0,0\ntwo,'+departing+','+departing+',x,1,0,0\ntwo,24:48:00,24:48:00,b,2,0,0\n'+('direct,24:03:00,24:03:00,a,1,0,0\ndirect,24:50:00,24:50:00,b,2,0,0\n' if late_direct else ''))
        if transfer:
            z.writestr('transfers.txt','from_stop_id,to_stop_id,transfer_type,min_transfer_time\n'+transfer)

def invoke(a,b,day1='2026-12-07',day2='2026-12-08',limit='25:00'):
    return subprocess.run([sys.executable,str(CLI),'--before',str(a),'--after',str(b),
        '--before-date',day1,'--after-date',day2,'--origin','a','--destination','b',
        '--not-before','23:45','--arrive-by',limit],text=True,capture_output=True)

class LastConnectionTest(unittest.TestCase):
    def setUp(self):
        t=TemporaryDirectory();self.addCleanup(t.cleanup); self.root=Path(t.name)
        self.a=self.root/'a.zip';self.b=self.root/'b.zip'

    def report(self,**kwargs):
        p=invoke(self.a,self.b,**kwargs);self.assertEqual(p.returncode,0,p.stderr);return json.loads(p.stdout)

    def test_routes_present_but_transfer_lost(self):
        zip_fixture(self.a);zip_fixture(self.b,departing='24:13:00')
        r=self.report()
        self.assertEqual(r['change'],'lost')
        self.assertEqual(r['before']['origin_routes_in_window'],r['after']['origin_routes_in_window'])
        self.assertEqual(r['before']['destination_routes_in_window'],r['after']['destination_routes_in_window'])
        self.assertEqual(r['before']['latest_journey'][-1]['arrive'],'24:48:00')
        self.assertIsNone(r['after']['latest_journey'])
        self.assertEqual(r['after']['closest_short_same_stop_transfer']['wait_seconds'],60)
        self.assertEqual(r['after']['closest_short_same_stop_transfer']['required_seconds'],180)

    def test_restriction_and_minimum_are_enforced(self):
        zip_fixture(self.a,transfer='x,x,2,300\n')
        zip_fixture(self.b,transfer='x,x,3,\n')
        self.assertEqual(self.report()['change'],'lost')
        zip_fixture(self.b,transfer='x,x,2,301\n')
        self.assertEqual(self.report()['change'],'lost')

    def write_rules(self, path, rules):
        zip_fixture(path)
        with ZipFile(path, "a") as z:
            z.writestr("transfers.txt", "from_stop_id,to_stop_id,transfer_type,min_transfer_time,"
                       "from_route_id,to_route_id,from_trip_id,to_trip_id\n" + "\n".join(rules) + "\n")

    def test_transfer_rule_specificity_follows_gtfs_ranks(self):
        zip_fixture(self.a)
        specs = (",,,", "R1,,,", "R1,R2,,", ",,one,", ",R2,one,", ",,one,two")
        for lower, higher in zip(specs, specs[1:]):
            with self.subTest(lower=lower, higher=higher):
                for rules in ([f"x,x,3,,{lower}", f"x,x,2,180,{higher}"],
                              [f"x,x,2,180,{higher}", f"x,x,3,,{lower}"]):
                    self.write_rules(self.b, rules)
                    self.assertEqual(self.report()["change"], "same_latest_departure")

    def test_redundant_route_beside_trip_does_not_inflate_specificity(self):
        zip_fixture(self.a)
        self.write_rules(self.b, ("x,x,3,,R1,,one,", "x,x,2,180,,R2,one,"))
        self.assertEqual(self.report()["change"], "same_latest_departure")

    def test_equal_rank_conflicting_rules_are_an_input_error(self):
        zip_fixture(self.a)
        self.write_rules(self.b, ("x,x,3,,,,one,", "x,x,2,180,,,,two"))
        p=invoke(self.a,self.b)
        self.assertEqual(p.returncode,2,p.stderr)
        self.assertIn("equally specific transfer rules",p.stderr)
        self.assertNotIn("Traceback",p.stderr)
        self.assertEqual(p.stdout,"")

    def test_invalid_zip_has_input_error_without_traceback(self):
        zip_fixture(self.a)
        self.b.write_bytes(b"not a GTFS zip")
        p=invoke(self.a,self.b)
        self.assertEqual(p.returncode,2,p.stderr)
        self.assertIn("zip file",p.stderr.lower())
        self.assertNotIn("Traceback",p.stderr)
        self.assertEqual(p.stdout,"")

    def test_holiday_removed_day_does_not_silently_report_loss(self):
        zip_fixture(self.a);zip_fixture(self.b,exception='week,20261208,2\n')
        r=invoke(self.a,self.b)
        self.assertEqual(r.returncode,2)
        self.assertIn('No active service',r.stderr)

    def test_calendar_date_addition(self):
        zip_fixture(self.a)
        zip_fixture(self.b,exception='week,20261213,1\n')
        self.assertEqual(self.report(day2='2026-12-13')['change'],'same_latest_departure')

    def calendar_fixture(self, path, exceptions, *, weekly=True):
        with ZipFile(path, "w") as z:
            z.writestr("stops.txt", "stop_id,stop_name\na,Origin\nb,Destination\nx,Other\ny,Other endpoint\n")
            z.writestr("trips.txt", "route_id,service_id,trip_id\nR,week,direct\nQ,ambient,other\n")
            z.writestr("stop_times.txt", "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
                       "direct,23:55:00,23:55:00,a,1\ndirect,24:48:00,24:48:00,b,2\n"
                       "other,23:50:00,23:50:00,x,1\nother,23:55:00,23:55:00,y,2\n")
            if weekly:
                z.writestr("calendar.txt", "service_id,monday,tuesday,wednesday,thursday,friday,"
                           "saturday,sunday,start_date,end_date\n"
                           "week,1,1,1,1,1,0,0,20260101,20261231\n"
                           "ambient,1,1,1,1,1,0,0,20260101,20261231\n")
            z.writestr("calendar_dates.txt", "service_id,date,exception_type\n" + exceptions)

    def test_duplicate_service_date_is_an_input_error_in_single_and_batch(self):
        self.calendar_fixture(self.a, "")
        watch = self.root / "watch.csv"
        watch.write_text("id,origin,destination,not_before,arrive_by\njourney,a,b,23:45,25:00\n",
                         encoding="utf-8")
        for first, second in ((1, 2), (2, 1), (1, 1), (2, 2)):
            with self.subTest(first=first, second=second):
                self.calendar_fixture(self.b, f"week,20261208,{first}\nweek,20261208,{second}\n")
                batch = subprocess.run([sys.executable, str(CLI), "batch", "--before", str(self.a),
                    "--after", str(self.b), "--before-date", "2026-12-07", "--after-date", "2026-12-08",
                    "--watchlist", str(watch), "--format", "json", "--minimum-departure-loss", "1"],
                    text=True, capture_output=True)
                for cli, result in (("single", invoke(self.a, self.b)), ("batch", batch)):
                    with self.subTest(cli=cli):
                        self.assertEqual(result.returncode, 2, result.stderr)
                        self.assertIn("Duplicate calendar_dates.txt entry for service_id 'week' on 2026-12-08",
                                      result.stderr)
                        self.assertNotIn("Traceback", result.stderr)
                        self.assertEqual(result.stdout, "")

    def test_distinct_calendar_exception_keys_keep_normal_service_selection(self):
        self.calendar_fixture(self.a, "")
        self.calendar_fixture(self.b, "week,20261208,2\nweek,20261207,1\nambient,20261208,1\n")
        self.assertEqual(self.report()["change"], "lost")
        self.calendar_fixture(self.b, "week,20261208,1\nweek,20261207,1\nambient,20261208,1\n",
                              weekly=False)
        self.assertEqual(self.report()["change"], "same_latest_departure")
        # Like other calendar parsing, the guard audits only the requested date.
        self.calendar_fixture(self.b, "week,20261208,1\nweek,20261207,1\nweek,20261207,2\n")
        self.assertEqual(self.report()["change"], "same_latest_departure")

    def test_choose_latest_departure_and_deadline(self):
        zip_fixture(self.a);zip_fixture(self.b,late_direct=True)
        self.assertEqual(self.report()['latest_departure_delta_seconds'],480)
        self.assertEqual(self.report(limit='24:49')['change'],'same_latest_departure')

if __name__=='__main__':unittest.main()
