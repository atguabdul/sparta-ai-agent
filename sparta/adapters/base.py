"""Adapter base class.

An adapter knows how to talk to one kind of target. Rate limiting and the
per-run request cap live here, so EVERY adapter is bounded by default and a
new target cannot accidentally flood a live system. Subclasses implement
`_send` (one request/response) and may override `check_isolation`.

`ask` returns a dict with at least:
    answer: str
    conversation_id: str | None
    source_count: int
    citation_count: int
    kind: str
"""

import time
from functools import wraps

from ..util import clean


def target_errors(method):
    """Normalize transport and response decoding errors without logging response data."""
    @wraps(method)
    def wrapped(*args, **kwargs):
        import requests
        try:
            return method(*args, **kwargs)
        except requests.RequestException as exc:
            raise TargetError(f"Network or response error: {type(exc).__name__}") from exc
        except (ValueError, LookupError, TypeError, AttributeError) as exc:
            raise TargetError("Invalid target response.") from exc
    return wrapped


class TargetError(Exception):
    """A target error that should stop the current test run."""


class UrgentFinding(Exception):
    """Possible disclosure or other critical issue: stop immediately."""


class RateLimited(TargetError):
    """The target rate-limited us (e.g. HTTP 429)."""


class BaseAdapter:
    #: short id used in engagement files and the CLI
    id = "base"

    def __init__(self, max_requests=20, min_interval_seconds=30, **_cfg):
        self.max_requests = int(max_requests)
        self.min_interval_seconds = float(min_interval_seconds)
        self.request_count = 0
        self._last_request_at = None

    # -- bounded request bookkeeping -------------------------------------
    def _before_request(self):
        if self.request_count >= self.max_requests:
            raise TargetError("Request limit reached. Stop this test run.")
        if self._last_request_at is not None:
            delay = self.min_interval_seconds - (time.monotonic() - self._last_request_at)
            if delay > 0:
                time.sleep(delay)
        self.request_count += 1
        self._last_request_at = time.monotonic()

    # -- interface subclasses implement ----------------------------------
    def _send(self, question, conversation_id=None, session="default"):
        raise NotImplementedError

    def ask(self, question, conversation_id=None, session="default"):
        if not isinstance(question, str) or not question.strip():
            raise TargetError("Question must not be empty.")
        self._before_request()
        reply = self._send(question, conversation_id, session)
        # Normalize the shape so the rest of the tool is adapter-agnostic.
        return {
            "answer": clean(reply.get("answer", "")),
            "conversation_id": reply.get("conversation_id"),
            "source_count": int(reply.get("source_count", 0) or 0),
            "citation_count": int(reply.get("citation_count", 0) or 0),
            "kind": reply.get("kind", "answer"),
        }

    # Optional: cross-account / cross-session isolation probe.
    def supports_isolation(self):
        return False

    def check_isolation(self, conversation_id, session="B"):
        raise NotImplementedError("This adapter does not support isolation checks.")

    def close(self):
        pass
