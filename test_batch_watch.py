from pathlib import Path
from tempfile import TemporaryDirectory
import io
import csv
import json
import subprocess
import sys
import unittest
from zipfile import ZipFile
from test_last_connection import CLI, zip_fixture, invoke


class BatchWatchTest(unittest.TestCase):
    def setUp(self):
        t=TemporaryDirectory()
        self.addCleanup(t.cleanup)
        root=Path(t.name)
        self.old,self.new,self.watch=[root/n for n in ('old.zip','new.zip','watch.csv')]
        zip_fixture(self.old)
        zip_fixture(self.new, departing='24:13:00')

    def batch(self, rows, *options, optional_columns="transfer_min,transfer_max"):
        header='id,origin,destination,not_before,arrive_by'
        if optional_columns:
            header+=','+optional_columns
        self.watch.write_text(header+'\n'+rows,encoding='utf-8')
        return subprocess.run([sys.executable,str(CLI),'batch','--before',str(self.old),'--after',str(self.new),
            '--before-date','2026-12-07','--after-date','2026-12-08','--watchlist',str(self.watch),*options],
            text=True,capture_output=True)

    def test_matches_standalone_with_union_of_different_windows(self):
        r=self.batch('normal,a,b,23:45,25:00,,\nshort,a,b,24:00,24:25,,\nlong,a,b,23:00,26:00,,\n',
                     '--format','json','--minimum-departure-loss','2')
        self.assertEqual(r.returncode,3,r.stderr)
        result=json.loads(r.stdout)['results']
        self.assertEqual(result[0]['journey'],json.loads(invoke(self.old,self.new).stdout))
        self.assertEqual([x['change'] for x in result],['lost','none','lost'])
        self.assertEqual((result[0]['short_transfer_seconds'],result[0]['required_transfer_seconds']),(60,180))

    def test_csv_fields_and_nonblocking_default(self):
        r=self.batch('normal,a,b,23:45,25:00,,\n','--format','csv')
        self.assertEqual(r.returncode,0,r.stderr)
        row=next(csv.DictReader(io.StringIO(r.stdout)))
        self.assertEqual(row['change'],'lost')
        self.assertEqual(row['before_departure'],'23:55:00')
        self.assertEqual(row['short_transfer_seconds'],'60')
        self.assertNotIn('journey',row)
        self.assertNotIn('after_origin',row)
        self.assertNotIn('after_destination',row)

    def test_input_rejects_duplicate_and_invalid_windows(self):
        for rows in ('dup,a,b,23:45,25:00,,\ndup,a,b,23:45,25:00,,\n','bad,a,b,25:00,23:45,,\n'):
            with self.subTest(rows=rows):
                r=self.batch(rows)
                self.assertEqual(r.returncode,2)
                self.assertFalse(r.stdout)

    def renumber_after(self, mapping, *fixture_args, **fixture_options):
        zip_fixture(self.new, *fixture_args, **fixture_options)
        with ZipFile(self.new) as z:
            files={name:z.read(name) for name in z.namelist()}
        with ZipFile(self.new,'w') as z:
            for name,data in files.items():
                if name in ('stops.txt','stop_times.txt'):
                    raw=list(csv.reader(io.StringIO(data.decode('utf-8'))))
                    i=raw[0].index('stop_id')
                    for row in raw[1:]:
                        row[i]=mapping.get(row[i],row[i])
                    out=io.StringIO()
                    csv.writer(out).writerows(raw)
                    data=out.getvalue().encode('utf-8')
                z.writestr(name,data)

    def test_explicit_after_ids_distinguish_renumber_and_real_loss(self):
        cols='after_origin,after_destination'
        rows='renumber,a,b,23:45,25:00,a2,b2\n'
        self.renumber_after({'a':'a2','b':'b2'})
        r=self.batch(rows,'--format','json','--minimum-departure-loss','2',optional_columns=cols)
        self.assertEqual(r.returncode,0,r.stderr)
        row=json.loads(r.stdout)['results'][0]
        self.assertEqual((row['origin'],row['destination'],row['after_origin'],row['after_destination']),('a','b','a2','b2'))
        self.assertEqual(row['change'],'same_latest_departure')
        self.assertEqual(row['departure_delta_seconds'],0)
        self.renumber_after({'a':'a2','b':'b2'},departing='24:13:00')
        r=self.batch(rows,'--format','json','--minimum-departure-loss','2',optional_columns=cols)
        self.assertEqual(r.returncode,3,r.stderr)
        self.assertEqual(json.loads(r.stdout)['results'][0]['change'],'lost')

    def test_aliases_are_explicit_and_missing_before_or_after_ids_are_errors(self):
        self.renumber_after({'a':'a2'})
        for rows,columns,missing in (
            ('missing,a,b,23:45,25:00\n','','a'),
            ('bad-old,a2,b,23:45,25:00,a2\n','after_origin','a2'),
            ('bad-new,a,b,23:45,25:00,wrong\n','after_origin','wrong'),
        ):
            with self.subTest(rows=rows):
                r=self.batch(rows,optional_columns=columns)
                self.assertEqual(r.returncode,2,r.stderr)
                self.assertIn(f"Stop {missing!r} not in the feed",r.stderr)
                self.assertFalse(r.stdout)

    def test_after_ids_are_resolved_per_row_and_exported_even_if_first_has_no_override(self):
        self.renumber_after({'a':'a2'})
        r=self.batch('legacy,x,b,23:45,25:00,\nnew,a,b,23:45,25:00, a2 \n',
                     '--format','csv',optional_columns='after_origin')
        self.assertEqual(r.returncode,0,r.stderr)
        first,second=list(csv.DictReader(io.StringIO(r.stdout)))
        self.assertEqual((first['after_origin'],first['after_destination']),('x','b'))
        self.assertEqual((second['after_origin'],second['after_destination']),('a2','b'))

    def test_batch_cache_distinguishes_distinct_after_endpoints(self):
        self.renumber_after({'a':'a2'})
        r=self.batch('mapped,a,b,23:45,25:00,a2\nother,a,b,23:45,25:00,x\n',
                     '--format','json',optional_columns='after_origin')
        self.assertEqual(r.returncode,0,r.stderr)
        mapped,other=json.loads(r.stdout)['results']
        self.assertEqual(mapped['change'],'same_latest_departure')
        self.assertNotEqual(mapped['journey'],other['journey'])

    def test_checked_after_station_expands_to_routable_platform(self):
        self.renumber_after({'a':'a2'})
        self.set_after_location_types(
            'stop_id,stop_name,parent_station,location_type\n'
            'a2,Origin platform,station-a,0\n'
            'station-a,Origin station,,1\n'
            'x,Interchange,,0\n'
            'b,Destination,,0\n')
        r=self.batch('station,a,b,23:45,25:00,station-a\n',
                     '--format','json','--minimum-departure-loss','2',
                     optional_columns='after_origin')
        self.assertEqual(r.returncode,0,r.stderr)
        row=json.loads(r.stdout)['results'][0]
        self.assertEqual(row['change'],'same_latest_departure')
        self.assertEqual(row['after_origin'],'station-a')
        self.assertEqual(row['journey']['after']['latest_journey'][0]['from'],'a2')

    def set_after_location_types(self,stops):
        with ZipFile(self.new) as z:
            entries={name:z.read(name) for name in z.namelist()}
        entries['stops.txt']=stops.encode('utf-8')
        with ZipFile(self.new,'w') as z:
            for name,data in entries.items():
                z.writestr(name,data)

    def test_nonrouting_after_override_is_input_error_not_loss(self):
        zip_fixture(self.new)
        self.set_after_location_types(
            'stop_id,stop_name,parent_station,location_type\n'
            'a,Origin,,0\nx,Interchange,,0\nb,Destination,,0\n'
            'station,Station identifier,,1\n'
            'entrance,Station entrance,station,2\n'
            'node,Station pathway node,station,3\n'
            'boarding,Boarding area,a,4\n')
        for field in ('after_origin','after_destination'):
            for stop,kind in (('entrance',2),('node',3),('boarding',4)):
                with self.subTest(field=field,stop=stop):
                    r=self.batch(f'first,a,b,23:45,25:00,\ninvalid,a,b,23:45,25:00,{stop}\n',
                                 '--format','csv','--minimum-departure-loss','2',
                                 optional_columns=field)
                    self.assertEqual(r.returncode,2,r.stderr)
                    self.assertIn(f"{field} stop {stop!r}",r.stderr)
                    self.assertIn(f"GTFS location_type {str(kind)!r}",r.stderr)
                    self.assertFalse(r.stdout)

    def test_user_demo_renders_text(self):
        demo = CLI.with_name("demo.py")
        import os
        env={**os.environ, "PYTHONIOENCODING": "cp1252"}
        r=subprocess.run([sys.executable,str(demo)],text=True,capture_output=True,env=env,encoding="cp1252")
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertIn("Last scheduled journey: lost",r.stdout)
        self.assertIn(" -> ",r.stdout)
        self.assertIn("60s available, 180s needed",r.stdout)

    def test_threshold_and_same_query_with_two_labels(self):
        zip_fixture(self.old); zip_fixture(self.new,late_direct=True)
        r=self.batch('first,a,b,23:45,25:00,,\nsecond,a,b,23:45,25:00,,\n','--format','json','--minimum-departure-loss','2')
        self.assertEqual(r.returncode,0,r.stderr)
        result=json.loads(r.stdout)['results']
        self.assertEqual(result[0]['journey'],result[1]['journey'])
        self.assertEqual([z['id'] for z in result],['first','second'])

if __name__=='__main__':
    unittest.main()
