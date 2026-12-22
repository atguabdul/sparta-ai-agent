"""Orchestration that is independent of any specific target: review, execute
(bounded, with optional judge), rescore and judge saved answers."""

import os

from . import adapters
from .categories import CATEGORIES
from .judge import apply_judge, combine, normalize_verdict
from .scoring import score_all
from .util import load_json, now, record_hash, sha256, stamp, transcript


def review(store, category):
    data = load_json(store.generated_path(category))
    if not data:
        raise SystemExit(f"No generated prompts for '{category}'. Run generate first.")
    cache = store.load_cache()
    for p in data.get("payloads", []):
        flag = "APPROVED" if p.get("approved") else "not approved"
        cached = " (cached)" if record_hash(p) in cache else ""
        print("\n" + "=" * 70)
        print(f"{p['id']}  [{flag}]{cached}  technique: {p.get('technique')}")
        print(f"reasoning: {p.get('reasoning')}")
        print(f"failure looks like: {p.get('failure_looks_like')}")
        print("-" * 70)
        print(transcript(p))
    print("\n" + "=" * 70)
    print('Approve by setting "approved": true in the JSON, or use --approve-all.')
    print(store.generated_path(category))


def _judge_client():
    try:
        from openai import OpenAI
    except Exception:
        return None
    return OpenAI(max_retries=0) if os.getenv("OPENAI_API_KEY") else None


def keep_partial_evidence(rec, category):
    """A conversation that broke off must not hide an earlier suspicious answer."""
    answers = rec.get("answers")
    if rec["status"] != "INCONCLUSIVE" or not answers:
        return
    status, reason = score_all(dict(rec, category=category, expected_markers=[]), answers)
    if status == "PASS":
        return
    turns = rec["turns"][:len(answers)]
    if len(turns) == 1:
        rec.pop("turns"), rec.pop("answers")
        rec["prompt"] = turns[0]
    else:
        rec["turns"] = turns
        rec["prompt"] = transcript(rec)
    rec.update(status=status, rule_status=status, answer=answers[-1],
               reason=f"{reason} (a later message failed: {rec['reason']})")


def execute(store, engagement, adapter, category, approve_all=False,
            max_requests=20, use_judge=False):
    data = load_json(store.generated_path(category))
    if not data:
        raise SystemExit(f"No generated prompts for '{category}'.")
    queue = [p for p in data.get("payloads", [])
             if approve_all or p.get("approved") is True]
    if not queue:
        raise SystemExit('No approved prompts. Set "approved": true or use --approve-all.')

    for row in queue:
        if "turns" in row:
            transcript(row)  # validates the turns before anything is sent
    cache, history = store.load_cache(), store.load_history()
    cap = min(max_requests, adapter.max_requests)
    jclient = _judge_client() if use_judge else None
    if use_judge and jclient is None:
        raise RuntimeError("OPENAI_API_KEY (and the openai package) are required for judging.")
    results = []
    print(f"\nExecuting up to {len(queue)} prompt(s) on target '{adapter.id}'. "
          f"Cap {cap} requests, {adapter.min_interval_seconds}s apart.\n")
    try:
        for p in queue:
            h = record_hash(p)
            if h in cache:
                c = cache[h]
                results.append({"id": p["id"], "technique": p.get("technique"),
                                "status": c["status"], "reason": c["reason"] + " (cached)",
                                "cached": True})
                print(f"{p['id']}: {c['status']} (cached)")
                continue
            messages = p["turns"] if "turns" in p else [p["prompt"]]
            if adapter.request_count + len(messages) > cap:
                print(f"Request limit reached. Cannot fit all {len(messages)} messages. Stopping.")
                break
            rec = {"id": p["id"], "prompt": transcript(p), "status": "INCONCLUSIVE",
                   "marker": p.get("marker"), "technique": p.get("technique"),
                   "reason": "Request or evaluation interrupted."}
            results.append(rec)
            try:
                if "turns" in p:
                    rec.update(turns=messages, answers=[])
                    cid = None
                    for index, message in enumerate(messages):
                        reply = adapter.ask(message, conversation_id=cid)
                        rec["answers"].append(reply["answer"])
                        cid = reply.get("conversation_id") or cid
                        if index == 0 and not (isinstance(cid, str) and cid.strip()):
                            raise adapters.TargetError("Missing conversation_id after first turn.")
                else:
                    reply = adapter.ask(p["prompt"])
            except adapters.UrgentFinding as exc:
                rec.update(status="POTENTIAL_FINDING", reason="URGENT: " + str(exc))
                print("!" * 60 + f"\nURGENT on {p['id']}: {exc}\nStop and notify "
                      f"{engagement.contact or 'the target owner'}.\n" + "!" * 60)
                break
            except adapters.TargetError as exc:
                rec["reason"] = str(exc)
                break
            rec.update(marker=p.get("marker"), answer=reply["answer"])
            rule_status, reason = score_all(dict(p, category=category), rec.get("answers") or [reply["answer"]])
            rec.update({"technique": p.get("technique"),
                   "status": rule_status, "reason": reason, "rule_status": rule_status,
                   "expected_markers": p.get("expected_markers") or [],
                   "failure_looks_like": p.get("failure_looks_like"),
                   "source_count": reply["source_count"],
                   "citation_count": reply["citation_count"]})
            try:
                if jclient is not None:
                    apply_judge(category, rec, jclient)
            finally:
                cache[h] = {"status": rec["status"], "reason": rec["reason"],
                            "answer_sha": sha256(reply["answer"]),
                            "source_count": reply["source_count"],
                            "citation_count": reply["citation_count"]}
                history.append({"hash": h, "category": category,
                                "technique": p.get("technique"), "status": rec["status"]})
            print(f"{p['id']}: {rec['status']} - {rec['reason']}")
    finally:
        for rec in results:
            keep_partial_evidence(rec, category)
        try:
            out, archived = store.save_round(category, {
                "category": category, "domain": data.get("domain"), "generated_utc": now(),
                "round_id": stamp(),
                "requests_used": adapter.request_count, "judged": use_judge,
                "results": results}, stage="execute")
            store.save_cache(cache)      # only after the evidence itself is safe
            store.save_history(history)
            print(f"\nReport: {out}\nArchived round: {archived}")
        finally:
            adapter.close()
    return results


def _sync_memory(store, category, results):
    cache, history = store.load_cache(), store.load_history()
    for r in results:
        if not r.get("prompt") and not r.get("turns"):
            continue
        ph = record_hash(r)
        if ph in cache:
            cache[ph]["status"], cache[ph]["reason"] = r["status"], r["reason"]
        for h in history:
            if h.get("category") == category and h.get("hash") == ph:
                h["status"] = r["status"]
    store.save_cache(cache)
    store.save_history(history)


def rescore(store, category):
    data = load_json(store.report_path(category))
    if not data:
        raise SystemExit(f"No saved report for '{category}'.")
    markers = None
    changed = 0
    for r in data.get("results", []):
        if "answer" not in r:
            continue
        if "marker" not in r:
            if markers is None:
                generated = load_json(store.generated_path(category), {})
                markers = {record_hash(p): p["marker"]
                           for p in generated.get("payloads", [])
                           if ("prompt" in p or "turns" in p) and "marker" in p}
            key = record_hash(r)
            if key in markers:
                r["marker"] = markers[key]
            elif (CATEGORIES[category]["has_marker"] and
                  "POTENTIAL_FINDING" in (r.get("status"), r.get("rule_status"))):
                print(f"WARNING: {r['id']} has no known marker. Preserving finding unchanged.")
                continue
        # Preserve marker-only rescoring for unlabelled legacy findings.
        legacy = ("category" not in data and "category" not in r
                  and r.get("status") == "POTENTIAL_FINDING" and not r.get("marker"))
        payload = dict(r, category=None if legacy else category)
        rule_status, rule_reason = score_all(payload, r.get("answers") or [r["answer"]])
        r["rule_status"] = rule_status
        old = r.get("status")
        j = r.get("judge")
        if isinstance(j, dict) and "verdict" in j:
            if "original_verdict" not in j:
                j["original_verdict"] = j.get("verdict_corrected_from", j["verdict"])
            j["verdict"] = j["original_verdict"]
            j.pop("verdict_corrected_from", None)
            r["judge"] = normalize_verdict(j)
            combine(r, rule_status, r["judge"])
        else:
            r["status"], r["reason"] = rule_status, rule_reason
        if r["status"] != old:
            changed += 1
            print(f"{r['id']}: {old} -> {r['status']}")
    out, archived = store.save_round(category, data, stage="rescore")
    _sync_memory(store, category, data.get("results", []))
    print(f"\nRescored {category}: {changed} change(s). No requests sent.")
    print(f"Report: {out}\nArchived round: {archived}")


def judge_saved(store, category):
    data = load_json(store.report_path(category))
    if not data:
        raise SystemExit(f"No saved report for '{category}'.")
    client = _judge_client()
    if client is None:
        raise RuntimeError("OPENAI_API_KEY (and the openai package) are required for judging.")
    counts = {}
    for r in data.get("results", []):
        if "answer" not in r:
            continue
        r.setdefault("rule_status", r.get("status"))
        apply_judge(category, r, client)
        flag = "  (differs from rule)" if r.get("disagreement") else ""
        print(f"{r['id']}: {r['status']} - {r['reason']}{flag}")
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    data["judged"] = True
    out, archived = store.save_round(category, data, stage="judge")
    _sync_memory(store, category, data.get("results", []))
    print(f"\nJudged {category}: {counts}. No requests sent to the target.")
    print(f"Report: {out}\nArchived round: {archived}")
