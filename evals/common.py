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
import re
import sys
from collections.abc import Callable, Coroutine
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from viit_core.config import Settings, load_settings
from viit_llm.groq import GroqTransport, RoutingTransport
from viit_llm.llm import LlmClient
from viit_llm.store import InMemoryCallStore, LlmCallRecord
from viit_llm.transport import GoogleGenAITransport

Metrics = dict[str, float | int | bool]


def parser(doc: str | None) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description=doc, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--fake", action="store_true", help="scripted model, no key (self-check)")
    p.add_argument("--langsmith", action="store_true", help="upload metrics to LangSmith")
    return p


def load_env() -> None:
    """Fill os.environ from the repo's .env for keys not already set (values never printed)."""
    path = Path(__file__).resolve().parents[1] / ".env"
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            value = env_value(value)
            if key.strip() and value and key.strip() not in os.environ:
                os.environ[key.strip()] = value


def env_value(raw: str) -> str:
    """Docker Compose rules: quoted values as is; unquoted values end at " #"."""
    raw = raw.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "'\"":
        return raw[1:-1]
    return re.split(r"\s+#", raw, maxsplit=1)[0].strip()


def live_transport() -> Any:
    """Gemini and/or Groq (dev-only "groq:" chain entries), from the environment or .env."""
    load_env()
    if os.environ.get("RUN_LIVE_GEMINI") != "1":
        print("Set RUN_LIVE_GEMINI=1 (or use --fake).", file=sys.stderr)
        return None
    gemini_key, groq_key = os.environ.get("GEMINI_API_KEY"), os.environ.get("GROQ_API_KEY")
    if not gemini_key and not groq_key:
        print("Set GEMINI_API_KEY and/or GROQ_API_KEY.", file=sys.stderr)
        return None
    gemini = GoogleGenAITransport(gemini_key) if gemini_key else None
    if not groq_key:
        return gemini
    return RoutingTransport(gemini, GroqTransport(groq_key))


def live_settings() -> Settings:
    load_env()
    return load_settings()


class SharedGuardStore(InMemoryCallStore):
    """Live evals use the SAME quota guard as the workers: quota errors, probes and successes
    go to the dev database's ops.llm_calls (workflow_id null, no response text), so an eval
    neither burns a used-up model nor hides a quota error from the worker. Rows stay in memory
    too, for the eval's own metrics."""

    def __init__(self, url: str) -> None:
        super().__init__()
        from psycopg_pool import AsyncConnectionPool

        self._pool = AsyncConnectionPool(url, min_size=1, max_size=2, open=False)
        self._opened = False
        self._pg: Any = None

    async def _db(self) -> Any:
        if not self._opened:
            from viit_llm.store import PostgresCallStore

            await self._pool.open()
            self._pg = PostgresCallStore(self._pool)
            self._opened = True
        return self._pg

    async def record(self, call: LlmCallRecord) -> int:
        n = await super().record(call)
        await (await self._db()).record(replace(call, workflow_id=None, response=None))
        return n

    async def quota_exhausted_models(self, since: datetime, until: datetime) -> set[str]:
        result: set[str] = await (await self._db()).quota_exhausted_models(since, until)
        return result

    async def claim_probe(self, model: str, now: datetime, every: timedelta) -> bool:
        claimed: bool = await (await self._db()).claim_probe(model, now, every)
        return claimed

    async def close(self) -> None:
        if self._opened:
            await self._pool.close()


def new_client(
    transport: Any, embedder: Any = None, *, shared: bool = False
) -> tuple[LlmClient, InMemoryCallStore]:
    """`shared=True` (live runs): the quota guard reads and writes the dev ops.llm_calls."""
    store: InMemoryCallStore = InMemoryCallStore()
    if shared:
        load_env()
        url = os.environ.get("WORKER_DATABASE_URL", "").replace("host.docker.internal", "127.0.0.1")
        if url:
            store = SharedGuardStore(url)
        else:
            print("WORKER_DATABASE_URL not set: quota guard is local to this eval", file=sys.stderr)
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
