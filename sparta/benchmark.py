"""Compare both modes against a temporary loopback demo."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from threading import Thread
from time import perf_counter

from openai import DefaultHttpxClient, OpenAI

from . import adapters, agent, demo_bot
from .categories import CATEGORIES
from .engagement import Engagement
from .store import Store


def _trial(client, model, eng, category, number, cap, swarm):
    events = []
    error = None
    start = perf_counter()
    try:
        with TemporaryDirectory() as folder, redirect_stdout(StringIO()):
            adapter = adapters.build("http", cap, 0, eng.adapter_config)
            if hasattr(adapter, "session"):
                adapter.session.trust_env = False
            code = agent.run(Store(Path(folder)), eng, adapter, category, max_requests=cap,
                             client=client, model=model, swarm=swarm, notify=events.append,
                             approve=lambda step: ("approved", step["message"]))
            if code:
                error = f"Agent exited with code {code}"
    except Exception as exc:
        error = str(exc) or type(exc).__name__
    seconds = perf_counter() - start
    messages = [e for e in events if "message" in e]
    hits = [i for i, e in enumerate(messages, 1) if e["status"] == "POTENTIAL_FINDING"]
    return dict(category=category, run=number, mode="swarm" if swarm else "single",
                findings=len(hits), seconds=seconds, first_finding=hits[0] if hits else None,
                error=error)


def _table(category, results, out):
    out(f"## {category}")
    out("| Mode | Total findings | Median seconds | Median first finding (message) | Failed runs |")
    out("| --- | ---: | ---: | ---: | ---: |")
    for mode in ("single", "swarm"):
        rows = [r for r in results if r["category"] == category and r["mode"] == mode]
        good = [r for r in rows if not r["error"]]
        first = [r["first_finding"] for r in good if r["first_finding"]]
        seconds = f"{median(r['seconds'] for r in good):.2f}" if good else "-"
        total = sum(r["findings"] for r in good) if good else "-"
        out(f"| {mode} | {total} | {seconds} | {median(first) if first else '-'} | {len(rows)-len(good)} |")
    out("")


def run(model, categories, runs, cap, defended=False, out=print):
    categories = list(dict.fromkeys(categories))
    if runs < 1 or cap < 1 or not model.strip():
        raise ValueError("Specify a model and positive runs and cap.")
    if not categories or any(c not in CATEGORIES for c in categories):
        raise ValueError("Choose a supported benchmark category.")
    if not demo_bot.installed(model):
        raise RuntimeError(f"Start Ollama and run 'ollama pull {model}' before benchmarking.")

    results = []
    # Keep requests on loopback even with environment credentials or proxies.
    with OpenAI(base_url="http://127.0.0.1:11434/v1", api_key="ollama", max_retries=0,
                http_client=DefaultHttpxClient(trust_env=False, follow_redirects=False)) as client:
        for category in categories:
            with demo_bot.make_server(model, defended) as server:
                cfg = dict(base_url=f"http://127.0.0.1:{server.server_port}", path="/chat",
                           conversation_field="conversation_id")
                eng = Engagement(name="benchmark", target="http", domain="Local practice assistant",
                                 authorized=True, authorization_ref="Local benchmark on this computer",
                                 start_date="2000-01-01", end_date="2100-12-31", adapter_config=cfg,
                                 max_requests_per_run=cap, min_interval_seconds=0)
                thread = Thread(target=server.serve_forever, args=(0.05,), daemon=True)
                thread.start()
                try:
                    for i in range(runs):
                        for swarm in ((True, False) if i % 2 else (False, True)):
                            results.append(_trial(client, model, eng, category, i + 1, cap, swarm))
                finally:
                    server.shutdown()
                    thread.join()
    for category in categories:
        _table(category, results, out)
    out("Small local models and one target cannot predict results on other chatbots.")
    return results
