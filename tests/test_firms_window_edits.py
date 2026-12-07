"""Offline tests for history.drop_window_edits: a FIRMS edited line that only moves the rolling 24-hour window is left
out of the log, and one that changes a count is kept. The item is Elements' own FIRMS item for the Republic of the
Congo as logged at 2026-12-07T00:06:33Z (history/log/2026/12/07.jsonl), trimmed to the fields the test needs."""
import copy
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from elements import history  # noqa: E402
from tic_doctrine.history import apply_edit  # noqa: E402

ITEM = {"type": "Feature", "geometry": None, "properties": {
    "id": "elements:firms:CG", "subject_id": "elements:firms:CG", "program": "elements", "tier": "routine",
    "title": "37 fire and heat detections in the Republic of the Congo, past 24 hours (VIIRS)",
    "event_start": "2026-12-06T00:05:40Z", "event_end": "2026-12-07T00:05:40Z",
    "measures": {"country_name": "Republic of the Congo", "detections": 37, "high_confidence": 1, "frp_sum_mw": 232.0,
                 "frp_max_mw": 50.8, "cells": 13, "cell_deg": 0.5, "window_start": "2026-12-06T00:05:40Z",
                 "window_end": "2026-12-07T00:05:40Z"},
    "sources": [{"id": "nasa-firms", "publisher": "NASA FIRMS"}]}}


def moved(item, start, end, **counts):
    out = copy.deepcopy(item)
    p = out["properties"]
    p["event_start"], p["event_end"] = start, end
    p["measures"].update(window_start=start, window_end=end, **counts)
    return out


def step(state, item, at):
    before = history.open_items(state)
    state, lines = history.update(state, {"features": [item]}, None, at, edits=True)
    kept, dropped = history.drop_window_edits(before, lines)
    return state, kept, dropped


class WindowOnly(unittest.TestCase):
    def test_window_move_left_out_count_change_kept(self):
        t0 = datetime(2026, 12, 7, 0, 6, 33, tzinfo=timezone.utc)
        state, kept, _ = step({}, ITEM, t0)
        self.assertEqual([x["change"] for x in kept], ["new"])
        a = moved(ITEM, "2026-12-06T00:35:40Z", "2026-12-07T00:35:40Z")
        state, kept, dropped = step(state, a, t0.replace(minute=36))
        self.assertEqual((kept, dropped), ([], 1))
        self.assertEqual(state["open"]["elements:firms:CG"]["updates"], 1)       # the state still follows the run
        b = moved(ITEM, "2026-12-06T01:05:40Z", "2026-12-07T01:05:40Z", detections=38)
        state, kept, dropped = step(state, b, t0.replace(hour=1))
        self.assertEqual(dropped, 0)
        self.assertEqual([x["change"] for x in kept], ["edited"])
        # Replaying the logged lines alone gives the item as it is now, window included.
        self.assertEqual(apply_edit(ITEM, kept[0])["properties"], b["properties"])

    def test_other_lanes_untouched(self):
        line = {"change": "edited", "lane": "nws-alerts", "fields": {"event_start": "2026-12-06T23:53:00Z"}}
        self.assertFalse(history.window_only(line, ITEM))

    def test_removed_field_kept(self):
        line = {"change": "edited", "lane": "nasa-firms", "fields": {}, "removed": ["signal"]}
        self.assertFalse(history.window_only(line, ITEM))


if __name__ == "__main__":
    unittest.main()
