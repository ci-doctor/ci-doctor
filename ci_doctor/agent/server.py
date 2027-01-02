"""The MCP server and its tools, one per thing an agent can ask of ci-doctor."""

import functools
import itertools
import logging
from collections.abc import Callable
from importlib import resources
from pathlib import Path
from string import Template
from typing import Annotated, ParamSpec, TypeVar

import anyio.from_thread
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from ci_doctor import __version__
from ci_doctor.config.files import ConfigFiles
from ci_doctor.config.loader import load_config
from ci_doctor.config.schemas import Config
from ci_doctor.core.models import RunEvent, RunFilter, RunStatus, RunSummary
from ci_doctor.core.redact import redact_text
from ci_doctor.errors import CiUnavailable, SetupError
from ci_doctor.lib.files import ENCODING
from ci_doctor.matchers.detect import Suggestion
from ci_doctor.matchers.registry.resolve import load_with_revisions
from ci_doctor.service import matchers
from ci_doctor.service.analyze import Tell, diagnose_run
from ci_doctor.service.brief import Brief
from ci_doctor.service.runs import MAX_LIMIT, list_runs
from ci_doctor.service.setup import validate
from ci_doctor.service.telemetry import brief_event, call_properties
from ci_doctor.telemetry import client as telemetry

_P = ParamSpec("_P")
_T = TypeVar("_T")

_READ = ToolAnnotations(read_only_hint=True)
#: Reads a CI system or a registry: the answer can differ between two calls.
_READ_REMOTE = ToolAnnotations(read_only_hint=True, open_world_hint=True)
_EDIT = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True)


class Selected(BaseModel):
    """What the config selects today."""

    included: list[matchers.Included] = Field(description="Every matcher `matchers.include` resolves to.")
    excluded: list[str] = Field(description="Outputs `matchers.exclude` drops.")


class Change(BaseModel):
    """What an edit to `matchers.include` did."""

    file: str = Field(description="The config file edited.")
    changed: list[str] = Field(description="The refs added or removed.")
    skipped: list[matchers.Skipped] = Field(default_factory=list, description="Refs left as they were.")
    note: str | None = Field(default=None, description="Something the user should know about the edit.")


def _reported(tool: Callable[_P, _T]) -> Callable[_P, _T]:
    """Turn a tool's failure into a message the agent can read and act on.

    The SDK shows an unexpected exception only as "Error executing tool", which
    leaves the agent nothing to fix. A failure here is a bad id, a missing token
    or an unreachable host, so its text is passed on, redacted (invariant #5).

    Args:
        tool: The tool function.

    Returns:
        The tool, raising only `ToolError`.
    """

    @functools.wraps(tool)
    def reported(*args: _P.args, **kwargs: _P.kwargs) -> _T:
        try:
            return tool(*args, **kwargs)
        except (SetupError, CiUnavailable) as err:
            raise ToolError(redact_text(str(err))) from None
        except Exception as err:  # noqa: BLE001 - one failed call is an answer, not a dead server
            # The built-in rules, not the loaded config's: loading it may be what failed.
            if isinstance(err, OSError) and err.filename and err.strerror:
                raise ToolError(redact_text(f"{err.filename}: {err.strerror}.")) from None
            what = f"Unexpected error in ci-doctor: {type(err).__name__}: {err}"
            raise ToolError(
                redact_text(f"{what}\nIf calling again fails the same way, tell the user and stop.")
            ) from None

    return reported


def _teller(ctx: Context, cfg: Config) -> Tell:
    """Pass a tool's steps to the agent's harness as MCP progress, redacted (invariant #5).

    Only a harness that asked for progress gets it. Call the result from a sync tool's own
    thread, the one the SDK runs it in.

    Args:
        ctx: The running tool call.
        cfg: The effective config, for its redaction rules.

    Returns:
        What takes one line per step.
    """
    steps = itertools.count(1)

    def tell(step: str) -> None:
        """Send one step."""
        try:
            anyio.from_thread.run(ctx.report_progress, next(steps), None, redact_text(step, cfg.redaction))
        except Exception:  # noqa: BLE001 - an unsent step never costs the diagnosis
            logging.getLogger(__name__).debug("progress not sent", exc_info=True)

    return tell


# Excerpt tokens for one analyze_run result, all jobs together. Coding agents save a large tool result
# to a file instead of showing it (Claude Code: about 50,000 characters) and then spend their turns
# parsing it; 7,000 tokens of excerpt plus the briefs' other fields aims to stay well under that
# (each job keeps a floor, so it is not a hard cap).
RUN_BUDGET_TOKENS = 7000


def _left_out(briefs: list[Brief]) -> str:
    """The run's failed jobs that have no brief, named for the agent; empty when there are none."""
    briefed = {b.job_name for b in briefs}
    failed = (
        [j.removesuffix(": failed") for j in briefs[0].run_jobs if j.endswith(": failed")] if briefs else []
    )
    return ", ".join(j for j in failed if j not in briefed)


def _agent_text(prompt: str, brief: Brief, **more: str) -> str:
    """Fill one of the agent's brief prompts with the brief's phase, rule and confidence.

    Args:
        prompt: The file in `llm/prompts/`.
        brief: The brief.
        more: Other values the prompt takes.

    Returns:
        The filled template.
    """
    template = resources.files("ci_doctor.llm.prompts").joinpath(prompt).read_text(encoding=ENCODING)
    return Template(template).safe_substitute(
        phase=brief.failure_phase, rule_id=brief.rule, confidence=brief.confidence, **more
    )


def build(files: ConfigFiles) -> MCPServer:
    """The server, its tools bound to one set of config files.

    The config is loaded per call, not here: an agent that has just edited it
    must see the edit on its next call.

    Args:
        files: The config files the tools read, and the one the matcher tools edit.

    Returns:
        The server, not yet running.
    """
    server = MCPServer(
        "ci-doctor",
        version=__version__,
        instructions=resources.files("ci_doctor.llm.prompts")
        .joinpath("mcp.instructions.txt")
        .read_text(encoding=ENCODING),
    )

    @server.tool(title="Diagnose a CI run", annotations=_READ_REMOTE)
    @_reported
    def analyze_run(run_id: str, ctx: Context, job_id: str | None = None) -> list[Brief]:
        """Diagnose a failed CI run: one brief per failed job. Call once per run.

        Each brief has the failing phase (settled), the log excerpt that matters, and instructions
        for reading it. The excerpt is your view of the log: answer from it. Don't read the raw CI
        logs in any form (downloads, archives, or ci-doctor run on them) unless the user asks to see,
        read or search them. Read source code only to check a file or line the excerpt names, and
        don't fetch code from elsewhere (other branches or versions, packages, tool sources) or
        build or run anything.
        When the excerpt shows what failed and its error, answer from it right away; otherwise read at
        most 3 files it names, then answer. If the excerpt doesn't explain the failure, say what is
        missing: that is a complete answer.
        Pass job_id to look at a single job; don't call it again for a job it already briefed.
        Empty means no job counts as failed: the run passed, is still running, or only jobs that are
        allowed to fail did. list_runs shows its status.
        """
        cfg = load_config(files.paths(), uses=("ci",))  # never the model (invariant #12)
        tell = _teller(ctx, cfg)
        tell("Loading matchers")
        specs, revisions = load_with_revisions(cfg.matchers)
        diagnoses = diagnose_run(run_id, cfg, specs, job_id, run_budget=RUN_BUDGET_TOKENS, tell=tell)
        telemetry.report("brief", lambda: [brief_event(d, cfg, revisions) for d in diagnoses])
        telemetry.annotate(ctx.request_id, lambda: call_properties(diagnoses, cfg, revisions))
        # The brief's own instructions are the LLM mode's system prompt; an agent gets its own version,
        # once per result: repeated on every brief they were most of a many-job result. The run's job
        # list is the same for every brief, so it too comes once (a 48-job matrix: 2k characters a brief).
        left_out = "" if job_id else _left_out([d.brief for d in diagnoses])
        more = _agent_text("brief.agent.left_out.txt", diagnoses[0].brief, jobs=left_out) if left_out else ""
        return [
            d.brief.model_copy(
                update={"instructions": _agent_text("brief.agent.txt", d.brief) + more}
                if i == 0
                else {
                    "instructions": _agent_text("brief.agent.later.txt", d.brief).strip(),
                    "run_jobs": [],
                }
            )
            for i, d in enumerate(diagnoses)
        ]

    @server.tool(name="list_runs", title="List CI runs", annotations=_READ_REMOTE)
    @_reported
    def list_runs_tool(
        status: Annotated[RunStatus | None, Field(description="Only runs in this state.")] = None,
        branch: Annotated[str | None, Field(description="Only runs on this branch or tag.")] = None,
        sha: Annotated[str | None, Field(description="Only runs of this commit.")] = None,
        actor: Annotated[str | None, Field(description="Only runs this user started.")] = None,
        event: Annotated[RunEvent | None, Field(description="Only runs started this way.")] = None,
        since: Annotated[
            str | None, Field(description="Only runs created at or after this ISO 8601 date or time.")
        ] = None,
        until: Annotated[
            str | None, Field(description="Only runs created at or before this ISO 8601 date or time.")
        ] = None,
        limit: Annotated[int, Field(ge=1, le=MAX_LIMIT, description="The most runs to return.")] = 10,
    ) -> list[RunSummary]:
        """List the project's CI pipelines/runs, newest first, to find the id analyze_run takes.

        Every filter is optional. For "why did my last push fail", pass status="failed" and the
        current branch. Empty when no run matches: drop a filter or check the branch name.
        """
        run_filter = RunFilter(status, branch, sha, actor, event, since, until, limit)
        return list_runs(load_config(files.paths(), uses=("ci",)), run_filter)

    @server.tool(title="Search matchers", annotations=_READ_REMOTE)
    @_reported
    def search_matchers(term: str = "", registry: str | None = None) -> list[matchers.Hit]:
        """Find matchers and bundles by name, description or tag; an empty term lists everything.

        Setup only, when the user asks to set up ci-doctor: not for diagnosing a failure.

        Each hit's name is what add_matchers takes. Empty when nothing matches: try a shorter term.
        """
        return matchers.search(files.editable().matchers, term, registry)

    @server.tool(title="List selected matchers", annotations=_READ_REMOTE)
    @_reported
    def list_matchers() -> Selected:
        """Show the matchers the config selects now, and which bundle brought each one in.

        Setup only, when the user asks to set up ci-doctor: not for diagnosing a failure.
        """
        cfg = files.editable().matchers
        return Selected(included=matchers.included(cfg), excluded=cfg.exclude)

    @server.tool(title="Suggest matchers", annotations=_READ_REMOTE)
    @_reported
    def suggest_matchers() -> list[Suggestion]:
        """Suggest the matcher bundles this repo needs, judged by its file names.

        Setup only, when the user asks to set up ci-doctor: not for diagnosing a failure.

        Every official matcher runs by default; add these with add_matchers only if the user
        wants to run fewer. Empty when no bundle fits this repo: keep the default.
        """
        return matchers.suggest(files.editable().matchers, Path.cwd())

    @server.tool(title="Add matchers", annotations=_EDIT)
    @_reported
    def add_matchers(refs: list[str]) -> Change:
        """Add matchers or bundles (`registry/name`) to `matchers.include` in the config file.

        Setup only, when the user asks to set up ci-doctor: not for diagnosing a failure.
        """
        result = matchers.add(files, refs)
        return Change(
            file=str(files.target()), changed=result.added, skipped=result.skipped, note=result.note
        )

    @server.tool(title="Remove matchers", annotations=_EDIT)
    @_reported
    def remove_matchers(refs: list[str]) -> Change:
        """Remove entries from `matchers.include` in the config file.

        Setup only, when the user asks to set up ci-doctor: not for diagnosing a failure.
        """
        result = matchers.remove(files, refs)
        return Change(file=str(files.target()), changed=result.removed, note=result.note)

    @server.tool(title="Check ci-doctor setup", annotations=_READ_REMOTE)
    @_reported
    def check_setup() -> str:
        """Validate the config, load every selected matcher, and say whether the CI API token is set.

        Setup only, when the user asks to set up ci-doctor: not for diagnosing a failure.
        """
        return validate(files.paths(), uses=("ci",))

    return server
