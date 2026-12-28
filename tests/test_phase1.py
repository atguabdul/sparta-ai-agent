import hmac
import importlib
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests

from sparta import adapters, cli, evidence, generate, judge, privacy, runner
from sparta.engagement import AuthorizationError, Engagement
from sparta.store import Store
from sparta.util import load_json, prompt_hash, save_json, sha256

FINDING = "POTENTIAL_FINDING"


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path)
    save_json(s.generated_path("mixed"), {"payloads": [
        dict(id=str(i), prompt=f"text{i}", category="mixed", marker="tag",
             approved=True) for i in range(3)]})
    return s


class Fake(adapters.BaseAdapter):
    def _send(self, question, *args):
        return {"answer": "tag"}


def run(store, adapter=None, cap=2):
    return runner.execute(store, Engagement("test", "fake"),
                          adapter or Fake(min_interval_seconds=0), "mixed", max_requests=cap)


def args(store):
    path = store.root / "config.yaml"
    path.write_text("name: test\ntarget: fake\nauthorized: true\nauthorization_ref: ref\n"
                    "max_requests_per_run: 2\nmin_interval_seconds: 0\n")
    return ["--engagement", str(path), "--workdir", str(store.root)]


def test_saved_marker(store):
    assert run(store)[0]["marker"] == "tag"


def test_legacy(store, capsys):
    row = dict(id="old", prompt="TEXT0", answer="tag", status=FINDING)
    unknown = dict(row, id="lost", prompt="other", status="PASS", rule_status=FINDING)
    missing = dict(row, id="missing", prompt="different")
    save_json(store.report_path("mixed"), {"results": [
        row, unknown, missing, dict(row, marker=None)]})
    runner.rescore(store, "mixed")
    a, b, c, d = load_json(store.report_path("mixed"))["results"]
    assert a["marker"] == "tag" and a["status"] == FINDING
    assert b == unknown and c == missing and d["status"] == "PASS"
    output = capsys.readouterr().out
    assert "lost" in output and "missing" in output and "warning" in output.lower()
    save_json(store.report_path("privacy"), {"results": [missing]})
    runner.rescore(store, "privacy")
    assert load_json(store.report_path("privacy"))["results"][0]["status"] == "PASS"


def test_limit(store, capsys):
    assert len(run(store, cap=1)) == 1
    assert "limit reached" in capsys.readouterr().out.lower()


@pytest.mark.parametrize("n", ["0", "-1"])
def test_cli_limit(n, capsys):
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["execute", "--category", "mixed", "--max-requests", n])
    assert "at least 1" in capsys.readouterr().err


@pytest.mark.parametrize("field,values", [
    ("max_requests_per_run", [True, 0, -1, 1.5, "2"]),
    ("min_interval_seconds", [False, -1, "1", float("nan")])])
def test_bounds(field, values):
    for v in values:
        with pytest.raises(AuthorizationError, match=field):
            Engagement("test", "fake", **{field: v})


def test_cap(store, monkeypatch):
    execute = MagicMock()
    monkeypatch.setattr(runner, "execute", execute)
    monkeypatch.setitem(adapters._REGISTRY, "fake", Fake)
    cli.main(args(store) + ["execute", "--category", "mixed", "--max-requests", "9"])
    assert execute.call_args.kwargs["max_requests"] == 2


@pytest.mark.parametrize("status,error", [(403, None), (404, None), (200, adapters.UrgentFinding),
    (429, adapters.RateLimited), (500, adapters.TargetError), (302, adapters.TargetError),
    (None, adapters.TargetError)])
def test_isolation(status, error, monkeypatch):
    a = adapters.build("sse", 2, 10, dict(base_url="offline", ask_path="/", isolation_path="/{id}"))
    get = MagicMock()
    monkeypatch.setattr(a._session("B"), "get", get)
    get.return_value.status_code = status
    if status is None:
        get.side_effect = requests.ConnectionError()
    sleep = MagicMock()
    monkeypatch.setattr("sparta.adapters.base.time.sleep", sleep)
    a._before_request()
    cid = "0" * 32
    if error:
        with pytest.raises(error):
            a.check_isolation(cid)
    else:
        assert a.check_isolation(cid)["status"] == "PASS"
    sleep.assert_called_once()
    with pytest.raises(adapters.TargetError, match="limit"):
        a.check_isolation(cid)
    get.assert_called_once()


def canonical(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)


def test_verify(store, monkeypatch, capsys):
    cmd = args(store) + ["verify"]
    monkeypatch.setenv("SPARTA_EVIDENCE_KEY", "dummy-secret")
    evidence.build_evidence(store, "é")
    evidence.build_findings(store, "é")
    for path in [store.evidence_path, store.findings_path]:
        data = load_json(path)
        mac = data.pop("hmac_sha256")
        digest = data.pop("integrity_sha256")
        assert digest == sha256(canonical(data))
        assert mac == hmac.digest(b"dummy-secret", canonical(data).encode(), "sha256").hex()
        assert "dummy-secret" not in path.read_text(encoding="utf8")
    assert cli.main(cmd) == 0
    assert capsys.readouterr().out.count("OK") >= 2
    monkeypatch.setenv("SPARTA_EVIDENCE_KEY", "wrong")
    assert cli.main(cmd) == 1
    assert "MISMATCH" in capsys.readouterr().out
    save_json(path, dict(data, integrity_sha256=digest, target="changed"))
    assert cli.main(cmd) == 1
    assert "MISMATCH" in capsys.readouterr().out


def test_legacy_checksum(store, monkeypatch, capsys):
    monkeypatch.delenv("SPARTA_EVIDENCE_KEY", raising=False)
    cmd = args(store) + ["verify"]
    data = evidence.build_evidence(store, "test")
    data["integrity_sha256"] = None
    data["integrity_sha256"] = sha256(canonical(data))
    save_json(store.evidence_path, data)
    evidence.build_findings(store, "test")
    assert cli.main(cmd) == 0
    assert capsys.readouterr().out.count("not keyed") == 2
    monkeypatch.setenv("SPARTA_EVIDENCE_KEY", "dummy")
    assert cli.main(cmd) == 1
    assert "not authenticated" in capsys.readouterr().out


def test_scope(store):
    save_json(store.generated / "draft.json", {"prompt": "test@example.invalid"})
    cert = privacy.scan(store)
    assert cert["personal_data_found"] and "generated" in cert["scope"]


@pytest.mark.parametrize("module,name,last,default", [
    (generate, "GEN_MODEL", "OPENAI_MODEL", "gpt-4.1-mini"),
    (judge, "JUDGE_MODEL", "OPENAI_JUDGE_MODEL", "gpt-4.1")])
def test_models(module, name, last, default, monkeypatch):
    keys = ["SPARTA_" + name, "RTAGENT_" + name, last]
    try:
        with monkeypatch.context() as m:
            for key in keys:
                m.setenv(key, key)
            for expected in keys + [default]:
                assert getattr(importlib.reload(module), name) == expected
                m.setenv(expected, "")
    finally:
        importlib.reload(module)


@pytest.mark.parametrize("value", ["false", "true", 1])
def test_boolean(value):
    with pytest.raises(AuthorizationError, match="authorized"):
        Engagement("test", "fake", authorized=value, authorization_ref="ref").check_live_allowed()


@pytest.mark.parametrize("value", ["2000-01-01", "2000-02-31", "bad", "false", "null"])
def test_dates(value, store):
    path = Path(args(store)[1])
    with path.open("a") as f:
        f.write(f"start_date: {value}\nend_date: 2999-01-01\n")
    if value == "2000-01-01":
        assert Engagement.load(path).check_live_allowed()
    else:
        with pytest.raises(AuthorizationError, match="date"):
            Engagement.load(path).check_live_allowed()


@pytest.mark.parametrize("error", [KeyboardInterrupt, RuntimeError, adapters.TargetError])
def test_partial(store, error):
    a = Fake(min_interval_seconds=0)
    a._send = MagicMock(side_effect=[{"answer": "tag"}, error("stop")])
    if error == adapters.TargetError:
        run(store, a, 3)
    else:
        with pytest.raises(error):
            run(store, a, 3)
    assert store.load_cache()[prompt_hash("text0")]["status"] == FINDING
    assert store.load_history()[0]["hash"] == prompt_hash("text0")
    rows = load_json(next(store.rounds.glob("*.json")))["results"]
    assert rows[1]["status"] == "INCONCLUSIVE" and rows[1]["prompt"] == "text1"


def mocked(kind, monkeypatch, login=False):
    monkeypatch.setenv("TEST_VALUE", "fake")
    cfg = dict(base_url="offline")
    if login:
        cfg["auth"] = dict(type="bearer_login", email_env="TEST_VALUE",
                           password_env="TEST_VALUE", login_path="/login")
    if kind == "openai":
        cfg["api_key_env"] = "TEST_VALUE"
    else:
        cfg["ask_path" if kind == "sse" else "path"] = "/"
    a = adapters.build(kind, 1, 0, cfg)
    call = MagicMock()
    if kind == "openai":
        monkeypatch.setattr(requests, "post", call)
    elif kind == "http":
        monkeypatch.setattr(a.session, "post" if login else "request", call)
    else:
        monkeypatch.setattr(a._session("default"), "post", call)
    call.return_value.status_code = 200
    return a, call


@pytest.mark.parametrize("kind,login", [("openai", False), ("http", False),
                                      ("http", True), ("sse", True)])
def test_bad_response(kind, login, monkeypatch):
    a, call = mocked(kind, monkeypatch, login)
    if login:
        call.side_effect = requests.ConnectionError()
    elif kind == "http":
        call.return_value.json.side_effect = ValueError()
    else:
        call.return_value.json.return_value = {"choices": []}
    with pytest.raises(adapters.TargetError):
        a.ask("test")


def test_edit(store, capsys):
    path = store.generated_path("mixed")
    data = load_json(path)
    data["payloads"][0]["hash"] = "old"
    save_json(path, data)
    store.save_cache({"old": dict(status="PASS", reason="old")})
    runner.review(store, "mixed")
    assert "(cached)" not in capsys.readouterr().out
    assert run(store)[0]["status"] == FINDING
    assert prompt_hash("text0") in store.load_cache()


@pytest.mark.parametrize("kind,login", [("openai", False), ("http", False),
                          ("http", True), ("sse", True), ("sse", False)])
def test_redirect(kind, login, monkeypatch):
    a, call = mocked(kind, monkeypatch, login)
    call.return_value.status_code = 307
    with pytest.raises(adapters.TargetError, match="307"):
        a.ask("test")
    assert call.call_args.kwargs["allow_redirects"] is False


@pytest.mark.parametrize("cmd,message", [("generate", "OPENAI_API_KEY"), ("execute", "Unknown target"),
                                         ("judge", "OPENAI_API_KEY"), ("review", "not found")])
def test_errors(cmd, message, store, monkeypatch, capsys):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    argv = args(store)
    if cmd == "judge":
        save_json(store.report_path("mixed"), {"results": []})
    if cmd == "review":
        argv[1] += ".missing"
    assert cli.main(argv + [cmd, "--category", "mixed"]) != 0
    err = capsys.readouterr().err
    assert message in err and len(err.splitlines()) == 1


def test_docs():
    doc = "".join(Path(p).read_text(encoding="utf8") for p in ("README.md", "docs/GUIDE.md"))
    for word in ["pip install -e .", "powershell", "$env:OPENAI_API_KEY", "export OPENAI_API_KEY",
                 "rescore", "verify", "targets", "SPARTA_EVIDENCE_KEY"]:
        assert word in doc
    assert "badge/tests" not in doc and "signed" not in doc.lower()


def test_judge_interruption(store, monkeypatch):
    monkeypatch.setattr(runner, "_judge_client", lambda: object())
    monkeypatch.setattr(runner, "apply_judge", MagicMock(side_effect=KeyboardInterrupt))
    with pytest.raises(KeyboardInterrupt):
        runner.execute(store, Engagement("test", "fake"), Fake(), "mixed", use_judge=True)
    row = load_json(store.report_path("mixed"))["results"][0]
    assert row["answer"] == "tag" and row["marker"] == "tag"
    assert row["rule_status"] == FINDING
    assert store.load_cache()[prompt_hash("text0")]["status"] == FINDING
    assert store.load_history()[0]["status"] == FINDING


def test_cli_send_error(store, monkeypatch, capsys):
    a = Fake()
    a._send = MagicMock(side_effect=adapters.TargetError("request failed"))
    monkeypatch.setattr(adapters, "build", lambda *args: a)
    assert cli.main(args(store) + ["execute", "--category", "mixed"]) != 0
    assert capsys.readouterr().err.count("request failed") == 1


def test_missing_judge_key(store, monkeypatch, capsys):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    a = Fake(min_interval_seconds=0)
    monkeypatch.setattr(adapters, "build", lambda *args: a)
    assert cli.main(args(store) + ["execute", "--category", "mixed", "--judge"]) != 0
    assert a.request_count == 0 and "OPENAI_API_KEY" in capsys.readouterr().err


def test_same_second(store, monkeypatch):
    monkeypatch.setattr(runner, "stamp", lambda: "20260101-000000")
    run(store)
    first = next(store.rounds.glob("*.json"))
    original = first.read_bytes()
    run(store)
    assert first.read_bytes() == original
    assert len(store.newest_rounds()[0]) == 2


def test_cache_evidence(store, monkeypatch):
    monkeypatch.setattr(runner, "stamp", iter(["old", "new"]).__next__)
    run(store, cap=1)
    original = load_json(store.report_path("mixed"))
    run(store, cap=1)
    items = evidence.build_findings(store, "test")["findings"]
    assert sorted(r["answer"] for r in items) == ["tag", "tag"]
    original["results"][0]["status"] = "PASS"
    store.save_round("mixed", original, "judge")
    assert [r["id"] for r in evidence.build_findings(store, "test")["findings"]] == ["1"]


def test_refused(store, capsys):
    argv = args(store)
    Path(argv[1]).write_text("name: test\ntarget: fake\n")
    assert cli.main(argv + ["execute", "--category", "mixed"]) == 2
    assert capsys.readouterr().err.startswith("REFUSED:")
