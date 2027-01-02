<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/ci-doctor-logo-animated-dark.svg">
    <img src="assets/ci-doctor-logo-animated.svg" alt="ci-doctor" width="420">
  </picture>
</p>

<h3 align="center">Your AI agent reads 7 MB of CI log to find one failing assertion.<br>ci-doctor hands it the 300 lines that matter.</h3>

<p align="center">
  <b>95%</b> root causes right (vs 83%) · <b>3.6× cheaper</b> per investigation · <b>2.5× faster</b> · <b>62% less</b> log in the context window
</p>

<p align="center">
  <img alt="PyPI: ci-doctorr" src="https://img.shields.io/pypi/v/ci-doctorr?label=pypi%20%C2%B7%20ci-doctorr&color=3776AB">
  <img alt="Works with 9 coding agents" src="https://img.shields.io/badge/agents-Claude%20Code%20·%20Cursor%20·%20Codex%20·%20+6-8b5cf6">
  <img alt="GitHub & GitLab" src="https://img.shields.io/badge/CI-GitHub%20·%20GitLab-fc6d26">
  <img alt="Air-gapped, telemetry opt-in" src="https://img.shields.io/badge/air--gapped-telemetry%20opt--in-2dd4bf">
  <img alt="Read-only" src="https://img.shields.io/badge/read--only-never%20edits%20code-1f6feb">
  <img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-lightgrey">
</p>

<p align="center">
  <img src="assets/flow.gif" alt="How ci-doctor works: an agent alone pages through a 59,594-line failed CI log; ci-doctor finds the failing phase and the pytest matcher keeps 328 lines; the agent answers from that brief in 9 turns instead of 30, at a quarter of the cost" width="960">
</p>

---

When a pipeline fails, the log is long and loud. A coding agent handed the whole trace pages
through it for minutes, burns tokens on noise, and often blames the scariest-looking line
instead of the real failure. ci-doctor finds **where** the job failed with deterministic code,
cuts the log down to the evidence, and lets the model do the only part it's good at:
explaining **why**.

## Set it up in 60 seconds

### Let your agent do it

Copy this prompt into your coding agent (Claude Code, Cursor, Codex, Gemini CLI, …) from the
root of your repository:

```text
Set up ci-doctor (https://github.com/ci-doctor/ci-doctor) for this repository so you can
diagnose failed CI runs with it.

1. Install it: `uv tool install ci-doctorr` (or `pipx install ci-doctorr`; the PyPI name has
   two r's, the command is `ci-doctor`). Reuse an existing install if `ci-doctor --version` works.
2. Connect yourself: run `ci-doctor agent install --target auto` here. It writes the MCP server
   entry and a short instructions block for the agents it finds; it changes nothing else.
3. Every official matcher runs by default. Only if I ask to trim them: look at the languages,
   test runners and build tools in this repo, run `ci-doctor matchers suggest` and
   `ci-doctor matchers search <term>`,
   and add what fits with `ci-doctor --write-to .ci-doctor.yml matchers add <name>...`.
   Set `ci: gitlab` in .ci-doctor.yml if this project uses GitLab CI.
4. Ask me which environment variable holds a read-only GitHub or GitLab token, and tell me to
   export it as CI_DOCTOR_GITHUB_TOKEN or CI_DOCTOR_GITLAB_TOKEN. Never print or store the token.
5. Verify: run `ci-doctor config` and, if I have a failed run, `ci-doctor analyze <run-id>`.
6. Finish with: what you installed, the files you wrote, the matchers that run, the result of
   the check, and that I need to restart you so the ci-doctor MCP tools load.
```

After the restart, ask it *"why did my last CI run fail?"*

### Or do it yourself

```sh
uv tool install ci-doctorr                                     # or: pipx install ci-doctorr
ci-doctor init                                                 # connect your agents and your CI, pick matchers
export CI_DOCTOR_GITHUB_TOKEN=...                              # read-only token, for live runs
```

**No LLM key needed:** the deterministic report works out of the box.

**Linux, Windows and macOS** (15 or newer, on Apple silicon): the same package runs on all three. Our CI
tests Linux and Windows; macOS isn't tested automatically for now, so please
[report](https://github.com/ci-doctor/ci-doctor/issues) anything odd there.

## What it saves you

We ran Claude Code on **74 real failed CI runs** from large open-source projects (Kafka, Flink,
VS Code, Node.js, Rust, numpy, Spark, Electron, …; logs of 0.1–39 MB) with and without
ci-doctor: **296 runs**, same model, prompt and limits, each answer scored against a
hand-reviewed reference.

| | Agent alone | **Agent + ci-doctor** | |
|---|---|---|---|
| Root cause right | 83% | **95%** | +12 pts |
| Root cause at least partly right | 85% | **99%** | |
| Blames the right job | 84% | **98%** | |
| Runs that hit a limit or crashed | 15% | **1%** | |
| Median cost per investigation | $0.025 | **$0.007** | **3.6× cheaper** |
| Median time to answer | 96 s | **38 s** | **2.5× faster** |
| Median agent turns | 30.5 | **9** | 3.4× fewer |
| Median log text pulled into context | 92 KB | **35 KB** | **−62% tokens in** |

**The bigger the log, the bigger the win.** On logs over 5 MB the agent alone gets the root cause
right 71% of the time and needs about 5 minutes per correct answer; with ci-doctor it's 92–100%
and about 1 minute.

<p align="center">
  <img src="assets/benchmark.png" alt="Minutes of agent time per correct diagnosis by log size: without ci-doctor 1.7–5.4, with it 0.4–1.2; root cause right 71–90% vs 92–100%" width="860">
</p>

> [!NOTE]
> Results depend on the matchers that fire and on the logs themselves. This is a sample of 74 failed
> runs from public GitHub repos, so each log-size band holds only 7–19 cases. That is why the curves
> are not smooth. Your own logs and matchers will give your own numbers.

**What that means for a team.** At 40 failed pipelines a day, the paired per-run savings
(−107 s and −$0.028 on average) add up to **about 70 minutes of agent time a day**, with fewer
dead-end sessions to babysit, and a CI-debugging token bill cut to under a third. With the LLM
turned off, the deterministic report costs **zero tokens**.

<details>
<summary>How we measured, and the limits</summary>

- Paired A/B: arm A is Claude Code with `gh` and read-only shell tools; arm B adds ci-doctor's
  MCP server. 2 repeats per case. Each run is sandboxed (`bwrap`, read-only filesystem, a `gh`
  shim limited to read calls on one repo).
- Cases are failed GitHub Actions runs paired with the next green run, so the real fix is known.
  Reference answers were drafted by a model from the log and the fix diff, then reviewed by hand.
- Scoring: rule checks (failing job, category, evidence verbatim in the log) plus an LLM judge,
  3 votes per answer. Cost is exact per-run spend through a metering proxy.
- Paired differences, 95% bootstrap CI over cases: root-cause score +0.26 [+0.14, +0.41] on a
  0–2 scale, cost −$0.028 [−0.037, −0.021], time −107 s [−141, −78].
- Limits: one model (`minimax-m3.1-flash` via OpenRouter), judged by the same model family.
  Dollar figures are at that model's prices; your bill scales with your model's.

</details>

## Built for locked-down environments

| | |
|---|---|
| **Air-gapped** | Offline wheel bundle; matcher registry cloned to a local path. [Details](#air-gapped--offline) |
| **Telemetry only if you opt in** | No update checks, no model or schema downloads. It talks only to the CI and LLM endpoints you configure, plus [anonymous MCP usage events](#telemetry) once you say yes. |
| **Bring your own model, or none** | Self-hosted vLLM / Ollama / any OpenAI-compatible endpoint, Anthropic, Azure, Bedrock, Vertex, Groq, Mistral, Cohere, xAI. Or no LLM at all. |
| **Read-only** | Never edits code, commits, or opens MRs. The token needs read access only. |
| **Secrets stay secret** | Redacted from the prompt *and* the report, round-trip tested. |
| **Enterprise CI** | GitHub Enterprise, self-hosted GitLab, custom CA bundles, `HTTPS_PROXY` / `NO_PROXY`. |

## Why it's accurate

> **Deterministic code decides *where* the job failed. The LLM only explains *why*.**

An LLM handed the whole trace will confidently blame the runner or a missing cache, because
that text is alarming, even when the real failure was an `exit code 1` three sections down.
ci-doctor attributes the failure to a phase **before** any model is called, as a pure function of
job metadata and log structure. A loud, non-fatal `WARNING:` can never outrank the actual
failure. If the classifier is wrong, that's a bug with a failing test, not a prompt to tune.

```
acquire → segment → attribute → denoise → extract → budget → (LLM) → render / deliver
          └── deterministic: decides WHERE it failed ──┘        └── explains WHY ──┘
```

<details>
<summary>The pipeline, step by step</summary>

1. **Acquire** the failed jobs and their logs (a missing log is valid data: the
   "never got a runner" case).
2. **Segment** the trace into sections (GitLab `section_*` markers / GitHub `##[group]`).
3. **Attribute** the failure to a phase (`provision` · `prepare` · `fetch` · `script` · `post`):
   the pure classifier, a first-match-wins precedence ladder with a `WARNING:`-is-never-fatal rule.
4. **Denoise / extract / budget** the blamed section into a small, high-signal evidence slice
   (ANSI/CR/dedup denoising, anchored windows, token budgeting; every truncation is visible).
   Matchers come from registries, selected with `matchers.include`: browse the official
   one at https://matchers.cidoc.dev, and add your own under `matchers.registries`.
5. **LLM (optional)** explains the cause *within* the already-decided phase, returning a
   validated JSON report. Disabled or unreachable → deterministic report instead.
6. **Render / deliver** to the terminal, `report.md`/`report.json` (with a self-contained
   `handoff_prompt` for a coding agent).

When a pipeline has several failed jobs, the report is framed as a pipeline: a header with a
code-vs-infra triage count, then each job under its own separator, in the order they ran.

</details>

## Use it from a coding agent (MCP)

`ci-doctor mcp` is an [MCP](https://modelcontextprotocol.io) server on stdio, in the base
install. Your agent is the model: ci-doctor hands it each failed job's phase and evidence, so no
`llm:` block is needed. Connect your agents from the repository's root:

```sh
ci-doctor agent install                    # asks which agents and where (from a script: the ones found here)
ci-doctor agent install --target auto      # the agents found here, no questions
ci-doctor agent install --location global  # in your own config, for every project
ci-doctor agent install --dry-run          # show the files and config, write nothing
ci-doctor agent uninstall                  # remove ci-doctor's entries (asks first in a terminal)
```

Supported: **Claude Code, Cursor, Codex CLI, opencode, Hermes Agent, Gemini CLI, Antigravity,
Kiro and pi** (`--target claude,cursor` picks; pi also needs its `pi-mcp-adapter` extension).
For each it writes the MCP server entry and a short instructions block (`CLAUDE.md`,
`AGENTS.md`, ...), and for Claude Code it auto-allows the read-only tools. The instructions tell
the agent to call `analyze_run` once, answer from the brief's excerpt, and open the raw CI logs
only when the user asks for them. Running it again changes nothing; a file it cannot edit safely
is left alone and the config is printed to add by hand. To analyze live runs, set
`CI_DOCTOR_GITHUB_TOKEN` or `CI_DOCTOR_GITLAB_TOKEN` where the agent runs. To set it up by hand,
see [`examples/mcp.example.json`](examples/mcp.example.json).

| Tool | Does |
|---|---|
| `list_runs` | Lists the project's runs, newest first, filtered by status, branch, commit, actor, event or date |
| `analyze_run` | Briefs each failed job of a run, named by its id or URL, for the agent to explain |
| `search_matchers`, `suggest_matchers`, `list_matchers` | Browse the registries; suggest bundles from the repo's files; show what the config selects |
| `add_matchers`, `remove_matchers` | Edit `matchers.include` in the project's `.ci-doctor.yml` (`--write-to` picks another file) |
| `check_setup` | Validate the config and load every selected matcher |

Outside a checkout, `list_runs` and `analyze_run` take the repository in `repo`; the agent asks you when it
doesn't know it. While `analyze_run` works it reports each step (fetching the run, reading logs, the phase each job
failed in) as MCP progress; whether you see it is up to your agent. In Claude Code, `Ctrl+O` expands
the folded tool calls.

Ask the agent to "pick ci-doctor matchers for this project": it reads the repository,
searches the registries and adds what fits. Only the two edit tools write anything, and
only the `matchers:` block; the CI system and the repository are never touched.

## Use it from the command line

```sh
# Replay a captured log: no CI, no token, no LLM. The log's own framing says which CI produced it.
ci-doctor analyze failing-job.log

# From your laptop, in a clone: the repo is taken from `git remote origin`
# (with a warning) when GITHUB_REPOSITORY / CI_PROJECT_ID isn't set:
ci-doctor analyze 18234567890

# From any folder: paste the run's URL. With only the id, it asks for the repository.
# Outside a checkout the report is only printed, with no files left behind.
ci-doctor analyze https://github.com/acme/app/actions/runs/18234567890
```

Every official matcher runs by default; `ci-doctor matchers add` narrows it to your stack.
`ci-doctor config` prints the effective config; `--diff` shows only what your layers changed,
`--schema` emits the JSON Schema. Full CLI and config reference on the
[documentation site](https://docs.cidoc.dev).

## Run it in CI

It is an ordinary command, so a CI job can run it too: install it from PyPI in a job that
runs when the pipeline fails, and it writes `report.md` and `report.json`. Copy-paste setups
are on the docs site for [GitHub Actions](https://docs.cidoc.dev/cicd/github/) and
[GitLab CI](https://docs.cidoc.dev/cicd/gitlab/), and in [`examples/`](examples/).

## Air-gapped / offline

ci-doctor makes no network calls except to the GitLab/GitHub and LLM endpoints you
configure and the matcher registries you declare: no update checks, no model or schema
downloads, and no [telemetry](#telemetry) unless you say yes (never in CI). For the matchers, copy
the registry where there is internet (`ci-doctor registry mirror official matchers`), bring the
folder inside, and run `ci-doctor init`: when it can't reach the official registry, it asks for
yours, a folder or an `https://` or `git+https://` address. For ci-doctor itself, build once where
there is internet, then ship inside:

```sh
pip wheel ci-doctorr -w ./wheels                         # a wheel bundle
pip install --no-index --find-links ./wheels ci-doctorr  # on the air-gapped host
```

Custom CA bundles (`gitlab.ca_bundle`, `github.ca_bundle`, `llm.ca_bundle`) and the
standard `HTTPS_PROXY` / `NO_PROXY` / `REQUESTS_CA_BUNDLE` variables are honoured.

<details>
<summary><b>Install options</b>: from source, LLM extras</summary>

> On PyPI the distribution is **`ci-doctorr`** (the `ci-doctor` name was taken); the import
> package is `ci_doctor` and the command stays `ci-doctor`.

```sh
git clone https://github.com/ci-doctor/ci-doctor
cd ci-doctor
uv sync                       # or: pip install .

# pick the LLM backend extra for your provider:
uv sync --extra openai        # or: pip install '.[openai]'      — Ollama/vLLM/OpenAI-compatible
uv sync --extra anthropic     # or: pip install '.[anthropic]'   — Anthropic direct
uv sync --extra bedrock       # or: pip install '.[bedrock]'     — Amazon Bedrock, AWS IAM auth
uv sync --extra google        # or: pip install '.[google]'      — Gemini / Vertex AI (also: groq, mistral, cohere, xai)
```

</details>

<details>
<summary><b>Configuration</b></summary>

Layered and pydantic-validated: `defaults.yml` < your user config < repo `.ci-doctor.yml` <
`CI_DOCTOR_*` env < CLI flags. The repo's file is the nearest one from the current folder up to the
root of the git checkout. Nested env vars use `__` (`CI_DOCTOR_LLM__MODEL=…`).
Unknown keys are an error. On your own computer, a repo's config can't pick which secret is read or
where it is sent until [you confirm it](https://docs.cidoc.dev/reference/configuration/#secrets).
Minimal config:

```yaml
ci: github                            # default; `gitlab` for GitLab CI

github:
  base_url: https://api.github.com    # default; override for GitHub Enterprise
  token_env: CI_DOCTOR_GITHUB_TOKEN   # or github.token_file for a secret mount

llm:
  enabled: true                       # false => deterministic-only report
  backend: openai                     # openai | anthropic | azure | bedrock | google | groq | mistral | ...
  model: qwen2.5-coder:32b
  api_base: http://openai-compatible-endpoint.internal:8000/v1

analysis:
  max_parallel_jobs: 4                # jobs (and log downloads) at once; 1 to serialize
```

Every knob, and the LLM backends, are documented on the
[configuration page](https://docs.cidoc.dev/reference/configuration/). The LLM step is
optional throughout: disabled, unconfigured or unreachable, ci-doctor emits the
deterministic report instead of failing.

</details>

## Telemetry

Off until you say yes. With your consent, the MCP server sends anonymous usage events:
which tool ran, how long it took and whether it failed, your coding agent's name,
version and model, and for each failed job analyzed, how well ci-doctor recognised it
(which official matchers fired and their version, the excerpt's size). A random ID, not derived from you or your machine, lets us count users; it
links events from the same install, and `telemetry off` deletes it. Never arguments, results, logs,
code, names, or anything about you. It never runs in CI, and any `DO_NOT_TRACK`, `CI` or `enabled: false` turns it off. A repo's
`.ci-doctor.yml` can say no for everyone, but only you can say yes:

```sh
ci-doctor telemetry on | off     # your answer; `telemetry schema` lists every field
```

What is sent, an example event and where it goes: [docs.cidoc.dev/reference/telemetry](https://docs.cidoc.dev/reference/telemetry/).

## Documentation

**[docs.cidoc.dev](https://docs.cidoc.dev)**: overview, requirements, configuration and usage. Source in
[`docs/site/`](https://github.com/ci-doctor/ci-doctor/tree/master/docs/site) (Astro); `mise run docs` previews it locally.

Start with **[Concepts](https://docs.cidoc.dev/concepts/)**: the pipeline end to end, what each
module decides, and what a phase, a matcher or a redaction pass actually is.
**[Matchers](https://docs.cidoc.dev/concepts/matchers/)** explains matchers, bundles and
registries; the official catalogue is at https://matchers.cidoc.dev.

For contributors: how the code is built (where things go, the invariants, how to write tests)
is [GUIDELINES.md](https://github.com/ci-doctor/ci-doctor/blob/master/GUIDELINES.md); how to get
a change in (setup, commits, pre-push checks) is [CONTRIBUTING.md](https://github.com/ci-doctor/ci-doctor/blob/master/CONTRIBUTING.md).

## Development

```sh
mise run setup       # uv sync + the repo's git hooks  (or just: uv sync)
mise run check       # everything CI runs: tests, lint, secret scan
```

The suite blocks real sockets and never calls an LLM, so it runs in seconds.
README media: `assets/flow.gif` and `assets/benchmark.png` are drawn by
[`assets/flow.py`](assets/flow.py) and [`assets/benchmark.py`](assets/benchmark.py)
(`uv run --no-project --with pillow,matplotlib python assets/<script>.py`; the GIF also needs
ffmpeg and `rsvg-convert`).

## License

[MIT](https://github.com/ci-doctor/ci-doctor/blob/master/LICENSE) © Elad Cohen, Andrey Fil
