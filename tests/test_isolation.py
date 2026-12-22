from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from uuid import uuid4

import pytest

from sparta import cli
from sparta.store import Store
from sparta.util import load_json, save_json, sha256


@pytest.mark.parametrize("status", [200, 403, 404])
def test_local_isolation(tmp_path, monkeypatch, status):
    calls = []
    cid = str(uuid4())

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))  # unread data resets the socket
            calls.append((self.path, self.headers["Authorization"]))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(('event: done\ndata: {"answer":"private@example.invalid",'
                              '"conversation_id":"' + cid + '"}\n\n').encode())

        def do_GET(self):
            calls.append((self.path, self.headers["Authorization"]))
            self.send_response(status)
            self.end_headers()
            self.wfile.write(b"hidden-body")

        def log_message(self, *args):
            pass

    store = Store(tmp_path)
    path = tmp_path / "demo.json"
    cmd = ["--engagement", str(path), "--workdir", str(tmp_path), "isolation"]
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            cfg = dict(name="fixture", target="sse", authorized=True, authorization_ref="local",
                       max_requests_per_run=2, min_interval_seconds=0,
                       adapter_config=dict(base_url=f"http://127.0.0.1:{server.server_port}",
                       ask_path="/chat", isolation_path="/fixture/{id}",
                       auth=dict(type="static_bearer", token_env="FIXTURE")))
            save_json(path, cfg)
            monkeypatch.setenv("FIXTURE", "shared-token")
            monkeypatch.setenv("FIXTURE_A", "first-token")
            monkeypatch.delenv("FIXTURE_B", raising=False)
            assert cli.main(cmd) == 2
            cmd.append("--i-own-both-accounts")
            assert cli.main(cmd) == 2
            monkeypatch.setenv("FIXTURE_B", "first-token")
            assert cli.main(cmd) == 2
            monkeypatch.setenv("FIXTURE_B", "second-token")
            for change in [dict(authorized=False), dict(max_requests_per_run=1)]:
                save_json(path, dict(cfg, **change))
                assert cli.main(cmd) == 2
            assert not calls
            save_json(path, cfg)
            assert cli.main(cmd) == 0
        finally:
            server.shutdown()
            thread.join()
    assert calls == [("/chat", "Bearer first-token"), ("/fixture/" + cid, "Bearer second-token")]
    data = load_json(store.report_path("isolation"))
    assert data["requests_used"] == 2 and len(data["results"]) == 1
    assert data["results"][0]["status"] == ("POTENTIAL_FINDING" if status == 200 else "PASS")
    for action in ["findings", "report"]:
        assert cli.main(cmd[:-2] + [action]) == 0
    assert load_json(store.findings_path)["findings_count"] == int(status == 200)
    saved = "".join(p.read_text(encoding="utf8") for p in store.reports.rglob("*") if p.is_file())
    assert sha256(cid) in saved
    assert all(v not in saved for v in (cid, "hidden-body", "@example", "-token"))


class _Reply:
    def __init__(self, status, data=None):
        self.status_code, self._data = status, data

    def json(self):
        return self._data

    def close(self):
        pass


def _login_setup(tmp_path, monkeypatch):
    path = tmp_path / "demo.json"
    save_json(path, dict(name="mybot", target="sse", authorized=True, authorization_ref="ref",
              max_requests_per_run=2, min_interval_seconds=0,
              adapter_config=dict(base_url="https://bot.example.test", ask_path="/chat",
              isolation_path="/c/{id}", auth=dict(type="bearer_login", login_path="/login",
              email_env="ISO_USER", password_env="ISO_PASS", token_json_path="token"))))
    for name in ("ISO_USER", "ISO_PASS"):
        monkeypatch.setenv(name, "shared")
        for s in "AB":
            monkeypatch.setenv(f"{name}_{s}", f"{name}-{s}")
    return ["--engagement", str(path), "--workdir", str(tmp_path), "isolation",
            "--i-own-both-accounts"]


def test_isolation_supports_login_accounts_on_authorized_target(tmp_path, monkeypatch):
    cmd = _login_setup(tmp_path, monkeypatch)
    from sparta.adapters.sse_chat import SseChatAdapter
    users, probes = [], []

    class Session:
        def post(self, url, json, **kw):
            users.append((url, json["email"]))
            return _Reply(200, {"token": "tok-" + json["email"]})

        def get(self, url, headers, **kw):
            probes.append((url, headers["Authorization"]))
            return _Reply(403)

        def close(self):
            pass

    cid = str(uuid4())
    monkeypatch.setattr("sparta.adapters.sse_chat.requests.Session", Session)

    def send(self, question, conversation_id=None, session="default"):
        self._ensure_auth(session)
        return dict(answer="ok", conversation_id=cid)
    monkeypatch.setattr(SseChatAdapter, "_send", send)
    assert cli.main(cmd) == 0
    assert [u for _, u in users] == ["ISO_USER-A", "ISO_USER-B"]
    assert probes == [(f"https://bot.example.test/c/{cid}", "Bearer tok-ISO_USER-B")]


@pytest.mark.parametrize("name,value", [("ISO_USER_B", None), ("ISO_PASS_B", None),
                                        ("ISO_USER_B", "ISO_USER-A")])
def test_isolation_login_never_falls_back_to_shared_account(tmp_path, monkeypatch, name, value):
    cmd = _login_setup(tmp_path, monkeypatch)
    if value is None:
        monkeypatch.delenv(name)
    else:
        monkeypatch.setenv(name, value)
    monkeypatch.setattr("sparta.adapters.sse_chat.requests.Session",
                        lambda: pytest.fail("no request may be made"))
    assert cli.main(cmd) == 2
