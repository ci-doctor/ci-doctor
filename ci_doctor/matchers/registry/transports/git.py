"""A registry in a git repository, private or not: `git+https://`, the form pip uses.

It asks for the commit's file list first and then for the YAML files alone, so the size
of the repository hardly matters. dulwich speaks the protocol, so git need not be installed.
"""

import os
import re
import shlex
import ssl
import stat
import threading
from urllib.parse import urlsplit
from urllib.request import getproxies, proxy_bypass

import httpx
import urllib3
from dulwich.client import HttpGitClient, HTTPUnauthorized, default_user_agent_string
from dulwich.errors import NotGitRepository
from dulwich.object_store import MemoryObjectStore, ObjectStoreGraphWalker, peel_sha
from dulwich.objects import Commit, ObjectID

from ci_doctor.errors import SetupError
from ci_doctor.lib.files import ENCODING
from ci_doctor.lib.outage import outage
from ci_doctor.matchers.models import INDEX
from ci_doctor.matchers.registry.transports import Fetched, Transport, Unreachable, Validators, trust
from ci_doctor.matchers.registry.transports.http import MAX_REDIRECTS
from ci_doctor.providers.git_origin import origin

TOKEN_ENV = "CI_DOCTOR_MATCHERS_TOKEN"  # noqa: S105 - a variable name
TOKEN_HOST_ENV = "CI_DOCTOR_MATCHERS_TOKEN_HOST"  # noqa: S105 - a variable name
#: ponytail: counts packed bytes, so a pack built to inflate hugely gets past it; cap the
#: inflated size if registries on untrusted hosts become a use case.
PACK_CAP = 64 * 1024 * 1024

_LOCATION = re.compile(r"git\+https://[^/@#?\s]+/[^@#?\s]+(@[^@#?\s]+)?(#subdirectory=[^#?\s]+)?")
_COMMIT = re.compile(r"[0-9a-f]{40}")

#: Location -> the commit last downloaded and its files, so one run reads one commit.
_SNAPSHOTS: dict[str, tuple[str, dict[str, bytes]]] = {}
_LOCK = threading.Lock()  # files are read in parallel; the first read downloads for all


class GitTransport(Transport):
    """Read a registry's files at a branch, a tag or a commit."""

    cacheable = True

    def locate(self, value: str) -> str:
        """Check the location's shape.

        Args:
            value: As written under `matchers.registries`.

        Returns:
            The location, unchanged.

        Raises:
            SetupError: If it has another shape, or holds credentials.
        """
        if not _LOCATION.fullmatch(value):
            raise SetupError("write git+https://host/repo[@ref][#subdirectory=folder], without credentials")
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
            alias: Unused; the errors name the registry already.
            location: The repository, ref and folder.
            rel: The file, relative to the folder.
            cap: The most bytes accepted.
            client: The run's HTTP client, for its timeout; dulwich brings its own.
            since: A cached copy's validators; the ETag is the commit it came from.

        Returns:
            The file, or `body=None` if the ref still points at the cached commit.

        Raises:
            Unreachable: On a connection error, a timeout or a 5xx.
            SetupError: If the repository, ref or file isn't there, or is over a cap.
        """
        url = urlsplit(location.removeprefix("git+"))
        try:
            with _LOCK:
                snapshot = _SNAPSHOTS.get(location)
                if rel == INDEX or snapshot is None:
                    snapshot = _refresh(location, client.timeout.read, since)
        except SetupError:
            raise
        except (NotGitRepository, HTTPUnauthorized):
            raise SetupError(f"no such repository, or it is private: {_why_private(url.netloc)}") from None
        except Exception as err:  # noqa: BLE001 - dulwich has no one type for an answer it can't read
            cause = err.__cause__
            if isinstance(cause, urllib3.exceptions.HTTPError) and not isinstance(cause, ValueError):
                raise Unreachable.after(outage(cause, url.hostname or url.netloc)) from None
            raise SetupError(f"git: {str(err) or type(err).__name__}") from None
        if snapshot is None:
            return Fetched(None, since or Validators())
        commit, files = snapshot
        if rel not in files:
            raise SetupError(f"{rel} is not in the repository at {commit[:12]}")
        if len(files[rel]) > cap:
            raise SetupError(f"{rel} is over the {cap}-byte cap")
        return Fetched(files[rel], Validators(etag=commit))


def _refresh(
    location: str, timeout: float | None, since: Validators | None
) -> tuple[str, dict[str, bytes]] | None:
    """Ask where the ref points now, and download that commit unless it is here already.

    Args:
        location: The repository, ref and folder.
        timeout: Seconds to wait on each connect and read.
        since: The caller's cached copy's validators.

    Returns:
        The commit and its files, or None if the cached copy came from it.
    """
    url = urlsplit(location.removeprefix("git+"))
    path, _, ref = url.path.partition("@")
    git = _connect(url.netloc, timeout)
    head = _resolve(git, path, ref)
    snapshot = _SNAPSHOTS.get(location)
    if snapshot and snapshot[0] != head:
        snapshot = None
        del _SNAPSHOTS[location]
    if since is not None and since.etag == head:
        return None
    if snapshot is None:
        snapshot = head, _download(git, path, head, url.fragment.removeprefix("subdirectory="))
        _SNAPSHOTS[location] = snapshot
    return snapshot


def _connect(host: str, timeout: float | None) -> HttpGitClient:
    """A git client for one host, under the same rules as the `https://` transport.

    Args:
        host: The host, with its port if any.
        timeout: Seconds to wait on each connect and read.

    Returns:
        The client. dulwich sends the token to `host` only, not where it redirects.
    """
    retries = urllib3.Retry(
        total=MAX_REDIRECTS,
        connect=0,
        read=0,
        other=0,
        status=0,
        status_forcelist=range(500, 600),  # raises, like any other outage
        allowed_methods=None,  # on a POST too
        respect_retry_after_header=False,  # it may ask for hours
    )
    headers = {"User-Agent": default_user_agent_string()}
    context = verify if isinstance(verify := trust(), ssl.SSLContext) else None
    proxies = {} if proxy_bypass(host) else getproxies()
    if address := proxies.get("https") or proxies.get("all"):
        proxy = httpx.Proxy(address if "://" in address else f"http://{address}")
        auth = urllib3.make_headers(proxy_basic_auth=":".join(proxy.auth)) if proxy.auth else None
        pool = urllib3.ProxyManager(
            str(proxy.url), proxy_headers=auth, headers=headers, retries=retries, ssl_context=context
        )
    else:
        pool = urllib3.PoolManager(headers=headers, retries=retries, ssl_context=context)
    pool.key_fn_by_scheme = {"https": pool.key_fn_by_scheme["https"]}  # refuses a redirect to http
    token = _token(host)
    username = "gitlab-ci-token" if token else None  # what a GitLab job token needs; others take any
    return HttpGitClient(
        f"https://{host}", pool_manager=pool, timeout=timeout, username=username, password=token
    )


def _token(host: str) -> str | None:
    """The token, if it is meant for this host.

    That is the host the environment names, else the CI server's, else, on a laptop, the one
    this repo was cloned from. Never the config's: a pull request can edit the registry's
    location, and must not get the token sent elsewhere.

    Args:
        host: The registry's host.

    Returns:
        The token, or None.
    """
    if not (token := os.environ.get(TOKEN_ENV)):
        return None
    server = os.environ.get("CI_SERVER_URL") or os.environ.get("GITHUB_SERVER_URL")
    trusted = os.environ.get(TOKEN_HOST_ENV) or (urlsplit(server).netloc if server else origin()[0])
    return token if host == trusted else None


def _why_private(host: str) -> str:
    """What to do about a private repository that couldn't be read.

    Args:
        host: The registry's host.

    Returns:
        Whether the token is unset, was kept from this host, or was refused. Never the token.
    """
    if not os.environ.get(TOKEN_ENV):
        return f"set {TOKEN_ENV} to a token that can read it"
    if _token(host) is None:
        return (
            f"{TOKEN_ENV} was not sent to {host}. If you trust it, set {TOKEN_HOST_ENV}={shlex.quote(host)}"
        )
    return f"{host} did not accept {TOKEN_ENV}, or it can't read this repository"


def _resolve(git: HttpGitClient, path: str, ref: str) -> str:
    """The object a ref points at.

    Args:
        git: The host's client.
        path: The repository.
        ref: A tag, a branch or a full commit hash; empty for the default branch.

    Returns:
        Its hash.

    Raises:
        SetupError: If there is no such tag or branch.
    """
    if _COMMIT.fullmatch(ref):
        return ref
    names = [f"refs/tags/{ref}".encode(), f"refs/heads/{ref}".encode()] if ref else [b"HEAD"]
    refs = git.get_refs(path, ref_prefix=names).refs
    for name in names:
        if found := refs.get(name):
            return found.decode()
    raise SetupError(f"no branch or tag {ref or 'HEAD'!r}")


def _download(git: HttpGitClient, path: str, commit: str, folder: str) -> dict[str, bytes]:
    """Fetch a commit's file list, then its YAML files in one request.

    Args:
        git: The host's client.
        path: The repository.
        commit: The commit, or a tag of it.
        folder: The registry's folder; empty for the root.

    Returns:
        Each regular `.yaml` file under the folder, by its path from there.

    Raises:
        SetupError: If it isn't a commit, or is over `PACK_CAP`.
    """
    store = MemoryObjectStore()
    root = ObjectID(commit.encode())
    _fetch(git, path, store, [root])
    target = peel_sha(store, root)[1]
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


def _fetch(git: HttpGitClient, path: str, store: MemoryObjectStore, wants: list[ObjectID]) -> None:
    """Fetch a commit without its file contents, or the files asked for, into the store.

    Args:
        git: The host's client.
        path: The repository.
        store: Where they go.
        wants: Their hashes.

    Raises:
        SetupError: If the answer is over `PACK_CAP`, or the host only serves a repository's files.
    """
    pack, commit, _ = store.add_pack()

    def want(*_args: object, **_kwargs: object) -> list[ObjectID]:
        if git.dumb:  # dulwich would download the whole history, past `PACK_CAP`
            raise SetupError("the host serves the repository as plain files, not over git's protocol")
        return wants

    def write(data: bytes) -> int:
        if pack.tell() + len(data) > PACK_CAP:
            raise SetupError(f"the repository's answer is over the {PACK_CAP}-byte cap")
        return pack.write(data)

    git.fetch_pack(
        path,
        want,
        ObjectStoreGraphWalker([], lambda _sha: []),
        write,
        depth=1,
        ref_prefix=[b"HEAD"],  # the wants are hashes, so don't list every branch and tag
        filter_spec=b"blob:none",  # a server that can't filter sends the contents too
    )
    commit()
