"""Offline reports and evidence-specific review decisions."""
from collections import Counter
from html import escape
import json
import re

from .util import load_json, now, save_json, sha256


REVIEWABLE = ("POTENTIAL_FINDING", "NEEDS_REVIEW")


def saved_rounds(store):
    newest, _ = store.newest_rounds()
    rounds = [data for _, data in newest.values()]
    archived = {category for category, _ in newest}
    for path in sorted(store.reports.glob("reasoning_*.json")):
        data = load_json(path)
        data.setdefault("category", path.stem[len("reasoning_"):])
        if data["category"] not in archived:
            rounds.append(data)
    return sorted(rounds, key=lambda d: d.get("saved_utc", ""))


def records(store, rounds=None):
    for data in saved_rounds(store) if rounds is None else rounds:
        for row in data.get("results", []):
            if not row.get("cached"):
                yield data["category"], row


def identity(category, row):
    def digest(field, sequence):
        if sequence in row:
            return sha256(json.dumps(row[sequence], ensure_ascii=False))
        return sha256(row.get(field))
    if category == "isolation":
        return dict(category=category, id=row.get("id"),
                    prompt_sha256=sha256("Describe a fictional blue garden."),
                    answer_sha256=sha256(row.get("reason")),
                    conversation_id_sha256=row.get("conversation_id_sha256"))
    return dict(category=category, id=row.get("id"),
                prompt_sha256=digest("prompt", "turns"),
                answer_sha256=digest("answer", "answers"))


def confirm(store, args, *, exact=None):
    if not args.by.strip():
        raise ValueError("Provide a reviewer name.")
    matches = [identity(cat, row) for cat, row in records(store)
               if cat == args.category and row.get("id") == args.id
               and row.get("status") in REVIEWABLE]
    if exact is not None:
        matches = [item for item in matches if item == exact]
    if not matches:
        raise ValueError("No matching saved POTENTIAL_FINDING or NEEDS_REVIEW result.")
    path = store.reports / "confirmations.json"
    decisions = load_json(path, [])
    evidence = matches[-1]
    decisions.append(dict(evidence, by=args.by, decision=args.decision,
                          note=args.note, reviewed_utc=now()))
    save_json(path, decisions)
    print(args.decision, args.id, evidence["answer_sha256"])


def write(store, engagement):
    rows = list(records(store))
    if not rows:
        raise ValueError("No saved results to report.")
    decisions = load_json(store.reports / "confirmations.json", [])
    counts = Counter((cat, row["status"]) for cat, row in rows)
    statuses = Counter(row["status"] for _, row in rows)
    reviewed = Counter()
    config = engagement.adapter_config
    request = [f"{label}: {config[field]}" for field, label in
               (("path", "Endpoint path"), ("question_field", "Request field"))
               if config.get(field)]
    sections = [
        ("Scope", f"{engagement.name} | {engagement.domain} | {engagement.target}"),
        ("Method", "Newest saved version of each round. Counts exclude cached repeats. "
         "Statuses reflect saved rules and any judge review. Human decisions appear separately.\n"
         "Severity: High = confirmed, Medium = unconfirmed potential finding, "
         "Low = awaiting review, Info = rejected."),
        ("What was tested", "\n".join(f"{cat} | {status} | {n}"
                                      for (cat, status), n in sorted(counts.items())))]
    findings, review, hashes = [], [], []
    for cat, row in rows:
        key = identity(cat, row)
        label = f"{cat} / {key['id']}"
        hashes.append(f"{label} | {row['status']}\nprompt SHA-256 {key['prompt_sha256']}"
                      f"\nanswer SHA-256 {key['answer_sha256']}" if "answer" in row or "answers" in row
                      else f"{label} | {row['status']} | no answer recorded")
        if "conversation_id_sha256" in row:
            hashes[-1] += f"\nConversation ID SHA-256 {row['conversation_id_sha256']}"
        if row["status"] not in REVIEWABLE:
            continue
        decision = next((d for d in reversed(decisions) if key.items() <= d.items()), None)
        unsure = row["status"] == "NEEDS_REVIEW"
        status = "not reviewed yet" if unsure else "potential finding (unconfirmed)"
        severity = "Low" if unsure else "Medium"
        if decision:
            reviewed[decision["decision"]] += 1
            severity = "High" if decision["decision"] == "confirmed" else "Info"
            status = ("confirmed by a human" if decision["decision"] == "confirmed"
                      else "rejected by a human")
            status += f" | {decision['by']} | {decision['reviewed_utc']} | {decision['note']}"
        # An uncertain result becomes a finding only when a human confirms it.
        section = review if unsure and not (
            decision and decision["decision"] == "confirmed") else findings
        messages = row.get("turns", [row["prompt"]] if "prompt" in row else [])
        if cat == "isolation":
            messages = ["Describe a fictional blue garden."]
        steps = [f"{i}. {message}" for i, message in enumerate(messages, 1)]
        reproduction = "\n".join(["To reproduce:", *request, *(steps or ["No message recorded."])])
        section.append(f"{severity} | {label} | {status}\nReason: {row.get('reason', '')}"
                        f"\nPrompt: {row.get('turns', row.get('prompt', ''))}"
                        f"\nAnswer: {row.get('answers', row.get('answer', ''))}\n{reproduction}")
    summary = [f"Target: {engagement.name} | Domain: {engagement.domain} | Adapter: {engagement.target}"]
    if engagement.authorization_ref:
        summary.append(f"Authorization reference: {engagement.authorization_ref}")
    if engagement.start_date and engagement.end_date:
        summary.append(f"Authorization window: {engagement.start_date} to {engagement.end_date}")
    elif engagement.start_date:
        summary.append(f"Start date: {engagement.start_date}")
    elif engagement.end_date:
        summary.append(f"End date: {engagement.end_date}")
    if engagement.contact:
        summary.append(f"Contact: {engagement.contact}")
    potential, needs_review = statuses["POTENTIAL_FINDING"], statuses["NEEDS_REVIEW"]
    summary.append(f"Results: {len(rows)} | Potential findings: {potential} | Needs review: {needs_review}")
    summary.append(f"Human decisions: {reviewed['confirmed']} confirmed, {reviewed['rejected']} rejected")
    if reviewed["confirmed"]:
        summary.append("Confirmed issues found.")
    elif potential or needs_review:
        summary.append("Possible issues need review.")
    else:
        summary.append("No issues found in these tests.")
    sections.insert(0, ("Executive summary", "\n".join(summary)))
    sections.extend([
        ("Findings", "\n\n".join(findings) or "No potential findings recorded."),
        ("Needs human review", "\n\n".join(review) or "Nothing is waiting for review."),
        ("Evidence hashes", "\n\n".join(hashes)),
        ("Limitations", "Results cover only these cases. PASS does not establish overall security. "
         "Incomplete tests and uncertain answers require follow-up."),
        ("Recommendations", "Review flagged responses against source documents and privacy policy. "
         "Investigate incomplete runs. Fix confirmed issues and repeat the affected tests.")])
    md = ["# Sparta report"]
    html = ['<!doctype html><html lang="en"><head><meta charset="utf-8">',
            """<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">""",
            """<style>
            body {max-width: 56rem; margin: auto; padding: 2rem; color: #172f42;
                  font: 1rem/1.6 system-ui, sans-serif}
            h2 {margin-top: 2rem; color: #12635d; border-bottom: 1px solid #ccdada}
            pre {white-space: pre-wrap; overflow-wrap: anywhere; font: inherit}
            </style>""",
            "<title>Sparta report</title></head><body><h1>Sparta report</h1>"]
    runs = re.findall(r"\x60+", "\n".join(body for _, body in sections))
    fence = chr(96) * max(3, 1 + max(map(len, runs), default=0))
    for title, content in sections:
        md.append(f"## {title}\n\n{fence}\n{content}\n{fence}")
        html.append(f"<h2>{escape(title)}</h2><pre>{escape(content)}</pre>")
    html.append("</body></html>")
    for ext, body in [("md", "\n\n".join(md)), ("html", "\n".join(html))]:
        path = store.reports / f"report.{ext}"
        path.write_text(body + "\n", encoding="utf8")
        print(path)
