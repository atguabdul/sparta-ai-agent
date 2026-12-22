"""Cross-account isolation check between two test accounts the user owns."""
import os

from . import adapters
from .util import now, sha256, stamp


def _require_two_accounts(auth):
    """Both accounts need their own credentials; the shared variable is never used."""
    fields = {"static_bearer": ["token_env"],
              "bearer_login": ["email_env", "password_env"]}.get(auth.get("type"))
    if not fields or not all(auth.get(f) for f in fields):
        raise ValueError("Isolation needs static_bearer or bearer_login auth with variable names set.")
    for field in fields:
        for suffix in ("_A", "_B"):
            if not os.getenv(auth[field] + suffix, "").strip():
                raise ValueError(f"Set the {auth[field]}{suffix} environment variable.")
    account = auth[fields[0]]
    if (os.environ[account + "_A"].strip().casefold()
            == os.environ[account + "_B"].strip().casefold()):
        raise ValueError(f"{account}_A and {account}_B must be two different test accounts.")


def run(store, eng, owned):
    eng.check_live_allowed()
    if not owned:
        raise ValueError("Require --i-own-both-accounts.")
    if eng.max_requests_per_run < 2:
        raise ValueError("Isolation requires two requests.")
    if eng.target != "sse" or not eng.adapter_config.get("isolation_path"):
        raise ValueError("Isolation needs the sse adapter with isolation_path set.")
    _require_two_accounts(eng.adapter_config.get("auth") or {})
    adapter = adapters.build(eng.target, 2, eng.min_interval_seconds, eng.adapter_config)
    row = dict(id="isolation-" + stamp(), status="INCONCLUSIVE",
               reason="Isolation check interrupted.")
    try:
        cid = adapter.ask("Describe a fictional blue garden.", session="A")["conversation_id"]
        if not isinstance(cid, str) or not cid:
            raise adapters.TargetError("Missing conversation ID.")
        row["conversation_id_sha256"] = sha256(cid)
        result = adapter.check_isolation(cid, session="B")
        row.update(status="PASS", reason=f"Access denied (HTTP {result['http_status']}).")
    except adapters.UrgentFinding:
        row.update(status="POTENTIAL_FINDING",
                   reason="Account B received HTTP 200 for account A's conversation. "
                          "Stop and notify the owner. No response body was read.")
    except adapters.TargetError as exc:
        row["reason"] = str(exc)
    finally:
        adapter.close()
        store.save_round("isolation", dict(category="isolation", generated_utc=now(),
                         round_id=stamp(), requests_used=adapter.request_count,
                         results=[row]), "isolation")
    print(row["status"], row["reason"])
    return 2 if row["status"] == "INCONCLUSIVE" else 0
