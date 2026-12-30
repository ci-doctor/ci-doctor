"""Reading yes-or-no environment variables."""

import os
from collections.abc import Mapping


def switched_on(name: str, environ: Mapping[str, str] | None = None) -> bool:
    """Whether a variable says yes. People also set `CI=false` or `CI=0` to say no.

    Args:
        name: The variable.
        environ: The environment; `os.environ` when None.

    Returns:
        False when it is unset, empty, `0` or `false`; else True.
    """
    environ = os.environ if environ is None else environ
    return environ.get(name, "").strip().lower() not in ("", "0", "false")
