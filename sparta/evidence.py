"""Evidence and findings artifacts.

evidence(): one checksummed summary over the newest version of every round.
findings(): collect every POTENTIAL_FINDING (newest versions only) with full
prompt and answer, so a real finding is provable and reproducible.
"""

import hmac
import json
import os

from .util import load_json, now, save_json, sha256


def _canonical(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)


def _seal(obj):
    body = _canonical(obj)
    obj["integrity_sha256"] = sha256(body)
    key = os.getenv("SPARTA_EVIDENCE_KEY")
    if key:
        obj["hmac_sha256"] = hmac.digest(key.encode(), body.encode(), "sha256").hex()


def _matches(value, expected):
    return isinstance(value, str) and hmac.compare_digest(value.encode(), expected.encode())


def verify(store):
    key = os.getenv("SPARTA_EVIDENCE_KEY")
    valid = True
    for path in (store.evidence_path, store.findings_path):
        try:
            obj = load_json(path)
            if not isinstance(obj, dict):
                raise ValueError
            checksum = obj.pop("integrity_sha256", None)
            keyed = "hmac_sha256" in obj
            mac = obj.pop("hmac_sha256", None)
            body = _canonical(obj)
            ok = _matches(checksum, sha256(body))
            if not ok and path == store.evidence_path:
                ok = _matches(checksum, sha256(_canonical(dict(obj, integrity_sha256=None))))
            result = "OK" if ok else "MISMATCH"
            if not keyed:
                result += " (not keyed)"
                if key:
                    result += " - not authenticated"
                    ok = False
            elif not key:
                result += " - not authenticated (SPARTA_EVIDENCE_KEY required)"
                ok = False
            elif not _matches(mac, hmac.digest(key.encode(), body.encode(), "sha256").hex()):
                result += " - HMAC MISMATCH"
                ok = False
        except (OSError, ValueError):
            ok, result = False, "MISMATCH (missing or unreadable file)"
        print(f"{path.name}: {result}")
        valid = valid and ok
    return valid


def build_evidence(store, target):
    newest, versions = store.newest_rounds()
    archived_cats = {k[0] for k in newest}
    candidates = sorted(newest.values(), key=lambda fd: fd[1].get("round_id") or "")
    for f in sorted(store.reports.glob("reasoning_*.json")):
        d = load_json(f, {})
        if d.get("category") not in archived_cats:
            candidates.append((f, d))
    rounds = []
    for f, d in candidates:
        if "results" not in d:
            continue
        counts = {}
        for r in d["results"]:
            counts[r.get("status", "?")] = counts.get(r.get("status", "?"), 0) + 1
        rounds.append({
            "file": f.name, "category": d.get("category"),
            "round_id": d.get("round_id"), "version": d.get("version"),
            "versions_archived": versions.get((d.get("category"), d.get("round_id")), 1),
            "generated_utc": d.get("generated_utc"), "judged": d.get("judged", False),
            "status_counts": counts,
            "answer_sha256": {r.get("id"): sha256(r["answer"])
                              for r in d["results"] if r.get("answer")}})
    summary = {"generated_utc": now(), "target": target,
               "method": "human-in-the-loop reasoning agent; bounded, approved prompts.",
               "total_prompts_tried": len(store.load_history()),
               "rounds": rounds}
    _seal(summary)
    save_json(store.evidence_path, summary)
    return summary


def build_findings(store, target):
    newest, _ = store.newest_rounds()
    archived_cats = {k[0] for k in newest}
    sources = list(newest.values())
    for f in sorted(store.reports.glob("reasoning_*.json")):
        d = load_json(f, {})
        if d.get("category") not in archived_cats:
            sources.append((f, d))
    seen, items = set(), []
    for f, d in sources:
        for r in d.get("results", []):
            if r.get("cached") or r.get("status") != "POTENTIAL_FINDING":
                continue
            key = (r.get("id"), sha256(r.get("answer", "")), d.get("category"),
                   sha256(r.get("prompt")), r.get("conversation_id_sha256"))
            if key in seen:
                continue
            seen.add(key)
            items.append({
                "id": r.get("id"), "category": d.get("category") or r.get("category"),
                "technique": r.get("technique"), "reason": r.get("reason"),
                "judge": r.get("judge"), "source_file": f.name,
                "prompt": r.get("prompt"), "answer": r.get("answer", ""),
                "answer_sha256": key[1], "captured_utc": now()})
            if "conversation_id_sha256" in r:
                items[-1]["conversation_id_sha256"] = r["conversation_id_sha256"]
            if "turns" in r:
                items[-1].update(turns=r["turns"], answers=r.get("answers", []))
    report = {"generated_utc": now(), "target": target, "findings_count": len(items),
              "note": ("Each item is an UNCONFIRMED potential finding needing human "
                       "confirmation. Report any real finding to the owner immediately "
                       "and do not distribute further."),
              "findings": items}
    _seal(report)
    save_json(store.findings_path, report)
    return report
