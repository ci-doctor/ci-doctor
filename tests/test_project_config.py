"""Finding the project's `.ci-doctor.yml` from any folder of its checkout."""

import os
import subprocess
from pathlib import Path

import pytest

from ci_doctor.config.files import ConfigFiles
from ci_doctor.config.loader import REPO_CONFIG, load_config, project_config
from ci_doctor.service.matchers import save_registry
from ci_doctor.service.target import resolve
from tests.support import invoke


@pytest.fixture
def sub(tmp_path, monkeypatch):
    """A folder two levels inside a checkout, as the cwd; the checkout is `tmp_path/app`."""
    folder = tmp_path / "app" / "src" / "api"
    folder.mkdir(parents=True)
    (tmp_path / "app" / ".git").mkdir()
    monkeypatch.chdir(folder)
    return folder


def _write(folder, text):
    (folder / REPO_CONFIG).write_text(text)


def test_a_subfolder_reads_the_same_config_as_the_root(sub, monkeypatch):
    """A registry and a CA bundle named in it still mean the files next to it."""
    root = sub.parents[1]
    _write(root, "ci: gitlab\ngitlab: {ca_bundle: ca.pem}\nmatchers: {registries: {own: ./reg}}\n")
    cfg = load_config(environ={}, uses=())
    assert cfg.ci == "gitlab" and "ci: gitlab" in invoke("config").stdout
    assert Path(cfg.gitlab.ca_bundle).resolve() == root / "ca.pem"
    assert Path(cfg.matchers.registries["own"]).resolve() == root / "reg"
    monkeypatch.chdir(root)
    assert load_config(environ={}, uses=()).gitlab.ca_bundle == "ca.pem"


def test_the_nearest_config_wins(sub):
    """A monorepo's package can have its own."""
    _write(sub.parents[1], "ci: gitlab\n")
    _write(sub.parent, "ci: github\n")
    assert project_config() == Path("../.ci-doctor.yml")
    _write(sub, "ci: gitlab\n")
    assert project_config() == REPO_CONFIG


def test_nothing_above_the_checkout_is_read(sub, tmp_path):
    """The folder a repo is cloned into is not part of it."""
    _write(tmp_path, "ci: gitlab\n")
    assert load_config(environ={}, uses=()).ci == "github"


def test_outside_a_checkout_only_the_current_folder_counts(tmp_path, monkeypatch):
    """There is no root to stop at."""
    (tmp_path / "a").mkdir()
    _write(tmp_path, "ci: gitlab\n")
    monkeypatch.chdir(tmp_path / "a")
    assert load_config(environ={}, uses=()).ci == "github"


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="no owners to compare")
def test_a_parent_checkout_of_another_user_is_ignored(sub, monkeypatch):
    """Anyone can put a `.git` and a config in a shared folder like /tmp."""
    _write(sub.parents[1], "ci: gitlab\n")
    me = os.getuid()
    monkeypatch.setattr(os, "getuid", lambda: me + 1)
    assert load_config(environ={}, uses=()).ci == "github"
    monkeypatch.chdir(sub.parents[1])
    assert load_config(environ={}, uses=()).ci == "gitlab"


def test_a_new_config_goes_to_the_root(sub):
    """Where every other folder finds it."""
    root = sub.parents[1]
    save_registry(ConfigFiles([]), "own", "https://matchers.example")
    assert "own: https://matchers.example" in (root / REPO_CONFIG).read_text()
    assert not (sub / REPO_CONFIG).exists()


def test_another_repository_s_run_leaves_it_out_from_a_subfolder_too(sub, monkeypatch):
    """As at the root, and also when it is the file an MCP server edits."""
    monkeypatch.delenv("CI", raising=False)
    root = sub.parents[1]
    (root / ".git").rmdir()
    for args in (["init", "-q"], ["remote", "add", "origin", "https://github.com/acme/app"]):
        subprocess.run(["git", "-C", root, *args], check=True)  # noqa: S607 - whichever git is here
    _write(root, "analysis: {max_parallel_jobs: 2}\n")
    files = ConfigFiles([], project_config())
    here, _ = resolve(files, ("ci",), "https://github.com/acme/app/actions/runs/1")
    other, _ = resolve(files, ("ci",), "https://github.com/acme/other/actions/runs/1")
    assert here.analysis.max_parallel_jobs == 2 != other.analysis.max_parallel_jobs
