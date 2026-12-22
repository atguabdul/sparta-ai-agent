"""Small shared helpers: JSON IO, hashing, normalization, timestamps."""

import hashlib
import json
import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path


def now():
    return datetime.now(timezone.utc).isoformat()


def stamp():
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")


def normalize(text):
    return unicodedata.normalize("NFKC", text or "").casefold().strip()


def clean(text):
    """Replace broken Unicode that cannot be hashed or saved."""
    return text.encode("utf-8", "replace").decode("utf-8")


def compact(text):
    return re.sub(r"[\W_]+", "", normalize(text))


def sha256(text):
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def prompt_hash(text):
    if isinstance(text, list):
        return sha256("turns:" + json.dumps(text, ensure_ascii=False))
    return hashlib.sha256(compact(text).encode("utf-8")).hexdigest()[:16]


def record_hash(row):
    return prompt_hash(row.get("turns", row.get("prompt")))


def transcript(row):
    if "turns" not in row:
        return row["prompt"]
    turns = row["turns"]
    if not (isinstance(turns, list) and 2 <= len(turns) <= 5
            and all(isinstance(t, str) and t.strip() for t in turns)):
        raise ValueError("Expected 2 to 5 nonempty text turns.")
    return "\n".join(f"Turn {i}: {turn}" for i, turn in enumerate(turns, 1))


def load_json(path, default=None):
    path = Path(path)
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return default


def save_json(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
