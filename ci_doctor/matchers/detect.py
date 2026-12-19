"""Which bundles a repo needs, judged by the names of its files. No file is read."""

import fnmatch
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath

from ci_doctor.matchers.models import Detect

#: Suggested for every repo: make, git, network, disk, OOM.
ALWAYS = "any"


@dataclass(frozen=True)
class Suggestion:
    """One bundle a repo needs.

    Attributes:
        bundle: Its name, or `alias/name` once the service qualifies it.
        why: The evidence: "go.mod, 214 .go files", or "always".
        files: How many files its extensions matched; 0 for a marker, implied or `any`.
    """

    bundle: str
    why: str
    files: int = 0


def suggest(rules: Detect, paths: Iterable[str]) -> list[Suggestion]:
    """The bundles whose rules any of `paths` matches, then what they imply, then `any`.

    Args:
        rules: A registry's `detect.yaml`.
        paths: The repo's files, relative POSIX paths.

    Returns:
        One suggestion per bundle, in `detect.yaml` order.
    """
    markers, counts = _scan(rules, paths)
    detected = [b for b in rules.bundles if b in markers or b in counts]
    found = {b: _why(markers.get(b), counts.get(b, Counter())) for b in detected}
    for bundle in detected:
        for implied in rules.bundles[bundle].implies:
            found.setdefault(implied, f"implied by {bundle}")
    found.setdefault(ALWAYS, "always")
    return [Suggestion(b, why, counts.get(b, Counter()).total()) for b, why in found.items()]


def share(suggestions: Sequence[Suggestion]) -> str:
    """The repo at a glance: `python 72% · js 20% · container · any`.

    Bundles with files come first, by their share of all matched files; the rest follow by
    name, in their order. A share under 1% shows as `<1%`, never as nothing.

    Args:
        suggestions: What `suggest` found, qualified or not.

    Returns:
        The line, without a label.
    """
    total = sum(s.files for s in suggestions)
    ranked = sorted((s for s in suggestions if s.files), key=lambda s: -s.files)
    parts = [f"{_name(s)} {_percent(s.files / total)}" for s in ranked]
    return " · ".join(parts + [_name(s) for s in suggestions if not s.files])


def _name(suggestion: Suggestion) -> str:
    return suggestion.bundle.rsplit("/", 1)[-1]


def _percent(fraction: float) -> str:
    return f"{round(fraction * 100)}%" if fraction >= 0.005 else "<1%"


def _scan(rules: Detect, paths: Iterable[str]) -> tuple[dict[str, str], dict[str, Counter[str]]]:
    """Each bundle's first marker file, and its files counted by suffix."""
    by_suffix: dict[str, list[str]] = {}
    for bundle, rule in rules.bundles.items():
        for ext in rule.extensions:
            by_suffix.setdefault(ext, []).append(bundle)
    globs = {
        b: re.compile("|".join(map(fnmatch.translate, r.files))) for b, r in rules.bundles.items() if r.files
    }
    markers: dict[str, str] = {}
    counts: dict[str, Counter[str]] = defaultdict(Counter)
    for path in paths:
        name = PurePosixPath(path).name
        suffix = PurePosixPath(name).suffix.lower()
        for bundle in by_suffix.get(suffix, ()):
            counts[bundle][suffix] += 1
        for bundle, glob in globs.items():
            if bundle not in markers and glob.match(name):
                markers[bundle] = name
    return markers, counts


def _why(marker: str | None, counts: Counter[str]) -> str:
    """Evidence like `go.mod, 214 .go files`: the first marker file found, then the files by suffix."""
    files = f"{counts.total()} {'/'.join(sorted(counts))} files" if counts else ""
    return ", ".join(part for part in (marker, files) if part)
