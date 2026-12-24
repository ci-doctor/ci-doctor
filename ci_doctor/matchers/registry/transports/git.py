"""A registry in a git repository, on any host and private too: `git+https://`, the form pip uses.

Only the matcher files are downloaded, not the history or the fixtures, so a registry's
size hardly matters. dulwich speaks git's protocol, so git need not be installed.
"""

import os
import re
import stat
import subprocess
import threading
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx
from dulwich.client import HttpGitClient, HTTPUnauthorized
from dulwich.errors import GitProtocolError, NotGitRepository
from dulwich.object_store import MemoryObjectStore, ObjectStoreGraphWalker, peel_sha
from dulwich.objects import Commit, ObjectID

from ci_doctor.errors import SetupError
from ci_doctor.lib.files import ENCODING
from ci_doctor.matchers.models import INDEX
from ci_doctor.matchers.registry.transports import Fetched, Transport, Unreachable, Validators

TOKEN_ENV = "CI_DOCTOR_MATCHERS_TOKEN"  # noqa: S105 - a variable name
DOWNLOAD_CAP = 64 * 1024 * 1024

_LOCATION = re.compile(r"git\+https://[^/@#?\s]+/[^@#?\s]+(@[^@#?\s]+)?(#subdirectory=[^#?\s]+)?")
_COMMIT = re.compile(r"[0-9a-f]{40}")


@dataclass
class _Snapshot:
    """A registry at one commit.

    Attributes:
        commit: Its hash.
        files: Its YAML files by path, or None until one is read.
    """

    commit: str
    files: dict[str, bytes] | None = None


#: By location. Reading an index looks for a newer commit; its other files come from the same one.
_SNAPSHOTS: dict[str, _Snapshot] = {}
_LOCK = threading.Lock()  # so files read in parallel share one download


class GitTransport(Transport):
    """Fetch a registry's YAML files at a branch, tag or commit."""

    cacheable = True

    def locate(self, value: str) -> str:
        """Check the location's shape.

        Args:
            value: As written under `matchers.registries`.

        Returns:
            The location, unchanged.

        Raises:
            SetupError: If it has another shape, one with credentials included.
        """
        if not _LOCATION.fullmatch(value):
            raise SetupError(
                "write it as git+https://host/repo[@ref][#subdirectory=folder], without credentials"
            )
        return value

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
        """Read a file at the commit the ref points at.

        Args:
            alias: Unused; nothing here to warn about.
            location: The repository, ref and folder.
            rel: The file, relative to the folder.
            cap: The most bytes accepted.
            client: Only its timeout is used; dulwich has its own HTTP client.
            since: A cached copy's validators; the ETag is the commit it came from.

        Returns:
            The file, or `body=None` if the ref still points at that commit.

        Raises:
            Unreachable: If the host doesn't answer.
            SetupError: If the repository, ref or file isn't there, or is over a cap.
        """
        url = urlsplit(location.removeprefix("git+"))
        path, _, ref = url.path.partition("@")
        git = HttpGitClient(f"https://{url.netloc}", timeout=client.timeout.read, auth_callback=_credentials)
        try:
            with _LOCK:
                snapshot = _SNAPSHOTS.get(location)
                if snapshot is None or rel == INDEX:
                    commit = _resolve(git, path, ref)
                    if snapshot is None or snapshot.commit != commit:
                        snapshot = _SNAPSHOTS[location] = _Snapshot(commit)
                if since is not None and since.etag == snapshot.commit:
                    return Fetched(None, since)
                if snapshot.files is None:
                    snapshot.files = _download(
                        git, path, snapshot.commit, url.fragment.removeprefix("subdirectory=")
                    )
        except (NotGitRepository, HTTPUnauthorized):
            raise SetupError(f"no such repository, or it is private and {TOKEN_ENV} can't read it") from None
        except GitProtocolError as err:
            raise Unreachable(f"git: {err}") from None
        if rel not in snapshot.files:
            raise SetupError(f"{rel} is not in the repository at {snapshot.commit[:12]}")
        body = snapshot.files[rel]
        if len(body) > cap:
            raise SetupError(f"{rel} is over the {cap}-byte cap")
        return Fetched(body, Validators(etag=snapshot.commit))


def _resolve(git: HttpGitClient, path: str, ref: str) -> str:
    """The object a ref points at.

    Args:
        git: The host's client.
        path: The repository.
        ref: A branch, a tag or a full commit hash; empty for the default branch.

    Returns:
        Its hash.

    Raises:
        SetupError: If there is no such branch or tag.
    """
    if _COMMIT.fullmatch(ref):
        return ref
    names = [f"refs/tags/{ref}".encode(), f"refs/heads/{ref}".encode()] if ref else [b"HEAD"]
    refs = git.get_refs(path.encode(), ref_prefix=names).refs
    for name in names:
        if found := refs.get(name):
            return found.decode()
    raise SetupError(f"no branch or tag {ref or 'HEAD'!r}")


def _download(git: HttpGitClient, path: str, commit: str, folder: str) -> dict[str, bytes]:
    """Fetch the commit's file list, then its YAML files in one request.

    Args:
        git: The host's client.
        path: The repository.
        commit: The commit, or a tag of it.
        folder: The registry's folder; empty for the root.

    Returns:
        Each regular `.yaml` file under the folder, by its path from there.

    Raises:
        SetupError: If it isn't a commit, or is over `DOWNLOAD_CAP`.
    """
    store = MemoryObjectStore()
    _fetch(git, path, store, [ObjectID(commit.encode())], only_names=True)
    target = peel_sha(store, ObjectID(commit.encode()))[1]
    if not isinstance(target, Commit):
        raise SetupError(f"{commit[:12]} is not a commit")
    prefix = f"{folder.strip('/')}/".lstrip("/")
    blobs = {
        name.removeprefix(prefix): entry.sha
        for entry in store.iter_tree_contents(target.tree)
        if stat.S_ISREG(entry.mode)
        and (name := entry.path.decode(ENCODING, "replace")).startswith(prefix)
        and name.endswith(".yaml")
    }
    if missing := {sha for sha in blobs.values() if sha not in store}:
        _fetch(git, path, store, list(missing))
    return {name: store[sha].as_raw_string() for name, sha in blobs.items()}


def _fetch(
    git: HttpGitClient,
    path: str,
    store: MemoryObjectStore,
    wants: list[ObjectID],
    *,
    only_names: bool = False,
) -> None:
    """Fetch objects into the store, refusing an oversized answer while it streams.

    Args:
        git: The host's client.
        path: The repository.
        store: Where they go.
        wants: Their hashes.
        only_names: Leave out the file contents. A server that can't sends them too.

    Raises:
        SetupError: If the answer is over `DOWNLOAD_CAP`.
    """
    pack, commit, abort = store.add_pack()

    def write(data: bytes) -> int:
        if pack.tell() + len(data) > DOWNLOAD_CAP:
            raise SetupError(f"the repository's files are over the {DOWNLOAD_CAP}-byte cap")
        return pack.write(data)

    try:
        git.fetch_pack(
            path.encode(),
            lambda *_args, **_kwargs: wants,
            ObjectStoreGraphWalker([], lambda _sha: []),
            write,
            depth=1,
            filter_spec=b"blob:none" if only_names else None,
        )
    except BaseException:
        abort()
        raise
    commit()


def _credentials(url: str, _challenge: str, attempt: int) -> dict[str, str] | None:
    """Answer a host that asks for a password.

    `CI_DOCTOR_MATCHERS_TOKEN` is for the server running the job only: a pull request can
    edit the registry's location, and must not get the token sent elsewhere.

    Args:
        url: The URL that asked.
        attempt: 1 the first time; a second means the answer was refused.

    Returns:
        A username and password, or None.
    """
    if attempt > 1:
        return None
    server = os.environ.get("CI_SERVER_URL") or os.environ.get("GITHUB_SERVER_URL")
    token = os.environ.get(TOKEN_ENV)
    if token and server and url.startswith(f"{server.rstrip('/')}/"):
        return {
            "username": "gitlab-ci-token",
            "password": token,
        }  # the name a GitLab job token needs; others take any
    return _saved(url)


def _saved(url: str) -> dict[str, str] | None:
    """The credentials the user's own git has for a URL, without prompting.

    Args:
        url: The URL that asked.

    Returns:
        A username and password, or None when git has none or isn't installed.
    """
    try:
        proc = subprocess.run(
            ["git", "credential", "fill"],  # noqa: S607 - the git on PATH is the point
            input=f"url={url}\n\n",
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "", "SSH_ASKPASS": ""},
            capture_output=True,
            encoding=ENCODING,
            timeout=30,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    found = dict(line.split("=", 1) for line in proc.stdout.splitlines() if "=" in line)
    return found if {"username", "password"} <= found.keys() else None
