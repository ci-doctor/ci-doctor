"""LLM backends: one `PydanticAILLMClient` per run, over the model `llm.backend` names.

A backend is a provider Pydantic AI ships itself, built through `infer_model` from the
constructor arguments it accepts; only `openai` overrides that, to pick Chat Completions
or Responses. Each needs its own pip extra, and its SDK is imported only when used.

TLS trust comes from the environment (`SSL_CERT_FILE`, `AWS_CA_BUNDLE`): each SDK builds
its own HTTP client, and ours would override its timeouts, retries and auth.
"""

import asyncio
import inspect
import logging
import os
import re
import threading
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, TypeVar, get_args

from pydantic import BaseModel, ValidationError

from ci_doctor.config.schemas.llm import LLMConfig
from ci_doctor.core.ports import LLMClient

log = logging.getLogger("ci_doctor.llm")

if TYPE_CHECKING:
    from pydantic_ai import Agent
    from pydantic_ai.models import Model
    from pydantic_ai.providers import Provider

#: Every name `llm.backend` accepts — the config Literal is the single source.
_KNOWN = frozenset(get_args(LLMConfig.model_fields["backend"].annotation))


def _api_key(cfg: LLMConfig, environ: Mapping[str, str]) -> str | None:
    """Resolve the configured API key, or None to let the provider use its own default env var."""
    return environ.get(cfg.api_key_env) if cfg.api_key_env else None


def _require_model(cfg: LLMConfig) -> str:
    """Narrow `cfg.model` to `str` — `backend_ready` checks this in practice, but an injected client skips it."""
    if not cfg.model:
        raise ValueError(f"llm.model is required for the {cfg.backend} backend")
    return cfg.model


def _provider_kwargs(provider_class: type, cfg: LLMConfig, environ: Mapping[str, str]) -> dict[str, Any]:
    """Build the constructor arguments the provider class actually accepts."""
    params = inspect.signature(provider_class.__init__).parameters
    kwargs: dict[str, Any] = {}
    if "api_key" in params:
        kwargs["api_key"] = _api_key(cfg, environ)
    if "base_url" in params and cfg.api_base:
        kwargs["base_url"] = cfg.api_base
    return kwargs


_M = TypeVar("_M", bound=BaseModel)


def _apply_max_retries(provider: object, cfg: LLMConfig) -> None:
    """Hand `llm.max_retries` to the provider's SDK client, where that SDK has the knob.

    The openai/anthropic/groq SDKs retry 429s, 5xxs and connection errors themselves
    (default 2); leaving that alone would multiply with the Agent's own repair retry.
    Providers without a `max_retries` client attribute (bedrock via boto) keep
    their own retry behavior.
    """
    client = getattr(provider, "client", None)
    if client is not None and hasattr(client, "max_retries"):
        client.max_retries = cfg.max_retries


def _build_provider(cfg: LLMConfig, environ: Mapping[str, str]) -> "Provider[Any]":
    """Build the Pydantic AI provider for `cfg.backend` from the config."""
    from pydantic_ai.models import infer_provider_class

    provider_class = infer_provider_class(cfg.backend)
    kwargs = _provider_kwargs(provider_class, cfg, environ)
    if cfg.backend == "openai":
        # The OpenAI SDK refuses an empty key; local servers ignore whatever they get.
        kwargs["api_key"] = kwargs.get("api_key") or "no-key"
    if block := cfg.provider_settings:
        # AWS auth itself comes from the environment/IAM (boto3's chain), not an API key.
        kwargs.update(block.model_dump(by_alias=True, exclude_none=True))
    provider = provider_class(**kwargs)
    _apply_max_retries(provider, cfg)
    return provider


def _generic_model(cfg: LLMConfig, environ: Mapping[str, str]) -> "Model":
    """Any Pydantic AI-native provider: Anthropic, Google, Groq, Mistral, Cohere, xAI, Bedrock, ..."""
    from pydantic_ai.models import infer_model

    model_name = _require_model(cfg)
    provider = _build_provider(cfg, environ)
    return infer_model(f"{cfg.backend}:{model_name}", provider_factory=lambda _: provider)


def _openai_model(cfg: LLMConfig, environ: Mapping[str, str]) -> "Model":
    """An OpenAI-compatible endpoint, over Chat Completions or the Responses API (`llm.openai.api`)."""
    from pydantic_ai.models.openai import OpenAIChatModel, OpenAIResponsesModel

    model_name = _require_model(cfg)
    provider = _build_provider(cfg, environ)
    model_class = OpenAIChatModel if cfg.openai.api == "chat" else OpenAIResponsesModel
    return model_class(model_name, provider=provider)


_OVERRIDES: dict[str, Callable[[LLMConfig, Mapping[str, str]], "Model"]] = {
    "openai": _openai_model,
}

#: What a backend needs before a call is worth attempting; the default is just a model.
_NEEDS: dict[str, Callable[[LLMConfig], bool]] = {
    "openai": lambda cfg: bool(cfg.model and cfg.api_base),
}


#: The pip extra for a backend whose name differs from it.
_EXTRA = {"azure": "openai", "google-cloud": "google"}


def make_client(cfg: LLMConfig, environ: Mapping[str, str] | None = None) -> LLMClient:
    """Build the client for the configured backend.

    Args:
        cfg: LLM settings; `cfg.backend` selects the implementation.
        environ: Environment for API keys. Defaults to os.environ.

    Returns:
        A client implementing :class:`~ci_doctor.core.ports.LLMClient`.

    Raises:
        ValueError: On an unknown backend name.
    """
    if cfg.backend not in _KNOWN:
        raise ValueError(f"unknown llm.backend: {cfg.backend}")
    build = _OVERRIDES.get(cfg.backend, _generic_model)
    resolved_environ = os.environ if environ is None else environ
    try:
        model = build(cfg, resolved_environ)
    except ImportError as exc:
        extra = _EXTRA.get(cfg.backend, cfg.backend)
        raise ImportError(
            f"llm.backend {cfg.backend!r} needs an extra package. Run `pip install 'ci-doctorr[{extra}]'`."
        ) from exc
    return PydanticAILLMClient(model, cfg)


def backend_ready(cfg: LLMConfig) -> bool:
    """Check whether a backend can run as configured.

    Args:
        cfg: LLM settings.

    Returns:
        True if the backend has everything it needs. Unknown backends are False.
    """
    if cfg.backend not in _KNOWN:
        return False
    return _NEEDS.get(cfg.backend, lambda c: bool(c.model))(cfg)


def half_configured(cfg: LLMConfig) -> str:
    """Which LLM setting is still missing, or an empty string when none is or no model was asked for."""
    if not cfg.enabled or backend_ready(cfg) or not (cfg.model or cfg.api_base or cfg.backend != "openai"):
        return ""
    return f"No model was asked: {'llm.api_base' if cfg.model else 'llm.model'} is not set."


def why_no_answer(err: Exception, cfg: LLMConfig, environ: Mapping[str, str] | None = None) -> str:
    """Why the model gave no report, and what to do about it.

    Never quotes the error: a server's reply can repeat the key.

    Args:
        err: What building the client or calling the model raised.
        cfg: LLM settings.
        environ: Environment for API keys. Defaults to os.environ.

    Returns:
        A sentence or two for the user.
    """
    from pydantic_ai.exceptions import ModelAPIError, UnexpectedModelBehavior, UserError

    status = getattr(err, "status_code", None)
    if isinstance(err, ImportError):
        return str(err)  # `make_client`'s own words
    if status is not None:
        return _why_refused(status, cfg, os.environ if environ is None else environ)
    if "Timeout" in type(err).__name__:  # asyncio's, the SDKs' and Pydantic AI's share no class
        return (
            f"The model didn't answer within {cfg.timeout_seconds} seconds. "
            "Raise llm.timeout_seconds or use a faster model."
        )
    if isinstance(err, (UnexpectedModelBehavior, ValidationError)):
        check = " Check llm.api_base, or try a larger model." if cfg.api_base else " Try a larger model."
        return f"The reply was not a report ci-doctor can read.{check}"
    if isinstance(err, ModelAPIError):
        return f"Can't reach the model server. Check {'llm.api_base, ' if cfg.api_base else ''}your VPN or HTTPS_PROXY."
    if cfg.backend in ("bedrock", "bedrock-mantle"):
        return (
            "AWS can't be used. Check your AWS credentials, and the region in llm.aws.region or AWS_REGION."
        )
    if cfg.backend == "google-cloud":
        return "Google Cloud can't be used. Check your login (`gcloud auth application-default login`) and llm.gcp."
    if isinstance(err, UserError):  # no key; the provider's message names the variable it looked in
        default = re.search(r"\b[A-Z_]+_API_KEY\b", str(err))
        name = default.group() if default and not cfg.api_key_env else _key_variable(cfg)
        return f"The {cfg.backend} backend has no key. Set {name}."
    return f"The {cfg.backend} backend failed ({type(err).__name__}). Run with `--log-level debug` for the details."


def _key_variable(cfg: LLMConfig) -> str:
    """The variable that holds the key, by name unless it looks like someone put the key itself there."""
    name = cfg.api_key_env or ""
    return name if re.fullmatch(r"[A-Z_][A-Z0-9_]*", name) else "the variable llm.api_key_env names"


def _why_refused(status: int, cfg: LLMConfig, environ: Mapping[str, str]) -> str:
    """What an HTTP error status from the model server means for the user."""
    if status in (401, 403):
        if cfg.api_key_env and not environ.get(cfg.api_key_env):
            return f"The model server wants a key, and {_key_variable(cfg)} is not set."
        where = _key_variable(cfg) if cfg.api_key_env else "your key, or name its variable in llm.api_key_env"
        return f"The model server refused access (HTTP {status}). Check {where}."
    if status == 404:
        base = ", and llm.api_base, which often ends in /v1" if cfg.api_base else ""
        return f"The model server doesn't know {cfg.model}, or your key can't use it (HTTP 404). Check llm.model{base}."
    if status == 429:
        return "The model server is limiting requests, or your quota is used up (HTTP 429). Try later or check your plan."
    if status >= 500:
        return f"The model server has a problem right now (HTTP {status}). Try again in a few minutes."
    return (
        f"The model server refused the request (HTTP {status}). Check llm.model. If the model's context is small, "
        f"lower llm.max_input_tokens (now {cfg.max_input_tokens})."
    )


#: How long `close()` waits for the SDK client to shut down before stopping the loop anyway.
_CLOSE_WAIT_SECONDS = 5


def _run_loop(loop: asyncio.AbstractEventLoop) -> None:
    """Thread body: run `loop` until it is stopped, then release it."""
    try:
        loop.run_forever()
    finally:
        loop.close()


class PydanticAILLMClient(LLMClient):
    """Wraps one `pydantic_ai.models.Model` behind the `LLMClient` port.

    One `Agent` is built lazily and reused for the client's lifetime (one client per
    run, per `llm/report.py::client_for_run`). Jobs call in from a thread pool, but every
    call runs on one shared event loop in a daemon thread: the SDK's async client pools
    keep-alive connections, and a pooled connection is bound to the loop that opened it,
    so `run_sync` (a fresh loop per call) drops some calls with "Connection error".
    """

    def __init__(self, model: "Model", cfg: LLMConfig) -> None:
        """Store the model and config; no Agent or loop is built until a call is made."""
        self._model = model
        self.cfg = cfg
        self._agent: Agent[None, Any] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.Lock()

    def _agent_for(self) -> "Agent[None, Any]":
        """Build the Agent once, thread-safely (jobs run on a thread pool)."""
        with self._lock:
            if self._agent is None:
                from pydantic_ai import Agent

                self._agent = Agent(
                    self._model,
                    retries=1,
                    model_settings={
                        "temperature": self.cfg.temperature,
                        "timeout": self.cfg.timeout_seconds,
                    },
                )
        return self._agent

    def _loop_for(self) -> asyncio.AbstractEventLoop:
        """Start the shared event loop once, thread-safely."""
        with self._lock:
            if self._loop is None:
                loop = asyncio.new_event_loop()
                threading.Thread(target=_run_loop, args=(loop,), name="ci-doctor-llm", daemon=True).start()
                self._loop = loop
        return self._loop

    async def _close_sdk_client(self) -> None:
        """Close the model's SDK client and the connections it pooled."""
        client = getattr(self._model, "client", None)
        closer = getattr(client, "aclose", None) or getattr(client, "close", None)
        if closer is not None:
            result = closer()
            if inspect.isawaitable(result):
                await result

    def close(self) -> None:
        """Close the SDK client and stop the loop thread. The client is done after this.

        Best-effort: a failure to close is logged, never raised — the run's report is
        already built by the time this is called.
        """
        with self._lock:
            loop, self._loop = self._loop, None
        if loop is None:  # no call was ever made, so nothing was opened
            return
        try:
            asyncio.run_coroutine_threadsafe(self._close_sdk_client(), loop).result(_CLOSE_WAIT_SECONDS)
        except Exception as exc:  # noqa: BLE001 - closing must never fail the run
            log.debug(f"closing the LLM client failed: {exc}")
        finally:
            loop.call_soon_threadsafe(loop.stop)

    def complete_structured(self, prompt: str, output_type: type[_M]) -> _M:
        """Run one completion and return the reply validated as `output_type`.

        Args:
            prompt: The rendered, already-redacted prompt.
            output_type: The pydantic model the reply must match.

        Returns:
            The reply, already schema-valid.

        Raises:
            Exception: Any transport, API, or exhausted-retry failure, or `TimeoutError`
                when the call — repair retry and SDK retries included — outlasts
                `llm.timeout_seconds`.
        """
        from pydantic_ai.output import PromptedOutput

        agent = self._agent_for()
        run = agent.run(prompt, output_type=PromptedOutput(output_type))
        budget = asyncio.wait_for(run, self.cfg.timeout_seconds)
        result = asyncio.run_coroutine_threadsafe(budget, self._loop_for()).result()
        return result.output
