# The pipelines

What runs where, and why it runs there. The branch rules themselves are
[CONTRIBUTING §3](../CONTRIBUTING.md#3-branches); this is the CI side of them.

One rule shapes the whole thing: **a check lives at the cheapest point that can
catch it.** Fast feedback on every pull request, publishing only from `master`.

---

## The flow

```mermaid
flowchart TD
    F["feat/… · fix/… · docs/…"] -->|PR, squash-merged| M[master]
    M -->|push| CI[ci.yml]
    CI -->|all-green| REL[release.yml]
    REL -->|opens, updates| RC["PR: next candidate"]
    REL -->|opens, updates| ST["PR: promote to stable"]
    RC -->|merged| PRE["tag · prerelease · PyPI"]
    ST -->|merged| PUB["tag · GitHub Release · PyPI"]
    PUB --> DOC["docs.yml → GitHub Pages"]
```

`master` is the only long-lived branch, and [rulesets](#rulesets) protect it. Work
reaches it only as a squash-merged PR; the `ci-doctor-release` GitHub App,
which `release.yml` uses, opens the release PRs and pushes the tags.

| Event | Workflows |
|---|---|
| PR into `master` | `ci` · `conventions` · `security` · `release-gate` |
| push to `master` | `ci` · `security`, then `release` once `all-green` passed |
| a stable release | `docs` |
| weekly cron | `security` |

---

## `ci.yml`

Jobs are independent so one red check names the kind of problem. `all-green` depends on
all of them and is the only `ci` check the ruleset requires, so adding a job or a Python
version never needs a ruleset edit. A new job must be added to its `needs`, or nothing
requires it.

It also runs on every push to `master`. "Branch must be up to date" is off, so what lands
can differ from what the PR tested, and then everything runs again on the result. When the
PR was green and up to date with `master`, it is the same code (`scope` finds out), and only
one `test` leg and `sonar` run: Sonar compares PRs against `master`, so it needs that
baseline. Each master commit runs to the end; on a PR, a new commit cancels the older run.

| Job | Does | Notes |
|---|---|---|
| `scope` | On `master`: was the PR green and up to date when it was merged? | Any doubt or API error means no, and everything runs. |
| `test` | `pytest --cov` on Python 3.11–3.14, on Linux (x86 and Arm) and Windows | `fail-fast: false` — *which* versions break is the useful answer. Coverage lands on the run summary page; the 3.11 leg also uploads `coverage.xml` for Sonar. |
| `lint` | `ruff check` (incl. `S`), `ruff format --check`, markdown formatting, `ty` | `ty` runs over `ci_doctor` only: a type error in the shipped package is what reaches a user. |
| `docs` | `npm run build` of the site | Build only. Publishing is `docs.yml`, so a PR cannot touch what is live. |
| `leaks` | `gitleaks` over the PR's whole history | `fetch-depth: 0` — a secret added and then removed is still a leak. |
| `sonar` | SonarQube Cloud analysis via `sonarqube-scan-action`, with the coverage from `test`; configured by `sonar-project.properties` | Skipped on fork PRs, which get no secrets; `all-green` counts a skip as a pass. Dependabot PRs read `SONAR_TOKEN` from the Dependabot secrets. On a PR a failed quality gate fails the job; on `master` it doesn't, or it would hold up releases. |
| `all-green` | Fails unless every job above succeeded or was skipped | `if: always()`, so a failed or cancelled job turns it red instead of leaving it pending. |

## `conventions.yml`

A squash merge makes the PR title the commit on `master`, and `release.yml` reads its type
to compute the version, so the title is what must be a Conventional Commit. A bash regex
checks it (the same types and 72-character limit as `.commitlintrc.yml`, without Node), and
the job checks the branch is `<type>/<slug>`. Dependabot's PRs skip both: it names its own branches and writes
its own titles (often over 72 characters), and its `build(deps)` prefix never ships.

It is its own workflow because renaming a PR fires only the `edited` event. In `ci.yml`
that event would re-run the whole suite on every description edit — and re-running from
the Checks tab reuses the old title.

## `security.yml`

Separate from `ci.yml` for one reason: **the weekly cron**. A CVE is published
after your last commit, so without a schedule it would surface only on whatever
PR happens next — which for a small team can be weeks.

It runs on PRs (where it matters) and, for `codeql` alone, on pushes to `master` (the baseline it
compares a PR against), not on branch pushes: a branch with a PR is covered by the PR run. It is
not a required check — a CVE published today should not block an unrelated PR.

| Job | Does |
|---|---|
| `codeql` | GitHub's dataflow analysis for Python. Findings land in the repo's Security tab. |
| `deps` | `pip-audit` over the locked runtime dependencies, against the OSV database. `--no-dev`: an SBOM and a CVE report should describe what a user installs, not our tooling. |
| `actions` | `zizmor` over the workflow files themselves — script injection via `${{ }}`, over-broad permissions, loose action refs. |

`ruff`'s `S` ruleset (flake8-bandit) is the fourth piece and runs inside `ci.yml`'s
`lint` job, because ruff already vendors it — no extra tool, no extra job.

**zizmor policy.** [`.github/zizmor.yml`](../.github/zizmor.yml) sets `ref-pin`
rather than the default `hash-pin`. Hash-pinning is stricter, but only pays off
with a bot to bump the hashes; without one it just freezes actions wherever they
were the day they were added.

## `release-gate.yml`

Every PR but the release App's: the packaging `release.yml` will do, minus publishing.

| Job | Does |
|---|---|
| `distributions` | `uv build` + `twine check`, then installs the wheel and the sdist and runs each: catches metadata PyPI rejects, and a file or entry point missing from the package. |
| `schema` | `ci-doctor config --schema` still generates valid JSON |
| `sbom` | The CycloneDX SBOM generates and parses |

`release.yml` builds everything before it pushes the tag, so a packaging error fails the
release with nothing published — the first alpha failed the other way round, tag first.
These three stay on PRs because they are cheap and name the PR that broke packaging.

## `release.yml`

The process is [GUIDELINES §8](../GUIDELINES.md#8-releases); this is how it runs. The last job of
`ci` starts it for each `master` commit whose `all-green` passed. Started by hand, it checks the
same: a commit that is not on `master`, or didn't pass, is refused.

1. **`publish`.** `scripts/release_plan.py` reads the version in `pyproject.toml`. If it has no
   GitHub Release yet, a release PR was just merged, so it is published: build → install and run it → tag → PyPI →
   GitHub Release, with the schemas, the SBOM and provenance. Candidates run the same steps.
   Only stable is built from its candidate's tag, with a commit for the version, and deploys the docs.
2. **`docs`**, after a stable release only.
3. **`pull-requests`** refreshes the two release PRs from the tip of `master`.

**A failure halfway** is fixed by "Re-run failed jobs". The GitHub Release comes last, so a version
without one is unfinished: the re-run builds the same tag again, and PyPI skips files it has.
If a stable build itself is broken, a re-run can't help, and the bot can't propose the next
candidate either: fix it on `master` and set the next candidate's version by hand, in a PR.

**What it refuses to publish.** A candidate whose version no longer fits the commits (a breaking
change landed just before the merge) gets a corrected PR instead. Both release PRs edit the
version line, so once a newer candidate is merged, an old promote PR conflicts until the bot updates it.

**No checks on the two release PRs.** They change only the version, and the bot rewrites them after
every merge. Their jobs are skipped, which the ruleset counts as passed. Once one is merged, `ci` runs in
full on that commit, before anything is published.

**The release App.** `v*` tags are behind a ruleset, so tags are pushed as the `ci-doctor-release`
GitHub App. It also opens the PRs: on PRs opened with `GITHUB_TOKEN`, someone has to approve each run.
It needs *contents* and *pull requests*, read and write.

**The trigger.** `ci.yml` starts this workflow, instead of `workflow_run` watching for `ci` to
finish: that trigger also reacts to runs from forks, and PyPI may
[stop trusting it](https://docs.pypi.org/trusted-publishers/troubleshooting/).

**Caching is off here.** A restored cache is writable by any branch's workflow; in a job that
publishes, that trades a few seconds for a wider supply chain. For the same reason the built
package is run with the locked dependencies, not the newest ones.

## `docs.yml`

Builds `docs/site` from a release tag and deploys it to GitHub Pages. `release.yml` calls it after a
stable release, so the site describes what `pip install` gives you. `workflow_dispatch`
redeploys the latest stable release, or the tag you give it: use that when a candidate changes
something people must be able to read before stable, such as the telemetry page. The site then
describes that candidate until the next stable release.

---

## Rulesets

Set in the repository settings, not in a file.

**`master`** (the default branch):

- no deletion, no force-push, linear history;
- changes only by PR: one approval from a code owner (`@ci-doctor/maintainers`, see
  `CODEOWNERS`), an approval of the latest push, stale approvals dismissed, review threads
  resolved, squash-merge only;
- required checks: `all-green`, `conventions`, `sdist + wheel build and check`,
  `config schema generates`, `SBOM generates`; branches need not be up to date. Sonar's own check is not
  one of them: it never reports on a PR that skips the scan, and `all-green` covers it;
- bypass: repository admins only
  (on pull requests — merging a red PR in an emergency, never a direct push).

**`release tags`** (`refs/tags/v*`): only the release App can create, move or delete a
release tag. A tag is what every PyPI release points at.

Renaming a required job means editing the ruleset in the same change, or every PR waits
on a check that never reports.

## Secrets

| Secret | Scope | Used by | Absent behaviour |
|---|---|---|---|
| `RELEASE_APP_CLIENT_ID` | org | `release.yml` | The release stops at the token step: built, nothing published. |
| `RELEASE_APP_PRIVATE_KEY` | org | `release.yml` | As above. |
| `SONAR_TOKEN` | repo, and a repo Dependabot secret (the free plan has no org tokens) | `ci.yml` `sonar` | The scan fails. Fork PRs never reach it: the job skips. |
| `GITLEAKS_LICENSE` | org, and an org Dependabot secret (Dependabot PRs read only those) | `ci.yml` `leaks` | gitleaks-action refuses to scan an organisation's repo. PRs from forks never get it, so their `leaks` fails and an admin merges them. |

`GITHUB_TOKEN` is provided automatically. PyPI needs no secret — Trusted Publishing
authenticates over OIDC against a publisher configured for this repo and workflow.

---

## Adding a check

Put it where it is cheapest to catch, not where it is easiest to write:

- **Fast, and catches a mistake a contributor makes often** → `ci.yml`, and add the job to
  `all-green`'s `needs`. Give it `needs: scope` and the same `if` as `lint`, or it runs twice.
- **Security posture, and worth re-running against unchanged code** → `security.yml`,
  so the cron picks it up.
- **Packaging, and only matters at release time** → `release-gate.yml`, and add its name to
  the ruleset's required checks.
- **Produces an artifact users consume** → `release.yml`, built before the tag push, and
  added to the Release assets so it is versioned with everything else.

In a PR workflow other than `ci.yml`, give the job the `if` that skips the release App's PRs.
