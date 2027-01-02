"""API token resolution, identical for every provider.

A file first, then the environment. The file is what a secret manager gives you
— a Kubernetes projected volume, a Vault agent sidecar, a Docker secret — and it
wins because a mounted secret is deliberate, while the env var is often inherited
from the runner. A missing or empty file is a warning and a fallback, never a failure:
plenty of instances serve a public project unauthenticated.

Lives here rather than in `core/` only because it is I/O; it names no provider.
"""

import logging
from collections.abc import Mapping
from functools import cache
from pathlib import Path

from ci_doctor.lib.files import ENCODING

log = logging.getLogger("ci_doctor.tokens")


@cache
def _warn_no_token(path: Path, token_env: str) -> None:
    """Once per file: an error message looks the token up again."""
    log.warning(f"The token file {path} is missing or empty. Reading {token_env} instead.")


def read_token(token_file: str | None, token_env: str, environ: Mapping[str, str]) -> str | None:
    """Resolve an API token from its file, else from the environment.

    Args:
        token_file: Path to a file holding the token, or None.
        token_env: Name of the env var holding it.
        environ: The environment to read.

    Returns:
        The token, or None when neither source has one — which is not an error,
        a public project still works unauthenticated.

    Raises:
        ValueError: If the file is there but can't be read.
    """
    if token_file:
        path = Path(token_file)
        try:
            if path.is_file() and (token := path.read_text(encoding=ENCODING).strip()):
                return token
        except (OSError, UnicodeDecodeError) as err:
            why = (err.strerror or "").lower() if isinstance(err, OSError) else "it isn't text"
            raise ValueError(f"the token file {path} can't be read: {why}. Check token_file.") from None
        _warn_no_token(path, token_env)
    return environ.get(token_env, "").strip() or None  # a pasted newline would break the header
