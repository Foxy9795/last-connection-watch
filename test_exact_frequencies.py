import csv
from datetime import date
from io import StringIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from batch_watch import run
from last_connection import compute, load_feed, sec


DAY = date(2026,12,7)
NEXT = date(2026,12,8)
STOPS = [
    ("a","Origin"),("x","Transfer"),("b","Destination"),("z","Extra"),
]
A_TIMES = [
    ("A","05:05:00","05:07:00","a",1,0,0),
    ("A","05:27:00","05:29:00","x",2,0,0),
]
B_TIMES = [
    ("B","07:45:00","07:45:00","x",1,0,0),
    ("B","08:05:00","08:05:00","b",2,0,0),
]
EXACT_WINDOWS = [
    ("A","23:55:00","24:34:59",1200,1),
    ("A","24:35:00","24:54:59",1200,1),
    ("B","24:40:00","24:59:59",600,1),
]
CALENDAR = [("both",1,1,0,0,0,0,0,"20261207","20261208"),
            ("other",0,1,0,0,0,0,0,"20261207","20261208")]


def write_feed(path, trips, stop_times, *, windows=None, transfers=(), dates=()):
    def add(zip_file, name, header, all_rows):
        body = StringIO(newline="")
        out = csv.writer(body,lineterminator="\n")
        out.writerow(header.split(","))
        out.writerows(all_rows)
        zip_file.writestr(name,body.getvalue())

    with ZipFile(path,"w") as z:
        add(z,"stops.txt","stop_id,stop_name",STOPS)
        add(z,"calendar.txt","service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date",CALENDAR)
        add(z,"calendar_dates.txt","service_id,date,exception_type",dates)
        add(z,"trips.txt","trip_id,route_id,service_id",trips)
        add(z,"stop_times.txt","trip_id,arrival_time,departure_time,stop_id,stop_sequence,pickup_type,drop_off_type",stop_times)
        add(z,"transfers.txt","from_stop_id,to_stop_id,transfer_type,min_transfer_time,from_trip_id,to_trip_id",transfers)
        if windows is not None:
            add(z,"frequencies.txt","trip_id,start_time,end_time,headway_secs,exact_times",windows)


def report(path, *, day=DAY, origin="a", destination="b", start="23:54", end="25:00"):
    return compute(path,day,origin,destination,sec(start),sec(end),180,2700)


class ExactFrequencyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.exact = root / "compressed.zip"
        self.scheduled = root / "enumerated.zip"
        self.trips = [("A","R1","both"),("B","R2","both"),("ordinary","R3","both")]
        base = [("ordinary","23:58:00","23:58:00","a",1,0,0),
                ("ordinary","24:55:00","24:55:00","b",2,0,0)]
        # Independent expected oracle: arrival/departure for each run is
        # written out as actual stop times, not expanded with product code.
        scheduled_times = [
            ("A0","23:53:00","23:55:00","a",1,0,0),("A0","24:15:00","24:17:00","x",2,0,0),
            ("A1","24:13:00","24:15:00","a",1,0,0),("A1","24:35:00","24:37:00","x",2,0,0),
            ("A2","24:33:00","24:35:00","a",1,0,0),("A2","24:55:00","24:57:00","x",2,0,0),
            ("B0","24:40:00","24:40:00","x",1,0,0),("B0","25:00:00","25:00:00","b",2,0,0),
            ("B1","24:50:00","24:50:00","x",1,0,0),("B1","25:10:00","25:10:00","b",2,0,0),
        ]
        schedule_trips = [("A0","R1","both"),("A1","R1","both"),("A2","R1","both"),
                          ("B0","R2","both"),("B1","R2","both"),self.trips[-1]]
        self.base = base
        write_feed(self.exact,self.trips,[*reversed(A_TIMES+B_TIMES),*base],windows=EXACT_WINDOWS)
        write_feed(self.scheduled,schedule_trips,scheduled_times+base)

    def test_matches_enumerated_timetable_and_batch(self):
        first,second = report(self.exact),report(self.scheduled)
        self.assertEqual(first["service_date"],DAY.isoformat())
        self.assertEqual([a["trip"] for a in first["latest_journey"]],["A","B"])
        self.assertEqual([a["depart"] for a in first["latest_journey"]],["24:15:00","24:40:00"])
        self.assertEqual([a["arrive"] for a in first["latest_journey"]],["24:35:00","25:00:00"])
        for a,b in zip(first["latest_journey"],second["latest_journey"]):
            self.assertEqual(a,{**b,"trip":b["trip"][0]})
        self.assertEqual(first["itinerary_count"],second["itinerary_count"])
        self.assertEqual(first["excluded_frequency_count"],0)
        watchlist = {
            "main":("a","b",sec("23:54"),sec("25:00"),180,2700),
            "arrival_excluded":("a","b",sec("24:14"),sec("24:59:59"),180,2700),
            "transfer-leg":("x","b",sec("24:40"),sec("25:00"),180,2700),
        }
        rows = run(self.exact,self.scheduled,(DAY,DAY),watchlist)
        self.assertEqual([x["change"] for x in rows],["same_latest_departure","none","same_latest_departure"])
        for row,args in zip(rows,watchlist.values()):
            self.assertEqual(row["journey"]["before"],compute(self.exact,DAY,*args))

    def test_end_exclusive_and_different_dwell_offsets(self):
        feed = load_feed(self.exact,DAY,sec("23:00"),sec("26:00"))
        groups = dict(feed[3])
        self.assertEqual(sorted(run[1] for run in groups if isinstance(run,tuple) and run[0]=="A"),
                         list(map(sec,["23:55","24:15","24:35"])))
        self.assertEqual(sorted(run[1] for run in groups if isinstance(run,tuple) and run[0]=="B"),
                         list(map(sec,["24:40","24:50"])))
        first,second = groups[("A",sec("23:55"))]
        self.assertEqual(first[2:4],(sec("23:53"),sec("23:55")))
        self.assertEqual(second[2:4],(sec("24:15"),sec("24:17")))
        self.assertIsNone(report(self.exact,origin="x",start="25:00",end="26:00")["latest_journey"])

    def test_valid_nonaligned_ends_and_touching_intervals(self):
        write_feed(self.exact,self.trips,A_TIMES+B_TIMES+self.base,windows=[
            ("A","23:55:00","24:34:59",1200,1),
            ("A","24:34:59","24:54:58",1200,1),
            ("B","24:40:00","24:59:59",600,1),
        ])
        groups = dict(load_feed(self.exact,DAY,sec("23:00"),sec("26:00"))[3])
        self.assertEqual(sorted(run[1] for run in groups if isinstance(run,tuple) and run[0]=="A"),
                         list(map(sec,["23:55","24:15","24:34:59"])))

    def test_exact_end_aligned_to_headway_fails_closed(self):
        for end in ["24:15:00","24:35:00"]:
            with self.subTest(end=end):
                write_feed(self.exact,self.trips,A_TIMES+B_TIMES+self.base,
                           windows=[("A","23:55:00",end,1200,1)])
                with self.assertRaisesRegex(ValueError,"end_time aligned to headway"):
                    report(self.exact)

    def test_dense_exact_transfer_exceeds_real_default_pair_cap(self):
        # 600 * 600 pairs at a common stop from only 2,400 retained rows.
        trips = [("A","R1","both"),("B","R2","both")]
        stop_times = [("A","00:00:00","00:00:00","a",1,0,0),
                      ("A","00:00:01","00:00:01","x",2,0,0),
                      ("B","00:00:00","00:00:00","x",1,0,0),
                      ("B","00:00:01","00:00:01","b",2,0,0)]
        write_feed(self.exact,trips,stop_times,windows=[
            ("A","00:00:00","00:19:59",2,1),("B","00:00:00","00:19:59",2,1),
        ])
        loaded = load_feed(self.exact,DAY,sec("00:00"),sec("00:20"))
        self.assertEqual(sum(len(events) for _,events in loaded[3]),2400)
        with self.assertRaisesRegex(ValueError,"transfer combinations exceed"):
            report(self.exact,start="00:00",end="00:20")

    def test_transfer_rules_apply_to_public_template_id(self):
        write_feed(self.exact,self.trips,A_TIMES+B_TIMES+self.base,windows=EXACT_WINDOWS,
                   transfers=[("x","x",3,"","A","B")])
        best = report(self.exact)["latest_journey"]
        self.assertEqual([leg["trip"] for leg in best],["ordinary"])
        write_feed(self.exact,self.trips,A_TIMES+B_TIMES,windows=EXACT_WINDOWS,
                   transfers=[("x","x",2,600,"A","B")])
        result = report(self.exact,start="24:14")
        self.assertIsNone(result["latest_journey"])
        self.assertEqual(result["closest_short_same_stop_transfer"]["wait_seconds"],300)
        self.assertEqual(result["closest_short_same_stop_transfer"]["required_seconds"],600)

    def test_distinct_runs_of_same_template_can_connect(self):
        stops = [("loop","00:00:00","00:00:00","x",1,0,0),
                 ("loop","00:02:00","00:02:00","b",2,0,0),
                 ("loop","00:04:00","00:04:00","a",3,0,0),
                 ("loop","00:06:00","00:06:00","x",4,0,0)]
        write_feed(self.exact,[("loop","R1","both")],stops,
                   windows=[("loop","24:00:00","24:19:59",600,1)])
        best = report(self.exact,start="24:00",end="24:15")["latest_journey"]
        self.assertEqual([x["trip"] for x in best],["loop","loop"])
        self.assertEqual([x["depart"] for x in best],["24:04:00","24:10:00"])

    def test_do_not_let_self_transfer_inflate_itinerary_count(self):
        stops = [("run","00:00:00","00:00:00","a",1,0,0),
                 ("run","00:05:00","00:10:00","x",2,0,0),
                 ("run","00:15:00","00:15:00","b",3,0,0)]
        write_feed(self.exact,[("run","R1","both")],stops,
                   windows=[("run","24:00:00","24:19:59",1200,1)])
        result = report(self.exact,start="24:00")
        self.assertEqual(result["itinerary_count"],1)
        self.assertEqual(len(result["latest_journey"]),1)

    def test_non_exact_never_schedules_and_counts_unique_exclusion(self):
        trips = self.trips+[("inactive","R9","other")]
        freqs = [("A","23:55:00","24:35:00",1200,""),
                 ("A","24:35:00","24:55:00",1200,0),
                 ("inactive","00:00:00","01:00:00",600,0),
                 *[x for x in EXACT_WINDOWS if x[0]=="B"]]
        write_feed(self.exact,trips,A_TIMES+B_TIMES+self.base,windows=freqs)
        result = report(self.exact)
        self.assertEqual(result["excluded_frequency_count"],2)
        self.assertEqual([leg["trip"] for leg in result["latest_journey"]],["ordinary"])

    def test_active_service_date_controls_overnight_and_inactive_exact_exclusion(self):
        trips = [("A","R1","other"),("B","R2","both")]
        write_feed(self.exact,trips,A_TIMES+B_TIMES,windows=EXACT_WINDOWS)
        first = report(self.exact,day=DAY)
        second = report(self.exact,day=NEXT)
        self.assertIsNone(first["latest_journey"])
        self.assertEqual(first["excluded_frequency_count"],0)
        self.assertEqual(second["latest_journey"][0]["depart"],"24:15:00")
        self.assertEqual(second["service_date"],NEXT.isoformat())

    def test_fail_closed_for_ambiguous_and_malformed_exact_records(self):
        for windows,error in [
            ([("no-trip","01:00:00","02:00:00",900,1)],"unknown trip"),
            ([("A","23:55:00","24:35:00",1200,0),EXACT_WINDOWS[0]],"mixed"),
            ([("A","23:55:00","24:35:00",1200,2)],"invalid exact_times"),
            ([("A","23:55:00","24:35:00",0,1)],"invalid exact-frequency interval"),
            ([("A","23:55","24:35:00",1200,1)],"invalid exact-frequency start_time"),
            ([("A","24:35:00","23:55:00",1200,1)],"invalid exact-frequency interval"),
            ([("A","24:33:00","24:45:00",1200,1),EXACT_WINDOWS[0]],"overlapping"),
            ([("A","00:00:00","00:59:59",1200,1)],"negative shifted time"),
        ]:
            with self.subTest(windows=windows):
                write_feed(self.exact,self.trips,A_TIMES+B_TIMES+self.base,windows=windows)
                with self.assertRaisesRegex(ValueError,error):
                    report(self.exact)
        for rows,error in [
            (B_TIMES,"missing or incomplete"),
            ([A_TIMES[0],("A","05:04:00","05:10:00","x",2,0,0)],"time order"),
            ([A_TIMES[0],("A","05:27:00","05:29:00","x",1,0,0)],"stop sequence"),
            ([A_TIMES[0],("A","","05:29:00","x",2,0,0)],"arrival_time"),
        ]:
            with self.subTest(rows=rows):
                write_feed(self.exact,self.trips,rows,windows=[EXACT_WINDOWS[0]])
                with self.assertRaisesRegex(ValueError,error):
                    report(self.exact)
        for kind in ("4","5"):
            write_feed(self.exact,self.trips,A_TIMES+B_TIMES,windows=EXACT_WINDOWS,
                       transfers=[("","",kind,"","A","B")])
            with self.assertRaisesRegex(ValueError,"linked-trip transfers"):
                report(self.exact)

    def test_clip_before_expansion_and_bound_exact_transfer_pair_work(self):
        simple = [("fast","00:00:00","00:00:00","a",1,0,0),
                  ("fast","00:00:01","00:00:01","b",2,0,0)]
        write_feed(self.exact,[("fast","R1","both")],simple,
                   windows=[("fast","00:00:00","47:59:59",2,1)])
        with patch("last_connection.MAX_EXACT_STOP_EVENTS",10):
            self.assertEqual(report(self.exact,start="24:00:00",end="24:00:01")["itinerary_count"],1)
            with self.assertRaisesRegex(ValueError,"stop-event limit"):
                report(self.exact,start="00:00",end="47:59:59")
        write_feed(self.exact,self.trips,A_TIMES+B_TIMES+self.base,windows=EXACT_WINDOWS)
        with patch("last_connection.MAX_EXACT_PAIR_CHECKS",4):
            with self.assertRaisesRegex(ValueError,"transfer combinations"):
                report(self.exact,end="25:59")


if __name__ == "__main__":
    unittest.main()
