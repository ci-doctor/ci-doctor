# Network sandbox

A shell with this checkout's ci-doctor, on a network that is cut off on purpose, to see what people
behind a firewall see. You run it by hand and need Docker.

```sh
mise run sandbox none     # no internet, only the internal registry
mise run sandbox github   # the same, plus GitHub
mise run sandbox gitlab   # the same, plus gitlab.com
```

Without mise: `sandbox/run.sh none`. Every run rebuilds what changed, so it needs internet.

## Try it

Inside the shell you are in `/work`, with a failed pytest log:

```sh
sandbox-check                                     # is it cut off, and do all three registries work?
ci-doctor registry add official=/registry
ci-doctor matchers examine official/pytest failed.log   # the lines that matcher picks out
```

A command after the network runs instead of a shell: `mise run sandbox none sandbox-check`.

## What's in it

```text
              ┌─ network: github ─────────────────────┐
  you ──▶     │  shell ──▶ registry.internal          │
              │    └─────▶ github-proxy ──────────────┼──▶ GitHub only
              └───────────────────────────────────────┘
```

`gitlab` looks the same with its own proxy. `none` has no proxy, so there is no way out.

| Path | What it is |
|---|---|
| `run.sh` | Start here: builds, opens one shell, and removes the containers and networks when you leave; the images stay |
| `compose.yml` | Which container is on which network |
| `shell/` | The image, used by the shells and the registry: ci-doctor, a copy of the official matchers, `sandbox-check` and the sample log |
| `registry/` | Serves that copy over HTTPS and git |
| `proxy/` | The way out, and in `allow/` the hosts each network may reach |

## The internal registry

`matchers.cidoc.dev` is blocked everywhere. The copy is from when the image was built, in the three
forms ci-doctor reads:

```sh
ci-doctor registry add official=/registry
ci-doctor registry add official=https://registry.internal/
ci-doctor registry add official=git+https://registry.internal:8443/matchers
```

For a fresh copy: `docker compose -f sandbox/compose.yml build --no-cache registry`.

## Tokens

`CI_DOCTOR_GITHUB_TOKEN` and `CI_DOCTOR_GITLAB_TOKEN` are passed from your environment, each only to
its own network:

```sh
CI_DOCTOR_GITHUB_TOKEN=... mise run sandbox github        # a read-only token
GITHUB_REPOSITORY=owner/repo ci-doctor analyze <run id>   # inside
```

## Letting another host through

Add it to `proxy/allow/github` or `proxy/allow/gitlab`, one regular expression per line. GitHub's come
from `domains.actions` in <https://api.github.com/meta>. A refused host shows up in the proxy's log:

```sh
docker logs "$(docker ps -qf name=github-proxy)"   # from another terminal, while the shell is open
```

The shells can still reach services on your own machine, unless its firewall refuses them.
