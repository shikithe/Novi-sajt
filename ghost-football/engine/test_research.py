import copy
import unittest
from research import MARKETS, analyze_fixture, clean_history, instant, poisson_model, prepare_evidence

NOW = "2026-12-04T11:00:00+00:00"
SRC = "https://example.org/football/test"


def sample():
    fx = {"id":"test-only", "home":"Home", "away":"Away", "league":"Test", "kickoff":"2026-12-04T19:00:00Z", "scheduleSource":SRC}
    hist = {}
    for side in ("home", "away"):
        hist[side] = [{"date":f"2026-11-{1+i:02d}", "venue":side, "opponent":f"Side {i}", "competition":"League", "gf":2, "ga":1, "source":SRC} for i in range(5)]
    ev = {"history":hist,"coverage":dict.fromkeys(hist,"all-competitive"), "absences":{s:{"source":SRC,"checkedAt":NOW,"summary":"Coach reported all available", "players":[]} for s in hist},
          "context":{"summary":"Opponents and schedule reviewed", "source":SRC},
          "optional":{k:{"missingReason":"Not supplied","attemptedSources":[SRC],"impact":"Uncertainty retained"} for k in ("referee","h2h","advanced","lineups")},
          "markets":{k:{"probability":p,"for":["Written supporting evidence"],"against":["Opposing evidence"],"uncertainty":"medium","rationale":"Reviewed against current evidence","selected":False} for k,p in zip(MARKETS,[0.5,0.3,0.2,0.6,0.5])}}
    return fx, ev


class ResearchTest(unittest.TestCase):
    def test_complete_rejects_recommendation_without_bookmaker(self):
        fx, ev = sample()
        first = analyze_fixture(fx, ev, now=NOW)
        self.assertEqual(first["status"],"complete")
        self.assertAlmostEqual(sum(first["analysis"]["markets"][m]["modelProbability"] for m in ("1","X","2")),1)
        self.assertEqual(first["analysis"]["form"]["home"]["gf"],10)
        ev["markets"]["3+"]["selected"] = True
        fx["odds"]={"3+":dict(value=1.6,provider="model",source=SRC,type="fair",checkedAt=NOW)}
        self.assertIn("bookmaker.3+",analyze_fixture(fx,ev,now=NOW)["missing"])
        fx["odds"]["3+"].update(type="bookmaker",provider="Test book")
        result = analyze_fixture(fx,ev,now=NOW)
        self.assertEqual(result["status"],"complete")
        self.assertAlmostEqual(result["analysis"]["markets"]["3+"]["ev"],-0.04)

    def test_partial_sources_and_conflicts(self):
        fx,ev=sample()
        row=ev["history"]["home"][0]
        ev["history"]["home"].extend([dict(row,gf=40),dict(row,date="2026-12-05",gf=20),dict(row,date="2026-12-01",competition="Friendly")])
        ev["absences"]["away"].update(checkedAt="2026-12-05T00:00:00Z")
        ev["markets"]["1"].update(probability=0.8)
        out=analyze_fixture(fx,ev,now=NOW)
        self.assertTrue({"history.home","absences.away","analyst.1X2_probability_sum"} <= set(out["missing"]))
        self.assertEqual(out["analysis"]["form"]["home"]["sample"],4)
        self.assertFalse(out["analysis"]["ownModel"])

    def test_primary_alternative_and_missing_odds(self):
        fx,ev=sample()
        fx["fairxg"]={"source":SRC,"checkedAt":NOW,"probabilities":{"1":67}}
        fx["alternatives"]=[dict(source=SRC,checkedAt=NOW,provider="Test model",modelType="Poisson",probabilities={"3+":70})]
        out=analyze_fixture(fx,ev,now=NOW)
        markets=out["analysis"]["markets"]
        self.assertEqual(markets["1"]["modelProbability"],0.67)
        self.assertEqual(markets["3+"]["modelProvider"],"Test model")
        self.assertEqual(markets["X"]["modelProvider"],"Ghost venue Poisson v1")
        self.assertIsNone(markets["1"]["ev"])
        self.assertNotIn("analysis",fx)

    def test_collection_separates_feed_errors(self):
        fx,_=sample()
        fx.update(homeId="11",awayId="12",leagueCode="eng.1")
        def fetch(address):
            if "/12/" in address:
                raise OSError("temporarily unavailable")
            return {"requestedLeague":{"name":"Premier League"},"events":[{"date":"2026-11-25","competitions":[
                {"status":{"type":{"name":"STATUS_FULL_TIME","completed":True}},"competitors":[
                    {"homeAway":"home","score":{"value":2.0},"team":{"id":"11","displayName":"Home"}},
                    {"homeAway":"away","score":{"value":0.0},"team":{"id":"77","displayName":"Visitor"}}]}]}]}
        result=prepare_evidence(fx,now=NOW,fetch_json=fetch)
        self.assertEqual(result["history"]["home"][0]["gf"],2)
        self.assertEqual(result["coverage"]["home"],"league-feed")
        self.assertEqual(result["attempts"][1]["status"],"unavailable")

if __name__ == "__main__":
    unittest.main()
