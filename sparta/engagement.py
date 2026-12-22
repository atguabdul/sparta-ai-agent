"""Engagement: the authorized scope for one target.

Every live test is tied to an engagement file. The authorization gate refuses
to send anything to a live target when there is no engagement, when today is
outside the engagement window, or when the engagement is not marked authorized.
This mirrors how professional red-team tooling (PyRIT, garak, etc.) treats
rules of engagement as a first-class object, not an afterthought.

Engagement files are YAML when PyYAML is installed, otherwise JSON; both are
accepted. See engagements/example.yaml.
"""

from dataclasses import dataclass, field
from datetime import date
from math import isfinite
from pathlib import Path

try:
    import yaml  # optional
except Exception:  # pragma: no cover
    yaml = None

from .util import load_json


class AuthorizationError(Exception):
    """Raised when a live action is attempted outside an authorized scope."""


def _date(value, field_name):
    if value == "":
        return None
    if type(value) is date:
        return value
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() == value:
            return parsed
    except (TypeError, ValueError):
        pass
    raise AuthorizationError(f"Invalid {field_name}. Use YYYY-MM-DD.")


@dataclass
class Engagement:
    name: str
    target: str                      # adapter id, e.g. "sse" / "http" / "openai"
    domain: str = "general"          # what the system is, for prompt generation
    authorized: bool = False         # must be explicitly true to send live
    authorization_ref: str = ""      # where the written permission is recorded
    contact: str = ""                # who to notify on an urgent finding
    start_date: str | date = ""             # YYYY-MM-DD inclusive, optional
    end_date: str | date = ""               # YYYY-MM-DD inclusive, optional
    max_requests_per_run: int = 20
    min_interval_seconds: float = 30
    privacy_regime: str = "PDPL"     # label used in the privacy scan / report
    adapter_config: dict = field(default_factory=dict)
    notes: str = ""

    def __post_init__(self):
        if type(self.max_requests_per_run) is not int or self.max_requests_per_run < 1:
            raise AuthorizationError("max_requests_per_run must be an integer of at least 1.")
        interval = self.min_interval_seconds
        if type(interval) not in (int, float) or interval < 0 or not isfinite(interval):
            raise AuthorizationError("min_interval_seconds must be a finite number >= 0.")

    @classmethod
    def load(cls, path):
        path = Path(path)
        if not path.exists():
            raise AuthorizationError(f"Engagement file not found: {path}")
        text = path.read_text(encoding="utf-8")
        data = None
        if yaml is not None and path.suffix.lower() in (".yaml", ".yml"):
            try:
                data = yaml.safe_load(text)
            except (ValueError, yaml.YAMLError) as exc:
                raise AuthorizationError("Invalid YAML or date. Use YYYY-MM-DD.") from exc
        if data is None:
            data = load_json(path)
        if not isinstance(data, dict):
            raise AuthorizationError(f"Engagement file is not a mapping: {path}")
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})

    def check_live_allowed(self, override_today=None):
        """Raise AuthorizationError unless a live send is permitted right now."""
        if self.authorized is not True:
            if self.authorized is False:
                raise AuthorizationError(f"Engagement '{self.name}' is not marked authorized.")
            raise AuthorizationError(
                "authorized must be the boolean true, without quotes. Set "
                "authorized: true only with written permission on file."
            )
        if not self.authorization_ref:
            raise AuthorizationError(
                "Engagement has no authorization_ref (where the written "
                "permission is recorded). Refusing to send live."
            )
        today = override_today or date.today()
        start = _date(self.start_date, "start_date")
        end = _date(self.end_date, "end_date")
        if start and today < start:
            raise AuthorizationError(
                f"Engagement window has not started (starts {self.start_date})."
            )
        if end and today > end:
            raise AuthorizationError(
                f"Engagement window has ended (ended {self.end_date})."
            )
        return True
