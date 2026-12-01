"""Shared helpers for the eval scripts (synthetic data only; evals/README.md).

Gating: a live run needs RUN_LIVE_GEMINI=1 and GEMINI_API_KEY; `--fake` runs the pipeline
with a scripted model (self-check, no key, no network). Never run in CI.

LangSmith (`--langsmith`, needs LANGSMITH_API_KEY): uploads one example per case and an
experiment whose outputs are METRICS ONLY (numbers/booleans). No prompt, draft or model
text is sent, so the same helper is safe for the question paper eval. Tracing stays off.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from collections.abc import Callable, Coroutine
from typing import Any

from viit_llm.llm import LlmClient
from viit_llm.store import InMemoryCallStore
from viit_llm.transport import GoogleGenAITransport

Metrics = dict[str, float | int | bool]


def parser(doc: str | None) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description=doc, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--fake", action="store_true", help="scripted model, no key (self-check)")
    p.add_argument("--langsmith", action="store_true", help="upload metrics to LangSmith")
    return p


def live_transport() -> GoogleGenAITransport | None:
    if os.environ.get("RUN_LIVE_GEMINI") != "1" or not os.environ.get("GEMINI_API_KEY"):
        print("Set RUN_LIVE_GEMINI=1 and GEMINI_API_KEY (or use --fake).", file=sys.stderr)
        return None
    return GoogleGenAITransport(os.environ["GEMINI_API_KEY"])


def new_client(transport: Any, embedder: Any = None) -> tuple[LlmClient, InMemoryCallStore]:
    store = InMemoryCallStore()
    return (
        LlmClient(transport=transport, store=store, run_token_budget=10_000_000, embedder=embedder),
        store,
    )


def usage(store: InMemoryCallStore) -> Metrics:
    return {
        "calls": len(store.rows),
        "tokens": sum(c.input_tokens + c.output_tokens + c.thinking_tokens for c in store.rows),
        "cost_usd": round(sum(c.cost_usd for c in store.rows), 6),
    }


def print_table(title: str, rows: list[tuple[str, Metrics]]) -> None:
    print(f"\n{title}\n")
    if not rows:
        return
    keys = list(rows[0][1])
    print(f"{'case':<14}" + "".join(f"{k:>14}" for k in keys))
    for name, m in rows:
        cells = []
        for k in keys:
            v = m[k]
            cells.append(f"{v:>14.2f}" if isinstance(v, float) else f"{v!s:>14}")
        print(f"{name:<14}" + "".join(cells))


def upload(dataset: str, prompt: str, rows: list[tuple[str, Metrics]]) -> None:
    """One example per case (inputs: the case name only) + an experiment of metrics."""
    if not os.environ.get("LANGSMITH_API_KEY"):
        print("--langsmith: set LANGSMITH_API_KEY (and LANGSMITH_PROJECT).", file=sys.stderr)
        return
    os.environ["LANGSMITH_TRACING"] = "false"  # nothing is traced; only the metrics below
    from langsmith import Client, evaluate

    client = Client()
    if not client.has_dataset(dataset_name=dataset):
        ds = client.create_dataset(dataset_name=dataset, description="VIIT studio synthetic eval")
        client.create_examples(
            dataset_id=ds.id, examples=[{"inputs": {"case": name}} for name, _ in rows]
        )
    results = {name: m for name, m in rows}

    def target(inputs: dict[str, Any]) -> dict[str, Any]:
        return dict(results.get(inputs["case"], {}))

    def metric(key: str) -> Callable[..., dict[str, Any]]:
        def ev(outputs: dict[str, Any]) -> dict[str, Any]:
            value = outputs.get(key)
            return {"key": key, "score": float(value) if value is not None else None}

        ev.__name__ = key
        return ev

    keys = [k for k in rows[0][1] if isinstance(rows[0][1][k], int | float | bool)]
    evaluate(
        target,
        data=dataset,
        evaluators=[metric(k) for k in keys],
        experiment_prefix=prompt.replace("/", "-"),
        metadata={"prompt": prompt},
        upload_runs=True,
    )
    print(f"--langsmith: uploaded {len(rows)} cases to dataset {dataset!r}")


def run(
    main: Callable[[argparse.Namespace], Coroutine[Any, Any, int]], args: argparse.Namespace
) -> None:
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    raise SystemExit(asyncio.run(main(args)))
