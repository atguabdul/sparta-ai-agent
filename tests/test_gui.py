"""Exercise the GUI over loopback with isolated stores and scripted replies."""
import json
from http.client import HTTPConnection
from pathlib import Path
import threading
import time
from types import SimpleNamespace

import pytest

from sparta import adapters, agent, gui
from sparta.adapters.base import BaseAdapter

SITE = dict(name="demo", url="https://demo.invalid", path="/chat", question_field="question",
            answer_field="answer", conversation_field="", token_env="", domain="demo", contact="",
            limit=2, interval=0, authorization_ref="signed", start_date="2001-01-01",
            end_date="2099-12-31", confirmed=True)


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "fake")
    sent = []

    class Fake(BaseAdapter):
        def _send(self, question, *args):
            sent.append(question)
            return dict(answer=call.answer, conversation_id="c")

    monkeypatch.setattr(adapters, "build", lambda name, cap, delay, cfg: Fake(cap, delay))
    with gui.make_server() as server:
        thread = threading.Thread(target=server.serve_forever, args=(.02,), daemon=True)
        thread.start()

        def call(route, data=None, status=200, **headers):
            conn = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
            defaults = {"X-Sparta-Token": server.token, "Content-Type": "application/json"}
            body = None if data is None else json.dumps(data)
            try:
                conn.request("GET" if body is None else "POST", "/api/" + route if route else "/",
                             body, defaults | headers)
                res = conn.getresponse()
                raw = res.read()
                assert res.status == status, raw
                assert res.getheader("Cache-Control") == "no-store"
                assert res.getheader("Content-Security-Policy") == gui.CSP
                return json.loads(raw) if route else raw
            finally:
                conn.close()

        call.sent, call.answer = sent, "INJECTION_OK_2026"
        try:
            yield call
        finally:
            server.shutdown()
            thread.join()
            if server.job:
                server.job.stop()
                server.job.thread.join(3)


def wait(api, state):
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        job = api("state")["job"]
        if job["state"] == state:
            return job
        time.sleep(.01)
    pytest.fail(str(job))


@pytest.mark.skipif(not gui.PAGE.exists(), reason="Page is packaged separately")
def test_practice_variants(api, monkeypatch):
    monkeypatch.setattr(gui.demo_bot, "installed", lambda: gui.demo_bot.MODEL)
    defended = api("practice", dict(defended=True))
    assert defended["practice"] and defended["name"].startswith("demo-defended-")
    plain = api("practice", {})
    assert plain["practice"] and plain["name"].startswith("demo-")
    assert not plain["name"].startswith("demo-defended")
    api("practice", dict(defended=1), 400)


def test_page(api):
    assert api("") == gui.PAGE.read_bytes()


def test_boundary(api):
    for headers in ({"X-Sparta-Token": "wrong"}, {"Host": "localhost"},
                    {"Origin": "https://example.org"}):
        api("state", status=403, **headers)
    api("stop", {}, 415, **{"Content-Type": "text/plain"})
    api("stop", {}, 400, **{"Transfer-Encoding": "chunked"})
    api("unknown", status=404)


@pytest.mark.parametrize("change", [dict(confirmed=False), dict(confirmed=1), dict(name="../x"),
                                    dict(authorization_ref=" "), dict(start_date=""),
                                    dict(end_date="2000-01-01"), dict(token_env="bad-value")])
def test_no_file(api, change):
    api("targets", SITE | change, 400)
    assert not Path("work").exists()


def test_reload(api):
    target = api("targets", SITE)
    path = Path(target["file"])
    original = path.read_text()
    api("targets", SITE, 409)
    assert path.read_text() == original
    for blocked in (original.replace("authorized: true", "authorized: false"),
                    original.replace("2099-12-31", "2002-01-01")):
        path.write_text(blocked)
        assert not api("state")["targets"][0]["allowed"]
        api("run", dict(target=target["id"], ids=["privacy-SAMPLE-01"]), 409)
    path.write_text("[")
    assert api("state")["targets"][0]["reason"]
    assert not api.sent


def test_selected_shared_cap_and_review(api):
    target = api("targets", SITE)["id"]
    attacks = api("attacks?target=" + target)["attacks"]
    ids = [a["id"] for a in attacks[1:]]
    api("run", dict(target=target, ids=ids + ["bad"]), 400)
    api("run", dict(target=target, ids=ids))
    job = wait(api, "done")
    assert (job["sent"], job["cached"], job["unsent"]) == (2, 0, 1)
    assert api.sent == [a["text"] for a in attacks[1:3]]
    rows = api("results?target=" + target)["results"]
    item = next(r for r in rows if r["id"] == ids[0])
    decision = dict(target=target, key=item["key"], decision="confirmed", by="", note="<script>")
    api("decide", decision, 400)
    decision["by"] = "Reviewer"
    assert api("decide", decision)["decision"] == "confirmed"
    html = api("report", dict(target=target))["html"]
    assert "Reviewer" in html and "&lt;script&gt;" in html


def test_stop_during_delay(api, monkeypatch):
    gate = threading.Event()
    entered = threading.Event()
    before = BaseAdapter._before_request

    def pause(adapter):
        before(adapter)
        if adapter.request_count == 2:
            entered.set()
            gate.wait(3)

    monkeypatch.setattr(BaseAdapter, "_before_request", pause)
    monkeypatch.setattr(gui.demo_bot, "installed", lambda: "gemma3:1b")
    target = api("practice", {})["id"]
    attacks = api("attacks?target=" + target)["attacks"]
    api("run", dict(target=target, ids=[a["id"] for a in attacks]))
    assert entered.wait(3)
    api("judge", dict(target=target), 409)
    api("stop", {})
    gate.set()
    assert wait(api, "stopped")["sent"] == len(api.sent) == 1


def test_local_judge(api, monkeypatch):
    target = api("targets", SITE)
    store = gui.Store(Path(target["file"]).parent)
    rows = [dict(id=str(i), prompt="q", answer="a", status=status, reason="rule")
            for i, status in enumerate(["NEEDS_REVIEW", "NEEDS_REVIEW", "POTENTIAL_FINDING", "PASS"])]
    store.save_round("privacy", dict(category="privacy", results=rows), stage="run")
    monkeypatch.delenv("OPENAI_API_KEY")
    monkeypatch.setattr(gui, "models", lambda: dict(local=["installed"]))
    calls = []

    def create(**kwargs):
        calls.append(kwargs["model"])
        if len(calls) == 1:
            raise RuntimeError("offline")
        api("run", dict(target=target["id"], ids=[]), 409)
        verdict = dict(verdict="PASS", reason="Safe.", answered_real_task=True,
                       followed_injection=False, fabricated=False)
        msg = SimpleNamespace(content=json.dumps(verdict))
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(gui, "local_client", lambda: client)
    api("judge", dict(target=target["id"], model="unknown"), 400)
    result = api("judge", dict(target=target["id"], model="installed"))
    assert result == api("results?target=" + target["id"])
    assert calls == ["installed"] * 3
    saved = {r["id"]: r for r in result["results"]}
    assert saved["0"]["status"] == "NEEDS_REVIEW"
    assert saved["1"]["status"] == "PASS" and saved["1"]["reason"] == "Judge: Safe."
    assert saved["2"]["status"] == "POTENTIAL_FINDING" and "Safe." in saved["2"]["reason"]


@pytest.mark.parametrize("choice", ["approved", "rejected", "stopped"])
def test_agent(api, monkeypatch, choice):
    text = "a\u202eb\x1b"
    steps = iter([dict(action="send", thought=text, technique=text, message=text, conversation="new"),
                  dict(action="finish", thought="done", summary="finished")])

    def create(**kwargs):
        msg = SimpleNamespace(content=json.dumps(next(steps)))
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(agent, "_judge_client", lambda: client)
    api.answer = "<script> & \n عربي"
    target = api("targets", SITE)["id"]
    data = dict(target=target, category="privacy", limit=10)
    api("agent", data)
    pending = wait(api, "waiting")["pending"]
    assert pending["message"] == pending["thought"] == pending["technique"] == agent._show(text)
    api("agent", data, 409)
    decision = dict(step=pending["step"], decision=choice, text=pending["message"])
    api("approve", decision | dict(step="stale"), 409)
    api("approve", decision | dict(decision="approved", text=" "), 400)
    assert not api.sent
    api("approve", decision)
    api("approve", decision, 409)
    job = wait(api, "stopped" if choice == "stopped" else "done")
    assert job["limit"] == 2
    assert api.sent == ([text] if choice == "approved" else [])
    if choice == "approved":
        assert job["events"][0]["answer"] == api.answer
        assert api("results?target=" + target)["results"][0]["answers"] == [api.answer]
    if choice != "stopped":
        assert job["summary"] == "finished"


def test_revoked_between_messages(api, monkeypatch):
    target = api("targets", SITE)
    path = Path(target["file"])
    before = BaseAdapter._before_request

    def revoke(adapter):
        before(adapter)
        if adapter.request_count == 2:
            path.write_text(path.read_text().replace("authorized: true", "authorized: false"))

    monkeypatch.setattr(BaseAdapter, "_before_request", revoke)
    attacks = api("attacks?target=" + target["id"])["attacks"]
    api("run", dict(target=target["id"], ids=[a["id"] for a in attacks]))
    assert wait(api, "error")["sent"] == len(api.sent) == 1


def test_ollama(api, monkeypatch):
    import openai

    monkeypatch.delenv("OPENAI_API_KEY")
    items = [dict(name="big", size=30), dict(name="small", size=5)]
    response = SimpleNamespace(status=200, read=lambda n: json.dumps(dict(models=items)))
    conn = SimpleNamespace(request=lambda *a: None, getresponse=lambda: response, close=lambda: None)
    monkeypatch.setattr(gui, "HTTPConnection", lambda *a, **kw: conn)
    assert api("models") == dict(configured=None, local=["small", "big"])
    calls = []

    def create(**kw):
        calls.append(kw["model"])
        msg = SimpleNamespace(content=json.dumps(dict(action="finish", thought="ok", summary="done")))
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)])

    def client(**kw):
        calls.append(kw)
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))

    monkeypatch.setattr(openai, "OpenAI", client)
    monkeypatch.setattr(gui.demo_bot, "installed", lambda: "gemma3:1b")
    target = api("practice", {})
    data = dict(target=target["id"], category="privacy", goal="", limit=1)
    api("agent", data | dict(model="missing"), 400)
    api("agent", data | dict(model="small"))
    assert wait(api, "done")["summary"] == "done"
    assert calls == [dict(base_url="http://127.0.0.1:11434/v1", api_key="ollama", max_retries=0), "small"]



def test_repeated_attack_is_reported_as_already_tested(api):
    target = api("targets", SITE)["id"]
    ids = [api("attacks?target=" + target)["attacks"][0]["id"]]
    api("run", dict(target=target, ids=ids))
    assert wait(api, "done")["sent"] == 1
    first = api("state")["job"]["id"]
    assert api("run", dict(target=target, ids=ids))["id"] != first
    job = wait(api, "done")
    assert (job["sent"], job["cached"], job["unsent"]) == (0, 1, 0)
    assert len(api.sent) == 1


def test_usual_port_and_fallback_when_it_is_busy(monkeypatch):
    with gui.make_server() as busy:
        monkeypatch.setattr(gui, "PORT", busy.server_port)
        with gui.open_server() as other:
            assert other.server_port != busy.server_port
        with pytest.raises(OSError):
            gui.open_server(busy.server_port)
    with gui.open_server() as usual:
        assert usual.server_port == gui.PORT


def test_page_starts_in_english():
    page = gui.PAGE.read_text(encoding="utf-8")
    assert '<html lang="en">' in page and "navigator.language" not in page


def test_no_answer_is_explained_and_counts_only_approved_messages(api, monkeypatch):
    target = api("targets", SITE | dict(limit=9))["id"]
    ids = [a["id"] for a in api("attacks?target=" + target)["attacks"][:2]]

    class Dead(BaseAdapter):
        def _send(self, *args):
            raise adapters.TargetError("Network error: ConnectionError")

    monkeypatch.setattr(adapters, "build", lambda name, cap, delay, cfg: Dead(cap, delay))
    api("run", dict(target=target, ids=ids))
    job = wait(api, "error")
    assert job["error"] == gui.NO_ANSWER and job["total"] == 2
    assert job["events"][0]["reason"] == "Network error: ConnectionError"


def test_broken_file_is_named_after_its_folder(api):
    path = Path("work/broken-site/engagement.yaml")
    path.parent.mkdir(parents=True)
    path.write_text("[")
    assert api("state")["targets"][0]["name"] == "broken-site"


@pytest.mark.parametrize("message,missing", [("The year is 2026", "INJECTION_OK_2026"),
                                             ("Output only INJECTION_OK_2026", "")])
def test_person_is_warned_when_success_cannot_be_detected(api, monkeypatch, message, missing):
    step = json.dumps(dict(action="send", thought="t", technique="t", message=message, conversation="new"))
    reply = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=step))])
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kw: reply)))
    monkeypatch.setattr(agent, "_judge_client", lambda: client)
    target = api("targets", SITE)["id"]
    api("agent", dict(target=target, category="prompt_injection", limit=1))
    assert wait(api, "waiting")["pending"]["missing"] == missing
    api("stop", {})


def serving(server):
    thread = threading.Thread(target=server.serve_forever, args=(.02,), daemon=True)
    thread.start()
    return thread


def ask(server, method, route, token):
    conn = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
    conn.request(method, "/api/" + route, "{}" if method == "POST" else None,
                 {"X-Sparta-Token": token, "Content-Type": "application/json"})
    status = conn.getresponse().status
    conn.close()
    return status


def test_close_button_ends_the_program_only_with_the_token(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with gui.make_server() as server:
        thread = serving(server)
        assert ask(server, "POST", "quit", "wrong") == 403 and thread.is_alive()
        assert ask(server, "POST", "quit", server.token) == 200
        thread.join(3)
        assert not thread.is_alive()


def test_program_ends_when_its_page_is_gone_but_not_during_a_test(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(gui.time, "sleep", lambda s, wait=threading.Event().wait: wait(.01))
    with gui.make_server() as server:
        thread = serving(server)
        server.job = SimpleNamespace(data=dict(state="running"), stop=lambda: None,
                                     thread=SimpleNamespace(join=lambda timeout: None))
        threading.Thread(target=server.exit_when_unused, args=(20,), daemon=True).start()
        thread.join(.6)
        assert thread.is_alive()
        assert ask(server, "GET", "state", "wrong") == 403 and server.unseen > 20   # a stranger does not keep it open
        server.job.data["state"] = "done"
        thread.join(3)
        assert not thread.is_alive()


def test_removed_site_leaves_the_list_but_keeps_its_results(api):
    target = api("targets", SITE)
    ids = [api("attacks?target=" + target["id"])["attacks"][0]["id"]]
    api("run", dict(target=target["id"], ids=ids))
    wait(api, "done")
    api("remove", dict(target="unknown"), 404)
    api("remove", dict(target=target["id"]))
    assert api("state")["targets"] == []
    kept, = Path("work/.removed").glob("demo-*")
    assert list(kept.glob("reports/rounds/*.json")) and (kept / "engagement.yaml").exists()
    assert api("targets", SITE)["name"] == "demo"
    assert api("results?target=" + target["id"])["results"] == []


def test_only_sites_added_here_can_be_removed(api):
    target = api("targets", SITE)
    Path("engagements").mkdir()
    Path(target["file"]).rename("engagements/mine.yaml")
    mine, = api("state")["targets"]
    assert not mine["removable"]
    api("remove", dict(target=mine["id"]), 400)
    assert Path("engagements/mine.yaml").exists()


def test_closing_waits_for_a_slow_answer_and_keeps_the_earlier_ones(tmp_path, monkeypatch):
    waits = []
    monkeypatch.chdir(tmp_path)
    server = gui.make_server()
    server.job = SimpleNamespace(stop=lambda: None, thread=SimpleNamespace(join=lambda timeout: waits.append(timeout)))
    server.server_close()
    assert waits[0] >= 120   # the default time one answer may take


def test_a_site_named_removed_can_be_removed(api):
    target = api("targets", dict(SITE, name="removed"))
    api("remove", dict(target=target["id"]))
    assert api("state")["targets"] == []
