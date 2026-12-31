"""`scripts/release_plan.py` against real git histories: which version is next, and what gets published."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from release_plan import Version, plan, tags  # noqa: E402

pytestmark = pytest.mark.skipif(not shutil.which("git-cliff"), reason="needs git-cliff on PATH (`uv run`)")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """An empty repo with our git-cliff config; call it with commit messages, `tag:` ones tag."""
    monkeypatch.chdir(tmp_path)
    for name in ("GIT_AUTHOR", "GIT_COMMITTER"):
        monkeypatch.setenv(f"{name}_NAME", "t")
        monkeypatch.setenv(f"{name}_EMAIL", "t@example.com")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "none"))
    shutil.copy(ROOT / "cliff.toml", tmp_path)

    def history(*steps: str) -> None:
        for step in steps:
            if step.startswith("tag:"):
                _git("tag", step.removeprefix("tag:"))
            else:
                _git("commit", "--allow-empty", "-m", step)

    _git("init", "-b", "master")
    return history


def _git(*args: str) -> None:
    subprocess.run(["git", *args], check=True, capture_output=True)  # noqa: S607 - git off PATH is the point


def _plan(version: str) -> dict[str, str]:
    current = Version.parse(version)
    assert current
    return plan(current, tags())


def _stable_beside_master(rc: str, stable: str) -> None:
    """Tag a stable release the way release.yml does: on a commit next to master."""
    _git("checkout", "--detach", rc)
    _git("commit", "--allow-empty", "-m", f"chore(release): {stable}")
    _git("tag", f"v{stable}")
    _git("checkout", "master")


def test_the_first_cycle_continues_the_candidates_for_1_0_0(repo):
    """Alphas and betas don't count, and there is no stable version to compute from."""
    repo("feat: a", "tag:v0.0.1b3", "feat: b", "tag:v1.0.0rc4", "fix: c")
    assert _plan("1.0.0rc4")["next"] == "1.0.0rc5"


def test_the_base_follows_the_commits_and_the_counter_restarts(repo):
    """Fix, feature, breaking change: each moves the base at most once, from the last stable tag."""
    repo("feat: a", "tag:v1.0.0rc5")
    _stable_beside_master("v1.0.0rc5", "1.0.0")
    repo("fix: b")
    assert _plan("1.0.0")["next"] == "1.0.1rc1"
    repo("tag:v1.0.1rc1", "feat: c")
    assert _plan("1.0.1rc1")["next"] == "1.1.0rc1"
    repo("tag:v1.1.0rc1", "fix: d")
    assert _plan("1.1.0rc1")["next"] == "1.1.0rc2"
    repo("tag:v1.1.0rc2", "refactor!: e")
    assert _plan("1.1.0rc2")["next"] == "2.0.0rc1"


def test_commits_after_the_candidate_count_for_the_next_version(repo):
    """The stable tag is not on master, so what landed after its candidate must not get lost."""
    repo("feat: a", "tag:v1.0.0rc1", "feat: landed after the candidate")
    _stable_beside_master("v1.0.0rc1", "1.0.0")
    assert _plan("1.0.0")["next"] == "1.1.0rc1"


def test_a_revert_calls_for_a_new_candidate(repo):
    """Else the only way forward is to promote the candidate that still has the bad change."""
    repo("feat: a", "tag:v1.0.0rc1", "revert: feat a")
    assert _plan("1.0.0rc1")["next"] == "1.0.0rc2"
    repo("tag:v1.0.0rc2")
    _stable_beside_master("v1.0.0rc2", "1.0.0")
    repo("revert: b")
    assert _plan("1.0.0")["next"] == "1.0.1rc1"


@pytest.mark.parametrize("message", ["docs: a", "chore: a", "build(deps): a", "chore(release): 1.0.0rc1"])
def test_nothing_to_release_proposes_nothing(repo, message):
    """Such a commit ships with the next feature or fix."""
    repo("feat: a", "tag:v1.0.0rc1", message)
    assert _plan("1.0.0rc1")["next"] == ""


def test_a_merged_candidate_is_published_from_this_commit(repo):
    """The version in pyproject.toml has no tag yet and is the one the commits call for."""
    repo("feat: a", "tag:v1.0.0rc1", "fix: b", "chore(release): 1.0.0rc2")
    found = _plan("1.0.0rc2")
    assert (found["kind"], found["source"], found["since"], found["promote"]) == (
        "rc",
        "HEAD",
        "v1.0.0rc1",
        "",
    )


def test_a_candidate_the_commits_outgrew_is_not_published(repo):
    """A breaking change landed just before the merge: propose the right version instead."""
    repo("feat: a", "tag:v1.0.0rc1")
    _stable_beside_master("v1.0.0rc1", "1.0.0")
    repo("fix: b", "feat!: c", "chore(release): 1.0.1rc1")
    found = _plan("1.0.1rc1")
    assert (found["source"], found["next"]) == ("", "2.0.0rc1")


def test_stable_is_built_from_its_newest_candidate_not_master(repo):
    """Commits after the candidate stay out."""
    repo("feat: a", "tag:v1.0.0rc9", "fix: b", "tag:v1.0.0rc10", "feat: c", "chore(release): 1.0.0")
    found = _plan("1.0.0")
    assert (found["kind"], found["source"]) == ("stable", "v1.0.0rc10")


def test_release_notes_have_a_start_even_for_the_first_stable_version(repo):
    """git-cliff refuses a lone ref, so with no version before it the notes start at the first commit."""
    repo("chore: first", "feat: a", "tag:v1.0.0rc1", "chore(release): 1.0.0")
    found = _plan("1.0.0")
    notes = subprocess.run(
        ["git-cliff", "--config", "cliff.toml", f"{found['since']}..{found['source']}"],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    )
    assert "- a" in notes.stdout


def test_a_revert_is_not_announced_as_something_new(repo):
    """The notes leave the type out, so under "Other" it would read as added."""
    repo("feat: a", "tag:v1.0.0rc1", "revert: a")
    notes = subprocess.run(
        ["git-cliff", "--config", "cliff.toml", "v1.0.0rc1..HEAD"],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    )
    assert "### Reverts\n\n- a" in notes.stdout


def test_stable_without_a_candidate_is_not_published(repo):
    """Someone wrote the version by hand."""
    repo("feat: a", "tag:v1.0.0rc1", "chore: b")
    assert _plan("2.0.0")["source"] == ""


def test_an_unfinished_release_is_built_from_its_own_tag(repo):
    """A run that failed after the tag was pushed: the next one must not bump again."""
    repo("feat: a", "tag:v1.0.0rc1", "fix: b")
    found = _plan("1.0.0rc1")
    assert (found["source"], found["promote"]) == ("v1.0.0rc1", "1.0.0")
