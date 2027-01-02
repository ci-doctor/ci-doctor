"""`ci-doctor agent install`."""

from typing import Annotated

import typer
from typing_extensions import override

from ci_doctor import __version__
from ci_doctor.agent.harness.entry import on_path
from ci_doctor.agent.harness.install import install, paths
from ci_doctor.agent.harness.registry import TARGETS, found, select
from ci_doctor.agent.harness.targets.base import Location, Target
from ci_doctor.cli._console.output.changes import plan, preview, show, summary
from ci_doctor.cli._console.output.message import say, warn
from ci_doctor.cli._console.output.paths import short
from ci_doctor.cli._console.tui import (
    Mark,
    Option,
    interactive,
    intro,
    note,
    outro,
    pick_many,
    pick_one,
    spinner,
    step,
    yes_no,
)
from ci_doctor.cli._lib.command import Command
from ci_doctor.cli.telemetry.on import offer, skip
from ci_doctor.errors import SetupError

NOT_ON_PATH = (
    "`ci-doctor` is not on your PATH, so agents cannot start it. "
    "Install it with `uv tool install ci-doctorr` or `pipx install ci-doctorr`."
)
TOKENS = "To analyze live runs, set CI_DOCTOR_GITHUB_TOKEN or CI_DOCTOR_GITLAB_TOKEN where the agent runs."
RESTART = "Done. Restart your agents to load ci-doctor."


class InstallCommand(Command):
    """Connect coding agents to ci-doctor's MCP server: Claude Code, Cursor, Codex, and more.

    Writes each agent's MCP config, a short instructions block, and (Claude Code only)
    an allow list for the read-only tools. Running it again changes nothing.
    `--dry-run` shows each file and the config that would go in it, and writes nothing.
    With no flags, in a terminal, it asks which agents and where, then asks before writing.
    With flags, or from a script, it writes without asking.
    """

    name = "install"
    examples = (
        "ci-doctor agent install   # asks which agents and where; from a script, the agents found here",
        "ci-doctor agent install --target claude,cursor --location global",
        "ci-doctor agent install --target codex --location global --dry-run",
    )

    @override
    def run(
        self,
        target: Annotated[
            str | None,
            typer.Option(
                "--target",
                "-t",
                help=f"auto (the agents found here, Claude Code if none), all, or ids: {','.join(TARGETS)}.",
            ),
        ] = None,
        location: Annotated[
            Location | None,
            typer.Option(
                "--location", "-l", help="local (the default): this project's files. global: your own."
            ),
        ] = None,
        permissions: Annotated[
            bool | None,
            typer.Option(
                "--permissions/--no-permissions",
                help="Auto-allow the read-only tools in Claude Code (the default).",
            ),
        ] = None,
        dry_run: Annotated[
            bool,
            typer.Option(
                "--dry-run", help="Show the files and the config that would be added; write nothing."
            ),
        ] = False,
    ) -> None:
        no_flags = target is None and location is None and permissions is None and not dry_run
        if no_flags and interactive():
            intro(f"ci-doctor {__version__} · connect coding agents")
            try:
                installed = self.ask()
            except KeyboardInterrupt:  # perhaps between two files
                skip()
                outro("Stopped.")
                return
            if installed:
                note(TOKENS)
            offer()
            outro(RESTART if installed else "Nothing written.")
            return
        agents = found() if target is None else select(target)
        location = location or Location.LOCAL
        if dry_run:
            preview(agents, location)
            return
        # Flags, or a script: the decision is made, so list the files and write them.
        plan(agents, location, "add ci-doctor to")
        self._install(agents, location, permissions=permissions is not False)

    def ask(self) -> bool:
        """Frame steps for a person: which agents, where, auto-allow, one confirm; then install.

        The caller draws the intro and outro, so `init` can run these steps inside its own frame.

        Returns:
            Whether it installed; False when the person said no or picked nothing.

        Raises:
            KeyboardInterrupt: On Ctrl-C or end of input.
        """
        agents = self._agents()
        if not agents:
            return False
        location = self._location(agents)
        permissions = self._permissions(agents)
        shown = [short(p) for p in paths(agents, location)]
        if not yes_no(f"Write {len(shown)} file{'s' * (len(shown) != 1)}?", detail=" · ".join(shown)):
            return False
        with spinner("Writing"):
            outcomes = install(agents, location, permissions=permissions)
        summary(outcomes, location)
        if not on_path():
            step(NOT_ON_PATH, mark=Mark.WARN)
        return True

    def _agents(self) -> list[Target]:
        """Every agent, the ones found here ticked (Claude Code when none is)."""
        targets = list(TARGETS.values())
        here = found()
        ticked = [i for i, t in enumerate(targets) if t in here]
        options = [Option(t, t.name, self._hint(t, t.detected())) for t in targets]
        return pick_many("Which agents should ci-doctor configure?", options, ticked)

    @staticmethod
    def _hint(target: Target, detected: bool) -> str:
        """`detected` or `not found`, then `global only` and what else the agent needs."""
        parts = ["detected" if detected else "not found"]
        if Location.LOCAL not in target.locations:
            parts.append("global only")
        if target.requires:
            parts.append(f"needs {target.requires.split(':')[0].removeprefix('the ')}")
        return " · ".join(parts)

    @staticmethod
    def _location(agents: list[Target]) -> Location:
        """This project (the default) or every project; not asked when no agent has a project config."""
        if all(Location.LOCAL not in a.locations for a in agents):
            step("Where", "all my projects (these agents have no project config)")
            return Location.GLOBAL
        options = [
            Option(Location.LOCAL, "Just this project", "./.mcp.json, ./AGENTS.md, ..."),
            Option(Location.GLOBAL, "All my projects", "~/.claude.json, ~/.codex, ..."),
        ]
        return pick_one("Where?", options)

    @staticmethod
    def _permissions(agents: list[Target]) -> bool:
        """Asked only when Claude Code is picked: it is the one agent with an allow list."""
        if not any(a.id == "claude" for a in agents):
            return True
        return yes_no("Auto-allow ci-doctor's read-only tools in Claude Code?")

    @staticmethod
    def _install(agents: list[Target], location: Location, *, permissions: bool) -> None:
        """Write each agent's config, report every file, then say what is left to do."""
        outcomes = install(agents, location, permissions=permissions)
        show(outcomes, location)
        if all(o.skipped for o in outcomes):
            ids = ",".join(a.id for a in agents)
            raise SetupError(
                f"Nothing was installed: {', '.join(a.name for a in agents)} can only be set up for all your "
                f"projects. Run `ci-doctor agent install --target {ids} --location global`."
            )
        if not on_path():
            warn(f"Warning: {NOT_ON_PATH}")
        say(f"Restart your agents to load ci-doctor. {TOKENS}")
