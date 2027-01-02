"""The author's side of a registry: building and checking its `index.yaml`.

The index is generated, committed, and checked in the registry's CI (`--check`),
so it never ships stale. So is one bundle per ecosystem folder
(`bundles/<ecosystem>.yaml`, everything under `matchers/<ecosystem>/`), so a new
matcher can't be left out of its bundle; curated bundles (`all`, a team's pick)
stay hand-written and may not take an ecosystem's name. Generation is deterministic — sorted entries, one block
each — so two PRs touching different matchers merge cleanly, and a conflict is
fixed by rerunning the command. A hand-written `detect.yaml`, if there is one, is checked
against the bundles, so a new ecosystem can't ship without a rule to suggest it.
"""

import hashlib
import re
from difflib import get_close_matches
from pathlib import Path

import yaml
from pydantic import ValidationError

from ci_doctor.config.explain import NAME_RULE
from ci_doctor.config.schemas.matchers import BARE_ID
from ci_doctor.engine import Spec
from ci_doctor.errors import SetupError
from ci_doctor.lib.files import ENCODING, atomic_write
from ci_doctor.matchers.detect import ALWAYS
from ci_doctor.matchers.models import (
    BUNDLE_GLOB,
    DETECT,
    GENERATED,
    GENERATED_PREFIX,
    INDEX,
    MAX_BUNDLE_DEPTH,
    MAX_INDEX_ENTRIES,
    Bundle,
    Detect,
    Index,
)
from ci_doctor.matchers.registry.resolve import FILE_CAP
from ci_doctor.matchers.validate import load_bundle, load_matcher, load_yaml, matcher_files, mistakes


class _IndexDumper(yaml.SafeDumper):
    """Block mappings, one entry per block; tag lists inline (`[python, test]`)."""


_IndexDumper.add_representer(
    list, lambda dumper, data: dumper.represent_sequence("tag:yaml.org,2002:seq", data, flow_style=True)
)


def _entry(root: Path, path: Path, description: str) -> dict:
    """One index entry for a file: where it is and what it says it is.

    Args:
        root: The registry directory.
        path: The file.
        description: Its description.

    Returns:
        The entry, in index key order.
    """
    return {
        "path": path.relative_to(root).as_posix(),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "description": description,
    }


def _matcher_entry(root: Path, path: Path, m: Spec) -> dict:
    """A matcher's index entry: what a client needs to choose and skip it without fetching it.

    Args:
        root: The registry directory.
        path: Its `matcher.yaml`.
        m: The loaded matcher.

    Returns:
        The entry, in index key order.
    """
    entry = _entry(root, path, m.description) | {
        "schema": m.schema_version,
        "tags": list(m.tags),
        "ecosystem": path.parent.parent.name,
    }
    if m.outputs is not None:
        entry["outputs"] = list(m.outputs)
    return entry


def _generated(ecosystems: dict[str, list[str]]) -> dict[str, str]:
    """One bundle per ecosystem folder, as the text `registry index` writes.

    Args:
        ecosystems: Each ecosystem folder's matcher names.

    Returns:
        `bundles/<ecosystem>.yaml` text, by ecosystem.
    """
    out = {}
    for eco, names in sorted(ecosystems.items()):
        doc = {"id": eco, "description": f"Every matcher in the {eco} ecosystem.", "include": sorted(names)}
        body = yaml.dump(doc, Dumper=_IndexDumper, sort_keys=False, default_flow_style=False, width=4096)
        out[eco] = GENERATED.format(ecosystem=eco) + "\n" + body
    return out


def _bundle_problems(bundles: dict[str, Bundle], matchers: set[str]) -> list[str]:
    """Unknown names, cycles and over-deep nesting across a registry's bundles.

    Args:
        bundles: Every bundle by name.
        matchers: Every matcher name.

    Returns:
        One message per problem.
    """
    known = bundles.keys() | matchers
    problems = [
        f"bundle {b.id!r} includes {name!r}, which is no matcher or bundle in this registry."
        + (f" Did you mean {near[0]}?" if (near := get_close_matches(name, known, 1, cutoff=0.7)) else "")
        for b in bundles.values()
        for name in sorted(set(b.include) - known)
    ]
    return problems + _nesting_problems(bundles)


def _nesting_problems(bundles: dict[str, Bundle]) -> list[str]:
    """Cycles and over-deep nesting across a registry's bundles.

    Args:
        bundles: Every bundle by name.

    Returns:
        One message per bundle nested over `MAX_BUNDLE_DEPTH`, or the first cycle
        found (depth is meaningless past it, so the walk stops there).
    """
    problems = []
    depth: dict[str, int] = {}

    def walk(name: str, stack: tuple[str, ...]) -> int:
        if name in stack:
            raise SetupError(f"bundle cycle: {' -> '.join((*stack, name))}")
        if name not in depth:
            subs = [n for n in bundles[name].include if n in bundles]
            depth[name] = 1 + max((walk(n, (*stack, name)) for n in subs), default=0)
        return depth[name]

    for name in sorted(bundles):
        try:
            if walk(name, ()) > MAX_BUNDLE_DEPTH:
                problems.append(f"bundle {name!r} nests {depth[name]} deep, over {MAX_BUNDLE_DEPTH}")
        except SetupError as err:
            problems.append(str(err))
            break
    return problems


def _is_generated(path: Path) -> bool:
    """Whether `registry index` wrote this bundle file."""
    return path.read_bytes().startswith(GENERATED_PREFIX.encode())


def _load_matchers(root: Path, problems: list[str]) -> tuple[dict[str, dict], dict[str, list[str]]]:
    """Every matcher's index entry, and each ecosystem folder's matcher names.

    Args:
        root: The registry directory.
        problems: Collects every file that fails, and duplicate names.

    Returns:
        Index entries by name, and names by ecosystem.
    """
    matchers: dict[str, dict] = {}
    ecosystems: dict[str, list[str]] = {}
    for path in matcher_files(root):
        try:
            m = load_matcher(path, author=True)
        except SetupError as err:
            problems.append(str(err))
            continue
        if m.id in matchers:
            problems.append(f"{path}: matcher name {m.id!r} is used twice")
        matchers[m.id] = _matcher_entry(root, path, m)
        ecosystems.setdefault(path.parent.parent.name, []).append(m.id)
    return matchers, ecosystems


def _generated_bundles(
    generated: dict[str, str], matchers: dict[str, dict], problems: list[str]
) -> tuple[dict[str, Bundle], dict[str, dict]]:
    """The ecosystem bundles this run generates, and their index entries.

    Args:
        generated: Each ecosystem bundle's text.
        matchers: Matcher entries by name, to catch an ecosystem named like a matcher.
        problems: Collects such clashes.

    Returns:
        Bundles and index entries, by ecosystem.
    """
    bundles, entries = {}, {}
    for eco, text in generated.items():
        if eco in matchers:
            problems.append(f"ecosystem {eco!r} has the same name as a matcher")
        try:
            bundles[eco] = Bundle.model_validate(yaml.safe_load(text))
        except ValidationError as err:
            named = re.fullmatch(BARE_ID, eco)
            why = mistakes(err, Bundle, f"bundles/{eco}.yaml")
            problems.append(why if named else f"matchers/{eco}/: an ecosystem folder name {NAME_RULE}.")
            continue
        entries[eco] = {
            "path": f"bundles/{eco}.yaml",
            "sha256": hashlib.sha256(text.encode()).hexdigest(),
            "description": bundles[eco].description,
        }
    return bundles, entries


def _load_bundles(
    root: Path, generated: dict[str, str], matchers: dict[str, dict], problems: list[str]
) -> dict[str, tuple[Bundle, dict]]:
    """The hand-written bundles: every bundle file `registry index` did not generate.

    Args:
        root: The registry directory.
        generated: The ecosystem bundles, whose names a hand-written file may not take.
        matchers: Matcher entries by name.
        problems: Collects every file that fails, and names already taken by a matcher.

    Returns:
        Each bundle and its index entry, by name.
    """
    out = {}
    for path in sorted(root.glob(BUNDLE_GLOB)):
        if _is_generated(path):
            continue  # rewritten from its folder, or stale and deleted on write
        if path.stem in generated:
            problems.append(
                f"{path}: {path.stem!r} is an ecosystem, whose bundle is generated; rename this one"
            )
            continue
        try:
            b = load_bundle(path, author=True)
        except SetupError as err:
            problems.append(str(err))
            continue
        if b.id in matchers:
            problems.append(f"{path}: name {b.id!r} is already a matcher")
        out[b.id] = (b, _entry(root, path, b.description))
    return out


def _detect_problems(root: Path, bundles: dict[str, Bundle], generated: dict[str, str]) -> list[str]:
    """Check `detect.yaml` against the registry: real bundle names, and a rule per ecosystem.

    Args:
        root: The registry directory.
        bundles: Every bundle, generated and hand-written.
        generated: The ecosystem bundles.

    Returns:
        One line per problem; none when the registry has no `detect.yaml`.
    """
    path = root / DETECT
    if not path.is_file():
        return []
    try:
        rules = Detect.model_validate(load_yaml(path))  # as strictly as a user's ci-doctor does
    except SetupError as err:
        return [str(err)]
    except ValidationError as err:
        return [mistakes(err, Detect, DETECT)]
    named = set(rules.bundles) | {n for r in rules.bundles.values() for n in r.implies}
    problems = [f"{DETECT}: {n!r} is not a bundle in this registry" for n in sorted(named - bundles.keys())]
    unruled = sorted(generated.keys() - rules.bundles.keys() - {ALWAYS})
    return problems + [f"{DETECT}: ecosystem {e!r} has no rule, so it is never suggested" for e in unruled]


def build_index(root: Path) -> tuple[str, Index, dict[str, str]]:
    """Validate every matcher and bundle in a registry and render its `index.yaml`.

    Args:
        root: The registry directory.

    Returns:
        The index text, the index it parses back to, and each generated ecosystem
        bundle's text by ecosystem. The same tree always gives the same bytes.

    Raises:
        SetupError: Listing every file or cross-file rule that fails.
    """
    problems: list[str] = []
    matchers, ecosystems = _load_matchers(root, problems)
    generated = _generated(ecosystems)
    bundles, bundle_entries = _generated_bundles(generated, matchers, problems)
    for name, (b, entry) in _load_bundles(root, generated, matchers, problems).items():
        bundles[name], bundle_entries[name] = b, entry

    problems += _bundle_problems(bundles, set(matchers))
    problems += _detect_problems(root, bundles, generated)
    written = [e["path"] for e in matchers.values()]
    written += [e["path"] for name, e in bundle_entries.items() if name not in generated]
    problems += [
        f"{path}: {size} bytes, over the {FILE_CAP} that ci-doctor downloads."
        for path in written
        if (size := (root / path).stat().st_size) > FILE_CAP
    ]
    if (n := len(matchers) + len(bundle_entries)) > MAX_INDEX_ENTRIES:
        problems.append(f"{n} matchers and bundles, over {MAX_INDEX_ENTRIES}. Split the registry in two.")
    if problems:
        raise SetupError("registry is invalid:\n  " + "\n  ".join(problems))

    doc = {
        "schema": 1,
        "matchers": dict(sorted(matchers.items())),
        "bundles": dict(sorted(bundle_entries.items())),
    }
    index = Index.model_validate(doc)  # what we write, ci-doctor must be able to read back
    text = yaml.dump(doc, Dumper=_IndexDumper, sort_keys=False, default_flow_style=False, width=4096)
    return text, index, generated


def _stale_generated(root: Path, generated: dict[str, str]) -> list[Path]:
    """Generated bundles whose ecosystem folder is gone.

    Args:
        root: The registry directory.
        generated: The bundles this run generates, by ecosystem.

    Returns:
        Their paths.
    """
    return [p for p in sorted(root.glob(BUNDLE_GLOB)) if p.stem not in generated and _is_generated(p)]


def write_index(root: Path, *, check: bool = False) -> int:
    """Write `index.yaml` and the ecosystem bundles, or with `check` verify they are current.

    Args:
        root: The registry directory.
        check: Compare instead of writing.

    Returns:
        The number of entries in the index.

    Raises:
        SetupError: If the registry is invalid, or `check` finds a file stale.
    """
    text, index, generated = build_index(root)
    files = {root / INDEX: text} | {root / "bundles" / f"{eco}.yaml": body for eco, body in generated.items()}
    stale = _stale_generated(root, generated)
    if check:
        out_of_date = [
            p for p, body in files.items() if not p.is_file() or p.read_text(encoding=ENCODING) != body
        ]
        if out_of_date or stale:
            names = ", ".join(p.relative_to(root).as_posix() for p in [*out_of_date, *stale])
            raise SetupError(f"out of date: {names}. Run `ci-doctor registry index {root}`")
    else:
        (root / "bundles").mkdir(exist_ok=True)
        for path, body in files.items():
            atomic_write(path, body)
        for path in stale:
            path.unlink()
    return len(index.matchers) + len(index.bundles)
