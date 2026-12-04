"""Read-only evaluation of previously published forecasts against the current Ghost ledger."""
import argparse
import json
import math
import subprocess
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from statistics import fmean
from urllib.parse import urlparse


CORE = Path(__file__).resolve().parents[1] / "core.js"
CORE_QUERY = """
const fs = require('node:fs'), g = require(process.argv[1]);
const data = JSON.parse(fs.readFileSync(0, 'utf8'));
const totals = g.totals(data, process.argv[2]);
const tickets = data.tickets.map(t => ({
  ...g.calc(t), legs:t.legs.map(g.legState), archiveAt:g.archiveAt(t)
}));
process.stdout.write(JSON.stringify({totals, tickets}));
"""


def timestamp(value):
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt if dt.utcoffset() is not None else None
    except (AttributeError, ValueError):
        return None


def source_url(value):
    if not isinstance(value, str):
        return None
    url = urlparse(value)
    return value if url.scheme in ("https", "http") and url.hostname else None


def forecast_source(leg):
    source = source_url(leg.get("modelSource"))
    if source:
        return source
    # Some earlier tickets only preserve the source of the full FairXG vector.
    # Attribute the selected probability to it only when the saved values agree.
    recorded = leg.get("fairxg") or {}
    if recorded.get("probabilities", {}).get(leg["tip"]) == leg.get("modelProbability"):
        return source_url(leg.get("fairxgSource"))
    return None


def recorded_result_source(leg):
    direct = source_url(leg.get("resultSource"))
    if direct:
        return direct
    espn = leg.get("espn") or {}
    if all(espn.get(k) for k in ("league", "eventId", "homeId", "awayId")):
        return "https://www.espn.com/soccer/match/_/gameId/" + str(espn["eventId"])
    return None


def summarize(rows):
    if not rows:
        return {"n": 0, "brier": None, "meanProbability": None, "observedRate": None}
    return {
        "n": len(rows),
        "brier": round(fmean((p - y) ** 2 for p, y in rows), 6),
        "meanProbability": round(fmean(p for p, _ in rows), 6),
        "observedRate": round(fmean(y for _, y in rows), 6),
    }


def evaluate(data, accounting_date):
    """accounting_date selects display period for totals; metrics cover all records in data."""
    result = subprocess.run(
        ["node", "-e", CORE_QUERY, str(CORE), accounting_date],
        input=json.dumps(data), text=True, capture_output=True, check=True,
    )
    core = json.loads(result.stdout)
    profit = 0
    settled_stake = 0
    rows = []
    bins = defaultdict(list)
    by_market = defaultdict(list)
    by_source = defaultdict(list)
    hits = defaultdict(Counter)
    skipped = Counter()
    states = Counter()
    for ticket, outcome in zip(data["tickets"], core["tickets"]):
        states[outcome["state"]] += 1
        if outcome["profit"] is not None:
            profit += round(100 * outcome["profit"])
            settled_stake += round(100 * outcome["stake"])
        published = timestamp(ticket.get("publishedAt"))
        for leg, state in zip(ticket["legs"], outcome["legs"]):
            if leg.get("status") != "final" or state not in ("won", "lost"):
                skipped["notFinalOrVoid"] += 1
                continue
            result_url = recorded_result_source(leg)
            if not result_url:
                skipped["unattributedFinalScore"] += 1
                continue
            hits[leg["tip"]][state] += 1
            kickoff = timestamp(leg.get("kickoff"))
            if not published or not kickoff or published >= kickoff:
                skipped["missingPrematchPublication"] += 1
                continue
            probability = leg.get("modelProbability")
            model_url = forecast_source(leg)
            if (type(probability) not in (int, float) or not math.isfinite(probability)
                    or not 0 <= probability <= 1 or not model_url):
                skipped["missingSourcedFractionalForecast"] += 1
                continue
            row = (probability, int(state == "won"))
            # Quintile boundaries are fixed before evaluation. 1.0 is in the last bin.
            bins[min(4, int(probability * 5))].append(row)
            by_market[leg["tip"]].append(row)
            by_source[urlparse(model_url).hostname].append(row)
            rows.append(row)
    return {
        "ledgerUpdatedAt": data.get("updatedAt"),
        "accountingDate": accounting_date,
        "totalsFromCore": core["totals"],
        "ticketStates": dict(states),
        "settledStake": settled_stake / 100,
        "realizedProfit": profit / 100,
        "realizedRoi": round(profit / settled_stake, 6) if settled_stake else None,
        "finalMarketOutcomes": {market:dict(counts) for market, counts in hits.items()},
        "selectedForecasts": summarize(rows),
        "forecastExclusions": dict(skipped),
        "byMarket": {market:summarize(group) for market, group in by_market.items()},
        "bySourceHost": {host:summarize(group) for host, group in by_source.items()},
        "calibration": [
            {"lower": i / 5, "upper": (i + 1) / 5, **summarize(bins[i])} for i in range(5)
        ],
        "scope": "Published selections only, across historical rule versions. "
                 "ROI uses settled stakes. Binary Brier uses source-attributed pre-match "
                 "model probabilities and recorded final outcomes, excluding VOID. "
                 "Small samples do not establish calibration or profitability.",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ledger", type=Path)
    parser.add_argument("accounting_date", help="YYYY-MM-DD, Europe/Berlin")
    args = parser.parse_args()
    print(json.dumps(evaluate(json.loads(args.ledger.read_text()), args.accounting_date),
                     indent=2, ensure_ascii=False))
