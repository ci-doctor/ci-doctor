"""A registry in a git repository, on any host and private too: `git+https://`, the form pip uses.

Only the matcher files are downloaded, not the history or the fixtures, so a registry's
size hardly matters. dulwich speaks git's protocol, so git need not be installed.
"""

import io
import os
import re
import stat
import subprocess
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx
from dulwich.client import HttpGitClient, HTTPUnauthorized, default_user_agent_string
from dulwich.errors import NotGitRepository
from dulwich.object_store import MemoryObjectStore, ObjectStoreGraphWalker, peel_sha
from dulwich.objects import Commit, ObjectID

from ci_doctor.errors import SetupError
from ci_doctor.lib.files import ENCODING
from ci_doctor.matchers.models import INDEX
from ci_doctor.matchers.registry.transports import Fetched, Transport, Unreachable, Validators
from ci_doctor.matchers.registry.transports.http import MAX_REDIRECTS, follow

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
            alias: The registry's alias, for the cross-host warning.
            location: The repository, ref and folder.
            rel: The file, relative to the folder.
            cap: The most bytes accepted.
            client: The run's shared HTTP client.
            since: A cached copy's validators; the ETag is the commit it came from.

        Returns:
            The file, or `body=None` if the ref still points at that commit.

        Raises:
            Unreachable: On a connection error, a timeout or a 5xx.
            SetupError: If the repository, ref or file isn't there, or is over a cap.
        """
        url = urlsplit(location.removeprefix("git+"))
        path, _, ref = url.path.partition("@")
        git = HttpGitClient(f"https://{url.netloc}", pool_manager=_Http(alias, client))  # ty: ignore[invalid-argument-type]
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
        except SetupError:
            raise
        except (NotGitRepository, HTTPUnauthorized):
            raise SetupError(f"no such repository, or it is private and {TOKEN_ENV} can't read it") from None
        except Exception as err:  # noqa: BLE001 - dulwich has no one type for an answer it can't read
            raise SetupError(f"git: {str(err) or type(err).__name__}") from None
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
        SetupError: If it isn't a commit.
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
    """Fetch objects into the store.

    Args:
        git: The host's client.
        path: The repository.
        store: Where they go.
        wants: Their hashes.
        only_names: Leave out the file contents. A server that can't sends them too.
    """
    pack, commit, abort = store.add_pack()

    try:
        git.fetch_pack(
            path.encode(),
            lambda *_args, **_kwargs: wants,
            ObjectStoreGraphWalker([], lambda _sha: []),
            pack.write,
            depth=1,
            filter_spec=b"blob:none" if only_names else None,
        )
    except BaseException:
        abort()
        raise
    commit()


class _Response(io.BytesIO):
    """An answer in the shape dulwich reads: urllib3's."""

    def __init__(self, url: str, status: int, headers: httpx.Headers, body: bytes) -> None:
        """Hold a whole answer.

        Args:
            url: The URL that gave it, after redirects.
            status: Its HTTP status.
            headers: Its headers.
            body: Its body.
        """
        super().__init__(body)
        self.url, self.status, self.headers = url, status, headers

    def geturl(self) -> str:
        """The URL that answered; dulwich sends its later requests there."""
        return self.url


class _Http:
    """Sends dulwich's requests through the run's HTTP client, under the `https://` transport's rules.

    So proxies, certificates, timeouts and redirects work alike for both kinds of registry.
    """

    def __init__(self, alias: str, client: httpx.Client) -> None:
        """Serve one registry.

        Args:
            alias: Its alias, for the cross-host warning.
            client: The run's shared HTTP client.
        """
        self.headers = {"User-Agent": default_user_agent_string()}
        self._alias, self._client = alias, client
        self._auth: dict[str, tuple[str, str]] = {}  # by origin, so no other host gets them

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        body: bytes | Iterable[bytes] = b"",
        **_urllib3: object,
    ) -> _Response:
        """Send a request, answering a 401 with credentials once.

        Args:
            method: GET or POST.
            url: Where to.
            headers: Its headers.
            body: Its body.

        Returns:
            The final answer.

        Raises:
            Unreachable: On a connection error, a timeout or a 5xx.
            SetupError: On a refused redirect or an answer over `DOWNLOAD_CAP`.
        """
        content = body if isinstance(body, bytes) else b"".join(body)
        host = urlsplit(url).hostname
        for _ in range(MAX_REDIRECTS + 2):  # and one 401
            origin = "{0.scheme}://{0.netloc}".format(urlsplit(url))
            auth = self._auth.get(origin)
            try:
                with self._client.stream(
                    method,
                    url,
                    headers=headers,
                    content=content,
                    auth=auth or httpx.USE_CLIENT_DEFAULT,
                    follow_redirects=False,
                ) as resp:
                    if resp.status_code >= 500:
                        raise Unreachable(f"{method} {url}: HTTP {resp.status_code}")
                    if resp.status_code == 401 and not auth and (found := _credentials(url)):
                        self._auth[origin] = found
                    elif (
                        method == "GET" and resp.has_redirect_location
                    ):  # git redirects the first request only
                        url = follow(self._alias, "git", url, resp, host)
                    else:
                        return _Response(url, resp.status_code, resp.headers, _capped(resp))
            except httpx.HTTPError as err:
                raise Unreachable(f"{method} {url}: {str(err) or type(err).__name__}") from None
        raise SetupError(f"more than {MAX_REDIRECTS} redirects")


def _capped(resp: httpx.Response) -> bytes:
    """An answer's body, streamed under `DOWNLOAD_CAP`.

    Args:
        resp: The answer.

    Returns:
        The body.

    Raises:
        SetupError: If it is over the cap.
    """
    # ponytail: counts what is downloaded; a pack made to inflate enormously still can. It
    # takes a hostile host that the config itself names, and costs that job its memory.
    body = bytearray()
    for chunk in resp.iter_bytes():
        body += chunk
        if len(body) > DOWNLOAD_CAP:
            raise SetupError(f"the repository's answer is over the {DOWNLOAD_CAP}-byte cap")
    return bytes(body)


def _credentials(url: str) -> tuple[str, str] | None:
    """The username and password for a host that asks for them.

    `CI_DOCTOR_MATCHERS_TOKEN` is for the server running the job only: a pull request can
    edit the registry's location, and must not get the token sent elsewhere.

    Args:
        url: The URL that asked.

    Returns:
        A username and password, or None.
    """
    server = os.environ.get("CI_SERVER_URL") or os.environ.get("GITHUB_SERVER_URL")
    token = os.environ.get(TOKEN_ENV)
    if token and server and url.startswith(f"{server.rstrip('/')}/"):
        return "gitlab-ci-token", token  # the name a GitLab job token needs; others take any
    return _saved(re.sub(r"/(info/refs\?.*|git-upload-pack)$", "", url))


def _saved(url: str) -> tuple[str, str] | None:
    """The credentials the user's own git has for a repository, without prompting.

    Args:
        url: The repository.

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
    return (found["username"], found["password"]) if {"username", "password"} <= found.keys() else None
