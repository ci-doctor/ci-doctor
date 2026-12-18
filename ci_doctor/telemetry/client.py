"""The one module that imports PostHog, and only once someone has said yes: the import costs ~0.4 s.

PostHog's MCP instrumentation does the capturing, with everything that could carry content
turned off. `scrub` is the backstop: only the names in `EVENTS` and `PROPERTIES` leave,
which is also the list the endpoint accepts (`ci-doctor telemetry schema`).
"""

import logging
import re
import sys
from collections.abc import Callable

from ci_doctor.telemetry import TELEMETRY_CONTRACT_VERSION

HOST = "https://telemetry.cidoc.dev"
#: The endpoint swaps in the real project token, which exists only there.
PLACEHOLDER_TOKEN = "phc_ci_doctor"  # noqa: S105 - not a secret: the endpoint holds the real one

EVENTS = frozenset({"$mcp_initialize", "$mcp_tools_list", "$mcp_tool_call"})
PROPERTIES = frozenset(
    {
        "contract",
        "$os",
        "$python_version",
        "$lib",
        "$lib_version",
        "$geoip_disable",
        "$mcp_source",
        "$mcp_server_name",
        "$mcp_server_version",
        "$mcp_protocol_version",
        "$mcp_client_name",
        "$mcp_client_version",
        "$mcp_llm_model",
        "$mcp_llm_model_source",
        "$mcp_tool_name",
        "$mcp_listed_tool_names",
        "$mcp_duration_ms",
        "$mcp_is_error",
    }
)

#: Model families `$mcp_llm_model` may name; any other model, a fine-tune's name say, is `other`.
MODEL_FAMILIES = (
    "claude", "gpt", "o1", "o3", "o4", "codex", "gemini", "gemma", "grok", "mistral", "codestral",
    "devstral", "magistral", "llama", "qwen", "deepseek", "kimi", "glm", "minimax", "nova", "phi",
)  # fmt: skip
PYTHON = f"{sys.version_info.major}.{sys.version_info.minor}"
_WORD = re.compile(r"[A-Za-z0-9][\w.+ -]{0,59}")


def instrument(server: object) -> Callable[[], None]:
    """Send PostHog's MCP events for `server`: which tools ran, how long, and the agent and its model.

    Never the arguments, the results, error text or an intent; the one schema change is
    the optional `llm_model` argument the SDK adds to each tool.

    Args:
        server: The MCP server, before it runs.

    Returns:
        What sends the queued events on exit, giving up after 2 s (invariant #13).
    """
    from posthog import Posthog
    from posthog.mcp import MCPAnalyticsOptions
    from posthog.mcp import instrument as capture

    logging.getLogger("posthog").disabled = True  # it logs an error for every failed send
    posthog = Posthog(
        PLACEHOLDER_TOKEN,
        host=HOST,
        timeout=2,
        max_retries=0,
        before_send=scrub,
        # The SDK doesn't send the Python version; major.minor is all we support by.
        super_properties={"contract": TELEMETRY_CONTRACT_VERSION, "$python_version": PYTHON},
        disable_geoip=True,
    )
    options = MCPAnalyticsOptions(
        context=False,
        enable_conversation_id=False,
        enable_exception_autocapture=False,
        capture_parameters=False,
        capture_responses=False,
        capture_error_messages=False,
    )
    capture(server, posthog, options)
    return posthog.shutdown


def scrub(event: dict) -> dict | None:
    """Keep only the listed events and fields; a name that isn't one short word becomes `other`.

    Args:
        event: The event as the SDK built it, just before sending.

    Returns:
        The event to send, or None to drop it.
    """
    if event.get("event") not in EVENTS:
        return None
    props = {k: v for k, v in (event.get("properties") or {}).items() if k in PROPERTIES}
    for key in ("$mcp_client_name", "$mcp_client_version"):
        if key in props and not (isinstance(props[key], str) and _WORD.fullmatch(props[key])):
            props[key] = "other"
    if "$mcp_llm_model" in props:
        props["$mcp_llm_model"] = _model(props["$mcp_llm_model"])
    return {**event, "properties": props}


def _model(value: object) -> str:
    """The model without its provider (`anthropic/`) or tag (`:32b`), when it is a known family."""
    if not isinstance(value, str):
        return "other"
    model = value.lower().rsplit("/", 1)[-1].split(":", 1)[0]
    return model if _WORD.fullmatch(model) and model.startswith(MODEL_FAMILIES) else "other"
