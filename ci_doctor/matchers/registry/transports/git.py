"""A registry in a git repository, read with the `git` on this machine, so a private one works too.

`git+https://host/path/repo[@ref][#subdirectory=folder]`, the form pip uses, on any git host.
Git finds the credentials as it does for a clone. A CI job usually has none, so
:func:`_token_for` lends it a token, for one host the environment names: a registry's
location is repository content, and whoever edits it can't have the token sent elsewhere.

A run reads one commit. It is downloaded only when the ref has moved since the cached
index or a file is missing from the cache, into a bare repository deleted after the
run. Nothing is checked out, so no hook, filter or symlink of the repository's is followed.
"""

import logging
import os
import re
import subprocess
import tempfile
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit
from weakref import WeakKeyDictionary

import httpx

from ci_doctor.errors import SetupError
from ci_doctor.lib.files import ENCODING
from ci_doctor.matchers.registry.transports import Fetched, Transport, Unreachable, Validators

log = logging.getLogger("ci_doctor.matchers.registry")

TOKEN_ENV = "CI_DOCTOR_MATCHERS_TOKEN"  # noqa: S105 - a variable name
HOST_ENV = "CI_DOCTOR_MATCHERS_TOKEN_HOST"
SHAPE = "git+https://host/path/repo[@ref][#subdirectory=folder]"

#: Seconds for one git command. A stalled one ends sooner, by `matchers.timeout_seconds`.
_DEADLINE = 300

_SEGMENT = r"(?!\.{1,2}(?:[/@#]|$))[\w.~-]+"
_LOCATION = re.compile(
    rf"git\+(?P<url>https://[\w.-]+(?::\d+)?(?:/{_SEGMENT})+)/?"
    rf"(?:@(?P<ref>\w[\w./+-]*))?(?:#subdirectory=(?P<folder>{_SEGMENT}(?:/{_SEGMENT})*)/?)?",
    re.ASCII,
)
_COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")

#: What git and curl say when the host didn't answer, as opposed to refusing.
_OUTAGE = re.compile(
    r"could not resolve|failed to connect|couldn't connect|connection (?:refused|reset|timed out)"
    r"|operation (?:too slow|timed out)|returned error: (?:5\d\d|429)",
    re.IGNORECASE,
)
#: What they say for a private repository, which most hosts present as a missing one.
_DENIED = re.compile(
    r"could not read (?:username|password)|authentication failed|not found|returned error: 40[134]",
    re.IGNORECASE,
)

#: Repositories opened by a run, which has one HTTP client; they are deleted with it.
_RUNS: WeakKeyDictionary[httpx.Client, dict[tuple[str, str | None], "_Repo"]] = WeakKeyDictionary()
_RUNS_LOCK = threading.Lock()


class GitTransport(Transport):
    """Read a registry's files from one commit of a git repository."""

    cacheable = True

    def locate(self, value: str) -> str:
        """Check the location's shape.

        Args:
            value: As written under `matchers.registries`.

        Returns:
            The location, without trailing slashes.

        Raises:
            SetupError: If it has another shape, or carries credentials.
        """
        m = _parts(value)
        ref = f"@{m['ref']}" if m["ref"] else ""
        return f"git+{m['url']}{ref}" + (f"#subdirectory={m['folder']}" if m["folder"] else "")

    def read(
        self,
        alias: str,
        location: str,
        rel: str,
        *,
        cap: int,
        client: httpx.Client,
        since: Validators | None = None,
    ) -> Fetched:
        """Read one file at the commit this run uses.

        Args:
            alias: Unused; git reports its own redirects.
            location: The repository, ref and folder, from :meth:`locate`.
            rel: The file, relative to the folder.
            cap: The most bytes accepted.
            client: The run's HTTP client: its timeout is git's, and its lifetime the download's.
            since: A cached copy's validators; its `etag` is the commit it was read from.

        Returns:
            The file with its commit as the `etag`, or `body=None` if the ref still points there.

        Raises:
            Unreachable: If the host doesn't answer.
            SetupError: If git is missing or refused, or the file is missing or over `cap`.
        """
        m = _parts(location)
        with _RUNS_LOCK:
            repos = _RUNS.setdefault(client, {})
            repo = repos.setdefault((m["url"], m["ref"]), _Repo(m["url"], m["ref"], client.timeout.read))
        if since is not None and since.etag == repo.tip():
            return Fetched(None, since)
        body = repo.file(f"{m['folder']}/{rel}" if m["folder"] else rel, cap)
        return Fetched(body, Validators(etag=repo.tip()))


@dataclass
class _Repo:
    """One repository at one ref, looked up and downloaded at most once.

    Attributes:
        url: Its `https://` URL.
        ref: The branch, tag or commit; None for the default branch.
        stall: Seconds without data before git gives up.
    """

    url: str
    ref: str | None
    stall: float | None
    _tip: str | None = None
    _dir: tempfile.TemporaryDirectory[str] | None = None
    _lock: threading.RLock = field(default_factory=threading.RLock)

    def tip(self) -> str:
        """The commit this run reads: where the ref pointed when first asked."""
        with self._lock:
            if self._tip is None:
                self._tip = self.ref if self.ref and _COMMIT.fullmatch(self.ref) else self._look_up()
            return self._tip

    def file(self, path: str, cap: int) -> bytes:
        """One file's bytes at that commit, its size checked before it is read.

        Args:
            path: The file, from the repository's root.
            cap: The most bytes accepted.

        Returns:
            Its bytes.

        Raises:
            SetupError: If it is missing, not a file, or over `cap`.
        """
        with self._lock:
            if self._dir is None:
                self._dir = self._download()
        where = self._dir.name
        blob = f"{self.tip()}:{path}"
        size = self._git("-C", where, "cat-file", "-s", blob, missing=path)
        if int(size) > cap:
            raise SetupError(f"{path} is over the {cap}-byte cap")
        return self._git("-C", where, "cat-file", "blob", blob, missing=path)

    def _look_up(self) -> str:
        """Ask the host which commit the ref points at, without downloading anything."""
        ref = self.ref or "HEAD"
        out = self._git("ls-remote", "--", self.url, ref, f"{ref}^{{}}").decode(ENCODING, "replace")
        found = {name: commit for commit, _, name in (line.partition("\t") for line in out.splitlines())}
        # Git's own order for a short name. `^{}` is the commit an annotated tag points at.
        for name in (ref, f"refs/{ref}", f"refs/tags/{ref}", f"refs/heads/{ref}"):
            if commit := found.get(f"{name}^{{}}") or found.get(name):
                return commit
        raise SetupError(f"no branch or tag {ref!r} in {self.url}; write a commit as its full hash")

    def _download(self) -> tempfile.TemporaryDirectory[str]:
        """Fetch that one commit, without history, into a bare repository."""
        folder = tempfile.TemporaryDirectory(prefix="ci-doctor-git-", ignore_cleanup_errors=True)
        self._git("init", "--quiet", "--bare", folder.name)
        self._git(
            "-C", folder.name, "fetch", "--quiet", "--depth=1", "--no-tags", "--no-recurse-submodules",
            "--", self.url, self.tip(),
        )  # fmt: skip
        log.debug(f"{self.url}: downloaded {self.tip()}")
        return folder

    def _git(self, *args: str, missing: str | None = None) -> bytes:
        """Run git, never prompting, and turn its failure into a setup error.

        Args:
            args: The subcommand and its arguments.
            missing: The file being read, when a failure means it isn't in the commit.

        Returns:
            Its stdout.

        Raises:
            Unreachable: If the host doesn't answer.
            SetupError: On any other failure.
        """
        try:
            proc = subprocess.run(  # noqa: S603 - no shell, and `--` ends the options before anything configured
                ["git", *args],  # noqa: S607 - the git on PATH is the point
                capture_output=True,
                stdin=subprocess.DEVNULL,
                # Not the project's checkout: a CI job keeps credentials for that repository in its config.
                cwd=tempfile.gettempdir(),
                env=_environment(self.url, self.stall, os.environ),
                timeout=_DEADLINE,
                check=False,
            )
        except FileNotFoundError:
            raise SetupError("a git+https:// registry needs git, which is not installed here") from None
        except subprocess.TimeoutExpired:
            raise Unreachable(f"git {self.url}: no result after {_DEADLINE} seconds") from None
        if proc.returncode == 0:
            return proc.stdout
        if missing is not None:
            raise SetupError(f"{missing} is not a file in {self.url} at {self.tip()[:12]}")
        lines = proc.stderr.decode(ENCODING, "replace").strip().splitlines()
        why = next((x for x in lines if x.startswith(("fatal:", "error:"))), lines[-1] if lines else "failed")
        if _OUTAGE.search(proc.stderr.decode(ENCODING, "replace")):
            raise Unreachable(f"git: {why}")
        if _DENIED.search(proc.stderr.decode(ENCODING, "replace")):
            raise SetupError(f"git: {why}; {_hint(self.url, os.environ)}")
        raise SetupError(f"git: {why}")


def _parts(location: str) -> re.Match[str]:
    """Split a location into its `url`, `ref` and `folder`.

    Args:
        location: As configured, or from `locate`.

    Returns:
        The match.

    Raises:
        SetupError: If the location has another shape, or carries credentials.
    """
    if m := _LOCATION.fullmatch(location):
        return m
    if "@" in urlsplit(location).netloc:
        raise SetupError(f"keep credentials out of the location: git finds its own, or set {TOKEN_ENV}")
    raise SetupError(f"write it as {SHAPE}")


def _host(url: str) -> str:
    """An `https://` URL's host, with its port when it has one; empty for any other URL."""
    parts = urlsplit(url.strip())
    return parts.netloc.rpartition("@")[2].lower() if parts.scheme == "https" else ""


def _token_for(url: str, environ: Mapping[str, str]) -> tuple[str, str] | None:
    """The username and the *name* of the variable holding the token to offer a repository's host.

    Args:
        url: The repository.
        environ: The environment.

    Returns:
        `CI_DOCTOR_MATCHERS_TOKEN` for the host `CI_DOCTOR_MATCHERS_TOKEN_HOST` names, by default
        the server running the job; else a GitLab job's own token, for that same server. None
        for any other host.
    """
    gitlab, github = _host(environ.get("CI_SERVER_URL", "")), _host(environ.get("GITHUB_SERVER_URL", ""))
    if environ.get(TOKEN_ENV) and _host(url) == (
        environ.get(HOST_ENV, "").strip().lower() or gitlab or github
    ):
        return "x-access-token", TOKEN_ENV  # GitHub and GitLab take any username with a token
    if environ.get("CI_JOB_TOKEN") and _host(url) == gitlab:
        return "gitlab-ci-token", "CI_JOB_TOKEN"
    return None


def _hint(url: str, environ: Mapping[str, str]) -> str:
    """What to check when the host refused.

    Args:
        url: The repository.
        environ: The environment.

    Returns:
        A sentence for the setup error.
    """
    offered = _token_for(url, environ)
    if offered and offered[1] == "CI_JOB_TOKEN":
        return (
            "the job token needs this project on that project's job token allowlist, "
            "and the pipeline's user to have access to it"
        )
    if offered:
        return f"check the URL, and that the token in {TOKEN_ENV} can read the repository"
    if environ.get(TOKEN_ENV):
        return f"{TOKEN_ENV} was not sent to {_host(url)}: set {HOST_ENV}={_host(url)} if it is for that host"
    return f"a private repository needs git credentials for {_host(url)}, or a token in {TOKEN_ENV}"


def _environment(url: str, stall: float | None, environ: Mapping[str, str]) -> dict[str, str]:
    """The environment git runs in: no prompts, no surrounding repository, and the token on offer.

    The token is offered through a credential helper, so git sends it only when that host asks,
    and it is never in an argument, a file or the URL.

    Args:
        url: The repository.
        stall: Seconds without data before git gives up.
        environ: The environment to start from.

    Returns:
        The environment.
    """
    # Set inside a git hook, these point git at the repository the hook runs in.
    ours = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_COMMON_DIR")
    env = {k: v for k, v in environ.items() if k not in ours}
    env |= {
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "",
        "SSH_ASKPASS": "",
        "GCM_INTERACTIVE": "never",
        "GIT_ALLOW_PROTOCOL": "https:ssh:file",  # no plain http, by redirect either; the rest by the user's insteadOf
        "LC_ALL": "C",  # the messages are matched
    }
    config = [
        ("gc.auto", "0"),
        ("maintenance.auto", "false"),
        ("http.lowSpeedLimit", "1"),
        ("http.lowSpeedTime", str(max(1, round(stall or 10)))),
    ]
    if offered := _token_for(url, environ):
        username, variable = offered
        key = f"credential.https://{_host(url)}.helper"
        if variable == TOKEN_ENV:
            config.append((key, ""))  # set on purpose: skip the user's helpers, which would also store it
        config.append(
            (
                key,
                f'!f() {{ test "$1" = get && echo username={username} && echo "password=${variable}"; }}; f',
            )
        )
    start = int(environ["GIT_CONFIG_COUNT"]) if environ.get("GIT_CONFIG_COUNT", "").isdecimal() else 0
    for i, (key, value) in enumerate(config, start):
        env |= {f"GIT_CONFIG_KEY_{i}": key, f"GIT_CONFIG_VALUE_{i}": value}
    return env | {"GIT_CONFIG_COUNT": str(start + len(config))}
