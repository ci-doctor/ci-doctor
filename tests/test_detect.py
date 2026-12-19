"""Bundle suggestions: `detect.yaml` rules against a repo's file names."""

import json
import subprocess

import pytest
import yaml

from ci_doctor.config.schemas.matchers import MatchersConfig
from ci_doctor.errors import SetupError
from ci_doctor.matchers.detect import share, suggest
from ci_doctor.matchers.models import Detect
from ci_doctor.matchers.registry.index import write_index
from ci_doctor.service import matchers
from tests.support import invoke, py_registry

RULES = Detect.model_validate(
    {
        "schema": 1,
        "bundles": {
            "python": {"extensions": [".py"], "files": ["pyproject.toml", "poetry.lock"]},
            "js": {"extensions": [".ts", ".JS"], "files": ["package.json", "yarn.lock"]},
            "go": {"extensions": [".go"], "files": ["go.mod"]},
            "jvm": {"extensions": [".java"]},
            "android": {"files": ["AndroidManifest.xml"], "implies": ["jvm"]},
            "container": {"files": ["Dockerfile", "Dockerfile.*"]},
        },
    }
)


def _found(*paths):
    return {s.bundle: s.why for s in suggest(RULES, paths)}


@pytest.mark.parametrize(
    ("paths", "bundles"),
    [
        ((), ["any"]),
        (("pyproject.toml",), ["python", "any"]),
        (("web/app.ts", "svc/go.mod"), ["js", "go", "any"]),
        (("Dockerfile.ci",), ["container", "any"]),
        (("app/src/main/AndroidManifest.xml",), ["android", "jvm", "any"]),
        (("poetry.lock",), ["python", "any"]),  # a lock file names its own ecosystem, never js
        (("lib/x.JS",), ["js", "any"]),  # extensions are case-insensitive
    ],
)
def test_a_bundle_is_suggested_when_any_file_matches(paths, bundles):
    """No threshold: one matching file is enough, implies follow, and `any` always comes."""
    assert list(_found(*paths)) == bundles


def test_the_evidence_names_the_marker_and_counts_the_files():
    """`go.mod, 2 .go files`: what a person checks before trusting the suggestion."""
    found = _found("go.mod", "a.go", "b/c.go", "Dockerfile")
    assert found["go"] == "go.mod, 2 .go files"
    assert found["container"] == "Dockerfile"
    assert found["any"] == "always"


def test_the_share_ranks_languages_and_lists_marker_bundles():
    """Bundles with files first, by their share of matched files; marker-only ones after, unranked."""
    found = suggest(RULES, ("a.py", "b.py", "c.py", "web/app.ts", "Dockerfile"))
    assert [s.files for s in found] == [3, 1, 0, 0]
    assert share(found) == "python 75% · js 25% · container · any"


def test_a_repo_with_only_markers_has_no_percentages():
    """A lone Dockerfile: names only, no division by zero."""
    assert share(suggest(RULES, ("Dockerfile",))) == "container · any"


def test_a_tiny_share_is_not_rounded_to_nothing():
    """One file in 300 still shows up as present."""
    found = suggest(RULES, (*(f"{i}.py" for i in range(299)), "x.go"))
    assert share(found) == "python 100% · go <1% · any"


def test_a_rule_must_match_something():
    """An entry with neither extensions nor files can never fire: a typo, so it fails."""
    with pytest.raises(ValueError, match="needs extensions or files"):
        Detect.model_validate({"schema": 1, "bundles": {"go": {"implies": ["c"]}}})


@pytest.fixture
def registry(tmp_path):
    """The `fx` test registry (ecosystem `python`, bundles `python` and `all`) with a `detect.yaml`."""
    root = py_registry(tmp_path / "registry")
    (root / "detect.yaml").write_text(
        yaml.safe_dump(
            {"schema": 1, "bundles": {"python": {"extensions": [".py"], "files": ["pyproject.toml"]}}}
        )
    )
    return root


def _cfg(root):
    return MatchersConfig(registries={"fx": str(root)}, include=["fx/all"], cache=False)


def test_suggest_lists_what_the_registry_serves_and_honours_gitignore(registry, tmp_path):
    """Qualified by alias, only bundles the registry serves (no `any` here), never an ignored file."""
    repo = tmp_path / "repo"
    (repo / "venv").mkdir(parents=True)
    (repo / "venv" / "x.py").write_text("")
    (repo / ".gitignore").write_text("venv/\n")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)  # noqa: S607
    assert matchers.suggest(_cfg(registry), repo) == []
    (repo / "main.py").write_text("")
    assert [(s.bundle, s.why) for s in matchers.suggest(_cfg(registry), repo)] == [
        ("fx/python", "1 .py files")
    ]


def test_suggest_outside_git_walks_the_tree(registry, tmp_path):
    """No git repo: every file under the root counts, but `.git`."""
    (tmp_path / "repo" / "src").mkdir(parents=True)
    (tmp_path / "repo" / "src" / "pyproject.toml").write_text("")
    assert [s.bundle for s in matchers.suggest(_cfg(registry), tmp_path / "repo")] == ["fx/python"]


def test_a_registry_without_detect_yaml_suggests_nothing(tmp_path):
    """Custom registries need not publish rules."""
    root = py_registry(tmp_path / "registry")
    (tmp_path / "main.py").write_text("")
    assert matchers.suggest(_cfg(root), tmp_path) == []


def test_matchers_suggest_prints_the_add_command_and_json(registry, tmp_path, monkeypatch):
    """The table, then the one command that trims to them; `--json` for scripts."""
    monkeypatch.chdir(tmp_path)
    official = {"matchers": {"registries": {"official": str(registry)}}}  # no network in tests
    (tmp_path / ".ci-doctor.yml").write_text(yaml.safe_dump(official))
    (tmp_path / "main.py").write_text("")
    out = invoke("--plain", "matchers", "suggest").stdout
    assert "This repo: python 100%" in out
    assert "official/python  1 .py files" in out
    assert "ci-doctor matchers add official/python" in out
    assert json.loads(invoke("matchers", "suggest", "--json").stdout) == [
        {"bundle": "official/python", "why": "1 .py files", "files": 1}
    ]


@pytest.mark.parametrize(
    ("rules", "problem"),
    [
        ({"python": {"extensions": [".py"]}, "nope": {"files": ["x"]}}, "'nope' is not a bundle"),
        ({"python": {"extensions": [".py"], "implies": ["nope"]}}, "'nope' is not a bundle"),
        ({"all": {"files": ["x"]}}, "ecosystem 'python' has no rule"),
    ],
)
def test_registry_index_checks_detect_yaml(tmp_path, rules, problem):
    """Every name is a real bundle, and a new ecosystem can't ship without a rule."""
    root = py_registry(tmp_path / "registry")
    (root / "detect.yaml").write_text(yaml.safe_dump({"schema": 1, "bundles": rules}))
    with pytest.raises(SetupError, match=problem):
        write_index(root)
