# CLAUDE.md — ForkVault

ForkVault is a local-first transactional sandbox, time-travel DAG, and egress firewall for AI
agents. **`ARCHITECTURE.md` is normative.** Read the relevant sections before changing code, and
update it in the same change if a design decision moves. Invariant IDs (`I-xx`) refer to it.

## Workflow

- Work **one phase at a time**. When a phase's gate (below) is green, stop and report for human
  review before starting the next phase.
- Never weaken a test, lint rule, or invariant to make a gate pass. Fix the code or raise the issue.
- Commit/push only when asked.

## Setup (Python 3.12+)

```bash
python -m venv .venv
source .venv/bin/activate            # Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install -U pip
python -m pip install -e ".[dev]"    # Phase 3+: ".[dev,tls]"  Phase 5: ".[dev,anthropic,mcp]"
```

## Commands

| Purpose | Command |
|---|---|
| Format check | `ruff format --check .` |
| Format | `ruff format .` |
| Lint | `ruff check .` |
| Type-check | `mypy` (strict; config in `pyproject.toml`) |
| All offline tests | `pytest` |
| Fast subset | `pytest -m "not slow"` |
| One test | `pytest tests/unit/test_hashing.py::test_golden_vectors -x` |
| Coverage gate | `pytest --cov=forkvault --cov-branch --cov-fail-under=90` |
| Live tests (Phase 5 only, costs money) | `FORKVAULT_LIVE=1 pytest -m live` |
| Benchmarks (offline; rewrites `bench/results.json` + `bench/RESULTS.md`) | `python -m bench.run` |
| Cockpit (Phase 4) | `cd cockpit && npm ci && npm run typecheck && npm run lint && npm test && npm run build` |
| **Full gate** | `ruff format --check . && ruff check . && mypy && pytest --cov=forkvault --cov-branch --cov-fail-under=90` |

Notes: with no tests collected (Phase 0) `pytest` exits with code 5. That is expected.
`tests/live/` is excluded unless `-m live` and `FORKVAULT_LIVE=1` are both set.

## Non-negotiable engineering invariants

1. **Zero live mutation before commit (I-09).** Only `core/commit.py` → `fs/apply.py`,
   `DbAdapter.apply`, and `egress/flush.py` may touch the live world. Every integration test runs
   inside a fixture that hashes the live project tree and live DBs before and after, and asserts
   they are equal unless the test commits.
2. **Single choke points.** Processes are spawned only by `proc/runner.py`. Outbound HTTP goes
   only through `egress/gate.py`. Enforced by ruff `TID251` banned-api rules. Do not add
   per-file ignores to get around them.
3. **Determinism (I-03).** No `uuid4`, `random`, `time.time`, or `datetime.now` outside
   `core/ids.py` and `core/clock.py`. IDs, clocks, and RNG are injected. Tests use fixed seeds
   and a frozen or stepping clock. Hashed bodies contain no timestamps, absolute paths, hostnames,
   or branch names. Golden hash vectors in `tests/contract/` change only with a tag version bump.
4. **Secrets never at rest outside the CAS (I-10).** Telemetry, decisions, logs, refs, and
   exceptions carry fingerprints (`fp:…`), never values. Tests assert this by grepping run output
   for the fixture secrets.
5. **Strict error handling.** Every failure raises a `ForkVaultError` subclass with a stable `code`
   (ARCHITECTURE §15). No bare `except`. No `except Exception` without re-raise (ruff `BLE`). No
   swallowed errors. Clean up through context managers. Agent-facing failures are structured
   results, not tracebacks. An integrity mismatch quarantines the branch. Never auto-repair it.
6. **Fail closed.** Unknown host, unmatched command (`default: deny`), unknown model price,
   unparseable policy, an approval timeout, or a replay miss all result in deny.
7. **Typed and validated.** `mypy --strict` clean. Pydantic v2 models use `extra="forbid"`, and
   hashed models are `frozen=True`. Parse all external input (YAML, HTTP, tool args, LLM output) into models.
8. **Modular size limits.** Modules ≤ 400 lines, functions ≤ 50 statements, complexity ≤ 10,
   ≤ 6 args (ruff `PL`/`C90`). One concept per module. `core/` never imports surface packages.
9. **Cross-platform.** Use `pathlib` only (ruff `PTH`). All stored paths are normalized POSIX
   `RelPath`s. No shell strings: argv lists only. Every FS feature has a portable fallback. CI
   matrix: Linux, macOS, Windows × Python 3.12, 3.13.
10. **$0 offline tests for Phases 1–4.** Scripted agents only. Network is limited to loopback by an
    autouse `conftest.py` guard (pytest-socket). Mock upstreams are local `aiohttp` servers.

## Phase verification gates

Each gate requires: full gate command green on all 3 OSes, `ARCHITECTURE.md` updated for any
design change, and an example under `examples/` that runs offline.

### Phase 1 — Core DAG, CAS, filesystem sandbox, policy, telemetry, CLI
- Golden vectors for every hash tag. Canonical JSON property tests (hypothesis): key order,
  Unicode NFC, and no floats.
- CAS: idempotent writes, re-hash on read, and a corrupted object leads to `IntegrityError` and quarantine.
- Lifecycle: START→INTERCEPT→STAGE→CHECKPOINT for FS. A denied or aborted step creates no Node.
  `tool_error` checkpoints.
- Rollback restores a byte-identical workspace. Fork isolation: writes in branch A are invisible in B.
- The live tree hash is unchanged across all non-commit scenarios. FS-only commit + drift abort.
- Path escapes rejected: `..`, absolute, drive/UNC, ADS, reserved names, symlink-out, case collisions.
- I-12: no writable workspace file shares an inode with a CAS object (asserted on every strategy).
- `forkvault.yaml` sample loads. Unknown keys and bad regexes give `ConfigError`.
- Events validate against the pydantic models. `seq` is gap-free and `event_id` deterministic.
- CLI: `init, status, log, diff, fork, rollback, commit, verify` via `typer.testing.CliRunner`.
- Coverage ≥ 90% for `core/`, `fs/`, `policy/`.

### Phase 2 — SQLite surface, subprocess surface, unified FS+DB checkpoints
- Row diffs are correct for insert/update/delete, rowid tables, `WITHOUT ROWID`, NULL, REAL, and BLOB.
- A failed step rolls back to its SAVEPOINT. The live DB stays byte-identical until commit.
- DB commit: drift detected leads to abort with nothing applied. A successful commit's digest
  equals the head's. Unsupported DDL is denied.
- Denied commands never spawn (asserted via spawn counter). `shell=True` forms are denied.
- Child env holds canaries instead of real secrets, and passthrough-only vars.
- One step touching FS+DB yields one Node whose state covers both. Rollback and fork restore both.

### Phase 3 — Egress gate, intent queue, secret shield, budget gate, atomic commit
- Mock upstream receives **0** mutating requests before commit and exactly N, in order, with
  idempotency keys, after commit.
- GET passthrough/record/replay are deterministic. A replay miss is denied.
- Secrets are blocked in URL, header, body, and their base64/url/hex encodings. A canary on egress
  raises a critical alert. Bindings inject only for bound hosts.
- Budget halts at the exact step or token boundary. An unknown model is denied. Pre-check uses
  worst case and reconcile uses actual usage.
- Commit outcomes: COMMITTED, COMMIT_FAILED (live unchanged), COMMIT_PARTIAL (explicit
  flushed/pending). `recover` handles a simulated crash at each journal state.
- Proxy path (subprocess + `HTTP_PROXY`) and transport path (in-process) give identical decisions.

### Phase 4 — Cockpit (FastAPI + WebSocket + React/TS/Vite)
- JSON Schema is exported from `telemetry/events.py`. TS types are generated, and CI fails on drift.
- REST and WS contract tests: backfill by `after_seq`, then live stream with no gaps or dupes.
- The server binds loopback only. Bearer token and `Origin` check are tested.
- UI: DAG view, File/DB/HTTP diff panes, alert feed, budget meter, Fork/Rollback/Commit/Approve.
  `npm run typecheck && npm test && npm run build` are green. An offline demo is scripted end-to-end.

### Phase 5 — Live Claude agent, MCP wrapper, Postgres (optional)
- Models: `claude-opus-5-5` (default), `claude-sonnet-5-5`, `claude-haiku-5-5`.
- Request-shape unit tests (offline, recorded fixtures) assert the request never contains
  `temperature`, `top_p`, `top_k`, `thinking.type == "disabled"`, `budget_tokens`, forced
  `tool_choice` (`any`/`tool`), or an assistant prefill. Effort is set explicitly via `output_config.effort`.
- Responses are parsed by `block.type`. Unknown block types are ignored. Full `response.content`
  (thinking blocks unchanged) is appended to history. `stop_reason` is handled: `tool_use`,
  `end_turn`, `max_tokens`, `refusal`, `pause_turn`.
- Every `tool_use` passes through INTERCEPT. The budget gate reconciles on the response's model.
- Live smoke test (`-m live`, opt-in) runs under a ForkVault budget cap of `max_usd: "0.50"` and
  must end with zero live mutation unless it explicitly commits.
- MCP wrapper: core imports nothing from `mcp`. This is verified by an import-graph test.
