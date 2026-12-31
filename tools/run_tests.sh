#!/usr/bin/env bash
# The offline test suite (standard library only), run by the workflows:
#   bash tools/run_tests.sh ci      the files ci.yml runs
#   bash tools/run_tests.sh extra   the files tests-extra.yml runs
#   bash tools/run_tests.sh         both, ci first (update.yml, before it collects or deploys anything)
# Stops at the first file that fails, with that file's exit status.
set -e
cd "$(dirname "$0")/.."
group="${1:-all}"
case "$group" in ci|extra|all) ;; *) echo "usage: $0 [ci|extra|all]" >&2; exit 2 ;; esac

if [ "$group" != extra ]; then
  python tests/test_elements.py
  python tests/test_volcanoes.py
  python tests/test_weather.py
  python tests/test_tsunami_drought.py
  python tests/test_meteoalarm.py
  python tests/test_emsc_nifc.py
  python tests/test_history.py
  python tests/test_rev21.py
  python tests/test_firms_store.py
  python tests/test_wider.py
  python tests/test_lead.py
  python tests/test_empty_states.py
  python tests/test_radiation.py
  python tests/test_swx.py
  python tests/test_recomputed.py
  python tests/test_tic_archive.py
  python tests/test_tic_archive_private.py
  python tests/test_archive_lanes.py
  python tests/test_no_names.py
  python tests/test_site_links.py
fi
if [ "$group" != ci ]; then
  python tests/test_source_health.py
  python tests/test_collect_save.py
  python tests/test_committed_data.py
  python tests/test_site_build.py
  python tests/test_feeds.py
  python tests/test_parsers_malformed.py
fi
