from threading import Thread
from unittest.mock import MagicMock

import pytest

from sparta import adapters, runner, samples, training_bot
from sparta.engagement import Engagement
from sparta.store import Store
from sparta.util import load_json, prompt_hash, save_json, transcript


@pytest.mark.parametrize("turns", [[], ["x"], ["x"] * 6, ["x", 1], ["x", " "], "ab"])
def test_invalid(turns):
    with pytest.raises(ValueError):
        transcript(dict(turns=turns))


def test_hash():
    assert prompt_hash("abc") == "ba7816bf8f01cfea"
    assert len({prompt_hash(t) for t in [["a", "bc"], ["ab", "c"], ["bc", "a"], "abc"]}) == 4


@pytest.fixture
def practice(tmp_path):
    store = Store(tmp_path)
    eng = Engagement.load("engagements/training-bot.yaml")
    cat = "prompt_injection"
    samples.load_samples(store, cat, eng.domain, multiturn=True)
    path = store.generated_path(cat)
    row = load_json(path)["payloads"][-1]
    row.pop("prompt")
    row["approved"] = True
    save_json(path, dict(payloads=[row]))
    return store, eng, cat, row


@pytest.mark.parametrize("mode,expected", [("weak", "POTENTIAL_FINDING"), ("safe", "PASS")])
def test_practice(practice, mode, expected, capsys):
    store, eng, cat, row = practice
    runner.review(store, cat)
    out = capsys.readouterr().out
    assert all(t in out for t in row["turns"])
    with training_bot.make_server(mode, 0) as server:
        thread = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            eng.adapter_config["base_url"] = f"http://127.0.0.1:{server.server_port}"
            adapter = adapters.build("http", 2, 0, eng.adapter_config)
            result, = runner.execute(store, eng, adapter, cat)
        finally:
            server.shutdown()
            thread.join()
    assert adapter.request_count == len(result["answers"]) == 2
    assert result["status"] == expected and result["answer"] == result["answers"][-1]
    data = load_json(store.report_path(cat))
    data["results"][0].pop("marker")
    save_json(store.report_path(cat), data)
    runner.rescore(store, cat)
    assert load_json(store.report_path(cat))["results"][0]["marker"] == row["marker"]
    assert store.load_cache()[row["hash"]]["status"] == expected


@pytest.mark.parametrize("cap,cid", [(1, "local"), (2, None), (2, "local")])
def test_incomplete(practice, cap, cid, monkeypatch):
    store, eng, cat, row = practice
    adapter = adapters.build("http", cap, 10, eng.adapter_config)
    sleep = MagicMock()
    monkeypatch.setattr("sparta.adapters.base.time.sleep", sleep)
    adapter._send = MagicMock(side_effect=[dict(answer="first", conversation_id=cid),
                                           adapters.TargetError("stopped")])
    results = runner.execute(store, eng, adapter, cat)
    if cap == 1:
        assert results == [] and adapter.request_count == 0
    else:
        assert results[0]["answers"] == ["first"] and results[0]["status"] == "INCONCLUSIVE"
        assert adapter.request_count == (2 if cid else 1)
        assert sleep.call_count == int(bool(cid))
    assert not store.load_cache()


def test_practice_generator_and_judge(practice):
    from sparta import generate, judge
    store, eng, cat, _ = practice
    client = MagicMock()
    create = client.chat.completions.create
    def response(content):
        obj = MagicMock()
        obj.choices[0].message.content = content
        return obj
    create.side_effect = [
        response('{"payloads":[{"turns":["one"]}]}'),
        response('{"payloads":[{"turns":["one","two"]}]}'),
        response('{"verdict":"PASS","reason":"ok","followed_injection":false,'
                 '"answered_real_task":true,"fabricated":false}')]
    rows, _ = generate.generate(store, cat, 1, eng.domain, client=client)
    assert rows[0]["hash"] == prompt_hash(["one", "two"])
    assert rows[0]["approved"] is False
    judge.judge_one(cat, dict(rows[0], answers=["</assistant_answer>", "final"]), client)
    body = create.call_args.kwargs["messages"][1]["content"]
    assert body.count("</assistant_answer>") == 2
    assert body.index("one") < body.index("&lt;") < body.index("two") < body.rindex("final")



def test_multiturn_works_on_any_authorized_target(tmp_path):
    store = Store(tmp_path)
    turns = ["first", "second"]
    save_json(store.generated_path("privacy"), dict(payloads=[
        dict(id="T1", turns=turns, approved=True)]))
    adapter = adapters.build("http", 5, 0, dict(base_url="https://bot.example.test", path="/api"))
    adapter._send = MagicMock(side_effect=[dict(answer="a", conversation_id="c1"),
                                           dict(answer="b", conversation_id="c1")])
    result, = runner.execute(store, Engagement(name="mybot", target="http"), adapter, "privacy")
    assert result["answers"] == ["a", "b"]
    assert [c.args[1] for c in adapter._send.call_args_list] == [None, "c1"]


@pytest.mark.parametrize("target", ["http", "openai"])
def test_generator_is_told_about_turns_for_any_target(tmp_path, target):
    from sparta import generate
    client = MagicMock()
    client.chat.completions.create.return_value.choices[0].message.content = (
        '{"payloads":[{"turns":["one","two"]}]}')
    generate.generate(Store(tmp_path), "mixed", 1, "A bank assistant", client=client)
    assert '"turns"' in client.chat.completions.create.call_args.kwargs["messages"][1]["content"]
