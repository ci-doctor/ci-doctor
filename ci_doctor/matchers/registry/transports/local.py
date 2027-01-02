"""A registry on disk: a path, or a `file://` URL."""

import shlex
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname

import httpx

from ci_doctor.errors import SetupError
from ci_doctor.matchers.models import INDEX
from ci_doctor.matchers.registry.transports import Fetched, Transport, Validators
from ci_doctor.matchers.validate import contained


class LocalTransport(Transport):
    """Read a registry directory, every file contained by its real path."""

    def locate(self, value: str) -> str:
        """A path as written; a `file://` URL as its decoded path.

        Args:
            value: As written under `matchers.registries`.

        Returns:
            The directory's path.
        """
        parts = urlsplit(value)
        return url2pathname(parts.path) if parts.scheme == "file" else value  # file:///C:/x on Windows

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
        """Read a file from a registry on disk, contained by its real path.

        Args:
            alias: Unused; a local read has nothing to warn about.
            location: The directory.
            rel: The file, relative to it.
            cap: The most bytes accepted.
            client: Unused.
            since: Unused; a disk read is never cached.

        Returns:
            The file.

        Raises:
            SetupError: If it can't be read, is over `cap`, or resolves outside the registry.
        """
        path = contained(Path(location), rel)
        try:
            if path.exists() and not path.is_file():
                raise SetupError(f"{rel} is not a regular file")  # a FIFO would block the read forever
            with path.open("rb") as f:
                body = f.read(cap + 1)  # bounded even if the file grows while it is read
        except OSError as err:
            if not Path(location).is_dir():
                raise SetupError(
                    "there is no such folder. Check the path; a web address starts with https://, "
                    "a git repository's with git+https://."
                ) from None
            if rel == INDEX and isinstance(err, FileNotFoundError):
                build = f"ci-doctor registry index {shlex.quote(location)}"
                raise SetupError(f"the folder has no {rel}. If it is your registry, run `{build}`.") from None
            raise SetupError(f"{rel}: {err.strerror or err}") from None
        if len(body) > cap:
            raise SetupError(f"{rel} is over the {cap}-byte cap")
        return Fetched(body)
