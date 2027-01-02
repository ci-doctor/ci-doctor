"""`ci-doctor matchers examine` and `matchers schema`: the real engine on one log, and the matcher JSON Schema."""

import json
from pathlib import Path

from ci_doctor.engine import load
from ci_doctor.matchers.examine import examine
from ci_doctor.matchers.schema import matcher_schema
from tests.support import gh_log, invoke

RUFF = Path(__file__).parent / "engine" / "v1" / "cases" / "ruff.yaml"
LOG = [
    "noise",
    "src/a.py:1:2: F401 unused",
    "E501 Line too long",
    "  --> src/b.py:3:4",
    "Would reformat: src/c.py",
]


def _main(*argv):
    result = invoke("--plain", *argv)
    return result.exit_code, result.stdout


def test_examine_marks_anchors_and_names_the_variants(tmp_path):
    """Each output, the variants that fired, `>` on every anchor, and the gaps announced."""
    log = tmp_path / "job.log"
    log.write_text("\n".join(LOG) + "\n")
    code, out = _main("matchers", "examine", str(RUFF), str(log))
    assert code == 0
    assert "ruff.check (concise, full) [tool]" in out
    assert "> src/a.py:1:2: F401 unused" in out
    assert "ruff.format [gate]\n  … [4 lines elided] …\n> Would reformat: src/c.py" in out


def test_examine_strips_the_framing_its_name_declares(tmp_path):
    """A `.github.log` is read as GitHub's, exactly like a fixture."""
    import yaml

    spec = load(yaml.safe_load(RUFF.read_text()))
    raw = gh_log([("Run ruff check", ["src/a.py:1:2: F401 unused"])])
    [check, _] = examine(spec, raw, "github")
    assert "> src/a.py:1:2: F401 unused" in check.lines
    [plain_check, _] = examine(spec, raw, "plain")
    assert not any(line.startswith("> src/a.py") for line in plain_check.lines)  # timestamps stay, `^` misses


def test_examine_with_nothing_matching_says_so_and_exits_zero(tmp_path):
    """Not matching is an answer, not an error."""
    log = tmp_path / "quiet.log"
    log.write_text("all good\n")
    code, out = _main("matchers", "examine", str(RUFF), str(log))
    assert (code, "nothing matched" in out) == (0, True)


def test_examine_on_a_missing_log_exits_one(tmp_path):
    """A setup problem is a setup error."""
    code, _ = _main("matchers", "examine", str(RUFF), str(tmp_path / "nope.log"))
    assert code == 1


def test_examine_reads_a_matcher_from_a_registry_by_ref(tmp_path):
    """`<registry>/<name>` fetches through the configured registry, like `info`."""
    from tests import support

    reg = support.write_registry(
        tmp_path / "reg",
        {"ruff": {k: v for k, v in __import__("yaml").safe_load(RUFF.read_text()).items() if k != "id"}},
    )
    cfg = tmp_path / "cfg.yml"
    cfg.write_text(f"matchers:\n  registries:\n    fx: {reg}\n")
    log = tmp_path / "job.log"
    log.write_text("\n".join(LOG) + "\n")
    result = invoke("--plain", "-f", str(cfg), "matchers", "examine", "fx/ruff", str(log))
    assert result.exit_code == 0
    assert "ruff.check (concise, full) [tool]" in result.stdout
    result = invoke("--plain", "-f", str(cfg), "matchers", "examine", "fx/python", str(log))
    assert (result.exit_code, "is a bundle" in result.stderr) == (1, True)


def test_examine_takes_a_mistyped_path_for_a_path(tmp_path):
    """Not for a registry called `matchers`."""
    result = invoke("matchers", "examine", "matchers/python/pytst/matcher.yaml", str(RUFF))
    assert result.exit_code == 1
    assert "There is no file matchers/python/pytst/matcher.yaml" in result.stderr


def test_the_matcher_schema_is_json_schema_with_its_id():
    """What editors read: by alias (`schema`, `from`, `while`), with a stable `$id`."""
    doc = json.loads(matcher_schema(1))
    assert doc["$id"].endswith("/matcher-v1.schema.json")
    assert {"schema", "id", "description", "tags", "outputs", "match"} <= set(doc["properties"])
    assert {"from", "while", "until", "max_lines"} <= set(doc["$defs"]["Window"]["properties"])


def test_an_unknown_schema_version_exits_one():
    """Asking for a version this ci-doctor doesn't know is a setup error."""
    code, _ = _main("matchers", "schema", "--version", "9")
    assert code == 1


def test_schema_out_writes_one_file_per_known_version(tmp_path):
    """What the release attaches: every version this ci-doctor compiles, by the same name."""
    code, _ = _main("matchers", "schema", "--out", str(tmp_path))
    assert code == 0
    assert sorted(p.name for p in tmp_path.iterdir()) == ["matcher-v1.schema.json"]
    assert json.loads((tmp_path / "matcher-v1.schema.json").read_text())["$id"].endswith(
        "/matcher-v1.schema.json"
    )
