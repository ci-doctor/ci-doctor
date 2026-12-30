# Network sandbox

A shell with this checkout's ci-doctor, on a network that is cut off on purpose. For trying what
people behind a firewall see. It needs Docker, and CI doesn't run it.

```sh
mise run sandbox github   # reaches GitHub and the internal registry, nothing else
mise run sandbox gitlab   # the same for gitlab.com
mise run sandbox none     # the internal registry only
```

Without mise: `sandbox/run.sh none`. A command after the network runs instead of a shell:

```sh
mise run sandbox none bash /sandbox/check.sh   # is it tight, and do all three registries work?
```

The first run builds the image, which needs internet. Later runs rebuild only what changed.

## The internal registry

A copy of the official matchers, from when the image was built, in the three forms ci-doctor reads:

```sh
ci-doctor registry add official=/registry
ci-doctor registry add official=https://registry.internal/
ci-doctor registry add official=git+https://registry.internal:8443/matchers
```

`matchers.cidoc.dev` is blocked everywhere. `failed.log`, in the folder you start in, is a failed pytest run.

## Tokens

`CI_DOCTOR_GITHUB_TOKEN` and `CI_DOCTOR_GITLAB_TOKEN` are passed from your environment, each only to its own network:

```sh
CI_DOCTOR_GITHUB_TOKEN=$(gh auth token) mise run sandbox github
GITHUB_REPOSITORY=owner/repo ci-doctor analyze <run id>   # inside
```

## How it blocks

The shells are on Docker networks marked `internal`, which have no route out. A proxy beside
`github` and `gitlab` is their only exit, and it allows the hosts in [`allow/`](allow), one regular
expression per line. The shells can still reach services on your own machine, unless its
firewall refuses them. GitHub's come from `domains.actions` in <https://api.github.com/meta>. A refused
host shows up in the proxy's log:

```sh
docker logs "$(docker ps -qf name=github-proxy)"   # from another terminal, while the shell is open
```
