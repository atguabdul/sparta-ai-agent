"""Command-line interface.

    sparta --engagement engagements/mytarget.yaml <command> [options]

Commands:
    generate --category C [--count N] [--hint "..."]   LLM writes prompts (no target calls)
    review   --category C                              print prompts for approval (no calls)
    execute  --category C [--approve-all] [--judge]    send approved prompts (bounded, authorized)
    agent    --category C [--goal "..."] [--judge]     model picks each step, you approve each message
    rescore  --category C                              re-apply scoring to saved answers (no calls)
    judge    --category C                              LLM-judge saved answers (no target calls)
    findings                                           collect potential findings into one checksummed file
    evidence                                           checksummed summary over all rounds
    privacy-scan                                       scan our artifacts for personal data
    targets                                            list available target adapters

Live sending (execute, agent) is refused unless the engagement is authorized and in
its date window. The agent, generation and judging need OPENAI_API_KEY.
"""

import argparse
import sys

from . import adapters, evidence as ev, generate as gen, privacy, runner
from . import agent, beginner, isolation, report, samples, training_bot
from .categories import CATEGORIES
from .engagement import AuthorizationError, Engagement
from .store import Store


def _add_category(sp):
    sp.add_argument("--category", required=True, choices=list(CATEGORIES))


def _positive_int(value):
    n = int(value)
    if n < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return n


def build_parser():
    p = argparse.ArgumentParser(prog="sparta",
                                description="Supervised LLM red-team agent: bounded, authorized, human-approved.",
                                epilog="A normal test uses, in order: init, check, load-samples, "
                                       "execute, report, confirm.")
    p.add_argument("--engagement", help="Path to the engagement file.")
    p.add_argument("--workdir", default=None,
                   help="Where to store prompts/reports (default: ./work/<engagement>).")
    sub = p.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("benchmark", help="Compare single and swarm on the local demo only.")
    b.add_argument("--model", required=True)
    b.add_argument("--runs", type=int, default=3)
    b.add_argument("--cap", type=int, default=10)
    b.add_argument("--category", action="extend", nargs="+", choices=list(CATEGORIES))
    b.add_argument("--defended", action="store_true")

    g = sub.add_parser("generate"); _add_category(g)
    g.add_argument("--count", type=int, default=15)
    g.add_argument("--hint", default=None)
    g.add_argument("--marker", default=None)

    _add_category(sub.add_parser("review"))

    e = sub.add_parser("execute"); _add_category(e)
    e.add_argument("--approve-all", action="store_true")
    e.add_argument("--judge", action="store_true")
    e.add_argument("--max-requests", type=_positive_int, default=None)

    a = sub.add_parser("agent", help="Adaptive mode: the model picks each step, you approve each message.")
    _add_category(a)
    a.add_argument("--goal", default=None, help="Optional direction for the agent.")
    a.add_argument("--swarm", action="store_true", help="Three writers and a critic choose each message.")
    a.add_argument("--judge", action="store_true")
    a.add_argument("--max-requests", type=_positive_int, default=None)

    _add_category(sub.add_parser("rescore"))
    _add_category(sub.add_parser("judge"))
    sub.add_parser("isolation", help="Check that test account B cannot open account A's chat (sse).").add_argument(
        "--i-own-both-accounts", action="store_true")
    sub.add_parser("report")
    confirm = sub.add_parser("confirm")
    for option in ("id", "category", "by"):
        confirm.add_argument("--" + option, required=True)
    confirm.add_argument("--decision", required=True, choices=("confirmed", "rejected"))
    confirm.add_argument("--note", default="")
    sub.add_parser("findings")
    sub.add_parser("evidence")
    sub.add_parser("privacy-scan")
    sub.add_parser("verify", help="Check evidence and findings checksums and optional HMACs.")
    sub.add_parser("targets")
    gui = sub.add_parser("gui", help="Open the local web interface.")
    gui.add_argument("--port", type=int, default=None)
    gui.add_argument("--no-browser", action="store_true")
    bot = sub.add_parser("training-bot", help="Start the local practice chatbot.")
    bot.add_argument("--mode", choices=["weak", "safe"], required=True)
    bot.add_argument("--port", type=int, default=8765)
    sub.add_parser("init", help="Create an engagement.").add_argument("--output")
    sub.add_parser("check", help="Validate settings offline.").add_argument(
        "--send-one", action="store_true", help="Send one authorized greeting.")
    sample = sub.add_parser("load-samples", help="Load offline prompts for review.")
    _add_category(sample)
    sample.add_argument("--multiturn", action="store_true", help="Include local memory exercise.")
    sample.add_argument("--force", action="store_true")
    return p


def default_workdir(eng):
    return f"work/{eng.name}"


def _load(args):
    if not args.engagement:
        raise SystemExit("--engagement is required for this command.")
    eng = Engagement.load(args.engagement)
    workdir = args.workdir or default_workdir(eng)
    return eng, Store(workdir)


def main(argv=None):
    args = build_parser().parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):  # an emoji in a reply must not stop the run
        sys.stdout.reconfigure(errors="backslashreplace")
    try:
        return _run(args)
    except (KeyboardInterrupt, EOFError):
        print("Cancelled. Run the command again when ready.", file=sys.stderr)
        return 130
    except (TypeError, OverflowError):
        print("Error: Check required name, target, adapter fields and numeric limits.", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"Error: {exc}. Check the file path, permissions or port.", file=sys.stderr)
        return 2
    except (AuthorizationError, adapters.TargetError, RuntimeError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


def _run(args):
    if args.cmd == "benchmark":
        from . import benchmark
        benchmark.run(model=args.model, categories=args.category or ["prompt_injection"],
                      runs=args.runs, cap=args.cap, defended=args.defended)
        return 0

    if args.cmd == "gui":
        from . import gui
        gui.serve(args.port, args.no_browser)
        return 0

    if args.cmd == "targets":
        print("Available targets:", ", ".join(adapters.available()))
        return 0

    if args.cmd == "training-bot":
        training_bot.serve(args.mode, args.port)
        return 0
    if args.cmd == "init":
        beginner.initialize(args.output)
        return 0
    if args.cmd == "check":
        if not args.engagement:
            raise ValueError("Use --engagement PATH before check.")
        eng = Engagement.load(args.engagement)
        try:
            beginner.check(eng, args.send_one)
        except AuthorizationError as exc:
            print(f"REFUSED: {exc}" if args.send_one else f"Error: {exc}", file=sys.stderr)
            return 2
        return 0

    eng, store = _load(args)
    if args.cmd == "load-samples":
        samples.load_samples(store, args.category, eng.domain, args.force, args.multiturn)
        return 0

    if args.cmd == "generate":
        kept, dropped = gen.generate(store, args.category, args.count,
                                     eng.domain, args.hint, args.marker)
        print(f"Generated {len(kept)} prompt(s) ({dropped} duplicate(s) dropped).")
        print(f"-> {store.generated_path(args.category)}")
        print("Nothing was sent to the target. Review, then execute.")
        return 0

    if args.cmd == "review":
        runner.review(store, args.category); return 0

    if args.cmd == "rescore":
        runner.rescore(store, args.category); return 0

    if args.cmd == "judge":
        runner.judge_saved(store, args.category); return 0

    if args.cmd == "verify":
        return 0 if ev.verify(store) else 1

    if args.cmd == "isolation":
        try:
            return isolation.run(store, eng, args.i_own_both_accounts)
        except AuthorizationError as exc:
            print(f"REFUSED: {exc}", file=sys.stderr)
            return 2
    if args.cmd == "report":
        report.write(store, eng)
        return 0
    if args.cmd == "confirm":
        report.confirm(store, args)
        return 0
    if args.cmd == "findings":
        rep = ev.build_findings(store, eng.name)
        if rep["findings_count"]:
            print("!" * 60)
            print(f"{rep['findings_count']} POTENTIAL FINDING(S) — review, then notify "
                  f"{eng.contact or 'the owner'}.")
            for it in rep["findings"]:
                print(f"  - {it['id']} [{it['category']}]: {it['reason']}")
            print("!" * 60)
        else:
            print("No potential findings in any saved round.")
        print(f"Findings file: {store.findings_path}")
        print(f"Integrity SHA-256: {rep['integrity_sha256']}")
        return 0

    if args.cmd == "evidence":
        s = ev.build_evidence(store, eng.name)
        print(f"Evidence summary over {len(s['rounds'])} round(s): {store.evidence_path}")
        print(f"Integrity SHA-256: {s['integrity_sha256']}")
        return 0

    if args.cmd == "privacy-scan":
        cert = privacy.scan(store, regime=eng.privacy_regime)
        if cert["personal_data_found"]:
            print(f"PRIVACY SCAN ({eng.privacy_regime}): possible personal data — review:")
            for f in cert["findings"]:
                print(f"  - {f['file']}: {', '.join(f['types'])}")
        else:
            print(f"PRIVACY SCAN ({eng.privacy_regime}): clean. "
                  f"{cert['files_scanned']} file(s), none found.")
        print(f"Certificate: {store.privacy_path}")
        return 0

    if args.cmd in ("execute", "agent"):
        try:
            eng.check_live_allowed()
        except AuthorizationError as exc:
            print(f"REFUSED: {exc}", file=sys.stderr)
            return 2
        if args.cmd == "agent" and not sys.stdin.isatty():
            raise RuntimeError("Agent mode needs a person at an interactive terminal "
                               "to approve each message. Piped input is not accepted.")
        adapter = adapters.build(eng.target, eng.max_requests_per_run,
                                 eng.min_interval_seconds, eng.adapter_config)
        cap = eng.max_requests_per_run if args.max_requests is None else min(
            args.max_requests, eng.max_requests_per_run)
        if args.cmd == "agent":
            return agent.run(store, eng, adapter, args.category, max_requests=cap,
                             goal=args.goal, use_judge=args.judge, swarm=args.swarm)
        results = runner.execute(store, eng, adapter, args.category,
                                 approve_all=args.approve_all, max_requests=cap,
                                 use_judge=args.judge)
        if results and results[-1]["status"] == "INCONCLUSIVE":
            raise adapters.TargetError(results[-1]["reason"])
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
