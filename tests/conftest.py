"""Air-gap guard: no test may open a real network connection. Plus one shared registry.

Everything is exercised against in-memory doubles, so any real socket connect is
a bug (a dependency that quietly started phoning home — exactly the regression
that would surface only in the one environment where it can't be debugged).
"""

import os
import socket
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Never

import pytest
from prompt_toolkit.input import PipeInput

from tests import support

# In a worktree, git hooks run with GIT_DIR set, and it beats the cwd: a test's
# `git commit` in tmp_path would land in the real repository.
for _name in [name for name in os.environ if name.startswith("GIT_")]:
    del os.environ[_name]


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Block every real socket connection for the duration of a test.

    Autouse, so no test can opt out by forgetting to request it.

    Args:
        monkeypatch: pytest fixture used to patch the socket module.
    """

    def guard(*args: object, **kwargs: object) -> Never:
        """Stand in for socket connect/create_connection.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("network access is not allowed in tests (air-gap guarantee)")

    real_connect = socket.socket.connect

    def connect(sock: socket.socket, address: object) -> None:
        """Loopback only: Windows builds asyncio's socketpair by connecting to itself.

        Raises:
            RuntimeError: For any other address.
        """
        if isinstance(address, tuple) and address[0] in ("127.0.0.1", "::1"):
            return real_connect(sock, address)
        guard()

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "create_connection", guard)


@pytest.fixture(autouse=True)
def _user_config_dir(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the user config at an empty directory, so the developer's own never leaks in.

    Args:
        tmp_path_factory: pytest fixture for a fresh directory.
        monkeypatch: pytest fixture used to patch click's app dir.

    Returns:
        The directory `config.yml` lives in; tests that need a user config write it there.
    """
    home = tmp_path_factory.mktemp("user-config")
    monkeypatch.setattr("click.get_app_dir", lambda _name: str(home))
    return home


@pytest.fixture(scope="session")
def fx_registry(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The two-matcher Python registry from `tests.support`, shared read-only.

    Args:
        tmp_path_factory: pytest fixture for a session-wide directory.

    Returns:
        The registry directory. Tests that edit a registry write their own.
    """
    return support.py_registry(tmp_path_factory.mktemp("registry"))


@pytest.fixture(autouse=True)
def _private_cache(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test gets its own registry cache, never the user's.

    Args:
        tmp_path_factory: pytest fixture for a fresh directory.
        monkeypatch: pytest fixture to swap the default cache location.
    """
    root = tmp_path_factory.mktemp("cache")
    monkeypatch.setattr("ci_doctor.matchers.registry.cache.default_root", lambda: root)


@pytest.fixture(autouse=True)
def _wide_log_console(monkeypatch: pytest.MonkeyPatch) -> None:
    """Log lines never wrap in tests: a long temp path (macOS, Windows) must not split a match.

    Args:
        monkeypatch: pytest fixture to widen the console.
    """
    from ci_doctor.cli._console.terminal import LOG_CONSOLE

    monkeypatch.setattr(LOG_CONSOLE, "width", 10_000)


@pytest.fixture
def watching(monkeypatch: pytest.MonkeyPatch) -> None:
    """A person watches stdout and stderr: our marks and the spinner are on.

    Args:
        monkeypatch: pytest fixture to replace `watched` in every module that uses it.
    """
    import ci_doctor.cli
    from ci_doctor.cli._console import terminal

    original = terminal.watched
    for name, module in list(sys.modules.items()):
        if name.startswith(ci_doctor.cli.__name__) and getattr(module, "watched", None) is original:
            monkeypatch.setattr(module, "watched", lambda _stream: not terminal.plain())


@pytest.fixture
def keys() -> Iterator[PipeInput]:
    """The terminal the prompts read: `keys.send_text(DOWN + SPACE + ENTER)` types those keys.

    `keys.close()` is end of input: a question still waiting raises `KeyboardInterrupt`.

    Yields:
        The pipe the prompts read keystrokes from.
    """
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        yield pipe
