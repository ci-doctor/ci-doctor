"""Abstract ports. Core imports only these; adapters implement them.

Kept import-light on purpose: annotations are strings (PEP 563) and concrete
types are only pulled in under TYPE_CHECKING so importing a port never drags a
provider or the LLM stack into core.
"""

from abc import ABC, abstractmethod
from collections.abc import Sequence
from typing import TYPE_CHECKING, TypeVar

if TYPE_CHECKING:
    from pydantic import BaseModel

    from ci_doctor.core.models import Job, MergeRequestRef, Run, RunFilter, RunSummary, Section
    from ci_doctor.llm.schema import Report

_T = TypeVar("_T", bound="BaseModel")


class CIProvider(ABC):
    """Read-only access to one CI system — who ran the pipeline.

    Separate from :class:`SCMProvider` because the two are chosen independently:
    Jenkins builds GitLab repos, Woodpecker builds Forgejo ones. A vendor that is
    both (GitLab, GitHub) implements both ports over one client.

    Invariant #10: every method here is a *read*. Nothing may retry, cancel or
    restart a job.
    """

    @abstractmethod
    def fetch_run(self, run_ref: str) -> "Run":
        """Fetch a run and its jobs.

        Args:
            run_ref: The CI system's run/pipeline id.

        Returns:
            The run, with every job attached but logs not yet fetched.
        """

    def run_of_job(self, job_id: str) -> str:
        """Find the run a job is in, where a job's web page doesn't name it.

        Optional: needed only by a CI system with such pages.

        Args:
            job_id: The CI system's job id.

        Returns:
            The run's id.
        """
        raise ValueError("this CI system can't find a run by its job")

    @abstractmethod
    def fetch_job_log(self, job: "Job") -> str | None:
        """Fetch one job's raw trace.

        Args:
            job: The job to fetch, already carrying its CI-side id.

        Returns:
            The raw log, or None when the job genuinely produced none (or it has
            expired). None is valid data, not an error — it identifies the "never
            got a runner" case.

        Raises:
            LogUnavailable: When the log could not be read (access denied, the
                service down, a timeout): not the same as there being none.
        """

    def fetch_job_log_range(self, job: "Job", start: int, end: int) -> tuple[bytes, int | None, bool] | None:
        """Fetch bytes `start`..`end` (inclusive) of one job's log, to read a large log from its end.

        Optional. A CI system that cannot serve part of a log keeps this default, and
        its logs are always downloaded whole with :meth:`fetch_job_log`.

        Args:
            job: The job whose log to read.
            start: First byte.
            end: Last byte.

        Returns:
            The bytes, the log's full size (None when the server did not say), and
            whether the reply is the range (a server that ignores ranges sends the
            whole log). None when ranges are unsupported or this read failed; the
            caller then downloads the log whole, which reports a real error properly.
        """
        return None

    def fetch_run_logs(self, run: "Run", jobs: Sequence["Job"], max_log_bytes: int) -> dict[str, str]:
        """Fetch several of a run's job logs in one download, where the CI system serves them together.

        Optional. Worth it where the bulk download is much faster than one per job
        (GitHub's run log archive is compressed; its per-job logs are not). A job left
        out of the result is read alone with :meth:`fetch_job_log`, so leaving out a
        job that cannot be told apart from another, a log too big to hold whole, or
        everything when the download fails, is always safe.

        Args:
            run: The run, as :meth:`fetch_run` returned it.
            jobs: The jobs whose logs are wanted.
            max_log_bytes: Leave out a log bigger than this (it is read by its tail
                instead).

        Returns:
            Whole logs by job id, for the jobs read; the default reads none.
        """
        return {}

    @abstractmethod
    def list_runs(self, run_filter: "RunFilter") -> list["RunSummary"]:
        """List this project's runs, newest first.

        Args:
            run_filter: What to keep. The adapter turns it into its own query, so
                its vendor words never reach the caller.

        Returns:
            At most `run_filter.limit` summaries; empty when none match.
        """


class SCMProvider(ABC):
    """Access to one git host — where the code lives and the note goes.

    Invariant #10 holds here too: the only write in the whole tool is
    :meth:`post_note`, and it writes to a discussion thread. Nothing may push,
    merge, or change a repository.
    """

    @abstractmethod
    def post_note(self, mr: "MergeRequestRef", body: str, marker: str) -> None:
        """Post or update the report as an MR/PR note.

        Implementations must be idempotent: find the existing note by `marker`
        and edit it rather than adding a second comment on every run.

        Args:
            mr: The merge/pull request to comment on.
            body: Rendered Markdown report.
            marker: Hidden HTML comment identifying this tool's note.
        """


class LogSegmenter(ABC):
    """Parse a provider's raw trace into the neutral :class:`Section` tree.

    Every segmenter, whatever the CI system, marks two things core relies on to blame
    the right step: `Section.step` on each top-level section that is one of the job's
    own steps (not set-up, tear-down, after-failure hooks or a tool's sub-group), and
    `Section.failed` on a step the log itself shows failed. Core blames the first
    failed step; when the log shows none, `Job.steps` (the CI system's API verdicts,
    when the provider has them) can still mark it, see `apply_step_results`.
    """

    @abstractmethod
    def segment(self, raw_log: str) -> list["Section"]:
        """Split a raw log into sections.

        Args:
            raw_log: The provider's trace, ANSI codes included.

        Returns:
            Top-level sections in log order. Output outside any marker is wrapped
            in synthetic "__preamble__"/"__trailer__" sections so no line is lost.
        """

    def opening(self, step: str) -> str:
        """The text that opens a step called `step` in this CI system's log.

        A log read from its end starts inside some step. When the CI system's step
        results name that step, this text is put in front, so the cut step still
        reads as that step and not as preamble.

        Args:
            step: The step's name as the CI system's API gives it.

        Returns:
            The opening line(s), newline-terminated; "" when the format has none, and
            the cut step then stays preamble.
        """
        return ""


class LLMClient(ABC):
    """A backend that answers with a validated instance of the schema the caller names.

    Prompt-and-parse: correctness is enforced by validation, not by the
    endpoint, since none of the endpoints we target enforce a schema
    server-side (`llm/backends.py::PydanticAILLMClient` realizes this via
    Pydantic AI's `PromptedOutput`).
    """

    @abstractmethod
    def complete_structured(self, prompt: str, output_type: type[_T]) -> _T:
        """Run one completion and validate the response against `output_type`.

        Args:
            prompt: The fully rendered prompt.
            output_type: The pydantic model the reply must match.

        Returns:
            The validated reply. The schema-repair retry is the backend's own.

        Raises:
            Exception: Any backend failure, including a reply still invalid after the
                repair retry. Callers degrade to the deterministic report rather than
                failing the run.
        """

    def close(self) -> None:  # noqa: B027 - a deliberate no-op default, not a forgotten abstract
        """Release what the client holds (connections, threads). The client is done after this.

        Safe to call more than once, and on a client that never made a call.
        """


class Renderer(ABC):
    """Turn a validated report into one output format."""

    @abstractmethod
    def render(self, report: "Report") -> str:
        """Render a report.

        Args:
            report: The validated, already-redacted report.

        Returns:
            The rendered text.
        """
