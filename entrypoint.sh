#!/bin/sh
# First start: build the USDA food database in the background (the app works meanwhile,
# custom foods and the diary are available; USDA search appears when the import finishes).
if [ ! -f "$FUEL_DATA/usda.db" ]; then
  echo "No USDA database yet - importing in the background (about 5-15 min, ~450 MB download)"
  (python -m app.importer --dl-dir "$FUEL_DATA/dl" --out "$FUEL_DATA/usda.db" 2>&1 | sed 's/^/[import] /') &
fi
exec uvicorn app.main:app --host 0.0.0.0 --port 8420 --proxy-headers --forwarded-allow-ips='*'
