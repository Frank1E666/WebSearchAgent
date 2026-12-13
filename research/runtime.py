"""Defaults for explicit, bounded runs. Offline imports and estimates need no SDK or key."""
from contextlib import contextmanager
import os
from pathlib import Path

from model_errors import ProviderError
from run_context import RunContext
from .agent import Researcher
from .budget import MAX_UNITS, cost_ceiling, usage_cost as usage_cost
from .policy import ResearchModel
from .report import export
from .retrieval import Index
from .sources import ROOT, DEFAULT_CACHE, load_library
from .web import Web

OUTPUT = ROOT / "artifacts" / "my-research"
MAX_SECONDS = 180
PLAN_UNITS = 4_000
PLAN_SECONDS = 30


def confirm_limit(value, runs=1, *, units=MAX_UNITS):
    limit = cost_ceiling(runs, units=units)
    if value is None or not value.is_finite() or value < limit:
        raise ValueError(f"An explicit model allowance of at least {limit} CNY is required")


def provider():
    if not os.getenv("DASHSCOPE_API_KEY", "").strip():
        raise ValueError("DASHSCOPE_API_KEY is unavailable")
    from openai import APIError, OpenAI

    @contextmanager
    def client(**options):
        try:
            with OpenAI(**options) as sdk:
                yield sdk
        except APIError as error:
            raise ProviderError(error) from None
    return ResearchModel(client)


def run_once(question, *, index, strategy, reads, output=OUTPUT, model=None, web=None, shared_plan=None,
             excerpts="sliding"):
    if not 0 < len(question.strip()) <= 1200:
        raise ValueError("Question length must be 1..1200")
    agent = Researcher(index, strategy=strategy, reads=reads, model=model, web=web, excerpts=excerpts)
    tools = web.search_cap + web.fetch_cap if web else 0
    shared = shared_plan is not None
    ctx = RunContext(root=Path(output), max_tokens_estimate=MAX_UNITS - (PLAN_UNITS if shared else 0),
                     max_calls=reads + (1 if shared else 2) + tools,
                     timeout_seconds=MAX_SECONDS - (PLAN_SECONDS if shared else 0))
    agent.run(question, ctx, shared_plan=shared_plan)
    return ctx.directory, export(ctx.directory)


def execute(question, *, mode="offline", library=None, cache=DEFAULT_CACHE, output=OUTPUT,
            strategy="plan", reads=4, approved_cny=None, domains=(), credits=0, excerpts="sliding"):
    web = model = None
    if mode not in ("offline", "model", "web"):
        raise ValueError("Unknown mode")
    if mode != "offline" and excerpts != "sliding":
        raise ValueError("Custom excerpt policies require offline research")
    if mode != "web" and (domains or credits):
        raise ValueError("Web options require --mode web")
    if mode == "offline" and approved_cny is not None:
        raise ValueError("Offline mode does not need an allowance")
    if mode == "web":
        if library is not None:
            raise ValueError("Choose either a library or live web mode")
        if not 1 <= credits <= min(4, reads) or not domains:
            raise ValueError("Set exact domains and 1..min(4, reads) Serper credits")
        index = Index()
    else:
        index = Index(load_library(library or "python", cache))
    if mode != "offline":
        confirm_limit(approved_cny)
        model = provider()
    if mode == "web":
        web = Web(os.getenv("GOOGLE_SEARCH_KEY"), domains, search_cap=credits, fetch_cap=credits)
    return run_once(question, index=index, strategy=strategy, reads=reads, output=output,
                    model=model, web=web, excerpts=excerpts)
