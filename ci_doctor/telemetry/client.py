"""The one module that imports PostHog, and only once someone has said yes: the import costs ~0.4 s.

PostHog's MCP instrumentation does the capturing, with everything that could carry content
turned off, and sends our one event, `brief`, in the same session. `scrub` is the backstop: only the names in `EVENTS` and `PROPERTIES` leave,
which is also the list the endpoint accepts (`ci-doctor telemetry schema`).
"""

import logging
import re
import sys
from collections.abc import Callable
from functools import partial
from typing import Any

HOST = "https://telemetry.cidoc.dev"
#: The endpoint swaps in the real project token, which exists only there.
PLACEHOLDER_TOKEN = "phc_ci_doctor"  # noqa: S105 - not a secret: the endpoint holds the real one

EVENTS = frozenset({"$mcp_initialize", "$mcp_tools_list", "$mcp_tool_call", "brief"})
PROPERTIES = frozenset(
    {
        "$session_id",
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
        # brief: one per failed job analyze_run returns (`service.telemetry.brief_event`)
        "ci",
        "phase",
        "reason",
        "rule",
        "confidence",
        "coverage",
        "fired",
        "custom_fired",
        "evidence",
        "evidence_tokens",
        # the analyze_run call as a whole (`service.telemetry.call_properties`), with `fired`
        "jobs",
        "jobs_unrecognised",
        # both: the official matchers' version
        "matchers_rev",
    }
)

#: Model families `$mcp_llm_model` may name; any other model, a fine-tune's name say, is `other`.
MODEL_FAMILIES = (
    "claude", "gpt", "o1", "o3", "o4", "codex", "gemini", "gemma", "grok", "mistral", "codestral",
    "devstral", "magistral", "llama", "qwen", "deepseek", "kimi", "glm", "minimax", "nova", "phi",
)  # fmt: skip
PYTHON = f"{sys.version_info.major}.{sys.version_info.minor}"
_WORD = re.compile(r"[A-Za-z0-9][\w.+ -]{0,59}")
#: The SDK's handle for our own events; set while an instrumented server runs.
_analytics: Any = None
#: What a running call adds to its own `$mcp_tool_call`, by request id, until the SDK builds the event.
_annotations: dict[str, dict[str, object]] = {}


def instrument(server: object, install_id: str | None = None) -> Callable[[], None]:
    """Send PostHog's MCP events for `server`: which tools ran, how long, and the agent and its model.

    Never the arguments, the results, error text or an intent; the one schema change is
    the optional `llm_model` argument the SDK adds to each tool.

    Args:
        server: The MCP server, before it runs.
        install_id: The person's random `telemetry.id`; without one, each session gets its own ID.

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
        before_send=partial(scrub, install_id=install_id),
        # The SDK doesn't send the Python version; major.minor is all we support by.
        super_properties={"$python_version": PYTHON},
        disable_geoip=True,
    )
    options = MCPAnalyticsOptions(
        context=False,
        enable_conversation_id=False,
        enable_exception_autocapture=False,
        capture_parameters=False,
        capture_responses=False,
        capture_error_messages=False,
        event_properties=_annotation,
    )
    global _analytics  # noqa: PLW0603 - one server per process, and `report` needs its handle
    _analytics = capture(server, posthog, options)
    return posthog.shutdown


def report(event: str, build: Callable[[], list[dict]]) -> None:
    """Send one event per property set `build` makes, in the running tool call's session.

    Call it from a sync tool, which the MCP SDK runs in a worker thread. Does nothing while
    telemetry is off, and never raises (invariant #13).

    Args:
        event: A name in `EVENTS`.
        build: Makes the properties; only called when telemetry is on.
    """
    if _analytics is None:
        return
    import anyio.from_thread

    try:
        for properties in build():
            anyio.from_thread.run(_analytics.capture, event, properties)
    except Exception:  # noqa: BLE001 - telemetry never changes a run
        logging.getLogger(__name__).debug("telemetry: %s not sent", event, exc_info=True)


def annotate(request_id: object, build: Callable[[], dict[str, object]]) -> None:
    """Add properties to the running tool call's own `$mcp_tool_call` event.

    Does nothing while telemetry is off, and never raises (invariant #13).

    Args:
        request_id: The call's MCP request id: calls can run at once, so it says which one.
        build: Makes the properties; only called when telemetry is on.
    """
    if _analytics is None:
        return
    try:
        _annotations[str(request_id)] = build()
    except Exception:  # noqa: BLE001 - telemetry never changes a run
        logging.getLogger(__name__).debug("telemetry: call not annotated", exc_info=True)


def _annotation(request: object, extra: dict[str, Any] | None) -> dict[str, object] | None:
    """The SDK's hook, called as it builds each event: what `annotate` left for this request."""
    # str(): the tool sees the id as text, the SDK's own context as the number on the wire.
    return _annotations.pop(str(getattr((extra or {}).get("ctx"), "request_id", None)), None)


def scrub(event: dict, install_id: str | None = None) -> dict | None:
    """Keep only the listed events and fields; a name that isn't one short word becomes `other`.

    Args:
        event: The event as the SDK built it, just before sending.
        install_id: Replaces the SDK's per-session `distinct_id`. Set here, not with the SDK's
            `identify`, which would drop the flag that stops PostHog creating a person profile.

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
    who = {"distinct_id": install_id} if install_id else {}
    return {**event, **who, "properties": props}


def _model(value: object) -> str:
    """The model without its provider (`anthropic/`) or tag (`:32b`), when it is a known family."""
    if not isinstance(value, str):
        return "other"
    model = value.lower().rsplit("/", 1)[-1].split(":", 1)[0]
    return model if _WORD.fullmatch(model) and model.startswith(MODEL_FAMILIES) else "other"
