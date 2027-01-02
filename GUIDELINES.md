# ci-doctor engineering guidelines

How the code is built: where things go, what must never break, and the conventions
every change follows. **Read this before writing code** — for humans and for agents.

For the contribution *process* (setup, running tests, commits, pushing) see
[CONTRIBUTING.md](CONTRIBUTING.md).

---

## 1. The one-paragraph model

ci-doctor is a **read-only postmortem**. It reads a failed CI job's log and explains
why it failed. A deterministic classifier decides **where** the job failed; the LLM
only explains **why**, inside the phase already chosen. Everything is optional and
degrades: no LLM, no internet, no problem — you still get a full report.

```
acquire → segment → attribute → denoise → extract → budget → (LLM) → render / deliver
```

## 2. Where code goes

```
ci_doctor/
  cli/              the command line, laid out like the command tree (§2.1)
  agent/            a coding agent calling ci-doctor (§2.4); `llm/` is the other direction
    server.py       the MCP server: the same services as tools
    harness/        `ci-doctor agent install`: one module per coding agent in targets/
  service/          what each command or tool does, with no terminal in it: analyze,
                    logs (reading a job's log), brief, fit (one run budget), deliver,
                    matchers, setup, report
  config/           schemas/ (§2.2), defaults.yml, the layered loader, dump, edit,
                    files (which files are read, which one is edited), explain (a mistake in
                    one sentence), trust (what a repo's config may not decide alone)
  core/             provider-neutral: models, ports, attribution (pure), denoise,
                    redact, evidence
  engine/           the matching engine, pure (§2.3): spec/ (matcher files), compile/
                    (spec → Plan), run/ (Plan × lines → windows), select/ (evidence)
  telemetry/        anonymous MCP usage events, only with consent (invariant #13): client
                    (PostHog's MCP instrumentation, the allowlist, the only PostHog import)
  lib/              shared low-level helpers, a leaf: regex.py (RE2 for every user-
                    or matcher-supplied regex), files.py (ENCODING, atomic writes), tls.py (which
                    certificates to trust), environ.py (yes-or-no variables, such as CI), outage.py
                    (what to tell someone whose connection failed), edit/ (change
                    one entry of a JSON, Markdown, TOML or YAML file, keep the rest)
  llm/              Report schema, prompt templates, backends
  render/           terminal (rich), markdown
  matchers/         matcher files: formats (models), validate, and testing a matcher
                    (examine, verify, schema, logs)
    registry/       where matchers come from: resolve (include → matchers), cache,
                    index and mirror (building and copying a registry)
      transports/   local, http, git: how a registry's files are read
  providers/
    registry.py     vendor name -> adapter / segmenter, imported on demand
    api_client.py   the HTTP client every provider calls its API through
    hosts.py        each vendor's name, public host and API address, for `init` and the secrets rule
    gitlab/         REST adapter + segmenter + reasons
    github/         REST adapter + segmenter + reasons
tests/              synthetic-log builders (support.py) + unit and e2e tests
docs/site/          Astro documentation site — see docs/site/GUIDELINES.md before editing
assets/             logo, icons and favicons; the README uses them and the site serves them
examples/           .gitlab-ci.yml + GitHub Actions workflows
sandbox/            a shell on a cut-off Docker network, run by hand (see its README)
```

| You are adding | It belongs in | Rule |
|---|---|---|
| A CI system (Jenkins, Bitbucket…) | `providers/<name>/` | Implements ports. **Never** touch `core/`. |
| Log-format parsing | `providers/<name>/segmenter.py` | Emits the canonical `Section` tree. |
| Provider failure-reason mapping | `providers/<name>/reasons.py` | Maps vendor strings → `FailureReason`. |
| Something every provider needs | `providers/<shared>.py` | Provider-neutral, but does I/O, so not `core/` (see `git_origin.py`). |
| Blame/classification logic | `core/attribution.py` | Pure function. No I/O, network, or clock. |
| Evidence selection | `core/denoise.py`, `engine/` | Config-driven where possible; `engine/` stays pure (§2.3). |
| An LLM backend | `llm/backends.py` + a pip extra | Only a provider Pydantic AI ships; lazy-import the SDK inside the client. |
| A command or subcommand | `cli/<group…>/<command>.py` (surface) + `service/` or the owning package (work) | See §2.1. |
| An MCP tool | `agent/server.py` (surface) + `service/` (work) | See §2.4. |
| A coding agent for `agent install` | `agent/harness/targets/<name>.py` | One line in `agent/harness/registry.py`'s `TARGETS`. |
| Output format | `render/` | Implements the `Renderer` port. |
| A matcher / language pack | a matchers registry, not this repo | **Data, not code.** See §5.1. |
| A way to fetch a registry | `matchers/registry/transports/<name>.py` | One line in `TRANSPORTS`; bounded and contained. |
| A tunable value | `config/schemas/<key>.py` (scalar) or `defaults.yml` (data) | Prefer a config knob over a hardcoded pattern. |
| A telemetry field | `EVENTS`/`PROPERTIES` in `telemetry/client.py`, and the endpoint's `contract.json` in [ci-doctor/infra](https://github.com/ci-doctor/infra) (`ci-doctor telemetry schema` writes it; keep the fields released versions still send, or their events are dropped) | Closed vocabulary only. A yes is never asked for again, so update what people are told with it: `telemetry on`, the README and the telemetry page. |

`core/` imports only `core.ports` abstractions. Adapters implement them.

### 2.1 The command line

`cli/` mirrors the command tree: `cli/registry/ping.py` is
`ci-doctor registry ping`.

```
cli/
  __init__.py       the root app, global options, main()
  _lib/             what commands share: command.py (the base), context.py (config read
                    and written)
  _console/         the terminal: terminal.py (--plain, --no-color, who is watching), logs.py
                    (log lines, and errors, on stderr), output/ (prints,
                    never asks: message, table, pager, json_output, changes, paths), tui/
                    (asks the user and frames it: theme, frame, prompts; generic only)
  analyze.py …      one module per command (mcp.py is `ci-doctor mcp`)
  matchers/ …       one package per group: matchers/, registry/, cache/, agent/
```

- **A command is one `Command` subclass in its own module.** Its docstring is the
  `--help`, `run` (`@override`) the entry point; its helpers and table rows are private
  members. A group's `__init__.py` lists them in `COMMANDS` and calls `register(app,
  COMMANDS)`: explicit, so a typo is an import error, not a missing command.
- **Examples and `--json`.** A command sets `examples`, shown at the end of its `--help`;
  `test_every_command_has_examples_that_name_it` keeps them in step with its name. A
  command that lists things takes `--json` (`_console.output.json_output`): the same data as one
  JSON document, built from the data and not from the table's text.
- **Typer, the current way.** Every option and argument is `Annotated[T, typer.Option(...)]
  with the default after `=`; no click import or click-only setting. `register` wraps
  `run`, so a `SetupError` or a crash is one log line and exit 1.
- **No logic in `cli/`.** A command parses, calls `service/` (or the owning package) and
  prints. `service/` imports no typer or click; `tests/test_layout.py` pins both.
- **Global options** (`-f`, `--write-to`, `--plain`, `--no-color`) are read through
  `_lib.context` and `_console.terminal`. Print through `_console.output` so `--plain` works
  and a line gets its mark: `done`, `skipped` and `warn` in a terminal, the older
  `✓`/`·` lines in a pipe or a CI log (`terminal.watched`), where output must not change, and
  the bare text under `--plain`. Wrap a wait for the network
  or the model in `spinner(...)`; it is silent when nobody watches. A
  table row is a frozen dataclass subclassing `Row`, its fields the columns.
- **Config edits** go to the user config unless `--write-to` names another file.
- **Asking the user** goes through `_console/tui/` (`from ci_doctor.cli._console.tui import ...`):
  `pick_many`, `pick_one`, `yes_no` and `text`, inline `questionary` prompts that never take over
  the screen. questionary is imported on first use. A command asks only when
  `interactive()` (a terminal on both ends, not `--plain`) and it was given no flags; any
  flag means a script or a decision already made. Ctrl-C or end of input raises
  `KeyboardInterrupt`, as Ctrl-C between questions does; an editing command catches it, says
  what was written if it can know, and exits 0. Tests type real keystrokes through the
  `keys` fixture (`tests/conftest.py`); `keys.close()` is end of input.
  `tui/` holds no command's flow: a command's questions are its own private members
  (see `agent install`), like its other helpers. An interactive flow is one frame: the
  command draws `intro`, its questions collapse into `step` lines, and it ends with `outro`.
  An editing command that takes names (`matchers add/remove`, `registry remove`) lists them
  to tick when run with none in a terminal, and from a script exits 1 saying what to pass;
  `registry add` asks for its name and address the same way.
  The telemetry question is asked at most once per run: a framed command calls `offer()`
  before its `outro` (or `skip()` after a Ctrl-C), and the run's own `offer()` then does nothing.
  `tui/` has three layers, each importing only the ones before it: a colour or glyph goes in
  `theme.py`, a new kind of line or live element (a spinner) in `frame.py`, a new kind of
  question in `prompts.py`.

### 2.2 The config schema

`config/schemas/` has one module per top-level key of `.ci-doctor.yml` (`llm.py` is
`llm:`); `__init__.py` is `Config`, and the underscored modules hold shared types. A
registry matcher file is not a key: its model lives in `engine/spec/`. A new key is a
new module plus a field on `Config`. A refactor here must leave `ci-doctor config --schema` byte-identical.

### 2.3 The engine

`engine/` turns matcher files and log lines into evidence. It is pure: no I/O, no
YAML, no config, no providers. Every matcher schema version compiles to one internal
form, the **Plan** (`plan.py`): every regex once, and each output's match tree and
window over them. `run` and `select` only ever see a Plan, so a new schema version is a
new front end, never a change to how matching runs. Its layers, bottom first:

| Layer | Holds |
|---|---|
| `plan.py`, `errors.py` | The Plan, and `CompileError` / `UnknownSchema`; under every layer |
| `spec/` | What a matcher file may say, per schema version (`v1/`), and `load`, which picks the model by `schema`. Caps in `limits.py`, roles and ranks in `roles.py` |
| `compile/` | Spec → Plan: template and `define` expansion, the cost and empty-line checks, an error path on every failure |
| `run/` | Plan × lines → windows: one RE2 pass (`scan.py`), set algebra for `all`/`any`/`not` (`lines.py`), linear sweeps for relations, then windows |
| `select/` | Windows → evidence: `merge`, `shed`, `render`, `fired`, and the token `budget` |

The public surface is `load`, `compile_plan`, `run`, `select`, `fired` and `fit`, plus
the types. `core/evidence.py`, `matchers/verify.py` and `matchers/examine.py` all take the
same path through it, so a test and production can't drift.

`tests/test_layout.py` pins four rules:

1. `engine/` imports nothing from `ci_doctor` but `ci_doctor.lib`; third-party, only
   pydantic. `lib/` itself imports nothing from `ci_doctor` but `ci_doctor.errors` and its own modules.
2. A layer imports only the layers below it.
3. Code outside `engine/` imports `ci_doctor.engine`, never a submodule.
4. `config/` imports nothing from `core/`.

### 2.4 The MCP server

`ci-doctor mcp` serves the same services to a coding agent over stdio. `agent/` is a
surface like `cli/`: a tool parses, calls `service/` and returns; `tests/test_layout.py`
pins that it imports no `cli`, typer, click or rich, and that nothing but `server.py`
imports the MCP SDK.

- **The agent is the model.** `service/analyze.py` has two stages. *Diagnose*
  (`diagnose_run`) is deterministic and ends in a **brief** per failed job
  (`service/brief.py`): the settled phase, the budgeted excerpt, the matchers behind
  it and the analyst instructions, redacted. *Explain* turns a brief into a `Report`.
  `ci-doctor analyze` runs both, `llm/report.py` building its prompt from the brief;
  the `analyze_run` tool runs only the first and returns the briefs, so the agent and
  the configured LLM are shown the same data, except that the agent sees every brief
  of a run at once: `service/fit.py` fits them into one budget (matrix duplicates and
  jobs cancelled after another failed lose their excerpt), and the agent's
  instructions are `llm/prompts/brief.agent*.txt`. No client is built on this path
  (invariant #12).
- **A new model step follows the same shape:** an input model in `service/`, built and
  redacted in one place and knowing nothing of prompts; a prompt in `llm/` built from
  that model alone; and an output schema. The CLI runs the step with the configured
  LLM; an MCP tool returns the input model. Neither asks which surface called it.
- **A tool is a nested function in `build`**, its docstring the description the agent
  reads, its return annotation the output schema. Wrap it in `_reported` so a failure
  comes back as a message, and give it a `title` and the annotation that says whether it writes.
- **A slow tool says what it is doing.** `analyze_run` passes `diagnose_run` a `tell`, and
  `_teller` sends each step as an MCP progress notification, redacted. Call `tell` from the
  tool's own thread, never from a pool worker. Whether steps are shown is up to the harness.
- **Which repository a run is in** is settled in `service/target.py`, for the CLI and the
  tools alike: the run's URL, else the repository given, else the current one. A URL is matched
  to a configured server in `providers/address.py` and never decides where a request goes, and a
  run of another repository leaves the current project's config file out. With no repository the
  command asks, and a tool tells the agent to.
- **Finding a run is MCP only.** `list_runs` calls `service/runs.py`, which checks
  the filter and redacts the titles; there is no CLI command for it. The filter is in
  neutral words (`RunStatus`, `RunEvent` in `core/models.py`); each adapter turns it into
  its own query.
- **Matcher selection is shared with the CLI.** `search_matchers`, `suggest_matchers`,
  `list_matchers`, `add_matchers` and `remove_matchers` call `service/matchers.py`, as the
  commands do.
  Edits go to the project's file (`config/loader.py`'s `project_config`) unless `--write-to` names another file.
- **Text the agent is told** lives in `llm/prompts/`, like every prompt (invariant #8).
- **`ci-doctor agent install` connects agents to the server.** Each agent is a module in
  `agent/harness/targets/` that knows its config file and format; `lib/edit/` has one
  module per format (JSON, Markdown, TOML, YAML), each changing only ci-doctor's entry and
  keeping the rest of the file. TOML and YAML are edited as text so comments stay, and a
  YAML edit must parse to the intended data or it is not written. A file it cannot edit
  safely (it does not parse, or is JSON with comments) is skipped and its config printed
  instead. Uninstall removes ci-doctor's entry and any container that leaves empty; a JSON
  config is never deleted (the agent manages it, so `{}` stays), and a Markdown, TOML or YAML
  file left with nothing in it is. JSON is written with a 2-space indent. Tests run in a fake
  `HOME` (`tests/test_harness.py`), and `uninstall` must leave every file's data as it was.

## 3. Invariants — do not break these

This list is the single source of truth for them, and code comments cite it **by
number** — renumber an entry and you invalidate every reference to it, so new
invariants go on the end. The first three, and #10, are load-bearing:

1. **The LLM never selects the failure phase.** Attribution is deterministic and auditable.
2. **No provider identifiers in `core/` code** — no import, identifier or string
   literal. Pinned by `test_core_carries_no_vendor_name_in_its_code`, which strips
   comments and docstrings first: prose naming the vendors a port deliberately
   spans is the invariant being honoured, not broken.
3. **`analyze` exits 1 only for a broken setup, detected before analysis starts**
   (config, matcher resolution, CLI usage). Once analysis starts it always exits 0: the
   analyzer must never change a pipeline's outcome. `AnalyzeCommand` holds this; never
   raise `SetupError` from inside the analysis. Every other command exits 1 on any
   failure, a crash included, so a broken registry check never goes green.
4. **Nothing reaches the public internet unless you point it there, or consent to
   telemetry.** No update checks, and telemetry is off until someone says yes (#13), with
   only the fields in `ci_doctor/telemetry/client.py`. Otherwise the network calls
   ci-doctor makes go to your CI provider, your LLM, and the matcher registries you
   configure. Each can be hosted inside your network, so an air-gapped install works by
   cloning the registry and pointing `matchers.registries` at the copy.
5. **Never emit unredacted log content.** Redaction runs on the prompt *and* the report.
6. **Every truncation is visible** (`… [N lines elided] …`), never a silent cut.
7. `attribution.py` stays a pure function.
8. Prompts live in `llm/prompts/*.txt`, not inline strings.
9. Prefer an automated test over a manual one; prefer a config knob over a hardcoded pattern.
10. **Read-only.** Every provider method is a read. The single exception in the whole
    tool is `SCMProvider.post_note`, which writes to a discussion thread. Nothing
    retries, cancels, restarts, pushes or merges anything — see `core/ports.py`.
11. **A released matcher schema version never changes how it compiles.** Every
    ci-doctor compiles every schema version it knows; a change to the format is a new
    version. Pinned by the frozen Plan snapshots in `tests/engine/v1/cases/`, and by the
    `contract` CI job, which verifies the official registry at HEAD. A snapshot diff
    means a new schema version, not a new snapshot. **From the first stable release:**
    until then (alpha, beta and the 1.0.0 release candidates), format changes go into schema 1 and the snapshots are
    regenerated.
12. **The MCP server calls no model, and writes one thing.** The agent on the other
    end is the model, so `llm:` is ignored there. Stdout carries only the protocol.
    The server writes no report file and posts no note; its single write is the
    `matchers:` block of the target config, through the same validated edit as
    `matchers add`. Pinned by `tests/test_mcp.py`.
13. **Telemetry needs consent, and is anonymous and inert.** It sends nothing until someone
    says yes, any no turns it off, it never runs in CI, and it never asks in a
    non-interactive run. Every field comes from a closed vocabulary; the
    one ID is random, derived from nothing, created by a yes and deleted by a no. It never changes a
    tool's result, a command's output or an exit code, and never delays an exit by more
    than 2 s; its one change to a tool's schema is the optional `llm_model` argument, there
    only with consent. Pinned by `tests/test_telemetry.py`.
14. **A cloned repo doesn't choose your secrets.** On a person's computer, a repo's config file
    can't pick alone which variable or file a secret is read from, or an unexpected server to
    send it to, nor take someone's token or logs off a server they chose themselves:
    `load_config` stops before any request until the person sets the same value. A new setting
    that names a secret, an address or whoever gets the logs goes into `config/trust.py`, and a
    new vendor is covered by its entry in `providers/hosts.py`. Say what you contact in `load_config(uses=...)`.
    Pinned by `tests/test_trust.py`.

## 4. Writing tests

Running them is in [CONTRIBUTING.md §2](CONTRIBUTING.md). What they must look like:

- **No network, ever.** `tests/conftest.py` blocks real sockets; a test that opens one
  fails by design. That guarantee is the product's air-gap promise — don't weaken it.
- **Deterministic by default.** Tests run the no-LLM path. If `config/defaults.yml`
  enables an `llm.backend`, the suite will shell out to a real model and slow to
  minutes — keep the shipped `llm:` block commented out.
- **Build the log the test needs** with `tests/support.py`, never from a file. A test
  renders only the shape it checks, in the real provider format, so the intent is on
  the page.
- Assert *behaviour*, not incidental formatting.
- **Run a command with `tests.support.invoke`**, typer's `CliRunner`: exit code, stdout
  and stderr in one result. Only the entry point's own exit-code mapping goes through
  `cli.main()`.

### 4.1 Synthetic logs

ci-doctor ships no fixture logs. [`tests/support.py`](tests/support.py) renders the
runner framing each segmenter parses:

```python
from tests.support import gh_log, gitlab_log

gh_log([("Run pytest -q", ["E   assert 1 == 2"])])  # timestamps, ##[group], ##[error]
gh_log([("Run ./soak.sh", ["still working..."])], cancelled=True)  # step left open
gitlab_log([("step_script", ["$ make"])], trailer="ERROR: Job failed: exit code 137")
gitlab_log([("step_script", ["..."])], open_last=True)  # killed inside the section
```

Tool output goes in verbatim; the builders add only the runner's own lines. A
provider-generic test parametrizes over `support.PROVIDERS` and builds its log with
`support.script_log(provider, lines)`, so the same scenario is proved in every format.
Attribution lives in provider-neutral `core/`, so it must classify identically
whoever framed the log — `test_attribution.py` holds one case per provider per rule,
and `test_every_scenario_is_covered_by_every_provider` keeps that grid square.

Matcher behaviour against real tool output (does `jest` fire on this log, and on
nothing else?) is not tested here. It belongs to the matchers registry
([ci-doctor/matchers](https://github.com/ci-doctor/matchers)), which pins every matcher
with positive and negative fixture logs under `ci-doctor matchers verify`. Tests here
that need matchers write a tiny registry with `support.write_registry(tmp_path, ...)`
or take the shared `fx_registry` fixture.

### 4.2 Adding a provider's log format

One entry in `support.LOGS`: a builder for one failed script step in the new format.
`test_every_segmenter_has_a_log_builder` fails until it exists, and every test
parametrized over `support.PROVIDERS` then covers the format.

### 4.3 Which test file

| Testing | File |
|---|---|
| Attribution verdict for a scenario | `test_attribution.py` — one `CASES` row per provider |
| A matcher/language pack | the [matchers registry](https://github.com/ci-doctor/matchers), not here |
| Log-format parsing | `test_segmenter.py` |
| Config layering / validation | `test_config.py` |
| Report shape, category, LLM fallback | `test_report.py` |
| Terminal/markdown output | `test_render.py` |
| End-to-end offline run | `test_offline_pipeline.py` |
| An MCP tool | `test_mcp.py`, through the SDK's in-memory client |
| `agent install` / `uninstall` | `test_harness.py`, in a fake `HOME` |
| A question the CLI asks | `test_tui.py`, typed through the `keys` fixture |
| Marks, the spinner, terminal or pipe | `test_look.py`, with the `watching` fixture |

## 5. Cookbook

### 5.1 Add a matcher

Pure data — no Python, and not in this repo. Matchers live in **registries**: the
[official one](https://github.com/ci-doctor/matchers), or your own (a directory or an
`https://` folder) listed under `matchers.registries`. A config selects them with
`matchers.include` (`official/pytest`, `acme/mytool`) and drops single outputs with
`matchers.exclude` (`official/ruff.format`); `defaults.yml` ships no matchers, only the
`official` registry's address. In a registry, one file per matcher at
`matchers/<ecosystem>/<id>/matcher.yaml`. The folder is the ecosystem, and its bundle
is generated from it.

```yaml
schema: 1
id: mytool
role: tool                          # issue | tool | gate | wrapper | fallback
description: >-
  Acme's build CLI. `MYTOOL ERROR <file>:<line>` is a config error in that file, not a code bug.
tags: [build]                       # free: search and filters only
define:
  FILE: '[\w./-]+'
match:
  all:
    - template: 'MYTOOL ERROR $FILE:'
    - not: { regex: 'retrying' }    # RE2 has no lookaround
window: { before: 2, after: 10 }
```

A tool whose output means two different things gets two **outputs** (`ruff.check`,
`ruff.format`), each with its own description and role; one meaning spelled two ways
gets two **variants** of one output. Every field is on the docs site's *Matcher format
v1* page.

Then **add fixtures** next to the file: `fixtures/<case>.github.log` or
`<case>.gitlab.log` for a raw CI log, `<case>.log` for plain tool output. Run
`ci-doctor matchers examine matcher.yaml <log>` while writing the pattern, then
`ci-doctor matchers verify --update`, review the `.expected` files (one per output), and
`ci-doctor registry index` to regenerate `index.yaml` and the ecosystem bundles.
Without fixtures a matcher proves nothing — one that never matches fails silently,
because the tail window still returns something. `verify` asks, per output, for 3
positive and 2 negative fixtures by default, and a positive for every variant.

Anchor on the **cause**, not on a trailing summary line: a summary-only anchor windows
*past* the detail above it. And anchor on something only *your tool* prints — see the
two runner/wrong-tool traps in §7 before choosing a regex.

Every regex is **RE2** (`ci_doctor/lib/regex.py`), compiled when the matcher loads: no
lookaround (use `not`), no backreferences, `\z` not `\Z`, repeats of at most 1000, and
`\d \s \w \b` are ASCII-only (`\p{Nd}`, `\p{L}` for Unicode). An expanded pattern is
at most 500 characters and 1,000 RE2 instructions, and a `match` must not hold on an
empty line.

**Ranking.** When the evidence exceeds the token budget, `engine/select/shed.py` sheds
whole windows by `(role, position)` before `budget.py` truncates what is left, lowest
rank first:

| Role | Rank | Is |
|---|---|---|
| `issue` | 4 | The environment failed (a full disk, OOM, the network), matched only on standard strings |
| `tool` | 3 | The failing tool printing the cause (tsc, pytest, a traceback) |
| `gate` | 2 | A deliberate check failing the job on purpose (coverage, a scanner, a formatter) |
| `wrapper` | 1 | An orchestrator reporting that something it ran failed (npm, make, gradle, BuildKit) |
| `fallback` | 0 | The generic catch-all |

An `issue` outranks the `tool` it broke: shed the issue and the model blames the code;
shed the tool and the cause is still there. A `gate` ranks below the `tool` because a
failing test fails coverage too. A `wrapper` prints *after* the tool it ran, so it never
outranks it wherever it sits. Within a role the later window wins, because a job stops
at its first failing command. Only windows separated by unselected lines are rankable;
adjacent ones merge and keep the highest role among them.

**`description` is prompt text.** The LLM sees `id [role]: description` for every
output whose anchor reached the excerpt (`official/ruff.check [tool]: …`). It knows
jest, not your in-house deploy CLI, so say what the tool is and what its failure
*means* (`E-LOCK: another deploy holds the lock, not a code bug`), not only which lines
the window keeps. One line of 20-250 printable ASCII characters; the prompt frames it as
context, and the log wins where the two disagree.

A loaded matcher's id is `alias/id`, so the same bare id from two registries is two
matchers. To change a shipped matcher, copy it into your own registry and include that
instead; there is no field-by-field override.

Every field you add to `config/schemas/` needs a `description=` — it becomes the text in
the published `ci-doctor.schema.json`, and `test_json_schema_documents_every_field` fails
without it. The same goes for the matcher spec models: their descriptions are the field
tables on the docs site (`mise run docs:data`) and the published
`matcher-v1.schema.json`.

The matcher catalogue is the official registry's site, https://matchers.cidoc.dev.

### 5.2 Where a pattern goes: the classifier or the catalogue

There are two places a "this looks like a failure" regex could land, and they answer
different questions at different stages:

| | `_ERROR_RE` in `core/attribution.py` | a matcher in a registry |
|---|---|---|
| Question | did anything in this **section** fail? | which **lines** are the evidence? |
| Output | one boolean per line | a windowed excerpt, ranked |
| Runs | before extraction, and only on rule 6 (last resort) | after the phase is already decided |
| Tunable | no — `attribute()` takes no `Config`, by design (invariant #7) | yes, per repo, via `matchers.include` |

So the classifier's list stays **runner-level**: the runner's own error annotations
(`##[error]`, `ERROR:`, `FATAL`) and a non-zero exit. A `pytest`/`npm`/`go` signature
added there would be a second copy of the catalogue, hardcoded where no
`.ci-doctor.yml` can reach it — and it buys nothing, because a tool that fails at all
makes its runner say so. `test_the_classifier_does_not_carry_a_second_matcher_catalogue`
pins that.

New language pack → a registry, always. Touch `_ERROR_RE` only when a **runner**
has a failure marker we cannot see.

### 5.3 The failure category

`_CATEGORY` in `llm/report.py` maps a provider **reason** to a category when the reason
settles it (`no_runner`/`runner_system` → infrastructure, `timeout`, `missing_dependency`).
A `script_failure` has no deterministic category: classifying it as test/build/runtime
would mean matching tool-specific regexes (pytest, tsc, go…) that duplicate the matcher
catalogue and belong to the model. So without an LLM the category is honestly `unknown`
— the deterministic pipeline still decides the **phase** (where it broke); the model
decides the category (what kind). Do not reintroduce log-signature category guessing here.
A matcher's `role` and `tags` rank and describe *evidence*; neither ever sets
the category.

### 5.4 Add a provider

**Two ports, chosen independently.** `CIProvider` reads the failed run; `SCMProvider`
posts the note. Config picks them separately (`ci:` and `scm:`) because the real world
mixes them — Jenkins builds GitLab repos, Woodpecker builds Forgejo ones. A vendor that
is both (GitLab, GitHub) implements both ports on **one class over one client**: their
pipelines and merge requests are the same API, and connecting twice would mean a second
token read and a second version probe for nothing.

1. `providers/<name>/{provider,segmenter,reasons}.py` implementing `CIProvider`,
   `SCMProvider`, or both, plus `LogSegmenter` for a CI. A `CIProvider` lists runs too
   (`list_runs`): map each neutral filter onto the vendor's query, and the vendor's
   states back onto `RunStatus`, keeping the raw word in `raw_status`.
2. Canonicalise section names to the tokens the `phases:` map already uses
   (`checkout`, `run`, `post`, …) so phase assignment needs no core change.
3. One line in `providers/registry.py`'s `ADAPTERS`, and one in `SEGMENTERS` if it
   is a CI. A CI also gets an entry in `providers/hosts.py`, so `init` offers it. `make_ci_provider` / `make_scm_provider` sort out which ports the class
   implements; a CI with no git host simply posts no note.
4. `SEGMENTERS` keys on `ci`, never on `scm` — log framing is whatever the *runner*
   printed, which is why one segmenter can serve several CI systems (Forgejo and
   Gitea Actions both run act_runner and emit GitHub's `##[group]`).
5. Add a log builder for the format to `support.LOGS` (§4.2).
   `test_every_segmenter_has_a_log_builder` matches it against the same `SEGMENTERS`
   table. Builders are keyed on log format, so a git-host-only adapter owes none.
6. `test_core_carries_no_vendor_name_in_its_code` must stay green — add the new
   vendor to its regex. If it fires, the abstraction broke.

**Call the vendor's REST API through `providers/api_client.py`, not an SDK.** A
provider needs only a few calls, and `ApiClient` already handles auth, TLS,
pagination, rate limits and redirects. A new adapter only names its endpoints and maps
the JSON in `_to_job`. On a log, turn an `ApiError` into `None` (no log) or
`errors.LogUnavailable` (could not read it), per §7. What a failed connection says to the
user is in `lib/outage.py`; don't show a library's own message. Test it with `support.FakeApi`.

### 5.5 Resolve the repository outside CI

ci-doctor runs on a laptop too, where a CI system's predefined variables do not exist.
Adapters resolve the repository as *env var first, then* `providers/git_origin.py`,
which reads the `origin` remote and **warns** that it guessed. Any new provider should
do the same rather than hard-failing on a missing variable.

## 6. Style

- **Match the surrounding code.** Comment density, naming, and idiom are already
  consistent — follow them.
- Module docstrings explain **why**, not what. Keep that; it is the repo's main
  onboarding surface.
- Comment the non-obvious decision, not the obvious line. Rationale and known
  ceilings earn a comment; restating the code does not.
- Mark a deliberate shortcut with a `ponytail:` comment naming the ceiling and the
  upgrade path, e.g. `# ponytail: ~4 chars/token heuristic; swap for a real tokenizer`.
- No unrequested abstractions: no interface with one implementation, no config for a
  value that never changes.
- `# noqa: <CODE>` needs a trailing reason (see existing `BLE001` uses).

### 6.1 Comments and docstrings

Write them for a colleague reading the code for the first time.

- **Short.** One idea per comment. A docstring's first line fits on one line; its
  body is a few sentences at most. If it needs more, the code or the design needs work.
- **Plain words.** Say it the way you would say it out loud. No metaphors, no
  emphasis, no selling.
- **Why, not what.** Skip what the code already says. A name that needs a comment
  needs a better name.
- **Now, not history.** "Used to", "was" and "no longer" belong in the commit message.
  The one exception is §7, which records what bit us so it does not bite again.
- **Args, Returns, Raises: one line each** where the value allows. Describe the
  value, not its type; the annotation already says that.
- **Cite, don't repeat.** Name an invariant by number (`invariant #5`) or a section
  (`§7`) instead of restating it.
- **Keep them true.** Change a comment with the code it describes, or delete it.

## 7. Gotchas that have already bitten us

Real bugs, kept here so they don't recur:

- **typer 0.26+ runs on its own copy of click.** `click.get_current_context()` finds
  nothing there, so every command crashed on a fresh install while the locked tests
  passed. `cli/` imports no click (`tests/test_layout.py`); the global options live in
  ContextVars set by the root callback. huggingface-hub 1.x capped typer below 0.26,
  so the lock held an old typer while fresh installs got a new one; the `huggingface`
  backend was dropped to lift the cap.
- **A file read or written without an encoding uses the locale's.** On Windows that
  is not UTF-8, and the first Windows runs failed on it. Pass
  `encoding=ENCODING` (`lib/files.py`) to every `read_text`, `write_text` and `open`.
- **`rich` crops, it doesn't wrap, when `Console(soft_wrap=True)`.** Content inside a
  `Panel` gets cut at the border with no continuation. Pass `soft_wrap=False` on that
  specific `print` and build the `Text` with `overflow="fold"`.
- **`RichHandler(highlighter=None)` does not disable highlighting** — rich does
  `highlighter or ReprHighlighter()`, so `None` falls back to the default. Pass
  `NullHighlighter()`.
- **A `Panel` `subtitle=` is drawn inside the bottom border** and is cropped to the box
  width. Long text belongs in the body, not the border.
- **A matcher that matches nothing fails silently** — the tail window still returns
  output, so the test looks fine. Assert on `run(...)` being non-empty; `verify` now
  fails a variant that anchors in none of its fixtures.
- **The report is the last place evidence can be lost, and it was losing it.**
  `deterministic_report` re-trimmed `bundle.blamed_lines` to a hardcoded `[-15:]`,
  throwing away the selection that denoise + matcher ranking + `budget.fit` had just
  made — silently, with `bundle.truncated` still `False`. On a two-error rust build it
  kept E0599 and decapitated E0308, the error that *caused* it. Never re-cut the bundle
  by a fixed count; it is already budgeted. If a display cap is genuinely needed, it
  announces itself (`_capped`), like every other cut in the pipeline.
- **A matcher that matches the *runner* is worse than one that matches nothing.** Every
  failed job ends with `ERROR: Job failed: exit code N` (GitLab) or
  `##[error]Process completed with exit code N.` (GitHub), so a pack anchored on a bare
  `^ERROR: .*failed` looks covered by every fixture in the registry while proving nothing.
  `bazel` shipped that way and opened a high-ranked window on 40 of 41 logs.
  `matchers verify` now runs every output over a corpus of these trailers
  (`RUNNER_TRAILERS`, all `exit code 1`) and fails any that fires there except a
  fallback. `oom` may still match `exit code 137`: it is the *only* OOM signal GitLab
  gives.
- **A pack can also be "covered" by the wrong tool.** `jest`'s `^FAIL ` matched
  `go test`'s `FAIL example.com/pkg 0.038s`, and `maven_gradle` only ever fired on
  gradle's half of its own pattern — both looked green for months. `matchers verify
  --json` lists every output that fires on another matcher's fixture, and
  `--cross-fire` fails on them; a variant per spelling catches the dead half.
- **Uncommenting the `llm:` block in `defaults.yml` makes the test suite call a real
  model**, taking it from ~2s to ~2min, and breaks
  `test_backends.py::test_backend_ready_rules` (it asserts a backend is *not* ready
  without a model, which the shipped default then supplies).
- **A GitHub `##[group]` wraps a step's *header*, not the step.** The `with:`/`env:`/
  `shell:` block is inside the group; everything the step actually printed comes after
  `##[endgroup]`. Reading a group as "the step" therefore collects the step's inputs and
  drops its output — the evidence we exist to find — and it looks fine until you segment
  a real job log. A step stays current past its `##[endgroup]` and ends when the runner
  says so (`Process completed with exit code N`), which is also what leaves a section
  *open* for a cancelled or timed-out job.
- **A runner's warning is not a tool printing "warning".** GitLab's runner prefixes its
  own lines with `WARNING:`; GitHub uses the `##[warning]` annotation. `_is_warning_line`
  matches those two **case-sensitively** on purpose: `Warning:` and `warning:` are what
  apt, pip and docker print from *inside* a step, and excusing those would let a real
  failure go unblamed. It is also warnings only, not the whole `##[...]` syntax — the
  predicate also decides which phases are reported as contributing factors, so admitting
  `##[notice]`/`##[debug]` would surface a debug line to the user as a warning. Adding a
  provider whose form is missing silently re-opens the "blamed the cache" bug, and
  log ordering hides it whenever the noisy section comes first — pin it with a unit
  case, not a log.
- **A `^`-anchored matcher does not see the raw file.** Segmentation strips the
  provider's framing (GitHub prefixes every line with an ISO timestamp) before
  the engine runs, so test matchers against segmented lines (`read_fixture` in
  `matchers/verify.py` does it, by the fixture's `.github.log` / `.gitlab.log` name),
  never `raw_log.splitlines()`.
- **A log that could not be read is not a job that never ran.** A provider answered every
  failed log fetch with `None`, and attribution rule 1 reads `None` as "the job never got a
  runner", so a 403 (GitHub job logs need admin rights) became phase `provision`, reason
  `no_runner`, confidence high, with an empty excerpt — a confident wrong diagnosis. A
  provider now returns `None` only for a log that is absent (404, 410, empty) and raises
  `LogUnavailable` for the rest; `analyze_run` records it as `Job.log_error`, attribution
  skips rule 1 and caps the verdict at low confidence, and the report, the prompt and the
  MCP brief all say the log was unavailable. A new provider must draw the same line.
- **The domain models are plain dataclasses, not pydantic** — nothing validates what an
  adapter puts in them. A `datetime` where the model says `str | None` sails through and
  crashes much later, in the JSON dump. Normalise at the adapter boundary.

## 8. Releases

Versions are **[PEP 440](https://peps.python.org/pep-0440/)** — Python packaging's own
spec, and the one PyPI normalises against. Not SemVer: `0.0.1a2`, never `0.0.1-a.2`.

`uv version` is the only thing that writes a version. It updates `pyproject.toml` and
re-locks `uv.lock` in one step, so the two can never disagree. Never hand-edit either,
and never create a release tag by hand: the pipeline owns both.

### 8.1 Two pull requests drive a release

A merge to `master` publishes nothing. When it passes CI, `release.yml` opens or updates:

| Pull request | Merging it |
|---|---|
| `chore(release): 1.1.0rc2` | Publishes that candidate: a tag, a GitHub prerelease with the schemas and the SBOM, and PyPI. No docs. |
| `chore(release): 1.1.0` | Promotes the last candidate: the same steps, as the latest GitHub release, then the docs site. |

- **Stable is built from its candidate's tag, not from `master`**, with only the version
  changed. What landed after the candidate waits for the next one. So the stable tag sits on
  a commit next to `master`, not on it.
- **Found a bug in a candidate?** Merge the fix, then the next candidate's PR. The promote PR
  moves to the new one.

The full pipeline map is [docs/ci-cd.md](docs/ci-cd.md).

### 8.2 Which version

`scripts/release_plan.py` decides it from the commits since the last stable tag, with
[git-cliff](https://git-cliff.org) (`cliff.toml`):

| Since the last stable version | Example, after `1.0.0` |
|---|---|
| Only fixes or reverts | `1.0.1rc1` |
| A feature | `1.1.0rc1` |
| A breaking change (`feat!:`, or `BREAKING CHANGE:` as its own paragraph in the body) | `2.0.0rc1` |

The counter is the highest existing candidate of that exact version, plus one: `1.1.0rc2` goes to
`1.1.0rc3`, and a jump to `2.0.0` starts at `2.0.0rc1`. The candidates left behind stay on PyPI,
unused. Docs, chores and dependency bumps never open a candidate; they ship with the next one.

Until the first stable release the version is fixed at `1.0.0`, and the alpha-era rules hold: no
back-compat or aliases for breaking changes, and matcher format changes go into schema 1
(invariant #11). From `1.0.0` on, a breaking change is a major version, and a matcher format
change needs a new schema version.

Two consequences worth knowing:

- **Once `1.0.0` exists, candidates need `pip install --pre ci-doctorr`.** Until then pip installs
  the newest candidate, because there is no stable release.
- **Candidates are GitHub prereleases**, so `/releases/latest` stays on stable. The config schema
  `$id` points through it (`releases/latest/download/ci-doctor.schema.json`).
