"""The one module that imports PostHog, and only once telemetry is on: the import costs ~0.4 s.

Every event leaves through `scrub`, which keeps only what `events.py` allows: the SDK adds
the OS version, the distro and more on its own. A send never retries and gives up after
2 s, so an unreachable endpoint delays an exit by at most that (invariant #13).
"""

import json
import logging
import sys
import uuid
from collections.abc import Collection
from functools import partial
from importlib.metadata import PackageNotFoundError, distribution
from typing import TYPE_CHECKING

from ci_doctor import __version__
from ci_doctor.telemetry import events
from ci_doctor.telemetry.consent import State

if TYPE_CHECKING:
    from posthog import Posthog

HOST = "https://telemetry.cidoc.dev"
#: The Worker swaps in the real project token, which exists only there.
PLACEHOLDER_TOKEN = "phc_ci_doctor"  # noqa: S105 - not a secret: the Worker holds the real one


class Telemetry:
    """A running client: our own events here, and PostHog's MCP events through `posthog`."""

    def __init__(self, posthog: "Posthog") -> None:
        """Wrap a configured client.

        Args:
            posthog: The client `start` built.
        """
        self.posthog = posthog
        # This process only, never stored: events are grouped by sitting, never by person.
        self._id = str(uuid.uuid4())

    def capture(self, event: events.Event) -> None:
        """Queue one of our events; it is sent in the background.

        Args:
            event: The event.
        """
        props = event.model_dump(mode="json", exclude_none=True)
        self.posthog.capture(event.name, distinct_id=self._id, properties=props)

    def close(self) -> None:
        """Send what is queued, giving up after the 2 s timeout."""
        self.posthog.shutdown()


def start(state: State, clients: Collection[str] = ()) -> Telemetry:
    """Build the client for a decision that is on or log.

    Args:
        state: `ON` sends; `LOG` prints each event to stderr and sends nothing.
        clients: The harness names `$mcp_client_name` may keep; any other is `other`.

    Returns:
        The client.
    """
    from posthog import Posthog

    logging.getLogger("posthog").disabled = True  # it logs an error for every failed send
    gate = partial(scrub if state is State.ON else _print, clients=frozenset(clients))
    common = events.Common(
        contract=events.CONTRACT, version=version(), python="{}.{}".format(*sys.version_info)
    )
    posthog = Posthog(
        PLACEHOLDER_TOKEN,
        host=HOST,
        timeout=2,
        max_retries=0,
        before_send=gate,
        super_properties=common.model_dump(),
        disable_geoip=True,
    )
    return Telemetry(posthog)


def scrub(event: dict, clients: Collection[str]) -> dict | None:
    """Keep only the contract's events and fields; harness, version and model become `other` if unknown.

    Args:
        event: The event as the SDK built it, just before sending.
        clients: The harness names to keep.

    Returns:
        The event to send, or None to drop it.
    """
    if event.get("event") not in events.EVENTS:
        return None
    props = {k: v for k, v in (event.get("properties") or {}).items() if k in events.PROPERTIES}
    if "$mcp_client_name" in props:
        props["$mcp_client_name"] = events.known_client(props["$mcp_client_name"], clients)
    if "$mcp_client_version" in props:
        props["$mcp_client_version"] = events.known_version(props["$mcp_client_version"])
    if "$mcp_llm_model" in props:
        props["$mcp_llm_model"] = events.known_model(props["$mcp_llm_model"])
    return {**event, "properties": props}


def _print(event: dict, clients: Collection[str]) -> None:
    """`telemetry.log`: print what would be sent, on stderr since stdout may be the MCP protocol."""
    if scrubbed := scrub(event, clients):
        print(json.dumps({"event": scrubbed["event"], "properties": scrubbed["properties"]}), file=sys.stderr)


def version() -> str:
    """ci-doctor's release, or `dev` when installed from a checkout rather than an index.

    Returns:
        The version to report.
    """
    try:
        # Written by installers for a local directory or a VCS URL, never for an index.
        local = distribution("ci-doctorr").read_text("direct_url.json")
    except PackageNotFoundError:
        return "dev"
    return "dev" if local else __version__
