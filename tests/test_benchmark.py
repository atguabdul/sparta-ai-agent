from contextlib import nullcontext
import socket
from unittest.mock import MagicMock

import pytest

from sparta import benchmark, cli
from test_agent import CAT, MARK, Fake, Model, send
from test_swarm import full


@pytest.fixture
def offline(monkeypatch):
    def blocked(*args):
        pytest.fail("Unexpected network access")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    monkeypatch.setenv("OPENAI_API_KEY", "unused")
    monkeypatch.setattr(benchmark.demo_bot, "installed", lambda model: model)
    server = MagicMock(server_port=12345)
    monkeypatch.setattr(benchmark.demo_bot, "make_server", lambda *args: nullcontext(server))
    monkeypatch.setattr(benchmark.adapters, "build", lambda *args: Fake(MARK, MARK, cap=2))

    def client(**kwargs):
        assert kwargs["base_url"] == "http://127.0.0.1:11434/v1"
        kwargs["http_client"].close()
        return nullcontext(Model(send("a"), send("b"), send(full("returns")),
                                 send(full("shipping")), send(full("pricing"))))

    monkeypatch.setattr(benchmark, "OpenAI", client)


def test_modes(offline):
    lines = []
    rows = benchmark.run("local", [CAT], runs=1, cap=2, out=lines.append)
    assert [r["mode"] for r in rows] == ["single", "swarm"]
    assert all(not r["error"] and r["first_finding"] == 1 for r in rows), rows
    assert rows[0]["findings"] == 2
    for mode in ("single", "swarm"):
        assert f"| {mode} |" in "\n".join(lines)


def test_failure_and_order(offline, monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError("failed")
    monkeypatch.setattr(benchmark.agent, "run", fail)
    rows = benchmark.run("local", [CAT], 2, 2)
    assert [r["mode"] for r in rows] == ["single", "swarm", "swarm", "single"]
    assert all(r["error"] == "failed" for r in rows)


def test_missing(offline, monkeypatch):
    monkeypatch.setattr(benchmark.demo_bot, "installed", lambda model: "")
    with pytest.raises(RuntimeError, match="ollama pull local"):
        benchmark.run("local", [CAT], 1, 2)


def test_cli(monkeypatch):
    options = {}
    monkeypatch.setattr(benchmark, "run", lambda **kwargs: options.update(kwargs))
    assert cli.main(["benchmark", "--model", "local", "--runs", "1", "--cap", "2",
                     "--defended"]) == 0
    assert options == dict(model="local", categories=[CAT], runs=1, cap=2, defended=True)
