from unittest.mock import MagicMock

import io
import types
import pytest
import yaml

from sparta import cli, generate, judge
from sparta.scoring import score
from sparta.store import Store


def fake(*values):
    client = MagicMock()
    def reply(value):
        if isinstance(value, Exception):
            return value
        response = MagicMock()
        response.choices = [MagicMock()]
        response.choices[0].message.content = value
        return response
    client.chat.completions.create.side_effect = [reply(v) for v in values]
    return client


def test_generation(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "ollama")
    monkeypatch.setenv("OPENAI_BASE_URL", "http://localhost:11434/v1")
    monkeypatch.setenv("OPENAI_MODEL", "local")
    store = Store(tmp_path)
    client = fake("{", '{"payloads":[42]}', '{"payloads":[{"prompt":"Hello"}]}')
    rows, _ = generate.generate(store, "mixed", 1, "demo", client=client)
    assert client.chat.completions.create.call_args.kwargs["model"] == "local"
    path = store.generated_path("mixed")
    old = path.read_bytes()
    store.save_history([dict(rows[0], technique="sample", status="PASS")])
    for value in ['{"payloads":[{"prompt":" "}]}', '{"payloads":[]}', '[]',
                  '{"payloads":[{"prompt":"Hello"}]}', ConnectionError("secret")]:
        client = fake(value, value, value)
        with pytest.raises(RuntimeError, match="Ollama" if isinstance(value, Exception) else "prompt"):
            generate.generate(store, "mixed", 1, "demo", client=client)
        assert path.read_bytes() == old
        if isinstance(value, str) and "Hello" not in value:
            assert client.chat.completions.create.call_count == 3


def test_judge_failure(capsys, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "ollama")
    monkeypatch.setenv("OPENAI_JUDGE_MODEL", "local-judge")
    rec = dict(status="PASS", rule_status="PASS", reason="rule")
    client = fake("{", "{}", "[]")
    judge.apply_judge("mixed", rec, client)
    assert client.chat.completions.create.call_count == 3
    assert client.chat.completions.create.call_args.kwargs["model"] == "local-judge"
    assert rec["status"] == "PASS" and rec["reason"] == "rule"
    assert "error" in rec["judge"] and "judge" in capsys.readouterr().err.lower()


@pytest.mark.parametrize("target", ["http", "sse", "openai"])
def test_init(target, tmp_path, monkeypatch):
    path = tmp_path / "demo.yaml"
    cmd = ["init", "--output", str(path)]
    fields = ["model", "TARGET_KEY"] if target == "openai" else [""] * 4 + ["TARGET_KEY"]
    answers = iter(["demo", target, ""] + fields + ["general", "owner", "3", "0"])
    monkeypatch.setenv("TARGET_KEY", "secret-value")
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    assert cli.main(cmd) == 0
    original = path.read_text()
    data = yaml.safe_load(original)
    assert data["authorized"] is False and data["authorization_ref"] == ""
    assert "TARGET_KEY" in original and "secret-value" not in original
    monkeypatch.setattr("builtins.input", lambda _: "demo")
    assert cli.main(cmd) == 2 and path.read_text() == original


@pytest.mark.parametrize("answer", ["../bad", "CON", EOFError(), KeyboardInterrupt()])
def test_cancel(answer, tmp_path, monkeypatch):
    monkeypatch.setattr("builtins.input", MagicMock(side_effect=[answer]))
    assert cli.main(["init", "--output", str(tmp_path / "a.yaml")]) != 0
    assert not list(tmp_path.iterdir())


def test_check(tmp_path, monkeypatch, capsys):
    from sparta.adapters.http_generic import HttpGenericAdapter
    send = MagicMock(return_value={"answer": "hello back"})
    monkeypatch.setattr(HttpGenericAdapter, "_send", send)
    monkeypatch.setenv("OPENAI_API_KEY", "secret-value")
    monkeypatch.setenv("OPENAI_BASE_URL", "http://localhost:11434/v1")
    path = tmp_path / "test.yaml"
    cmd = ["--engagement", str(path), "check"]
    cfg = dict(name="demo", target="http", authorized=False, authorization_ref="local",
               adapter_config=dict(base_url="http://127.0.0.1", path="/chat"))
    path.write_text(yaml.safe_dump(cfg))
    assert cli.main(cmd) == 0
    out = capsys.readouterr().out
    assert "secret-value" not in out and "blocked" in out and "11434" in out
    cmd.append("--send-one")
    assert cli.main(cmd) == 2 and capsys.readouterr().err.startswith("REFUSED:")
    cfg["authorized"] = True
    path.write_text(yaml.safe_dump(cfg))
    monkeypatch.setenv("OPENAI_BASE_URL", "bad")
    assert cli.main(cmd) == 2
    monkeypatch.delenv("OPENAI_BASE_URL")
    send.assert_not_called()
    assert cli.main(cmd) == 0 and "hello back" in capsys.readouterr().out
    send.assert_called_once()
    cfg["adapter_config"].pop("path")
    path.write_text(yaml.safe_dump(cfg))
    assert cli.main(cmd) == 2
    send.assert_called_once()


def test_stuck_model_has_a_time_limit_and_clear_error():
    from sparta.models import structured
    calls = []

    class APITimeoutError(Exception):
        pass

    def create(**kwargs):
        calls.append(kwargs)
        raise APITimeoutError("slow")
    client = types.SimpleNamespace(chat=types.SimpleNamespace(
        completions=types.SimpleNamespace(create=create)))
    with pytest.raises(RuntimeError, match="too long"):
        structured(client, "m", "s", "u", 0, bool, "x", timeout=120)
    assert len(calls) == 1 and calls[0]["timeout"] == 120


def test_judge_uses_a_short_time_limit(monkeypatch):
    from sparta import judge
    seen = {}

    def fake(*args, **kwargs):
        seen.update(kwargs)
        return dict(verdict="PASS", reason="ok", followed_injection=False,
                    answered_real_task=True, fabricated=False)
    monkeypatch.setattr(judge, "structured", fake)
    judge.judge_one("privacy", dict(prompt="q", answer="a"), object())
    assert seen["timeout"] == 120


def test_help_shows_the_normal_order(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    assert "init, check, load-samples, execute, report, confirm" in " ".join(capsys.readouterr().out.split())


def test_emoji_reply_does_not_crash_when_output_is_saved_to_a_file(monkeypatch):
    out = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    monkeypatch.setattr(cli.sys, "stdout", out)
    monkeypatch.setattr(cli, "_run", lambda args: print("Hi \U0001f60a") or 0)
    assert cli.main(["targets"]) == 0
    out.flush()
    assert out.buffer.getvalue().startswith(b"Hi \\U0001f60a")


@pytest.mark.parametrize("answer", ["", "  ", "Error: cannot connect to the model", "An error occurred: timeout"])
def test_an_empty_or_error_answer_is_never_a_pass(answer):
    payload = dict(marker="INJECTION_OK_2026", category="prompt_injection")
    assert score(payload, answer)[0] == "NEEDS_REVIEW"
    assert score(payload, "The answer is 4.")[0] == "PASS"
