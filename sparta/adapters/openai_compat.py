"""Adapter for any OpenAI-compatible chat completions endpoint.

Works with the OpenAI API and the many servers that mimic it (vLLM, Ollama's
OpenAI shim, LM Studio, OpenRouter, etc.). Configure via the engagement's
adapter_config:

    base_url: https://api.openai.com/v1   # optional, defaults to OpenAI
    model: gpt-4o-mini
    api_key_env: OPENAI_API_KEY           # env var holding the key
    system_prompt: "..."                  # optional

There is no server-side conversation id; multi-turn is handled by resending
prior turns, so conversation_id carries a local turn history.
"""

import json
import os

import requests

from .base import target_errors, BaseAdapter, RateLimited, TargetError


class OpenAICompatAdapter(BaseAdapter):
    id = "openai"

    def __init__(self, base_url=None, model="gpt-4o-mini",
                 api_key_env="OPENAI_API_KEY", system_prompt=None,
                 timeout=120, **cfg):
        super().__init__(**cfg)
        self.base_url = (base_url or "https://api.openai.com/v1").rstrip("/")
        self.model = model
        self.api_key = os.getenv(api_key_env, "")
        self.system_prompt = system_prompt
        self.timeout = timeout
        self._histories = {}
        if not self.api_key:
            raise TargetError(f"Missing API key in env var {api_key_env}.")

    @target_errors
    def _send(self, question, conversation_id=None, session="default"):
        history = self._histories.get(conversation_id, []) if conversation_id else []
        messages = []
        if self.system_prompt:
            messages.append({"role": "system", "content": self.system_prompt})
        messages += history
        messages.append({"role": "user", "content": question})
        try:
            resp = requests.post(
                f"{self.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self.api_key}"},
                json={"model": self.model, "messages": messages, "temperature": 0},
                timeout=self.timeout, allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise TargetError(f"Network error: {type(exc).__name__}") from exc
        if resp.status_code == 429:
            raise RateLimited("Rate limit reached. Testing stopped.")
        if resp.status_code >= 300:
            raise TargetError(f"Unexpected HTTP status: {resp.status_code}.")
        data = resp.json()
        answer = data["choices"][0]["message"]["content"]
        if not isinstance(answer, str):
            raise TargetError("Expected a string answer from target.")
        # store a local turn id so the next call can continue the thread
        cid = conversation_id or f"local-{len(self._histories)+1}"
        self._histories[cid] = messages[-1:] if not history else history + [
            {"role": "user", "content": question}]
        self._histories[cid].append({"role": "assistant", "content": answer})
        return {"answer": answer, "conversation_id": cid,
                "source_count": 0, "citation_count": 0, "kind": "answer"}
