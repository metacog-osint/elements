# Elements

**Earthquakes, volcanoes, cyclones, weather warnings, floods, droughts, fires, disaster mapping and US nuclear reactor reports, as the issuing authorities report them, on one map.**
Map: https://elements.theintelligence.company/ · Feed: https://elements.theintelligence.company/data/feed.geojson

Elements collects natural-hazard alerts every hour, straight from the authorities that issue them:

| Source | What it gives | Licence |
|---|---|---|
| USGS earthquake summary feed (M4.5+, past 7 days) | Origin, magnitude, depth and the PAGER impact alert | US public domain |
| USGS Volcano Hazards Program, elevated volcanoes | Alert level and aviation colour code for US volcanoes above Normal, with the change and the observatory's synopsis | US public domain |
| NOAA National Weather Service alerts (api.weather.gov) | Warnings and watches rated Severe or Extreme, by polygon or county | US public domain |
| NOAA Storm Prediction Center Day 1 convective outlook | Risk areas from Marginal to High | US public domain |
| NOAA tsunami warning centres (NTWC, PTWC): Atom feeds and CAP messages | Tsunami messages from the last 7 days, with the earthquake's preliminary magnitude | US public domain |
| MeteoAlarm (EUMETNET): warnings of 39 European national weather services, one CAP JSON file per country | Yellow, orange and red warnings in force, by the service's polygon or a point in each region named | CC BY 4.0; data provided by EUMETNET members |
| MeteoAlarm geocodes file (region outlines; one point per region kept) | Places warnings that name regions without a polygon | No licence stated (not verified); credited |
| US Drought Monitor (NDMC University of Nebraska-Lincoln, USDA, NOAA, NASA) | Weekly share of the US in each drought category, and the map | Authorized for third-party use with attribution |
| EMSC event service (seismicportal.eu), M4.5+, past 7 days | A second, independent earthquake catalogue: corroborates USGS events and adds those USGS lists below 4.5 | CC BY 4.0 |
| NIFC WFIGS current incident locations | US wildfires still being fought or found in the last 14 days: size, containment, county | No licence stated (not verified); credited |
| GDACS event list (EC Joint Research Centre and UN OCHA), current events from the past 14 days | Alerts for cyclones, floods, droughts, volcanoes, earthquakes and wildfires | No reuse grant stated; credited |
| NOAA National Hurricane Center (CurrentStorms.json) | Active Atlantic and eastern Pacific storms | US public domain |
| Copernicus EMS rapid-mapping activations | Disasters an authority asked the EU to map from satellite imagery | Free and open, © European Union |
| NASA FIRMS (VIIRS on NOAA-20 and NOAA-21; Suomi-NPP still asked, its data delivery ended 2 Nov 2026), past 24 hours | Fire and heat detections, in half-degree cells and per country | NASA open data, with acknowledgement of LANCE FIRMS |
| NASA FIRMS yearly country files (VIIRS NOAA-20, standard processing, from 1 Apr 2018), counted per country and day in `catalog/firms_climatology.json.gz` | The seasonal baseline for fire anomalies | NASA open data (CC0 for NASA-led missions), credited to NASA FIRMS |
| US Nuclear Regulatory Commission, Event Notification Reports (newest 5 business days) | Power reactor and fuel cycle facility events reported to the NRC, with the emergency class declared (Unusual Event to General Emergency) | US Government work, not subject to copyright |
| US Nuclear Regulatory Commission, Power Reactor Status Report (daily year file) | Each US reactor unit's power, percent of full, as the licensee reported it that morning | US Government work, not subject to copyright |
| FEMA Nuclear Plant Power Reactor Status service (read once, into `catalog/us_reactors.json`) | Where each reactor unit is | No licence stated (not verified); credited |
| Noisefloor's space weather file (`https://noisefloor.theintelligence.company/data/swx/current.json`, contract `nf-swx/1`): NOAA Space Weather Prediction Center products, collected once by Noisefloor | Geomagnetic storms, solar radiation storms and radio blackouts on NOAA's G, S and R scales, as events with a start, a peak and an end; NOAA's forecasts beside them. A storm in progress is a feed item; the history log keeps each one | NOAA content US public domain; Elements reads Noisefloor's file and no space weather source itself |

## How it reads the sources

- PAGER and GDACS alerts are model estimates of impact, issued within minutes and revised. Elements keeps each
  authority's own ladder (`pager:yellow`, `gdacs:red`, `cems:activated`); anything above the bottom rung is an anomaly.
- GDACS returns at most 100 events per query, so Elements asks twice: every orange and red alert, then green cyclones,
  floods, volcanoes and droughts. Green earthquakes are left to USGS, and green wildfires (hundreds a fortnight) are
  not collected. An empty answer means nothing matched, not a failure.
- A GDACS alert is the highest the event has reached; the latest episode's alert is kept beside it. For cyclones,
  GDACS pairs the storm's latest stage with the event's maximum wind, so Elements gives the wind alone.
- GDACS's list for the past 14 days includes events it has ended (`iscurrent` false). Those leave the feed and
  the page and go to `data/ended.geojson` and the history log, with `valid_until` set to GDACS's own end date. A
  current event whose latest report is more than 7 days old is treated as ended too, so a current event's
  `valid_until` is 7 days after its latest report.
- Copernicus activations are shown when open or less than 60 days old.
- FIRMS gives detections, not fires: a fire is counted on every overpass, and gas flares, volcanoes and industrial
  heat are detected too. With the free key (`FIRMS_MAP_KEY`, an Actions secret) Elements uses the FIRMS API, which
  adds real-time detections; without it, FIRMS's public files, about three hours behind. Each country's daily count
  is kept in `data/firms_daily.json` to build a baseline (kept without a time limit); the hourly cells are not committed.
  A country's count is an anomaly only when it is high against both its past 28 days and the same weeks of earlier
  years (`doctrine/method.md`, Fires); the seasonal record is rebuilt once a year with `tools/firms_climatology.py`,
  when FIRMS publishes the last year's files.
- MeteoAlarm warnings: orange and red are one feed item each (red is an anomaly, as NWS Extreme is); yellow, hundreds
  a day, are counted per country in the feed and drawn one by one on the map, and each is also logged once (and again
  when it changes) in `history/meteoalarm/`. Green messages and all-clears are dropped. A country whose file fails
  keeps its warnings until they expire; `data/meteoalarm.json` is not committed.
- Each event is drawn at the point its source gives, and its country is the one that point falls in (offshore events
  have none). Cyclones, floods and droughts reach well beyond their point.
- NRC reports are the licensees' own, published by the NRC unevaluated (graded B2). An event at Unusual Event or above
  is an anomaly for 72 hours from its notification, unless retracted; Non Emergency reports are routine. A reactor
  reported at 0% after 20% or more the day before is a shutdown, an anomaly while it holds within 72 hours on a unit
  that rarely does it (its own last 30 days). That flag is Elements' own statistic: the NRC gives no alert level for a
  reactor's power. Elements gives the NRC's numbers and never a cause.
- Space weather storms come from one file that Noisefloor publishes for every program; a level is NOAA's own, and
  Elements computes none. A file more than 3 hours old is no reading, never a quiet one. Each storm is drawn only
  as far as NOAA's words place it (`doctrine/method.md`, Space weather storms).
- The feed and the map show what is active now. Nothing is thrown away: every item is kept after it leaves the feed
  (history, below), and `data/ended.geojson` lists the items that ended in the last 7 days, for readers that ask what
  happened in a window. NWS's active list drops a warning the moment it runs out, so each run also asks NWS for every
  Severe and Extreme alert issued since the last run, active or not: a warning issued and ended between two runs is
  still recorded.

## History

Elements keeps its own historical record, part of The Intelligence Company's historical dataset. Each run compares
the feed with the items open after the last run and writes one line per change to `history/log/YYYY/MM/DD.jsonl`
(closed days gzipped once): `new`, `changed` (the tier or alert level moved) and `ended` (left the feed while its
source was read successfully, so a failed fetch never ends anything). Every line carries the full item as it stood,
with first and last sighting, end time, end reason (superseded, aged out of its 7-day window, reached or left
before its stated end, or left the feed), peak tier and the number of updates. An earthquake keeps one history
through a change of its USGS id. `history/state.json` holds
the items open now. The format (`tic-history/1`) is written for the doctrine kit to adopt for every program. From 31
Oct to 14 Nov 2026 the log was rebuilt from this repository's git history of `data/` (`tools/history_backfill.py`;
limits in `history/README.md`).

Elements publishes measurements of what an authority said, and two flags that are its own statistics from those
figures. One marks a US reactor unit newly at 0% power where that is rare for it. The other marks a country with far
more fire detections than is usual for it. Every item is in The Intelligence Company's feed contract
v2 (`tic-feed/2`), and passes the doctrine kit's tradecraft linter before it is published. Method:
`doctrine/method.md`.

Not yet covered: weather warnings outside the US and Europe (WMO's worldwide Severe Weather Information Centre may
not be republished; other countries are added as their licences are checked), volcanoes outside the US beyond
GDACS's alerts (the Smithsonian's daily report refuses automated readers) and radiation dose-rate monitoring (EPA
RadNet offers only whole-year files per city; EURDEP's European data need each provider's written agreement).

## Running it

```
python tools/elements.py collect   # fetch every source into data/ (a failing source keeps its last good data)
python tools/elements.py history   # log new, changed and ended items in history/ against the last run
python tools/elements.py build     # write site/ (map page, feed.geojson, ended.geojson, fires.json, meteoalarm.json, wildfires.json, reactors.json, health.json)
python tools/elements.py check     # the feed passes the doctrine kit's linter; registers are valid
python tests/test_elements.py
python tests/test_volcanoes.py
python tests/test_weather.py
python tests/test_tsunami_drought.py
python tests/test_meteoalarm.py
python tests/test_emsc_nifc.py
python tests/test_history.py
python tests/test_radiation.py
python tools/history_backfill.py --force   # rebuild history/ from the git history of data/ (before the step goes live)
python tools/build_counties.py   # refresh catalog/us_counties.json from the Census Gazetteer (yearly)
python tools/build_reactors.py   # refresh catalog/us_reactors.json from FEMA's reactor service (when a unit is added or renamed)
python tools/build_meteoalarm_areas.py   # refresh catalog/meteoalarm_areas.json when MeteoAlarm publishes new geocodes
```

Standard-library Python only. `update.yml` runs hourly: collect, commit `data/` when its content changed, build and
publish to GitHub Pages.

Code under the GNU AGPL-3.0 (`LICENSE`); shared and third-party files keep their own licences, listed in `NOTICE`. Country outlines from Natural Earth (public domain); map drawn with Leaflet (BSD
2-Clause). A project of The Intelligence Company.

## AI assistance

The Intelligence Company builds and maintains this repository with AI coding agents (Anthropic's Claude Code).
Automated tests run on each pull request.
