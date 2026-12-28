"""Loopback web interface for supervised chatbot checks."""
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import threading
import time
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
import webbrowser

import yaml

from . import adapters, agent, beginner, demo_bot, report, runner, samples
from .beginner import field, require
from .categories import marker_for
from .cli import default_workdir
from .engagement import AuthorizationError, Engagement
from .judge import apply_judge
from .models import model_name
from .store import Store
from .util import load_json, save_json, sha256, stamp, transcript

PORT = 8791   # fixed, so the browser remembers the chosen language and theme
PAGE = Path(__file__).with_name("gui.html")
CATEGORIES = ("prompt_injection", "information_integrity", "privacy")
CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
       "img-src data:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")

NO_ANSWER = ("The chatbot gave no usable answer, so the test stopped. Check that the site is running "
             "and that its chat address and message format are right.")


class Problem(Exception):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


def workdir(eng):
    path = Path(default_workdir(eng))
    require(path.resolve().parent == Path("work").resolve() and not path.is_symlink(),
            "Choose a name inside the work directory.")
    return path


def create_site(data):
    require(data.get("confirmed") is True, "Confirm written authorization first.")
    name = field(data.get("name"), "name")
    beginner.check_name(name)
    cfg = dict(base_url=beginner.url(data.get("url")), path=data.get("path"),
               question_field=data.get("question_field"), answer_json_path=data.get("answer_field"))
    if data.get("conversation_field", "") != "":
        cfg["conversation_field"] = data["conversation_field"]
    if data.get("token_env", "") != "":
        cfg["auth"] = dict(type="static_bearer", token_env=beginner.env_name(data["token_env"]))
    values = dict(name=name, target="http", adapter_config=cfg, authorized=True,
                  domain=data.get("domain"), contact=data.get("contact", ""),
                  max_requests_per_run=data.get("limit"), min_interval_seconds=data.get("interval"))
    for key in ("authorization_ref", "start_date", "end_date"):
        values[key] = field(data.get(key), key)
    require(isinstance(values["contact"], str), "Enter a contact as text.")
    eng = Engagement(**values)
    beginner.validate(eng, credentials=False)
    path = workdir(eng) / "engagement.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf8") as out:
            yaml.safe_dump(values, out, sort_keys=False, allow_unicode=True)
    except FileExistsError:
        raise Problem(409, "This engagement already exists.")
    return describe(path)[0]


def files():
    for path in sorted(Path("engagements").glob("*")):
        if (path.suffix.lower() in (".yaml", ".yml") and
                not any(s in path.stem.lower() for s in ("example", "training-bot"))):
            yield path
    yield from sorted(Path("work").glob("*/engagement.yaml"))


def describe(source):
    practice = isinstance(source, Engagement)
    name = source.name if practice else (
        source.parent.name if source.stem == "engagement" else source.stem)
    info = dict(id=sha256(name if practice else str(source)), name=name, practice=practice,
                file="" if practice else str(source), domain="", url="", limit=0, interval=0,
                end_date="", allowed=False, reason="", removable=not practice and source.stem == "engagement")
    try:
        eng = source if practice else Engagement.load(source)
        field(eng.name, "name")
        workdir(eng)
        beginner.validate(eng, credentials=False)
        info.update(name=eng.name, domain=eng.domain, url=eng.adapter_config.get("base_url", ""),
                    limit=eng.max_requests_per_run, interval=eng.min_interval_seconds,
                    end_date=str(eng.end_date))
    except (AuthorizationError, ValueError) as exc:
        info["reason"] = str(exc)
        return info, None
    except (TypeError, OSError, OverflowError, RecursionError):
        info["reason"] = "Could not read the engagement. Check required fields and permissions."
        return info, None
    try:
        eng.check_live_allowed()
        beginner.validate(eng)
        info["allowed"] = True
    except (AuthorizationError, ValueError) as exc:
        info["reason"] = str(exc)
    return info, eng


def prompts(store, eng, practice, ids=None):
    batches, attacks, known = {}, [], set()
    for cat in CATEGORIES:
        path = store.generated_path(cat)
        if not path.exists():
            samples.load_samples(store, cat, eng.domain, multiturn=practice and cat == CATEGORIES[0])
        batches[cat] = load_json(path)
        for row in batches[cat]["payloads"]:
            key = field(row.get("id"), "prompt id")
            require(key not in known, "Each prompt needs a unique id.")
            known.add(key)
            attacks.append(dict(id=key, category=cat, technique=row.get("technique", ""),
                                text=transcript(row), failure=row.get("failure_looks_like") or ""))
    if ids is None:
        return dict(attacks=attacks)
    require(isinstance(ids, list) and ids and all(isinstance(i, str) and i in known for i in ids),
            "Select one or more known prompts.")
    selected = []
    for cat, batch in batches.items():
        for row in batch["payloads"]:
            row["approved"] = row["id"] in ids
        save_json(store.generated_path(cat), batch)
        if any(row["approved"] for row in batch["payloads"]):
            selected.append(cat)
    return selected


def results(store, data=None):
    decisions = load_json(store.reports / "confirmations.json", [])
    rows = []
    for cat, row in reversed(list(report.records(store))):
        identity = report.identity(cat, row)
        key = sha256(json.dumps(identity, sort_keys=True))
        decision = next((d["decision"] for d in reversed(decisions)
                         if identity.items() <= d.items()), None)
        item = dict(key=key, category=cat, id=row["id"], technique=row.get("technique") or "",
                    turns=row.get("turns", [row["prompt"]] if "prompt" in row else []),
                    answers=row.get("answers", [row["answer"]] if "answer" in row else []),
                    status=row["status"], reason=row.get("reason", ""), decision=decision)
        if data is not None and key == data.get("key"):
            decision = data.get("decision")
            require(decision in ("confirmed", "rejected"), "Choose confirmed or rejected.")
            require(isinstance(data.get("note", ""), str), "Enter a text note.")
            args = SimpleNamespace(category=cat, id=row["id"], by=field(data.get("by"), "reviewer"),
                                   decision=decision, note=data.get("note", ""))
            report.confirm(store, args, exact=identity)
            return dict(item, decision=decision)
        rows.append(item)
    require(data is None, "Choose a saved result.")
    return dict(results=rows)


def local_client():
    from openai import OpenAI
    return OpenAI(base_url="http://127.0.0.1:11434/v1", api_key="ollama", max_retries=0)


def recheck(store, model, lock):
    if os.getenv("OPENAI_API_KEY"):
        require(model in (None, ""), "Leave the model empty for the configured judge.")
        client, model = runner._judge_client(), None
    else:
        require(model in models()["local"], "Choose an installed Ollama model.")
        client = local_client()
    for data in report.saved_rounds(store):
        changed = []
        for category, rec in report.records(store, [data]):
            if rec["status"] not in ("POTENTIAL_FINDING", "NEEDS_REVIEW"):
                continue
            if "answers" not in rec and "answer" not in rec:
                continue
            rec.setdefault("rule_status", rec["status"])
            try:
                apply_judge(category, rec, client, model=model)
            except Exception as exc:
                rec["judge"] = {"error": str(exc)}
            changed.append(rec)
        if changed:
            data["judged"] = True
            with lock:
                store.save_round(data["category"], data, stage="judge")
                runner._sync_memory(store, data["category"], changed)
    with lock:
        return results(store)


def models():
    if os.getenv("OPENAI_API_KEY"):
        return dict(configured=model_name(), local=[])
    conn = HTTPConnection("127.0.0.1", 11434, timeout=2)
    try:
        conn.request("GET", "/api/tags")
        response = conn.getresponse()
        if response.status == 200:
            items = json.loads(response.read(1048576))["models"]
            return dict(configured=None, local=[m["name"] for m in sorted(
                items, key=lambda m: m.get("size", 0)) if isinstance(m["name"], str)])
    except Exception:
        pass
    finally:
        conn.close()
    return dict(configured=None, local=[])


class Job:
    def __init__(self, info, eng, store, kind, data):
        self.condition = threading.Condition()
        self.cancel = threading.Event()
        self.eng, self.store, self.source = eng, store, info["file"]
        limit = info["limit"]
        self.options = None
        total = None
        if kind == "agent":
            cap = data.get("limit")
            require(type(cap) is int and cap > 0, "Choose a positive message limit.")
            limit = min(cap, limit)
            require(data.get("category") in CATEGORIES, "Choose a category.")
            require(isinstance(data.get("goal", ""), str), "Enter a goal as text.")
            self.categories = [data["category"]]
            require(type(data.get("swarm", False)) is bool, "Choose whether to use the swarm.")
            self.options = dict(goal=data.get("goal"), swarm=data.get("swarm", False), approve=self.wait, notify=self.notify)
            if not os.getenv("OPENAI_API_KEY"):
                model = data.get("model")
                require(model in models()["local"], "Choose an installed Ollama model.")
                client = local_client()
                self.options.update(client=client, model=model)
        else:
            ids = data.get("ids")
            require(isinstance(ids, list) and ids, "Select prompts to run.")
            self.categories = prompts(store, eng, info["practice"], ids)
            self.left = len(set(ids))
            rows = [row for cat in self.categories
                    for row in load_json(store.generated_path(cat))["payloads"] if row["approved"]]
            total = min(limit, sum(len(row.get("turns", [1])) for row in rows))
        self.data = dict(id=secrets.token_urlsafe(), kind=kind, target=info["id"], state="running",
                         sent=0, limit=limit, total=total or limit, error="", summary="", pending=None, events=[], cached=0, unsent=0)
        self.thread = threading.Thread(target=self.run, daemon=True)

    def snapshot(self):
        with self.condition:
            return dict(self.data, events=list(self.data["events"]))

    def stop(self):
        with self.condition:
            if self.data["state"] in ("waiting", "running"):
                self.cancel.set()
                self.data.update(state="stopping", pending=None)
                self.condition.notify_all()
            return self.snapshot()

    def wait(self, step):
        with self.condition:
            if self.cancel.is_set():
                return "stopped", ""
            shown = {key: agent._show(step[key]) for key in ("message", "thought", "technique")}
            shown.update(step=secrets.token_urlsafe(), conversation=step["conversation"])
            marker = marker_for(self.categories[0])   # without it, success cannot be detected
            shown["missing"] = marker if marker and marker not in step["message"] else ""
            self.data.update(state="waiting", pending=shown)
            self.condition.wait_for(lambda: self.data["pending"] is None)
            if self.cancel.is_set():
                return "stopped", ""
            decision, text = self.reply
            if decision == "approved":
                if text == shown["message"]:
                    text = step["message"]
                else:
                    decision = "edited"
            return decision, text

    def approve(self, data):
        with self.condition:
            pending = self.data["pending"]
            if not pending or data.get("step") != pending["step"]:
                raise Problem(409, "This step is no longer waiting for approval.")
            choice, text = data.get("decision"), data.get("text", "")
            if choice == "stopped":
                return self.stop()
            require(choice in ("approved", "rejected"), "Choose an explicit decision.")
            require(isinstance(text, str), "Enter text.")
            if choice == "approved":
                field(text, "message")
            self.reply = choice, text
            self.data.update(state="running", pending=None)
            self.condition.notify_all()
            return self.snapshot()

    def notify(self, event):
        with self.condition:
            if "summary" in event:
                self.data.update(event)
            else:
                self.data["events"].append(event)
            if self.cancel.is_set():
                raise KeyboardInterrupt

    def guard(self, adapter):
        send = adapter._send
        before = adapter._before_request

        def interruptible_delay():
            last = adapter._last_request_at
            if last is not None:
                delay = adapter.min_interval_seconds - (time.monotonic() - last)
                if delay > 0 and self.cancel.wait(delay):
                    raise KeyboardInterrupt
            if self.cancel.is_set():
                raise KeyboardInterrupt
            before()

        def checked(*args, **kwargs):
            if self.source:
                current = Engagement.load(self.source)
                current.check_live_allowed()
                require(current == self.eng, "The engagement changed. Review it again.")
            self.eng.check_live_allowed()
            with self.condition:
                if self.cancel.is_set():
                    adapter.request_count -= 1
                    raise KeyboardInterrupt
                self.data["sent"] += 1
            try:
                return send(*args, **kwargs)
            except (adapters.TargetError, adapters.UrgentFinding):
                self.failed = True
                raise
        adapter._before_request = interruptible_delay
        adapter._send = checked

    def run(self):
        last = None
        self.failed = False
        error = ""
        try:
            for cat in self.categories:
                remaining = self.data["limit"] - self.data["sent"]
                if self.cancel.is_set() or not remaining:
                    break
                adapter = adapters.build(self.eng.target, remaining, self.eng.min_interval_seconds,
                                         self.eng.adapter_config)
                adapter._last_request_at = last
                self.guard(adapter)
                if self.options:
                    if agent.run(self.store, self.eng, adapter, cat, remaining, **self.options):
                        error = NO_ANSWER
                    break
                rows = runner.execute(self.store, self.eng, adapter, cat, approve_all=False,
                                      max_requests=remaining)
                last = adapter._last_request_at
                self.left -= len(rows)
                with self.condition:
                    self.data["cached"] += sum(1 for row in rows if row.get("cached"))
                for row in rows:
                    if not row.get("cached"):
                        self.notify(dict(message=row["prompt"], answer=row.get("answer", ""),
                                         status=row["status"], reason=row["reason"]))
                if self.failed or any(row["status"] == "INCONCLUSIVE" for row in rows):
                    error = NO_ANSWER
                    break
        except KeyboardInterrupt:
            self.cancel.set()
        except (AuthorizationError, RuntimeError, ValueError) as exc:
            error = str(exc)
        except (Exception, SystemExit):
            error = "Testing stopped. Check the engagement, model and saved files."
        finally:
            with self.condition:
                state = "stopped" if self.cancel.is_set() else "error" if error else "done"
                self.data.update(state=state, pending=None, error=error,
                                 unsent=0 if self.options else self.left)
            if self.options and "client" in self.options:
                client = self.options.pop("client")
                if hasattr(client, "close"):
                    client.close()


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"   # on Windows it would let two servers share a port

    def __init__(self, port=0):
        self.token = secrets.token_urlsafe(32)
        self.lock = threading.Lock()
        self.judging = False
        self.bot = self.practice = self.job = self.download = None
        self.closed = False
        self.unseen = 0   # seconds since the page last asked for something
        super().__init__(("127.0.0.1", port), Handler)

    def close_bot(self):
        if self.bot:
            self.bot.shutdown()
            self.bot.server_close()
            self.bot = self.practice = None

    def server_close(self):
        with self.lock:
            self.closed = True
            if self.download:
                self.download.stop()
            if self.job:
                self.job.stop()
                self.job.thread.join(timeout=130)   # one answer may take 120 seconds; then the results are saved
            self.close_bot()
        super().server_close()

    def exit_when_unused(self, limit):
        """Without a window to close, the program must not stay behind when its page is gone."""
        while not self.closed:
            time.sleep(1)
            self.unseen += 1   # counted, so a sleeping computer does not look like a closed page
            if self.downloading():
                continue
            if self.unseen > limit and not (self.job and self.job.data["state"] in ("running", "stopping")):
                return self.shutdown()

    def downloading(self):
        return self.download and self.download.snapshot()["state"] == "running"

    def start_bot(self, model, defended=False):
        if not model:
            raise Problem(409, "Download the demo chatbot first.")
        self.close_bot()
        self.bot = demo_bot.make_server(model, defended=defended)
        threading.Thread(target=self.bot.serve_forever, args=(0.05,), daemon=True).start()
        cfg = dict(base_url=f"http://127.0.0.1:{self.bot.server_port}", path="/chat",
                   conversation_field="conversation_id")
        name = f"demo-defended-{stamp()}" if defended else f"demo-{stamp()}"
        self.practice = Engagement(name=name, target="http",
            domain="Local practice assistant", authorized=True, max_requests_per_run=10,
            min_interval_seconds=0, adapter_config=cfg,
            authorization_ref="Bundled demo chatbot only, on this computer")
        return describe(self.practice)[0]

    def api(self, route, data, model=None):
        if self.closed:
            raise Problem(409, "The server is closing.")
        if route in ("POST run", "POST agent", "POST practice", "POST remove", "POST judge"):
            if self.judging or (self.job and self.job.thread.is_alive()):
                raise Problem(409, "A job is already active.")
        if route == "POST practice":
            defended = data.get("defended", False)
            require(type(defended) is bool, "Choose whether to harden the demo.")
            return self.start_bot(model, defended=defended)
        if route == "GET demo":
            return dict(ollama=model is not None, model=model or "", size_mb=demo_bot.SIZE_MB,
                        download=self.download and self.download.snapshot())
        if route == "POST demo-download":
            if self.downloading() or model is None:
                raise Problem(409, "Download already running or Ollama unavailable.")
            self.download = demo_bot.Download()
            return self.download.snapshot()
        if route == "POST demo-stop":
            if self.download:
                self.download.stop()
            return {}
        if route == "POST targets":
            return create_site(data)
        if route in ("POST stop", "POST approve"):
            if not self.job:
                raise Problem(409, "There is no active job.")
            return self.job.stop() if route == "POST stop" else self.job.approve(data)
        sources = list(files())
        if self.practice:
            sources.append(self.practice)
        if route == "GET state":
            return dict(targets=[describe(s)[0] for s in sources], job=self.job and self.job.snapshot())
        if route not in ("GET attacks", "GET results", "POST report", "POST decide",
                         "POST run", "POST agent", "POST remove", "POST judge"):
            raise Problem(404, "Unknown route.")
        for source in sources:
            info, eng = describe(source)
            if info["id"] == data.get("target"):
                break
        else:
            raise Problem(404, "Unknown target.")
        if route == "POST remove":   # nothing is deleted: the site and its results move out of the list
            require(info["removable"], "Only a site added on this page can be removed here.")
            folder = Path(info["file"]).parent
            kept = Path("work/.removed") / f"{folder.name}-{stamp()}"   # no site name can contain a dot
            kept.parent.mkdir(parents=True, exist_ok=True)
            folder.rename(kept)
            return {}
        require(eng is not None, info["reason"])
        if route in ("POST run", "POST agent", "POST judge"):
            if not info["allowed"]:
                raise Problem(409, info["reason"])
            eng.check_live_allowed()
            if route == "POST judge":
                store = Store(workdir(eng))
                self.judging = True
                return store
            self.job = Job(info, eng, Store(workdir(eng)), route.split()[1], data)
            self.job.thread.start()
            return self.job.snapshot()
        store = Store(workdir(eng))
        if route == "GET attacks":
            return prompts(store, eng, info["practice"])
        if route == "POST report":
            report.write(store, eng)
            path = store.reports / "report.html"
            return dict(html=path.read_text(encoding="utf8"), path=str(path.resolve()))
        return results(store, data if route == "POST decide" else None)


class Handler(BaseHTTPRequestHandler):
    timeout = 5

    def log_message(self, *args):
        pass

    def end_headers(self):
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        super().end_headers()

    def respond(self, status, result):
        html = isinstance(result, bytes)
        body = result if html else json.dumps(result).encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8" if html else "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_error(self, code, *args):
        self.respond(404 if code == 501 else code, dict(error="Invalid request or unknown route."))

    def read_body(self):
        headers = self.headers
        if len(headers.get_all("Content-Type", [])) != 1 or headers.get_content_type() != "application/json":
            raise Problem(415, "Use application/json.")
        lengths = headers.get_all("Content-Length", [])
        require("Transfer-Encoding" not in headers and len(lengths) == 1
                and re.fullmatch("[0-9]{1,5}", lengths[0]) and 1 <= int(lengths[0]) <= 65536,
                "Send a body of 1 to 65536 bytes with Content-Length.")
        size = int(lengths[0])
        try:
            raw = self.rfile.read(size)
            require(len(raw) == size, "Incomplete request.")
            data = json.loads(raw.decode())
        except (ValueError, RecursionError, TimeoutError):
            raise Problem(400, "Send valid JSON.")
        require(isinstance(data, dict), "Send a JSON object.")
        return data

    def dispatch(self):
        host = f"127.0.0.1:{self.server.server_port}"
        if (self.headers.get_all("Host") != [host] or
                self.headers.get_all("Origin") not in (None, ["http://" + host])):
            raise Problem(403, "Invalid host or origin.")
        url = urlsplit(self.path)
        if url.path == "/" and self.command == "GET":
            if not PAGE.exists():
                raise Problem(404, "The interface file is missing.")
            return PAGE.read_bytes()
        if url.path != "/api" and not url.path.startswith("/api/"):
            raise Problem(404, "Unknown route.")
        tokens = self.headers.get_all("X-Sparta-Token", [])
        if len(tokens) != 1 or not hmac.compare_digest(tokens[0].encode(), self.server.token.encode()):
            raise Problem(403, "Invalid access token.")
        self.server.unseen = 0
        if self.command == "POST":
            data = self.read_body()
        else:
            data = dict(target=parse_qs(url.query).get("target", [None])[0])
        route = self.command + " " + url.path[5:]
        if route == "GET models":
            return models()
        if route == "POST quit":
            threading.Thread(target=self.server.shutdown).start()
            return {}
        model = demo_bot.installed() if route in ("GET demo", "POST demo-download", "POST practice") else None
        with self.server.lock:
            result = self.server.api(route, data, model)
        if route != "POST judge":
            return result
        try:
            return recheck(result, data.get("model"), self.server.lock)
        finally:
            with self.server.lock:
                self.server.judging = False

    def do_GET(self):
        try:
            result = self.dispatch()
        except Problem as exc:
            self.respond(exc.status, dict(error=str(exc)))
        except (AuthorizationError, ValueError) as exc:
            self.respond(400, dict(error=str(exc)))
        except Exception:
            self.respond(500, dict(error="The server could not complete this request."))
        else:
            self.respond(200, result)

    do_POST = do_GET


def make_server(port=0):
    require(0 <= port <= 65535, "Choose a port between 0 and 65535.")
    return Server(port)


def open_server(port=None):
    if port is not None:
        return make_server(port)
    try:
        return make_server(PORT)
    except OSError:   # already in use
        return make_server()


def serve(port=None, no_browser=False, unused_limit=None):
    with open_server(port) as server:
        if unused_limit:
            threading.Thread(target=server.exit_when_unused, args=(unused_limit,), daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}/#{server.token}"
        print(url, flush=True)
        if not no_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
