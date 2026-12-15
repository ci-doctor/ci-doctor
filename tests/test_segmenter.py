"""Segmentation: preamble/trailer, nesting, ANSI markers, phase inheritance.

GitLab first, then the GitHub Actions step/sub-group structure.
"""

import pytest

from ci_doctor.config.loader import load_config
from ci_doctor.core.evidence import evidence_lines
from ci_doctor.core.models import Phase
from ci_doctor.core.phases import assign_phases
from ci_doctor.providers.github.segmenter import GitHubSegmenter
from ci_doctor.providers.gitlab.segmenter import GitLabSegmenter
from tests import support
from tests.support import gh_log, gitlab_log


def _seg(text):
    """Segment a GitLab log."""
    return GitLabSegmenter().segment(text)


def test_preamble_sections_and_trailer():
    """Content outside markers lands in the synthetic preamble and trailer."""
    log = (
        "Running with gitlab-runner\n"
        "section_start:100:step_script\n"
        "$ pytest\n"
        "section_end:160:step_script\n"
        "ERROR: Job failed: exit code 1\n"
    )
    secs = _seg(log)
    names = [s.name for s in secs]
    assert names == ["__preamble__", "step_script", "__trailer__"]
    step = secs[1]
    assert step.closed is True and step.start_ts == 100 and step.end_ts == 160
    assert any("pytest" in line.text for line in step.lines)
    assert "exit code 1" in secs[2].lines[-1].text


def test_unclosed_section_flagged():
    """A section with no end marker stays open — the signal the job died inside."""
    log = "section_start:100:step_script\nworking...\nERROR: took too long\n"
    step = _seg(log)[0]
    assert step.name == "step_script"
    assert step.closed is False  # no section_end


def test_nesting():
    """Nested sections become children, and both close correctly."""
    log = (
        "section_start:1:outer\nsection_start:2:inner\ndeep line\nsection_end:3:inner\nsection_end:4:outer\n"
    )
    secs = _seg(log)
    assert secs[0].name == "outer"
    assert secs[0].children[0].name == "inner"
    assert secs[0].closed and secs[0].children[0].closed


def test_ansi_wrapped_markers_parse():
    """Real ANSI-wrapped markers parse, and the header line is captured."""
    log = "\x1b[0Ksection_start:100:step_script\r\x1b[0KRunning script\n$ go test\n\x1b[0Ksection_end:160:step_script\r\x1b[0K\n"
    secs = _seg(log)
    assert [s.name for s in secs] == ["step_script"]
    assert secs[0].header == "Running script"


#: The section layout of a real failed gitlab.com job (gitlab-org/gitlab, rubocop): every
#: section closes normally, after-failure hooks run, the verdict is the last line.
_GITLAB_FAILED_JOB = (
    "Running with gitlab-runner 18.6.0\n"
    "section_start:1:prepare_executor\nPreparing the executor\nsection_end:2:prepare_executor\n"
    "section_start:2:get_sources\nFetching changes\nsection_end:3:get_sources\n"
    "section_start:3:restore_cache\nRestoring cache\nsection_end:4:restore_cache\n"
    "section_start:4:step_script\n$ bundle exec rubocop\n"
    "section_start:5:bundle\nInstalling gems\nsection_end:6:bundle\n"
    "app/models/user.rb:12:5: C: Layout/IndentationWidth\n"
    "section_end:7:step_script\n"
    "section_start:7:after_script\nRunning after_script\nsection_end:8:after_script\n"
    "section_start:8:cleanup_file_variables\nCleaning up project directory\nsection_end:9:cleanup_file_variables\n"
    "ERROR: Job failed: command terminated with exit code 1\n"
)


def test_gitlab_marks_the_last_step_before_the_after_failure_hooks_as_failed():
    """GitLab only says the job failed; the step it stopped in is the last one that is not a hook."""
    secs = {s.name: s for s in _seg(_GITLAB_FAILED_JOB)}
    assert [n for n, s in secs.items() if s.step] == [
        "prepare_executor",
        "get_sources",
        "restore_cache",
        "step_script",
    ]
    assert [n for n, s in secs.items() if s.failed] == ["step_script"]


def test_gitlab_job_that_failed_fetching_sources_blames_that_step():
    """A job that never reached its script failed in the last step it ran."""
    log = (
        "section_start:1:prepare_executor\nok\nsection_end:2:prepare_executor\n"
        "section_start:2:get_sources\nfatal: couldn't find remote ref\nsection_end:3:get_sources\n"
        "section_start:3:cleanup_file_variables\nCleaning up\nsection_end:4:cleanup_file_variables\n"
        "ERROR: Job failed: exit code 1\n"
    )
    assert [s.name for s in _seg(log) if s.failed] == ["get_sources"]


def test_gitlab_job_without_the_failure_verdict_marks_no_step_failed():
    """No `ERROR: Job failed`, no failed step: the log is not over-read."""
    log = _GITLAB_FAILED_JOB.replace(
        "ERROR: Job failed: command terminated with exit code 1\n", "Job succeeded\n"
    )
    assert not any(s.failed for s in _seg(log))


def test_gitlab_evidence_comes_from_the_failed_step_not_the_after_script():
    """The blamed script-phase section is the step that failed, for GitLab as for GitHub."""
    cfg = load_config([])
    secs = _seg(_GITLAB_FAILED_JOB)
    assign_phases(secs, cfg.phases)
    assert any("IndentationWidth" in line for line in evidence_lines(secs, Phase.SCRIPT))


def test_gitlab_com_line_metadata_is_stripped():
    """gitlab.com prefixes every line with a timestamp + `00O`/`01E` stream token.

    That prefix sits before the section markers too, so without stripping it the
    segmenter would see no sections and the timestamps would leak into the
    evidence. `00O+` is a continued line and carries no separating space.
    """
    log = (
        "2026-08-19T21:44:16.163313Z 00O section_start:1787175856:step_script\r\x1b[0K\n"
        "2026-08-19T21:44:47.218423Z 01O $ ruff check .\n"
        "2026-08-19T21:44:47.225115Z 01O F401 [*] `math` imported but unused\n"
        "2026-08-19T21:44:47.100393Z 01E [notice] A new release of pip is available\n"
        "2026-08-19T21:44:16.163318Z 00O+\x1b[0KPreparing executor\n"
        "2026-08-19T21:44:48.000000Z 00O section_end:1787175880:step_script\r\x1b[0K\n"
        "2026-08-19T21:44:48.100000Z 00O ERROR: Job failed: exit code 1\n"
    )
    secs = _seg(log)
    assert [s.name for s in secs] == ["step_script", "__trailer__"]  # markers were found
    step = secs[0]
    assert step.start_ts == 1787175856 and step.closed is True
    body = [line.text for line in step.lines]
    assert "F401 [*] `math` imported but unused" in body  # no timestamp/`01O` prefix
    assert "$ ruff check ." in body
    assert "\x1b[0KPreparing executor" in body  # `00O+` continuation stripped, ANSI kept
    assert not any("00O" in line or "2026-08-19T" in line for line in body)
    assert "exit code 1" in secs[1].lines[-1].text


def test_phase_assignment_and_inheritance():
    """An unknown nested section inherits its parent's phase."""
    log = (
        "section_start:1:step_script\n"
        "section_start:2:my_custom_step\n"  # unknown -> inherits enclosing SCRIPT
        "x\n"
        "section_end:3:my_custom_step\n"
        "section_end:4:step_script\n"
        "section_start:5:restore_cache\n"
        "y\n"
        "section_end:6:restore_cache\n"
    )
    secs = _seg(log)
    assign_phases(secs, {"step_script": "script", "restore_cache": "fetch"})
    assert secs[0].phase == Phase.SCRIPT
    assert secs[0].children[0].phase == Phase.SCRIPT  # inherited
    assert secs[1].phase == Phase.FETCH


# --- GitHub Actions -----------------------------------------------------------
#
# These pin the shape that broke the segmenter: output *after* `##[endgroup]`,
# sub-groups inside a step, and a runner completion marker. A log without them
# passes every assertion while each step's output is dropped on the floor, so the
# log below carries all three.

_GH_LOG = gh_log(
    [
        (
            "Run actions/checkout@v4",
            [
                "Syncing repository: acme/ledger",
                "##[group]Getting Git version info",
                "Working directory is '/home/runner/work/ledger/ledger'",
                "##[endgroup]",
                "/usr/bin/git checkout --progress --force 8ad41f02",
            ],
        ),
        (
            "Run cargo test --locked",
            ["running 2 tests", "assertion `left == right` failed: fx conversion lost precision"],
        ),
    ]
)


def _gh(log=_GH_LOG):
    """Segment a GitHub Actions log and assign phases."""
    sections = support.segment("github", log)
    assign_phases(sections, load_config(environ={}).phases)
    return sections


def _by_header(sections, needle):
    """The step whose original group name contains `needle`."""
    return next(s for s in sections if needle in (s.header or ""))


def test_a_step_owns_the_output_it_printed():
    """A `##[group]` wraps a step's *header*; its output follows `##[endgroup]`.

    Reading the group as the step collects `with:`/`env:` and drops everything the
    command actually printed — the evidence the whole tool exists to find.
    """
    step = _by_header(_gh(), "Run cargo test")
    text = "\n".join(line.text for line in step.lines)

    assert "shell: /usr/bin/bash -e {0}" in text  # the header block, inside the group
    assert "assertion `left == right` failed" in text  # the output, after ##[endgroup]


def test_output_does_not_pile_up_in_the_trailer():
    """The trailer is the runner's closing verdict, not most of the job."""
    trailer = next(s for s in _gh() if s.name == "__trailer__")
    assert [line.text for line in trailer.lines] == [
        "##[error]Process completed with exit code 1.",
        "Post job cleanup.",
        "Cleaning up orphan processes",
    ]


def test_sub_groups_nest_into_their_step_and_inherit_its_phase():
    """Checkout's "Getting Git version info" is part of checkout, not a sibling step."""
    checkout = _by_header(_gh(), "Run actions/checkout@v4")

    assert checkout.phase == Phase.FETCH
    assert [c.header for c in checkout.children], "sub-groups were flattened to top level"
    assert all(c.phase == Phase.FETCH for c in checkout.children)  # inherited, not defaulted


def test_a_step_stays_open_until_the_runner_reports_it():
    """`##[endgroup]` ends a header, not a step — only the runner ends a step.

    That is what leaves a section open for a cancelled or timed-out job, which is
    the signal rule 4 blames.
    """
    finished = _gh()
    assert all(s.closed for s in finished), "a completed job left a step open"

    # Same shape, cut off mid-output the way a cancelled job is.
    cancelled = _gh(gh_log([("Run ./soak.sh", ["still working..."])], cancelled=True))
    open_steps = [s for s in cancelled if not s.closed]
    assert [s.name for s in open_steps] == ["run"]


def test_evidence_comes_from_the_step_that_failed_not_a_later_always_step():
    """Every `run:` step is SCRIPT, so the last one is often an `if: always()` summary that passed.

    The runner's `Process completed with exit code N` names the step that failed.
    """
    failed = "FAILED tests/test_x.py::test_y - AssertionError"
    log = gh_log(
        [
            ("Run pytest -q", [failed, "##[error]Process completed with exit code 1."]),
            ("Run echo coverage >> $GITHUB_STEP_SUMMARY", ["wrote the summary"]),
        ],
        exit_code=None,
    )
    lines = evidence_lines(_gh(log), Phase.SCRIPT)
    assert failed in lines
    assert "wrote the summary" not in lines


def test_a_tools_group_named_like_a_step_stays_inside_the_step():
    """A test named `TestBuildNoCache` in gotestsum's per-test `##[group]` is not a cache step.

    Read as one, it would split the test step in two and hide the failure in the fake step.
    """
    failure = "=== FAIL: integration/build TestRunSeccomp (3.50s)"
    log = gh_log(
        [
            (
                "Run make test-integration",
                [
                    "##[group]PASS integration/build.TestBuildNoCache (0.12s)",
                    "##[endgroup]",
                    "##[group]PASS integration/checkout.TestCheckoutInfo (0.01s)",
                    "##[endgroup]",
                    failure,
                ],
            ),
        ]
    )
    sections = _gh(log)
    steps = [s.header for s in sections if s.name not in ("__preamble__", "__trailer__")]
    assert steps == ["Run make test-integration"]
    assert failure in evidence_lines(sections, Phase.SCRIPT)


def test_a_step_that_failed_inside_a_tools_group_is_the_failed_step():
    """A tool that dies inside its own `##[group]` never closes it; the runner's verdict still ends the step.

    Without that, no step is marked failed and evidence comes from a later `if: always()` step.
    """
    failure = "test [ui] tests/ui/runtime/out-of-stack.rs ... FAILED"
    log = gh_log(
        [
            (
                "Run ./x.py test",
                [
                    "##[group]Testing stage2 with compiletest suite=ui",
                    failure,
                    "##[error]Process completed with exit code 1.",
                ],
            ),
            ("Run echo disk usage", ["/dev/root 73G 61G"]),
        ],
        exit_code=None,
    )
    sections = _gh(log)
    failed = _by_header(sections, "Run ./x.py test")
    assert failed.failed and failed.closed
    assert all(child.closed for child in failed.children)
    lines = evidence_lines(sections, Phase.SCRIPT)
    assert failure in lines  # read from inside the tool's group
    assert "/dev/root 73G 61G" not in lines


def test_an_action_that_fails_with_its_own_error_is_the_failed_step():
    """A JavaScript action fails with its own `##[error]` message, never `Process completed`.

    Its post hook then saves a cache in a group of its own after `Post job cleanup.`. Read as
    before, no step was marked failed and the cache save, the last script-phase section, took
    the blame: the excerpt was three tar lines instead of the hook that failed (godot#49221026034).
    """
    failure = "clang-format.........................................Failed"
    log = gh_log(
        [
            ("Run actions/checkout@v4", ["/usr/bin/git checkout --progress --force 8ad41f02"]),
            (
                "Run j178/prek-action@v3.0.0",
                [
                    "##[group]Restore prek cache",
                    "Cache restored",
                    "##[endgroup]",
                    failure,
                    "- files were modified by this hook",
                    "##[error]prek exited with code 1",
                    "Post job cleanup.",
                    "##[group]Save prek cache",
                    "Saved prek cache with key prek-v1|Linux|X64",
                    "##[endgroup]",
                ],
            ),
        ],
        exit_code=None,
    )
    sections = _gh(log)
    hook = _by_header(sections, "Run j178/prek-action")
    assert hook.failed and hook.closed
    save = _by_header(sections, "Save prek cache")
    assert save.phase == Phase.POST and not save.failed
    lines = evidence_lines(sections, Phase.SCRIPT)
    assert failure in lines
    assert "Saved prek cache with key prek-v1|Linux|X64" not in lines


def test_a_step_that_timed_out_is_the_failed_step():
    """`##[error]The action has timed out.` fails the step though no exit code is ever printed."""
    stuck = "Ign:29 http://archive.ubuntu.com/ubuntu resolute/universe amd64 libzvbi-common"
    log = gh_log(
        [
            ("Run sudo apt-get install -y libvips", [stuck, "##[error]The action has timed out."]),
            ("Run actions/upload-artifact@v4", ["No files were found with the provided path"]),
        ],
        exit_code=None,
    )
    sections = _gh(log)
    assert _by_header(sections, "Run sudo apt-get").failed
    lines = evidence_lines(sections, Phase.SCRIPT)
    assert stuck in lines
    assert "No files were found with the provided path" not in lines


def test_when_two_steps_fail_the_first_one_is_blamed():
    """A notify-on-failure step that itself fails (`slack invalid_auth`) is a symptom, not the cause.

    The step that failed first broke the job; the later ones ran because it did (airflow#49298327750).
    """
    cause = "GitHubError: gh api graphql failed: REFUSED_STREAM"
    log = gh_log(
        [
            ("Run breeze ci fork-ci-reconcile", [cause, "##[error]Process completed with exit code 1."]),
            (
                "Run slackapi/slack-github-action@v2",
                ["##[error]SlackError: An API error occurred: invalid_auth"],
            ),
        ],
        exit_code=None,
    )
    lines = evidence_lines(_gh(log), Phase.SCRIPT)
    assert cause in lines
    assert "##[error]SlackError: An API error occurred: invalid_auth" not in lines


def test_evidence_keeps_a_steps_nested_output_in_log_order():
    """Lines before, inside and after a tool's group come back in the order they were printed."""
    log = gh_log(
        [
            (
                "Run make test",
                ["building", "##[group]Running suite", "case 1 failed", "##[endgroup]", "make: *** Error 1"],
            )
        ]
    )
    lines = evidence_lines(_gh(log), Phase.SCRIPT)
    order = [lines.index(text) for text in ("building", "case 1 failed", "make: *** Error 1")]
    assert order == sorted(order)


def test_gitlab_evidence_includes_a_nested_section_inside_the_blamed_step():
    """A script's own collapsible section is part of `step_script`, so its output is evidence too."""
    failure = "FAILED tests/test_x.py::test_y - AssertionError"
    log = gitlab_log(
        [
            (
                "step_script",
                [
                    "$ make test",
                    "\x1b[0Ksection_start:5:pytest_run\r\x1b[0Krun tests",
                    failure,
                    "\x1b[0Ksection_end:6:pytest_run\r\x1b[0K",
                    "make: *** [test] Error 1",
                ],
            )
        ]
    )
    sections = support.segment("gitlab", log)
    assign_phases(sections, load_config(environ={}).phases)
    lines = evidence_lines(sections, Phase.SCRIPT)
    assert failure in lines
    assert "make: *** [test] Error 1" in lines


def test_github_timestamp_strip_keeps_the_lines_indentation():
    """The runner writes one space after the timestamp; anything past it is the tool's.

    Eating all the whitespace flattened pytest source lines and Python frames on
    GitHub while GitLab kept them, so one log read differently per provider.
    """
    raw = "2026-07-24T20:04:00.4099999Z ##[group]Run pytest\n2026-07-24T20:04:01.0000000Z     assert 3000 == 2700\n"
    lines = [line.text for sec in GitHubSegmenter().segment(raw) for line in sec.lines]
    assert "    assert 3000 == 2700" in lines


@pytest.mark.parametrize(
    ("group", "name", "phase"),
    [
        ("Set up job", "setup_job", Phase.PREPARE),
        ("Set up Python 3.12", "setup", Phase.PREPARE),
        ("Run actions/checkout@v4", "checkout", Phase.FETCH),
        ("Run actions/download-artifact@v4", "download_artifacts", Phase.FETCH),
        ("Run make test", "run", Phase.SCRIPT),
        ("Run actions/cache@v4", "restore_cache", Phase.FETCH),
        ("Run actions/setup-node@v4", "setup", Phase.PREPARE),
        ("Run ./.github/actions/setup-runner", "setup", Phase.PREPARE),
        ("Run CACHE_DIR=/tmp/cache make test", "run", Phase.SCRIPT),  # a shell command, not the cache action
        ("Run ./scripts/checkout-submodules.sh", "run", Phase.SCRIPT),
        ("Post Run ./notify.sh", "post", Phase.POST),
        ("Complete job", "complete_job", Phase.POST),
    ],
)
def test_github_step_names_canonicalise_to_the_phase_map(group, name, phase):
    """Group names embed versions and titles, so each is reduced to a token `phases:` keys on."""
    step = _by_header(_gh(gh_log([(group, ["output"])])), group)
    assert (step.name, step.phase) == (name, phase)


def test_a_step_the_ci_system_says_failed_is_blamed_though_its_log_is_silent():
    """An action can fail without an error annotation or exit code; only the API's step result says so.

    scikit-learn#49269672030: the changelog action failed silently, and its `if: failure()` helper
    (`exit 1`) was the only step the log showed as failed.
    """
    from ci_doctor.core.models import StepResult, apply_step_results

    cause = "No changelog file was added in the correct directories for PR 35731"
    log = gh_log(
        [
            ("Run actions/checkout@v4", ["/usr/bin/git checkout --progress --force 8ad41f02"]),
            ("Run scientific-python/action-towncrier-changelog@v2.0.0", [cause]),
            (
                "Run cat << EOF",
                ["See the changelog instructions", "##[error]Process completed with exit code 1."],
            ),
        ],
        exit_code=None,
    )
    sections = _gh(log)
    api = [StepResult("Checkout", False), StepResult("Check changelog entry", True), StepResult("Link", True)]
    assert apply_step_results(sections, api)
    lines = evidence_lines(sections, Phase.SCRIPT)
    assert cause in lines
    assert "See the changelog instructions" not in lines


def test_an_error_annotation_from_a_step_that_passed_is_not_blamed():
    """`echo "::error::…"` in a step that exits 0 (or a `continue-on-error` one) shows as `##[error]`.

    The API says that step passed and a later one failed: the later one is blamed.
    """
    from ci_doctor.core.models import StepResult, apply_step_results

    log = gh_log(
        [
            ("Run ./lint.sh", ["##[error]deprecated option --foo"]),
            ("Run pytest", ["E   assert 1 == 2", "##[error]Process completed with exit code 1."]),
        ],
        exit_code=None,
    )
    sections = _gh(log)
    api = [StepResult("Lint", False, passed=True), StepResult("Test", True)]
    assert apply_step_results(sections, api)
    lines = evidence_lines(sections, Phase.SCRIPT)
    assert "E   assert 1 == 2" in lines
    assert "##[error]deprecated option --foo" not in lines


def test_without_step_results_a_step_that_exited_non_zero_outranks_an_annotation():
    """A replayed log, or step results that don't line up: the log alone must still blame right.

    The lint step printed an error annotation and exited 0; the test step exited 1.
    """
    log = gh_log(
        [
            ("Run ./lint.sh", ["##[error]deprecated option --foo"]),
            ("Run pytest", ["E   assert 1 == 2", "##[error]Process completed with exit code 1."]),
        ],
        exit_code=None,
    )
    sections = _gh(log)
    assert [s.header for s in sections if s.failed] == ["Run pytest"]
    assert "E   assert 1 == 2" in evidence_lines(sections, Phase.SCRIPT)


def test_step_results_that_do_not_line_up_with_the_log_change_nothing():
    """Steps are matched by order, so a list of another length is ignored rather than misapplied."""
    from ci_doctor.core.models import StepResult, apply_step_results

    sections = _gh()
    before = [s.failed for s in sections]
    assert not apply_step_results(sections, [StepResult("Checkout", True)])
    assert [s.failed for s in sections] == before


def test_gitlab_log_cut_inside_nested_sections_reopens_them_outermost_first():
    """A trace read from its end: unmatched `section_end`s were open at the cut, the outermost is the step."""
    tail = (
        "gems gems\nsection_end:6:bundle\napp/x.rb:1: C: Layout\nsection_end:7:step_script\n"
        "section_start:7:after_script\nafter\nsection_end:8:after_script\nERROR: Job failed: exit code 1\n"
    )
    secs = _seg(tail)
    assert [s.name for s in secs] == ["step_script", "after_script", "__trailer__"]
    script = secs[0]
    assert script.step and script.failed and script.header == "step_script"
    assert [c.name for c in script.children] == ["bundle"] and script.children[0].lines[0].text == "gems gems"
    assert script.lines[0].text == "app/x.rb:1: C: Layout"
