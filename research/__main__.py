"""WebSearchAgent Research V1. The default run is extractive and local."""
import argparse
from decimal import Decimal
import json
from pathlib import Path
import sys

from run_context import RunStopped
from model_requests import ModelResponseProtocolError
from .budget import audit_budget
from .excerpts import POLICIES
from .policy import MODEL
from .report import export
from .retrieval import STRATEGIES, SOURCE_STRATEGIES
from .runtime import OUTPUT, MAX_UNITS, execute, cost_ceiling, usage_cost
from .sources import DEFAULT_CACHE, fetch_library


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    commands = p.add_subparsers(dest="action", required=True)
    fetch = commands.add_parser("fetch", help="Download and hash-check pinned public GitHub READMEs")
    fetch.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    price = commands.add_parser("estimate", help="Local calculation without provider access")
    price.add_argument("--runs", type=int, default=1)
    budget = commands.add_parser("budget", help="Recompute model usage and reservations from one local run or stage")
    budget.add_argument("directory", type=Path)
    check = commands.add_parser("verify", help="Recheck and re-render a run from local snapshots")
    check.add_argument("directory", type=Path)
    run = commands.add_parser("run", help="Run a research question")
    run.add_argument("question")
    run.add_argument("--library", help="python (default), frameworks, or JSON file with source texts")
    run.add_argument("--mode", choices=["offline", "model", "web"], default="offline")
    run.add_argument("--reads", type=int, default=4)
    run.add_argument("--strategy", choices=STRATEGIES + SOURCE_STRATEGIES, default="plan")
    run.add_argument("--excerpts", choices=POLICIES, default="sliding",
                     help="Offline excerpt policy. Adjacent pairs share 1,040 characters in dynamic modes.")
    run.add_argument("--approved-cny", type=Decimal, help="Model only, required for paid modes")
    run.add_argument("--domain", dest="domains", action="append", help="Exact allowed hostname, repeatable")
    run.add_argument("--credits", type=int, default=0, help="Separate Serper search allowance")
    serve = commands.add_parser("serve", help="Local offline workbench, no provider access")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--open", action="store_true", help="Open the loopback page in a browser")
    for cmd in (run, serve):
        cmd.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
        cmd.add_argument("--output", type=Path, default=OUTPUT)
    args = p.parse_args(argv)
    if args.action == "budget":
        print(json.dumps(audit_budget(args.directory), indent=2))
        return
    if args.action == "fetch":
        fetch_library(args.cache)
        print("Framework snapshots verified:", args.cache)
        return
    if args.action == "estimate":
        if args.runs < 1:
            p.error("runs must be positive")
        print(f"{MODEL}, Beijing, {args.runs} x {MAX_UNITS:,} reserved units, "
              f"conservative estimate CNY {cost_ceiling(args.runs)}. Search excluded. No provider access.")
        return
    if args.action == "serve":
        from .server import serve_local
        serve_local(args.cache, args.output, args.port, args.open)
        return
    if args.action == "verify":
        folder = args.directory
        verified = export(folder)
    else:
        options = vars(args)
        options.pop("action")
        folder, verified = execute(**options)
    r = verified.report
    print(r["status"], "reads", r["reads"], "evidence", len(r["evidence"]),
          "findings", len(r["findings"]), "model cost estimate CNY", usage_cost(verified.ledger))
    print((folder / "report.html").resolve())


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, RunStopped, ModelResponseProtocolError) as err:
        print(type(err).__name__, str(err), file=sys.stderr)
        raise SystemExit(1)
