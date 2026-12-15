"""Read a job's log: whole, or only its end when the end is enough to diagnose the job.

CI systems serve logs slowly (GitHub at 0.3-2 MB/s), and a failure sits near the end of
the log: a job stops at its first failed step. So a large log is read from its end, a
few MB at a time, until the end provably holds the step the job failed in. Which step
that is comes from the CI system's step results (`Job.steps`) when it has them, else
from the log itself (`Section.failed`). Anything short of proof downloads the log whole,
as for a small log or a CI system that cannot serve part of one.
"""

import logging

from ci_doctor.core.models import LOG_TAIL_MARK, Job
from ci_doctor.core.ports import CIProvider, LogSegmenter
from ci_doctor.lib.files import ENCODING

log = logging.getLogger(__name__)

#: Logs up to this size are downloaded whole: reading them is quick anyway.
WHOLE_LOG_BYTES = 8 * 2**20
#: The first tail read; doubled while it does not reach the failed step.
TAIL_FIRST_BYTES = 2 * 2**20
#: Past this, give up on the tail and download the log whole.
TAIL_MAX_BYTES = 32 * 2**20


def read_job_log(provider: CIProvider, job: Job, segmenter: LogSegmenter) -> str | None:
    """A job's log, or the end of a large one when that end holds the failure.

    Args:
        provider: The CI system the job ran on.
        job: The job, with the CI system's step results when it has them.
        segmenter: The parser for this CI system's logs.

    Returns:
        The log; or its end, its cut visibly marked with `LOG_TAIL_MARK` and
        `job.log_is_tail` set; or None when the job has no log.

    Raises:
        LogUnavailable: As for `CIProvider.fetch_job_log`.
    """
    # Optional on the port: a provider written before it (or a test double) may not have it at all.
    ranged_read = getattr(provider, "fetch_job_log_range", None)
    probe = ranged_read(job, 0, 0) if ranged_read is not None else None
    if probe is not None:
        body, total, ranged = probe
        if not ranged:
            return body.decode(ENCODING, "replace") or None  # the server sent it all anyway
        if total is not None and total > WHOLE_LOG_BYTES:
            tail = _tail(provider, job, segmenter, total)
            if tail is not None:
                job.log_is_tail = True
                return tail
    return provider.fetch_job_log(job)


def _tail(provider: CIProvider, job: Job, segmenter: LogSegmenter, total: int) -> str | None:
    """The shortest end of the log that holds the failed step, or None when none up to the cap does.

    Args:
        provider: The CI system.
        job: The job.
        segmenter: The log parser.
        total: The log's size in bytes.

    Returns:
        The tail, marked at the top, or None to download the log whole.
    """
    if job.steps and not any(r.failed for r in job.steps):
        return None  # the CI system names no failed step: nothing says where to look
    body, size = b"", TAIL_FIRST_BYTES
    # Each round fetches only the bytes before what it has; one that would cover most of
    # the log is not worth it, the whole log is read instead.
    while size <= TAIL_MAX_BYTES and size < total * 3 // 4:
        got = provider.fetch_job_log_range(job, total - size, total - len(body) - 1)
        if got is None or not got[2]:
            return None
        body = got[0] + body
        cut, _, rest = body.partition(b"\n")  # the first line is cut
        tail = rest.decode(ENCODING, "replace")
        opening = _reaches_failure(job, tail, segmenter)
        if opening is not None:
            log.debug(f"job {job.id}: the last {size} of {total} log bytes hold the failed step")
            skipped = total - size + len(cut) + 1
            # The mark goes inside the cut step, so its excerpt shows the cut (invariant #6).
            return f"{opening}{LOG_TAIL_MARK} {skipped} bytes of the log not fetched] …\n{tail}"
        size *= 2
    return None


def _reaches_failure(job: Job, tail: str, segmenter: LogSegmenter) -> str | None:
    """Whether a tail holds the step the job failed in, and the text that re-opens its cut step.

    With the CI system's step results: a tail holding N whole steps starts inside the
    (N+1)-th from the end, and is enough once that is the first failed step or an earlier
    one, and the log itself marks that step failed. Counting from the end assumes the
    log's steps and the CI system's list line up one to one; a step the log shows that
    the list does not (a composite action's own steps, a user step named `Post …`)
    breaks that, and the log's own verdict catches it. Without step results: a failed
    step that is the last step in the tail - a job stops at its first failure, so only
    hooks run after it.

    Args:
        job: The job.
        tail: The end of the log, its cut first line dropped.
        segmenter: The log parser, for the cut step's opening.

    Returns:
        The text to put before the tail (the cut step's opening, possibly ""), or None
        when the tail does not reach the failure.
    """
    steps = [s for s in segmenter.segment(tail) if s.step]
    if job.steps:
        first_failed = next(i for i, r in enumerate(job.steps) if r.failed)
        cut = len(job.steps) - sum(not s.cut for s in steps) - 1  # the step the tail starts inside
        if not 0 <= cut <= first_failed:
            return None
        opening = "" if steps and steps[0].cut else segmenter.opening(job.steps[cut].name)
        opened = [s for s in segmenter.segment(opening + tail) if s.step]
        at = len(opened) - (len(job.steps) - first_failed)
        return opening if 0 <= at < len(opened) and opened[at].failed else None
    return "" if steps and steps[-1].failed else None
