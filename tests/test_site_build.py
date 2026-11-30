"""The build step (tools/elements.py build): site/ holds every file the page loads, each is valid JSON that a browser
can parse (no NaN or Infinity), and the map layers carry every record data/ holds for them.

The build runs twice into temporary folders: once from the committed data/ and history/ (what the next deploy
would publish; both are only read), and once from an empty data/ and history/ (a fresh checkout or a run where every
source failed on its first try), which must still write every file.
"""
import importlib.util
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from elements import common  # noqa: E402

_spec = importlib.util.spec_from_file_location("elements_cli_build", ROOT / "tools" / "elements.py")
cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cli)

SRC = ROOT / "site_src"


def strict(text: str):
    """json.loads that refuses NaN and Infinity, which Python writes by default and browsers cannot parse."""
    def refuse(name):
        raise ValueError(f"non-standard JSON constant {name}")
    return json.loads(text, parse_constant=refuse)


def page_paths() -> set[str]:
    """The data and geo files the page fetches, read from its own scripts (paths relative to the site root)."""
    out = set()
    for f in [SRC / "index.html", SRC / "app.js"]:
        out |= set(re.findall(r"[\"'`]/?((?:data|geo)/[A-Za-z0-9_./-]+\.(?:geojson|json))[\"'`]",
                              f.read_text(encoding="utf-8")))
    return out


def coords(geom):
    """Every [lon, lat] position in a GeoJSON geometry."""
    def walk(c):
        if c and isinstance(c[0], (int, float)):
            yield c
        else:
            for x in c or []:
                yield from walk(x)
    if not geom:
        return []
    if geom.get("type") == "GeometryCollection":
        return [p for g in geom.get("geometries") or [] for p in coords(g)]
    return list(walk(geom.get("coordinates")))


def build_into(out: Path, data: Path | None = None, hist: Path | None = None):
    patches = [mock.patch.object(cli, "OUT", out)]
    if data is not None:
        patches.append(mock.patch.object(common, "DATA", data))
    if hist is not None:
        patches.append(mock.patch.object(cli, "HIST", hist))
    for p in patches:
        p.start()
    try:
        return cli.build()
    finally:
        for p in reversed(patches):
            p.stop()


class BuildChecks:
    """Checks shared by both builds; self.site and self.fc are set by setUpClass."""

    def read(self, rel):
        return strict((self.site / rel).read_text(encoding="utf-8"))

    def test_every_file_the_page_fetches_is_written(self):
        paths = page_paths()
        self.assertIn("data/feed.geojson", paths)          # the parse above still finds the page's fetches
        for rel in sorted(paths):
            self.assertTrue((self.site / rel).is_file(), rel)

    def test_every_json_file_is_strict_json(self):
        files = [p for p in self.site.rglob("*") if p.suffix in (".json", ".geojson")]
        self.assertTrue(files)
        for p in files:
            with self.subTest(p.relative_to(self.site).as_posix()):
                strict(p.read_text(encoding="utf-8"))

    def test_the_static_files_are_copied_unchanged(self):
        for p in SRC.rglob("*"):
            if p.is_file():
                rel = p.relative_to(SRC)
                self.assertEqual((self.site / rel).read_bytes(), p.read_bytes(), rel.as_posix())

    def test_the_feed_file_is_the_feed_built(self):
        doc = self.read("data/feed.geojson")
        self.assertEqual(doc["type"], "FeatureCollection")
        self.assertEqual(len(doc["features"]), len(self.fc["features"]))
        ids = [f["properties"]["id"] for f in doc["features"]]
        self.assertEqual(len(ids), len(set(ids)), "duplicate feed ids")
        for f in doc["features"]:
            self.assertEqual(f["type"], "Feature")
            self.assertTrue(f["properties"]["id"].startswith("elements:"), f["properties"]["id"])
            self.assertTrue(f["properties"].get("title"), f["properties"]["id"])
            for lon, lat, *_ in coords(f.get("geometry")):
                self.assertTrue(math.isfinite(lon) and math.isfinite(lat), f["properties"]["id"])
                self.assertTrue(-180 <= lon <= 180 and -90 <= lat <= 90, (f["properties"]["id"], lon, lat))

    def test_ended_list_is_a_feature_collection(self):
        doc = self.read("data/ended.geojson")
        self.assertEqual(doc["type"], "FeatureCollection")
        for f in doc["features"]:
            self.assertEqual(f["type"], "Feature")
            self.assertTrue(f["properties"]["id"].startswith("elements:"))

    def test_layers_carry_every_record(self):
        d = cli.data() if self.data_dir is None else self.patched_data()
        self.assertEqual(len(self.read("data/wildfires.json")["fires"]), len(d["nifc"]["records"] or []))
        dr = d["usdm"]["records"] or {}
        self.assertEqual(len(self.read("data/drought.json")["polygons"]), len(dr.get("polygons") or []))
        fp = d["firms"]["records"] or {}
        self.assertEqual(len(self.read("data/fires.json")["cells"] or []), len(fp.get("cells") or []))
        self.assertEqual(self.read("data/health.json"), d["health"])

    def test_states_menu(self):
        states = self.read("geo/states.json")["states"]
        self.assertGreater(len(states), 50)
        for s in states:
            self.assertTrue(s["code"] and s["name"], s)
            self.assertTrue(1 <= len(s["boxes"]) <= 2, s["code"])
            for w, so, e, n in s["boxes"]:
                self.assertTrue(-180 <= w <= e <= 180 and -90 <= so <= n <= 90, s["code"])

    def patched_data(self):
        with mock.patch.object(common, "DATA", self.data_dir):
            return cli.data()


class BuildFromCommittedData(BuildChecks, unittest.TestCase):
    data_dir = None

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.site = Path(cls.tmp.name) / "site"
        cls.fc = build_into(cls.site)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_nothing_is_dropped_by_the_linter(self):
        self.assertEqual(self.fc["dropped"], [])


class BuildFromNothing(BuildChecks, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        cls.data_dir = root / "data"
        cls.site = root / "site"
        cls.fc = build_into(cls.site, cls.data_dir, root / "history")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_an_empty_run_publishes_an_empty_feed(self):
        self.assertEqual(self.read("data/feed.geojson")["features"], [])
        self.assertEqual(self.read("data/ended.geojson")["features"], [])
        self.assertFalse(self.data_dir.exists())    # the build only reads data/

    def test_no_drought_map_is_written_as_no_map(self):
        """No map week: the page reads that as map not available, not as a US without drought."""
        self.assertEqual(self.read("data/drought.json"), {"map_date": None, "polygons": []})


DROUGHT_HARNESS = """
var label = { text: "US drought", append: function (s) { this.text += s; } };
var box = { disabled: false, parentNode: label };
var document = { querySelector: function (q) { return q.indexOf('data-layer="drought"') >= 0 ? box : null; } };
var drought = JSON.parse(process.argv[1]);
%s
console.log(JSON.stringify([box.disabled, label.text]));
"""


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class DroughtToggle(unittest.TestCase):
    """The page's US drought switch, run under node with a stand-in for the page."""

    def toggle(self, drought):
        src = (SRC / "app.js").read_text(encoding="utf-8")
        block = re.search(r"// DROUGHT-MAP-BEGIN.*?// DROUGHT-MAP-END", src, re.S).group(0)
        out = subprocess.run([shutil.which("node"), "-e", DROUGHT_HARNESS % block, json.dumps(drought)],
                             capture_output=True, text=True, check=True)
        return json.loads(out.stdout)

    def test_no_map_says_so(self):
        for d in (None, {"map_date": None, "polygons": []}):
            self.assertEqual(self.toggle(d), [True, "US drought (map not available)"], d)

    def test_a_map_with_no_drought_is_still_a_map(self):
        self.assertEqual(self.toggle({"map_date": "2026-10-27", "polygons": []}), [False, "US drought"])


class RebuildReplacesTheSite(unittest.TestCase):
    def test_a_file_left_from_an_earlier_build_is_removed(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            site = root / "site"
            (site / "data").mkdir(parents=True)
            (site / "data" / "stale.json").write_text("{}", encoding="utf-8")
            build_into(site, root / "data", root / "history")
            self.assertFalse((site / "data" / "stale.json").exists())
            self.assertTrue((site / "data" / "feed.geojson").is_file())


if __name__ == "__main__":
    unittest.main()
