"""`ci-doctor analyze`."""

import json
import logging
import os
from contextlib import nullcontext
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer
from typing_extensions import override

from ci_doctor.cli._console.terminal import no_color
from ci_doctor.cli._console.tui import Mark, interactive, spinner, step, text
from ci_doctor.cli._lib.command import Command
from ci_doctor.cli._lib.context import config_files, files
from ci_doctor.config.loader import load_config
from ci_doctor.config.schemas import Config
from ci_doctor.core.models import Run
from ci_doctor.core.redact import redact_text
from ci_doctor.errors import CiUnavailable, SetupError
from ci_doctor.matchers.registry.resolve import load as load_matchers
from ci_doctor.providers.address import BadAddress, is_address
from ci_doctor.service.analyze import JobResult, analyze_log, analyze_run
from ci_doctor.service.deliver import payload, post_note, write_artifacts
from ci_doctor.service.target import NoRepository, Target, resolve

log = logging.getLogger("ci_doctor.cli")


class OutputFormat(StrEnum):
    """What `analyze` writes to stdout. The artifacts are written either way."""

    TERMINAL = "terminal"
    JSON = "json"


class AnalyzeCommand(Command):
    """Explain why a CI run failed: a live run by its URL or id, or a saved log."""

    name = "analyze"
    examples = (
        'ci-doctor analyze "$CI_PIPELINE_ID"   # a live run, inside CI',
        "ci-doctor analyze https://github.com/acme/app/actions/runs/18234567890   # from any folder",
        "ci-doctor analyze failing-job.log   # replay a saved log",
        "ci-doctor analyze 18234567890 --format json | jq '.[0].summary'",
    )

    @override
    def run(
        self,
        target: Annotated[
            str | None,
            typer.Argument(
                help="A run's URL, a pipeline/run id, or the path to a saved job log. "
                "A log needs only the matchers: cached, or a local copy."
            ),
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
        except CiUnavailable as exc:
            log.error(f"{exc}\nExiting 0, so this doesn't change the pipeline's result.")
            raise SystemExit(0) from None
        except BaseException as exc:  # noqa: BLE001 - analyzer must never alter pipeline outcome
            log.error(f"internal error, exiting 0 to preserve pipeline status: {exc}")
            raise SystemExit(0) from None

    def _analyze(self, target: str | None, job_id: str | None, output_format: "OutputFormat") -> None:
        """Set up, analyze, render and deliver; see the class docstring.

        Raises:
            SetupError: On a broken setup, detected before analysis starts.
        """
        replay = target is not None and Path(target).is_file()
        if target is not None and not replay and not is_address(target) and self._looks_like_a_path(target):
            raise SetupError(f"no such log file: {target}")
        if target is None or replay:
            cfg, where = load_config(config_files(), uses=("llm",) if replay else ("ci", "llm")), Target()
        else:
            cfg, where = self._find(target, job_id)
        log.info(f"config: ci {cfg.ci}, git host {cfg.scm_vendor or 'none'}")
        if target is None:
            raise SetupError("nothing to do: pass a pipeline id, or the path to a log to replay.")
        run = provider = None
        with spinner("Reading the matcher registries") as show:

            def tell(text: str) -> None:
                show(redact_text(text, cfg.redaction))

            matchers = load_matchers(cfg.matchers)
            if replay:
                tell("Analyzing the log")
                results = analyze_log(Path(target), cfg, matchers, tell)
            else:
                run, provider, results = analyze_run(
                    where.run_id, cfg, matchers, where.job_id, tell, where.repo
                )

        if not results:
            typer.echo("no failed jobs to analyze.")
            return
        if output_format is OutputFormat.JSON:
            typer.echo(json.dumps(payload(results), indent=2))
        elif cfg.output.terminal:
            self._render(results, run)
        if written := write_artifacts(results, cfg, run):
            typer.echo(f"wrote {' and '.join(written)}", err=True)
        else:
            log.info("not in a project, so no report files; set output.markdown_path or json_path for them")
        with spinner("Posting the note") if run and cfg.output.mr_note else nullcontext():
            note = post_note(provider, run, results, cfg)
        if note:
            typer.echo(note, err=True)

    @staticmethod
    def _find(target: str, job_id: str | None) -> tuple[Config, Target]:
        """The run and its config, asking a person for the repository when nothing here names it.

        Raises:
            SetupError: On a broken setup, or with no repository and nobody to ask.
        """
        given, uses = files(), ("ci", "llm")
        try:
            return resolve(given, uses, target, job_id=job_id)
        except NoRepository:
            if not interactive():
                raise
        while True:
            try:
                answer = text("Which repository? (owner/name or the run's URL)")
            except KeyboardInterrupt:
                raise SystemExit(0) from None
            try:
                return resolve(given, uses, target, answer, job_id)
            except BadAddress as err:
                step("Can't use it", str(err), Mark.WARN)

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
