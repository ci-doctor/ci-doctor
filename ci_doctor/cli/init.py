"""`ci-doctor init`: one guided setup, made of the commands that do each part."""

import os
from pathlib import Path

from typing_extensions import override

from ci_doctor import __version__
from ci_doctor.cli._console.tui import (
    Cancelled,
    Mark,
    gap,
    interactive,
    intro,
    note,
    outro,
    spinner,
    step,
    text,
)
from ci_doctor.cli._lib.command import Command
from ci_doctor.cli._lib.context import editable, files
from ci_doctor.cli.agent.install import RESTART, InstallCommand
from ci_doctor.cli.matchers.add import AddCommand
from ci_doctor.cli.telemetry.on import offer, skip
from ci_doctor.config.edit import read_block
from ci_doctor.config.files import ConfigFiles
from ci_doctor.config.loader import REPO_CONFIG, anchor_registry, repo_paths, user_config
from ci_doctor.config.schemas.matchers import MatchersConfig
from ci_doctor.errors import SetupError
from ci_doctor.matchers.models import Index
from ci_doctor.matchers.registry.cache import Cache
from ci_doctor.matchers.registry.resolve import fetch_index, redact, registry_dir, session
from ci_doctor.matchers.registry.transports import transport_for
from ci_doctor.service.setup import token_status

OFFICIAL = "official"
DEFAULT_INCLUDE = [f"{OFFICIAL}/all"]
EVERY = "every official matcher runs (official/all)"
NONE_PICKED = (
    "none picked, and this registry has no `all` bundle, so `ci-doctor analyze` won't work "
    "until you run `ci-doctor matchers add`"
)
NO_REGISTRY = "none yet, so `ci-doctor analyze` won't work until you add a copy:"
COPY = """\
1. Where there is internet:  ci-doctor registry mirror official matchers
2. Bring the folder here:    ci-doctor registry add official=./matchers
3. Pick what to run:         ci-doctor matchers add"""
OWN = "Does your company have its own copy? Give its folder, https:// or git+https:// address."
CERTIFICATE = (
    "If your company checks HTTPS traffic, set REQUESTS_CA_BUNDLE (it wins over SSL_CERT_FILE) to its certificates, "
    "then run `ci-doctor init` again."
)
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

    @override
    def run(self) -> None:
        if not interactive():
            raise SetupError(SCRIPTED)
        intro(f"ci-doctor {__version__} · set up this repo")
        try:
            installed = InstallCommand().ask()
            gap()
            self._token()
            self._matchers()
            gap()
        except Cancelled:
            skip()
            outro("Stopped. What was saved above stays.")
            return
        offer()
        outro(RESTART if installed else "Done.")

    @staticmethod
    def _token() -> None:
        cfg = editable()
        if status := token_status(cfg):
            step("CI token", f"{cfg.ci}: {status}", Mark.DONE if status.endswith("set.") else Mark.WARN)
            gap()

    def _matchers(self) -> None:
        """`matchers add`'s list, into this repo's file; an empty pick keeps every official matcher."""
        cfg = editable().matchers
        include = cfg.include
        try:
            # An include kept from a teammate still needs a registry this machine can read.
            if any(ref.startswith(f"{OFFICIAL}/") for ref in include):
                try:
                    with spinner("Reading the matcher registry"):
                        index = _index(cfg, cfg.registries[OFFICIAL])
                except SetupError as err:
                    index = self._own_registry(cfg, err)
                if index is None:
                    return
            if include != DEFAULT_INCLUDE:
                step("Matchers", f"keeping your include list ({', '.join(include) or 'empty'})")
                return
            # The bundles fit this repo, so they go in its file, not the user config CLI edits default to.
            added = AddCommand.ask(ConfigFiles(files().files, files().write_to or REPO_CONFIG))
        except SetupError as err:  # another registry, or a file that can't be written
            step("Matchers", f"{err}. Then run `ci-doctor matchers add`.", Mark.WARN)
            return
        if not added:
            every = "all" in index.bundles
            step("Matchers", EVERY if every else NONE_PICKED, Mark.DONE if every else Mark.WARN)

    @staticmethod
    def _own_registry(cfg: MatchersConfig, err: SetupError) -> Index | None:
        """`official` can't be read: ask for the person's own copy until one can, and save its address.

        Returns:
            Its index; None when there is no copy, or another setting decides the address.

        Raises:
            SetupError: If the address can't be saved.
        """
        location = cfg.registries[OFFICIAL]
        step("Matchers", f"can't read {redact(location)}: {_cause(str(err))}", Mark.WARN)
        if "certificate" in str(err).lower():
            note(CERTIFICATE)
        shared = [p for p in repo_paths(files().paths()) if p != user_config()]
        for path in shared:
            if OFFICIAL in (read_block(path, "matchers").get("registries") or {}):
                note(f"{path} sets that address. To change it for everyone using that file:")
                note(f"ci-doctor --write-to {path} registry add official=<folder or address>")
                return None
        note(OWN)
        while answer := text("Your matcher registry (empty if you have none)", show=redact):
            if redact(answer) != answer:
                step("Leave the password or token out: the address is saved in a file", mark=Mark.WARN)
                continue
            try:
                location = anchor_registry(os.path.expanduser(answer), Path.cwd())  # noqa: PTH111 - Path's raises on an unknown user
                with spinner("Checking it"):
                    index = _index(cfg, location)
                    folder = not transport_for(location).cacheable
            except (SetupError, OSError, ValueError) as bad:  # ValueError: urlsplit, on a malformed address
                step("Can't read it", _cause(str(bad)), Mark.WARN)
                continue
            # Teammates can use a URL, but not a folder on this machine.
            target = ConfigFiles(files().files, files().write_to or (None if folder else REPO_CONFIG))
            target.edit("matchers", lambda m: m.setdefault("registries", {}).update({OFFICIAL: location}))  # noqa: B023 - runs now
            step(f"Saved in {target.target()}")
            if editable().matchers.registries[OFFICIAL] != location:
                step(
                    "Matchers",
                    "an environment variable or another config file still sets the old address",
                    Mark.WARN,
                )
                return None
            return index
        step("Matchers", NO_REGISTRY, Mark.WARN)
        note(COPY)
        return None


def _index(cfg: MatchersConfig, location: str) -> Index:
    with session(cfg) as http:
        return fetch_index(OFFICIAL, registry_dir(OFFICIAL, location), http, Cache.open(cfg))


def _cause(message: str) -> str:
    """The error's first line, without the registry and address the line already names."""
    first = message.splitlines()[0]
    return first.split("): ", 1)[-1] if first.startswith(f"registry {OFFICIAL!r} (") else first
