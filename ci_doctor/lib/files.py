"""Writing a user's file without ever half-writing it."""

import os
import stat
import tempfile
from pathlib import Path

from ci_doctor.errors import SetupError

#: How ci-doctor reads and writes every text file and decodes every body: never the
#: locale's encoding, which differs on Windows.
#:
#: Must stay UTF-8. RE2 matches UTF-8 bytes (`lib/regex.py`, `core/redact.py`), and
#: fixtures, `.expected` files, matcher files and config are all UTF-8 on disk, so any
#: other value breaks matching and redaction and misreads every existing file.
ENCODING = "utf-8"


def atomic_write(path: Path, text: str) -> None:
    """Replace a file's contents with text, in one rename (see :func:`atomic_write_bytes`).

    Args:
        path: The file; created if missing.
        text: Its new contents, written as UTF-8 with no newline translation.

    Raises:
        SetupError: If the file can't be written, e.g. its directory is missing.
    """
    atomic_write_bytes(path, text.encode(ENCODING))


def atomic_write_bytes(path: Path, body: bytes) -> None:
    """Replace a file's contents in one rename, keeping it the same file.

    A concurrent reader sees the old file or the new one, never half of either.
    Writes through a symlink and keeps the mode; a new file gets `0o666 & ~umask`.

    Args:
        path: The file; created if missing.
        body: Its new contents, byte for byte.

    Raises:
        SetupError: If the file can't be written, e.g. its directory is missing.
    """
    try:
        real = path.resolve()
        mode = stat.S_IMODE(real.stat().st_mode)
    except FileNotFoundError:
        umask = os.umask(0o077)  # the only way to read it is to set it; probe with a safe value
        os.umask(umask)
        mode = 0o666 & ~umask
    except (OSError, RuntimeError) as err:  # RuntimeError: a link to itself, before Python 3.13
        raise _cant_write(path, err) from None
    try:
        fd, tmp = tempfile.mkstemp(dir=real.parent, prefix=f".{real.name}.")
    except OSError as err:
        raise _cant_write(path, err) from None
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(body)
        os.chmod(tmp, mode)
        os.replace(tmp, real)
    except BaseException as err:
        Path(tmp).unlink(missing_ok=True)
        if isinstance(err, OSError):
            raise _cant_write(path, err) from None
        raise


def _cant_write(path: Path, err: Exception) -> SetupError:
    if isinstance(err, FileNotFoundError):
        why = f"the folder {path.resolve().parent} doesn't exist. Create it first"
    elif isinstance(err, PermissionError):
        why = f"permission denied. Check who owns it and {path.parent}"
    else:
        why = getattr(err, "strerror", None) or str(err)
    return SetupError(f"Can't write {path}: {why}.")
