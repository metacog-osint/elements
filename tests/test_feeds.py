"""Subscribable feeds: the build writes Atom and JSON Feed files under site/feeds/ with the kit's builder, from the
same items as data/feed.geojson (the committed data/ and history/, only read), and the home page links them."""
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

import test_site_build as tsb  # noqa: E402  (its build_into and the CLI module)
from tic_doctrine import feeds  # noqa: E402


class Feeds(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = Path(tempfile.mkdtemp())
        try:
            cls.fc = tsb.build_into(tmp / "site")
            out = tmp / "site" / "feeds"
            cls.problems = feeds.check_dir(out)
            cls.index = json.loads((out / "index.json").read_text(encoding="utf-8"))
            cls.main = (out / "feed.xml").read_text(encoding="utf-8")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_every_file_is_valid_and_listed(self):
        self.assertEqual(self.problems, [])
        paths = {f["path"] for f in self.index["feeds"]}
        for p in ("feeds/feed.xml", "feeds/feed.json", "feeds/anomalies.xml", "feeds/anomalies.json"):
            self.assertIn(p, paths)
        for source in tsb.cli.FEED_SOURCES:      # written even with no item from that source
            self.assertIn(f"feeds/source/{source}.xml", paths)
            self.assertIn(f"feeds/source/{source}.json", paths)

    def test_the_feeds_carry_the_items(self):
        n = {f["path"]: f["entries"] for f in self.index["feeds"]}
        items = self.fc["features"]
        self.assertEqual(n["feeds/feed.xml"], min(len(items), feeds.LIMIT))
        flagged = [f for f in items if f["properties"].get("tier") in ("anomaly", "warning")]
        self.assertEqual(n["feeds/anomalies.xml"], min(len(flagged), feeds.LIMIT))
        self.assertIn("https://elements.theintelligence.company/feeds/feed.xml", self.main)

    def test_every_item_source_has_a_known_feed(self):
        sources = {f["properties"]["id"].split(":")[1] for f in self.fc["features"]}
        self.assertLessEqual(sources, set(tsb.cli.FEED_SOURCES))

    def test_the_home_page_links_the_feeds(self):
        page = (ROOT / "site_src" / "index.html").read_text(encoding="utf-8")
        self.assertIn('type="application/atom+xml" title="Elements: new items and level changes" '
                      'href="feeds/feed.xml"', page)
        self.assertIn('<p class="subscribe">Subscribe:', page)
        for href in ("feeds/feed.xml", "feeds/feed.json", "feeds/anomalies.xml", "feeds/source/usgs.xml",
                     "feeds/index.json"):
            self.assertIn(f'href="{href}"', page)


if __name__ == "__main__":
    unittest.main()
