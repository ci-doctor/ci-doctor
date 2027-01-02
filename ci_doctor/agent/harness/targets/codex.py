"""Codex CLI: `[mcp_servers.ci-doctor]` in `~/.codex/config.toml`, and `AGENTS.md`. No project config."""

import os
import shutil
import tomllib
from pathlib import Path
from typing import ClassVar

from ci_doctor.agent.harness.entry import COMMAND, SERVER, instructions
from ci_doctor.agent.harness.targets.base import GLOBAL_ONLY, Location, Target, mentioned
from ci_doctor.lib.edit import Change, safely
from ci_doctor.lib.edit.markdown import set_block, unset_block
from ci_doctor.lib.edit.toml import set_toml_table, unset_toml_table
from ci_doctor.lib.files import ENCODING

_TABLE = f"mcp_servers.{SERVER}"
_BODY = [f'command = "{COMMAND}"', 'args = ["mcp"]']


class Codex(Target):
    """Codex CLI. Its config is TOML, edited as text so the user's comments stay."""

    id = "codex"
    name = "Codex CLI"
    locations: ClassVar[frozenset[Location]] = GLOBAL_ONLY

    def detected(self) -> bool:  # noqa: D102 - documented on Target
        return self._home().is_dir() or shutil.which("codex") is not None

    def configured(self, location: Location) -> bool:  # noqa: D102 - documented on Target
        try:
            config = tomllib.loads(self._config().read_text(encoding=ENCODING))
        except (OSError, ValueError):
            return mentioned(self._config())
        servers = config.get("mcp_servers")
        return isinstance(servers, dict) and SERVER in servers

    def install(self, location: Location, *, permissions: bool) -> list[Change]:  # noqa: D102 - documented on Target
        config, notes = self._config(), self._instructions()
        return [
            safely(config, lambda: set_toml_table(config, _TABLE, _BODY)),
            safely(notes, lambda: set_block(notes, instructions())),
        ]

    def uninstall(self, location: Location) -> list[Change]:  # noqa: D102 - documented on Target
        config, notes = self._config(), self._instructions()
        return [
            safely(config, lambda: unset_toml_table(config, _TABLE)),
            safely(notes, lambda: unset_block(notes)),
        ]

    def snippet(self, location: Location) -> str:  # noqa: D102 - documented on Target
        return f"# Add to {self._config()}\n\n[{_TABLE}]\n" + "\n".join(_BODY) + "\n"

    def paths(self, location: Location) -> list[Path]:  # noqa: D102 - documented on Target
        return [self._config(), self._instructions()]

    def _home(self) -> Path:
        return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")

    def _config(self) -> Path:
        return self._home() / "config.toml"

    def _instructions(self) -> Path:
        return self._home() / "AGENTS.md"
