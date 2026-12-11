# Space weather fixtures

Noisefloor's `data/swx/current.json`, contract `nf-swx/1`.

- `current_live.json`: the live file of 11 Dec 2026, 02:03 UTC, as published (every scale below level 1). Long lists
  are cut short: the last 8 rows of `indices.kp_3h`, the first 8 of `indices.kp_forecast`, two rows of each
  scintillation list.
- `current_storm.json`: the same file with invented readings and notices, for the tests: G2 in progress, S1 in
  progress, R below 1 after an M5.2 flare that peaked at 09:42 UTC on 10 Dec, and NOAA-style watch, warning, alert
  and summary rows. None of it happened.
- `current_episodes.json`: the storm file with two keys the contract does not carry yet, `episodes` (the collector's
  own start, peak and end per NOAA scale) and `scale_text` (NOAA's wording), to test the reader's path for them.

NOAA's own scale wording is in `catalog/noaa_scales.json`.
