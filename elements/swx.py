"""Space weather storms as hazard events, read from Noisefloor's published file (contract nf-swx/1).

Elements fetches no space weather source itself. Noisefloor (https://noisefloor.theintelligence.company) collects
NOAA's Space Weather Prediction Center products once for the whole suite and publishes them at data/swx/current.json;
this module reads that one file. Three hazards, each on NOAA's own scale: geomagnetic storms (G), solar radiation
storms (S) and radio blackouts (R), levels 1 to 5. A level is NOAA's classification and is quoted as that: Elements
computes no level and holds no threshold.

An event is one episode at level 1 or above on one scale, with a start, a peak and an end.
- When the file lists `episodes` (start, peak and end from NOAA's series at their own cadence), those are the events.
- When it does not, Elements opens an event at the first reading that shows a scale at level 1 or above and ends it at
  the first reading that shows level 0. Those times are then the times of the readings (the file's `generated`), not
  the storm's own, and the event says so (`times: "read"`). An episode that starts and ends between two readings is
  not seen.
A file older than its own `valid_for_s` (three hours), a file whose NOAA source is marked stale, or a scale with no
level in it, is no reading: it opens nothing and ends nothing, and the page says "no current reading", never "quiet".

The effect text beside a level is NOAA's own wording for it: the file's `scale_text` when it carries one, otherwise
catalog/noaa_scales.json, NOAA's three scale tables word for word as read from NOAA's page on the date in that file.

Forecasts (NOAA's 3-day scale forecast, its watches and warnings) are passed through for the page, always labelled
forecast; they are not events and never become items."""
import json
import re
from functools import lru_cache
from datetime import datetime, timedelta, timezone

from .common import ROOT, fetch_or_none, now_utc

URL = "https://noisefloor.theintelligence.company/data/swx/current.json"
PAGE = "https://noisefloor.theintelligence.company/"
CONTRACT = "nf-swx/1"
VALID_S = 10800      # used when the file names no `valid_for_s`: a `generated` older than this is no current reading
KEEP_DAYS = 30       # ended events stay in data/swx.json this long (the page shows the last SHOW_DAYS)
SHOW_DAYS = 7
SCALES = ("G", "S", "R")
HAZARD = {"G": "Geomagnetic storm", "S": "Solar radiation storm", "R": "Radio blackout"}
# The value each scale is measured by, as the contract names it under scales.<X> (the contract's keys, NOAA's units).
VALUE_KEY = {"G": "kp", "S": "pfu_10mev", "R": "flare"}
READ_BASIS = ("NOAA scale level as published in Noisefloor's file; the start, peak and end are the times of the "
              "readings that first showed them, not the storm's own")
PARSE_ERRORS = (ValueError, KeyError, TypeError, AttributeError, IndexError)


def _t(s) -> datetime | None:
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def _stamp(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _iso(s) -> str | None:
    dt = _t(s) if s else None
    return _stamp(dt) if dt else None


def _level(v) -> int | None:
    """A NOAA scale level 0 to 5, or None when the file gives none (missing, null, out of range): unknown, not 0."""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != int(v) or not 0 <= v <= 5:
        return None
    return int(v)


def valid_seconds(doc: dict) -> int:
    """How long the file says it stands for (`valid_for_s`), or VALID_S when it gives no usable number."""
    v = (doc or {}).get("valid_for_s")
    ok = isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v <= 86400
    return int(v) if ok else VALID_S


def noaa_stale(doc: dict) -> bool:
    """True when the file marks its NOAA source stale: the levels in it are then not a current reading."""
    return any(isinstance(s, dict) and s.get("stale") and str(s.get("id") or "").startswith("noaa")
               for s in (doc or {}).get("sources") or [])


def is_current(doc: dict, now: datetime) -> bool:
    g = _t((doc or {}).get("generated"))
    return (bool(g) and now - g <= timedelta(seconds=valid_seconds(doc)) and g <= now + timedelta(minutes=10)
            and not noaa_stale(doc))


def stale_sources(doc: dict) -> list[str]:
    """The ids (or publishers) of the sources the file itself marks stale."""
    return [str(s.get("id") or s.get("publisher")) for s in (doc or {}).get("sources") or []
            if isinstance(s, dict) and s.get("stale")]


# ---- events ---------------------------------------------------------------------------------------------------------
def from_file(doc: dict) -> list[dict] | None:
    """The file's own `episodes` as events, or None when it has no such list. An entry without a scale, a start or
    a level of 1 or more is left out."""
    eps = (doc or {}).get("episodes")
    if not isinstance(eps, list):
        return None
    out = []
    for e in eps:
        if not isinstance(e, dict):
            continue
        scale, start, level = str(e.get("scale") or "").upper(), _iso(e.get("start")), _level(e.get("level_max"))
        if scale not in SCALES or not start or not level:
            continue
        end, value, flux = _iso(e.get("end")), e.get("value_max"), None
        if scale == "R" and not isinstance(value, str):      # the X-ray flux (W/m2); the flare's class is beside it
            value, flux = e.get("class_max") or None, value
        ev = {"id": str(e.get("id") or f"{scale}-{start}"), "scale": scale, "level_max": level,
              "value_max": value, "start": start, "peak": _iso(e.get("peak")), "end": end,
              "open": end is None, "times": "source", "basis": e.get("basis") or None,
              "estimated": bool(e.get("estimated"))}
        if flux is not None:
            ev["flux_max"] = flux
        if e.get("start_truncated"):
            ev["start_truncated"] = True
        out.append(ev)
    return out


def series_not_read(doc: dict) -> set[str]:
    """The scales whose NOAA series the file says it could not read (`episodes_series`): no episode listed for one of
    them does not mean there was none."""
    s = (doc or {}).get("episodes_series")
    return {k for k in SCALES if isinstance(s, dict) and s.get(k) is False}


def carry_start(held: list[dict], listed: list[dict]) -> list[dict]:
    """`listed` with each episode that was already under way when NOAA's 7-day series begins (`start_truncated`) put
    back on the held event it continues: that event's id and start, and its peak when that was the higher. The file
    can only date such an episode to the start of the series, which moves on every run, so its id would too."""
    out = []
    for e in listed:
        h = next((x for x in sorted(held, key=lambda x: x.get("start") or "", reverse=True)
                  if e.get("start_truncated") and x["scale"] == e["scale"] and x.get("times") == "source"
                  and (x.get("start") or "") <= e["start"] and (x.get("open") or (x.get("end") or "") >= e["start"])), None)
        if h:
            e = {k: v for k, v in e.items() if k != "start_truncated"} | {"id": h["id"], "start": h["start"]}
            if h.get("start_truncated"):
                e["start_truncated"] = True
            if (h["level_max"], _value_rank(e["scale"], h.get("value_max"))) > (
                    e["level_max"], _value_rank(e["scale"], e.get("value_max"))):
                e.update({k: h.get(k) for k in ("level_max", "value_max", "peak")})
                e.pop("flux_max", None)
                if h.get("flux_max") is not None:
                    e["flux_max"] = h["flux_max"]
        out.append(e)
    return out


def _value_rank(scale: str, v) -> float:
    """Order two readings of one scale's value: a number as it is, a flare class ("M5.2") by its letter and number."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    m = re.fullmatch(r"\s*([ABCMX])\s*(\d+(?:\.\d+)?)\s*", str(v or "").upper())
    return ("ABCMX".index(m.group(1)) * 1000 + float(m.group(2))) if m else float("-inf")


def from_readings(doc: dict, held: list[dict]) -> list[dict]:
    """Events kept by reading `scales.<X>.now` (the file has no `episodes`): the held events with this reading applied.
    `held` is not changed."""
    at = _iso(doc.get("generated"))
    out = [dict(e) for e in held]
    for scale in SCALES:
        s = (doc.get("scales") or {}).get(scale)
        level = _level(s.get("now")) if isinstance(s, dict) else None
        if level is None or not at:
            continue                                     # no level in the file: nothing opens, nothing ends
        value = s.get(VALUE_KEY[scale])
        peak = at                                        # a reading's time, like the start and the end
        e = next((x for x in out if x["scale"] == scale and x.get("open") and x.get("times") == "read"), None)
        if level >= 1 and e is None:
            out.append({"id": f"{scale}-{at}", "scale": scale, "level_max": level, "value_max": value, "start": at,
                        "peak": peak, "end": None, "open": True, "times": "read", "basis": READ_BASIS,
                        "estimated": False, "last_read": at})
        elif level >= 1:
            e["last_read"] = at
            if level > e["level_max"] or (level == e["level_max"]
                                          and _value_rank(scale, value) > _value_rank(scale, e.get("value_max"))):
                e.update({"level_max": level, "value_max": value, "peak": peak})
        elif e is not None:
            e.update({"end": at, "open": False, "last_read": at})
    return out


def merge(held: list[dict], listed: list[dict], unread: set | frozenset = frozenset()) -> list[dict]:
    """The file's episodes over the held events. A listed episode replaces the held one of the same id. A held event
    the file no longer lists stays as it was (the list covers a few days); if it was still open it is closed with no
    end time (`end_unknown`), since the file that would have ended it no longer names it. Events kept by reading
    (`times: "read"`) that are still open give way to the file's own. On a scale in `unread` (its series was not read)
    the held events stay exactly as they were."""
    listed = carry_start(held, listed)
    ids = {e["id"] for e in listed}
    out = list(listed)
    for e in held:
        if e["id"] in ids:
            continue
        if e["scale"] in unread:
            out.append(dict(e))
            continue
        if e.get("times") == "read" and e.get("open"):
            continue
        e = dict(e)
        if e.get("open"):
            e.update({"open": False, "end": None, "end_unknown": True})
        out.append(e)
    return out


def _last_time(e: dict) -> str:
    return e.get("end") or e.get("last_read") or e.get("peak") or e.get("start") or ""


def prune(events: list[dict], now: datetime, days: int = KEEP_DAYS) -> list[dict]:
    """Open events, and ended ones whose last time is within `days`; newest start first."""
    cut = _stamp(now - timedelta(days=days))
    keep = [e for e in events if e.get("open") or _last_time(e) >= cut]
    return sorted(keep, key=lambda e: (e.get("start") or "", e["id"]), reverse=True)


# ---- the reading ----------------------------------------------------------------------------------------------------
def _scale_now(doc: dict, scale: str) -> dict:
    s = (doc.get("scales") or {}).get(scale)
    s = s if isinstance(s, dict) else {}
    out = {"level": _level(s.get("now")), "max_24h": _level(s.get("max_24h"))}
    for k in ("kp", "kp_kind", "kp_window_end", "kp_max_24h", "pfu_10mev", "pfu_time", "pfu_max_24h", "flare",
              "flare_time", "forecast_issued"):
        if s.get(k) is not None:
            out[k] = s[k]
    big = s.get("flare_peak")                 # the largest flare of the last 24 hours: {"class", "time"}
    if isinstance(big, dict) and big.get("class"):
        out["flare_max_24h"] = {"class": big["class"], "time": _iso(big.get("time"))}
    fc = s.get("forecast")
    if isinstance(fc, list):
        out["forecast"] = [x for x in fc if isinstance(x, dict)][:3]
    return out


NOTICE_KINDS = ("watch", "warning")


def notices(doc: dict) -> list[dict]:
    """NOAA's watches and warnings from the file's `alerts`, for the page: what NOAA expects, shown as forecasts.
    Alerts and summaries of what was observed are left to the events themselves."""
    out = []
    for a in (doc or {}).get("alerts") or []:
        if not isinstance(a, dict) or not set(str(a.get("kind") or "").lower().split()) & set(NOTICE_KINDS):
            continue                                     # "warning", "extended warning", "watch", ...
        out.append({k: a.get(k) for k in ("id", "kind", "code", "issued", "headline", "source_url", "scale", "level",
                                          "valid_from", "valid_to") if a.get(k) is not None})
    return sorted(out, key=lambda a: str(a.get("issued") or ""), reverse=True)


def reading(doc: dict, held: dict | None, now: datetime) -> dict:
    """data/swx.json's record after reading `doc`: the levels now, the forecasts, the events (the held ones with
    this file applied) and the file's own source list. A stale file leaves the held events as they were."""
    held = held if isinstance(held, dict) else {}
    events = [e for e in held.get("events") or [] if isinstance(e, dict) and e.get("id")]
    current = is_current(doc, now)
    if current:
        listed = from_file(doc)
        events = merge(events, listed, series_not_read(doc)) if listed is not None else from_readings(doc, events)
    text = doc.get("scale_text")
    return {"contract": doc.get("contract"), "generated": _iso(doc.get("generated")), "current": current,
            "since": held.get("since") or (_iso(doc.get("generated")) if current else None),   # the first reading kept
            "valid_for_s": valid_seconds(doc), "noaa_stale": noaa_stale(doc), "stale_sources": stale_sources(doc),
            "noaa_updated": _iso((doc.get("scales") or {}).get("noaa_updated")),
            "episodes_from": "file" if isinstance(doc.get("episodes"), list) else "readings",
            "now": {s: _scale_now(doc, s) for s in SCALES}, "notices": notices(doc),
            "effects": {k: v for k, v in (doc.get("effects") or {}).items() if isinstance(v, (str, dict))}
            if isinstance(doc.get("effects"), dict) else {},
            "scale_text": text if isinstance(text, dict) else held.get("scale_text"),
            "sources": [s for s in doc.get("sources") or [] if isinstance(s, dict)],
            "events": prune(events, now)}


def parse(body: bytes) -> dict:
    doc = json.loads(body)
    if not isinstance(doc, dict) or not isinstance(doc.get("scales"), dict):
        raise ValueError("no scales object in the answer")
    if not str(doc.get("contract") or "").startswith("nf-swx/"):
        raise ValueError(f"contract {doc.get('contract')!r}, not nf-swx")
    return doc


def collect(old, now: datetime | None = None, fetch=fetch_or_none):
    """(record, problem). A failed or unreadable file keeps the last record whole: its events neither end nor move."""
    now = now or datetime.now(timezone.utc)
    body, err = fetch(URL, 40)
    if body is None:
        return old or {}, err
    try:
        return reading(parse(body), old, now), None
    except PARSE_ERRORS as e:
        return old or {}, f"parse: {type(e).__name__}: {e}"


def summary(rec: dict) -> str:
    if not rec:
        return "no data"
    lv = ", ".join(f"{s}{x['level']}" if x.get("level") is not None else f"{s} no level"
                   for s, x in ((s, (rec.get("now") or {}).get(s) or {}) for s in SCALES))
    n = sum(1 for e in rec.get("events") or [] if e.get("open"))
    return (f"file of {rec.get('generated') or 'no time'}" + ("" if rec.get("current") else " (not current)")
            + f": {lv}; {n} event{'' if n == 1 else 's'} in progress, {len(rec.get('events') or [])} kept")


# ---- the site's file ------------------------------------------------------------------------------------------------
@lru_cache(maxsize=1)
def catalog_text() -> dict | None:
    """catalog/noaa_scales.json: NOAA's scale tables word for word, used when the file carries no `scale_text`."""
    try:
        doc = json.loads((ROOT / "catalog" / "noaa_scales.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def level_text(scale_text, scale: str, level) -> dict | None:
    """NOAA's own words for one level, from a `scale_text` table ({"G2": {...}} or {"G": {"2": {...}}})."""
    if not isinstance(scale_text, dict) or not level:
        return None
    levels = scale_text.get("levels") if isinstance(scale_text.get("levels"), dict) else scale_text
    t = levels.get(f"{scale}{level}")
    if t is None and isinstance(levels.get(scale), dict):
        t = levels[scale].get(str(level))
    return t if isinstance(t, dict) else None


def site_file(rec: dict, status: dict | None, now: datetime, catalog="read") -> dict:
    """site/data/swx.json: the record with each event of the last SHOW_DAYS (and every open one) given NOAA's words
    for its peak level and the shape it is drawn with (swx_draw). A storm the file listed and then dropped with no end
    (`end_unknown`: merge) is not among them, because NOAA's settled value did not bear it out. `withdrawn` names those,
    so that the page can say how many there were. `status` is this run's read (read_at, error).
    NOAA's words are the file's own `scale_text` when the record holds one, otherwise `catalog` (by default
    catalog/noaa_scales.json)."""
    from . import swx_draw
    rec = rec if isinstance(rec, dict) else {}
    cut = _stamp(now - timedelta(days=SHOW_DAYS))
    held = rec.get("scale_text") if isinstance(rec.get("scale_text"), dict) else None
    text = held or (catalog_text() if catalog == "read" else catalog)
    events, withdrawn = [], []
    for e in rec.get("events") or []:
        if not (e.get("open") or _last_time(e) >= cut):
            continue
        if e.get("end_unknown"):                          # the file dropped it: kept in the record, not listed as a storm
            withdrawn.append({k: e.get(k) for k in ("id", "scale", "level_max", "start")})
            continue
        words = level_text(text, e["scale"], e.get("level_max"))
        events.append({**e, "hazard": HAZARD[e["scale"]], "noaa": words, "drawn": swx_draw.shape(e, words)})
    out = {k: rec.get(k) for k in ("contract", "generated", "current", "since", "noaa_stale", "stale_sources", "noaa_updated",
                                   "episodes_from", "now", "notices", "effects", "sources")}
    out.update({"file": URL, "collector": PAGE, "valid_for_s": rec.get("valid_for_s") or VALID_S, "show_days": SHOW_DAYS,
                "read_at": (status or {}).get("read_at"), "error": (status or {}).get("error"),
                "level_text": {f"{s}{n}": level_text(text, s, n) for s in SCALES for n in range(1, 6)
                               if level_text(text, s, n)},
                "scale_text_source": dict({k: text.get(k) for k in ("source", "url", "read") if text.get(k)},
                                          carried_by="file" if held else "catalog")
                if isinstance(text, dict) else None,
                "poles": swx_draw.POLES, "events": events, "withdrawn": withdrawn, "built_at": now_utc()})
    return out
