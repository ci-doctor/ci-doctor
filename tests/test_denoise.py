"""Denoising: cuts volume hard while the causal line always survives."""

from ci_doctor.config.schemas.denoise import DenoiseConfig
from ci_doctor.core.denoise import denoise, strip_ansi


def _cfg(**kw):
    """Build a DenoiseConfig with test defaults, overridden by kwargs."""
    base = {
        "collapse_carriage_returns": True,
        "dedupe_repeats": True,
        "noise_patterns": [r"^\s*$", r"^Progress:"],
    }
    base.update(kw)
    return DenoiseConfig(**base)


def test_strip_ansi():
    """ANSI colour codes are removed, the text between them is not."""
    assert strip_ansi("\x1b[31mred\x1b[0m text") == "red text"


def test_collapse_carriage_returns():
    """A progress bar collapses to its final rendered state."""
    out = denoise(["downloading 1%\rdownloading 50%\rdownloading done"], _cfg())
    assert out == ["downloading done"]


def test_dedupe_consecutive_with_count():
    """Repeated adjacent lines fold into one, carrying the repeat count."""
    out = denoise(["same", "same", "same", "other"], _cfg())
    assert out == ["same  (×3)", "other"]


def test_noise_dropped_but_anchor_kept():
    """Noise patterns remove their lines and leave the error alone."""
    lines = ["Progress: 10%", "Progress: 20%", "ERROR: real boom", "Progress: 30%"]
    out = denoise(lines, _cfg())
    assert "ERROR: real boom" in out
    assert not any(x.startswith("Progress:") for x in out)


def test_anchor_matching_noise_pattern_is_not_dropped():
    """An over-broad noise pattern cannot delete the line that explains the failure."""
    out = denoise(["Progress: ERROR something failed"], _cfg(noise_patterns=[r"^Progress:"]))
    assert out == ["Progress: ERROR something failed"]


def test_cuts_noisy_log_over_70pct_and_retains_anchor():
    """On a ~50k-line log, denoising cuts >70% and still keeps the cause."""
    # Synthesize a ~50k-line noisy log: repeated waiting spam + \r progress + a real error.
    lines = ["Waiting for pod to be scheduled..."] * 40000
    lines += [f"pulling layer deadbeef {p}%\rpulling layer deadbeef done" for p in range(9000)]
    lines += ["$ pytest -q", "E   assert 1 == 2", "ERROR: Job failed: exit code 1"]
    before = len(lines)

    out = denoise(lines, _cfg(noise_patterns=[r"^Waiting for pod"]))

    reduction = 1 - len(out) / before
    assert reduction > 0.70, f"only cut {reduction:.0%}"
    assert "ERROR: Job failed: exit code 1" in out  # anchor retained
    assert "E   assert 1 == 2" in out


def test_empty_noise_patterns_drop_nothing():
    """A user who empties the shipped noise list gets every non-blank line back."""
    lines = ["", "keep me", "   "]
    assert denoise(lines, DenoiseConfig(noise_patterns=[], dedupe_repeats=False)) == lines


def test_maven_reactor_summary_keeps_only_the_module_that_failed():
    """A failed reactor build lists every module it skipped; only the failed one says anything.

    apache/flink: 95% of one excerpt was `… SKIPPED` lines, ahead of the goal that failed.
    """
    from ci_doctor.config.loader import load_config

    summary = [
        "[INFO] Reactor Summary for Flink : 2.5-SNAPSHOT:",
        "[INFO] Flink : Core ....................................... SUCCESS [ 12.345 s]",
        "[INFO] Flink : Runtime web ................................ FAILURE [01:02 min]",
        "[INFO] Flink : Docs ....................................... SKIPPED",
        "[INFO] Flink : Walkthrough : Common ....................... SKIPPED",
        "[INFO] BUILD FAILURE",
    ]
    out = denoise(summary, load_config(environ={}).denoise)
    assert out == [
        "[INFO] Reactor Summary for Flink : 2.5-SNAPSHOT:",
        "[INFO] Flink : Runtime web ................................ FAILURE [01:02 min]",
        "[INFO] BUILD FAILURE",
    ]


def test_shipped_patterns_drop_passing_tests_and_keep_failing_ones():
    """A suite's one-line-per-passed-test output goes; every line about a failure stays."""
    from ci_doctor.config.loader import default_config

    passing = [
        "test icon::tests::cover_center_crops_to_square ... ok",
        "test helpers::slow_case ... ignored",
        "test helpers::needs_network ... ignored, requires a network",
        "[gw0] [ 12%] PASSED tests/test_api.py::test_get",
        "tests/test_api.py::TestClient::test_get PASSED                 [ 12%]",
        "    --- PASS: TestScrape (0.53s)",
        "  ✓ renders the header (12 ms)",
        "TestSnapshotRef > testTags() PASSED",
    ]
    failing = [
        "test init_non_interactive_works ... FAILED",
        "tests/test_api.py::TestClient::test_post FAILED                [ 13%]",
        "[gw1] [ 13%] FAILED tests/test_api.py::test_post",
        "    --- FAIL: TestScrape (0.53s)",
        "  ✕ renders the footer (3 ms)",
        "TestSnapshotRef > testBranches() FAILED",
        "=== RUN   TestScrape",
        "  ✓  2 [chromium] › login.spec.ts:3:1 › logs in (retry #1)",
        "thread 'main' panicked at src/a.rs:1:2: assertion failed: x > y; state PASSED",
        "AssertionError: expected count > 0 but status PASSED",
    ]
    out = denoise(passing + failing, default_config().denoise)
    assert out == failing
