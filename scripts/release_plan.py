"""What release.yml should do at this commit, as `key=value` lines for `$GITHUB_OUTPUT`.

Two PRs drive a release (GUIDELINES §8): one proposes the next release candidate, one promotes
the last candidate to stable. Merging either only changes the version in `pyproject.toml`, so a
version without a GitHub release is one to publish.
"""

import re
import subprocess
import tomllib
from dataclasses import dataclass
from pathlib import Path

FIRST_STABLE = "1.0.0"
#: Alphas and betas (`v0.0.1b3`) don't match, so they never count.
_VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)(?:rc(\d+))?")
#: Any other commit waits for one of these, then ships with it.
_RELEASABLE = re.compile(r"^(feat|fix|revert)(\(.+\))?:|^\w+(\(.+\))?!:|^BREAKING[ -]CHANGE:", re.MULTILINE)


@dataclass(frozen=True, order=True)
class Version:
    """`1.1.0` or `1.1.0rc2`, ordered as releases are: a candidate before its stable version."""

    base: tuple[int, int, int]
    rc: float  # infinity for a stable version

    @classmethod
    def parse(cls, text: str) -> "Version | None":
        """`1.1.0rc2` or `v1.1.0rc2`; None for anything else."""
        found = _VERSION.fullmatch(text.removeprefix("v"))
        if not found:
            return None
        major, minor, patch, rc = found.groups()
        return cls((int(major), int(minor), int(patch)), int(rc) if rc else float("inf"))

    @property
    def stable(self) -> bool:
        """Whether this is not a release candidate."""
        return self.rc == float("inf")

    def __str__(self) -> str:
        """As `pyproject.toml` spells it."""
        return ".".join(map(str, self.base)) + ("" if self.stable else f"rc{self.rc}")


def _run(*command: str) -> str:
    return subprocess.run(  # noqa: S603 - fixed commands, no shell
        command, check=True, capture_output=True, text=True, encoding="utf-8"
    ).stdout


def tags() -> list[Version]:
    """Every release tag, oldest version first."""
    return sorted(v for v in map(Version.parse, _run("git", "tag", "--list", "v*").split()) if v)


def next_rc(released: list[Version]) -> Version | None:
    """The candidate to propose, or None when nothing worth releasing landed since the last tag.

    Args:
        released: Every release tag, oldest first.

    Returns:
        The version the commits since the last stable tag call for, with the first free rc number.
    """
    since = f"v{released[-1]}..HEAD" if released else "HEAD"
    if not _RELEASABLE.search(_run("git", "log", "--format=%s%n%b", since)):
        return None
    stable = [v for v in released if v.stable]
    bumped = (
        _run("git-cliff", "--config", "cliff.toml", "--bumped-version", f"v{stable[-1]}..HEAD").strip()
        if stable
        else FIRST_STABLE
    )
    base = Version.parse(bumped)
    if not base:
        raise SystemExit(f"git-cliff printed {bumped!r}, not a version")
    return Version(
        base.base, max((v.rc for v in released if v.base == base.base and not v.stable), default=0) + 1
    )


def plan(version: Version, released: list[Version]) -> dict[str, str]:
    """What to publish and propose.

    Args:
        version: The one in `pyproject.toml`.
        released: Every release tag, oldest first.

    Returns:
        `version` and its `kind`; the `source` ref to build it from, empty when it must not be
        published; the `next` candidate and the version to `promote` to, each empty for none;
        and the `since` ref its release notes start after: the version before, or the first commit.
    """
    upcoming = next_rc(released)
    if version in released:
        source = f"v{version}"  # an unfinished release: build the same commit again
    elif version.stable:
        candidates = [v for v in released if v.base == version.base]
        source = f"v{candidates[-1]}" if candidates else ""
    else:
        source = "HEAD" if version == upcoming else ""  # what landed since may call for another version
    before = [v for v in released if v < version and (v.stable or not version.stable)]
    return {
        "version": str(version),
        "kind": "stable" if version.stable else "rc",
        "source": source,
        "next": str(upcoming or ""),
        "promote": str(Version(version.base, float("inf")))
        if version in released and not version.stable
        else "",
        "since": f"v{before[-1]}"
        if before
        else _run("git", "rev-list", "--max-parents=0", "HEAD").split()[-1],
    }


if __name__ == "__main__":
    project = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))["project"]
    current = Version.parse(project["version"])
    if not current:
        raise SystemExit(f"pyproject.toml has {project['version']!r}, not X.Y.Z or X.Y.ZrcN")
    print("\n".join(f"{key}={value}" for key, value in plan(current, tags()).items()))
