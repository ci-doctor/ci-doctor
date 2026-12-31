#!/usr/bin/env bash
# `sandbox-check`, inside a shell: is the sandbox tight, and does ci-doctor work with each kind of internal registry?
set -uo pipefail
fail=0
pass() { local what=$1; echo "ok    $what"; }
miss() { local what=$1; echo "FAIL  $what"; fail=1; }

# curl exits 0 on any HTTP answer, so even a 403 from the site itself counts as reached.
blocked() { local url=$1; if curl -s -m 5 -o /dev/null "$url"; then miss "$url is reachable"; else pass "$url is blocked"; fi; }
reached() { local url=$1; if curl -s -m 10 -o /dev/null "$url"; then pass "$url is reachable"; else miss "$url is blocked"; fi; }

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
