"""Published figures that an independent rebuild from the same sources found wrong (29 Dec 2026), one class each."""
import copy
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from elements import feed, sources, swx  # noqa: E402

NOW = datetime(2026, 12, 29, 21, 38, tzinfo=timezone.utc)
APP = (ROOT / "site_src" / "app.js").read_text(encoding="utf-8")


def storm(start, **kw):
    return {"id": f"G-{start}", "scale": "G", "level_max": 1, "value_max": 4.67, "start": f"{start[:-1]}:00Z", "peak": f"{start[:-1]}:00Z",
            "end": None, "open": False, "times": "source", "basis": None, "estimated": False, **kw}


class WithdrawnStorms(unittest.TestCase):
    """A storm opened on a provisional value and dropped by Noisefloor's file once NOAA's settled value was lower."""
    REAL = storm("2026-12-23T15:00Z", end="2026-12-23T18:00:00Z")
    GONE = storm("2026-12-25T00:00Z", estimated=True, end_unknown=True)

    def test_the_list_leaves_them_out_and_says_how_many(self):
        rec = {"events": [self.GONE, self.REAL]}
        kept = copy.deepcopy(rec)
        out = swx.site_file(rec, None, NOW)
        self.assertEqual([e["id"] for e in out["events"]], [self.REAL["id"]])
        self.assertEqual(out["withdrawn"], [{"id": self.GONE["id"], "scale": "G", "level_max": 1, "start": self.GONE["start"]}])
        self.assertEqual(rec, kept, "the stored record keeps every event")

    def test_a_storm_dropped_in_this_run_leaves_the_list_too(self):
        held = [storm("2026-12-29T12:00Z", estimated=True, open=True), self.REAL]
        out = swx.site_file({"events": swx.merge(held, [self.REAL])}, None, NOW)
        self.assertEqual(([e["id"] for e in out["events"]], len(out["withdrawn"])), ([self.REAL["id"]], 1))

    def test_a_scale_whose_series_was_not_read_withdraws_nothing(self):
        held = [storm("2026-12-29T12:00Z", estimated=True, open=True)]
        out = swx.site_file({"events": swx.merge(held, [], {"G"})}, None, NOW)
        self.assertEqual((len(out["events"]), out["withdrawn"]), (1, []))

    def test_old_ones_are_not_mentioned(self):
        old = storm("2026-12-20T21:00Z", estimated=True, end_unknown=True)
        self.assertEqual(swx.site_file({"events": [old]}, None, NOW)["withdrawn"], [])

    def test_the_page_says_so(self):
        self.assertIn("s.withdrawn", APP)


class HurricaneCenter(unittest.TestCase):
    """NHC's JSON reference: movementSpeed is in miles per hour, intensity in knots; PTC is a post-tropical cyclone or
    remnants, PC a potential tropical cyclone (nhc.noaa.gov/productexamples)."""
    @staticmethod
    def one(**kw):
        s = {"id": "cp042026", "name": "Pena", "classification": "TS", "intensity": "35", "pressure": "1004",
             "latitudeNumeric": 15.0, "longitudeNumeric": -150.0, "movementDir": 280, "movementSpeed": 12, **kw}
        return sources.parse_nhc({"activeStorms": [s]})[0]

    def test_forward_speed_is_in_knots(self):
        # The four speeds NHC's forecast/advisories for Pena gave in knots, beside the JSON's miles per hour
        for mph, kt in ((12, 10), (13, 11), (16, 14), (18, 16), ("12", 10)):
            self.assertEqual(self.one(movementSpeed=mph)["movement"], f"280 at {kt} kt")
        self.assertEqual(self.one(movementSpeed=0)["movement"], "280 at 0 kt")

    def test_no_speed_is_not_a_number(self):
        for v in (None, ""):
            self.assertIsNone(self.one(movementSpeed=v)["movement"])
        self.assertIsNone(self.one(movementDir=None)["movement"])

    def title(self, code):
        rec = self.one(classification=code)
        d = {k: {"records": [], "fetched_at": "2026-11-12T15:30:00Z"} for k in ("nhc", "usgs", "gdacs", "cems", "firms")}
        d["nhc"]["records"] = [rec]
        [t] = [f["properties"]["title"] for f in feed.build({**d, "health": {}, "firms_daily": {}, "firms_climatology": {}},
                                                           datetime(2026, 11, 12, 16, tzinfo=timezone.utc))["features"]
               if f["properties"]["id"] == "elements:nhc:cp042026"]
        return t

    def test_the_class_names(self):
        self.assertEqual(self.title("PTC"), "Post-tropical cyclone or remnants of Pena: 35 kt, 1004 mb")
        self.assertEqual(self.title("PC"), "Potential tropical cyclone Pena: 35 kt, 1004 mb")
        self.assertIn('PTC: "Post-tropical cyclone or remnants of", PC: "Potential tropical cyclone"', APP)


class DroughtShares(unittest.TestCase):
    """The Drought Monitor publishes two decimals. One decimal printed 27.15 as 27.1, because binary floats fall short."""
    def test_the_title_gives_the_published_figure(self):
        weeks = [{"map_date": "2026-12-22", "valid_end": "2026-12-28", "d0": 40.0, "d1": 27.15, "d2": 11.85, "d3": 3.0, "d4": 0.5}]
        [f] = feed._drought_item({"usdm": {"records": {"weeks": weeks}, "fetched_at": "2026-12-29T21:00:00Z"}}, NOW)  # noqa: SLF001
        self.assertIn("27.15% of the US in drought, 11.85% severe or worse", f["properties"]["title"])

    def test_the_table_does_too(self):
        i = APP.index('" or worse"]),')
        self.assertIn("w[k].toFixed(2)", APP[i:i + 200])
        self.assertIn("ch.toFixed(2)", APP[i:i + 300])


if __name__ == "__main__":
    unittest.main()
