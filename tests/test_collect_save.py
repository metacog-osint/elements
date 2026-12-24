"""The collect step's writes to data/ (tools/elements.py collect, elements.common.save and health).

Every lane's records are written to data/<lane>.json whole: as many records come out of the file as the collector
handed back, unchanged. A lane whose collector failed and handed back its previous records keeps its file as it was
(not rewritten, not emptied), and health.json counts the failure without moving last_ok. The collectors are replaced
by fakes, and data/ is a temporary folder, so nothing is fetched and the repository's data/ is not touched.
"""
import importlib.util
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from elements import common, firms  # noqa: E402

_spec = importlib.util.spec_from_file_location("elements_cli_collect", ROOT / "tools" / "elements.py")
cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cli)

END = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)


def firms_payload():
    dets = [(10.1, 20.1, END - timedelta(hours=2), True, 5.0), (30.2, 40.2, END - timedelta(hours=30), False, 1.0)]
    p = firms.aggregate(dets, END)
    p["via"] = {"VIIRS_NOAA20_NRT": "public"}
    return p


def lane_records(n: int) -> dict:
    """Records for every lane, n per list lane, with non-ASCII text so encoding is exercised too."""
    out = {}
    for k in cli.LANES:
        if k == "firms":
            out[k] = firms_payload()
        elif k == "usdm":
            out[k] = {"weeks": [{"map_date": "2026-11-17", "d1": 30.5}], "map_date": "2026-11-17",
                      "polygons": [{"dm": 0, "coordinates": [[[[-100.0, 40.0], [-99.5, 40.0], [-99.5, 40.5]]]]}]}
        elif k == "meteoalarm":
            out[k] = [{"id": f"m{i}", "country": "DE", "colour": "yellow", "level": 2, "expires": "2026-11-21T00:00:00Z",
                       "headline": "Glätte – Straßen"} for i in range(n)]
        elif k == "nrc_status":
            out[k] = [{"date": f"2026-11-{19 - i:02d}", "units": {"Ölüdeniz 1": 100, "Ölüdeniz 2": 0}} for i in range(n)]
        else:
            out[k] = [{"id": f"{k}-{i}", "name": f"Ölüdeniz {i}", "lat": 36.5, "lon": 29.1} for i in range(n)]
    return out


class CollectWritesEveryRecord(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name) / "data"
        self.patches = [mock.patch.object(common, "DATA", self.data),
                        mock.patch.object(cli.weather, "collect_nws_since", lambda start, prior=None: ([], None)),
                        # the space weather file is read outside the lanes (tests/test_swx.py): never fetched here
                        mock.patch.object(cli.swx, "collect", lambda old, now=None: (old or {}, "not read in this test"))]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def run_collect(self, answers):
        """One collect() where sources.collect_all hands back `answers(prev)`: {lane: (records, error)}."""
        def fake_collect_all(prev, when=None):
            got = answers(prev)
            got["when"] = when
            return got
        with mock.patch.object(cli.sources, "collect_all", fake_collect_all):
            return cli.collect()

    def stored(self, lane):
        return json.loads((self.data / f"{lane}.json").read_text(encoding="utf-8"))["records"]

    def test_records_in_equal_records_out_for_every_lane(self):
        recs = lane_records(250)
        self.run_collect(lambda prev: {k: (recs[k], None) for k in cli.LANES})
        for k in cli.LANES:
            self.assertEqual(self.stored(k), recs[k], k)
            if isinstance(recs[k], list):
                self.assertEqual(len(self.stored(k)), 250, k)
        self.assertIn("Ölüdeniz", (self.data / "usgs.json").read_text(encoding="utf-8"))   # kept as text, not \u escapes

    def test_compact_lanes_are_written_on_one_line_and_others_indented(self):
        recs = lane_records(3)
        self.run_collect(lambda prev: {k: (recs[k], None) for k in cli.LANES})
        for k in cli.LANES:
            lines = (self.data / f"{k}.json").read_text(encoding="utf-8").splitlines()
            if k in cli.COMPACT:
                self.assertEqual(len(lines), 1, k)
            else:
                self.assertGreater(len(lines), 1, k)

    def test_an_empty_answer_is_written_as_empty_not_skipped(self):
        recs = lane_records(5)
        self.run_collect(lambda prev: {k: (recs[k], None) for k in cli.LANES})
        self.run_collect(lambda prev: {k: ([] if k == "usgs" else prev[k], None if k == "usgs" else "HTTP 503")
                                       for k in cli.LANES})
        self.assertEqual(self.stored("usgs"), [])
        self.assertEqual(len(self.stored("gdacs")), 5)

    def test_a_failed_lane_keeps_its_file_and_counts_the_failure(self):
        recs = lane_records(7)
        self.run_collect(lambda prev: {k: (recs[k], None) for k in cli.LANES})
        before = {k: (self.data / f"{k}.json").read_bytes() for k in cli.LANES}
        first = json.loads((self.data / "health.json").read_text(encoding="utf-8"))
        # Every collector hands back the previous records object, as each does when its source fails.
        for _ in range(2):
            self.run_collect(lambda prev: {k: (prev[k], "HTTP 503") for k in cli.LANES})
        for k in cli.LANES:
            self.assertEqual((self.data / f"{k}.json").read_bytes(), before[k], k)
        h = json.loads((self.data / "health.json").read_text(encoding="utf-8"))
        for src in cli.LANES.values():
            self.assertEqual(h[src]["failures"], 2, src)
            self.assertEqual(h[src]["last_ok"], first[src]["last_ok"], src)
            self.assertIsNotNone(h[src]["last_error"], src)

    def test_one_failed_lane_leaves_the_others_written(self):
        recs = lane_records(4)
        self.run_collect(lambda prev: {k: (recs[k], None) for k in cli.LANES})
        newer = lane_records(9)
        self.run_collect(lambda prev: {k: (prev[k], "HTTP 503") if k == "nws" else (newer[k], None)
                                       for k in cli.LANES})
        self.assertEqual(len(self.stored("nws")), 4)
        self.assertEqual(len(self.stored("usgs")), 9)
        h = json.loads((self.data / "health.json").read_text(encoding="utf-8"))
        self.assertEqual(h["nws-alerts"]["failures"], 1)
        self.assertEqual(h["usgs-earthquakes"]["failures"], 0)

    def test_health_has_an_entry_for_every_lane(self):
        recs = lane_records(2)
        summary = self.run_collect(lambda prev: {k: (recs[k], None) for k in cli.LANES})
        h = json.loads((self.data / "health.json").read_text(encoding="utf-8"))
        # the space weather file is read outside LANES and has a health entry of its own; this test does not read it
        self.assertEqual(set(h), set(cli.LANES.values()) | {cli.SWX_LANE})
        self.assertEqual((h[cli.SWX_LANE]["failures"], h[cli.SWX_LANE]["last_ok"]), (1, None))
        del h[cli.SWX_LANE]
        self.assertEqual(set(summary), set(cli.LANES) | {"nws catch-up", "space weather (Noisefloor's file)"})
        self.assertEqual(summary["usgs"], "2 records")
        for src, e in h.items():
            self.assertEqual(e["failures"], 0, src)
            self.assertIsNotNone(common.to_utc(e["checked_at"]), src)

    def test_firms_daily_counts_are_kept_for_complete_days_only(self):
        recs = lane_records(1)
        self.run_collect(lambda prev: {k: (recs[k], None) for k in cli.LANES})
        days = json.loads((self.data / "firms_daily.json").read_text(encoding="utf-8"))["days"]
        today = common.now_utc()[:10]
        expected = {d: c for d, c in recs["firms"]["daily"].items() if d < today}
        self.assertEqual(days, expected)
        self.assertTrue(expected)   # the fixture's days are in the past, so something is kept

    def test_the_nws_catch_up_is_saved_with_its_records(self):
        alerts = [{"id": f"a{i}", "event": "Tornado Warning"} for i in range(3)]
        recs = lane_records(1)
        with mock.patch.object(cli.weather, "collect_nws_since", lambda start, prior=None: (alerts, None)):
            self.run_collect(lambda prev: {k: (recs[k], None) for k in cli.LANES})
        rec = json.loads((self.data / "nws_recent.json").read_text(encoding="utf-8"))
        self.assertEqual(rec["records"], alerts)
        self.assertIsNone(rec["active_error"])


class SaveAndLoad(unittest.TestCase):
    def test_round_trip_keeps_every_record(self):
        with tempfile.TemporaryDirectory() as td, mock.patch.object(common, "DATA", Path(td) / "data"):
            recs = [{"id": i, "t": "Zürich", "x": None, "v": [1.5, -2]} for i in range(1000)]
            for compact in (False, True):
                common.save("x.json", {"records": recs}, compact=compact)
                self.assertEqual(common.load("x.json")["records"], recs)
            self.assertIsNone(common.load("missing.json"))
            self.assertEqual(common.load("missing.json", {}), {})
            self.assertTrue((Path(td) / "data" / "x.json").read_bytes().endswith(b"\n"))

    def test_health_counts_consecutive_failures_and_resets_on_success(self):
        with tempfile.TemporaryDirectory() as td, mock.patch.object(common, "DATA", Path(td) / "data"):
            common.health("s", True, "ok", "2026-11-20T10:00:00Z")
            common.health("s", False, "HTTP 503", "2026-11-20T11:00:00Z")
            common.health("s", False, "HTTP 503", "2026-11-20T12:00:00Z")
            s = common.load("health.json")["s"]
            self.assertEqual((s["failures"], s["last_ok"], s["last_error"], s["checked_at"]),
                             (2, "2026-11-20T10:00:00Z", "2026-11-20T12:00:00Z", "2026-11-20T12:00:00Z"))
            common.health("s", True, "ok", "2026-11-20T13:00:00Z")
            s = common.load("health.json")["s"]
            self.assertEqual((s["failures"], s["last_ok"]), (0, "2026-11-20T13:00:00Z"))


if __name__ == "__main__":
    unittest.main()
