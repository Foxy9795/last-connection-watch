"""Read a CSV watchlist and compare scheduled travel on a single pair of service days."""
import argparse
import csv
from datetime import date
import json
from pathlib import Path
from zipfile import BadZipFile

from last_connection import compare, compute, load_feed, sec


REQUIRED = ("id","origin","destination","not_before","arrive_by")
MAX_JOURNEYS = 1_000


def read_watchlist(path):
    if path.stat().st_size > 1_000_000:
        raise ValueError("watchlist exceeds 1 MB")
    with path.open(encoding="utf-8-sig",newline="") as f:
        reader=csv.DictReader(f)
        if not reader.fieldnames or not set(REQUIRED).issubset(reader.fieldnames):
            raise ValueError("watchlist requires "+", ".join(REQUIRED))
        if len(reader.fieldnames)!=len(set(reader.fieldnames)):
            raise ValueError("watchlist repeats a column header")
        result={}
        for row in reader:
            if len(result)>=MAX_JOURNEYS:
                raise ValueError(f"watchlist exceeds {MAX_JOURNEYS} journeys")
            if any(not row.get(k,"") or not row[k].strip() for k in REQUIRED):
                raise ValueError(f"row {reader.line_num}: missing required value")
            name,origin,destination=(row[k].strip() for k in REQUIRED[:3])
            if name in result:
                raise ValueError(f"row {reader.line_num}: duplicate ID {name!r}")
            start,end=map(sec,(row["not_before"],row["arrive_by"]))
            floor,ceiling=map(int,(row.get("transfer_min") or "3",row.get("transfer_max") or "45"))
            if start>end or not 0<=floor<=ceiling<=240:
                raise ValueError(f"row {reader.line_num}: invalid time window or transfer bounds")
            result[name]=(origin,destination,start,end,floor*60,ceiling*60)
        if not result:
            raise ValueError("watchlist is empty")
        return result


def run(before,after,dates,watchlist):
    start=min(v[2] for v in watchlist.values())
    end=max(v[3] for v in watchlist.values())
    paths=(before,after)
    feeds=[load_feed(p,d,start,end) for p,d in zip(paths,dates)]
    done={}
    result=[]
    for name,journey in watchlist.items():
        if journey not in done:
            done[journey]=compare([compute(p,d,*journey,feed=feed)
                for p,d,feed in zip(paths,dates,feeds)])
        report=done[journey]
        old,new=report["before"]["latest_journey"],report["after"]["latest_journey"]
        near=report["after"]["closest_short_same_stop_transfer"]
        result.append({"id":name,"origin":journey[0],"destination":journey[1],
                       "change":report["change"],"departure_delta_seconds":report["latest_departure_delta_seconds"],
                       "before_departure":old[0]["depart"] if old else None,
                       "after_departure":new[0]["depart"] if new else None,
                       "before_arrival":old[-1]["arrive"] if old else None,
                       "after_arrival":new[-1]["arrive"] if new else None,
                       "short_transfer_seconds":near["wait_seconds"] if near else None,
                       "required_transfer_seconds":near["required_seconds"] if near else None,
                       "journey":report})
    return result


def main(argv=None):
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--before",required=True,type=Path)
    ap.add_argument("--after",required=True,type=Path)
    ap.add_argument("--before-date",required=True,type=date.fromisoformat)
    ap.add_argument("--after-date",required=True,type=date.fromisoformat)
    ap.add_argument("--watchlist",required=True,type=Path)
    ap.add_argument("--minimum-departure-loss",type=int,metavar="MINUTES",
                    help="exit 3 if a journey disappears or leaves this many minutes earlier")
    ap.add_argument("--format",choices=("json","csv","text"),default="text")
    args=ap.parse_args(argv)
    if args.minimum_departure_loss is not None and args.minimum_departure_loss<1:
        ap.error("--minimum-departure-loss must be positive")
    try:
        report=run(args.before,args.after,(args.before_date,args.after_date),read_watchlist(args.watchlist))
    except (ValueError, OSError, KeyError, BadZipFile, csv.Error) as exc:
        ap.error(str(exc))
    if args.format=="json":
        print(json.dumps({"results":report,"scope":report[0]["journey"]["limits"]},indent=2))
    elif args.format=="csv":
        import sys
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")
        fields=[f for f in report[0] if f!="journey"]
        writer=csv.DictWriter(sys.stdout,fieldnames=fields,lineterminator="\n",extrasaction="ignore")
        writer.writeheader()
        writer.writerows(report)
    else:
        for r in report:
            print(f'{r["id"]}: {r["change"]} ({r["before_departure"] or "none"} -> {r["after_departure"] or "none"})')
            if r["short_transfer_seconds"] is not None:
                print(f'  Closest short transfer: {r["short_transfer_seconds"]}s available; {r["required_transfer_seconds"]}s required.')
        print(report[0]["journey"]["limits"])
    loss=args.minimum_departure_loss
    if loss is not None and any(r["change"]=="lost" or
            (r["departure_delta_seconds"] is not None and r["departure_delta_seconds"]<=-loss*60) for r in report):
        return 3
    return 0
