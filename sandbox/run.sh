#!/usr/bin/env bash
# run.sh github|gitlab|none [command...]: a shell (or one command) on that network, cleaned up after.
set -euo pipefail
network=${1:-}
case "$network" in
  github | gitlab | none) shift ;;
  *) echo "usage: $0 github|gitlab|none [command...]" >&2; exit 2 ;;
esac
# One project per run, so closing one shell doesn't stop the registry of another.
compose() { docker compose -f "$(dirname "$0")/compose.yml" -p "ci-doctor-sandbox-$network-$$" "$@"; }
trap 'compose --profile "*" down --timeout 1 >/dev/null 2>&1' EXIT
services=("$network" registry)
[[ "$network" == none ]] || services+=("$network-proxy")
compose build --quiet "${services[@]}"
compose run --rm "$network" "$@"
