#!/usr/bin/env bash
# run.sh github|gitlab|none [command...]: a shell (or one command) on that network, cleaned up after.
set -euo pipefail
network=${1:-}
case "$network" in
  github | gitlab | none) shift ;;
  *) echo "usage: $0 github|gitlab|none [command...]" >&2; exit 2 ;;
esac
# One project per run, so closing one shell doesn't stop the registry of another.
project=ci-doctor-sandbox-$network-$$
compose() { docker compose -f "$(dirname "$0")/compose.yml" -p "$project" "$@"; }
# --remove-orphans: the shell itself, still running when its terminal was closed.
trap 'compose --profile "*" down --volumes --remove-orphans --timeout 1 >/dev/null 2>&1' EXIT
services=("$network" registry)
[[ "$network" == none ]] || services+=("$network-proxy")
# Under one name: compose labels an image with its project, so a name per run would leave a copy each time.
project=ci-doctor-sandbox compose build --quiet "${services[@]}"
compose run --rm "$network" "$@"
