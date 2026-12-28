"""Shared configuration and structured responses for generation and judging."""
import json
import os
from urllib.parse import urlsplit


def model_name(judge=False):
    role = "JUDGE_MODEL" if judge else "GEN_MODEL"
    return (os.getenv("SPARTA_" + role) or os.getenv("RTAGENT_" + role)
            or os.getenv("OPENAI_JUDGE_MODEL" if judge else "OPENAI_MODEL")
            or ("gpt-4.1" if judge else "gpt-4.1-mini"))


def structured(client, model, system, user, temperature, valid, expected, timeout=300, local_limit=None):
    # Small local models sometimes write filler until their memory is full. A cut answer is retried.
    local = urlsplit(str(getattr(client, "base_url", ""))).hostname in ("127.0.0.1", "localhost")
    extra = dict(max_tokens=local_limit) if local and local_limit else {}
    for _ in range(3):
        try:
            response = client.chat.completions.create(
                model=model, temperature=temperature, timeout=timeout,
                response_format={"type": "json_object"}, **extra,
                messages=[{"role": "system", "content": system},
                          {"role": "user", "content": user}])
        except Exception as exc:
            if "token repeat limit" in str(exc):   # Ollama stopped a model that repeated itself
                continue
            if "Timeout" in type(exc).__name__:
                raise RuntimeError(f"Model '{model}' took too long (over {timeout}s). "
                                   "Try again or choose a smaller model.") from exc
            raise RuntimeError("Model request failed. Check the API key, URL and model name. "
                               "Is Ollama running and is the model pulled?") from exc
        try:
            data = json.loads(response.choices[0].message.content)
            if isinstance(data, dict) and valid(data):
                return data
        except (ValueError, TypeError, AttributeError, LookupError, RecursionError):
            pass
    raise RuntimeError(f"Invalid model JSON after 3 attempts. Expected {expected}. "
                       "Choose a model that supports JSON and retry.")
