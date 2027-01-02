"""TOML config files: one `[table]`, edited as text so the user's comments stay."""

import re
import tomllib
from pathlib import Path

from ci_doctor.lib.edit import FIX, Change, Unsafe, read, write


def set_toml_table(path: Path, header: str, body: list[str]) -> Change:
    """Add or replace one `[header]` table, keeping every other line.

    Sub-tables such as `[header.env]` are kept: the user may have put a token there.

    Args:
        path: The TOML file; created if missing.
        header: The table name, e.g. `mcp_servers.ci-doctor`.
        body: The table's `key = value` lines.

    Returns:
        What changed.

    Raises:
        Unsafe: If the file is not valid TOML, before or after the edit.
    """
    before = read(path)
    lines = _valid(before or "").splitlines()
    table = [f"[{header}]", *body]
    start = next((i for i, line in enumerate(lines) if line.strip() == f"[{header}]"), None)
    if start is None:
        lines = [*lines, "", *table] if any(line.strip() for line in lines) else table
    else:
        end = next((i for i in range(start + 1, len(lines)) if lines[i].lstrip().startswith("[")), len(lines))
        while end > start + 1 and not lines[end - 1].strip():
            end -= 1
        lines[start:end] = table
    text = "\n".join(lines) + "\n"
    try:
        tomllib.loads(text)
    except tomllib.TOMLDecodeError:  # their file is fine: the table is there already, spelled another way
        raise Unsafe(_other_form(header)) from None
    return write(path, before, text)


def unset_toml_table(path: Path, header: str) -> Change:
    """Remove the `[header]` table and its sub-tables; delete the file if nothing else is left.

    Args:
        path: The TOML file.
        header: The table name.

    Returns:
        What changed.

    Raises:
        Unsafe: If the file is not valid TOML.
    """
    before = read(path)
    if before is None:
        return Change(path, "absent")
    kept: list[str] = []
    ours = False
    for line in _valid(before).splitlines():
        stripped = line.strip()
        if stripped.startswith("["):
            name = stripped.strip("[]").strip()
            ours = name == header or name.startswith(f"{header}.")
        if not ours:
            kept.append(line)
    while kept and not kept[-1].strip():
        kept.pop()
    text = "\n".join(kept) + "\n" if kept else ""
    parent, _, name = header.partition(".")
    try:
        left = tomllib.loads(text).get(parent)
    except tomllib.TOMLDecodeError:  # a `[` line inside a longer value cut it in two
        raise Unsafe(_other_form(header)) from None
    if isinstance(left, dict) and name in left:
        raise Unsafe(_other_form(header))
    return write(path, before, text, removing=True)


def _other_form(header: str) -> str:
    return (
        f"`{header.partition('.')[0]}` is written in a form ci-doctor can't edit, not as a [{header}] table."
    )


def _valid(text: str) -> str:
    """Return `text` if it is valid TOML."""
    try:
        tomllib.loads(text)
    except tomllib.TOMLDecodeError as err:
        at = re.search(r"at line (\d+)", str(err))
        raise Unsafe(f"it is not valid TOML{f' on line {at[1]}' if at else ''}. {FIX}") from None
    return text
