"""The one PostHog client for this process; call sites reach it through `get_client()`."""

import atexit
import logging
import os
import sys
from pathlib import Path
from typing import Any

from dotenv import dotenv_values, find_dotenv
from posthog import Posthog

_TOKEN = "POSTHOG_PROJECT_TOKEN"  # noqa: S105 - the env var's name; the token itself is public
_HOST = "POSTHOG_HOST"

# A logger of its own, outside the `ci_doctor` tree: only lines written to it are exported.
_LOGGER_NAME = "ci_doctor_telemetry"

_client: Posthog | None = None
_resolved = False
_log_provider: Any = None  # the OTel LoggerProvider behind the PostHog logger, once built
_logger_resolved = False


def _load_posthog_env() -> None:
    """Fill unset `POSTHOG_*` variables from the `.env` in the working directory, if any.

    Only PostHog's own keys are taken: the rest of a project's `.env` is not ci-doctor's to read.
    """
    path = find_dotenv(usecwd=True)
    if not path or not Path(path).is_file():
        return
    for key, value in dotenv_values(path).items():
        if key.startswith("POSTHOG_") and value is not None:
            os.environ.setdefault(key, value)


def get_client(*, always_warn: bool = False) -> Posthog | None:
    """The process's PostHog client, built on first use; None when PostHog is not configured.

    A missing token never breaks the command: it is a warning on stderr (never stdout, which
    can carry the MCP protocol), silenced in production unless `always_warn`.

    Args:
        always_warn: Warn about a missing token even in production, for a process nobody
            watches boot, such as the stdio MCP server.

    Returns:
        The client, or None when `POSTHOG_PROJECT_TOKEN` is unset or blank.
    """
    global _client, _resolved  # noqa: PLW0603 - one client per process, built once
    if _resolved:
        return _client
    _resolved = True

    _load_posthog_env()
    token = (os.environ.get(_TOKEN) or "").strip()
    if not token:
        env = (os.environ.get("ENV") or os.environ.get("PYTHON_ENV") or "development").lower()
        if always_warn or env != "production":
            print(
                f"{_TOKEN} variable required by PostHog is missing or un-configured, this causes "
                f"events to be silently missed. This error stops appearing once {_TOKEN} is configured",
                file=sys.stderr,
            )
        return None

    _client = Posthog(
        token,
        host=(os.environ.get(_HOST) or "").strip() or None,
        debug=os.environ.get("POSTHOG_DEBUG", "").lower() == "true",
        enable_exception_autocapture=True,
    )
    atexit.register(_shutdown)
    return _client


def get_logger() -> logging.Logger | None:
    """The logger whose lines are exported to PostHog Logs; None when that is not set up.

    Only lines written to this logger leave the machine: the app's own `ci_doctor.*` loggers are
    not attached to the exporter, and this one does not propagate to the root logger, so it adds
    nothing to the terminal. To export the app's existing logs too, add
    `logging.getLogger("ci_doctor").addHandler(handler)` with this logger's handler.

    Returns:
        The logger, or None when PostHog is unconfigured or the OpenTelemetry log packages are
        missing. Building it never raises and never waits on the network.
    """
    global _log_provider, _logger_resolved  # noqa: PLW0603 - one exporter per process, built once
    logger = logging.getLogger(_LOGGER_NAME)
    if _logger_resolved:
        return logger if _log_provider is not None else None
    _logger_resolved = True
    try:
        client = get_client()
        if client is None:
            return None
        from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
        from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
        from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
        from opentelemetry.sdk.resources import Resource

        host = str(client.host).rstrip("/")
        exporter = OTLPLogExporter(
            endpoint=f"{host}/i/v1/logs",
            headers={"Authorization": f"Bearer {client.api_key}"},
            timeout=5,
        )
        provider = LoggerProvider(resource=Resource.create({"service.name": "ci-doctor"}))
        provider.add_log_record_processor(BatchLogRecordProcessor(exporter))  # batches off-thread
        logger.addHandler(LoggingHandler(level=logging.INFO, logger_provider=provider))
        logger.setLevel(logging.INFO)
        logger.propagate = False
        _log_provider = provider
        return logger
    except Exception:  # noqa: BLE001 - log export is optional; never fail the command for it
        return None


def capture_exception(exc: BaseException) -> None:
    """Report an exception the command caught itself, so it still reaches PostHog.

    Exceptions nobody catches are reported by the SDK's own exception autocapture; this is for
    the one place that catches them all. Analytics never fail the command.

    Args:
        exc: The exception to report.
    """
    try:
        client = get_client()
        if client:
            client.capture_exception(exc)
    except Exception:  # noqa: BLE001, S110 - reporting must never mask the original failure
        pass


def _shutdown() -> None:
    """Flush queued events and log records at exit; analytics must never fail or stall the command."""
    if _log_provider is not None:
        try:
            _log_provider.shutdown()
        except Exception:  # noqa: BLE001, S110 - a failed flush is not the command's failure
            pass
    if _client is None:
        return
    try:
        _client.shutdown()
    except Exception:  # noqa: BLE001, S110 - a failed flush is not the command's failure
        pass
