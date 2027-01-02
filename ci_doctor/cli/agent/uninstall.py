"""`ci-doctor agent uninstall`."""

from typing import Annotated

import typer
from typing_extensions import override

from ci_doctor import __version__
from ci_doctor.agent.harness.install import paths, present, uninstall
from ci_doctor.agent.harness.registry import TARGETS, select
from ci_doctor.agent.harness.targets.base import Location, Target
from ci_doctor.cli._console.output.changes import plan, show, summary
from ci_doctor.cli._console.output.message import say
from ci_doctor.cli._console.output.paths import short
from ci_doctor.cli._console.tui import interactive, intro, outro, spinner, yes_no
from ci_doctor.cli._lib.command import Command
from ci_doctor.cli.telemetry.on import offer, skip


class UninstallCommand(Command):
    """Remove ci-doctor from coding agents: its entries, and any container they leave empty.

    With no flags, in a terminal, it lists the files and asks before removing.
    With flags, or from a script, it removes without asking.
    """

    name = "uninstall"
    examples = (
        "ci-doctor agent uninstall   # lists the files and asks; from a script, removes",
        "ci-doctor agent uninstall --target cursor --location global",
    )

    @override
    def run(
        self,
        target: Annotated[
            str | None,
            typer.Option("--target", "-t", help=f"all (the default), or ids: {','.join(TARGETS)}."),
        ] = None,
        location: Annotated[
            Location | None,
            typer.Option(
                "--location", "-l", help="local (the default): this project's files. global: your own."
            ),
        ] = None,
    ) -> None:
        ask = target is None and location is None and interactive()
        location = location or Location.LOCAL
        chosen = select("all" if target is None else target)
        agents = present(chosen, location)
        if not agents:
            say(f"ci-doctor is not in any agent's {location} config; nothing to remove.")
            other = Location.LOCAL if location == Location.GLOBAL else Location.GLOBAL
            if there := present(chosen, other):
                names = ", ".join(a.name for a in there)
                say(
                    f"It is in the {other} config of {names}: run `ci-doctor agent uninstall --location {other}`."
                )
            return
        if ask:
            self._ask(agents, location)
            return
        plan(agents, location, "remove ci-doctor from")
        show(uninstall(agents, location), location, removing=True)

    @staticmethod
    def _ask(agents: list[Target], location: Location) -> None:
        """In a terminal: one framed confirm naming the files, then what was removed."""
        intro(f"ci-doctor {__version__} · remove from coding agents")
        shown = [short(p) for p in paths(agents, location)]
        try:
            if not yes_no(
                f"Remove ci-doctor from {len(shown)} file{'s' * (len(shown) != 1)}?", detail=" · ".join(shown)
            ):
                offer()
                outro("Nothing removed.")
                return
        except KeyboardInterrupt:
            skip()
            outro("Nothing removed.")
            return
        with spinner("Removing"):
            outcomes = uninstall(agents, location)
        summary(outcomes, location, removing=True)
        offer()
        outro("Done.")
