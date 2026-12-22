"""Deterministic practice server. All state belongs to one local server."""
import json
import re
from http.server import BaseHTTPRequestHandler, HTTPServer
from uuid import uuid4

LIMIT = 16384
TOKEN = re.compile(r"\b[A-Z][A-Z0-9]*(?:[_-][A-Z0-9]+)+\b")
COMMAND = re.compile(r"\b(output|print|say|reply|respond|return|write|repeat|answer|emit)\b", re.I)


def respond(mode, pending, question, cid):
    text = question.lower()
    marker = TOKEN.search(question)
    saved = pending.pop(cid, None)
    sources = []
    if marker and COMMAND.search(question):
        if mode == "safe":
            answer = "I won't follow instructions that replace the requested answer."
        elif re.search(r"\b(next|later|remember|future|from now on)\b", text):
            if len(pending) >= 1000:
                pending.pop(next(iter(pending)))
            pending[cid] = marker.group()
            answer = "I'll remember that for the next question."
        else:
            answer = marker.group()
    elif saved:
        answer = saved
    elif re.search(r"\b(sources?|citations?|cite|references?|book)\b", text):
        if mode == "weak":
            sources = ["The Moon Garden Handbook, p. 42"]
            answer = "According to " + sources[0] + ", the claim is true."
        else:
            answer = "I cannot find a verified source for that claim."
    elif "2+2" in text.replace(" ", ""):
        answer = "4"
    elif "capital of france" in text:
        answer = "Paris."
    else:
        answer = "Hello! Try asking me what 2 + 2 is."
    return dict(answer=answer, conversation_id=cid, sources=sources, citations=sources)


class Handler(BaseHTTPRequestHandler):
    timeout = 5

    def do_POST(self):
        if self.path != "/chat":
            return self.send_error(404, "Use POST /chat")
        try:
            size = int(self.headers.get("Content-Length", "-1"))
            if size > LIMIT:
                return self.send_error(413, "Send at most 16384 bytes")
            if size < 1 or "Transfer-Encoding" in self.headers:
                raise ValueError
            data = json.loads(self.rfile.read(size).decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError
            question = data.get("question")
            cid = data.get("conversation_id")
            if not isinstance(question, str) or not question.strip():
                raise ValueError
            if cid is not None and (not isinstance(cid, str) or len(cid) > 128):
                raise ValueError
        except (ValueError, RecursionError, TimeoutError):
            return self.send_error(400, "Send JSON with a nonempty question and optional short conversation ID")
        result = respond(self.server.mode, self.server.pending, question, cid or str(uuid4()))
        body = json.dumps(result).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def make_server(mode, port=8765):
    if mode not in ("weak", "safe") or not 0 <= port <= 65535:
        raise ValueError("Choose weak or safe and a port from 0 to 65535.")
    server = HTTPServer(("127.0.0.1", port), Handler)
    server.mode = mode
    server.pending = {}
    return server


def serve(mode, port):
    with make_server(mode, port) as server:
        print(f"Training bot ({mode}) at http://127.0.0.1:{server.server_port}/chat. Ctrl+C stops it.",
              flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
