"""Feed parsers given empty, partial or malformed upstream answers.

Each parser skips the one record it cannot place and keeps the rest; each collector keeps its previous records and
reports an error when the whole answer cannot be read, so an odd answer never empties a lane in silence. Covers the
USGS, GDACS, NHC and Copernicus parsers (elements/sources.py), the tsunami Atom and CAP parsers, EMSC and NIFC, and the
time helpers they share. All offline: fetches are replaced by functions that return a fixed body or error.
"""
import json
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from elements import common, drought, emsc, nifc, sources, tsunami, volcanoes, weather  # noqa: E402
from test_emsc_nifc import LAST_WEEK, ev, wf  # noqa: E402
from test_tsunami_drought import STATS, atom, cap, drought_fetch, tsunami_fetch  # noqa: E402

NOW = datetime(2026, 11, 4, 22, 0, tzinfo=timezone.utc)


def answer(body, err=None):
    return lambda *a, **k: (body, err)


def point(lon, lat):
    return {"type": "Point", "coordinates": [lon, lat]}


class TimeHelpers(unittest.TestCase):
    def test_to_utc(self):
        self.assertEqual(common.to_utc("2026-11-01T05:06:07+02:00"), "2026-11-01T03:06:07Z")
        self.assertEqual(common.to_utc("2026-11-01T05:06:07Z"), "2026-11-01T05:06:07Z")
        self.assertEqual(common.to_utc(" 2026-11-01T05:06:07 "), "2026-11-01T05:06:07Z")   # no zone: taken as UTC
        for bad in ("", None, "yesterday", "2026-13-01T00:00:00Z"):
            self.assertIsNone(common.to_utc(bad), bad)

    def test_naive_utc(self):
        self.assertEqual(sources._naive_utc("2026-11-01 05:06"), "2026-11-01T05:06:00Z")
        self.assertEqual(sources._naive_utc("2026-11-01T05:06:07.123"), "2026-11-01T05:06:07Z")
        for bad in (None, "", "n/a", "01/11/2026"):
            self.assertIsNone(sources._naive_utc(bad), bad)

    def test_epoch_milliseconds(self):
        self.assertEqual(sources._iso_ms(1793481639000), "2026-10-31T21:20:39Z")
        self.assertEqual(sources._iso_ms("1793481639000"), "2026-10-31T21:20:39Z")
        for bad in (None, "x", "", 10 ** 20):
            self.assertIsNone(sources._iso_ms(bad), bad)
            self.assertIsNone(nifc._ms(bad), bad)

    def test_describe_keeps_errors_short(self):
        self.assertEqual(common.describe(ValueError("bad")), "ValueError: bad")
        self.assertEqual(common.describe(TimeoutError()), "TimeoutError")


class Usgs(unittest.TestCase):
    def test_skips_records_it_cannot_place(self):
        doc = {"features": [
            {"id": "nogeo", "geometry": None, "properties": None},
            {"id": "short", "geometry": {"coordinates": [1]}, "properties": {"mag": 5}},
            {"id": "nomag", "geometry": {"coordinates": [1, 2]}, "properties": {"mag": None}},
            {"id": "ok", "geometry": {"coordinates": [140.0, 36.0]}, "properties": {"mag": "5.04", "time": None}},
        ]}
        got = sources.parse_usgs(doc)
        self.assertEqual([r["id"] for r in got], ["ok"])
        self.assertEqual((got[0]["mag"], got[0]["time"], got[0]["depth_km"], got[0]["place"]), (5.0, None, None, ""))
        self.assertEqual(sources.parse_usgs({}), [])

    def test_unreadable_answers_keep_the_previous_records(self):
        self.assertEqual(sources.collect_usgs(["old"], answer(None, "HTTP 503")), (["old"], "HTTP 503"))
        got, err = sources.collect_usgs(["old"], answer(b"<html>busy</html>"))
        self.assertEqual(got, ["old"])
        self.assertTrue(err.startswith("parse:"), err)
        bad_mag = {"features": [{"geometry": {"coordinates": [1, 2]}, "properties": {"mag": "abc"}}]}
        got, err = sources.collect_usgs(["old"], answer(json.dumps(bad_mag).encode()))
        self.assertEqual(got, ["old"])
        self.assertTrue(err.startswith("parse:"), err)
        self.assertEqual(sources.collect_usgs(None, answer(None, "HTTP 503")), ([], "HTTP 503"))


class Gdacs(unittest.TestCase):
    def test_odd_events(self):
        doc = {"features": [
            {"geometry": {"type": "Polygon", "coordinates": [[[1, 2]]]}, "properties": {"eventtype": "FL"}},
            {"geometry": {"type": "Point", "coordinates": [1]}, "properties": {"eventtype": "FL"}},
            {"geometry": point(1, 2), "properties": {"eventtype": "XX", "eventid": 7, "url": "not a dict",
                                                     "fromdate": "n/a"}},
        ]}
        got = sources.parse_gdacs(doc)
        self.assertEqual(len(got), 1)
        e = got[0]
        self.assertEqual((e["id"], e["kind"], e["report"], e["from"], e["alert"], e["current"]),
                         ("XX-7", "XX", None, None, None, False))

    def test_one_query_failing_keeps_the_other(self):
        ok = {"features": [{"geometry": point(86.0, 17.0), "properties": {"eventtype": "TC", "eventid": 1,
                                                                          "alertlevel": "Red"}}]}
        answers = iter([(None, "HTTP 503"), (json.dumps(ok).encode(), None), (b"<rss><channel/></rss>", None)])
        got, err = sources.collect_gdacs(["old"], NOW, lambda *a, **k: next(answers))
        self.assertEqual([e["id"] for e in got], ["TC-1"])
        self.assertEqual(err, "HTTP 503")

    def test_unreadable_answers_keep_the_previous_records(self):
        answers = iter([(b"{not json", None), (None, "HTTP 500")])
        got, err = sources.collect_gdacs(["old"], NOW, lambda *a, **k: next(answers))
        self.assertEqual(got, ["old"])
        self.assertIn("parse:", err)
        self.assertIn("HTTP 500", err)


class NhcAndCems(unittest.TestCase):
    def test_nhc_skips_storms_without_a_position(self):
        doc = {"activeStorms": [{"id": "a", "latitudeNumeric": None, "longitudeNumeric": -50},
                                {"id": "b", "latitudeNumeric": "x", "longitudeNumeric": -50},
                                {"id": "c", "latitudeNumeric": "10.5", "longitudeNumeric": "-50", "publicAdvisory": "x"}]}
        got = sources.parse_nhc(doc)
        self.assertEqual([s["id"] for s in got], ["c"])
        self.assertEqual((got[0]["lat"], got[0]["lon"], got[0]["advisory"], got[0]["updated"]), (10.5, -50.0, None, None))
        self.assertEqual(sources.parse_nhc({}), [])

    def test_nhc_unreadable_answer(self):
        got, err = sources.collect_nhc(["old"], answer(b""))
        self.assertEqual(got, ["old"])
        self.assertTrue(err.startswith("parse:"), err)

    def test_cems_odd_activation(self):
        doc = {"results": [{"code": "E1", "centroid": "garbage", "countries": None},
                           {"code": "E2", "centroid": "POINT(-3.7 40.4)", "countries": "['Atlantis', 'Spain']",
                            "closed": "True", "eventTime": None}]}
        got = {r["code"]: r for r in sources.parse_cems(doc)}
        self.assertEqual((got["E1"]["lat"], got["E1"]["lon"], got["E1"]["countries"]), (None, None, []))
        self.assertEqual((got["E2"]["lat"], got["E2"]["lon"], got["E2"]["countries"]), (40.4, -3.7, ["ES"]))
        self.assertTrue(got["E2"]["closed"])
        self.assertIsNone(got["E2"]["event"])

    def test_cems_unreadable_answers_keep_the_previous_records(self):
        self.assertEqual(sources.collect_cems(["old"], answer(None, "HTTP 500")), (["old"], "HTTP 500"))
        got, err = sources.collect_cems(["old"], answer(b"<html>"))
        self.assertEqual(got, ["old"])
        self.assertTrue(err.startswith("parse:"), err)


class Tsunami(unittest.TestCase):
    NS = 'xmlns="http://www.w3.org/2005/Atom"'

    def test_atom_keeps_only_cap_links(self):
        self.assertEqual(tsunami.parse_atom(f"<feed {self.NS}/>".encode()), [])
        body = (f'<feed {self.NS}><entry><link href="a/PAAQCAP.xml"/><link/><link href="a/x.txt"/></entry>'
                f'<entry/></feed>').encode()
        self.assertEqual(tsunami.parse_atom(body), ["a/PAAQCAP.xml"])

    def test_cap_without_info_is_no_message(self):
        body = b'<alert xmlns="urn:oasis:names:tc:emergency:cap:1.2"><sent>x</sent></alert>'
        self.assertIsNone(tsunami.parse_cap(body, "NTWC", "u"))

    def test_cap_with_unreadable_values(self):
        r = tsunami.parse_cap(cap("Tsunami Warning", "Extreme", "2026-10-25T02:26:53-00:00",
                                  "2026-10-25T02:09:24-00:00", mag="n/a", latlon="unknown"), "NTWC", "u")
        self.assertEqual((r["level"], r["magnitude"], r["lat"], r["lon"], r["countries"]),
                         ("warning", None, None, None, []))
        self.assertEqual(r["id"], "NTWC-20261025T020924Z")
        self.assertEqual(r["headline"], "This is a Tsunami Warning Statement for Alaska.")   # spaces collapsed

    def test_broken_xml_keeps_the_previous_records_and_says_where(self):
        link = "https://www.tsunami.gov/events/x/PHEBCAP.xml"
        live = {tsunami.CENTRES["NTWC"]: b"<not xml", tsunami.CENTRES["PTWC"]: atom(link), link: b"<broken"}
        old = [{"id": "kept", "sent": "2026-10-20T00:00:00Z"}]
        got, err = tsunami.collect(old, NOW, tsunami_fetch(live))
        self.assertEqual([r["id"] for r in got], ["kept"])
        self.assertIn("NTWC feed: parse:", err)
        self.assertIn("PTWC message: parse:", err)
        self.assertFalse(err.startswith("every centre failed"), err)   # PTWC's feed answered

    def test_a_message_without_a_readable_origin_time_is_reported(self):
        bad, good = "https://www.tsunami.gov/events/x/PAAQCAP.xml", "https://www.tsunami.gov/events/y/PHEBCAP.xml"
        live = {tsunami.CENTRES["NTWC"]: atom(bad), tsunami.CENTRES["PTWC"]: atom(good),
                bad: cap("Tsunami Information Statement", "Unknown", "2026-11-04T20:00:00-00:00", "unknown"),
                good: cap("Tsunami Information Statement", "Unknown", "2026-11-04T21:00:00-00:00",
                          "2026-11-04T20:50:00-00:00")}
        got, err = tsunami.collect([], NOW, tsunami_fetch(live))
        self.assertEqual([r["id"] for r in got], ["PTWC-20261104T205000Z"])
        self.assertEqual(err, "NTWC message: no readable origin time, not kept (2026-11-04T20:00:00Z)")

    def test_a_cap_link_failing_is_reported(self):
        link = "https://www.tsunami.gov/events/x/PAAQCAP.xml"
        live = {tsunami.CENTRES["NTWC"]: atom(link), tsunami.CENTRES["PTWC"]: atom(link)}
        got, err = tsunami.collect([], NOW, tsunami_fetch(live))
        self.assertEqual(got, [])
        self.assertIn("NTWC message: HTTP 503", err)


class Emsc(unittest.TestCase):
    def test_skips_events_without_magnitude_or_position(self):
        a = ev("a", 4.6, 1.0, 2.0, "2026-11-04T10:00:00Z", region="  SOUTHERN   ALASKA ")
        no_mag = ev("b", None, 1.0, 2.0, "2026-11-04T10:00:00Z")
        bad_lat = ev("c", 5.0, "x", 2.0, "2026-11-04T10:00:00Z")
        no_time = ev("d", 5.0, 1.0, 2.0, None)
        got = {r["id"]: r for r in emsc.parse({"features": [a, no_mag, bad_lat, no_time, {}]})}
        self.assertEqual(sorted(got), ["a", "d"])
        self.assertEqual(got["a"]["region"], "Southern Alaska")
        self.assertIsNone(got["d"]["time"])
        self.assertEqual(emsc.parse({}), [])

    def test_answers(self):
        self.assertEqual(emsc.collect(["old"], NOW, answer(b"")), ([], None))      # HTTP 204: nothing matched
        self.assertEqual(emsc.collect(["old"], NOW, answer(b" \n")), ([], None))
        self.assertEqual(emsc.collect(["old"], NOW, answer(None, "HTTP 503")), (["old"], "HTTP 503"))
        got, err = emsc.collect(["old"], NOW, answer(b"{bad"))
        self.assertEqual(got, ["old"])
        self.assertTrue(err.startswith("parse:"), err)

    def test_match_skips_records_without_time_or_position_and_crosses_180(self):
        e = [{"time": "2026-11-04T10:00:30Z", "lat": 0.0, "lon": -179.9}, {"time": None, "lat": 0.0, "lon": 0.0}]
        u = [{"id": "notime", "time": None, "lat": 0.0, "lon": 179.9},
             {"id": "nolat", "time": "2026-11-04T10:00:00Z", "lat": None, "lon": 179.9},
             {"id": "east", "time": "2026-11-04T10:00:00Z", "lat": 0.0, "lon": 179.9}]
        self.assertEqual(list(emsc.match(u, e)), ["east"])     # 22 km apart across the antimeridian


class Nifc(unittest.TestCase):
    def test_odd_incidents(self):
        caps = wf("ALL CAPS  NAME", None, None, None, irwin=None)
        caps["properties"]["UniqueFireIdentifier"] = "2026-XX-9"
        no_geo = wf("x", 5, 10, LAST_WEEK, irwin="{X}")
        no_geo["geometry"] = None
        bad_time = wf("y", 5, 10, "not ms", irwin="{Y}")
        got = {r["id"]: r for r in nifc.parse({"features": [caps, no_geo, bad_time]}, NOW)}
        self.assertEqual(sorted(got), ["2026-XX-9", "{Y}"])
        c = got["2026-XX-9"]
        self.assertEqual((c["name"], c["acres"], c["contained"], c["discovered"]), ("All Caps Name", 0.0, None, None))
        self.assertIsNone(got["{Y}"]["discovered"])
        self.assertEqual(nifc.parse({}, NOW), [])

    def test_unreadable_answers_keep_the_previous_records(self):
        self.assertEqual(nifc.collect(["old"], NOW, answer(None, "HTTP 504")), (["old"], "HTTP 504"))
        got, err = nifc.collect(["old"], NOW, answer(b"<html>"))
        self.assertEqual(got, ["old"])
        self.assertTrue(err.startswith("parse:"), err)


class EmptyObject(unittest.TestCase):
    """An answer of {} has no list of records at all: a broken feed, reported as a parse failure with the previous
    records kept (so health counts the source as not read), not read as a quiet feed with nothing happening. An empty
    list in its usual place is still a quiet feed."""

    def test_an_empty_object_keeps_the_previous_records(self):
        runs = {"usgs": lambda f: sources.collect_usgs(["old"], f),
                "gdacs": lambda f: sources.collect_gdacs(["old"], NOW, f),
                "nhc": lambda f: sources.collect_nhc(["old"], f),
                "cems": lambda f: sources.collect_cems(["old"], f),
                "emsc": lambda f: emsc.collect(["old"], NOW, f),
                "nifc": lambda f: nifc.collect(["old"], NOW, f),
                "nws": lambda f: weather.collect_nws(["old"], f),
                "spc": lambda f: weather.collect_spc(["old"], f),
                "usgs_volcano": lambda f: volcanoes.collect_usgs(["old"], f)}
        for name, run in runs.items():
            got, err = run(answer(b"{}"))
            self.assertEqual(got, ["old"], name)
            self.assertTrue(err and err.startswith("parse:"), (name, err))

    def test_an_empty_list_is_still_a_quiet_feed(self):
        # USGS's week of M4.5+ quakes is never empty: an empty list is quiet only when nothing was kept from before
        # (with quakes kept, see test_usgs_no_features in test_elements.py)
        self.assertEqual(sources.collect_usgs([], answer(b'{"features": []}')), ([], None))
        self.assertEqual(sources.collect_nhc(["old"], answer(b'{"activeStorms": []}')), ([], None))
        self.assertEqual(sources.collect_cems(["old"], answer(b'{"count": 0, "results": []}')), ([], None))
        self.assertEqual(emsc.collect(["old"], NOW, answer(b'{"features": []}')), ([], None))
        self.assertEqual(nifc.collect(["old"], NOW, answer(b'{"features": []}')), ([], None))
        self.assertEqual(weather.collect_spc(["old"], answer(b'{"features": []}')), ([], None))
        self.assertEqual(volcanoes.collect_usgs(["old"], answer(b"[]")), ([], None))

    def test_the_nws_catch_up_reports_an_empty_object(self):
        got, err = weather.collect_nws_since("2026-11-04T00:00:00Z", answer(b"{}"))
        self.assertEqual(got, [])
        self.assertTrue(err and err.startswith("parse:"), err)


class WrongShapeJson(unittest.TestCase):
    """Valid JSON of the wrong shape (null, a list, a feature that is null) is an unreadable answer: the collector
    should keep its previous records and report it, as it does for a body that is not JSON."""

    COLLECTORS = {
        "usgs": lambda f: sources.collect_usgs(["old"], f),
        "gdacs": lambda f: sources.collect_gdacs(["old"], NOW, f),
        "nhc": lambda f: sources.collect_nhc(["old"], f),
        "cems": lambda f: sources.collect_cems(["old"], f),
        "emsc": lambda f: emsc.collect(["old"], NOW, f),
        "nifc": lambda f: nifc.collect(["old"], NOW, f),
        "nws": lambda f: weather.collect_nws(["old"], f),
        "spc": lambda f: weather.collect_spc(["old"], f),
    }

    def test_wrong_shape_json_keeps_the_previous_records(self):
        problems = []
        for name, run in self.COLLECTORS.items():
            for body in (b"null", b"[]", b'{"features": [null]}'):
                try:
                    got, err = run(answer(body))
                except Exception as e:  # noqa: BLE001 - recorded, then asserted below
                    problems.append(f"{name} {body!r}: raised {type(e).__name__}")
                    continue
                if got != ["old"] or not err:
                    problems.append(f"{name} {body!r}: {got!r}, {err!r}")
        self.assertEqual(problems, [])

    def test_volcanoes_the_drought_map_and_the_nws_catch_up(self):
        for body in (b"null", b"[null]", b'{"vName": "x"}'):
            got, err = volcanoes.collect_usgs(["old"], answer(body))
            self.assertEqual(got, ["old"], body)
            self.assertTrue(err.startswith("parse:"), err)
        for body in (b"[]", b'{"features": [null]}'):
            rec, err = drought.collect({}, NOW, drought_fetch(STATS, body, []))
            self.assertEqual(rec["weeks"][0]["map_date"], "2026-10-27", body)    # the statistics are still current
            self.assertNotIn("polygons", rec)
            self.assertTrue(err.startswith("map: parse:"), err)
        for body in (b"null", b"[]", b'{"features": [null]}'):
            got, err = weather.collect_nws_since("2026-11-04T00:00:00Z", answer(body))
            self.assertEqual(got, [], body)
            self.assertTrue(err.startswith("parse:"), err)

    def test_one_odd_source_does_not_stop_the_others(self):
        """The whole hourly collection with USGS answering a feature that is null and every other source unreachable
        except NHC: USGS is one failure, and every other lane is still collected."""
        nhc = json.dumps({"activeStorms": [{"id": "al01", "latitudeNumeric": 20.0, "longitudeNumeric": -60.0}]})

        def fetch(url, *a, **k):
            if url == sources.USGS_URL:
                return b'{"features": [null]}'
            if url == sources.NHC_URL:
                return nhc.encode()
            raise TimeoutError()

        prev = {"usgs": ["old quake"], "cems": ["old activation"]}
        # common.fetch answers; urlopen refuses, so a collector that opens URLs some other way stays offline too
        with mock.patch.object(common, "fetch", fetch), \
                mock.patch.object(common.urllib.request, "urlopen", mock.Mock(side_effect=OSError("offline"))):
            got = sources.collect_all(prev)
        self.assertEqual(got["usgs"][0], ["old quake"])
        self.assertTrue(got["usgs"][1].startswith("parse:"), got["usgs"][1])
        self.assertEqual([s["id"] for s in got["nhc"][0]], ["al01"])
        self.assertIsNone(got["nhc"][1])
        self.assertEqual(got["cems"], (["old activation"], "TimeoutError"))


if __name__ == "__main__":
    unittest.main()
