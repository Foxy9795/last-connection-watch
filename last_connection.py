"""Compare the last scheduled direct or one-transfer journey in two GTFS feeds."""
from __future__ import annotations

import argparse
import csv
import io
import json
import re
from collections import defaultdict
from datetime import date
from zipfile import BadZipFile, ZipFile


MAX_EXACT_STOP_EVENTS = 250_000
MAX_EXACT_PAIR_CHECKS = 250_000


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
    seen = set()
    for r in rows(z,"calendar_dates.txt",True):
        if r["date"]==d:
            service_id = r["service_id"]
            if service_id in seen:
                raise ValueError(f"Duplicate calendar_dates.txt entry for service_id {service_id!r} on {day}")
            seen.add(service_id)
            if r["exception_type"]=="1": active.add(service_id)
            elif r["exception_type"]=="2": active.discard(service_id)
    return active


def aboard(r, kind):
    return r.get(kind,"") in ("","0")


def _exact_time(value, trip, field):
    # GTFS table fields need seconds; command-line times remain HH:MM or HH:MM:SS.
    if not isinstance(value,str) or not re.fullmatch(r"[0-9]{1,2}:[0-9]{2}:[0-9]{2}",value):
        raise ValueError(f"invalid exact-frequency {field} on trip {trip!r}")
    return sec(value)


def _frequency_windows(records, trip):
    windows = []
    for row in records:
        start = _exact_time(row.get("start_time"),trip,"start_time")
        end = _exact_time(row.get("end_time"),trip,"end_time")
        headway = row.get("headway_secs")
        if (not isinstance(headway,str) or not re.fullmatch(r"[0-9]{1,9}",headway)
                or not int(headway) or start >= end):
            raise ValueError(f"invalid exact-frequency interval or headway on trip {trip!r}")
        headway = int(headway)
        # GTFS exact_times=1 requires end strictly between the last
        # published start and what would be the next headway-aligned start.
        if (end-start) % headway == 0:
            raise ValueError(f"invalid exact-frequency end_time aligned to headway on trip {trip!r}")
        windows.append((start,end,headway))
    windows.sort()
    if any(a[1] > b[0] for a,b in zip(windows,windows[1:])):
        raise ValueError(f"overlapping exact-frequency windows on trip {trip!r}")
    return windows


def _template_offsets(stops, trip, template):
    if len(template) < 2:
        raise ValueError(f"missing or incomplete exact-frequency stop template for trip {trip!r}")
    template.sort(key=lambda row:row[0])
    previous_seq,previous_dep = -1,0
    offsets = []
    anchor = template[0][3]
    for seq,stop,arr,dep,pickup,dropoff in template:
        if seq <= previous_seq or stop not in stops or not previous_dep <= arr <= dep:
            raise ValueError(f"invalid stop sequence, stop, or time order for exact-frequency trip {trip!r}")
        offsets.append((seq,stop,arr-anchor,dep-anchor,pickup,dropoff))
        previous_seq,previous_dep = seq,dep
    return offsets


def load_feed(path, day, after, latest):
    """Read expensive GTFS tables once for a batch, not once per journey."""
    with ZipFile(path) as z:
        stops={r["stop_id"]:r for r in rows(z,"stops.txt")}
        active=service(z,day)
        if not active: raise ValueError(f"No active service in the feed on {day}")
        all_trips = {}
        duplicate_trips = set()
        for row in rows(z,"trips.txt"):
            trip = row["trip_id"]
            if trip in all_trips:
                duplicate_trips.add(trip)
            all_trips[trip] = (row["service_id"],row["route_id"])
        frequencies = defaultdict(list)
        for row in rows(z,"frequencies.txt",True):
            trip = row.get("trip_id")
            if not trip or trip not in all_trips:
                raise ValueError(f"frequency row refers to unknown trip {trip!r}")
            if trip in duplicate_trips:
                raise ValueError(f"ambiguous duplicate frequency template trip {trip!r}")
            frequencies[trip].append(row)
        exact = {}
        excluded = 0
        for trip,records in frequencies.items():
            modes = {r.get("exact_times") or "0" for r in records}
            if all_trips[trip][0] in active:
                if modes - {"0","1"}:
                    raise ValueError(f"invalid exact_times on active frequency trip {trip!r}")
                if modes == {"0","1"}:
                    raise ValueError(f"mixed exact and non-exact frequency rows on trip {trip!r}")
                if modes == {"1"}:
                    exact[trip] = _frequency_windows(records,trip)
            if modes != {"1"}:
                excluded += 1
        trips = {trip:route for trip,(service_id,route) in all_trips.items()
                 if service_id in active and trip not in frequencies}
        rules=defaultdict(list)
        for r in rows(z,"transfers.txt",True):
            if r.get("transfer_type") in ("4","5") and (
                    r.get("from_trip_id") in exact or r.get("to_trip_id") in exact):
                raise ValueError("linked-trip transfers are unsupported for exact-frequency trips")
            start, end = r.get("from_stop_id"), r.get("to_stop_id")
            # Types 4/5 govern in-seat trip linking, outside this analysis.
            if not start or not end or r.get("transfer_type") in ("4", "5"):
                continue
            if (start == end or stops.get(start, {}).get("parent_station") == end
                    or stops.get(end, {}).get("parent_station") == start):
                rules[start, end].append(r)
        grouped=defaultdict(list)
        templates=defaultdict(list)
        for r in rows(z,"stop_times.txt"):
            trip = r["trip_id"]
            pickup,dropoff = aboard(r,"pickup_type"),aboard(r,"drop_off_type")
            if trip in exact:
                seq = r.get("stop_sequence")
                if (not isinstance(seq,str) or not re.fullmatch(r"[0-9]{1,9}",seq) or
                        any(r.get(k,"") not in ("","0","1","2","3")
                            for k in ("pickup_type","drop_off_type"))):
                    raise ValueError(f"invalid stop sequence or boarding rule for exact-frequency trip {trip!r}")
                arr = _exact_time(r.get("arrival_time"),trip,"arrival_time")
                dep = _exact_time(r.get("departure_time"),trip,"departure_time")
                templates[trip].append((int(seq),r.get("stop_id"),arr,dep,pickup,dropoff))
            elif trip in trips:
                arr=sec(r["arrival_time"]) if r.get("arrival_time") else None
                dep=sec(r["departure_time"]) if r.get("departure_time") else None
                if any(t is not None and after<=t<=latest for t in (arr,dep)):
                    grouped[trip].append((int(r["stop_sequence"]),r["stop_id"],arr,dep,pickup,dropoff))
        plans = []
        stop_events = 0
        for trip,windows in exact.items():
            offsets = _template_offsets(stops,trip,templates[trip])
            first_arrival, last_departure = offsets[0][2], offsets[-1][3]
            for start,end,headway in windows:
                if start + first_arrival < 0:
                    raise ValueError(f"exact-frequency trip {trip!r} has a negative shifted time")
                # Departure indices that can have any retained events. Clip
                # arithmetically before allocating a single shifted stop row.
                first = max(0,(after-last_departure-start+headway-1)//headway)
                last = min((end-1-start)//headway,(latest-first_arrival-start)//headway)
                if first <= last:
                    stop_events += (last-first+1)*len(offsets)
                    if stop_events > MAX_EXACT_STOP_EVENTS:
                        raise ValueError("exact-frequency expansion exceeds the stop-event limit; narrow the window")
                    plans.append((trip,start,headway,first,last,offsets))
        for trip,start,headway,first,last,offsets in plans:
            for index in range(first,last+1):
                instance = start + index*headway
                run = (trip,instance)
                trips[run] = all_trips[trip][1]
                grouped[run] = [(seq,stop,instance+arr,instance+dep,pickup,dropoff)
                                for seq,stop,arr,dep,pickup,dropoff in offsets
                                if after<=instance+arr<=latest or after<=instance+dep<=latest]
        return stops,trips,rules,[(trip,sorted(st)) for trip,st in grouped.items()],excluded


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
        return {"trip":t[0] if isinstance(t,tuple) else t,"_run":t,
                "route":trips[t],"from":a,"to":b,"depart":depart,"arrive":arrive}
    exact_pair_checks = 0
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
                    if isinstance(trip,tuple):
                        exact_pair_checks += len(upstream)
                        if exact_pair_checks > MAX_EXACT_PAIR_CHECKS:
                            raise ValueError("exact-frequency leg combinations exceed the work limit; narrow the window")
                    for f,d in upstream:
                        if arr>=d: incoming[f].append(leg(trip,f,sid,d,arr))
            if dep is not None and dep<=latest and pickup:
                if sid in origins and dep>=after:
                    found_origin=(sid,dep)
                    origin_routes.add(trips[trip])
                upstream.append((sid,dep))
    def gap_result(a,b,s,gap):
        matching=[]
        parent = stops[s].get("parent_station")
        aliases = (s, parent) if parent and parent != s else (s,)
        for start in aliases:
            for end in aliases:
                for rule in rules.get((start, end), ()):
                    if any(rule.get(k) not in ("", None, val) for k, val in
                           (("from_route_id", a["route"]), ("to_route_id", b["route"]),
                            ("from_trip_id", a["trip"]), ("to_trip_id", b["trip"]))):
                        continue
                    locality = int(start == s) + int(end == s)
                    matching.append((transfer_specificity(rule), locality, rule))
        if matching:
            precedence=max((k,j) for k,j,_ in matching)
            rs=[r for k,j,r in matching if (k,j)==precedence]
            if len(rs) != 1:
                raise ValueError(f"equally specific transfer rules at {s!r} for {a['trip']!r} to {b['trip']!r}")
            rule = rs[0]
            if rule.get("transfer_type")=="3": return "forbidden_by_feed", None
            transfer_rule = 0
            if rule.get("transfer_type") == "2":
                minimum = rule.get("min_transfer_time")
                err = (f"{path}: transfers.txt type 2 rule "
                       f"{rule.get('from_stop_id')!r} to {rule.get('to_stop_id')!r} "
                       "requires a non-negative integer min_transfer_time")
                if not isinstance(minimum, str) or not re.fullmatch(r"[0-9]+", minimum):
                    raise ValueError(err)
                try:
                    transfer_rule = int(minimum)
                except ValueError as exc:
                    raise ValueError(err) from exc
        else: transfer_rule=0
        required=max(transfer_min,transfer_rule)
        if gap<0: return "departed_before_arrival", required
        if gap<required: return "below_transfer_minimum", required
        if gap>transfer_max: return "above_transfer_maximum", required
        return "accepted",required
    def run_rank(leg):
        run = leg["_run"]
        return run if isinstance(run, tuple) else (run, -1)

    candidates=direct; near=None
    transfer_stops = outgoing.keys() & incoming.keys()
    for stop in transfer_stops:
        aa,bb = outgoing[stop],incoming[stop]
        exact_a = sum(isinstance(a["_run"],tuple) for a in aa)
        exact_b = sum(isinstance(b["_run"],tuple) for b in bb)
        exact_pair_checks += exact_a*len(bb) + (len(aa)-exact_a)*exact_b
        if exact_pair_checks > MAX_EXACT_PAIR_CHECKS:
            raise ValueError("exact-frequency transfer combinations exceed the work limit; narrow the window")
    for stop in transfer_stops:
        for a in outgoing[stop]:
            for b in incoming[stop]:
                if a["_run"]==b["_run"]: continue
                gap=b["depart"]-a["arrive"]
                reason,required=gap_result(a,b,stop,gap)
                if reason=="accepted":
                    candidates.append([a,b])
                elif reason=="below_transfer_minimum":
                    key=(required-gap, -a["depart"], run_rank(a), run_rank(b))
                    if near is None or key < near[0]: near=(key,a,b,gap,required)
    rank=lambda legs:(legs[0]["depart"],-legs[-1]["arrive"],-len(legs),tuple(run_rank(x) for x in legs))
    best=max(candidates,key=rank,default=None)
    def display(l):
        return {**{k:v for k,v in l.items() if k!="_run"},"from_name":stops[l["from"]]["stop_name"],"to_name":stops[l["to"]]["stop_name"],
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
