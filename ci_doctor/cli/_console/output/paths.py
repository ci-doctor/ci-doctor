"""Showing a path the way a person reads it."""

from pathlib import Path


def short(path: Path) -> str:
    """A path relative to the project, or under `~`, else as it is."""
    for base, label in ((Path.cwd(), "."), (Path.home(), "~")):
        try:
            return f"{label}/{path.relative_to(base).as_posix()}"
        except ValueError:
            continue
    return str(path)
