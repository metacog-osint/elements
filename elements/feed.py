"""Elements' feed in contract v2 (tic-feed/2). Every item is a measurement (kind observation) of what an authority
published, with its own alert ladder as response_stage (pager:*, gdacs:*, cems:*). An alert above the bottom rung
(PAGER yellow or worse, GDACS orange or red) is an anomaly against that ladder's baseline. Each item passes the
doctrine kit's linter or is dropped and listed."""
import gzip
import json
import re
from datetime import date, datetime, timedelta, timezone
from functools import cache

from .common import ROOT, country_name, country_point  # first: puts the doctrine kit on sys.path
from tic_doctrine import CONTRACT, __version__ as KIT, contract, geo, registers, vocab  # noqa: E402
from . import rev21  # noqa: E402

METHOD = "elements-feed-1.4"
CEMS_DAYS = 60
SRC = {
    "usgs": {"id": "usgs-earthquakes", "publisher": "US Geological Survey", "licence": "US public domain", "grade": "A1",
             "independence_group": "usgs", "source_type": "official measurement",
             "descriptor": "Earthquake origin, magnitude and PAGER impact alert (ComCat summary feed)"},
    "gdacs": {"id": "gdacs", "publisher": "GDACS (EC Joint Research Centre and UN OCHA)",
              "licence": "No reuse grant stated (GDACS disclaimer and terms of use, read 30 Dec 2026); credited", "grade": "A2",
              "independence_group": "gdacs", "source_type": "automated alert",
              "descriptor": "Global Disaster Alert and Coordination System alert, computed from hazard models"},
    "nhc": {"id": "nhc", "publisher": "NOAA National Hurricane Center", "url": "https://www.nhc.noaa.gov/",
            "licence": "US public domain", "grade": "A1", "independence_group": "noaa", "source_type": "official forecast centre",
            "descriptor": "Active tropical cyclone position and intensity"},
    "cems": {"id": "copernicus-ems", "publisher": "Copernicus Emergency Management Service (European Union)",
             "url": "https://rapidmapping.emergency.copernicus.eu/", "licence": "Copernicus: free and open, with attribution (© European Union)",
             "grade": "A1", "independence_group": "copernicus", "source_type": "official activation",
             "descriptor": "Rapid-mapping activation: an authority asked the EU to map a disaster"},
    "firms": {"id": "nasa-firms", "publisher": "NASA FIRMS (LANCE, Earth Science Data and Information System)",
              "url": "https://firms.modaps.eosdis.nasa.gov/", "licence": "NASA open data, with acknowledgement of LANCE FIRMS",
              "grade": "A2", "independence_group": "nasa", "source_type": "satellite detection",
              "descriptor": "VIIRS active fire and thermal-anomaly detections (NOAA-20, NOAA-21, Suomi-NPP)"},
}
SRC["usgs_volcano"] = {"id": "usgs-volcanoes", "publisher": "USGS Volcano Hazards Program", "licence": "US public domain",
                       "grade": "A1", "independence_group": "usgs", "source_type": "official alert",
                       "descriptor": "Volcano alert level and aviation colour code from the responsible USGS observatory"}
SRC["nws"] = {"id": "nws-alerts", "publisher": "NOAA National Weather Service", "url": "https://www.weather.gov/",
              "licence": "US public domain", "grade": "A1", "independence_group": "noaa", "source_type": "official warning",
              "descriptor": "CAP alert (warning, watch or advisory) rated Severe or Extreme, from api.weather.gov"}
SRC["spc"] = {"id": "spc-outlook", "publisher": "NOAA Storm Prediction Center", "url": "https://www.spc.noaa.gov/",
              "licence": "US public domain", "grade": "A1", "independence_group": "noaa", "source_type": "official forecast",
              "descriptor": "Day 1 categorical convective outlook (risk of organised severe thunderstorms)"}
SRC["tsunami"] = {"id": "noaa-tsunami", "publisher": "NOAA tsunami warning centres (NTWC, PTWC)", "url": "https://www.tsunami.gov/",
                  "licence": "US public domain", "grade": "A1", "independence_group": "noaa", "source_type": "official warning",
                  "descriptor": "Tsunami message (CAP): information statement, threat message, watch, advisory or warning"}
SRC["usdm"] = {"id": "us-drought-monitor", "publisher": "US Drought Monitor (NDMC University of Nebraska-Lincoln, USDA, NOAA, NASA)",
               "url": "https://droughtmonitor.unl.edu/", "licence": "Authorized for third-party use with attribution: data courtesy of NDMC, via https://droughtmonitor.unl.edu",
               "grade": "A2", "independence_group": "usdm", "source_type": "expert assessment",
               "descriptor": "Weekly drought categories D0 to D4, percent of US area (cumulative)"}
SRC["meteoalarm"] = {"id": "meteoalarm", "publisher": "MeteoAlarm (EUMETNET), from its members' national weather services",
                     "url": "https://meteoalarm.org/", "licence": "CC BY 4.0 (feeds.meteoalarm.org)", "grade": "A1",
                     "independence_group": "eumetnet", "source_type": "official warning",
                     "descriptor": "National weather service warning (CAP) with MeteoAlarm's awareness level and type"}
SRC["emsc"] = {"id": "emsc", "publisher": "European-Mediterranean Seismological Centre (EMSC)", "url": "https://www.seismicportal.eu/",
               "licence": "CC BY 4.0", "grade": "A1", "independence_group": "emsc", "source_type": "official measurement",
               "descriptor": "Earthquake origin and magnitude (seismicportal.eu FDSN event service)"}
SRC["nifc"] = {"id": "nifc-wfigs", "publisher": "National Interagency Fire Center (WFIGS)", "url": "https://data-nifc.opendata.arcgis.com/",
               "licence": "No licence stated (not verified); US interagency incident data, credited", "grade": "A2",
               "independence_group": "nifc", "source_type": "official incident report",
               "descriptor": "Wildfire incident: size, containment, county and state"}
SRC["nrc_events"] = {"id": "nrc-events", "publisher": "US Nuclear Regulatory Commission (NRC) Operations Center",
                     "url": "https://www.nrc.gov/documents-reports/document-collections/events-reports-associated-with/"
                            "event-notification-reports",
                     "licence": "US Government work, not subject to copyright (NRC site disclaimer, read 25 Nov 2026)",
                     "grade": "B2", "independence_group": "nrc", "source_type": "regulator's record of licensee reports",
                     "descriptor": "Event Notification Report: a licensee's report to the NRC Operations Center, with the "
                                   "emergency class it declared (published unevaluated)"}
SRC["nrc_status"] = {"id": "nrc-reactor-status", "publisher": "US Nuclear Regulatory Commission (NRC)",
                     "url": "https://www.nrc.gov/documents-reports/document-collections/events-reports-associated-with/"
                            "power-reactor-status-reports",
                     "licence": "US Government work, not subject to copyright (NRC site disclaimer, read 25 Nov 2026)",
                     "grade": "B2", "independence_group": "nrc", "source_type": "regulator's record of licensee reports",
                     "descriptor": "Power Reactor Status Report: each unit's power as a percentage of full, reported by "
                                   "the licensee between 4 and 8 a.m. Eastern (unevaluated)"}
SRC["swx"] = {"id": "noaa-swpc", "lane": "noisefloor-swx",
              "publisher": "NOAA Space Weather Prediction Center, as collected in Noisefloor's space weather file",
              "url": "https://www.spaceweather.gov/", "licence": "US public domain", "grade": "A2",
              "independence_group": "noaa", "source_type": "official measurement",
              "descriptor": "NOAA Space Weather Scales (G geomagnetic storms, S solar radiation storms, R radio "
                            "blackouts), read from Noisefloor's published file (contract nf-swx/1)"}
SWX_PAGE = "https://elements.theintelligence.company/#sec-space"   # the page's Space section
SWX_LANE = "noisefloor-swx"
SWX_CAUGHT_DAYS = 3   # a storm that began and ended between two runs is logged when it ended this recently: the
                      # history log forgets ended ids after 4 days, and data/swx.json keeps events for 30
NEIC = "NEIC"        # USGS's National Earthquake Information Center: an EMSC event carrying its solution is not independent
FIRE_ACRES_MIN = 100  # a wildfire needs this size to get a feed item (the map shows every one)
FIRE_MIN = 10  # a country needs this many detections in 24 hours to get a feed item (the map shows every cell)
FIRE_BASE_DAYS = 28  # a country's fire baseline: the median of its daily detections over the past 28 complete UTC days
FIRE_BASE_MIN = 14   # routine until the baseline holds this many days
FIRE_MULT = 3        # anomaly at 3 times the baseline median...
FIRE_FLOOR = 50      # ...and at least this many detections in 24 hours...
FIRE_CLIM_PCT = 95   # ...and above this percentile of the country's detections in the same calendar window of earlier
FIRE_CLIM_WIN = 15   # years (this many days either side of the date) in catalog/firms_climatology.json.gz...
FIRE_CLIM_YEARS = 3  # ...once at least this many earlier years hold that window
FIRE_CLIM_SATS = 2   # the archive is NOAA-20 alone; the live count is NOAA-20 and NOAA-21
FIRE_KEEP = 5  # a country item already open in the history state stays while it has this many, so it does not
               # end and reopen each time its count crosses FIRE_MIN
TSUNAMI_WORDS = {"information": "information statement", "threat": "threat message", "watch": "watch",
                 "advisory": "advisory", "warning": "warning"}
MONTHS3 = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _day(iso: str) -> str:
    y, m, d = iso[:10].split("-")
    return f"{int(d)} {MONTHS3[int(m) - 1]} {y}"


def _tidy_place(s: str) -> str:
    s = " ".join((s or "").split())
    return s.title() if s.isupper() else s


TSUNAMI_SAME_S = 120     # a centre's later message may restate the origin time by a few seconds...
TSUNAMI_SAME_DEG = 2.0   # ...and the epicentre by a fraction of a degree: within both, it is the same earthquake


def _same_quake(a: dict, b: dict) -> bool:
    """True when two messages from one centre describe the same earthquake, though their origin times differ."""
    if a.get("centre") != b.get("centre") or not a.get("origin") or not b.get("origin"):
        return False
    try:
        gap = abs((datetime.fromisoformat(a["origin"].replace("Z", "+00:00"))
                   - datetime.fromisoformat(b["origin"].replace("Z", "+00:00"))).total_seconds())
    except ValueError:
        return False
    if gap > TSUNAMI_SAME_S:
        return False
    if None in (a.get("lat"), a.get("lon"), b.get("lat"), b.get("lon")):
        return True
    dlon = abs(a["lon"] - b["lon"])
    return abs(a["lat"] - b["lat"]) <= TSUNAMI_SAME_DEG and min(dlon, 360 - dlon) <= TSUNAMI_SAME_DEG


def _tsunami_items(d: dict, now: datetime) -> list[dict]:
    """Messages from the last 7 days, one per centre and earthquake. Anything above an information statement is an
    anomaly against the warning centres' own scale. A record is keyed by the origin time, so when a centre revises
    that time its later message (often the cancellation) lands in a second record: the earlier one is then left out
    here, or a cancelled warning would stay current for a week. data/tsunami.json keeps both."""
    from .tsunami import CENTRE_NAMES, SHOW_DAYS
    out = []
    f = (d.get("tsunami") or {}).get("fetched_at") or now.strftime("%Y-%m-%dT%H:%M:%SZ")
    since = (now - timedelta(days=SHOW_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    records = (d.get("tsunami") or {}).get("records") or []
    for r in records:
        if (r.get("sent") or "") < since:
            continue
        if any(o is not r and (o.get("sent") or "") > (r.get("sent") or "") and _same_quake(r, o) for o in records):
            continue
        hot = r["level"] != "information"
        mag = f"preliminary M{r['magnitude']:.1f} " if r.get("magnitude") is not None else ""
        place = _tidy_place(r.get("location"))
        late = None
        if r.get("origin") and r.get("sent"):
            gap = (datetime.fromisoformat(r["sent"].replace("Z", "+00:00"))
                   - datetime.fromisoformat(r["origin"].replace("Z", "+00:00"))).total_seconds() / 3600
            if gap > 6:
                late = f"The message gives an origin {gap:.0f} hours before it was sent; the centre's date may be wrong."
        p = {**_base(f), "id": f"elements:tsunami:{r['id']}",
             "title": f"Tsunami {TSUNAMI_WORDS.get(r['level'], r['level'])} ({r['centre']}): {mag}{place}".strip(),
             "tier": "anomaly" if hot else "routine", "data_as_of": r.get("sent") or f, "countries": r.get("countries") or [],
             "requirement_ids": ["EL-PIR-8"], "sources": [{**SRC["tsunami"], "url": r.get("url") or SRC["tsunami"]["url"], "accessed_at": f}],
             "link": r.get("url"),
             "measures": {"centre": CENTRE_NAMES.get(r["centre"], r["centre"]), "event": r.get("event"), "level": r["level"],
                          "message_type": r.get("msg_type"), "severity": r.get("severity"), "headline": r.get("headline"),
                          "location": place, "magnitude": r.get("magnitude"), "magnitude_type": r.get("magnitude_type"),
                          "origin": r.get("origin"), "depth_km": r.get("depth_km"), "origin_note": late}}
        if hot:
            p["baseline_ref"] = {"id": "tsunami-message-levels", "type": "fixed", "version": "1",
                                 "window": "NOAA tsunami messages: information statement, threat message, watch, advisory, warning"}
        g = _pt(r.get("lon"), r.get("lat"))
        if g is None:
            p.update({"precision_class": "none", "visual": {"type": "page", "url": r.get("url") or SRC["tsunami"]["url"]}})
        out.append({"type": "Feature", "geometry": g, "properties": p})
    return out


def _wildfire_items(d: dict, now: datetime) -> list[dict]:
    """NIFC wildfires of 100 acres or more that are still being fought or are new."""
    out = []
    f = (d.get("nifc") or {}).get("fetched_at") or now.strftime("%Y-%m-%dT%H:%M:%SZ")
    for w in (d.get("nifc") or {}).get("records") or []:
        if w["acres"] < FIRE_ACRES_MIN:
            continue
        name = w["name"] if w["name"].lower().endswith(("fire", "complex")) else f"{w['name']} Fire"
        where = ", ".join(x for x in (f"{w['county']} County" if w.get("county") else None, w.get("state")) if x)
        held = f"{w['contained']}% contained" if w.get("contained") is not None else "containment not reported"
        p = {**_base(f), "id": f"elements:nifc:{(w['id'] or '').strip('{}').lower()}",
             "title": f"{name}, {where}: {w['acres']:,.0f} acres, {held} (NIFC)",
             "tier": "routine", "data_as_of": w.get("updated") or w.get("discovered") or f, "countries": ["US"],
             "requirement_ids": ["EL-PIR-10"], "sources": [{**SRC["nifc"], "accessed_at": f}], "link": SRC["nifc"]["url"],
             "measures": {"name": w["name"], "acres": w["acres"], "percent_contained": w.get("contained"),
                          "discovered": w.get("discovered"), "state": w.get("state"), "county": w.get("county"),
                          "cause": w.get("cause"), "complexity": w.get("complexity")}}
        out.append({"type": "Feature", "geometry": _pt(w["lon"], w["lat"]), "properties": p})
    return out


def _nrc_place(p: dict, row, county, state: str | None, page: str):
    """A reactor's own point (FEMA's location of the unit), else the county's Census internal point, else the state
    alone with no geometry."""
    if row:
        p["measures"]["placed"] = "the unit's location (FEMA, catalog/us_reactors.json)"
        if row[2]:
            p["subdivisions"] = [f"US-{row[2]}"]   # the catalog's state: a river-bank site can fall outside a 1:10m outline
        return _pt(row[1], row[0])
    if county:
        p["precision_class"] = "approximate"
        p["measures"]["placed"] = "the county's Census internal point"
        return _pt(county[1], county[0])
    p.update({"precision_class": "admin1" if state else "none", "visual": {"type": "page", "url": page}})
    if state:
        p["subdivisions"] = [f"US-{state}"]
    p["measures"]["placed"] = None
    return None


def _nrc_event_items(d: dict, now: datetime) -> list[dict]:
    """NRC event notifications for power reactors and fuel cycle facilities from the last 7 days. One declared
    emergency class (Unusual Event, Alert, Site Area Emergency, General Emergency) is an anomaly against the NRC's own
    scale for 72 hours from its notification (or from the run that saw a later report raise it), unless the report
    was retracted; a Non Emergency report is routine. No kit ladder for the NRC's classes yet, so no response_stage."""
    from . import nrc
    out = []
    f = (d.get("nrc_events") or {}).get("fetched_at") or now.strftime("%Y-%m-%dT%H:%M:%SZ")
    since = (now - timedelta(days=nrc.SHOW_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    hold = (now - timedelta(hours=nrc.HOLD_HOURS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    for e in (d.get("nrc_events") or {}).get("records") or []:
        if e.get("type") not in nrc.FEED_TYPES or (e.get("notified") or "") < since:
            continue
        level, cls, state = e.get("level"), e.get("emergency_class") or "emergency class not given", e.get("state")
        changed = e.get("raised_at") or e.get("notified") or ""
        hot = isinstance(level, int) and level >= 1 and not e.get("retracted") and changed >= hold
        unit, row = nrc.place_unit(e.get("facility") or "", e.get("units") or [], state) \
            if e.get("type") == "Power Reactor" else (None, None)
        name = e.get("facility") or e.get("licensee") or "facility not named"
        name = _tidy_place(name)
        if unit and len(e.get("units") or []) > 1:
            site = re.sub(r"\s+\d+$", "", unit)
            where = f"{site} units {' and '.join(e['units'])}"
        else:
            where = unit or name
        where = f"{where} ({state})" if state else where
        head = nrc.sentence(e.get("headline")) or "no headline"
        if isinstance(level, int) and level >= 1:
            rest = re.sub(rf"^{re.escape(cls)}\s*(declared)?\s*[-:]?\s*", "", head, flags=re.I) or head
            ended = ", since reported terminated" if e.get("terminated") else ""
            title = f"{cls} declared at {where}: {rest[:1].upper() + rest[1:]} (NRC event {e['number']}{ended})"
        else:
            title = f"{where}: {head} (NRC event {e['number']}, {cls.lower().replace('non emergency', 'non-emergency')} report)"
        if e.get("retracted"):
            title += ", retracted"
        asof = e.get("notified") or f
        dap = None
        if e.get("updated_on") and e["updated_on"] > asof[:10]:
            asof, dap = f"{e['updated_on']}T00:00:00Z", "day"     # the NRC gives a later update's day, not its time
        scrams = [u["unit"] for u in e.get("unit_info") or [] if (u.get("scram_code") or "N").upper() not in ("N", "")]
        p = {**_base(f), "id": f"elements:nrc-event:{e['number']}", "title": title,
             "tier": "anomaly" if hot else "routine", "data_as_of": _not_after(asof, f), "countries": ["US"],
             "requirement_ids": ["EL-PIR-12"], "sources": [{**SRC["nrc_events"], "url": e["url"], "accessed_at": f}],
             "link": e["url"],
             "measures": {"event_number": e["number"], "facility_type": e.get("type"), "facility": e.get("facility"),
                          "licensee": e.get("licensee"), "unit": unit, "units": e.get("units") or [], "state": state,
                          "region": e.get("region"), "county": e.get("county"), "emergency_class": e.get("emergency_class"),
                          "emergency_level": level, "class_code": e.get("class_code"), "cfr": e.get("cfr"),
                          "notified": e.get("notified"), "event_time": e.get("event_time"),
                          "last_update_date": e.get("updated_on"), "headline": head, "retracted": bool(e.get("retracted")),
                          "text_reports_termination": bool(e.get("terminated")), "updates": e.get("updates") or 0,
                          "scram_units": scrams, "unit_info": e.get("unit_info") or [], "raised_at": e.get("raised_at"),
                          "report_date": e.get("report"),
                          "note": "A licensee's report to the NRC, published unevaluated; the NRC's text is at the link"}}
        if dap:
            p["data_as_of_precision"] = dap
        if hot:
            p["baseline_ref"] = {"id": "nrc-emergency-classes", "type": "fixed", "version": "1",
                                 "window": "NRC emergency classes: Non Emergency, Unusual Event, Alert, Site Area "
                                           "Emergency, General Emergency"}
        g = _nrc_place(p, row, None if row else nrc.county_point(e.get("county"), state), state, e["url"])
        out.append({"type": "Feature", "geometry": g, "properties": p})
    return out


def _nrc_status_items(d: dict, now: datetime) -> list[dict]:
    """The NRC's daily power reactor status: one item per unit below 100% or just changed, as the NRC's numbers, and
    one count for the US. A unit that fell to 0% from 20% or more is a shutdown while it stays at 0%; it is an anomaly while that fall is
    within 72 hours and the unit is still at 0%, against the unit's own earlier day pairs (at least 7, flagged on 5% or
    fewer). No cause is given or implied: the report gives none."""
    from . import nrc
    recs = (d.get("nrc_status") or {}).get("records") or []
    if not recs:
        return []
    f = (d.get("nrc_status") or {}).get("fetched_at") or now.strftime("%Y-%m-%dT%H:%M:%SZ")
    cat = nrc.catalog()["units"]
    out = []
    for a in nrc.assess(recs, now):
        day = a["date"]
        page = nrc.STATUS_PAGE.format(year=day[:4], ymd=day.replace("-", ""))
        if a["changed_on"] == day:
            how = "up" if a["change"] > 0 else "down"
            title = f"{a['unit']}: {a['power']}% power on {_day(day)}, {how} from {a['power_before']}% the report before"
        elif a["changed_on"]:
            title = (f"{a['unit']}: {a['power']}% power on {_day(day)}, at that level since {_day(a['changed_on'])} "
                     f"(from {a['power_before']}%)")
        else:
            title = f"{a['unit']}: {a['power']}% power on {_day(day)}, the same since at least {_day(a['at_power_since'])}"
        note = None
        if a["shutdown"] and not a["anomaly"]:
            note = ("fewer than %d earlier day pairs to compare with" % nrc.BASELINE_MIN
                    if a["baseline_pairs"] < nrc.BASELINE_MIN else
                    "the unit's earlier day pairs show such drops on more than 5% of them"
                    if (a["flag_rate"] or 0) > nrc.FLAG_RATE_CAP else "the drop was reported more than 72 hours ago")
        row = cat.get(a["unit"])
        p = {**_base(f), "id": f"elements:nrc-reactor:{_slug(a['unit'])}", "title": title + " (NRC daily status)",
             "tier": "anomaly" if a["anomaly"] else "routine", "data_as_of": f"{day}T00:00:00Z",
             "data_as_of_precision": "day", "countries": ["US"], "requirement_ids": ["EL-PIR-13"],
             "sources": [{**SRC["nrc_status"], "url": page, "accessed_at": f}], "link": page,
             "measures": {"unit": a["unit"], "plant": row[5] if row else None, "state": row[2] if row else None,
                          "report_date": day, "power_percent": a["power"], "previous_report_date": a["previous_date"],
                          "previous_power_percent": a["previous_power"], "changed_on": a["changed_on"],
                          "power_before_change": a["power_before"], "change_points": a["change"],
                          "at_this_power_since": a["at_power_since"], "reports_at_this_power": a["reports_at_power"],
                          "shutdown": a["shutdown"], "baseline_pairs": a["baseline_pairs"],
                          "baseline_shutdowns": a["baseline_shutdowns"], "baseline_at_or_below": a["baseline_at_or_below"],
                          "not_an_anomaly_because": note,
                          "note": "As the licensee reported it to the NRC, unevaluated; the report gives no reason for a "
                                  "power level"}}
        if a["anomaly"]:
            p["baseline_ref"] = {"id": f"nrc-unit-day-pairs:{_slug(a['unit'])}", "type": "rolling", "version": "1",
                                 "window": f"the unit's {a['baseline_pairs']} earlier day-over-day pairs of the NRC's daily "
                                           f"status, a shutdown being 0% after {nrc.SHUTDOWN_FROM}% or more",
                                 "flag_rate": a["flag_rate"]}
        g = _nrc_place(p, row, None, row[2] if row else None, page)
        if g is None:
            p.update({"precision_class": "none", "visual": {"type": "page", "url": page}})
            p.pop("subdivisions", None)
        out.append({"type": "Feature", "geometry": g, "properties": p})
    s = nrc.summary(recs)
    day = s["date"]
    page = nrc.STATUS_PAGE.format(year=day[:4], ymd=day.replace("-", ""))
    lp = country_point("US")
    below = {u: v for u, v in sorted(recs[0]["units"].items()) if v < 100}
    p = {**_base(f), "id": "elements:nrc-reactor:us",
         "title": (f"NRC power reactor status, {_day(day)}: {s['full']} of {s['units']} units at 100%, "
                   f"{s['below']} below, {s['zero']} at 0%"),
         "tier": "routine", "data_as_of": f"{day}T00:00:00Z", "data_as_of_precision": "day", "countries": ["US"],
         "precision_class": "country", "requirement_ids": ["EL-PIR-13"],
         "sources": [{**SRC["nrc_status"], "url": page, "accessed_at": f}], "link": page,
         "measures": {"report_date": day, "units": s["units"], "at_100": s["full"], "below_100": s["below"], "at_0": s["zero"],
                      "units_below_100": below,
                      "note": "Every unit on the NRC's daily report, as the licensees reported them, unevaluated"}}
    out.append({"type": "Feature", "geometry": _pt(lp[1], lp[0]) if lp else None, "properties": p})
    if not lp:
        p.update({"precision_class": "none", "visual": {"type": "page", "url": page}})
    return out


def swx_item(e: dict, rec: dict, fetched: str) -> dict:
    """The feed item for one space weather event of data/swx.json (elements/swx.py): a storm on one of NOAA's three
    scales, with its start, its peak level so far and NOAA's own words for that level. The level is NOAA's
    classification, quoted. No geometry: these hazards have no point or outline the source gives (the page draws
    what NOAA's scale names, elements/swx_draw.py). An event that has ended carries its end as valid_until."""
    from . import swx
    scale, level = e["scale"], e["level_max"]
    words = swx.level_text(rec.get("scale_text") or swx.catalog_text(), scale, level) or {}
    name = f"{scale}{level}" + (f" ({words['descriptor']})" if words.get("descriptor") else "")
    as_of = min(x for x in (rec.get("noaa_updated") or rec.get("generated") or fetched, fetched) if x)
    if e.get("end"):
        as_of = min(as_of, e["end"]) if e["end"] >= e["start"] else as_of
    title = (f"{swx.HAZARD[scale]}: NOAA scale level {name}, "
             + (f"{_day(e['start'])}, {e['start'][11:16]} to {e['end'][11:16]} UTC"
                if e.get("end") and e["end"][:10] == e["start"][:10]
                else f"{_day(e['start'])} to {_day(e['end'])}" if e.get("end")
                else f"in progress since {_day(e['start'])}" if e.get("open")
                else f"from {_day(e['start'])}, end not given"))
    m = {"scale": scale, "level_max": level, "value_max": e.get("value_max"), "start": e["start"], "peak": e.get("peak"),
         "end": e.get("end"), "in_progress": bool(e.get("open")), "basis": e.get("basis"),
         "estimated": bool(e.get("estimated")), "noaa_descriptor": words.get("descriptor"),
         "noaa_measure": words.get("measure"), "noaa_effects": words.get("effects"),
         "note": "The level is NOAA's classification on its Space Weather Scales and the effects are NOAA's wording "
                 "for that level, not an Elements assessment. Start, peak and end are the times in Noisefloor's file"}
    if e.get("flux_max") is not None:
        m["flux_max"] = e["flux_max"]
    if e.get("estimated"):
        m["estimated_note"] = ("Noisefloor's file marks this storm as resting on a provisional NOAA value; the file "
                               "can stop listing it when the settled value comes in")
    if e.get("end_unknown"):
        m["end_note"] = "Noisefloor's file stopped listing this storm while it was in progress, so it has no end time"
    p = {**_base(fetched), "id": f"elements:swx:{e['id']}", "title": title, "tier": "routine", "data_as_of": as_of,
         "countries": [], "precision_class": "none", "visual": {"type": "page", "url": SWX_PAGE},
         "requirement_ids": ["EL-PIR-14"], "sources": [{**SRC["swx"], "accessed_at": fetched}], "link": SWX_PAGE,
         "measures": {k: v for k, v in m.items() if v is not None}}
    if e.get("end"):
        p["valid_until"] = e["end"]
    return {"type": "Feature", "geometry": None, "properties": p}


def _swx_items(d: dict, now: datetime) -> list[dict]:
    """One item per space weather storm in progress. A storm whose start the file's series does not reach
    (`start_truncated`) gets none: its start, and so its id, is not known. Forecasts, watches and warnings never
    become items. A finished storm leaves the feed; Noisefloor's own feed carries it from the next UTC day."""
    rec = (d.get("swx") or {}).get("records") or {}
    f = (d.get("swx") or {}).get("fetched_at") or now.strftime("%Y-%m-%dT%H:%M:%SZ")
    return [swx_item(e, rec, f) for e in _swx_events(rec) if e.get("open")]


def _swx_events(rec: dict) -> list[dict]:
    """The events of data/swx.json that can be items: on one of the three scales, at level 1 or above, with a
    start the file knows."""
    return [e for e in (rec.get("events") or [])
            if isinstance(e, dict) and not e.get("start_truncated") and e.get("id")
            and e.get("scale") in ("G", "S", "R") and e.get("start") and e.get("level_max")]


def _swx_ended(d: dict, now: datetime) -> list[dict]:
    """The item of every storm in data/swx.json that is no longer in progress, for the history step: the last
    version of an item that was open, and the storms that began and ended between two runs."""
    rec = (d.get("swx") or {}).get("records") or {}
    f = (d.get("swx") or {}).get("fetched_at") or now.strftime("%Y-%m-%dT%H:%M:%SZ")
    return [swx_item(e, rec, f) for e in _swx_events(rec) if not e.get("open")]


USDM_NEXT_DAYS = 9     # a map dated Tuesday is released that Thursday; the next one, nine days after its date
USDM_MARGIN_DAYS = 2   # a late release (a holiday week) before the reading counts as out of date


def usdm_valid_until(map_date: str) -> str:
    """The Drought Monitor's own valid period ends the Monday after its map date, three days before the next map is
    released, so a reading valid only to then sat on the feed past its end every week (24 Nov 2026: valid_until
    23 Nov, still current 16 h later). The reading stands until the next scheduled release plus a margin."""
    day = datetime.strptime(map_date, "%Y-%m-%d").replace(hour=12, tzinfo=timezone.utc)
    return (day + timedelta(days=USDM_NEXT_DAYS + USDM_MARGIN_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _drought_item(d: dict, now: datetime) -> list[dict]:
    rec = (d.get("usdm") or {}).get("records") or {}
    weeks = rec.get("weeks") or [] if isinstance(rec, dict) else []
    if not weeks:
        return []
    w, prev = weeks[0], (weeks[1] if len(weeks) > 1 else None)
    f = (d.get("usdm") or {}).get("fetched_at") or now.strftime("%Y-%m-%dT%H:%M:%SZ")
    lp = country_point("US")
    p = {**_base(f), "id": "elements:usdm:us",
         "title": (f"US Drought Monitor, week of {_day(w['map_date'])}: {w['d1']:.2f}% of the US in drought, "
                   f"{w['d2']:.2f}% severe or worse"),
         "tier": "routine", "data_as_of": f"{w['map_date']}T12:00:00Z", "valid_until": usdm_valid_until(w["map_date"]),
         "countries": ["US"], "precision_class": "country", "requirement_ids": ["EL-PIR-9"],
         "sources": [{**SRC["usdm"], "accessed_at": f}], "link": SRC["usdm"]["url"],
         "measures": {"map_date": w["map_date"], "valid_end": w.get("valid_end"), "cumulative_percent_area": True,
                      **{k: w[k] for k in ("d0", "d1", "d2", "d3", "d4")},
                      "previous_week": {k: prev[k] for k in ("map_date", "d0", "d1", "d2", "d3", "d4")} if prev else None,
                      "change_d1": round(w["d1"] - prev["d1"], 2) if prev else None,
                      "change_d2": round(w["d2"] - prev["d2"], 2) if prev else None}}
    if p["valid_until"] < now.strftime("%Y-%m-%dT%H:%M:%SZ"):
        return []   # no newer map by the next release and its margin: the reading has ended (the history keeps it)
    return [{"type": "Feature", "geometry": _pt(lp[1], lp[0]) if lp else None, "properties": p}]


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (s or "").lower()).strip("_") or "unknown"


TERRITORIES = {"PR", "GU", "VI", "AS", "MP"}  # their own ISO country codes, not US states


@cache
def _county_states() -> dict:
    """County FIPS (SSCCC) -> USPS state code, from catalog/us_counties.json (Census 2025 Gazetteer)."""
    doc = json.loads((ROOT / "catalog" / "us_counties.json").read_text(encoding="utf-8"))
    return {k: v[3] for k, v in doc["counties"].items()}


def subdivide(feats: list[dict]) -> None:
    """Add `subdivisions` (kit 0.5.7, ISO 3166-2 codes such as US-HI) to US items, so consumers can tell a hazard in
    Hawaii from one for all of the US (15 Nov 2026). From NWS's own county codes when the item lists them, else
    from the item's point or shape on the kit's 1:10m state outlines (right to about 1 km at a state line). An item
    for the whole country (precision country, at the label point) gets none."""
    states = _county_states()
    for x in feats:
        p = x["properties"]
        if "US" not in (p.get("countries") or []) or p.get("subdivisions"):
            continue
        subs = {f"US-{states[c]}" for c in (p.get("measures") or {}).get("counties") or []
                if c in states and states[c] not in TERRITORIES}
        if not subs and p.get("precision_class") not in ("country", "none") and x.get("geometry"):
            subs = set(geo.subdivisions_for_geometry(x["geometry"]))
        if subs:
            p["subdivisions"] = sorted(subs)


def _volcano_items(d: dict, now: datetime) -> list[dict]:
    """USGS elevated volcanoes, each measured against NORMAL. An anomaly only when it matters as news (15 Nov
    2026: a standing or lowered alert is not one): the alert was raised, it is newly elevated, USGS gives no earlier
    level to compare with, or it stands at WARNING or aviation code RED (an eruption under way). A re-sent or
    lowered alert below WARNING is routine. The response_stage needs the kit's usgs_volcano
    ladder (kit 0.3.2); with an older kit, or for UNASSIGNED (no ground-based alert level, which the ladder has no rung
    for), the items go out without it."""
    from .volcanoes import change
    rungs = (vocab.ladders().get("usgs_volcano") or {}).get("values") or {}
    out = []
    f = (d.get("usgs_volcano") or {}).get("fetched_at") or now.strftime("%Y-%m-%dT%H:%M:%SZ")
    for v in (d.get("usgs_volcano") or {}).get("records") or []:
        if not v.get("alert"):
            continue
        moved = change(v)
        prev = f"{(v.get('prev_alert') or '').title()}/{(v.get('prev_color') or '').title()}"
        was = ("previously unassigned" if (v.get("prev_alert") or "UNASSIGNED") == "UNASSIGNED"
               else f"{moved} from {prev}" if moved else None)
        ground = ("no ground-based alert level" if v["alert"] == "UNASSIGNED" else f"USGS volcano alert {v['alert'].title()}")
        title = (f"{v['name']}: {ground}, aviation code {(v.get('color') or 'none').title()}"
                 + (f" ({was})" if was else ""))
        known = bool(v.get("prev_alert") or v.get("prev_color"))
        top = v["alert"] == "WARNING" or (v.get("color") or "").upper() == "RED"
        news = top or moved == "raised" or not known
        p = {**_base(f), "id": f"elements:usgs-volcano:{v['vnum'] or _slug(v['name'])}", "title": title,
             "tier": "anomaly" if news else "routine", "data_as_of": v.get("sent") or f, "countries": v["countries"],
             "requirement_ids": ["EL-PIR-6"],
             "baseline_ref": {"id": "usgs-volcano-normal", "type": "fixed", "version": "1",
                              "window": "USGS volcano alert levels: NORMAL, ADVISORY, WATCH, WARNING (NORMAL is background)"},
             "sources": [{**SRC["usgs_volcano"], "url": v.get("url") or "https://volcanoes.usgs.gov/", "accessed_at": f}],
             "link": v.get("url"),
             "measures": {"name": v["name"], "vnum": v["vnum"], "alert_level": v["alert"], "aviation_color": v.get("color"),
                          "previous_alert_level": v.get("prev_alert"), "previous_aviation_color": v.get("prev_color"),
                          "change": moved, "changed_at": v.get("changed"), "observatory": v.get("observatory_name"), "nvews_threat": v.get("threat"),
                          "synopsis": v.get("synopsis")}}
        if v["alert"].lower() in rungs:
            p["response_stage"] = f"usgs_volcano:{v['alert'].lower()}"
        out.append({"type": "Feature", "geometry": _pt(v.get("lon"), v.get("lat")), "properties": p})
    return out


def _cut_at_word(text: str, limit: int) -> str:
    """text, or its first whole words within limit followed by an ellipsis."""
    if len(text) <= limit:
        return text
    return text[:limit + 1].rsplit(" ", 1)[0].rstrip(" ,;:-/(") + "…"


def _area_text(areas: list[str], limit: int = 80, states: dict | None = None) -> str:
    """The areas for a title: each name once, as many whole names as fit, then how many more there are. A name that
    stands for an area in each of two states is given once with its states, from `states` ({name: [state codes]}):
    Kent (DE, MD) is two counties, and Greater Lake Tahoe Area (CA, NV) two zones of one lake. The count of further
    areas is of the source's own list, so both are counted there."""
    states = states or {}
    names = list(dict.fromkeys(areas))
    shown = [f"{n} ({', '.join(states[n])})" if states.get(n) else n for n in names]
    if len("; ".join(shown)) <= limit:
        return "; ".join(shown)
    room, kept = limit - 12, 1
    while len("; ".join(shown[:kept + 1])) <= room:
        kept += 1
    text = _cut_at_word("; ".join(shown[:kept]), room)
    more = sum(1 for a in areas if a not in names[:kept])
    return text + (f" and {more} more area{'s' if more != 1 else ''}" if more else "")


GDACS_QUAKE = re.compile(r"Magnitude ([\d.]+)M, Depth: ?([\d.]+) ?km")


def _gdacs_severity_title(sev: str | None) -> str | None:
    """GDACS's severity text as a title gives it: "Magnitude 5.1M, Depth:10km" reads "magnitude 5.1, depth 10 km".
    Any other text is left as it is, and measures.severity keeps GDACS's own."""
    m = GDACS_QUAKE.fullmatch(sev or "")
    return f"magnitude {m.group(1)}, depth {m.group(2)} km" if m else sev


def _weather_items(d: dict, now: datetime) -> list[dict]:
    """NWS Severe and Extreme alerts (Extreme is an anomaly against the CAP severity scale) and SPC Day 1 risk areas
    (Moderate and High are anomalies against SPC's categorical scale). Neither scale is a kit ladder yet, so these
    items carry no response_stage."""
    from .weather import SPC_PAGE
    out = []
    f = (d.get("nws") or {}).get("fetched_at") or now.strftime("%Y-%m-%dT%H:%M:%SZ")
    for e in (d.get("nws") or {}).get("records") or []:
        p = {**_base(f), "id": f"elements:nws:{e['id']}",
             "title": f"{e['event']} for {_area_text(e['areas'], states=e.get('area_states'))} ({e['sender']})",
             "tier": "anomaly" if e["severity"] == "Extreme" else "routine", "data_as_of": e.get("sent") or f,
             "valid_until": e.get("ends"), "countries": e["countries"], "requirement_ids": ["EL-PIR-7"],
             "sources": [{**SRC["nws"], "url": e.get("url") or SRC["nws"]["url"], "accessed_at": f}], "link": e.get("url"),
             "measures": {"event": e["event"], "severity": e["severity"], "urgency": e.get("urgency"),
                          "certainty": e.get("certainty"), "office": e.get("sender"), "areas": e["areas"],
                          **({"area_states": e["area_states"]} if e.get("area_states") else {}),
                          "counties": e["counties"], "onset": e.get("onset"), "ends": e.get("ends"), "vtec": e["id"]}}
        if e["severity"] == "Extreme":
            p["baseline_ref"] = {"id": "cap-severity", "type": "fixed", "version": "1",
                                 "window": "CAP severity: Minor, Moderate, Severe, Extreme"}
        if e.get("geometry"):
            g, p["precision_class"] = e["geometry"], "area"
        elif e.get("points"):
            g = {"type": "MultiPoint", "coordinates": e["points"]}
            p["precision_class"] = "approximate"   # each county's Census internal point
        else:
            g = None
            p.update({"precision_class": "none", "visual": {"type": "page", "url": e.get("url") or SRC["nws"]["url"]}})
        out.append({"type": "Feature", "geometry": g, "properties": p})
    f = (d.get("spc") or {}).get("fetched_at") or now.strftime("%Y-%m-%dT%H:%M:%SZ")
    for r in (d.get("spc") or {}).get("records") or []:
        hot = r["level"] >= 4
        p = {**_base(f), "id": f"elements:spc:day1:{r['label'].lower()}",
             "title": f"SPC Day 1 convective outlook: {r['name']} (level {r['level']} of 5)",
             "tier": "anomaly" if hot else "routine", "data_as_of": r.get("issued") or f, "valid_until": r.get("expires"),
             "countries": ["US"], "requirement_ids": ["EL-PIR-7"], "precision_class": "area",
             "sources": [{**SRC["spc"], "url": SPC_PAGE, "accessed_at": f}], "link": SPC_PAGE,
             "measures": {"category": r["label"], "name": r["name"], "level": r["level"], "valid": r.get("valid"),
                          "expires": r.get("expires"), "fill": r.get("fill")}}
        if hot:
            p["baseline_ref"] = {"id": "spc-categorical", "type": "fixed", "version": "1",
                                 "window": "SPC categorical risk: Marginal, Slight, Enhanced, Moderate, High"}
        out.append({"type": "Feature", "geometry": r.get("geometry"), "properties": p})
    return out


def _meteoalarm_items(d: dict, now: datetime) -> list[dict]:
    """European warnings (MeteoAlarm). One item per orange or red warning, placed by its own polygon or its regions'
    points; red (very dangerous) is an anomaly against MeteoAlarm's awareness levels, as Extreme is for NWS. Yellow
    warnings, hundreds on an ordinary day, are counted in one item per country; every level is on the map
    (meteoalarm.json). Not a kit ladder yet, so no response_stage."""
    from .meteoalarm import PAGE
    out = []
    f = (d.get("meteoalarm") or {}).get("fetched_at") or now.strftime("%Y-%m-%dT%H:%M:%SZ")
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    live = [r for r in (d.get("meteoalarm") or {}).get("records") or [] if (r.get("expires") or "") > stamp]
    for r in live:
        if r["level"] < 3:
            continue
        red = r["level"] == 4
        src = {**SRC["meteoalarm"], "publisher": f"{r['sender'] or 'National weather service'} via MeteoAlarm (EUMETNET)",
               "url": r.get("web") or PAGE, "accessed_at": f}
        p = {**_base(f), "id": f"elements:meteoalarm:{r['country'].lower()}:{r['id']}",
             "title": f"{r['colour'].title()} {r['type']} warning for {_area_text(r['areas'])} ({r['sender']})",
             "tier": "anomaly" if red else "routine", "data_as_of": r.get("sent") or f, "valid_until": r["expires"],
             "countries": [r["country"]], "requirement_ids": ["EL-PIR-11"], "sources": [src], "link": r.get("web") or PAGE,
             "precision_class": r["precision"],
             "measures": {"awareness_level": r["colour"], "level": r["level"], "awareness_type": r["type"],
                          "event": r.get("event"), "headline": r.get("headline"), "issuer": r["sender"],
                          "severity": r.get("severity"), "urgency": r.get("urgency"), "certainty": r.get("certainty"),
                          "onset": r.get("onset"), "expires": r["expires"], "areas": r["areas"], "placed": r.get("placed"),
                          "credit": r.get("credit"), "cap_identifier": r.get("identifier")}}
        if red:
            p["baseline_ref"] = {"id": "meteoalarm-awareness", "type": "fixed", "version": "1",
                                 "window": "MeteoAlarm awareness levels: green, yellow, orange, red (very dangerous)"}
        if r.get("polygons"):
            g = {"type": "MultiPolygon", "coordinates": r["polygons"]}
        elif r.get("points"):
            g = {"type": "MultiPoint", "coordinates": r["points"]}
        else:
            g = None
            p.update({"precision_class": "none", "visual": {"type": "page", "url": r.get("web") or PAGE}})
        out.append({"type": "Feature", "geometry": g, "properties": p})
    by_cc = {}
    for r in live:
        by_cc.setdefault(r["country"], []).append(r)
    for cc, rs in sorted(by_cc.items()):
        n = {c: sum(1 for r in rs if r["colour"] == c) for c in ("yellow", "orange", "red")}
        kinds = {}
        for r in rs:
            kinds[r["type"]] = kinds.get(r["type"], 0) + 1
        top = sorted(kinds.items(), key=lambda kv: (-kv[1], kv[0]))
        name = country_name(cc)
        lp = country_point(cc)
        counts = ", ".join(f"{n[c]} {c}" for c in ("red", "orange", "yellow") if n[c])
        p = {**_base(f), "id": f"elements:meteoalarm:{cc.lower()}:in-force",
             "title": f"{len(rs)} weather warning{'s' if len(rs) != 1 else ''} in force in {name} ({counts}), most for "
                      f"{top[0][0]} (MeteoAlarm)",
             "tier": "routine", "data_as_of": max(r.get("sent") or f for r in rs), "countries": [cc],
             "precision_class": "country", "requirement_ids": ["EL-PIR-11"],
             "sources": [{**SRC["meteoalarm"], "url": PAGE, "accessed_at": f}], "link": PAGE,
             "measures": {"country_name": name, "warnings": len(rs), **n, "by_type": dict(top),
                          "issuers": sorted({r["sender"] for r in rs if r["sender"]}),
                          "note": "Every warning not yet expired, including those that start later; green messages are not counted"}}
        if lp:
            out.append({"type": "Feature", "geometry": _pt(lp[1], lp[0]), "properties": p})
        else:
            p.update({"precision_class": "none", "visual": {"type": "page", "url": PAGE}})
            out.append({"type": "Feature", "geometry": None, "properties": p})
    return out


PAGER_RANK = {"green": 0, "yellow": 1, "orange": 2, "red": 3}
# NHC's classification codes, as its JSON File Reference defines them (nhc.noaa.gov/productexamples)
TC_NAMES = {"TD": "Tropical depression", "TS": "Tropical storm", "HU": "Hurricane", "STD": "Subtropical depression",
            "STS": "Subtropical storm", "PTC": "Post-tropical cyclone or remnants of", "PC": "Potential tropical cyclone"}


def _not_after(when: str, limit: str) -> str:
    """when, or limit if when is later. GDACS gives a running flood or drought a todate in the future (the next day's
    01:00) and no time of its latest report, and data cannot be newer than the fetch that read them. Measured 14 Nov
    2026: every Elements item COP's archive showed dated after its snapshot (3, 6, 11 and 12 Nov; 1.6 to 5.5 h) was a
    GDACS flood, which is why Elements read "fresh" with a clock 1.6 h ahead on 12 Nov. The event's own from and to
    stay in measures."""
    def t(s):
        return datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    try:
        return limit if t(when) > t(limit) else when
    except (TypeError, ValueError):
        return when


def hold_to_fetch(feats: list[dict]) -> None:
    """Hold each item's data_as_of to the fetch that read it (published_at), and keep the source's own stamp in
    measures.source_data_as_of. An item whose stamp is not ahead of the fetch is left as it is.

    Some sources stamp a message after the moment it was read, and one such item fails the feed's lint, which stops
    the deploy. Measured 14 to 27 Dec 2026: US weather alerts up to 10 minutes ahead (an alert sent while a run was
    still reading its other sources), two tsunami messages 9 and 12 seconds ahead, and Bulgaria's warnings 2 hours
    ahead, because its weather service dates each day's warnings 12:00 local time (+02:00, read correctly as 10:00
    UTC) and publishes them some hours earlier. Times with day precision keep their midnight form."""
    for x in feats:
        p = x["properties"]
        asof, read = p.get("data_as_of"), p.get("published_at")
        if not asof or not read or p.get("data_as_of_precision"):
            continue
        held = _not_after(asof, read)
        if held != asof:
            p["data_as_of"] = held
            p["measures"] = {**(p.get("measures") or {}), "source_data_as_of": asof}


GDACS_GRACE_DAYS = 7


def gdacs_ended(e: dict, now: datetime) -> bool:
    """GDACS marks an event that has ended `iscurrent` false; the 14-day query returns it until it ages out, so it is
    not a current hazard. A current event whose latest report (its `to`) is more than GDACS_GRACE_DAYS old counts as
    ended too: GDACS's current events are re-reported every day or so (measured 26 Nov 2026: the oldest `to` among the
    11 current events was 3.9 days back, a cyclone's last advisory). `now` is the time of the read that returned the
    event (build passes it): while the lane fails, the copy's events are not aged out on the clock alone."""
    if not e.get("current"):
        return True
    try:
        to = datetime.fromisoformat(str(e.get("to")).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return False
    return to + timedelta(days=GDACS_GRACE_DAYS) < now


def gdacs_valid_until(e: dict) -> str | None:
    """An ended event is valid until GDACS's own `to`; a current one until `to` plus the grace, when Elements would
    end it if GDACS sent no later report."""
    try:
        to = datetime.fromisoformat(str(e.get("to")).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if e.get("current"):
        to += timedelta(days=GDACS_GRACE_DAYS)
    return to.strftime("%Y-%m-%dT%H:%M:%SZ")


def _base(fetched):
    return {"contract": CONTRACT, "program": "elements", "kind": "observation", "status": "actual", "msg_type": "new",
            "human_review": "none", "us_person_data": "none", "status_class": "reported", "method_version": METHOD,
            "product_category": "current", "published_at": fetched, "precision_class": "point",
            "ie_aspect": ["physical"], "pmesii_pt": ["physical_environment"], "ascope": ["events"]}


def _pt(lon, lat):
    return {"type": "Point", "coordinates": [lon, lat]} if lon is not None and lat is not None else None


US_STATES = {"AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA", "HI", "ID", "IL", "IN", "IA", "KS", "KY", "LA",
             "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH", "OK",
             "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY",
             "Alabama", "Alaska", "Arizona", "Arkansas", "California", "Colorado", "Connecticut", "Delaware", "Florida",
             "Georgia", "Hawaii", "Idaho", "Illinois", "Indiana", "Iowa", "Kansas", "Kentucky", "Louisiana", "Maine",
             "Maryland", "Massachusetts", "Michigan", "Minnesota", "Mississippi", "Missouri", "Montana", "Nebraska",
             "Nevada", "New Hampshire", "New Jersey", "New Mexico", "New York", "North Carolina", "North Dakota", "Ohio",
             "Oklahoma", "Oregon", "Pennsylvania", "Rhode Island", "South Carolina", "South Dakota", "Tennessee", "Texas",
             "Utah", "Vermont", "Virginia", "Washington", "West Virginia", "Wisconsin", "Wyoming"}
PLACE_ALIASES = {"Burma (Myanmar)": "MM", "Myanmar": "MM", "U.S. Virgin Islands": "VI", "Puerto Rico": "PR",
                 "Congo": "CG", "Democratic Republic of the Congo": "CD", "Timor Leste": "TL", "Timor-Leste": "TL",
                 "Turkey": "TR", "Türkiye": "TR", "Czech Republic": "CZ", "North Macedonia": "MK", "Eswatini": "SZ"}
TOWN_PLACE = re.compile(r"^\d+(?:\.\d+)? km [NSEW]{1,3} of .+, ([^,]+)$")


@cache
def _name_codes() -> dict:
    return {v: k for k, v in geo._names().items()} | {"United States": "US"}


def town_country(place: str | None, lon: float | None = None) -> str | None:
    """The ISO code of the country USGS's place text names after its reference town ("85 km S of Gorontalo,
    Indonesia" -> ID; a US state -> US), or None for a region name ("Fiji region") or a name not matched. The town is
    the one USGS chose to describe the location, not a measured nearest coast. A name that is both a US state and a
    country ("Georgia") is read by the epicentre's longitude: the state west of the prime meridian, the country east
    of it, and None when lon is not given."""
    m = TOWN_PLACE.match((place or "").strip())
    if not m:
        return None
    name = m.group(1).strip()
    country = PLACE_ALIASES.get(name) or _name_codes().get(name)
    if name in US_STATES:
        if not country:
            return "US"
        if lon is None:
            return None
        return "US" if lon < 0 else country
    return country


def fire_baseline(days: dict, cc: str, today: str) -> dict | None:
    """The country's baseline from data/firms_daily.json: the median of its detections over the past FIRE_BASE_DAYS
    complete UTC days before today (a day the file holds without the country counts 0), or None under
    FIRE_BASE_MIN days."""
    prior = sorted(k for k in days if k < today)[-FIRE_BASE_DAYS:]
    if len(prior) < FIRE_BASE_MIN:
        return None
    v = sorted((days[k] or {}).get(cc, 0) for k in prior)
    m = len(v) // 2
    med = v[m] if len(v) % 2 else (v[m - 1] + v[m]) / 2
    return {"median": med, "n": len(prior), "start": prior[0], "end": prior[-1]}


@cache
def fire_climatology() -> dict | None:
    """catalog/firms_climatology.json.gz (tools/firms_climatology.py), or None when the file is absent."""
    p = ROOT / "catalog" / "firms_climatology.json.gz"
    if not p.exists():
        return None
    with gzip.open(p, "rt", encoding="utf-8") as f:
        return json.load(f)


def _percentile(v: list, q: float) -> float:
    """The q-th percentile by nearest rank: the smallest reading with at least q% of the readings at or below it, so
    no more than (100 - q)% are above it."""
    v = sorted(v)
    return v[max(0, -(-len(v) * q // 100) - 1)]


def fire_seasonal(clim: dict | None, cc: str, today: str) -> dict | None:
    """The country's seasonal baseline: the FIRE_CLIM_PCT percentile of its daily detections in the window of
    FIRE_CLIM_WIN days either side of today's date in each earlier year of the climatology, times FIRE_CLIM_SATS.
    A year counts when more than half its window is on file (the archive's gap days are null and left out; 29 Feb
    is matched with 28 Feb in other years). flag_rate is the share of those readings above the threshold: at most
    5% at the 95th percentile, by nearest rank. None without the file, without the country or under FIRE_CLIM_YEARS years."""
    series = (clim or {}).get("countries", {}).get(cc)
    if series is None:
        return None
    first, d = date.fromisoformat(clim["first"]), date.fromisoformat(today)
    vals, years = [], []
    for y in range(first.year, d.year):
        anchor = date(y, d.month, min(d.day, 28) if (d.month, d.day) == (2, 29) else d.day)
        w = [series[i] for k in range(-FIRE_CLIM_WIN, FIRE_CLIM_WIN + 1)
             if 0 <= (i := (anchor - first).days + k) < len(series) and series[i] is not None]
        if len(w) > FIRE_CLIM_WIN:
            years.append(y)
            vals += w
    if len(years) < FIRE_CLIM_YEARS:
        return None
    thr = _percentile(vals, FIRE_CLIM_PCT) * FIRE_CLIM_SATS
    return {"threshold": round(thr, 1), "first_year": years[0], "last_year": years[-1], "years": len(years),
            "readings": len(vals), "flag_rate": round(sum(1 for v in vals if v * FIRE_CLIM_SATS > thr) / len(vals), 4)}


def fire_rule(n: int, base: dict, seas: dict | None) -> tuple[bool, str | None]:
    """(anomaly, why it is held routine): at least FIRE_FLOOR detections and FIRE_MULT times the 28-day median, and
    above the seasonal threshold when the country has one."""
    if n < FIRE_FLOOR or n < FIRE_MULT * base["median"]:
        return False, None
    if seas is not None and n <= seas["threshold"]:
        return False, (f"over {FIRE_MULT} times the 28-day median, but not above the {FIRE_CLIM_PCT}th percentile of "
                       f"the same calendar window in {seas['first_year']}-{seas['last_year']} "
                       f"({seas['threshold']:,.0f} detections): usual for the season")
    return True, None


USGS_PREFIX = "elements:usgs:"


def usgs_subjects(state: dict | None) -> dict:
    """{USGS event id: the history key its earthquake is kept under}, from the history state.

    USGS changes an event's preferred id when another network's solution takes over (a regional network's id gives
    way to NEIC's, or the other way round), and lists every id the event has had in `ids`. An earthquake stays one
    subject through that: the key it is open under, found by its id then or by the id of the item stored now. Keys
    that ended in the state's recent days follow the open ones, so an earthquake that left the list and came back
    under another id reopens as the same subject."""
    out = {}
    open_ = (state or {}).get("open") or {}
    for k, e in open_.items():
        if k.startswith(USGS_PREFIX):
            out[k[len(USGS_PREFIX):]] = k
    for k, e in open_.items():
        iid = (((e or {}).get("item") or {}).get("properties") or {}).get("id") or ""
        if k.startswith(USGS_PREFIX) and iid.startswith(USGS_PREFIX):
            out.setdefault(iid[len(USGS_PREFIX):], k)
    for k in (state or {}).get("recently_ended") or {}:
        if k.startswith(USGS_PREFIX):
            out.setdefault(k[len(USGS_PREFIX):], k)
    return out


def build(d: dict, now: datetime | None = None, state: dict | None = None, since: str | None = None,
          ended: list | None = None, open_ids: set | None = None, subjects: dict | None = None) -> dict:
    """d: {'usgs': {...records, fetched_at}, 'gdacs': ..., 'nhc': ..., 'cems': ...}. state and since: the history
    state after this run's history step and the log's first run, to fill last_change (contract revision 2.1).
    ended: a list to receive the GDACS events that have ended (gdacs_ended), built like feed items; they are not in
    the feed, and the history step keeps them as the last version of the items they end.
    open_ids: the item keys open in the history state (default: state's), for the FIRMS floor's hysteresis.
    subjects: usgs_subjects() of the history state (default: state's), so an earthquake whose USGS id changed keeps
    its subject."""
    now = now or datetime.now(timezone.utc)
    if subjects is None:
        subjects = usgs_subjects(state)
    taken = set()
    feats = []
    from .emsc import match
    f = d["usgs"].get("fetched_at") or now.strftime("%Y-%m-%dT%H:%M:%SZ")
    fe = (d.get("emsc") or {}).get("fetched_at") or f
    usgs_recs, emsc_recs = d["usgs"].get("records") or [], (d.get("emsc") or {}).get("records") or []
    pairs = match(usgs_recs, emsc_recs)
    for q in usgs_recs:
        alert = q.get("alert")
        hot = alert and PAGER_RANK.get(alert, 0) >= 1
        p = {**_base(f), "id": f"elements:usgs:{q['id']}", "title": f"M{q['mag']} earthquake, {q['place']}".rstrip(", "),
             "tier": "anomaly" if hot else "routine", "data_as_of": q["time"] or f, "countries": q["countries"],
             "requirement_ids": ["EL-PIR-1"], "sources": [{**SRC["usgs"], "url": q.get("url"), "accessed_at": f}],
             "link": q.get("url"), "measures": {"magnitude": q["mag"], "place": q["place"], "depth_km": q.get("depth_km"), "pager": alert,
                                                "tsunami_flag": q.get("tsunami"), "significance": q.get("sig")}}
        ids = [i for i in q.get("ids") or [] if i != q["id"]]
        if ids:
            p["measures"]["ids"] = [q["id"], *ids]       # every id USGS lists for the event, its preferred id first
        subject = next((subjects[i] for i in [q["id"], *ids] if i in subjects and subjects[i] not in taken), p["id"])
        taken.add(subject)
        if subject != p["id"]:
            p["subject_id"] = subject                    # the id it was first published under: the same earthquake
        if alert:
            p["response_stage"] = f"pager:{alert}"
        if not q["countries"]:
            tc = town_country(q.get("place"), q.get("lon"))
            if tc:
                p["measures"]["town_country"] = tc       # a hint for an offshore quake; countries stays empty
        if hot:
            p["baseline_ref"] = {"id": "pager-green", "window": "USGS PAGER alert scale (green: little or no impact)",
                                 "type": "fixed", "version": "1"}
        e = pairs.get(q["id"])
        if e:
            independent = (e.get("authority") or "").upper() != NEIC
            p["measures"]["emsc"] = {"magnitude": e["mag"], "magnitude_type": e.get("magtype"), "authority": e.get("authority"),
                                     "independent": independent, "id": e["id"]}
            if e.get("felt") is not None:
                p["measures"]["felt_reports"] = e["felt"]   # EMSC testimonies: people who reported feeling it
            if independent:   # a second, independent catalogue reports the same earthquake
                p["sources"].append({**SRC["emsc"], "url": e["url"], "accessed_at": fe})
                c = rev21.corroboration(q, e)
                if c and c["verified_at"] > p["published_at"]:
                    c["verified_at"] = max(c["first_reported_at"], p["published_at"])
                if c and c["first_reported_at"] <= p["published_at"]:
                    p["corroboration"] = c
        feats.append({"type": "Feature", "geometry": _pt(q["lon"], q["lat"]), "properties": p})

    matched = {e["id"] for e in pairs.values()}
    for e in emsc_recs:
        if e["id"] in matched or (e.get("authority") or "").upper() == NEIC:
            continue   # a NEIC solution is USGS's own; USGS's feed carries it
        p = {**_base(fe), "id": f"elements:emsc:{e['id']}", "title": f"M{e['mag']} earthquake, {e['region']} (EMSC)",
             "tier": "routine", "data_as_of": e.get("time") or fe, "countries": e["countries"], "requirement_ids": ["EL-PIR-1"],
             "sources": [{**SRC["emsc"], "url": e["url"], "accessed_at": fe}], "link": e["url"],
             "measures": {"magnitude": e["mag"], "magnitude_type": e.get("magtype"), "place": e["region"],
                          "depth_km": e.get("depth_km"), "authority": e.get("authority"), "usgs_match": False}}
        if e.get("felt") is not None:
            p["measures"]["felt_reports"] = e["felt"]
        feats.append({"type": "Feature", "geometry": _pt(e["lon"], e["lat"]), "properties": p})

    f = d["gdacs"].get("fetched_at") or now.strftime("%Y-%m-%dT%H:%M:%SZ")
    try:   # ended-by-age is judged at the last good read: a failing lane's copy is not aged out on the clock alone
        read_at = min(now, datetime.fromisoformat(f.replace("Z", "+00:00")))
    except (TypeError, ValueError):
        read_at = now
    gone = []
    for e in d["gdacs"].get("records") or []:
        over = gdacs_ended(e, read_at)
        hot = e["alert"] in ("orange", "red") and not over
        name = e["name"] or e["kind"]
        if len(name) > 90:  # drought names list every country; the full list stays in countries
            name = name[:87].rsplit(",", 1)[0] + ", and others"
        sev = (e.get("severity") or "").strip() or None
        if e["type"] == "TC" and e.get("severity_value"):
            # GDACS pairs the storm's latest stage ("Tropical Depression") with the event's maximum wind; give the wind alone
            sev = f"maximum wind {round(e['severity_value'])} {e.get('severity_unit') or 'km/h'}"
        elif e["type"] == "FL" and not e.get("severity_value"):
            sev = None  # GDACS floods carry "Magnitude 0"
        elif sev:
            sev = re.sub(r"(\d{4,}) km2\b", lambda m: f"{int(m.group(1)):,} km²", sev)
        p = {**_base(f), "id": f"elements:gdacs:{e['id']}",
             "title": f"GDACS {e['alert'] or 'unrated'} alert: {name}" + (f" ({_gdacs_severity_title(sev)})" if sev else ""),
             "tier": "anomaly" if hot else "routine", "data_as_of": _not_after(e["to"] or e["from"] or f, f), "countries": e["countries"],
             "requirement_ids": ["EL-PIR-2"], "sources": [{**SRC["gdacs"], "url": e.get("report") or "https://www.gdacs.org/",
                                                           "accessed_at": f}],
             "link": e.get("report"), "measures": {"hazard": e["kind"], "hazard_code": e["type"], "name": e["name"],
                                                   "severity": sev, "alert_score": e.get("score"),
                                                   "latest_alert": e.get("latest_alert"), "current": e.get("current"),
                                                   "from": e["from"], "to": e["to"]}}
        if e.get("exposure"):
            # GDACS's own model estimate of the people in a hazard band, from its RSS feed: not a count of the
            # affected, and GDACS says not to decide on it without other sources.
            p["measures"]["exposure"] = {**e["exposure"], "kind": "model estimate", "by": "GDACS"}
        if gdacs_valid_until(e):
            p["valid_until"] = gdacs_valid_until(e)
        if e["alert"] in ("green", "orange", "red"):
            p["response_stage"] = f"gdacs:{e['alert']}"
        if hot:
            p["baseline_ref"] = {"id": "gdacs-green", "window": "GDACS alert scale (green: low humanitarian impact)",
                                 "type": "fixed", "version": "1"}
        if over:
            p["measures"]["current"] = False
        (gone if over else feats).append({"type": "Feature", "geometry": _pt(e["lon"], e["lat"]), "properties": p})

    f = d["nhc"].get("fetched_at") or now.strftime("%Y-%m-%dT%H:%M:%SZ")
    for s in d["nhc"].get("records") or []:
        kind = TC_NAMES.get(s.get("classification"), s.get("classification") or "Tropical cyclone")
        p = {**_base(f), "id": f"elements:nhc:{s['id']}", "title": f"{kind} {s['name']}: {s.get('intensity_kt')} kt, {s.get('pressure_mb')} mb",
             "tier": "routine", "data_as_of": s.get("updated") or f, "countries": [], "requirement_ids": ["EL-PIR-3"],
             "sources": [{**SRC["nhc"], "accessed_at": f}], "link": s.get("advisory"),
             "measures": {"name": s.get("name"), "classification": s.get("classification"), "intensity_kt": s.get("intensity_kt"),
                          "pressure_mb": s.get("pressure_mb"), "movement": s.get("movement")}}
        feats.append({"type": "Feature", "geometry": _pt(s["lon"], s["lat"]), "properties": p})

    f = d["cems"].get("fetched_at") or now.strftime("%Y-%m-%dT%H:%M:%SZ")
    cutoff = (now - timedelta(days=CEMS_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    for a in d["cems"].get("records") or []:
        if (a.get("activated") or "") < cutoff and a.get("closed"):
            continue
        link = f"https://rapidmapping.emergency.copernicus.eu/{a['code']}/"
        p = {**_base(f), "id": f"elements:cems:{a['code']}", "title": f"Copernicus EMS {a['code']}: {a['name']}",
             "tier": "routine", "data_as_of": a.get("updated") or a.get("activated") or f, "countries": a["countries"],
             "response_stage": "cems:closed" if a.get("closed") else "cems:activated", "requirement_ids": ["EL-PIR-4"],
             "precision_class": "area", "sources": [{**SRC["cems"], "url": link, "accessed_at": f}], "link": link,
             "measures": {"code": a["code"], "name": a.get("name"), "category": a.get("category"), "event": a.get("event"), "activated": a.get("activated"),
                          "products": a.get("products"), "closed": a.get("closed")}}
        g = _pt(a.get("lon"), a.get("lat"))
        if g is None:
            p.update({"precision_class": "none", "visual": {"type": "page", "url": link}})
        feats.append({"type": "Feature", "geometry": g, "properties": p})

    feats += _volcano_items(d, now)
    feats += _weather_items(d, now)
    feats += _tsunami_items(d, now)
    feats += _drought_item(d, now)
    feats += _meteoalarm_items(d, now)
    feats += _wildfire_items(d, now)
    feats += _nrc_event_items(d, now)
    feats += _nrc_status_items(d, now)
    feats += _swx_items(d, now)

    fp = (d.get("firms") or {}).get("records") or {}
    f = (d.get("firms") or {}).get("fetched_at") or now.strftime("%Y-%m-%dT%H:%M:%SZ")
    by_cc = {}
    for lon, lat, n, high, frp, mx, latest, cc in fp.get("cells") or []:
        if not cc:
            continue
        a = by_cc.setdefault(cc, {"n": 0, "high": 0, "frp": 0.0, "max": 0.0, "latest": "", "cells": 0, "sx": 0.0, "sy": 0.0})
        a["n"] += n
        a["high"] += high
        a["frp"] += frp
        a["max"] = max(a["max"], mx)
        a["latest"] = max(a["latest"], latest)
        a["cells"] += 1
        a["sx"] += lon * n
        a["sy"] += lat * n
    window = fp.get("window") or [None, None]
    if open_ids is None:
        open_ids = set((state or {}).get("open") or {})
    fire_days = (d.get("firms_daily") or {}).get("days") or {}
    clim = d["firms_climatology"] if "firms_climatology" in d else fire_climatology()
    today = now.strftime("%Y-%m-%d")
    for cc, a in sorted(by_cc.items()):
        if a["n"] < (FIRE_KEEP if f"elements:firms:{cc}" in open_ids else FIRE_MIN):
            continue
        name = country_name(cc)
        lp = country_point(cc)  # [lat, lon]; the detections' centre when the kit has no label point
        g = _pt(lp[1], lp[0]) if lp else _pt(round(a["sx"] / a["n"], 2), round(a["sy"] / a["n"], 2))
        p = {**_base(f), "id": f"elements:firms:{cc}",
             "title": f"{a['n']:,} fire and heat detections in {name}, past 24 hours (VIIRS)",
             "tier": "routine", "data_as_of": a["latest"].replace("Z", ":00Z"), "countries": [cc],
             "precision_class": "country", "requirement_ids": ["EL-PIR-5"],
             "sources": [{**SRC["firms"], "accessed_at": f}], "link": "https://firms.modaps.eosdis.nasa.gov/map/",
             "measures": {"country_name": name, "detections": a["n"], "high_confidence": a["high"],
                          "frp_sum_mw": round(a["frp"], 1), "frp_max_mw": round(a["max"], 1), "cells": a["cells"],
                          "cell_deg": fp.get("cell_deg"), "window_start": window[0], "window_end": window[1],
                          "note": "Detections, not fires: each overpass counts, and gas flares and other heat sources are included"}}
        base = fire_baseline(fire_days, cc, today)
        if base is not None:
            med = base["median"]
            seas = fire_seasonal(clim, cc, today)
            p["measures"].update({"baseline_median": med, "baseline_days": base["n"]})
            base_text = (f"median of daily detections, {base['start']} to {base['end']} ({base['n']} complete UTC days); "
                      f"anomaly at {FIRE_MULT} times the median and at least {FIRE_FLOOR} detections")
            if seas is None:
                p["baseline_ref"] = {"id": "firms-country-median", "type": "rolling", "version": "1",
                                     "window": base_text + " (no seasonal record for this country)"}
            else:
                p["measures"].update({"seasonal_threshold": seas["threshold"], "seasonal_years": seas["years"],
                                      "seasonal_readings": seas["readings"]})
                p["baseline_ref"] = {"id": "firms-country-seasonal", "type": "both", "version": "1",
                                     "window": base_text + f", and above the {FIRE_CLIM_PCT}th percentile of daily "
                                               f"detections {FIRE_CLIM_WIN} days either side of this date in "
                                               f"{seas['first_year']}-{seas['last_year']} ({seas['readings']} days; "
                                               f"NOAA-20 archive, times {FIRE_CLIM_SATS} for two satellites)",
                                     "flag_rate": seas["flag_rate"]}
            flagged, held = fire_rule(a["n"], base, seas)
            if flagged:
                p["tier"] = "anomaly"
            elif held:
                p["measures"]["held_routine"] = held
        feats.append({"type": "Feature", "geometry": g, "properties": p})

    hold_to_fetch(feats)
    subdivide(feats)
    rev21.finish(feats, state, since)
    if ended is not None:
        gone += _swx_ended(d, now)
    if ended is not None and gone:
        hold_to_fetch(gone)
        subdivide(gone)
        rev21.finish(gone, state, since)
        ended.extend(gone)
    regs = registers.ids(ROOT / "doctrine")
    kept, dropped = [], []
    for x in feats:
        errs = [m for _, sev, m in contract.check(x, regs) if sev == "error"]
        (dropped.append({"id": x["properties"]["id"], "errors": errs}) if errs else kept.append(x))
    stamp = max([(d.get(k) or {}).get("fetched_at") or "" for k in ("usgs", "gdacs", "nhc", "cems", "firms", "usgs_volcano", "nws", "spc", "tsunami", "usdm", "meteoalarm", "emsc", "nifc", "nrc_events", "nrc_status", "swx")] + [""]) \
        or now.strftime("%Y-%m-%dT%H:%M:%SZ")
    newest = {}
    for x in kept:
        p = x["properties"]
        first = (p.get("sources") or [{}])[0]
        k = first.get("lane") or first.get("id")   # the lane is the key of the health record
        if k and p.get("data_as_of") and p["data_as_of"] > newest.get(k, ""):
            newest[k] = p["data_as_of"]
    return {"type": "FeatureCollection", "contract": CONTRACT, "contract_rev": "2.2", "kit": KIT,
            "program": "elements", "generated_at": stamp,
            "licence": "Elements code GNU AGPL-3.0; USGS, NOAA and NASA content US public domain or open; Copernicus content "
                       "with attribution; MeteoAlarm and EMSC content CC BY 4.0; NRC content a US Government work, not "
                       "subject to copyright; US Drought Monitor map and data authorized for third-party use with "
                       "attribution; GDACS, NIFC WFIGS and FEMA's reactor locations state no licence and are credited",
            "attribution": "Elements, The Intelligence Company. Sources: USGS, EMSC (European-Mediterranean Seismological Centre), "
                           "GDACS, NOAA NHC, NOAA Space Weather Prediction Center (as collected in Noisefloor's space weather "
                           "file), Copernicus EMS (© European Union), "
                           "NASA FIRMS (LANCE, operated by NASA's Earth Science Data and Information System), "
                           "MeteoAlarm (EUMETNET) and the national weather services that issue its warnings, the US Drought "
                           "Monitor (NDMC University of Nebraska-Lincoln, USDA, NOAA, NASA; data courtesy of NDMC, via "
                           "https://droughtmonitor.unl.edu), the National Interagency Fire "
                           "Center (WFIGS), and the US Nuclear Regulatory Commission, with reactor locations from FEMA.",
            "language_key": "https://github.com/metacog-osint/tic-doctrine/blob/main/docs/language-key.md",
            # The kit's per-source health block, keyed by the source id each item carries (15 Nov 2026): COP's ledger
            # reads it so that a failed source's kept items neither end nor count as seen again.
            "health": rev21.health_states(d.get("health") or {}, newest, now),
            "dropped": dropped, "features": kept}
