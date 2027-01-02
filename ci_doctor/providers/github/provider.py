"""GitHub Actions adapter over GitHub's REST API.

Calls six endpoints (the run list, a run, its jobs, a job's log, the run's log archive,
PR comments) through
`api_client` and maps the JSON onto the domain model, the same one GitLab produces.
GitHub Enterprise works through `github.base_url`.
"""

import io
import logging
import os
import re
import zipfile
from collections import Counter
from collections.abc import Mapping, Sequence
from itertools import islice
from typing import Any
from urllib.parse import quote

import httpx

from ci_doctor.config.schemas import Config
from ci_doctor.core.models import (
    Job,
    MergeRequestRef,
    Run,
    RunEvent,
    RunFilter,
    RunnerInfo,
    RunStatus,
    RunSummary,
    StepResult,
)
from ci_doctor.core.ports import CIProvider, SCMProvider
from ci_doctor.errors import LogUnavailable
from ci_doctor.lib.files import ENCODING
from ci_doctor.lib.tls import tls_verify
from ci_doctor.providers.api_client import ApiClient, ApiError
from ci_doctor.providers.git_origin import origin_repo
from ci_doctor.providers.github.reasons import to_failure_reason
from ci_doctor.providers.tokens import read_token

log = logging.getLogger("ci_doctor.github")

#: Headers GitHub asks REST clients to send.
_HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}

#: A run's log archive is read only up to this size; past it (a run of hundreds of jobs) the
#: failed jobs' logs are read one by one instead.
RUN_LOGS_MAX_BYTES = 64 * 2**20
#: The archive is read only when the wanted jobs are at least 1 in this many of the run's.
ARCHIVE_MIN_SHARE = 4
#: A job's file in the run's log archive: `<n>_<job name>.txt`, at the top.
_ARCHIVE_JOB_FILE = re.compile(r"^\d+_(.+)\.txt$")
#: What is left out when a job name is matched to its archive file: GitHub drops or replaces
#: some characters (`/` among them) in the file name, so only letters and digits are compared.
_ARCHIVE_IGNORED = re.compile(r"[^0-9a-z]+")

#: Job conclusions -> the domain's normalised status, so core job-selection needs
#: no GitHub knowledge. A timeout and a startup failure are failures; a
#: cancellation stays its own status, because that is what it is on every CI.
_CONCLUSION_STATUS = {
    "failure": "failed",
    "timed_out": "failed",
    "startup_failure": "failed",
    "cancelled": "cancelled",
    "success": "success",
    "skipped": "skipped",
}


#: A filter's status -> GitHub's `status` query value. GitHub takes one value, so
#: `failed` asks for `failure`, which is how almost every failed run concludes; a run
#: whose own conclusion is `timed_out` is listed under no status filter.
_STATUS_QUERY = {
    RunStatus.FAILED: "failure",
    RunStatus.SUCCESS: "success",
    RunStatus.RUNNING: "in_progress",
    RunStatus.PENDING: "queued",
    RunStatus.CANCELLED: "cancelled",
    RunStatus.SKIPPED: "skipped",
}
#: A finished run's conclusion -> the neutral status.
_RUN_CONCLUSION = {
    "failure": RunStatus.FAILED,
    "timed_out": RunStatus.FAILED,
    "startup_failure": RunStatus.FAILED,
    "success": RunStatus.SUCCESS,
    "cancelled": RunStatus.CANCELLED,
    "skipped": RunStatus.SKIPPED,
    "neutral": RunStatus.SKIPPED,
    "action_required": RunStatus.PENDING,
}
#: An unfinished run's status -> the neutral status.
_RUN_STATE = {"in_progress": RunStatus.RUNNING}
#: The neutral event -> GitHub's `event` value, and back.
_EVENT_QUERY = {
    RunEvent.PUSH: "push",
    RunEvent.PULL_REQUEST: "pull_request",
    RunEvent.SCHEDULE: "schedule",
    RunEvent.MANUAL: "workflow_dispatch",
}
_EVENT = {**{v: k for k, v in _EVENT_QUERY.items()}, "pull_request_target": RunEvent.PULL_REQUEST}


class GitHubProvider(CIProvider, SCMProvider):
    """Read-only GitHub Actions adapter.

    Serves both roles: workflow runs and pull requests are the same API behind
    the same client, so one instance answers as CI system and as git host.
    """

    def __init__(
        self,
        config: Config,
        environ: Mapping[str, str] | None = None,
        *,
        repo: str | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        """Set up the API client. Nothing is sent until the first call.

        Args:
            config: The effective config; only `config.github` is read.
            environ: Where the token, CA variables and GITHUB_* vars come from. Defaults to os.environ.
            repo: The repository to read. Defaults to the CI variable, then the git origin.
            transport: Replaces the network, for tests.

        Raises:
            ValueError: If the CA bundle cannot be read.
        """
        self.cfg = config.github
        self.environ = os.environ if environ is None else environ
        token = read_token(self.cfg.token_file, self.cfg.token_env, self.environ)
        self.api = ApiClient(
            "GitHub",
            self.cfg.base_url,
            auth={"Authorization": f"Bearer {token}"} if token else {},
            headers=_HEADERS,
            verify=tls_verify(self.cfg.ca_bundle, self.cfg.verify_ssl, self.environ),
            timeout=self.cfg.timeout_seconds,
            limits=self.cfg.limits,
            transport=transport,
        )
        self.repo = repo
        self._repo_path: str | None = None
        # Which attempt of its run each job and run read here belongs to: a re-run lists the
        # jobs it did not re-run from earlier attempts, and the run's log archive is one attempt's.
        self._attempt: dict[str, int | None] = {}

    def _repo(self) -> str:
        """The repository's API path: the one given, else from GITHUB_REPOSITORY or the git origin.

        Returns:
            `/repos/<owner>/<name>`.

        Raises:
            ValueError: If neither names a repository.
        """
        if self._repo_path is None:
            name = self.repo or self.environ.get("GITHUB_REPOSITORY") or origin_repo("GITHUB_REPOSITORY")
            if not name:
                raise ValueError(
                    "can't tell which repository to use: there is no git remote named origin here, "
                    "and GITHUB_REPOSITORY isn't set."
                )
            self._repo_path = f"/repos/{quote(name, safe='/')}"
        return self._repo_path

    # --- CIProvider -------------------------------------------------------

    def fetch_run(self, run_ref: str) -> Run:
        """Fetch a workflow run and map its jobs.

        Args:
            run_ref: The workflow run id.

        Returns:
            The run. Job logs are not fetched here — that happens lazily, per
            selected job, so an unread job costs nothing.
        """
        path = f"{self._repo()}/actions/runs/{int(run_ref)}"
        run = self.api.get_json(path)
        raw_jobs = list(self.api.paginate(f"{path}/jobs", key="jobs"))
        jobs = [self._to_job(j) for j in raw_jobs]
        self._attempt[f"run:{run['id']}"] = run.get("run_attempt")
        self._attempt.update((str(j["id"]), j.get("run_attempt")) for j in raw_jobs)
        log.debug(f"run {run_ref}: {len(jobs)} jobs")
        return Run(
            id=str(run["id"]),
            ref=run.get("head_branch") or "",
            sha=run.get("head_sha") or "",
            web_url=run.get("html_url") or "",
            mr=self._pr_ref(run),
            jobs=jobs,
        )

    def fetch_job_log(self, job: Job) -> str | None:
        """Fetch one job's log.

        GitHub redirects to a short-lived blob URL, which the client follows
        without the token. An expired blob URL returns an error, not the log.

        Args:
            job: The job, with its GitHub id.

        Returns:
            The log, or None when there is none (empty, or the job never started).

        Raises:
            LogUnavailable: If the log exists but could not be read (§7), or has expired.
        """
        try:
            text = self.api.get_text(self._log_path(job))
        except ApiError as err:
            if err.status == 404:
                log.debug(f"job {job.id} has no log (HTTP 404)")
                return None
            if err.status == 410:  # the job did run
                raise LogUnavailable("This job's log has expired. Re-run the job to get a new one.") from None
            raise LogUnavailable(err.detail) from err
        log.debug(f"job {job.id} log: {len(text)} chars")
        return text or None

    def fetch_job_log_range(self, job: Job, start: int, end: int) -> tuple[bytes, int | None, bool] | None:
        """Fetch part of a job's log; GitHub's log storage honours byte ranges.

        Args:
            job: The job, with its GitHub id.
            start: First byte.
            end: Last byte.

        Returns:
            As for `CIProvider.fetch_job_log_range`; None when the read failed.
        """
        try:
            return self.api.get_range(self._log_path(job), start, end)
        except ApiError as err:
            log.debug(f"job {job.id}: ranged log read failed ({err.detail}); downloading it whole")
            return None

    def fetch_run_logs(self, run: Run, jobs: Sequence[Job], max_log_bytes: int) -> dict[str, str]:
        """Read jobs' logs from the run's log archive: one compressed download for them all.

        The archive (`gh run view --log` reads it too) holds each job's log byte for byte as
        the per-job endpoint serves it, but compressed about tenfold, so a 40 MB log takes
        seconds instead of a minute. Its files are named after the jobs, so a job is read from
        it only when its name is unique in the run and it ran in the archive's attempt.

        Args:
            run: The run, as `fetch_run` returned it.
            jobs: The jobs whose logs are wanted.
            max_log_bytes: Leave out a log bigger than this, inflated.

        Returns:
            Logs by job id; empty when the archive is missing, too big or unreadable.
        """
        key = f"run:{run.id}"
        if key not in self._attempt:
            return {}  # not fetched by this provider: which attempt each job ran in is unknown
        attempt = self._attempt[key]
        names = Counter(_archive_name(j.name) for j in run.jobs)
        wanted = {
            _archive_name(j.name): j.id
            for j in jobs
            if names[_archive_name(j.name)] == 1 and self._attempt.get(j.id) == attempt
        }
        # The archive holds every job's log: for a few failed jobs of a large matrix it is mostly
        # logs nobody asked for, slower than reading the wanted ones alone.
        # ponytail: a job-count share, not bytes; probe the logs' sizes if big passing logs make it slow.
        if not wanted or len(wanted) * ARCHIVE_MIN_SHARE < len(run.jobs):
            return {}
        path = f"{self._repo()}/actions/runs/{int(run.id)}"
        path += f"/attempts/{int(attempt)}/logs" if attempt else "/logs"
        try:
            body = self.api.get_bytes(path, RUN_LOGS_MAX_BYTES)
        except ApiError as err:
            log.debug(f"run {run.id}: no log archive ({err.detail}); reading job logs one by one")
            return {}
        if body is None:
            log.debug(
                f"run {run.id}: log archive over {RUN_LOGS_MAX_BYTES} bytes; reading job logs one by one"
            )
            return {}
        try:
            archive = zipfile.ZipFile(io.BytesIO(body))
            files: dict[str, list[zipfile.ZipInfo]] = {}
            for info in archive.infolist():
                if m := _ARCHIVE_JOB_FILE.match(info.filename):
                    files.setdefault(_archive_name(m.group(1)), []).append(info)
            logs = {}
            for name, job_id in wanted.items():
                found = files.get(name, [])
                if len(found) == 1 and (text := _read_entry(archive, found[0], max_log_bytes)):
                    logs[job_id] = text
        except Exception as err:  # noqa: BLE001 - any unreadable archive falls back to per-job reads
            log.debug(f"run {run.id}: unreadable log archive ({err}); reading job logs one by one")
            return {}
        log.debug(f"run {run.id}: {len(logs)} of {len(jobs)} job logs from the run's log archive")
        return logs

    def _log_path(self, job: Job) -> str:
        """The API path of a job's log."""
        return f"{self._repo()}/actions/jobs/{int(job.id)}/logs"

    def list_runs(self, run_filter: RunFilter) -> list[RunSummary]:
        """List the repository's workflow runs, newest first.

        Args:
            run_filter: What to keep.

        Returns:
            At most `run_filter.limit` runs. Pages stop once there are enough.
        """
        query: dict[str, str | int] = {"per_page": min(run_filter.limit, 100)}
        if run_filter.status is not None:
            query["status"] = _STATUS_QUERY[run_filter.status]
        if run_filter.event is not None:
            query["event"] = _EVENT_QUERY[run_filter.event]
        for key, value in (
            ("branch", run_filter.branch),
            ("head_sha", run_filter.sha),
            ("actor", run_filter.actor),
        ):
            if value:
                query[key] = value
        if created := _created(run_filter.since, run_filter.until):
            query["created"] = created
        runs = self.api.paginate(f"{self._repo()}/actions/runs", key="workflow_runs", **query)
        return [self._to_summary(r) for r in islice(runs, run_filter.limit)]

    @staticmethod
    def _to_summary(run: dict[str, Any]) -> RunSummary:
        """Map one workflow run onto a summary."""
        state, conclusion = run.get("status") or "", run.get("conclusion") or ""
        if state == "completed":
            status = _RUN_CONCLUSION.get(conclusion, RunStatus.UNKNOWN)
        else:
            status = _RUN_STATE.get(state, RunStatus.PENDING)
        event = run.get("event") or ""
        title = run.get("display_title") or run.get("name")
        return RunSummary(
            id=str(run["id"]),
            status=status,
            branch=run.get("head_branch") or "",
            sha=run.get("head_sha") or "",
            event=str(_EVENT.get(event, RunEvent.OTHER)),
            created_at=run.get("created_at") or "",
            web_url=run.get("html_url") or "",
            title=title.splitlines()[0] if title else None,
            actor=(run.get("actor") or {}).get("login"),
            raw_status=conclusion or state,
        )

    # --- SCMProvider ------------------------------------------------------

    def post_note(self, mr: MergeRequestRef, body: str, marker: str) -> None:
        """Post the report on a pull request, or update our earlier comment.

        Our comment is found by `marker`, so a rerun edits it instead of adding
        another. In the API, a PR's comments are its issue's comments.

        Args:
            mr: The pull request.
            body: The rendered Markdown report.
            marker: Hidden comment identifying our note, appended to the body.
        """
        comments = f"{self._repo()}/issues/{int(mr.iid)}/comments"
        full = f"{body}\n\n{marker}"
        for comment in self.api.paginate(comments):
            if marker in (comment.get("body") or ""):
                self.api.send_json("PATCH", f"{self._repo()}/issues/comments/{comment['id']}", {"body": full})
                return
        self.api.send_json("POST", comments, {"body": full})

    # --- mapping ----------------------------------------------------------

    def _pr_ref(self, run: dict[str, Any]) -> MergeRequestRef | None:
        """Resolve the pull request for a run.

        Args:
            run: The workflow run, as the API returned it.

        Returns:
            The PR, or None. `GITHUB_REF` is the fallback for fork PRs, where the
            run's `pull_requests` list is empty.
        """
        for pr in run.get("pull_requests") or []:
            return MergeRequestRef(iid=str(pr["number"]))
        m = re.match(r"refs/pull/(\d+)/", self.environ.get("GITHUB_REF", ""))
        return MergeRequestRef(iid=m.group(1)) if m else None

    def _to_job(self, j: dict[str, Any]) -> Job:
        """Map a workflow job onto the domain model.

        Args:
            j: A job, as the API returned it.

        Returns:
            The job, its conclusion mapped to the domain's status.
        """
        conclusion = j.get("conclusion")
        startup = j.get("status") == "startup_failure" or conclusion == "startup_failure"
        status = _CONCLUSION_STATUS.get(conclusion or "", j.get("status") or "")
        runner_name = j.get("runner_name")
        runner = (
            RunnerInfo(id=_str_or_none(j.get("runner_id")), description=runner_name) if runner_name else None
        )
        return Job(
            id=str(j["id"]),
            name=j.get("name") or "",
            status=status,
            stage=None,
            failure_reason=to_failure_reason(conclusion, startup_failure=startup),
            raw_failure_reason=conclusion or "",
            allow_failure=False,
            started_at=j.get("started_at"),
            finished_at=j.get("completed_at"),
            runner=runner,
            needs=[],
            web_url=j.get("html_url") or "",
            log=None,  # fetched lazily via fetch_job_log
            sections=[],
            steps=_steps(j),
        )


#: Steps the jobs API lists that print no `##[group]Run ...` of their own: the runner's set-up and
#: tear-down, service containers, a container action's image build (`Build owner/repo@ref`), and
#: actions' pre/post hooks.
# ponytail: a user step named `Post …` is dropped too, the counts differ and the API verdicts go
# unused (the log alone decides); match API names to log headers if that turns up in practice.
_NOT_LOGGED_AS_STEP = re.compile(
    r"^(Set up job|Complete job|Initialize containers|Stop containers|Build [^\s@]+@\S+|(Pre|Post) .+)$"
)


def _steps(j: dict[str, Any]) -> list[StepResult]:
    """The job's own steps that ran, in order, with the API's verdict on each.

    Args:
        j: A job, as the API returned it.

    Returns:
        The executed steps, minus the ones the log does not show as steps; matched
        against the log's steps by order (see `apply_step_results`).
    """
    return [
        StepResult(
            name=s.get("name") or "",
            failed=s.get("conclusion") == "failure",
            passed=s.get("conclusion") == "success",
        )
        for s in j.get("steps") or []
        if s.get("conclusion") not in (None, "skipped") and not _NOT_LOGGED_AS_STEP.match(s.get("name") or "")
    ]


def _archive_name(job_name: str) -> str:
    """A job's name or archive file name reduced to what both spell the same: letters and digits."""
    return _ARCHIVE_IGNORED.sub("", job_name.lower())


def _read_entry(archive: zipfile.ZipFile, info: zipfile.ZipInfo, max_bytes: int) -> str:
    """One archived log, inflated; "" when it is over `max_bytes` (its declared size is not trusted)."""
    if info.file_size > max_bytes:
        return ""
    with archive.open(info) as f:
        raw = f.read(max_bytes + 1)
    if len(raw) > max_bytes:
        return ""
    return raw.decode(ENCODING, "replace")


def _str_or_none(value: object) -> str | None:
    """Stringify an optional id without turning None into "None"."""
    return None if value is None else str(value)


def _created(since: str | None, until: str | None) -> str | None:
    """GitHub's `created` range: `a..b`, `>=a` or `<=b`; None when neither end is set."""
    if since and until:
        return f"{since}..{until}"
    if since:
        return f">={since}"
    return f"<={until}" if until else None
