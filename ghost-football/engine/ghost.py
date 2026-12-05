"""Ghost Football V4 entry point. All clocks refer to Europe/Berlin."""
import argparse
import copy
import fcntl
import json
import os
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
BERLIN = ZoneInfo("Europe/Berlin")


def clock():
    return datetime.now(BERLIN)


def iso():
    return clock().isoformat(timespec="seconds")


def read_file(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def progress(cp):
    fixtures = cp.get("fixtures", [])
    counts = Counter(f.get("status", "pending") for f in fixtures)
    total = len(fixtures)
    started = counts["complete"] + counts["partial"]
    return {
        "fixtures": total, "pending": counts["pending"], "partial": counts["partial"],
        "complete": counts["complete"], "ineligible": sum(bool(f.get("ineligibleForPublication")) for f in fixtures),
        "startedPct": round(100 * started / total, 1) if total else 0,
        "completePct": round(100 * counts["complete"] / total, 1) if total else 0,
        "coverage": {c["league"]: c["status"] for c in cp.get("coverage", [])},
        "updatedAt": cp.get("updatedAt"),
    }


def research_facts(fixture):
    # Observation timestamps and retry counters do not constitute research progress.
    def stable(value):
        if isinstance(value, list):
            return [stable(v) for v in value]
        if isinstance(value, dict):
            return {k:stable(v) for k,v in value.items() if k not in
                    {"checkedAt","updatedAt","attempts","sources","modelCheckedAt","lastFailedCheck"}}
        return value
    return stable([fixture.get("status"), fixture.get("missing"), fixture.get("analysis")])


def overlay(original, incoming):
    merged = copy.deepcopy(original)
    for key, value in incoming.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = overlay(merged[key], value)
        elif value is not None:
            merged[key] = value
    return merged


def inspect_window(cp, now):
    """Report what analysis can proceed; don't extend a day on repeating failed attempts."""
    if now.date().isoformat() != cp["date"] or now.hour < 9 or now.hour >= 15:
        return "closed"
    if now.hour < 13:
        return "regular"
    pub = cp.setdefault("publication", {})
    gates = pub.setdefault("extensions", [])
    hour = now.hour
    if any(x.get("hour") == hour for x in gates):
        return "extended"
    if hour == 14 and not any(x.get("hour") == 13 for x in gates):
        return "closed"
    previous = next((x for x in gates if x.get("hour") == hour - 1), {})
    last = cp.get("lastProgressAt")
    if not last or (previous and last <= previous["at"]):
        return "closed"
    if not any(f.get("status") != "complete" and not f.get("ineligibleForPublication") for f in cp["fixtures"]):
        return "closed"
    gates.append({"hour": hour, "at": now.isoformat(), "reason": "Recorded fixture research at " + last, "counts": progress(cp)})
    return "extended"


def fresh_checkpoint(day, offer, mode):
    return {"version":4, "date":day, "timezone":"Europe/Berlin", "mode":mode,
            "updatedAt":iso(), "coverage":offer["coverage"], "fixtures":offer["fixtures"],
            "publication":{"status":"pending"}, "errors":[]}


def merge_offer(cp, offer):
    """Refresh sources while retaining prior verified facts and stable IDs."""
    by_id = {f["id"]: f for f in cp["fixtures"]}
    from collect import same_fixture
    for new in offer["fixtures"]:
        old = by_id.get(new["id"])
        if old is None:
            matches = [f for f in cp["fixtures"] if same_fixture(f, new)]
            if len(matches) > 1:
                cp.setdefault("errors", []).append({"at":iso(), "stage":"alias", "fixture":new["id"], "reason":"ambiguous match"})
                continue
            old = matches[0] if matches else None
        if old is None:
            new["sourceIneligible"] = bool(new.get("ineligibleForPublication"))
            cp["fixtures"].append(new)
            by_id[new["id"]] = new
            continue
        old["sourceIneligible"] = bool(new.get("ineligibleForPublication"))
        for key in ("fairxg", "odds", "alternatives", "tipUrl", "fairUrl", "liveUrl", "espn", "espnId", "leagueCode", "homeId", "awayId", "sources", "scheduleSource", "sourceEvidence", "matchStatus", "scheduleConflicts", "scheduleCheckedAt", "homeTeam", "awayTeam"):
            value = new.get(key)
            if value:
                if isinstance(value,dict) and isinstance(old.get(key),dict):
                    old[key].update(value)
                elif key == "sources":
                    old[key] = list(dict.fromkeys(old.get(key,[]) + value)) if all(isinstance(s,str) for s in old.get(key,[])+value) else value
                else:
                    old[key] = value
        if old.get("kickoff") != new.get("kickoff"):
            old["kickoff"] = new["kickoff"]
            old.pop("publicationReview", None)
    old_cov = {c["league"]:c for c in cp["coverage"]}
    for c in offer["coverage"]:
        prior=old_cov.get(c["league"])
        if prior and c["status"]=="unavailable" and prior["status"]!="unavailable":
            prior["lastFailedCheck"] = c
        else:
            old_cov[c["league"]]=c
    cp["coverage"]=list(old_cov.values())


def decide(fixture, evidence):
    from research import prepare_evidence, analyze_fixture
    f = copy.deepcopy(fixture)
    cached = overlay(f.get("sourceEvidence", {}), f.get("researchEvidence", {}))
    acquired = {} if all(cached.get("history",{}).get(k) or evidence.get("history",{}).get(k)
                         for k in ("home","away")) else prepare_evidence(f)
    # Work-sourced records carry their actual observation times.
    merged = overlay(overlay(acquired, cached), evidence)
    updated = analyze_fixture(f, merged)
    updated["researchEvidence"] = merged
    return updated


def research_queue(cp, incoming, limit):
    def priority(f):
        return 0 if f["id"] in incoming else 1 if f.get("status") == "pending" else 2
    rows = (f for f in cp["fixtures"] if f["id"] in incoming or f.get("status") != "complete")
    return sorted(rows, key=priority)[:limit]


@contextmanager
def local_lock(root, day, mode):
    import tempfile
    import hashlib
    key=hashlib.sha256(str(root.resolve()).encode()).hexdigest()[:20]
    lock=Path(tempfile.gettempdir()) / ("ghost-v4-" + key + "-" + day + "-" + mode + ".lock")
    with lock.open("a") as out:
        try:
            fcntl.flock(out,fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("another run holds this checkout and day") from exc
        yield


def proposals(data, cp):
    args={"data":data, "checkpoint":cp, "now":iso(), "phase":"dry-run"}
    p=subprocess.run(["node", str(HERE/"tickets.cjs")],input=json.dumps(args),capture_output=True,text=True,check=True)
    return json.loads(p.stdout)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command",choices=("start","resume","inspect","status","validate","publish","dry-run"))
    parser.add_argument("--date",default=clock().date().isoformat())
    parser.add_argument("--root",type=Path,default=HERE.parent)
    parser.add_argument("--offer",type=Path,help="Use a sourced, previously collected offer for a matching date")
    parser.add_argument("--evidence",type=Path,help="JSON map from stable fixture ID to researched evidence")
    parser.add_argument("--review",type=Path,help="Work analyst rechecks, prices, and coverage decision for this date")
    parser.add_argument("--fixture", help="Process this stable fixture ID only")
    parser.add_argument("--limit",type=int,default=None,help="Maximum fixtures on this invocation")
    parser.add_argument("--github",action="store_true",help="Use GitHub Contents API for each durable write")
    parser.add_argument("--production",action="store_true",help="Requires migrated configuration")
    opt=parser.parse_args()
    datetime.strptime(opt.date,"%Y-%m-%d")
    config=read_file(HERE/"config.json")
    test=not opt.production
    if not test and (config["mode"] != "production" or not opt.github):
        parser.error("production requires approved migration configuration and GitHub storage")
    if not test and (opt.offer or opt.date!=clock().date().isoformat()):
        parser.error("production uses the live daily offer and current Berlin date")
    if opt.limit is not None and opt.limit < 1:
        parser.error("limit must be positive")
    from storage import LocalStore, GitHubStore, save_checkpoint, publish_tickets
    store=GitHubStore(os.environ.get("GITHUB_TOKEN",""), allow_production=not test) if opt.github else LocalStore(opt.root)
    mode="test" if test else "production"
    cp_path=("analysis-tests/v4/" if test else "analysis/") + opt.date + ".json"
    with local_lock(opt.root, opt.date, mode):
        current=store.read(cp_path)
        data_snap=store.read("data.json")
        if data_snap is None: raise ValueError("ledger missing")
        data=data_snap.value
        cp=copy.deepcopy(current.value) if current else None
        baseline=copy.deepcopy(cp)
        def save():
            nonlocal cp,baseline
            cp["updatedAt"]=iso()
            snap=save_checkpoint(store,cp,base=baseline,test=test)
            cp=copy.deepcopy(snap.value)
            baseline=copy.deepcopy(cp)
        if opt.command in ("status","inspect"):
            result={"date":opt.date,"mode":mode,"saved":bool(cp),"publishedIds":[t["id"] for t in data["tickets"] if t["date"]==opt.date]}
            if cp: result.update(progress(cp))
            if cp and opt.command=="inspect": result.update(errors=cp.get("errors",[]),publication=cp.get("publication",{}),lastProgressAt=cp.get("lastProgressAt"))
            return result
        if opt.review:
            if not cp or opt.command not in ("validate","publish"):
                raise ValueError("--review requires a saved checkpoint and validate/publish")
            review=read_file(opt.review)
            if review.get("date") != opt.date: raise ValueError("review date differs")
            rows={f["id"]:f for f in cp["fixtures"]}
            for fid, record in review.get("fixtures",{}).items():
                if fid not in rows: raise ValueError("unknown reviewed fixture")
                rows[fid]["publicationReview"]=record["publicationReview"]
                rows[fid]["odds"]=record["odds"]
            if review.get("coverageDecision"):
                cp["publication"]["coverageDecision"]=review["coverageDecision"]
            inspect_window(cp,clock())
            save()
        if opt.command in ("validate","publish"):
            if not cp: raise ValueError("checkpoint missing")
            if opt.command=="validate": return proposals(data,cp)
            return publish_tickets(store,cp,now=iso() if test else None,production_enabled=not test,test=test)
        if not test:
            observed=clock()
            ids=[t["id"] for t in data["tickets"] if t["date"]==opt.date]
            if len(ids)>=2 or not 9<=observed.hour<15 or (cp and inspect_window(cp,observed)=="closed"):
                if cp and (len(ids)>=2 or observed.hour>=15):
                    cp["publication"].update(status="closed", publishedIds=ids,
                        reason="Both tickets exist" if len(ids)>=2 else "Daily publication deadline passed")
                    save()
                return {"status":"closed","publishedIds":ids}
        from collect import collect_day
        started=time.monotonic()
        if opt.offer:
            offer=read_file(opt.offer)
            if offer.get("date") != opt.date: raise ValueError("offer date differs")
        elif cp and opt.command=="resume":
            offer=None
        else:
            offer=collect_day(opt.date)
        if cp is None:
            if offer is None: raise ValueError("offer missing")
            cp=fresh_checkpoint(opt.date,offer,mode)
            for f in cp["fixtures"]: f["sourceIneligible"]=bool(f.get("ineligibleForPublication"))
            cp["collectionSources"]=offer.get("collectionSources",[])
            cp["errors"].extend(offer.get("collectorErrors",[]))
        elif offer is not None:
            merge_offer(cp,offer)
        cp.setdefault("runs",[]).append({"startedAt":iso(),"collectionSeconds":round(time.monotonic()-started,2), "command":opt.command})
        save()
        incoming=read_file(opt.evidence) if opt.evidence else {}
        unknown=set(incoming)-{f["id"] for f in cp["fixtures"]}
        if unknown: raise ValueError("unknown fixture IDs: "+str(sorted(unknown)))
        queue=research_queue(cp,incoming,None)
        if opt.fixture:
            if opt.fixture not in {f["id"] for f in cp["fixtures"]}: raise ValueError("unknown --fixture")
            queue=[f for f in queue if f["id"]==opt.fixture]
        queue=queue[:opt.limit]
        for start in range(0,len(queue),4):
            with ThreadPoolExecutor(max_workers=4) as pool:
                batch={pool.submit(decide,f,incoming.get(f["id"],{})):f for f in queue[start:start+4]}
                for job in as_completed(batch):
                    previous=batch[job]
                    try:
                        new=job.result()
                        if new.get("status") not in {"pending","partial","complete"}: raise ValueError("invalid research status")
                    except Exception as exc:
                        new=copy.deepcopy(previous)
                        cp.setdefault("errors",[]).append({"fixture":previous["id"],"stage":"research","at":iso(),"reason":str(exc)[:500]})
                    new["attempts"]=int(previous.get("attempts",0))+1
                    if research_facts(new) != research_facts(previous):
                        cp["lastProgressAt"]=iso()
                    pos=next(i for i,f in enumerate(cp["fixtures"]) if f["id"]==new["id"])
                    cp["fixtures"][pos]=new
                    save()
        now=clock()
        for f in cp["fixtures"]:
            kickoff=datetime.fromisoformat(f["kickoff"].replace("Z","+00:00"))
            f["ineligibleForPublication"]=bool(f.get("scheduleConflicts") or f.get("sourceIneligible")) or now.hour>=15 or now.date().isoformat()!=opt.date or (kickoff-now).total_seconds()<3600 or f.get("matchStatus", "scheduled") not in {"scheduled","pre"}
        cp["runs"][-1].update(finishedAt=iso(),elapsedSeconds=round(time.monotonic()-started,2),processed=len(queue))
        window=inspect_window(cp,now)
        result=proposals(data,cp)
        if (now.date().isoformat() > opt.date or (now.date().isoformat() == opt.date and now.hour>=15)):
            cp["publication"].update(status="closed",reason="Daily publication deadline passed",
                                     closedAt=cp["publication"].get("closedAt",iso()))
        cp["lastInspection"]={"at":iso(), "window":window, "counts":progress(cp),
                              "publishedIdsInLedger":[t["id"] for t in data["tickets"] if t["date"]==opt.date],
                              "bank":result["bankBefore"], "financialHold":result.get("financialHold",False),
                              "ledgerConflicts":result.get("ledgerConflicts",[]),
                              "validationIssues":result.get("issues",[])}
        save()
        return {"mode":mode,"window":window,"progress":progress(cp),"proposal":result}

if __name__=="__main__":
    try: print(json.dumps(main(),ensure_ascii=False,indent=2))
    except (ValueError,RuntimeError,OSError,subprocess.SubprocessError) as exc:
        sys.exit(str(exc))
