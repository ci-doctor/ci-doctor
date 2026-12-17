"""Parse GitHub Actions logs into the Section tree.

GitHub uses ``##[group]`` / ``##[endgroup]`` (every line also carries an ISO
timestamp prefix, stripped here). Group names are dynamic ("Run actions/checkout@v4"),
so we canonicalise them to stable tokens (checkout, run, setup, post, ...) that the
existing config phase-map keys on — which is why phase assignment needs no
provider-specific code in core. The original name is kept as the section header.

The structural trap: **a step's group only wraps its header** (the `with:`/`env:`/
`shell:` block). Everything the step actually printed comes *after* `##[endgroup]`,
so reading a group as "the step" collects the step's inputs and drops its output —
which is exactly the evidence we exist to find. A step therefore stays current past
its `##[endgroup]`, owning every line until the next step opens; groups that are not
steps (checkout's "Fetching the repository", …) nest inside the current one.

Tools print `##[group]` too (gotestsum opens one per test, rust's x.py one per test
suite), so only the runner's own step titles start a step. Which kind of step a
`Run <action>` is comes from the action's name, never from words in a title: a test
named `TestBuildNoCache` is not a cache step.

Steps end when the runner says so, not at `##[endgroup]`: `Process completed with
exit code N` means the step ran to completion, whereas a cancelled or timed-out job
just stops mid-output. A tool that died inside its own group never closes it, so the
runner's line closes the step and any group left open in it. That distinction is what leaves a section *open* for the
classifier to blame, and it is the direct analogue of GitLab's `section_end`.
"""

import re

from ci_doctor.core.models import Section, SectionTree
from ci_doctor.core.ports import LogSegmenter

#: Exactly one space: the runner adds one, and any more is the tool's own indentation.
_TS = re.compile(r"^\d{4}-\d{2}-\d{2}T[\d:.]+Z? ")
_GROUP = re.compile(r"^##\[group\](.*)$")
_ENDGROUP = re.compile(r"^##\[endgroup\]\s*$")

#: Every token `_canonical` can return other than the untouched original. A group
#: naming one of these is a *step*; any other group is a sub-block of the step
#: currently running.
_STEP_TOKENS = {
    "checkout",
    "restore_cache",
    "download_artifacts",
    "setup_job",
    "setup",
    "post",
    "complete_job",
    "run",
}

#: The runner's own "that step is over" annotations. Anything else (a cancellation,
#: a timeout, the log simply stopping) leaves the step open — which is the signal
#: attribution needs to blame the phase that was still running.
_STEP_DONE = re.compile(
    r"^##\[error\]Process completed with exit code|^Post job cleanup\.|^Cleaning up orphan processes"
)

#: Any runner error annotation. A JavaScript or composite action that fails reports it with
#: its own message (`##[error]prek exited with code 1`, `##[error]The action has timed out.`),
#: never `Process completed with exit code`, and the step is then closed by `Post job cleanup.`.
_ERROR = re.compile(r"^##\[error\]")

#: Where the post-job phase starts: actions' post hooks (cache saves, artifact uploads) run after it.
_POST_CLEANUP = re.compile(r"^Post job cleanup\.")


#: The first word of a `Run <action>` title that is a `uses:` action: `owner/repo@ref`
#: (optionally with a path), or a local `./path` without a file extension (a `./x.sh`
#: is a shell command).
_ACTION = re.compile(r"^(?:[\w.-]+/[\w./-]*@\S+|\./(?:[\w.-]+/)*[\w-]+/?)$")


def _canonical(name: str) -> str:
    """Reduce a dynamic GitHub group name to a stable token.

    Group names embed action versions and step titles ("Run actions/checkout@v4"),
    so they cannot be phase-map keys directly. Canonicalising here is what lets
    phase assignment in `core` stay provider-free.

    Args:
        name: The raw group name.

    Returns:
        A stable token the config phase map keys on, or the trimmed original when
        the name is not a runner step title (a tool's own group).
    """
    n = name.strip().lower()
    if n.startswith("set up job"):
        return "setup_job"
    if n.startswith("set up "):
        return "setup"
    if n.startswith("post "):
        return "post"
    if n.startswith("complete job"):
        return "complete_job"
    if n.startswith("run "):
        words = n.removeprefix("run ").split()
        return _run_token(words[0] if words else "")
    return name.strip()


def _run_token(word: str) -> str:
    """Classify a `Run <action>` step by its action's name.

    Args:
        word: The title's first word after `Run `, lowercased.

    Returns:
        The token for a known kind of action, else `run` (a shell command or any
        other action).
    """
    if not _ACTION.match(word):
        return "run"
    if "checkout" in word:
        return "checkout"
    if "cache" in word:
        return "restore_cache"
    if "download" in word and "artifact" in word:  # not upload-artifact, which is a post step
        return "download_artifacts"
    if "setup-" in word:
        return "setup"
    return "run"


class GitHubSegmenter(LogSegmenter):
    """Segments GitHub Actions logs into steps, each owning the output it printed."""

    def opening(self, step: str) -> str:
        """A step's `##[group]` header; a name without `Run ` gets one, so it reads as a script step.

        Args:
            step: The step's name from the jobs API.

        Returns:
            The header, closed at once: the step's output follows outside the group, as GitHub prints it.
        """
        return f"##[group]{step if step.startswith('Run ') else f'Run {step}'}\n##[endgroup]\n"

    def segment(self, raw_log: str) -> list[Section]:
        """Parse a GitHub Actions log into sections.

        Args:
            raw_log: The raw log. Every line carries an ISO timestamp prefix,
                stripped here.

        Returns:
            Top-level sections, names canonicalised and the original kept as the
            section header, plus synthetic `__preamble__`/`__trailer__`. A step
            is `closed` only if the runner reported it finished.
        """
        parse = _Parse()
        lines = raw_log.split("\n")
        if lines and lines[-1] == "":
            lines.pop()

        for physical in lines:
            line = _TS.sub("", physical.removesuffix("\r"))  # CRLF; a lone \r is a progress rewrite
            if group := _GROUP.match(line):
                parse.open_group(group.group(1).strip())
            elif _ENDGROUP.match(line):
                parse.end_group()
            else:
                parse.add(line)
        parse.finish()
        return parse.tree.top


class _Parse:
    """One pass over a log: the step being read and the sub-groups open inside it."""

    def __init__(self) -> None:
        """Start before any group has opened."""
        self.tree = SectionTree()
        self.nested: list[Section] = []  # sub-groups open inside the current step
        self.current: Section | None = None  # the step that owns the output being read
        self.seen_group = False
        self.in_post = False  # past the first `Post job cleanup.`: post hooks, not the job's steps
        self.annotated: list[Section] = []  # steps marked failed by an error annotation alone
        self.exited = False  # some step ended with a non-zero exit code

    def open_group(self, header: str) -> None:
        """Handle `##[group]`: a step starts, or a sub-group opens inside the current one.

        Args:
            header: The group's name, timestamp already stripped.
        """
        self.seen_group = True
        sec = Section(name=_canonical(header), header=header, closed=False)
        if sec.name in _STEP_TOKENS:
            self._start_step(sec)
        elif self.current is None and self.in_post:
            # An action's post hook printing its own group (`Save prek cache`) after the
            # job's steps ended: a post step, never a script step that could take the blame.
            sec.name = "post"
            self._start_step(sec)
        elif self.current is not None:
            (self.nested[-1] if self.nested else self.current).children.append(sec)
            self.nested.append(sec)
        else:
            self.tree.top.append(sec)
            self.nested.append(sec)

    def _start_step(self, sec: Section) -> None:
        """Make `sec` the current step, ending the previous one.

        Args:
            sec: The new step's section.
        """
        if self.current is not None:
            self.current.closed = True  # the next step starting is what ends this one
        # A later step running proves execution survived any sub-group the
        # action left open, so close those too — unclosed is a blame signal.
        for abandoned in self.nested:
            abandoned.closed = True
        self.nested.clear()
        self.current = sec
        sec.step = sec.name not in ("post", "setup_job", "complete_job") and not self.in_post
        self.tree.top.append(sec)

    def end_group(self) -> None:
        """Handle `##[endgroup]`.

        For a step this only ends the header block; the step keeps collecting. For a
        sub-group it is a real close.
        """
        if self.nested:
            self.nested.pop().closed = True

    def add(self, line: str) -> None:
        """Route one output line to the section that owns it.

        Args:
            line: The line, timestamp already stripped.
        """
        if _ERROR.match(line) and self.current is not None and not self.current.failed:
            # An action that fails says so only in its own `##[error]` message; a script step
            # can print one too (`::error::`, a linter's annotations) and still exit 0.
            self.current.failed = True
            self.annotated.append(self.current)
        if line.startswith("##[error]Process completed with exit code") and self.current is not None:
            self.exited = True
            if self.current in self.annotated:
                self.annotated.remove(self.current)
        if _STEP_DONE.match(line) and self.current is not None:
            # The runner only says this once the step is over, so a group still open
            # is one the tool died inside: close it, and the step is the one that failed.
            for abandoned in self.nested:
                abandoned.closed = True
            self.nested.clear()
            self.current.closed = True
            self.current.failed = self.current.failed or line.startswith("##[error]")
            self.current = None
            # fall through: the annotation itself is the runner's verdict, and
            # belongs in the trailer where the classifier reads it.
        if _POST_CLEANUP.match(line):
            self.in_post = True
        self.tree.add_line(self._target(), line)

    def finish(self) -> None:
        """Once the whole log is read: a step that exited non-zero outranks annotation-only ones.

        A step that printed an error annotation but exited 0 did not fail the job; it only
        counts when no step exited non-zero (an action failing in its own words).
        """
        if self.exited:
            for sec in self.annotated:
                sec.failed = False

    def _target(self) -> Section:
        """The innermost open sub-group, else the current step, else the preamble/trailer."""
        if self.nested:
            return self.nested[-1]
        if self.current is not None:
            return self.current
        return self.tree.outside(self.seen_group)
