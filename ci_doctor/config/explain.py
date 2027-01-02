"""Config mistakes in one sentence each: which file, which key, and what it should be."""

import re
from collections.abc import Sequence
from difflib import get_close_matches
from typing import Any, get_args

from pydantic import BaseModel, ValidationError

from ci_doctor.config.schemas import Config
from ci_doctor.config.schemas._base import ADDRESS, HOST_PART, PHASE
from ci_doctor.config.schemas.telemetry import ID

#: The layer that isn't a file; its mistakes name the variable.
ENVIRONMENT = "CI_DOCTOR_* environment variables"

_BLOCK = "a block of `key: value` lines"
#: The first word of a pydantic error type -> what the value must be.
_KINDS = {
    "int": "a whole number",
    "float": "a number",
    "bool": "true or false",
    "list": "a list, such as `[a, b]`",
    "dict": _BLOCK,
    "model": _BLOCK,
}
#: A field's pattern -> what the value must be.
_PATTERNS = {
    ADDRESS: "must start with https:// or http://",
    HOST_PART: "must be lowercase letters, digits and dashes",
    PHASE: "must be provision, prepare, fetch, script, post or unknown",
    ID: "isn't an ID ci-doctor made. Remove it, then run `ci-doctor telemetry on`",
}
#: A longer text may be a token in the wrong place, so it isn't shown.
_SHOWN_CHARS = 20


def explain(err: ValidationError, layers: Sequence[tuple[str, dict]] = ()) -> str:
    """Say what is wrong, one line per mistake.

    Args:
        err: What validating the merged config raised.
        layers: Each layer's name and content, lowest precedence first, to name the file at fault.

    Returns:
        The lines.
    """
    return "\n".join(_line(error, layers) for error in err.errors(include_url=False))


def _line(error: Any, layers: Sequence[tuple[str, dict]]) -> str:  # noqa: ANN401 - pydantic's ErrorDetails
    loc = tuple(part for part in error["loc"] if part != "[key]")
    source, key, value = _source(loc, layers), ".".join(map(str, loc)), error["input"]
    where = f"{source}: " if source else ""
    kind, message = error["type"], error["msg"].removeprefix("Value error, ")
    variable = source == ENVIRONMENT and not isinstance(value, dict)
    if variable:
        where, key = "", _variable(loc)
    if kind == "invalid_key" or (kind == "string_type" and "[key]" in error["loc"]):
        block = ".".join(map(str, loc[:-1])) or "the file"
        return f"{where}{block} has a key that YAML doesn't read as text, such as a number or `on`. Quote it."
    if kind == "extra_forbidden":  # without its value, which may be a secret in the wrong place
        known = fields_at(loc[:-1])
        if f"{loc[-1]}_env" in known:
            return (
                f"{where}unknown key {key}. The secret itself doesn't go in the config: "
                f"put it in a variable, and that variable's name in {loc[-1]}_env."
            )
        near = get_close_matches(str(loc[-1]), known, 1, cutoff=0.7)
        meant = _variable((*loc[:-1], *near)) if variable else "".join(near)
        return f"{where}unknown {'variable' if variable else 'key'} {key}." + (
            f" Did you mean {meant}?" if near else ""
        )
    if kind == "missing":
        return f"{where}{key} is missing."
    if kind == "string_pattern_mismatch" and (rule := _PATTERNS.get(error["ctx"]["pattern"])):
        return f"{where}{key} {rule}."  # without its value: an address can hold a password
    if kind == "string_too_short" and not value:
        return f"{where}{key} is empty. Remove it, or give it a value."
    if kind == "string_type":
        if value is None or isinstance(value, (dict, list)):
            return f"{where}{key} must be text, not {_shown(value)}."
        how = ", and keep them part of the value: '\"…\"'" if variable else ""
        return f"{where}{key} must be text. Put quotes around its value{how}."
    expected, _, how = kind.partition("_")
    if expected in _KINDS and how.startswith(("type", "parsing", "from_float", "attributes_type")):
        if variable and _KINDS[expected] == _BLOCK:
            return f"{key} can't be one value. Set {key}__<setting> for each setting."
        return f"{where}{key} must be {_KINDS[expected]}, not {_shown(value)}."
    if message.startswith("Input should be "):
        near = get_close_matches(str(value), re.findall("'([^']+)'", message), 1)
        return f"{where}{key} must be {message.removeprefix('Input should be ')}, not {_shown(value)}." + (
            f" Did you mean {near[0]}?" if near else ""
        )
    if (refused := f"{value!r} is not valid RE2: ") in message:
        if "perl operator" in message:
            message += ". It has no lookahead or lookbehind, such as (?=x)"
        if loc[0] == "redaction":  # the pattern can be the very secret to hide
            return f"{where}{key} is not valid RE2: {message.removeprefix(refused).partition(': ')[0]}."
    return f"{where}{key}: {message.removesuffix('.')}."


def _variable(loc: tuple) -> str:
    """The variable that sets a key; an entry of a list has none of its own."""
    return "CI_DOCTOR_" + "__".join(str(part) for part in loc if not isinstance(part, int)).upper()


def _source(loc: tuple, layers: Sequence[tuple[str, dict]]) -> str:
    """The highest layer that sets the key, or else the block around it."""
    for size in range(len(loc), 0, -1):
        for name, layer in reversed(layers):
            node: Any = layer
            for part in loc[:size]:
                try:
                    node = node[part]
                except (KeyError, IndexError, TypeError):
                    break
            else:
                return name
    return ""


def fields_at(loc: tuple) -> list[str]:
    """The keys a config block accepts.

    Args:
        loc: Where the block is, from the top.

    Returns:
        The keys; none when the block has no fixed ones.
    """
    model: type[BaseModel] = Config
    for part in loc:
        field = model.model_fields.get(str(part))
        kinds = (field.annotation, *get_args(field.annotation)) if field else ()
        block = next((k for k in kinds if isinstance(k, type) and issubclass(k, BaseModel)), None)
        if block is None:
            return []
        model = block
    return list(model.model_fields)


def _shown(value: object) -> str:
    if value is None:
        return "empty"
    if isinstance(value, dict):
        return _BLOCK
    if isinstance(value, list):
        return "a list"
    if isinstance(value, bool):
        return str(value).lower()
    return repr(value) if len(str(value)) <= _SHOWN_CHARS else "the text there"
