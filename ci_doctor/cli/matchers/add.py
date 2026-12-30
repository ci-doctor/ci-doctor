"""`ci-doctor matchers add`."""

from pathlib import Path
from typing import Annotated

import typer
from typing_extensions import override

from ci_doctor import __version__
from ci_doctor.cli._console.output.message import done, skipped, warn
from ci_doctor.cli._console.tui import (
    Mark,
    Option,
    interactive,
    intro,
    note,
    outro,
    pick_many,
    spinner,
    step,
)
from ci_doctor.cli._lib.command import Command
from ci_doctor.cli._lib.context import files
from ci_doctor.cli.telemetry.on import offer, skip
from ci_doctor.config.files import ConfigFiles
from ci_doctor.errors import SetupError
from ci_doctor.matchers.detect import share
from ci_doctor.service.matchers import add, search, suggest

NAMES = "name the matchers or bundles to add (ALIAS/NAME...), or run it in a terminal to pick"


class AddCommand(Command):
    """Add matchers or bundles to `matchers.include`.

    With no names, in a terminal, it lists every bundle, the ones this repo's files
    call for ticked, and adds the ones you leave ticked.
    """

    name = "add"
    examples = (
        "ci-doctor matchers add   # pick bundles from a list, in a terminal",
        "ci-doctor matchers add official/python   # a whole ecosystem bundle",
        "ci-doctor matchers add official/pytest official/ruff",
    )

    @override
    def run(
        self,
        refs: Annotated[
            list[str] | None,
            typer.Argument(metavar="ALIAS/NAME...", help="Matchers or bundles to include."),
        ] = None,
    ) -> None:
        if refs:
            self._add(refs)
            return
        if not interactive():
            raise SetupError(NAMES)
        intro(f"ci-doctor {__version__} · add matchers")
        try:
            added = self.ask(files())
        except KeyboardInterrupt:
            skip()
            outro("Nothing written.")
            return
        offer()
        outro("Done." if added else "Nothing written.")

    @staticmethod
    def ask(target: ConfigFiles) -> list[str]:
        """Frame steps: list every bundle not included yet, this repo's ticked; add what stays ticked.

        Registries that serve no bundle at all have their matchers listed instead.

        The caller draws the intro and outro, so `init` can run this step inside its own frame.

        Args:
            target: The config read, and the file the picked bundles go in.

        Returns:
            What was added; empty when nothing was picked or there was nothing to pick.

        Raises:
            KeyboardInterrupt: On Ctrl-C or end of input.
        """
        cfg = target.editable().matchers
        with spinner("Looking at this repo's files"):
            found = suggest(cfg, Path())
            hits = search(cfg, "")
            kind = "bundle" if any(h.kind == "bundle" for h in hits) else "matcher"
            served = {
                h.name: h
                for h in hits
                if h.kind == kind and _short(h.name) != "all" and h.name not in cfg.include
            }
        why = {s.bundle: s.why for s in found if s.bundle in served}
        rows = [*why, *(name for name in served if name not in why)]
        if not rows:
            return []
        if found:
            note(f"This repo: {share(found)}")
        options = [Option(name, _short(name), why.get(name, "")) for name in rows]
        picked = pick_many("Which matchers should run?", options, range(len(why)))
        if not picked:
            return []
        result = add(target, picked)
        step(f"Saved {', '.join(result.added)} in {target.target()}")
        if result.note:
            step(result.note, mark=Mark.WARN)
        return result.added

    @staticmethod
    def _add(refs: list[str]) -> None:
        with spinner("Reading the matcher registries"):
            result = add(files(), refs)
        for left in result.skipped:
            skipped(f"{left.ref}: {left.why}")
        for ref in result.added:
            done(f"added {ref}")
        if result.note:
            warn(result.note)


def _short(ref: str) -> str:
    return ref.rsplit("/", 1)[-1]
