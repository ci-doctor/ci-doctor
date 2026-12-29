#!/usr/bin/env bash
# Inside a shell: is the sandbox tight, and does ci-doctor work with each kind of internal registry?
set -uo pipefail
fail=0
pass() { echo "ok    $1"; }
miss() { echo "FAIL  $1"; fail=1; }

# curl exits 0 on any HTTP answer, so even a 403 from the site itself counts as reached.
blocked() { if curl -s -m 5 -o /dev/null "$1"; then miss "$1 is reachable"; else pass "$1 is blocked"; fi; }
reached() { if curl -s -m 10 -o /dev/null "$1"; then pass "$1 is reachable"; else miss "$1 is blocked"; fi; }

blocked https://matchers.cidoc.dev
if curl -s --noproxy '*' -m 5 -o /dev/null https://1.1.1.1; then miss "a way around the proxy"; else pass "no way around the proxy"; fi
case "${HTTPS_PROXY:-}" in
  *github*) reached https://api.github.com ;;
  *gitlab*) reached https://gitlab.com ;;
  *) blocked https://github.com ;;
esac

for registry in /registry https://registry.internal/ git+https://registry.internal:8443/matchers; do
  XDG_CONFIG_HOME=$(mktemp -d) XDG_CACHE_HOME=$(mktemp -d)
  export XDG_CONFIG_HOME XDG_CACHE_HOME
  # `examine` prints only what the matcher selected; `analyze` would show the log's end without one.
  out=$(ci-doctor registry add "official=$registry" 2>&1 && ci-doctor matchers examine official/pytest /work/failed.log 2>&1)
  if grep -q 'FAILED tests/test_math.py::test_add' <<<"$out"; then
    pass "matchers from $registry"
  else
    miss "matchers from $registry"
    echo "$out"
  fi
done
exit $fail
