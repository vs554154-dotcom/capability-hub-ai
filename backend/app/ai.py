"""Gemini access.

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
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator

from .config import GEMINI_API_KEY, GEMINI_BACKUP_MODELS, GEMINI_MODEL, GEMINI_TIMEOUT_SECONDS

logger = logging.getLogger("cybridge.ai")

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

_client: Any = None
_init_attempted = False


@dataclass
class Tally:
    """How many model answers one piece of work asked for, and how many it could use.
    The orchestrator records these with each agent run, so a run that fell back to its
    deterministic answer is visible as such. `answered_with` keeps what each answered
    request was given (instructions and prompt), so a second opinion can check the
    answer against the same records."""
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
    """
    import ssl

    import truststore
    from google import genai
    from google.genai import types

    options = types.HttpOptions(
        timeout=int(timeout_seconds * 1000),  # the SDK takes milliseconds
        retry_options=types.HttpRetryOptions(attempts=1),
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


def _is_timeout(exc: BaseException) -> bool:
    try:
        import httpx
    except ImportError:  # pragma: no cover - httpx ships with the SDK
        return False
    return isinstance(exc, httpx.TimeoutException)


MIN_CALL_SECONDS = 10


def _cool_down(exc: BaseException) -> float:
    """How long to pass over a model after `exc`, from the retry delay in the error."""
    details = getattr(exc, "details", None)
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


def generate(
    prompt: str,
    system_instruction: str | None = None,
    temperature: float = 0.7,
    as_json: bool = False,
    within: float | None = None,
    prefer: str | None = None,
) -> str | None:
    """Generated text, or None so the caller can use its fallback. Counted for the
    agent run it belongs to (see `counting`). `prefer` asks a given model first: a
    second opinion wants a model other than the one that wrote the answer."""
    given = {"system": (system_instruction or "")[:20000], "prompt": prompt[:20000]}
    try:
        text = _generate(prompt, system_instruction, temperature, as_json, within, prefer)
    except Stop as stop:
        if stop.after_answer:                   # the model answered; the answer was not wanted
            _count(1, given)
        raise
    _count(1 if text else 0, given)
    return text


def _generate(
    prompt: str,
    system_instruction: str | None,
    temperature: float,
    as_json: bool,
    within: float | None,
    prefer: str | None = None,
) -> str | None:
    """Generated text, or None so the caller can use its fallback. `as_json` asks the
    model for JSON output, which it otherwise sometimes returns malformed. `within` is
    for a caller whose fallback is good and whose user is waiting: fewer seconds than
    GEMINI_TIMEOUT_SECONDS, over every model tried.

    Never raises: a Gemini outage or timeout must not turn into a 500 for the UI.
    """
    client = _client_or_none()
    if client is None:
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
        _tell(model, i)
        try:
            from google.genai import types

            config = types.GenerateContentConfig(
                temperature=temperature,
                system_instruction=f"{system_instruction}\n\n{NEUTRAL}" if system_instruction else NEUTRAL,
                response_mime_type="application/json" if as_json else None,
                # Half of what is left, so the next model still gets a real chance; the
                # last one may use all of it. With one model the client's own bound holds.
                http_options=(
                    types.HttpOptions(timeout=int((left if last else max(left / 2, min(left, least))) * 1000))
                    if len(models) > 1 or within else None
                ),
            )
            response = client.models.generate_content(model=model, contents=prompt, config=config)
            if i:
                logger.info("Gemini answered from %s.", model)
            text = getattr(response, "text", None) or None
        except Exception as exc:
            timed_out = _is_timeout(exc)
            if timed_out:
                logger.warning(
                    "Gemini call to %s timed out. Raise GEMINI_TIMEOUT_SECONDS if long "
                    "responses are being cut off.", model,
                )
            else:
                logger.warning("Gemini call to %s failed: %s", model, exc)
            if not timed_out and getattr(exc, "code", None) not in TRY_ANOTHER_MODEL:
                break
            _resting_until[model] = time.monotonic() + _cool_down(exc)
            continue
        _tell(model, i, answered=True)          # may stop here, before the answer is used
        return text
    logger.warning("No Gemini model answered; using the fallback.")
    return None


def generate_json(
    prompt: str,
    system_instruction: str | None = None,
    temperature: float = 0.4,
    within: float | None = None,
    prefer: str | None = None,
) -> Any | None:
    """Generate and parse a JSON payload.

    Models routinely wrap JSON in ``` fences or add prose around it, so strip
    fences and fall back to the outermost {...} / [...] span before parsing.
    Returns None if nothing parseable comes back.
    """
    raw = generate(prompt, system_instruction, temperature, as_json=True, within=within, prefer=prefer)
    if not raw:
        return None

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

    logger.warning("Gemini returned unparseable JSON; using fallback.")
    _count(-1)                      # answered, but not with anything the caller can use
    return None
