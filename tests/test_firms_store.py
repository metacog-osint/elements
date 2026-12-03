"""Offline tests for the hourly FIRMS cell store (no network; `gh` is replaced by a fake)."""
import gzip
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from elements import firms, firms_store  # noqa: E402

NOW = datetime(2026, 11, 24, 1, 5, 30, tzinfo=timezone.utc)


def payload(end=NOW):
    dets = [(10.1, 20.1, end - timedelta(hours=2), True, 5.0), (10.2, 20.2, end - timedelta(hours=30), False, 1.0)]
    return firms.aggregate(dets, end) | {"via": {"VIIRS_NOAA20_NRT": "api"}, "key_status": {"current_transactions": 1}}


class FakeGh:
    def __init__(self, assets=None, view_error=None):
        self.assets, self.view_error, self.calls = assets, view_error, []

    def __call__(self, cmd, **_):
        args = cmd[1:]
        self.calls.append(args)
        if args[:2] == ["release", "view"]:
            if self.view_error:
                return SimpleNamespace(returncode=1, stdout="", stderr=self.view_error)
            if self.assets is None:
                return SimpleNamespace(returncode=1, stdout="", stderr="release not found")
            return SimpleNamespace(returncode=0, stdout="\n".join(self.assets), stderr="")
        if args[:2] == ["release", "create"]:
            self.assets = []
        if args[:2] == ["release", "upload"]:
            self.assets.append(Path(args[3]).name)
        return SimpleNamespace(returncode=0, stdout="", stderr="")


class Store(unittest.TestCase):
    def test_names_and_month(self):
        self.assertEqual(firms_store.release_tag(NOW), "firms-cells-2026-11")
        self.assertEqual(firms_store.asset_name(NOW), "firms-cells-20261124T01Z.json.gz")

    def test_snapshot_leaves_out_key_counts_and_is_stable(self):
        s = firms_store.snapshot(payload())
        self.assertNotIn("key_status", s)
        self.assertNotIn("daily", s)
        self.assertFalse(s["backfilled"])
        self.assertEqual(firms_store.encode(s), firms_store.encode(s))
        self.assertEqual(json.loads(gzip.decompress(firms_store.encode(s)))["detections"], 1)

    def test_first_run_creates_release_and_uploads(self):
        gh = FakeGh()
        with tempfile.TemporaryDirectory() as d:
            line = firms_store.store_run(payload(), Path(d), NOW + timedelta(minutes=1), gh)
        self.assertIn("stored", line)
        self.assertEqual(gh.assets, ["firms-cells-20261124T01Z.json.gz"])
        self.assertTrue(any(c[:2] == ["release", "create"] and "--latest=false" in c for c in gh.calls))

    def test_hour_already_stored_is_never_replaced(self):
        gh = FakeGh(["firms-cells-20261124T01Z.json.gz"])
        with tempfile.TemporaryDirectory() as d:
            line = firms_store.store_run(payload(), Path(d), NOW + timedelta(minutes=1), gh)
        self.assertIn("already there", line)
        self.assertFalse(any(c[:2] == ["release", "upload"] for c in gh.calls))
        self.assertFalse(any("--clobber" in c for c in gh.calls))

    def test_kept_copy_and_empty_store_nothing(self):
        gh = FakeGh()
        with tempfile.TemporaryDirectory() as d:
            self.assertIn("kept copy", firms_store.store_run(payload(), Path(d), NOW + timedelta(hours=3), gh))
            self.assertIn("no cells", firms_store.store_run({}, Path(d), NOW, gh))
        self.assertEqual(gh.calls, [])

    def test_github_unreadable_uploads_nothing(self):
        gh = FakeGh(view_error="HTTP 502")
        with tempfile.TemporaryDirectory() as d, self.assertRaises(RuntimeError):
            firms_store.store_run(payload(), Path(d), NOW, gh)
        self.assertFalse(any(c[:2] == ["release", "upload"] for c in gh.calls))

    def test_archive_only_writes_the_files_and_uploads_nothing(self):
        gh = FakeGh()
        with tempfile.TemporaryDirectory() as d:
            line = firms_store.store_run(payload(), Path(d), NOW + timedelta(minutes=1), gh, public=False)
            self.assertEqual(sorted(p.name for p in Path(d).iterdir()), ["firms-cells-20261124T01Z.json.gz"])
        self.assertIn("private archive only", line)
        self.assertEqual(gh.calls, [])

    def test_publish_folder_uploads_each_file_to_its_month_create_only(self):
        gh = FakeGh(["firms-cells-20261130T23Z.json.gz"])
        with tempfile.TemporaryDirectory() as d:
            for n in ("firms-cells-20261130T23Z.json.gz", "firms-low-cells-20261130T23Z.json.gz"):
                (Path(d) / n).write_bytes(b"x")
            line = firms_store.publish_folder(Path(d), gh)
            self.assertIn("no cell file", firms_store.publish_folder(Path(d) / "missing", gh))
        self.assertEqual(line, "firms publish: 1 uploaded, 1 already there")
        self.assertEqual(gh.assets, ["firms-cells-20261130T23Z.json.gz", "firms-low-cells-20261130T23Z.json.gz"])
        self.assertTrue(all(c[2] == "firms-cells-2026-11" for c in gh.calls if c[:2] == ["release", "upload"]))
        self.assertFalse(any("--clobber" in c for c in gh.calls))

    def test_rebuilt_hour_is_marked_and_windowed(self):
        end = datetime(2026, 11, 20, 6, tzinfo=timezone.utc)
        dets = [(10.1, 20.1, end - timedelta(hours=1), True, 5.0), (10.1, 20.1, end - timedelta(hours=25), True, 5.0),
                (10.1, 20.1, end + timedelta(hours=1), True, 5.0)]
        s = firms_store.rebuild_hour(dets, end, {"x": "public 7-day file"}, "note")
        self.assertTrue(s["backfilled"])
        self.assertEqual(s["detections"], 1)
        self.assertEqual(s["note"], "note")


class ArchiveGreen(unittest.TestCase):
    """Public uploads stop only while the private archive's firms-cells lane has held each of the last 7 days."""
    NOW = datetime(2026, 12, 10, 0, 21, tzinfo=timezone.utc)

    @staticmethod
    def names(days, hours=24, skip=()):
        out = []
        for d in days:
            for h in range(hours):
                if (d, h) not in skip:
                    out.append(f"202612{d:02d}T{h:02d}2107Z-0123456789ab.files.json")
                    out.append(f"202612{d:02d}T{h:02d}2107Z-0123456789ab.tar.gz")
        return out

    def gh(self, assets, fail=None):
        calls = []

        def run(cmd, **kw):
            calls.append((cmd, kw.get("env")))
            args = " ".join(cmd)
            if fail and fail in args:
                return SimpleNamespace(returncode=1, stdout="", stderr="HTTP 502")
            if args.endswith(".tag_name"):
                return SimpleNamespace(returncode=0, stdout="elements-firms-cells-2026-11\nelements-firms-cells-2026-12\n"
                                       "elements-data-2026-12\nrelief-firms-cells-2026-12\n", stderr="")
            if args.endswith(".id"):
                return SimpleNamespace(returncode=0, stdout=cmd[2].rsplit("/", 1)[1] + "\n", stderr="")
            tag = cmd[3].split("/")[4]
            return SimpleNamespace(returncode=0, stdout="\n".join(assets.get(tag, [])), stderr="")
        return run, calls

    def test_seven_whole_days_are_green(self):
        run, calls = self.gh({"elements-firms-cells-2026-12": self.names(range(3, 10))})
        green, why = firms_store.archive_green(self.NOW, run, {"GH_TOKEN": "t"})
        self.assertTrue(green, why)
        self.assertTrue(all(env == {"GH_TOKEN": "t"} for _, env in calls))
        self.assertFalse(any("relief" in " ".join(c) or "elements-data" in " ".join(c) for c, _ in calls))

    def test_a_short_day_or_a_missing_day_keeps_the_public_copy(self):
        for assets in (self.names(range(3, 10), skip={(6, h) for h in range(3)}),   # 21 hours on 6 Dec
                       self.names(range(4, 10))):                                   # nothing on 3 Dec
            run, _ = self.gh({"elements-firms-cells-2026-12": assets})
            green, why = firms_store.archive_green(self.NOW, run, {"GH_TOKEN": "t"})
            self.assertFalse(green)
            self.assertIn("short on", why)

    def test_two_missed_hours_a_day_are_still_green(self):
        run, _ = self.gh({"elements-firms-cells-2026-12": self.names(range(3, 10), skip={(5, 0), (5, 1)})})
        self.assertTrue(firms_store.archive_green(self.NOW, run, {"GH_TOKEN": "t"})[0])

    def test_the_window_reaches_back_into_last_month(self):
        now = datetime(2026, 12, 3, 0, 21, tzinfo=timezone.utc)
        nov = [n.replace("202612", "202611") for n in self.names(range(26, 31))]
        run, _ = self.gh({"elements-firms-cells-2026-11": nov,
                          "elements-firms-cells-2026-12": self.names(range(1, 3))})
        self.assertTrue(firms_store.archive_green(now, run, {"GH_TOKEN": "t"})[0])
        run, _ = self.gh({"elements-firms-cells-2026-12": self.names(range(1, 3))})
        self.assertFalse(firms_store.archive_green(now, run, {"GH_TOKEN": "t"})[0])

    def test_no_token_or_an_unreadable_archive_keeps_the_public_copy(self):
        run, calls = self.gh({"elements-firms-cells-2026-12": self.names(range(3, 10))})
        self.assertEqual(firms_store.archive_green(self.NOW, run, {"GH_TOKEN": ""})[0], False)
        self.assertEqual(calls, [])
        for where in (".tag_name", ".id", "assets?"):
            run, _ = self.gh({"elements-firms-cells-2026-12": self.names(range(3, 10))}, fail=where)
            green, why = firms_store.archive_green(self.NOW, run, {"GH_TOKEN": "t"})
            self.assertFalse(green, where)
            self.assertIn("unreadable", why)


if __name__ == "__main__":
    unittest.main()
