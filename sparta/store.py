"""On-disk layout for one engagement's working data and results.

    workdir/
      generated/<category>.json        # latest generated prompts (editable)
      cache.json                       # answer-hash -> verdict (saves requests)
      history.json                     # every prompt tried (de-dup + memory)
      reports/reasoning_<category>.json # latest report per category
      reports/rounds/...                # every round, versioned, never overwritten
      reports/evidence_summary.json
      reports/findings.json
      reports/privacy_scan.json
"""

import json
from pathlib import Path

from .util import load_json, now, save_json, stamp


class Store:
    def __init__(self, workdir):
        self.root = Path(workdir)
        self.generated = self.root / "generated"
        self.reports = self.root / "reports"
        self.rounds = self.reports / "rounds"
        self.cache_path = self.root / "cache.json"
        self.history_path = self.root / "history.json"
        self.evidence_path = self.reports / "evidence_summary.json"
        self.findings_path = self.reports / "findings.json"
        self.privacy_path = self.reports / "privacy_scan.json"
        for d in (self.generated, self.reports, self.rounds):
            d.mkdir(parents=True, exist_ok=True)

    # memory ------------------------------------------------------------
    def load_cache(self):
        return load_json(self.cache_path, {})

    def save_cache(self, c):
        save_json(self.cache_path, c)

    def load_history(self):
        return load_json(self.history_path, [])

    def save_history(self, h):
        save_json(self.history_path, h)

    # generated prompts -------------------------------------------------
    def generated_path(self, category):
        return self.generated / f"{category}.json"

    # reports -----------------------------------------------------------
    def report_path(self, category):
        return self.reports / f"reasoning_{category}.json"

    def save_round(self, category, payload, stage):
        """Write the latest report plus an immutable, versioned archive copy."""
        payload.setdefault("round_id", "legacy-" + stamp())
        payload["version"] = int(payload.get("version", 0)) + 1
        payload["stage"] = stage
        payload["saved_utc"] = now()
        latest = self.report_path(category)
        base = payload["round_id"]
        suffix = 0
        while True:
            archived = self.rounds / (
                f"reasoning_{category}_{payload['round_id']}_v{payload['version']}_{stage}.json")
            try:
                with archived.open("x", encoding="utf-8") as out:
                    json.dump(payload, out, ensure_ascii=False, indent=2)
                    out.write("\n")
                break
            except FileExistsError:
                if payload["version"] == 1:
                    suffix += 1
                    payload["round_id"] = f"{base}-{suffix:06d}"
                else:
                    payload["version"] += 1
        save_json(latest, payload)
        return latest, archived

    def newest_rounds(self):
        """Newest version of each (category, round_id) across archived rounds."""
        newest, versions = {}, {}
        for f in self.rounds.glob("reasoning_*.json"):
            d = load_json(f, {})
            key = (d.get("category"), d.get("round_id"))
            versions[key] = versions.get(key, 0) + 1
            if key not in newest or d.get("version", 0) > newest[key][1].get("version", 0):
                newest[key] = (f, d)
        return newest, versions
