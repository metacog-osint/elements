"""The data files the scheduled update commits to data/ (and the build reads) keep their shape.

Each check holds for any hour's data, not one snapshot: strict JSON (no NaN or Infinity), a "records" key per lane,
records that are objects with unique ids, positions inside the globe, timestamps that parse as UTC, drought shares
between 0 and 100 and cumulative (D0 covers D1, which covers D2...), a health entry for every lane, and daily fire
counts that are whole, non-negative numbers per ISO country code. A collector or save change that writes a broken
file fails here before the site is built from it.
"""
import importlib.util
import json
import math
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
sys.path.insert(0, str(ROOT))
from elements.common import to_utc  # noqa: E402

_spec = importlib.util.spec_from_file_location("elements_cli_data", ROOT / "tools" / "elements.py")
cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cli)

# The field that identifies a record, per list lane.
ID_FIELD = {"usgs": "id", "gdacs": "id", "nhc": "id", "cems": "code", "usgs_volcano": "vnum", "nws": "id",
            "tsunami": "id", "emsc": "id", "nifc": "id", "meteoalarm": "id", "nrc_events": "number"}
STAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}")
DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
CC = re.compile(r"^[A-Z]{2}$")


def strict_load(path: Path):
    def refuse(name):
        raise ValueError(f"non-standard JSON constant {name}")
    return json.loads(path.read_text(encoding="utf-8"), parse_constant=refuse)


def collected_lanes():
    """Lanes the update has collected at least once. A lane added in a code change has neither a file in data/ nor a
    health entry until the first scheduled run after it lands, and that run tests the committed data before it
    collects anything; test_collect_save.py checks that a collect writes both for every lane."""
    h = strict_load(DATA / "health.json")
    return {k for k, src in cli.LANES.items() if (DATA / f"{k}.json").exists() or src in h}


def lane_files():
    """(lane, path) for every lane file present in data/ (firms.json and meteoalarm.json are not committed)."""
    return [(k, DATA / f"{k}.json") for k in cli.LANES if (DATA / f"{k}.json").exists()]


class CommittedData(unittest.TestCase):
    def test_every_file_is_strict_json(self):
        files = sorted(DATA.glob("*.json"))
        self.assertTrue(files)
        for p in files:
            with self.subTest(p.name):
                strict_load(p)

    def test_the_committed_lanes_are_present(self):
        # Every lane the update writes is in data/, except those .gitignore keeps out of git.
        ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        for k in collected_lanes():
            if f"data/{k}.json" not in ignored:
                self.assertTrue((DATA / f"{k}.json").is_file(), k)

    def test_lane_files_hold_records(self):
        for k, p in lane_files():
            with self.subTest(k):
                doc = strict_load(p)
                self.assertIsInstance(doc, dict)
                self.assertIn("records", doc)
                if k in ID_FIELD:
                    self.assertIsInstance(doc["records"], list)
                    self.assertTrue(all(isinstance(r, dict) for r in doc["records"]))
                else:
                    self.assertIsInstance(doc["records"], (dict, list))

    def test_record_ids_are_present_and_unique(self):
        for k, p in lane_files():
            if k not in ID_FIELD:
                continue
            with self.subTest(k):
                ids = [r.get(ID_FIELD[k]) for r in strict_load(p)["records"]]
                self.assertNotIn(None, ids)
                self.assertNotIn("", ids)
                self.assertEqual(len(ids), len(set(ids)))

    def test_positions_are_on_the_globe(self):
        for k, p in lane_files():
            if k not in ID_FIELD:
                continue
            for r in strict_load(p)["records"]:
                lat, lon = r.get("lat"), r.get("lon")
                if lat is None and lon is None:
                    continue    # an NWS alert with no polygon is placed by county instead
                with self.subTest(k, id=r.get(ID_FIELD[k])):
                    self.assertTrue(isinstance(lat, (int, float)) and isinstance(lon, (int, float)))
                    self.assertTrue(math.isfinite(lat) and math.isfinite(lon))
                    self.assertTrue(-90 <= lat <= 90 and -180 <= lon <= 180, (lat, lon))

    def test_timestamps_parse_as_utc(self):
        for k, p in lane_files():
            if k not in ID_FIELD:
                continue
            for r in strict_load(p)["records"]:
                for field, v in r.items():
                    if isinstance(v, str) and STAMP.match(v):
                        with self.subTest(k, id=r.get(ID_FIELD[k]), field=field):
                            self.assertIsNotNone(to_utc(v), v)
                            self.assertTrue(v.endswith("Z"), v)

    def test_magnitudes_are_numbers_in_range(self):
        for k in ("usgs", "emsc"):
            for r in strict_load(DATA / f"{k}.json")["records"]:
                self.assertTrue(isinstance(r["mag"], (int, float)) and 0 <= r["mag"] < 10.5, (k, r["id"], r["mag"]))

    def test_drought_shares_are_percentages_and_cumulative(self):
        rec = strict_load(DATA / "usdm.json")["records"]
        if not rec:
            self.skipTest("no drought data committed")
        self.assertTrue(DAY.match(rec["map_date"]), rec["map_date"])
        self.assertTrue(rec["weeks"])
        for w in rec["weeks"]:
            with self.subTest(w.get("map_date")):
                shares = [w[c] for c in ("d0", "d1", "d2", "d3", "d4")]
                self.assertTrue(all(0 <= s <= 100 for s in shares + [w["none"]]), w)
                self.assertEqual(shares, sorted(shares, reverse=True), w)
                self.assertAlmostEqual(w["none"] + w["d0"], 100, delta=0.1)
        for poly in rec.get("polygons") or []:
            self.assertIn(poly["dm"], range(5))

    def test_health_has_every_lane(self):
        h = strict_load(DATA / "health.json")
        want = {cli.LANES[k] for k in collected_lanes()}
        self.assertTrue(want <= set(h), want - set(h))
        for src, e in h.items():
            with self.subTest(src):
                self.assertIsInstance(e.get("failures"), int)
                self.assertGreaterEqual(e["failures"], 0)
                self.assertIsNotNone(to_utc(e.get("checked_at") or ""))
                for f in ("last_ok", "last_error"):
                    self.assertTrue(e.get(f) is None or to_utc(e[f]) is not None, (f, e.get(f)))

    def test_firms_daily_counts(self):
        doc = strict_load(DATA / "firms_daily.json")
        days = doc["days"]
        self.assertEqual(list(days), sorted(days))
        for day, counts in days.items():
            with self.subTest(day):
                self.assertTrue(DAY.match(day), day)
                for cc, n in counts.items():
                    self.assertTrue(CC.match(cc), cc)
                    self.assertTrue(isinstance(n, int) and n >= 0, (cc, n))


if __name__ == "__main__":
    unittest.main()
