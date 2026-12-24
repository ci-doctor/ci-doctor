"""A registry in a git repository, cloned by the machine's own git, so a private one works too.

Git already has the user's credentials on a laptop. A CI job has none, so it is lent
`CI_DOCTOR_MATCHERS_TOKEN`, for the server running the job only: the location comes from the
repo's config, and a pull request that edits it must not get the token sent elsewhere.
"""

import os
import subprocess
import tempfile
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import urlsplit

from ci_doctor.errors import SetupError
from ci_doctor.lib.files import ENCODING
from ci_doctor.matchers.registry.transports.local import LocalTransport
from ci_doctor.matchers.validate import contained

TIMEOUT_SECONDS = 60

#: Deleted when the process exits.
# ponytail: one clone per run, never reused; key them by commit if the MCP server's pile up.
_CLONES: list[tempfile.TemporaryDirectory] = []


class GitTransport(LocalTransport):
    """Clone the repository, then read it like any registry on disk."""

    def locate(self, value: str) -> str:
        """Clone `git+https://host/repo[@ref][#subdirectory=folder]`, the form pip uses.

        Args:
            value: As written under `matchers.registries`.

        Returns:
            The registry's directory in the clone.

        Raises:
            SetupError: If the location holds credentials, or git is missing or fails.
        """
        parts = urlsplit(value.removeprefix("git+"))
        if parts.username:
            raise SetupError("keep credentials out of the location; set CI_DOCTOR_MATCHERS_TOKEN")
        path, _, ref = parts.path.partition("@")
        clone = tempfile.TemporaryDirectory(prefix="ci-doctor-", ignore_cleanup_errors=True)
        _CLONES.append(clone)
        _clone(f"https://{parts.netloc}{path}", ref, clone.name)
        return str(contained(Path(clone.name), parts.fragment.removeprefix("subdirectory=")))


def _clone(url: str, ref: str, dest: str) -> None:
    """Clone one commit, without asking for a password.

    Args:
        url: The repository.
        ref: A branch or tag; empty for the default branch.
        dest: An empty directory.

    Raises:
        SetupError: If git is missing, fails or times out.
    """
    branch = [f"--branch={ref}"] if ref else []
    try:
        subprocess.run(  # noqa: S603 - no shell, and `--` ends the options
            ["git", *_config(os.environ), "clone", "--quiet", "--depth=1", *branch, "--", url, dest],  # noqa: S607 - the git on PATH is the point
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
            capture_output=True,
            check=True,
            timeout=TIMEOUT_SECONDS,
        )
    except subprocess.CalledProcessError as err:
        raise SetupError(f"git clone: {err.stderr.decode(ENCODING, 'replace').strip()}") from None
    except (OSError, subprocess.SubprocessError) as err:
        raise SetupError(f"git clone: {err}") from None


def _config(environ: Mapping[str, str]) -> list[str]:
    """Git options for the clone, the CI job's token among them.

    The token goes through a credential helper: git asks it only for that server, and the
    command line shows the variable's name, not its value.

    Args:
        environ: The environment to read.

    Returns:
        `-c key=value` arguments.
    """
    options = ["-c", "core.autocrlf=false"]  # the index hashes the bytes as committed
    server = environ.get("CI_SERVER_URL") or environ.get("GITHUB_SERVER_URL")
    if server and environ.get("CI_DOCTOR_MATCHERS_TOKEN"):
        helper = f"credential.{server}.helper"
        # A GitLab job token needs this username; other tokens work with any.
        answer = '!f() { echo username=gitlab-ci-token; echo "password=$CI_DOCTOR_MATCHERS_TOKEN"; }; f'
        options += [
            "-c",
            f"{helper}=",
            "-c",
            f"{helper}={answer}",
        ]  # the empty one drops the machine's helpers
    return options
