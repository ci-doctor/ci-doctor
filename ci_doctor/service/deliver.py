"""Delivering a finished analysis: `report.md`, `report.json` and the MR/PR note."""

import json
from os import environ
from pathlib import Path

from ci_doctor.config.schemas import Config
from ci_doctor.core.models import Run
from ci_doctor.lib.environ import switched_on
from ci_doctor.lib.files import ENCODING
from ci_doctor.providers.git_origin import checkout_root
from ci_doctor.providers.hosts import HOSTS
from ci_doctor.providers.registry import make_scm_provider
from ci_doctor.service.analyze import JobResult
from ci_doctor.service.setup import why_no_note


def payload(results: list[JobResult]) -> list[dict]:
    """The reports as JSON-ready dicts, as in `report.json` and `--format json`.

    Args:
        results: One :class:`~ci_doctor.service.analyze.JobResult` per analyzed job.

    Returns:
        One dict per report.
    """
    return [r.report.model_dump(mode="json") for r in results]


def pipeline_markdown(run: Run | None, results: list[JobResult]) -> str:
    """The Markdown for the artifact and the MR note: a pipeline document for a multi-job run.

    Args:
        run: The analyzed run, or None for offline replay.
        results: One :class:`~ci_doctor.service.analyze.JobResult` per analyzed job.

    Returns:
        A pipeline document (header + a section per job) for a live run of more
        than one job; a single report otherwise, so replay and one-job runs stay
        unframed.
    """
    from ci_doctor.render.markdown import MarkdownRenderer, render_pipeline_markdown

    if run is not None and len(results) > 1:
        return render_pipeline_markdown(run, results)
    return "\n\n---\n\n".join(MarkdownRenderer().render(r.report) for r in results)


def write_artifacts(results: list[JobResult], cfg: Config, run: Run | None) -> list[str]:
    """Write `report.md` and `report.json` where the config says.

    In CI and inside a checkout, both. Anywhere else the current folder is just where someone
    happened to be, so only a path the config sets is written.

    Args:
        results: One :class:`~ci_doctor.service.analyze.JobResult` per analyzed job.
        cfg: The effective config, supplying the output paths.
        run: The analyzed run, or None for offline replay.

    Returns:
        The paths written.
    """
    here = switched_on("CI", environ) or checkout_root() is not None
    output, written = cfg.output, []
    if here or "markdown_path" in output.model_fields_set:
        Path(output.markdown_path).write_text(pipeline_markdown(run, results), encoding=ENCODING)
        written.append(output.markdown_path)
    if here or "json_path" in output.model_fields_set:
        Path(output.json_path).write_text(json.dumps(payload(results), indent=2), encoding=ENCODING)
        written.append(output.json_path)
    return written


def post_note(ci_provider: object, run: Run | None, results: list[JobResult], cfg: Config) -> str | None:
    """Post the report as an MR/PR note when configured and confidence is medium or better.

    A low-confidence guess on someone's MR is worse than none. Failures are swallowed
    (invariant #3).

    Args:
        ci_provider: The CI adapter, or None for offline replay. Passed only so
            the git host can reuse its client when one vendor serves both roles.
        run: The analyzed run, or None.
        results: One :class:`~ci_doctor.service.analyze.JobResult` per analyzed job.
        cfg: The effective config.

    Returns:
        What happened, for the caller to show; None when no note was wanted.
    """
    if not cfg.output.mr_note or run is None or run.mr is None:
        return None
    if not any(r.report.confidence in ("medium", "high") for r in results):
        return "No note posted: ci-doctor isn't sure enough of the cause (low confidence)."
    try:
        scm = make_scm_provider(cfg, ci_provider)
        if scm is None:
            return f"No note posted: `scm: {cfg.scm_vendor}` can't take one. Set it to {' or '.join(HOSTS)}."
        scm.post_note(run.mr, pipeline_markdown(run, results), f"<!-- ci-doctor:pipeline:{run.id} -->")
    except Exception as exc:  # noqa: BLE001 - delivery must never break the run
        return f"No note posted: {why_no_note(exc, cfg)}"
    return "posted/updated MR note."
