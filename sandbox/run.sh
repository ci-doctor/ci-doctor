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
trap 'compose down --volumes --remove-orphans --timeout 1 >/dev/null 2>&1' EXIT
# Without -p: compose labels an image with its project, so a name per run would leave a copy each time.
docker compose -f "$(dirname "$0")/compose.yml" build --quiet --with-dependencies "$network"
# Start everything once first: if that fails, only the logs say why, and the trap is about to delete them.
compose run --rm -T "$network" true || { compose logs >&2; exit 1; }
compose run --rm "$network" "$@"
