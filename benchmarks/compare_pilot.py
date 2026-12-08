"""Benchmark batch vs the unmodified single-journey pilot with complete JSON object equivalence."""
import argparse
import csv
import json
from pathlib import Path
import subprocess
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
def output(cli, options):
    return json.loads(subprocess.run([sys.executable,str(cli),*options],
                                     check=True,capture_output=True,text=True).stdout)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for s in ("before","after","before-date","after-date","watchlist"):
        parser.add_argument("--"+s,required=True)
    args=parser.parse_args()
    shared=[p for f in ("before","after","before_date","after_date") for p in ("--"+f.replace("_","-"),getattr(args,f))]
    with open(args.watchlist,encoding="utf-8-sig",newline="") as f:
        queries=list(csv.DictReader(f))
    start=perf_counter()
    batch=output(ROOT/"last_connection.py",["batch",*shared,"--watchlist",args.watchlist,"--format","json"])["results"]
    seconds_batch=perf_counter()-start
    start=perf_counter()
    for query,result in zip(queries,batch,strict=True):
        flags=[p for f in ("origin","destination","not_before","arrive_by","transfer_min","transfer_max") if query.get(f)
               for p in ("--"+f.replace("_","-"),query[f])]
        old=output(ROOT/"benchmarks/pilot_baseline.py",[*shared,*flags])
        assert result["id"]==query["id"] and result["journey"]==old, query["id"]
    seconds_baseline=perf_counter()-start
    print(json.dumps({"journeys":len(queries),"results_identical":True,
          "baseline_seconds":round(seconds_baseline,3),"batch_seconds":round(seconds_batch,3),
          "speedup":round(seconds_baseline/seconds_batch,2),
          "scope":"Local warm-cache CLI wall time; speedup over the included single-query pilot, not third-party routers.",
          "changes":{r["id"]:r["change"] for r in batch}},indent=2))

if __name__=="__main__":
    main()
