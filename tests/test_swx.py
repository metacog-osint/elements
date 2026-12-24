"""Offline tests for space weather storms as hazard events (elements/swx.py, elements/swx_draw.py). The fixtures are
Noisefloor's data/swx/current.json, contract nf-swx/1: the live file and copies with invented readings
(tests/fixtures/swx/README.md). NOAA's own scale wording is catalog/noaa_scales.json."""
import copy
import importlib.util
import json
import math
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from elements import common, feed, swx, swx_draw  # noqa: E402

_spec = importlib.util.spec_from_file_location("elements_cli_swx", ROOT / "tools" / "elements.py")
cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cli)

FIX = ROOT / "tests" / "fixtures" / "swx"
NOW = datetime(2026, 12, 10, 18, 20, tzinfo=timezone.utc)


def doc(name="current_storm.json"):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def words():
    return json.loads((ROOT / "catalog" / "noaa_scales.json").read_text(encoding="utf-8"))


def at(d, minutes, **scales):
    """The storm file `minutes` after the fixture, with scales' `now` (and other keys) changed: G=0, S={"now": 2}."""
    d = copy.deepcopy(d)
    d["generated"] = (datetime(2026, 12, 10, 18, 5, tzinfo=timezone.utc) + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
    for k, v in scales.items():
        d["scales"][k].update(v if isinstance(v, dict) else {"now": v})
    return d


def later(minutes):
    return NOW + timedelta(minutes=minutes)


def fetch_with(body):
    return lambda url, timeout=40, max_bytes=None: (body, None) if body is not None else (None, "HTTP 503")


class Readings(unittest.TestCase):
    """No `episodes` in the file: events open and end by the level NOAA's scale shows at each reading."""

    def test_opens_one_event_per_scale_at_level_one_or_above(self):
        rec = swx.reading(doc(), None, NOW)
        self.assertTrue(rec["current"])
        self.assertEqual(rec["episodes_from"], "readings")
        ev = {e["scale"]: e for e in rec["events"]}
        self.assertEqual(sorted(ev), ["G", "S"])                       # R is at 0: no event
        g = ev["G"]
        self.assertEqual((g["level_max"], g["value_max"], g["open"], g["times"]), (2, 6.0, True, "read"))
        self.assertEqual((g["start"], g["peak"], g["end"]), ("2026-12-10T18:05:00Z", "2026-12-10T18:05:00Z", None))
        self.assertIn("times of the readings", g["basis"])
        self.assertEqual(rec["now"]["R"]["level"], 0)
        self.assertEqual(rec["now"]["R"]["max_24h"], 2)                # shown beside the level; never made an event

    def test_peak_moves_up_and_the_event_ends_at_the_first_reading_at_zero(self):
        rec = swx.reading(doc(), None, NOW)
        rec = swx.reading(at(doc(), 30, G={"now": 3, "kp": 7.0}), rec, later(30))
        g = next(e for e in rec["events"] if e["scale"] == "G")
        self.assertEqual((g["id"], g["level_max"], g["value_max"], g["peak"]), ("G-2026-12-10T18:05:00Z", 3, 7.0, "2026-12-10T18:35:00Z"))
        rec = swx.reading(at(doc(), 60, G={"now": 1, "kp": 5.0}), rec, later(60))       # lower again: the peak stays
        g = next(e for e in rec["events"] if e["scale"] == "G")
        self.assertEqual((g["level_max"], g["peak"], g["open"]), (3, "2026-12-10T18:35:00Z", True))
        rec = swx.reading(at(doc(), 90, G={"now": 0, "kp": 3.0}), rec, later(90))
        g = next(e for e in rec["events"] if e["scale"] == "G")
        self.assertEqual((g["open"], g["end"], g["level_max"]), (False, "2026-12-10T19:35:00Z", 3))
        rec = swx.reading(at(doc(), 120, G={"now": 1, "kp": 5.0}), rec, later(120))      # a new episode, a new event
        self.assertEqual(sorted(e["id"] for e in rec["events"] if e["scale"] == "G"),
                         ["G-2026-12-10T18:05:00Z", "G-2026-12-10T20:05:00Z"])

    def test_a_flare_event_takes_the_readings_time_not_the_days_largest_flare(self):
        rec = swx.reading(at(doc(), 0, R={"now": 1, "flare": "M2.0", "flare_time": "2026-12-10T18:01:00Z"}), None, NOW)
        r = next(e for e in rec["events"] if e["scale"] == "R")
        self.assertEqual((r["peak"], r["value_max"], r["start"]), ("2026-12-10T18:05:00Z", "M2.0", "2026-12-10T18:05:00Z"))
        # the M5.2 of 09:42 is the largest flare of the past 24 hours: shown beside the level, not this event's peak
        self.assertEqual(rec["now"]["R"]["flare_max_24h"], {"class": "M5.2", "time": "2026-12-10T09:42:00Z"})
        rec = swx.reading(at(doc(), 30, R={"now": 3, "flare": "X1.4", "flare_time": "2026-12-10T18:31:00Z"}), rec, later(30))
        r = next(e for e in rec["events"] if e["scale"] == "R")
        self.assertEqual((r["level_max"], r["value_max"], r["peak"]), (3, "X1.4", "2026-12-10T18:35:00Z"))
        self.assertTrue(all(e["start"] <= e["peak"] for e in rec["events"]))

    def test_a_stale_file_is_no_reading(self):
        rec = swx.reading(doc(), None, NOW)
        old = at(doc(), 0, G=0, S=0)                                   # the same old file, levels zeroed
        rec2 = swx.reading(old, rec, NOW + timedelta(hours=4))
        self.assertFalse(rec2["current"])
        self.assertEqual([(e["id"], e["open"]) for e in rec2["events"]], [(e["id"], e["open"]) for e in rec["events"]])
        fresh = swx.reading(old, None, NOW + timedelta(hours=4))       # and it opens nothing either
        self.assertEqual(fresh["events"], [])

    def test_the_file_says_how_long_it_stands_for(self):
        d = doc()
        self.assertEqual(swx.valid_seconds(d), 10800)
        self.assertTrue(swx.is_current(d, NOW + timedelta(hours=2, minutes=30)))
        d["valid_for_s"] = 3600
        self.assertFalse(swx.is_current(d, NOW + timedelta(hours=2, minutes=30)))
        self.assertEqual(swx.reading(d, None, NOW)["valid_for_s"], 3600)
        for bad in (None, "10800", 0, -5, True, 10 ** 9):
            d["valid_for_s"] = bad
            self.assertEqual(swx.valid_seconds(d), swx.VALID_S)

    def test_a_file_whose_noaa_source_is_stale_is_no_reading(self):
        d = doc()
        next(s for s in d["sources"] if s["id"] == "esa-swe-scint")["stale"] = True
        rec = swx.reading(d, None, NOW)                                 # another publisher's data: named, not blocking
        self.assertEqual((rec["current"], rec["noaa_stale"], rec["stale_sources"]), (True, False, ["esa-swe-scint"]))
        next(s for s in d["sources"] if s["id"] == "noaa-swpc")["stale"] = True
        rec = swx.reading(d, None, NOW)
        self.assertEqual((rec["current"], rec["noaa_stale"], rec["events"]), (False, True, []))

    def test_a_missing_level_is_unknown_not_zero(self):
        rec = swx.reading(doc(), None, NOW)
        d = at(doc(), 30)
        d["scales"]["G"]["now"] = None
        del d["scales"]["S"]
        rec = swx.reading(d, rec, later(30))
        self.assertEqual([e["open"] for e in rec["events"]], [True, True])
        self.assertIsNone(rec["now"]["G"]["level"])
        self.assertIsNone(rec["now"]["S"]["level"])
        for bad in (True, 2.5, 7, -1, "2"):
            self.assertIsNone(swx._level(bad))

    def test_ended_events_are_kept_for_thirty_days(self):
        rec = swx.reading(doc(), None, NOW)
        rec = swx.reading(at(doc(), 30, G=0, S=0), rec, later(30))
        self.assertEqual(len(rec["events"]), 2)
        self.assertEqual(len(swx.prune(rec["events"], NOW + timedelta(days=29))), 2)
        self.assertEqual(swx.prune(rec["events"], NOW + timedelta(days=31)), [])


class FromFile(unittest.TestCase):
    """The file lists `episodes`: those are the events, with the storm's own times."""

    def test_the_files_episodes_are_the_events(self):
        rec = swx.reading(doc("current_episodes.json"), None, NOW)
        self.assertEqual(rec["episodes_from"], "file")
        ev = {e["id"]: e for e in rec["events"]}
        self.assertEqual(len(ev), 4)
        r = ev["R-2026-12-10T09:31Z"]
        self.assertEqual((r["start"], r["peak"], r["end"], r["open"], r["times"], r["value_max"]),
                         ("2026-12-10T09:31:00Z", "2026-12-10T09:42:00Z", "2026-12-10T09:58:00Z", False, "source", "M5.2"))
        self.assertTrue(ev["G-2026-12-10T12:00Z"]["open"])
        self.assertTrue(ev["G-2026-12-10T12:00Z"]["estimated"])
        self.assertEqual([e["start"] for e in rec["events"]], sorted((e["start"] for e in rec["events"]), reverse=True))

    def test_bad_entries_are_left_out(self):
        d = doc("current_episodes.json")
        d["episodes"] += [None, {"scale": "X", "start": "2026-12-10T00:00:00Z", "level_max": 1},
                          {"scale": "G", "start": "not a time", "level_max": 1}, {"scale": "G", "start": "2026-12-09T00:00:00Z", "level_max": 0}]
        self.assertEqual(len(swx.from_file(d)), 4)

    def test_a_listed_episode_replaces_the_held_one_and_an_unlisted_one_stays(self):
        rec = swx.reading(doc("current_episodes.json"), None, NOW)
        d = at(doc("current_episodes.json"), 60)
        d["episodes"][0].update({"end": "2026-12-10T18:00:00Z"})      # the G2 storm ended
        d["episodes"] = d["episodes"][:3]                               # the 8 Dec storm has left the file's list
        rec = swx.reading(d, rec, later(60))
        ev = {e["id"]: e for e in rec["events"]}
        self.assertEqual(len(ev), 4)
        self.assertEqual((ev["G-2026-12-10T12:00Z"]["open"], ev["G-2026-12-10T12:00Z"]["end"]), (False, "2026-12-10T18:00:00Z"))
        self.assertEqual(ev["G-2026-12-08T09:00Z"]["end"], "2026-12-08T21:00:00Z")

    def test_an_open_event_the_file_stops_listing_closes_without_an_end_time(self):
        rec = swx.reading(doc("current_episodes.json"), None, NOW)
        d = at(doc("current_episodes.json"), 60)
        d["episodes"] = d["episodes"][1:]
        rec = swx.reading(d, rec, later(60))
        g = next(e for e in rec["events"] if e["id"] == "G-2026-12-10T12:00Z")
        self.assertEqual((g["open"], g["end"], g.get("end_unknown")), (False, None, True))

    def test_a_radio_blackout_shows_its_flare_class_and_keeps_the_flux(self):
        r = next(e for e in swx.from_file(doc("current_episodes.json")) if e["scale"] == "R")
        self.assertEqual((r["value_max"], r["flux_max"]), ("M5.2", 5.2e-05))

    def test_a_scale_whose_series_was_not_read_ends_nothing(self):
        rec = swx.reading(doc("current_episodes.json"), None, NOW)
        d = at(doc("current_episodes.json"), 60)
        d["episodes"] = [e for e in d["episodes"] if e["scale"] == "R"]
        d["episodes_series"] = {"G": True, "R": True, "S": False}
        ev = {e["id"]: e for e in swx.reading(d, rec, later(60))["events"]}
        self.assertTrue(ev["S-2026-12-10T07:25Z"]["open"])                         # not read: as it was
        self.assertTrue(ev["G-2026-12-10T12:00Z"].get("end_unknown"))              # read, and no longer listed

    def test_a_storm_longer_than_the_series_keeps_its_id_start_and_peak(self):
        rec = swx.reading(doc("current_episodes.json"), None, NOW)
        for m in (60, 120):                                                        # the series' start moves each run
            d = at(doc("current_episodes.json"), m)
            s = next(e for e in d["episodes"] if e["scale"] == "S")
            s.update({"id": f"S-moved-{m}", "start": "2026-12-10T12:%02d:00Z" % (m // 10), "peak": "2026-12-10T13:00:00Z",
                      "value_max": 20.0, "start_truncated": True})
            rec = swx.reading(d, rec, later(m))
        got = [e for e in rec["events"] if e["scale"] == "S"]
        self.assertEqual([(e["id"], e["start"], e["peak"], e["value_max"], e["open"], "start_truncated" in e) for e in got],
                         [("S-2026-12-10T07:25Z", "2026-12-10T07:25:00Z", "2026-12-10T11:40:00Z", 41.2, True, False)])

    def test_events_kept_by_reading_give_way_when_the_file_lists_episodes(self):
        rec = swx.reading(doc(), None, NOW)                              # two open events kept by reading
        rec = swx.reading(at(doc("current_episodes.json"), 30), rec, later(30))
        self.assertEqual({e["times"] for e in rec["events"]}, {"source"})
        self.assertEqual(len(rec["events"]), 4)


class Forecasts(unittest.TestCase):
    def test_watches_and_warnings_pass_through_and_observed_alerts_do_not(self):
        n = swx.notices(doc())
        self.assertEqual([a["kind"] for a in n], ["warning", "extended warning", "watch"])
        self.assertEqual(n[0]["headline"], "WARNING: Geomagnetic K-index of 6 expected")

    def test_scale_forecasts_are_kept_as_given(self):
        rec = swx.reading(doc(), None, NOW)
        self.assertEqual(rec["now"]["G"]["forecast"][0], {"day": "2026-12-11", "max": 2, "kp_max": 6.0})
        self.assertEqual(rec["now"]["R"]["forecast"][0]["p_r1_r2"], 55)


class LiveFile(unittest.TestCase):
    """The file as Noisefloor published it on 11 Dec 2026, 02:03 UTC: every scale below level 1."""
    WHEN = datetime(2026, 12, 11, 2, 20, tzinfo=timezone.utc)

    def test_the_live_file_reads_with_no_event(self):
        rec, err = swx.collect(None, self.WHEN, fetch=fetch_with((FIX / "current_live.json").read_bytes()))
        self.assertIsNone(err)
        self.assertEqual((rec["contract"], rec["current"], rec["noaa_stale"], rec["events"]), ("nf-swx/1", True, False, []))
        self.assertEqual((rec["generated"], rec["noaa_updated"], rec["valid_for_s"]),
                         ("2026-12-11T02:03:00Z", "2026-12-11T02:00:00Z", 10800))
        self.assertEqual({s: rec["now"][s]["level"] for s in swx.SCALES}, {"G": 0, "S": 0, "R": 0})
        g, r, s = (rec["now"][k] for k in "GRS")
        self.assertEqual((g["kp"], g["kp_kind"], g["forecast"][2]), (1.67, "estimated", {"day": "2026-12-13", "max": 0, "kp_max": 3.67}))
        self.assertEqual((r["flare"], r["flare_time"], r["flare_max_24h"]),
                         ("B5.0", "2026-12-11T01:59:00Z", {"class": "C2.0", "time": "2026-12-10T18:39:00Z"}))
        self.assertEqual((s["pfu_10mev"], s["pfu_time"]), (0.242, "2026-12-11T01:55:00Z"))
        self.assertEqual(rec["notices"], [])                             # a "continued alert" is an observation
        self.assertEqual(rec["episodes_from"], "readings")
        self.assertIn("G0, S0, R0; 0 events in progress", swx.summary(rec))
        # the first reading kept stays the record's `since`; a stale first file sets none
        self.assertEqual(rec["since"], "2026-12-11T02:03:00Z")
        later_doc = json.loads((FIX / "current_live.json").read_text(encoding="utf-8"))
        later_doc["generated"] = "2026-12-11T05:03:00Z"
        self.assertEqual(swx.reading(later_doc, rec, self.WHEN + timedelta(hours=3))["since"], "2026-12-11T02:03:00Z")
        self.assertIsNone(swx.reading(later_doc, None, self.WHEN + timedelta(hours=9))["since"])
        out = swx.site_file(rec, {"read_at": "2026-12-11T02:20:00Z", "error": None}, self.WHEN)
        self.assertEqual((out["events"], out["valid_for_s"], out["scale_text_source"]["carried_by"]), ([], 10800, "catalog"))
        self.assertEqual(len(out["level_text"]), 15)
        json.dumps(out)


class Collect(unittest.TestCase):
    def test_a_failed_or_unreadable_file_keeps_the_last_record(self):
        old = swx.reading(doc(), None, NOW)
        for body in (None, b"<html>busy</html>", b"[]", b'{"contract": "nf-swx/1"}', b'{"contract": "other/1", "scales": {}}'):
            rec, err = swx.collect(old, NOW, fetch=fetch_with(body))
            self.assertIs(rec, old)
            self.assertTrue(err)
        rec, err = swx.collect(None, NOW, fetch=fetch_with(None))
        self.assertEqual((rec, err), ({}, "HTTP 503"))

    def test_a_good_file_reads(self):
        rec, err = swx.collect(None, NOW, fetch=fetch_with((FIX / "current_storm.json").read_bytes()))
        self.assertIsNone(err)
        self.assertIn("G2, S1, R0; 2 events in progress", swx.summary(rec))

    def test_collect_writes_its_own_files_and_its_health_entry(self):
        with tempfile.TemporaryDirectory() as td:
            real, body = swx.collect, (FIX / "current_storm.json").read_bytes()
            with patch.object(common, "DATA", Path(td)):
                with patch.object(cli.swx, "collect", lambda old, now=None: real(old, NOW, fetch=fetch_with(body))):
                    text = cli.collect_swx("2026-12-10T18:20:00Z")
                self.assertIn("G2, S1, R0", text)
                self.assertEqual(sorted(p.name for p in Path(td).iterdir()), ["health.json", "swx.json", "swx_read.json"])
                lane = lambda: json.loads((Path(td) / "health.json").read_text(encoding="utf-8"))["noisefloor-swx"]
                self.assertEqual((lane()["last_ok"], lane()["checked_at"], lane()["failures"]),
                                 ("2026-12-10T18:20:00Z", "2026-12-10T18:20:00Z", 0))
                self.assertEqual(json.loads((Path(td) / "swx_read.json").read_text(encoding="utf-8")),
                                 {"read_at": "2026-12-10T18:20:00Z", "error": None})
                before = (Path(td) / "swx.json").read_bytes()
                # a failed read keeps the record's file as it was and says why; an exception does the same
                with patch.object(cli.swx, "collect", lambda old, now=None: real(old, NOW, fetch=fetch_with(None))):
                    self.assertIn("HTTP 503", cli.collect_swx("2026-12-10T18:50:00Z"))
                with patch.object(cli.swx, "collect", side_effect=RuntimeError("boom")):
                    self.assertIn("RuntimeError: boom", cli.collect_swx("2026-12-10T19:20:00Z"))
                self.assertEqual((Path(td) / "swx.json").read_bytes(), before)
                # neither counts as read, so the history step ends no storm on them
                self.assertEqual((lane()["last_ok"], lane()["checked_at"], lane()["failures"]),
                                 ("2026-12-10T18:20:00Z", "2026-12-10T19:20:00Z", 2))
                self.assertNotIn("noisefloor-swx", cli.history.lanes_ok({"noisefloor-swx": lane()}))
                self.assertEqual(json.loads((Path(td) / "swx_read.json").read_text(encoding="utf-8"))["error"], "RuntimeError: boom")
                # a file that answers but is older than it stands for, or marks its NOAA data stale, is not read
                for rec in ({"current": False, "generated": "2026-12-10T12:00:00Z"},
                            {"current": True, "noaa_stale": True, "generated": "2026-12-10T19:40:00Z"}):
                    with patch.object(cli.swx, "collect", lambda old, now=None, rec=rec: (rec, None)):
                        cli.collect_swx("2026-12-10T19:50:00Z")
                    self.assertEqual(lane()["last_ok"], "2026-12-10T18:20:00Z")

    def test_swx_is_not_collected_as_a_source_lane(self):
        self.assertNotIn("swx", cli.LANES)     # read by collect_swx, never by sources.collect_all


class FeedItems(unittest.TestCase):
    F = "2026-12-24T07:00:00Z"
    REC = {"noaa_updated": "2026-12-24T06:42:00Z", "generated": "2026-12-24T06:44:13Z", "events": [
        {"id": "G-2026-12-24T03:00Z", "scale": "G", "level_max": 2, "value_max": 5.67, "start": "2026-12-24T03:00:00Z",
         "peak": "2026-12-24T03:00:00Z", "end": None, "open": True, "basis": "NOAA planetary Kp", "estimated": True},
        {"id": "G-2026-12-23T21:00Z", "scale": "G", "level_max": 1, "start": "2026-12-23T21:00:00Z",
         "peak": "2026-12-23T21:00:00Z", "end": "2026-12-24T00:00:00Z", "open": False},
        {"id": "R-2026-12-20T00:00Z", "scale": "R", "level_max": 1, "start": "2026-12-20T00:00:00Z", "open": True,
         "start_truncated": True},
        {"id": "S-2026-12-24T05:00Z", "scale": "S", "level_max": 0, "start": "2026-12-24T05:00:00Z", "open": True}]}

    def items(self):
        return feed._swx_items({"swx": {"records": self.REC, "fetched_at": self.F}},
                               datetime(2026, 12, 24, 7, 5, tzinfo=timezone.utc))

    def test_one_item_per_storm_in_progress_with_a_known_start(self):
        got = self.items()
        self.assertEqual([x["properties"]["id"] for x in got], ["elements:swx:G-2026-12-24T03:00Z"])
        p = got[0]["properties"]
        self.assertIsNone(got[0]["geometry"])
        self.assertEqual((p["tier"], p["precision_class"], p["countries"], p["requirement_ids"]),
                         ("routine", "none", [], ["EL-PIR-14"]))
        self.assertEqual(p["title"], "Geomagnetic storm: NOAA scale level G2 (Moderate), in progress since "
                         + feed._day("2026-12-24T03:00:00Z"))
        self.assertEqual(p["data_as_of"], "2026-12-24T06:42:00Z")
        self.assertNotIn("valid_until", p)
        self.assertEqual(p["sources"][0]["id"], "noaa-swpc")
        self.assertEqual(p["sources"][0]["lane"], "noisefloor-swx")
        self.assertEqual(p["measures"]["noaa_effects"], words()["levels"]["G2"]["effects"])   # NOAA's words, unchanged

    def test_the_item_passes_the_contract_and_gets_its_event_and_signal(self):
        from elements import rev21
        from tic_doctrine import contract, registers
        x = self.items()[0]
        rev21._lane_fields(x["properties"])
        self.assertEqual(x["properties"]["event_start"], "2026-12-24T03:00:00Z")
        self.assertNotIn("event_end", x["properties"])
        self.assertEqual(x["properties"]["signal"]["value"], 2)
        errs = [m for _, sev, m in contract.check(x, registers.ids(ROOT / "doctrine")) if sev == "error"]
        self.assertEqual(errs, [])

    def test_an_ended_storm_carries_its_end(self):
        x = feed.swx_item(self.REC["events"][1], self.REC, self.F)
        p = x["properties"]
        self.assertEqual(p["valid_until"], "2026-12-24T00:00:00Z")
        self.assertEqual(p["data_as_of"], "2026-12-24T00:00:00Z")
        self.assertFalse(p["measures"]["in_progress"])
        self.assertIn(" to ", p["title"])
        same_day = feed.swx_item(dict(self.REC["events"][1], end="2026-12-23T23:59:00Z"), self.REC, self.F)
        self.assertTrue(same_day["properties"]["title"].endswith(", 21:00 to 23:59 UTC"))


class FeedLane(unittest.TestCase):
    """The storm lane in the feed build and the history log (tools/elements.py log_history, elements/history.py)."""
    OPEN = {"id": "G-2026-12-24T03:00Z", "scale": "G", "level_max": 2, "value_max": 5.67, "start": "2026-12-24T03:00:00Z",
            "peak": "2026-12-24T03:00:00Z", "end": None, "open": True, "basis": "NOAA planetary Kp", "estimated": True}
    DONE = {"id": "G-2026-12-23T15:00Z", "scale": "G", "level_max": 1, "start": "2026-12-23T15:00:00Z",
            "peak": "2026-12-23T15:00:00Z", "end": "2026-12-23T18:00:00Z", "open": False}
    OLD = {"id": "G-2026-12-19T15:00Z", "scale": "G", "level_max": 1, "start": "2026-12-19T15:00:00Z",
           "end": "2026-12-19T18:00:00Z", "open": False}
    DROPPED = {"id": "G-2026-12-23T21:00Z", "scale": "G", "level_max": 1, "start": "2026-12-23T21:00:00Z",
               "end": None, "open": False, "estimated": True, "end_unknown": True}

    KEEP = {"id": "S-2026-12-20T00:00Z", "scale": "S", "level_max": 1, "start": "2026-12-20T00:00:00Z", "open": True}
    KEEP_ID = "elements:swx:S-2026-12-20T00:00Z"   # in every step: a feed with no items ends nothing

    @staticmethod
    def when(s):
        return datetime.fromisoformat(s.replace("Z", "+00:00"))

    def data(self, at, events, read=True):
        ok = {"last_ok": at, "checked_at": at, "failures": 0}
        health = {src: dict(ok) for src in cli.LANES.values()}
        health[cli.SWX_LANE] = dict(ok) if read else {"last_ok": "2026-12-24T05:00:00Z", "checked_at": at, "failures": 1}
        d = {k: {"records": [], "fetched_at": at} for k in cli.LANES}
        rec = {"noaa_updated": at, "generated": at, "current": read, "events": events}
        return d | {"health": health, "firms_daily": {}, "firms_climatology": {},
                    "swx": {"records": rec, "fetched_at": health[cli.SWX_LANE]["last_ok"]}}

    def step(self, state, at, events, read=True):
        """One history step as tools/elements.py log_history takes it, without the files."""
        now, d, gone = self.when(at), self.data(at, events + [self.KEEP], read), []
        fc = feed.build(d, now, ended=gone, open_ids=set(state.get("open") or {}))
        cli.keep_ended_version(state, gone)
        state, lines = cli.history.update(state, fc, d["health"], now, cli.caught_storms(d, gone, now), edits=True)
        cli.history.end_reasons(lines, fc, now)
        return state, [x for x in lines if x["id"] != self.KEEP_ID], fc

    def ids(self, fc):
        return [f["properties"]["id"] for f in fc["features"] if f["properties"]["id"] != self.KEEP_ID]

    def test_a_storm_in_progress_is_in_the_feed_with_its_lane_in_the_health_block(self):
        state, lines, fc = self.step({}, "2026-12-24T07:00:00Z", [self.OPEN])
        self.assertEqual(fc["dropped"], [])
        self.assertEqual(self.ids(fc), ["elements:swx:G-2026-12-24T03:00Z"])
        p = next(f["properties"] for f in fc["features"] if f["properties"]["id"] != self.KEEP_ID)
        self.assertEqual((p["event_start"], p["signal"]["value"], p["link"]),
                         ("2026-12-24T03:00:00Z", 2, "https://elements.theintelligence.company/#sec-space"))
        self.assertIn("provisional", p["measures"]["estimated_note"])
        self.assertEqual(fc["health"]["noisefloor-swx"]["state"], "fresh")
        self.assertEqual(fc["health"]["noisefloor-swx"]["data_as_of"], "2026-12-24T07:00:00Z")   # keyed by the lane
        self.assertNotIn("noaa-swpc", fc["health"])
        self.assertEqual(fc["generated_at"], "2026-12-24T07:00:00Z")
        self.assertEqual([(x["change"], x["lane"]) for x in lines], [("new", "noisefloor-swx")])
        self.assertIn("swx", cli.FEED_SOURCES)

    def test_the_storm_ends_in_the_log_with_its_end_and_noaas_reason(self):
        state, _, _ = self.step({}, "2026-12-24T07:00:00Z", [self.OPEN])
        state, lines, _ = self.step(state, "2026-12-24T08:00:00Z", [dict(self.OPEN, level_max=3)])
        self.assertEqual([x["change"] for x in lines], ["edited"])        # a higher peak is an edit, not a new item
        over = dict(self.OPEN, level_max=3, end="2026-12-24T09:00:00Z", open=False, estimated=False)
        state, lines, fc = self.step(state, "2026-12-24T10:30:00Z", [over])
        self.assertEqual(self.ids(fc), [])
        self.assertEqual([x["change"] for x in lines], ["ended"])
        x = lines[0]
        self.assertEqual(x["end_reason"], "NOAA's scale fell below level 1")
        self.assertEqual(x["ended_at"], "2026-12-24T09:00:00Z")          # the storm's end, after its last sighting
        p = x["item"]["properties"]
        self.assertEqual((p["valid_until"], p["event_end"], p["measures"]["in_progress"], p["measures"]["level_max"]),
                         ("2026-12-24T09:00:00Z", "2026-12-24T09:00:00Z", False, 3))
        self.assertEqual(list(state["open"]), [self.KEEP_ID])
        # the same ended storm on the next run is not logged again as one caught between runs
        state, lines, _ = self.step(state, "2026-12-24T11:00:00Z", [over])
        self.assertEqual(lines, [])

    def test_an_end_before_the_last_sighting_is_dated_to_that_sighting(self):
        state, _, _ = self.step({}, "2026-12-24T09:30:00Z", [self.OPEN])
        over = dict(self.OPEN, end="2026-12-24T09:00:00Z", open=False)
        _, lines, _ = self.step(state, "2026-12-24T10:30:00Z", [over])
        self.assertEqual((lines[0]["ended_at"], lines[0]["item"]["properties"]["valid_until"]),
                         ("2026-12-24T09:30:00Z", "2026-12-24T09:00:00Z"))

    def test_a_storm_the_file_stops_listing_ends_without_an_end_time(self):
        state, _, _ = self.step({}, "2026-12-23T22:00:00Z", [dict(self.DROPPED, open=True, end_unknown=False)])
        state, lines, _ = self.step(state, "2026-12-24T01:00:00Z", [self.DROPPED])
        x = lines[0]
        self.assertEqual((x["change"], x["end_reason"], x["ended_at"]),
                         ("ended", "Noisefloor's file no longer lists it", "2026-12-24T01:00:00Z"))
        p = x["item"]["properties"]
        self.assertNotIn("valid_until", p)
        self.assertTrue(p["title"].endswith("end not given"))
        self.assertIn("stopped listing", p["measures"]["end_note"])

    def test_a_file_not_read_ends_nothing(self):
        state, _, _ = self.step({}, "2026-12-24T07:00:00Z", [self.OPEN])
        # the record kept from the last good read still shows the storm; a build without it must not end it either
        for events in ([self.OPEN], []):
            state2, lines, _ = self.step(copy.deepcopy(state), "2026-12-24T12:00:00Z", events, read=False)
            self.assertEqual([x["change"] for x in lines if x["change"] == "ended"], [])
            self.assertIn("elements:swx:G-2026-12-24T03:00Z", state2["open"])

    def test_storms_that_began_and_ended_between_runs_are_logged_once(self):
        events = [self.DONE, self.OLD, self.DROPPED, dict(self.DONE, id="G-x", start_truncated=True)]
        state, lines, fc = self.step({"since": "2026-11-13T00:00:00Z"}, "2026-12-24T07:00:00Z", events)
        self.assertEqual(self.ids(fc), [])
        # only the storm with an end in the last 3 days: not the old one, the one with no end, or one with no start
        self.assertEqual([(x["change"], x["id"], x.get("seen_live")) for x in lines],
                         [("new", "elements:swx:G-2026-12-23T15:00Z", False), ("ended", "elements:swx:G-2026-12-23T15:00Z", False)])
        self.assertEqual((lines[1]["end_reason"], lines[1]["ended_at"]), ("began and ended between runs", "2026-12-23T18:00:00Z"))
        _, lines, _ = self.step(state, "2026-12-24T07:30:00Z", events)
        self.assertEqual(lines, [])
        _, lines, _ = self.step({"since": "2026-11-13T00:00:00Z"}, "2026-12-24T07:00:00Z", events, read=False)
        self.assertEqual(lines, [])                                       # nothing is caught on a file not read


class Words(unittest.TestCase):
    def test_noaas_words_for_a_level(self):
        text = words()
        self.assertIs(swx.catalog_text(), swx.catalog_text())
        self.assertEqual(swx.catalog_text(), text)
        self.assertEqual(sorted(text["levels"]), sorted(f"{s}{n}" for s in "GSR" for n in range(1, 6)))
        self.assertTrue(all(v["descriptor"] and v["effects"] and v["measure"] for v in text["levels"].values()))
        g2 = swx.level_text(text, "G", 2)
        self.assertEqual(g2["descriptor"], "Moderate")
        self.assertEqual(g2["measure"], "Kp = 6")
        self.assertIn("(typically 55° geomagnetic lat.)", g2["effects"][2]["text"])
        self.assertEqual(swx.level_text(text, "S", 1)["effects"][2],
                         {"label": "Other systems:", "text": "Minor impacts on HF radio in the polar regions."})
        self.assertIsNone(swx.level_text(text, "G", 0))
        self.assertIsNone(swx.level_text(None, "G", 2))
        self.assertEqual(swx.level_text({"G": {"2": {"descriptor": "Moderate"}}}, "G", 2), {"descriptor": "Moderate"})

    def test_the_latitude_drawn_is_the_one_in_noaas_sentence(self):
        text = words()
        got = {n: (swx_draw.named_latitude(swx.level_text(text, "G", n)) or [None])[0] for n in range(1, 6)}
        self.assertEqual(got, {1: None, 2: 55, 3: 50, 4: 45, 5: 40})
        for s in ("S", "R"):
            for n in range(1, 6):
                self.assertIsNone(swx_draw.named_latitude(swx.level_text(text, s, n)))


def angle(a, b):
    """Degrees between two [lon, lat] points on the sphere."""
    (x1, y1), (x2, y2) = [(math.radians(p[0]), math.radians(p[1])) for p in (a, b)]
    return math.degrees(math.acos(max(-1, min(1, math.sin(y1) * math.sin(y2) + math.cos(y1) * math.cos(y2) * math.cos(x1 - x2)))))


class Shapes(unittest.TestCase):
    def test_dipole_line_keeps_its_distance_from_the_geomagnetic_pole(self):
        for lat in (40, 45, 50, 55):
            for south in (False, True):
                line = swx_draw.dipole_line(lat, south)
                pole = swx_draw.POLES["south" if south else "north"]
                self.assertEqual((line[0][0], line[-1][0]), (-180.0, 180.0))
                self.assertEqual(line[0][1], line[-1][1])
                self.assertEqual([p[0] for p in line], sorted(p[0] for p in line))
                for p in line[1:-1]:
                    self.assertAlmostEqual(angle(p, pole), 90 - lat, delta=0.05)
        north = swx_draw.dipole_line(55)
        # 55 degrees geomagnetic runs furthest south over North America (the pole leans that way) and furthest
        # north over Siberia
        low, high = min(north, key=lambda p: p[1]), max(north, key=lambda p: p[1])
        self.assertAlmostEqual(low[1], 55 - 9.2, delta=0.3)
        self.assertAlmostEqual(low[0], -72.8, delta=3.1)
        self.assertAlmostEqual(high[1], 55 + 9.2, delta=0.3)
        self.assertAlmostEqual(high[0], 107.2, delta=3.1)

    def test_subsolar_point(self):
        # December solstice 2026 (21 Dec, 20:50 UTC): the Sun is overhead at 23.44 S
        lon, lat = swx_draw.subsolar(datetime(2026, 12, 21, 20, 50, tzinfo=timezone.utc))
        self.assertAlmostEqual(lat, -23.44, delta=0.02)
        # March equinox 2026 (20 Mar, 14:46 UTC): on the equator
        self.assertAlmostEqual(swx_draw.subsolar(datetime(2026, 3, 20, 14, 46, tzinfo=timezone.utc))[1], 0.0, delta=0.02)
        # 3 Nov, 12:00 UTC: the equation of time is +16.4 minutes, so the Sun crossed Greenwich 16.4 minutes
        # earlier and is 4.1 degrees to the west
        lon, lat = swx_draw.subsolar(datetime(2026, 11, 3, 12, 0, tzinfo=timezone.utc))
        self.assertAlmostEqual(lon, -4.1, delta=0.1)
        self.assertAlmostEqual(lat, -15.1, delta=0.2)
        # the longitude moves 15 degrees west an hour
        a = swx_draw.subsolar(datetime(2026, 6, 1, 0, 0, tzinfo=timezone.utc))[0]
        b = swx_draw.subsolar(datetime(2026, 6, 1, 6, 0, tzinfo=timezone.utc))[0]
        self.assertAlmostEqual((a - b) % 360, 90.0, delta=0.05)

    def test_sunlit_ring_is_ninety_degrees_from_the_subsolar_point(self):
        for when in (datetime(2026, 12, 10, 9, 42, tzinfo=timezone.utc), datetime(2026, 6, 21, 3, 0, tzinfo=timezone.utc)):
            lon, dec = swx_draw.subsolar(when)
            ring = swx_draw.sunlit_ring(lon, dec)
            self.assertEqual(ring[0], ring[-1])
            for p in ring[:-3]:
                self.assertAlmostEqual(angle(p, [lon, dec]), 90.0, delta=0.05)
            pole = ring[-2][1]
            self.assertEqual(pole, 90.0 if dec > 0 else -90.0)         # closed over the pole in daylight
        ring = swx_draw.sunlit_ring(10.0, 0.0)                           # an equinox still gives a ring
        self.assertEqual(len(ring), len(swx_draw.sunlit_ring(10.0, 5.0)))

    def test_each_hazard_gets_the_shape_its_words_allow(self):
        text = words()
        g2 = swx_draw.shape({"scale": "G", "level_max": 2}, swx.level_text(text, "G", 2))
        self.assertEqual((g2["kind"], g2["latitude"]), ("geomagnetic-latitude", 55))
        self.assertIn("as low as New York and Idaho", g2["quote"])
        self.assertIn("not a forecast", g2["says"])
        self.assertEqual(swx_draw.shape({"scale": "G", "level_max": 1}, swx.level_text(text, "G", 1))["kind"], "poles")
        self.assertEqual(swx_draw.shape({"scale": "G", "level_max": 3}, None)["kind"], "poles")       # no words, no line
        self.assertEqual(swx_draw.shape({"scale": "S", "level_max": 4}, swx.level_text(text, "S", 4))["kind"], "poles")
        r = swx_draw.shape({"scale": "R", "level_max": 2, "peak": "2026-12-10T09:42:00Z"}, None)
        self.assertEqual(r["kind"], "sunlit-side")
        self.assertAlmostEqual(r["subsolar"][1], -22.9, delta=0.1)
        # 09:42 UTC, equation of time +7 minutes: 2.3 hours before noon at Greenwich less 1.8 degrees
        self.assertAlmostEqual(r["subsolar"][0], 32.7, delta=0.2)
        self.assertEqual(swx_draw.shape({"scale": "R", "level_max": 1, "peak": None}, None)["kind"], "none")


class SiteFile(unittest.TestCase):
    def test_site_file_gives_each_event_noaas_words_and_its_shape(self):
        rec = swx.reading(doc("current_episodes.json"), None, NOW)
        out = swx.site_file(rec, {"read_at": "2026-12-10T18:20:00Z", "error": None}, NOW)
        self.assertEqual((out["contract"], out["current"], out["file"]), ("nf-swx/1", True, swx.URL))
        ev = {e["id"]: e for e in out["events"]}
        self.assertEqual(len(ev), 4)
        g3 = ev["G-2026-12-08T09:00Z"]
        self.assertEqual((g3["hazard"], g3["noaa"]["descriptor"], g3["drawn"]["latitude"]), ("Geomagnetic storm", "Strong", 50))
        self.assertEqual(ev["R-2026-12-10T09:31Z"]["drawn"]["kind"], "sunlit-side")
        self.assertEqual(ev["S-2026-12-10T07:25Z"]["drawn"]["kind"], "poles")
        self.assertEqual(len(out["level_text"]), 15)
        self.assertEqual(out["scale_text_source"]["url"], "https://www.spaceweather.gov/noaa-scales-explanation")
        self.assertEqual(out["scale_text_source"]["carried_by"], "file")     # the file's own copy comes first
        json.dumps(out)

    def test_events_older_than_seven_days_leave_the_page_and_stay_in_the_record(self):
        rec = swx.reading(doc("current_episodes.json"), None, NOW)
        out = swx.site_file(rec, None, NOW + timedelta(days=4))
        self.assertIn("G-2026-12-08T09:00Z", [e["id"] for e in out["events"]])
        out = swx.site_file(rec, None, NOW + timedelta(days=8))
        self.assertEqual([e["id"] for e in out["events"]], ["S-2026-12-10T07:25Z", "G-2026-12-10T12:00Z"][::-1])   # the open ones

    def test_nothing_read_yet_is_an_empty_file_not_an_error(self):
        out = swx.site_file({}, None, NOW)
        self.assertEqual((out["events"], out["generated"], out["current"]), ([], None, None))

    def test_without_wording_in_the_file_the_catalog_copy_is_used(self):
        rec = swx.reading(doc(), None, NOW)                              # the file carries no NOAA wording
        self.assertIsNone(rec["scale_text"])
        out = swx.site_file(rec, None, NOW)
        g = next(e for e in out["events"] if e["scale"] == "G")
        self.assertEqual((g["noaa"]["descriptor"], g["drawn"]["kind"], g["drawn"]["latitude"]), ("Moderate", "geomagnetic-latitude", 55))
        self.assertEqual(out["scale_text_source"]["carried_by"], "catalog")
        self.assertEqual(out["scale_text_source"]["read"], "2026-12-11")

    def test_with_no_wording_at_all_no_latitude_is_drawn(self):
        rec = swx.reading(doc(), None, NOW)
        out = swx.site_file(rec, None, NOW, catalog=None)
        g = next(e for e in out["events"] if e["scale"] == "G")
        self.assertIsNone(g["noaa"])
        self.assertEqual(g["drawn"]["kind"], "poles")
        self.assertEqual((out["level_text"], out["scale_text_source"]), ({}, None))

    def test_a_flare_event_kept_by_reading_says_which_minute_is_drawn(self):
        r = swx_draw.shape({"scale": "R", "level_max": 1, "peak": "2026-12-10T18:01:00Z", "times": "read"}, None)
        self.assertIn("at the reading that showed its highest level", r["says"])
        r = swx_draw.shape({"scale": "R", "level_max": 1, "peak": "2026-12-10T09:42:00Z", "times": "source"}, None)
        self.assertIn("at the flare's peak", r["says"])


if __name__ == "__main__":
    unittest.main()
