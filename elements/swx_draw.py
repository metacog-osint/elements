"""How a space weather event is drawn on the map. None of these hazards is a point, and NOAA's scales place each
one only in words, so each shape is as loose as those words.

- Geomagnetic storm (G): NOAA's scale names a geomagnetic latitude for G2 to G5, as where aurora "has been seen as
  low as ... (typically 55° geomagnetic lat.)". The line drawn is that latitude, north and south, on a centred
  dipole (the geomagnetic poles of IGRF-14 for 2025). It is read from NOAA's sentence, never held here; NOAA does not
  say which geomagnetic coordinate system it means, and systems differ by a few degrees, so the line is dashed and
  is not a forecast of the aurora or a limit of the effects. For G1 NOAA names no latitude ("high latitudes"), so
  no line is drawn: a mark at each geomagnetic pole.
- Radio blackout (R): NOAA's scale places the effect "on sunlit side" of Earth and names no smaller area. The shape
  is the sunlit half of Earth at the flare's peak, with the point where the Sun was overhead. Its edge is the
  day-night line at that minute (astronomy, exact to a small fraction of a degree), not a measured limit.
- Solar radiation storm (S): NOAA's scale places the effects in "the polar regions" and names no boundary, so none
  is drawn: a mark at each geomagnetic pole."""
import math
import re
from datetime import datetime, timezone

# Geomagnetic (dipole) poles for 2025 from IGRF-14, as tabulated by the World Data Center for Geomagnetism, Kyoto
# (https://wdc.kugi.kyoto-u.ac.jp/poles/polesexp.html, read 11 Dec 2026): 80.8N 72.8W and 80.8S 107.2E.
POLES = {"north": [-72.8, 80.8], "south": [107.2, -80.8], "model": "IGRF-14, 2025",
         "source": "World Data Center for Geomagnetism, Kyoto", "url": "https://wdc.kugi.kyoto-u.ac.jp/poles/polesexp.html"}
LATITUDE = re.compile(r"(\d{2})\s*°\s*geomagnetic\s+lat", re.I)
STEP = 3   # degrees between the points of a line


def named_latitude(words: dict | None) -> tuple[int, str] | None:
    """(geomagnetic latitude, NOAA's sentence) when NOAA's words for a level name one, else None."""
    for part in (words or {}).get("effects") or []:
        text = part.get("text") if isinstance(part, dict) else None
        m = LATITUDE.search(text or "")
        if m and 20 <= int(m.group(1)) <= 80:
            return int(m.group(1)), " ".join(text.split())
    return None


def _norm(lon: float) -> float:
    return (lon + 180.0) % 360.0 - 180.0


def dipole_line(latitude: float, south: bool = False) -> list[list[float]]:
    """[lon, lat] points of the line of `latitude` degrees geomagnetic (centred dipole), west to east from -180 to
    180, in the north or the south. The line is a circle of 90 - latitude degrees about the geomagnetic pole; for
    every latitude drawn here it encloses the geographic pole, so it crosses each meridian once."""
    lon0, lat0 = POLES["south" if south else "north"]
    p0, c = math.radians(lat0), math.radians(90.0 - latitude)
    pts = []
    for b in range(0, 360, STEP):
        th = math.radians(b)
        lat = math.asin(math.sin(p0) * math.cos(c) + math.cos(p0) * math.sin(c) * math.cos(th))
        lon = math.radians(lon0) + math.atan2(math.sin(th) * math.sin(c) * math.cos(p0),
                                             math.cos(c) - math.sin(p0) * math.sin(lat))
        pts.append([_norm(math.degrees(lon)), math.degrees(lat)])
    pts.sort()
    # close the line at the date line: the latitude there, between the last point and the first
    (x0, y0), (x1, y1) = pts[-1], pts[0]
    edge = y0 + (y1 - y0) * (180.0 - x0) / ((x1 + 360.0) - x0)
    pts = [[-180.0, edge]] + pts + [[180.0, edge]]
    return [[round(x, 2), round(y, 2)] for x, y in pts]


def subsolar(when: datetime) -> tuple[float, float]:
    """(lon, lat) of the point where the Sun is overhead at `when`, from the Astronomical Almanac's low-precision
    formulas for the Sun (good to about 0.01 degrees between 1950 and 2050)."""
    n = (when.astimezone(timezone.utc) - datetime(2000, 1, 1, 12, tzinfo=timezone.utc)).total_seconds() / 86400.0
    mean_lon = math.radians((280.460 + 0.9856474 * n) % 360.0)
    g = math.radians((357.528 + 0.9856003 * n) % 360.0)
    lam = mean_lon + math.radians(1.915 * math.sin(g) + 0.020 * math.sin(2 * g))
    eps = math.radians(23.439 - 0.0000004 * n)
    dec = math.asin(math.sin(eps) * math.sin(lam))
    ra = math.atan2(math.cos(eps) * math.sin(lam), math.cos(lam))
    gmst = (18.697374558 + 24.06570982441908 * n) % 24.0
    return _norm(math.degrees(ra) - gmst * 15.0), math.degrees(dec)


def sunlit_ring(lon_s: float, dec: float) -> list[list[float]]:
    """The sunlit half of Earth as one ring of [lon, lat]: the day-night line from 180 W to 180 E, closed over the
    pole that is in daylight. (Sun on the horizon at the surface; twilight and the atmosphere are left out.)"""
    d = math.radians(dec if abs(dec) >= 0.2 else (0.2 if dec >= 0 else -0.2))   # at an equinox the line runs pole to pole
    line = []
    for lon in range(-180, 181, STEP):
        lat = math.degrees(math.atan(-math.cos(math.radians(lon - lon_s)) / math.tan(d)))
        line.append([float(lon), round(lat, 2)])
    pole = 90.0 if d > 0 else -90.0
    return line + [[180.0, pole], [-180.0, pole], line[0]]


def shape(event: dict, words: dict | None) -> dict:
    """What the page draws for one event, with the sentence that says what the shape is and is not."""
    scale = event.get("scale")
    if scale == "G":
        named = named_latitude(words)
        if named:
            lat, quote = named
            return {"kind": "geomagnetic-latitude", "latitude": lat, "quote": quote,
                    "north": dipole_line(lat), "south": dipole_line(lat, south=True),
                    "says": f"Dashed lines: {lat}° geomagnetic latitude, north and south, the latitude NOAA's scale "
                            f"names for G{event.get('level_max')} as where aurora has typically been seen. Drawn on a "
                            "simple dipole model of Earth's field; not a forecast of the aurora and not a limit of the "
                            "storm's effects."}
        return {"kind": "poles", "says": "NOAA's scale names no latitude for this level, so no line is drawn: the marks "
                                         "sit on the two geomagnetic poles."}
    if scale == "R":
        try:
            at = datetime.fromisoformat(str(event.get("peak")).replace("Z", "+00:00"))
        except ValueError:
            return {"kind": "none", "says": "No peak time in the data, so the sunlit side is not drawn."}
        lon, dec = subsolar(at)
        moment = "the reading that showed its highest level" if event.get("times") == "read" else "the flare's peak"
        return {"kind": "sunlit-side", "at": event["peak"], "subsolar": [round(lon, 2), round(dec, 2)],
                "ring": sunlit_ring(lon, dec),
                "says": f"Shaded: the sunlit side of Earth at {moment}, where NOAA's scale places the effect; NOAA "
                        "names no smaller area. The edge is the day-night line at that minute, not a measured limit "
                        "of the blackout. The label is where the Sun was overhead."}
    return {"kind": "poles", "says": "NOAA's scale places the effects in the polar regions and names no boundary, so "
                                     "none is drawn: the marks sit on the two geomagnetic poles."}
