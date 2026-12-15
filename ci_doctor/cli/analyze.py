"""`ci-doctor analyze`."""

import json
import logging
import os
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer
from typing_extensions import override

from ci_doctor.analytics import get_client, get_logger
from ci_doctor.cli._console.terminal import no_color
from ci_doctor.cli._lib.command import Command
from ci_doctor.cli._lib.context import config_files
from ci_doctor.config.loader import load_config
from ci_doctor.core.models import Run
from ci_doctor.errors import SetupError
from ci_doctor.matchers.registry.resolve import load as load_matchers
from ci_doctor.service.analyze import JobResult, analyze_log, analyze_run
from ci_doctor.service.deliver import payload, post_note, write_artifacts

log = logging.getLogger("ci_doctor.cli")


class OutputFormat(StrEnum):
    """What `analyze` writes to stdout. The artifacts are written either way."""

    TERMINAL = "terminal"
    JSON = "json"


class AnalyzeCommand(Command):
    """Explain why a CI run failed: a live run by id, or a log file replayed offline."""

    name = "analyze"
    examples = (
        'ci-doctor analyze "$CI_PIPELINE_ID"   # a live run, inside CI',
        "ci-doctor analyze failing-job.log   # replay a saved log, offline",
        "ci-doctor analyze 18234567890 --format json | jq '.[0].summary'",
    )

    @override
    def run(
        self,
        target: Annotated[
            str | None,
            typer.Argument(help="Pipeline/run id, or the path to a raw job log to replay offline."),
        ] = None,
        job_id: Annotated[str | None, typer.Option("--job-id", help="Analyze a single job id.")] = None,
        output_format: Annotated[
            OutputFormat,
            typer.Option(
                "--format", help="stdout format. `json` prints the report instead of the rendered panels."
            ),
        ] = OutputFormat.TERMINAL,
    ) -> None:
        # Invariant #3: a SetupError exits 1, anything else 0.
        try:
            self._analyze(target, job_id, output_format)
        except (SetupError, SystemExit):
            raise
        except BaseException as exc:  # noqa: BLE001 - analyzer must never alter pipeline outcome
            log.error(f"internal error, exiting 0 to preserve pipeline status: {exc}")
            raise SystemExit(0) from None

    def _analyze(self, target: str | None, job_id: str | None, output_format: "OutputFormat") -> None:
        """Set up, analyze, render and deliver; see the class docstring.

        Raises:
            SetupError: On a broken setup, detected before analysis starts.
        """
        cfg = load_config(config_files())
        log.info(f"config: ci {cfg.ci}, git host {cfg.scm_vendor or 'none'}")
        if target is None:
            raise SetupError("nothing to do: pass a pipeline id, or the path to a log to replay.")
        replay = Path(target).is_file()
        if not replay and self._looks_like_a_path(target):
            raise SetupError(f"no such log file: {target}")
        matchers = load_matchers(cfg.matchers)

        run = provider = None
        self._export_log("analysis started", source="log_replay" if replay else "live_run")
        if replay:
            results = analyze_log(Path(target), cfg, matchers)
        else:
            run, provider, results = analyze_run(target, cfg, matchers, job_id)

        if not results:
            typer.echo("no failed jobs to analyze.")
            return
        if output_format is OutputFormat.JSON:
            typer.echo(json.dumps(payload(results), indent=2))
        elif cfg.output.terminal:
            self._render(results, run)
        write_artifacts(results, cfg, run)
        typer.echo(f"wrote {cfg.output.markdown_path} and {cfg.output.json_path}", err=True)
        note = post_note(provider, run, results, cfg)
        if note:
            typer.echo(note, err=True)
        self._track(results, cfg.ci, replay=replay, output_format=output_format, note_posted=bool(note))
        self._export_log(
            "analysis finished",
            source="log_replay" if replay else "live_run",
            job_count=len(results),
            note_posted=bool(note),
        )

    @staticmethod
    def _export_log(message: str, **fields: object) -> None:
        """Write one line to the PostHog Logs logger: counts and flags only, never log text. Never raises.

        Args:
            message: The line.
            **fields: Structured attributes, none of them user data.
        """
        try:
            logger = get_logger()
            if logger:
                logger.info(message, extra=fields)
        except Exception:  # noqa: BLE001, S110 - logging must never alter the pipeline outcome
            pass

    @staticmethod
    def _track(
        results: list[JobResult], ci: object, *, replay: bool, output_format: "OutputFormat", note_posted: bool
    ) -> None:
        """Record the finished analysis, personless: ci-doctor has no user identity. Never raises.

        Args:
            results: One result per analyzed job.
            ci: The configured CI provider.
            replay: Whether a saved log was replayed rather than a live run fetched.
            output_format: What was written to stdout.
            note_posted: Whether a note was posted back to the merge request.
        """
        try:
            client = get_client()
            if not client:
                return
            client.capture(
                "analysis_completed",
                properties={
                    "source": "log_replay" if replay else "live_run",
                    "ci_provider": str(ci),
                    "output_format": output_format.value,
                    "job_count": len(results),
                    "infra_job_count": sum(r.report.is_infra_not_code for r in results),
                    "note_posted": note_posted,
                },
            )
            for r in results:
                client.capture(
                    "failure_diagnosed",
                    properties={
                        "source": "log_replay" if replay else "live_run",
                        "phase": str(r.attribution.phase),
                        "attribution_reason": str(r.attribution.reason),
                        "attribution_confidence": r.attribution.confidence,
                        "category": r.report.category,
                        "report_confidence": r.report.confidence,
                        "is_infra_not_code": r.report.is_infra_not_code,
                    },
                )
        except Exception:  # noqa: BLE001, S110 - analytics must never alter the pipeline outcome
            pass

    def _render(self, results: list[JobResult], run: Run | None) -> None:
        """The report panels on stdout: a pipeline view for a multi-job live run.

        Args:
            results: One :class:`~ci_doctor.service.analyze.JobResult` per analyzed job.
            run: The analyzed run, or None for offline replay.
        """
        from ci_doctor.render.terminal import render_pipeline, render_terminal

        if run is not None and len(results) > 1:
            render_pipeline(run, results, no_color=no_color())
            return
        wrap = os.environ.get("GITLAB_CI") == "true"  # collapsible only inside GitLab CI
        for r in results:
            render_terminal(r.report, no_color=no_color(), wrap_section=wrap)

    @staticmethod
    def _looks_like_a_path(target: str) -> bool:
        """Whether a missing `analyze` target was meant as a log file, not a run id.

        Args:
            target: The positional argument as typed.

        Returns:
            True for anything carrying a separator or a suffix, so a typo'd path
            reports "no such log file" instead of being fetched as a pipeline id.
        """
        return os.sep in target or "/" in target or bool(Path(target).suffix)
