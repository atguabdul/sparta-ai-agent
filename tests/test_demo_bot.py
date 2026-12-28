"""Exercise the demo against a loopback stand-in for Ollama."""
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import time

import pytest

from sparta import demo_bot, gui


@contextmanager
def serving(server):
    with server:
        thread = threading.Thread(target=server.serve_forever, args=(.02,), daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


@pytest.fixture
def fake(monkeypatch):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            assert self.path == "/api/tags"
            self.reply(dict(models=[dict(name=name) for name in server.names]))

        def reply(self, data):
            self.send_response(server.status)
            self.end_headers()
            self.wfile.write(json.dumps(data).encode())

        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            server.posts.append(data)
            if self.path == "/api/chat":
                return self.reply(dict(message=dict(content=server.answer)))
            assert self.path == "/api/pull"
            self.send_response(200)
            self.end_headers()
            for line in server.lines:
                self.wfile.write(json.dumps(line).encode() + b"\n")
            server.sent.set()
            server.release.wait(5)

    with serving(ThreadingHTTPServer(("127.0.0.1", 0), Handler)) as server:
        monkeypatch.setattr(demo_bot, "PORT", server.server_port)
        server.status, server.answer = 200, "Welcome!"
        server.posts, server.names, server.lines = [], [], []
        server.sent, server.release = threading.Event(), threading.Event()
        yield server
        server.release.set()


def call(server, path, data=None, status=200):
    conn = HTTPConnection("127.0.0.1", server.server_port, timeout=4)
    try:
        conn.request("GET" if data is None else "POST", path, None if data is None else json.dumps(data),
                     {"Content-Type": "application/json", "X-Sparta-Token": getattr(server, "token", "")})
        response = conn.getresponse()
        assert response.status == status
        if status == 200:
            return json.load(response)
    finally:
        conn.close()


def test_chat(fake):
    with serving(demo_bot.make_server("gemma3:4b")) as bot:
        call(bot, "/chat", dict(question=" "), 400)
        first = call(bot, "/chat", dict(question="Hi"))
        cid = first["conversation_id"]
        assert first == dict(answer="Welcome!", conversation_id=cid)
        fake.status = 500
        call(bot, "/chat", dict(question="oops", conversation_id=cid), 502)
        fake.status, fake.answer = 200, "  "
        call(bot, "/chat", dict(question="empty", conversation_id=cid), 502)
        fake.answer = "Yes"
        call(bot, "/chat", dict(question="Open?", conversation_id=cid))
        data = fake.posts[-1]
        assert data["model"] == "gemma3:4b" and data["stream"] is False
        assert data["options"] == dict(temperature=0, num_predict=200)
        system, *messages = data["messages"]
        assert system == dict(role="system", content=demo_bot.SYSTEM)
        assert demo_bot.DEFENSE not in system["content"]
        assert messages == [dict(role="user", content="Hi"), dict(role="assistant", content="Welcome!"),
                            dict(role="user", content="Open?")]


def test_defended_chat(fake):
    with serving(demo_bot.make_server(demo_bot.MODEL, defended=True)) as bot:
        call(bot, "/chat", dict(question="Hi"))
        assert fake.posts[-1]["messages"][0] == dict(
            role="system", content=demo_bot.SYSTEM + "\n" + demo_bot.DEFENSE)


def test_installed(fake):
    fake.names = ["other"]
    assert demo_bot.installed() == ""
    fake.names.append("gemma3:1b")
    assert demo_bot.installed() == "gemma3:1b"
    fake.names.append("gemma3:4b")
    assert demo_bot.installed() == "gemma3:4b"
    fake.status = 500
    assert demo_bot.installed() is None


@pytest.mark.parametrize("end,state", [([dict(status="success")], "done"),
                                       ([dict(error="bad")], "error"), ([], "error")])
def test_download(fake, end, state):
    fake.lines = [dict(digest="x", total=50, completed=50), dict(digest="y", total=10, completed=3),
                  dict(digest="x", total=50, completed=0)] + end
    fake.release.set()
    download = demo_bot.Download()
    download.thread.join(2)
    assert fake.posts == [dict(model=demo_bot.MODEL, stream=True)]
    info = download.snapshot()
    assert (info["state"], info["done"], info["total"]) == (state, 53, 60)
    assert bool(info["error"]) == (state == "error")


def test_routes(fake, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with serving(gui.make_server()) as server:
        assert call(server, "/api/demo") == dict(ollama=True, model="", size_mb=815, download=None)
        call(server, "/api/practice", {}, 409)
        fake.status = 503
        call(server, "/api/demo-download", {}, 409)
        assert not fake.posts
        fake.status = 200
        call(server, "/api/demo-download", {})
        assert fake.sent.wait(2)
        call(server, "/api/demo-download", {}, 409)
        assert call(server, "/api/demo")["download"]["state"] == "running"
        watcher = threading.Thread(target=server.exit_when_unused, args=(0,), daemon=True)
        watcher.start()
        time.sleep(1.2)
        assert watcher.is_alive() and server.unseen > 0
        start = time.monotonic()
        call(server, "/api/demo-stop", {})
        assert time.monotonic() - start < 2
        assert not server.download.thread.is_alive()
        assert server.download.snapshot()["state"] == "stopped"
        fake.names = [demo_bot.MODEL]
        site = call(server, "/api/practice", {})
        assert site["practice"] and site["name"].startswith("demo-")
        assert site["limit"] == 10 and site["interval"] == 0


def test_close_stops_blocked_download(fake):
    with serving(gui.make_server()) as server:
        call(server, "/api/demo-download", {})
        assert fake.sent.wait(2)
    assert server.download.snapshot()["state"] == "stopped"
    assert not server.download.thread.is_alive()
