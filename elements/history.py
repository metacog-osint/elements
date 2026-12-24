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
                    "successfully, or were NWS alerts issued and ended between two runs, or space weather storms "
                    "that began and ended between two runs. Not active: not drawn on the "
                    "map and not in the feed. Each keeps its last version; `history` gives first_seen, last_seen, "
                    "ended_at (the first run without it, the item's own end, or the end of its lane's 7-day window) "
                    "and end_reason (why: superseded by another item, aged out of the window, reached or left "
                    "before its stated end, or left the feed). The full record is "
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


# ---- why an item ended ---------------------------------------------------------------------------------------------
LEFT = "left the feed"                                  # the kit's reason, kept when nothing more is known
# Lanes whose items are a rolling window by the item's own time (data_as_of: an earthquake's origin, a tsunami
# message's sent time): USGS's past-7-days list, the 7 days Elements asks EMSC for, and the 7 days of tsunami messages
# Elements shows (tsunami.SHOW_DAYS).
WINDOW_DAYS = {"usgs-earthquakes": 7, "emsc": 7, "noaa-tsunami": 7}
USGS_ID, EMSC_ID = "elements:usgs:", "elements:emsc:"
SWX_LANE = "noisefloor-swx"
BETWEEN = "issued and ended between runs"             # the kit's reason for an item a catch-up found


def _superseded_by(line: dict, feed: dict) -> str | None:
    """The id of the earthquake in this run's feed that now stands for the ended one: the USGS item that carries an
    ended EMSC item's id as its EMSC match, or the USGS item whose `ids` list an ended USGS item's id."""
    names = {line.get("id"), line.get("subject_id")} - {None}
    for f in feed.get("features") or []:
        p = f.get("properties") or {}
        m = p.get("measures") or {}
        if not str(p.get("id") or "").startswith(USGS_ID) or p["id"] in names or p.get("subject_id") in names:
            continue
        emsc = m.get("emsc") if isinstance(m.get("emsc"), dict) else {}
        if emsc.get("id") and EMSC_ID + str(emsc["id"]) in names:
            return p["id"]
        if any(USGS_ID + str(i) in names for i in m.get("ids") or []):
            return p["id"]
    return None


def end_reasons(lines: list, feed: dict, now) -> dict:
    """Say why each item ended, in the ended lines of this run (changed in place), and return {reason: count}.

    The kit ends an item when it is missing from the feed while its lane was read, with the reason "left the feed"
    and the run's time unless the item's own valid_until fell since its last sighting. Elements knows more:
    - superseded by <id>: an EMSC-only earthquake that USGS now reports too (the USGS item names it as its EMSC
      match), or a USGS earthquake whose id another USGS event took over. The line also carries `superseded_by`.
    - aged out of the 7-day window: a windowed lane's item (WINDOW_DAYS) whose own time is that old. ended_at is
      that time plus the window, never before its last sighting or after this run: a run after a gap no longer
      dates the end to itself.
    - left the feed before the end of the 7-day window: a windowed item that went early (deleted, revised below the
      list's magnitude, or replaced by a later message).
    - GDACS reports the event ended, or no GDACS report for 7 days (a current event Elements ended itself).
    - fewer than N detections in the past 24 hours: a FIRMS country below the floor that keeps an open item.
    - NOAA's scale fell below level 1: a space weather storm whose end Noisefloor's file gives. ended_at is that
      end, never before the item's last sighting or after this run.
    - Noisefloor's file no longer lists it: a storm in progress that the file dropped without an end (a storm that
      rested on a provisional NOAA value the settled value did not bear out). ended_at stays this run.
    - began and ended between runs: a storm that was never an item in the feed (the kit's "issued and ended").
    - reached its stated end: valid_until fell between the last sighting and this run (the kit's ended_at).
    - left the feed before its stated end: valid_until is still ahead (cancelled, replaced or withdrawn early).
    Anything else keeps "left the feed". Lines with another reason (issued and ended between runs) are left alone."""
    from datetime import timedelta
    from .feed import FIRE_KEEP, GDACS_GRACE_DAYS
    counts = {}
    for x in lines:
        if x.get("lane") == SWX_LANE and x.get("end_reason") == BETWEEN:
            x["end_reason"] = "began and ended between runs"   # a storm is not issued
        if x.get("change") != "ended" or x.get("end_reason") != LEFT:
            continue
        p = (x.get("item") or {}).get("properties") or {}
        lane_, reason = x.get("lane"), LEFT
        days, own = WINDOW_DAYS.get(lane_), _t(p.get("data_as_of"))
        until = _t(p.get("valid_until"))
        by = _superseded_by(x, feed) if lane_ in ("usgs-earthquakes", "emsc") else None
        if by:
            reason = f"superseded by {by}"
        elif days and own:
            out, last = own + timedelta(days=days), _t(x.get("last_seen"))
            if out <= now:
                reason = f"aged out of the {days}-day window"
                x["ended_at"] = _stamp(min(max(out, last) if last else out, now))
            else:
                reason = f"left the feed before the end of the {days}-day window"
        elif lane_ == "gdacs" and (p.get("measures") or {}).get("current") is False:
            # feed.gdacs_valid_until: GDACS's own `to` when GDACS marks the event ended, `to` plus the grace when
            # Elements ended a current event that had no later report
            own_end = until is not None and until == _t(str((p.get("measures") or {}).get("to") or ""))
            reason = "GDACS reports the event ended" if own_end else f"no GDACS report for {GDACS_GRACE_DAYS} days"
        elif lane_ == FIRMS_LANE:
            reason = f"fewer than {FIRE_KEEP} detections in the past 24 hours"
        elif lane_ == SWX_LANE and until:
            last = _t(x.get("last_seen"))
            reason = "NOAA's scale fell below level 1"
            x["ended_at"] = _stamp(min(max(until, last) if last else until, now))
        elif lane_ == SWX_LANE:
            reason = "Noisefloor's file no longer lists it"
        elif until and x.get("ended_at") == _stamp(until):
            reason = "reached its stated end"
        elif until and until > now:
            reason = "left the feed before its stated end"
        x["end_reason"] = reason
        if by:
            item = x.pop("item")
            x["superseded_by"] = by
            x["item"] = item                             # the item stays the line's last member
        counts[reason] = counts.get(reason, 0) + 1
    return counts
