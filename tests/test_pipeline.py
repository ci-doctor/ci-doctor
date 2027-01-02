"""Pipeline orchestration: chronological ordering of the analyzed jobs."""

from ci_doctor.config.loader import load_config
from ci_doctor.core.models import FailureReason, Job, Run
from ci_doctor.core.ports import LLMClient
from ci_doctor.errors import LogUnavailable
from ci_doctor.service.analyze import _ordered, analyze_run, diagnose_run, run_from_file
from tests import support


def _job(name, started_at):
    """A minimal failed job with a start time (or None)."""
    return Job(id=name, name=name, status="failed", started_at=started_at)


def test_ordered_is_chronological_not_api_order():
    """Jobs sort by start time, so a report recaps build before deploy.

    The provider hands them back newest-first; the reader watched them run
    oldest-first.
    """
    deploy = _job("deploy", "2024-01-01T00:10:00Z")
    build = _job("build", "2024-01-01T00:01:00Z")
    assert [j.name for j in _ordered([deploy, build])] == ["build", "deploy"]


def test_ordered_puts_never_started_jobs_first():
    """A job with no runner never got a timestamp — it is earliest in the lifecycle."""
    ran = _job("build", "2024-01-01T00:05:00Z")
    stuck = _job("stuck", None)
    assert [j.name for j in _ordered([ran, stuck])] == ["stuck", "build"]


def test_ordered_is_stable_on_ties():
    """Same-instant jobs keep their incoming order rather than shuffling."""
    a = _job("a", "2024-01-01T00:00:00Z")
    b = _job("b", "2024-01-01T00:00:00Z")
    assert [j.name for j in _ordered([a, b])] == ["a", "b"]
    assert [j.name for j in _ordered([b, a])] == ["b", "a"]


class _FakeProvider(support.ProviderDefaults):
    """A CIProvider that serves one fixture log for every job, counting fetches."""

    def __init__(self, jobs, log):
        self.jobs = jobs
        self.log = log
        self.fetched = []

    def fetch_run(self, run_ref):
        """Return the canned run."""
        return Run(id=run_ref, jobs=self.jobs)

    def fetch_job_log(self, job):
        """Hand back the same log for any job, recording the order of fetches."""
        self.fetched.append(job.name)
        return self.log


def _wire_provider(monkeypatch, names):
    """Point analyze_run at a fake provider serving `names` as failed jobs."""
    log = support.script_log("github", support.FAIL)
    jobs = [
        Job(id=n, name=n, status="failed", started_at=f"2024-01-01T00:0{i}:00Z") for i, n in enumerate(names)
    ]
    provider = _FakeProvider(jobs, log)
    monkeypatch.setattr("ci_doctor.service.analyze.make_ci_provider", lambda cfg, repo=None: provider)
    return provider


def test_analyze_run_preserves_job_order_when_parallel(monkeypatch):
    """Concurrency must not reorder the report — the reader expects pipeline order."""
    names = [f"job{i}" for i in range(8)]
    _wire_provider(monkeypatch, names)
    cfg = load_config(environ={}, overrides={"analysis": {"max_parallel_jobs": 4}})
    _run, _provider, results = analyze_run("42", cfg, [])
    assert [r.job.name for r in results] == names


def test_analyze_run_analyzes_every_job_when_sequential(monkeypatch):
    """max_parallel_jobs: 1 is a real opt-out, and still covers every job."""
    names = [f"job{i}" for i in range(3)]
    _wire_provider(monkeypatch, names)
    cfg = load_config(environ={}, overrides={"analysis": {"max_parallel_jobs": 1}})
    _run, _provider, results = analyze_run("42", cfg, [])
    assert [r.job.name for r in results] == names


def test_analyze_run_builds_one_llm_client_for_the_whole_run(monkeypatch):
    """One client per run, not one per job — a pool per job was the old cost — closed at the end."""
    built = []
    closed = []

    class _Client(LLMClient):
        def complete_structured(self, prompt, output_type):
            """Answer with something the schema rejects, so the run degrades cleanly."""
            return output_type.model_validate({})

        def close(self):
            """Record the release."""
            closed.append(self)

    def counting_make_client(cfg, environ=None):
        """Stand in for the real factory, counting constructions."""
        built.append(cfg)
        return _Client()

    monkeypatch.setattr("ci_doctor.llm.backends.make_client", counting_make_client)
    _wire_provider(monkeypatch, ["a", "b", "c", "d"])
    cfg = load_config(
        environ={},
        overrides={"llm": {"enabled": True, "model": "m", "api_base": "http://stub"}},
    )
    _run, _provider, results = analyze_run("42", cfg, [])
    assert len(results) == 4
    assert len(built) == 1
    assert len(closed) == 1


def test_a_log_with_a_non_utf8_byte_still_loads(tmp_path):
    """One Latin-1 byte from a tool must not cost the whole analysis.

    It is shown as U+FFFD instead, which also means no lone surrogate can ever
    reach RE2, which matches UTF-8 bytes.
    """
    path = tmp_path / "job.log"
    path.write_bytes(b"$ make\ncaf\xe9 au lait\nERROR: Job failed: exit code 1\n")
    log = run_from_file(path).jobs[0].log
    assert "caf� au lait" in log


def test_a_log_that_could_not_be_read_is_reported_as_such_not_as_a_missing_runner(monkeypatch):
    """A refused log fetch used to read as "never got a runner", with high confidence and no excerpt."""

    class Refused(support.ProviderDefaults):
        def fetch_run(self, run_ref):
            job = Job(id="1", name="build", status="failed", failure_reason=FailureReason.SCRIPT_FAILURE)
            return Run(id=run_ref, jobs=[job])

        def fetch_job_log(self, job):
            raise LogUnavailable("HTTP 403: Must have admin rights to Repository.")

    monkeypatch.setattr("ci_doctor.service.analyze.make_ci_provider", lambda cfg, repo=None: Refused())
    _run, _provider, [result] = analyze_run("42", load_config(environ={}), [])

    assert result.job.log_error == "HTTP 403: Must have admin rights to Repository."
    assert (result.attribution.phase, result.attribution.confidence) == ("script", "low")
    assert result.attribution.rule_id != "empty_log_no_runner"
    assert any("reason alone. HTTP 403" in f for f in result.report.contributing_factors)


def test_each_brief_says_how_the_rest_of_the_run_went(monkeypatch):
    """Passing on the other matrix entries points at what differs, which no single log shows."""
    jobs = [
        Job(id="1", name="test (ubuntu-latest)", status="success"),
        Job(id="2", name="test (windows-latest)", status="failed"),
    ]
    provider = _FakeProvider(jobs, support.script_log("github", support.FAIL))
    monkeypatch.setattr("ci_doctor.service.analyze.make_ci_provider", lambda cfg, repo=None: provider)
    [diagnosis] = diagnose_run("42", load_config(environ={}), [])
    assert diagnosis.brief.run_jobs == ["test (ubuntu-latest): success"]  # not the job itself


def test_a_provider_without_ranged_reads_has_its_logs_downloaded_whole():
    """Reading a log from its end is optional on the port: without it, nothing changes."""
    from ci_doctor.providers.gitlab.segmenter import GitLabSegmenter
    from ci_doctor.service.logs import read_job_log

    provider = _FakeProvider([], "x" * (64 * 2**20))
    assert read_job_log(provider, Job(id="1", name="a", status="failed"), GitLabSegmenter()) == provider.log
    assert provider.fetched == ["a"]


def test_logs_the_ci_system_serves_together_are_not_downloaded_again(monkeypatch):
    """One bulk download covers the jobs it read; only the rest are fetched one by one."""
    names = ["job0", "job1", "job2"]
    provider = _wire_provider(monkeypatch, names)
    provider.fetch_run_logs = lambda run, jobs, max_log_bytes: {
        "job0": provider.log,
        "job2": provider.log,
    }
    _run, _provider, results = analyze_run("42", load_config(environ={}), [])
    assert provider.fetched == ["job1"]
    assert [r.job.name for r in results] == names and all(r.job.log == provider.log for r in results)


def test_jobs_that_failed_come_before_the_ones_cancelled_with_them(monkeypatch):
    """Fail-fast cancels a failure's siblings: the failure is briefed first and wins the job cap."""
    jobs = [
        Job(id="1", name="test (linux)", status="cancelled", started_at="2024-01-01T00:00:00Z"),
        Job(id="2", name="test (mac)", status="failed", started_at="2024-01-01T00:01:00Z"),
        Job(id="3", name="test (win)", status="cancelled", started_at="2024-01-01T00:02:00Z"),
        Job(id="4", name="lint", status="failed", started_at="2024-01-01T00:03:00Z"),
    ]
    provider = _FakeProvider(jobs, support.script_log("github", support.FAIL))
    monkeypatch.setattr("ci_doctor.service.analyze.make_ci_provider", lambda cfg, repo=None: provider)
    cfg = load_config(environ={}, overrides={"analysis": {"max_jobs_analyzed": 3}})
    assert [d.job.name for d in diagnose_run("42", cfg, [])] == ["test (mac)", "lint", "test (linux)"]


def test_the_brief_names_the_step_the_job_failed_in(monkeypatch):
    """From the CI system's step results when it has them, else from the step the log blames."""
    from ci_doctor.core.models import StepResult

    log = support.script_log("github", support.FAIL)
    job = Job(id="1", name="test", status="failed", started_at="2024-01-01T00:00:00Z")
    provider = _FakeProvider([job], log)
    monkeypatch.setattr("ci_doctor.service.analyze.make_ci_provider", lambda cfg, repo=None: provider)
    [from_log] = diagnose_run("42", load_config(environ={}), [])
    assert from_log.brief.failed_step and from_log.brief.failed_step.startswith("Run ")

    job.steps = [StepResult("Checkout", False), StepResult("Unit tests", True)]
    [from_api] = diagnose_run("42", load_config(environ={}), [])
    assert from_api.brief.failed_step == "Unit tests"
