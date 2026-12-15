r"""Parse GitLab collapsible-section markers into the Section tree.

Real markers look like::

    \e[0Ksection_start:1735689600:step_script\r\e[0KRunning script
    ...
    \e[0Ksection_end:1735689660:step_script\r\e[0K

with optional ``[collapsed=true]`` after the name and legal nesting. The ANSI
wrapper and the trailing ``\r\e[0K`` are optional in this parser so plain-text
logs parse the same way. Content outside any section becomes the synthetic
``__preamble__`` (before the first section) or ``__trailer__`` (after) — the
trailer carries the terminal ``ERROR: Job failed:`` line.

gitlab.com's trace prefixes every line with its own metadata —
``2026-01-02T03:04:05.678901Z 00O <content>`` — an RFC 3339 timestamp and a
``<hex-flags><stream>`` token (``00O``/``01E``, a ``+`` for a continued line).
That prefix sits *before* the ``section_start`` markers too, so it is stripped
first or the segmenter would see no sections at all and leave the timestamps in
the evidence. Older logs and the tests' synthetic logs carry no such prefix, so the strip is a
no-op on them.

GitLab never says which section failed: every section closes normally, and the only
verdict is the runner's ``ERROR: Job failed: ...`` line after the last one. The job
stops at the failure and then runs only its after-failure hooks (``after_script``,
cache and artifact uploads, clean-up), so the failed step is the last section that is
not one of those.
"""

import re

from ci_doctor.core.models import SYNTHETIC_SECTIONS, Section, SectionTree
from ci_doctor.core.ports import LogSegmenter

#: One item of the token stream: ``(kind, payload, ts)``. `kind` is "content",
#: "start" or "end"; `payload` is the text run or the section name; `ts` is the
#: marker's epoch seconds, and None for a content run, which carries no time.
_Token = tuple[str, str, int | None]

#: gitlab.com's per-line log metadata: ``<RFC3339 timestamp> <hex-flags><stream>``,
#: e.g. ``2026-...Z 00O ``. The stream is ``O`` (stdout) or ``E`` (stderr); a
#: trailing ``+`` marks a continued line and then carries no separating space.
_LOG_META = re.compile(r"^\d{4}-\d{2}-\d{2}T[\d:.]+Z [0-9A-Fa-f]{2}[OE]\+? ?", re.MULTILINE)

_MARKER = re.compile(
    r"(?:\x1b\[0K)?"
    r"section_(?P<kind>start|end):(?P<ts>\d+):(?P<name>[A-Za-z0-9_.\-]+)"
    r"(?:\[[^\]]*\])?"  # options like [collapsed=true] — parsed but ignored
    r"(?:\r(?:\x1b\[0K)?)?"  # optional CR + line-clear
    r"\n?"  # the marker's own newline, which would otherwise leak in as a blank line
)


#: Sections the runner opens after the job's script, whatever its outcome: never the failed step.
_AFTER_JOB = frozenset(
    {
        "after_script",
        "archive_cache",
        "archive_cache_on_failure",
        "upload_artifacts_on_success",
        "upload_artifacts_on_failure",
        "cleanup_file_variables",
    }
)

#: The runner's verdict on a failed job (``ERROR: Job failed: exit code 1``,
#: ``ERROR: Job failed (system failure): ...``).
_JOB_FAILED = re.compile(r"^ERROR: Job failed\b")


class GitLabSegmenter(LogSegmenter):
    """Segments GitLab job traces on `section_start`/`section_end` markers."""

    def opening(self, step: str) -> str:
        """A `section_start` marker for a step; its `section_end` later in the log closes it.

        Args:
            step: The section's name.

        Returns:
            The marker line.
        """
        return f"section_start:0:{step}\n"

    def segment(self, raw_log: str) -> list[Section]:
        """Parse a GitLab trace into sections.

        Args:
            raw_log: The raw trace, ANSI wrappers optional.

        Returns:
            Top-level sections, plus synthetic `__preamble__`/`__trailer__` for
            content outside any marker.
        """
        tokens = _tokenize(_LOG_META.sub("", raw_log))
        cut = _open_at_cut(tokens)
        top = _assemble([("start", name, None) for name in cut] + tokens)
        if cut:
            top[0].cut = True
        _mark_steps(top)
        return top


def _open_at_cut(tokens: list[_Token]) -> list[str]:
    """The sections already open where the log starts, outermost first.

    A log read from its end starts inside some sections; their `section_end` markers
    come with no `section_start`, innermost first. Opening them at the top keeps their
    output theirs instead of preamble or trailer.

    Args:
        tokens: Output of :func:`_tokenize`.

    Returns:
        Their names, outermost first; empty for a whole log.
    """
    stack: list[str] = []
    orphans: list[str] = []
    for kind, name, _ in tokens:
        if kind == "start":
            stack.append(name)
        elif kind == "end" and name in stack:
            del stack[len(stack) - 1 - stack[::-1].index(name) :]
        elif kind == "end" and not stack:
            orphans.append(name)
    return orphans[::-1]


def _mark_steps(top: list[Section]) -> None:
    """Mark the job's steps, and the one it failed in when the runner says the job failed.

    Args:
        top: Top-level sections. Mutated.
    """
    steps = [s for s in top if s.name not in SYNTHETIC_SECTIONS and s.name not in _AFTER_JOB]
    for sec in steps:
        sec.step = True
    outside = [line for s in top if s.name in SYNTHETIC_SECTIONS for line in s.lines]
    if steps and any(_JOB_FAILED.match(line.text) for line in outside):
        steps[-1].failed = True


def _tokenize(raw: str) -> list[_Token]:
    """Split a trace into content runs and section markers.

    Args:
        raw: The raw trace.

    Returns:
        The tokens in log order.
    """
    tokens: list[_Token] = []
    pos = 0
    for m in _MARKER.finditer(raw):
        if m.start() > pos:
            tokens.append(("content", raw[pos : m.start()], None))
        tokens.append((m.group("kind"), m.group("name"), int(m.group("ts"))))
        pos = m.end()
    if pos < len(raw):
        tokens.append(("content", raw[pos:], None))
    return tokens


def _pop_matching(stack: list[Section], name: str) -> Section | None:
    """Close the innermost open section with a given name.

    Args:
        stack: Currently open sections, outermost first. Mutated.
        name: The name from the `section_end` marker.

    Returns:
        The matched section, or None when no open section has that name. Any
        unclosed sections nested above it are dropped from the stack — a
        malformed log should not leave phantom sections open forever.
    """
    for i in range(len(stack) - 1, -1, -1):
        if stack[i].name == name:
            sec = stack[i]
            del stack[i:]  # also drop any unclosed nested sections above it (malformed)
            return sec
    return None


def _assemble(tokens: list[_Token]) -> list[Section]:
    """Build the section tree from a token stream.

    Args:
        tokens: Output of :func:`_tokenize`.

    Returns:
        Top-level sections. Line numbers run continuously across the whole log,
        so evidence can always point back at the original trace. A section left
        open at EOF keeps `closed=False` — that is the signal the job died inside it.
    """
    tree = SectionTree()
    stack: list[Section] = []
    seen_start = False
    for kind, payload, ts in tokens:
        if kind == "content":
            _emit(tree, stack[-1] if stack else tree.outside(seen_start), payload)
        elif kind == "start":
            seen_start = True
            sec = Section(name=payload, start_ts=ts, closed=False)
            (stack[-1].children if stack else tree.top).append(sec)
            stack.append(sec)
        elif kind == "end" and (sec := _pop_matching(stack, payload)) is not None:
            sec.closed = True
            sec.end_ts = ts
    return tree.top


def _emit(tree: SectionTree, target: Section, text: str) -> None:
    """Append a content run's lines to a section, numbering them.

    Args:
        tree: The tree being built; owns the line numbering.
        target: The section receiving the lines. Mutated.
        text: A content run, possibly multi-line.
    """
    parts = text.split("\n")
    if parts and parts[-1] == "":
        parts.pop()  # drop the empty tail after a trailing newline
    for raw_line in parts:
        line = raw_line.rstrip("\r")
        tree.add_line(target, line)
        if target.header is None and line.strip():
            target.header = line.strip()
