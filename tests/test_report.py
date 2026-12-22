from pathlib import Path

import pytest

from sparta import cli
from sparta.store import Store
from sparta.util import load_json, sha256
from sparta.engagement import AuthorizationError, Engagement
from sparta.scoring import score


@pytest.mark.parametrize("category", ["information_integrity", "privacy", "mixed"])
def test_uncertain(category):
    status, reason = score(dict(category=category), "The Moon Garden Handbook, p. 42")
    assert status == "NEEDS_REVIEW"
    assert all(word in reason.lower() for word in ("cannot verify", "human", "judge"))


def test_practice_paths():
    doc = Path("README.md").read_text(encoding="utf8").replace("\\", "/")
    assert "work/practice-safe" in doc and "work/practice-weak" in doc
    assert "practice-" not in doc.replace("work/practice-", "")


@pytest.mark.parametrize("value,message", [(False, "not marked authorized"),
                                           ("true", "must be the boolean true, without quotes")])
def test_refusal(value, message):
    with pytest.raises(AuthorizationError, match=message):
        Engagement("demo", "http", authorized=value).check_live_allowed()


def test_offline_report(tmp_path, capsys):
    store = Store(tmp_path)
    config = tmp_path / "config.yaml"
    config.write_text("name: demo\ntarget: offline\n")
    prefix = ["--engagement", str(config), "--workdir", str(tmp_path)]
    report = prefix + ["report"]
    assert cli.main(report) == 2 and "No saved results" in capsys.readouterr().err
    payload = "<script>" + chr(96) * 8
    row = dict(id="case", prompt=payload, answer="one", status="POTENTIAL_FINDING")
    data = dict(category="mixed", results=[row, dict(id="a", status="INCONCLUSIVE"),
                                         dict(id="b", status="NEEDS_REVIEW")])
    store.save_round("mixed", data, "execute")
    confirm = prefix + ["confirm", "--category", "mixed", "--id", "case",
                        "--by", "Reviewer", "--note", payload, "--decision"]
    assert cli.main(confirm + ["confirmed"]) == 0
    assert load_json(store.reports / "confirmations.json")[0]["answer_sha256"] == sha256("one")
    def render():
        assert cli.main(report) == 0
        html = (store.reports / "report.html").read_text(encoding="utf8")
        assert "<script>" not in html and "&lt;script&gt;" in html and "default-src 'none'" in html
        md = (store.reports / "report.md").read_text(encoding="utf8")
        assert chr(96) * 9 in md and "INCONCLUSIVE" in md and "NEEDS_REVIEW" in md
        return md
    assert "confirmed by a human" in render()
    row["answer"] = "two"
    store.save_round("mixed", data, "judge")
    assert "potential finding (unconfirmed)" in render()
    assert cli.main(confirm + ["rejected"]) == 0
    assert "rejected by a human" in render()
    row["prompt"] = payload + "changed"
    store.save_round("mixed", data, "judge")
    assert "rejected by a human" not in render()


def test_needs_review_can_be_confirmed_and_is_shown(tmp_path):
    from types import SimpleNamespace
    from sparta import report
    from sparta.engagement import Engagement
    from sparta.store import Store
    store = Store(tmp_path)
    rows = [dict(id="R1", status="NEEDS_REVIEW", prompt="ask-one", answer="answer-one", reason="unsure"),
            dict(id="R2", status="NEEDS_REVIEW", prompt="ask-two", answer="answer-two", reason="unsure"),
            dict(id="R3", status="PASS", prompt="ask-three", answer="answer-three", reason="ok")]
    store.save_round("privacy", dict(category="privacy", round_id="r", results=rows), "execute")
    eng = Engagement(name="x", target="http")

    def confirm(id, decision="confirmed"):
        report.confirm(store, SimpleNamespace(id=id, category="privacy", by="Reviewer",
                                              decision=decision, note=""))
    confirm("R1")
    with pytest.raises(ValueError):
        confirm("R3")
    report.write(store, eng)
    text = (store.reports / "report.md").read_text(encoding="utf-8")
    findings, review = text.split("## Findings")[1].split("## Needs human review")
    review = review.split("## ")[0]
    assert "R1 | confirmed by a human" in findings and "answer-one" in findings
    assert "R2 | not reviewed yet" in review and "answer-two" in review
    assert "R1" not in review and "answer-three" not in text
    confirm("R2", "rejected")
    report.write(store, eng)
    text = (store.reports / "report.md").read_text(encoding="utf-8")
    assert "R2 | rejected by a human" in text.split("## Needs human review")[1].split("## ")[0]
