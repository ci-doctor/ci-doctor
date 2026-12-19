"""`ci-doctor init`: one guided setup, made of the commands that do each part."""

from pathlib import Path

from typing_extensions import override

from ci_doctor import __version__
from ci_doctor.cli._console.tui import (
    Cancelled,
    Mark,
    Option,
    gap,
    interactive,
    intro,
    note,
    outro,
    pick_many,
    spinner,
    step,
)
from ci_doctor.cli._lib.command import Command
from ci_doctor.cli._lib.context import editable, files
from ci_doctor.cli.agent.install import RESTART, InstallCommand
from ci_doctor.cli.telemetry.on import offer
from ci_doctor.config.files import ConfigFiles
from ci_doctor.config.loader import REPO_CONFIG
from ci_doctor.errors import SetupError
from ci_doctor.matchers.detect import share
from ci_doctor.service.matchers import add, search, suggest
from ci_doctor.service.setup import token_status

DEFAULT_INCLUDE = ["official/all"]
EVERY = "every official matcher runs (official/all)"
SCRIPTED = (
    "init asks questions, so it needs a terminal. From a script, run the steps it would: "
    "`ci-doctor agent install --target ...`, `ci-doctor matchers suggest`, "
    "`ci-doctor matchers add ...`, `ci-doctor telemetry on|off`."
)


class InitCommand(Command):
    """Set up ci-doctor here: connect your coding agents, check the CI token, and pick matchers.

    Asks before each change. Matchers picked here go in `./.ci-doctor.yml` unless
    `--write-to` names another file. Every step is also its own command, for scripts:
    `agent install`, `matchers suggest` and `matchers add`. In a terminal only.
    """

    name = "init"
    examples = ("ci-doctor init",)
    asks_consent = True

    @override
    def run(self) -> None:
        if not interactive():
            raise SetupError(SCRIPTED)
        intro(f"ci-doctor {__version__} · set up this repo")
        installed = InstallCommand().ask()
        gap()
        self._token()
        try:
            self._matchers()
        except Cancelled:
            pass
        gap()
        offer()
        outro(RESTART if installed else "Done.")

    @staticmethod
    def _token() -> None:
        cfg = editable()
        if status := token_status(cfg):
            step("CI token", f"{cfg.ci}: {status}", Mark.DONE if status.endswith("set.") else Mark.WARN)
            gap()

    @staticmethod
    def _matchers() -> None:
        """Tick the bundles this repo's files call for, among every bundle served; none keeps them all."""
        cfg = editable().matchers
        if cfg.include != DEFAULT_INCLUDE:
            step("Matchers", f"keeping your include list ({', '.join(cfg.include) or 'empty'})")
            return
        with spinner("Looking at this repo's files"):
            found = suggest(cfg, Path())
            served = {h.name: h for h in search(cfg, "") if h.kind == "bundle" and _short(h.name) != "all"}
        why = {s.bundle: s.why for s in found if s.bundle in served}
        rows = [served[name] for name in why] + [h for name, h in served.items() if name not in why]
        if not rows:
            step("Matchers", EVERY)
            return
        if found:
            note(f"This repo: {share(found)}")
        options = [Option(h.name, _short(h.name), why.get(h.name, "")) for h in rows]
        picked = pick_many("Which matchers should run?", options, range(len(why)))
        if not picked:
            step("Matchers", EVERY)
            return
        # The bundles fit this repo, so they go in its file, not the user config CLI edits default to.
        repo = ConfigFiles(files().files, files().write_to or REPO_CONFIG)
        result = add(repo, picked)
        step(f"Saved {', '.join(result.added)} in {repo.target()}")


def _short(ref: str) -> str:
    return ref.rsplit("/", 1)[-1]
