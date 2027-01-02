"""How a registry's files are read: one transport per kind of location, picked by its shape.

The same shape as `providers/registry.py`: an interface, one module per transport,
and a table mapping a name to a dotted path imported on demand. The table holds
paths rather than classes so this module never imports its own submodules, which
import the interface from here.

A transport raises a bare `SetupError(cause)`; `registry.py` wraps it once with the
registry's alias and location, so every loading error has the same shape.
"""

import os
import re
import ssl
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from importlib import import_module
from typing import ClassVar
from urllib.parse import urlsplit

import httpx

from ci_doctor.errors import SetupError
from ci_doctor.lib.files import ENCODING
from ci_doctor.lib.outage import Outage
from ci_doctor.lib.tls import tls_verify

#: Transport name -> its class.
TRANSPORTS: dict[str, str] = {
    "local": "ci_doctor.matchers.registry.transports.local:LocalTransport",
    "http": "ci_doctor.matchers.registry.transports.http:HttpTransport",
    "git": "ci_doctor.matchers.registry.transports.git:GitTransport",
}

#: Possessive, so a long run with no `@` after it fails once instead of backtracking.
_USERINFO = re.compile(r"://[^/@\s]++@")
#: A signed address or a `?token=` is a secret too.
_QUERY = re.compile(r"(://[^\s?]*+)\?\S+")


class Unreachable(SetupError):
    """The registry didn't answer: a connection error, a timeout, or a 5xx.

    Unlike a 404 or a bad file, an outage is the registry's, not the setup's, so
    a run that has the index cached carries on with it.
    """

    def __init__(self, message: str, *, offline: bool = False) -> None:
        """Build the error.

        Args:
            message: What happened and what to do.
            offline: Whether this machine may have no way to reach it, so a copy would help.
        """
        super().__init__(message)
        self.offline = offline

    @classmethod
    def after(cls, failed: Outage) -> "Unreachable":
        """The error for a failed connection."""
        return cls(failed.text, offline=failed.unreachable)


@dataclass(frozen=True)
class Validators:
    """What a cached response is revalidated with (RFC 9110 conditional requests).

    Attributes:
        etag: The response's `ETag`, sent back as `If-None-Match`.
        last_modified: Its `Last-Modified`, sent back as `If-Modified-Since` when there is no ETag.
    """

    etag: str | None = None
    last_modified: str | None = None


@dataclass(frozen=True)
class Fetched:
    """One file as a transport read it.

    Attributes:
        body: Its bytes, or None when the server answered `304`: unchanged since `since`.
        validators: The response's validators, to revalidate it with next time.
        max_age: Seconds the response stays fresh (`Cache-Control: max-age` minus `Age`); 0 if unsaid.
    """

    body: bytes | None
    validators: Validators = field(default_factory=Validators)
    max_age: float = 0.0


class Transport(ABC):
    """Read files from one kind of registry location."""

    #: Whether the registry cache keeps what this transport reads.
    cacheable: ClassVar[bool] = False

    @abstractmethod
    def locate(self, value: str) -> str:
        """Normalise a configured location to the directory holding `index.yaml`.

        Args:
            value: As written under `matchers.registries`.

        Returns:
            The location every later :meth:`read` is given.

        Raises:
            SetupError: If this transport refuses the location.
        """

    @abstractmethod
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
        """Read one file of a registry, as the bytes its index hashes.

        Args:
            alias: The registry's alias, for warnings.
            location: Its directory, from :meth:`locate`.
            rel: The file, relative to that directory (already path-checked by `Index`).
            cap: The most bytes accepted.
            client: The run's shared HTTP client.
            since: A cached copy's validators: a transport that can ask "changed since?"
                may answer with `body=None`. Others ignore it.

        Returns:
            The file, or `body=None` if it is unchanged since `since`.

        Raises:
            SetupError: If it can't be read, is over `cap`, or leaves the registry.
        """


def trust() -> ssl.SSLContext | bool:
    """What a registry's certificate is checked against, for httpx's `verify=`.

    Returns:
        A context trusting `REQUESTS_CA_BUNDLE` or `CURL_CA_BUNDLE`; True when neither is set.

    Raises:
        SetupError: If the file it names cannot be read.
    """
    try:
        return tls_verify(None, True, os.environ)
    except ValueError as err:
        raise SetupError(str(err)) from None


def redact(text: str) -> str:
    """Hide the credentials in a URL: `https://user:token@host`, and anything after a `?`.

    Args:
        text: A message that may quote a registry location.

    Returns:
        The message with every URL's userinfo and query replaced by `***`.
    """
    return _QUERY.sub(r"\1?***", _USERINFO.sub("://***@", text))


def decode(rel: str, body: bytes) -> str:
    """UTF-8 text, or a `SetupError` naming the file.

    Args:
        rel: The file.
        body: Its bytes.

    Returns:
        The decoded text.

    Raises:
        SetupError: If the bytes are not UTF-8.
    """
    try:
        return body.decode(ENCODING)
    except UnicodeDecodeError:
        raise SetupError(f"{rel} is not UTF-8 text") from None


def _kind(location: str) -> str:
    """Which transport serves a location.

    Args:
        location: A configured location, or one already normalised by a transport.

    Returns:
        A `TRANSPORTS` key.

    Raises:
        SetupError: On a malformed address, or a scheme no transport serves.
    """
    try:
        scheme = urlsplit(location).scheme
    except ValueError:
        raise SetupError("not a usable address. Write it like https://host/folder/.") from None
    if scheme in ("http", "https"):
        return "http"
    if scheme == "git+https":
        return "git"
    if scheme == "file" or len(scheme) <= 1:  # one letter is a Windows drive, not a scheme
        return "local"
    raise SetupError(f"unsupported scheme {scheme!r}: use a path, file://, http(s):// or git+https://")


def transport_for(location: str) -> Transport:
    """Build the transport for a location.

    Args:
        location: A configured location, or one already normalised by a transport.

    Returns:
        A :class:`Transport`.

    Raises:
        SetupError: On a scheme no transport serves.
    """
    module, _, name = TRANSPORTS[_kind(location)].partition(":")
    return getattr(import_module(module), name)()
