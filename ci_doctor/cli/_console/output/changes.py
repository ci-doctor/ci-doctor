"""Showing what `agent install` and `agent uninstall` will do, and what they did.

`plan`, `preview` and `show` print for flags and scripts; `summary` serves the framed,
interactive flow.
"""

from ci_doctor.agent.harness.install import Outcome
from ci_doctor.agent.harness.targets.base import Location, Target
from ci_doctor.cli._console.output.message import done, say, skipped, warn
from ci_doctor.cli._console.output.paths import short
from ci_doctor.cli._console.tui import Mark, note, step
from ci_doctor.errors import SetupError


def plan(agents: list[Target], location: Location, verb: str) -> None:
    """List the files about to change; the command decides whether to ask first.

    Args:
        agents: The agents.
        location: `local` or `global`.
        verb: What will happen, e.g. "add ci-doctor to".
    """
    say(f"This will {verb} ({location}):", "bold")
    for agent in agents:
        if location in agent.locations:
            say(f"  {agent.name}: {', '.join(short(p) for p in agent.paths(location))}")
        else:
            say(f"  {agent.name}: skipped, no per-project config", "dim")


def preview(agents: list[Target], location: Location) -> None:
    """Show what `agent install` would write for each agent, writing nothing (`--dry-run`).

    Args:
        agents: The agents.
        location: `local` or `global`.
    """
    say(f"Dry run, nothing is written. ci-doctor would be added to ({location}):", "bold")
    for agent in agents:
        say(agent.name, "bold")
        if location not in agent.locations:
            skipped("  skipped: it has no per-project config; use --location global")
            continue
        for path in agent.paths(location):
            say(f"  {short(path)}")
        if agent.requires:
            warn(f"  needs {agent.requires}")
        say(agent.snippet(location))


def show(outcomes: list[Outcome], location: Location, *, removing: bool = False) -> None:
    """Print one line per file changed, and the snippet for any file left alone.

    Args:
        outcomes: What happened, per agent.
        location: Where they were installed, for the snippet.
        removing: Whether this was an uninstall.

    Raises:
        SetupError: If any file was skipped, so the command exits 1 after doing the rest.
    """
    for outcome in outcomes:
        say(outcome.target.name, "bold")
        if outcome.skipped:
            skipped(f"  skipped: {outcome.skipped}")
            continue
        for change in outcome.changes:
            if change.action == "skipped":
                skipped(f"  left {short(change.path)} as it was: {change.note}")
            elif change.action in ("absent", "unchanged"):
                skipped(f"  {change.action}: {short(change.path)}")
            else:
                done(f"  {change.action} {short(change.path)}")
        if outcome.target.requires:
            warn(f"  needs {outcome.target.requires}")
        if not removing and _needs_snippet(outcome, location):
            warn("  Add this by hand:")
            say(outcome.target.snippet(location))
    _raise_if_left(outcomes, location, removing=removing)


def summary(outcomes: list[Outcome], location: Location, *, removing: bool = False) -> None:
    """Frame steps for what happened: one line per action, then anything that needs a person.

    Agents whose files were all already right fold into one "Already set up" line.

    Args:
        outcomes: What happened, per agent.
        location: Where, for the snippet to add by hand.
        removing: Whether this was an uninstall.

    Raises:
        SetupError: If any file was left as it was, so the command exits 1 after doing the rest.
    """
    by_action: dict[str, list[str]] = {}
    for outcome in outcomes:
        for change in outcome.changes:
            if change.action in ("created", "updated", "removed"):
                by_action.setdefault(change.action, []).append(short(change.path))
    for action, paths in by_action.items():
        step(f"{action.capitalize()} {' · '.join(dict.fromkeys(paths))}")
    settled = [o.target.name for o in outcomes if not o.skipped and _settled(o)]
    if settled:
        step("Already set up", ", ".join(settled))
    for outcome in outcomes:
        _warn(outcome, location, removing=removing)
    _raise_if_left(outcomes, location, removing=removing)


def _raise_if_left(outcomes: list[Outcome], location: Location, *, removing: bool) -> None:
    """Fail, naming each file left as it was and what to do; the error alone may be all that is read."""
    left = [o for o in outcomes if any(c.action == "skipped" for c in o.changes)]
    if not left:
        return
    files = ", ".join(dict.fromkeys(short(c.path) for o in left for c in o.changes if c.action == "skipped"))
    if removing:
        raise SetupError(f"ci-doctor may still be in {files}. Delete its entry there by hand.")
    ids = ",".join(o.target.id for o in left)
    again = f"`ci-doctor agent install --target {ids} --location {location} --dry-run`"
    raise SetupError(
        f"ci-doctor couldn't edit {files}. Correct the file and run this again, "
        f"or add the config by hand: {again} prints it."
    )


def _needs_snippet(outcome: Outcome, location: Location) -> bool:
    """Whether the file the snippet goes in, the first of the agent's, was left alone."""
    config = outcome.target.paths(location)[0]
    return any(c.action == "skipped" and c.path == config for c in outcome.changes)


def _settled(outcome: Outcome) -> bool:
    return all(c.action in ("absent", "unchanged") for c in outcome.changes)


def _warn(outcome: Outcome, location: Location, *, removing: bool) -> None:
    """Warn about one agent: skipped, a missing requirement, files left alone."""
    name = outcome.target.name
    if outcome.skipped:
        step(name, f"skipped: {outcome.skipped}", Mark.WARN)
        return
    if outcome.target.requires:
        step(name, f"needs {outcome.target.requires}", Mark.WARN)
    for change in outcome.changes:
        if change.action == "skipped":
            step(f"left {short(change.path)} as it was", change.note, Mark.WARN)
    if not removing and _needs_snippet(outcome, location):
        note("Add this by hand:")
        say(outcome.target.snippet(location))
