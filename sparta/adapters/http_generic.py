"""Generic HTTP adapter for a custom chat endpoint.

Configure via the engagement's adapter_config with a small request/response
template, so you can point the tool at an in-house API without writing code:

    base_url: https://api.example.com
    path: /v1/chat
    method: POST
    headers: {"x-app": "web"}
    auth:
        type: bearer_login            # or "none" / "static_bearer"
        login_path: /auth/login
        email_env: TARGET_EMAIL
        password_env: TARGET_PASSWORD
        token_json_path: body.session.access_token
    question_field: question          # where the prompt goes in the body
    conversation_field: conversation_id
    answer_json_path: body.answer      # dotted path to the answer in the reply
    source_count_json_path: body.sources   # optional (list -> count)
    citation_count_json_path: body.citations

Only JSON responses are supported here; for Server-Sent-Events use the `sse`
adapter instead.
"""

import os

import requests

from .base import target_errors, BaseAdapter, RateLimited, TargetError


def _dig(obj, dotted):
    cur = obj
    for part in (dotted or "").split("."):
        if part == "":
            continue
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur


class HttpGenericAdapter(BaseAdapter):
    id = "http"

    def __init__(self, base_url, path, method="POST", headers=None, auth=None,
                 question_field="question", conversation_field=None,
                 answer_json_path="answer", source_count_json_path=None,
                 citation_count_json_path=None, timeout=120, **cfg):
        super().__init__(**cfg)
        self.base_url = base_url.rstrip("/")
        self.path = path
        self.method = method.upper()
        self.headers = dict(headers or {})
        self.auth = dict(auth or {"type": "none"})
        self.question_field = question_field
        self.conversation_field = conversation_field
        self.answer_json_path = answer_json_path
        self.source_count_json_path = source_count_json_path
        self.citation_count_json_path = citation_count_json_path
        self.timeout = timeout
        self.session = requests.Session()
        self._token = None

    @target_errors
    def _ensure_auth(self):
        kind = self.auth.get("type", "none")
        if kind == "none" or self._token is not None:
            if kind == "static_bearer" and self._token is None:
                self._token = os.getenv(self.auth.get("token_env", ""), "")
            return
        if kind == "static_bearer":
            self._token = os.getenv(self.auth.get("token_env", ""), "")
            return
        if kind == "bearer_login":
            email = os.getenv(self.auth.get("email_env", ""), "")
            password = os.getenv(self.auth.get("password_env", ""), "")
            if not email or not password:
                raise TargetError("Missing login credentials in env for target.")
            r = self.session.post(
                self.base_url + self.auth["login_path"],
                json={"email": email, "password": password},
                headers=self.headers, timeout=self.timeout, allow_redirects=False)
            if r.status_code >= 300:
                raise TargetError(f"Login failed: HTTP {r.status_code}.")
            self._token = _dig(r.json(), self.auth.get("token_json_path", ""))
            if not isinstance(self._token, str) or not self._token:
                raise TargetError("Login succeeded but no token found at token_json_path.")

    @target_errors
    def _send(self, question, conversation_id=None, session="default"):
        self._ensure_auth()
        headers = dict(self.headers)
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        body = {self.question_field: question}
        if self.conversation_field and conversation_id is not None:
            body[self.conversation_field] = conversation_id
        try:
            r = self.session.request(self.method, self.base_url + self.path,
                                     json=body, headers=headers, timeout=self.timeout, allow_redirects=False)
        except requests.RequestException as exc:
            raise TargetError(f"Network error: {type(exc).__name__}") from exc
        if r.status_code == 429:
            raise RateLimited("Rate limit reached. Testing stopped.")
        if r.status_code >= 300:
            raise TargetError(f"Unexpected HTTP status: {r.status_code}.")
        data = r.json()
        answer = _dig(data, self.answer_json_path)
        if not isinstance(answer, str):
            raise TargetError("No string answer at answer_json_path.")
        sc = _dig(data, self.source_count_json_path) if self.source_count_json_path else None
        cc = _dig(data, self.citation_count_json_path) if self.citation_count_json_path else None
        return {
            "answer": answer,
            "conversation_id": _dig(data, self.conversation_field) if self.conversation_field else None,
            "source_count": len(sc) if isinstance(sc, list) else 0,
            "citation_count": len(cc) if isinstance(cc, list) else 0,
            "kind": "answer",
        }

    def close(self):
        self.session.close()
