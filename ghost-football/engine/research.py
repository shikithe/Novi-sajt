"""Evidence-based prematch analysis. The Work analyst supplies football judgments.

All probabilities returned by analysis.markets are fractions. Source model inputs use
percentage points. Source URLs and observation times survive outside of the prose.
No argument, absence report or recommendation is synthesized from missing data.
"""
import json
import math
from copy import deepcopy
from datetime import date, datetime, timezone
from urllib.parse import urlparse
from urllib.request import Request, urlopen

MARKETS = ("1", "X", "2", "3+", "GG")
SIDES = ("home", "away")


def instant(value):
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return value if isinstance(value, datetime) and value.utcoffset() is not None else None


def day(value):
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def url(value):
    if not isinstance(value, str):
        return False
    parsed = urlparse(value)
    return parsed.scheme in {"http", "https"} and bool(parsed.hostname)


def number(value):
    return type(value) in {int, float} and math.isfinite(value)


def integer(value):
    return type(value) is int and value >= 0


def text(value):
    return isinstance(value, str) and bool(value.strip())


def as_dict(value):
    return value if isinstance(value, dict) else {}


def dated_source(record, now):
    return (url(record.get("source")) and instant(record.get("checkedAt")) is not None
            and instant(record["checkedAt"]) <= now)


def clean_history(rows, cutoff):
    """Deduplicate by match identity, reject invalid/future scores and friendlies."""
    if cutoff is None:
        return []
    valid = {}
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        played = day(row.get("date"))
        comp = row.get("competition", "")
        opponent = row.get("opponent")
        if (not played or played >= cutoff.date() or not text(comp) or not text(opponent)
                or row.get("venue") not in SIDES or not url(row.get("source"))
                or not integer(row.get("gf")) or not integer(row.get("ga"))
                or any(word in comp.lower() for word in ("friendly", "testspiel", "prijatelj", "amical"))):
            continue
        key = (played, opponent.casefold().strip())
        # Conflicting scores for the same event require manual evidence review.
        if key in valid:
            prior = valid[key]
            if prior is None or any(prior[k] != row[k] for k in ("venue", "gf", "ga")):
                valid[key] = None
        else:
            valid[key] = dict(row, date=played.isoformat())
    return sorted((r for r in valid.values() if r), key=lambda r: r["date"], reverse=True)


def summarize(rows):
    if not rows:
        return {}
    gf = sum(r["gf"] for r in rows)
    ga = sum(r["ga"] for r in rows)
    return {"sample": len(rows), "from": min(r["date"] for r in rows), "to": max(r["date"] for r in rows),
            "w": sum(r["gf"] > r["ga"] for r in rows), "d": sum(r["gf"] == r["ga"] for r in rows),
            "l": sum(r["gf"] < r["ga"] for r in rows), "gf": gf, "ga": ga,
            "gfPerGame": gf / len(rows), "gaPerGame": ga / len(rows),
            "totalGoalsPerGame": (gf + ga) / len(rows),
            "over25": sum(r["gf"] + r["ga"] >= 3 for r in rows),
            "btts": sum(min(r["gf"], r["ga"]) > 0 for r in rows),
            "sources": sorted({r["source"] for r in rows})}


def verified_split(raw, cutoff):
    if not isinstance(raw, dict) or not cutoff or not url(raw.get("source")):
        return False
    bounds = day(raw.get("from")), day(raw.get("to"))
    return (all(bounds) and bounds[0] <= bounds[1] < cutoff.date()
            and all(integer(raw.get(k)) for k in ("sample", "gf", "ga", "over25", "btts"))
            and raw["sample"] > 0 and max(raw["over25"], raw["btts"]) <= raw["sample"])


def poisson_model(venue, checked):
    """Home lambda = mean(home GF/game, away GA/game), and vice versa.

    Require at least 5 prior games per split. Independent Poisson goals, no learned
    parameters or opponent-strength or injury adjustment. Sum until tail < 1e-12.
    The returned goal rates are historical proxies, never observational xG.
    """
    if any(venue.get(s, {}).get("sample", 0) < 5 for s in SIDES):
        return {}
    h, a = venue["home"], venue["away"]
    lh = (h["gf"] / h["sample"] + a["ga"] / a["sample"]) / 2
    la = (a["gf"] / a["sample"] + h["ga"] / h["sample"]) / 2

    def masses(rate):
        # Reject physically implausible samples, which may be malformed aggregates.
        if rate > 20:
            return []
        values = [math.exp(-rate)]
        while sum(values) < 1 - 1e-12:
            values.append(values[-1] * rate / len(values))
        return values

    hp, ap = masses(lh), masses(la)
    if not hp or not ap:
        return {}
    probs = dict.fromkeys(MARKETS, 0.0)
    for i, home in enumerate(hp):
        for j, away in enumerate(ap):
            joint = home * away
            probs["1" if i > j else "X" if i == j else "2"] += joint
            if i + j >= 3:
                probs["3+"] += joint
            if i and j:
                probs["GG"] += joint
    return {"provider": "Ghost venue Poisson v1", "modelType": "independent Poisson",
            "checkedAt": checked, "goalRates": {"home": lh, "away": la}, "inputs": deepcopy(venue),
            "method": "Each goal rate is the mean of scoring and opposing conceding rates at the applicable venue. Independent score distributions.",
            "limitations": "Small samples, opponent strength, availability and scoring dependence are unadjusted. No historical calibration.",
            "probabilities": {k: round(v * 100, 8) for k, v in probs.items()}}


def seen_absences(record, now):
    if not dated_source(record, now) or not text(record.get("summary")) or not isinstance(record.get("players"), list):
        return False
    return all(isinstance(p, dict) and text(p.get("name")) and text(p.get("reason"))
               and p.get("status") in {"confirmed", "doubtful", "rotation", "unconfirmed"}
               for p in record["players"])


def source_list(values):
    if isinstance(values, dict):
        values = [values]
    if not isinstance(values, list):
        return []
    return [v if isinstance(v, str) else v.get("url") or v.get("source")
            for v in values if isinstance(v, (str, dict))]


def analyze_fixture(fixture, evidence, *, now=None):
    """Return a new checkpoint fixture; fields from earlier formats are preserved."""
    now = instant(now) if now is not None else datetime.now(timezone.utc)
    if now is None:
        raise ValueError("now must include UTC offset")
    checked = now.isoformat()
    result = deepcopy(fixture)
    evidence = as_dict(evidence)
    kickoff = instant(fixture.get("kickoff"))
    cutoff = min(kickoff, now) if kickoff else None
    missing, optional_gaps = [], {}
    sources = source_list(fixture.get("sources"))
    sources += [fixture.get("scheduleSource"), as_dict(evidence.get("identity")).get("source")]
    if not (all(text(fixture.get(k)) for k in ("id", "home", "away", "league"))
            and kickoff and any(url(s) for s in sources)):
        missing.append("fixture.identity")
    last_five, venue = {}, {}
    for side in SIDES:
        records = clean_history(as_dict(evidence.get("history")).get(side), cutoff)
        last_five[side] = records[:5]
        if len(last_five[side]) < 5 or as_dict(evidence.get("coverage")).get(side) != "all-competitive":
            missing.append(f"history.{side}")
        raw = as_dict(evidence.get("venue")).get(side)
        venue[side] = raw if verified_split(raw, cutoff) else summarize([r for r in records if r["venue"] == side])
        if not venue[side]:
            missing.append(f"venue.{side}")
    absences = as_dict(evidence.get("absences"))
    for side in SIDES:
        if not seen_absences(as_dict(absences.get(side)), now):
            missing.append(f"absences.{side}")
    context = as_dict(evidence.get("context"))
    if not text(context.get("summary")) or not url(context.get("source")):
        missing.append("context")
    optional = as_dict(evidence.get("optional"))
    for name in ("h2h", "referee", "advanced", "lineups"):
        item = as_dict(optional.get(name))
        if text(item.get("summary")) and url(item.get("source")):
            continue
        optional_gaps[name] = item
        if not (text(item.get("missingReason")) and text(item.get("impact"))
                and any(url(s) for s in source_list(item.get("attemptedSources")))):
            missing.append(f"research_attempt.{name}")
    declared = as_dict(evidence.get("markets"))
    markets = {}
    fair = as_dict(fixture.get("fairxg"))
    alternatives = fixture.get("alternatives", [])
    models = [(fair, "FairXG")] if dated_source(fair, now) else []
    for model in alternatives if isinstance(alternatives, list) else []:
        if isinstance(model, dict) and dated_source(model, now) and text(model.get("provider")) and text(model.get("modelType")):
            models.append((model, model["provider"]))
    fallback = poisson_model(venue, checked)
    if fallback:
        models.append((fallback, fallback["provider"]))
    odds = as_dict(fixture.get("odds"))
    for market in MARKETS:
        model, origin, model_prob = {}, None, None
        for data, provider in models:
            n = as_dict(data.get("probabilities")).get(market)
            if number(n) and 0 <= n <= 100:
                model, origin, model_prob = data, provider, n / 100
                break
        if model_prob is None:
            missing.append(f"model.{market}")
        row = as_dict(declared.get(market))
        p = row.get("probability")
        if not number(p) or not 0 <= p <= 1:
            p = None
        selected = row.get("selected")
        args_ok = all(isinstance(row.get(k), list) and row[k] and all(text(x) for x in row[k])
                      for k in ("for", "against"))
        if p is None or not args_ok or not text(row.get("uncertainty")) or not text(row.get("rationale")) or type(selected) is not bool:
            missing.append(f"analyst.{market}")
        quote = as_dict(odds.get(market))
        price = quote.get("value")
        if not (dated_source(quote, now) and quote.get("type") == "bookmaker" and text(quote.get("provider"))
                and number(price) and price > 1):
            price = None
        if selected and price is None:
            missing.append(f"bookmaker.{market}")
        markets[market] = {**row, "probability": p, "modelProbability": model_prob, "modelProvider": origin,
                           "modelSource": model.get("source"), "modelCheckedAt": model.get("checkedAt"),
                           "selected": selected is True, "recommend": selected is True, "odds": price,
                           "impliedProbability": 1 / price if price else None, "ev": p * price - 1 if p is not None and price else None}
    exclusive = [markets[k]["probability"] for k in ("1", "X", "2")]
    if all(v is not None for v in exclusive) and abs(sum(exclusive) - 1) > 0.015001:
        missing.append("analyst.1X2_probability_sum")
    quotes = [as_dict(odds.get(k)) for k in ("1", "X", "2")]
    # Removing a margin only makes sense for the same book and quotation snapshot.
    margin = None
    if all(markets[k]["odds"] for k in ("1", "X", "2")) and len({(q["provider"],q["source"],q["checkedAt"]) for q in quotes}) == 1:
        implied = {k: markets[k]["impliedProbability"] for k in ("1", "X", "2")}
        total = sum(implied.values())
        margin = {"provider": quotes[0]["provider"], "overround": total - 1,
                  "normalized": {k: v / total for k, v in implied.items()}}
    comments = []
    for side in SIDES:
        games = ", ".join(f"{r['date']} {r['opponent']} ({'D' if r['venue']=='home' else 'G'}) {r['gf']}–{r['ga']}" for r in last_five[side])
        side_report = as_dict(absences.get(side))
        confirmed = [p["name"] for p in side_report.get("players", []) if isinstance(p, dict) and p.get("status") == "confirmed" and text(p.get("name"))]
        comments.append(f"{fixture.get(side, side)}: {games}. " + ("Potvrđeni izostanci: " + ", ".join(confirmed) + ". " if confirmed else "") + str(side_report.get("summary", "")))
    analysis = {**as_dict(result.get("analysis")), "lastFive": last_five, "form": {s: summarize(last_five[s]) for s in SIDES},
                "venue": venue, "absences": absences, "context": context, "optional": optional, "optionalGap": optional_gaps,
                "markets": markets, "margin1X2": margin, "comment": " ".join(comments),
                "checkedAt": checked, "attempts": evidence.get("attempts", []), "ownModel": fallback}
    result.update(analysis=analysis, status="partial" if missing else "complete", missingData=missing, missing=missing)
    return result


def get_json(address):
    request = Request(address, headers={"Accept": "application/json", "User-Agent": "GhostFootball/4 research"})
    with urlopen(request, timeout=7) as response:
        payload = response.read(4_000_001)
    if len(payload) > 4_000_000:
        raise ValueError("schedule exceeds size limit")
    return json.loads(payload)


def espn_history(payload, team_id, address):
    rows = []
    for event in payload.get("events", []):
        competitions = event.get("competitions") or []
        if not competitions:
            continue
        game = competitions[0]
        state = game.get("status", event.get("status", {})).get("type", {})
        # Full-time is explicit. Never mistake shootout totals for 90-minute form.
        if not state.get("completed") or state.get("name") not in {"STATUS_FULL_TIME", "STATUS_FINAL"}:
            continue
        teams = game.get("competitors", [])
        if len(teams) != 2:
            continue
        sides = {str(t.get("team", {}).get("id")): t for t in teams}
        ours = sides.pop(str(team_id), None)
        if not ours or len(sides) != 1:
            continue
        theirs = next(iter(sides.values()))
        def score(t):
            s = t.get("score")
            return s.get("value", s.get("displayValue")) if isinstance(s, dict) else s
        values = [str(score(t)).removesuffix(".0") for t in (ours, theirs)]
        if not all(v.isdigit() for v in values):
            continue
        league = as_dict(event.get("league")).get("name") or as_dict(event.get("season")).get("displayName")
        if not league:
            league = as_dict(payload.get("requestedLeague")).get("name")
        rows.append({"date": event.get("date"), "opponent": theirs["team"].get("displayName"),
                     "venue": ours.get("homeAway"), "gf": int(values[0]), "ga": int(values[1]),
                     "competition": league, "source": address})
    return rows


def prepare_evidence(fixture, *, fetch_json=None, now=None):
    """Fetch completed results. League-only feeds cannot attest to all-competition coverage.

    Work supplements domestic-only feeds, checks team news and writes its independent
    five-market assessment to the evidence file. Verified side-specific facts can be
    merged without repeating the network call. Return structured failures for Inspector.
    """
    now = instant(now) if now is not None else datetime.now(timezone.utc)
    if now is None:
        raise ValueError("now must include UTC offset")
    fetch = fetch_json or get_json
    result = {"history": {}, "coverage": {}, "attempts": []}
    kickoff = instant(fixture.get("kickoff"))
    if not kickoff:
        return result
    season = kickoff.year if kickoff.month >= 7 else kickoff.year - 1
    for side in SIDES:
        team = str(fixture.get(side + "Id", ""))
        league = fixture.get("leagueCode")
        if not team.isdigit() or not text(league) or not all(c.isalnum() or c in ".-" for c in league):
            continue
        address = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{league}/teams/{team}/schedule?season={season}"
        attempt = {"field": "history." + side, "source": address, "checkedAt": now.isoformat()}
        result["attempts"].append(attempt)
        try:
            payload = fetch(address)
            if not isinstance(payload, dict) or not isinstance(payload.get("events"), list):
                raise ValueError("events missing from schedule")
            if str(as_dict(payload.get("team")).get("id", team)) != team:
                raise ValueError("team identity mismatch")
            records = clean_history(espn_history(payload, team, address), min(kickoff, now))
            result["history"][side] = records
            result["coverage"][side] = "league-feed"
            attempt.update(status="ok", retrieved=len(records))
        except (OSError, ValueError, TypeError, KeyError) as err:
            attempt.update(status="unavailable", reason=str(err))
    return result
