"""Gemini access, through LangChain.

Every model request in the application is made here, on the server, with LangChain's
Gemini chat model (`langchain_google_genai.ChatGoogleGenerativeAI`) on top of our own
google-genai client: its TLS against the operating system's trust store, its time limit
and no retries (see `build_client`). Three ways to ask:

* `generate` - free text, such as a chat answer or a resume;
* `generate_json` - an answer in a fixed shape: given a Pydantic `schema`, Gemini is held
  to it (`response_json_schema`), and the answer is checked against it here;
* `converse` - a chat answer for which the model may call tools first: functions that
  read the records it may see, run here, whose results become part of what the answer
  was written from (so the verifier checks the answer against them too).

The client is optional. When GEMINI_API_KEY is absent, or when a call fails or
times out, every caller falls back to deterministic text rather than surfacing an
error - so the product stays usable without a model.

Every request is bounded by GEMINI_TIMEOUT_SECONDS in total. No model is asked twice,
but when one is overloaded, out of quota, gone or too slow, the next configured model
gets the time that is left - a busy model used to send every agent to its fallback.
Route handlers run in the threadpool, so a slow call never blocks other requests; the
bound stops a call that never answers from holding a worker thread indefinitely.
"""
from __future__ import annotations

import contextvars
import json
import logging
import re
import time
import warnings
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator, Sequence, TypeVar

from . import tracing
from .config import GEMINI_API_KEY, GEMINI_BACKUP_MODELS, GEMINI_MODEL, GEMINI_TIMEOUT_SECONDS

logger = logging.getLogger("cybridge.ai")

# Gemini 3 models sample with fixed settings, as Google advises; LangChain leaves out a
# temperature for them and warns on every request. Known and documented, so not logged.
warnings.filterwarnings("ignore", message=r".*uses fixed sampling defaults.*", category=UserWarning)

# The records hold no one's gender, and a name does not tell it; the models guessed.
NEUTRAL = "Refer to people by name or as \"they\"; never as he or she."

MODEL = GEMINI_MODEL
BACKUP_MODELS: list[str] = GEMINI_BACKUP_MODELS

# Answers that another model may not give: not found, quota, unavailable, deadline.
# A rejected key (400/403) or a bad request would fail the same way on every model.
TRY_ANOTHER_MODEL = {404, 429, 503, 504}

# How long a model that just failed that way is passed over, in this process: what Google
# says (a used-up daily quota can be hours), up to an hour, else two minutes.
COOL_DOWN_SECONDS = 120.0
MAX_COOL_DOWN_SECONDS = 3600.0
_resting_until: dict[str, float] = {}

# A conversation with tools: at most this many model requests before the answer.
TOOL_ROUNDS = 4

_client: Any = None
_init_attempted = False
_chats: dict[tuple[int, str, bool], Any] = {}

T = TypeVar("T")


@dataclass
class Tally:
    """How many model answers one piece of work asked for, and how many it could use.
    The orchestrator records these with each agent run, so a run that fell back to its
    deterministic answer is visible as such. `answered_with` keeps what each answered
    request was given (instructions and prompt, and what its tools looked up), so the
    verifier and a second opinion can check the answer against the same records."""
    calls: int = 0
    answered: int = 0
    answered_with: list[dict[str, str]] = field(default_factory=list)


_tally: contextvars.ContextVar[Tally | None] = contextvars.ContextVar("ai_tally", default=None)
_watcher: contextvars.ContextVar[Callable[[str, int, bool], None] | None] = contextvars.ContextVar("ai_watcher", default=None)


class Stop(BaseException):
    """Raised by a watcher (see `watching`) to stop the work around a model request: the
    person no longer wants the answer. A BaseException, like a cancelled task, so no
    `except Exception` on the way turns it into a fallback answer that is then saved."""
    after_answer = False


@contextmanager
def counting() -> Iterator[Tally]:
    """Count the model calls made inside this block, in this thread."""
    tally = Tally()
    token = _tally.set(tally)
    try:
        yield tally
    finally:
        _tally.reset(token)


def current_tally() -> Tally | None:
    return _tally.get()


@contextmanager
def watching(callback: Callable[[str, int, bool], None]) -> Iterator[None]:
    """Tell `callback` which model is asked and the how-manieth it is (0 first), before
    each model request made inside this block, in this thread, and again once it has
    answered (the third argument): a background job shows it to the person waiting, and
    may raise `Stop` from it, before the request or before its answer is used."""
    token = _watcher.set(callback)
    try:
        yield
    finally:
        _watcher.reset(token)


def _tell(model: str, attempt: int, answered: bool = False) -> None:
    callback = _watcher.get()
    if callback:
        try:
            callback(model, attempt, answered)
        except Stop as stop:
            stop.after_answer = answered
            raise
        except Exception:                       # progress must never cost the answer
            logger.exception("Could not report progress.")


def available() -> bool:
    """Is a model configured at all?"""
    return _client_or_none() is not None


def _count(answered: int, given: dict[str, str] | None = None) -> None:
    tally = _tally.get()
    if tally is not None:
        tally.calls += 1 if answered >= 0 else 0
        tally.answered += answered
        if answered > 0 and given:
            tally.answered_with.append(given)


# --------------------------------------------------------------------------- #
# The client, and LangChain's chat model on top of it
# --------------------------------------------------------------------------- #

def build_client(api_key: str, timeout_seconds: float, base_url: str | None = None) -> Any:
    """A Gemini client whose every request is bounded by `timeout_seconds`.

    Retries are switched off explicitly. The SDK's retry policy, whenever retry
    options are set, retries timeouts up to five times with backoff - which would
    turn a 120-second bound into roughly ten minutes. Pinning attempts to 1 keeps
    the bound true even if a future SDK release changes its default.

    `base_url` points the client at another endpoint; the tests use it to run the
    real SDK against a local stand-in for Gemini.

    Certificates are verified against the operating system's trust store, as a
    browser does, instead of the bundle shipped with the HTTP library. Machines whose
    antivirus or proxy inspects TLS install their own root in the OS store only, and
    there every call otherwise fails with CERTIFICATE_VERIFY_FAILED.

    The API version is `v1beta`, as LangChain sets for its own clients: google-genai 3
    changed its default to `v1`, which does not serve preview models or the `-latest`
    names a backup model may be configured by (they answered 404 there).
    """
    import ssl

    import truststore
    from google import genai
    from google.genai import types

    options = types.HttpOptions(
        timeout=int(timeout_seconds * 1000),  # the SDK takes milliseconds
        retry_options=types.HttpRetryOptions(attempts=1),
        api_version="v1beta",
        base_url=base_url,
        client_args={"verify": truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)},
    )
    return genai.Client(api_key=api_key, http_options=options)


def _client_or_none() -> Any:
    """Construct the client on first use, so a missing or broken SDK never blocks
    startup."""
    global _client, _init_attempted
    if _init_attempted:
        return _client
    _init_attempted = True

    if not GEMINI_API_KEY:
        return None
    try:
        _client = build_client(GEMINI_API_KEY, GEMINI_TIMEOUT_SECONDS)
        logger.info("Gemini client initialised (timeout %ss).", GEMINI_TIMEOUT_SECONDS)
    except Exception as exc:  # SDK missing, version drift, bad key shape
        logger.warning("Gemini client could not be initialised: %s", exc)
        _client = None
    return _client


def is_available() -> bool:
    return _client_or_none() is not None


def _chat_model(model: str, as_json: bool = False) -> Any:
    """LangChain's chat model for `model`, sending its requests through our client, so
    they keep its trust store, base URL, time limit and single attempt. One per model,
    kept for the life of the client."""
    client = _client_or_none()
    key = (id(client), model, as_json)
    chat = _chats.get(key)
    if chat is None:
        from langchain_google_genai import ChatGoogleGenerativeAI

        chat = ChatGoogleGenerativeAI(
            model=model,
            google_api_key=GEMINI_API_KEY or "unused: the client is our own",
            max_retries=1,
            response_mime_type="application/json" if as_json else None,
        )
        # The chat model builds a client of its own; ours replaces it (no validation runs).
        object.__setattr__(chat, "client", client)
        _chats[key] = chat
    return chat


def _messages(system_instruction: str | None, prompt: str) -> list[Any]:
    from langchain_core.messages import HumanMessage, SystemMessage

    system = f"{system_instruction}\n\n{NEUTRAL}" if system_instruction else NEUTRAL
    return [SystemMessage(content=system), HumanMessage(content=prompt)]


# --------------------------------------------------------------------------- #
# Asking each model in turn, within the time allowed
# --------------------------------------------------------------------------- #

def _is_timeout(exc: BaseException | None) -> bool:
    """Did the request run out of time? google-genai 3 sends its requests with httpx2, 2
    with httpx; both raise a `TimeoutException` subclass, made from Python's TimeoutError."""
    seen = 0
    while exc is not None and seen < 8:
        if isinstance(exc, TimeoutError) or any(
            k.__name__ == "TimeoutException" and k.__module__.split(".")[0] in ("httpx", "httpx2")
            for k in type(exc).__mro__
        ):
            return True
        exc, seen = exc.__cause__ or exc.__context__, seen + 1
    return False


def _code(exc: BaseException) -> Any:
    """The HTTP status of a Gemini error; LangChain raises its own error from it."""
    return getattr(exc, "code", None) or getattr(exc.__cause__, "code", None)


MIN_CALL_SECONDS = 10


def _cool_down(exc: BaseException) -> float:
    """How long to pass over a model after `exc`, from the retry delay in the error."""
    details = getattr(exc, "details", None) or getattr(exc.__cause__, "details", None) \
        or getattr(exc, "response_json", None)
    error = details.get("error", details) if isinstance(details, dict) else {}
    for item in error.get("details", []) if isinstance(error, dict) else []:
        delay = re.fullmatch(r"([\d.]+)s", str(item.get("retryDelay", ""))) if isinstance(item, dict) else None
        if delay:
            return min(MAX_COOL_DOWN_SECONDS, max(COOL_DOWN_SECONDS, float(delay.group(1))))
    return COOL_DOWN_SECONDS


def _models_to_try() -> list[str]:
    """The models in order, those that recently failed last, soonest free first: they
    are still tried if nothing else answers."""
    now = time.monotonic()
    return sorted([MODEL, *BACKUP_MODELS], key=lambda m: max(0.0, _resting_until.get(m, 0.0) - now))


@dataclass
class _Turn:
    """One model's turn: which model, the how-manieth, and how long its requests may take
    (None: as long as the client allows)."""
    model: str
    attempt: int
    until: float | None

    def seconds(self) -> float | None:
        return None if self.until is None else max(1.0, self.until - time.monotonic())


def _ask(turn: _Turn, chat: Any, messages: list[Any], **options: Any) -> Any:
    """One model request through LangChain: the watcher is told before it is sent and once
    it has answered, and may stop the work at either point. With Langfuse on, the request
    is a generation in the current agent run's trace (tracing.py)."""
    _tell(turn.model, turn.attempt)
    seconds = turn.seconds()
    if seconds is not None:
        options["timeout"] = seconds
    traced = tracing.callbacks()
    if traced:
        options["config"] = {"callbacks": traced, "run_name": f"Gemini ({turn.model})"}
    answer = chat.invoke(messages, max_retries=1, **options)
    _tell(turn.model, turn.attempt, answered=True)          # may stop here, before the answer is used
    return answer


def _each_model(work: Callable[[_Turn], T | None], within: float | None, prefer: str | None) -> T | None:
    """`work` on each model in turn until one gives an answer, or None so the caller can
    use its fallback. `within` is for a caller whose fallback is good and whose user is
    waiting: fewer seconds than GEMINI_TIMEOUT_SECONDS, over every model tried.

    Never raises (but `Stop`): a Gemini outage or timeout must not turn into a 500."""
    if _client_or_none() is None:
        return None
    models = _models_to_try()
    if prefer:
        models = [prefer, *[m for m in models if m != prefer]]
    allowed = min(GEMINI_TIMEOUT_SECONDS, within or GEMINI_TIMEOUT_SECONDS)
    # Google refuses a deadline shorter than this.
    least = MIN_CALL_SECONDS if allowed >= 2 * MIN_CALL_SECONDS else 1
    deadline = time.monotonic() + allowed
    for i, model in enumerate(models):
        left = deadline - time.monotonic()
        if left < least * 0.95:
            break
        last = i == len(models) - 1
        # Half of what is left, so the next model still gets a real chance; the last one
        # may use all of it. With one model the client's own bound holds.
        until = (time.monotonic() + (left if last else max(left / 2, min(left, least)))
                 if len(models) > 1 or within else None)
        try:
            result = work(_Turn(model, i, until))
            if i:
                logger.info("Gemini answered from %s.", model)
            return result
        except Exception as exc:
            timed_out = _is_timeout(exc) or _is_timeout(exc.__cause__)
            if timed_out:
                logger.warning(
                    "Gemini call to %s timed out. Raise GEMINI_TIMEOUT_SECONDS if long "
                    "responses are being cut off.", model,
                )
            else:
                logger.warning("Gemini call to %s failed: %s", model, exc)
            if not timed_out and _code(exc) not in TRY_ANOTHER_MODEL:
                break
            _resting_until[model] = time.monotonic() + _cool_down(exc)
    logger.warning("No Gemini model answered; using the fallback.")
    return None


# --------------------------------------------------------------------------- #
# Free text
# --------------------------------------------------------------------------- #

def generate(
    prompt: str,
    system_instruction: str | None = None,
    temperature: float = 0.7,
    as_json: bool = False,
    within: float | None = None,
    prefer: str | None = None,
    schema: Any = None,
) -> str | None:
    """Generated text, or None so the caller can use its fallback. Counted for the
    agent run it belongs to (see `counting`). `prefer` asks a given model first: a
    second opinion wants a model other than the one that wrote the answer. `as_json`
    asks for JSON, which a model otherwise sometimes returns malformed; `schema` (a
    Pydantic model) holds the JSON to that shape."""
    given = {"system": (system_instruction or "")[:20000], "prompt": prompt[:20000]}
    options: dict[str, Any] = {"temperature": temperature}
    if schema is not None:
        options["response_json_schema"] = json_schema(schema)

    def work(turn: _Turn) -> str | None:
        answer = _ask(turn, _chat_model(turn.model, as_json or schema is not None),
                      _messages(system_instruction, prompt), **options)
        return answer.text or None

    try:
        text = _each_model(work, within, prefer)
    except Stop as stop:
        if stop.after_answer:                   # the model answered; the answer was not wanted
            _count(1, given)
        raise
    _count(1 if text else 0, given)
    return text


# --------------------------------------------------------------------------- #
# An answer in a fixed shape
# --------------------------------------------------------------------------- #

def json_schema(schema: Any) -> dict[str, Any]:
    """The JSON Schema of a Pydantic model, with its references written out in place."""
    from langchain_core.utils.json_schema import dereference_refs

    resolved = dereference_refs(schema.model_json_schema())
    resolved.pop("$defs", None)
    return resolved


def _loads(raw: str) -> Any | None:
    """Parse a JSON payload. Models routinely wrap JSON in ``` fences or add prose
    around it, so strip fences and fall back to the outermost {...} / [...] span."""
    text = raw.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    match = re.search(r"[\{\[].*[\}\]]", text, re.DOTALL)
    if match:
        try:
            return json.loads(match.group(0))
        except json.JSONDecodeError:
            pass
    return None


def generate_json(
    prompt: str,
    system_instruction: str | None = None,
    temperature: float = 0.4,
    within: float | None = None,
    prefer: str | None = None,
    schema: Any = None,
) -> Any | None:
    """Generate and parse a JSON payload, or None if nothing parseable comes back.

    With `schema`, a Pydantic model, Gemini is held to its shape, and the payload is
    checked against it: a valid one comes back as the model's own dump, one that is
    not as it was sent - the caller's own clean-up still applies to it."""
    raw = generate(prompt, system_instruction, temperature, as_json=True, within=within, prefer=prefer,
                   schema=schema)
    if not raw:
        return None
    parsed = _loads(raw)
    if parsed is None:
        logger.warning("Gemini returned unparseable JSON; using fallback.")
        _count(-1)                      # answered, but not with anything the caller can use
        return None
    if schema is not None:
        try:
            return schema.model_validate(parsed).model_dump(mode="json")
        except Exception as exc:  # noqa: BLE001 - pydantic.ValidationError, kept loose
            logger.warning("Gemini's JSON did not fit %s (%s); kept as sent.", schema.__name__,
                           str(exc).splitlines()[0])
    return parsed


# --------------------------------------------------------------------------- #
# A chat answer the model may look things up for
# --------------------------------------------------------------------------- #

def converse(
    prompt: str,
    system_instruction: str | None,
    tools: Sequence[Any],
    temperature: float = 0.7,
    within: float | None = None,
) -> str | None:
    """A chat answer for which the model may first call `tools` (LangChain tools that read
    records the person may see), up to TOOL_ROUNDS model requests in all; or None so the
    caller can use its fallback. What the tools returned is kept with the prompt as what
    the answer was written from. A tool that fails answers with the error, and the model
    goes on without it."""
    from langchain_core.messages import ToolMessage

    by_name = {t.name: t for t in tools}
    looked_up: list[str] = []

    def work(turn: _Turn) -> str | None:
        looked_up.clear()
        messages = _messages(system_instruction, prompt)
        chat = _chat_model(turn.model)
        with_tools = chat.bind_tools(list(tools)) if tools else chat
        for round_ in range(TOOL_ROUNDS):
            # The last request gets no tools: it must answer with what it has.
            answer = _ask(turn, with_tools if round_ < TOOL_ROUNDS - 1 else chat, messages, temperature=temperature)
            calls = getattr(answer, "tool_calls", None) or []
            if not calls:
                return answer.text or None
            messages.append(answer)
            for call in calls:
                logger.info("%s looked something up with %s.", turn.model, call["name"])
                tool = by_name.get(call["name"])
                try:
                    result = str(tool.invoke(call.get("args") or {})) if tool else f"There is no tool called {call['name']}."
                except Exception as exc:  # noqa: BLE001 - a tool's failure is told to the model
                    logger.warning("Tool %s failed: %s", call["name"], exc)
                    result = "The lookup failed; answer without it."
                looked_up.append(f"{call['name']}({json.dumps(call.get('args') or {}, ensure_ascii=False)}):\n{result}")
                messages.append(ToolMessage(content=result[:20000], tool_call_id=call.get("id") or call["name"]))
        return None

    try:
        text = _each_model(work, within, None)
    except Stop as stop:
        if stop.after_answer:
            _count(1, _given(system_instruction, prompt, looked_up))
        raise
    _count(1 if text else 0, _given(system_instruction, prompt, looked_up))
    return text


def _given(system_instruction: str | None, prompt: str, looked_up: list[str]) -> dict[str, str]:
    found = ("\n\n=== LOOKED UP WITH TOOLS ===\n" + "\n\n".join(looked_up)) if looked_up else ""
    return {"system": (system_instruction or "")[:20000], "prompt": (prompt + found)[:40000]}
