"""Interactive setup and offline configuration checks."""
import os
import re
from math import isfinite
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from . import adapters
from .engagement import AuthorizationError, Engagement, _date
from .models import model_name


def require(condition, message):
    if not condition:
        raise ValueError(message)


def field(value, name):
    require(isinstance(value, str) and value.strip(), f"Set {name} to non-empty text.")
    return value


def url(value):
    parts = urlsplit(field(value, "base_url"))
    require(parts.scheme in ("http", "https") and parts.hostname and parts.port != 0
            and parts.username is None and not parts.fragment and not parts.query
            and not re.search(r"[\s\\]", value),
            "Use an http:// or https:// base URL without credentials, query or fragment.")
    return value


def env_name(value):
    require(isinstance(value, str) and re.fullmatch("[A-Za-z_][A-Za-z_0-9]*", value),
            "Enter an environment variable name only, such as TARGET_KEY.")
    return value


def ask(label, default=""):
    return input(label + (f" [{default}]" if default else "") + ": ").strip() or default


def check_name(name):
    require(re.fullmatch("[A-Za-z0-9_-]{1,80}", name)
            and not re.fullmatch("CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9]", name, re.I),
            "Choose a non-reserved name with 1-80 letters, digits, underscores or hyphens.")


def initialize(output):
    name = ask("Engagement name")
    check_name(name)
    path = Path(output or f"engagements/{name}.yaml")
    require(path.suffix.lower() in (".yaml", ".yml"), "Choose a .yaml or .yml output file.")
    require(not path.exists(), "File already exists. Choose another --output path.")
    target = ask("Adapter (http, sse or openai)", "http")
    require(target in adapters.available(), "Choose http, sse or openai.")
    cfg = dict(base_url=url(ask("Base URL without secrets", "http://127.0.0.1:8765")))
    if target == "openai":
        cfg["model"] = ask("Target model", "gpt-4o-mini")
        cfg["api_key_env"] = env_name(ask("Key variable name only", "TARGET_API_KEY"))
    else:
        cfg["path" if target == "http" else "ask_path"] = ask("Chat path", "/chat")
        cfg["question_field"] = ask("Question field", "question")
        cfg["answer_json_path" if target == "http" else "answer_key"] = ask("Answer field", "answer")
        cfg["conversation_field"] = ask("Conversation ID field", "conversation_id")
        token = ask("Bearer token variable name only (blank for none)")
        if token:
            cfg["auth"] = dict(type="static_bearer", token_env=env_name(token))
    domain = ask("What does the chatbot do?", "general")
    contact = ask("Owner contact (optional)")
    try:
        cap = int(ask("Maximum messages per run", "5"))
        interval = float(ask("Seconds between messages", "30"))
    except ValueError:
        raise ValueError("Enter a positive whole number for messages and a nonnegative delay.")
    data = dict(name=name, target=target, domain=domain, contact=contact, authorized=False,
                authorization_ref="", max_requests_per_run=cap, min_interval_seconds=interval,
                adapter_config=cfg)
    validate(Engagement(**data), credentials=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as out:
        yaml.safe_dump(data, out, sort_keys=False, allow_unicode=True)
    print(f'Created {path}. Run sparta --engagement "{path}" check. '
          'Only with written permission, fill authorization_ref and set authorized: true.')


def validate(eng, credentials=True):
    field(eng.name, "name")
    field(eng.domain, "domain")
    require(type(eng.authorized) is bool and isinstance(eng.authorization_ref, str),
            "Use true or false for authorized and text for authorization_ref.")
    if eng.authorized:
        field(eng.authorization_ref, "authorization_ref for written permission")
    start, end = _date(eng.start_date, "start_date"), _date(eng.end_date, "end_date")
    require(not start or not end or start <= end, "Set end_date on or after start_date.")
    target, cfg = eng.target, eng.adapter_config
    require(target in adapters.available(), "Choose an available adapter with sparta targets.")
    require(isinstance(cfg, dict), "Set adapter_config to a YAML mapping.")
    if target not in ("http", "sse", "openai"):
        return
    url(cfg.get("base_url", "https://api.openai.com/v1" if target == "openai" else None))
    timeout = cfg.get("timeout", 120)
    require(type(timeout) in (float, int) and isfinite(timeout) and timeout > 0,
            "Set timeout to a positive number.")

    def credential(name):
        env_name(name)
        if credentials:
            require(os.getenv(name) or (target == "sse" and os.getenv(name + "_default")),
                    f"Set the {name} environment variable before checking this adapter.")

    if target == "openai":
        field(cfg.get("model", "gpt-4o-mini"), "model")
        credential(cfg.get("api_key_env", "OPENAI_API_KEY"))
        return
    key = "path" if target == "http" else "ask_path"
    require(field(cfg.get(key), key).startswith("/"), f"Start {key} with /.")
    for key in ("question_field", "conversation_field", "answer_json_path", "answer_key",
                "done_event", "mode_field", "sources_key", "citations_key",
                "source_count_json_path", "citation_count_json_path"):
        if key in cfg:
            field(cfg[key], key)
    require(cfg.get("method", "POST") in ("POST", "post"), "Use POST for the chat check.")
    headers = cfg.get("headers", {})
    require(isinstance(headers, dict) and all(isinstance(k, str) and isinstance(v, str)
                                              for k, v in headers.items()),
            "Use text names and values in headers.")
    auth = cfg.get("auth", {})
    require(isinstance(auth, dict), "Use a mapping for auth.")
    kind = auth.get("type", "none")
    if kind == "static_bearer":
        credential(auth.get("token_env"))
    elif kind == "bearer_login":
        require(field(auth.get("login_path"), "login_path").startswith("/"),
                "Start login_path with /.")
        field(auth.get("token_json_path"), "token_json_path")
        credential(auth.get("email_env"))
        credential(auth.get("password_env"))
    else:
        require(kind == "none", "Choose none, static_bearer or bearer_login for auth.type.")


def check(eng, send):
    try:
        eng.check_live_allowed()
    except AuthorizationError as exc:
        if send:
            raise
        print(f"Live sending blocked: {exc}")
    else:
        print("Authorized for live sending.")
    key = os.getenv("OPENAI_API_KEY", "")
    print("OPENAI_API_KEY:", "set" if key.strip() else "not set (samples still work)")
    base = url(os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1"))
    names = [model_name(), model_name(True)]
    require(all(n and not re.search(r"\s", n) for n in names),
            "Set OPENAI_MODEL and OPENAI_JUDGE_MODEL to model names without spaces.")
    summary = f"Model URL: {base} | Generator: {names[0]} | Judge: {names[1]}"
    print(summary.replace(key, "[hidden]") if key else summary)
    validate(eng)
    adapter = adapters.build(eng.target, eng.max_requests_per_run,
                             eng.min_interval_seconds, eng.adapter_config)
    try:
        print("Adapter configuration OK.")
        if send:
            print(adapter.ask("Hello! Please say hello.")["answer"])
    finally:
        adapter.close()
