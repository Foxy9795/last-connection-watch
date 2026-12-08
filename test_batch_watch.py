from pathlib import Path
from tempfile import TemporaryDirectory
import io
import csv
import json
import subprocess
import sys
import unittest
from test_last_connection import CLI, zip_fixture, invoke


class BatchWatchTest(unittest.TestCase):
    def setUp(self):
        t=TemporaryDirectory()
        self.addCleanup(t.cleanup)
        root=Path(t.name)
        self.old,self.new,self.watch=[root/n for n in ('old.zip','new.zip','watch.csv')]
        zip_fixture(self.old)
        zip_fixture(self.new, departing='24:13:00')

    def batch(self, rows, *options):
        self.watch.write_text('id,origin,destination,not_before,arrive_by,transfer_min,transfer_max\n'+rows,encoding='utf-8')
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

    def test_input_rejects_duplicate_and_invalid_windows(self):
        for rows in ('dup,a,b,23:45,25:00,,\ndup,a,b,23:45,25:00,,\n','bad,a,b,25:00,23:45,,\n'):
            with self.subTest(rows=rows):
                r=self.batch(rows)
                self.assertEqual(r.returncode,2)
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
