"""Choosing matchers: search the registries, see what is included, suggest, add and remove.

Behind `ci-doctor matchers search | list | suggest | add | remove`, and the same five as
MCP tools, so a person and their agent select matchers by the same rules.
"""

import logging
import os
import subprocess
from dataclasses import dataclass
from difflib import get_close_matches
from pathlib import Path

from ci_doctor.config.edit import read_block
from ci_doctor.config.files import ConfigFiles
from ci_doctor.config.loader import REPO_CONFIG, shared_paths
from ci_doctor.config.schemas.matchers import MatchersConfig
from ci_doctor.errors import SetupError
from ci_doctor.matchers.detect import Suggestion
from ci_doctor.matchers.detect import suggest as detect
from ci_doctor.matchers.models import DETECT, Index, Ref
from ci_doctor.matchers.registry.cache import Cache
from ci_doctor.matchers.registry.resolve import (
    Resolved,
    check_ref,
    fetch_detect,
    fetch_index,
    index_for,
    registry_dir,
    resolve,
    session,
    via,
)
from ci_doctor.matchers.registry.transports import Unreachable, transport_for

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Hit:
    """One matcher or bundle a search found.

    Attributes:
        name: Its `alias/name`, as `matchers.include` takes it.
        kind: `matcher` or `bundle`.
        tags: The matcher's tags; empty for a bundle.
        description: What it covers, in its author's words.
    """

    name: str
    kind: str
    tags: list[str]
    description: str


@dataclass(frozen=True)
class Included:
    """One matcher `matchers.include` resolves to.

    Attributes:
        matcher: Its `alias/name`.
        via: `direct`, or the top-level bundle that brought it in.
        tags: Its tags.
    """

    matcher: str
    via: str
    tags: list[str]


#: The most file names `suggest` looks at; a monorepo past it is judged by the first ones.
MAX_FILES = 200_000

REPLACES_DEFAULT = (
    "include now replaces the default official/all: only what it lists runs. "
    "Add official/all to keep every official matcher."
)


@dataclass(frozen=True)
class Skipped:
    """A ref `add` left out, and why.

    Attributes:
        ref: The `alias/name` as given.
        why: The reason, for the caller to show.
    """

    ref: str
    why: str


@dataclass(frozen=True)
class AddResult:
    """What one `add` did.

    Attributes:
        added: The refs written to `matchers.include`, in the order given.
        skipped: The refs that were already selected.
        note: Set when the file's first `include` now replaces the default `official/all`.
    """

    added: list[str]
    skipped: list[Skipped]
    note: str | None = None


@dataclass(frozen=True)
class RemoveResult:
    """What one `remove` did.

    Attributes:
        removed: The refs dropped from `matchers.include`, deduplicated, in the order given.
        note: Set when nothing was left in this file: what runs now, by default or by another config.
    """

    removed: list[str]
    note: str | None = None


def search(cfg: MatchersConfig, term: str, registry: str | None = None) -> list[Hit]:
    """Find matchers and bundles by name, description or tag.

    Args:
        cfg: The `matchers:` config block.
        term: Case-insensitive text to find; empty matches everything.
        registry: Search only this registry, or None for every configured one.

    Returns:
        The hits, registry by registry, matchers before bundles.

    Raises:
        SetupError: On an unknown registry, or an index that can't be fetched or validated.
    """
    needle = term.lower()
    seen = Resolved(cache=Cache.open(cfg))
    hits = []
    with session(cfg) as http:
        for alias in [registry] if registry else sorted(cfg.registries):
            served = index_for(cfg, alias, http, seen)
            for kind, entries in (("matcher", served.matchers), ("bundle", served.bundles)):
                for name, e in entries.items():
                    if needle in " ".join([name, e.description, *e.tags]).lower():
                        hits.append(Hit(f"{alias}/{name}", kind, e.tags, e.description))
    return hits


def included(cfg: MatchersConfig) -> list[Included]:
    """What `matchers.include` resolves to, and how each matcher got in.

    Args:
        cfg: The `matchers:` config block.

    Returns:
        One entry per matcher, in include order; empty when nothing is included.

    Raises:
        SetupError: On anything `resolve` rejects.
    """
    if not cfg.include:
        return []
    with session(cfg) as http:
        resolved = resolve(cfg, http)
    rows = []
    for key, how in resolved.matchers.items():
        ref = Ref.parse(key)
        rows.append(Included(key, how, resolved.indexes[ref.alias].matchers[ref.name].tags))
    return rows


def check_registry(cfg: MatchersConfig, alias: str, location: str, *, cached: bool = False) -> Index:
    """Read a registry's index, to prove it can be used.

    Args:
        cfg: The `matchers:` block, for its timeout and cache settings.
        alias: The registry's alias.
        location: A folder or an address, as the config would hold it.
        cached: Accept a cached copy.

    Returns:
        The validated index.

    Raises:
        SetupError: If it can't be read or doesn't validate.
    """
    with session(cfg) as http:
        return fetch_index(alias, registry_dir(alias, location), http, Cache.open(cfg) if cached else None)


def registry_owner(files: ConfigFiles, alias: str) -> Path | None:
    """The repo's file that sets a registry's address, or None when no shared file does."""
    shared = shared_paths(files.paths())
    return next((p for p in shared if alias in (read_block(p, "matchers").get("registries") or {})), None)


def save_registry(files: ConfigFiles, alias: str, location: str) -> Path:
    """Save a registry's address where it helps: the repo's file, or the user's for a folder.

    Teammates can use a URL, but not a folder on this machine.

    Args:
        files: The config read; `write_to` wins when given.
        alias: The registry's alias.
        location: Its folder or address.

    Returns:
        The file written.

    Raises:
        SetupError: If the file can't be edited.
    """
    folder = not transport_for(location).cacheable
    target = ConfigFiles(files.files, files.write_to or (None if folder else REPO_CONFIG))
    target.edit("matchers", lambda m: m.setdefault("registries", {}).update({alias: location}))
    return target.target()


def add(files: ConfigFiles, refs: list[str]) -> AddResult:
    """Add matchers or bundles to the target file's `matchers.include`.

    Args:
        files: The config read, and the file edited.
        refs: `alias/name` entries to include.

    Returns:
        What was added and what was already selected.

    Raises:
        SetupError: On a ref no configured registry serves; nothing is then written.
    """
    cfg = files.editable().matchers
    own = files.read("matchers")
    current = list(own.get("include", []))
    seen = Resolved(cache=Cache.open(cfg))
    with session(cfg) as http:
        parsed = [str(check_ref(r, cfg, http, seen)) for r in refs]
        try:
            brought_by = via(cfg, current, http)
        except SetupError as err:
            raise SetupError(
                f"Nothing was added: the include list already in {files.target()} can't be read. {err}"
            ) from None
    new: list[str] = []
    skipped = []
    for ref in parsed:
        if ref in current or ref in new:
            skipped.append(Skipped(ref, "already in include"))
        elif (bundle := brought_by.get(ref, "direct")) != "direct":
            skipped.append(Skipped(ref, f"already included via {bundle}"))
        else:
            new.append(ref)
    if not new:
        return AddResult(new, skipped)
    files.edit("matchers", lambda m: m.__setitem__("include", [*current, *new]))
    return AddResult(new, skipped, None if "include" in own else REPLACES_DEFAULT)


def remove(files: ConfigFiles, refs: list[str]) -> RemoveResult:
    """Drop entries from the target file's `matchers.include`, and the list itself once it is empty.

    An empty list would select no matcher at all, which every other command refuses.

    Args:
        files: The config read, and the file edited.
        refs: `alias/name` entries to drop.

    Returns:
        What was removed, and what runs now when that was everything.

    Raises:
        SetupError: If a ref is not in the file's own include, naming the bundle
            that brings it when one does; nothing is then written.
    """
    current = list(files.read("matchers").get("include", []))
    if missing := [r for r in refs if r not in current]:
        raise _not_included(missing[0], files, current)
    kept, removed = [r for r in current if r not in refs], list(dict.fromkeys(refs))
    if kept:
        files.edit("matchers", lambda m: m.__setitem__("include", kept))
        return RemoveResult(removed)
    files.edit("matchers", lambda m: m.pop("include"))
    runs = ", ".join(files.editable().matchers.include) or "nothing"
    return RemoveResult(removed, f"That was the last entry in this file. What runs now: {runs}.")


def _not_included(ref: str, files: ConfigFiles, include: list[str]) -> SetupError:
    """The error for removing a ref the file does not list, naming the bundle that brings it.

    Args:
        ref: The ref as given.
        files: The config read, and the file edited.
        include: The file's own `matchers.include`.

    Returns:
        The error, for the caller to raise.
    """
    cfg, target = files.editable().matchers, files.target()
    try:
        with session(cfg) as http:
            bundle = via(cfg, include, http).get(ref, "direct")
    except SetupError:  # a typo needs no registry to be explained
        bundle = "direct"
    if bundle != "direct":
        return SetupError(
            f"{ref} comes from {bundle}. Remove that, or drop only {ref} by listing its outputs under "
            f"`matchers.exclude` in {target}."
        )
    if ref in cfg.include:
        return SetupError(
            f"{ref} is included by default or by another config, not by {target}, so it can't be removed there. "
            "To replace it, add what you want with `ci-doctor matchers add <registry>/<name>`."
        )
    near = [r for r in include if r.endswith(f"/{ref}")] or get_close_matches(ref, include, n=1, cutoff=0.8)
    hint = f"Did you mean {near[0]}?" if near else f"It lists: {', '.join(include) or 'nothing'}."
    return SetupError(f"{ref} is not in the include list of {target}. {hint}")


def suggest(cfg: MatchersConfig, root: Path) -> list[Suggestion]:
    """The bundles a repo needs, from every registry that publishes `detect.yaml`.

    Args:
        cfg: The `matchers:` config block.
        root: The repo.

    Returns:
        Suggestions as `alias/name`, limited to bundles each registry serves.

    Raises:
        SetupError: On a missing `root`, an index that can't be fetched, or an index or `detect.yaml`
            that isn't valid.
    """
    if not root.is_dir():
        raise SetupError(f"there is no folder {root}.")
    paths = repo_files(root)
    seen = Resolved(cache=Cache.open(cfg))
    out = []
    with session(cfg) as http:
        for alias in sorted(cfg.registries):
            index = index_for(cfg, alias, http, seen)
            try:
                rules = fetch_detect(alias, seen.locations[alias], http, seen.cache)
            except Unreachable as err:  # its index was read, from the cache then: still worth listing
                log.warning(f"registry {alias!r}: nothing suggested, its {DETECT} can't be read. {err}")
                rules = None
            found = detect(rules, paths) if rules else []
            out += [
                Suggestion(f"{alias}/{s.bundle}", s.why, s.files) for s in found if s.bundle in index.bundles
            ]
    return out


def repo_files(root: Path) -> list[str]:
    """The repo's file names: git's tracked and untracked ones, minus what it ignores.

    Outside git, every file under `root` but `.git`. No excludes of our own: a committed
    `node_modules/` counts.

    Args:
        root: The repo.

    Returns:
        Relative POSIX paths, at most `MAX_FILES`.
    """
    try:
        proc = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],  # noqa: S607
            cwd=root,
            capture_output=True,
            check=True,
            timeout=30,
        )
        return proc.stdout.decode(errors="replace").split("\0")[:-1][:MAX_FILES]
    except (OSError, subprocess.SubprocessError):  # no git, or not a repo
        return _walk(root)


def _walk(root: Path) -> list[str]:
    found: list[str] = []
    for directory, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d != ".git"]
        found += (Path(directory, n).relative_to(root).as_posix() for n in names)
        if len(found) >= MAX_FILES:
            break
    return found[:MAX_FILES]
