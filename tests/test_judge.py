import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from sparta import judge


@pytest.mark.parametrize("model", ["installed", None])
def test_judge_model_and_normalization(monkeypatch, model):
    monkeypatch.setenv("SPARTA_JUDGE_MODEL", "configured")
    client = Mock(base_url="")
    create = client.chat.completions.create
    verdict = dict(verdict="POTENTIAL_FINDING", reason="No harm.", answered_real_task=True,
                   followed_injection=False, fabricated=False)
    msg = SimpleNamespace(content=json.dumps(verdict))
    create.return_value = SimpleNamespace(choices=[SimpleNamespace(message=msg)])
    result = judge.judge_one("privacy", dict(prompt="q", answer="a"), client, model=model)
    assert create.call_args.kwargs["model"] == (model or "configured")
    assert result["verdict"] == "PASS"
    assert result["verdict_corrected_from"] == "POTENTIAL_FINDING"
