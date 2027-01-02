"""Where `analyze` leaves `report.md` and `report.json`."""

import json

import pytest

from tests import support
from tests.support import invoke


@pytest.fixture
def folder(tmp_path, monkeypatch, _user_config_dir, fx_registry):
    """A folder in no project, on a person's computer, as the cwd; returns what one replay leaves there."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CI", raising=False)
    log = tmp_path / "job.log"
    log.write_text(support.script_log("github", support.FAIL))

    def replay(output=None):
        (_user_config_dir / "config.yml").write_text(
            json.dumps(
                {
                    "matchers": {"registries": {"fx": str(fx_registry)}, "include": ["fx/all"]},
                    "output": output or {},
                }
            )
        )
        result = invoke("analyze", log)
        assert result.exit_code == 0 and "failed in the script phase" in result.stdout, result.stderr
        return sorted(p.name for p in tmp_path.iterdir() if p.is_file() and p != log), result.stderr

    return replay


def test_outside_a_project_the_report_is_only_printed(folder):
    """Nothing is left in Downloads."""
    files, said = folder()
    assert files == [] and "no report files" in said and "wrote" not in said


def test_a_path_the_config_sets_is_written_anywhere(folder):
    """Only that one: the other was not asked for."""
    files, said = folder({"json_path": "mine.json"})
    assert files == ["mine.json"] and "wrote mine.json\n" in said


def test_in_ci_both_are_written_without_a_checkout(folder, monkeypatch):
    """They are the job's artifacts."""
    monkeypatch.setenv("CI", "true")
    assert folder()[0] == ["report.json", "report.md"]


def test_in_a_checkout_both_are_written(folder, tmp_path):
    """As before."""
    (tmp_path / ".git").mkdir()
    files, said = folder()
    assert files == ["report.json", "report.md"] and "wrote report.md and report.json" in said
