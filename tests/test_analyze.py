"""Evidence bundling: the blamed phase supplies the lines, noise is flagged not blamed."""

import pytest

from ci_doctor.config.loader import load_config
from ci_doctor.core.attribution import attribute
from ci_doctor.core.evidence import build_bundle, cut_line
from ci_doctor.core.models import FailureReason, Job
from ci_doctor.core.phases import assign_phases
from ci_doctor.engine import compile_plan
from tests import support


@pytest.mark.parametrize("provider", support.PROVIDERS)
def test_build_bundle_excludes_fetch_noise_but_flags_it(provider, fx_registry):
    """A loud cache failure in `fetch` must not displace the real script cause."""
    log = support.NOISY[provider]
    job = Job(id="1", name="build", status="failed", failure_reason=FailureReason.SCRIPT_FAILURE, log=log)
    cfg = load_config(environ={})
    job.sections = support.segment(provider, log)
    assign_phases(job.sections, cfg.phases)
    attr = attribute(job, job.sections)

    bundle = build_bundle(job, attr, job.sections, cfg, compile_plan(support.registry_matchers(fx_registry)))
    assert bundle.blamed_phase == "script"
    assert bundle.token_estimate > 0

    joined = "\n".join(bundle.blamed_lines)
    assert "assert 1 == 2" in joined  # the real cause is present
    assert "cache" not in joined.lower()  # the loud fetch noise is not
    assert any("fetch" in s for s in bundle.secondary)  # but flagged as non-causal context


def test_an_over_long_line_is_cut_in_the_middle_visibly():
    """A 2,000-char compiler command keeps its head and tail around a marker (invariant #6)."""
    line = "clang -o out.o " + "-DFLAG " * 300 + "src/main.c"
    cut = cut_line(line, 500)
    assert len(cut) < 500 + 40
    assert cut.startswith("clang -o out.o ") and cut.endswith("src/main.c")
    assert f"[{len(line) - 333 - 125} chars elided]" in cut
    assert cut_line("short line", 500) == "short line"
    assert cut_line(line, None) == line
