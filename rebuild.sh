#!/bin/sh
# Rebuild and restart Fuel (and the Claude bridge container, if it is set up in .env).
# Under podman, 'up --build' alone fails with "address already in use" while the old container is running,
# so stop it first.
# If a network called 'gate' exists (see compose.gate.yaml), Fuel joins it, so a reverse proxy container can reach it.
# With podman that depends on who runs this: root (sudo ./rebuild.sh) and your own user each have their own networks.
cd "$(dirname "$0")" || exit 1
F="-f compose.yaml"
if docker network inspect gate >/dev/null 2>&1; then F="$F -f compose.gate.yaml"; fi

UP="$F"
if grep -q '^FUEL_AI_BRIDGE_TOKEN=.' .env 2>/dev/null; then
  DIR=$(grep '^FUEL_CLAUDE_DIR=' .env | head -1 | cut -d= -f2-)
  if [ ! -f "$DIR/.credentials.json" ]; then
    echo "No Claude login found at FUEL_CLAUDE_DIR ('$DIR'). Set it in .env to your .claude folder, then run this again." >&2
    echo "Nothing was changed. (To run without the Claude bridge, empty FUEL_AI_BRIDGE_TOKEN.)" >&2
    exit 1
  fi
  UP="$F --profile bridge"
fi

# Build first, so a failed build leaves the running version alone.
docker compose $UP build && docker compose $F --profile bridge down && docker compose $UP up -d
