"""`ci-doctor matchers remove`."""

from typing import Annotated

import typer
from typing_extensions import override

from ci_doctor import __version__
from ci_doctor.cli._console.output.message import done, say
from ci_doctor.cli._console.tui import Cancelled, Option, interactive, intro, outro, pick_many, step
from ci_doctor.cli._lib.command import Command
from ci_doctor.cli._lib.context import files, target
from ci_doctor.cli.telemetry.on import offer, skip
from ci_doctor.errors import SetupError
from ci_doctor.service.matchers import remove

NAMES = "name the entries to remove (ALIAS/NAME...), or run it in a terminal to pick"


class RemoveCommand(Command):
    """Remove matchers or bundles from `matchers.include`.

    With no names, in a terminal, it lists the file's include entries to tick.
    """

    name = "remove"
    examples = (
        "ci-doctor matchers remove   # pick from the include list, in a terminal",
        "ci-doctor matchers remove official/ruff",
    )

    @override
    def run(
        self,
        refs: Annotated[
            list[str] | None,
            typer.Argument(metavar="ALIAS/NAME...", help="Entries to drop from include."),
        ] = None,
    ) -> None:
        if refs:
            for ref in remove(files(), refs):
                done(f"removed {ref}")
            return
        if not interactive():
            raise SetupError(NAMES)
        include = files().read("matchers").get("include", [])
        if not include:
            say(f"{target()} has no include list; nothing to remove.")
            return
        intro(f"ci-doctor {__version__} · remove matchers")
        try:
            picked = pick_many("Which should be removed?", [Option(r, r) for r in include], [])
        except Cancelled:
            skip()
            outro("Nothing removed.")
            return
        if picked:
            step(f"Removed {', '.join(remove(files(), picked))}")
        offer()
        outro("Done." if picked else "Nothing removed.")
