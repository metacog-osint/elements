"""Offline tests for Elements' US weather lane (NWS alerts, SPC Day 1 outlook). Fixtures copy the live formats of
api.weather.gov and spc.noaa.gov on 31 Oct 2026 (trimmed)."""
import json
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from elements import feed, weather  # noqa: E402
from tic_doctrine import contract, registers  # noqa: E402

NOW = datetime(2026, 11, 1, 2, 0, tzinfo=timezone.utc)
FETCHED = "2026-11-01T01:56:00Z"
POLY = {"type": "Polygon", "coordinates": [[[-159.7, 22.0], [-159.3, 22.0], [-159.3, 22.2], [-159.7, 22.2], [-159.7, 22.0]]]}


def alert(event, severity, area, same, vtec=None, geometry=None, sent="2026-10-31T16:24:00-10:00", ends="2026-10-31T17:45:00-10:00", aid="a1"):
    return {"type": "Feature", "geometry": geometry,
            "properties": {"@id": f"https://api.weather.gov/alerts/urn:oid:2.49.0.1.840.0.{aid}", "id": f"urn:oid:2.49.0.1.840.0.{aid}",
                           "event": event, "severity": severity, "urgency": "Expected", "certainty": "Likely",
                           "senderName": "NWS Honolulu HI", "areaDesc": area, "sent": sent, "onset": sent, "ends": ends,
                           "expires": ends, "messageType": "Alert", "geocode": {"SAME": same, "UGC": ["XXZ001"]},
                           "parameters": {"VTEC": [vtec]} if vtec else {}}}


NWS = {"type": "FeatureCollection", "features": [
    alert("Flash Flood Warning", "Severe", "Kauai, HI", ["015007"], "/O.CON.PHFO.FF.W.0058.000000T0000Z-261101T0345Z/", POLY, aid="ff"),
    # one Flood Watch in two segments with different actions: one event
    alert("Flood Watch", "Severe", "Northwest Plateau; Hualapai Mountains", ["004015"], "/O.CON.KVEF.FA.A.0007.000000T0000Z-261102T1200Z/", aid="w1",
          sent="2026-10-31T13:00:00-07:00", ends="2026-11-02T05:00:00-07:00"),
    alert("Flood Watch", "Severe", "Lake Havasu and Fort Mohave", ["004015", "032003"], "/O.EXT.KVEF.FA.A.0007.000000T0000Z-261102T1200Z/", aid="w2",
          sent="2026-10-31T14:00:00-07:00", ends="2026-11-02T05:00:00-07:00"),
    alert("Storm Warning", "Severe", "Kiska to Attu Pacific Side", ["058178"], "/O.NEW.PAFC.SR.W.7189.000000T0000Z-261102T1300Z/", aid="sr"),
    alert("Tornado Warning", "Extreme", "San Juan, PR", ["072127"], "/O.NEW.TJSJ.TO.W.0001.000000T0000Z-261101T0300Z/", aid="to"),
    alert("Small Craft Advisory", "Minor", "Coastal waters", [], "/O.NEW.KJAX.SC.Y.0100.000000T0000Z-261101T0300Z/", aid="sc"),
]}

SPC = {"type": "FeatureCollection", "features": [
    {"type": "Feature", "geometry": {"type": "MultiPolygon", "coordinates": [[[[-100.12345, 35.0], [-95.0, 35.0], [-95.0, 38.0], [-100.12345, 35.0]]]]},
     "properties": {"DN": 2, "VALID": "202611011200", "EXPIRE": "202611021200", "ISSUE": "202611010600", "LABEL": "TSTM",
                    "LABEL2": "General Thunderstorms Risk", "stroke": "#55BB55", "fill": "#C1E9C1"}},
    {"type": "Feature", "geometry": {"type": "MultiPolygon", "coordinates": [[[[-99.0, 35.5], [-96.0, 35.5], [-96.0, 37.0], [-99.0, 35.5]]]]},
     "properties": {"DN": 4, "VALID": "202611011200", "EXPIRE": "202611021200", "ISSUE": "202611010600", "LABEL": "SLGT",
                    "LABEL2": "Slight Risk", "stroke": "#DDAA00", "fill": "#FFE066"}},
    {"type": "Feature", "geometry": {"type": "MultiPolygon", "coordinates": [[[[-98.0, 36.0], [-97.0, 36.0], [-97.0, 36.5], [-98.0, 36.0]]]]},
     "properties": {"DN": 7, "VALID": "202611011200", "EXPIRE": "202611021200", "ISSUE": "202611010600", "LABEL": "MDT",
                    "LABEL2": "Moderate Risk", "stroke": "#CC0000", "fill": "#E06666"}},
]}


class Parse(unittest.TestCase):
    def setUp(self):
        self.n = {e["id"]: e for e in weather.parse_nws(NWS)}

    def test_keeps_severe_and_extreme_and_merges_segments(self):
        self.assertEqual(sorted(self.n), ["KVEF.FA.A.0007.2026", "PAFC.SR.W.7189.2026", "PHFO.FF.W.0058.2026", "TJSJ.TO.W.0001.2026"])
        w = self.n["KVEF.FA.A.0007.2026"]
        self.assertEqual(w["areas"], ["Northwest Plateau", "Hualapai Mountains", "Lake Havasu and Fort Mohave"])
        self.assertEqual(w["counties"], ["04015", "32003"])
        self.assertEqual(w["sent"], "2026-10-31T21:00:00Z")   # the later message
        self.assertEqual(len(w["points"]), 2)                 # Mohave County AZ, Clark County NV

    def test_places(self):
        ff = self.n["PHFO.FF.W.0058.2026"]
        self.assertEqual(ff["geometry"]["type"], "Polygon")
        self.assertEqual(ff["ends"], "2026-11-01T03:45:00Z")
        self.assertEqual(self.n["TJSJ.TO.W.0001.2026"]["countries"], ["PR"])
        sr = self.n["PAFC.SR.W.7189.2026"]                    # a marine zone: no county point, no polygon
        self.assertEqual((sr["points"], sr["geometry"], sr["lat"]), ([], None, None))

    def test_spc(self):
        s = weather.parse_spc(SPC)
        self.assertEqual([(r["label"], r["level"]) for r in s], [("SLGT", 2), ("MDT", 4)])   # general thunder left out
        self.assertEqual(s[0]["expires"], "2026-11-02T12:00:00Z")

    def test_collect_failures_keep_old(self):
        bad = lambda url, timeout=40: (None, "HTTP 503")   # noqa: E731
        self.assertEqual(weather.collect_nws(["old"], bad), (["old"], "HTTP 503"))
        junk = lambda url, timeout=40: (b"not json", None)  # noqa: E731
        got, err = weather.collect_spc(["old"], junk)
        self.assertEqual(got, ["old"])
        self.assertTrue(err.startswith("parse"))


class Feed(unittest.TestCase):
    def test_items(self):
        d = {k: {"records": [], "fetched_at": FETCHED} for k in ("usgs", "gdacs", "nhc", "cems")}
        d["nws"] = {"records": weather.parse_nws(NWS), "fetched_at": FETCHED}
        d["spc"] = {"records": weather.parse_spc(SPC), "fetched_at": FETCHED}
        fc = feed.build(d, NOW)
        self.assertEqual(fc["dropped"], [])
        regs = registers.ids(ROOT / "doctrine")
        for f in fc["features"]:
            self.assertEqual([m for _, sev, m in contract.check(f, regs) if sev == "error"], [], f["properties"]["id"])
        by = {f["properties"]["id"]: f for f in fc["features"]}
        to = by["elements:nws:TJSJ.TO.W.0001.2026"]["properties"]
        self.assertEqual((to["tier"], to["baseline_ref"]["id"]), ("anomaly", "cap-severity"))
        self.assertEqual(to["title"], "Tornado Warning for San Juan, PR (NWS Honolulu HI)")
        w = by["elements:nws:KVEF.FA.A.0007.2026"]
        self.assertEqual((w["geometry"]["type"], w["properties"]["precision_class"], w["properties"]["tier"]),
                         ("MultiPoint", "approximate", "routine"))
        sr = by["elements:nws:PAFC.SR.W.7189.2026"]
        self.assertIsNone(sr["geometry"])
        self.assertEqual(sr["properties"]["precision_class"], "none")
        self.assertEqual(by["elements:spc:day1:mdt"]["properties"]["tier"], "anomaly")
        self.assertEqual(by["elements:spc:day1:slgt"]["properties"]["title"], "SPC Day 1 convective outlook: Slight Risk (level 2 of 5)")
        self.assertEqual(by["elements:spc:day1:slgt"]["geometry"]["coordinates"][0][0][0], [-99.0, 35.5])

    def test_an_alert_sent_after_the_fetch_is_held_to_the_fetch(self):
        late = alert("Tornado Warning", "Extreme", "San Juan, PR", ["072127"], "/O.NEW.TJSJ.TO.W.0002.000000T0000Z-261101T0300Z/",
                     aid="late", sent="2026-11-01T01:58:00Z", ends="2026-11-01T03:00:00Z")
        d = {k: {"records": [], "fetched_at": FETCHED} for k in ("usgs", "gdacs", "nhc", "cems")}
        d["nws"] = {"records": weather.parse_nws({"type": "FeatureCollection", "features": [*NWS["features"], late]}),
                    "fetched_at": FETCHED}
        fc = feed.build(d, NOW)
        self.assertEqual(fc["dropped"], [])
        by = {f["properties"]["id"]: f for f in fc["features"]}
        p = by["elements:nws:TJSJ.TO.W.0002.2026"]["properties"]
        self.assertEqual(p["data_as_of"], FETCHED)
        self.assertEqual(p["measures"]["source_data_as_of"], "2026-11-01T01:58:00Z")   # NWS's own stamp is kept
        earlier = by["elements:nws:KVEF.FA.A.0007.2026"]["properties"]                  # and only where it was ahead
        self.assertEqual(earlier["data_as_of"], "2026-10-31T21:00:00Z")
        self.assertNotIn("source_data_as_of", earlier["measures"])
        regs = registers.ids(ROOT / "doctrine")
        for x in fc["features"]:
            self.assertEqual([m for _, _, m in contract.check(x, regs, rev="2.2") if "later than published_at" in m], [])

    def test_a_day_precision_time_is_not_held(self):
        p = {"data_as_of": "2026-11-02T00:00:00Z", "data_as_of_precision": "day", "published_at": FETCHED, "measures": {}}
        feed.hold_to_fetch([{"properties": p}])
        self.assertEqual((p["data_as_of"], p["measures"]), ("2026-11-02T00:00:00Z", {}))

    def test_long_area_lists_are_cut(self):
        self.assertEqual(feed._area_text(["A", "B", "C"]), "A; B; C")
        long = feed._area_text([f"Zone number {i}" for i in range(20)])
        self.assertTrue(long.endswith("more areas") and len(long) <= 90, long)

    def test_a_long_first_name_is_cut_at_a_word(self):
        # A title of 28 Dec 2026 read "... Counties Above 5000 ft Includi and 2 more areas".
        first = "Western Plumas and Southern Lassen and Eastern Sierra Counties Above 5000 ft Including Lassen Park"
        t = feed._area_text([first, "Mono", "Northern Trinity"])
        self.assertEqual(t, "Western Plumas and Southern Lassen and Eastern Sierra Counties Above… and 2 more areas")
        self.assertEqual(feed._area_text([first]), "Western Plumas and Southern Lassen and Eastern Sierra Counties Above…")
        two = feed._area_text([first, "Mono"])
        self.assertTrue(two.endswith("… and 1 more area"), two)

    def test_a_repeated_area_appears_once(self):
        tahoe = "Greater Lake Tahoe Area"
        self.assertEqual(feed._area_text([tahoe, tahoe, "Mono"]), "Greater Lake Tahoe Area; Mono")
        # Two NWS zones carry the name, one in California and one in Nevada; Kent is a county in Delaware and another
        # in Maryland. Each name is given once, with its states.
        w = alert("Winter Storm Warning", "Severe", f"Mono; {tahoe}; {tahoe}", ["006051", "032005"],
                  "/O.NEW.KREV.WS.W.0001.261101T0000Z-261102T0000Z/", aid="ws")
        w["properties"]["geocode"]["UGC"] = ["CAZ073", "CAZ072", "NVZ002"]
        rec = weather.parse_nws({"type": "FeatureCollection", "features": [w]})
        self.assertEqual(rec[0]["areas"], ["Mono", tahoe, tahoe])                  # the source's own list is kept
        self.assertEqual(rec[0]["area_states"], {tahoe: ["CA", "NV"]})
        d = {k: {"records": [], "fetched_at": FETCHED} for k in ("usgs", "gdacs", "nhc", "cems")}
        d["nws"] = {"records": rec, "fetched_at": FETCHED}
        p = feed.build(d, NOW)["features"][0]["properties"]
        self.assertEqual(p["title"], "Winter Storm Warning for Mono; Greater Lake Tahoe Area (CA, NV) (NWS Honolulu HI)")
        kent = ["New Castle", "Kent", "Inland Sussex", "Delaware Beaches", "Kent", "Queen Anne's", "Talbot", "Caroline"]
        self.assertEqual(feed._area_text(kent, states={"Kent": ["DE", "MD"]}),
                         "New Castle; Kent (DE, MD); Inland Sussex; Delaware Beaches and 3 more areas")
        self.assertNotIn("area_states", weather.parse_nws(NWS)[0])                 # only for a name in two states


def msg(aid, vtec, sent, onset, refs=(), event="High Wind Warning"):
    """One NWS message with its own sent and onset times, replacing the messages in refs: (aid, sent)."""
    f = alert(event, "Severe", "Laramie Valley", ["056001"], vtec, sent=sent, ends="2026-12-10T00:00:00Z", aid=aid)
    f["properties"].update({"onset": onset, "references": [
        {"@id": f"https://api.weather.gov/alerts/urn:oid:2.49.0.1.840.0.{a}", "identifier": f"urn:oid:2.49.0.1.840.0.{a}",
         "sender": "w-nws.webmaster@noaa.gov", "sent": t} for a, t in refs]})
    return f


def one(features, prior=None):
    recs = weather.parse_nws({"features": features}, prior)
    assert len(recs) == 1, [r["id"] for r in recs]
    return recs[0]


class EventStart(unittest.TestCase):
    """An update to a warning in effect gives its own sent time as the onset; the record keeps the event's start."""
    NEW = msg("n1", "/O.NEW.KCYS.HW.W.0046.261209T1200Z-261210T0000Z/", "2026-12-09T08:49:00Z", "2026-12-09T12:00:00Z")
    CON = msg("c1", "/O.CON.KCYS.HW.W.0046.000000T0000Z-261210T0000Z/", "2026-12-09T13:00:00Z", "2026-12-09T13:00:00Z",
              refs=[("n1", "2026-12-09T08:49:00Z")])

    def test_a_continuation_keeps_the_start_and_the_latest_sent(self):
        first = one([self.NEW])
        self.assertEqual((first["onset"], first["sent"], first["first_sent"]),
                         ("2026-12-09T12:00:00Z", "2026-12-09T08:49:00Z", "2026-12-09T08:49:00Z"))
        later = one([self.CON], [first])
        self.assertEqual(later["onset"], "2026-12-09T12:00:00Z")          # not the continuation's sent time
        self.assertEqual(later["sent"], "2026-12-09T13:00:00Z")           # the feed's data_as_of
        self.assertEqual(later["first_sent"], "2026-12-09T08:49:00Z")
        third = one([msg("c2", "/O.CON.KCYS.HW.W.0046.000000T0000Z-261210T0000Z/", "2026-12-09T19:00:00Z",
                         "2026-12-09T19:00:00Z", refs=[("c1", "2026-12-09T13:00:00Z")])], [later])
        self.assertEqual(third["onset"], "2026-12-09T12:00:00Z")

    def test_the_feed_item_starts_at_the_event_start(self):
        rec = one([self.CON], [one([self.NEW])])
        d = {"nws": {"records": [rec], "fetched_at": "2026-12-09T13:06:00Z"}}
        f = feed._weather_items(d, datetime(2026, 12, 9, 13, 6, tzinfo=timezone.utc))[0]
        feed.rev21.finish([f])
        p = f["properties"]
        self.assertEqual((p["event_start"], p["data_as_of"]), ("2026-12-09T12:00:00Z", "2026-12-09T13:00:00Z"))

    def test_issued_and_continued_in_one_catch_up_read(self):
        new = msg("n2", "/O.NEW.KOUN.TO.W.0090.261209T1005Z-261209T1045Z/", "2026-12-09T10:05:00Z", "2026-12-09T10:05:00Z")
        con = msg("c3", "/O.CON.KOUN.TO.W.0090.000000T0000Z-261209T1045Z/", "2026-12-09T10:30:00Z", "2026-12-09T10:30:00Z",
                  refs=[("n2", "2026-12-09T10:05:00Z")])
        for order in ([con, new], [new, con]):                            # the API lists the newest first
            self.assertEqual(one(order)["onset"], "2026-12-09T10:05:00Z")

    def test_a_start_put_back_before_it_begins_is_followed(self):
        ext = msg("e1", "/O.EXT.KCYS.HW.W.0046.261209T1500Z-261210T0000Z/", "2026-12-09T11:00:00Z", "2026-12-09T15:00:00Z",
                  refs=[("n1", "2026-12-09T08:49:00Z")])
        self.assertEqual(one([ext], [one([self.NEW])])["onset"], "2026-12-09T15:00:00Z")
        # ...and once it has begun, the later start is the one kept
        con = msg("c4", "/O.CON.KCYS.HW.W.0046.000000T0000Z-261210T0000Z/", "2026-12-09T16:00:00Z", "2026-12-09T16:00:00Z",
                  refs=[("e1", "2026-12-09T11:00:00Z")])
        self.assertEqual(one([con], [one([ext], [one([self.NEW])])])["onset"], "2026-12-09T15:00:00Z")

    def test_two_segments_start_with_the_first(self):
        a = msg("s1", "/O.NEW.KCYS.HW.W.0046.261209T1200Z-261210T0000Z/", "2026-12-09T08:49:00Z", "2026-12-09T12:00:00Z")
        b = msg("s2", "/O.NEW.KCYS.HW.W.0046.261209T1800Z-261210T0000Z/", "2026-12-09T08:49:00Z", "2026-12-09T18:00:00Z")
        self.assertEqual(one([b, a])["onset"], "2026-12-09T12:00:00Z")

    def test_records_from_before_take_their_first_sighting(self):
        old = [{"id": "KMLB.FL.W.0003.2026", "sent": "2026-12-09T14:02:00Z", "onset": "2026-12-09T14:02:00Z"},
               {"id": "KBYZ.HW.A.0016.2026", "sent": "2026-12-09T17:20:00Z", "onset": "2026-12-11T12:00:00Z"},
               {"id": "PHFO.FW.W.0001.2026", "sent": "2026-12-09T12:11:00Z", "onset": "2026-12-09T12:11:00Z"}]
        firsts = {"KMLB.FL.W.0003.2026": {"onset": "2026-11-01T00:42:00Z", "sent": "2026-11-01T00:42:00Z"},
                  "KBYZ.HW.A.0016.2026": {"onset": "2026-12-10T12:00:00Z", "sent": "2026-12-09T09:00:00Z"}}
        got = {r["id"]: r for r in weather.with_first_sightings(old, firsts)}
        self.assertEqual(got["KMLB.FL.W.0003.2026"]["onset"], "2026-11-01T00:42:00Z")
        self.assertEqual(got["KMLB.FL.W.0003.2026"]["first_sent"], "2026-11-01T00:42:00Z")
        self.assertEqual(got["KBYZ.HW.A.0016.2026"]["onset"], "2026-12-11T12:00:00Z")   # a start still ahead: kept
        self.assertEqual(got["PHFO.FW.W.0001.2026"]["first_sent"], "2026-12-09T12:11:00Z")   # not in the log
        self.assertEqual(old[0]["onset"], "2026-12-09T14:02:00Z")                           # the input is not changed
        done = list(got.values())
        self.assertIs(weather.with_first_sightings(done, firsts), done)                     # nothing left to do


class NewYear(unittest.TestCase):
    """Event numbers start again each year: the key's year is the year the event was first issued."""
    CON = "/O.CON.KMLB.FL.W.0150.000000T0000Z-000000T0000Z/"

    def test_a_warning_continued_after_new_year_keeps_its_key(self):
        prior = [{"id": "KMLB.FL.W.0150.2026", "sent": "2026-12-31T20:00:00Z", "onset": "2026-12-31T18:00:00Z",
                  "first_sent": "2026-12-31T18:00:00Z"}]
        r = one([msg("y1", self.CON, "2027-01-01T00:20:00Z", "2027-01-01T00:20:00Z", event="Flood Warning")], prior)
        self.assertEqual((r["id"], r["onset"]), ("KMLB.FL.W.0150.2026", "2026-12-31T18:00:00Z"))

    def test_without_the_run_before_the_message_it_replaces_gives_the_year(self):
        r = one([msg("y2", self.CON, "2027-01-01T00:20:00Z", "2027-01-01T00:20:00Z",
                     refs=[("y0", "2026-12-31T18:00:00Z")], event="Flood Warning")])
        self.assertEqual((r["id"], r["first_sent"]), ("KMLB.FL.W.0150.2026", "2026-12-31T18:00:00Z"))

    def test_a_new_event_with_the_same_number_is_this_years(self):
        prior = [{"id": "KMLB.FL.W.0150.2026", "sent": "2026-12-31T20:00:00Z", "onset": "2026-12-31T18:00:00Z"}]
        new = msg("y3", "/O.NEW.KMLB.FL.W.0150.270615T1200Z-270616T0000Z/", "2027-06-15T11:00:00Z", "2027-06-15T12:00:00Z",
                  event="Flood Warning")
        self.assertEqual(one([new], prior)["id"], "KMLB.FL.W.0150.2027")
        both = prior + [{"id": "KMLB.FL.W.0150.2027", "sent": "2027-06-15T11:00:00Z", "onset": "2027-06-15T12:00:00Z"}]
        con = msg("y4", self.CON, "2027-06-15T13:00:00Z", "2027-06-15T13:00:00Z", refs=[("y3", "2027-06-15T11:00:00Z")],
                  event="Flood Warning")
        self.assertEqual(one([con], both)["id"], "KMLB.FL.W.0150.2027")

    def test_last_years_and_this_years_number_1_stay_two_alerts(self):
        def warn(action, aid, sent, refs, same):
            f = alert("Blizzard Warning", "Severe", "x", same, f"/O.{action}.KREV.BZ.W.0001.270101T0600Z-270103T0000Z/", sent=sent, aid=aid)
            f["properties"]["references"] = [{"identifier": "r", "sent": t} for t in refs]
            return f

        def read(features, prior):
            return {r["id"]: r["counties"] for r in weather.parse_nws({"features": features}, prior)}
        held = [{"id": "KREV.BZ.W.0001.2026", "onset": "2026-12-29T18:00:00Z", "first_sent": "2026-12-28T18:13:00Z",
                 "counties": ["06057", "32031"]}]
        old = warn("CON", "o", "2027-01-01T18:10:00Z", ["2027-01-01T12:00:00Z"], ["006057", "032031"])
        new = warn("NEW", "n", "2027-01-01T18:00:00Z", [], ["032005"])
        want = {"KREV.BZ.W.0001.2026": ["06057", "32031"], "KREV.BZ.W.0001.2027": ["32005"]}
        first = weather.parse_nws({"features": [old, new]}, held)
        self.assertEqual({r["id"]: r["counties"] for r in first}, want)
        self.assertEqual(read([old, new], first), want)              # and on the read after, when both are held
        con = warn("CON", "c", "2027-01-01T19:00:00Z", ["2027-01-01T18:00:00Z"], ["032005"])
        self.assertEqual(list(read([con], held)), ["KREV.BZ.W.0001.2027"])   # its NEW message was never read
        self.assertEqual(list(read([old], held)), ["KREV.BZ.W.0001.2026"])


if __name__ == "__main__":
    unittest.main(verbosity=1)
