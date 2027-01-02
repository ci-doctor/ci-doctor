"""Edit one top-level block of a config file and leave the rest byte for byte.

The block is spliced as text (`lib.edit.yaml`) so the file's comments survive (only
those inside the block are lost); the result is re-parsed and validated before anything
is written.
"""

import copy
from collections.abc import Callable
from pathlib import Path

import yaml
from pydantic import ValidationError

from ci_doctor.config.explain import explain
from ci_doctor.config.loader import read_file
from ci_doctor.config.schemas import Config
from ci_doctor.errors import SetupError
from ci_doctor.lib.edit.yaml import set_key
from ci_doctor.lib.files import atomic_write


def _read(path: Path) -> tuple[str, dict]:
    """The file's text and parsed mapping; an absent file is empty."""
    return read_file(path) if path.exists() else ("", {})


def read_block(path: Path, key: str) -> dict:
    """A copy of the file's own `key:` block, `{}` when absent.

    Args:
        path: The config file, which may not exist.
        key: A top-level config key.

    Returns:
        A copy of the block, `{}` when absent. A plain value, such as `ci`, comes back as it is.
    """
    return copy.deepcopy(_read(path)[1].get(key) or {})


def edit_block(path: Path, key: str, mutate: Callable[[dict], None]) -> None:
    """Apply `mutate` to the file's `key:` block and write it back.

    Args:
        path: The config file; created if missing.
        key: The top-level key to edit.
        mutate: Changes the mapping in place.

    Raises:
        SetupError: If the file is unreadable, or the edit would change anything but
            `key` or produce an invalid config. The file is then untouched.
    """
    block = read_block(path, key)
    if not isinstance(block, dict):
        raise SetupError(f"{path}: {key} must be a block of `key: value` lines. Fix it, then run this again.")
    mutate(block)
    set_value(path, key, block)


def set_value(path: Path, key: str, value: object) -> None:
    """Set the file's top-level `key` and write it back.

    Args:
        path: The config file; created if missing.
        key: The top-level key to set.
        value: Its whole new value.

    Raises:
        SetupError: As for :func:`edit_block`.
    """
    text, data = _read(path)
    new_text = "\n".join(set_key(text.splitlines(), key, value)) + "\n"
    cant_edit = (
        f"{path} wasn't changed: ci-doctor can't do it without changing more than `{key}`. "
        "If the file is one {…} block, write it as `key: value` lines; or edit it by hand."
    )
    try:
        reparsed = yaml.safe_load(new_text)
        if reparsed != {**data, key: value}:
            raise SetupError(cant_edit)
        Config.model_validate(reparsed)
    except yaml.YAMLError:
        raise SetupError(cant_edit) from None
    except ValidationError as err:
        raise SetupError(
            f"{path} wasn't changed, because the result isn't a valid config: {explain(err)}"
        ) from None
    atomic_write(path, new_text)
