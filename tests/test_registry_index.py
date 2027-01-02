"""`ci-doctor registry index`: a deterministic index, `--check`, and the cross-file rules."""

import shutil
import stat
import sys
from pathlib import Path

import pytest
import yaml

from ci_doctor.errors import SetupError
from ci_doctor.matchers.registry.index import build_index, write_index
from ci_doctor.matchers.registry.resolve import FILE_CAP
from tests import support
from tests.support import invoke

PYTEST = "matchers/python/pytest/matcher.yaml"


@pytest.fixture
def registry(tmp_path):
    """A freshly written two-matcher registry, free to edit."""
    return support.py_registry(tmp_path / "registry")


def _bundle(root: Path, name: str, include: list[str]) -> None:
    """Write `bundles/<name>.yaml`."""
    body = {"id": name, "description": f"The {name} bundle, for index tests.", "include": include}
    (root / "bundles" / f"{name}.yaml").write_text(yaml.safe_dump(body))


def _main(*argv) -> int:
    """Run the command and return its exit code."""
    return invoke(*argv).exit_code


def test_the_index_is_deterministic(registry):
    """Same tree, same bytes: the property that makes merge conflicts a rerun."""
    assert build_index(registry) == build_index(registry)
    assert build_index(registry)[0] == (registry / "index.yaml").read_text()


def test_check_fails_on_a_stale_index_and_write_fixes_it(registry):
    """Editing a matcher without regenerating is caught; regenerating fixes it."""
    path = registry / PYTEST
    path.write_text(path.read_text().replace("short summary.", "short test summary line."))
    with pytest.raises(SetupError, match="out of date: index.yaml"):
        write_index(registry, check=True)
    write_index(registry)
    write_index(registry, check=True)


def test_the_cli_exits_one_on_a_stale_index_and_zero_when_current(registry):
    """The registry's CI step goes red on a stale index (invariant #3's one exception)."""
    assert _main("registry", "index", str(registry), "--check") == 0
    (registry / "index.yaml").write_text("schema: 1\n")
    assert _main("registry", "index", str(registry), "--check") == 1


@pytest.mark.parametrize(
    ("setup", "why"),
    [
        (lambda r: _bundle(r, "pytest", ["python_traceback"]), "already a matcher"),
        (lambda r: _bundle(r, "go", ["go_test"]), "bundle 'go' includes 'go_test', which is no matcher"),
        (lambda r: _bundle(r, "go", ["pytst"]), "Did you mean pytest"),
        (lambda r: (r / "bundles/go.yaml").write_bytes(b"\xe9"), "go.yaml: not UTF-8 text"),
        (lambda r: (r / "detect.yaml").write_bytes(b"\xe9"), "detect.yaml: not UTF-8 text"),
        # What a user's ci-doctor refuses, `registry index` must not publish.
        (lambda r: (r / "detect.yaml").write_text("schema: 1\nbundles: &a {}\n"), "anchors and aliases"),
        (
            lambda r: (r / PYTEST).write_text((r / PYTEST).read_text() + "#" * FILE_CAP),
            f"{PYTEST}: .* over the {FILE_CAP}",
        ),
        (
            lambda r: _bundle(r, "curated", ["pytest", "all"]) or _bundle(r, "all", ["curated"]),
            "bundle cycle",
        ),
        (
            lambda r: [_bundle(r, f"b{i}", [f"b{i + 1}"]) for i in range(5)] + [_bundle(r, "b5", ["pytest"])],
            "nests 6 deep, over 5",
        ),
        (
            lambda r: (r / PYTEST).write_text((r / PYTEST).read_text().replace("FAILURES", r"(F)\1")),
            "not valid RE2",
        ),
        (
            lambda r: (r / PYTEST).write_text((r / PYTEST).read_text().replace("id: pytest", "id: pytest_x")),
            "must equal its directory name",
        ),
    ],
)
def test_an_invalid_registry_is_rejected(registry, setup, why):
    """Every cross-file rule, and a broken file, stop the index from being written."""
    setup(registry)
    with pytest.raises(SetupError, match=why):
        build_index(registry)


def test_a_matcher_name_cannot_be_used_twice(registry):
    """Names are unique across the registry, whatever ecosystem directory they sit in."""
    shutil.copytree(registry / "matchers/python/pytest", registry / "matchers/js/pytest")
    copy = registry / "matchers/js/pytest/matcher.yaml"
    copy.write_text(copy.read_text().replace("[python, test]", "[js, test]"))
    with pytest.raises(SetupError, match="used twice"):
        build_index(registry)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no POSIX file modes or umask")
def test_rewriting_the_index_keeps_its_mode(registry):
    """The committed index is 0644, not the temp file's 0600."""
    index = registry / "index.yaml"
    index.chmod(0o644)
    write_index(registry)
    assert stat.S_IMODE(index.stat().st_mode) == 0o644


def test_a_hand_written_bundle_may_not_take_an_ecosystems_name(registry):
    """`bundles/python.yaml` belongs to the generated ecosystem bundle; overwriting a curated one would lose it."""
    _bundle(registry, "python", ["pytest"])
    with pytest.raises(SetupError, match="'python' is an ecosystem, whose bundle is generated"):
        build_index(registry)


def test_an_ecosystem_folder_with_an_invalid_name_is_a_problem_not_a_crash(registry):
    """The folder becomes a bundle name, so it is held to the same rule, and reported with the rest."""
    shutil.move(registry / "matchers/python", registry / "matchers/py-thon")
    with pytest.raises(SetupError, match="matchers/py-thon/: an ecosystem folder name must be lowercase"):
        build_index(registry)
