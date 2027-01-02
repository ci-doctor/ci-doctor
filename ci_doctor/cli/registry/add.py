"""`ci-doctor registry add`."""

import os
from pathlib import Path
from typing import Annotated

import typer
from typing_extensions import override

from ci_doctor import __version__
from ci_doctor.cli._console.output.message import done
from ci_doctor.cli._console.tui import (
    Mark,
    interactive,
    intro,
    note,
    outro,
    spinner,
    step,
    text,
)
from ci_doctor.cli._lib.command import Command
from ci_doctor.cli._lib.context import edit, editable, target
from ci_doctor.cli.telemetry.on import offer, skip
from ci_doctor.config.loader import anchor_registry
from ci_doctor.config.schemas.matchers import MatchersConfig, alias
from ci_doctor.errors import SetupError
from ci_doctor.matchers.models import Index
from ci_doctor.matchers.registry.resolve import reason, redact
from ci_doctor.service.matchers import check_registry

PAIRS = "say which registry to add (NAME=LOCATION...), or run it in a terminal to be asked"
ALIAS_RULE = "Start with a lowercase letter or digit, then letters, digits, - or _ (64 at most)"


class AddCommand(Command):
    """Add or override registries, after checking each serves a valid index.yaml.

    With no arguments, in a terminal, it asks for one. A relative path is stored absolute,
    resolved against the current directory.
    """

    name = "add"
    examples = (
        "ci-doctor registry add   # asks for a name and an address, in a terminal",
        "ci-doctor registry add acme=https://matchers.acme.internal/",
        "ci-doctor registry add mine=./my-matchers   # a folder, relative to the config file",
    )

    @override
    def run(
        self,
        pairs: Annotated[
            list[str] | None,
            typer.Argument(metavar="NAME=LOCATION...", help="Registry alias and its folder."),
        ] = None,
    ) -> None:
        cfg = editable().matchers
        if pairs:
            self._add(cfg, dict(self._split(pair) for pair in pairs))
            return
        if not interactive():
            raise SetupError(PAIRS)
        intro(f"ci-doctor {__version__} · add a registry")
        try:
            added = self._ask(cfg)
        except KeyboardInterrupt:
            skip()
            outro("Nothing written.")
            return
        offer()
        outro("Done. Pick what to run from it: ci-doctor matchers add" if added else "Nothing written.")

    @staticmethod
    def _add(cfg: MatchersConfig, new: dict[str, str]) -> None:
        with spinner("Checking it"):
            for name, location in new.items():
                check_registry(cfg, name, location)
        edit("matchers", lambda m: m.setdefault("registries", {}).update(new))
        for name, location in new.items():
            old = cfg.registries.get(name)
            done(
                f"{name}: {redact(old)} -> {redact(location)}" if old else f"{name}: added {redact(location)}"
            )

    def _ask(self, cfg: MatchersConfig) -> bool:
        """Ask for one registry and save it; an empty answer adds nothing."""
        while name := text("A short name for it, such as acme"):
            try:
                alias(name)
                break
            except ValueError:
                step(ALIAS_RULE, mark=Mark.WARN)
        if not name:
            return False
        if old := cfg.registries.get(name):
            note(f"{name} is {redact(old)} now. A new address replaces it.")
        found = self.ask_address(cfg, name, "Its folder, https:// or git+https:// address")
        if found is None:
            return False
        edit("matchers", lambda m: m.setdefault("registries", {}).update({name: found[0]}))
        step(f"Saved {name} in {target()}")
        return True

    @staticmethod
    def ask_address(
        cfg: MatchersConfig, name: str, question: str, *, cached: bool = False
    ) -> tuple[str, Index] | None:
        """Frame steps: ask where a registry is until one can be read there. Saves nothing.

        Args:
            cfg: The `matchers:` block, for its timeout and cache settings.
            name: The registry's alias.
            question: What to ask.
            cached: Accept a cached copy.

        Returns:
            The address, as the config holds it, and the registry's index; None on an empty answer.

        Raises:
            KeyboardInterrupt: On Ctrl-C or end of input.
        """
        while answer := text(question, show=redact):
            if redact(answer) != answer:
                step("Leave the password or token out: the address is saved in a file", mark=Mark.WARN)
                continue
            try:
                location = anchor_registry(os.path.expanduser(answer), Path.cwd())  # noqa: PTH111 - Path's raises on an unknown user
                with spinner("Checking it"):
                    return location, check_registry(cfg, name, location, cached=cached)
            except (SetupError, OSError, ValueError) as err:  # ValueError: urlsplit, on a malformed address
                step("Can't read it", reason(str(err), name), Mark.WARN)
        return None

    @staticmethod
    def _split(pair: str) -> tuple[str, str]:
        name, eq, location = pair.partition("=")
        if not eq or not name or not location:
            raise SetupError(
                f"{redact(pair)!r} is not NAME=LOCATION. Write it like `ci-doctor registry add acme=https://host/folder/`."
            )
        if redact(location) != location:
            raise SetupError(
                f"Leave any password, token or ?... part out of the address of {name!r}: it is saved in {target()}. "
                "For a private git repository, use git+https:// and set `CI_DOCTOR_MATCHERS_TOKEN`."
            )
        return name, anchor_registry(location, Path.cwd())
