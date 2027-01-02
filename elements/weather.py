"""US weather hazards: National Weather Service alerts rated Severe or Extreme, and the Storm Prediction Center's Day 1
categorical convective outlook. Both US public domain.

- NWS (api.weather.gov, active alerts, actual, new and updated): only CAP severity Severe or Extreme is kept. Messages
  for one event (one VTEC office, phenomenon, significance and event number) are merged, so an event with several
  segments is one record. Storm-based warnings carry their own polygon; the rest name counties (SAME codes), which are
  placed at each county's Census internal point (catalog/us_counties.json, tools/build_counties.py).
  An update to a warning already in effect gives its own sent time as the onset, so a record keeps the earliest onset
  read for its event from one run to the next (first_onset), and the year in its key is the year the event was
  first issued, not the year of the latest message (event_year).
- SPC Day 1 categorical outlook: one record per risk area from Marginal (1 of 5) to High (5 of 5). General
  thunderstorm areas are not risk categories and are left out."""
import json
import re
from datetime import datetime, timedelta, timezone
from functools import lru_cache

from .common import ROOT, fetch_or_none
from .sources import PARSE_ERRORS, json_doc

NWS_URL = "https://api.weather.gov/alerts/active?status=actual&message_type=alert,update"
# Alerts issued since a time, active or not (NWS keeps about 7 days). The catch-up: a warning issued and ended between
# two runs never reaches the active list, so each run also asks for everything Severe or Extreme issued since the last.
NWS_SINCE_URL = ("https://api.weather.gov/alerts?status=actual&message_type=alert,update&severity=Severe,Extreme"
                 "&limit=500&start={start}")
CATCHUP_PAGES = 5
CATCHUP_MAX_H = 72
SPC_URL = "https://www.spc.noaa.gov/products/outlook/day1otlk_cat.lyr.geojson"
SPC_PAGE = "https://www.spc.noaa.gov/products/outlook/day1otlk.html"
KEEP = ("Severe", "Extreme")
SPC_LEVELS = {"MRGL": 1, "SLGT": 2, "ENH": 3, "MDT": 4, "HIGH": 5}
TERRITORY = {"72": "PR", "78": "VI", "66": "GU", "60": "AS", "69": "MP"}   # state FIPS -> ISO, otherwise US
# /k.aaa.cccc.pp.s.####.  product class, action (NEW, CON, EXT...), office, phenomenon, significance, event number
VTEC_RE = re.compile(r"/[OTEX]\.([A-Z]{3})\.([A-Z0-9]{4})\.([A-Z]{2})\.([A-Z])\.(\d{4})\.")


@lru_cache(maxsize=1)
def counties() -> dict:
    p = ROOT / "catalog" / "us_counties.json"
    return json.loads(p.read_text(encoding="utf-8"))["counties"] if p.exists() else {}


def _utc(s) -> str | None:
    from .common import to_utc
    return to_utc(s) if s else None


def _round_geom(g):
    def r(c):
        return [r(x) for x in c] if c and isinstance(c[0], list) else [round(c[0], 3), round(c[1], 3)]
    return {"type": g["type"], "coordinates": r(g["coordinates"])} if g and g.get("coordinates") else None


def _centre(geom, pts):
    """A representative point: the mean of a polygon's outer-ring vertices, or of the county points."""
    if geom:
        ring = geom["coordinates"][0] if geom["type"] == "Polygon" else geom["coordinates"][0][0]
        return round(sum(x for x, _ in ring) / len(ring), 3), round(sum(y for _, y in ring) / len(ring), 3)
    if pts:
        return round(sum(p[0] for p in pts) / len(pts), 3), round(sum(p[1] for p in pts) / len(pts), 3)
    return None, None


def chain_key(p: dict) -> str:
    """The key of an alert without VTEC: the first message in its CAP chain (the earliest of its references, else
    itself), so an update is the same alert (19 Nov 2026; MeteoAlarm keys its warnings the same way)."""
    refs = [r for r in p.get("references") or [] if isinstance(r, dict) and (r.get("identifier") or r.get("@id"))]
    if not refs:
        return _oid_tail(p.get("id"))
    first = min(refs, key=lambda r: (_utc(r.get("sent")) or r.get("sent") or "", r.get("identifier") or r.get("@id")))
    return _oid_tail(first.get("identifier") or first.get("@id"))


def _oid_tail(ident) -> str:
    """The message part of an NWS CAP identifier ("urn:oid:2.49.0.1.840.0.<hash>.<n>.<n>", alone or in the API's URL),
    without NWS's common OID prefix. Before 19 Nov 2026 the key was the text after the last dot, "1" for every alert,
    which would have merged every alert without VTEC into one (none was live when it was found)."""
    s = (ident or "").rsplit("/", 1)[-1].rsplit(":", 1)[-1]
    return s[len("2.49.0.1.840.0."):] if s.startswith("2.49.0.1.840.0.") else s


def _ref_sents(p: dict) -> list[str]:
    return [t for t in (_utc(r.get("sent")) for r in p.get("references") or [] if isinstance(r, dict) and r.get("sent")) if t]


def event_year(stem: str, action: str, sent: str | None, ref_sents: list, prior: dict, counties=()) -> str:
    """The year in a VTEC event's key: the year the event was first issued. Event numbers start again each year, so
    the key needs a year, but a warning issued on 31 Dec and continued on 1 Jan is still the same event. The year
    is the earliest of this message and the messages it refers to; or last year's, when the message continues an
    event (any action but NEW) that the run before held under last year's key. In January an office can hold last
    year's number 1 and this year's at once: the message then goes to the one whose counties it shares."""
    year = min([t[:4] for t in ref_sents if t] + [(sent or "")[:4]])
    last = prior.get(f"{stem}.{int(year) - 1}") if action != "NEW" and year.isdigit() else None
    if not last:
        return year
    this = prior.get(f"{stem}.{year}")
    shared = [len(set(counties) & set((r or {}).get("counties") or [])) for r in (last, this)]
    if this:
        return str(int(year) - 1) if shared[0] > shared[1] else year
    apart = counties and last.get("counties") and not shared[0] and action not in ("EXA", "EXB")   # those add counties
    return year if apart else str(int(year) - 1)


def first_onset(msgs: list, carried: str | None) -> str | None:
    """When an event starts, from this run's messages for it and the onset the run before published (carried).

    msgs: (sent, onset, message id, ids of the messages it replaces). An update to a warning already in effect gives
    its own sent time as the onset (measured 9 Dec 2026: every CON message with a blank VTEC begin time), so the
    latest message alone would move the start forward on every update. The rule:
    - the event has not begun (every current message's onset is after its sent time, and no earlier start has
      passed): the earliest onset among the current messages, so a start that is put back is followed;
    - it has begun: the earliest onset read for it, on this run or carried from the runs before."""
    replaced = {r for m in msgs for r in m[3]}
    current = [m for m in msgs if m[2] not in replaced] or msgs
    stated = [m[1] for m in current if m[1]]
    every = [m[1] for m in msgs if m[1]] + ([carried] if carried else [])
    if not stated:
        return min(every) if every else None
    latest = max((m[0] for m in current if m[0]), default=None)
    began = any(m[0] and m[1] and m[1] <= m[0] for m in current) or bool(carried and latest and carried <= latest)
    return min(every) if began else min(stated)


def parse_nws(doc: dict, prior: list | None = None) -> list[dict]:
    """prior: the records of the run before, which carry each event's earliest onset and first sent time forward."""
    was = {r.get("id"): r for r in prior or [] if isinstance(r, dict)}
    events, msgs, named = {}, {}, {}
    for f in doc.get("features", []):
        p = f.get("properties") or {}
        if p.get("severity") not in KEEP:
            continue
        vt = next((m for v in (p.get("parameters") or {}).get("VTEC") or [] for m in [VTEC_RE.search(v)] if m), None)
        sent = _utc(p.get("sent"))
        geoids = sorted({c[1:] for c in (p.get("geocode") or {}).get("SAME") or [] if len(c) == 6 and c.isdigit()})
        if vt:
            stem = f"{vt.group(2)}.{vt.group(3)}.{vt.group(4)}.{vt.group(5)}"
            key = f"{stem}.{event_year(stem, vt.group(1), sent, _ref_sents(p), was, geoids)}"
        else:
            key = chain_key(p)
        refs = [_oid_tail(r.get("identifier") or r.get("@id")) for r in p.get("references") or [] if isinstance(r, dict)]
        msgs.setdefault(key, []).append((sent, _utc(p.get("onset")), _oid_tail(p.get("id") or p.get("@id")), refs))
        e = events.get(key)
        if e is None:
            e = events[key] = {"id": key, "event": p.get("event"), "severity": p.get("severity"),
                               "urgency": p.get("urgency"), "certainty": p.get("certainty"),
                               "sender": p.get("senderName"), "areas": [], "counties": [], "sent": sent,
                               "first_sent": (was.get(key) or {}).get("first_sent"),
                               "onset": None, "ends": _utc(p.get("ends") or p.get("expires")),
                               "url": p.get("@id"), "geometry": None, "vtec": bool(vt)}
        e["first_sent"] = min([t for t in [e["first_sent"], sent, *_ref_sents(p)] if t], default=None)
        e["areas"] += [a.strip() for a in (p.get("areaDesc") or "").split(";") if a.strip() and a.strip() not in e["areas"]]
        # NWS lists its zone codes in the order of its area names, so the codes say which states a name is in.
        listed = [a.strip() for a in (p.get("areaDesc") or "").split(";")]
        codes = (p.get("geocode") or {}).get("UGC") or []
        if len(listed) == len(codes):
            for name, code in zip(listed, codes):
                named.setdefault(key, {}).setdefault(name, set()).add(str(code)[:2])
        e["counties"] = sorted(set(e["counties"]) | set(geoids))
        e["sent"] = max(e["sent"] or "", sent or "") or None
        e["ends"] = max(e["ends"] or "", _utc(p.get("ends") or p.get("expires")) or "") or None
        if p.get("severity") == "Extreme":
            e["severity"] = "Extreme"
        e["geometry"] = e["geometry"] or _round_geom(f.get("geometry"))
    out = []
    table = counties()
    for e in events.values():
        e["onset"] = first_onset(msgs[e["id"]], (was.get(e["id"]) or {}).get("onset"))
        twice = {n: sorted(s) for n, s in sorted(named.get(e["id"], {}).items()) if len(s) > 1}
        if twice:   # one name in two states (Kent in Delaware and in Maryland): kept only for such names
            e["area_states"] = twice
        pts = [[table[g][1], table[g][0]] for g in e["counties"] if g in table]
        e["points"] = pts
        e["lon"], e["lat"] = _centre(e["geometry"], pts)
        e["countries"] = sorted({TERRITORY.get(g[:2], "US") for g in e["counties"]}) or ["US"]
        out.append(e)
    return sorted(out, key=lambda e: (e["severity"] != "Extreme", e["event"] or "", e["sent"] or ""))


def parse_spc(doc: dict) -> list[dict]:
    out = []
    for f in doc.get("features", []):
        p = f.get("properties") or {}
        label = (p.get("LABEL") or "").upper()
        if label not in SPC_LEVELS:
            continue
        out.append({"label": label, "name": p.get("LABEL2") or label, "level": SPC_LEVELS[label],
                    "valid": _spc_time(p.get("VALID")), "expires": _spc_time(p.get("EXPIRE")),
                    "issued": _spc_time(p.get("ISSUE")), "fill": p.get("fill"), "stroke": p.get("stroke"),
                    "geometry": _round_geom(f.get("geometry"))})
    return out


def _spc_time(s) -> str | None:
    m = re.match(r"(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})$", str(s or ""))
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}T{m.group(4)}:{m.group(5)}:00Z" if m else None


def _collect(url, parse, old, fetch, timeout=60):
    body, err = fetch(url, timeout)
    if body is None:
        return old or [], err
    try:
        return parse(json_doc(body, "features")), None
    except PARSE_ERRORS as e:
        return old or [], f"parse: {type(e).__name__}: {e}"


def collect_nws(old, fetch=fetch_or_none):
    return _collect(NWS_URL, lambda doc: parse_nws(doc, old), old, fetch)


def with_first_sightings(records: list | None, firsts: dict) -> list | None:
    """The records of the run before, ready to carry forward. A record written before first_sent was kept holds the
    onset of its latest message, which for a warning in effect was that message's sent time. firsts gives, for such
    a record's id, what its first sighting in the history log read: {"onset", "sent"}. The record takes the earlier
    onset, unless its own is still ahead of its latest message (a start not yet reached), and its first sent time.
    Records that already carry first_sent are returned as they are, so this changes nothing after one run."""
    if not records or all(isinstance(r, dict) and r.get("first_sent") for r in records):
        return records
    out = []
    for r in records:
        if isinstance(r, dict) and not r.get("first_sent"):
            f = firsts.get(r.get("id")) or {}
            r = dict(r)
            began = bool(r.get("onset") and r.get("sent") and r["onset"] <= r["sent"])
            if began and f.get("onset") and f["onset"] < r["onset"]:
                r["onset"] = f["onset"]
            r["first_sent"] = min([t for t in (f.get("sent"), r.get("sent")) if t], default=None)
        out.append(r)
    return out


def catchup_start(last_ok: str | None, now: datetime) -> str:
    """Where the catch-up starts: an hour before the last good NWS read (alerts can be sent a little before they reach
    the active list), no further back than CATCHUP_MAX_H hours, and never in the last hour (a fresh start)."""
    last = _parse(last_ok)
    start = (last - timedelta(hours=1)) if last else now - timedelta(hours=CATCHUP_MAX_H)
    start = max(start, now - timedelta(hours=CATCHUP_MAX_H))
    start = min(start, now - timedelta(hours=1))
    return start.strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(s):
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).astimezone(timezone.utc) if s else None
    except ValueError:
        return None


def collect_nws_since(start: str, fetch=fetch_or_none, prior: list | None = None):
    """(records, error) for Severe and Extreme alerts issued since `start`, active or not, merged by event as
    parse_nws does (prior: the active records of the run before, as there). Follows the API's pagination up to CATCHUP_PAGES pages. If the first page fails: ([], error). If a
    later one fails: the records read so far and an error starting "partial:" (what was read is still good).
    Nothing else in the run depends on it."""
    url, feats, pages, partial = NWS_SINCE_URL.format(start=start), [], 0, None
    while url and pages < CATCHUP_PAGES:
        body, err = fetch(url, 60)
        try:
            doc = json_doc(body, "features") if body is not None else None
        except ValueError as e:
            body, err = None, f"parse: {e}"
        if body is None:
            if not pages:
                return [], err
            partial = f"partial: page {pages + 1}: {err}"
            break
        pages += 1
        got = doc.get("features") or []
        feats += got
        nxt = (doc.get("pagination") or {}).get("next")
        url = nxt if got and nxt and nxt != url else None
    try:
        return parse_nws({"features": feats}, prior), partial
    except PARSE_ERRORS as e:
        return [], f"parse: {type(e).__name__}: {e}"


def collect_spc(old, fetch=fetch_or_none):
    return _collect(SPC_URL, parse_spc, old, fetch, 40)
