"""What someone is told when a run, its logs or its note can't be read or posted."""

import json
import logging
import re

import httpx
import pytest

from ci_doctor.cli.analyze import AnalyzeCommand
from ci_doctor.config.loader import load_config
from ci_doctor.core.models import MergeRequestRef, Run
from ci_doctor.core.redact import redact_text
from ci_doctor.errors import CiUnavailable
from ci_doctor.providers.github.provider import GitHubProvider
from ci_doctor.providers.gitlab.provider import GitLabProvider
from ci_doctor.providers.tokens import read_token
from ci_doctor.service.analyze import JobResult, analyze_run
from ci_doctor.service.deliver import post_note
from ci_doctor.service.setup import validate
from tests import support
from tests.support import FakeApi, invoke, json_reply

RUN = "/repos/acme/app/actions/runs/12"
JOBS = [
    {"id": 1, "name": "build", "status": "completed", "conclusion": "failure"},
    {"id": 2, "name": "lint", "status": "completed", "conclusion": "success"},
]
FORBIDDEN = json_reply({"message": "Must have admin rights to Repository."}, 403)


@pytest.fixture(autouse=True)
def project(tmp_path, monkeypatch, fx_registry):
    """A checkout of acme/app with no token, as the cwd."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".git").mkdir()
    (tmp_path / ".ci-doctor.yml").write_text(
        f"ci: github\nmatchers:\n  registries:\n    fx: {fx_registry}\n  include: [fx/all]\n"
    )
    monkeypatch.delenv("CI_DOCTOR_GITHUB_TOKEN", raising=False)
    support.in_repository(monkeypatch)
    return tmp_path


def _serve(monkeypatch, log=None, **routes):
    """GitHub, serving run 12: `build` failed with this log, `lint` passed."""
    api = FakeApi(
        {
            ("GET", RUN): routes.get("run", json_reply({"id": 12})),
            ("GET", f"{RUN}/jobs"): routes.get("jobs", json_reply({"jobs": JOBS})),
            ("GET", "/repos/acme/app/actions/jobs/1/logs"): log or httpx.Response(200, text="boom\n"),
        }
    )
    monkeypatch.setattr(
        "ci_doctor.service.analyze.make_ci_provider",
        lambda cfg, repo=None: GitHubProvider(cfg, repo=repo, transport=api.transport),
    )


def _refused(run_id="12", job_id=None):
    """Why the run can't be analyzed, as an agent reads it."""
    with pytest.raises(CiUnavailable) as err:
        analyze_run(run_id, load_config(), [], job_id)
    said = str(err.value)
    assert redact_text(said) == said  # a fix that redaction blanks is no fix
    return said


@pytest.mark.parametrize(
    ("run_id", "said"), [("abc", "'abc' isn't a run id"), ("#12", "'#12' isn't"), ("", "is empty")]
)
def test_what_is_no_run_id_is_named(monkeypatch, run_id, said):
    """A typo, or a CI variable that isn't set, is not an internal error."""
    monkeypatch.setattr("ci_doctor.service.target.origin", lambda: (None, None))  # said first, anywhere
    result = invoke("analyze", run_id)
    assert result.exit_code == 0 and said in result.stderr and "internal error" not in result.stderr


@pytest.mark.parametrize(
    ("job_id", "said"), [("9", "run 12 has no job 9"), ("2", "job 2 (lint) of run 12 didn't fail")]
)
def test_a_job_that_did_not_fail_never_reads_as_a_run_that_passed(monkeypatch, job_id, said):
    """An empty answer would say the run had no failed job."""
    _serve(monkeypatch)
    told = _refused(job_id=job_id)
    assert said in told and "Failed jobs in this run: 1 (build)" in told


@pytest.mark.parametrize(
    ("token", "reply", "said"),
    [
        ("", json_reply({"message": "Not Found"}, 404), "Set CI_DOCTOR_GITHUB_TOKEN to one that can read"),
        ("", json_reply({"message": "Not Found"}, 404), "asked api.github.com for acme/app"),
        ("t", json_reply({"message": "Bad credentials"}, 401), "CI_DOCTOR_GITHUB_TOKEN was refused"),
        ("t", json_reply({}, 429, retry_after="3000"), "is limiting requests. Try again in 50 minutes."),
        ("", json_reply({}, 429, retry_after="90"), "in 2 minutes, or set CI_DOCTOR_GITHUB_TOKEN"),
        ("t", json_reply({"message": "Nope"}, 422), "GitHub refused the request (HTTP 422: Nope)."),
    ],
)
def test_a_refused_run_says_what_to_do(monkeypatch, token, reply, said):
    """In words that survive redaction."""
    monkeypatch.setenv("CI_DOCTOR_GITHUB_TOKEN", token)
    _serve(monkeypatch, run=reply)
    assert said in _refused()


@pytest.mark.parametrize("body", [{"status": "up"}, [1]])
def test_json_from_another_server_is_not_a_crash(monkeypatch, body):
    """A wrong `base_url` can answer 200."""
    _serve(monkeypatch, jobs=json_reply(body))
    assert "api.github.com doesn't answer like GitHub's API" in _refused()


def test_the_token_s_file_is_blamed_when_it_has_the_token(monkeypatch, project):
    """It wins over the variable, so changing that wouldn't help."""
    (project / "tok").write_text("t")
    monkeypatch.setenv("CI_DOCTOR_GITHUB__TOKEN_FILE", "tok")
    monkeypatch.setenv("CI_DOCTOR_GITHUB_TOKEN", "other")
    _serve(monkeypatch, run=json_reply({}, 401))
    assert "the token in tok was refused" in _refused()


def test_a_token_file_without_a_token_falls_back_and_says_so(project, caplog):
    """Empty or missing, the variable is read instead."""
    (project / "empty").write_text("\n")
    for name in ("empty", "gone"):
        assert read_token(name, "TOK", {"TOK": "t"}) == "t"
        assert f"The token file {name} is missing or empty. Reading TOK instead." in caplog.text


def test_settings_the_provider_cannot_use_are_named(monkeypatch, project):
    """None of them is an internal error, and a proxy's password is not shown."""
    _serve(monkeypatch)
    (project / "binary").write_bytes(b"\xff\xfe")
    with monkeypatch.context() as m:
        m.setenv("CI_DOCTOR_GITHUB__TOKEN_FILE", "binary")
        for command in (["analyze", "12"], ["config", "--validate"]):
            told = invoke(*command).stderr
            assert "the token file binary can't be read: it isn't text" in told and "internal" not in told
    with monkeypatch.context() as m:
        m.setenv("CI_DOCTOR_GITHUB__CA_BUNDLE", "gone.pem")
        assert "gone.pem cannot be read: no such file or directory. Check ca_bundle" in _refused()
    monkeypatch.delenv("https_proxy", raising=False)  # it wins over the upper-case one
    monkeypatch.setenv("HTTPS_PROXY", "foo://me:s3cret@proxy.test")
    with pytest.raises(ValueError, match="HTTPS_PROXY") as err:
        GitHubProvider(load_config(), {})
    assert "s3cret" not in str(err.value)


def test_the_gitlab_address_is_logged_without_its_password(caplog):
    """`base_url` can hold one, and this line is shown by default."""
    cfg = load_config(environ={"CI_DOCTOR_GITLAB__BASE_URL": "https://me:s3cret@git.test"})
    api = FakeApi({("GET", "/api/v4/version"): json_reply({"version": "17"})})
    with caplog.at_level(logging.INFO, logger="ci_doctor.gitlab"):
        GitLabProvider(cfg, {}, transport=api.transport)
    assert "at git.test" in caplog.text and "s3cret" not in caplog.text


@pytest.mark.parametrize(
    ("token", "log", "said"),
    [
        ("", FORBIDDEN, "Set CI_DOCTOR_GITHUB_TOKEN to one that can read CI runs."),
        ("t", FORBIDDEN, "the token in CI_DOCTOR_GITHUB_TOKEN isn't allowed to read job logs"),
        ("t", httpx.Response(410), "has expired. Re-run the job"),
        ("t", httpx.Response(403, text="<Error/>"), "HTTP 403"),  # the log's storage host, not the API
    ],
)
def test_an_unreadable_log_says_what_to_do_and_blames_no_runner(monkeypatch, token, log, said):
    """A public repo's run can be read without a token, but not its logs."""
    monkeypatch.setenv("CI_DOCTOR_GITHUB_TOKEN", token)
    _serve(monkeypatch, log=log)
    _, _, [result] = analyze_run("12", load_config(), [])
    assert said in result.job.log_error and "base_url" not in result.job.log_error
    assert redact_text(result.job.log_error) == result.job.log_error
    assert (result.attribution.phase, result.attribution.confidence) == ("script", "low")


def test_failed_jobs_over_the_cap_are_named(monkeypatch, caplog):
    """A silent cut would read as all of them."""
    _serve(monkeypatch, jobs=json_reply({"jobs": [{**JOBS[0], "id": n, "name": f"j{n}"} for n in (1, 3)]}))
    analyze_run("12", load_config(overrides={"analysis": {"max_jobs_analyzed": 1}}), [])
    assert "Analyzing 1 of 2 failed jobs. Left out: 3 (j3)" in caplog.text


@pytest.mark.parametrize(
    ("token", "scm", "reply", "said"),
    [
        ("t", "github", FORBIDDEN, "can't comment there (HTTP 403"),
        ("t", "github", FORBIDDEN, "`pull-requests: write`"),
        ("", "github", FORBIDDEN, "Set CI_DOCTOR_GITHUB_TOKEN to one with"),
        ("t", "github", httpx.Response(502), "GitHub has a problem right now"),
        ("t", "none", FORBIDDEN, "`scm: none` can't take one"),
    ],
)
def test_a_note_that_is_not_posted_says_why(monkeypatch, token, scm, reply, said):
    """Delivery never fails the run, so this line is all anyone sees."""
    monkeypatch.setenv("CI_DOCTOR_GITHUB_TOKEN", token)
    cfg = load_config(overrides={"scm": scm, "output": {"mr_note": True}})
    api = FakeApi({("GET", "/repos/acme/app/issues/7/comments"): reply})
    _serve(monkeypatch)
    _, _, results = analyze_run("12", cfg, [])
    results = [
        JobResult(r.job, r.attribution, r.report.model_copy(update={"confidence": "high"}), r.bundle)
        for r in results
    ]
    provider = GitHubProvider(cfg, transport=api.transport)
    note = post_note(provider, Run(id="12", mr=MergeRequestRef(iid="7")), results, cfg)
    assert note.startswith("No note posted: ") and said in note
    assert post_note(provider, Run(id="12"), results, cfg) is None  # a push run has nowhere to post


def test_a_git_host_that_cannot_be_set_up_only_costs_the_note(monkeypatch, project):
    """The report is already written."""
    _serve(monkeypatch)
    cfg = load_config(
        overrides={"scm": "gitlab", "gitlab": {"ca_bundle": "gone.pem"}, "output": {"mr_note": True}}
    )
    run, provider, results = analyze_run("12", cfg, [])
    run.mr = MergeRequestRef(iid="7")
    results = [JobResult(*results[0][:2], results[0].report.model_copy(update={"confidence": "high"}), None)]
    assert "gone.pem cannot be read" in post_note(provider, run, results, cfg)


def test_ctrl_c_is_not_an_internal_error(monkeypatch):
    """It had no reason to print after the colon either."""

    def stop(*_args, **_kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(AnalyzeCommand, "_analyze", stop)
    result = invoke("analyze", "12")
    assert result.exit_code == 0 and "Stopped." in result.stderr and "internal error" not in result.stderr


def test_json_output_stays_json_when_no_job_failed(monkeypatch):
    """`| jq` must not choke on a run that passed."""
    _serve(monkeypatch, jobs=json_reply({"jobs": [JOBS[1]]}))
    result = invoke("analyze", "12", "--format", "json")
    assert json.loads(result.stdout) == [] and "no failed jobs" in result.stderr


def test_a_report_file_that_cannot_be_written_is_named(monkeypatch):
    """The report is on stdout already."""
    monkeypatch.setenv("CI_DOCTOR_OUTPUT__MARKDOWN_PATH", "gone/report.md")
    _serve(monkeypatch)
    result = invoke("analyze", "12")
    assert result.exit_code == 0 and "internal error" not in result.stderr
    assert re.search(r"could not write gone.report\.md: no such file", result.stderr)


@pytest.mark.parametrize(
    ("content", "said"), [(b"", "is empty"), ("$ make\nerror".encode("utf-16"), "isn't UTF-8 text")]
)
def test_a_saved_log_that_cannot_support_a_report_is_said(project, content, said):
    """The report still comes, but not as if the log had been fine."""
    (project / "job.log").write_bytes(content)
    assert said in invoke("analyze", "job.log").stderr


def test_a_path_that_is_no_readable_log_exits_one(monkeypatch, project):
    """Before analysis, like a missing one."""
    (project / "job.log").touch()
    (project / "logs").mkdir()
    folder = invoke("analyze", "./logs")
    monkeypatch.setattr("ci_doctor.cli.analyze.os.access", lambda *_args: False)
    locked = invoke("analyze", "job.log")
    assert (folder.exit_code, locked.exit_code) == (1, 1)
    assert "is a folder" in folder.stderr and "permission denied" in locked.stderr


def test_the_setup_check_says_when_nothing_names_a_repository(monkeypatch):
    """Otherwise "config ok" is followed by every run failing."""
    assert "no repository here" not in validate([])
    support.in_repository(monkeypatch, None)
    assert "no repository here" in validate([])
