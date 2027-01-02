"""GitHub adapter: segmenter, reasons, provider mapping, attribution end to end.

The full run through the GitHub path proves core needed no changes for it.
"""

import json
import time
from types import SimpleNamespace

import httpx
import pytest

from ci_doctor.config.loader import load_config
from ci_doctor.core.attribution import attribute
from ci_doctor.core.models import FailureReason, Job, MergeRequestRef, Phase
from ci_doctor.core.phases import assign_phases
from ci_doctor.core.select import select_failed_jobs
from ci_doctor.errors import LogUnavailable
from ci_doctor.providers.api_client import ApiError
from ci_doctor.providers.github.provider import GitHubProvider
from ci_doctor.providers.github.reasons import to_failure_reason
from ci_doctor.providers.github.segmenter import GitHubSegmenter
from ci_doctor.service.logs import WHOLE_LOG_BYTES
from tests.support import FakeApi, json_reply

MARKER = "<!-- ci-doctor:pipeline:999 -->"


def test_reason_mapping():
    """Conclusions map to reasons, and startup_failure wins over the conclusion."""
    assert to_failure_reason("failure") == FailureReason.SCRIPT_FAILURE
    assert to_failure_reason("timed_out") == FailureReason.TIMEOUT
    assert to_failure_reason("cancelled") == FailureReason.CANCELLED
    assert to_failure_reason(None) == FailureReason.UNKNOWN
    assert to_failure_reason("failure", startup_failure=True) == FailureReason.RUNNER_SYSTEM


def test_segmenter_groups_and_canonical_names():
    """Groups become sections with canonical names, originals kept as headers."""
    log = (
        "2024-01-01T00:00:00.0Z ##[group]Run actions/checkout@v4\n"
        "2024-01-01T00:00:01.0Z Syncing repository\n"
        "2024-01-01T00:00:02.0Z ##[endgroup]\n"
        "2024-01-01T00:00:03.0Z ##[group]Run pytest -q\n"
        "2024-01-01T00:00:04.0Z E   assert 1 == 2\n"
        "2024-01-01T00:00:05.0Z ##[endgroup]\n"
        "2024-01-01T00:00:06.0Z ##[error]Process completed with exit code 1\n"
    )
    secs = GitHubSegmenter().segment(log)
    names = [s.name for s in secs]
    assert names == ["checkout", "run", "__trailer__"]
    assert secs[0].header == "Run actions/checkout@v4"  # original name preserved
    assert secs[0].closed and secs[1].closed
    assert "exit code 1" in secs[2].lines[-1].text  # error annotation -> trailer


def test_full_attribution_through_github_path():
    """End to end on a GitHub log, with zero GitHub-specific code in core.

    The provider segmenter plus the shared phase map and classifier reach the
    right verdict — which is the whole point of the ports/adapters split.
    """
    log = (
        "##[group]Run actions/checkout@v4\n"
        "Syncing repository\n"
        "##[endgroup]\n"
        "##[group]Run pytest -q\n"
        "E   assert 1 == 2\n"
        "##[endgroup]\n"
        "##[error]Process completed with exit code 1\n"
    )
    job = Job(id="1", name="test", status="failed", failure_reason=FailureReason.SCRIPT_FAILURE, log=log)
    cfg = load_config(environ={})
    job.sections = GitHubSegmenter().segment(log)
    assign_phases(job.sections, cfg.phases)

    assert job.sections[0].phase == Phase.FETCH  # checkout -> fetch
    assert job.sections[1].phase == Phase.SCRIPT  # run -> script
    attr = attribute(job, job.sections)
    assert attr.phase == Phase.SCRIPT
    assert attr.reason == FailureReason.SCRIPT_FAILURE


REPO = "/repos/acme/app"
RUN = f"{REPO}/actions/runs/999"
BLOB = "https://blob.example.net/log?sig=secret"


def _gh_job(**kw):
    """A workflow job as the API returns it, with fields overridden by kwargs."""
    base = {"id": 0, "name": "", "status": "completed", "conclusion": None, "runner_name": None}
    return {**base, "runner_id": None, "started_at": None, "completed_at": None, "html_url": "", **kw}


def _run_routes(jobs, **run):
    """The two calls `fetch_run` makes: the run, then its jobs."""
    body = {"id": 999, "head_branch": "main", "head_sha": "deadbeef", "html_url": "http://gh/run/999"}
    return {
        ("GET", RUN): json_reply({**body, "pull_requests": [], **run}),
        ("GET", f"{RUN}/jobs"): json_reply({"total_count": len(jobs), "jobs": jobs}),
    }


def _github(routes, environ=None):
    """A GitHubProvider on a FakeApi serving `routes`. Returns both."""
    api = FakeApi(routes)
    env = {"GITHUB_REPOSITORY": "acme/app"} if environ is None else environ
    return GitHubProvider(load_config(environ={}), env, transport=api.transport), api


def test_provider_maps_jobs_and_normalizes_status():
    """Jobs map to the domain model, and failing conclusions become "failed"."""
    jobs = [
        _gh_job(
            id=11,
            name="build",
            conclusion="failure",
            runner_name="gh-runner-1",
            runner_id=7,
            html_url="http://gh/11",
            started_at="2024-01-01T00:00:00Z",
        ),
        _gh_job(id=12, name="flaky", conclusion="timed_out"),
        _gh_job(id=13, name="ok", conclusion="success"),
        _gh_job(id=14, name="slow", conclusion="cancelled"),
        _gh_job(id=15, name="sonar", conclusion="skipped"),
    ]
    provider, _ = _github(
        _run_routes(jobs), {"GITHUB_REPOSITORY": "acme/app", "GITHUB_REF": "refs/pull/42/merge"}
    )
    run = provider.fetch_run("999")

    build = run.jobs[0]
    assert build.status == "failed"  # normalized from conclusion
    assert build.failure_reason == FailureReason.SCRIPT_FAILURE
    assert build.runner.description == "gh-runner-1" and build.runner.id == "7"
    assert build.started_at == "2024-01-01T00:00:00Z"  # kept as the API sends it
    assert run.jobs[1].failure_reason == FailureReason.TIMEOUT
    # The outcome, not the run state "completed": the brief tells a model which jobs passed.
    assert [run.jobs[2].status, run.jobs[4].status] == ["success", "skipped"]
    # A cancellation keeps its own status rather than being flattened into
    # "failed" — the domain has a word for it, and GitLab reports the same one.
    assert run.jobs[3].status == "cancelled"
    assert run.jobs[3].failure_reason == FailureReason.CANCELLED
    assert [j.name for j in select_failed_jobs(run.jobs)] == ["build", "flaky", "slow"]
    assert run.ref == "main" and run.sha == "deadbeef"  # straight off the run, no env vars
    assert run.mr is not None and run.mr.iid == "42"  # PR resolved from GITHUB_REF


def test_a_runs_jobs_are_read_across_every_page():
    """Jobs on later pages are read by following `Link`."""
    second = "https://api.github.com/repositories/1/actions/runs/999/jobs?page=2"
    routes = _run_routes([])
    routes[("GET", f"{RUN}/jobs")] = json_reply(
        {"jobs": [_gh_job(id=1, name="a")]}, link=f'<{second}>; rel="next"'
    )
    routes[("GET", "/repositories/1/actions/runs/999/jobs")] = json_reply({"jobs": [_gh_job(id=2, name="b")]})
    provider, _ = _github(routes)
    assert [j.name for j in provider.fetch_run("999").jobs] == ["a", "b"]


def test_requests_carry_the_token_and_githubs_headers():
    """The token goes in `Authorization`, with GitHub's API headers."""
    provider, api = _github(
        _run_routes([]), {"GITHUB_REPOSITORY": "acme/app", "CI_DOCTOR_GITHUB_TOKEN": "ghp_t"}
    )
    provider.fetch_run("999")
    headers = api.sent("GET", RUN)[0].headers
    assert headers["authorization"] == "Bearer ghp_t"
    assert headers["x-github-api-version"] and headers["accept"] == "application/vnd.github+json"


def test_a_missing_run_is_an_error_naming_github():
    """A missing run raises an error with GitHub's message."""
    provider, _ = _github({})
    with pytest.raises(ApiError, match="GitHub API: HTTP 404: Not Found"):
        provider.fetch_run("999")


def test_pull_request_on_the_run_wins_over_the_ref():
    """The run's own PR list is authoritative; GITHUB_REF is only the fork fallback."""
    provider, _ = _github(
        _run_routes([], pull_requests=[{"number": 7}]),
        {"GITHUB_REPOSITORY": "acme/app", "GITHUB_REF": "refs/pull/42/merge"},
    )
    assert provider.fetch_run("999").mr.iid == "7"


def test_repository_falls_back_to_git_origin(monkeypatch):
    """With no GITHUB_REPOSITORY, the local origin names the repo (and warns)."""
    from ci_doctor.providers import git_origin

    git_origin.origin_repo.cache_clear()
    monkeypatch.setattr(
        git_origin.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout="git@github.com:acme/app.git\n")
    )
    provider, _ = _github({}, environ={})
    assert provider._repo() == REPO
    git_origin.origin_repo.cache_clear()


def test_origin_keeps_nested_gitlab_groups(monkeypatch):
    """A GitLab subgroup path survives; a bare regex on the tail would lose it."""
    from ci_doctor.providers import git_origin

    git_origin.origin_repo.cache_clear()
    monkeypatch.setattr(
        git_origin.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(stdout="https://gitlab.example.com/group/sub/project.git\n"),
    )
    assert git_origin.origin_repo("CI_PROJECT_ID") == "group/sub/project"
    git_origin.origin_repo.cache_clear()


REDIRECT = httpx.Response(302, headers={"location": BLOB})


def test_a_log_is_read_from_the_redirect_target_without_the_token():
    """The log is read from the redirect target, without the token."""
    provider, api = _github(
        {
            ("GET", f"{REPO}/actions/jobs/11/logs"): REDIRECT,
            ("GET", "/log"): httpx.Response(200, text="boom\n"),
        },
        {"GITHUB_REPOSITORY": "acme/app", "CI_DOCTOR_GITHUB_TOKEN": "ghp_t"},
    )
    assert provider.fetch_job_log(Job(id="11", name="build", status="failed")) == "boom\n"
    blob = api.sent("GET", "/log")[0]
    assert blob.url.host == "blob.example.net" and "authorization" not in blob.headers


def test_an_expired_log_is_unavailable_not_missing():
    """The job ran: reading it as "no log" blamed a missing runner, with high confidence."""
    provider, _ = _github({("GET", f"{REPO}/actions/jobs/11/logs"): httpx.Response(410)})
    with pytest.raises(LogUnavailable, match="has expired. Re-run the job"):
        provider.fetch_job_log(Job(id="11", name="build", status="failed"))


def test_a_missing_log_is_none():
    """A job that never started wrote no log: valid data, not an error."""
    gone = httpx.Response(404)
    for log_route, blob in ((gone, None), (REDIRECT, gone), (REDIRECT, httpx.Response(200, text=""))):
        routes = {("GET", f"{REPO}/actions/jobs/11/logs"): log_route}
        if blob is not None:
            routes[("GET", "/log")] = blob
        provider, _ = _github(routes)
        assert provider.fetch_job_log(Job(id="11", name="build", status="failed")) is None


def test_a_refused_log_is_unavailable_not_missing():
    """A 403 says nothing about the job: reading it as "no log" made attribution blame a missing runner."""
    refused = json_reply({"message": "Must have admin rights to Repository."}, 403)
    provider, _ = _github({("GET", f"{REPO}/actions/jobs/11/logs"): refused})
    with pytest.raises(LogUnavailable, match=r"^HTTP 403: Must have admin rights to Repository\.$"):
        provider.fetch_job_log(Job(id="11", name="build", status="failed"))


def test_a_failed_blob_download_is_unavailable_and_never_names_the_signed_url():
    """The blob URL is short-lived and signed; it must not reach a report or an agent."""
    provider, _ = _github(
        {("GET", f"{REPO}/actions/jobs/11/logs"): REDIRECT, ("GET", "/log"): httpx.Response(500)}
    )
    with pytest.raises(LogUnavailable) as err:
        provider.fetch_job_log(Job(id="11", name="build", status="failed"))
    assert str(err.value) == "HTTP 500: Internal Server Error" and "secret" not in str(err.value)


def test_a_timeout_is_unavailable():
    """No response at all: the message says so, since there is no status to give."""

    def slow(request):
        raise httpx.ReadTimeout("timed out", request=request)

    provider, _ = _github({("GET", f"{REPO}/actions/jobs/11/logs"): slow})
    with pytest.raises(LogUnavailable, match="^api.github.com isn't answering"):
        provider.fetch_job_log(Job(id="11", name="build", status="failed"))


def test_the_pr_comment_is_created_when_absent():
    """With no earlier report, one comment is posted with the marker."""
    comments = f"{REPO}/issues/7/comments"
    provider, api = _github(
        {("GET", comments): json_reply([]), ("POST", comments): json_reply({"id": 1}, 201)}
    )
    provider.post_note(MergeRequestRef(iid="7"), "the report", MARKER)
    [posted] = api.sent("POST", comments)
    assert json.loads(posted.content)["body"] == f"the report\n\n{MARKER}"


def test_the_pr_comment_is_edited_in_place_wherever_it_is_listed():
    """Our earlier comment is found by its marker, even on page 2, and edited."""
    comments = f"{REPO}/issues/7/comments"
    page_two = f"https://api.github.com{comments}?page=2"
    provider, api = _github(
        {
            ("GET", comments): [
                json_reply([{"id": 1, "body": "lgtm"}], link=f'<{page_two}>; rel="next"'),
                json_reply([{"id": 2, "body": f"old\n\n{MARKER}"}]),
            ],
            ("PATCH", f"{REPO}/issues/comments/2"): json_reply({"id": 2}),
        }
    )
    provider.post_note(MergeRequestRef(iid="7"), "new report", MARKER)
    [edited] = api.sent("PATCH", f"{REPO}/issues/comments/2")
    assert json.loads(edited.content)["body"].startswith("new report")
    assert api.sent("POST", comments) == []


def test_the_jobs_api_step_results_keep_only_the_steps_the_log_shows():
    """Set-up, service containers, a container action's image build, pre/post hooks and skipped steps print no step of their own."""
    from ci_doctor.core.models import StepResult
    from ci_doctor.providers.github.provider import _steps

    job = {
        "steps": [
            {"name": "Set up job", "conclusion": "success"},
            {"name": "Initialize containers", "conclusion": "success"},
            {"name": "Build scientific-python/action-towncrier-changelog@v2.0.0", "conclusion": "success"},
            {"name": "Run actions/checkout@v7.0.1", "conclusion": "success"},
            {"name": "Check changelog entry", "conclusion": "failure"},
            {"name": "Upload coverage", "conclusion": "skipped"},
            {"name": "Post Run actions/checkout@v7.0.1", "conclusion": "success"},
            {"name": "Stop containers", "conclusion": "success"},
            {"name": "Complete job", "conclusion": "success"},
        ]
    }
    assert _steps(job) == [
        StepResult("Run actions/checkout@v7.0.1", False, passed=True),
        StepResult("Check changelog entry", True),
    ]
    assert _steps({}) == []


def test_a_crafted_step_name_is_read_at_once():
    """Whoever opens a pull request picks its step names; matching one took time quadratic in its length."""
    from ci_doctor.providers.github.provider import _steps

    name = f"Build {'@' * 30_000} "
    start = time.process_time()
    assert [s.name for s in _steps({"steps": [{"name": name, "conclusion": "success"}]})] == [name]
    assert time.process_time() - start < 1


def _ranged(body: bytes):
    """A log blob that honours `Range: bytes=a-b` the way GitHub's storage does, and counts bytes sent."""
    sent = []

    def reply(request):
        rng = request.headers.get("range")
        if rng is None:
            sent.append(len(body))
            return httpx.Response(200, content=body)
        start, end = (int(x) for x in rng.removeprefix("bytes=").split("-"))
        chunk = body[start : end + 1]
        sent.append(len(chunk))
        return httpx.Response(
            206, content=chunk, headers={"content-range": f"bytes {start}-{end}/{len(body)}"}
        )

    return reply, sent


def _big_log(*steps):
    """A GitHub log of `steps`, with 4 MB of output from an early step that passed."""
    from tests.support import gh_log

    filler = [f"compiling unit {i:06d} ............................................" for i in range(60_000)]
    return gh_log([("Run ./build.sh", filler), *steps], exit_code=None).encode()


def _fetch(body, steps=(), monkeypatch=None):
    """Fetch job 11's log from a ranged blob; the tail starts at 64 KiB and logs over 256 KiB are big."""
    from ci_doctor.core.models import StepResult
    from ci_doctor.providers.github.segmenter import GitHubSegmenter
    from ci_doctor.service import logs

    monkeypatch.setattr(logs, "WHOLE_LOG_BYTES", 256 * 1024)
    monkeypatch.setattr(logs, "TAIL_FIRST_BYTES", 64 * 1024)
    reply, sent = _ranged(body)
    provider, _ = _github({("GET", f"{REPO}/actions/jobs/11/logs"): REDIRECT, ("GET", "/log"): reply})
    job = Job(id="11", name="test", status="failed", steps=[StepResult(n, f) for n, f in steps])
    return logs.read_job_log(provider, job, GitHubSegmenter()), sent


def test_a_large_logs_tail_is_enough_when_it_holds_the_failed_step(monkeypatch):
    """GitHub serves logs at 0.3-2 MB/s: onnxruntime's 104 MB took 4 minutes for a failure in its last 0.1%."""
    failure = "FAILED tests/test_ops.py::test_paged_attention - AssertionError"
    body = _big_log(("Run pytest -q", [failure, "##[error]Process completed with exit code 1."]))
    text, sent = _fetch(body, [("Build", False), ("Test", True)], monkeypatch)

    assert failure in text
    assert "… [first " in text and "bytes of the log not fetched] …" in text
    assert sum(sent) < len(body) / 10


def test_a_tail_inside_the_failed_step_reads_as_that_step(monkeypatch):
    """onnxruntime: the failed test step is 106 of the log's 109 MB, so no tail holds its start.

    The step list says the tail starts inside it; its header is put back, so the cut
    step is the blamed step and not preamble.
    """
    from ci_doctor.core.evidence import evidence_lines
    from tests.support import gh_log

    failure = "SUBFAILED transformers/test_ubtree_ops.py::test_paged_attention"
    filler = [
        f"PASSED tests/test_{i:06d}.py::test_case ................................" for i in range(60_000)
    ]
    body = gh_log([("Run nvidia-smi", ["GPU 0: A10"]), ("Run pytest", [*filler, failure])]).encode()
    text, sent = _fetch(body, [("nvidia-smi", False), ("Run tests", True)], monkeypatch)

    assert sum(sent) < len(body) / 10
    assert text.splitlines()[0] == "##[group]Run tests"
    sections = GitHubSegmenter().segment(text)
    assign_phases(sections, load_config(environ={}).phases)
    shown = evidence_lines(sections, Phase.SCRIPT)
    assert failure in shown
    assert any("bytes of the log not fetched" in line for line in shown)  # the cut is visible (invariant #6)


def test_a_tail_past_the_first_failed_step_falls_back_to_the_whole_log(monkeypatch):
    """The API says a step before the tail failed first: a tail holding only a later failure would blame the wrong one."""
    from tests.support import gh_log

    filler = [f"compiling unit {i:06d} ............................................" for i in range(60_000)]
    body = gh_log(
        [
            ("Run ./lint.sh", ["E501 line too long", "##[error]Process completed with exit code 1."]),
            ("Run ./build.sh", filler),
            ("Run notify", ["##[error]Slack: invalid_auth"]),
        ],
        exit_code=None,
    ).encode()
    text, sent = _fetch(body, [("Lint", True), ("Build", False), ("Notify", True)], monkeypatch)

    assert text == body.decode()
    assert sent[-1] == len(body)


def test_a_tail_whose_steps_do_not_line_up_with_the_api_falls_back_to_the_whole_log(monkeypatch):
    """A user step named `Post …` is in the log but not in the API's list: counting from the end is off by one.

    The count would put the tail's start inside the failed step when it is inside the
    next one; the log does not mark that step failed, so the whole log is read.
    """
    from tests.support import gh_log

    filler = [f"compiling unit {i:06d} ............................................" for i in range(60_000)]
    upload = [f"uploading part {i:05d} ......................................" for i in range(2_000)]
    body = gh_log(
        [
            ("Run ./checkout.sh", filler),
            ("Run ./build.sh", ["BUILD BROKE", "##[error]Process completed with exit code 2."]),
            ("Run ./upload-logs.sh", upload),
            ("Run ./post-summary.sh", ["summary posted"]),
        ],
        exit_code=None,
    ).encode()
    # The API's list leaves the user's `Post summary` step out, as it does runner hooks.
    text, sent = _fetch(body, [("Checkout", False), ("Build", True), ("Upload logs", False)], monkeypatch)

    assert "BUILD BROKE" in text
    assert sent[-1] == len(body)


def test_tail_rounds_fetch_only_the_bytes_they_do_not_have(monkeypatch):
    """A tail that never reaches the failure costs the cap once, not the sum of every round."""
    from tests.support import gh_log

    filler = [f"compiling unit {i:06d} ............................................" for i in range(60_000)]
    body = gh_log(
        [
            ("Run ./lint.sh", ["E501", "##[error]Process completed with exit code 1."]),
            ("Run ./build.sh", filler),
        ],
        exit_code=None,
    ).encode()
    text, sent = _fetch(body, [("Lint", True), ("Build", False)], monkeypatch)

    assert text == body.decode()
    assert sum(sent[1:-1]) < len(body)  # the ranged rounds together, between the probe and the whole read


def test_a_small_log_is_downloaded_whole(monkeypatch):
    """Below the threshold the range probe costs one byte and the log comes whole, unmarked."""
    from tests.support import gh_log

    body = gh_log([("Run make", ["make: *** Error 1"])]).encode()
    text, sent = _fetch(body, monkeypatch=monkeypatch)
    assert text == body.decode() and sent == [1, len(body)]


# --- the run's log archive -----------------------------------------------------


def _archive(files):
    """A run log archive holding `files` ({name: text}), as GitHub builds it."""
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in files.items():
            z.writestr(name, text)
    return buf.getvalue()


def _archived_run(files, jobs, *, attempt=1, archive_status=200):
    """A provider whose run 999 has `jobs` and a log archive of `files`; the run already fetched."""
    routes = _run_routes(jobs, run_attempt=attempt)
    path = f"{RUN}/attempts/{attempt}/logs"
    routes[("GET", path)] = REDIRECT
    routes[("GET", "/log")] = httpx.Response(archive_status, content=_archive(files))
    provider, api = _github(routes)
    return provider, api, provider.fetch_run("999")


def test_failed_jobs_logs_come_from_the_runs_archive_by_name():
    """Each job's file is found by its name, however the archive spells a `/` in it, and read whole."""
    jobs = [
        _gh_job(id=1, name="lint / ruff", conclusion="failure", run_attempt=1),
        _gh_job(id=2, name="test (3.12)", conclusion="failure", run_attempt=1),
        _gh_job(id=3, name="docs", conclusion="success", run_attempt=1),
    ]
    files = {
        "0_docs.txt": "docs ok\n",
        "docs/system.txt": "runner\n",
        "2_lint _ ruff.txt": "﻿ruff failed\n",
        "1_test (312).txt": "test failed\n",
    }
    provider, api, run = _archived_run(files, jobs)
    logs = provider.fetch_run_logs(run, [j for j in run.jobs if j.status == "failed"], WHOLE_LOG_BYTES)
    assert logs == {"1": "﻿ruff failed\n", "2": "test failed\n"}
    assert len(api.sent("GET", "/log")) == 1


def test_a_job_whose_name_is_not_unique_or_ran_in_an_earlier_attempt_is_left_to_its_own_log():
    """Two jobs of one name cannot be told apart, and an earlier attempt's job is not in the archive."""
    jobs = [
        _gh_job(id=1, name="build", conclusion="failure", run_attempt=2),
        _gh_job(id=2, name="build", conclusion="failure", run_attempt=2),
        _gh_job(id=3, name="e2e", conclusion="failure", run_attempt=1),
        _gh_job(id=4, name="unit", conclusion="failure", run_attempt=2),
    ]
    files = {"0_build.txt": "a\n", "1_build.txt": "b\n", "2_e2e.txt": "c\n", "3_unit.txt": "d\n"}
    provider, _, run = _archived_run(files, jobs, attempt=2)
    assert provider.fetch_run_logs(run, run.jobs, WHOLE_LOG_BYTES) == {"4": "d\n"}


def test_the_archive_is_skipped_when_few_of_the_runs_jobs_are_wanted():
    """It holds every job's log: for 1 failed job of a large matrix, reading that job alone is faster."""
    jobs = [_gh_job(id=i, name=f"test {i}", conclusion="success", run_attempt=1) for i in range(8)]
    files = {f"{i}_test {i}.txt": "x\n" for i in range(8)}
    provider, api, run = _archived_run(files, jobs)
    assert provider.fetch_run_logs(run, run.jobs[:1], WHOLE_LOG_BYTES) == {}
    assert provider.fetch_run_logs(run, run.jobs[:2], WHOLE_LOG_BYTES) == {"0": "x\n", "1": "x\n"}
    assert len(api.sent("GET", "/log")) == 1


def test_a_run_this_provider_did_not_fetch_reads_no_archive():
    """Without `fetch_run` it cannot tell which attempt each job ran in, so it could read the wrong one."""
    jobs = [_gh_job(id=1, name="a", conclusion="failure"), _gh_job(id=2, name="b", conclusion="failure")]
    _, _, run = _archived_run({"0_a.txt": "a\n", "1_b.txt": "b\n"}, jobs)
    archive = httpx.Response(200, content=_archive({"0_a.txt": "a\n", "1_b.txt": "b\n"}))
    fresh, api = _github({("GET", f"{RUN}/logs"): REDIRECT, ("GET", "/log"): archive})
    assert fresh.fetch_run_logs(run, run.jobs, WHOLE_LOG_BYTES) == {}
    assert api.sent("GET", "/log") == []


@pytest.mark.parametrize("status", [404, 410, 500])
def test_a_missing_archive_reads_nothing(status):
    """Without the archive every log is read one by one, as before."""
    jobs = [_gh_job(id=1, name="build", conclusion="failure", run_attempt=1)]
    provider, _, run = _archived_run({"0_build.txt": "x\n"}, jobs, archive_status=status)
    assert provider.fetch_run_logs(run, run.jobs, WHOLE_LOG_BYTES) == {}


def test_an_archive_over_the_cap_or_not_a_zip_reads_nothing(monkeypatch):
    """A run too big to download whole, or a body that is not an archive, falls back to per-job logs."""
    jobs = [_gh_job(id=1, name="build", conclusion="failure", run_attempt=1)]
    provider, api, run = _archived_run({"0_build.txt": "x" * 4096}, jobs)
    monkeypatch.setattr("ci_doctor.providers.github.provider.RUN_LOGS_MAX_BYTES", 16)
    assert provider.fetch_run_logs(run, run.jobs, WHOLE_LOG_BYTES) == {}
    monkeypatch.setattr("ci_doctor.providers.github.provider.RUN_LOGS_MAX_BYTES", 2**20)
    api.routes[("GET", "/log")] = httpx.Response(200, content=b"<html>not a zip</html>")
    assert provider.fetch_run_logs(run, run.jobs, WHOLE_LOG_BYTES) == {}


def test_an_archived_log_too_big_to_hold_whole_is_left_to_its_tail_read():
    """A log over `max_log_bytes` inflated is left out, whatever size its entry declares."""
    jobs = [
        _gh_job(id=1, name="big", conclusion="failure", run_attempt=1),
        _gh_job(id=2, name="small", conclusion="failure", run_attempt=1),
    ]
    provider, _, run = _archived_run({"0_big.txt": "x" * 5000, "1_small.txt": "y\n"}, jobs)
    assert provider.fetch_run_logs(run, run.jobs, max_log_bytes=4096) == {"2": "y\n"}


def test_a_corrupt_archive_entry_reads_nothing():
    """Data that does not inflate falls back to per-job logs instead of failing the analysis."""
    jobs = [_gh_job(id=1, name="build", conclusion="failure", run_attempt=1)]
    provider, api, run = _archived_run({"0_build.txt": "x" * 4096}, jobs)
    body = bytearray(_archive({"0_build.txt": "x" * 4096}))
    start = body.index(b"0_build.txt") + len(b"0_build.txt")
    body[start : start + 20] = b"\xff" * 20  # garble the deflate stream after the local header
    api.routes[("GET", "/log")] = httpx.Response(200, content=bytes(body))
    assert provider.fetch_run_logs(run, run.jobs, WHOLE_LOG_BYTES) == {}
