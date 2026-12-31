"""An empty list or a zero says whether its sources were read (site_src/app.js, run under node with the kit's
emptyResult). Skipped when node is missing."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "site_src" / "app.js"
KIT = ROOT / "doctrine" / "kit" / "js" / "tic-doctrine.js"
NODE = shutil.which("node")

HARNESS = """
const { emptyResult } = await import(%s);
%s
kit = { emptyResult: (h, l, w) => emptyResult(h, l, w, Date.parse("2026-12-30T12:00:00Z")) };
feedHealth = JSON.parse(process.argv[1]);
console.log(JSON.stringify({ count: count(0, ["nifc-wfigs"], "fires", String), shown: count(3, ["nifc-wfigs"], "fires", String),
  state: checked(["nifc-wfigs"], "US wildfires").state, sentence: checked(["nifc-wfigs"], "US wildfires").sentence }));
"""


def run(state, last_ok):
    block = re.search(r"// EMPTY-BEGIN.*?// EMPTY-END", APP.read_text(encoding="utf-8"), re.S).group(0)
    code = HARNESS % (json.dumps(KIT.as_uri()), block)
    health = {"nifc-wfigs": {"state": state, "last_ok": last_ok, "checked_at": "2026-12-30T11:00:00Z"}}
    out = subprocess.run([NODE, "--input-type=module", "-e", code, json.dumps(health)],
                         capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(out.stdout)


@unittest.skipUnless(NODE, "node is not installed")
class EmptyStateTest(unittest.TestCase):
    def test_a_read_source_shows_zero(self):
        got = run("fresh", "2026-12-30T11:00:00Z")
        self.assertEqual((got["count"], got["state"]), ("0", "nothing_found"))

    def test_a_source_down_shows_a_dash_and_says_so(self):
        got = run("failing", "2026-12-28T11:00:00Z")
        self.assertEqual(got["state"], "not_read")
        self.assertEqual(got["count"], "\u2014 No current data")
        self.assertIn("no current data from NIFC", got["sentence"])
        self.assertEqual(got["shown"], "3")


if __name__ == "__main__":
    unittest.main()
