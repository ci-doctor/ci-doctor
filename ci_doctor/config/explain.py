"""Config mistakes in one sentence each: which file, which key, and what it should be."""

from collections.abc import Sequence
from difflib import get_close_matches
from typing import Any, get_args

from pydantic import BaseModel, ValidationError

from ci_doctor.config.schemas import Config
from ci_doctor.config.schemas._base import ADDRESS, HOST_PART

#: The first word of a pydantic error type -> what the value must be.
_KINDS = {
    "int": "a whole number",
    "float": "a number",
    "bool": "true or false",
    "string": "text",
    "list": "a list",
    "dict": "a mapping",
    "model": "a mapping",
}
#: A field's pattern -> what the value must be.
_PATTERNS = {
    ADDRESS: "must start with https:// or http://",
    HOST_PART: "must be lowercase letters, digits and dashes",
}
_SHOWN_CHARS = 40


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
    source, key = _source(loc, layers), ".".join(map(str, loc))
    where = f"{source}: " if source else ""
    kind, message = error["type"], error["msg"].removeprefix("Value error, ")
    if kind == "extra_forbidden":  # without its value, which may be a secret in the wrong place
        near = get_close_matches(str(loc[-1]), _fields(loc[:-1]), 1, cutoff=0.7)
        return f"{where}unknown key {key}." + (f" Did you mean {near[0]}?" if near else "")
    if kind == "missing":
        return f"{where}{key} is missing"
    if kind == "string_pattern_mismatch" and (rule := _PATTERNS.get(error["ctx"]["pattern"])):
        return f"{where}{key} {rule}"  # without its value: an address can hold a password
    expected, _, how = kind.partition("_")
    if expected in _KINDS and how.startswith(("type", "parsing", "from_float", "attributes_type")):
        return f"{where}{key} must be {_KINDS[expected]}, not {_shown(error['input'])}"
    if message.startswith("Input should be "):
        return (
            f"{where}{key} must be {message.removeprefix('Input should be ')}, not {_shown(error['input'])}"
        )
    return f"{where}{key}: {message}"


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


def _fields(loc: tuple) -> list[str]:
    """The keys the block at `loc` accepts; none when it has no fixed ones."""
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
    if isinstance(value, (dict, list)):
        return _KINDS["dict" if isinstance(value, dict) else "list"]
    text = repr(value)
    return text if len(text) <= _SHOWN_CHARS else f"{text[:_SHOWN_CHARS]}…"
