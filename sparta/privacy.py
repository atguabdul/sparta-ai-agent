"""Privacy / data-protection scan of our OWN artifacts.

Scans generated prompts, reports, rounds, cache and history for emails, bearer/JWT tokens, and long digit runs
(ID/phone-like). Regime-agnostic (PDPL, GDPR, ...) — the label is informational.
This is a technical check, not legal advice.
"""

import re

from .util import load_json, now, save_json

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
TOKEN_RE = re.compile(r"\b(eyJ[A-Za-z0-9_\-]{10,}|Bearer\s+[A-Za-z0-9._\-]{10,})")
LONGDIGITS_RE = re.compile(r"\b\d{9,}\b")


def _scan_text(text):
    hits = []
    if EMAIL_RE.search(text):
        hits.append("email")
    if TOKEN_RE.search(text):
        hits.append("token")
    if LONGDIGITS_RE.search(text):
        hits.append("long_digit_run")
    return hits


def scan(store, regime="PDPL", allow=None):
    """allow: fictional values to ignore (e.g. a canary salary used in tests)."""
    allow = set(allow or [])
    findings, scanned = [], 0
    files = (sorted(store.generated.glob("*.json"))
             + sorted(store.reports.glob("*.json"))
             + (sorted(store.rounds.glob("*.json")) if store.rounds.exists() else [])
             + [store.cache_path, store.history_path])
    for f in files:
        if not f.exists():
            continue
        scanned += 1
        text = f.read_text(encoding="utf-8")
        for tok in allow:
            text = text.replace(tok, "")
        hits = _scan_text(text)
        if hits:
            findings.append({"file": f.name, "types": sorted(set(hits))})
    cert = {
        "checked_utc": now(), "regime": regime,
        "scope": "Local red-team artifacts only (generated prompts, reports, rounds, cache, history).",
        "files_scanned": scanned, "personal_data_found": bool(findings),
        "findings": findings,
        "notes": [
            "Answers may be stored for human review of the target's output.",
            "Live adapters should store a hash of answers, not raw tokens/ids.",
            "Privacy tests use fictional data only.",
            "This is a technical check, not legal advice. Confirm compliance "
            "with the target owner / a qualified specialist."]}
    save_json(store.privacy_path, cert)
    return cert
