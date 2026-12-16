"""Offline tests: an earthquake keeps one history through a change of its USGS id (feed.usgs_subjects), and an ended
line says why the item ended (history.end_reasons).

The USGS feature is the one recorded on 9 Dec 2026 from the 4.5_week feed, trimmed: the M5.4 south of Unalaska of
4 Dec 2026 03:23:21Z, first published by the Alaska network as aka2026xysdxv (M5.1) and then by NEIC as us6000ufjc.
Under the id alone, Elements ended the first after one run and opened the second as a new earthquake."""
import copy
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from elements import feed, history, sources, tsunami  # noqa: E402

NEIC = {"type": "Feature", "id": "us6000ufjc",
        "properties": {"mag": 5.4, "place": "121 km S of Unalaska, Alaska", "time": 1796354601690,
                       "updated": 1796787206436, "url": "https://earthquake.usgs.gov/earthquakes/eventpage/us6000ufjc",
                       "alert": "green", "tsunami": 0, "sig": 449, "net": "us", "ids": ",us6000ufjc,aka2026xysdxv,"},
        "geometry": {"type": "Point", "coordinates": [-166.6302, 52.7821, 17.493]}}
ALASKA = copy.deepcopy(NEIC)
ALASKA["id"] = "aka2026xysdxv"
ALASKA["properties"].update({"mag": 5.1, "net": "ak", "ids": ",aka2026xysdxv,",
                             "url": "https://earthquake.usgs.gov/earthquakes/eventpage/aka2026xysdxv"})
OLD, NEW = "elements:usgs:aka2026xysdxv", "elements:usgs:us6000ufjc"
HEALTH_LANES = ("usgs-earthquakes", "emsc", "gdacs", "nhc", "copernicus-ems")


def t(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def stamp(when):
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def data(when, usgs=(), emsc=()):
    at = stamp(when)
    d = {k: {"records": [], "fetched_at": at} for k in ("usgs", "gdacs", "nhc", "cems", "emsc")}
    d["usgs"]["records"] = sources.parse_usgs({"features": list(usgs)})
    d["emsc"]["records"] = list(emsc)
    d["health"] = {k: {"last_ok": at, "checked_at": at} for k in HEALTH_LANES}
    return d


def step(state, when, usgs=(), emsc=()):
    """One history step as tools/elements.py log_history runs it: (state, lines, feed)."""
    d = data(when, usgs, emsc)
    fc = feed.build(d, when, subjects=feed.usgs_subjects(state))
    state, lines = history.update(state, fc, d["health"], when, edits=True)
    history.end_reasons(lines, fc, when)
    return state, lines, fc


def emsc_rec(unid, when, lat, lon, mag=5.0, auth="EMSC"):
    return {"id": unid, "mag": mag, "magtype": "mb", "time": stamp(when), "updated": stamp(when), "region": "Fox Islands",
            "depth_km": 20.0, "authority": auth, "lat": lat, "lon": lon, "countries": [],
            "url": f"https://www.seismicportal.eu/eventdetails.html?unid={unid}"}


def changes(lines):
    return [(x["change"], x["id"]) for x in lines]


class UsgsIdChanged(unittest.TestCase):
    T1, T2, T3 = t("2026-12-04T03:36:00Z"), t("2026-12-04T04:06:00Z"), t("2026-12-04T04:36:00Z")

    def test_parse_keeps_every_id_in_the_order_given(self):
        self.assertEqual(sources.parse_usgs({"features": [NEIC]})[0]["ids"], ["us6000ufjc", "aka2026xysdxv"])
        self.assertEqual(sources.parse_usgs({"features": [ALASKA]})[0]["ids"], ["aka2026xysdxv"])
        bare = copy.deepcopy(ALASKA)
        del bare["properties"]["ids"]
        self.assertEqual(sources.parse_usgs({"features": [bare]})[0]["ids"], [])

    def test_a_new_preferred_id_is_an_edit_of_the_same_earthquake_not_an_end_and_a_new_one(self):
        s1, l1, _ = step({}, self.T1, [ALASKA])
        self.assertEqual(changes(l1), [("new", OLD)])
        s2, l2, fc = step(s1, self.T2, [NEIC])
        self.assertEqual([x["change"] for x in l2], ["edited"])        # under the id alone: ended, then new
        self.assertEqual((l2[0]["id"], l2[0]["subject_id"]), (NEW, OLD))
        self.assertEqual(l2[0]["first_seen"], stamp(self.T1))
        self.assertEqual(list(s2["open"]), [OLD])
        p = fc["features"][0]["properties"]
        self.assertEqual((p["id"], p["subject_id"]), (NEW, OLD))
        self.assertEqual(p["measures"]["ids"], ["us6000ufjc", "aka2026xysdxv"])
        self.assertEqual(p["link"], NEIC["properties"]["url"])

    def test_the_subject_holds_on_later_runs_and_when_usgs_drops_the_old_id_from_its_list(self):
        s1, _, _ = step({}, self.T1, [ALASKA])
        s2, _, _ = step(s1, self.T2, [NEIC])
        alone = copy.deepcopy(NEIC)
        alone["properties"]["ids"] = ",us6000ufjc,"
        s3, l3, fc = step(s2, self.T3, [alone])
        self.assertEqual([x["change"] for x in l3], ["edited"])        # measures.ids left; still no end and no new item
        self.assertEqual(list(s3["open"]), [OLD])
        self.assertEqual(fc["features"][0]["properties"]["subject_id"], OLD)
        # the build after the history step reads the same subject from the state alone
        built = feed.build(data(self.T3, [alone]), self.T3, state=s3)
        self.assertEqual(built["features"][0]["properties"]["subject_id"], OLD)
        self.assertEqual(built["dropped"], [])

    def test_an_earthquake_with_one_id_is_its_own_subject_and_carries_no_id_list(self):
        _, _, fc = step({}, self.T1, [ALASKA])
        p = fc["features"][0]["properties"]
        self.assertEqual(p["subject_id"], OLD)
        self.assertNotIn("ids", p["measures"])

    def test_an_earthquake_that_ended_and_returns_under_its_other_id_reopens_as_the_same_subject(self):
        other = copy.deepcopy(NEIC)                          # a second earthquake: a feed with no items ends nothing
        other["id"] = "us6000zzzz"
        other["properties"].update({"ids": ",us6000zzzz,", "time": NEIC["properties"]["time"] - 86400000})
        s1, _, _ = step({}, self.T1, [ALASKA, other])
        s2, l2, _ = step(s1, self.T2, [other])
        self.assertEqual(changes(l2), [("ended", OLD)])
        s3, l3, _ = step(s2, self.T3, [NEIC, other])
        self.assertEqual(changes(l3), [("new", NEW)])
        self.assertEqual(sorted(s3["open"]), [OLD, "elements:usgs:us6000zzzz"])

    def test_two_events_never_share_a_subject(self):
        other = copy.deepcopy(NEIC)
        other["id"] = "us6000zzzz"
        other["properties"].update({"ids": ",us6000zzzz,aka2026xysdxv,", "time": NEIC["properties"]["time"] + 600000})
        s1, _, _ = step({}, self.T1, [ALASKA])
        _, _, fc = step(s1, self.T2, [NEIC, other])
        self.assertEqual(sorted(f["properties"]["subject_id"] for f in fc["features"]),
                         sorted([OLD, "elements:usgs:us6000zzzz"]))

    def test_an_event_merged_into_another_is_superseded_by_it(self):
        twin = copy.deepcopy(ALASKA)
        twin["id"] = "at00twin"
        twin["properties"]["ids"] = ",at00twin,"
        s1, _, _ = step({}, self.T1, [ALASKA, twin])
        merged = copy.deepcopy(NEIC)
        merged["properties"]["ids"] = ",us6000ufjc,aka2026xysdxv,at00twin,"
        _, l2, _ = step(s1, self.T2, [merged])
        ended = [x for x in l2 if x["change"] == "ended"]
        self.assertEqual([x["id"] for x in ended], ["elements:usgs:at00twin"])
        self.assertEqual(ended[0]["end_reason"], f"superseded by {NEW}")
        self.assertEqual(ended[0]["superseded_by"], NEW)
        self.assertEqual(list(ended[0])[-1], "item")


class EmscMatched(unittest.TestCase):
    def test_an_emsc_only_earthquake_that_usgs_now_reports_is_superseded_not_just_gone(self):
        origin = t("2026-12-04T03:23:21Z")
        e = emsc_rec("20261204_0000042", origin + timedelta(seconds=2), 52.8, -166.6)
        s1, l1, _ = step({}, t("2026-12-04T03:36:00Z"), [], [e])
        self.assertEqual(changes(l1), [("new", "elements:emsc:20261204_0000042")])
        _, l2, _ = step(s1, t("2026-12-04T04:06:00Z"), [ALASKA], [e])
        ended = [x for x in l2 if x["change"] == "ended"]
        self.assertEqual([x["id"] for x in ended], ["elements:emsc:20261204_0000042"])
        self.assertEqual(ended[0]["end_reason"], f"superseded by {OLD}")
        self.assertEqual(ended[0]["superseded_by"], OLD)
        self.assertEqual(ended[0]["ended_at"], "2026-12-04T04:06:00Z")


def ended_line(lane, last_seen, at, **props):
    p = {"id": f"elements:x:{lane}", "sources": [{"id": lane}], **props}
    return {"format": "tic-history/1", "at": at, "change": "ended", "id": p["id"], "program": "elements", "lane": lane,
            "first_seen": "2026-11-20T00:00:00Z", "last_seen": last_seen, "peak_tier": "routine", "updates": 0,
            "ended_at": at, "end_reason": "left the feed", "item": {"type": "Feature", "properties": p}}


class EndReasons(unittest.TestCase):
    NOW = t("2026-12-02T18:00:00Z")
    EMPTY = {"features": []}

    def reason(self, lane, last_seen="2026-12-02T17:30:00Z", feed_=None, **props):
        x = ended_line(lane, last_seen, stamp(self.NOW), **props)
        history.end_reasons([x], feed_ or self.EMPTY, self.NOW)
        return x["end_reason"], x["ended_at"]

    def test_a_quake_that_aged_out_ends_at_its_origin_plus_seven_days_not_at_the_run_after_a_gap(self):
        # the gap of 1-2 Dec 2026: last seen 1 Dec 12:00Z, the next run 2 Dec 18:00Z
        for lane in ("usgs-earthquakes", "emsc", "noaa-tsunami"):
            self.assertEqual(self.reason(lane, "2026-12-01T12:00:00Z", data_as_of="2026-11-24T20:00:00Z"),
                             ("aged out of the 7-day window", "2026-12-01T20:00:00Z"), lane)

    def test_the_end_is_never_before_the_last_sighting(self):
        self.assertEqual(self.reason("usgs-earthquakes", "2026-12-02T17:30:00Z", data_as_of="2026-11-25T17:29:00Z"),
                         ("aged out of the 7-day window", "2026-12-02T17:30:00Z"))

    def test_a_quake_that_left_early_says_so_and_ends_at_the_run(self):
        self.assertEqual(self.reason("usgs-earthquakes", data_as_of="2026-11-30T05:00:00Z"),
                         ("left the feed before the end of the 7-day window", "2026-12-02T18:00:00Z"))

    def test_the_tsunami_window_is_the_one_the_feed_shows(self):
        self.assertEqual(history.WINDOW_DAYS["noaa-tsunami"], tsunami.SHOW_DAYS)

    def test_a_warning_that_ran_out_reached_its_stated_end(self):
        x = ended_line("nws-alerts", "2026-12-02T17:30:00Z", stamp(self.NOW), valid_until="2026-12-02T17:45:00Z")
        x["ended_at"] = "2026-12-02T17:45:00Z"             # the kit's end_time: valid_until since the last sighting
        history.end_reasons([x], self.EMPTY, self.NOW)
        self.assertEqual((x["end_reason"], x["ended_at"]), ("reached its stated end", "2026-12-02T17:45:00Z"))

    def test_a_warning_gone_before_its_end_left_early(self):
        self.assertEqual(self.reason("meteoalarm", valid_until="2026-12-03T06:00:00Z"),
                         ("left the feed before its stated end", "2026-12-02T18:00:00Z"))

    def test_gdacs_says_which_end_it_was(self):
        m = {"current": False, "to": "2026-11-30T00:00:00Z"}
        self.assertEqual(self.reason("gdacs", valid_until="2026-11-30T00:00:00Z", measures=m)[0],
                         "GDACS reports the event ended")
        self.assertEqual(self.reason("gdacs", valid_until="2026-12-07T00:00:00Z", measures=m)[0],
                         f"no GDACS report for {feed.GDACS_GRACE_DAYS} days")

    def test_a_firms_country_ends_below_the_floor(self):
        self.assertEqual(self.reason("nasa-firms")[0], f"fewer than {feed.FIRE_KEEP} detections in the past 24 hours")

    def test_nothing_more_known_keeps_the_kit_reason(self):
        self.assertEqual(self.reason("nifc-wfigs"), ("left the feed", "2026-12-02T18:00:00Z"))
        self.assertEqual(self.reason("nws-alerts", valid_until="2026-12-02T10:00:00Z")[0], "left the feed")

    def test_other_lines_are_left_alone_and_the_reasons_are_counted(self):
        caught = ended_line("nws-alerts", None, stamp(self.NOW))
        caught["end_reason"] = "issued and ended between runs"
        new = {"change": "new", "id": "elements:x:1", "lane": "emsc", "item": {"properties": {}}}
        aged = ended_line("emsc", "2026-12-02T17:30:00Z", stamp(self.NOW), data_as_of="2026-11-25T17:40:00Z")
        counts = history.end_reasons([caught, new, aged], self.EMPTY, self.NOW)
        self.assertEqual(caught["end_reason"], "issued and ended between runs")
        self.assertNotIn("end_reason", new)
        self.assertEqual(counts, {"aged out of the 7-day window": 1})


if __name__ == "__main__":
    unittest.main()
