"""Elements' history: every item it has published, kept after it leaves the feed.

The code is the doctrine kit's history log (doctrine/kit/python/tic_doctrine/history.py, format tic-history/1,
doctrine/kit/docs/history-log.md). It was first written here (13 Nov 2026) and moved into the kit unchanged in format
(kit 0.5.0, 14 Nov 2026), so every program keeps the same log. This module keeps Elements' names for it and the wording
of Elements' ended list, which names the NWS catch-up.

history/log/YYYY/MM/DD.jsonl (closed days gzipped once), history/state.json (the items open now) and
site/data/ended.geojson (the items that ended in the last ENDED_DAYS days) are as before."""
from .common import ROOT  # noqa: F401  first: puts the doctrine kit on sys.path
from tic_doctrine import history as _kit  # noqa: E402
from tic_doctrine.history import (  # noqa: E402,F401
    ENDED_DAYS, FORMAT, RECENT_DAYS, STATUS_KEYS, TIER_RANK, VOLATILE, _line, _stamp, _t, append_log, close_days,
    end_time, ended_ids_in, fingerprint, key, lane, lanes_ok, load_state, log_path, read_days, save_state, update)


def ended_collection(root, state, now, days: int = ENDED_DAYS) -> dict:
    """Items that ended in the last `days` days and are not open again, newest end first (the kit's list, with
    Elements' wording)."""
    coll = _kit.ended_collection(root, state, now, days, program="elements", name="Elements")
    coll["what"] = ("Elements items that ended in the last %d days: they left the feed while their source was read "
                    "successfully, or were NWS alerts issued and ended between two runs. Not active: not drawn on the "
                    "map and not in the feed. Each keeps its last version; `history` gives first_seen, last_seen, "
                    "ended_at (the first run without it, or the alert's own end) and end_reason. The full record is "
                    "history/log/ in the Elements repository." % days)
    return coll


FIRMS_LANE = "nasa-firms"
WINDOW_FIELDS = ("event_start", "event_end")          # a FIRMS item's rolling 24-hour window, moved on every run
WINDOW_MEASURES = ("window_start", "window_end")


def _without(d: dict, keys: tuple) -> dict:
    return {k: v for k, v in (d or {}).items() if k not in keys}


def window_only(line: dict, before: dict | None) -> bool:
    """True for an edited FIRMS line whose only change is the rolling window (event_start, event_end and
    measures.window_start/window_end): its detections, FRP, cells and every other field are what the item had on
    the run before."""
    if line.get("change") != "edited" or line.get("lane") != FIRMS_LANE or not before:
        return False
    if line.get("removed") or "geometry" in line:
        return False
    was = before.get("properties") or {}
    for k, v in (line.get("fields") or {}).items():
        if k in WINDOW_FIELDS:
            continue
        if k == "measures" and isinstance(v, dict) and isinstance(was.get("measures"), dict) \
                and _without(v, WINDOW_MEASURES) == _without(was["measures"], WINDOW_MEASURES):
            continue
        return False
    return True


def open_items(state: dict) -> dict:
    """{key: item} of the items open in `state`, taken before update(), which changes the open entries in place."""
    return {k: e.get("item") for k, e in ((state or {}).get("open") or {}).items()}


def drop_window_edits(items_before: dict, lines: list) -> tuple[list, int]:
    """(lines to log, number left out): the kit's lines without the FIRMS edited lines that only move the window.

    Every FIRMS item is a rolling 24-hour count stamped at the run, so nearly every run wrote an edited line for
    every country with the same counts as the run before (80% of FIRMS edited lines on 6 Dec 2026). No reading is
    lost: an edited line gives each changed field's whole value, and the window moves on every run, so the next line
    logged for the item (edited, changed or ended) carries the window then, and the counts in between are the ones
    already logged. What is not kept is the exact window of the runs in between. The state still follows every run
    (last_seen, hash, updates), so after a left-out line the next edited line's `was_hash` is the hash of the run
    before it, not of the last line logged. `items_before` is open_items(state) of the state before this run."""
    kept, dropped = [], 0
    for x in lines:
        before = (items_before or {}).get(x.get("subject_id") or x.get("id")) or (items_before or {}).get(x.get("id"))
        if window_only(x, before):
            dropped += 1
            continue
        kept.append(x)
    return kept, dropped
