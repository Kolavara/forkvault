"""Runtime overhead: five workloads, p50/p95/mean in milliseconds, against a raw baseline.

Each workload runs ``iterations`` timed samples after a short warm-up. ``overhead_p50_ms`` is
``vault.p50 - raw.p50`` where a raw baseline exists. All timings come from this machine's run.
"""

from __future__ import annotations

import contextlib
import http.client
import math
import shutil
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import JsonValue

from bench.fixtures import Upstream, build_project, new_vault, policy_text, step_writer
from forkvault.core.context import ToolContext
from forkvault.core.hashing import TAG_BLOB, digest
from forkvault.core.lifecycle import ActionRequest
from forkvault.core.vault import Vault

WARMUP = 2
OVERHEAD_STEPS = 1_000_000  # the policy step cap, lifted so timing loops never halt


@dataclass(frozen=True)
class Stats:
    n: int
    p50: float
    p95: float
    mean: float

    def to_json(self) -> dict[str, JsonValue]:
        return {"n": self.n, "p50_ms": self.p50, "p95_ms": self.p95, "mean_ms": self.mean}


def _pct(sorted_ms: list[float], pct: float) -> float:
    """Nearest-rank percentile."""
    rank = max(1, math.ceil(pct / 100 * len(sorted_ms)))
    return sorted_ms[rank - 1]


def stats(samples_ms: list[float]) -> Stats:
    ordered = sorted(samples_ms)
    mean = sum(ordered) / len(ordered)
    return Stats(
        len(ordered), round(_pct(ordered, 50), 3), round(_pct(ordered, 95), 3), round(mean, 3)
    )


def measure(fn: Callable[[int], object], iterations: int) -> Stats:
    for i in range(WARMUP):
        fn(-1 - i)
    samples: list[float] = []
    for i in range(iterations):
        start = time.perf_counter_ns()
        fn(i)
        samples.append((time.perf_counter_ns() - start) / 1e6)
    return stats(samples)


def _entry(
    key: str, title: str, vault_stats: Stats, raw: Stats | None, extra: dict[str, JsonValue]
) -> dict[str, JsonValue]:
    out: dict[str, JsonValue] = {
        "key": key,
        "title": title,
        "vault": vault_stats.to_json(),
        "raw": raw.to_json() if raw else None,
        "overhead_p50_ms": round(vault_stats.p50 - raw.p50, 3) if raw else None,
    }
    out.update(extra)
    return out


def _vault(work: Path, name: str, customers: int = 200) -> tuple[Path, Vault]:
    root = build_project(work / name, customers=customers)
    return root, new_vault(root, policy=policy_text(max_steps=OVERHEAD_STEPS))


def fs_staging(work: Path, iterations: int) -> dict[str, JsonValue]:
    root, vault = _vault(work, "o1")
    raw_dir = work / "o1-raw"
    raw_dir.mkdir()
    with vault:

        def staged(i: int) -> object:
            text = f"VERSION = {i}\n"
            request = ActionRequest("fs.write", "src/version.py", {"text": text}, "agent")
            return vault.step("main", request, step_writer("src/version.py", text))

        vault_stats = measure(staged, iterations)
    raw = measure(lambda i: (raw_dir / "version.py").write_text(f"VERSION = {i}\n"), iterations)
    del root
    detail = "one fs.write step: INTERCEPT + workspace write + scan + checkpoint vs Path.write_text"
    return _entry("fs_staging", "FS staging step", vault_stats, raw, {"detail": detail})


def sqlite_snapshot_diff(work: Path, iterations: int) -> dict[str, JsonValue]:
    rows = 2000
    root, vault = _vault(work, "o2", customers=rows)
    raw_db = work / "o2-raw.db"
    shutil.copyfile(root / "data" / "app.db", raw_db)
    sql = "UPDATE customers SET balance = balance + 1 WHERE id = ?"
    with vault:

        def staged(i: int) -> object:
            def tool(ctx: ToolContext) -> int:
                return ctx.db("app").execute(sql, (abs(i) % rows,)).rowcount

            request = ActionRequest("db.execute", "app", {"sql": sql}, "agent")
            return vault.step("main", request, tool)

        vault_stats = measure(staged, iterations)
    with contextlib.closing(sqlite3.connect(raw_db)) as conn:

        def raw_update(i: int) -> object:
            conn.execute(sql, (abs(i) % rows,))
            conn.commit()
            return None

        raw = measure(raw_update, iterations)
    detail = f"1-row UPDATE on a {rows}-row table: SAVEPOINT + logical table digest + row diff"
    return _entry(
        "sqlite_snapshot_diff", "SQLite snapshot + diff step", vault_stats, raw, {"detail": detail}
    )


def _raw_post(upstream: Upstream) -> Callable[[int], object]:
    host, port = upstream.url.removeprefix("http://").split(":")

    def post(i: int) -> object:
        conn = http.client.HTTPConnection(host, int(port), timeout=10)
        try:
            conn.request("POST", f"/v1/items/{i}", body=b"{}")
            return conn.getresponse().read()
        finally:
            conn.close()

    return post


def http_staging(work: Path, iterations: int, upstream: Upstream) -> dict[str, JsonValue]:
    _, vault = _vault(work, "o3")
    url = upstream.url
    with vault:
        posts = measure(
            lambda i: vault.http("main", "POST", f"{url}/v1/items/{i}", body=b"{}"), iterations
        )
        gets = measure(lambda i: vault.http("main", "GET", f"{url}/v1/items/{i}"), iterations)
    raw = measure(_raw_post(upstream), iterations)
    detail = (
        "in-process gated transport: POST staged as an intent (secret scan + policy + intent "
        "log + synthetic reply + checkpoint) vs a direct http.client POST to the same loopback "
        "server; vault GET passthrough also measured"
    )
    return _entry(
        "http_staging",
        "HTTP gate: stage a POST",
        posts,
        raw,
        {
            "detail": detail,
            "get_passthrough": gets.to_json(),
        },
    )


def cas_checkpoint_hashing(work: Path, iterations: int) -> dict[str, JsonValue]:
    files, size = 64, 4096
    _, vault = _vault(work, "o4")
    raw_dir = work / "o4-raw"
    raw_dir.mkdir()

    def payloads(i: int) -> list[bytes]:
        return [(f"{i}:{n}:".encode() * size)[:size] for n in range(files)]

    with vault:
        store = vault.services.store

        def cas(i: int) -> object:
            ids = [store.put_blob(p) for p in payloads(i)]
            return [store.get_blob(oid) for oid in ids]  # re-hash on read (I-01)

        vault_stats = measure(cas, iterations)

    def raw(i: int) -> object:
        for n, payload in enumerate(payloads(i)):
            digest(TAG_BLOB, payload)
            (raw_dir / f"{n}").write_bytes(payload)
        return [(raw_dir / f"{n}").read_bytes() for n in range(files)]

    raw_stats = measure(raw, iterations)
    detail = f"{files} x {size // 1024} KiB blobs: CAS put (temp + fsync + replace) + verified read"
    return _entry(
        "cas_checkpoint",
        "CAS checkpoint hashing",
        vault_stats,
        raw_stats,
        {
            "detail": detail,
            "mib_per_iteration": round(files * size / 2**20, 3),
        },
    )


def parallel_forks(work: Path, iterations: int) -> dict[str, JsonValue]:
    _, vault = _vault(work, "o5")
    violations = 0
    with vault:

        def round_trip(i: int) -> Any:
            nonlocal violations
            names = [f"p{abs(i)}{'m' if i < 0 else ''}-{k}" for k in ("a", "b", "c")]
            vault.fork_many(names)

            def job(branch: str) -> object:
                text = f"print({branch!r})\n"
                request = ActionRequest("fs.write", "src/app.py", {"text": text}, "agent")
                return vault.step(branch, request, step_writer("src/app.py", text))

            vault.run_parallel(dict.fromkeys(names, job))
            for n in names:
                seen = (vault.workspace(n) / "src" / "app.py").read_text(encoding="utf-8")
                violations += int(seen != f"print({n!r})\n")
            return None

        vault_stats = measure(round_trip, iterations)
    detail = "fork_many(3) from main + 3 concurrent fs.write steps on the same path"
    return _entry(
        "parallel_forks",
        "3-way parallel fork isolation",
        vault_stats,
        None,
        {
            "detail": detail,
            "isolation_violations": violations,
        },
    )
