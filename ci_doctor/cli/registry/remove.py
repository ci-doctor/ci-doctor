"""`ci-doctor registry remove`."""

from difflib import get_close_matches
from typing import Annotated

import typer
from typing_extensions import override

from ci_doctor import __version__
from ci_doctor.cli._console.output.message import done, say
from ci_doctor.cli._console.tui import Option, interactive, intro, outro, pick_many, step
from ci_doctor.cli._lib.command import Command
from ci_doctor.cli._lib.context import edit, editable, read, target
from ci_doctor.cli.telemetry.on import offer, skip
from ci_doctor.errors import SetupError
from ci_doctor.matchers.models import Ref

NAMES = "name the registries to remove (NAME...), or run it in a terminal to pick"


class RemoveCommand(Command):
    """Remove registries from the config, unless `include` still uses them.

    With no names, in a terminal, it lists the file's registries to tick.
    """

    name = "remove"
    examples = (
        "ci-doctor registry remove   # pick from the file's registries, in a terminal",
        "ci-doctor registry remove acme",
    )

    @override
    def run(
        self,
        names: Annotated[
            list[str] | None, typer.Argument(metavar="NAME...", help="Registries to drop.")
        ] = None,
    ) -> None:
        block = read("matchers")
        own, include = block.get("registries", {}), block.get("include", [])
        if names:
            self._remove(names, own, include)
            for name in dict.fromkeys(names):
                done(f"removed {name}")
            return
        if not interactive():
            raise SetupError(NAMES)
        if not own:
            say(f"{target()} adds no registries; nothing to remove.")
            return
        intro(f"ci-doctor {__version__} · remove registries")
        options = [
            Option(n, n, f"used by {', '.join(used)}" if (used := _used(n, include)) else "") for n in own
        ]
        try:
            picked = pick_many("Which registries should be removed?", options, [])
        except KeyboardInterrupt:
            skip()
            outro("Nothing removed.")
            return
        if picked:
            self._remove(picked, own, include)
            step(f"Removed {', '.join(picked)}")
        offer()
        outro("Done." if picked else "Nothing removed.")

    @staticmethod
    def _remove(names: list[str], own: dict, include: list[str]) -> None:
        """Drop `names` from the file, after checking each is there and unused; else nothing is written."""
        for name in names:
            if name not in own:
                fix = "Yours are in `ci-doctor registry list`."
                if near := get_close_matches(name, own, n=1):
                    fix = f"Did you mean {near[0]}?"
                elif name in editable().matchers.registries:
                    fix = "It is built in, or set by another config."
                raise SetupError(f"registry {name!r} is not in {target()}. {fix}")
            if used := _used(name, include):
                raise SetupError(
                    f"registry {name!r} is still used by matchers.include: {', '.join(used)}. "
                    f"First run `ci-doctor matchers remove {' '.join(used)}`."
                )
        kept = {k: v for k, v in own.items() if k not in names}

        def drop(m: dict) -> None:
            if kept:
                m["registries"] = kept
            else:
                del m["registries"]

        edit("matchers", drop)


def _used(name: str, include: list[str]) -> list[str]:
    """The `include` entries from registry `name`; while there are any, it can't be removed."""
    return [r for r in include if Ref.parse(r).alias == name]
