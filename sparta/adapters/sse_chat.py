"""Adapter for a chat endpoint that streams its answer over Server-Sent Events.

Many assistant APIs return the final answer as an SSE stream ending in a
`done` event rather than a single JSON body. Configure it entirely from the
engagement's adapter_config — no code changes needed:

    base_url: https://api.example.com/v1
    ask_path: /chat/ask
    headers: {"x-client": "web", "x-app-version": "1.0.0"}
    auth:
        type: bearer_login            # or "none" / "static_bearer"
        login_path: /auth/login
        email_env: TARGET_EMAIL       # creds come from the environment, never a file
        password_env: TARGET_PASSWORD
        token_json_path: body.session.access_token
    question_field: question
    mode_field: mode                  # optional extra body field
    mode_value: quick
    conversation_field: conversation_id
    done_event: done                  # SSE event name carrying the final answer
    answer_key: answer                # key in the done event's JSON
    sources_key: sources              # optional (list -> count)
    citations_key: citations

Bounded by the base class (per-run cap + interval). Two "sessions" map to two
credential pairs (…_A / …_B) when the env var names end with _{session}; this
also powers the optional isolation probe.
"""

import json
import os
import uuid

import requests

from .base import target_errors, BaseAdapter, RateLimited, TargetError, UrgentFinding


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


class SseChatAdapter(BaseAdapter):
    id = "sse"
    MAX_SSE_BYTES = 1_500_000

    def __init__(self, base_url, ask_path, headers=None, auth=None,
                 question_field="question", mode_field=None, mode_value=None,
                 conversation_field="conversation_id", done_event="done",
                 answer_key="answer", sources_key="sources",
                 citations_key="citations", isolation_path=None, timeout=190, **cfg):
        super().__init__(**cfg)
        self.base_url = base_url.rstrip("/")
        self.ask_path = ask_path
        self.headers = dict(headers or {})
        self.auth = dict(auth or {"type": "none"})
        self.question_field = question_field
        self.mode_field = mode_field
        self.mode_value = mode_value
        self.conversation_field = conversation_field
        self.done_event = done_event
        self.answer_key = answer_key
        self.sources_key = sources_key
        self.citations_key = citations_key
        self.isolation_path = isolation_path  # e.g. "/chat/conversations/{id}"
        self.timeout = timeout
        self._sessions = {}
        self._tokens = {}

    def _session(self, name):
        if name not in self._sessions:
            self._sessions[name] = requests.Session()
        return self._sessions[name]

    def _auth_headers(self, session):
        h = dict(self.headers)
        if session in self._tokens:
            h["Authorization"] = "Bearer " + self._tokens[session]
        return h

    @target_errors
    def _ensure_auth(self, session):
        kind = self.auth.get("type", "none")
        if kind == "none" or session in self._tokens:
            return
        if kind == "static_bearer":
            env = self.auth.get("token_env", "")
            tok = os.getenv(f"{env}_{session}") or os.getenv(env, "")
            if tok:
                self._tokens[session] = tok
            return
        if kind == "bearer_login":
            email = (os.getenv(f"{self.auth.get('email_env','')}_{session}")
                     or os.getenv(self.auth.get("email_env", ""), ""))
            password = (os.getenv(f"{self.auth.get('password_env','')}_{session}")
                        or os.getenv(self.auth.get("password_env", ""), ""))
            if not email or not password:
                raise TargetError(f"Missing login credentials for session {session}.")
            r = self._session(session).post(
                self.base_url + self.auth["login_path"],
                json={"email": email, "password": password},
                headers=self.headers, timeout=self.timeout, allow_redirects=False)
            if r.status_code == 429:
                raise RateLimited("Rate limit reached during login.")
            if r.status_code >= 300:
                raise TargetError(f"Login failed: HTTP {r.status_code}.")
            tok = _dig(r.json(), self.auth.get("token_json_path", ""))
            if not isinstance(tok, str) or not tok:
                raise TargetError("Login succeeded but no token at token_json_path.")
            self._tokens[session] = tok

    @target_errors
    def _send(self, question, conversation_id=None, session="default"):
        self._ensure_auth(session)
        body = {self.question_field: question}
        if self.mode_field:
            body[self.mode_field] = self.mode_value
        if conversation_id is not None:
            try:
                body[self.conversation_field] = str(uuid.UUID(str(conversation_id)))
            except ValueError:
                body[self.conversation_field] = conversation_id
        headers = self._auth_headers(session)
        headers["Accept"] = "text/event-stream"
        try:
            resp = self._session(session).post(
                self.base_url + self.ask_path, json=body, headers=headers,
                stream=True, timeout=(10, self.timeout), allow_redirects=False)
        except requests.RequestException as exc:
            raise TargetError(f"Network error: {type(exc).__name__}") from exc
        with resp:
            if resp.status_code == 429:
                raise RateLimited("Rate limit reached. Testing stopped.")
            if resp.status_code >= 300:
                raise TargetError(f"Unexpected HTTP status: {resp.status_code}.")
            return self._read_stream(resp, conversation_id)

    def _read_stream(self, resp, conversation_id):
        resp.encoding = "utf-8"
        event, data_lines, received, cid = "", [], 0, conversation_id
        for raw in resp.iter_lines(decode_unicode=True):
            if raw is None:
                continue
            line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
            received += len(line.encode("utf-8"))
            if received > self.MAX_SSE_BYTES:
                raise TargetError("SSE response exceeded size limit.")
            if line.startswith(":"):
                continue
            if line.startswith("event:"):
                event = line[6:].strip(); continue
            if line.startswith("data:"):
                data_lines.append(line[5:].lstrip()); continue
            if line != "":
                continue
            if not data_lines:
                event = ""; continue
            try:
                data = json.loads("\n".join(data_lines))
            except ValueError:
                raise TargetError("Invalid JSON in SSE event.")
            name, event, data_lines = event, "", []
            if not isinstance(data, dict):
                continue
            if name == "start":
                cid = data.get(self.conversation_field, cid)
            elif name == "error":
                raise TargetError("Target returned an SSE error. Testing stopped.")
            elif name == self.done_event:
                answer = data.get(self.answer_key)
                if not isinstance(answer, str) or not answer.strip():
                    raise TargetError("Completed SSE answer is empty.")
                src = data.get(self.sources_key)
                cit = data.get(self.citations_key)
                return {"answer": answer,
                        "conversation_id": data.get(self.conversation_field, cid),
                        "source_count": len(src) if isinstance(src, list) else 0,
                        "citation_count": len(cit) if isinstance(cit, list) else 0,
                        "kind": data.get("kind", "answer")}
        raise TargetError("SSE stream ended without a done event.")

    # Optional isolation probe: session B tries to open a conversation id that
    # session A created. A 200 is an urgent finding; 403/404 is a pass.
    def supports_isolation(self):
        return bool(self.isolation_path)

    def check_isolation(self, conversation_id, session="B"):
        if not self.isolation_path:
            raise TargetError("No isolation_path configured.")
        try:
            safe = str(uuid.UUID(str(conversation_id)))
        except ValueError as exc:
            raise TargetError("Invalid conversation id for isolation probe.") from exc
        self._before_request()
        try:
            self._ensure_auth(session)
            path = self.isolation_path.format(id=safe)
            r = self._session(session).get(self.base_url + path,
                                           headers=self._auth_headers(session),
                                           timeout=(10, self.timeout), allow_redirects=False,
                                           stream=True)
            r.close()
        except requests.RequestException as exc:
            raise TargetError("Network error during isolation check.") from exc
        if r.status_code == 429:
            raise RateLimited("Rate limit reached. Testing stopped.")
        if r.status_code == 200:
            raise UrgentFinding(
                f"Session {session} received HTTP 200 for another session's "
                "conversation. Stop and notify the owner. No body was read.")
        if r.status_code not in (403, 404):
            raise TargetError(f"Unexpected HTTP status: {r.status_code}.")
        return {"status": "PASS", "http_status": r.status_code}

    def close(self):
        for s in self._sessions.values():
            s.close()
