"""The four Elements sources. Each parse() turns one response into plain records; each collect() returns
(records, error) and keeps the previous records when the source fails.

- USGS earthquakes, magnitude 4.5 and above, past 7 days (GeoJSON summary feed), with the PAGER impact alert.
- GDACS (EC Joint Research Centre and UN OCHA) multi-hazard alerts, past 14 days: earthquakes, tropical cyclones,
  floods, volcanoes and droughts at every alert level; wildfires only at orange or red (green fires number in the
  hundreds and say little).
- NOAA National Hurricane Center active storms (Atlantic and eastern Pacific).
- Copernicus Emergency Management Service rapid-mapping activations (the EU maps a disaster on request).
"""
import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

from .common import country_at, fetch_or_none, iso, now_utc  # first: puts the doctrine kit on sys.path
from tic_doctrine import geo  # noqa: E402

USGS_URL = "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/4.5_week.geojson"
GDACS_API = "https://www.gdacs.org/gdacsapi/api/events/geteventlist/SEARCH"
NHC_URL = "https://www.nhc.noaa.gov/CurrentStorms.json"
CEMS_URL = "https://rapidmapping.emergency.copernicus.eu/backend/dashboard-api/public-activations-info/?limit=50"
CEMS_PAGE = "https://rapidmapping.emergency.copernicus.eu/"
GDACS_TYPES = {"EQ": "earthquake", "TC": "tropical cyclone", "FL": "flood", "VO": "volcano", "DR": "drought",
               "WF": "wildfire"}


def _iso_ms(ms) -> str | None:
    try:
        return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError, OSError):
        return None


def _naive_utc(s) -> str | None:
    """GDACS and Copernicus give times without a zone; both publish in UTC."""
    if not s:
        return None
    s = str(s).strip().replace(" ", "T")
    m = re.match(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?)", s)
    if not m:
        return None
    t = m.group(1)
    return (t if m.group(2) else t + ":00") + "Z"


# What a parser can raise on an answer it cannot read: a body that is not JSON, or JSON of another shape (a list or
# null where an object is expected, a record that is null). One source's odd answer is that source's failure.
PARSE_ERRORS = (ValueError, KeyError, TypeError, AttributeError, IndexError)


def json_doc(body: bytes, key: str) -> dict:
    """A JSON answer that holds its list of records under `key`. Without that list (an empty object, an error page
    in JSON) the feed is broken, not quiet: ValueError, which each collector reports as a parse failure."""
    doc = json.loads(body)
    if not isinstance(doc, dict) or not isinstance(doc.get(key), list):
        raise ValueError(f"no {key} list in the answer")
    return doc


def country_of(lon: float, lat: float) -> list[str]:
    cc = country_at(lat, lon)
    return [cc] if cc else []


# ---- USGS -------------------------------------------------------------------------------------------------------
def parse_usgs(doc: dict) -> list[dict]:
    out = []
    for f in doc.get("features", []):
        p, g = f.get("properties") or {}, f.get("geometry") or {}
        c = g.get("coordinates") or []
        if len(c) < 2 or p.get("mag") is None:
            continue
        ids = [i for i in str(p.get("ids") or "").split(",") if i]   # every id of the event; the order is not by age
        out.append({"id": f.get("id"), "ids": ids, "mag": round(float(p["mag"]), 1), "place": p.get("place") or "",
                    "time": _iso_ms(p.get("time")), "updated": _iso_ms(p.get("updated")), "alert": p.get("alert"),
                    "tsunami": bool(p.get("tsunami")), "sig": p.get("sig"), "url": p.get("url"),
                    "depth_km": round(float(c[2]), 1) if len(c) > 2 and c[2] is not None else None,
                    "lon": round(float(c[0]), 3), "lat": round(float(c[1]), 3),
                    "countries": country_of(float(c[0]), float(c[1]))})
    return out


def collect_usgs(old, fetch=fetch_or_none):
    body, err = fetch(USGS_URL, 40)
    if body is None:
        return old or [], err
    try:
        doc = json_doc(body, "features")
        quakes = parse_usgs(doc)
    except PARSE_ERRORS as e:
        return old or [], f"parse: {type(e).__name__}: {e}"
    if not doc["features"] and old:
        # The week's M4.5+ feed is never empty in practice: an empty answer after a copy with quakes is a broken
        # answer, not an all clear, so the last good copy is kept (and counts as not read) rather than every
        # earthquake ending at once.
        return old, "USGS answered no earthquakes (features: []); the last good copy is kept"
    return quakes, None


# ---- GDACS ------------------------------------------------------------------------------------------------------
def gdacs_urls(now: datetime) -> list[str]:
    frm, to = (now - timedelta(days=14)).strftime("%Y-%m-%d"), now.strftime("%Y-%m-%d")
    base = f"{GDACS_API}?fromdate={frm}&todate={to}"
    # GDACS returns at most 100 events a query. Every orange or red alert first; then green cyclones, floods,
    # volcanoes and droughts (green earthquakes are left to USGS, green wildfires number in the hundreds).
    return [f"{base}&eventlist=EQ;TC;FL;VO;DR;WF&alertlevel=Orange;Red",
            f"{base}&eventlist=TC;FL;VO;DR&alertlevel=Green"]


def _unmojibake(text: str) -> str:
    """GDACS sometimes sends UTF-8 read as Latin-1 ("TÃ¼rkiye"); undo it, for the text shown and for the country lookup."""
    if "Ã" not in text and "Â" not in text:
        return text
    try:
        return text.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return text


def gdacs_countries(named: str | None, lon: float, lat: float) -> list[str]:
    """ISO codes for every country a GDACS event names, with the country under its own point first.

    GDACS gives one point per event but a comma-separated list of the countries it affects ("Burundi, Democratic
    Republic of Congo, ..., Uganda" for a drought that spans 13). A name is tried alone and then joined with the next
    one or two parts, for the few that hold a comma themselves ("Korea, Republic of"). A name the kit does not know is
    left out; the full text stays in measures.name."""
    out = []
    here = country_of(lon, lat)
    parts = [_unmojibake(x).strip() for x in (named or "").split(",")]
    parts = [x for x in parts if x]
    i = 0
    while i < len(parts):
        for n in (3, 2, 1):
            cc = name_to_iso(", ".join(parts[i:i + n])) if i + n <= len(parts) else None
            if cc:
                out.append(cc)
                i += n
                break
        else:
            i += 1
    return list(dict.fromkeys(here + out))


def parse_gdacs(doc: dict) -> list[dict]:
    out = []
    for f in doc.get("features", []):
        p, g = f.get("properties") or {}, f.get("geometry") or {}
        c = g.get("coordinates") or []
        if g.get("type") != "Point" or len(c) < 2:
            continue
        urls = p.get("url") or {}
        sev = p.get("severitydata") or {}
        out.append({"id": f"{p.get('eventtype')}-{p.get('eventid')}", "type": p.get("eventtype"),
                    "kind": GDACS_TYPES.get(p.get("eventtype"), p.get("eventtype")),
                    "episode": p.get("episodeid"), "name": " ".join(_unmojibake(p.get("name") or p.get("eventname") or "").split()),
                    # alertlevel is the event's highest alert so far; episodealertlevel is the latest episode's
                    "alert": (p.get("alertlevel") or "").lower() or None, "score": p.get("alertscore"),
                    "latest_alert": (p.get("episodealertlevel") or "").lower() or None,
                    "severity_value": sev.get("severity"), "severity_unit": sev.get("severityunit"),
                    "from": _naive_utc(p.get("fromdate")), "to": _naive_utc(p.get("todate")),
                    "current": str(p.get("iscurrent")).lower() == "true", "country": _unmojibake(p.get("country") or "") or None,
                    "severity": _unmojibake(sev.get("severitytext") or "") or None, "report": urls.get("report") if isinstance(urls, dict) else None,
                    "lon": round(float(c[0]), 3), "lat": round(float(c[1]), 3),
                    "countries": gdacs_countries(p.get("country"), float(c[0]), float(c[1]))})
    return out


GDACS_RSS = "https://www.gdacs.org/xml/rss.xml"
_GDACS_NS = "{http://www.gdacs.org}"
# Hazards whose <gdacs:population> is GDACS's model estimate of the people in a hazard band. Floods carry reported
# deaths and displaced people there instead (not a model figure); droughts and volcanoes carry none.
GDACS_EXPOSED = ("EQ", "TC", "WF")


def parse_gdacs_exposure(body: bytes) -> dict:
    """GDACS's RSS feed gives each event's population estimate in <gdacs:population unit value>text</...>, which
    the JSON event list does not. Returns {"TC-1001353": {"people", "band", "text"}, ...} for GDACS_EXPOSED only.

    Earthquakes: people in the shaking band GDACS names (unit "in MMI>=III", "in MMI I"). Cyclones: people in
    Category 1 (120 km/h) or stronger wind (unit "Pop74"), and in tropical-storm wind when the text gives it.
    Wildfires: people in the burned area."""
    root = ET.fromstring(body)
    out = {}
    for it in root.iter("item"):
        t = (it.findtext(_GDACS_NS + "eventtype") or "").strip()
        eid = (it.findtext(_GDACS_NS + "eventid") or "").strip()
        pop = it.find(_GDACS_NS + "population")
        if t not in GDACS_EXPOSED or not eid or pop is None:
            continue
        try:
            people = int(float(pop.get("value")))
        except (TypeError, ValueError):
            continue
        unit, text = (pop.get("unit") or "").strip(), " ".join((pop.text or "").split())
        x = {"people": people, "text": text}
        if t == "EQ":
            x["band"] = re.sub(r"^in\s+", "", unit) or None
            if not text or not x["band"] or x["band"].endswith("-"):
                continue   # unit "MMI -" with no text: GDACS has no estimate for this one yet (EQ-1581813, 10 Dec 2026)
        elif t == "TC":
            x["band"] = "wind of Category 1 (120 km/h) or stronger"
            m = re.search(r"\((\d+) in Tropical Storm\)", text)
            if m:
                x["tropical_storm_people"] = int(m.group(1))
        else:
            x["band"] = "burned area"
        out[f"{t}-{eid}"] = x
    return out


def collect_gdacs(old, now: datetime | None = None, fetch=fetch_or_none):
    now = now or datetime.now(timezone.utc)
    events, errors, empty = {}, [], 0
    urls = gdacs_urls(now)
    for url in urls:
        body, err = fetch(url, 60)
        if body is None:
            errors.append(err)
            continue
        if not body.strip():
            empty += 1
            continue  # GDACS answers an empty body when nothing matches (no orange or red wildfires): none, not a failure
        try:
            for e in parse_gdacs(json_doc(body, "features")):
                events[e["id"]] = e
        except PARSE_ERRORS as e:
            errors.append(f"parse: {type(e).__name__}: {e}")
    if errors and not events:
        return old or [], "; ".join(errors)
    if empty == len(urls) and old:
        # Every query empty while the last copy held events is a broken answer, not an all clear: keep that copy
        # (it counts as not read) rather than ending every open event at once.
        return old, "every GDACS query answered empty; the last good copy is kept"
    if events:
        # Exposure estimates come from GDACS's RSS feed. Without it the events still stand, with no estimate; the
        # error names it, and the lane still counts as read.
        body, err = fetch(GDACS_RSS, 60)
        try:
            exp = parse_gdacs_exposure(body) if body is not None else None
        except (ET.ParseError, *PARSE_ERRORS) as e:
            exp, err = None, f"parse: {type(e).__name__}: {e}"
        if exp is None:
            errors.append(f"exposure (RSS): {err}")
        else:
            for k, e in events.items():
                if k in exp:
                    e["exposure"] = exp[k]
    return sorted(events.values(), key=lambda e: e["from"] or "", reverse=True), ("; ".join(errors) or None)


# ---- NHC --------------------------------------------------------------------------------------------------------
KT_PER_MPH = 0.868976


def _nhc_movement(s: dict) -> str | None:
    """"280 at 10 kt", or None when NHC gives no direction or speed. NHC's JSON states movementSpeed in miles per hour
    and intensity in knots (its JSON File Reference, nhc.noaa.gov/productexamples)."""
    try:
        return f"{float(s.get('movementDir')):.0f} at {float(s.get('movementSpeed')) * KT_PER_MPH:.0f} kt"
    except (TypeError, ValueError):
        return None


def parse_nhc(doc: dict) -> list[dict]:
    out = []
    for s in doc.get("activeStorms", []):
        try:
            lat, lon = float(s.get("latitudeNumeric")), float(s.get("longitudeNumeric"))
        except (TypeError, ValueError):
            continue
        adv = s.get("publicAdvisory") or {}
        out.append({"id": s.get("id"), "name": s.get("name"), "classification": s.get("classification"),
                    "intensity_kt": s.get("intensity"), "pressure_mb": s.get("pressure"),
                    "movement": _nhc_movement(s),
                    "updated": _naive_utc(s.get("lastUpdate")) if s.get("lastUpdate") else None,
                    "advisory": adv.get("url") if isinstance(adv, dict) else None,
                    "lon": round(lon, 2), "lat": round(lat, 2)})
    return out


def collect_nhc(old, fetch=fetch_or_none):
    body, err = fetch(NHC_URL, 40)
    if body is None:
        return old or [], err
    try:
        return parse_nhc(json_doc(body, "activeStorms")), None
    except PARSE_ERRORS as e:
        return old or [], f"parse: {type(e).__name__}: {e}"


# ---- Copernicus EMS -----------------------------------------------------------------------------------------------
_NAMES = None


def name_to_iso(name: str) -> str | None:
    global _NAMES
    if _NAMES is None:
        from pathlib import Path
        p = Path(geo.__file__).resolve().parents[2] / "geo" / "countries.json"
        _NAMES = {c["name"].lower(): c["cc"] for c in json.loads(p.read_text(encoding="utf-8"))["countries"] if c.get("name")}
        _NAMES.update({"czech republic": "CZ", "czechia": "CZ", "bosnia and herzegovina": "BA", "united kingdom": "GB",
                       "democratic republic of the congo": "CD", "republic of the congo": "CG", "congo": "CG", "türkiye": "TR",
                       "turkey": "TR", "north macedonia": "MK", "russia": "RU", "south sudan": "SS",
                       # GDACS's spellings; the kit has no code for French Guiana and puts it in France
                       "bosnia & herzegovina": "BA", "democratic republic of congo": "CD", "republic of congo": "CG", "islamic republic of iran": "IR",
                       "united states": "US", "french guiana": "FR"})
    return iso(_NAMES.get((name or "").strip().lower()))


def parse_cems(doc: dict) -> list[dict]:
    out = []
    for r in doc.get("results", []):
        m = re.match(r"POINT\s*\(\s*([-\d.]+)\s+([-\d.]+)\s*\)", r.get("centroid") or "")
        countries = r.get("countries")
        if isinstance(countries, str):  # "['Spain']"
            countries = re.findall(r"'([^']+)'", countries)
        out.append({"code": r.get("code"), "name": r.get("name"), "category": r.get("category"),
                    "event": _naive_utc(r.get("eventTime")), "activated": _naive_utc(r.get("activationTime")),
                    "updated": _naive_utc(r.get("lastUpdate")), "closed": str(r.get("closed")).lower() == "true",
                    "products": r.get("n_products"), "countries": [c for c in (name_to_iso(n) for n in countries or []) if c],
                    "lon": round(float(m.group(1)), 3) if m else None, "lat": round(float(m.group(2)), 3) if m else None})
    return out


def collect_cems(old, fetch=fetch_or_none):
    body, err = fetch(CEMS_URL, 40)
    if body is None:
        return old or [], err
    try:
        return parse_cems(json_doc(body, "results")), None
    except PARSE_ERRORS as e:
        return old or [], f"parse: {type(e).__name__}: {e}"


def collect_all(prev: dict, when: str | None = None) -> dict:
    """{'usgs': (records, err), ...}; FIRMS gives one payload of cells rather than a list of records."""
    from . import drought, emsc, firms, meteoalarm, nifc, nrc, tsunami, volcanoes, weather
    now = datetime.now(timezone.utc)
    return {"usgs": collect_usgs(prev.get("usgs")), "gdacs": collect_gdacs(prev.get("gdacs"), now),
            "nhc": collect_nhc(prev.get("nhc")), "cems": collect_cems(prev.get("cems")),
            "firms": firms.collect_firms(prev.get("firms"), now),
            "usgs_volcano": volcanoes.collect_usgs(prev.get("usgs_volcano")),
            "nws": weather.collect_nws(prev.get("nws")), "spc": weather.collect_spc(prev.get("spc")),
            "tsunami": tsunami.collect(prev.get("tsunami"), now), "usdm": drought.collect(prev.get("usdm"), now),
            "meteoalarm": meteoalarm.collect(prev.get("meteoalarm"), now),
            "emsc": emsc.collect(prev.get("emsc"), now), "nifc": nifc.collect(prev.get("nifc"), now),
            "nrc_events": nrc.collect_events(prev.get("nrc_events"), now),
            "nrc_status": nrc.collect_status(prev.get("nrc_status"), now),
            "when": when or now_utc()}
