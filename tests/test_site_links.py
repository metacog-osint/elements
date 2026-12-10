"""The page never runs what a source sends: links are http(s) only, and the page allows no script but its own files.

Standard library only; the link check runs the page's own function in Node when Node is installed."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "site_src"
PAGES = ("index.html", "404.html")


class Links(unittest.TestCase):
    def test_only_http_addresses_become_links(self):
        js = (SRC / "app.js").read_text(encoding="utf-8")
        fn = re.search(r"^\s*function safeUrl\(url\) \{.*\}$", js, re.M)
        self.assertIsNotNone(fn, "app.js has no safeUrl()")
        self.assertRegex(js, r"function link\(url, text\) \{ url = safeUrl\(url\);")
        self.assertEqual(len(re.findall(r'h\("a"', js)), 1, "an anchor is built outside link()")
        node = shutil.which("node")
        if not node:
            self.skipTest("Node is not installed")
        cases = {"https://www.weather.gov/x": "https://www.weather.gov/x", " HTTP://example.org/a ": "HTTP://example.org/a",
                 "javascript:alert(1)": None, " JavaScript:alert(1)": None, "data:text/html,<script>1</script>": None,
                 "vbscript:x": None, "//example.org/x": None, "/local": None, "": None}
        code = fn.group(0) + "\nconst c = " + json.dumps(list(cases)) + ";\n" \
            "console.log(JSON.stringify(c.map(safeUrl).concat([safeUrl(null), safeUrl({}), safeUrl(undefined)])));"
        out = subprocess.run([node, "-e", code], capture_output=True, text=True, check=True).stdout
        self.assertEqual(json.loads(out), list(cases.values()) + [None, None, None])


class Policy(unittest.TestCase):
    def test_each_page_allows_only_its_own_scripts(self):
        for name in PAGES:
            html = (SRC / name).read_text(encoding="utf-8")
            m = re.search(r'<meta http-equiv="Content-Security-Policy" content="([^"]+)">', html)
            self.assertIsNotNone(m, name)
            self.assertIn("script-src 'self'", m.group(1))
            pol = dict((d.split()[0], d.split()[1:]) for d in m.group(1).split("; "))
            self.assertEqual(pol["default-src"], ["'none'"], name)
            self.assertEqual(pol["script-src"], ["'self'"], name)
            self.assertNotIn("unsafe-eval", m.group(1))
            self.assertNotIn("'unsafe-inline'", " ".join(pol["script-src"]))
            self.assertEqual(pol["connect-src"], ["'self'", "https://cop.theintelligence.company"], name)
            self.assertEqual(pol["base-uri"], ["'none'"], name)
            self.assertEqual(pol["form-action"], ["'none'"], name)
            self.assertLess(html.index(m.group(0)), html.index("<script"), f"{name}: the policy comes before any script")

    def test_no_page_needs_more_than_the_policy_allows(self):
        for name in PAGES:
            html = (SRC / name).read_text(encoding="utf-8")
            for tag in re.findall(r"<script\b[^>]*>", html):
                src = re.search(r'\bsrc="([^"]+)"', tag)
                self.assertIsNotNone(src, f"{name}: an inline script: {tag}")
                self.assertNotRegex(src.group(1), r"^(https?:)?//", f"{name}: a script from another site")
            self.assertNotRegex(html, r"<[^>]+\son[a-z]+\s*=", f"{name}: an inline event handler")
            self.assertNotIn("javascript:", html.lower())


if __name__ == "__main__":
    unittest.main()
