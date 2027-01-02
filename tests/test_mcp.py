"""`ci-doctor mcp`: the tools an agent calls, driven through the SDK's in-memory client.

No socket and no subprocess: the client and the server share a pair of memory
streams, so the air-gap guard in `conftest.py` stays on.
"""

import json
import subprocess
import sys

import anyio
import pytest
import yaml
from mcp import Client

from ci_doctor.agent.server import build
from ci_doctor.config.files import ConfigFiles
from ci_doctor.core.models import FailureReason, Job, Run
from ci_doctor.errors import LogUnavailable
from ci_doctor.service.fit import CANCELLED_EXCERPT, MIN_JOB_TOKENS, TWIN_EXCERPT, _shares
from tests import support

SECRET = "glpat-" + "a" * 20
PYTEST_FAILURE = [
    "===== FAILURES =====",
    "E   assert 1 == 2",
    f"pushing with {SECRET}",
    "===== short test summary =====",
]


@pytest.fixture
def project(tmp_path, monkeypatch, fx_registry):
    """A project directory as the cwd, its `.ci-doctor.yml` selecting `fx/pytest`."""
    monkeypatch.chdir(tmp_path)
    config = tmp_path / ".ci-doctor.yml"
    config.write_text(
        yaml.safe_dump({"matchers": {"registries": {"fx": str(fx_registry)}, "include": ["fx/pytest"]}})
    )
    return config


def _call(config, tool, **arguments):
    """Call one tool on a fresh server whose matcher edits go to `config`; returns the raw result."""

    async def call():
        async with Client(build(ConfigFiles([], config))) as client:
            return await client.call_tool(tool, arguments)

    return anyio.run(call)


def _result(config, tool, **arguments):
    """The tool's structured result, unwrapped; fails the test on a tool error."""
    result = _call(config, tool, **arguments)
    assert not result.is_error, result.content
    content = result.structured_content
    return content["result"] if set(content) == {"result"} else content


def _error(config, tool, **arguments):
    """The message of a call that must fail."""
    result = _call(config, tool, **arguments)
    assert result.is_error
    return result.content[0].text


def _wire(monkeypatch, project, provider="github", names="ab", unreadable=None):
    """Serve a run whose jobs all failed with `PYTEST_FAILURE`, framed as `provider` frames its logs.

    With `unreadable`, fetching a job's log fails with that message instead.
    """
    project.write_text(project.read_text() + f"ci: {provider}\n")

    class Provider(support.ProviderDefaults):
        def fetch_run(self, run_ref):
            jobs = [
                Job(
                    id=n,
                    name=n,
                    status="failed",
                    failure_reason=FailureReason.SCRIPT_FAILURE,
                    started_at=f"2024-01-01T00:0{i}:00Z",
                )
                for i, n in enumerate(names)
            ]
            return Run(id=run_ref, jobs=jobs)

        def fetch_job_log(self, job):
            if unreadable:
                raise LogUnavailable(unreadable)
            return support.script_log(provider, PYTEST_FAILURE)

    monkeypatch.setattr("ci_doctor.service.analyze.make_ci_provider", lambda cfg: Provider())


@pytest.mark.parametrize("provider", support.PROVIDERS)
def test_analyze_run_briefs_the_job_for_the_agent_to_explain(project, monkeypatch, provider):
    """The brief carries the settled phase, the excerpt, the matcher behind it and the instructions."""
    _wire(monkeypatch, project, provider, names="a")
    [brief] = _result(project, "analyze_run", run_id="42")
    assert brief["failure_phase"] == "script"
    assert "E   assert 1 == 2" in brief["excerpt"]
    assert [m["id"] for m in brief["matchers"]] == ["fx/pytest"]
    assert brief["instructions"].startswith("Your next step")  # what to do, before the long excerpt
    assert "answer now" in brief["instructions"] and "How to read this brief:" in brief["instructions"]
    assert next(iter(brief)) == "instructions"
    assert "script" in brief["instructions"]


def test_analyze_run_builds_no_llm_client_whatever_the_config_says(project, monkeypatch):
    """Invariant #12: the agent is the model, so an enabled, configured `llm:` is never used."""

    def no_client(*args, **kwargs):
        raise AssertionError("the MCP server built an LLM client")

    monkeypatch.setattr("ci_doctor.llm.backends.make_client", no_client)
    monkeypatch.setattr("ci_doctor.llm.report.client_for_run", no_client)
    monkeypatch.setattr("ci_doctor.llm.report.produce_report", no_client)
    project.write_text(project.read_text() + "llm: {enabled: true, model: m, api_base: http://stub}\n")
    _wire(monkeypatch, project, names="a")
    [brief] = _result(project, "analyze_run", run_id="42")
    assert brief["failure_phase"] == "script"


def test_a_brief_says_when_the_log_could_not_be_read(project, monkeypatch):
    """The agent must not be handed an empty excerpt and a confident phase as if the job had printed nothing."""
    _wire(monkeypatch, project, names="a", unreadable=f"HTTP 403: Must have admin rights, {SECRET}")
    [brief] = _result(project, "analyze_run", run_id="42")
    assert brief["log_error"].startswith("HTTP 403: Must have admin rights")
    assert SECRET not in brief["log_error"]
    assert (brief["excerpt"], brief["confidence"], brief["failure_phase"]) == ("", "low", "script")


def test_a_brief_never_carries_an_unredacted_secret(project, monkeypatch):
    """Invariant #5: the excerpt leaves the process scrubbed."""
    _wire(monkeypatch, project, names="a")
    result = _call(project, "analyze_run", run_id="42")
    assert SECRET not in json.dumps(result.structured_content)
    assert "[REDACTED:" in result.structured_content["result"][0]["excerpt"]


def test_analysis_calls_no_model_even_when_one_is_configured(project, monkeypatch):
    """Invariant #12: the agent is the model, whatever `llm:` says."""
    _wire(monkeypatch, project, names="a")
    project.write_text(project.read_text() + "llm: {enabled: true, model: m, api_base: 'http://stub'}\n")

    def no_client(*args, **kwargs):
        raise AssertionError("the MCP server built an LLM client")

    monkeypatch.setattr("ci_doctor.llm.backends.make_client", no_client)
    assert _result(project, "analyze_run", run_id="42")


def test_analyze_run_briefs_each_failed_job_and_writes_nothing(project, tmp_path, monkeypatch):
    """A live run: one brief per failed job, in pipeline order, and no report files (invariant #10)."""
    _wire(monkeypatch, project)
    before = sorted(p.name for p in tmp_path.iterdir())
    assert [b["job_name"] for b in _result(project, "analyze_run", run_id="42")] == ["a", "b"]
    assert [b["job_id"] for b in _result(project, "analyze_run", run_id="42", job_id="b")] == ["b"]
    assert sorted(p.name for p in tmp_path.iterdir()) == before


def test_a_failure_reaches_the_agent_as_a_message_and_the_server_survives(project, monkeypatch):
    """A crash comes back readable and redacted; it does not take the server down."""

    def crash(cfg):
        raise ConnectionError(f"401 from the CI system, token {SECRET}")

    monkeypatch.setattr("ci_doctor.service.analyze.make_ci_provider", crash)

    async def calls():
        async with Client(build(ConfigFiles([], project))) as client:
            crashed = await client.call_tool("analyze_run", {"run_id": "42"})
            alive = await client.call_tool("check_setup", {})
            return crashed, alive

    crashed, alive = anyio.run(calls)
    assert crashed.is_error and "ConnectionError: 401 from the CI system" in crashed.content[0].text
    assert SECRET not in crashed.content[0].text
    assert not alive.is_error and "config ok" in alive.content[0].text


def test_an_agent_can_find_add_list_and_remove_matchers(project):
    """The selection flow end to end: search, add, see it listed, remove it again."""
    hits = {h["name"]: h for h in _result(project, "search_matchers", registry="fx")}
    assert hits["fx/python_traceback"]["kind"] == "matcher" and hits["fx/python"]["kind"] == "bundle"
    assert [h["name"] for h in _result(project, "search_matchers", term="uncaught", registry="fx")] == [
        "fx/python_traceback"
    ]

    added = _result(project, "add_matchers", refs=["fx/python_traceback", "fx/pytest"])
    assert added["file"] == str(project) and added["changed"] == ["fx/python_traceback"]
    assert added["skipped"] == [{"ref": "fx/pytest", "why": "already in include"}]
    assert added["note"] is None  # the file already had an include
    listed = _result(project, "list_matchers")
    assert [m["matcher"] for m in listed["included"]] == ["fx/pytest", "fx/python_traceback"]

    assert _result(project, "remove_matchers", refs=["fx/python_traceback"])["changed"] == [
        "fx/python_traceback"
    ]
    assert yaml.safe_load(project.read_text())["matchers"]["include"] == ["fx/pytest"]
    assert "What runs now: official/all." in _result(project, "remove_matchers", refs=["fx/pytest"])["note"]


def test_add_edits_only_the_matchers_block_and_rejects_an_unknown_name(project):
    """Invariant #12: the one thing the server writes is `matchers:`; a bad ref writes nothing."""
    project.write_text("# the team's config\nci: gitlab\n" + project.read_text())
    before = project.read_text()
    assert "did you mean fx/pytest?" in _error(project, "add_matchers", refs=["fx/pytst"])
    assert project.read_text() == before

    _result(project, "add_matchers", refs=["fx/python_traceback"])
    after = project.read_text()
    assert after.startswith("# the team's config\nci: gitlab\n")
    assert yaml.safe_load(after) == {**yaml.safe_load(before), "matchers": yaml.safe_load(after)["matchers"]}


def test_tools_say_which_of_them_write():
    """A harness asks the user before a tool that is not read-only: only the two edits are."""

    async def tools():
        async with Client(build(ConfigFiles([]))) as client:
            return (await client.list_tools()).tools

    writes = {t.name for t in anyio.run(tools) if not t.annotations.read_only_hint}
    assert writes == {"add_matchers", "remove_matchers"}


def test_stdout_carries_only_protocol(project):
    """Invariant #12: on stdio, a stray print would corrupt the stream the agent is parsing."""
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "t", "version": "0"},
        },
    }
    proc = subprocess.run(
        [sys.executable, "-m", "ci_doctor.cli", "--log-level", "debug", "mcp"],
        input=json.dumps(request) + "\n",
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    replies = [json.loads(line) for line in proc.stdout.splitlines()]
    assert replies and replies[0]["result"]["serverInfo"]["name"] == "ci-doctor"


def test_check_setup_says_when_the_api_token_is_missing(project, monkeypatch):
    """The agent learns up front that live runs need a token, and which variable, instead of a 403 later."""
    monkeypatch.delenv("CI_DOCTOR_GITHUB_TOKEN", raising=False)
    project.write_text(project.read_text() + "ci: github\n")
    summary = _result(project, "check_setup")
    assert summary.startswith("config ok") and "No API token: set CI_DOCTOR_GITHUB_TOKEN" in summary

    monkeypatch.setenv("CI_DOCTOR_GITHUB_TOKEN", SECRET)
    summary = _result(project, "check_setup")
    assert summary.endswith("API token: set.") and SECRET not in summary


def test_list_runs_hands_the_filter_to_the_provider_and_returns_summaries(project, monkeypatch):
    """The agent's filter reaches the provider in neutral words, and each run comes back with its id."""
    from ci_doctor.core.models import RunEvent, RunFilter, RunStatus, RunSummary

    seen = []

    class Provider(support.ProviderDefaults):
        def list_runs(self, run_filter):
            seen.append(run_filter)
            return [
                RunSummary(
                    id="42",
                    status=RunStatus.FAILED,
                    branch="main",
                    sha="deadbeef",
                    event="push",
                    created_at="2026-11-10T09:00:00Z",
                    web_url="https://ci/run/42",
                    title=f"rotate {SECRET}",
                )
            ]

    monkeypatch.setattr("ci_doctor.service.runs.make_ci_provider", lambda cfg: Provider())
    [run] = _result(project, "list_runs", status="failed", branch="main", event="push", limit=3)
    assert seen == [RunFilter(RunStatus.FAILED, "main", None, None, RunEvent.PUSH, None, None, 3)]
    assert (run["id"], run["status"], run["web_url"]) == ("42", "failed", "https://ci/run/42")
    assert SECRET not in run["title"]


def test_list_runs_refuses_a_bad_filter_with_a_message(project):
    """An unknown status is rejected by the schema, a bad date by the service; both say why."""
    assert "failed" in _error(project, "list_runs", status="broken")
    assert "since must be an ISO 8601 date" in _error(project, "list_runs", since="last week")


def test_list_runs_tells_the_agent_its_filters():
    """Each parameter carries a description and the statuses are an enum, so the agent need not guess."""

    async def tools():
        async with Client(build(ConfigFiles([], None))) as client:
            return await client.list_tools()

    [tool] = [t for t in anyio.run(tools).tools if t.name == "list_runs"]
    props = tool.input_schema["properties"]
    assert set(props) == {"status", "branch", "sha", "actor", "event", "since", "until", "limit"}
    assert all("description" in p for p in props.values())
    assert "failed" in tool.input_schema["$defs"]["RunStatus"]["enum"]
    assert tool.annotations.read_only_hint


def test_a_matrix_duplicate_keeps_its_verdict_but_not_its_excerpt(project, monkeypatch):
    """The same failure on two matrix entries: the second brief points at the first instead of repeating it."""
    _wire(monkeypatch, project)
    a, b = _result(project, "analyze_run", run_id="42")
    assert "assert 1 == 2" in a["excerpt"] and a["same_failure_as"] is None
    assert b["excerpt"] == TWIN_EXCERPT.format(job_id="a") and b["truncated"] and b["same_failure_as"] == "a"
    assert b["failure_phase"] == a["failure_phase"]


def test_a_run_with_big_excerpts_fits_one_budget(project, monkeypatch):
    """Different failures in several jobs share the run budget; every cut is marked, none silent."""
    project.write_text(project.read_text() + "ci: github\n")
    failures = {
        n: [
            "===== FAILURES =====",
            *(f"E   assert {n}{i} == {i}" for i in range(400)),
            "===== short test summary =====",
        ]
        for n in ("x", "y")
    }

    class Provider(support.ProviderDefaults):
        def fetch_run(self, run_ref):
            return Run(
                id=run_ref,
                jobs=[
                    Job(
                        id=n,
                        name=n,
                        status="failed",
                        failure_reason=FailureReason.SCRIPT_FAILURE,
                        started_at=f"2024-01-01T00:0{i}:00Z",
                    )
                    for i, n in enumerate(failures)
                ],
            )

        def fetch_job_log(self, job):
            return support.script_log("github", failures[job.id])

    monkeypatch.setattr("ci_doctor.service.analyze.make_ci_provider", lambda cfg: Provider())
    full = _result(project, "analyze_run", run_id="42")
    monkeypatch.setattr("ci_doctor.agent.server.RUN_BUDGET_TOKENS", 1200)
    fitted = _result(project, "analyze_run", run_id="42")
    for before, after in zip(full, fitted, strict=True):
        assert after["same_failure_as"] is None
        assert len(after["excerpt"]) < len(before["excerpt"])
        assert after["truncated"] and "elided to fit token budget" in after["excerpt"]


def test_run_budget_shares_leave_small_excerpts_whole():
    """Small excerpts keep all they need; the big ones split what is left, never below the floor."""
    assert _shares([100, 5000, 5000], 3000) == [100, 1450, 1450]
    assert _shares([100, 200], 3000) == [100, 200]
    assert _shares([5000] * 10, 3000) == [MIN_JOB_TOKENS] * 10


def _run_of(project, monkeypatch, jobs):
    """Wire a provider whose run has `jobs`: `(id, reason, log lines)` each, or `(…, finished_at)`."""
    project.write_text(project.read_text() + "ci: github\n")

    class Provider(support.ProviderDefaults):
        def fetch_run(self, run_ref):
            return Run(
                id=run_ref,
                jobs=[
                    Job(
                        id=n,
                        name=n,
                        status="failed",
                        failure_reason=reason,
                        started_at=f"2024-01-01T00:0{i}:00Z",
                        finished_at=rest[0] if rest else None,
                    )
                    for i, (n, reason, _, *rest) in enumerate(jobs)
                ],
            )

        def fetch_job_log(self, job):
            return support.script_log("github", next(lines for n, _, lines, *_ in jobs if n == job.id))

    monkeypatch.setattr("ci_doctor.service.analyze.make_ci_provider", lambda cfg: Provider())


def test_jobs_cancelled_because_another_failed_keep_their_verdict_but_not_their_excerpt(project, monkeypatch):
    """Fail-fast cancels the rest of the matrix: those logs end mid-work and explain nothing.

    rust-lang/rust: 9 of 10 briefs were cancelled jobs, each with a full excerpt.
    """
    _run_of(
        project,
        monkeypatch,
        [
            ("build", FailureReason.CANCELLED, [f"Compiling crate{i} v0.1.0" for i in range(50)]),
            ("test", FailureReason.SCRIPT_FAILURE, ["E   assert 1 == 2", "FAILED tests/test_x.py::test_y"]),
        ],
    )
    cancelled, failed = _result(project, "analyze_run", run_id="42")
    assert cancelled["reason"] == "cancelled" and cancelled["excerpt"] == CANCELLED_EXCERPT
    assert cancelled["truncated"]  # the cut is visible (invariant #6)
    assert "assert 1 == 2" in failed["excerpt"]


def test_a_job_cancelled_before_another_failed_keeps_its_excerpt(project, monkeypatch):
    """Cancelled by hand or by its timeout before the other job failed: it may be the failure itself."""
    _run_of(
        project,
        monkeypatch,
        [
            ("soak", FailureReason.CANCELLED, ["still waiting for the lock"], "2024-01-01T00:20:00Z"),
            ("lint", FailureReason.SCRIPT_FAILURE, ["E501 line too long"], "2024-01-01T00:30:00Z"),
        ],
    )
    briefs = {b["job_name"]: b for b in _result(project, "analyze_run", run_id="42")}
    assert "still waiting for the lock" in briefs["soak"]["excerpt"]


def test_a_run_that_was_only_cancelled_keeps_its_excerpts(project, monkeypatch):
    """With no job that failed on its own, the cancelled logs are all there is to read."""
    _run_of(project, monkeypatch, [("soak", FailureReason.CANCELLED, ["still waiting for the lock"])])
    [brief] = _result(project, "analyze_run", run_id="42")
    assert "still waiting for the lock" in brief["excerpt"]


def test_the_agent_instructions_come_once_per_result(project, monkeypatch):
    """Repeated on every brief they were most of a many-job result; later briefs point at the first."""
    _run_of(
        project,
        monkeypatch,
        [(n, FailureReason.SCRIPT_FAILURE, [f"E   assert {n} == 2"]) for n in ("a1", "b22", "c333")],
    )
    first, *rest = _result(project, "analyze_run", run_id="42")
    assert "How to read this brief" in first["instructions"] and first["run_jobs"]
    for brief in rest:
        assert brief["instructions"].startswith("Read the first brief's instructions")
        assert brief["failure_phase"] in brief["instructions"] and brief["run_jobs"] == []


def test_failed_jobs_past_the_limit_are_named(project, monkeypatch):
    """Invariant #6: a run with more failed jobs than `max_jobs_analyzed` must not look fully explained."""
    _run_of(
        project,
        monkeypatch,
        [(n, FailureReason.SCRIPT_FAILURE, [f"E   assert {n} == 2"]) for n in ("a1", "b22", "c333")],
    )
    assert "without a brief" not in _result(project, "analyze_run", run_id="42")[0]["instructions"]
    assert (
        "without a brief" not in _result(project, "analyze_run", run_id="42", job_id="a1")[0]["instructions"]
    )
    project.write_text(project.read_text() + "analysis: {max_jobs_analyzed: 1}\n")
    [brief] = _result(project, "analyze_run", run_id="42")
    assert "without a brief: b22, c333." in brief["instructions"]


def test_two_failures_behind_a_shared_preamble_are_not_twins(project, monkeypatch):
    """Long identical install output must not hide that two matrix entries failed different tests."""
    preamble = [
        f"npm warn deprecated pkg-{c}@1.0.0: no longer supported" for c in "abcdefghijklmnopqrstuvwxyz"
    ]
    _run_of(
        project,
        monkeypatch,
        [
            ("a", FailureReason.SCRIPT_FAILURE, [*preamble, "FAILED tests/test_parser.py::test_roundtrip"]),
            ("b", FailureReason.SCRIPT_FAILURE, [*preamble, "FAILED tests/test_net.py::test_connect"]),
        ],
    )
    a, b = _result(project, "analyze_run", run_id="42")
    assert b["same_failure_as"] is None and "test_connect" in b["excerpt"]


def test_analyze_run_reports_its_steps_as_it_goes(project, monkeypatch):
    """The harness hears each step, redacted, in order, whichever pool thread did the work."""
    _wire(monkeypatch, project, names=["build", f"test {SECRET}"])
    steps = []

    async def heard(progress, total, message):
        steps.append((progress, message))

    async def call():
        async with Client(build(ConfigFiles([], project))) as client:
            return await client.call_tool("analyze_run", {"run_id": "42"}, progress_callback=heard)

    assert not anyio.run(call).is_error
    assert [n for n, _ in steps] == list(range(1, len(steps) + 1))
    said = [message for _, message in steps]
    assert said == [
        "Loading matchers",
        "Fetching run 42",
        "2 of 2 jobs to explain; reading 2 log(s)",
        "build: log read",
        "test [REDACTED:glpat]: log read",
        "build: failed in the script phase",
        "test [REDACTED:glpat]: failed in the script phase",
    ]


def test_an_unsent_step_never_costs_the_diagnosis(project, monkeypatch):
    """A harness that stops listening still gets its briefs."""

    async def broken(*args, **kwargs):
        raise RuntimeError("stream closed")

    monkeypatch.setattr("mcp.server.mcpserver.Context.report_progress", broken)
    _wire(monkeypatch, project, names="a")
    assert len(_result(project, "analyze_run", run_id="42")) == 1


def test_every_tool_has_a_title_and_hides_the_context():
    """A harness shows the title; the SDK's context argument must not reach the agent's schema."""

    async def tools():
        async with Client(build(ConfigFiles([]))) as client:
            return (await client.list_tools()).tools

    listed = anyio.run(tools)
    assert all(t.title for t in listed)
    [analyze] = [t for t in listed if t.name == "analyze_run"]
    assert set(analyze.input_schema["properties"]) == {"run_id", "job_id"}
