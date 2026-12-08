"""Compare the last scheduled direct or one-transfer journey in two GTFS feeds."""
from __future__ import annotations

import argparse
import csv
import io
import json
from collections import defaultdict
from datetime import date
from zipfile import BadZipFile, ZipFile


def sec(t):
    h,m,s=map(int,t.split(":")) if t.count(":")==2 else (*map(int,t.split(":")),0)
    if not (0<=h<48 and 0<=m<60 and 0<=s<60):
        raise ValueError("GTFS time must be between 00:00 and 47:59:59")
    return h*3600+m*60+s


def time_text(s):
    return f"{s//3600:02d}:{s//60%60:02d}:{s%60:02d}"


def rows(z, filename, optional=False):
    if optional and filename not in z.namelist():
        return
    with z.open(filename) as stream:
        yield from csv.DictReader(io.TextIOWrapper(stream,encoding="utf-8-sig",newline=""))


def service(z, day):
    d=day.strftime("%Y%m%d")
    weekday=("monday","tuesday","wednesday","thursday","friday","saturday","sunday")[day.weekday()]
    active={r["service_id"] for r in rows(z,"calendar.txt",True)
            if r["start_date"]<=d<=r["end_date"] and r[weekday]=="1"}
    for r in rows(z,"calendar_dates.txt",True):
        if r["date"]==d:
            if r["exception_type"]=="1": active.add(r["service_id"])
            elif r["exception_type"]=="2": active.discard(r["service_id"])
    return active


def aboard(r, kind):
    return r.get(kind,"") in ("","0")


def load_feed(path, day, after, latest):
    """Read expensive GTFS tables once for a batch, not once per journey."""
    with ZipFile(path) as z:
        stops={r["stop_id"]:r for r in rows(z,"stops.txt")}
        active=service(z,day)
        if not active: raise ValueError(f"No active service in the feed on {day}")
        freq={r["trip_id"] for r in rows(z,"frequencies.txt",True)}
        trips={r["trip_id"]:r["route_id"] for r in rows(z,"trips.txt")
               if r["service_id"] in active and r["trip_id"] not in freq}
        rules=defaultdict(list)
        for r in rows(z,"transfers.txt",True):
            if r.get("from_stop_id") and r.get("from_stop_id")==r.get("to_stop_id"):
                rules[r["from_stop_id"]].append(r)
        grouped=defaultdict(list)
        for r in rows(z,"stop_times.txt"):
            if r["trip_id"] not in trips:
                continue
            arr=sec(r["arrival_time"]) if r.get("arrival_time") else None
            dep=sec(r["departure_time"]) if r.get("departure_time") else None
            if any(t is not None and after<=t<=latest for t in (arr,dep)):
                grouped[r["trip_id"]].append((int(r["stop_sequence"]),r["stop_id"],arr,dep,
                    aboard(r,"pickup_type"),aboard(r,"drop_off_type")))
        return stops,trips,rules,[ (trip,sorted(st)) for trip,st in grouped.items() ],len(freq)


def transfer_specificity(rule):
    """GTFS orders by trip selector count, then by cross-side route selectors."""
    trips = routes = 0
    for prefix in ("from", "to"):
        if rule.get(prefix + "_trip_id"):
            trips += 1
        elif rule.get(prefix + "_route_id"):
            routes += 1
    return trips, routes


def compute(path, day, origin, destination, after, latest, transfer_min, transfer_max, *, feed=None):
    stops,trips,rules,grouped,frequencies=feed if feed is not None else load_feed(path,day,after,latest)
    if origin==destination: raise ValueError("Origin and destination must be different")
    children=defaultdict(set)
    for sid, row in stops.items():
        if row.get("parent_station"):
            children[row["parent_station"]].add(sid)
    def cluster(stop):
        if stop not in stops: raise ValueError(f"Stop {stop!r} not in the feed")
        return {stop,*children[stop]}
    origins=cluster(origin); destinations=cluster(destination)
    if origins & destinations: raise ValueError("Origin and destination station sets overlap")
    outgoing=defaultdict(list); incoming=defaultdict(list); direct=[]
    origin_routes=set(); dest_routes=set()
    def leg(t,a,b,depart,arrive):
        return {"trip":t,"route":trips[t],"from":a,"to":b,"depart":depart,"arrive":arrive}
    for trip,st in grouped:
        found_origin=None
        upstream=[]
        for _,sid,arr,dep,pickup,dropoff in st:
            if not any(t is not None and after<=t<=latest for t in (arr,dep)): continue
            if arr is not None and after<=arr<=latest and dropoff:
                if found_origin and arr>=found_origin[1]:
                    a=leg(trip,found_origin[0],sid,found_origin[1],arr)
                    if sid in destinations: direct.append([a])
                    else: outgoing[sid].append(a)
                if sid in destinations:
                    dest_routes.add(trips[trip])
                    for f,d in upstream:
                        if arr>=d: incoming[f].append(leg(trip,f,sid,d,arr))
            if dep is not None and dep<=latest and pickup:
                if sid in origins and dep>=after:
                    found_origin=(sid,dep)
                    origin_routes.add(trips[trip])
                upstream.append((sid,dep))
    def gap_result(a,b,s,gap):
        matching=[]
        for stop in set((s,stops[s].get("parent_station",""))):
            for rule in rules[stop]:
                if any(rule.get(k) not in ("",None,val) for k,val in
                       (("from_route_id",a["route"]),("to_route_id",b["route"]),
                       ("from_trip_id",a["trip"]),("to_trip_id",b["trip"]))): continue
                matching.append((transfer_specificity(rule),int(stop==s),rule))
        if matching:
            precedence=max((k,j) for k,j,_ in matching)
            rs=[r for k,j,r in matching if (k,j)==precedence]
            if len(rs) != 1:
                raise ValueError(f"equally specific transfer rules at {s!r} for {a['trip']!r} to {b['trip']!r}")
            rule = rs[0]
            if rule.get("transfer_type")=="3": return "forbidden_by_feed", None
            transfer_rule=int(rule.get("min_transfer_time") or 0) if rule.get("transfer_type")=="2" else 0
        else: transfer_rule=0
        required=max(transfer_min,transfer_rule)
        if gap<0: return "departed_before_arrival", required
        if gap<required: return "below_transfer_minimum", required
        if gap>transfer_max: return "above_transfer_maximum", required
        return "accepted",required
    candidates=direct; near=None
    for stop in outgoing.keys() & incoming.keys():
        for a in outgoing[stop]:
            for b in incoming[stop]:
                if a["trip"]==b["trip"]: continue
                gap=b["depart"]-a["arrive"]
                reason,required=gap_result(a,b,stop,gap)
                if reason=="accepted":
                    candidates.append([a,b])
                elif reason=="below_transfer_minimum":
                    key=(required-gap, -a["depart"], a["trip"], b["trip"])
                    if near is None or key < near[0]: near=(key,a,b,gap,required)
    rank=lambda legs:(legs[0]["depart"],-legs[-1]["arrive"],-len(legs),tuple(x["trip"] for x in legs))
    best=max(candidates,key=rank,default=None)
    def display(l):
        return {**l,"from_name":stops[l["from"]]["stop_name"],"to_name":stops[l["to"]]["stop_name"],
                "depart":time_text(l["depart"]),"arrive":time_text(l["arrive"])}
    return {"service_date":day.isoformat(),"itinerary_count":len(candidates),
            "origin_routes_in_window":sorted(origin_routes),"destination_routes_in_window":sorted(dest_routes),
            "latest_journey":[display(l) for l in best] if best else None,
            "closest_short_same_stop_transfer":(
                {"first_leg":display(near[1]),"second_leg":display(near[2]),
                 "wait_seconds":near[3],"required_seconds":near[4]}
                if near and not best else None),
            "excluded_frequency_count":frequencies}


def compare(reports):
    a,b=reports
    j1,j2=(r["latest_journey"] for r in reports)
    delta=(sec(j2[0]["depart"])-sec(j1[0]["depart"])) if j1 and j2 else None
    result=("lost" if j1 and not j2 else "gained" if j2 and not j1 else "none" if not j1
            else "earlier" if delta<0 else "later" if delta>0 else "same_latest_departure")
    return {"change":result,"latest_departure_delta_seconds":delta,
        "limits":"Published schedules only; direct or one transfer at the same stop ID; not live travel advice.",
        "before":a,"after":b}


def main():
    import sys
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    if sys.argv[1:2]==["batch"]:
        from batch_watch import main as batch_main
        return batch_main(sys.argv[2:])
    ap=argparse.ArgumentParser(description=__doc__)
    for key, kw in {"before":{},"after":{},"before-date":{"type":date.fromisoformat},
                    "after-date":{"type":date.fromisoformat},"origin":{},"destination":{},
                    "not-before":{"type":sec},"arrive-by":{"type":sec}}.items():
        ap.add_argument("--"+key,required=True,**kw)
    ap.add_argument("--transfer-min",type=int,default=3,help="minimum same-stop wait in minutes")
    ap.add_argument("--transfer-max",type=int,default=45,help="maximum same-stop wait in minutes")
    ap.add_argument("--format", choices=("json","text"), default="json")
    args=ap.parse_args()
    if args.not_before>args.arrive_by or not 0<=args.transfer_min<=args.transfer_max:
        ap.error("invalid time window or transfer bounds")
    reports=[]
    try:
        for p,d in ((args.before,args.before_date),(args.after,args.after_date)):
            reports.append(compute(p,d,args.origin,args.destination,args.not_before,args.arrive_by,
                                   args.transfer_min*60,args.transfer_max*60))
    except (ValueError, OSError, KeyError, BadZipFile, csv.Error) as exc:
        ap.error(str(exc))
    report=compare(reports)
    if args.format=="json":
        print(json.dumps(report,indent=2))
    else:
        print(f"Last scheduled journey: {report['change'].replace('_',' ')}")
        for label, q in (("Before",report["before"]),("After",report["after"])):
            print(f"{label} ({q['service_date']}):")
            if q["latest_journey"]:
                for l in q["latest_journey"]:
                    print(f"  {l['depart']} {l['from_name']} -> {l['arrive']} {l['to_name']} ({l['route']})")
            else:
                print("  No compatible journey in this window.")
                if (n:=q["closest_short_same_stop_transfer"]):
                    print(f"  Closest short transfer at {n['first_leg']['to_name']}: {n['wait_seconds']}s available, {n['required_seconds']}s needed.")
        print(report["limits"])


if __name__=="__main__": raise SystemExit(main())
