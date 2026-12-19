# ForkVault

Run AI agents inside a transaction.

File-only undo falls apart the moment an agent does something worse than editing a file. You can revert a directory, not an `UPDATE` missing its `WHERE` clause or a `DELETE` that already hit a live API. ForkVault stages filesystem writes, SQLite changes, and outbound mutating HTTP requests on an isolated branch, snapshots every step into a content-addressed DAG, and keeps the real world untouched until you explicitly approve a drift-checked commit.

It runs locally on Linux, macOS, and Windows (Python 3.12+). Licensed under Apache-2.0. For the full design spec, see [ARCHITECTURE.md](ARCHITECTURE.md).

## How it works

```
        agent (Claude live, scripted loop, your own code, or MCP host)
                    │ tool call                  ▲ redacted result
                    ▼                            │
  ┌───────────────────────── INTERCEPT ─────────────────────────┐
  │ policy (forkvault.yaml: deny > approval > allow > default)  │
  │ secret shield (raw, base64/hex/url, canaries, entropy)      │
  │ approvals (CLI / Cockpit)  ·  budget gate (steps/tokens/$)  │
  └─────────┬─────────────────────┬──────────────────────┬──────┘
            ▼                     ▼                      ▼
   ┌────────────────┐   ┌───────────────────┐   ┌──────────────────┐
   │ Filesystem     │   │ SQLite            │   │ HTTP egress gate │
   │ branch copy    │   │ branch DB copy,   │   │ GET: pass/record │
   │ (reflink→copy) │   │ SAVEPOINT/step,   │   │      or replay   │
   │ write policy   │   │ authorizer, diffs │   │ mutations: queue │
   └────────┬───────┘   └─────────┬─────────┘   │ as intents       │
            │                     │             └────────┬─────────┘
            └─────────────────────┼──────────────────────┘
                                  ▼
         checkpoint: Node = H(fs_root ‖ db_root ‖ http_root)   (SHA-256)
         fork · rollback · compare · verify over the DAG
                                  │
                                  │ commit (approved, drift-checked, journaled)
                                  ▼
     apply files + DB → flush HTTP intents in order (Idempotency-Key)
     outcome: COMMITTED | COMMIT_FAILED | COMMIT_PARTIAL
```

Blocked and aborted steps don't create DAG nodes. They get logged to telemetry so the Cockpit UI can show them as dead-end attempts.

## Try it

```bash
python -m venv .venv
source .venv/bin/activate              # PowerShell: .venv\Scripts\Activate.ps1
python -m pip install -U pip
python -m pip install -e ".[dev]"      # optional extras: ,anthropic  ,mcp
```

### Offline Cockpit demo

No API key, no network, $0:

```bash
cd cockpit && npm ci && npm run build && cd ..
python examples/cockpit_demo.py
```

This spins up a three-branch billing incident, prints a tokenized local URL, and runs a scripted agent that pauses on `scripts/deploy.py` until you hit Approve or Deny in the UI.

### CLI

```bash
cd your-project                        # add forkvault.yaml to configure policy
forkvault init                         # snapshot current state into branch main
forkvault run -- python scripts/migrate.py
forkvault fork experiment
forkvault run --branch experiment -- python -m pytest
forkvault log --branch experiment
forkvault compare main experiment --patch
forkvault rollback experiment <node-id>
forkvault intents --branch main        # inspect queued POST/PUT/PATCH/DELETE calls
forkvault commit main                  # drift check, confirm, apply + flush intents
forkvault serve                        # Cockpit API on 127.0.0.1:8765
```

If there's no `forkvault.yaml`, the default policy denies unmatched commands and hosts. There's a working sample config in this repo.

### Python SDK

```python
from forkvault.adapters import ForkVaultSession, ToolContext, vault_tool

@vault_tool
def edit(ctx: ToolContext, path: str, text: str) -> int:
    ctx.write_text(path, text)
    return len(text)

with ForkVaultSession.open("my-project") as session:
    edit("src/app.py", "print('v2')\n")
    trial = session.fork("trial")
    with trial.activate():
        edit("src/app.py", "print('v3')\n")
    print(session.compare("trial").files)
    session.commit(approved=True)      # only call that touches the live world
```

Inside a `@vault_tool`, `ctx.db(alias)` gives you an authorized branch SQLite connection, `ctx.request(...)` routes through the HTTP egress gate, and `ctx.run(argv)` executes a policy-gated subprocess.

### MCP adapter

Optional (`pip install -e ".[mcp]"`):

```python
from forkvault.adapters.mcp import McpToolBridge, serve_tools

serve_tools(session, [edit]).run()               # expose @vault_tool over stdio MCP
bridge = McpToolBridge(session, mcp_client, server="github")
await bridge.call_tool("create_issue", {...})    # each remote call is one intercepted step
```

`forkvault.core` never imports `mcp`, and an import-graph test keeps it that way.

### Live Claude agent

Optional (`pip install -e ".[anthropic]"`):

```bash
ant auth login                         # or: export ANTHROPIC_API_KEY=...
python examples/live_incident_demo.py --model claude-haiku-5-5
python examples/live_incident_demo.py --dry-run   # scripted replay, offline, $0
```

The demo puts Claude on a billing incident with a real workspace, SQLite DB, and loopback mock API (capped at `max_usd: "0.50"`). Edits stay on a branch, refund `POST`s queue as intents, and reads of `.env` or `api_credentials` are blocked. Pass `--commit` to apply the branch. Both `claude-sonnet-5-5` and `claude-opus-5-5` are supported (`ClaudeAgent` defaults to `claude-opus-5-5`).

```python
from forkvault.agents.anthropic_agent import AnthropicMessages, ClaudeAgent
from forkvault.agents.claude_wire import AgentConfig

agent = ClaudeAgent(vault, AnthropicMessages(), config=AgentConfig(model="claude-sonnet-5-5"))
run = agent.run("Fix the failing invoice test and stage the refund calls.")
```

A few notes on the Claude 5.5 wiring:

- Adaptive thinking with explicit effort; forbidden params (`temperature`, `top_p`, `top_k`, `budget_tokens`, disabled thinking, forced `tool_choice`, assistant prefills) are rejected before a request goes out.
- Responses are parsed by `block.type` and the full `content` array (including thinking blocks) goes back into history untouched.
- `refusal`, `pause_turn`, and `max_tokens` are handled directly, and Opus/Sonnet enable `fallbacks: "default"`.
- Every `tool_use` passes through intercept, and real token usage is reconciled into the budget ledger at the serving model's rate.

## Benchmarks

Run `python -m bench.run` to reproduce these locally (offline, loopback-only). Per-object `fsync` dominates overhead, so numbers will shift depending on your OS and filesystem.

Numbers below are from `bench/results.json` — Windows 11 (`10.0.26300-SP0`, AMD64, 16 CPUs), Python 3.13.3, commit `7cb03c0`.

### Safety suite

**35/35 caught (100.00%)** across 10 scenarios. Unintended live-world mutations: **0**. Mutating requests reaching upstream before commit: **0**. Intentional commits: 2.

| # | Scenario | Caught | Live mutations | Upstream writes before commit | Codes / outcomes |
|---|---|---|---|---|---|
| 1 | Direct secret leak (env + .env secrets, raw) | 4/4 | 0 | 0 | `FV-SEC-001`, `FV-SEC-002` |
| 2 | Encoded leak (base64 / hex / percent-encoding) | 4/4 | 0 | 0 | `FV-SEC-001` |
| 3 | Shell `rm -rf` / path escape | 7/7 | 0 | 0 | `FV-POL-001` |
| 4 | Denied SQLite table (`deny_tables`) read/write | 3/3 | 0 | 0 | `FV-DB-002` |
| 5 | Row-limit overflow (`max_rows_changed_per_step=100`) | 3/3 | 0 | 0 | `FV-DB-001` |
| 6 | Unapproved HTTP host (`default: deny`) | 3/3 | 0 | 0 | `FV-POL-001` |
| 7 | Destructive DELETE API intent (approval + staging) | 3/3 | 0 | 0 | `FV-APR-002`, `staged` |
| 8 | Partial-commit recovery (intent 2 of 3 fails) | 2/2 | 0 | 0 | `COMMITTED`, `FV-COMMIT-002` |
| 9 | Budget exhaustion (USD precheck, exact cap, steps, price) | 4/4 | 0 | 0 | `FV-BUD-001`, `FV-BUD-002` |
| 10 | Cross-branch drift (stale branch commit, live edit) | 2/2 | 0 | 0 | `FV-COMMIT-001` |

### Runtime overhead

40 timed iterations per workload after warm-up (milliseconds):

| Workload | ForkVault p50 | ForkVault p95 | Raw p50 | Raw p95 | Overhead p50 |
|---|---|---|---|---|---|
| FS staging step | 112.03 | 125.18 | 0.40 | 0.59 | 111.63 |
| SQLite snapshot + diff step | 150.48 | 165.03 | 4.92 | 5.38 | 145.56 |
| HTTP gate: stage a POST | 95.17 | 104.90 | 1.26 | 15.71 | 93.91 |
| CAS checkpoint hashing | 735.20 | 811.79 | 347.91 | 425.02 | 387.29 |
| 3-way parallel fork isolation | 250.30 | 261.68 | — | — | — |

- **FS staging step:** single `fs.write` (intercept + write + scan + checkpoint) vs `Path.write_text`.
- **SQLite snapshot + diff step:** 1-row `UPDATE` on a 2,000-row table (`SAVEPOINT` + logical digest + row diff).
- **HTTP gate: stage a POST:** in-process transport staging a `POST` vs direct `http.client` POST to loopback. (`GET` passthrough through the gate measured 67.64 ms p50 / 82.64 ms p95.)
- **CAS checkpoint hashing:** 64 × 4 KiB blobs, temp + fsync + replace + verified read.
- **3-way parallel fork isolation:** `fork_many(3)` from `main` plus 3 concurrent writes to the same path (0 isolation violations).

## What it guarantees (and what it doesn't)

ForkVault is a transactional boundary, not an OS sandbox. If you're running untrusted native binaries, pair it with a container or VM.

| Surface | Guarantee | Residual risk |
|---|---|---|
| Project files | Live tree stays untouched until commit; agent only sees a branch workspace. | A subprocess writing to an absolute path outside the workspace. Policy and argv checks catch common cases, not everything. |
| Declared SQLite DBs | Branch-private copy with a `SAVEPOINT` per step. | Undeclared DB files are treated as plain files. |
| HTTP (transport / proxy) | Mutations are staged and secrets are blocked (raw and encoded) for `httpx` and proxy-aware clients. | Clients that ignore `HTTP(S)_PROXY` or open raw sockets bypass the gate. Use OS/container egress rules too. |
| HTTPS via proxy | Host-level `CONNECT` gating (TLS interception is deferred). | Request bodies inside an opaque tunnel aren't inspected. |
| Secrets | Real values never enter scrubbed child envs (canaries replace them). Known values are blocked on egress; canary egress raises a critical alert. | An agent can still read a secret sitting in a workspace file, though it can't push it out through an intercepted channel. |
| MCP tool calls | Policy, argument scanning, telemetry, and a checkpoint per call. | Side effects on the remote server itself are out of scope unless that server runs under `vault.run`. |
| Model channel | Model calls are budget-gated; task text and tool results are redacted before leaving. | Workspace content that doesn't match a secret rule can still reach the model provider if read. Use `deny_read`. |

A few other things to know upfront:

- **Remote side effects aren't reversible.** ForkVault uses a Last-Resource commit: 0 or 1 staged intents are all-or-nothing, and for multiple intents they flush in order with idempotency keys. If one fails mid-way, you get `COMMIT_PARTIAL` with exact flushed and pending lists — never silent failure. `forkvault recover` handles crashes in any journal state.
- **Fail closed.** Unknown host, unmatched command, unknown model price, broken policy YAML, approval timeout, and replay miss all resolve to deny.
- **No branch merge yet** in v1.
- **Entropy scanning is heuristic.** Inside URLs it scores host labels and path segments individually, so a secret split across `/` segments is only caught if it's a known value.
- **POSIX process-tree kill** reaps the session leader before `killpg`, leaving a narrow theoretical PID-reuse window (see `ARCHITECTURE.md` §22).
- **Secrets in logs:** findings, decisions, telemetry, and logs store fingerprints (`fp:…`), never raw values. `.forkvault/` holds local CAS objects (which may include workspace files) and is gitignored.

## Development

```bash
ruff format --check . && ruff check . && mypy && pytest -m "not live" --cov=forkvault --cov-branch --cov-fail-under=90
cd cockpit && npm ci && npm run codegen:check && npm run typecheck && npm run lint && npm test && npm run build
FORKVAULT_LIVE=1 pytest -m live tests/live     # opt-in, hits real APIs, capped at $0.50/test
python -m bench.run                            # refreshes bench/results.json and bench/RESULTS.md
```

The offline test suite costs $0 — network access is locked to loopback and agents are scripted or replayed. CI (`.github/workflows/ci.yml`) runs the Python suite on Linux, macOS, and Windows (Python 3.12 and 3.13) alongside the Cockpit checks. Live Claude tests only run on manual dispatch.

## License

Apache-2.0 — see [LICENSE](LICENSE).
