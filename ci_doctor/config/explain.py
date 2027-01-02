"""Config mistakes in one sentence each: which file, which key, and what it should be."""

import re
from collections.abc import Sequence
from difflib import get_close_matches
from typing import Any, get_args, get_origin

from pydantic import BaseModel, ValidationError

from ci_doctor.config.schemas import Config
from ci_doctor.config.schemas._base import ADDRESS, HOST_PART, PHASE
from ci_doctor.config.schemas.matchers import BARE_ID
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
#: What a matcher, output or bundle may be called.
NAME_RULE = "must be lowercase letters, digits and _, starting with a letter"
#: A field's pattern -> what the value must be.
_PATTERNS = {
    ADDRESS: "must start with https:// or http://",
    HOST_PART: "must be lowercase letters, digits and dashes",
    PHASE: "must be provision, prepare, fetch, script, post or unknown",
    ID: "isn't an ID ci-doctor made. Remove it, then run `ci-doctor telemetry on`",
    # A registry's files
    rf"^{BARE_ID}$": NAME_RULE,
    r"^[A-Za-z0-9_./-]+$": NAME_RULE,
    r"^[A-Z][A-Z0-9_]{0,31}$": "must be capitals, digits and _, starting with a capital, such as FILE",
    r"^\.[^/]+$": "must be a file suffix with its dot, such as .py",
    "^[0-9a-f]{64}$": "must be a sha256. Run `ci-doctor registry index` to rebuild the file",
}
#: The keys of a matcher's `match`.
_NODES = ("regex", "template", "all", "any", "not", "inside", "preceded_by", "followed_by")
#: A longer text may be a token in the wrong place, so it isn't shown.
_SHOWN_CHARS = 20


def explain(
    err: ValidationError, layers: Sequence[tuple[str, dict]] = (), model: type[BaseModel] = Config
) -> str:
    """Say what is wrong, one line per mistake.

    Args:
        err: What validating the merged config, or a registry's file, raised.
        layers: Each layer's name and content, lowest precedence first, to name the file at fault.
        model: What the data was validated as.

    Returns:
        The lines.
    """
    return "\n".join(_line(error, layers, model) for error in err.errors(include_url=False))


def _line(error: Any, layers: Sequence[tuple[str, dict]], model: type[BaseModel]) -> str:  # noqa: ANN401 - pydantic's ErrorDetails
    loc = _written(error["loc"])
    source, key, value = _source(loc, layers), ".".join(map(str, loc)) or "the file", error["input"]
    where = f"{source}: " if source else ""
    kind, message = error["type"], error["msg"].removeprefix("Value error, ")
    variable = source == ENVIRONMENT and not isinstance(value, dict)
    if variable:
        where, key = "", _variable(loc)
    if kind == "invalid_key" or (kind == "string_type" and "[key]" in error["loc"]):
        block = ".".join(map(str, loc[:-1])) or "the file"
        return f"{where}{block} has a key that YAML doesn't read as text, such as a number or `on`. Quote it."
    if kind == "extra_forbidden":  # without its value, which may be a secret in the wrong place
        known = fields_at(loc[:-1], model)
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
    if kind == "too_short":
        return f"{where}{key} is empty. It needs at least one entry."
    if kind == "too_long":
        return f"{where}{key} has too many entries. At most {error['ctx']['max_length']} are allowed."
    if kind == "node" and isinstance(value, dict):
        near = [n for k in value for n in get_close_matches(str(k), _NODES, 1, cutoff=0.7)]
        message += f". Did you mean {near[0]}?" if len(near) == len(value) == 1 else ""
    place = f"{key}: " if loc else ""
    return f"{where}{place}{message if message.endswith('?') else message.removesuffix('.') + '.'}"


def _written(loc: tuple) -> tuple:
    """A mistake's place as the file spells it: pydantic adds `[key]`, and a `match` node's kind before its key."""
    out: list = []
    doubled = False
    for part in loc:
        if part == "[key]" or (part == "node" and out and out[-1] in ("preceded_by", "followed_by", "from")):
            continue
        if part in _NODES and out and out[-1] == part and not doubled:
            doubled = True
            continue
        doubled = False
        out.append(part)
    return tuple(out)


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


def fields_at(loc: tuple, model: type[BaseModel] = Config) -> list[str]:
    """The keys a config block accepts.

    Args:
        loc: Where the block is, from the top.
        model: The model of the whole file.

    Returns:
        The keys; none when the block has no fixed ones.
    """
    named = False  # at a mapping of names to blocks, such as `outputs`
    for part in loc:
        if named:
            named = False
            continue
        field = next((f for n, f in model.model_fields.items() if part in (n, f.alias)), None)
        kinds = (field.annotation, *get_args(field.annotation)) if field else ()
        if of_dict := [k for k in kinds if get_origin(k) is dict]:
            kinds, named = get_args(of_dict[0]), True
        block = next((k for k in kinds if isinstance(k, type) and issubclass(k, BaseModel)), None)
        if block is None:
            return []
        model = block
    return [f.alias or name for name, f in model.model_fields.items()]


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
